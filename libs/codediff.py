"""
codediff.py — Standalone code/text diff utility
=================================================
Zero external dependencies (stdlib only). Drop this file into any project.

Works with plain text, Python, C, SCL, or any line-based file format.

Quick start
-----------
    from codediff import diff_text, diff_files, format_diff

    result = diff_text(old_code, new_code, name="myfile.c")
    print(format_diff(result))                  # human-readable
    print(result["has_changes"])                # bool
    print(result["added"])                      # [{line, text}, ...]
    print(result["removed"])                    # [{line, text}, ...]

    result = diff_files("old.c", "new.c")
    print(format_diff(result, style="side"))    # side-by-side

API
---
    diff_text(old, new, name?, context?)        -> DiffResult dict
    diff_files(old_path, new_path, context?)    -> DiffResult dict
    format_diff(result, style?)                 -> str

DiffResult dict
---------------
    {
      "name":       str,    label used in output headers
      "has_changes": bool,
      "added":      [{"line": int, "text": str}, ...],  1-based line numbers in new
      "removed":    [{"line": int, "text": str}, ...],  1-based line numbers in old
      "unchanged":  int,    count of identical lines
      "total_old":  int,    total lines in old
      "total_new":  int,    total lines in new
      "stats":      {"added": int, "removed": int, "unchanged": int, "changed_pct": float},
      "hunks":      [{...}],  structured change groups (see below)
      "unified":    str,    unified-diff string (ready to print or pass to git apply)
    }

    Each hunk:
    {
      "old_start": int, "old_count": int,
      "new_start": int, "new_count": int,
      "lines":    [{"op": "+"|"-"|" ", "old_line": int|None,
                    "new_line": int|None, "text": str}]
    }

format_diff(result, style) styles
-----------------------------------
    "unified"    (default)  classic +/- format with hunk headers
    "compact"               one-line summary per hunk, then stats
    "side"                  side-by-side two-column display

Diffing non-plain-text documents
---------------------------------
This tool only understands line-based text. Binary and structured document
formats must be converted to plain text first, before passing to diff_text().

Common conversions:

    Word (.docx)
        import docx
        text = "\n".join(p.text for p in docx.Document(path).paragraphs)

    PDF
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)

    Excel (.xlsx)  — diff a specific sheet as CSV
        import openpyxl, csv, io
        wb = openpyxl.load_workbook(path, data_only=True)
        buf = io.StringIO()
        csv.writer(buf).writerows(wb.active.iter_rows(values_only=True))
        text = buf.getvalue()

    HTML
        from html.parser import HTMLParser
        class _S(HTMLParser):
            def __init__(self): super().__init__(); self.parts=[]
            def handle_data(self, d): self.parts.append(d)
        p=_S(); p.feed(open(path).read()); text="\n".join(p.parts)
        # or: pip install html2text  →  html2text.html2text(html_string)

    JSON / YAML               — already plain text, diff_files() works directly
    CSV / TSV / INI / TOML   — already plain text, diff_files() works directly
    Markdown                  — already plain text, diff_files() works directly

Note: third-party packages (python-docx, pdfplumber, openpyxl) are NOT
included in this file. Install them separately per project as needed.
"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Optional


# ─────────────────────────────────────────────────────────────────
# PUBLIC API
# ─────────────────────────────────────────────────────────────────

def diff_text(
    old: str,
    new: str,
    name: str = "text",
    context: int = 3,
) -> dict:
    """
    Compare two strings. Returns a DiffResult dict.

    Parameters
    ----------
    old      : original text
    new      : revised text
    name     : label used in unified diff headers
    context  : number of surrounding unchanged lines shown in hunks (default 3)
    """
    return _diff(old.splitlines(), new.splitlines(), name=name, context=context)


def diff_files(
    old_path: str | Path,
    new_path: str | Path,
    encoding: str = "utf-8",
    context: int = 3,
) -> dict:
    """
    Compare two files. Returns a DiffResult dict.

    Parameters
    ----------
    old_path  : path to the original file
    new_path  : path to the revised file
    encoding  : text encoding (default utf-8)
    context   : surrounding unchanged lines shown in hunks (default 3)
    """
    old_path = Path(old_path)
    new_path = Path(new_path)
    name = f"{old_path.name} -> {new_path.name}"
    old_lines = old_path.read_text(encoding=encoding, errors="replace").splitlines()
    new_lines = new_path.read_text(encoding=encoding, errors="replace").splitlines()
    return _diff(old_lines, new_lines, name=name, context=context)


def format_diff(result: dict, style: str = "unified") -> str:
    """
    Render a DiffResult dict as a human-readable string.

    Styles
    ------
    "unified"   classic +/- with hunk headers  (default)
    "compact"   summary per hunk + overall stats
    "side"      two-column side-by-side
    """
    s = style.lower()
    if s == "unified":
        return _fmt_unified(result)
    if s == "compact":
        return _fmt_compact(result)
    if s == "side":
        return _fmt_side(result)
    raise ValueError(f'Unknown style "{style}". Use: unified, compact, side')


# ─────────────────────────────────────────────────────────────────
# CORE DIFF ENGINE
# ─────────────────────────────────────────────────────────────────

def _diff(old_lines: list[str], new_lines: list[str],
          name: str, context: int) -> dict:
    matcher   = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    opcodes   = matcher.get_opcodes()

    # ── structured added / removed / unchanged ─────────────────
    added:    list[dict] = []
    removed:  list[dict] = []
    unchanged = 0

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            unchanged += i2 - i1
        elif tag == "insert":
            for j, ln in enumerate(new_lines[j1:j2], start=j1 + 1):
                added.append({"line": j, "text": ln})
        elif tag == "delete":
            for i, ln in enumerate(old_lines[i1:i2], start=i1 + 1):
                removed.append({"line": i, "text": ln})
        elif tag == "replace":
            for i, ln in enumerate(old_lines[i1:i2], start=i1 + 1):
                removed.append({"line": i, "text": ln})
            for j, ln in enumerate(new_lines[j1:j2], start=j1 + 1):
                added.append({"line": j, "text": ln})

    total_old = len(old_lines)
    total_new = len(new_lines)
    n_added   = len(added)
    n_removed = len(removed)
    total_changed = n_added + n_removed
    base = max(total_old, total_new, 1)
    changed_pct = round(total_changed / base * 100, 1)

    # ── unified diff string ────────────────────────────────────
    unified = "\n".join(difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"{name} (old)",
        tofile=f"{name} (new)",
        lineterm="",
        n=context,
    ))

    # ── structured hunks (context-aware groups) ───────────────
    hunks = _build_hunks(old_lines, new_lines, opcodes, context)

    return {
        "name":        name,
        "has_changes": bool(added or removed),
        "added":       added,
        "removed":     removed,
        "unchanged":   unchanged,
        "total_old":   total_old,
        "total_new":   total_new,
        "stats": {
            "added":       n_added,
            "removed":     n_removed,
            "unchanged":   unchanged,
            "changed_pct": changed_pct,
        },
        "hunks":   hunks,
        "unified": unified,
    }


def _build_hunks(old_lines, new_lines, opcodes, context: int) -> list[dict]:
    """
    Group opcodes into hunks with context lines, mirroring what unified_diff does
    but in a structured, machine-readable form.
    """
    # Collect groups (each group = list of opcodes that are close enough to merge)
    groups = list(difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    ).get_grouped_opcodes(context))

    hunks = []
    for group in groups:
        first, last = group[0], group[-1]
        old_start = first[1] + 1      # 1-based
        new_start = first[3] + 1
        old_count = last[2] - first[1]
        new_count = last[4] - first[3]

        lines: list[dict] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for i, ln in enumerate(old_lines[i1:i2], start=i1):
                    lines.append({
                        "op":       " ",
                        "old_line": i + 1,
                        "new_line": j1 + (i - i1) + 1,
                        "text":     ln,
                    })
            elif tag in ("replace", "delete"):
                for i, ln in enumerate(old_lines[i1:i2], start=i1):
                    lines.append({"op": "-", "old_line": i + 1, "new_line": None, "text": ln})
            if tag in ("replace", "insert"):
                for j, ln in enumerate(new_lines[j1:j2], start=j1):
                    lines.append({"op": "+", "old_line": None, "new_line": j + 1, "text": ln})

        hunks.append({
            "old_start": old_start,
            "old_count": old_count,
            "new_start": new_start,
            "new_count": new_count,
            "lines":     lines,
        })

    return hunks


# ─────────────────────────────────────────────────────────────────
# FORMATTERS
# ─────────────────────────────────────────────────────────────────

def _fmt_unified(result: dict) -> str:
    if not result["has_changes"]:
        return f"=== {result['name']}: no changes ==="
    return result["unified"]


def _fmt_compact(result: dict) -> str:
    lines = [f"=== {result['name']} ==="]
    if not result["has_changes"]:
        lines.append("  no changes")
        return "\n".join(lines)

    for h in result["hunks"]:
        ops     = [ln for ln in h["lines"] if ln["op"] != " "]
        n_add   = sum(1 for ln in ops if ln["op"] == "+")
        n_rem   = sum(1 for ln in ops if ln["op"] == "-")
        parts   = []
        if n_rem:
            parts.append(f"-{n_rem}")
        if n_add:
            parts.append(f"+{n_add}")
        tag = ", ".join(parts)
        lines.append(
            f"  @@ old:{h['old_start']}-{h['old_start']+h['old_count']-1}"
            f"  new:{h['new_start']}-{h['new_start']+h['new_count']-1}"
            f"  [{tag}]"
        )
        # show only the changed lines (not context)
        for ln in h["lines"]:
            if ln["op"] != " ":
                num = ln["new_line"] or ln["old_line"]
                lines.append(f"    {ln['op']} {num:>4}: {ln['text']}")

    s = result["stats"]
    lines.append(
        f"\n  Summary: +{s['added']} added, -{s['removed']} removed, "
        f"{s['unchanged']} unchanged  ({s['changed_pct']}% changed)"
    )
    return "\n".join(lines)


def _fmt_side(result: dict) -> str:
    from itertools import zip_longest

    COL = 56  # width of each column (text area)

    def _cell(line_num, text) -> str:
        content = f"{line_num:>4}: {text}" if line_num is not None else ""
        return content if len(content) <= COL else content[:COL - 1] + "…"

    output = [f"=== {result['name']} — side by side ==="]
    output.append(f"{'OLD':<{COL}} | {'NEW'}")
    output.append("-" * (COL * 2 + 3))

    if not result["has_changes"]:
        output.append("  no changes")
        return "\n".join(output)

    for h in result["hunks"]:
        output.append(
            f"@@ old:{h['old_start']}..{h['old_start'] + h['old_count'] - 1}"
            f"  new:{h['new_start']}..{h['new_start'] + h['new_count'] - 1} @@"
        )
        # Walk the hunk lines; group consecutive - / + into change blocks,
        # then zip-pair them so each row shows one old vs one new line.
        i = 0
        hlines = h["lines"]
        while i < len(hlines):
            ln = hlines[i]
            if ln["op"] == " ":
                left  = _cell(ln["old_line"], ln["text"])
                right = _cell(ln["new_line"], ln["text"])
                output.append(f"  {left:<{COL}} | {right}")
                i += 1
            else:
                # Collect all consecutive non-context lines as one change block
                removed, added = [], []
                while i < len(hlines) and hlines[i]["op"] != " ":
                    if hlines[i]["op"] == "-":
                        removed.append(hlines[i])
                    else:
                        added.append(hlines[i])
                    i += 1
                # Zip-pair: each row shows one removed line and one added line
                for rem, add in zip_longest(removed, added):
                    left  = _cell(rem["old_line"], rem["text"]) if rem else ""
                    right = _cell(add["new_line"], add["text"]) if add else ""
                    l_pfx = "-" if rem else " "
                    r_pfx = "+" if add else " "
                    output.append(f"{l_pfx} {left:<{COL}} |{r_pfx} {right}")

    s = result["stats"]
    output.append(
        f"\nSummary: +{s['added']} added  -{s['removed']} removed  "
        f"{s['unchanged']} unchanged  ({s['changed_pct']}% changed)"
    )
    return "\n".join(output)


# ─────────────────────────────────────────────────────────────────
# CLI  (python codediff.py old.c new.c [--style unified|compact|side])
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    args  = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a[2:].split("=")[0]: (a.split("=")[1] if "=" in a else True)
             for a in sys.argv[1:] if a.startswith("--")}

    if len(args) < 2:
        print("Usage: python codediff.py <old_file> <new_file> [--style=unified|compact|side]")
        sys.exit(1)

    style  = flags.get("style", "unified")
    result = diff_files(args[0], args[1])
    print(format_diff(result, style=style))
    sys.exit(0 if not result["has_changes"] else 1)
