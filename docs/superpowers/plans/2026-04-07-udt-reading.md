# UDT Reading Support — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make UDTs first-class citizens in the TIA MCP server — readable, indexed, searchable, and pulled alongside blocks.

**Architecture:** Mirror the existing block pipeline (export XML → preprocess → cache SCL) for UDTs. Add `export_type()` to portal, `parse_udt_xml()` to preprocessor, `read_udt()` to TIA facade, and `tia_read_udt` MCP tool. Extend `sync()`, `read_all()`, `index()`, and `delete()` to include UDTs.

**Tech Stack:** Python, pythonnet (Siemens Openness API), xml.etree.ElementTree

---

### Task 1: Add `TIATypeNotFoundError` exception

**Files:**
- Modify: `libs/tia_tool/exceptions.py:30`

- [ ] **Step 1: Add the exception class**

Add after `TIABlockNotFoundError` (line 30):

```python
class TIATypeNotFoundError(TIAError):
    """The requested UDT (PLC data type) does not exist in the PLC software."""
```

- [ ] **Step 2: Export from `__init__`**

Add `TIATypeNotFoundError` to the import in `libs/tia_tool/core/portal.py` line 25-28:

```python
from tia_tool.exceptions import (
    TIAConnectionError, TIAProjectError,
    TIADeviceNotFoundError, TIABlockNotFoundError, TIATypeNotFoundError,
    TIAImportError,
)
```

- [ ] **Step 3: Commit**

```bash
git add libs/tia_tool/exceptions.py libs/tia_tool/core/portal.py
git commit -m "feat: add TIATypeNotFoundError exception for UDT operations"
```

---

### Task 2: Add `export_type()`, `_find_type()`, and `delete_type()` to Portal

**Files:**
- Modify: `libs/tia_tool/core/portal.py:489-501`

- [ ] **Step 1: Add `_find_type()` method**

Add after `_collect_types()` (after line 501):

```python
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
```

- [ ] **Step 2: Add `export_type()` method**

Add after `_find_type()`:

```python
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
```

- [ ] **Step 3: Add `delete_type()` method**

Add after `export_type()`:

```python
def delete_type(self, type_name: str, device_name: str = None) -> bool:
    """Delete a UDT from TIA Portal."""
    plc_sw = self._get_plc_software(device_name)
    udt = self._find_type(plc_sw.TypeGroup, type_name)
    if udt is None:
        raise TIATypeNotFoundError(f"UDT '{type_name}' not found.")
    udt.Delete()
    log.info(f"Deleted UDT: {type_name}")
    return True
```

- [ ] **Step 4: Commit**

```bash
git add libs/tia_tool/core/portal.py
git commit -m "feat: add export_type, _find_type, delete_type to Portal"
```

---

### Task 3: Add `parse_udt_xml()` to preprocessor

**Files:**
- Modify: `libs/tia_tool/core/preprocessor.py`

- [ ] **Step 1: Add `UdtInfo` dataclass**

Add after the `BlockInfo` dataclass (after line 38):

```python
@dataclass
class UdtInfo:
    """Structured representation of one TIA Portal UDT."""
    name: str
    scl:  str
```

- [ ] **Step 2: Add `_build_member_line()` helper**

Add after `_extract_interface()` (after line 159):

```python
def _udt_member_line(member: ET.Element, indent: int = 4) -> str:
    """Convert one XML <Member> element to an SCL struct member line."""
    name = member.get("Name", "")
    datatype = member.get("Datatype", "")
    # XML uses &quot; for UDT references — they arrive as literal quotes
    # e.g. Datatype='"User_data_type_2"' → already quoted
    # Names with spaces need quoting
    if " " in name and not name.startswith('"'):
        name = f'"{name}"'
    prefix = " " * indent
    return f"{prefix}{name} : {datatype};"
```

- [ ] **Step 3: Add `_collect_udt_members()` helper**

Add after `_udt_member_line()`:

