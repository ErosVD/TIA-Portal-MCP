"""
tia_tool.core.statement_list
============================
StatementList (STL / AWL network) → readable AWL text.

READ-ONLY representation, same contract as ``core.ladder``: the output
reconstructs the statement list so the AI can audit STL code. It is NOT
meant to be imported back — STL writing stays a TIA GUI activity.

Why this module exists
----------------------
``NetworkSource`` has three possible children: ``StructuredText`` (SCL),
``FlgNet`` (LAD/FBD) and ``StatementList`` (STL). Only the first two were
handled, so STL blocks read as ``[No source available]`` and — worse — STL
networks inside a LAD block vanished without a trace (findings #9 / #10).

Mnemonics
---------
Openness exports *canonical* token names, not the classic AWL glyphs an S7
engineer reads: ``MUL_D`` for ``*D``, ``OPEN_DB`` for ``OPN``, ``Assign``
for ``=``, ``A_BRACK`` for ``A(``. ``_MNEMONIC`` maps the ones that are
unambiguous; anything unmapped is emitted verbatim in its canonical form
rather than guessed at, so an unknown instruction is still readable and
still searchable against the Siemens docs.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Optional

from tia_tool.core.operands import (
    _child, _children, _local, _q, network_header, network_texts,
    render_access,
)

log = logging.getLogger(__name__)

# Canonical Openness token  ->  classic AWL mnemonic.
# Only unambiguous mappings belong here (see module docstring).
_MNEMONIC = {
    # Boolean nesting
    "A_BRACK": "A(", "AN_BRACK": "AN(",
    "O_BRACK": "O(", "ON_BRACK": "ON(",
    "X_BRACK": "X(", "XN_BRACK": "XN(",
    "BRACKET": ")",
    # Assignment / DB open
    "Assign": "=",
    "OPEN_DB": "OPN",
    # No-ops and block-language directives
    "NOP_0": "NOP 0",
    "NOP_1": "NOP 1",
    # Integer (16-bit) maths
    "ADD_I": "+I", "SUB_I": "-I", "MUL_I": "*I", "DIV_I": "/I",
    # Double-integer (32-bit) maths
    "ADD_D": "+D", "SUB_D": "-D", "MUL_D": "*D", "DIV_D": "/D",
    "MOD_D": "MOD",
    # Real maths
    "ADD_R": "+R", "SUB_R": "-R", "MUL_R": "*R", "DIV_R": "/R",
    # Comparisons
    "EQ_I": "==I", "NE_I": "<>I", "GT_I": ">I",
    "LT_I": "<I", "GE_I": ">=I", "LE_I": "<=I",
    "EQ_D": "==D", "NE_D": "<>D", "GT_D": ">D",
    "LT_D": "<D", "GE_D": ">=D", "LE_D": "<=D",
    "EQ_R": "==R", "NE_R": "<>R", "GT_R": ">R",
    "LT_R": "<R", "GE_R": ">=R", "LE_R": "<=R",
    # Timers
    "Pulse": "SP",
    "Extend": "SE",
    "OnDelay": "SD",
    "RetentiveOnDelay": "SS",
    "OffDelay": "SF",
    # Counters
    "CountUp": "CU",
    "CountDown": "CD",
    # Edge evaluation on an edge-memory bit (FP %M50.0 / FN %M50.1)
    "Rise": "FP",
    "Fall": "FN",
    # Address registers. The canonical name spells out the implicit ACCU1
    # operand; classic AWL leaves it implicit. The bare LAR1/LAR2 tokens
    # (immediate form, `LAR1 P#0.0`) already arrive as classic mnemonics.
    "LAR1_ACCU1": "LAR1",
    "LAR2_ACCU1": "LAR2",
    "TAR1_ACCU1": "TAR1",
    "TAR2_ACCU1": "TAR2",
    # Real absolute value
    "ABS_R": "ABS",
}

# Column at which operands line up, so a rendered network reads like the
# AWL editor rather than like prose.
_OPERAND_COLUMN = 8

# Left margin of a statement, and of a CALL's parameter continuation lines.
_STMT_INDENT = " " * 6
_PARAM_INDENT = " " * 14


def _statement_label(stmt: ET.Element) -> str:
    """Jump-label definition carried by this statement, if any."""
    decl = _child(stmt, "LabelDeclaration")
    if decl is None:
        return ""
    label = _child(decl, "Label")
    return label.get("Name", "") if label is not None else ""


def _instance_operand(inst: ET.Element) -> str:
    """Instance DB of a CALL (`<Instance>` holds bare or wrapped Components)."""
    scope = inst.get("Scope", "GlobalVariable")
    sym = _child(inst, "Symbol")
    holder = sym if sym is not None else inst
    comps = [c.get("Name", "?") for c in holder if _local(c.tag) == "Component"]
    if not comps:
        return ""
    first = f"#{comps[0]}" if scope == "LocalVariable" else f'"{comps[0]}"'
    return ".".join([first] + [_q(c) for c in comps[1:]])


def _render_call(acc: ET.Element) -> list[str]:
    """Render `<Access Scope="Call">` as an AWL CALL with its parameter list.

    AWL writes every parameter with `:=` regardless of direction, and the
    export gives no Section attribute here, so `:=` throughout is faithful.
    Generic-instruction template arguments and the instruction version are
    not part of AWL source — they ride along as a trailing comment rather
    than being dropped.
    """
    holder = _child(acc, "Instruction") or _child(acc, "CallInfo")
    if holder is None:
        return ["CALL".ljust(_OPERAND_COLUMN) + "?CALL?"]

    target = _q(holder.get("Name", "?"))
    if not target.startswith('"'):
        target = f'"{holder.get("Name", "?")}"'

    inst = _child(holder, "Instance")
    instance = _instance_operand(inst) if inst is not None else ""
    head = f"{target} , {instance}" if instance else target

    notes = []
    version = holder.get("Version")
    if version:
        notes.append(f"V{version}")
    for tv in _children(holder, "TemplateValue"):
        notes.append(f"{tv.get('Name', '?')}={(tv.text or '').strip()}")

    line = "CALL".ljust(_OPERAND_COLUMN) + head
    if notes:
        line += f"   // {', '.join(notes)}"
    lines = [line]

    params = []
    for pa in _children(holder, "Parameter"):
        inner = _child(pa, "Access")
        params.append((pa.get("Name", "?"),
                       render_access(inner) if inner is not None else "..."))
    if params:
        width = max(len(n) for n, _ in params)
        lines.extend(f"{_PARAM_INDENT}{n.ljust(width)} := {v}"
                     for n, v in params)
    return lines


def _render_statement(stmt: ET.Element) -> list[str]:
    """One ``<StlStatement>`` → one or more lines of AWL."""
    mnemonic = ""
    operands: list[str] = []
    comments: list[str] = []
    call_lines: list[str] = []

    # Children are emitted in document order: token first, then operands.
    for child in stmt:
        loc = _local(child.tag)
        if loc == "StlToken":
            token = child.get("Text", "")
            token = _MNEMONIC.get(token, token)
            if mnemonic:
                # Multi-token statement (rare) — keep every token visible.
                operands.append(token)
            else:
                mnemonic = token
        elif loc == "Access":
            if child.get("Scope") == "Call":
                call_lines = _render_call(child)
            else:
                operands.append(render_access(child))
        elif loc in ("Comment", "LineComment"):
            text = (child.text or "").strip()
            if not text:
                inner = _child(child, "Text")
                text = (inner.text or "").strip() if inner is not None else ""
            if text:
                comments.append(text)
        elif loc == "LabelDeclaration":
            continue          # handled by _statement_label
        elif loc == "StringAttribute":
            continue          # editor metadata, not code

    # A CALL access carries its own mnemonic and parameter block.
    if call_lines:
        if comments:
            call_lines[0] += f"   // {'; '.join(comments)}"
        return call_lines

    if not mnemonic and not operands:
        return []

    line = mnemonic
    if operands:
        line = line.ljust(_OPERAND_COLUMN) + " ".join(operands)
    if comments:
        line = f"{line}   // {'; '.join(comments)}"
    return [line]


def render_statement_list(sl_elem: ET.Element) -> list[str]:
    """Render every statement of one ``<StatementList>``."""
    lines: list[str] = []
    for stmt in _children(sl_elem, "StlStatement"):
        rendered = _render_statement(stmt)
        if not rendered:
            continue
        label = _statement_label(stmt)
        # The label sits in its own left column, AWL-editor style; any
        # continuation lines keep their own indentation.
        head = f"{label}: {rendered[0]}" if label \
            else f"{_STMT_INDENT}{rendered[0]}"
        lines.append(head)
        lines.extend(rendered[1:])
    return lines


def _statement_list_of(cu: ET.Element) -> Optional[ET.Element]:
    attr = _child(cu, "AttributeList")
    ns_el = _child(attr, "NetworkSource") if attr is not None else None
    if ns_el is None:
        return None
    return _child(ns_el, "StatementList")


def render_compile_unit(cu: ET.Element, index: int) -> Optional[str]:
    """Render ONE CompileUnit's StatementList network as AWL text.

    Returns None if this unit holds no StatementList (e.g. an SCL or LAD
    network of a mixed-language block).
    """
    sl = _statement_list_of(cu)
    if sl is None:
        return None
    title, comment = network_texts(cu)
    out = network_header(index, title, comment, suffix="[STL]")
    try:
        stmts = render_statement_list(sl)
        out.extend(stmts if stmts else ["// (empty network)"])
    except Exception as exc:
        log.warning("STL render failed for network %d: %s", index, exc)
        out.append(f"// ?STL-RENDER-FAILED: {exc}")
    return "\n".join(out).rstrip()


def render_stl_block(block_elem: ET.Element) -> Optional[str]:
    """Render every StatementList network of a block as AWL text.

    Returns None if the block has no StatementList networks at all.
    """
    units = [el for el in block_elem.iter()
             if _local(el.tag) == "SW.Blocks.CompileUnit"]
    out: list[str] = []
    for n, cu in enumerate(units, start=1):
        text = render_compile_unit(cu, n)
        if text is not None:
            out.append(text)
            out.append("")
    return "\n".join(out).rstrip() if out else None
