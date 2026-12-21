# API Reference

Three independent modules. Each can be used alone or together via `pipeline.py`.

---

## tia_tool

```python
from tia_tool import TIA
tia = TIA()
tia.use("PROJECT_NAME")   # set active project (required before any operation)
```

Supports two call styles — `tia.method(args)` or `tia("action", args)` — they are equivalent.

### Read

| Call | Returns |
|---|---|
| `tia.read(block_name)` | `str` — SCL source |
| `tia.read_all()` | `{name: str}` — all blocks |
| `tia.index()` | `[{name, type, number, language, group}]` |
| `tia.search(pattern)` | `{block_name: [matching_lines]}` |
| `tia.project_info()` | `{devices, blocks, tags}` full structure |
| `tia.tags(filter?)` | `[{name, datatype, address, table}]` |
| `tia.projects()` | `[str]` — known project names |
| `tia.status()` | `{connected, process_id, pinned, instances, project, devices}` — attached instance only |
| `tia.check()` | health dict — never raises |
| `tia.instances()` | `[{process_id, project_name, project_path, mode, started, sessions, attached}]` |

`tags(filter)` values: `"all"` `"i"` `"q"` `"m"` `"io"`

### Multiple TIA Portal instances

`status()` describes only the instance this session is attached to; its
`instances` count tells you how many are actually running. `instances()`
enumerates all of them without attaching. `attach(process_id)` pins the
session to one — the pin survives reconnects, and by default the local
project cache follows the attached project so writes cannot land in the
wrong index.

```python
tia.instances()          # [{'process_id': 12345, 'project_name': 'sprint_09', ...}, ...]
tia.attach(12345)        # bind here; also does use('sprint_09')
tia.attach()             # unpin → first instance found
```

### Write

| Call | Effect |
|---|---|
| `tia.write(scl, block_name?, group?)` | stage draft (no upload yet) |
| `tia.commit()` | upload all staged drafts → `{block: result}` |
| `tia.write_many(blocks)` | stage + commit multiple blocks |
| `tia.write_udt(scl)` | upload a UDT directly |
| `tia.drafts()` | `[str]` — block names currently staged |

`commit()` result per block:
```python
{"status": "ok"}
{"status": "ok", "warnings": N, "messages": [...]}
{"status": "error", "errors": N, "warnings": N, "messages": [...], "detail": str}
```

### Compile / Sync

| Call | Returns |
|---|---|
| `tia.compile()` | `{state, errors, warnings, messages}` |
| `tia.sync(block_name?)` | re-export from TIA Portal + rebuild cache |
| `tia.pull(block_name?)` | alias for `sync()` |
| `tia.push()` | upload all local SCL files to TIA Portal |

`compile()` state: `"Success"` or `"Error"`.
Messages: `[{state, path, description, indent}]` — hierarchical, indent = nesting level.

### Project / Device

| Call | Effect |
|---|---|
| `tia.use(project_name)` | set active project |
| `tia.remove(project_name)` | delete local project data |
| `tia.create_device(name, order_number, version?)` | returns device name |
| `tia.create_group(group_name, device?)` | create block group in TIA Portal |
| `tia.delete(block_name)` | delete block from TIA Portal |
| `tia.disable_security(device?)` | disable block protection |

### File paths

```python
proj = tia._resolve_project()
proj.scl_dir   / "block.scl"   # cached SCL (after sync/read)
proj.draft_dir / "block.scl"   # staged draft (after write, before commit)
proj.xml_dir   / "block.xml"   # raw XML export
```

### Portability

Only `tia_tool/config.py` is machine-specific. When moving to a new machine:
1. `pip install pythonnet`
2. Edit `TIA_VERSION`, `TIA_API_PATH`, `TIA_BIN_PATH` in `config.py`

---

## codediff

```python
from codediff import diff_text, diff_files, format_diff
```

Zero dependencies. Works with any line-based text (code, config, markdown, etc.).
Binary/document formats need a parser first — see docstring in `codediff.py`.

### Functions

```python
diff_text(old, new, name="text", context=3)  -> DiffResult
diff_files(old_path, new_path, context=3)    -> DiffResult
format_diff(result, style="unified")         -> str
```

`format_diff` styles: `"unified"` `"compact"` `"side"`

### DiffResult

```python
{
  "name":        str,
  "has_changes": bool,
  "added":       [{"line": int, "text": str}],   # 1-based, in new
  "removed":     [{"line": int, "text": str}],   # 1-based, in old
  "unchanged":   int,
  "total_old":   int,
  "total_new":   int,
  "stats":       {"added": int, "removed": int, "unchanged": int, "changed_pct": float},
  "hunks":       [{old_start, old_count, new_start, new_count, lines: [...]}],
  "unified":     str,
}
```

### CLI

```bash
python codediff.py old.c new.c [--style=unified|compact|side]
# exit 0 = no changes, exit 1 = changed
```

---

## pipeline

```python
from pipeline import run, set_pipeline, get_pipeline, PIPELINES
```

Integration layer — orchestrates `tia_tool` + `codediff`. Neither tool is modified.

### Built-in pipelines

| Name | Stages |
|---|---|
| `fast` | write → commit |
| `audit` | read → write → diff → commit |
| `safe` | read → write → diff → commit → compile |

### Functions

```python
run(tia, block, new_scl, pipeline=None, on_diff=None)  -> RunResult
set_pipeline(tia, name, project=None)   # persists in meta.json
get_pipeline(tia, project=None)         -> str
```

`pipeline=None` reads the name from the project's `meta.json` (default: `"fast"`).

`on_diff` — optional hook called after the diff stage:
```python
def on_diff(diff_result: DiffResult) -> bool:
    # return True to proceed to commit, False to abort
```

### RunResult

```python
{
  "pipeline": str,
  "block":    str,
  "status":   "ok" | "aborted" | "error",
  "stages": {
    "read":    {"status": "ok"} | None,
    "write":   {"status": "ok"},
    "diff":    DiffResult,
    "commit":  {block: commit_result},
    "compile": {state, errors, warnings, messages},
  }
}
```

### Adding a custom pipeline

```python
from pipeline import PIPELINES
PIPELINES["paranoid"] = ["read", "write", "diff", "commit", "compile"]
```

### Typical usage

```python
tia = TIA()
tia.use("TEST_01")
set_pipeline(tia, "audit")          # once, persisted

result = run(tia, "core_mtcp", new_scl, on_diff=lambda d: d["has_changes"])
print(result["status"])
```
