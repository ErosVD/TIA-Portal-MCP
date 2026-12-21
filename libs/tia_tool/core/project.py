"""
tia_tool.core.project
======================
Local project storage — one folder per TIA Portal project.

Folder layout
-------------
  projects/
    <ProjectName>/
      meta.json       project metadata (TIA path, last sync, device …)
      index.json      block catalog [{name, type, number, language}]
      xml/            raw TIA Portal XML exports
      scl/            pre-processed SCL files (cache)

Public API
----------
  Project           — represents one project's local storage
  ProjectStore      — manages the collection of known projects
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from tia_tool.config import XML_SUBDIR, SCL_SUBDIR, DRAFT_SUBDIR, RAW_SUBDIR
from tia_tool.core.preprocessor import _safe_name

log = logging.getLogger(__name__)


# One re-entrant lock per project folder so every load-modify-save of
# index.json / meta.json is serialized within this process. Cross-process
# safety comes from _atomic_write (temp file + os.replace).
_project_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _get_project_lock(key: str) -> threading.RLock:
    with _locks_guard:
        if key not in _project_locks:
            _project_locks[key] = threading.RLock()
        return _project_locks[key]


def _atomic_write(path: Path, text: str):
    """Write text to path atomically: temp file in the same dir + os.replace.

    A concurrent writer can no longer interleave with us — the file always
    holds either the complete old content or the complete new content,
    never a mix (the write-double / short-over-long corruption class).
    """
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, str(path))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ─────────────────────────────────────────────────────────────────
# PROJECT
# ─────────────────────────────────────────────────────────────────

class Project:
    """
    Represents and manages one TIA Portal project's local file storage.
    Provides typed accessors for every artefact (XML, SCL, index, meta).
    """

    def __init__(self, name: str, root: Path):
        self.name       = name
        self.root       = root
        self.xml_dir    = root / XML_SUBDIR
        self.scl_dir    = root / SCL_SUBDIR
        self.draft_dir  = root / DRAFT_SUBDIR
        self.raw_dir    = root / RAW_SUBDIR
        self._meta_f    = root / "meta.json"
        self._index_f   = root / "index.json"
        self._lock      = _get_project_lock(str(root.resolve()))
        self._ensure_dirs()

    def _ensure_dirs(self):
        self.xml_dir.mkdir(parents=True, exist_ok=True)
        self.scl_dir.mkdir(parents=True, exist_ok=True)
        self.draft_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def __repr__(self):
        idx  = self.load_index()
        sync = self.load_meta().get("last_sync", "never")
        return f"<Project '{self.name}' blocks={len(idx)} last_sync={sync}>"

    # ── SCL cache ─────────────────────────────────────────────────

    def get_scl(self, block_name: str) -> Optional[str]:
        """Return cached SCL text, or None if not cached."""
        path = self.scl_dir / f"{_safe_name(block_name)}.scl"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def save_scl(self, block_name: str, content: str):
        path = self.scl_dir / f"{_safe_name(block_name)}.scl"
        path.write_text(content, encoding="utf-8")
        log.debug("SCL cached: %s", block_name)

    def invalidate_scl(self, block_name: str):
        """Remove the SCL cache entry for a block."""
        path = self.scl_dir / f"{_safe_name(block_name)}.scl"
        if path.exists():
            path.unlink()
            log.debug("SCL cache invalidated: %s", block_name)

    def invalidate_all_scl(self):
        """Remove all SCL cache entries."""
        for f in self.scl_dir.glob("*.scl"):
            f.unlink()
        log.debug("All SCL cache cleared for project '%s'", self.name)

    # ── draft ─────────────────────────────────────────────────────

    def save_draft(self, block_name: str, content: str):
        path = self.draft_dir / f"{_safe_name(block_name)}.scl"
        path.write_text(content, encoding="utf-8")
        log.debug("Draft saved: %s", block_name)

    def get_draft(self, block_name: str) -> Optional[str]:
        path = self.draft_dir / f"{_safe_name(block_name)}.scl"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def save_draft_meta(self, block_name: str, meta: dict):
        """Persist metadata (e.g. target group) alongside the draft SCL."""
        path = self.draft_dir / f"{_safe_name(block_name)}.json"
        path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        log.debug("Draft meta saved: %s %s", block_name, meta)

    def get_draft_meta(self, block_name: str) -> dict:
        """Return draft metadata dict, or {} if not present."""
        path = self.draft_dir / f"{_safe_name(block_name)}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def list_drafts(self) -> list[str]:
        """Return block names of all pending drafts (based on .scl files only)."""
        return [f.stem for f in sorted(self.draft_dir.glob("*.scl"))]

    def clear_draft(self, block_name: str):
        """Remove draft SCL and its companion metadata file."""
        safe = _safe_name(block_name)
        for ext in (".scl", ".json"):
            path = self.draft_dir / f"{safe}{ext}"
            if path.exists():
                path.unlink()
        log.debug("Draft cleared: %s", block_name)

    def clear_all_drafts(self):
        for ext in ("*.scl", "*.json"):
            for f in self.draft_dir.glob(ext):
                f.unlink()
        log.debug("All drafts cleared for project '%s'", self.name)

    # ── raw SCL (last committed, for apples-to-apples diffs) ──────

    def save_raw_scl(self, block_name: str, content: str):
        """Save the raw SCL that was last successfully committed to TIA Portal."""
        path = self.raw_dir / f"{_safe_name(block_name)}.scl"
        path.write_text(content, encoding="utf-8")
        log.debug("Raw SCL saved: %s", block_name)

    def get_raw_scl(self, block_name: str) -> Optional[str]:
        """Return the last committed raw SCL, or None if not yet committed."""
        path = self.raw_dir / f"{_safe_name(block_name)}.scl"
        return path.read_text(encoding="utf-8") if path.exists() else None

    # ── XML ───────────────────────────────────────────────────────

    def xml_path(self, block_name: str) -> Path:
        return self.xml_dir / f"{_safe_name(block_name)}.xml"

    def has_xml(self, block_name: str) -> bool:
        return self.xml_path(block_name).exists()

    def all_xml_files(self) -> list[Path]:
        return sorted(self.xml_dir.glob("*.xml"))

    def all_scl_files(self) -> list[Path]:
        return sorted(self.scl_dir.glob("*.scl"))

    def has_local_data(self) -> bool:
        """Return True if any XML or SCL files exist on disk."""
        return bool(self.all_xml_files() or self.all_scl_files())

    # ── index ─────────────────────────────────────────────────────

    def load_index(self) -> dict[str, dict]:
        """Return {block_name: {name, type, number, language, group}} from index.json.

        Tolerant reader: if the file is corrupt (the historical write-race
        left trailing garbage after a valid JSON prefix), recover the valid
        prefix, keep a .corrupt.bak copy for forensics, rewrite the file
        atomically, and carry on — never surface a JSONDecodeError to tools.
        """
        with self._lock:
            if not self._index_f.exists():
                return {}
            raw = self._index_f.read_text(encoding="utf-8")
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                log.error("index.json corrupt for '%s' (%s) — attempting recovery",
                          self.name, exc)
                shutil.copy(str(self._index_f), str(self._index_f) + ".corrupt.bak")
                # Recover the longest valid-JSON prefix (corruption class:
                # short document overwritten onto a longer old one).
                try:
                    prefix = raw[:exc.pos] if exc.pos else raw
                    data = json.loads(prefix)
                    if isinstance(data, dict):
                        self.save_index(data)
                        log.warning("index.json recovered for '%s': %d entries kept "
                                    "(backup at index.json.corrupt.bak)",
                                    self.name, len(data))
                        return data
                except json.JSONDecodeError:
                    pass
                log.warning("index.json unrecoverable for '%s' — rebuilding from disk",
                            self.name)
                return self.rebuild_index_from_disk()

    def save_index(self, data: dict[str, dict]):
        with self._lock:
            _atomic_write(self._index_f, json.dumps(data, indent=2))

    def upsert_index(self, entry: dict):
        """Add or update a single block entry in the index.

        Load-modify-save runs under the project lock so concurrent upserts
        cannot lose each other's entries. Fields present in the existing
        entry but missing/empty in the new one (e.g. `group`) are preserved.
        """
        with self._lock:
            idx = self.load_index()
            current = idx.get(entry["name"], {})
            merged = dict(current)
            for k, v in entry.items():
                if v or k not in merged:
                    merged[k] = v
            idx[entry["name"]] = merged
            self.save_index(idx)

    def prune_index(self, live_names: set[str]) -> list[str]:
        """Drop everything the project no longer contains.

        `live_names` must come from a FULL listing of the open TIA Portal
        project (blocks + UDTs) — it is the authoritative set. Anything in
        index.json or in the xml/ and scl/ caches that is not in it belonged
        to an object deleted in TIA Portal since the last sync.

        Pruning is driven by the TIA *listing*, never by export success: a
        block that exists but failed to export (inconsistent, protected) is
        still live and must survive.

        drafts/ and raw/ are deliberately untouched — they are pending user
        work and the last-committed diff baseline, not a mirror of TIA.

        Returns the names removed from the index.
        """
        with self._lock:
            idx = self.load_index()
            stale = [n for n in idx if n not in live_names]
            for name in stale:
                del idx[name]
            if stale:
                self.save_index(idx)

            # Sweep orphaned cache files too. Index entry and cache file can
            # go out of step independently, and search() globs scl/ directly
            # — a ghost .scl keeps answering long after its index entry died.
            safe_live = {_safe_name(n) for n in live_names}
            orphans = 0
            for directory, pattern in ((self.scl_dir, "*.scl"),
                                       (self.xml_dir, "*.xml")):
                for f in directory.glob(pattern):
                    if f.stem not in safe_live:
                        f.unlink()
                        orphans += 1

            if stale or orphans:
                log.info("Pruned '%s': %d index entries, %d cache files.",
                         self.name, len(stale), orphans)
            return stale

    def rebuild_index_from_disk(self) -> dict[str, dict]:
        """
        Reconstruct index.json from whatever SCL/XML files exist on disk.
        No TIA Portal connection required.

        For each .scl file we extract the minimal metadata that fits the index
        schema {name, type, number, language}.  If the matching XML exists we
        parse it directly for richer metadata; otherwise we fall back to reading
        the SCL header comment that to_scl() writes.

        Returns the rebuilt index (also persisted to index.json).
        """
        from tia_tool.core.preprocessor import parse_xml, parse_udt_xml, _safe_name

        idx: dict[str, dict] = {}

        # ── prefer XML → richer metadata ──────────────────────────
        for xml_file in self.all_xml_files():
            try:
                info = parse_xml(xml_file)
                if info is not None:
                    idx[info.name] = {
                        "name":     info.name,
                        "number":   info.number or "",
                        "type":     info.type or "",
                        "language": info.language or "",
                        "group":    "root",
                    }
                    continue
                # Try as UDT
                udt = parse_udt_xml(xml_file)
                if udt is not None:
                    idx[udt.name] = {
                        "name":     udt.name,
                        "number":   "",
                        "type":     "UDT",
                        "language": "SCL",
                        "group":    "root",
                    }
                    continue
            except Exception as exc:
                log.warning("rebuild_index: failed to parse %s: %s", xml_file.name, exc)

        # ── fall back to SCL header comments for blocks with no XML ──
        for scl_file in self.all_scl_files():
            name = scl_file.stem          # filename without .scl
            if name in idx:
                continue                   # already covered by XML pass
            try:
                header = scl_file.read_text(encoding="utf-8", errors="replace")
                # Header written by to_scl():
                #   // Block : <name>
                #   // Type  : <type>   #<number>   Lang: <language>
                block_name = type_str = number = language = ""
                for line in header.splitlines():
                    if line.startswith("// Block :"):
                        block_name = line.split(":", 1)[1].strip()
                    elif line.startswith("// Type  :"):
                        rest = line.split(":", 1)[1].strip()
                        import re
                        m = re.match(r"(\S+)\s+#(\S+)\s+Lang:\s+(\S+)", rest)
                        if m:
                            type_str, number, language = m.group(1), m.group(2), m.group(3)
                    if block_name and type_str:
                        break
                entry_name = block_name or name
                idx[entry_name] = {
                    "name":     entry_name,
                    "number":   number,
                    "type":     type_str,
                    "language": language,
                    "group":    "root",
                }
            except Exception as exc:
                log.warning("rebuild_index: failed to parse SCL header %s: %s", scl_file.name, exc)

        self.save_index(idx)
        log.info("Rebuilt index from disk for '%s': %d entries.", self.name, len(idx))
        return idx

    # ── metadata ──────────────────────────────────────────────────

    def load_meta(self) -> dict:
        with self._lock:
            if not self._meta_f.exists():
                return {}
            try:
                return json.loads(self._meta_f.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                log.error("meta.json corrupt for '%s' (%s) — resetting", self.name, exc)
                shutil.copy(str(self._meta_f), str(self._meta_f) + ".corrupt.bak")
                return {}

    def update_meta(self, **kwargs):
        with self._lock:
            meta = self.load_meta()
            meta.update(kwargs)
            _atomic_write(self._meta_f, json.dumps(meta, indent=2))

    def touch_sync(self, block_count: Optional[int] = None):
        """Record the current UTC time as last_sync."""
        kw: dict = {"last_sync": datetime.now(timezone.utc).isoformat()}
        if block_count is not None:
            kw["block_count"] = block_count
        self.update_meta(**kw)


# ─────────────────────────────────────────────────────────────────
# PROJECT STORE
# ─────────────────────────────────────────────────────────────────

class ProjectStore:
    """
    Manages the collection of locally known TIA Portal projects.
    Projects are stored as sub-folders under a configurable root.
    """

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    # ── discovery ─────────────────────────────────────────────────

    def list(self) -> list[str]:
        """Return names of all locally known projects."""
        return sorted(d.name for d in self.root.iterdir() if d.is_dir())

    def exists(self, name: str) -> bool:
        return (self.root / name).is_dir()

    # ── access ────────────────────────────────────────────────────

    def get(self, name: str) -> Optional[Project]:
        """Return an existing Project, or None if unknown."""
        path = self.root / name
        return Project(name, path) if path.exists() else None

    def get_or_create(self, name: str) -> Project:
        """Return project by name, creating its folder if necessary."""
        return Project(name, self.root / name)

    # ── lifecycle ─────────────────────────────────────────────────

    def remove(self, name: str):
        """Delete a project and all its local data."""
        path = self.root / name
        if path.exists():
            shutil.rmtree(path)
            log.info("Project removed: %s", name)
        else:
            log.warning("Project not found locally: %s", name)