```python
def _collect_udt_members(section: ET.Element, indent: int = 4) -> list[str]:
    """Recursively collect member lines from a UDT Section element."""
    lines: list[str] = []
    for member in section.findall(f"{{{_IFACE_NS}}}Member"):
        lines.append(_udt_member_line(member, indent))
    return lines
```

- [ ] **Step 4: Add `parse_udt_xml()` function**

Add after `_collect_udt_members()`:

```python
def parse_udt_xml(xml_path: str | Path) -> Optional[UdtInfo]:
    """
    Parse one TIA Portal UDT XML export and return a UdtInfo.
    Returns None if the file contains no recognisable UDT.
    """
    tree = ET.parse(str(xml_path))
    root = tree.getroot()

    udt_elem = None
    for child in root:
        loc = _local(child.tag)
        if loc.startswith("SW.Types."):
            udt_elem = child
            break
    if udt_elem is None:
        return None

    attr = udt_elem.find("AttributeList")
    if attr is None:
        return None

    name_el = attr.find("Name")
    name = name_el.text if (name_el is not None and name_el.text) else Path(xml_path).stem

    # Extract members from Interface/Sections/Section
    iface = attr.find("Interface")
    members: list[str] = []
    if iface is not None:
        sections = iface.find(f"{{{_IFACE_NS}}}Sections")
        if sections is not None:
            for section in sections.findall(f"{{{_IFACE_NS}}}Section"):
                members.extend(_collect_udt_members(section))

    # Extract comment
    comment = ""
    comment_elem = udt_elem.find(
        f".//MultilingualText[@CompositionName='Comment']"
        f"//MultilingualTextItem/AttributeList/Text"
    )
    if comment_elem is not None and comment_elem.text:
        comment = comment_elem.text.strip()

    # Build SCL
    lines: list[str] = []
    if comment:
        lines.append(f"// {comment}")
    lines.append(f'TYPE "{name}"')
    lines.append("VERSION : 0.1")
    lines.append("  STRUCT")
    lines.extend(members)
    lines.append("  END_STRUCT;")
    lines.append("END_TYPE")

    return UdtInfo(name=name, scl="\n".join(lines))
```

- [ ] **Step 5: Update `process_folder()` to handle UDT XML files**

Modify `process_folder()` (lines 231-253) — add UDT detection in the loop. Replace the function body:

```python
def process_folder(xml_dir: str | Path, scl_dir: str | Path) -> list[BlockInfo]:
    """
    Process every .xml file in xml_dir and write .scl files to scl_dir.
    Returns the list of successfully parsed BlockInfos.
    Handles both blocks (SW.Blocks.*) and UDTs (SW.Types.*).
    """
    xml_dir = Path(xml_dir)
    scl_dir = Path(scl_dir)
    scl_dir.mkdir(parents=True, exist_ok=True)

    results: list[BlockInfo] = []
    for xml_file in sorted(xml_dir.glob("*.xml")):
        try:
            info = parse_xml(xml_file)
            if info is not None:
                safe = _safe_name(info.name)
                (scl_dir / f"{safe}.scl").write_text(to_scl(info), encoding="utf-8")
                results.append(info)
                log.debug("Processed block: %s", info.name)
                continue
            # Try as UDT
            udt = parse_udt_xml(xml_file)
            if udt is not None:
                safe = _safe_name(udt.name)
                (scl_dir / f"{safe}.scl").write_text(udt.scl, encoding="utf-8")
                log.debug("Processed UDT: %s", udt.name)
                continue
            log.debug("No block or UDT found in %s", xml_file.name)
        except Exception as exc:
            log.warning("Failed to process %s: %s", xml_file.name, exc)
    return results
```

- [ ] **Step 6: Commit**

```bash
git add libs/tia_tool/core/preprocessor.py
git commit -m "feat: add parse_udt_xml and UdtInfo to preprocessor"
```

---

### Task 4: Add `read_udt()` and `_pull_type()` to TIA facade

**Files:**
- Modify: `libs/tia_tool/tia.py`

- [ ] **Step 1: Add `_process_udt_xml()` method**

