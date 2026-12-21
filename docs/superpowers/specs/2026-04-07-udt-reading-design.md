# UDT Reading Support for TIA MCP Server

**Date:** 2026-04-07  
**Status:** Approved  
**Goal:** Make UDTs first-class citizens in the TIA MCP server — readable, indexed, searchable, and pulled alongside blocks.

## Context

The TIA MCP server can write UDTs (`tia_write_udt`) but cannot read them. UDTs are invisible: not in the index, not searchable, not readable. This makes it impossible to validate data type usage when reviewing PLC code.

## Findings

- TIA Portal Openness API exposes `plc_sw.TypeGroup` with `.Types` and `.Groups` collections
- UDT type objects (class `PlcStruct`) support `.Export(FileInfo, ExportOptions.WithDefaults)` — same API as blocks
- Exported XML uses tag `SW.Types.PlcStruct` (parallel to `SW.Blocks.FC`, `SW.Blocks.FB`, etc.)
- XML structure contains `Member` elements with `Name` and `Datatype` attributes
- Nested UDT references appear as `Datatype="&quot;UDT_Name&quot;"`
- No embedded SCL source in UDT XML — SCL must be built from the Member tree

## SCL Text Format

UDTs will be represented in standard SCL syntax:

```scl
TYPE "User_data_type_1"
VERSION : 0.1
  STRUCT
    hola : String;
    ciao : Word;
    "auf wieder sehen" : "User_data_type_2";
  END_STRUCT;
END_TYPE
```

Rules:
- Member names with spaces are quoted: `"auf wieder sehen"`
- UDT-typed members use quoted type name: `"User_data_type_2"`
- Arrays render directly: `Array[0..9] of Int`, `Array[0..5] of "MyUDT"`
- Comments (if present in XML) render as `// comment` above the TYPE declaration
- This format is the same that `tia_write_udt` accepts, making the read/write cycle symmetric

## Architecture

### 1. Portal Layer (`portal.py`)

New methods mirroring the block equivalents:

| Method | Purpose |
|--------|---------|
| `export_type(type_name, export_path, device_name=None)` | Export UDT XML via `.Export()` |
| `_find_type(group, name)` | Recursive search through `TypeGroup.Types` and `.Groups` |
| `delete_type(type_name, device_name=None)` | Delete a UDT from TIA Portal |

No changes to `import_udt()` or `get_types()` — these already work.

### 2. Preprocessor (`preprocessor.py`)

New dataclass and function:

```python
@dataclass
class UdtInfo:
    name: str
    scl: str
```

`parse_udt_xml(xml_path) -> Optional[UdtInfo]`:
- Detects `SW.Types.PlcStruct` element in XML
- Extracts `Name` from `AttributeList/Name`
- Walks `Member` elements from `Interface/Sections/Section`
- Builds SCL text from the member tree
- Handles: simple types, quoted names, UDT references, arrays, nested structures

Kept separate from `parse_xml()` since the XML structure and return type differ.

### 3. Caching & Index (`tia.py`, `project.py`)

UDTs share the same `xml/` and `scl/` directories as blocks.

Index entries for UDTs:
```json
{"name": "User_data_type_1", "type": "UDT", "number": "", "language": "SCL", "group": "root"}
```

New methods in `tia.py`:
| Method | Purpose |
|--------|---------|
| `read_udt(type_name, project=None)` | Pull + preprocess + cache + return SCL |
| `_pull_type(proj, type_name)` | Export UDT XML from TIA Portal |

Extended methods:
| Method | Change |
|--------|--------|
| `sync()` | Also pulls all UDTs |
| `read_all()` | Includes UDTs in output dict |
| `index()` | Merges UDT entries into the index |

`project.py` — `rebuild_index_from_disk()` extended to detect `SW.Types.PlcStruct` in XML files and use `parse_udt_xml()`.

### 4. MCP Tools (`tools/tia/`)

| Tool | Change |
|------|--------|
| `tia_read_udt(type_name)` | **New** — reads a single UDT, returns SCL |
| `tia_index` | No change — UDTs appear automatically via index |
| `tia_search` | No change — UDT SCL files are searchable automatically |
| `tia_read_all` | Extended — includes UDTs |
| `tia_sync` | Extended — pulls UDTs |
| `tia_delete` | Extended — routes to `delete_type()` when index type is `"UDT"` |
| `tia_write_udt` | No change — already works |

### 5. XML Structure Reference

From actual TIA Portal V21 export:

```xml
<SW.Types.PlcStruct ID="0">
  <AttributeList>
    <Interface>
      <Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
        <Section Name="None">
          <Member Name="field_name" Datatype="Int">
            <AttributeList>...</AttributeList>
          </Member>
          <Member Name="nested_udt" Datatype="&quot;Other_UDT&quot;">
            <AttributeList>...</AttributeList>
            <Sections>
              <Section Name="None">
                <Member Name="sub_field" Datatype="Bool" />
              </Section>
            </Sections>
          </Member>
        </Section>
      </Sections>
    </Interface>
    <Name>UDT_Name</Name>
  </AttributeList>
</SW.Types.PlcStruct>
```

Key parsing rules:
- Top-level members are direct children of `Section[@Name="None"]`
- Nested `Sections` inside a Member are informational (the UDT structure is inlined) — we reference the UDT name, not expand it
- `&quot;` in Datatype means it references another UDT
- Arrays: `Datatype="Array[0..N] of Type"`

## What Does NOT Change

- Write/import path (`tia_write_udt` → `_import_source()`)
- Draft/commit workflow — UDTs go direct, no staging
- Existing block reading pipeline
- SCL caching directory structure
