"""DRC and ERC on KiCad files, without KiCad.

    env-pcb-check board.kicad_pcb              # with the schematic beside it, if there is one
    check_board(pcb) / check_schematic(sch)    # the same report format as `kicad-cli ... --format json`

It reads `.kicad_pcb`, `.kicad_sch`, `.kicad_pro` (net classes and limits) and `.kicad_dru` (custom rules), and measures real
copper shapes. It never writes a KiCad file. What it doesn't look at is listed under `not_checked` in every report, and a
rule it can't read is an error, not silence. KiCad's own check stays the last word before a board is ordered.
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from cad_adapters.kicad.sexpr import (
    Sym,
    child_float,
    child_val,
    first_child,
    iter_children,
    parse_sexpr,
    parse_sexpr_file,
    parse_sexpr_file_with_meta,
    tag_name,
)

EPS = 0.002  # mm. Curves are drawn with many short sides, so a distance can be this much off
ROUND = 24  # sides in a quarter circle
NOT_BOARD = ["silkscreen over copper and text size", "solder mask slivers", "thermal spokes", "differential pair and length tuning", "footprints that differ from their library", "whether zones would fill the same way if they were filled again"]
NOT_SCH = ["simulation models", "symbols that differ from their library", "footprint filters"]
SEVERITY = {
    "clearance": "error", "shorting_items": "error", "hole_clearance": "error", "hole_to_hole": "error",
    "track_width": "error", "via_diameter": "error", "drill_out_of_range": "error",
    "annular_width": "error", "copper_edge_clearance": "error", "track_dangling": "warning",
    "via_dangling": "warning", "courtyards_overlap": "error", "items_not_allowed": "error",
    "invalid_outline": "error", "unfilled_zone": "error", "isolated_copper": "warning", "rule_not_read": "error",
}
ERC_SEVERITY = {
    "pin_not_connected": "error", "no_connect_connected": "warning", "pin_to_pin": "error",
    "power_pin_not_driven": "error", "pin_not_driven": "error", "duplicate_reference": "error",
    "unannotated": "error", "lib_symbol_missing": "error", "label_dangling": "error",
    "no_connect_dangling": "warning", "unconnected_wire_endpoint": "warning",
    "sheet_missing": "error", "multiple_net_names": "warning", "single_global_label": "error",
    "footprint_missing": "warning",
}
_NUM_RE = re.compile(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


# --- Rules ------------------------------------------------------------------------------------


def _make_matcher(pattern: str) -> Callable[[str], bool]:
    if "*" not in pattern and "?" not in pattern and "[" not in pattern:
        return lambda s, p=pattern: s == p
    rx = re.compile(fnmatch.translate(pattern)).match
    return lambda s, _m=rx: _m(s) is not None


class Rules:
    """Net classes, board limits and custom rules of one project."""

    def __init__(self, pcb: Path) -> None:
        self.problems: List[str] = []
        pro = pcb.with_suffix(".kicad_pro")
        doc: Dict[str, Any] = {}
        if pro.is_file():
            try:
                doc = json.loads(pro.read_text(encoding="utf-8"))
            except ValueError as exc:
                self.problems.append(f"{pro.name} can't be read: {exc}")
        else:
            self.problems.append(f"{pro.name} is missing, so the net classes and limits are unknown")
        ds = ((doc.get("board") or {}).get("design_settings") or {})
        self.min: Dict[str, float] = {k: float(v) for k, v in (ds.get("rules") or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        self.severity = {**SEVERITY, **{k: v for k, v in (ds.get("rule_severities") or {}).items() if k in SEVERITY}}
        erc_cfg = doc.get("erc") or {}
        self.erc_severity = {**ERC_SEVERITY, **{k: v for k, v in (erc_cfg.get("rule_severities") or {}).items() if isinstance(v, str)}}
        self.erc_exclusions: List[str] = [str(e) for e in (erc_cfg.get("erc_exclusions") or [])]
        net = doc.get("net_settings") or {}
        self.classes = {c["name"]: c for c in net.get("classes") or [] if c.get("name")}
        self.patterns = [(p.get("pattern", ""), p.get("netclass", "")) for p in net.get("netclass_patterns") or []]
        self._patterns_compiled: List[Tuple[Callable[[str], bool], str]] = [(_make_matcher(p), c) for p, c in self.patterns]
        self.given = {k: ([v] if isinstance(v, str) else list(v)) for k, v in (net.get("netclass_assignments") or {}).items()}
        self._cls: Dict[str, List[str]] = {}
        self._clr_cache: Dict[str, Tuple[float, str]] = {}
        self.custom: List[Dict[str, Any]] = []
        self._custom_by_kind: Dict[str, List[Dict[str, Any]]] = {}
        dru = pcb.with_suffix(".kicad_dru")
        if dru.is_file():
            self._read(dru)
        for r in reversed(self.custom):
            self._custom_by_kind.setdefault(r["kind"], []).append(r)

    def _read(self, dru: Path) -> None:
        text = re.sub(r"^\s*#.*$", "", dru.read_text(encoding="utf-8"), flags=re.M)
        try:
            tree = parse_sexpr(f"(all {text})")
        except ValueError as exc:
            self.problems.append(f"{dru.name} can't be read: {exc}")
            return
        for r in iter_children(tree, "rule"):
            name = str(r[1]) if len(r) > 1 else "?"
            cond = str(child_val(r, "condition", "") or "")
            try:
                test = _condition(cond)
            except ValueError as exc:
                self.problems.append(f"Rule {name}: {exc}")
                continue
            layer = str(child_val(r, "layer", "") or "")
            for c in iter_children(r, "constraint"):
                kind = str(c[1]) if len(c) > 1 else ""
                low = child_val(c, "min", None)
                if kind not in ("clearance", "hole_clearance", "hole_to_hole", "edge_clearance", "track_width", "annular_width", "via_diameter", "hole_size"):
                    self.problems.append(f"Rule {name}: `{kind}` isn't checked here")
                elif low is not None:
                    self.custom.append({"name": name, "kind": kind, "min": _mm(str(low)), "test": test, "layer": layer})

    def net_classes(self, net: str) -> List[str]:
        got = self._cls.get(net)
        if got is None:
            raw = list(self.given.get(net, ()))
            for m_fn, c in self._patterns_compiled:
                if m_fn(net):
                    raw.append(c)
            uniq = [c for c in dict.fromkeys(raw) if c in self.classes]
            got = sorted(uniq, key=lambda c: self.classes[c].get("priority", 0)) or ["Default"]
            self._cls[net] = got
        return got

    def class_value(self, net: str, key: str) -> float:
        """The first class, by priority, that says something about it."""
        for c in (*self.net_classes(net), "Default"):
            v = (self.classes.get(c) or {}).get(key)
            if isinstance(v, (int, float)):
                return float(v)
        return 0.0

    def rule(self, kind: str, a: "Item", b: Optional["Item"], layer: str) -> Optional[Dict[str, Any]]:
        rules_k = self._custom_by_kind.get(kind)
        if not rules_k:
            return None
        for r in rules_k:
            rl = r["layer"]
            if rl and not _on(rl, layer):
                continue
            test = r["test"]
            if test(a, b, self) or (b is not None and test(b, a, self)):
                return r
        return None

    def clearance(self, a: "Item", b: "Item", layer: str) -> Tuple[float, str]:
        r = self.rule("clearance", a, b, layer)
        floor = self.min.get("min_clearance", 0.0)
        if r:
            return max(r["min"], floor), f"rule '{r['name']}'"
        need, why = floor, "board minimum"
        clr_cache = self._clr_cache
        for x in (a, b):
            if x.clearance:
                v, w = x.clearance, x.what
            else:
                xn = x.net
                hit = clr_cache.get(xn)
                if hit is None:
                    hit = (self.class_value(xn, "clearance"), f"netclass '{self.net_classes(xn)[0]}'")
                    clr_cache[xn] = hit
                v, w = hit
            if v > need:
                need, why = v, w
        return need, why


def _mm(s: str) -> float:
    m = re.fullmatch(r"\s*(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(mm|mil|in|um)?\s*", s)
    if not m:
        raise ValueError(f"`{s}` isn't a length")
    return float(m[1]) * {"mm": 1.0, None: 1.0, "mil": 0.0254, "in": 25.4, "um": 0.001}[m[2]]


def _on(want: str, layer: str) -> bool:
    return want == layer or (want == "outer" and layer in ("F.Cu", "B.Cu")) or (want == "inner" and layer.startswith("In"))


_TOKEN = re.compile(r"\s*(?:(&&|\|\||==|!=|!|\(|\))|'([^']*)'|([AB])\.(\w+)(?:\('([^']*)'\))?)")


def _condition(text: str) -> Callable[[Any, Any, Rules], bool]:
    """KiCad's rule language, as far as nets, classes, types and references go. Raises on the rest."""
    toks, i = [], 0
    while i < len(text.rstrip()):
        m = _TOKEN.match(text, i)
        if not m:
            raise ValueError(f"the condition `{text[i:i + 30].strip()}` isn't understood here")
        toks.append(("op", m[1]) if m[1] else ("str", m[2]) if m[2] is not None else ("get", (m[3], m[4], m[5])))
        i = m.end()
    if not toks:
        return lambda a, b, r: True
    pos = 0

    def peek() -> Tuple[str, Any]:
        return toks[pos] if pos < len(toks) else ("end", None)

    def take() -> Tuple[str, Any]:
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def either() -> Callable[..., Any]:
        f = both()
        while peek() == ("op", "||"):
            take()
            g, h = f, both()
            f = lambda a, b, r, g=g, h=h: g(a, b, r) or h(a, b, r)  # noqa: E731
        return f

    def both() -> Callable[..., Any]:
        f = one()
        while peek() == ("op", "&&"):
            take()
            g, h = f, one()
            f = lambda a, b, r, g=g, h=h: g(a, b, r) and h(a, b, r)  # noqa: E731
        return f

    def one() -> Callable[..., Any]:
        k, v = take() if pos < len(toks) else ("end", None)
        if (k, v) == ("op", "!"):
            f = one()
            return lambda a, b, r: not f(a, b, r)
        if (k, v) == ("op", "("):
            f = either()
            if pos >= len(toks) or take() != ("op", ")"):
                raise ValueError("a bracket isn't closed")
            return f
        if k != "get":
            raise ValueError("the condition isn't understood here")
        who, prop, arg = v
        if arg is not None:
            if prop not in ("hasNetclass", "memberOfFootprint"):
                raise ValueError(f"`{prop}` isn't understood here")
            if prop == "hasNetclass":
                return lambda a, b, r, _w=who, _arg=arg: (
                    False if (a if _w == "A" else b) is None else _arg in r.net_classes((a if _w == "A" else b).net)
                )
            m_fn = _make_matcher(arg)
            return lambda a, b, r, _w=who, _m=m_fn: (
                False if (a if _w == "A" else b) is None else _m((a if _w == "A" else b).ref)
            )
        if prop not in ("NetClass", "NetName", "Type", "Reference", "Pad_Type", "Via_Type"):
            raise ValueError(f"`{prop}` isn't understood here")
        if peek()[1] not in ("==", "!="):
            raise ValueError(f"`{prop}` needs == or !=")
        op, (k2, want) = take()[1], take() if pos < len(toks) else ("end", None)
        if k2 != "str":
            raise ValueError("a comparison needs a text in quotes")
        m_want = _make_matcher(want)
        eq_op = op == "=="

        if prop == "NetClass":
            def cmp(a: Any, b: Any, r: Rules) -> bool:
                x = a if who == "A" else b
                if x is None:
                    return False
                return any(m_want(c) for c in r.net_classes(x.net)) == eq_op
        elif prop == "Via_Type":
            v_hit = m_want("Through") == eq_op
            def cmp(a: Any, b: Any, r: Rules) -> bool:
                x = a if who == "A" else b
                return False if x is None else v_hit
        else:
            attr = {"NetName": "net", "Type": "type", "Reference": "ref", "Pad_Type": "pad_type"}[prop]
            def cmp(a: Any, b: Any, r: Rules) -> bool:
                x = a if who == "A" else b
                if x is None:
                    return False
                return m_want(getattr(x, attr)) == eq_op

        return cmp

    out = either()
    if pos != len(toks):
        raise ValueError("the condition isn't understood here")
    return out


