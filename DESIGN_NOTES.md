# TIA MCP Server — Design Notes (the WHYs)

Every non-obvious implementation decision gets an entry here: what was done and **why**, so future readers (human or AI) understand the code without re-deriving the reasoning. Newest entries at the bottom of each section.

---

## Core philosophy

**The AI writes SCL and reads SCL. Everything else — generation, conversion, plumbing — is Python + Openness.** The AI client must never need to touch XML: SimaticML is an internal wire format between TIA Portal and this server, not part of the tool contract. Consequences:

- `tia_read`/`tia_write` speak SCL text only.
- The XML cache (`projects/<name>/xml/`) is the **source of truth** for reads; SCL files in `scl/` are a derived mirror, always regenerable.
- Renderer fidelity bugs (placeholders, lost values) are therefore *server* bugs to fix in `preprocessor.py` — never something the AI should work around by parsing XML itself.

**LAD/FBD is currently out of scope by decision, not by accident.** Goal (user-stated 2026-08-01): read LAD eventually; write it only if reading turns out easy. SCL came first because it round-trips as text naturally.

---

## Storage layer (`core/project.py`)

### Atomic writes for index.json / meta.json — 2026-08-01

`save_index` used to be a plain truncate-write (`Path.write_text`). Two concurrent writers → both truncate, then both write from offset 0; the shorter document ends up overlaid on the head of the longer one, leaving trailing garbage (`Extra data` JSONDecodeError on every subsequent load). This corrupted real project caches twice (2026-04-22 and 2026-08-01, triggered by 6 parallel `tia_read` calls).

**Why temp-file + `os.replace`:** `os.replace` is atomic on Windows (same volume) — a reader/competing writer sees either the complete old file or the complete new file, never a mix. This kills the whole corruption *class* regardless of what races: threads, or even two server processes pointed at the same cache.

### Per-project `threading.RLock` around load-modify-save — 2026-08-01

Atomic writes alone don't prevent **lost updates**: two concurrent `upsert_index` calls each load the index, each add their own entry, and the second save silently discards the first one's entry. The lock serializes the whole read-modify-write within the process. RLock (not Lock) because recovery paths nest: `load_index` → `rebuild_index_from_disk` → `save_index`, all lock-taking.

**Why not a cross-process file lock:** the normal deployment is one MCP server process per machine; atomic replace already guarantees cross-process *integrity* (no corruption), and cross-process lost-updates are a non-scenario today. Revisit if multiple server processes ever share one cache root.

### Tolerant index reader with self-healing — 2026-08-01

