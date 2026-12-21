# TIA-Portal-MCP

Drive **Siemens TIA Portal** from an AI assistant (Claude and others) through the Model Context Protocol. The AI reads and writes **SCL** source for blocks, UDTs and tags, and can diff, compile and sync — while a Python layer handles the TIA Openness API and the SimaticML plumbing underneath, so the AI never touches XML. Plugin-based: tool packages under `tools/` are auto-discovered at startup.

> LAD / STL / FBD are rendered as read-only logic text for auditing; **SCL** is the only language that round-trips for writing.

## Requirements

- Windows (TIA Portal is Windows-only)
- TIA Portal V21 installed + licensed
- Python 3.11+
- `pip install fastmcp pythonnet`

## Setup

1. **Clone and install dependencies:**
   ```bash
   git clone https://github.com/ErosVD/TIA-Portal-MCP.git
   cd TIA-Portal-MCP
   pip install -r requirements.txt
   ```
2. **Point the library at your TIA installation:** edit `libs/tia_tool/config.py` and set `TIA_VERSION`, `TIA_API_PATH` and `TIA_BIN_PATH` to match the TIA Portal version and install path on your machine (defaults target V21).
3. *(Optional)* If you intend to use `disable_security()`, copy `.env.example` to `.env` and set `TIA_MASTER_SECRET`. The secret is **never** hardcoded.

## Register in Claude (Code / Desktop)