def _member(x: Any, prop: str, arg: str, r: Rules) -> bool:
    if x is None:
        return False
    return arg in r.net_classes(x.net) if prop == "hasNetclass" else fnmatch.fnmatchcase(x.ref, arg)


# --- The board --------------------------------------------------------------------------------


class Item:
    """Something made of copper."""

    __slots__ = ("type", "net", "shapes", "at", "name", "ref", "pad_type", "clearance", "what", "hole", "plated", "ends", "uuid", "fp")

    def __init__(self, type: str, net: str, shapes: Dict[str, Any], at: Tuple[float, float], name: str, **kw: Any) -> None:
        self.type, self.net, self.shapes, self.at, self.name = type, net, shapes, at, name
        self.ref, self.pad_type, self.clearance, self.what, self.hole, self.plated, self.ends, self.uuid, self.fp = "", "", 0.0, "", None, True, [], "", None
        for k, v in kw.items():
            setattr(self, k, v)


def _pt(node: Any, tag: str) -> Tuple[float, float]:
    c = first_child(node, tag)
    return (float(c[1]), float(c[2])) if c and len(c) > 2 else (0.0, 0.0)


def _pts(node: Any) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for c in (first_child(node, "pts") or [None])[1:]:
        if tag_name(c) == "xy":
            out.append((float(c[1]), float(c[2])))
        elif tag_name(c) == "arc":
            out += _arc(_pt(c, "start"), _pt(c, "mid"), _pt(c, "end"))
    return out


def _arc(a: Tuple[float, float], m: Tuple[float, float], b: Tuple[float, float], n: int = 48) -> List[Tuple[float, float]]:
    ax, ay, bx, by, cx, cy = *a, *m, *b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return [a, m, b]
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    t0, tm, t1 = (math.atan2(y - uy, x - ux) for x, y in (a, m, b))
    span, half = (t1 - t0) % (2 * math.pi), (tm - t0) % (2 * math.pi)
    if half > span:
        span -= 2 * math.pi
    return [a, *[(ux + r * math.cos(t0 + span * i / n), uy + r * math.sin(t0 + span * i / n)) for i in range(1, n)], b]


def _turn(p: Tuple[float, float], deg: float) -> Tuple[float, float]:
    t = math.radians(deg)
    return p[0] * math.cos(t) + p[1] * math.sin(t), -p[0] * math.sin(t) + p[1] * math.cos(t)


@functools.lru_cache(maxsize=8)
def _cap_trig(q: int) -> Tuple[Any, Any]:
    import numpy as np

    th = np.linspace(-0.5 * math.pi, 0.5 * math.pi, 2 * q + 1, dtype=np.float64)
    c = np.cos(th)
    s = np.sin(th)
    c.setflags(write=False)
    s.setflags(write=False)
    return c, s


def _batch_segment_capsules(segs: Sequence[Tuple[float, float, float, float, float]], q: int) -> List[Any]:
    """Build exact stadium/capsule Polygons for N straight segments in one vectorized Shapely C call (~8x faster than LineString.buffer)."""
    import numpy as np
    import shapely

    c_tab, s_tab = _cap_trig(q)
    n = len(c_tab)
    arr = np.asarray(segs, dtype=np.float64)
    dx = arr[:, 2] - arr[:, 0]
    dy = arr[:, 3] - arr[:, 1]
    length = np.hypot(dx, dy)
    ux = dx / length
    uy = dy / length
    r = arr[:, 4]
    rx = r * ux
    ry = r * uy
    px = -ry
    py = rx
    coords = np.empty((len(segs), 2 * n + 1, 2), dtype=np.float64)
    coords[:, :n, 0] = arr[:, 2:3] + rx[:, None] * c_tab[None, :] + px[:, None] * s_tab[None, :]
    coords[:, :n, 1] = arr[:, 3:4] + ry[:, None] * c_tab[None, :] + py[:, None] * s_tab[None, :]
    coords[:, n:2 * n, 0] = arr[:, 0:1] - rx[:, None] * c_tab[None, :] - px[:, None] * s_tab[None, :]
    coords[:, n:2 * n, 1] = arr[:, 1:2] - ry[:, None] * c_tab[None, :] - py[:, None] * s_tab[None, :]
    coords[:, 2 * n, :] = coords[:, 0, :]
    return shapely.polygons(coords).tolist()


@functools.lru_cache(maxsize=256)
def _disc_cached(radius: float, quad_segs: int = ROUND) -> Any:
    from shapely.geometry import Point

    return Point(0.0, 0.0).buffer(radius, quad_segs)


@functools.lru_cache(maxsize=512)
def _pad_shape_cached(
    kind: str,
    w: float,
    h: float,
    rratio: float = 0.25,
    chamfer_ratio: float = 0.0,
    chamfers: Tuple[str, ...] = (),
    rect_dx: float = 0.0,
    rect_dy: float = 0.0,
) -> Any:
    from shapely.geometry import LineString, Polygon, box

    if kind == "circle":
        return _disc_cached(round(w / 2.0, 6), ROUND)
    if kind == "oval":
        r, d = min(w, h) / 2.0, abs(w - h) / 2.0
        return (LineString([(-d, 0.0), (d, 0.0)]) if w > h else LineString([(0.0, -d), (0.0, d)])).buffer(r, ROUND) if d > 1e-9 else _disc_cached(round(r, 6), ROUND)
    if kind == "roundrect":
        r = rratio * min(w, h)
        cut = chamfer_ratio * min(w, h)
        s = box(-w / 2.0 + r, -h / 2.0 + r, w / 2.0 - r, h / 2.0 - r).buffer(r, ROUND) if r > 1e-9 else box(-w / 2.0, -h / 2.0, w / 2.0, h / 2.0)
        for c in chamfers if cut else ():
            sx, sy = (-1 if "left" in c else 1) * w / 2.0, (-1 if "top" in c else 1) * h / 2.0
            s = s.difference(Polygon([(sx, sy), (sx - math.copysign(cut, sx), sy), (sx, sy - math.copysign(cut, sy))]))
        return s
    if kind == "trapezoid":
        return Polygon([(-w / 2.0 - rect_dy / 2.0, h / 2.0 + rect_dx / 2.0), (-w / 2.0 + rect_dy / 2.0, -h / 2.0 - rect_dx / 2.0), (w / 2.0 - rect_dy / 2.0, -h / 2.0 + rect_dx / 2.0), (w / 2.0 + rect_dy / 2.0, h / 2.0 - rect_dx / 2.0)]).buffer(0)
    return box(-w / 2.0, -h / 2.0, w / 2.0, h / 2.0)


def _pad_shape(p: Any, kind: str, w: float, h: float) -> Any:
    """The pad around its own middle, not turned yet."""
    if kind == "custom":
        from shapely.ops import unary_union

        opt = first_child(p, "options")
        parts = [_pad_shape(p, str(child_val(opt, "anchor", "rect")) if opt else "rect", w, h)]
        for g in (first_child(p, "primitives") or [None])[1:]:
            parts.append(_graphic(g))
        return unary_union([x for x in parts if x is not None and not x.is_empty])
    if kind == "roundrect":
        rratio = round(child_float(p, "roundrect_rratio", 0.25), 6)
        cratio = round(child_float(p, "chamfer_ratio", 0.0), 6)
        ch_node = first_child(p, "chamfer") if cratio else None
        chamfers = tuple(str(x) for x in ch_node[1:]) if ch_node else ()
        return _pad_shape_cached(kind, round(w, 6), round(h, 6), rratio, cratio, chamfers)
    if kind == "trapezoid":
        dx, dy = _pt(p, "rect_delta")
        return _pad_shape_cached(kind, round(w, 6), round(h, 6), 0.25, 0.0, (), round(dx, 6), round(dy, 6))
    return _pad_shape_cached(kind, round(w, 6), round(h, 6))


def _val_str(v: Any) -> str:
    return v.name if type(v) is Sym else str(v)


def _val_float(v: Any, default: float = 0.0) -> float:
    tv = type(v)
    if tv is float:
        return v
    if tv is int:
        return float(v)
    try:
        return float(v.name if tv is Sym else v)
    except (TypeError, ValueError):
        return default


def _graphic(g: Any) -> Any:
    """A drawn line, arc, circle, rectangle or polygon, with its line width."""
    from shapely.geometry import LineString, Point, Polygon

    t = (tag_name(g) or "").split("_", 1)[-1]
    w = 0.0
    has_stroke = False
    fill = False
    start = (0.0, 0.0)
    end = (0.0, 0.0)
    mid = (0.0, 0.0)
    center = (0.0, 0.0)
    pts_node = None
    sym_cls = Sym
    list_cls = list
    for ch in g[1:]:
        if type(ch) is list_cls and ch:
            h = ch[0]
            ct = h.name if type(h) is sym_cls else str(h)
            if ct == "stroke":
                has_stroke = True
                w = child_float(ch, "width", 0.0)
            elif ct == "width" and not has_stroke and len(ch) > 1:
                w = _val_float(ch[1], 0.0)
            elif ct == "fill" and len(ch) > 1:
                fill = _val_str(ch[1]) in ("yes", "solid")
            elif ct == "start" and len(ch) > 2:
                start = (float(ch[1]), float(ch[2]))
            elif ct == "end" and len(ch) > 2:
                end = (float(ch[1]), float(ch[2]))
            elif ct == "mid" and len(ch) > 2:
                mid = (float(ch[1]), float(ch[2]))
            elif ct == "center" and len(ch) > 2:
                center = (float(ch[1]), float(ch[2]))
            elif ct == "pts":
                pts_node = ch
    half = max(w / 2, 1e-4)
    if t == "line":
        return LineString([start, end]).buffer(half, ROUND)
    if t == "arc":
        return LineString(_arc(start, mid, end)).buffer(half, ROUND)
    if t == "circle":
        disc = Point(center).buffer(math.dist(center, end), ROUND * 2)
        return disc.buffer(w / 2) if fill else disc.exterior.buffer(half)
    if t == "rect":
        a, b = start
        c, d = end
        s = Polygon([(a, b), (c, b), (c, d), (a, d)])
        return s.buffer(w / 2) if fill else s.exterior.buffer(half)
    if t == "poly":
        q: List[Tuple[float, float]] = []
        if pts_node is not None:
            for c in pts_node[1:]:
                if type(c) is list_cls and c:
                    ch0 = c[0]
                    pt_t = ch0.name if type(ch0) is sym_cls else str(ch0)
                    if pt_t == "xy":
                        q.append((float(c[1]), float(c[2])))
                    elif pt_t == "arc":
                        q += _arc(_pt(c, "start"), _pt(c, "mid"), _pt(c, "end"))
        s = Polygon(q).buffer(0) if len(q) > 2 else None
        return None if s is None else s.buffer(w / 2) if fill else s.boundary.buffer(half)
    return None


