"""
tia_tool.core.preprocessor
===========================
Converts TIA Portal Openness XML export files to clean SCL text.
Pure translation layer — no TIA Portal connection required.

Public API
----------
  parse_xml(xml_path)  -> BlockInfo | None
  to_scl(block_info)   -> str
  process_folder(xml_dir, scl_dir) -> list[BlockInfo]
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

# A "plain" SCL identifier needs no quotes; anything else (spaces, /, &, -, …)
# must be rendered quoted or the output is not valid SCL.
_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _needs_quotes(name: str) -> bool:
    return not _PLAIN_NAME.match(name or "")


def _q(name: str) -> str:
    """Quote an identifier only if SCL requires it."""
    return f'"{name}"' if _needs_quotes(name) else name

# ── XML namespaces ────────────────────────────────────────────────
_SCL_NS   = "http://www.siemens.com/automation/Openness/SW/NetworkSource/StructuredText/v4"
_IFACE_NS = "http://www.siemens.com/automation/Openness/SW/Interface/v5"


@dataclass
class BlockInfo:
    """Structured representation of one TIA Portal block."""
    name:      str
    number:    Optional[str]
    type:      str           # FC, FB, OB, GlobalDB, InstanceDB …
    language:  str           # SCL, LAD, FBD, DB …
    scl:       Optional[str] = None
    interface: Optional[str] = None


@dataclass
class UdtInfo:
    """Structured representation of one TIA Portal UDT."""
    name: str
    scl:  str


# ── SCL reconstruction from tokenized XML ────────────────────────

def _local(tag: str) -> str:
    return tag.split("}")[-1] if "}" in tag else tag


def _emit_children(elem: ET.Element) -> str:
    return "".join(_emit_node(c) for c in elem)


def _emit_symbol(sym: ET.Element, scope: str) -> str:
    parts: list[str] = []
    first = True
    for child in sym:
        loc = _local(child.tag)
        if loc == "Component":
            name      = child.get("Name", "?")
            subscript = _emit_children(child)
            if first:
                if scope == "GlobalVariable":
                    parts.append(f'"{name}"')       # globals: always quoted in SCL
                elif scope == "LocalVariable":
                    parts.append(f'#"{name}"' if _needs_quotes(name) else f"#{name}")
                else:
                    parts.append(_q(name))
                first = False
            else:
                # path components after a dot need quoting too (#x."ON/OFF")
                parts.append(_q(name))
            parts.append(subscript)
        elif loc == "Token":
            parts.append(child.get("Text", ""))
    return "".join(parts)


def _emit_node(elem: ET.Element) -> str:
    loc = _local(elem.tag)

    if loc == "Token":
        return elem.get("Text", "")

    elif loc == "Blank":
        return " " * int(elem.get("Num", 1))

    elif loc == "NewLine":
        return "\n" * int(elem.get("Num", 1))

    elif loc == "LineComment":
        text_elem = elem.find(f"{{{_SCL_NS}}}Text")
        raw       = (text_elem.text or "") if text_elem is not None else ""
        return "\n".join("//" + line for line in raw.split("\n")) + "\n"

    elif loc == "Access":
        scope = elem.get("Scope", "")
        if scope == "LiteralConstant":
            cv = elem.find(f".//{{{_SCL_NS}}}ConstantValue")
            return cv.text if (cv is not None and cv.text) else "?CONST?"
        elif scope == "Call":
            ci = elem.find(f"{{{_SCL_NS}}}CallInfo")
            if ci is not None:
                return _emit_children(ci)
            # Instruction-style calls: multi-instance ('#tim(...)' — no Name),
            # global-instance ('"tim".TON(...)' — Name="TON"), and standalone
            # instructions/conversions ('SHR(...)', 'WORD_TO_INT(...)').
            inst = elem.find(f"{{{_SCL_NS}}}Instruction")
            if inst is not None:
                return inst.get("Name", "") + _emit_children(inst)
            return "?CALL?"
        else:
            sym = elem.find(f"{{{_SCL_NS}}}Symbol")
            if sym is not None:
                return _emit_symbol(sym, scope)
            # LocalConstant ('#MY_CONST') and TypedConstant ('T#20s') carry a
            # <Constant> child instead of a <Symbol>.
            const = elem.find(f"{{{_SCL_NS}}}Constant")
            if const is not None:
                cname = const.get("Name")
                if cname:
                    return f'#"{cname}"' if _needs_quotes(cname) else f"#{cname}"
                cv = const.find(f"{{{_SCL_NS}}}ConstantValue")
                if cv is not None and cv.text:
                    return cv.text
            # ENO / EN and friends.
            pv = elem.find(f"{{{_SCL_NS}}}PredefinedVariable")
            if pv is not None:
                return pv.get("Name", "")
            # Type references in expressions, e.g. 'TypeOf(x) = Byte'.
            dt = elem.find(f"{{{_SCL_NS}}}DataType")
            if dt is not None and dt.text:
                return dt.text
            # Self-diagnosing fallback: name the scope we failed to render.
            return f"?SYM:{scope}?"

    elif loc == "CallInfo":
        return _emit_children(elem)

    elif loc == "Instance":
        sym = elem.find(f"{{{_SCL_NS}}}Symbol")
        if sym is not None:
            return _emit_symbol(sym, elem.get("Scope", "GlobalVariable"))
        # FC/FB CallInfo instances hold bare <Component> children (no <Symbol>
        # wrapper) — emit them with proper scope prefix/quoting.
        return _emit_symbol(elem, elem.get("Scope", "GlobalVariable"))

    elif loc == "Parameter":
        return elem.get("Name", "") + _emit_children(elem)

    elif loc == "Component":
        return elem.get("Name", "?") + _emit_children(elem)

    elif loc in ("Symbol", "StructuredText", "Text"):
        return _emit_children(elem)

    elif loc == "ConstantValue":
        return elem.text or ""

    else:
        return _emit_children(elem)


def _reconstruct_scl(compile_unit: ET.Element) -> Optional[str]:
    st = compile_unit.find(
        f"./AttributeList/NetworkSource/{{{_SCL_NS}}}StructuredText"
    )
    if st is None:
        return None
    return _emit_node(st).strip()


# ── interface extraction ──────────────────────────────────────────

def _member_comment(m: ET.Element) -> str:
    """This member's own comment (direct child only — never a nested member's)."""
    for mlt in m.findall(f"./{{{_IFACE_NS}}}Comment/{{{_IFACE_NS}}}MultiLanguageText"):
        if mlt.get("Lang") == "en-US" and mlt.text:
            return mlt.text.strip()
    for mlt in m.findall(f"./{{{_IFACE_NS}}}Comment/{{{_IFACE_NS}}}MultiLanguageText"):
        if mlt.text:
            return mlt.text.strip()
    return ""


def _member_children(m: ET.Element) -> list[ET.Element]:
    """Nested members: direct children (UDT XML style) plus Sections-wrapped
    children (DB XML style — UDT-typed member expansion)."""
    kids = m.findall(f"./{{{_IFACE_NS}}}Member")
    for sec in m.findall(f"./{{{_IFACE_NS}}}Sections/{{{_IFACE_NS}}}Section"):
        kids.extend(sec.findall(f"./{{{_IFACE_NS}}}Member"))
    return kids


def _array_dims(datatype: str) -> int:
    """Number of dimensions if the datatype is an Array declaration, else 0."""
    dt = datatype.strip()
    if not dt.lower().startswith("array["):
        return 0
    head = dt[: dt.find("]")]
    return head.count("..")


def _subelement_expr(chain: list[tuple[str, int]], path: str) -> str:
    """Build 'RackImg[0].IP[3]' from the member chain and a Subelement Path.

    chain: [(name, array_dims), ...] outermost member → this member.
    Path components are consumed in order by each array member's dimensions.
    """
    comps = [c for c in (path or "").split(",") if c != ""]
    parts: list[str] = []
    for name, dims in chain:
        seg = _q(name)
        if dims and comps:
            take, comps = comps[:dims], comps[dims:]
            seg += "[" + ",".join(take) + "]"
        parts.append(seg)
    expr = ".".join(parts)
    if comps:  # leftovers (unexpected shape) — keep them visible, not lost
        expr += "[" + ",".join(comps) + "]"
    return expr


def _collect_subelements(m: ET.Element, chain: list[tuple[str, int]],
                         assigns: list[str]):
    """Collect start-value overrides on m and all nested members.

    TIA writes them in two different shapes and BOTH must be read:

      <Subelement Path="9"><StartValue>   array element override
                                          (e.g. RackImg[9].UnicID)
      <Member><StartValue>                nested struct / UDT member
                                          override (e.g. the ID inside a
                                          TCON_IP_v4 inside a UDT-typed
                                          member: Client.connect.ID)

    Only the Subelement shape used to be collected, so start values set on
    a nested scalar member — every connection ID, port and InterfaceId in a
    TCON_IP_v4 — were silently dropped from the rendered output. A DB then
    read back as if those fields had never been configured.
    """
    sv = m.find(f"./{{{_IFACE_NS}}}StartValue")
    if sv is not None and sv.text:
        assigns.append(f"{_subelement_expr(chain, '')} := {sv.text};")
    for sub in m.findall(f"./{{{_IFACE_NS}}}Subelement"):
        sv = sub.find(f"./{{{_IFACE_NS}}}StartValue")
        if sv is not None and sv.text:
            assigns.append(f"{_subelement_expr(chain, sub.get('Path', ''))} := {sv.text};")
    for kid in _member_children(m):
        kid_chain = chain + [(kid.get("Name", ""), _array_dims(kid.get("Datatype", "")))]
        _collect_subelements(kid, kid_chain, assigns)


def _render_member(m: ET.Element, indent: int, chain: list[tuple[str, int]],
                   assigns: list[str]) -> list[str]:
    """Render one interface member (recursing into anonymous Structs) and
    collect array/nested start-value overrides into `assigns`."""
    name    = m.get("Name", "")
    dtype   = m.get("Datatype", "")
    pad     = " " * indent
    comment = _member_comment(m)
    suffix  = f"  // {comment}" if comment else ""
    my_chain = chain + [(name, _array_dims(dtype))]

    # Subelement overrides live on this member (and possibly nested ones).
    for sub in m.findall(f"./{{{_IFACE_NS}}}Subelement"):
        sv = sub.find(f"./{{{_IFACE_NS}}}StartValue")
        if sv is not None and sv.text:
            assigns.append(f"{_subelement_expr(my_chain, sub.get('Path', ''))} := {sv.text};")

    if dtype.strip().strip('"').lower() == "struct":
        lines = [f"{pad}{_q(name)} : Struct{suffix}"]
        for kid in _member_children(m):
            lines.extend(_render_member(kid, indent + 4, my_chain, assigns))
        lines.append(f"{pad}END_STRUCT;")
        return lines

    sv = m.find(f"./{{{_IFACE_NS}}}StartValue")
    init = f" := {sv.text}" if (sv is not None and sv.text) else ""
    # UDT-typed members carry their type's expansion as nested sections —
    # don't render it (the type definition owns that), but do collect any
    # per-member start-value overrides hiding inside.
    for kid in _member_children(m):
        kid_chain = my_chain + [(kid.get("Name", ""), _array_dims(kid.get("Datatype", "")))]
        _collect_subelements(kid, kid_chain, assigns)
    return [f"{pad}{_q(name)} : {dtype}{init};{suffix}"]


def _extract_interface(block_elem: ET.Element) -> Optional[str]:
    iface    = block_elem.find("AttributeList/Interface")
    if iface is None:
        return None
    sections = iface.find(f"{{{_IFACE_NS}}}Sections")
    if sections is None:
        return None

    lines: list[str] = []
    assigns: list[str] = []
    for section in sections.findall(f"{{{_IFACE_NS}}}Section"):
        sec_name = section.get("Name", "")
        members  = section.findall(f"{{{_IFACE_NS}}}Member")
        if not members:
            continue
        lines.append(f"// [{sec_name}]")
        for m in members:
            lines.extend(_render_member(m, 4, [], assigns))
    if assigns:
        lines.append("// [Start values]")
        lines.extend(f"    {a}" for a in assigns)
    return "\n".join(lines) if lines else None


# ── public API ────────────────────────────────────────────────────

def parse_xml(xml_path: str | Path) -> Optional[BlockInfo]:
    """
    Parse one TIA Portal XML export and return a BlockInfo.
    Returns None if the file contains no recognisable block.
    """
    tree = ET.parse(str(xml_path))
    root = tree.getroot()

    block_elem = block_type = None
    for child in root:
        loc = _local(child.tag)
        if loc.startswith("SW.Blocks."):
            block_elem = child
            block_type = loc.replace("SW.Blocks.", "")
            break
    if block_elem is None:
        return None

    attr = block_elem.find("AttributeList")
    if attr is None:
        return None

    def _ga(name: str) -> Optional[str]:
        el = attr.find(name)
        return el.text if (el is not None and el.text) else None

    name     = _ga("Name") or Path(xml_path).stem
    number   = _ga("Number")
    language = _ga("ProgrammingLanguage")

    # Render every network (CompileUnit) by its own content, in order.
    # NetworkSource has three possible dialects and the block-level
    # ProgrammingLanguage attribute is NOT authoritative — language is set
    # per network, so any block can mix SCL / LAD / STL. A network whose
    # dialect we cannot render must say so loudly: silently skipping it
    # produced output that looked complete while content was missing
    # (findings #9 / #10).
    from tia_tool.core.ladder import render_compile_unit as _render_lad
    from tia_tool.core.statement_list import (
        render_compile_unit as _render_stl,
    )
    parts: list[str] = []
    has_lad = False
    has_stl = False
    n = 0
    for cu in block_elem.findall(".//SW.Blocks.CompileUnit"):
        n += 1
        code = _reconstruct_scl(cu)
        if code is not None:
            parts.append(code)
            continue

        rendered = None
        for label, renderer in (("LAD", _render_lad), ("STL", _render_stl)):
            try:
                rendered = renderer(cu, n)
            except Exception as exc:
                log.warning("%s rendering failed for '%s' network %d: %s",
                            label, name, n, exc)
                rendered = None
            if rendered is not None:
                has_lad = has_lad or label == "LAD"
                has_stl = has_stl or label == "STL"
                break

        if rendered is not None:
            parts.append(rendered)
        else:
            parts.append(f"// ---- Network {n} ----\n"
                         f"// ?UNRENDERED-NETWORK: no SCL, FlgNet or "
                         f"StatementList source found in this CompileUnit")

    scl_text = "\n\n".join(parts) if parts else None
    if scl_text and (has_lad or has_stl):
        dialects = " + ".join(d for d, on in
                              (("LAD/FBD", has_lad), ("STL", has_stl)) if on)
        scl_text = (f"// [{dialects} networks rendered as logic - READ-ONLY "
                    "representation, not importable]\n" + scl_text)

    return BlockInfo(
        name      = name,
        number    = number,
        type      = block_type,
        language  = language,
        scl       = scl_text,
        interface = _extract_interface(block_elem),
    )


def to_scl(info: BlockInfo) -> str:
    """
    Render a BlockInfo as a clean, human/AI-readable SCL text file.
    """
    lines: list[str] = [
        f"// Block : {info.name}",
        f"// Type  : {info.type}   #{info.number}   Lang: {info.language}",
        "",
    ]
    if info.interface:
        lines += ["// -- INTERFACE --", info.interface, ""]
    if info.scl:
        lines += ["// -- SOURCE --", info.scl]
    elif info.language in ("LAD", "FBD", "GRAPH"):
        lines.append("// [Graphical block - no text source]")
    elif info.language == "DB":
        lines.append("// [Data block - see interface above]")
    else:
        lines.append("// [No source available]")
    return "\n".join(lines)


def _collect_udt_members(section: ET.Element, indent: int = 4,
                         assigns: Optional[list[str]] = None) -> list[str]:
    """Collect member lines from a UDT Section element.

    Uses the same recursive renderer as block interfaces so nested anonymous
    Structs, start values, and identifier quoting behave identically.
    """
    if assigns is None:
        assigns = []
    lines: list[str] = []
    for member in section.findall(f"{{{_IFACE_NS}}}Member"):
        lines.extend(_render_member(member, indent, [], assigns))
    return lines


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
    elem_assigns: list[str] = []
    if iface is not None:
        sections = iface.find(f"{{{_IFACE_NS}}}Sections")
        if sections is not None:
            for section in sections.findall(f"{{{_IFACE_NS}}}Section"):
                members.extend(_collect_udt_members(section, assigns=elem_assigns))

    # Extract comment
    comment = ""
    comment_elem = udt_elem.find(
        ".//MultilingualText[@CompositionName='Comment']"
        "//MultilingualTextItem/AttributeList/Text"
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
    if elem_assigns:
        # TYPE syntax cannot express per-element defaults — keep them visible.
        lines.append("// [Element start values]")
        lines.extend(f"//   {a}" for a in elem_assigns)

    return UdtInfo(name=name, scl="\n".join(lines))


def process_folder(xml_dir: str | Path, scl_dir: str | Path) -> list[BlockInfo]:
    """
    Process every .xml file in xml_dir and write .scl files to scl_dir.
    Returns the list of successfully parsed BlockInfos.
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


def _safe_name(name: str) -> str:
    return name.replace("/", "_").replace('"', "").replace("\\", "_")
