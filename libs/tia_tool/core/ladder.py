"""
tia_tool.core.ladder
====================
FlgNet (LAD/FBD network) → readable, SCL-flavored logic text.

READ-ONLY representation: the output reconstructs each network's boolean
rail logic (contacts/coils), data moves, comparators and block calls as
SCL-style statements so the AI can audit graphical code. It is NOT meant
to be imported back — LAD writing stays a TIA GUI activity for now.

Version-agnostic: all element lookups use local names (no namespace pins),
so FlgNet v4/v5 exports both parse.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Optional

# Operand rendering is shared with the STL renderer — FlgNet and
# StatementList exports use the same <Access> element, so absolute
# addresses, indirect addressing, labels and status-word bits are
# handled once, in core.operands, for both dialects.
from tia_tool.core.operands import (
    _child, _children, _local, _q, _PLAIN_NAME,
    network_header, network_texts,
    render_access as _render_access,
)

log = logging.getLogger(__name__)

# Ports considered OUTPUTS of their part (rail/data sources).
_SOURCE_PORTS = {"out", "eno", "q", "et", "cv", "qu", "qd", "ret_val",
                 "ndr", "dr", "done", "busy", "error", "status"}


class _Network:
    """One FlgNet network: parts + wires + expression reconstruction."""

    def __init__(self, flgnet: ET.Element):
        self.access: dict[str, str] = {}
        self.parts: dict[str, ET.Element] = {}     # uid -> <Part>/<Call>
        self.kind: dict[str, str] = {}             # uid -> part name / "Call"
        self.wires: list[list[tuple]] = []         # wire -> endpoints
        parts_el = _child(flgnet, "Parts")
        if parts_el is not None:
            for el in parts_el:
                loc = _local(el.tag)
                uid = el.get("UId", "")
                if loc == "Access":
                    self.access[uid] = _render_access(el)
                elif loc == "Part":
                    self.parts[uid] = el
                    self.kind[uid] = el.get("Name", "?")
                elif loc == "Call":
                    self.parts[uid] = el
                    self.kind[uid] = "Call"
        wires_el = _child(flgnet, "Wires")
        if wires_el is not None:
            for w in _children(wires_el, "Wire"):
                eps = []
                for ep in w:
                    loc = _local(ep.tag)
                    if loc == "Powerrail":
                        eps.append(("rail", None, None))
                    elif loc == "IdentCon":
                        eps.append(("ident", ep.get("UId", ""), None))
                    elif loc == "NameCon":
                        eps.append(("port", ep.get("UId", ""),
                                    ep.get("Name", "")))
                    elif loc == "OpenCon":
                        eps.append(("open", None, None))
                self.wires.append(eps)

    # ── helpers ──────────────────────────────────────────────────

    def _call_output_params(self, uid: str) -> set[str]:
        ci = _child(self.parts[uid], "CallInfo")
        outs = set()
        if ci is not None:
            for pa in _children(ci, "Parameter"):
                if pa.get("Section") in ("Output", "Return"):
                    outs.add(pa.get("Name", "").lower())
        return outs

    def _is_source(self, ep: tuple, for_uid: str) -> bool:
        """Is this endpoint a value SOURCE for some other part's input?"""
        typ, uid, port = ep
        if typ in ("rail", "ident"):
            return True
        if typ != "port" or uid == for_uid:
            return False
        p = (port or "").lower()
        if p in _SOURCE_PORTS or p.startswith("out"):
            return True
        if self.kind.get(uid) == "Call" and p in self._call_output_params(uid):
            return True
        return False

    def _sources_for(self, uid: str, port: str) -> list[tuple]:
        found = []
        for eps in self.wires:
            if ("port", uid, port) in eps:
                found.extend(ep for ep in eps
                             if ep != ("port", uid, port)
                             and self._is_source(ep, uid))
        return found

    def _operand_at(self, uid: str, port: str) -> str:
        """Operand text wired into a port (Access expected)."""
        for eps in self.wires:
            if ("port", uid, port) in eps:
                for typ, ouid, _ in eps:
                    if typ == "ident":
                        return self.access.get(ouid, "?OPERAND?")
        return "..."

    def _value_at(self, uid: str, ports: tuple[str, ...]) -> str:
        """Value feeding any of `ports` (first one that is wired).

        Comparator boxes name their operand pins `in1`/`in2` in FlgNet;
        `operand1`/`operand2` is accepted too so both spellings render.
        A pin driven by another box (e.g. an ADD feeding a compare) falls
        back to that box's output reference instead of `...`.
        """
        for port in ports:
            op = self._operand_at(uid, port)
            if op != "...":
                return op
        for port in ports:
            for eps in self.wires:
                if ("port", uid, port) in eps:
                    for typ, ouid, oport in eps:
                        if typ == "port" and ouid != uid:
                            return f"{self._part_label(ouid)}.{oport}"
        return "..."

    def _targets_at(self, uid: str, port: str) -> list[str]:
        """All operands receiving a part's output port."""
        out = []
        for eps in self.wires:
            if ("port", uid, port) in eps:
                for typ, ouid, _ in eps:
                    if typ == "ident":
                        out.append(self.access.get(ouid, "?OPERAND?"))
        return out

    def _negated(self, part: ET.Element, port: str) -> bool:
        return any(_local(c.tag) == "Negated" and c.get("Name") == port
                   for c in part)

    # ── boolean expression reconstruction ────────────────────────

    def expr_in(self, uid: str, port: str, depth: int = 0) -> str:
        if depth > 60:
            return "?LOOP?"
        sources = self._sources_for(uid, port)
        if not sources:
            return "TRUE" if port == "en" else "..."
        exprs = [self.expr_src(ep, depth + 1) for ep in sources]
        exprs = [e for e in exprs if e]
        if len(exprs) == 1:
            return exprs[0]
        return "(" + " OR ".join(exprs) + ")"

    def expr_src(self, ep: tuple, depth: int = 0) -> str:
        typ, uid, port = ep
        if typ == "rail":
            return "TRUE"
        if typ == "ident":
            return self.access.get(uid, "?OPERAND?")
        if typ != "port":
            return "..."
        kind = self.kind.get(uid, "?")
        part = self.parts.get(uid)
        if kind == "Contact":
            base = self.expr_in(uid, "in", depth + 1)
            op = self._operand_at(uid, "operand")
            term = f"NOT {op}" if self._negated(part, "operand") else op
            return term if base == "TRUE" else f"{base} AND {term}"
        if kind in ("PContact", "NContact"):
            # Edge contacts: rail input port is 'pre' (plus an edge-memory
            # 'bit' port that we omit from the logic view).
            base = self.expr_in(uid, "pre", depth + 1)
            if base == "...":
                base = self.expr_in(uid, "in", depth + 1)
            op = self._operand_at(uid, "operand")
            fn = "P_EDGE" if kind == "PContact" else "N_EDGE"
            term = f"{fn}({op})"
            return term if base in ("TRUE", "...") else f"{base} AND {term}"
        if kind == "O":
            ins = sorted({p for eps in self.wires for t, u, p in eps
                          if t == "port" and u == uid and p.lower().startswith("in")})
            exprs = [self.expr_in(uid, p, depth + 1) for p in ins]
            return "(" + " OR ".join(e for e in exprs if e != "...") + ")"
        if kind in ("Eq", "Ne", "Gt", "Ge", "Lt", "Le"):
            sym = {"Eq": "=", "Ne": "<>", "Gt": ">", "Ge": ">=",
                   "Lt": "<", "Le": "<="}[kind]
            a = self._value_at(uid, ("in1", "operand1"))
            b = self._value_at(uid, ("in2", "operand2"))
            base = self.expr_in(uid, "pre", depth + 1)
            cmp_ = f"({a} {sym} {b})"
            return cmp_ if base in ("TRUE", "...") else f"{base} AND {cmp_}"
        if (port or "").lower() == "eno":
            return self.expr_in(uid, "en", depth + 1)     # ENO follows EN chain
        # Rail sourced from an instruction/call output (e.g. TON.Q)
        label = self._part_label(uid)
        return f"{label}.{port}"

    @staticmethod
    def _instance_name(container: ET.Element) -> str:
        """Instance operand from an <Instance> (Components may be direct
        children or wrapped in <Symbol>, scope decides # vs quotes)."""
        scope = container.get("Scope", "GlobalVariable")
        sym = _child(container, "Symbol")
        holder = sym if sym is not None else container
        comps = [c.get("Name", "?") for c in holder
                 if _local(c.tag) == "Component"]
        if not comps:
            return ""
        if scope == "LocalVariable":
            first = f'#"{comps[0]}"' if not _PLAIN_NAME.match(comps[0]) else f"#{comps[0]}"
        else:
            first = f'"{comps[0]}"'
        return ".".join([first] + [_q(c) for c in comps[1:]])

    def _part_label(self, uid: str) -> str:
        part = self.parts.get(uid)
        kind = self.kind.get(uid, "?")
        if kind == "Call" and part is not None:
            ci = _child(part, "CallInfo")
            if ci is not None:
                inst = _child(ci, "Instance")
                if inst is not None:
                    name = self._instance_name(inst)
                    if name:
                        return name
                return _q(ci.get("Name", "Call"))
        inst = _child(part, "Instance") if part is not None else None
        if inst is not None:
            name = self._instance_name(inst)
            if name:
                return name
        return kind

    # ── statements (sinks) ───────────────────────────────────────

    def _wired_ports(self, uid: str) -> list[str]:
        seen, ports = set(), []
        for eps in self.wires:
            for typ, u, p in eps:
                if typ == "port" and u == uid and p not in seen:
                    seen.add(p)
                    ports.append(p)
        return ports

    def _stmt_conditional(self, cond: str, body: str) -> str:
        if cond in ("TRUE", "..."):
            return f"{body};"
        return f"IF {cond} THEN {body}; END_IF;"

    def _render_call(self, uid: str) -> str:
        part = self.parts[uid]
        kind = self.kind[uid]
        cond = self.expr_in(uid, "en")
        args = []
        if kind == "Call":
            ci = _child(part, "CallInfo")
            callee = self._part_label(uid)
            out_params = self._call_output_params(uid)
            for pa in (_children(ci, "Parameter") if ci is not None else []):
                pname = pa.get("Name", "")
                if pname.lower() in ("en", "eno"):
                    continue
                if pname.lower() in out_params:
                    tgts = self._targets_at(uid, pname)
                    if tgts:
                        args.append(f"{pname} => {tgts[0]}")
                else:
                    src = self._operand_at(uid, pname)
                    if src == "...":
                        expr = self.expr_in(uid, pname)
                        if expr != "...":
                            src = expr
                    if src != "...":
                        args.append(f"{pname} := {src}")
        else:
            # Instruction part (TON, MB_SERVER, ...): wire-driven ports.
            callee = f"{self._part_label(uid)}.{kind}" \
                if self._part_label(uid) != kind else kind
            for pname in self._wired_ports(uid):
                pl = pname.lower()
                if pl in ("en", "eno"):
                    continue
                if pl in _SOURCE_PORTS or pl.startswith("out"):
                    tgts = self._targets_at(uid, pname)
                    if tgts:
                        args.append(f"{pname} => {tgts[0]}")
                else:
                    src = self._operand_at(uid, pname)
                    if src == "...":
                        expr = self.expr_in(uid, pname)
                        src = expr
                    if src != "...":
                        args.append(f"{pname} := {src}")
        body = f"{callee}({', '.join(args)})"
        return self._stmt_conditional(cond, body)

    def render(self) -> list[str]:
        stmts: list[str] = []
        handled_kinds = {"Coil", "SCoil", "RCoil", "Move", "Call"}
        for uid in self.parts:
            kind = self.kind[uid]
            part = self.parts[uid]
            if kind == "Coil":
                op = self._operand_at(uid, "operand")
                cond = self.expr_in(uid, "in")
                if self._negated(part, "operand"):
                    cond = f"NOT ({cond})"
                stmts.append(f"{op} := {cond};")
            elif kind == "SCoil":
                op = self._operand_at(uid, "operand")
                cond = self.expr_in(uid, "in")
                stmts.append(self._stmt_conditional(cond, f"{op} := TRUE")
                             + "  // SET (latch)")
            elif kind == "RCoil":
                op = self._operand_at(uid, "operand")
                cond = self.expr_in(uid, "in")
                stmts.append(self._stmt_conditional(cond, f"{op} := FALSE")
                             + "  // RESET (unlatch)")
            elif kind == "Move":
                cond = self.expr_in(uid, "en")
                src = self._operand_at(uid, "in")
                targets = []
                for p in self._wired_ports(uid):
                    if p.lower().startswith("out") and p.lower() != "out":
                        targets.extend(self._targets_at(uid, p))
                    elif p.lower() == "out":
                        targets.extend(self._targets_at(uid, p))
                for tgt in (targets or ["?TARGET?"]):
                    stmts.append(self._stmt_conditional(cond, f"{tgt} := {src}")
                                 + "  // MOVE")
            elif kind == "Call" or kind not in handled_kinds and self._wired_ports(uid):
                # Calls and instruction boxes (TON, MB_SERVER, comparators are
                # expression-level and excluded via the source-side rendering)
                if kind in ("Contact", "PContact", "NContact", "O",
                            "Eq", "Ne", "Gt", "Ge", "Lt", "Le"):
                    continue
                stmts.append(self._render_call(uid))
        return stmts