`load_index` recovers instead of raising: back up the corrupt file to `index.json.corrupt.bak`, try the longest valid-JSON prefix (that's exactly the shape the historical corruption leaves), rewrite atomically, return the data. Unrecoverable → `rebuild_index_from_disk()`.

**Why recover silently instead of erroring:** before this, one corrupt byte took down `tia_read`, `tia_index`, `tia_write`, and `tia_check` simultaneously with a raw `json.JSONDecodeError` — from the AI side it looked like four unrelated tools broke at once, and diagnosis took a whole debugging session. The index is a *cache*: it is always reconstructible (from disk, or from TIA via `tia_sync`), so failing hard on it is strictly worse than healing it. The `.corrupt.bak` keeps forensics possible.

### Merge-on-upsert (never clobber populated fields with empty ones) — 2026-08-01

`upsert_index` merges the new entry over the existing one, keeping any existing field the new entry carries as empty/missing — in practice this protects `group`. **Why:** several code paths know *less* about a block than the index does (a read reprocessing XML knows name/number/type/language but not the group, which only TIA's tree walk knows). A cache update must never be an information-losing operation.

### A full sync is a mirror, not an append (`prune_index`) — 2026-08-13

`sync()` only ever *added*: it exported everything TIA currently has and upserted it. Nothing removed an object deleted in TIA since the last sync, so `index.json` and the `xml/`+`scl/` caches accumulated ghosts forever. Found on a live project: a deleted `UniTests` group kept answering through `tia_index` and `tia_search` **after a clean 100/100 sync**, producing a false CONN_OUC duplicate (test FB hardcoding connection IDs 1–12 against the production racks) and a false DB-number collision at #41 — both reported to the user as real findings before `tia_project_info` disproved them.

**Why prune on the listing, not on export success:** `blocks` and `types` come from the portal tree walk, and a block that fails to *export* (inconsistent, protected, uncompiled) is still in that listing. Keying the live set off export results instead would delete exactly the blocks the user most needs cached — the ones they cannot currently read. Skipped ≠ gone.

**Why the `types_listed` guard:** the UDT walk falls back to `types = []` when it throws. Feeding that into the live set would prune every cached UDT in the project on a transient Openness failure — turning a read hiccup into cache destruction. Pruning is skipped entirely (and the client is told) whenever either listing is incomplete. Asymmetric on purpose: keeping a ghost costs a wrong answer, deleting a live entry costs data.

**Why the cache dirs get their own sweep** rather than only deleting files for pruned index entries: index entry and cache file drift independently (a failed `upsert_index`, a manual edit, an older server version), and `search()` globs `scl/` directly without consulting the index — so an orphaned `.scl` with no index entry keeps matching regex searches indefinitely. The sweep compares file stems against `_safe_name` of every live name, which is also why blocks with `/` in the name survive it.

**Why `drafts/` and `raw/` are untouched:** they are not a mirror of TIA. `drafts/` is pending user work that hasn't been committed yet (pruning it would silently destroy authored code), and `raw/` is the last-committed baseline that `tia_diff` needs. Only `index.json`, `xml/` and `scl/` claim to reflect the project's current state, so only they get pruned.

Per-block `sync("name")` keeps pure merge semantics — it has no authoritative view of the project, only of one block.

---

## Read paths (`tia.py`)

### `read()` / `read_udt()` return the pull result directly — 2026-08-01

Old flow: `_pull_block()` (which resolves the correct group from index or TIA) … then fall through to `_process_xml()` **again with no group**, which stamped `group: "root"` into the index after *every successful read*. That was the source of the group-degradation bug — reads slowly destroyed the group metadata that sync had built, and a later `tia_write` (which preserves "current group" from the index) would then silently relocate blocks to root.

**Why return-early instead of making the second pass group-aware:** the second pass was pure waste — the pull already parsed, rendered, cached, and indexed the block. The fallback `_process_xml` now only runs when TIA is unreachable (offline read from cache), and it too preserves the existing index group.

**Rule distilled from this bug: read operations must be side-effect-free on metadata.** They may refresh caches, but anything they write must be equal-or-better information than what was there.

---

## Renderer (`core/preprocessor.py`)

### Placeholder philosophy: render everything the XML holds; unknown = loud — 2026-08-01

The XML→SCL reconstructor originally knew only three `Access` shapes and emitted silent `?SYM?`/`?CALL?` tokens for the rest — which gutted exactly the code that matters most (constants, timer/comm-FB calls, conversions). The rewrite handles every shape observed in real projects: `<Constant Name>` (local constants → `#NAME`), `<Constant><ConstantValue>` (typed literals → `T#20s`), `<Instruction>` calls (name + parameter children — covers multi-instance `#t(...)`, global-instance `"t".TON(...)`, and standalone `SHR(...)`), `<PredefinedVariable>` (ENO/EN), `<DataType>` (type refs in expressions).

**Why the fallback is now `?SYM:<scope>?` instead of `?SYM?`:** unknown scopes will appear again (new TIA versions, unobserved constructs). A placeholder that names what it failed to render turns the next occurrence into a one-line fix instead of a debugging session. This is the pattern that caught `SystemType` within minutes of the rewrite.

### Identifier quoting is regex-based, not `HasQuotes`-based — 2026-08-01

SCL requires quoting for identifiers that aren't `[A-Za-z_][A-Za-z0-9_]*`. The XML does carry a `HasQuotes` attribute, but only sometimes; the regex is unconditional, covers interface lines (where no `HasQuotes` exists), and can't miss. Globals stay always-quoted (TIA's own convention).

### Interface/UDT rendering is one shared recursive renderer — 2026-08-01

`_render_member` serves block interfaces, DBs, and UDTs. **Why:** nested members appear in two XML shapes (direct `<Member>` children in UDT exports; `<Sections><Section>` wrappers in DB expansions of UDT-typed members) and the same quoting/value/struct rules apply everywhere — two renderers would drift apart. Decisions inside it:

- **Anonymous `Struct` members recurse and render** (`x : Struct … END_STRUCT;`); **UDT-typed members do not** — their expansion belongs to the type definition, rendering it inline would duplicate the UDT at every use site. But their nested `<Subelement>` start-value overrides ARE collected (that's where DB config like rack IPs lives).
- **Scalar `StartValue` renders inline** (`HW : UInt := 64;`) because that's valid SCL declaration syntax; **array/nested element values render as an assignment block** (`// [Start values]` → `RackImg[0].IP[3] := 100;`) because SCL declarations can't express partial element inits — assignment lines are exactly the DATA_BLOCK `BEGIN`-section syntax, so they stay SCL-truthful.
- **`Subelement Path` decoding:** comma-separated indices are consumed left-to-right by each array member's dimension count along the member chain (`Path="0,3"` on `IP` inside `RackImg[0..11]` → `RackImg[0].IP[3]`). Leftover components are appended visibly rather than dropped — same "loud, not silent" rule.
- **Member comments use direct-child paths only** — the old `.//` descendant search would steal a nested member's comment once recursion existed.
- Block/member **attributes (Remanence, SetPoint, External*) are deliberately not rendered** yet: they'd clutter every line for a rarely-needed detail. Revisit if a concrete audit needs them; until then the decision is lean-output-first.

---

## System blocks (`portal.py`)

### System area is traversed everywhere, read-only by policy — 2026-08-01

Every recursive block walker also visits the Openness `SystemBlockGroups` composition (getattr-based, so it degrades to a no-op on Openness versions without the property). Entries are tagged `"system": true` and carry their real path (`System blocks/Program resources`).

**Why read-only:** system blocks are TIA-managed (call-wizard timer instances, comm-FB copies). `delete_block` searches the user tree first and, if the name only exists in the system area, refuses with an explicit message. Writes can't reach the area by construction (imports target the user tree). Rationale: visibility is essential (timer IDBs and MB_SERVER instance DBs are exactly what comm audits need), but mutating TIA's own bookkeeping through the MCP invites unrecoverable project states.

**Why getattr instead of typed API:** pythonnet property availability varies across Openness versions; a missing property must degrade to "no system blocks", never to a crash.

---

## Tags (`portal.py` tag layer)

### Direct Openness API, not XML import/export — 2026-08-01

Tag writes use `Tags.Create(name)` + `SetAttribute("DataTypeName"/"LogicalAddress")` + MultilingualText comment items, instead of authoring TagTable XML. **Why:** tags are flat key-value data — the XML round-trip machinery (export, mutate, import, collision semantics) buys nothing here and adds the whole class of import-override risks. Upsert semantics (find-by-name, update field-by-field, create if missing) make `tia_write_tags` idempotent and safe to re-run.

**Why comments set every project language to the same text:** the MCP has no language context; writing all cultures identically is what the TIA GUI effectively shows users, and partial-culture writes leave invisible mismatches.

**Why `tia_write_tags([])` creates an empty table:** table creation is a side effect of the upsert path (`create_table=True` default) rather than a separate tool — one less tool, and the empty-list case falls out naturally.

**Why no delete guard on the default table:** TIA itself refuses (`PlcTagTable.Delete` throws on the default table) — no need to duplicate the protection; the honest-error rule surfaces TIA's refusal as-is.

---

## Watch & force tables (`portal.py`)

### Watch-table writes go through SimaticML import, not the object API — 2026-08-01

Discovered by reflection against the live V21 contract: `PlcWatchTable.Entries` is typed `PlcTableCommentEntryComposition` — its only `Create()` produces **comment rows**; there is no API to create a real `PlcWatchTableEntry` object. (Reads work fine because the composition *contains* watch entries polymorphically.) So `write_watch_table` authors the table as SimaticML (schema learned from a real `Export()`) and imports it with `ImportOptions.Override`.

- **Why REPLACE semantics:** Override import swaps the whole table atomically — that's what the mechanism gives, and for test-support tables "the table contains exactly this list" is also the least surprising contract. No per-entry merge state to reason about.
- **AttributeList element order must stay alphabetical** (DisplayFormat, ModifyValue, Name) — the importer validates sequence against the XSD.
- **Why force tables stay read-only:** creating/staging force values offline invites false confidence — a force only exists when executed online, which the MCP can never do. Reading them matters (audit); writing them would only *look* like it did something.

---

## Group placement (`portal.py`)

### Groups are resolved, never created — 2026-08-01

`_navigate_group` (split on `/`, create every missing segment) was replaced by `_resolve_group`: a longest-prefix matcher over EXISTING groups only. Two reasons:

1. **User's standing rule:** blocks go into existing, curated groups; a tool that spawns folders as a side effect of a typo corrupts the project structure silently.
2. **Literal `/` in group names is legal in TIA** (`Modbus TCP/IP` is ONE group). Splitting on `/` can never target such a group and instead fabricates duplicates. Longest-name matching at each level resolves the ambiguity in favor of the literal name — matching what a human looking at the tree would mean.

Supporting decisions: resolution happens **before** the export/delete/import move dance, so a bad path fails while the block is untouched; a failed move during commit is reported to the client as `group_warning` (the silent root-fallback made misplaced blocks look like clean commits); `create_group` is the single explicit creation path — parents must exist, one segment created per call, and a multi-segment missing tail errors out (creating a group whose *name* contains `/` stays a GUI operation, because a path string cannot express that intent unambiguously).

---

## LAD rendering (`core/ladder.py`)

### FlgNet renders as SCL-flavored logic, read-only — 2026-08-01

The user's requirement was "read ladder at least; write it only if easy". Reading is a graph problem: FlgNet networks are Parts (contacts, coils, boxes, calls) + Wires (electrical nodes). Decisions:

- **Output is SCL-flavored pseudo-code, not a rung diagram.** The consumer is an AI auditing logic — `"tag" := (A AND NOT B) OR C;` answers the audit question directly; ASCII rung art would not. The banner marks it READ-ONLY / not importable so nobody round-trips it.
- **Wires are treated as electrical nodes:** the value at any input port is the OR of all *source* endpoints on wires touching it (powerrail=TRUE, operands, part output ports). Series contacts become AND by recursion through the contact's own `in` port. This reconstructs arbitrary series/parallel rungs without special-casing layouts.
- **Port-direction knowledge is minimal and explicit:** a small `_SOURCE_PORTS` set + `Section` attributes on Call parameters. Instruction boxes (TON, MB_SERVER) are wire-driven — ports found on wires, direction by the same set — so new instruction types render without code changes.
- **Version-agnostic parsing:** all lookups are local-name based (no namespace pins), so FlgNet v4/v5 both work.
- **Loud unknowns:** unknown operand scopes render `?OPERAND:<scope>?`, a failed network renders `?LAD-RENDER-FAILED: <reason>` and the rest of the block continues — one bad network must not hide eleven good ones.
- **Mixed-language blocks** render per CompileUnit in order (SCL networks as real SCL, FlgNet as logic text) — LAD FBs with SCL networks (fallback_manager) lose nothing.
- **Discovered shapes worth remembering:** edge contacts' rail port is `pre` (not `in`) and they carry an edge-memory `bit` port (omitted from the logic view); array subscripts are nested `<Access>` children of `<Component AccessModifier="Array">`; Call `<Instance>` holds bare `<Component>` children (no `<Symbol>` wrapper).
- **Writing LAD stays out** until a real need appears: authoring valid FlgNet XML (UIds, wire geometry) is an order of magnitude more work than reading, for a payoff the SCL-first philosophy mostly covers.

### Comparator operands: pins are `in1`/`in2`, not `operand1`/`operand2` — 2026-08-01

Compare boxes (`Eq`/`Ne`/`Gt`/`Ge`/`Lt`/`Le`) rendered as `(... = ...)` — the comparison was visible but both operands were lost, so `1 - stateDecoder` read as four timers gated on nothing. Cause: the operand lookup used the pin names `operand1`/`operand2` (the convention coils use, `operand`), while FlgNet actually wires compare inputs as **`in1`/`in2`**. `_operand_at` found no wire and returned its `...` sentinel for both sides.

Decisions:
- **Try both spellings** via `_value_at(uid, ports)` instead of committing to one. The `operand*` names cost nothing to keep and guard against instruction/version variants; the first wired pin wins.
- **Fall back to the upstream box's output** when a compare pin is driven by another part (arithmetic feeding a comparison) rather than emitting `...` — `ADD.out` is a worse answer than the literal value but a much better one than nothing.
- **No sentinel silently means "empty".** This bug was invisible precisely because `...` is also the legitimate "nothing wired here" value; when a placeholder survives into output it should be treated as a renderer gap to investigate, not as project reality.

Verified on all 11 LAD blocks of MCP_test: 0 placeholders, 0 exceptions; `1 - stateDecoder` now reads `("PARALELL_SYS_DATA".SYSTEM_STATE = 0..3)` across its four networks.

---

## Shared operands (`core/operands.py`)

### One operand renderer for every dialect — 2026-08-07

`ladder.py` grew its own private `_render_access`, duplicating what `preprocessor.py` did for SCL. The duplication had a cost: absolute addresses (`%M100.3`) were never implemented on the LAD side and rendered as `?OPERAND:Address?`, eating most of the boolean logic of any project without a tag table (findings #11). Adding a third dialect (STL) would have meant a third copy and a third chance to miss a shape.

`core/operands.py` now owns `<Access>` rendering for **both** graph dialects — FlgNet and StatementList use the identical element, so a gap closed here is closed for both at once. `ladder.py` imports it under its old private name so the rest of that module is untouched.

**Address decoding (the non-obvious part):**
- `BitOffset` is an absolute **bit** offset: `byte, bit = divmod(offset, 8)`. `Area="Memory" Type="Byte" BitOffset="960"` is `%MB120`, not `%MB960`.
- **Except for Timer/Counter**, where `BitOffset` is the timer number itself (`%T44`). Dividing it by 8 there would silently produce a plausible-looking wrong answer — the worst failure mode available.
- **DB/DI spell the width letter even for bits** (`%DB1.DBX0.3`) while marker/IO areas do not (`%M100.3`, never `%MX100.3`). Two rendering rules, not one.
- **A DB address with no `BlockNumber` means "currently open DB"** (after `OPN`) and is written bare (`DBW120`) — there is no `%DBn` to prefix it with.
- `<Indirect>` has **two** shapes: memory-indirect (`<Access>` child → `DBW[#Temp_0]`) and register-indirect (`Register="AR1" BitOffset="51040"` → `DBD[AR1,P#6380.0]`, the offset again being bits). The first version of the renderer handled only the first shape and emitted `?PTR?` for 17 real operands.
- **Unknown shapes fall back lossless and loud:** `?ADDR:Area=…,Type=…,BitOffset=…?` keeps every attribute visible so the operand can be decoded by hand and the gap closed later — never a bare `?`.

---

## STL rendering (`core/statement_list.py`)

### The third dialect — 2026-08-07

`NetworkSource` has three possible children: `StructuredText`, `FlgNet`, and `StatementList`. Only two were handled, so STL blocks read `[No source available]` (finding #9) and — far worse — **STL networks inside a LAD block vanished with no marker at all** (finding #10): `FC2` rendered networks 1,2,3,5,…,12 and the numbering gap was the only evidence anything was missing.

Decisions:

- **Block-level `ProgrammingLanguage` is not authoritative.** Language is set per CompileUnit, so any block can mix SCL/LAD/STL. The dispatcher in `parse_xml` tries each renderer per network and never trusts the block attribute.
- **A network we cannot render must say so.** The dispatcher now emits `?UNRENDERED-NETWORK` instead of skipping. Silent skipping is the failure mode that produced #10: output that looks complete while content is missing is worse than output that admits a gap.
- **Output is classic AWL text, read-only** — same contract as the LAD renderer, and for the same reason: the consumer is an engineer/AI auditing existing code. Writing STL stays out of scope.
- **Mnemonics are mapped, not guessed.** Openness exports *canonical* token names (`MUL_D`, `OPEN_DB`, `Assign`, `A_BRACK`, `LAR1_ACCU1`) rather than the glyphs an S7 engineer reads (`*D`, `OPN`, `=`, `A(`, `LAR1`). `_MNEMONIC` maps only the unambiguous ones; **anything unmapped is emitted verbatim** in canonical form, which stays readable and stays searchable against the Siemens docs. Guessing a mnemonic would hand the reader confidently-wrong code. Of the 64 distinct tokens in the corpus, 35 are mapped and the other 29 (`L`, `T`, `A`, `AN`, `JU`, `JCN`, `ITD`, `DTR`, `RND`, `BLD`, …) are *already* classic and need none.
- **Layout mirrors the AWL editor** — mnemonic at column 6, operands at column 8, jump labels in their own left column (`M131: A BR`) — because that shape is what makes a statement list scannable at all.
- **`CALL` is an operand, not a token.** A block/instruction call arrives as `<Access Scope="Call">` carrying `<Instruction>`, an `<Instance>` and its `<Parameter>` list, so a statement can legitimately span many lines; `_render_statement` therefore returns a *list* of lines. AWL writes every call parameter with `:=` regardless of direction and the export gives no Section attribute here, so `:=` throughout is faithful, not a simplification.
- **Generic-instruction metadata rides as a comment.** `Version` and `<TemplateValue>` (`con_type=Any`) are not part of AWL source but are real information; they land in a trailing `//` comment on the CALL line rather than being dropped.
- **STL call syntax lives here, not in `operands.py`** — `Scope="Call"` only occurs in StatementList exports (FlgNet models calls as `<Call>` parts), so the shared module stays about operands.

Verified on the migrated S7-300 project (`S7-300 test`): all 10 STL blocks render, `FC2`'s lost network 4 is back (`A(`/`JNB M131`/`SE %T44` timer network), `FC79`'s 15-channel analog scaling with register-indirect fetch (`LAR1` / `L DBD[AR1,P#0.0]`) is fully readable, and `FB80`'s `CALL "TCON" , "DB65"` shows its whole parameter list. Corpus regression: **1244 cached XML files across 14 projects parse with 0 exceptions and 0 placeholder markers of any kind.**

---

## Error reporting

### Never swallow the underlying reason — 2026-08-01

`read()`/`read_udt()` used to catch every pull exception, hide it in a server-side log, and emit one generic string ("not found / project may not be open") for every distinct failure: nonexistent block, export refusal, inconsistent block, XML parse error, corrupt index. That single `except` cost a full debugging session — the LAD blocks were misdiagnosed as "unexportable by design" for hours when the real fault was the index-corruption cascade.

Rules now in force:
- The final error always carries `type(exc).__name__: exc` from the deepest layer.
- `export_block`'s not-found diagnostic includes near-matches + total count (full name list dropped — noise).
- `delete()` raises with the reason instead of returning bare False.
- `sync()` returns an honest `Synced N/M (skipped: [...])` summary — a skipped block must be visible to the client, not just to the log file.