class Board:
    def __init__(self, path: Path, tree: Optional[Any] = None) -> None:
        from shapely import affinity
        from shapely.geometry import LineString, MultiPolygon, Point, Polygon
        from shapely.ops import polygonize, unary_union

        if tree is None:
            tree = parse_sexpr_file(path, coerce_numbers=True)
        if tag_name(tree) != "kicad_pcb":
            raise ValueError(f"{Path(path).name} is not a KiCad board")
        self.tree = tree
        sym_cls = Sym
        list_cls = list

        self.made_with = ""
        self.layers: List[str] = []
        nets: Dict[str, str] = {}
        body_nodes: List[Tuple[str, List[Any]]] = []

        # Single top-level pass: collect metadata/layers/nets and index geometry nodes
        for g in tree[1:]:
            if type(g) is list_cls and g:
                h = g[0]
                t = h.name if type(h) is sym_cls else str(h)
                if t == "generator_version" and len(g) > 1:
                    self.made_with = _val_str(g[1])
                elif t == "layers":
                    for x in g[1:]:
                        if type(x) is list_cls and len(x) > 1:
                            ly_n = _val_str(x[1])
                            if ly_n.endswith(".Cu"):
                                self.layers.append(ly_n)
                elif t == "net" and len(g) > 2:
                    nets[str(g[1])] = str(g[2])
                elif t in ("segment", "arc", "via", "footprint", "zone") or t.startswith("gr_"):
                    body_nodes.append((t, g))

        self.layers.sort(key=lambda n: (n == "B.Cu", n != "F.Cu", int(re.sub(r"\D", "", n) or 0)))
        layers_set = set(self.layers)
        layer_index = {ly: i for i, ly in enumerate(self.layers)}
        all_layers = self.layers

        def net_from_node(c: Optional[List[Any]]) -> str:
            if not c or len(c) < 2:
                return ""
            return str(c[2]) if len(c) > 2 else nets.get(str(c[1]), str(c[1]))

        def net(node: Any) -> str:
            return net_from_node(first_child(node, "net"))

        self.items: List[Item] = []
        self.zones: List[Dict[str, Any]] = []
        self.footprints: List[Dict[str, Any]] = []
        edge: List[Any] = []

        def copper(names: Iterable[str]) -> List[str]:
            out: List[str] = []
            for n in names:
                if n == "*.Cu":
                    out.extend(all_layers)
                elif n == "F&B.Cu":
                    out.extend(("F.Cu", "B.Cu"))
                elif n in layers_set:
                    out.append(n)
            return list(dict.fromkeys(out))

        pending_segs: Dict[int, List[Tuple[int, Tuple[float, float, float, float, float], str, str, Tuple[float, float], Tuple[float, float], str, float]]] = {}

        for t, g in body_nodes:
            if t == "segment" or t == "arc":
                a = (0.0, 0.0)
                b = (0.0, 0.0)
                mid = (0.0, 0.0)
                w = 0.0
                ly = ""
                n = ""
                uid = ""
                for ch in g[1:]:
                    if type(ch) is list_cls and ch:
                        h = ch[0]
                        ct = h.name if type(h) is sym_cls else str(h)
                        if ct == "start":
                            a = (float(ch[1]), float(ch[2]))
                        elif ct == "end":
                            b = (float(ch[1]), float(ch[2]))
                        elif ct == "mid":
                            mid = (float(ch[1]), float(ch[2]))
                        elif ct == "width":
                            w = _val_float(ch[1], 0.0)
                        elif ct == "layer":
                            ly = _val_str(ch[1])
                        elif ct == "net":
                            n = net_from_node(ch)
                        elif ct == "uuid" and len(ch) > 1:
                            uid = _val_str(ch[1])
                if t == "segment" and a == b:
                    seg_shape = affinity.translate(_disc_cached(round(w / 2, 6), ROUND), a[0], a[1])
                    self.items.append(Item("Track", n, {ly: seg_shape}, a, f"Track [{n or 'no net'}] on {ly}", ends=[(a, ly), (b, ly)], hole=None, uuid=uid, clearance=0.0, what=w))
                elif t == "segment" and w > 0.0:
                    seg_q = 12 if w <= 1.0 else ROUND
                    slot = len(self.items)
                    self.items.append(None)  # type: ignore[arg-type]
                    pending_segs.setdefault(seg_q, []).append((slot, (a[0], a[1], b[0], b[1], w * 0.5), n, ly, a, b, uid, w))
                else:
                    line = [a, b] if t == "segment" else _arc(a, mid, b)
                    seg_q = 12 if (t == "segment" and w <= 1.0) else ROUND
                    seg_shape = LineString(line).buffer(w / 2, seg_q)
                    self.items.append(Item("Track", n, {ly: seg_shape}, a, f"Track [{n or 'no net'}] on {ly}", ends=[(a, ly), (b, ly)], hole=None, uuid=uid, clearance=0.0, what=w))
            elif t == "via":
                at = (0.0, 0.0)
                size = 0.0
                drill = 0.0
                n = ""
                uid = ""
                ls: List[str] = ["F.Cu", "B.Cu"]
                for ch in g[1:]:
                    if type(ch) is list_cls and ch:
                        h = ch[0]
                        ct = h.name if type(h) is sym_cls else str(h)
                        if ct == "at":
                            at = (float(ch[1]), float(ch[2]))
                        elif ct == "size":
                            size = _val_float(ch[1], 0.0)
                        elif ct == "drill":
                            drill = _val_float(ch[1], 0.0)
                        elif ct == "net":
                            n = net_from_node(ch)
                        elif ct == "layers":
                            ls = [_val_str(x) for x in ch[1:]]
                        elif ct == "uuid" and len(ch) > 1:
                            uid = _val_str(ch[1])
                matched_idx = [layer_index[x] for x in ls if x in layer_index]
                if len(matched_idx) == 2:
                    i, j = (matched_idx[0], matched_idx[1]) if matched_idx[0] <= matched_idx[1] else (matched_idx[1], matched_idx[0])
                else:
                    i, j = 0, len(all_layers) - 1
                disc = affinity.translate(_disc_cached(round(size / 2, 6), ROUND), at[0], at[1])
                hdisc = affinity.translate(_disc_cached(round(drill / 2, 6), ROUND), at[0], at[1])
                self.items.append(Item("Via", n, {ly: disc for ly in all_layers[i:j + 1]}, at, f"Via [{n or 'no net'}]", hole=(hdisc, drill), uuid=uid, what=size))
            elif t == "footprint":
                x0, y0, rot = 0.0, 0.0, 0.0
                fp_layer = "F.Cu"
                fp_attr: List[str] = []
                fp_clr = 0.0
                ref_prop = ""
                ref_text = ""
                fp_val = ""
                pad_nodes: List[List[Any]] = []
                fp_draw_nodes: List[List[Any]] = []
                for q in g[1:]:
                    if type(q) is list_cls and q:
                        h = q[0]
                        qt = h.name if type(h) is sym_cls else str(h)
                        if qt == "pad":
                            pad_nodes.append(q)
                        elif qt in ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly"):
                            fp_draw_nodes.append(q)
                        elif qt == "at":
                            x0, y0 = float(q[1]), float(q[2])
                            rot = float(q[3]) if len(q) > 3 else 0.0
                        elif qt == "layer" and len(q) > 1:
                            fp_layer = _val_str(q[1])
                        elif qt == "attr":
                            fp_attr = [_val_str(z) for z in q[1:]]
                        elif qt == "clearance" and len(q) > 1:
                            fp_clr = _val_float(q[1], 0.0)
                        elif qt == "property" and len(q) > 2:
                            pk = str(q[1])
                            if pk == "Reference" and not ref_prop:
                                ref_prop = str(q[2])
                            elif pk == "Value" and not fp_val:
                                fp_val = str(q[2])
                        elif qt == "fp_text" and len(q) > 2:
                            if not ref_text and str(q[1]) == "reference":
                                ref_text = str(q[2])
                ref = ref_prop or ref_text
                fp = {"ref": ref, "layer": fp_layer, "at": (x0, y0), "lib": str(g[1]) if len(g) > 1 else "", "pads": [], "yard": {}, "attr": fp_attr, "value": fp_val}
                place = lambda s, rot=rot, x0=x0, y0=y0: affinity.translate(affinity.rotate(s, -rot, origin=(0, 0)), x0, y0)  # noqa: E731
                yard: Dict[str, List[Any]] = {}
                for q in pad_nodes:
                    num, kind, shape = str(q[1]), _val_str(q[2]), _val_str(q[3])
                    px, py, prot = 0.0, 0.0, 0.0
                    sw, sh = 0.0, 0.0
                    d_node = None
                    n = ""
                    ls_raw: List[str] = []
                    p_clr = 0.0
                    uid = ""
                    rratio = 0.25
                    cratio = 0.0
                    ch_node = None
                    rect_d = (0.0, 0.0)
                    for ch in q[4:]:
                        if type(ch) is list_cls and ch:
                            h = ch[0]
                            ct = h.name if type(h) is sym_cls else str(h)
                            if ct == "at":
                                px, py = float(ch[1]), float(ch[2])
                                prot = float(ch[3]) if len(ch) > 3 else 0.0
                            elif ct == "size":
                                sw, sh = float(ch[1]), float(ch[2])
                            elif ct == "drill":
                                d_node = ch
                            elif ct == "net":
                                n = net_from_node(ch)
                            elif ct == "layers":
                                ls_raw = [_val_str(z) for z in ch[1:]]
                            elif ct == "clearance" and len(ch) > 1:
                                p_clr = _val_float(ch[1], 0.0)
                            elif ct == "uuid" and len(ch) > 1:
                                uid = _val_str(ch[1])
                            elif ct == "roundrect_rratio" and len(ch) > 1:
                                rratio = _val_float(ch[1], 0.25)
                            elif ct == "chamfer_ratio" and len(ch) > 1:
                                cratio = _val_float(ch[1], 0.0)
                            elif ct == "chamfer":
                                ch_node = ch
                            elif ct == "rect_delta" and len(ch) > 2:
                                rect_d = (float(ch[1]), float(ch[2]))
                    dx, dy = _turn((px, py), rot)
                    if shape == "custom":
                        s = _pad_shape(q, shape, sw, sh)
                    elif shape == "roundrect":
                        chamfers = tuple(_val_str(x) for x in ch_node[1:]) if (cratio and ch_node) else ()
                        s = _pad_shape_cached(shape, round(sw, 6), round(sh, 6), round(rratio, 6), round(cratio, 6), chamfers)
                    elif shape == "trapezoid":
                        s = _pad_shape_cached(shape, round(sw, 6), round(sh, 6), 0.25, 0.0, (), round(rect_d[0], 6), round(rect_d[1], 6))
                    else:
                        s = _pad_shape_cached(shape, round(sw, 6), round(sh, 6))
                    hole = None
                    at = (x0 + dx, y0 + dy)
                    if d_node is not None and kind != "smd":
                        off = None
                        nums: List[float] = []
                        for z in d_node[1:]:
                            tz = type(z)
                            if tz is float:
                                nums.append(z)
                            elif tz is int:
                                nums.append(float(z))
                            elif tz is list_cls:
                                if z and (z[0].name if type(z[0]) is sym_cls else str(z[0])) == "offset":
                                    off = z
                            else:
                                zs = _val_str(z)
                                if _NUM_RE.fullmatch(zs):
                                    nums.append(float(zs))
                        if off is not None:
                            s = affinity.translate(s, float(off[1]), float(off[2]))
                        if nums:
                            hw, hh = nums[0], nums[1] if len(nums) > 1 else nums[0]
                            hs = _pad_shape_cached("oval" if hw != hh else "circle", round(hw, 6), round(hh, 6))
                            if prot % 360.0 == 0.0 or hw == hh:
                                h_placed = affinity.translate(hs, at[0], at[1])
                            else:
                                rad_p = math.radians(-prot)
                                cp, sp_a = math.cos(rad_p), math.sin(rad_p)
                                h_placed = affinity.affine_transform(hs, (cp, -sp_a, sp_a, cp, at[0], at[1]))
                            hole = (h_placed, min(hw, hh))
                    if prot % 360.0 == 0.0:
                        s = affinity.translate(s, at[0], at[1])
                    else:
                        rad_p = math.radians(-prot)
                        cp, sp_a = math.cos(rad_p), math.sin(rad_p)
                        s = affinity.affine_transform(s, (cp, -sp_a, sp_a, cp, at[0], at[1]))
                    ls = copper(ls_raw)
                    bare = kind == "np_thru_hole" and hole is not None and s.area <= hole[0].area * 1.02
                    it = Item("Pad", n, {} if bare else {ly: s for ly in ls}, at, f"Pad {num} of {ref} [{n or 'no net'}]", ref=ref, pad_type={"smd": "SMD", "thru_hole": "Through-hole", "np_thru_hole": "NPTH, mechanical"}.get(kind, kind), hole=hole, plated=kind != "np_thru_hole", clearance=p_clr or fp_clr, what=f"pad {num} of {ref}", uuid=uid, fp=fp)
                    fp["pads"].append((num, it))
                    self.items.append(it)
                for q in fp_draw_nodes:
                    ly = str(child_val(q, "layer", ""))
                    if ly.endswith(".CrtYd") or ly.endswith(".Courtyard"):
                        yard.setdefault(ly, []).append(q)
                    elif ly == "Edge.Cuts":
                        edge.append(place(_center(q)))
                    elif ly in layers_set:
                        s = _graphic(q)
                        if s is not None:
                            self.items.append(Item("Graphic", net(q), {ly: place(s)}, (x0, y0), f"Drawing on {ly} in {ref}", ref=ref, fp=fp))
                for ly, gs in yard.items():
                    rings = list(polygonize(unary_union([_snap(_center(q)) for q in gs])))
                    if rings:
                        fp["yard"]["F" if ly.startswith("F") else "B"] = place(rings[0] if len(rings) == 1 else unary_union(rings))
                self.footprints.append(fp)
            elif t == "zone":
                n_name = ""
                n_node = None
                keep = None
                conn_pads = None
                ly_single = None
                ly_multi = None
                z_name = ""
                poly_nodes: List[List[Any]] = []
                fill_nodes: List[List[Any]] = []
                for ch in g[1:]:
                    if type(ch) is list_cls and ch:
                        h = ch[0]
                        ct = h.name if type(h) is sym_cls else str(h)
                        if ct == "net_name" and len(ch) > 1:
                            n_name = _val_str(ch[1])
                        elif ct == "net":
                            n_node = ch
                        elif ct == "keepout":
                            keep = ch
                        elif ct == "connect_pads":
                            conn_pads = ch
                        elif ct == "layer" and len(ch) > 1:
                            ly_single = _val_str(ch[1])
                        elif ct == "layers":
                            ly_multi = [_val_str(z) for z in ch[1:]]
                        elif ct == "name" and len(ch) > 1:
                            z_name = _val_str(ch[1])
                        elif ct == "polygon":
                            poly_nodes.append(ch)
                        elif ct == "filled_polygon":
                            fill_nodes.append(ch)
                n = n_name or net_from_node(n_node)
                own = child_float(conn_pads, "clearance", 0.0) if conn_pads else 0.0
                names = [ly_single] if ly_single is not None else (ly_multi or [])
                area = []
                for pq in poly_nodes:
                    ppts = _pts(pq)
                    if len(ppts) > 2:
                        area.append(Polygon(ppts).buffer(0))
                z = {"net": n, "layers": copper(names), "area": unary_union(area) if area else None, "bans": {tag_name(q): str(q[1]) == "not_allowed" for q in keep[1:] if isinstance(q, list)} if keep else None, "name": z_name}
                self.zones.append(z)
                if keep:
                    continue
                fills: Dict[str, List[Any]] = {}
                default_ly = names[0] if names else ""
                for f in fill_nodes:
                    q = _pts(f)
                    if len(q) > 2:
                        fills.setdefault(str(child_val(f, "layer", default_ly)), []).append(Polygon(q).buffer(0))
                z["filled"] = set(fills)
                for ly, ps in fills.items():
                    for s in ps:
                        for piece in s.geoms if isinstance(s, MultiPolygon) else [s]:
                            c = piece.representative_point()
                            self.items.append(Item("Zone", n, {ly: piece}, (c.x, c.y), f"Zone [{n or 'no net'}] on {ly}", clearance=own, what=f"zone '{n}'"))
            elif t.startswith("gr_"):
                ly = str(child_val(g, "layer", ""))
                if ly == "Edge.Cuts":
                    c = _center(g)
                    if c is not None:
                        edge.append(c)
                elif ly in layers_set:
                    s = _graphic(g)
                    if s is not None:
                        self.items.append(Item("Graphic", net(g), {ly: s}, _pt(g, "start"), f"Drawing on {ly}"))
        for seg_q, batch in pending_segs.items():
            polys = _batch_segment_capsules([row[1] for row in batch], seg_q)
            for (slot, _, n, ly, a, b, uid, w), seg_shape in zip(batch, polys):
                self.items[slot] = Item("Track", n, {ly: seg_shape}, a, f"Track [{n or 'no net'}] on {ly}", ends=[(a, ly), (b, ly)], hole=None, uuid=uid, clearance=0.0, what=w)
        rings = list(polygonize(unary_union([_snap(e) for e in edge]))) if edge else []
        self.outline = max(rings, key=lambda r: r.area) if rings else None
        self.edges = unary_union(edge) if edge else None
        for r in rings:
            if self.outline is not None and r is not self.outline and self.outline.buffer(1e-6).contains(r):
                self.outline = self.outline.difference(r)


