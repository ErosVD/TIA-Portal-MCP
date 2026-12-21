"""
tia_tool.core.operands
======================
Shared operand rendering for every Openness NetworkSource dialect.

FlgNet (LAD/FBD) and StatementList (STL) exports describe their operands with
the *same* ``<Access>`` element, so both renderers share this module: a gap
closed here (absolute addresses, indirect addressing, labels, status word) is
closed for both at once. That sharing is the point — finding #11 existed
because the LAD renderer grew its own private copy of operand handling.

Version-agnostic: every lookup uses local element names (no namespace pins),
so v4/v5 exports both parse.

Operand forms handled
---------------------
  <Symbol>      symbolic access       ->  "DB9".Static_153 / #Temp_0 / x.y[2]
  <Constant>    literal / typed       ->  1, S5T#5S, P#2.0, #MY_CONST
  <Address>     absolute address      ->  %M100.3, %MB120, %DB90.DBD0, %T44
  <Indirect>    indirect addressing   ->  DBW[#Temp_0]
  <Label>       jump target           ->  M131
  <Statusword>  status-word bit       ->  BR, OV, OS
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Optional

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _local(tag: str) -> str:
    return tag.split("}")[-1] if "}" in tag else tag


def _children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in elem if _local(c.tag) == name]


def _child(elem: ET.Element, name: str) -> Optional[ET.Element]:
    for c in elem:
        if _local(c.tag) == name:
            return c
    return None


def _q(name: str) -> str:
    return f'"{name}"' if not _PLAIN_NAME.match(name or "") else name


# ── absolute addresses ────────────────────────────────────────────
#
# `BitOffset` is an absolute BIT offset: byte = //8, bit = %8. The one
# exception is Timer/Counter, where it is the timer/counter number itself.

_AREA_PREFIX = {
    "Input": "I",
    "Output": "Q",
    "Memory": "M",
    "Local": "L",
    "PeripheryInput": "PI",
    "PeripheryOutput": "PQ",
}

_COUNTED_AREAS = {"Timer": "T", "Counter": "C"}

# Areas that spell the width letter even for bits (%DB1.DBX0.3), unlike
# marker/IO areas which do not (%M100.3, never %MX100.3).
_BLOCK_AREAS = {"DB", "DI"}

_TYPE_BITS = {
    "Bool": 1,
    "Byte": 8, "SInt": 8, "USInt": 8, "Char": 8,
    "Word": 16, "Int": 16, "UInt": 16, "Date": 16, "S5Time": 16,
    "DWord": 32, "DInt": 32, "UDInt": 32, "Real": 32,
    "Time": 32, "Time_Of_Day": 32, "TOD": 32,
}

_BITS_SUFFIX = {8: "B", 16: "W", 32: "D"}

# <Indirect Width="..."> uses its own vocabulary, not a datatype name.
_WIDTH_SUFFIX = {"Bit": "X", "Byte": "B", "Word": "W",
                 "Double": "D", "DWord": "D"}


def render_address(addr: ET.Element) -> str:
    """Render an ``<Address>`` element as TIA absolute-address syntax."""
    area = addr.get("Area", "")
    dtype = addr.get("Type", "")
    raw = addr.get("BitOffset")

    try:
        offset = int(raw)
    except (TypeError, ValueError):
        return _addr_fallback(addr)

    # Timers/counters are numbered, not bit-addressed.
    if area in _COUNTED_AREAS:
        return f"%{_COUNTED_AREAS[area]}{offset}"

    bits = _TYPE_BITS.get(dtype)
    if bits is None:
        return _addr_fallback(addr)
    byte, bit = divmod(offset, 8)

    if area in _BLOCK_AREAS:
        if area == "DB":
            number = addr.get("BlockNumber")
            # No block number = "currently open DB" (after OPN) — classic
            # AWL writes it bare, and there is no %DBn to prefix with.
            head = f"%DB{number}.DB" if number and number != "0" else "DB"
        else:
            head = "%DI"
        if bits == 1:
            return f"{head}X{byte}.{bit}"
        return f"{head}{_BITS_SUFFIX[bits]}{byte}"

    prefix = _AREA_PREFIX.get(area)
    if prefix is None:
        return _addr_fallback(addr)
    if bits == 1:
        return f"%{prefix}{byte}.{bit}"
    return f"%{prefix}{_BITS_SUFFIX[bits]}{byte}"


def _addr_fallback(addr: ET.Element) -> str:
    """Loud, lossless marker for an address shape we do not know yet.

    Never silently drop the operand: keep every attribute visible so the
    reader can decode it by hand and the gap can be closed later.
    """
    shown = ",".join(f"{k}={v}" for k, v in sorted(addr.attrib.items()))
    return f"?ADDR:{shown}?"


def render_indirect(ind: ET.Element) -> str:
    """Render an ``<Indirect>`` operand in classic AWL bracket syntax.

    Two distinct forms share this element:

      memory-indirect    <Indirect Width="Word" Area="DB">        -> DBW[#Temp_0]
                           <Access>…</Access>
      register-indirect  <Indirect Width="Double" Area="DB"       -> DBD[AR1,P#6380.0]
                         Register="AR1" BitOffset="51040" />

    In the register form ``BitOffset`` is the pointer constant carried in the
    brackets, not an address of its own — bits, so ``P#byte.bit``.
    """
    area = ind.get("Area", "")
    width = ind.get("Width", "")
    suffix = _WIDTH_SUFFIX.get(width)
    prefix = "DB" if area == "DB" else "DI" if area == "DI" \
        else _AREA_PREFIX.get(area)
    if suffix is None or prefix is None:
        return _indirect_fallback(ind)

    register = ind.get("Register")
    if register:
        try:
            offset = int(ind.get("BitOffset") or 0)
        except (TypeError, ValueError):
            return _indirect_fallback(ind)
        byte, bit = divmod(offset, 8)
        return f"{prefix}{suffix}[{register},P#{byte}.{bit}]"

    inner = _child(ind, "Access")
    if inner is None:
        return _indirect_fallback(ind)
    return f"{prefix}{suffix}[{render_access(inner)}]"


def _indirect_fallback(ind: ET.Element) -> str:
    shown = ",".join(f"{k}={v}" for k, v in sorted(ind.attrib.items()))
    return f"?INDIRECT:{shown}?"


# ── <Access> ──────────────────────────────────────────────────────

def render_access(acc: ET.Element) -> str:
    """Render one ``<Access>`` operand, whatever dialect it came from."""
    scope = acc.get("Scope", "")

    sym = _child(acc, "Symbol")
    if sym is not None:
        comps = []
        for c in sym:
            if _local(c.tag) != "Component":
                continue
            name = c.get("Name", "?")
            # Array subscripts live as nested <Access> children of the
            # Component (AccessModifier="Array").
            idx = [render_access(a) for a in c if _local(a.tag) == "Access"]
            comps.append((name, f"[{', '.join(idx)}]" if idx else ""))
        if not comps:
            return "?OPERAND?"
        name0, sub0 = comps[0]
        if scope == "LocalVariable":
            first = (f'#"{name0}"' if not _PLAIN_NAME.match(name0)
                     else f"#{name0}") + sub0
        elif scope == "LocalConstant":
            first = f"#{name0}{sub0}"
        else:
            first = f'"{name0}"{sub0}'
        return ".".join([first] + [_q(n) + s for n, s in comps[1:]])

    const = _child(acc, "Constant")
    if const is not None:
        cname = const.get("Name")
        if cname:
            return f"#{cname}"
        cv = _child(const, "ConstantValue")
        if cv is not None and cv.text:
            return cv.text

    addr = _child(acc, "Address")
    if addr is not None:
        return render_address(addr)

    ind = _child(acc, "Indirect")
    if ind is not None:
        return render_indirect(ind)

    label = _child(acc, "Label")
    if label is not None:
        return label.get("Name", "?LABEL?")

    status = _child(acc, "Statusword")
    if status is not None:
        return status.get("Combination") or status.get("Name") or "?STATUSWORD?"

    return f"?OPERAND:{scope}?"


# ── network titles / comments ─────────────────────────────────────

def network_texts(compile_unit: ET.Element) -> tuple[str, str]:
    """(title, comment) of a network CompileUnit — same for every dialect."""
    title = comment = ""
    obj = _child(compile_unit, "ObjectList")
    if obj is None:
        return title, comment
    for mlt in _children(obj, "MultilingualText"):
        which = mlt.get("CompositionName", "")
        text = ""
        for item_list in _children(mlt, "ObjectList"):
            for item in _children(item_list, "MultilingualTextItem"):
                attr = _child(item, "AttributeList")
                if attr is None:
                    continue
                t = _child(attr, "Text")
                if t is not None and t.text and not text:
                    text = t.text.strip()
        if which == "Title":
            title = text
        elif which == "Comment":
            comment = text
    return title, comment


def network_header(index: int, title: str, comment: str,
                   suffix: str = "") -> list[str]:
    """Standard `// ---- Network N : Title ----` header block."""
    header = f"// ---- Network {index}"
    if title:
        header += f" : {title}"
    header += " ----"
    if suffix:
        header += f"  {suffix}"
    out = [header]
    if comment:
        out.extend(f"//   {line}" for line in comment.splitlines())
    return out