def render_compile_unit(cu: ET.Element, index: int) -> Optional[str]:
    """Render ONE CompileUnit's FlgNet network as logic text.

    Returns None if this unit holds no FlgNet (e.g. an SCL network of a
    mixed-language block).
    """
    attr = _child(cu, "AttributeList")
    ns_el = _child(attr, "NetworkSource") if attr is not None else None
    flg = None
    if ns_el is not None:
        for c in ns_el:
            if _local(c.tag) == "FlgNet":
                flg = c
                break
    if flg is None:
        return None
    title, comment = network_texts(cu)
    out = network_header(index, title, comment, suffix="[LAD]")
    try:
        stmts = _Network(flg).render()
        if stmts:
            out.extend(stmts)
        else:
            out.append("// (empty network)")
    except Exception as exc:
        log.warning("LAD render failed for network %d: %s", index, exc)
        out.append(f"// ?LAD-RENDER-FAILED: {exc}")
    return "\n".join(out).rstrip()


def render_lad_block(block_elem: ET.Element) -> Optional[str]:
    """Render every FlgNet network of a LAD/FBD block as logic text.

    Returns None if the block has no FlgNet networks at all.
    """
    units = [el for el in block_elem.iter()
             if _local(el.tag) == "SW.Blocks.CompileUnit"]
    out: list[str] = []
    n = 0
    for cu in units:
        n += 1
        text = render_compile_unit(cu, n)
        if text is not None:
            out.append(text)
            out.append("")
    return "\n".join(out).rstrip() if out else None