def _snap(g: Any) -> Any:
    import shapely

    return shapely.set_precision(g, 0.001)


def _center(g: Any) -> Any:
    """The middle of a drawn line."""
    from shapely.geometry import LineString, Point

    t = (tag_name(g) or "").split("_", 1)[-1]
    start = (0.0, 0.0)
    end = (0.0, 0.0)
    mid = (0.0, 0.0)
    center = (0.0, 0.0)
    sym_cls = Sym
    list_cls = list
    for ch in g[1:]:
        if type(ch) is list_cls and ch:
            h = ch[0]
            ct = h.name if type(h) is sym_cls else str(h)
            if ct == "start" and len(ch) > 2:
                start = (float(ch[1]), float(ch[2]))
            elif ct == "end" and len(ch) > 2:
                end = (float(ch[1]), float(ch[2]))
            elif ct == "mid" and len(ch) > 2:
                mid = (float(ch[1]), float(ch[2]))
            elif ct == "center" and len(ch) > 2:
                center = (float(ch[1]), float(ch[2]))
    if t == "line":
        return LineString([start, end])
    if t == "arc":
        return LineString(_arc(start, mid, end))
    if t == "circle":
        return LineString(Point(center).buffer(math.dist(center, end), ROUND * 2).exterior.coords)
    if t == "rect":
        a, b = start
        c, d = end
        return LineString([(a, b), (c, b), (c, d), (a, d), (a, b)])
    if t == "poly":
        q = _pts(g)
        return LineString([*q, q[0]])
    return None