Add after `_process_xml()` (after line 185):

```python
def _process_udt_xml(self, proj: Project, type_name: str,
                     group: str = None) -> str:
    """Parse UDT XML, cache SCL, update index, return SCL text."""
    from tia_tool.core.preprocessor import parse_udt_xml
    info = parse_udt_xml(proj.xml_path(type_name))
    if info is None:
        raise RuntimeError(f"Could not parse UDT XML for '{type_name}'.")
    proj.save_scl(type_name, info.scl)
    entry = {
        "name":     info.name,
        "number":   "",
        "type":     "UDT",
        "language": "SCL",
        "group":    group or "root",
    }
    proj.upsert_index(entry)
    return info.scl
```

- [ ] **Step 2: Add `_pull_type()` method**

Add after `_process_udt_xml()`:

```python
def _pull_type(self, proj: Project, type_name: str,
               group: str = None) -> str:
    """Export a UDT from TIA Portal, preprocess, cache, return SCL."""
    xml_path_obj = proj.xml_path(type_name)
    if xml_path_obj.exists():
        xml_path_obj.unlink()
    self._portal().export_type(type_name, str(xml_path_obj))
    return self._process_udt_xml(proj, type_name, group=group or "root")
```

- [ ] **Step 3: Add `read_udt()` method**

Add after `read()` (after line 224):

```python
def read_udt(self, type_name: str, project: str = None) -> str:
    """
    Return SCL text for one UDT.
    Pulls fresh from TIA Portal first, falls back to local XML cache.
    """
    proj = self._resolve_project(project)
    try:
        self._pull_type(proj, type_name)
    except Exception as exc:
        log.warning("Pull skipped for UDT '%s': %s", type_name, exc)
    if proj.has_xml(type_name):
        return self._process_udt_xml(proj, type_name)
    raise RuntimeError(
        f"UDT '{type_name}' not found in TIA Portal (project "
        f"'{proj.name}' may not be open) and no local XML cache exists."
    )
```

- [ ] **Step 4: Commit**

```bash
git add libs/tia_tool/tia.py
git commit -m "feat: add read_udt, _pull_type, _process_udt_xml to TIA facade"
```

---

### Task 5: Extend `sync()`, `read_all()`, and `index()` to include UDTs

**Files:**
- Modify: `libs/tia_tool/tia.py`

- [ ] **Step 1: Extend `sync()` to pull UDTs**

In the `sync()` method (line 705), after the block sync loop (after line 739), add UDT sync before `proj.touch_sync()`:

```python
        # ── Sync UDTs ─────────────────────────────────────────────
        try:
            types = self._portal().get_types()
        except Exception as exc:
            log.warning("sync() — cannot get UDT list: %s", exc)
            types = []

        skipped_types = []
        for type_name in types:
            try:
                self._pull_type(proj, type_name)
            except Exception as exc:
                skipped_types.append(type_name)
                log.warning("Sync skipped UDT %s: %s", type_name, exc)

        proj.touch_sync(block_count=len(blocks) - len(skipped))
        log.info(
            "Full sync done for '%s': %d blocks (%d skipped), %d UDTs (%d skipped).",
            proj.name, len(blocks), len(skipped),
            len(types), len(skipped_types),
        )
```

Remove the existing `proj.touch_sync()` and `log.info()` lines (735-739) since the new code replaces them.

- [ ] **Step 2: Extend `read_all()` to include UDTs**

Modify `read_all()` (line 226). Replace the return statement on line 237:

```python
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
```

- [ ] **Step 3: Extend `_ensure_index()` to include UDTs from TIA Portal**

The current `_ensure_index()` triggers `sync()` when empty, and `sync()` now pulls UDTs. No change needed here — UDTs will appear in the index after sync.

However, `index()` currently only returns what's in `index.json`. If UDTs haven't been synced yet but TIA Portal is available, they won't show up. This is acceptable — the user needs to sync first, same as blocks.

No change needed.

- [ ] **Step 4: Add `read_udt` to the `_ACTIONS` dispatch table**