The server speaks MCP over stdio. Add it to your MCP config (`~/.mcp.json`, or your client's config):

```json
{
  "mcpServers": {
    "tia-portal": {
      "command": "C:/path/to/python.exe",
      "args": ["C:/path/to/TIA-Portal-MCP/server.py"]
    }
  }
}
```

> ⚠️ **Use the absolute path to `python.exe`.** MCP hosts launch the server with their own environment and frequently **do not** inherit your shell `PATH` — so a bare `command: "fastmcp"` (or `"python"`) can fail to start with a *"Connection closed"* error even though the server runs fine from a terminal. Pointing `command` straight at your interpreter avoids this. Find yours with `where python` (Windows) or `which python3`.
>
> Running `server.py` directly works because it exposes the FastMCP app as `__main__`. The FastMCP CLI equivalent, `fastmcp run <abs-path>/server.py:mcp`, also works — but only when the host can resolve `fastmcp` on its `PATH`.

## Architecture

```
TIA-Portal-MCP/
  server.py              generic server — stdio entry point, auto-discovers tools/ packages
  libs/                  shared libraries (auto-added to sys.path)
    tia_tool/            TIA Portal core library (Openness API wrapper)
    codediff.py          text diff utility (stdlib only)
  tools/                 tool packages (one per domain)
    tia/                 TIA Portal tools
      __init__.py        register(mcp) + lazy TIA singleton
      read.py            block reading, indexing, search
      write.py           staging, commit, delete
      project.py         project mgmt, status, sync, compile, tags
      diff.py            SCL diff (draft vs committed)
```

## Adding a New Tool Set

1. Create a package under `tools/` (e.g. `tools/modbus/`)
2. Define `def register(mcp): ...` in its `__init__.py`
3. Use `@mcp.tool()` decorators inside `register()` to define tools
4. If your tools need a shared library, put it in `libs/` (auto-added to sys.path)
5. It auto-registers on startup — no changes to `server.py` needed

Example `tools/modbus/__init__.py`:
```python
def register(mcp):
    @mcp.tool()
    def modbus_read_register(address: int) -> int:
        """Read a Modbus holding register."""
        from my_modbus_lib import read
        return read(address)
```

---

## Tools Reference

### Project Management

| Tool | Args | Returns | Side effects |
|------|------|---------|-------------|
| `tia_use` | `project_name` | `str` confirmation | Sets active project context |
| `tia_projects` | — | `list[str]` project names | None (read-only) |
| `tia_status` | — | `dict` connection info for the **attached** instance | None (read-only) |
| `tia_instances` | — | `list[dict]` every running TIA Portal | None (read-only) |
| `tia_attach` | `process_id?`, `use_project?` | `dict` new status | Rebinds the session (+ active project) |
| `tia_check` | `project?` | `dict` health report | None (read-only) |
| `tia_project_info` | — | `dict` full HW/blocks/tags tree | None (read-only) |
| `tia_remove_project` | `project_name` | `str` confirmation | Deletes local cache only |

### Reading Blocks

| Tool | Args | Returns | Side effects |
|------|------|---------|-------------|
| `tia_read` | `block_name`, `project?` | `str` SCL source | Pulls fresh from TIA Portal |
| `tia_read_all` | `project?` | `dict{name: scl}` | Pulls all blocks |
| `tia_index` | `project?` | `list[dict]` block metadata | None (read-only) |
| `tia_search` | `pattern`, `project?` | `dict{name: [lines]}` | None (local cache only) |

### Writing Blocks

| Tool | Args | Returns | Side effects |
|------|------|---------|-------------|
| `tia_write` | `scl`, `block_name?`, `group?`, `project?` | `str` confirmation | Stages draft locally |
| `tia_commit` | `project?` | `dict{name: result}` | Uploads to TIA Portal, clears drafts |
| `tia_drafts` | `project?` | `list[str]` pending names | None (read-only) |
| `tia_delete` | `block_name`, `project?` | `str` confirmation | Removes from TIA Portal + cache |
| `tia_write_udt` | `scl` | `str` confirmation | Imports UDT to TIA Portal |

### Compile & Sync

| Tool | Args | Returns | Side effects |
|------|------|---------|-------------|
| `tia_compile` | — | `dict{state, errors, warnings, messages}` | Compiles device |
| `tia_sync` | `block_name?`, `project?` | `str` confirmation | Re-exports from TIA Portal to local cache |
| `tia_create_group` | `group_name` | `str` confirmation | Creates folder in TIA Portal |
| `tia_tags` | `filter?` | `list[dict]` tag entries | None (read-only) |

### Diff

| Tool | Args | Returns | Side effects |
|------|------|---------|-------------|
| `tia_diff` | `block_name`, `project?`, `style?` | `dict` DiffResult + formatted | None (read-only) |
| `tia_diff_text` | `old_text`, `new_text`, `name?`, `style?` | `dict` DiffResult + formatted | None (read-only) |

---

## Workflow: Write a Block

```
1. tia_use("MY_PROJECT")           # or auto-detect
2. tia_read("my_block")            # get current SCL
3. tia_write(modified_scl)         # stage draft
4. tia_diff("my_block")            # review changes
5. tia_commit()                    # upload to TIA Portal
6. tia_compile()                   # verify no errors
```

## Workflow: Explore a Project

```
0. tia_instances()                 # several TIA Portals open? pick one
   tia_attach(<process_id>)        #   ...and bind this session to it
1. tia_check()                     # is TIA Portal up? which project?
2. tia_index()                     # what blocks exist?
3. tia_search("CALL.*rack")        # find specific patterns
4. tia_read("interesting_block")   # read one block
5. tia_tags(filter="io")           # see I/O assignments
```

## Workflow: Full Sync

```
1. tia_sync()                      # pull ALL blocks from TIA Portal
2. tia_index()                     # verify block list
```

## Key Concepts

- **Draft**: `tia_write()` stages SCL locally. Nothing goes to TIA Portal until `tia_commit()`.
- **Commit 4 phases**: Import → Compile (if group move needed) → Move → Pull + clear draft.
- **Auto-detect**: If no project is set via `tia_use()`, tools auto-detect from the open TIA Portal project.
- **Raw SCL cache**: After commit, raw SCL is saved to `raw/` folder for future apples-to-apples diffs.
- **Diff**: Compares draft (raw SCL) vs last committed (raw SCL). Falls back to preprocessed cache if no raw exists yet.

## Return Formats

### tia_commit result
```json
{
  "block_name": {
    "status": "ok",
    "warnings": 0,
    "messages": []
  }
}
```
`status` is `"ok"` or `"error"`. On error: `errors`, `warnings`, `messages`, `detail` fields added.

### tia_compile result
```json
{
  "state": "Success",
  "errors": 0,
  "warnings": 2,
  "messages": [{"state": "Warning", "path": "...", "description": "...", "indent": 0}]
}
```

### tia_instances result
```json
[
  {"process_id": 12156, "project_name": "project_a",
   "project_path": "C:\\...\\project_a.ap21",
   "mode": "WithUserInterface", "started": "12/08/2026 7:51:52",
   "sessions": 1, "attached": true},
  {"process_id": 20352, "project_name": "project_b",
   "project_path": "C:\\...\\project_b.ap21",
   "mode": "WithUserInterface", "started": "12/08/2026 7:51:52",
   "sessions": 0, "attached": false}
]
```
`sessions` = Openness sessions already attached to that instance; a non-zero
count on an instance you did not attach means another client holds it.
`project_name` is derived from the `.ap*` filename, and is `null` for an
instance with no project open.

`tia_attach(20352)` then switches the session to the second one. The pin is
sticky — a later reconnect returns to the same PID rather than to whichever
instance Openness happens to list first. `tia_attach()` with no argument
unpins.

### tia_check result
```json
{
  "portal": true,
  "project_live": "TEST_01",
  "project_local": "TEST_01",
  "project_match": true,
  "blocks_live": 42,
  "blocks_local": 42,
  "drafts": 0,
  "last_sync": "2026-03-24T10:30:00",
  "ready": true
}
```

### tia_diff result
```json
{
  "name": "my_block",
  "has_changes": true,
  "added": [{"line": 5, "text": "// new comment"}],
  "removed": [],
  "stats": {"added": 1, "removed": 0, "unchanged": 10, "changed_pct": 9.1},
  "formatted": "--- my_block (old)\n+++ my_block (new)\n..."
}
```

### tia_index entry
```json
{"name": "core_mtcp", "type": "FC", "number": "1", "language": "SCL", "group": "Modbus"}
```

### tia_tags entry
```json
{"name": "Motor_1_Run", "datatype": "Bool", "address": "%Q0.0", "table": "Default tag table"}
```

## SCL Format Requirements

TIA Portal requires `VAR_TEMP / END_VAR` even for empty functions:
```
FUNCTION "my_fc" : Void
VAR_TEMP
END_VAR
BEGIN
    // logic here
END_FUNCTION
```
Omitting `VAR_TEMP/END_VAR` causes a syntax error on import.

## Error Handling

All tools catch exceptions internally and return structured error dicts instead of crashing.
- `tia_check()` never raises — safe as a pre-flight probe.
- `tia_compile()` returns `{"state": "error", ...}` on failure.
- `tia_commit()` returns per-block `{"status": "error", "detail": "..."}`.
- `tia_read()` raises `RuntimeError` only if block is not in TIA Portal AND no local cache.

## Known Limitations

By design (not bugs):
- **LAD / STL / FBD are read-only** — rendered as logic text for auditing. Only **SCL** round-trips for writing; never feed rendered LAD/STL back into `tia_write`.
- **Force tables are read-only** (a force only exists online).
- **Watch-table writes use REPLACE semantics** — the table ends up containing exactly the list you send.
- **Tag comments are written identically to every project language** (the server has no language context).
- **System blocks are read-only** by policy.
- **Do not round-trip a DB** (read → modify → write): reads don't carry start values, so a rewrite can silently wipe configuration (e.g. rack IPs).

Known gaps (improvements, not blockers):
- **With two or more TIA Portal instances open, the `project=` argument is ignored on reads** — the tool reads whichever instance the session is attached to, with no warning. Use `tia_attach(process_id=...)` to select the right instance and confirm it from the return value.
- `tia_read` does not yet surface a block's `MemoryLayout` (Optimized vs Standard) or an instance DB's `InstanceOfName`.

---

## Author

**Eros David Vera Di Tomasso** — PLC / industrial automation engineer (Siemens TIA Portal).

- LinkedIn: https://www.linkedin.com/in/eros-david-vera-di-tomasso-7b8846240
- Feedback, issues and pull requests are welcome.

## License

MIT — see [LICENSE](LICENSE).