class _Groups:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def join(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


_BOARD_LOCK = threading.Lock()
_BOARD_CACHE: Dict[str, Tuple[int, int, bytes, Board]] = {}
_MAX_BOARD_CACHE = 16
_FRESH_MTIME_GUARD_NS = 50_000_000

_RULES_LOCK = threading.Lock()
# key: resolved_pcb_path -> (pro_sig, dru_sig, Rules)
# where each sig is None (missing) or (mtime_ns, size, digest)
_RULES_CACHE: Dict[str, Tuple[Optional[Tuple[int, int, bytes]], Optional[Tuple[int, int, bytes]], Rules]] = {}
_MAX_RULES_CACHE = 32

_SCH_LOCK = threading.Lock()
# key: resolved_sch_path -> ([(resolved_sheet, mtime_ns, size, digest), ...], Schematic)
_SCH_CACHE: Dict[str, Tuple[List[Tuple[str, int, int, bytes]], "Schematic"]] = {}
_MAX_SCH_CACHE = 16


def _file_sig_matches(path: Path, saved: Optional[Tuple[int, int, bytes]], now_ns: int) -> bool:
    try:
        st = path.stat()
    except OSError:
        return saved is None
    if saved is None or st.st_mtime_ns != saved[0] or st.st_size != saved[1]:
        return False
    if abs(now_ns - st.st_mtime_ns) > _FRESH_MTIME_GUARD_NS:
        return True
    try:
        return hashlib.blake2b(path.read_bytes(), digest_size=16).digest() == saved[2]
    except OSError:
        return False


def _file_sig_capture(path: Path) -> Optional[Tuple[int, int, bytes]]:
    try:
        st = path.stat()
        digest = hashlib.blake2b(path.read_bytes(), digest_size=16).digest()
        return (st.st_mtime_ns, st.st_size, digest)
    except OSError:
        return None


def load_rules(pcb: Path) -> Rules:
    """Thread-safe mtime+size+fresh-guard `Rules` cache tracking both `.kicad_pro` and `.kicad_dru`."""
    p = Path(pcb)
    key = str(p.resolve())
    pro = p.with_suffix(".kicad_pro")
    dru = p.with_suffix(".kicad_dru")
    with _RULES_LOCK:
        hit = _RULES_CACHE.get(key)
    if hit is not None:
        now_ns = time.time_ns()
        if _file_sig_matches(pro, hit[0], now_ns) and _file_sig_matches(dru, hit[1], now_ns):
            return hit[2]
    pro_sig = _file_sig_capture(pro)
    dru_sig = _file_sig_capture(dru)
    r = Rules(p)
    with _RULES_LOCK:
        if len(_RULES_CACHE) >= _MAX_RULES_CACHE:
            _RULES_CACHE.pop(next(iter(_RULES_CACHE)))
        _RULES_CACHE[key] = (pro_sig, dru_sig, r)
    return r


def load_schematic(path: Path) -> "Schematic":
    """Thread-safe mtime+size+fresh-guard `Schematic` cache tracking root + ALL hierarchical sub-sheets."""
    p = Path(path)
    key = str(p.resolve())
    with _SCH_LOCK:
        hit = _SCH_CACHE.get(key)
    if hit is not None:
        now_ns = time.time_ns()
        if all(_file_sig_matches(Path(sp), (mt, sz, dig), now_ns) for sp, mt, sz, dig in hit[0]):
            return hit[1]
    s = Schematic(p)
    sigs: List[Tuple[str, int, int, bytes]] = []
    seen_s: set[str] = set()
    for sf in s.sheet_files:
        sp = str(sf.resolve())
        if sp in seen_s:
            continue
        seen_s.add(sp)
        try:
            _, _, mt, sz, dig = parse_sexpr_file_with_meta(sf, coerce_numbers=True)
            sigs.append((sp, mt, sz, dig))
        except OSError:
            pass
    if sigs:
        with _SCH_LOCK:
            if len(_SCH_CACHE) >= _MAX_SCH_CACHE:
                _SCH_CACHE.pop(next(iter(_SCH_CACHE)))
            _SCH_CACHE[key] = (sigs, s)
    return s


def load_board(path: Path) -> Board:
    """Thread-safe mtime+size keyed `Board` cache so `board_model`, `board_check`, and `fab` build Shapely geometry ONCE."""
    p = Path(path)
    try:
        tree, key, mtime_ns, size, digest = parse_sexpr_file_with_meta(p, coerce_numbers=True)
    except OSError:
        return Board(p)

    with _BOARD_LOCK:
        hit = _BOARD_CACHE.get(key)
    if hit is not None and hit[0] == mtime_ns and hit[1] == size and hit[2] == digest:
        return hit[3]

    b = Board(p, tree=tree)
    with _BOARD_LOCK:
        if len(_BOARD_CACHE) >= _MAX_BOARD_CACHE:
            _BOARD_CACHE.pop(next(iter(_BOARD_CACHE)))
        _BOARD_CACHE[key] = (mtime_ns, size, digest, b)
    return b


def clear_schematic_cache() -> None:
    """Clear the cached `Schematic` objects (primarily for tests)."""
    with _SCH_LOCK:
        _SCH_CACHE.clear()


def clear_rules_cache() -> None:
    """Clear the cached `Rules` objects (primarily for tests)."""
    with _RULES_LOCK:
        _RULES_CACHE.clear()


def clear_board_cache() -> None:
    """Clear the cached `Board`, `Rules`, and `Schematic` objects (primarily for tests)."""
    with _BOARD_LOCK:
        _BOARD_CACHE.clear()
    with _RULES_LOCK:
        _RULES_CACHE.clear()
    with _SCH_LOCK:
        _SCH_CACHE.clear()


def check_board(
    pcb: Path,
    sch: Optional[Path] = None,
    *,
    board: Optional[Board] = None,
    rules: Optional[Rules] = None,
    schematic_obj: Optional["Schematic"] = None,
) -> Dict[str, Any]:
    """DRC, in the format of KiCad's own report. Enforces all 8 supported `.kicad_dru` constraint kinds."""
    import shapely
    from shapely import STRtree
    from shapely.geometry import Point

    pcb = Path(pcb)
    b = board if board is not None else load_board(pcb)
    rules = rules if rules is not None else load_rules(pcb)
    out: List[Dict[str, Any]] = []

    def say(kind: str, text: str, *items: Item, at: Optional[Tuple[float, float]] = None) -> None:
        sev = rules.severity.get(kind, "error")
        if sev == "ignore":
            return
        rows = [{"description": i.name, "pos": {"x": round(i.at[0], 4), "y": round(i.at[1], 4)}, "uuid": i.uuid} for i in items]
        if at and rows:
            rows[0]["pos"] = {"x": round(at[0], 4), "y": round(at[1], 4)}
        out.append({"type": kind, "severity": sev, "description": text, "items": rows})

    for p in rules.problems:
        say("rule_not_read", p)
    if b.outline is None:
        say("invalid_outline", "The board has no closed outline")
    g = _Groups(len(b.items))
    layer_trees: Dict[str, Tuple[List[int], List[Any], Any, List[List[float]]]] = {}
    base_clr_reach = max([rules.min.get("min_clearance", 0), *[c.get("clearance", 0) or 0 for c in rules.classes.values()], *[r["min"] for r in rules.custom if r["kind"] == "clearance"]])
    for ly in b.layers:
        idx = [i for i, it in enumerate(b.items) if ly in it.shapes]
        geo = [b.items[i].shapes[ly] for i in idx]
        if not geo:
            continue
        tree = STRtree(geo)
        bnds_arr = shapely.bounds(geo)
        bnds = bnds_arr.tolist()
        layer_trees[ly] = (idx, geo, tree, bnds)
        reach = max(base_clr_reach, max((b.items[i].clearance for i in idx), default=0.0)) + 0.01
        q_boxes = shapely.box(bnds_arr[:, 0] - reach, bnds_arr[:, 1] - reach, bnds_arr[:, 2] + reach, bnds_arr[:, 3] + reach)
        xs_arr, ys_arr = tree.query(q_boxes)
        for x, y in zip(xs_arr.tolist(), ys_arr.tolist()):
            if x >= y:
                continue
            ix_x, ix_y = idx[x], idx[y]
            p, q = b.items[ix_x], b.items[ix_y]
            bx = bnds[x]
            by = bnds[y]
            if p.net == q.net and p.net:
                if (
                    g.find(ix_x) != g.find(ix_y)
                    and bx[0] <= by[2] + 1e-5 and by[0] <= bx[2] + 1e-5
                    and bx[1] <= by[3] + 1e-5 and by[1] <= bx[3] + 1e-5
                    and shapely.dwithin(geo[x], geo[y], 1e-6)
                ):
                    g.join(ix_x, ix_y)
                continue
            if p.fp is not None and p.fp is q.fp and (p.type == "Graphic" or q.type == "Graphic"):
                continue
            if p.type == q.type == "Zone" and not (p.net and q.net):
                continue
            need, why = rules.clearance(p, q, ly)
            gap_lb = max(bx[0] - by[2], by[0] - bx[2], bx[1] - by[3], by[1] - bx[3])
            if gap_lb >= max(need, 1e-5):
                continue
            d = geo[x].distance(geo[y])
            if d <= 1e-6 and not (p.net == q.net == ""):
                say("shorting_items", f"Items shorting two nets ({p.net or 'no net'} and {q.net or 'no net'})", p, q)
                continue
            if d < need - EPS and not (p.net == q.net == "" and p.fp is q.fp and p.fp is not None):
                say("clearance", f"Clearance violation ({why} clearance {need:.4f} mm; actual {d:.4f} mm)", p, q)

    holes = [(i, it, it.hole[0]) for i, it in enumerate(b.items) if it.hole]
    if holes:
        hole_geos = [x[2] for x in holes]
        hole_bnds_arr = shapely.bounds(hole_geos)
        hole_bnds = hole_bnds_arr.tolist()
        need0 = rules.min.get("min_hole_clearance", 0.0)
        h_reach = max([need0, *[r["min"] for r in rules.custom if r["kind"] == "hole_clearance"]])
        hq_boxes = shapely.box(hole_bnds_arr[:, 0] - (h_reach + 0.01), hole_bnds_arr[:, 1] - (h_reach + 0.01), hole_bnds_arr[:, 2] + (h_reach + 0.01), hole_bnds_arr[:, 3] + (h_reach + 0.01))
        for ly in b.layers:
            if ly not in layer_trees:
                continue
            idx, geo, tree, bnds = layer_trees[ly]
            hx_arr, hy_arr = tree.query(hq_boxes)
            for h, y in zip(hx_arr.tolist(), hy_arr.tolist()):
                i, it, hs = holes[h]
                q = b.items[idx[y]]
                if i == idx[y] or (it.net and it.net == q.net and it.plated):
                    continue
                r = rules.rule("hole_clearance", it, q, ly)
                need = max(r["min"] if r else 0.0, need0)
                hb = hole_bnds[h]
                yb = bnds[y]
                if max(hb[0] - yb[2], yb[0] - hb[2], hb[1] - yb[3], yb[1] - hb[3]) >= need:
                    continue
                d = hs.distance(geo[y])
                if d < need - EPS:
                    say("hole_clearance", f"Hole clearance violation ({'rule ' + repr(r['name']) if r else 'board setup constraints'} hole clearance {need:.4f} mm; actual {d:.4f} mm)", it, q)

    # Hole-to-hole (enforcing custom `.kicad_dru` `hole_to_hole` rules too — KICAD-16)
    h2h_base = rules.min.get("min_hole_to_hole", 0.0)
    h2h_reach = max([h2h_base, *[r["min"] for r in rules.custom if r["kind"] == "hole_to_hole"]])
    if holes and h2h_reach > 0:
        geo = [x[2] for x in holes]
        h2h_boxes = shapely.box(hole_bnds_arr[:, 0] - (h2h_reach + 0.01), hole_bnds_arr[:, 1] - (h2h_reach + 0.01), hole_bnds_arr[:, 2] + (h2h_reach + 0.01), hole_bnds_arr[:, 3] + (h2h_reach + 0.01))
        hx_arr, hy_arr = STRtree(geo).query(h2h_boxes)
        for x, y in zip(hx_arr.tolist(), hy_arr.tolist()):
            if x >= y:
                continue
            r_h2h = rules.rule("hole_to_hole", holes[x][1], holes[y][1], b.layers[0] if b.layers else "F.Cu")
            need_h2h = max(h2h_base, r_h2h["min"] if r_h2h else 0.0)
            bx, by = hole_bnds[x], hole_bnds[y]
            if max(bx[0] - by[2], by[0] - bx[2], bx[1] - by[3], by[1] - bx[3]) >= need_h2h:
                continue
            if geo[x].centroid.distance(geo[y].centroid) <= 0.001:
                continue
            actual = geo[x].distance(geo[y])
            if actual < need_h2h - EPS:
                say("hole_to_hole", f"Drilled holes too close together ({'rule ' + repr(r_h2h['name']) if r_h2h else 'board setup constraints'} min {need_h2h:.4f} mm; actual {actual:.4f} mm)", holes[x][1], holes[y][1])

    rect_outline: Optional[Tuple[float, float, float, float]] = None
    if b.edges is not None and b.outline is not None:
        shapely.prepare(b.outline)
        shapely.prepare(b.edges)
        if b.outline.geom_type == "Polygon" and not b.outline.interiors:
            obx0, oby0, obx1, oby1 = b.outline.bounds
            if abs(b.outline.area - (obx1 - obx0) * (oby1 - oby0)) < 1e-6:
                rect_outline = (obx0, oby0, obx1, oby1)

    # Per-item checks: track_width, via_diameter, annular_width, hole_size, edge_clearance (KICAD-16 + KICAD-17)
    edge_base = rules.min.get("min_copper_edge_clearance", 0.0)
    for it in b.items:
        item_layer = next(iter(it.shapes), b.layers[0] if b.layers else "F.Cu")
        if it.type == "Track":
            r = rules.rule("track_width", it, None, item_layer)
            need = max(r["min"] if r else 0.0, rules.min.get("min_track_width", 0.0))
            if it.what < need - 1e-6:
                say("track_width", f"Track width (minimum {need:.4f} mm; actual {it.what:.4f} mm)", it)
        elif it.type == "Via":
            r_vd = rules.rule("via_diameter", it, None, item_layer)
            min_vd = max(rules.min.get("min_via_diameter", 0.0), r_vd["min"] if r_vd else 0.0)
            if it.what < min_vd - 1e-6:
                say("via_diameter", f"Via diameter (minimum {min_vd:.4f} mm; actual {it.what:.4f} mm)", it)
            r_aw = rules.rule("annular_width", it, None, item_layer)
            min_aw = max(rules.min.get("min_via_annular_width", 0.0), r_aw["min"] if r_aw else 0.0)
            ring = (it.what - it.hole[1]) / 2.0
            if ring < min_aw - 1e-6:
                say("annular_width", f"Annular width (minimum {min_aw:.4f} mm; actual {ring:.4f} mm)", it)

        if it.hole and it.plated:
            r_hs = rules.rule("hole_size", it, None, item_layer)
            min_hs = max(rules.min.get("min_through_hole_diameter", 0.0), r_hs["min"] if r_hs else 0.0)
            if it.hole[1] < min_hs - 1e-6:
                say("drill_out_of_range", f"Hole size (minimum {min_hs:.4f} mm; actual {it.hole[1]:.4f} mm)", it)

        # THT pad annular ring check (separate `if`, not `elif`! Enforces actual pad annular width — KICAD-17)
        if it.hole and it.type == "Pad" and it.plated and it.shapes:
            r_aw = rules.rule("annular_width", it, None, item_layer)
            min_pad_aw = max(rules.min.get("min_via_annular_width", 0.0), r_aw["min"] if r_aw else 0.0)
            seen_s_ids: set[int] = set()
            for s in it.shapes.values():
                sid = id(s)
                if sid in seen_s_ids:
                    continue
                seen_s_ids.add(sid)
                if not s.buffer(1e-3, 4).contains(it.hole[0]):
                    say("annular_width", "The hole reaches past its pad", it)
                    break
                if min_pad_aw > 0:
                    ring_w = s.exterior.distance(it.hole[0])
                    if ring_w < min_pad_aw - EPS:
                        say("annular_width", f"THT pad annular width (minimum {min_pad_aw:.4f} mm; actual {ring_w:.4f} mm)", it)
                        break

        if b.edges is not None and b.outline is not None:
            edge_cache: Dict[int, Tuple[float, bool]] = {}
            for ly, s in it.shapes.items():
                r_ec = rules.rule("edge_clearance", it, None, ly)
                need_ec = max(edge_base, r_ec["min"] if r_ec else 0.0)
                sid = id(s)
                cached_ed = edge_cache.get(sid)
                if cached_ed is None:
                    if rect_outline is not None:
                        sx0, sy0, sx1, sy1 = s.bounds
                        obx0, oby0, obx1, oby1 = rect_outline
                        margin = min(sx0 - obx0, obx1 - sx1, sy0 - oby0, oby1 - sy1)
                        if margin >= need_ec:
                            d, in_b = margin, True
                        else:
                            d = s.distance(b.edges)
                            in_b = b.outline.intersects(s)
                    else:
                        d = s.distance(b.edges)
                        in_b = b.outline.intersects(s)
                    edge_cache[sid] = (d, in_b)
                else:
                    d, in_b = cached_ed
                if d < need_ec - EPS and it.pad_type != "NPTH, mechanical":
                    say("copper_edge_clearance", f"Board edge clearance violation ({'rule ' + repr(r_ec['name']) if r_ec else 'board setup constraints'} edge clearance {need_ec:.4f} mm; actual {d:.4f} mm)", it)
                    break
                if not in_b:
                    say("copper_edge_clearance", "Copper outside the board", it)
                    break

    # Keep-out areas (copper items + footprints — KICAD-17) and unfilled zones
    for z in b.zones:
        if z["bans"] is None:
            if z["layers"] and z["net"] and not z["filled"]:
                say("unfilled_zone", f"Zone '{z['name'] or z['net']}' has not been filled")
            continue
        z_area = z["area"]
        if z_area is None:
            continue
        shapely.prepare(z_area)
        z_bans = z["bans"]
        z_layers = z["layers"]
        for it in b.items:
            word = {"Track": "tracks", "Via": "vias", "Pad": "pads", "Zone": "copperpour"}.get(it.type)
            if not (word and z_bans.get(word)):
                continue
            seen_s: set[int] = set()
            for ly in z_layers:
                s = it.shapes.get(ly)
                if s is None:
                    continue
                sid = id(s)
                if sid in seen_s:
                    continue
                seen_s.add(sid)
                if z_area.intersects(s) and s.intersection(z_area).area > 1e-4:
                    say("items_not_allowed", f"Items not allowed (keepout area{' ' + repr(z['name']) if z['name'] else ''})", it)
                    break
        if z_bans.get("footprints"):
            for fp in b.footprints:
                if fp["layer"] in z_layers:
                    sd = "B" if fp["layer"] == "B.Cu" else "F"
                    ys = fp["yard"].get(sd)
                    if ys is not None and z_area.intersects(ys) and ys.intersection(z_area).area > 1e-4:
                        fake = Item("Footprint", "", {}, fp["at"], f"Footprint {fp['ref']}")
                        say("items_not_allowed", f"Footprint not allowed (keepout area{' ' + repr(z['name']) if z['name'] else ''})", fake)

    # Courtyard overlaps (do NOT skip parts with `allow_soldermask_bridges`! — KICAD-17)
    yards = [(f, side, s) for f in b.footprints for side, s in f["yard"].items()]
    for side in ("F", "B"):
        rows = [(f, s) for f, sd, s in yards if sd == side]
        for x, y in zip(*STRtree([s for _, s in rows]).query([s for _, s in rows], predicate="intersects")) if rows else ():
            if x < y and rows[x][1].intersection(rows[y][1]).area > 1e-3:
                fake = [Item("Footprint", "", {}, rows[k][0]["at"], f"Footprint {rows[k][0]['ref']}") for k in (x, y)]
                say("courtyards_overlap", "Courtyards overlap", *fake)

    # Dangling ends
    by_net: Dict[str, List[int]] = {}
    for i, it in enumerate(b.items):
        if it.net:
            by_net.setdefault(it.net, []).append(i)
    for n, ids in by_net.items():
        by_ly: Dict[str, Tuple[List[int], List[Any], List[List[float]], Any]] = {}
        for ly in b.layers:
            l_ids = [i for i in ids if ly in b.items[i].shapes]
            if not l_ids:
                continue
            l_geos = [b.items[i].shapes[ly] for i in l_ids]
            l_bnds = shapely.bounds(l_geos).tolist()
            l_tree = STRtree(l_geos) if len(l_ids) > 24 else None
            by_ly[ly] = (l_ids, l_geos, l_bnds, l_tree)
        for i in ids:
            it = b.items[i]
            if it.type == "Track":
                r = it.what / 2.0
                for end, ly in it.ends:
                    l_ids, l_geos, l_bnds, l_tree = by_ly[ly]
                    pt = Point(end)
                    if l_tree is not None:
                        connected = any(l_ids[k] != i for k in l_tree.query(pt, predicate="dwithin", distance=r))
                    else:
                        ex, ey = end
                        connected = False
                        for k, oid in enumerate(l_ids):
                            if oid == i:
                                continue
                            bx0, by0, bx1, by1 = l_bnds[k]
                            if ex >= bx0 - r and ex <= bx1 + r and ey >= by0 - r and ey <= by1 + r:
                                if shapely.dwithin(pt, l_geos[k], r):
                                    connected = True
                                    break
                    if not connected:
                        say("track_dangling", "Track has unconnected end", it, at=end)
            elif it.type == "Via":
                hit = 0
                for ly, vshape in it.shapes.items():
                    l_ids, l_geos, l_bnds, l_tree = by_ly[ly]
                    if l_tree is not None:
                        found = any(l_ids[k] != i and b.items[l_ids[k]].type != "Via" for k in l_tree.query(vshape, predicate="intersects"))
                    else:
                        vx0, vy0, vx1, vy1 = vshape.bounds
                        found = False
                        for k, oid in enumerate(l_ids):
                            if oid == i or b.items[oid].type == "Via":
                                continue
                            bx0, by0, bx1, by1 = l_bnds[k]
                            if vx0 <= bx1 and bx0 <= vx1 and vy0 <= by1 and by0 <= vy1:
                                if vshape.intersects(l_geos[k]):
                                    found = True
                                    break
                    if found:
                        hit += 1
                if hit < 2:
                    say("via_dangling", "Via is not connected or connected on only one layer", it)

    # Unconnected islands
    loose = []
    for n, ids in sorted(by_net.items()):
        real: Dict[int, List[int]] = {}
        for i in ids:
            real.setdefault(g.find(i), []).append(i)
        pads = {k: [i for i in v if b.items[i].type == "Pad"] for k, v in real.items()}
        for k, v in real.items():
            if not pads[k] and all(b.items[i].type == "Zone" for i in v):
                say("isolated_copper", "Isolated copper fill", b.items[v[0]])
        islands = [v for v in pads.values() if v]
        for other in islands[1:]:
            p, q = b.items[islands[0][0]], b.items[other[0]]
            loose.append({"type": "unconnected_items", "severity": "error", "description": "Missing connection between items", "items": [{"description": x.name, "pos": {"x": round(x.at[0], 4), "y": round(x.at[1], 4)}, "uuid": x.uuid} for x in (p, q)]})

    parity = _parity(b, sch, schematic_obj=schematic_obj) if (schematic_obj is not None or (sch and Path(sch).is_file())) else []
    return {
        "source": pcb.name,
        "date": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "checked_by": "Veriment",
        "coordinate_units": "mm",
        "ignored_checks": [{"key": k} for k, v in rules.severity.items() if v == "ignore"],
        "violations": out,
        "unconnected_items": loose,
        "schematic_parity": parity,
        "not_checked": NOT_BOARD if (sch or schematic_obj is not None) else [*NOT_BOARD, "whether the board matches a schematic"],
    }


# --- The schematic ----------------------------------------------------------------------------


class Schematic:
    """Pins and what connects them. Sheets inside sheets are followed."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.pins: List[Dict[str, Any]] = []
        self.parts: Dict[str, Dict[str, Any]] = {}
        self.problems: List[Dict[str, Any]] = []
        self.nets: Dict[str, List[Dict[str, Any]]] = {}
        self.dups: List[str] = []
        self.global_labels: List[Tuple[str, str, Tuple[float, float]]] = []
        self.sheet_files: List[Path] = []
        self._names: List[Tuple[Any, int, str]] = []
        self._up: Dict[Any, Any] = {}
        self._seen: Dict[Tuple[str, int], int] = {}
        self._sheet(self.path, "/", None, 0)
        self._finish()

    def _find(self, k: Any) -> Any:
        self._up.setdefault(k, k)
        while self._up[k] != k:
            self._up[k] = self._up[self._up[k]]
            k = self._up[k]
        return k

    def _join(self, a: Any, b: Any) -> None:
        self._up[self._find(a)] = self._find(b)

    def _sheet(self, path: Path, where: str, inst: Optional[str], depth: int) -> None:
        from cad_adapters.kicad.schematic import sym_pin_world

        self.sheet_files.append(path)
        tree = parse_sexpr_file(path, coerce_numbers=True)
        if tag_name(tree) != "kicad_sch":
            raise ValueError(f"{path.name} is not a KiCad schematic")
        sym_cls = Sym
        list_cls = list
        key = lambda p: (where, round(p[0], 2), round(p[1], 2))  # noqa: E731

        # Single top-level pass over tree[1:]
        tree_uuid = ""
        libs: Dict[str, List[Any]] = {}
        wires: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
        spots: List[Tuple[float, float]] = []
        mids: set[Any] = set()
        ncs: Dict[Any, List[Any]] = {}
        label_nodes: List[Tuple[str, int, List[Any]]] = []
        sym_nodes: List[List[Any]] = []
        sheet_nodes: List[List[Any]] = []
        for ch in tree[1:]:
            if type(ch) is list_cls and ch:
                h = ch[0]
                ct = h.name if type(h) is sym_cls else str(h)
                if ct == "wire":
                    wpts = _pts(ch)
                    a, b = wpts[0], wpts[-1]
                    wires.append((a, b))
                    self._join(key(a), key(b))
                    spots.append(a)
                    spots.append(b)
                elif ct == "junction":
                    jp = _pt(ch, "at")
                    spots.append(jp)
                    mids.add(key(jp))
                elif ct == "no_connect":
                    ncs[key(_pt(ch, "at"))] = ch
                elif ct == "label":
                    label_nodes.append(("label", 1, ch))
                elif ct == "global_label":
                    label_nodes.append(("global_label", 3, ch))
                elif ct == "hierarchical_label":
                    label_nodes.append(("hierarchical_label", 2, ch))
                elif ct == "symbol":
                    sym_nodes.append(ch)
                elif ct == "sheet":
                    sheet_nodes.append(ch)
                elif ct == "lib_symbols":
                    for s in ch[1:]:
                        if type(s) is list_cls and len(s) > 1:
                            libs[str(s[1])] = s
                elif ct == "uuid" and len(ch) > 1:
                    tree_uuid = _val_str(ch[1])

        inst = inst or "/" + tree_uuid
        lib_pins_cache: Dict[str, List[Tuple[int, int, Any]]] = {}

        def lib_pins(name: str, seen: Tuple[str, ...] = ()) -> List[Tuple[int, int, Any]]:
            if not seen:
                cached = lib_pins_cache.get(name)
                if cached is not None:
                    return cached
            s = libs.get(name)
            if s is None or name in seen:
                return []
            up = child_val(s, "extends", None)
            rows = list(lib_pins(str(up), (*seen, name))) if up else []
            for u in iter_children(s, "symbol"):
                m = re.search(r"_(\d+)_(\d+)$", str(u[1]))
                if m:
                    u0, u1 = int(m[1]), int(m[2])
                    for p in iter_children(u, "pin"):
                        rows.append((u0, u1, p))
            if not seen:
                lib_pins_cache[name] = rows
            return rows

        labels = []
        for t, strong, lb in label_nodes:
            p = _pt(lb, "at")
            lname = str(lb[1])
            labels.append((t, lname, p))
            spots.append(p)
            self._names.append((key(p), strong, lname if t == "global_label" else where + lname if where != "/" else lname))
            if t == "global_label":
                self.global_labels.append((lname, where, p))
                self._join(("global", lname), key(p))
            elif t == "label":
                self._join(("local", where, lname), key(p))
            else:
                self._join(("hier", where, lname), key(p))

        pins_here = []
        for s in sym_nodes:
            lib_name = ""
            lib_id = ""
            sx, sy, rot = 0.0, 0.0, 0.0
            props: Dict[str, str] = {}
            inst_node = None
            unit = 1
            style = 1
            on_board = True
            mirror = ""
            for ch in s[1:]:
                if type(ch) is list_cls and ch:
                    h = ch[0]
                    ct = h.name if type(h) is sym_cls else str(h)
                    if ct == "property" and len(ch) > 2:
                        props[str(ch[1])] = str(ch[2])
                    elif ct == "at":
                        sx, sy = float(ch[1]), float(ch[2])
                        rot = float(ch[3]) if len(ch) > 3 else 0.0
                    elif ct == "lib_name" and len(ch) > 1:
                        lib_name = _val_str(ch[1])
                    elif ct == "lib_id" and len(ch) > 1:
                        lib_id = _val_str(ch[1])
                    elif ct == "instances":
                        inst_node = ch
                    elif ct == "unit" and len(ch) > 1:
                        unit = int(_val_float(ch[1], 1.0))
                    elif ct == "convert" and len(ch) > 1:
                        style = int(_val_float(ch[1], 1.0) or 1)
                    elif ct == "on_board" and len(ch) > 1:
                        on_board = _val_str(ch[1]) == "yes"
                    elif ct == "mirror" and len(ch) > 1:
                        mirror = _val_str(ch[1])
            lib = lib_name or lib_id
            ref = props.get("Reference", "?")
            if inst_node is not None:
                for proj in iter_children(inst_node, "project"):
                    for ip in iter_children(proj, "path"):
                        if str(ip[1]) == inst:
                            ref = str(child_val(ip, "reference", ref))
            raw = libs.get(lib)
            power = raw is not None and first_child(raw, "power") is not None
            if raw is None:
                self.problems.append(_note("lib_symbol_missing", "error", f"The drawing of {lib} is not in the file", f"Symbol {ref}", (sx, sy)))
            if not power and not ref.startswith("#"):
                n = self._seen.get((ref, unit), 0)
                self._seen[(ref, unit)] = n + 1
                if n:
                    self.problems.append(_note("duplicate_reference", "error", f"Duplicate items {ref}", f"Symbol {ref}", (sx, sy)))
                if ref.endswith("?"):
                    self.problems.append(_note("unannotated", "error", "Symbol is not annotated", f"Symbol {ref}", (sx, sy)))
                # Preserve ALL custom component properties (MPN, LCSC, Description, Manufacturer, etc. — KICAD-34!)
                custom_fields = {
                    k: v for k, v in props.items()
                    if k not in ("Reference", "Value", "Footprint", "Datasheet")
                    and not k.startswith("ki_")
                    and v and v != "~"
                }
                self.parts.setdefault(
                    ref,
                    {
                        "value": props.get("Value", ""),
                        "footprint": props.get("Footprint", ""),
                        "on_board": on_board,
                        "lib": lib,
                        "fields": custom_fields,
                        "at": (sx, sy),
                    },
                )
            for u, st, p in lib_pins(lib):
                if u not in (0, unit) or st not in (0, style):
                    continue
                ppx, ppy = 0.0, 0.0
                num = ""
                name = ""
                hidden = False
                for pch in p[1:]:
                    if type(pch) is list_cls and pch:
                        ph = pch[0]
                        ptag = ph.name if type(ph) is sym_cls else str(ph)
                        if ptag == "at":
                            ppx, ppy = float(pch[1]), float(pch[2])
                        elif ptag == "number" and len(pch) > 1:
                            num = _val_str(pch[1])
                        elif ptag == "name" and len(pch) > 1:
                            name = _val_str(pch[1])
                        elif ptag == "hide" and len(pch) > 1 and _val_str(pch[1]) == "yes":
                            hidden = True
                    elif _val_str(pch) == "hide":
                        hidden = True
                # sym_pin_world now matches KiCad eeschema directly (rotate first, mirror second — KICAD-10)
                w = sym_pin_world(sx, sy, rot, ppx, ppy, mirror)
                kw = key(w)
                row = {"ref": ref, "num": num, "name": name, "kind": _val_str(p[1]), "at": w, "key": kw, "power": power, "nc": kw in ncs, "on_board": on_board, "hidden": hidden}
                pins_here.append(row)
                self.pins.append(row)
                self._find(kw)
                if power and row["kind"] == "power_in":
                    pval = props.get("Value", name)
                    self._names.append((kw, 4, pval))
                    self._join(("global", pval), kw)

        # A wire end, label or junction on another wire joins it. A pin joins ONLY a wire endpoint or junction (NOT wire interiors! — KICAD-18)
        for a, b in wires:
            lo0, hi0 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
            lo1, hi1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
            lo0 -= 0.01
            hi0 += 0.01
            lo1 -= 0.01
            hi1 += 0.01
            dx_w = b[0] - a[0]
            dy_w = b[1] - a[1]
            lim = 0.02 * max(math.hypot(dx_w, dy_w), 0.01)
            ka = key(a)
            for p in spots:
                if lo0 <= p[0] <= hi0 and lo1 <= p[1] <= hi1 and abs(dx_w * (p[1] - a[1]) - dy_w * (p[0] - a[0])) <= lim:
                    self._join(key(p), ka)

        ends = {key(p) for w in wires for p in w}
        on_pin = {x["key"] for x in pins_here}
        touched = {key(p) for t, _, p in labels} | on_pin
        conn_roots = {self._find(k) for k in (ends | on_pin)}
        for t, n, p in labels:
            if self._find(key(p)) not in conn_roots:
                self.problems.append(_note("label_dangling", "error", "Label not connected", f"{t.replace('_', ' ').capitalize()} '{n}'", p))
        for k, n in ncs.items():
            if k not in on_pin:
                self.problems.append(_note("no_connect_dangling", "warning", "Unconnected \"no connection\" flag", "No connect", k[1:]))
        busy: Dict[Any, int] = {}
        for w in wires:
            for p in w:
                kw = key(p)
                busy[kw] = busy.get(kw, 0) + 1
        for a, b in wires:
            for p in (a, b):
                k = key(p)
                if busy[k] == 1 and k not in touched and k not in mids and not _on_other(p, (a, b), wires):
                    self.problems.append(_note("unconnected_wire_endpoint", "warning", "Unconnected wire endpoint", "Wire", p))
        for sh in sheet_nodes:
            props = {str(p[1]): str(p[2]) for p in iter_children(sh, "property") if len(p) > 2}
            f = props.get("Sheetfile") or props.get("Sheet file") or ""
            sub = path.parent / f
            name = props.get("Sheetname") or props.get("Sheet name") or f
            if not f or not sub.is_file() or depth > 12:
                self.problems.append(_note("sheet_missing", "error", f"The sheet {f or name} can't be opened", f"Sheet {name}", _pt(sh, "at")))
                continue
            inner = f"{where}{name}/"
            for p in iter_children(sh, "pin"):
                pat = _pt(p, "at")
                kpat = key(pat)
                self._join(kpat, ("hier", inner, str(p[1])))
                for a, b in wires:
                    if _between(pat, a, b):
                        self._join(kpat, key(a))
            self._sheet(sub, inner, f"{inst}/{child_val(sh, 'uuid', '')}", depth + 1)

    def _own_name(self, q: Dict[str, Any], open_pin: bool) -> str:
        """What KiCad calls a net that nobody named: by its first pin."""
        said = "" if q["name"] in ("", "~", q["num"]) else q["name"].replace("/", "{slash}")
        twin = any(p is not q and p["ref"] == q["ref"] and p["name"] == q["name"] and p["num"] != q["num"] for p in self.pins)
        tail = (said + (f"-Pad{q['num']}" if open_pin or twin else "")) if said else f"Pad{q['num']}"
        return f"{'unconnected' if open_pin else 'Net'}-({q['ref']}-{tail})"

    def _finish(self) -> None:
        best: Dict[Any, Tuple[int, str]] = {}
        for k, s, n in self._names:
            r = self._find(k)
            if r not in best or (-s, n) < (-best[r][0], best[r][1]):
                best[r] = (s, n)
        groups: Dict[Any, List[Dict[str, Any]]] = {}
        for p in self.pins:
            groups.setdefault(self._find(p["key"]), []).append(p)
        for r, ps in groups.items():
            real = [p for p in ps if not p["power"]]
            name = best[r][1] if r in best else None
            if name is None:
                q = min(real, key=lambda p: (p["ref"], p["num"])) if real else None
                name = self._own_name(q, len(real) == 1) if q else "?"
            while name in self.nets:
                name += "'"
            self.nets[name] = ps
            strong = {n for k, s, n in self._names if s >= 3 and self._find(k) == r}
            if len(strong) > 1:
                self.problems.append(_note("multiple_net_names", "warning", f"Both {' and '.join(sorted(strong)[:2])} are attached to the same items", f"Net {name}", ps[0]["at"]))


def _between(p: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> bool:
    return abs(math.dist(a, p) + math.dist(p, b) - math.dist(a, b)) < 0.01


def _on_other(p: Tuple[float, float], me: Any, wires: Sequence[Any]) -> bool:
    return any(w != me and _between(p, *w) for w in wires)


def _note(kind: str, sev: str, text: str, item: str, at: Sequence[float]) -> Dict[str, Any]:
    return {"type": kind, "severity": sev, "description": text, "items": [{"description": item, "pos": {"x": round(float(at[0]), 4), "y": round(float(at[1]), 4)}}]}


_DRIVES = {"output", "power_out"}


def check_schematic(sch: Path, *, schematic_obj: Optional[Schematic] = None) -> Dict[str, Any]:
    """ERC, in the format of KiCad's own report (including `single_global_label`, missing footprints & `.kicad_pro` severities)."""
    sch_p = Path(sch)
    s = schematic_obj if schematic_obj is not None else load_schematic(sch_p)
    # Load ERC severities & exclusions from `.kicad_pro` when present (KICAD-18)
    erc_sev = dict(ERC_SEVERITY)
    exclusions: List[str] = []
    pro_p = sch_p.with_suffix(".kicad_pro")
    if pro_p.is_file():
        try:
            doc = json.loads(pro_p.read_text(encoding="utf-8"))
            erc_cfg = doc.get("erc") or {}
            for k, v in (erc_cfg.get("rule_severities") or {}).items():
                if isinstance(v, str):
                    erc_sev[k] = v
            exclusions = [str(e) for e in (erc_cfg.get("erc_exclusions") or [])]
        except ValueError:
            pass

    out: List[Dict[str, Any]] = []

    def emit(kind: str, default_sev: str, text: str, item: str, at: Sequence[float]) -> None:
        sev = erc_sev.get(kind, default_sev)
        if sev == "ignore":
            return
        note = _note(kind, sev, text, item, at)
        if exclusions and any(kind in ex and item in ex for ex in exclusions):
            note["excluded"] = True
        out.append(note)

    for prob in s.problems:
        sev = erc_sev.get(prob["type"], prob["severity"])
        if sev == "ignore":
            continue
        p_copy = {**prob, "severity": sev}
        out.append(p_copy)

    # Check single_global_label (dangling global label appearing only once in schematic — KICAD-18)
    gl_counts: Dict[str, List[Tuple[str, Tuple[float, float]]]] = {}
    for gname, gwhere, gpt in s.global_labels:
        gl_counts.setdefault(gname, []).append((gwhere, gpt))
    power_names = {p["name"] for p in s.pins if p["power"]} | {n for k, st, n in s._names if st >= 4}
    for gname, locs in gl_counts.items():
        if len(locs) == 1 and gname not in power_names:
            gwhere, gpt = locs[0]
            # Verify the net doesn't already join >= 2 real pins directly by wire
            r = s._find((gwhere, round(gpt[0], 2), round(gpt[1], 2)))
            net_pins = [p for p in s.pins if not p["power"] and s._find(p["key"]) == r]
            if len({(p["ref"], p["num"]) for p in net_pins}) <= 1:
                emit("single_global_label", "error", f"Global label '{gname}' is not connected to any other global label", f"Global label '{gname}'", gpt)

    # Check missing footprints for on-board parts (KICAD-18)
    for ref, info in s.parts.items():
        if info["on_board"] and not info["footprint"]:
            emit("footprint_missing", "warning", f"Symbol {ref} has no footprint assigned", f"Symbol {ref}", info.get("at", (0, 0)))

    for name, ps in s.nets.items():
        real = [p for p in ps if not p["ref"].startswith("#")]
        who = lambda p: f"Symbol {p['ref']} Pin {p['num']} [{p['name']}, {p['kind']}]"  # noqa: E731
        alone = len({(p["ref"], p["num"], p["at"]) for p in ps}) == 1
        for p in real:
            if alone and not p["nc"] and p["kind"] not in ("no_connect", "free"):
                emit("pin_not_connected", "error", "Pin not connected", who(p), p["at"])
            elif not alone and p["nc"]:
                emit("no_connect_connected", "warning", "A pin with a \"no connection\" flag is connected", who(p), p["at"])
        if alone:
            continue
        kinds = [p["kind"] for p in ps]
        if any(k == "no_connect" for k in kinds) and len({(p["ref"], p["num"]) for p in real}) > 1:
            p = next(p for p in ps if p["kind"] == "no_connect")
            emit("pin_to_pin", "warning", "A pin that must stay free is connected", who(p), p["at"])
        hard = [p for p in ps if p["kind"] in _DRIVES]
        # Key by (ref, num) — NOT (ref, name) — so two same-named output pins on one IC aren't missed (KICAD-18)
        spots = {(p["ref"], p["num"]) for p in hard}
        if len(spots) > 1 and any(p["kind"] == "output" for p in hard):
            emit("pin_to_pin", "error", f"Two outputs drive one net ({name})", " and ".join(who(p) for p in hard[:2]), hard[0]["at"])
        elif len(spots) > 1:
            emit("pin_to_pin", "error", f"Two power outputs on one net ({name})", " and ".join(who(p) for p in hard[:2]), hard[0]["at"])
        needs = [p for p in real if p["kind"] == "power_in"]
        if needs and not any(p["kind"] == "power_out" for p in ps):
            emit("power_pin_not_driven", "error", "Input Power pin not driven by any Output Power pins", who(needs[0]), needs[0]["at"])
        ins = [p for p in real if p["kind"] == "input"]
        if ins and all(p["kind"] in ("input", "power_in") for p in ps if not (p["ref"].startswith("#") and p["kind"] == "power_in")) and not any(p["power"] for p in ps):
            emit("pin_not_driven", "error", "Input pin not driven by any Output pins", who(ins[0]), ins[0]["at"])

    return {
        "source": sch_p.name,
        "date": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "checked_by": "Veriment",
        "coordinate_units": "mm",
        "ignored_checks": [{"key": k} for k, v in erc_sev.items() if v == "ignore"],
        "sheets": [{"path": "/", "violations": out}],
        "not_checked": NOT_SCH,
    }


def _parity(b: Board, sch: Optional[Path], *, schematic_obj: Optional[Schematic] = None) -> List[Dict[str, Any]]:
    """Does the board have the schematic's parts and connections?"""
    s = schematic_obj if schematic_obj is not None else load_schematic(Path(sch))  # type: ignore[arg-type]
    out = []
    fps: Dict[str, Dict[str, Any]] = {}
    for f in b.footprints:
        if f["ref"] in fps:
            out.append(_note("duplicate_footprints", "warning", "Duplicate footprints", f"Footprint {f['ref']}", f["at"]))
        fps[f["ref"]] = f
    want = {r for r, p in s.parts.items() if p["on_board"]}
    for r in sorted(want - set(fps)):
        out.append(_note("missing_footprint", "error", f"Missing footprint {r} ({s.parts[r]['value']})", f"Symbol {r}", (0, 0)))
    for r in sorted(set(fps) - want):
        if not {"board_only", "exclude_from_bom"} & set(fps[r]["attr"]):
            out.append(_note("extra_footprint", "warning", "Extra footprint", f"Footprint {r}", fps[r]["at"]))
    on_board: Dict[Tuple[str, str], str] = {(r, num): it.net for r, f in fps.items() for num, it in f["pads"] if num}
    of: Dict[Tuple[str, str], str] = {}
    for name, ps in s.nets.items():
        for p in ps:
            if p["ref"] in want and p["ref"] in fps:
                of[(p["ref"], p["num"])] = name
    for (r, num), name in sorted(of.items()):
        if (r, num) not in on_board:
            out.append(_note("net_conflict", "error", f"No pad for pin {num} of {r}, which the schematic connects to {name}", f"Footprint {r}", fps[r]["at"]))
    for name, ps in s.nets.items():
        seen: Dict[str, Tuple[str, str]] = {}
        for p in ps:
            k = (p["ref"], p["num"])
            if of.get(k) == name and k in on_board:
                seen.setdefault(on_board[k], k)
        if len(seen) > 1:
            a, c = list(seen.items())[:2]
            out.append(_note("net_conflict", "error", f"The schematic joins {'.'.join(a[1])} and {'.'.join(c[1])} ({name}), but the board has them on {a[0] or 'no net'} and {c[0] or 'no net'}", f"Pad {a[1][1]} of {a[1][0]}", fps[a[1][0]]["at"]))
    back: Dict[str, Dict[str, Tuple[str, str]]] = {}
    for k, n in on_board.items():
        if n and k in of:
            back.setdefault(n, {}).setdefault(of[k], k)
    for n, m in back.items():
        if len(m) > 1:
            a, c = list(m.items())[:2]
            out.append(_note("net_conflict", "error", f"The board joins {'.'.join(a[1])} and {'.'.join(c[1])} on {n}, but the schematic keeps them apart ({a[0]} and {c[0]})", f"Pad {a[1][1]} of {a[1][0]}", fps[a[1][0]]["at"]))
    return out


def check_connector_poke_yoke(b: Board) -> List[Dict[str, Any]]:
    """Warn if two connectors with the exact same footprint & pin count carry incompatible power rails (KICAD-38)."""
    from env_core import connectors as ec_conn

    by_fp: Dict[Tuple[str, int], List[Tuple[str, set[str], Tuple[float, float]]]] = {}
    for fp in b.footprints:
        lib = fp["lib"]
        if not re.search(r"^Connector|^TerminalBlock|USB|XT\d\d|JST|Molex|PinHeader|Phoenix", lib, re.I):
            continue
        rails: set[str] = set()
        pin_nums = set()
        for num, it in fp["pads"]:
            if num:
                pin_nums.add(num)
            if it.net:
                r = ec_conn.rail(it.net.lstrip("/"))
                if r and r != "0 V":
                    rails.add(r)
        by_fp.setdefault((lib, len(pin_nums)), []).append((fp["ref"], rails, fp["at"]))

    warnings: List[Dict[str, Any]] = []
    for (lib, cnt), group in by_fp.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            r1, rails1, at1 = group[i]
            for j in range(i + 1, len(group)):
                r2, rails2, _ = group[j]
                if rails1 != rails2 and (rails1 or rails2):
                    warnings.append(
                        _note(
                            "connector_poke_yoke",
                            "warning",
                            f"Connectors {r1} ({', '.join(sorted(rails1)) or 'logic'}) and {r2} ({', '.join(sorted(rails2)) or 'logic'}) share identical {cnt}-pin footprint '{lib.split(':')[-1]}' across incompatible voltage domains — risk of misplugging!",
                            f"Footprint {r1}",
                            at1,
                        )
                    )
    return warnings


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-pcb-check", description="DRC and ERC on KiCad files, without KiCad.")
    ap.add_argument("file", help=".kicad_pcb or .kicad_sch")
    ap.add_argument("--json", metavar="FILE", help="Write the full report")
    a = ap.parse_args(argv)
    p = Path(a.file)
    pcb, sch = p.with_suffix(".kicad_pcb"), p.with_suffix(".kicad_sch")
    rep: Dict[str, Any] = {}
    bad = 0
    try:
        if sch.is_file():
            rep["erc"] = check_schematic(sch)
        if pcb.is_file() and p.suffix == ".kicad_pcb":
            rep["drc"] = check_board(pcb, sch if sch.is_file() else None)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for kind, r in rep.items():
        rows = r.get("violations", []) + r.get("unconnected_items", []) + r.get("schematic_parity", []) + [v for s in r.get("sheets", []) for v in s["violations"]]
        err = sum(v["severity"] == "error" for v in rows)
        bad += err
        print(f"{kind.upper()}: {err} error{'s' if err != 1 else ''}, {len(rows) - err} warnings")
        for v in rows[:40]:
            at = v["items"][0]["pos"] if v["items"] else {"x": 0, "y": 0}
            print(f"  {v['severity']:<7} {v['description']}  at {at['x']:.2f}, {at['y']:.2f}  {'; '.join(i['description'] for i in v['items'])}")
        print(f"  Not checked here: {', '.join(r['not_checked'])}")
    if a.json:
        Path(a.json).write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
