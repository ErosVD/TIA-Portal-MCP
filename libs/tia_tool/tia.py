"""
tia_tool.tia  —  Unified TIA Portal Interface
==============================================
Single public entry point for all TIA Portal operations.

Every mechanical concern is delegated to the core layer:
  - tia_tool.core.portal       Siemens Openness API
  - tia_tool.core.preprocessor XML -> SCL translation
  - tia_tool.core.project      per-project local storage + cache

Usage
-----
    from tia_tool import TIA

    tia = TIA()

    # Method style
    scl = tia.read("core_mtcp")
    tia.write(my_scl_code)
    result = tia.compile()

    # Callable style  tia(action, *args, **kwargs)
    scl = tia("read", "core_mtcp")
    tia("write", scl=my_scl_code)
    tia("sync")

Available actions
-----------------
  read          read(block_name, project?)       -> str
  read_all      read_all(project?)               -> {name: scl}
  index         index(project?)                  -> [block_meta, ...]
  search        search(pattern, project?)        -> {block_name: [matching_lines]}
  project_info  project_info()                   -> full hardware/blocks/tags
  tags          tags(filter?, device?)           -> [{name,datatype,address,table}]
  status        status()                         -> connection info
  check         check(project?)                  -> health dict (never raises)
  instances     instances()                      -> [{process_id, project_name, ...}]
  attach        attach(process_id?)              -> bind session to one TIA instance
  projects      projects()                       -> [project_name, ...]
  use           use(project_name)                -> set active project context
  write         write(scl, block_name?, group?, project?)
  write_many    write_many(blocks, device?, project?) -> {name: "ok"|"error:..."}
  write_udt     write_udt(scl, device?)
  delete        delete(block_name, device?, project?)
  create_device create_device(name, order_number, version?) -> device_name
  create_group  create_group(group_name, device?)
  compile       compile(device?)                 -> {state, errors, warnings, msgs}
  disable_sec   disable_security(device?)
  sync          sync(block_name?, project?)      -> re-export + rebuild cache
  pull          pull(block_name?, project?)      -> alias for sync
  push          push(project?, device?)          -> upload all local blocks to TIA Portal
  remove        remove(project_name)             -> delete local project data

Local file layout
-----------------
All project data is stored under tia_tool/projects/<ProjectName>/:

  scl/           Cached SCL files pulled from TIA Portal.
                   proj.scl_dir / "<block>.scl"

  store_draft/   Staged drafts written by write(), pending commit().
                   proj.draft_dir / "<block>.scl"    (SCL source)
                   proj.draft_dir / "<block>.json"   (metadata: target group)

  xml/           Raw XML exports from TIA Portal (used for preprocessing).
                   proj.xml_dir / "<block>.xml"

  meta.json      Project metadata (last_sync, pipeline, device name, …).
  index.json     Block catalog [{name, type, number, language, group}].

Accessing paths directly (e.g. for diff_files()):
  proj = tia._resolve_project()          # Project object for active project
  old  = proj.scl_dir   / "block.scl"   # current cached version
  new  = proj.draft_dir / "block.scl"   # staged draft after write()

Pipeline config (used by pipeline.py):
  proj.load_meta().get("pipeline", "fast")   # read
  proj.update_meta(pipeline="audit")         # write
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from tia_tool.config import PROJECTS_ROOT
from tia_tool.core.project import Project, ProjectStore
from tia_tool.exceptions import TIAImportError

log = logging.getLogger(__name__)


# ── helpers ───────────────────────────────────────────────────────

def _extract_block_name(scl: str) -> Optional[str]:
    """
    Infer block name from SCL header.
    Matches: FUNCTION, FUNCTION_BLOCK, ORGANIZATION_BLOCK, DATA_BLOCK

    Handles both quoted and unquoted block names. Quoted names may contain
    spaces, hyphens, and other non-identifier characters (e.g. "1 - Modes_DB",
    "3 - rackDrv_mbtcp_supervise"). Unquoted names are a single bare identifier.
    """
    m = re.search(
        r'(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\s+(?:"([^"]+)"|([^\s:"]+))',
        scl, re.IGNORECASE,
    )
    if not m:
        return None
    # Group 1 = contents between quotes; group 2 = unquoted bare word.
    return m.group(1) if m.group(1) is not None else m.group(2)


# ── TIA facade ────────────────────────────────────────────────────

class TIA:
    """
    Unified TIA Portal interface.

    Callers only deal with project names, block names, and SCL strings.
    All XML handling, caching, and Openness API calls are internal.
    """

    def __init__(self):
        self._portal_inst:   object        = None    # lazy Portal
        self._store:         ProjectStore  = ProjectStore(PROJECTS_ROOT)
        self._active_project: Optional[str] = None  # set by use()

    def __repr__(self):
        proj = self._active_project or "(auto)"
        return f"<TIA active_project={proj} known={self._store.list()}>"

    # ── lazy portal ───────────────────────────────────────────────

    def _portal(self):
        if self._portal_inst is None:
            from tia_tool.core.portal import Portal
            self._portal_inst = Portal()
        return self._portal_inst

    # ── project resolution ────────────────────────────────────────

    def _resolve_project(self, name: Optional[str] = None) -> Project:
        """
        Return the Project to operate on.
        Priority: explicit name > active context > auto-detect from TIA Portal.
        """
        if name:
            return self._store.get_or_create(name)
        if self._active_project:
            return self._store.get_or_create(self._active_project)
        # Auto-detect from TIA Portal
        status = self._portal().status()
        detected = status.get("project", {}).get("name")
        if not detected:
            raise RuntimeError("No project open in TIA Portal and no active project set.")
        log.info("Auto-detected project: %s", detected)
        return self._store.get_or_create(detected)

    # ── block read resolution ─────────────────────────────────────

    def _get_scl(self, block_name: str, proj: Project) -> str:
        """
        Two-tier resolution (SCL cache bypassed — XML is always the source):
          1. XML on disk  -> preprocess -> return (+ update SCL mirror)
          2. Live TIA Portal export -> XML on disk -> preprocess -> return
        """
        # 1. XML on disk
        if proj.has_xml(block_name):
            log.debug("Processing XML for: %s", block_name)
            return self._process_xml(proj, block_name)

        # 2. Pull from TIA Portal
        log.info("Pulling from TIA Portal: %s", block_name)
        return self._pull_block(proj, block_name)

    def _process_xml(self, proj: Project, block_name: str,
                     group: str = None) -> str:
        from tia_tool.core.preprocessor import parse_xml, to_scl
        info = parse_xml(proj.xml_path(block_name))
        if info is None:
            raise RuntimeError(f"Could not parse XML for '{block_name}'.")
        content = to_scl(info)
        proj.save_scl(block_name, content)
        # No group passed -> keep whatever the index already knows; only
        # default to "root" for a genuinely unknown block. Reads must never
        # degrade correct group metadata.
        if group is None:
            group = proj.load_index().get(info.name, {}).get("group")
        entry = {
            "name":     info.name,
            "number":   info.number,
            "type":     info.type,
            "language": info.language,
            "group":    group or "root",
        }
        proj.upsert_index(entry)
        return content

    def _pull_block(self, proj: Project, block_name: str,
                    group: str = None) -> str:
        xml_path_obj = proj.xml_path(block_name)
        if xml_path_obj.exists():
            xml_path_obj.unlink()
        # Resolve group if not explicitly passed (full sync always passes it)
        if group is None:
            group = proj.load_index().get(block_name, {}).get("group")
            if not group:
                try:
                    group = self._portal().get_block_group(block_name)
                except Exception:
                    group = "root"
        self._portal().export_block(block_name, str(xml_path_obj))
        return self._process_xml(proj, block_name, group=group or "root")

    # ── UDT read resolution ─────────────────────────────────────

    def _process_udt_xml(self, proj: Project, type_name: str,
                         group: str = None) -> str:
        """Parse UDT XML, cache SCL, update index, return SCL text."""
        from tia_tool.core.preprocessor import parse_udt_xml
        info = parse_udt_xml(proj.xml_path(type_name))
        if info is None:
            raise RuntimeError(f"Could not parse UDT XML for '{type_name}'.")
        proj.save_scl(type_name, info.scl)
        if group is None:
            group = proj.load_index().get(info.name, {}).get("group")
        entry = {
            "name":     info.name,
            "number":   "",
            "type":     "UDT",
            "language": "SCL",
            "group":    group or "root",
        }
        proj.upsert_index(entry)
        return info.scl

    def _pull_type(self, proj: Project, type_name: str,
                   group: str = None) -> str:
        """Export a UDT from TIA Portal, preprocess, cache, return SCL."""
        xml_path_obj = proj.xml_path(type_name)
        if xml_path_obj.exists():
            xml_path_obj.unlink()
        self._portal().export_type(type_name, str(xml_path_obj))
        return self._process_udt_xml(proj, type_name, group=group)

    # ── READ ──────────────────────────────────────────────────────

    def read(self, block_name: str, project: str = None) -> str:
        """
        Return SCL text for one block.
        Always pulls fresh from TIA Portal first (keeps XML mirror current).
        Falls back to XML on disk if TIA Portal is unavailable or the block is
        not in the currently open project.
        Raises RuntimeError only if neither TIA Portal nor local cache have the block.
        """
        proj = self._resolve_project(project)
        pull_exc: Exception | None = None
        try:
            # On success this already processed the XML with the correct
            # group — return it directly instead of re-processing without
            # group info (that second pass used to reset groups to "root").
            return self._pull_block(proj, block_name)
        except Exception as exc:
            pull_exc = exc
            log.warning("Pull failed for '%s': %s", block_name, exc)
        # Fall back to local XML
        if proj.has_xml(block_name):
            return self._process_xml(proj, block_name)
        # Propagate the REAL failure reason — the generic "may not be open"
        # message used to mask every distinct failure class (nonexistent
        # block, export refusal, inconsistent block, parse error).
        raise RuntimeError(
            f"Cannot read block '{block_name}' from project '{proj.name}' "
            f"and no local XML cache exists. Underlying error: "
            f"{type(pull_exc).__name__}: {pull_exc}"
        )

    def read_udt(self, type_name: str, project: str = None) -> str:
        """
        Return SCL text for one UDT.
        Pulls fresh from TIA Portal first, falls back to local XML cache.
        """
        proj = self._resolve_project(project)
        pull_exc: Exception | None = None
        try:
            return self._pull_type(proj, type_name)
        except Exception as exc:
            pull_exc = exc
            log.warning("Pull failed for UDT '%s': %s", type_name, exc)
        if proj.has_xml(type_name):
            return self._process_udt_xml(proj, type_name)
        raise RuntimeError(
            f"Cannot read UDT '{type_name}' from project '{proj.name}' "
            f"and no local XML cache exists. Underlying error: "
            f"{type(pull_exc).__name__}: {pull_exc}"
        )

    def read_all(self, project: str = None) -> dict[str, str]:
        """
        Return {name: scl_text} for every block and UDT in the project.

        Resolution order:
          1. index.json present            → use it as-is
          2. index empty but files on disk → rebuild index from disk (no TIA Portal)
          3. project folder truly empty    → full sync from TIA Portal
        """
        proj  = self._resolve_project(project)
        index = self._ensure_index(proj)
        result = {}
        for name, meta in index.items():
            if meta.get("type") == "UDT":
                try:
                    result[name] = self.read_udt(name, project=proj.name)
                except Exception as exc:
                    log.warning("read_all: skipped UDT '%s': %s", name, exc)
            else:
                result[name] = self._get_scl(name, proj)
        return result

    def index(self, project: str = None) -> list[dict]:
        """
        Return lightweight block catalog without loading any SCL.

        Resolution order:
          1. index.json present            → use it as-is
          2. index empty but files on disk → rebuild index from disk (no TIA Portal)
          3. project folder truly empty    → full sync from TIA Portal
        """
        proj  = self._resolve_project(project)
        return list(self._ensure_index(proj).values())

    def _ensure_index(self, proj) -> dict:
        """
        Return a non-empty index, rebuilding or syncing as needed.
        Never touches TIA Portal if local data already exists.
        """
        index = proj.load_index()
        if index:
            return index
        if proj.has_local_data():
            log.info("Index empty but local files found — rebuilding from disk for '%s'.", proj.name)
            return proj.rebuild_index_from_disk()
        log.info("No local data for '%s' — triggering full sync.", proj.name)
        self.sync(project=proj.name)
        return proj.load_index()

    def search(self, pattern: str, project: str = None) -> dict[str, list[str]]:
        """
        Search for a regex pattern across all cached SCL files.

        Returns {block_name: [matching_lines]} for every block that has at
        least one match.  Only the local SCL cache is searched — no TIA Portal
        connection required.

        Examples:
            tia.search("snapshotReady")         # find where a variable is used
            tia.search(r"CALL\\s+rack")         # find all rack-related calls
            tia.search("TODO|FIXME")            # find all open annotations
        """
        import re
        proj    = self._resolve_project(project)
        rx      = re.compile(pattern, re.IGNORECASE)
        results: dict[str, list[str]] = {}

        for scl_file in sorted(proj.scl_dir.glob("*.scl")):
            try:
                lines   = scl_file.read_text(encoding="utf-8", errors="replace").splitlines()
                matched = [ln for ln in lines if rx.search(ln)]
                if matched:
                    results[scl_file.stem] = matched
            except Exception as exc:
                log.warning("search: could not read %s: %s", scl_file.name, exc)

        log.debug("search('%s'): %d blocks matched.", pattern, len(results))
        return results

    def tags(self, filter: str = "all", device: str = None,
             table: str = None) -> list[dict]:
        """
        Return PLC tag table entries (tags + user constants).

        Each entry: {name, datatype, address, table, comment?} — constants
        carry {value, kind: "constant"} instead of an address.
        Addresses follow Siemens notation: %I0.0, %QB4, %MW100, %QD8, etc.

        Args:
            filter: "all"   — every tag (default)
                    "i"     — inputs  (%I...)
                    "q"     — outputs (%Q...)
                    "m"     — memory  (%M...)
                    "io"    — inputs + outputs
            device: target device name. Defaults to first device.
            table:  restrict to one tag table by exact name.
        """
        all_tags = self._portal().get_tags(device, table=table)

        f = filter.lower()
        if f == "all":
            return all_tags
        prefixes = {
            "i":  ("%I",),
            "q":  ("%Q",),
            "m":  ("%M",),
            "io": ("%I", "%Q"),
        }.get(f)
        if prefixes is None:
            raise ValueError(f'Unknown filter "{filter}". Use: all, i, q, m, io')
        return [t for t in all_tags
                if t.get("address", "").upper().startswith(prefixes)]

    def write_tags(self, table: str, tags: list[dict],
                   create_table: bool = True, device: str = None) -> dict:
        """Create/update tags in a table (table auto-created by default)."""
        return self._portal().write_tags(table, tags,
                                         create_table=create_table,
                                         device_name=device)

    def delete_tags(self, table: str, names: list[str],
                    device: str = None) -> dict:
        """Delete named tags from a table."""
        return self._portal().delete_tags(table, names, device_name=device)

    def delete_tag_table(self, table: str, device: str = None) -> bool:
        """Delete an entire tag table."""
        return self._portal().delete_tag_table(table, device_name=device)

    def watch_tables(self, table: str = None, device: str = None) -> list[dict]:
        """Return watch and force tables with their entries."""
        return self._portal().get_watch_tables(device, table=table)

    def write_watch_table(self, table: str, entries: list[dict],
                          device: str = None) -> dict:
        """Create/replace a watch table with the given entries."""
        return self._portal().write_watch_table(table, entries,
                                                device_name=device)

    def delete_watch_table(self, table: str, device: str = None) -> bool:
        """Delete a watch table."""
        return self._portal().delete_watch_table(table, device_name=device)

    def project_info(self) -> dict:
        """
        Return the full TIA Portal project structure (hardware, blocks, tags, UDTs).
        Returns {"error": "..."} if TIA Portal is unavailable instead of raising.
        """
        try:
            return self._portal().read_project()
        except Exception as exc:
            log.warning("project_info failed: %s", exc)
            return {"error": str(exc), "project": None, "devices": []}

    def status(self) -> dict:
        """Return TIA Portal connection status."""
        return self._portal().status()

    # ── INSTANCE SELECTION ────────────────────────────────────────

    def instances(self) -> list[dict]:
        """
        List every running TIA Portal instance.

        Each entry: {process_id, project_name, project_path, mode, started,
                     attached}. No attach happens — this is pure process
        enumeration, so it is safe to call with several TIA Portals open.
        """
        return self._portal().list_instances()

    def attach(self, process_id: int = None,
               use_project: bool = True) -> dict:
        """
        Bind this session to one specific TIA Portal instance.

        Args:
            process_id:  PID from instances(). None clears the pin and falls
                         back to the first instance found.
            use_project: also point the local cache at the newly attached
                         project (default). Leave True unless you deliberately
                         want live-portal and local-cache to differ — a
                         mismatch means reads/writes hit the wrong index.

        Returns the status dict of the attached instance, plus
        "active_project" (the local cache now in use).
        """
        st = self._portal().select_instance(process_id)
        live = (st.get("project") or {}).get("name")
        if use_project and live:
            self.use(live)
        st["active_project"] = self._active_project
        return st

    def check(self, project: str = None) -> dict:
        """
        Health-check for the current TIA Portal + local project state.
        Never raises — safe to call at any time, including before TIA Portal is open.

        Returns
        -------
        {
          "portal"        : bool   TIA Portal is running and attached
          "project_live"  : str    project currently open in TIA Portal (None if down)
          "project_local" : str    active local project name (None if not set)
          "project_match" : bool   live == local project
          "blocks_live"   : int    blocks in TIA Portal (-1 if unavailable)
          "blocks_local"  : int    blocks in local index
          "drafts"        : int    uncommitted drafts pending
          "last_sync"     : str    ISO timestamp of last sync, or "never"
          "ready"         : bool   portal=True and project_match=True
        }
        """
        result: dict = {
            "portal":        False,
            "project_live":  None,
            "project_local": self._active_project,
            "project_match": False,
            "blocks_live":   -1,
            "blocks_local":  0,
            "drafts":        0,
            "last_sync":     "never",
            "ready":         False,
        }

        # TIA Portal connection
        try:
            st = self._portal().status()
            result["portal"]       = True
            result["project_live"] = st.get("project", {}).get("name")
        except Exception as exc:
            log.debug("check: portal not available: %s", exc)
            return result   # everything else is irrelevant

        # Resolve which local project to inspect
        target = project or self._active_project or result["project_live"]
        if not target:
            return result

        result["project_local"] = target
        result["project_match"] = result["project_live"] == target

        proj = self._store.get_or_create(target)
        idx  = proj.load_index()
        result["blocks_local"] = len(idx)
        result["drafts"]       = len(proj.list_drafts())
        result["last_sync"]    = proj.load_meta().get("last_sync", "never")

        # Live block count (only possible if project matches)
        if result["project_match"]:
            try:
                result["blocks_live"] = len(self._portal().get_blocks())
            except Exception:
                pass

        result["ready"] = result["portal"] and result["project_match"]
        return result

    # ── PROJECT MANAGEMENT ────────────────────────────────────────

    def projects(self) -> list[str]:
        """List all locally known project names."""
        return self._store.list()

    def use(self, project_name: str) -> Project:
        """
        Set the active project context for this session.
        Subsequent calls that omit project= will use this project.
        """
        self._active_project = project_name
        proj = self._store.get_or_create(project_name)
        log.info("Active project: %s", project_name)
        return proj

    def remove(self, project_name: str):
        """Delete a project's local folder and all cached data."""
        self._store.remove(project_name)

    # ── WRITE ─────────────────────────────────────────────────────

    def write(self, scl: str, block_name: str = None, group: str = None,
              project: str = None):
        """
        Stage an SCL block as a draft (does NOT upload to TIA Portal).

        The SCL is saved to store_draft/ and will be uploaded when commit() is called.

        Group resolution (for TIA Portal placement at commit time):
          - Existing block in index  → preserves its current group (group param ignored)
          - New block with group=     → uses the provided group path (e.g. "Modbus/Drivers")
          - New block, no group       → placed in root

        Args:
            scl:        Full SCL source string.
            block_name: Block name. Inferred from the SCL header if omitted.
            group:      Target group path for NEW blocks only. Ignored for existing blocks.
            project:    Project context. Auto-detected if omitted.
        """
        name = block_name or _extract_block_name(scl)
        if not name:
            raise ValueError(
                "Cannot infer block name. Pass block_name explicitly, "
                "or start the SCL with FUNCTION / FUNCTION_BLOCK / etc."
            )
        proj = self._resolve_project(project)

        # Group resolution: existing index entry wins; group param applies only to new blocks
        idx = proj.load_index()
        if name in idx:
            resolved_group = idx[name].get("group") or "root"
        else:
            resolved_group = group or "root"

        proj.save_draft(name, scl)
        proj.save_draft_meta(name, {"group": resolved_group})
        log.info("Draft staged: %s (group=%s)", name, resolved_group)

    def commit(self, device: str = None, project: str = None) -> dict[str, dict]:
        """
        Upload all staged drafts to TIA Portal and refresh the XML + SCL mirror.

        Flow:
          Phase 1 — Import: all SCL drafts are uploaded to TIA Portal (land in root).
          Phase 2 — Compile: if any block targets a non-root group, compile once so
                    blocks become consistent and can be exported for the move.
          Phase 3 — Move: blocks that need a non-root group are moved via
                    export → delete → re-import into the target group composition.
          Phase 4 — Pull: refresh the XML mirror and index for every committed block.

        Returns
        -------
        {block_name: result_dict} where result_dict is one of:
          {"status": "ok"}
          {"status": "ok",    "warnings": N, "messages": [...]}
          {"status": "error", "errors": N, "warnings": N,
           "messages": [...], "detail": "<exception text>"}
        """
        proj = self._resolve_project(project)
        drafts = proj.list_drafts()
        if not drafts:
            log.info("No drafts to commit.")
            return {}

        index   = proj.load_index()
        results: dict[str, dict] = {}

        # ── Phase 1: Import all blocks ────────────────────────────
        pending: dict[str, str] = {}   # name -> resolved_group (only successfully imported)
        for name in drafts:
            scl   = proj.get_draft(name)
            meta  = proj.get_draft_meta(name)
            group = (meta.get("group")
                     or index.get(name, {}).get("group")
                     or "root")
            try:
                try:
                    self._portal().delete_block(name, device)
                except Exception:
                    pass
                import_result = self._portal().import_scl(scl, device)
                pending[name] = group
                # Surface warnings even on success
                if import_result.get("warnings", 0) > 0:
                    results[name] = {
                        "status":   "ok",
                        "warnings": import_result["warnings"],
                        "messages": import_result["messages"],
                    }
                log.info("Imported: %s (target group=%s, W:%d)",
                         name, group, import_result.get("warnings", 0))
            except TIAImportError as exc:
                results[name] = {
                    "status":   "error",
                    "errors":   exc.errors,
                    "warnings": exc.warnings,
                    "messages": exc.messages,
                    "detail":   str(exc),
                }
                log.warning("Import failed for %s: %s", name, exc)
            except Exception as exc:
                results[name] = {
                    "status":   "error",
                    "errors":   -1,
                    "warnings": 0,
                    "messages": [],
                    "detail":   str(exc),
                }
                log.warning("Import failed for %s: %s", name, exc)

        if not pending:
            return results

        # ── Phase 2: Compile all imported blocks ────────────────
        # Always compile after import so blocks are finalized and
        # ready for XML export in the pull phase.
        try:
            compile_result = self._portal().compile(device)
            log.info("Post-import compile: %s (E:%d W:%d)",
                     compile_result["state"],
                     compile_result["errors"],
                     compile_result["warnings"])
        except Exception as exc:
            log.warning("Post-import compile failed: %s — pull/move may fail.", exc)

        # ── Phases 3+4: Move + pull each successfully imported block ──
        for name, group in pending.items():
            move_warning = None
            try:
                if group and group != "root":
                    try:
                        self._portal().move_block_to_group(name, group, device)
                    except Exception as exc:
                        log.warning("Could not move '%s' to '%s': %s", name, group, exc)
                        # Tell the CLIENT too — a silent root-fallback made
                        # misplaced blocks look like clean commits.
                        move_warning = (f"block left at root — move to group "
                                        f"'{group}' failed: {exc}")
                        group = "root"   # fall back: block stays in root
                # Refresh XML + SCL mirror
                try:
                    self._pull_block(proj, name, group=group)
                except Exception as pull_exc:
                    log.warning("Post-commit pull failed for '%s': %s", name, pull_exc)
                    proj.upsert_index({
                        "name": name, "group": group,
                        "type": "", "number": "", "language": "",
                    })
                # Save raw SCL before clearing draft (enables apples-to-apples diffs)
                raw = proj.get_draft(name)
                if raw:
                    proj.save_raw_scl(name, raw)
                proj.clear_draft(name)
                # Preserve warning info if it was already set during import phase
                if name not in results:
                    results[name] = {"status": "ok"}
                else:
                    results[name]["status"] = "ok"   # import had warnings but still ok
                if move_warning:
                    results[name]["group_warning"] = move_warning
                log.info("Committed: %s (group=%s)", name, group)
            except Exception as exc:
                results[name] = {
                    "status":   "error",
                    "errors":   -1,
                    "warnings": 0,
                    "messages": [],
                    "detail":   str(exc),
                }
                log.warning("Commit failed for %s: %s", name, exc)

        ok = sum(1 for v in results.values() if v.get("status") == "ok")
        log.info("Commit done: %d/%d blocks uploaded.", ok, len(results))
        return results

    def drafts(self, project: str = None) -> list[str]:
        """List block names currently staged in store_draft/."""
        proj = self._resolve_project(project)
        return proj.list_drafts()

    def write_many(self, blocks, device: str = None,
                   project: str = None) -> dict[str, str]:
        """
        Import multiple SCL blocks into TIA Portal in one call.

        Args:
            blocks: list of SCL strings  — block name inferred from each header
                    OR dict {block_name: scl_string} — explicit names
            device:  Target device. Defaults to the first device.
            project: Project context. Auto-detected if omitted.

        Returns:
            {block_name: "ok" | "error: <message>"} for every block attempted.
        """
        if isinstance(blocks, dict):
            items = list(blocks.items())          # [(name, scl), ...]
        else:
            items = [(None, scl) for scl in blocks]

        results: dict[str, str] = {}
        for block_name, scl in items:
            label = block_name or _extract_block_name(scl) or "<unknown>"
            try:
                self.write(scl, block_name=block_name, project=project)
                results[label] = "ok"
            except Exception as exc:
                results[label] = f"error: {exc}"
                log.warning("write_many: %s failed: %s", label, exc)

        ok  = sum(1 for v in results.values() if v == "ok")
        log.info("write_many: %d/%d blocks imported.", ok, len(results))
        return results

    def write_udt(self, scl: str, device: str = None):
        """Import a UDT (PLC data type) into TIA Portal."""
        self._portal().import_udt(scl, device)
        log.info("UDT imported.")

    def delete(self, block_name: str, device: str = None,
               project: str = None) -> bool:
        """
        Delete a block or UDT from TIA Portal and remove its cache entry.
        Returns True on success, False if not found or TIA Portal unavailable.
        """
        proj = self._resolve_project(project)
        idx = proj.load_index()
        entry = idx.get(block_name, {})
        is_udt = entry.get("type") == "UDT"

        try:
            if is_udt:
                self._portal().delete_type(block_name, device)
            else:
                self._portal().delete_block(block_name, device)
        except Exception as exc:
            log.warning("delete('%s') failed: %s", block_name, exc)
            # Propagate the real reason (e.g. "system block — read-only")
            # instead of collapsing every failure into a bare False.
            raise RuntimeError(f"Delete failed for '{block_name}': {exc}") from exc

        proj.invalidate_scl(block_name)
        xml_path = proj.xml_path(block_name)
        if xml_path.exists():
            xml_path.unlink()
        if block_name in idx:
            del idx[block_name]
            proj.save_index(idx)
        log.info("Deleted: %s", block_name)
        return True

    def create_device(self, name: str, order_number: str,
                      version: str = None) -> str:
        """
        Add a new PLC device to the open project.

        Args:
            name:         Device name shown in TIA Portal (e.g. "PLC_1")
            order_number: Siemens article number (e.g. "6ES7 214-1AG40-0XB0")
            version:      Firmware version string (e.g. "V4.4"). Optional.

        Returns:
            The device name as created by TIA Portal.

        Common CPUs
        -----------
          S7-1200  CPU 1214C DC/DC/DC  6ES7 214-1AG40-0XB0  V4.4
          S7-1200  CPU 1215C DC/DC/DC  6ES7 215-1AG40-0XB0  V4.4
          S7-1500  CPU 1511-1 PN       6ES7 511-1AK02-0AB0  V2.9
        """
        return self._portal().create_device(name, order_number, version)

    def create_group(self, group_name: str, device: str = None) -> str:
        """Create a block group (folder) under Program blocks."""
        return self._portal().create_group(group_name, device)

    # ── COMPILE ───────────────────────────────────────────────────

    def compile(self, device: str = None) -> dict:
        """
        Compile the device.
        Returns {state, errors, warnings, messages}.
        Returns {"state": "error", "error": "..."} if TIA Portal is unavailable.
        """
        try:
            return self._portal().compile(device)
        except Exception as exc:
            log.warning("compile failed: %s", exc)
            return {"state": "error", "errors": -1, "warnings": 0,
                    "messages": [], "error": str(exc)}

    def disable_security(self, device: str = None):
        """Disable access control. Required once before first compile on a new device."""
        self._portal().disable_security(device)

    # ── SYNC ──────────────────────────────────────────────────────

    def sync(self, block_name: str = None, project: str = None):
        """
        Re-export from TIA Portal and rebuild the local cache.

        sync()                  full export of all blocks in the project.
        sync("core_mtcp")       re-export one block only.
        sync(project="TEST_02") target a specific project.
        """
        proj = self._resolve_project(project)

        if block_name:
            self._pull_block(proj, block_name)
            log.info("Synced: %s", block_name)
            return

        # Full sync
        try:
            blocks = self._portal().get_blocks()
        except Exception as exc:
            log.warning("sync() aborted — cannot reach TIA Portal: %s", exc)
            return

        skipped = []
        for b in blocks:
            try:
                self._pull_block(proj, b["name"], group=b.get("group", "root"))
            except Exception as exc:
                skipped.append(b["name"])
                log.warning("Sync skipped %s: %s", b["name"], exc)

        # ── Sync UDTs ─────────────────────────────────────────────
        types_listed = True
        try:
            types = self._portal().get_types()
        except Exception as exc:
            log.warning("sync() — cannot get UDT list: %s", exc)
            types = []
            types_listed = False

        skipped_types = []
        for type_name in types:
            try:
                self._pull_type(proj, type_name)
            except Exception as exc:
                skipped_types.append(type_name)
                log.warning("Sync skipped UDT %s: %s", type_name, exc)

        # ── Prune what TIA Portal no longer has ───────────────────
        # A full sync is a mirror, not an append: objects deleted in TIA
        # since the last sync must disappear from index.json and from the
        # xml/scl caches. Without this, tia_index / tia_search kept
        # answering with ghosts — false duplicate DB numbers and CONN_OUC
        # IDs, phantom callers, "block exists" on a deleted block.
        # Both listings are authoritative here: `blocks` and `types` come
        # from the portal walk, and skipped-on-export names are still in
        # them, so an inconsistent block is never pruned.
        # Only prune when BOTH listings actually came back: a failed UDT
        # walk yields types=[] and would otherwise wipe every cached UDT.
        if types_listed:
            pruned = proj.prune_index({b["name"] for b in blocks} | set(types))
        else:
            pruned = []
            log.warning("sync() — prune skipped for '%s': UDT listing failed, "
                        "the live set is incomplete.", proj.name)

        proj.touch_sync(block_count=len(blocks) - len(skipped))
        log.info(
            "Full sync done for '%s': %d blocks (%d skipped), %d UDTs (%d skipped), "
            "%d pruned.",
            proj.name, len(blocks), len(skipped),
            len(types), len(skipped_types), len(pruned),
        )
        # Honest summary — silent skips used to hide inconsistent/protected
        # blocks from the client entirely (see findings log #3).
        summary = (f"Synced {len(blocks) - len(skipped)}/{len(blocks)} blocks, "
                   f"{len(types) - len(skipped_types)}/{len(types)} UDTs.")
        if skipped:
            summary += (f" Skipped blocks (not exportable — inconsistent? "
                        f"run tia_compile): {skipped}.")
        if skipped_types:
            summary += f" Skipped UDTs: {skipped_types}."
        if pruned:
            summary += (f" Pruned {len(pruned)} deleted object(s) from the "
                        f"cache: {pruned}.")
        if not types_listed:
            summary += (" WARNING: UDT listing failed — cache NOT pruned, "
                        "stale entries may remain.")
        return summary

    def pull(self, block_name: str = None, project: str = None):
        """
        Pull from TIA Portal into local cache.  Alias for sync().

        pull()               full pull of all blocks.
        pull("core_mtcp")    pull one block only.
        """
        return self.sync(block_name=block_name, project=project)

    def push(self, project: str = None, device: str = None) -> dict[str, str]:
        """
        Upload every locally cached block to TIA Portal.
        Inverse of pull() / sync().

        Reads all SCL files from the local cache and imports them one by one.
        Returns {block_name: "ok" | "error: <message>"}.
        """
        proj = self._resolve_project(project)
        index = self._ensure_index(proj)

        if not index:
            raise RuntimeError(
                f"No local blocks found for project '{proj.name}'. "
                "Run pull() first or add SCL files to the cache."
            )

        results: dict[str, str] = {}
        for name in index:
            try:
                scl = self._get_scl(name, proj)
                self.write(scl, block_name=name, project=proj.name)
                results[name] = "ok"
            except Exception as exc:
                results[name] = f"error: {exc}"
                log.warning("push: %s failed: %s", name, exc)

        ok = sum(1 for v in results.values() if v == "ok")
        log.info("push: %d/%d blocks uploaded for '%s'.", ok, len(results), proj.name)
        return results

    # ── CALLABLE DISPATCH ─────────────────────────────────────────

    _ACTIONS: dict[str, str] = {
        "read":         "read",
        "read_all":     "read_all",
        "read_udt":     "read_udt",
        "index":        "index",
        "search":       "search",
        "project_info": "project_info",
        "tags":         "tags",
        "status":       "status",
        "check":        "check",
        "instances":    "instances",
        "attach":       "attach",
        "projects":     "projects",
        "use":          "use",
        "write":        "write",
        "commit":       "commit",
        "drafts":       "drafts",
        "write_many":   "write_many",
        "write_udt":    "write_udt",
        "delete":       "delete",
        "create_device": "create_device",
        "create_group":  "create_group",
        "compile":      "compile",
        "disable_sec":  "disable_security",
        "sync":         "sync",
        "pull":         "pull",
        "push":         "push",
        "remove":       "remove",
    }

    def __call__(self, action: str, *args, **kwargs):
        """
        Dispatch via action string.

        Examples:
            tia("read", "core_mtcp")
            tia("write", scl="FUNCTION 'MyFC' : Void\\nBEGIN\\nEND_FUNCTION")
            tia("sync")
            tia("sync", "core_mtcp")
            tia("use", "TEST_01")
            tia("compile")
        """
        method_name = self._ACTIONS.get(action)
        if method_name is None:
            valid = ", ".join(sorted(self._ACTIONS))
            raise ValueError(f'Unknown action: "{action}". Valid: {valid}')
        return getattr(self, method_name)(*args, **kwargs)
