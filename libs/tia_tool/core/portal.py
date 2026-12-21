"""
tia_tool.core.portal
====================
Low-level Siemens TIA Portal Openness API wrapper.
Connects to a running TIA Portal instance and exposes deterministic operations.

Contract
--------
All public methods raise:
  TIAConnectionError      — TIA Portal not running / attach failed
  TIAProjectError         — no project open in TIA Portal
  TIADeviceNotFoundError  — named device not present in project
  TIABlockNotFoundError   — named block not found in PLC software
"""

from __future__ import annotations

import sys
import os
import tempfile
import logging
from typing import Optional

from tia_tool.config import TIA_API_PATH, TIA_BIN_PATH, TIA_MASTER_SECRET
from tia_tool.exceptions import (
    TIAConnectionError, TIAProjectError,
    TIADeviceNotFoundError, TIABlockNotFoundError, TIATypeNotFoundError,
    TIAImportError,
)

# ── .NET runtime setup ─────────────────────────────────────────────
from pythonnet import load as _load_netfx
_load_netfx("netfx")

import clr  # noqa: E402

sys.path.append(TIA_API_PATH)
sys.path.append(TIA_BIN_PATH)

clr.AddReference("Siemens.Engineering.Contract")
clr.AddReference("Siemens.Engineering.Base")
clr.AddReference("Siemens.Engineering.Step7")

from Siemens.Engineering import TiaPortal as _TiaPortal, ExportOptions          # type: ignore
from Siemens.Engineering.Compiler import ICompilable                             # type: ignore
from Siemens.Engineering.HW import PlcAccessControlConfiguration                 # type: ignore
from Siemens.Engineering.HW.Features import (                                    # type: ignore
    SoftwareContainer, NetworkInterface, PlcMasterSecretConfigurator,
)
from Siemens.Engineering.Download import DownloadProvider                        # type: ignore
from System.Security import SecureString                                         # type: ignore
from System.IO import FileInfo                                                   # type: ignore

log = logging.getLogger(__name__)