Add to `_ACTIONS` dict (line 783):

```python
"read_udt":    "read_udt",
```

- [ ] **Step 5: Commit**

```bash
git add libs/tia_tool/tia.py
git commit -m "feat: extend sync, read_all to include UDTs"
```

---

### Task 6: Extend `delete()` to handle UDTs

**Files:**
- Modify: `libs/tia_tool/tia.py`

- [ ] **Step 1: Modify `delete()` to check index type**

Replace the `delete()` method (lines 643-657):

```python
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
        return False

    proj.invalidate_scl(block_name)
    # Remove XML cache
    xml_path = proj.xml_path(block_name)
    if xml_path.exists():
        xml_path.unlink()
    # Remove from index
    if block_name in idx:
        del idx[block_name]
        proj.save_index(idx)
    log.info("Deleted: %s", block_name)
    return True
```

- [ ] **Step 2: Commit**

```bash
git add libs/tia_tool/tia.py
git commit -m "feat: extend delete to handle UDTs via index type check"
```

---

### Task 7: Extend `rebuild_index_from_disk()` to detect UDT XML

**Files:**
- Modify: `libs/tia_tool/core/project.py`

- [ ] **Step 1: Update the XML parsing pass in `rebuild_index_from_disk()`**

Modify lines 194-212 in `rebuild_index_from_disk()`. Replace the import and XML loop:

```python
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
```

- [ ] **Step 2: Commit**

```bash
git add libs/tia_tool/core/project.py
git commit -m "feat: extend rebuild_index_from_disk to detect UDT XML"
```

---

### Task 8: Add `tia_read_udt` MCP tool

**Files:**
- Modify: `tools/tia/read.py`

- [ ] **Step 1: Add the tool definition**

Add after `tia_search` (after line 71):

```python
    @mcp.tool(
        tags={"read", "udt"},
        annotations={"readOnlyHint": True, "destructiveHint": False},
    )
    def tia_read_udt(
        type_name: Annotated[str, "Exact UDT name in TIA Portal (e.g. 'User_data_type_1')"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Read one UDT (PLC data type) and return its SCL definition.

        Pulls fresh from TIA Portal if available, falls back to local XML cache.
        Returns the UDT in standard SCL format: TYPE ... STRUCT ... END_TYPE.
        """
        return get_tia().read_udt(type_name, project=project)
```

- [ ] **Step 2: Commit**

```bash
git add tools/tia/read.py
git commit -m "feat: add tia_read_udt MCP tool"
```

---

### Task 9: Live test with TIA Portal

**Files:** None (testing only)

- [ ] **Step 1: Restart the MCP server**

The MCP server needs to be restarted to pick up the new code. Ask the user to reconnect.

- [ ] **Step 2: Test `tia_index` — verify UDTs appear after sync**

```
tia_sync()
tia_index()
```

Expected: Index includes entries with `"type": "UDT"` for `User_data_type_1` and `User_data_type_2`.

- [ ] **Step 3: Test `tia_read_udt` — read individual UDTs**

```
tia_read_udt("User_data_type_1")
tia_read_udt("User_data_type_2")
```

Expected: Clean SCL text like:
```
TYPE "User_data_type_1"
VERSION : 0.1
  STRUCT
    hola : String;
    ciao : Word;
    "auf wieder sehen" : "User_data_type_2";
  END_STRUCT;
END_TYPE
```

- [ ] **Step 4: Test `tia_read_all` — verify UDTs included**

```
tia_read_all()
```

Expected: Dict includes both blocks and UDTs.

- [ ] **Step 5: Test `tia_search` — verify UDTs are searchable**

```
tia_search("hola")
```

Expected: Finds the match in `User_data_type_1`.

- [ ] **Step 6: Commit test results / cleanup**

Clean up the `explore_udt.py` script and `udt_exports/` directory:

```bash
rm explore_udt.py
rm -rf udt_exports/
git add -A
git commit -m "chore: clean up UDT exploration artifacts"
```