class Portal:
    """
    Manages the connection and all operations on TIA Portal via Openness API.
    Auto-attaches to the first running TIA Portal instance on first use.

    When several TIA Portal instances are running, list_instances() enumerates
    them and select_instance(process_id) pins this session to one of them. The
    pinned PID survives re-attach (e.g. after a dropped session), so the
    session never silently drifts back to "first instance found".
    """

    def __init__(self):
        self._portal        = None
        self._project       = None
        self._attached_pid  = None   # PID this session is talking to
        self._preferred_pid = None   # PID pinned via select_instance()

    # ── instance discovery / selection ────────────────────────────

    @staticmethod
    def _process_info(proc) -> dict:
        """
        Describe one TiaPortalProcess. Every property is read defensively —
        the exposed member set differs between Openness contract versions,
        and a missing property must degrade to None, not kill enumeration.
        """
        info: dict = {"process_id": None, "project_name": None,
                      "project_path": None, "mode": None, "started": None,
                      "sessions": None}
        try:
            info["process_id"] = int(proc.Id)
        except Exception:
            pass
        try:
            path = proc.ProjectPath          # None when no project is open
            if path is not None:
                full = str(getattr(path, "FullName", path))
                info["project_path"] = full
                info["project_name"] = os.path.splitext(os.path.basename(full))[0]
        except Exception:
            pass
        try:
            info["mode"] = str(proc.Mode)    # WithUserInterface / Without...
        except Exception:
            pass
        try:
            info["started"] = str(proc.AcquisitionTime)
        except Exception:
            pass
        try:
            # Openness sessions already attached to this instance — a non-zero
            # count on an instance we did not attach means another client
            # (script, add-in) is holding it.
            info["sessions"] = len(list(proc.AttachedSessions))
        except Exception:
            pass
        return info

    def list_instances(self) -> list[dict]:
        """
        Enumerate every running TIA Portal instance without attaching to any.

        Each entry: {process_id, project_name, project_path, mode, started,
                     attached} — `attached` flags the instance this session is
        currently bound to.

        Note: the TiaPortalProcess wrappers are deliberately NOT disposed.
        Enumeration must never risk touching the user's running instances.
        """
        out: list[dict] = []
        for proc in _TiaPortal.GetProcesses():
            info = self._process_info(proc)
            info["attached"] = (info["process_id"] is not None
                                and info["process_id"] == self._attached_pid)
            out.append(info)
        out.sort(key=lambda i: (i["process_id"] is None, i["process_id"] or 0))
        return out

    def select_instance(self, process_id: Optional[int] = None) -> dict:
        """
        Pin this session to one TIA Portal instance and attach to it.

        process_id=None clears the pin and falls back to the first instance
        found. Returns the status dict of the newly attached instance.
        """
        self._preferred_pid = int(process_id) if process_id is not None else None
        self._release()
        if not self.attach(process_id=self._preferred_pid):
            raise TIAConnectionError("Cannot attach to TIA Portal. Is it running?")
        return self.status()

    def _release(self):
        """
        Drop the current Openness session.

        Dispose() on a portal obtained through Attach() closes only the API
        session — the TIA Portal application and its project stay open. Errors
        are swallowed: failing to release must never block a re-attach.
        """
        if self._portal is not None:
            try:
                self._portal.Dispose()
            except Exception as exc:
                log.debug("Portal dispose failed (ignored): %s", exc)
        self._portal       = None
        self._project      = None
        self._attached_pid = None

    # ── connection ────────────────────────────────────────────────

    def attach(self, process_id: Optional[int] = None) -> bool:
        """
        Attach to a running TIA Portal instance.

        process_id  explicit target PID.
        None        the PID pinned via select_instance(), else the first
                    instance found (legacy single-instance behavior).
        """
        target    = process_id if process_id is not None else self._preferred_pid
        processes = list(_TiaPortal.GetProcesses())
        if not processes:
            log.warning("No running TIA Portal found.")
            return False

        chosen = None
        if target is None:
            chosen = processes[0]
        else:
            for proc in processes:
                try:
                    if int(proc.Id) == int(target):
                        chosen = proc
                        break
                except Exception:
                    continue
            if chosen is None:
                # Explicit failure — silently falling back to another instance
                # would write blocks into the wrong project.
                available = [i["process_id"] for i in self.list_instances()]
                raise TIAConnectionError(
                    f"No running TIA Portal with process_id {target}. "
                    f"Running instances: {available}."
                )

        self._portal = chosen.Attach()
        if self._portal is None:
            log.error("Attach failed.")
            return False
        try:
            self._attached_pid = int(chosen.Id)
        except Exception:
            self._attached_pid = None
        log.info("Attached to TIA Portal (pid=%s).", self._attached_pid)
        self._load_project()
        return True

    def _ensure_connected(self):
        if self._portal is None:
            if not self.attach():
                raise TIAConnectionError("Cannot attach to TIA Portal. Is it running?")

    def _load_project(self):
        if self._portal and self._portal.Projects.Count > 0:
            self._project = self._portal.Projects[0]
            log.info(f"Project loaded: {self._project.Name}")
        else:
            self._project = None

    def _ensure_project(self):
        self._ensure_connected()
        if self._project is None:
            raise TIAProjectError("No project open in TIA Portal.")

    # ── device / CPU helpers ──────────────────────────────────────

    def _get_device(self, device_name: str = None):
        self._ensure_project()
        for device in self._project.Devices:
            if device_name is None or device.Name == device_name:
                return device
        raise TIADeviceNotFoundError(
            f"Device '{device_name}' not found." if device_name else "No devices in project."
        )

    def _get_cpu(self, device=None, device_name: str = None):
        if device is None:
            device = self._get_device(device_name)
        for item in device.DeviceItems:
            if str(item.Classification) == "CPU":
                return item
        raise TIADeviceNotFoundError(f"No CPU found in device '{device.Name}'.")

    def _get_plc_software(self, device_name: str = None):
        cpu = self._get_cpu(device_name=device_name)
        sw  = cpu.GetService[SoftwareContainer]()
        if sw and sw.Software:
            return sw.Software
        raise TIADeviceNotFoundError("No PLC software found on CPU.")

    def _import_source(self, scl_code: str, plc_sw) -> dict:
        """
        Import SCL source via ExternalSources and return a result dict.

        Returns
        -------
        {state, errors, warnings, messages}

        Raises
        ------
        TIAImportError  if ErrorCount > 0 (carries structured messages)
        """
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".scl", delete=False, encoding="utf-8"
        )
        summary: dict = {"state": "Error", "errors": -1, "warnings": 0, "messages": []}
        try:
            tmp.write(scl_code)
            tmp.close()
            ext = plc_sw.ExternalSourceGroup.ExternalSources.CreateFromFile(
                os.path.basename(tmp.name), tmp.name
            )
            gen_exc = None
            try:
                result = ext.GenerateBlocksFromSource()
                if result is None:
                    # Some TIA Portal versions return None on success
                    summary = {"state": "Success", "errors": 0, "warnings": 0, "messages": []}
                else:
                    messages = self._collect_messages(result.Messages)
                    summary  = {
                        "state":    str(result.State),
                        "errors":   result.ErrorCount,
                        "warnings": result.WarningCount,
                        "messages": messages,
                    }
            except Exception as exc:
                # TIA Portal threw instead of returning a result with errors
                gen_exc = exc
                summary = {
                    "state":    "Error",
                    "errors":   1,
                    "warnings": 0,
                    "messages": [{"state": "Error", "path": "",
                                  "description": str(exc), "indent": 0}],
                }
            finally:
                try:
                    ext.Delete()
                except Exception:
                    pass
            if summary["errors"] > 0:
                raise TIAImportError(
                    str(gen_exc) if gen_exc else
                    f"Import failed: {summary['errors']} error(s), "
                    f"{summary['warnings']} warning(s)",
                    errors=summary["errors"],
                    warnings=summary["warnings"],
                    messages=summary["messages"],
                )
            return summary
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)

    def _make_secure_string(self, text: str) -> SecureString:
        ss = SecureString()
        for c in text:
            ss.AppendChar(c)
        return ss

    def _collect_messages(self, msgs, result=None, indent=0):
        if result is None:
            result = []
        for m in msgs:
            result.append({
                "state":       str(m.State),
                "path":        str(m.Path) if m.Path else "",
                "description": m.Description or "",
                "indent":      indent,
            })
            if m.Messages:
                self._collect_messages(m.Messages, result, indent + 1)
        return result

    # ── status ────────────────────────────────────────────────────

    def status(self) -> dict:
        """Return connection and project status.

        `process_id` identifies WHICH instance is attached — essential when
        more than one TIA Portal is running. `instances` is the total count,
        so a caller can tell "1 of 2" from "1 of 1" without a second call.
        """
        self._ensure_connected()
        info: dict = {"connected": True, "process_id": self._attached_pid,
                      "pinned": self._preferred_pid is not None,
                      "instances": 0, "project": None, "devices": []}
        try:
            info["instances"] = len(list(_TiaPortal.GetProcesses()))
        except Exception:
            pass
        if self._project:
            info["project"] = {
                "name": self._project.Name,
                "path": str(self._project.Path),
            }
            info["devices"] = [d.Name for d in self._project.Devices]
        return info

    # ── hardware ─────────────────────────────────────────────────

    def create_device(self, name: str, order_number: str, version: str = None) -> str:
        self._ensure_project()
        type_id = f"OrderNumber:{order_number}"
        if version:
            type_id += f"/{version}"
        device = self._project.Devices.CreateWithItem(type_id, name, name)
        log.info(f"Device created: {device.Name}")
        return device.Name

    def set_ip(self, ip: str, subnet: str = "255.255.255.0", device_name: str = None):
        cpu = self._get_cpu(device_name=device_name)
        for sub in cpu.DeviceItems:
            ni = sub.GetService[NetworkInterface]()
            if ni:
                for node in ni.Nodes:
                    node.SetAttribute("Address", ip)
                    node.SetAttribute("SubnetMask", subnet)
                    log.info(f"IP set: {ip}/{subnet}")
                    return
        raise ValueError("PROFINET interface not found on CPU.")

    def plug_module(self, order_number: str, slot: int, name: str,
                    version: str = "V0.0", device_name: str = None) -> str:
        device = self._get_device(device_name)
        rack   = device.DeviceItems[0]
        module = rack.PlugNew(f"OrderNumber:{order_number}/{version}", name, slot)
        log.info(f"Module plugged: {module.Name} at slot {slot}")
        return module.Name

    def get_hardware(self, device_name: str = None) -> list[dict]:
        device = self._get_device(device_name)
        items  = []
        for item in device.DeviceItems:
            entry = {
                "name":           item.Name,
                "classification": str(item.Classification),
                "position":       None,
                "type":           None,
                "ip":             None,
                "subitems":       [],
            }
            try: entry["position"] = item.GetAttribute("PositionNumber")
            except: pass
            try: entry["type"] = str(item.GetAttribute("TypeIdentifier"))
            except: pass
            for sub in item.DeviceItems:
                sub_e = {"name": sub.Name}
                try: sub_e["type"] = str(sub.GetAttribute("TypeIdentifier"))
                except: pass
                ni = sub.GetService[NetworkInterface]()
                if ni:
                    for node in ni.Nodes:
                        entry["ip"] = node.GetAttribute("Address")
                entry["subitems"].append(sub_e)
            items.append(entry)
        return items

    # ── security ─────────────────────────────────────────────────

    def disable_security(self, device_name: str = None, password: str = None):
        cpu = self._get_cpu(device_name=device_name)
        cpu.SetAttribute("PlcAccessControlConfiguration", PlcAccessControlConfiguration.Disabled)
        configurator = cpu.GetService[PlcMasterSecretConfigurator]()
        if configurator:
            if str(configurator.MasterSecretConfiguration) == "WithoutPassword":
                pwd = password or TIA_MASTER_SECRET
                if not pwd:
                    raise ValueError(
                        "No master secret provided. Pass password=... or set the "
                        "TIA_MASTER_SECRET environment variable (see .env.example)."
                    )
                configurator.Protect(self._make_secure_string(pwd))
                log.info("Master secret set.")
            else:
                log.info("Master secret already configured.")

    # ── blocks ───────────────────────────────────────────────────

    def import_scl(self, scl_code: str, device_name: str = None) -> dict:
        """
        Import an SCL block (FC/FB/OB/DB) from a source string.

        Returns {state, errors, warnings, messages}.
        Raises TIAImportError if TIA Portal reports compiler errors.
        """
        plc_sw = self._get_plc_software(device_name)
        result = self._import_source(scl_code, plc_sw)
        log.info("SCL block imported (W:%d).", result["warnings"])
        return result

    def import_udt(self, scl_code: str, device_name: str = None) -> dict:
        """
        Import a UDT from an SCL source string.

        Returns {state, errors, warnings, messages}.
        Raises TIAImportError if TIA Portal reports compiler errors.
        """
        plc_sw = self._get_plc_software(device_name)
        result = self._import_source(scl_code, plc_sw)
        log.info("UDT imported (W:%d).", result["warnings"])
        return result

    def create_group(self, group_path: str, device_name: str = None) -> str:
        """Explicitly create ONE new group at the end of an existing path.

        'Parent/Sub/NewGroup': every segment except the last must already
        exist (longest-prefix matched, literal-'/' aware); only the final
        segment is created. This is the ONLY code path that creates groups.
        """
        plc_sw = self._get_plc_software(device_name)
        path = (group_path or "").strip("/")
        if not path:
            raise ValueError("Empty group path.")
        parent, remaining = self._resolve_group_prefix(plc_sw.BlockGroup, path)
        if remaining == "":
            log.info("Group already exists: %s", path)
            return f"Group already exists: {path}"
        if "/" in remaining:
            raise TIABlockNotFoundError(
                f"Cannot create '{path}': parent path is missing (unmatched: "
                f"'{remaining}'). Create parent groups one at a time — or, if "
                f"you want a literal '/' inside one group name, create it in "
                f"the TIA GUI."
            )
        group = parent.Groups.Create(remaining)
        log.info("Group created: %s (under path '%s')", group.Name, path)
        return f"Group created: {path}"

    def get_blocks(self, device_name: str = None) -> list[dict]:
        plc_sw = self._get_plc_software(device_name)
        blocks: list = []
        self._collect_blocks(plc_sw.BlockGroup, blocks)
        return blocks

    @staticmethod
    def _system_groups(group) -> list:
        """System block groups hanging off this group (Program resources area).

        Only the root PlcBlockSystemGroup exposes SystemBlockGroups; everywhere
        else this returns []. getattr-based so it degrades gracefully on
        Openness versions without the property.
        """
        try:
            comp = getattr(group, "SystemBlockGroups", None)
            return list(comp) if comp is not None else []
        except Exception:
            return []

    def _collect_blocks(self, group, blocks: list, path: str = "",
                        system: bool = False):
        for block in group.Blocks:
            lang = num = ""
            try: lang = str(block.GetAttribute("ProgrammingLanguage"))
            except: pass
            try: num = block.GetAttribute("Number")
            except: pass
            entry = {
                "name":     block.Name,
                "number":   num,
                "type":     type(block).__name__,
                "language": lang,
                "group":    path or "root",
            }
            if system:
                entry["system"] = True
            blocks.append(entry)
        for sub in group.Groups:
            sub_path = f"{path}/{sub.Name}" if path else sub.Name
            self._collect_blocks(sub, blocks, sub_path, system=system)
        for sub in self._system_groups(group):
            sub_path = f"{path}/{sub.Name}" if path else sub.Name
            self._collect_blocks(sub, blocks, sub_path, system=True)

    def export_block(self, block_name: str, export_path: str,
                     device_name: str = None) -> bool:
        """Export a block to an XML file. Returns True on success."""
        plc_sw = self._get_plc_software(device_name)
        block  = self._find_block(plc_sw.BlockGroup, block_name)
        if block is None:
            # Diagnostic: collect all known block names for the error message
            all_names = self._collect_all_block_names(plc_sw.BlockGroup)
            # Check for near-matches (case, whitespace, encoding)
            near = [n for n in all_names if block_name.lower() in n.lower()
                    or n.lower() in block_name.lower()]
            raise TIABlockNotFoundError(
                f"Block '{block_name}' does not exist in the open project. "
                f"Near matches: {near or 'none'}. "
                f"({len(all_names)} blocks total.)"
            )
        try:
            block.Export(FileInfo(export_path), ExportOptions.WithDefaults)
        except Exception as exc:
            raise TIABlockNotFoundError(
                f"Block '{block_name}' found but Export() failed: {exc}"
            ) from exc
        log.info(f"Exported: {block_name} -> {export_path}")
        return True

    def delete_block(self, block_name: str, device_name: str = None) -> bool:
        plc_sw = self._get_plc_software(device_name)
        # Search the user tree only — system blocks (Program resources) are
        # TIA-managed and must stay read-only through the MCP.
        block  = self._find_block(plc_sw.BlockGroup, block_name,
                                  include_system=False)
        if block is None:
            if self._find_block(plc_sw.BlockGroup, block_name) is not None:
                raise TIABlockNotFoundError(
                    f"Block '{block_name}' is a system block (System blocks / "
                    f"Program resources) — read-only via MCP, not deletable."
                )
            raise TIABlockNotFoundError(f"Block '{block_name}' not found.")
        block.Delete()
        log.info(f"Deleted: {block_name}")
        return True

    def _find_block(self, group, name: str, include_system: bool = True):
        for block in group.Blocks:
            if block.Name == name:
                return block
        for sub in group.Groups:
            result = self._find_block(sub, name, include_system)
            if result:
                return result
        if include_system:
            for sub in self._system_groups(group):
                result = self._find_block(sub, name, include_system)
                if result:
                    return result
        return None

    def _collect_all_block_names(self, group) -> list[str]:
        """Collect all block names recursively (diagnostic helper)."""
        names = []
        for block in group.Blocks:
            names.append(block.Name)
        for sub in group.Groups:
            names.extend(self._collect_all_block_names(sub))
        for sub in self._system_groups(group):
            names.extend(self._collect_all_block_names(sub))
        return names

    def _find_block_group(self, group, name: str, path: str = "") -> Optional[str]:
        """Return the group path for a named block, or None if not found."""
        for block in group.Blocks:
            if block.Name == name:
                return path or "root"
        for sub in group.Groups:
            sub_path = f"{path}/{sub.Name}" if path else sub.Name
            result = self._find_block_group(sub, name, sub_path)
            if result is not None:
                return result
        for sub in self._system_groups(group):
            sub_path = f"{path}/{sub.Name}" if path else sub.Name
            result = self._find_block_group(sub, name, sub_path)
            if result is not None:
                return result
        return None

    def get_block_group(self, block_name: str, device_name: str = None) -> str:
        """Return the group path of a block (e.g. 'Modbus/Drivers' or 'root')."""
        plc_sw = self._get_plc_software(device_name)
        return self._find_block_group(plc_sw.BlockGroup, block_name) or "root"

    def _resolve_group_prefix(self, root_group, path: str):
        """Walk the deepest existing-group prefix of `path`.

        Returns (group, remaining): `remaining` is the unmatched tail ("" if
        the whole path resolved). Group names containing a literal '/' are
        handled by longest-name matching at each level, so 'Comm/Modbus TCP/IP'
        prefers an existing child literally named 'Modbus TCP/IP' over
        'Modbus TCP' + nested 'IP'.
        """
        current = root_group
        remaining = (path or "").strip("/")
        while remaining:
            candidates = []
            for g in current.Groups:
                if remaining == g.Name:
                    candidates.append((g, ""))
                elif remaining.startswith(g.Name + "/"):
                    candidates.append((g, remaining[len(g.Name) + 1:]))
            if not candidates:
                break
            current, remaining = max(candidates, key=lambda c: len(c[0].Name))
        return current, remaining

    def _resolve_group(self, root_group, path: str):
        """Resolve a group path against EXISTING groups only — never creates.

        The old behavior (split on '/' and create every missing segment)
        silently spawned duplicate groups and could never target groups whose
        name contains a literal '/'.
        """
        if not path or path == "root":
            return root_group
        group, remaining = self._resolve_group_prefix(root_group, path)
        if remaining:
            try:
                names = [g.Name for g in group.Groups]
            except Exception:
                names = []
            raise TIABlockNotFoundError(
                f"Group path '{path}' does not exist (unmatched part: "
                f"'{remaining}'). Existing groups at that level: {names}. "
                f"Groups are never auto-created — use tia_create_group or the "
                f"TIA GUI first."
            )
        return group

    def move_block_to_group(self, block_name: str, group_path: str,
                             device_name: str = None):
        """
        Move a compiled block to the specified group path (creates groups as needed).
        group_path="root" is a no-op.

        Mechanism: PlcBlock.MoveTo() is not in the Openness API.
        Instead: export to XML → delete from current group → import into target group.
        The block MUST be consistent (compiled) before calling this.
        """
        if not group_path or group_path == "root":
            return
        plc_sw = self._get_plc_software(device_name)
        block  = self._find_block(plc_sw.BlockGroup, block_name)
        if block is None:
            raise TIABlockNotFoundError(f"Block '{block_name}' not found.")
        # Resolve BEFORE export/delete — a bad path must fail while the block
        # is still untouched in its current group.
        target = self._resolve_group(plc_sw.BlockGroup, group_path)

        from Siemens.Engineering import ImportOptions  # type: ignore
        tmp_path = tempfile.mktemp(suffix=".xml")
        try:
            block.Export(FileInfo(tmp_path), ExportOptions.WithDefaults)
            block.Delete()
            try:
                target.Blocks.Import(FileInfo(tmp_path), ImportOptions.Override)
            except Exception as import_exc:
                # Re-import into root so the block is not lost
                log.error("Import into group '%s' failed, re-importing to root: %s",
                          group_path, import_exc)
                plc_sw.BlockGroup.Blocks.Import(
                    FileInfo(tmp_path), ImportOptions.Override
                )
                raise
            log.info("Moved '%s' -> group '%s'", block_name, group_path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    # ── types / tags ─────────────────────────────────────────────

    def get_types(self, device_name: str = None) -> list[str]:
        plc_sw = self._get_plc_software(device_name)
        types: list = []
        self._collect_types(plc_sw.TypeGroup, types)
        return types

    def _collect_types(self, group, types: list):
        for t in group.Types:
            types.append(t.Name)
        for sub in group.Groups:
            self._collect_types(sub, types)

    def _find_type(self, group, name: str):
        """Recursively search TypeGroup for a UDT by name."""
        for t in group.Types:
            if t.Name == name:
                return t
        for sub in group.Groups:
            result = self._find_type(sub, name)
            if result:
                return result
        return None

    def export_type(self, type_name: str, export_path: str,
                    device_name: str = None) -> bool:
        """Export a UDT to an XML file. Returns True on success."""
        plc_sw = self._get_plc_software(device_name)
        udt = self._find_type(plc_sw.TypeGroup, type_name)
        if udt is None:
            all_names = self.get_types(device_name)
            near = [n for n in all_names if type_name.lower() in n.lower()
                    or n.lower() in type_name.lower()]
            raise TIATypeNotFoundError(
                f"UDT '{type_name}' not found. "
                f"Near matches: {near or 'none'}. "
                f"All UDTs: {all_names}"
            )
        try:
            udt.Export(FileInfo(export_path), ExportOptions.WithDefaults)
        except Exception as exc:
            raise TIATypeNotFoundError(
                f"UDT '{type_name}' found but Export() failed: {exc}"
            ) from exc
        log.info(f"Exported UDT: {type_name} -> {export_path}")
        return True

    def delete_type(self, type_name: str, device_name: str = None) -> bool:
        """Delete a UDT from TIA Portal."""
        plc_sw = self._get_plc_software(device_name)
        udt = self._find_type(plc_sw.TypeGroup, type_name)
        if udt is None:
            raise TIATypeNotFoundError(f"UDT '{type_name}' not found.")
        udt.Delete()
        log.info(f"Deleted UDT: {type_name}")
        return True

    @staticmethod
    def _ml_text(mlt) -> str:
        """Extract text from a MultilingualText (en-* preferred, else first)."""
        if mlt is None:
            return ""
        best = ""
        try:
            for item in mlt.Items:
                try:
                    text = item.Text or ""
                    culture = str(item.Language.Culture.Name)
                except Exception:
                    continue
                if text and not best:
                    best = text
                if text and culture.lower().startswith("en"):
                    return text
        except Exception:
            pass
        return best

    @staticmethod
    def _set_ml_text(mlt, text: str):
        """Set the same text for every project language of a MultilingualText."""
        for item in mlt.Items:
            item.Text = text

    def get_tags(self, device_name: str = None, table: str = None) -> list[dict]:
        plc_sw = self._get_plc_software(device_name)
        tags: list = []
        self._collect_tags(plc_sw.TagTableGroup, tags, table_filter=table)
        return tags

    def _collect_tags(self, group, tags: list, table_filter: str = None):
        """Recursively collect tags (and user constants) from all tag tables."""
        for table in group.TagTables:
            if table_filter and table.Name != table_filter:
                continue
            for tag in table.Tags:
                entry = {
                    "name":     tag.Name,
                    "datatype": str(tag.DataTypeName),
                    "address":  str(tag.LogicalAddress),
                    "table":    table.Name,
                }
                comment = self._ml_text(getattr(tag, "Comment", None))
                if comment:
                    entry["comment"] = comment
                tags.append(entry)
            try:
                constants = list(getattr(table, "UserConstants", []) or [])
            except Exception:
                constants = []
            for c in constants:
                entry = {
                    "name":     c.Name,
                    "datatype": str(c.DataTypeName),
                    "value":    str(getattr(c, "Value", "")),
                    "table":    table.Name,
                    "kind":     "constant",
                }
                comment = self._ml_text(getattr(c, "Comment", None))
                if comment:
                    entry["comment"] = comment
                tags.append(entry)
        for sub in group.Groups:
            self._collect_tags(sub, tags, table_filter)

    # ── tag / tag-table write layer ──────────────────────────────

    def _find_tag_table(self, group, name: str):
        for table in group.TagTables:
            if table.Name == name:
                return table
        for sub in group.Groups:
            result = self._find_tag_table(sub, name)
            if result is not None:
                return result
        return None

    def write_tags(self, table_name: str, tags: list[dict],
                   create_table: bool = True, device_name: str = None) -> dict:
        """Upsert tags into a tag table (created on demand).

        Each spec: {name, datatype?, address?, comment?}. Existing tags are
        updated field-by-field; missing tags are created.
        Returns {tag_name: "ok" | "error: ..."}.
        """
        plc_sw = self._get_plc_software(device_name)
        table = self._find_tag_table(plc_sw.TagTableGroup, table_name)
        if table is None:
            if not create_table:
                raise TIABlockNotFoundError(f"Tag table '{table_name}' not found.")
            table = plc_sw.TagTableGroup.TagTables.Create(table_name)
            log.info("Tag table created: %s", table_name)
        results: dict = {}
        for spec in tags:
            name = spec.get("name", "")
            try:
                if not name:
                    raise ValueError("tag spec without 'name'")
                tag = next((t for t in table.Tags if t.Name == name), None)
                if tag is None:
                    tag = table.Tags.Create(name)
                if spec.get("datatype"):
                    tag.SetAttribute("DataTypeName", spec["datatype"])
                if spec.get("address"):
                    tag.SetAttribute("LogicalAddress", spec["address"])
                if spec.get("comment") is not None:
                    self._set_ml_text(tag.Comment, spec["comment"])
                results[name] = "ok"
                log.info("Tag upserted: %s [%s]", name, table_name)
            except Exception as exc:
                results[name or "?"] = f"error: {exc}"
                log.warning("write_tags('%s'/%s) failed: %s", table_name, name, exc)
        return results

    def delete_tags(self, table_name: str, names: list[str],
                    device_name: str = None) -> dict:
        """Delete named tags from a table. Returns {name: 'deleted'|'not found'}."""
        plc_sw = self._get_plc_software(device_name)
        table = self._find_tag_table(plc_sw.TagTableGroup, table_name)
        if table is None:
            raise TIABlockNotFoundError(f"Tag table '{table_name}' not found.")
        results: dict = {}
        for name in names:
            tag = next((t for t in table.Tags if t.Name == name), None)
            if tag is None:
                results[name] = "not found"
                continue
            tag.Delete()
            results[name] = "deleted"
            log.info("Tag deleted: %s [%s]", name, table_name)
        return results

    def delete_tag_table(self, table_name: str, device_name: str = None) -> bool:
        """Delete a whole tag table (TIA refuses on the default table)."""
        plc_sw = self._get_plc_software(device_name)
        table = self._find_tag_table(plc_sw.TagTableGroup, table_name)
        if table is None:
            raise TIABlockNotFoundError(f"Tag table '{table_name}' not found.")
        table.Delete()
        log.info("Tag table deleted: %s", table_name)
        return True

    # ── watch & force tables ─────────────────────────────────────

    _WF_ENTRY_ATTRS = ("Name", "Address", "DisplayFormat", "ModifyValue",
                       "ModifyIntention", "ForceValue", "ForceIntention",
                       "MonitorTrigger", "ModifyTrigger")

    def _wf_group(self, device_name: str = None):
        plc_sw = self._get_plc_software(device_name)
        group = getattr(plc_sw, "WatchAndForceTableGroup", None)
        if group is None:
            raise TIADeviceNotFoundError(
                "This Openness version exposes no WatchAndForceTableGroup."
            )
        return group

    def _wf_entry_dict(self, entry) -> dict:
        d: dict = {}
        for attr in self._WF_ENTRY_ATTRS:
            try:
                val = entry.GetAttribute(attr)
            except Exception:
                continue
            if val is not None and str(val) != "":
                key = attr[0].lower() + attr[1:]
                d[key] = str(val)
        return d

    def _collect_wf_tables(self, group, out: list, table_filter: str = None):
        for kind, comp_name in (("watch", "WatchTables"), ("force", "ForceTables")):
            try:
                tables = list(getattr(group, comp_name, []) or [])
            except Exception:
                tables = []
            for table in tables:
                if table_filter and table.Name != table_filter:
                    continue
                out.append({
                    "table":   table.Name,
                    "kind":    kind,
                    "entries": [self._wf_entry_dict(e) for e in table.Entries],
                })
        try:
            subs = list(getattr(group, "Groups", []) or [])
        except Exception:
            subs = []
        for sub in subs:
            self._collect_wf_tables(sub, out, table_filter)

    def get_watch_tables(self, device_name: str = None,
                         table: str = None) -> list[dict]:
        """Return every watch and force table with its entries."""
        out: list = []
        self._collect_wf_tables(self._wf_group(device_name), out, table)
        return out

    def _find_watch_table(self, group, name: str):
        for table in getattr(group, "WatchTables", []) or []:
            if table.Name == name:
                return table
        try:
            subs = list(getattr(group, "Groups", []) or [])
        except Exception:
            subs = []
        for sub in subs:
            result = self._find_watch_table(sub, name)
            if result is not None:
                return result
        return None

    def write_watch_table(self, table_name: str, entries: list[dict],
                          device_name: str = None) -> dict:
        """Create/replace a WATCH table with the given entries.

        Implemented via SimaticML import: the Openness object API in this
        contract version can only CREATE comment rows (PlcTableCommentEntry),
        so real watch entries must be authored as XML and imported with
        Override — which also gives clean replace semantics for free.
        Each spec: {name, display_format?, modify_value?}.
        Force tables are read-only via MCP (forcing is an online operation).
        """
        from xml.sax.saxutils import escape
        from Siemens.Engineering import ImportOptions  # type: ignore

        group = self._wf_group(device_name)
        parts = [
            '<?xml version="1.0" encoding="utf-8"?>',
            "<Document>",
            '  <Engineering version="V21" />',
            '  <SW.WatchAndForceTables.PlcWatchTable ID="0">',
            "    <AttributeList>",
            f"      <Name>{escape(table_name)}</Name>",
            "    </AttributeList>",
            "    <ObjectList>",
        ]
        uid = 1
        for spec in entries:
            name = spec.get("name")
            if not name:
                raise ValueError("watch entry spec without 'name'")
            parts.append(
                f'      <SW.WatchAndForceTables.PlcWatchTableEntry ID="{uid}" '
                f'CompositionName="Entries">'
            )
            parts.append("        <AttributeList>")
            # AttributeList must stay alphabetical (importer validates order).
            if spec.get("display_format"):
                parts.append(f"          <DisplayFormat>"
                             f"{escape(str(spec['display_format']))}</DisplayFormat>")
            if spec.get("modify_value") is not None:
                parts.append(f"          <ModifyValue>"
                             f"{escape(str(spec['modify_value']))}</ModifyValue>")
            parts.append(f"          <Name>{escape(name)}</Name>")
            parts.append("        </AttributeList>")
            parts.append("      </SW.WatchAndForceTables.PlcWatchTableEntry>")
            uid += 1
        parts += [
            "    </ObjectList>",
            "  </SW.WatchAndForceTables.PlcWatchTable>",
            "</Document>",
        ]
        xml_text = "\n".join(parts)

        fd, tmp_path = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml_text)
            group.WatchTables.Import(FileInfo(tmp_path), ImportOptions.Override)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        log.info("Watch table imported: %s (%d entries)", table_name, len(entries))
        return {"table": table_name, "entries": len(entries), "status": "imported"}

    def delete_watch_table(self, table_name: str,
                           device_name: str = None) -> bool:
        group = self._wf_group(device_name)
        table = self._find_watch_table(group, table_name)
        if table is None:
            raise TIABlockNotFoundError(f"Watch table '{table_name}' not found.")
        table.Delete()
        log.info("Watch table deleted: %s", table_name)
        return True

    # ── compile ──────────────────────────────────────────────────

    def compile(self, device_name: str = None) -> dict:
        device     = self._get_device(device_name)
        compilable = device.GetService[ICompilable]()
        if compilable is None:
            raise TIADeviceNotFoundError("Device does not support compilation.")
        result   = compilable.Compile()
        messages = self._collect_messages(result.Messages)
        summary  = {
            "state":    str(result.State),
            "errors":   result.ErrorCount,
            "warnings": result.WarningCount,
            "messages": messages,
        }
        log.info(f"Compile: {summary['state']} (E:{summary['errors']} W:{summary['warnings']})")
        return summary

    # ── full project read ────────────────────────────────────────

    def read_project(self) -> dict:
        """Read the full project structure (hardware, blocks, types, tags)."""
        self._ensure_project()
        result = {
            "project": self._project.Name,
            "path":    str(self._project.Path),
            "devices": [],
        }
        for device in self._project.Devices:
            dev_info = {
                "name":     device.Name,
                "hardware": self.get_hardware(device.Name),
                "blocks":   [],
                "types":    [],
                "tags":     [],
                "security": {},
            }
            try:
                cpu    = self._get_cpu(device)
                plc_sw = cpu.GetService[SoftwareContainer]().Software
                self._collect_blocks(plc_sw.BlockGroup, dev_info["blocks"])
                self._collect_types(plc_sw.TypeGroup,   dev_info["types"])
                for table in plc_sw.TagTableGroup.TagTables:
                    for tag in table.Tags:
                        dev_info["tags"].append({
                            "name":     tag.Name,
                            "datatype": str(tag.DataTypeName),
                            "address":  str(tag.LogicalAddress),
                            "table":    table.Name,
                        })
                dev_info["security"] = {
                    "access_control": str(cpu.GetAttribute("PlcAccessControlConfiguration")),
                }
            except Exception:
                pass
            result["devices"].append(dev_info)
        return result
