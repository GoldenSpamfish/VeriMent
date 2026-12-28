"""Everything the workbench shows about a board: layers, nets, parts, schematic, heights, heat and the room things need.

`load(project, view)` is read straight from the KiCad files, so it is never older than they are. A `kind: board` view may add
what the files don't say (all optional):

    title: Spine board
    kind: board
    board: eda/spine/spine.kicad_pcb        # the schematic beside it is found
    power_w: {U1: 1.4}                      # heat each part gives off
    volts: {+24V: 24}
    amps: {+24V: 6}                         # the most a net carries
    air_c: 45
    limit_c: 105                            # the hottest a part or the board may get
    plugs: {J1: {plug: 14, wire: 30}}       # mm past the housing, and before the wires bend

What `electronics.boards` in `system.yaml` says about the same board is used too; the view wins.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import struct
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from cad_adapters.kicad import board_check as bc, catalog as _catalog, parts3d
from cad_adapters.kicad.fab import Fab
from cad_adapters.kicad.schematic import sym_pin_world
from cad_adapters.kicad.sexpr import child_float, child_val, first_child, iter_children, parse_sexpr, tag_name
from cad_adapters.kicad.stackup import solder_mask_palette

VERSION = 5


def _r(v: float, n: int = 3) -> float:
    return round(float(v), n) + 0.0


def _pin(name: Optional[str], num: str) -> str:
    """A pin's name as people read it: `~{CS}` gets its bar, and names that only repeat the number are left out."""
    if not name or name == "~" or name == num or re.fullmatch(rf"Pin_{re.escape(num)}", name):
        return ""
    return re.sub(r"~\{([^}]*)\}", lambda m: "".join(c + "\u0305" for c in m[1]), name)


def _rings(g: Any, tol: float = 0.01) -> List[List[float]]:
    """Outlines and holes as flat lists of numbers."""
    from cad_adapters.kicad.board_writer import _polys

    out = []
    for p in _polys(g.simplify(tol) if tol else g):
        for r in (p.exterior, *p.interiors):
            out.append([_r(v) for q in list(r.coords)[:-1] for v in q[:2]])
    return out


def extras(project: Path, pcb: Path, view: Mapping[str, Any]) -> Dict[str, Any]:
    """What the project says about this board outside the KiCad files."""
    out: Dict[str, Any] = {"power_w": {}, "volts": {}, "amps": {}, "plugs": {}, "air_c": None, "limit_c": None, "top": 12.0, "bottom": 10.0, "rails": []}
    try:
        import yaml

        sys_yaml = yaml.safe_load((Path(project) / "system.yaml").read_text(encoding="utf-8")) or {}
        boards = ((sys_yaml.get("electronics") or {}).get("boards")) or []
    except Exception:  # noqa: BLE001
        boards = []
    for b in boards if isinstance(boards, list) else []:
        if isinstance(b, dict) and b.get("kicad_pcb") and (Path(project) / str(b["kicad_pcb"])).resolve() == pcb:
            c = b.get("pcb_physics") or {}
            out["power_w"].update({str(k): float(v) for k, v in (c.get("component_power_w") or {}).items()})
            out["volts"].update({str(k): float(v) for k, v in (c.get("net_voltages") or {}).items()})
            out["rails"] = [r for r in c.get("rails") or [] if isinstance(r, dict) and r.get("sinks")]
            for r in out["rails"]:
                out["amps"][str(r.get("net"))] = _r(sum(float(v) for v in r["sinks"].values()))
            out["air_c"], out["limit_c"] = c.get("t_amb_c"), c.get("max_board_temp_c")
            out["top"], out["bottom"] = float(c.get("h_conv_top_w_m2k", 12)), float(c.get("h_conv_bot_w_m2k", 10))
    for k in ("power_w", "volts", "amps", "plugs"):
        if isinstance(view.get(k), dict):
            out[k].update({str(a): b for a, b in view[k].items()})
    for k in ("air_c", "limit_c"):
        if isinstance(view.get(k), (int, float)):
            out[k] = float(view[k])
    return out


def carries(width: float, thick: float, inner: bool, rise: float = 10.0) -> float:
    """Amps for a copper track that warms by `rise` °C (IPC-2221 baseline)."""
    mils2 = (width / 0.0254) * (thick / 0.0254)
    return (0.024 if inner else 0.048) * max(rise, 0.5) ** 0.44 * mils2**0.725


def carries_ipc2152(
    width: float,
    thick: float,
    inner: bool,
    rise: float = 10.0,
    *,
    has_plane: bool = True,
    board_thick_mm: float = 1.6,
) -> float:
    """IPC-2152 track ampacity estimate backed by `library/pcb/pcb_standards.yaml` (KICAD-25)."""
    area_mil2 = max((width / 0.0254) * (thick / 0.0254), 1e-4)
    dt = max(float(rise), 0.5)
    try:
        from env_core.electronics_lib import _ipc2152_params
        _, k, b, c, int_mult, plane_mult, _ = _ipc2152_params()
    except Exception:
        k, b, c, int_mult, plane_mult = 0.0647, 0.4281, 0.6732, 0.80, 1.38
    # Canonical IPC-2152 universal curve is already the no-plane baseline (1.6 mm FR-4, still air)
    inner_mod = int_mult if inner else 1.0
    plane_mod = plane_mult if has_plane else 1.0
    thick_mod = min(1.25, max(0.80, (board_thick_mm / 1.6) ** 0.18))
    return float(k * inner_mod * plane_mod * thick_mod * (dt ** b) * (area_mil2 ** c))


# --- Schematic ----------------------------------------------------------------------------------


def schematic(path: Path, *, schematic_obj: Optional[bc.Schematic] = None) -> Dict[str, Any]:
    """The drawing as simple strokes and words, each tagged with its part or net."""
    s = schematic_obj if schematic_obj is not None else bc.Schematic(path)
    net_at = {k: n for n, ps in s.nets.items() for k in {s._find(p["key"]) for p in ps}}
    sheets: List[Dict[str, Any]] = []

    def sheet(file: Path, where: str, title: str, depth: int) -> None:
        tree = parse_sexpr(file.read_text(encoding="utf-8"), coerce_numbers=True)
        name = lambda p: net_at.get(s._find((where, round(p[0], 2), round(p[1], 2))), "").lstrip("/")  # noqa: E731
        L: List[Any] = []
        for w in iter_children(tree, "wire"):
            a, b = bc._pts(w)[0], bc._pts(w)[-1]
            L.append(["w", name(a), _r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])])
        for w in iter_children(tree, "bus"):
            a, b = bc._pts(w)[0], bc._pts(w)[-1]
            L.append(["b", "", _r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])])
        L += [["j", name(bc._pt(j, "at")), *map(_r, bc._pt(j, "at"))] for j in iter_children(tree, "junction")]
        L += [["x", "", *map(_r, bc._pt(j, "at"))] for j in iter_children(tree, "no_connect")]
        for t, k in (("label", "l"), ("global_label", "g"), ("hierarchical_label", "h")):
            for lb in iter_children(tree, t):
                a = first_child(lb, "at")
                p = (float(a[1]), float(a[2]))
                L.append([k, name(p), _r(p[0]), _r(p[1]), float(a[3]) if len(a) > 3 else 0, str(lb[1]), str(child_val(lb, "shape", "")), _size(lb)])
        for tx in iter_children(tree, "text"):
            a = first_child(tx, "at")
            L.append(["t", "", _r(a[1]), _r(a[2]), float(a[3]) if len(a) > 3 else 0, str(tx[1]), "l", _size(tx)])
        libs = {str(q[1]): q for q in (first_child(tree, "lib_symbols") or [None])[1:] if isinstance(q, list)}

        def units(lib: str, seen: Tuple[str, ...] = ()) -> List[Tuple[int, int, Any]]:
            q = libs.get(lib)
            if q is None or lib in seen:
                return []
            up = child_val(q, "extends", None)
            rows = units(str(up), (*seen, lib)) if up else []
            for u in iter_children(q, "symbol"):
                m = re.search(r"_(\d+)_(\d+)$", str(u[1]))
                if m:
                    rows.append((int(m[1]), int(m[2]), u))
            return rows

        refs = {(round(p["at"][0], 2), round(p["at"][1], 2)): p["ref"] for p in s.pins if p["key"][0] == where}
        for sy in iter_children(tree, "symbol"):
            lib = str(child_val(sy, "lib_name", "") or child_val(sy, "lib_id", ""))
            a = first_child(sy, "at")
            x, y, rot = float(a[1]), float(a[2]), float(a[3]) if len(a) > 3 else 0.0
            mir = str(child_val(sy, "mirror", ""))
            unit, style = int(child_float(sy, "unit", 1)), int(child_float(sy, "convert", 1) or 1)
            raw = libs.get(lib)
            power = raw is not None and first_child(raw, "power") is not None
            props = {str(q[1]): q for q in iter_children(sy, "property")}
            ref = str(props["Reference"][2]) if "Reference" in props else "?"

            # Use shared KiCad-exact rotate-first-then-mirror transform (KICAD-10)
            def put(px: float, py: float) -> Tuple[float, float]:
                wx, wy = sym_pin_world(x, y, rot, px, py, mir)
                return _r(wx), _r(wy)

            hide_n = raw is not None and _hides(raw, "pin_numbers")
            hide_m = raw is not None and _hides(raw, "pin_names")
            off = child_float(first_child(raw, "pin_names") or [None], "offset", 0.508) if raw is not None else 0.508
            mine: List[Any] = []
            for u, st, node in units(lib):
                if u not in (0, unit) or st not in (0, style):
                    continue
                for g in node[1:]:
                    t = tag_name(g)
                    fill = {"background": 1, "outline": 2, "color": 1}.get(str(child_val(first_child(g, "fill") or [None], "type", "")), 0) if isinstance(g, list) else 0
                    if t == "rectangle":
                        p, q = bc._pt(g, "start"), bc._pt(g, "end")
                        mine.append(["p", fill, 1, [v for z in ((p[0], p[1]), (q[0], p[1]), (q[0], q[1]), (p[0], q[1])) for v in put(*z)]])
                    elif t == "polyline":
                        pts = bc._pts(g)
                        mine.append(["p", fill, int(len(pts) > 2 and pts[0] == pts[-1]), [v for z in pts for v in put(*z)]])
                    elif t == "arc":
                        mine.append(["p", fill, 0, [v for z in bc._arc(bc._pt(g, "start"), bc._pt(g, "mid"), bc._pt(g, "end"), 16) for v in put(*z)]])
                    elif t == "circle":
                        p, r = bc._pt(g, "center"), child_float(g, "radius")
                        mine.append(["p", fill, 1, [v for i in range(24) for v in put(p[0] + r * math.cos(i * math.pi / 12), p[1] + r * math.sin(i * math.pi / 12))]])
                    elif t == "text" and len(g) > 2:
                        ga = first_child(g, "at")
                        mine.append(["t", *put(float(ga[1]), float(ga[2])), 0, str(g[1]), "c", _size(g)])
                    elif t == "pin":
                        pa = first_child(g, "at")
                        px, py, pr = float(pa[1]), float(pa[2]), float(pa[3]) if len(pa) > 3 else 0.0
                        n = child_float(g, "length", 2.54)
                        tip = put(px, py)
                        if _hides(g, "hide") or any(str(z) == "hide" for z in g[1:] if not isinstance(z, list)):
                            continue
                        dx, dy = math.cos(math.radians(pr)), math.sin(math.radians(pr))
                        foot, inn, mid = put(px + n * dx, py + n * dy), put(px + (n + off) * dx, py + (n + off) * dy), put(px + n * dx / 2, py + n * dy / 2)
                        num, nm = str((first_child(g, "number") or [0, ""])[1]), str((first_child(g, "name") or [0, ""])[1])
                        mine.append(["n", name(tip), *tip, *foot, "" if hide_n or power else num, "" if hide_m or power else _pin(nm, num), *inn, *mid])
            words = []
            for k in ("Reference", "Value"):
                q = props.get(k)
                if q is None or _hides(q, "hide") or _hides(first_child(q, "effects") or [None], "hide") or any(str(z) == "hide" for z in (first_child(q, "effects") or [None])[1:] if not isinstance(z, list)):
                    continue
                qa = first_child(q, "at")
                js = [str(z) for z in (first_child(first_child(q, "effects") or [None], "justify") or [None])[1:]]
                words.append([k[0], _r(qa[1]), _r(qa[2]), (float(qa[3]) + rot) % 180 if len(qa) > 3 else 0, str(q[2]), "l" if "left" in js else "r" if "right" in js else "c", _size(q)])
            if power:
                pin = next((m for m in mine if m[0] == "n"), None)
                L.append(["P", pin[1] if pin else str(props["Value"][2]).lstrip("/"), mine, words[-1:] if words else []])
            else:
                real = next((refs[(m[2], m[3])] for m in mine if m[0] == "n" and (m[2], m[3]) in refs and refs[(m[2], m[3])].rstrip("0123456789") == ref.rstrip("0123456789")), ref) if depth else ref
                L.append(["S", real, mine, words])
        page = str(child_val(tree, "paper", "A4"))
        tb = first_child(tree, "title_block") or [None]
        sheets.append({"title": title or str(child_val(tb, "title", "")) or file.stem.replace("_", " "), "items": L, "paper": page})
        if depth < 6:
            for sh in iter_children(tree, "sheet"):
                props = {str(q[1]): str(q[2]) for q in iter_children(sh, "property") if len(q) > 2}
                sub, label = props.get("Sheetfile") or props.get("Sheet file"), props.get("Sheetname") or props.get("Sheet name") or "Sheet"
                a, z = first_child(sh, "at"), first_child(sh, "size")
                L.append(["B", label, _r(a[1]), _r(a[2]), _r(z[1]), _r(z[2])])
                f = (file.parent / str(sub)).resolve() if sub else None
                if f and f.is_file():
                    inner = next((k for k in {p["key"][0] for p in s.pins} if k != where and k.startswith(where) and label in k), None) or f"{where}{label}/"
                    sheet(f, inner, label, depth + 1)

    sheet(Path(path), "/", "", 0)
    for sh in sheets:
        X, Y = _extent(sh["items"])
        sh["box"] = [_r(min(X, default=0)), _r(min(Y, default=0)), _r(max(X, default=100)), _r(max(Y, default=100))]
    return {"sheets": sheets}


def _extent(items: Any) -> Tuple[List[float], List[float]]:
    X: List[float] = []
    Y: List[float] = []
    for q in items:
        if q[0] in "wb":
            X += [q[2], q[4]]
            Y += [q[3], q[5]]
        elif q[0] in "lgh":
            X += [q[2] - (len(q[5]) + 2 if q[4] == 180 else 0), q[2] + (len(q[5]) + 2 if q[4] == 0 else 0)]
            Y += [q[3], q[3]]
        elif q[0] == "B":
            X += [q[2], q[2] + q[4]]
            Y += [q[3], q[3] + q[5]]
        elif q[0] in "SP":
            for m in q[2]:
                if m[0] == "p":
                    X += m[3][::2]
                    Y += m[3][1::2]
                elif m[0] == "n":
                    X += [m[2], m[4]]
                    Y += [m[3], m[5]]
            X += [w[1] for w in q[3]]
            Y += [w[2] for w in q[3]]
        elif q[0] == "t":
            X += [q[2], q[2] + len(q[5].split("\n")[0]) * q[7] * 0.8]
            Y += [q[3], q[3]]
    return X, Y


def _size(node: Any) -> float:
    f = first_child(first_child(node, "effects") or [None], "font") or [None]
    z = first_child(f, "size")
    return float(z[1]) if z else 1.27


def _hides(node: Any, tag: str) -> bool:
    if tag == "hide":
        return str(child_val(node, "hide", "no")) == "yes"
    q = first_child(node, tag)
    return q is not None and (any(str(z) == "hide" for z in q[1:] if not isinstance(z, list)) or str(child_val(q, "hide", "no")) == "yes")


# --- The board ----------------------------------------------------------------------------------


def _place(g: Any) -> Tuple[float, float, float, bool]:
    at = first_child(g, "at")
    return float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0, str(child_val(g, "layer", "F.Cu")) == "B.Cu"


def matrix(g: Any, thick: float) -> List[List[float]]:
    """From a part's own frame (y up, on the board at z 0) to the board's: x right, y up, top face at z 0."""
    x, y, rot, back = _place(g)
    a = math.radians(rot)
    c, s = math.cos(a), math.sin(a)
    if not back:
        return [[c, -s, 0, x], [s, c, 0, -y], [0, 0, 1, 0]]
    return [[c, s, 0, x], [s, -c, 0, -y], [0, 0, -1, -thick]]


def move(m: Sequence[Sequence[float]], p: Sequence[float]) -> Tuple[float, float, float]:
    return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3] for i in range(3))  # type: ignore[return-value]


def turn(m: Sequence[Sequence[float]], d: Sequence[float]) -> List[float]:
    return [round(sum(m[i][k] * d[k] for k in range(3)), 4) + 0.0 for i in range(3)]


def _boxes(shape: Mapping[str, Any], m: Any) -> Optional[List[float]]:
    b = shape.get("box")
    if not b or not shape.get("tri"):
        return None
    ps = [move(m, (b[i], b[j], b[k])) for i in (0, 3) for j in (1, 4) for k in (2, 5)]
    return [_r(min(p[i] for p in ps)) for i in range(3)] + [_r(max(p[i] for p in ps)) for i in range(3)]


def heatsink(ref: str, parts: Mapping[str, Dict[str, Any]], gap: float = 0.5) -> Optional[Dict[str, Any]]:
    """The largest rectangle centred over a chip that clears everything taller around it."""
    me = parts[ref]
    b = me.get("box3")
    if not b:
        return None
    up = me["side"] == "top"
    top = b[5] if up else -b[2]
    cx, cy = (b[0] + b[3]) / 2, (b[1] + b[4]) / 2
    near = []
    for r, p in parts.items():
        q = p.get("box3")
        if r == ref or not q or p["side"] != me["side"]:
            continue
        tall = q[5] if up else -q[2]
        if tall > top - 0.05:
            near.append((r, max(q[0] - cx, cx - q[3], 0) - gap, max(q[1] - cy, cy - q[4], 0) - gap, tall))
    best: Tuple[float, float, float, List[Any]] = (0, 0, 0, [])
    steps = sorted({min(max(n[1], 0), 25.0) for n in near} | {25.0})
    for hx in steps:
        block = [n for n in near if n[1] < hx - 1e-6]
        hy = min([n[2] for n in block] + [25.0])
        area = hx * hy
        if hx > 0 and hy > 0 and area > best[0] and min(hx, hy) > 1:
            best = (area, hx, hy, block)
    if not best[0]:
        return {"w": 0, "d": 0, "stops": [n[0] for n in sorted(near, key=lambda n: max(n[1], n[2]))[:3]], "seat": _r(top, 2)}
    _, hx, hy, _ = best
    touch = sorted((n for n in near if abs(n[1] - hx) < 0.3 and n[2] < hy or abs(n[2] - hy) < 0.3 and n[1] < hx), key=lambda n: -n[3])
    return {"w": _r(2 * hx, 1), "d": _r(2 * hy, 1), "at": [_r(cx), _r(cy)], "seat": _r(top, 2), "stops": [n[0] for n in touch[:4]], "clear": _r(max((n[3] for n in near if n[1] < 25 and n[2] < 25), default=top) - top + gap, 1), "open": hx >= 25 and hy >= 25}


def export_connector_ports(board_data: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Export PCB connectors in `views/wiring.yaml` `devices.<board>.ports` schema so Board & Wiring modes share one truth (KICAD-04)."""
    ports: Dict[str, Dict[str, Any]] = {}
    for p in board_data.get("parts") or []:
        if p.get("kind") != "connector":
            continue
        cf = p.get("connector_family") or {}
        pins_map = {str(q["n"]): (q["net"] or q["name"] or "") for q in p.get("pins") or [] if q.get("n")}
        ports[p["ref"]] = {
            "type": cf.get("type") or f"plug-{max(1, len(pins_map))}",
            "label": p.get("value") or p["ref"],
            "pins": pins_map,
            "family": cf.get("family", ""),
            "rated_amps": cf.get("rated_amps"),
            "gauge_awg": cf.get("gauge_awg"),
            "mating_part": cf.get("mating_part", ""),
        }
    return ports


def build(project: Path, pcb: Path, view: Mapping[str, Any]) -> Dict[str, Any]:
    """All of it, as plain data. Parses `.kicad_pcb` and `.kicad_sch` ONCE (eliminating 7x redundant parsing — KICAD-23)."""
    project, pcb = Path(project).resolve(), Path(pcb).resolve()
    tree = parse_sexpr(pcb.read_text(encoding="utf-8"), coerce_numbers=True)
    B = bc.Board(pcb, tree=tree)
    rules = bc.Rules(pcb)
    fab = Fab(pcb, tree=tree, board=B)
    say = extras(project, pcb, view)
    thick = child_float(first_child(tree, "general") or [None], "thickness", 1.6)
    copper = {}
    for ly in iter_children(first_child(first_child(tree, "setup") or [None], "stackup") or [None], "layer"):
        if str(child_val(ly, "type", "")) == "copper":
            copper[str(ly[1])] = child_float(ly, "thickness", 0.035)
    stack = [{"name": str(ly[1]), "type": str(child_val(ly, "type", "")), "mm": child_float(ly, "thickness", 0.0), "material": str(child_val(ly, "material", ""))} for ly in iter_children(first_child(first_child(tree, "setup") or [None], "stackup") or [None], "layer") if child_float(ly, "thickness", 0.0)]
    sch_path = pcb.with_suffix(".kicad_sch")
    sch = bc.Schematic(sch_path) if sch_path.is_file() else None

    # Parts (parsed once from shared `tree`)
    fp_pairs = parts3d.footprints(pcb, tree=tree)
    names = [p for _, p in fp_pairs]
    shape = parts3d.shapes(names, board_thick=thick)
    pin_name = {(p["ref"], p["num"]): p for p in (sch.pins if sch else []) if not p["power"]}
    parts: Dict[str, Dict[str, Any]] = {}
    placed_refs: List[Tuple[str, Any, parts3d.Print]] = []
    net_name = {str(n[1]): str(n[2]) for n in iter_children(tree, "net") if len(n) > 2}

    def net_of(q: Any) -> str:
        c = first_child(q, "net")
        return "" if not c or len(c) < 2 else str(c[2]) if len(c) > 2 else net_name.get(str(c[1]), str(c[1]))

    for g, p in fp_pairs:
        words = {str(q[1]).lower(): str(q[2]) for q in [*iter_children(g, "property"), *iter_children(g, "fp_text")] if len(q) > 2}
        ref = words.get("reference", "") or f"?{len(parts)}"
        while ref in parts:
            ref += "'"
        placed_refs.append((ref, g, p))
        x, y, rot, back = _place(g)
        m = matrix(g, thick)
        s = shape[p.shape_key()]
        pins, seen = [], set()
        for q in iter_children(g, "pad"):
            n = str(q[1])
            if n and n not in seen:
                seen.add(n)
                sp = pin_name.get((ref, n)) or {}
                pins.append({"n": n, "name": _pin(sp.get("name"), n), "net": net_of(q).lstrip("/"), "type": sp.get("kind", "")})
        kind = parts3d.kind_of(p.name)
        row: Dict[str, Any] = {
            "ref": ref,
            "value": words.get("value", ""),
            "package": p.name.split(":")[-1],
            "kind": kind,
            "side": "bottom" if back else "top",
            "x": _r(x),
            "y": _r(y),
            "rot": _r(rot, 1),
            "pins": pins,
            "height": s["height"],
            "shape": s["source"],
            "why": s["why"],
            "fp": p.name,
        }
        # Attach canonical connector_family metadata so Board & Wiring modes share one truth (KICAD-04)
        if kind == "connector":
            cf = _catalog.connector_family_for_footprint(p.name, pin_count=len(pins) or None)
            if cf:
                row["connector_family"] = cf
        extra = {k: v for k, v in ((str(q[1]), str(q[2])) for q in iter_children(g, "property") if len(q) > 2) if k not in ("Reference", "Value", "Footprint", "Description", "KiLib_Generator") and not k.startswith("ki_") and v and v != "~" and len(v) < 200}
        if extra:
            row["fields"] = dict(list(extra.items())[:12])
        box = _boxes(s, m)
        if box:
            row["box3"] = box
        c = p.box.get("CrtYd") or p.body
        row["area"] = [_r(v) for a, b in ((c[0], c[1]), (c[2], c[1]), (c[2], c[3]), (c[0], c[3])) for v in (lambda t: (t[0], -t[1]))(move(m, (a, b, 0)))]
        if ref in say["power_w"]:
            row["watts"] = float(say["power_w"][ref])
        plug = parts3d.mating(p)
        if plug and box:
            mine = say["plugs"].get(ref) if isinstance(say["plugs"].get(ref), dict) else {}
            d = turn(m, plug["dir"])
            row["plug"] = {"dir": d, "plug": float(mine.get("plug", plug["plug"])), "wire": float(mine.get("wire", plug["wire"])), "given": bool(mine)}
            row["plug"]["room"] = _room(box, d, row["plug"]["plug"], row["plug"]["wire"], p, m)
        parts[ref] = row

    for ref, p in parts.items():
        if p.get("plug"):
            r = p["plug"]["room"]
            p["plug"]["hits"] = [o for o, q in parts.items() if o != ref and q.get("box3") and all(q["box3"][i] < r[i + 3] - 0.05 and q["box3"][i + 3] > r[i] + 0.05 for i in range(3))]
            e = B.outline.bounds
            d = p["plug"]["dir"]
            out_edge = {(1, 0): r[3] - e[2], (-1, 0): e[0] - r[0], (0, 1): r[4] + e[1], (0, -1): -e[3] - r[1]}.get((round(d[0]), round(d[1])))
            p["plug"]["past_edge"] = _r(max(out_edge, 0), 1) if out_edge is not None else None
        if p.get("watts") or p["kind"] == "ic":
            h = heatsink(ref, parts)
            if h:
                p["sink"] = h
                if p.get("watts") and say["air_c"] is not None and say["limit_c"] is not None and p["watts"] > 0:
                    h["need"] = _r((float(say["limit_c"]) - float(say["air_c"])) / p["watts"], 1)

    # Nets (with configured thermal rise budget & IPC-2152 estimate — KICAD-25)
    has_plane = any(it.type == "Zone" for it in B.items)
    temp_rise = (
        max(5.0, float(say["limit_c"]) - float(say["air_c"]))
        if (say["air_c"] is not None and say["limit_c"] is not None and float(say["limit_c"]) > float(say["air_c"]))
        else 10.0
    )
    nets: Dict[str, Dict[str, Any]] = {}

    def of(n: str) -> Dict[str, Any]:
        n = n.lstrip("/")
        return nets.setdefault(n, {"name": n, "pads": [], "length": 0.0, "vias": 0, "zones": [], "layers": set(), "thin": None})

    for ref, p in parts.items():
        for q in p["pins"]:
            if q["net"]:
                of(q["net"])["pads"].append(f"{ref}.{q['n']}")
    outer = {B.layers[0], B.layers[-1]}
    draw: Dict[str, Dict[str, Any]] = {ly: {"tracks": [], "pads": [], "zones": []} for ly in B.layers}
    for ly in B.layers:
        L = fab.layers[ly]
        for pts, w, fn, n in L.lines:
            nm = n.lstrip("/")
            draw[ly]["tracks"].append([nm, _r(w), *[_r(v) for q in pts for v in q]])
            if n:
                e = of(n)
                e["length"] += sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
                e["layers"].add(ly)
                cu_t = copper.get(ly, 0.035)
                a_2152 = carries_ipc2152(w, cu_t, ly not in outer, rise=temp_rise, has_plane=has_plane, board_thick_mm=thick)
                if e["thin"] is None or a_2152 < e["thin"]["amps"]:
                    e["thin"] = {"mm": _r(w), "layer": ly, "amps": _r(a_2152, 1), "rise_c": _r(temp_rise, 1), "at": [_r(v) for v in pts[0]]}
        for s, at, fn, n, pin in L.flashes:
            if fn == "ViaPad":
                continue
            from shapely import affinity

            draw[ly]["pads"].append([n.lstrip("/"), pin.replace(",", "."), _r(at[0]), _r(at[1]), _rings(affinity.translate(s, *at), 0.004)])
            if n and fn.startswith("SMD"):
                of(n)["layers"].add(ly)
    for it in B.items:
        if it.type in ("Zone", "Graphic"):
            for ly, s in it.shapes.items():
                draw[ly]["zones"].append([it.net.lstrip("/"), _rings(s)])
                if it.net:
                    e = of(it.net)
                    e["layers"].add(ly)
                    if ly not in e["zones"]:
                        e["zones"].append(ly)
    vias = []
    for v in iter_children(tree, "via"):
        n = net_of(v).lstrip("/")
        x, y = bc._pt(v, "at")
        vias.append([n, _r(x), _r(y), child_float(v, "size"), child_float(v, "drill")])
        if n:
            of(n)["vias"] += 1
    for n, e in nets.items():
        e["length"] = _r(e["length"], 1)
        e["layers"] = [ly for ly in B.layers if ly in e["layers"]] or ([B.layers[0], B.layers[-1]] if e["pads"] else [])
        full = n if rules.net_classes(n) else "/" + n
        kl = [k for k in rules.net_classes(full) if k != "Default"]
        e["class"] = kl[0] if kl else "Default"
        for k, src in (("volts", say["volts"]), ("amps", say["amps"])):
            if n in src and isinstance(src[n], (int, float)):
                e[k] = src[n]
        pins = [pin_name.get(tuple(a.rsplit(".", 1))) for a in e["pads"]]
        e["power"] = any(q and str(q["kind"]).startswith("power") for q in pins) or bool(re.match(r"[+-]?\d*V|GND|VCC|VDD|VBUS|VSS", n)) or n.startswith("+")

    side = {}
    for f in "FB":
        words = []
        for w in ("SilkS", "Mask", "Paste"):
            words.append(_rings(fab.shape(f"{f}.{w}").intersection(B.outline.buffer(5)), 0.02))
        side[f] = {"silk": words[0], "mask": words[1], "paste": words[2]}
    holes = [[_r(d), *map(_r, (a[0], a[1], b[0], b[1])), int(pl)] for d, a, b, pl, _ in fab.drills]

    # Reuse already-parsed Board, Rules, and Schematic (ZERO duplicate parsing — KICAD-23)
    rep = bc.check_board(pcb, sch_path if sch else None, board=B, rules=rules, schematic_obj=sch)
    poke_yoke = bc.check_connector_poke_yoke(B)
    all_v = [*rep["violations"], *rep["unconnected_items"], *rep["schematic_parity"], *poke_yoke]
    issues = [
        {
            "text": v["description"],
            "type": v["type"],
            "bad": v["severity"] == "error",
            "items": [i["description"] for i in v["items"]],
            "at": [_r(v["items"][0]["pos"]["x"]), _r(v["items"][0]["pos"]["y"])] if v["items"] and v["items"][0].get("pos") else None,
        }
        for v in all_v
        if not v.get("excluded")
    ]
    b = B.outline.bounds
    tall = {s: max((p["height"] for p in parts.values() if p["side"] == s), default=0.0) for s in ("top", "bottom")}
    under = max((-(thick + 1.2) for p in names if any(q["kind"] == "thru_hole" for q in p.pads)), default=0.0)
    out = {
        "name": pcb.stem,
        "size": [_r(b[2] - b[0], 2), _r(b[3] - b[1], 2)],
        "box": [_r(v) for v in b],
        "thick": _r(thick, 2),
        "mask_color": fab.mask_color,
        "layers": B.layers,
        "copper": {k: _r(v, 4) for k, v in copper.items()},
        "stack": stack,
        "outline": _rings(B.outline, 0.005),
        "parts": list(parts.values()),
        "nets": sorted(nets.values(), key=lambda n: (not n["power"], n["name"])),
        "draw": draw,
        "vias": vias,
        "holes": holes,
        "side": side,
        "issues": issues,
        "tall": tall,
        "tails": _r(under, 2),
        "air_c": say["air_c"],
        "limit_c": say["limit_c"],
        "schematic": schematic(sch_path, schematic_obj=sch) if sch else None,
        "file": pcb.relative_to(project).as_posix() if project in pcb.parents else pcb.name,
    }
    out["connector_ports"] = export_connector_ports(out)
    out["models_wanted"] = len(parts3d.wanted(names))
    out["heat"] = heat(pcb, say)
    for ref, t in ((out["heat"] or {}).get("parts") or {}).items():
        if ref in parts:
            parts[ref]["temp"] = t
    out["scene"] = scene(pcb, out, shape, B.outline, holes, thick, fab=fab, placed_refs=placed_refs)
    return out


def _room(b: Sequence[float], d: Sequence[float], plug: float, wire: float, p: Any, m: Any) -> List[float]:
    r = list(b)
    k = max(range(3), key=lambda i: abs(d[i]))
    if d[k] > 0:
        r[k], r[k + 3] = b[k + 3], b[k + 3] + plug + wire
    else:
        r[k], r[k + 3] = b[k] - plug - wire, b[k]
    if k != 2:
        if m[2][2] > 0:
            r[2] = max(r[2], 0.0)
        else:
            r[5] = min(r[5], m[2][3])
    return [_r(v) for v in r]


def heat(pcb: Path, say: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Board temperatures from Veriment's heat solver, when the project says what gets warm."""
    if not say["power_w"] or say["air_c"] is None:
        return None
    try:
        import numpy as np

        from solvers.pcb_extractor import extract_pcb_geometry
        from solvers.pcb_physics import solve_coupled_electro_thermal

        geom = extract_pcb_geometry(pcb)
        _, th = solve_coupled_electro_thermal(geom, say["rails"], component_power_w={k: float(v) for k, v in say["power_w"].items()}, t_amb_c=float(say["air_c"]), h_conv_top_w_m2k=say["top"], h_conv_bot_w_m2k=say["bottom"])
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}
    maps = th.t_maps_by_layer or {}
    first, last = (maps.get("F.Cu", th.t_map_c), maps.get("B.Cu", th.t_map_c))
    xs, ys = np.asarray(th.xs, float), np.asarray(th.ys, float)

    def near(x: float, y: float, t: Any) -> Optional[float]:
        i, j = int(np.argmin(abs(ys - y))), int(np.argmin(abs(xs - x)))
        w = t[max(i - 2, 0):i + 3, max(j - 2, 0):j + 3]
        return None if np.all(np.isnan(w)) else _r(float(np.nanmax(w)), 1)

    parts = {}
    for f in geom.footprints.values() if isinstance(geom.footprints, dict) else geom.footprints:
        t = near(f.x, f.y, last if str(getattr(f, "layer", "F.Cu")).startswith("B") else first)
        if t is not None:
            parts[f.ref] = t
    pack = lambda t: base64.b64encode(np.nan_to_num(t, nan=0.0).astype("<f4").tobytes()).decode()  # noqa: E731
    return {"max": _r(th.t_max_c, 1), "mean": _r(th.t_mean_c, 1), "air": _r(th.t_amb_c, 1), "watts": _r(th.total_power_w, 2), "at": [_r(v, 1) for v in th.t_hotspot_xy], "grid": [len(xs), len(ys)], "x": [_r(xs[0]), _r(xs[-1])], "y": [_r(ys[0]), _r(ys[-1])], "top": pack(first), "bottom": pack(last), "parts": parts}


# --- 3D -----------------------------------------------------------------------------------------


def _b64(raw: bytes) -> str:
    return base64.b64encode(gzip.compress(raw, 6, mtime=0)).decode()


def _quantize_palette(palette: Sequence[Sequence[float]], tone: Sequence[int], max_colors: int = 255) -> Tuple[List[List[float]], List[int]]:
    """Quantize/cap STEP color palettes to `<= 255` entries so `bytes(tone)` never raises ValueError (KICAD-24)."""
    if len(palette) <= max_colors:
        return [list(c) for c in palette], list(tone)
    # First pass: merge colors quantized to 2 decimals (~6-bit per channel)
    new_pal: List[List[float]] = []
    remap: Dict[int, int] = {}
    bucket: Dict[Tuple[int, int, int], int] = {}
    for idx, c in enumerate(palette):
        key = (int(round(c[0] * 31)), int(round(c[1] * 31)), int(round(c[2] * 31)))
        if key in bucket:
            remap[idx] = bucket[key]
        elif len(new_pal) < max_colors:
            nid = len(new_pal)
            bucket[key] = nid
            new_pal.append([round(float(c[0]), 3), round(float(c[1]), 3), round(float(c[2]), 3)])
            remap[idx] = nid
        else:
            # Map overflow color to nearest existing palette entry in RGB Euclidean space
            best_j = min(
                range(len(new_pal)),
                key=lambda j: (new_pal[j][0] - c[0]) ** 2 + (new_pal[j][1] - c[1]) ** 2 + (new_pal[j][2] - c[2]) ** 2,
            )
            remap[idx] = best_j
    return new_pal, [remap.get(int(t), 0) for t in tone]


def _earclip_ring(ring: Sequence[Tuple[float, float]]) -> List[int]:
    """Pure-Python ear-clipping triangulator for a simple 2D polygon ring (fallback when mapbox_earcut is absent)."""
    pts = list(ring)
    n = len(pts)
    if n < 3:
        return []
    # Ensure CCW winding
    area2 = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
    idxs = list(range(n)) if area2 >= 0 else list(reversed(range(n)))
    tris: List[int] = []

    def _cross(a: Tuple[float, float], b: Tuple[float, float], c: Tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def _in_tri(p: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float], c: Tuple[float, float]) -> bool:
        return _cross(a, b, p) >= -1e-12 and _cross(b, c, p) >= -1e-12 and _cross(c, a, p) >= -1e-12

    guard = len(idxs) * len(idxs) + 16
    while len(idxs) > 3 and guard > 0:
        guard -= 1
        clipped = False
        m = len(idxs)
        for k in range(m):
            i0, i1, i2 = idxs[(k - 1) % m], idxs[k], idxs[(k + 1) % m]
            a, b, c = pts[i0], pts[i1], pts[i2]
            if _cross(a, b, c) <= 1e-12:
                continue
            if any(
                j not in (i0, i1, i2) and _in_tri(pts[j], a, b, c)
                for j in idxs
            ):
                continue
            tris.extend((i0, i1, i2))
            del idxs[k]
            clipped = True
            break
        if not clipped:
            # Degenerate/collinear vertex fallback: drop most collinear corner
            best_k = min(
                range(len(idxs)),
                key=lambda k: abs(_cross(pts[idxs[(k - 1) % len(idxs)]], pts[idxs[k]], pts[idxs[(k + 1) % len(idxs)]])),
            )
            i0, i1, i2 = idxs[(best_k - 1) % len(idxs)], idxs[best_k], idxs[(best_k + 1) % len(idxs)]
            if abs(_cross(pts[i0], pts[i1], pts[i2])) > 1e-12:
                tris.extend((i0, i1, i2))
            del idxs[best_k]
    if len(idxs) == 3:
        tris.extend(idxs)
    return tris


def triangles(g: Any) -> Tuple[List[Tuple[float, float]], List[int]]:
    """A flat shape as triangles (uses mapbox_earcut if installed, else Shapely / pure-Python earclip)."""
    from cad_adapters.kicad.board_writer import _polys, one_ring

    try:
        import mapbox_earcut as ec
        import numpy as np
    except ImportError:
        ec = None  # type: ignore[assignment]
        np = None  # type: ignore[assignment]

    pos: List[Tuple[float, float]] = []
    tri: List[int] = []
    if ec is not None:
        for p in _polys(g):
            rings = [list(r.coords)[:-1] for r in (p.exterior, *p.interiors)]
            flat = [q[:2] for r in rings for q in r]
            ends, n = [], 0
            for r in rings:
                n += len(r)
                ends.append(n)
            t = ec.triangulate_float64(np.asarray(flat, float), np.asarray(ends, np.uint32))
            tri += [int(i) + len(pos) for i in t]
            pos += [(float(a), float(b)) for a, b in flat]
        return pos, tri

    try:
        from shapely import constrained_delaunay_triangles as _cdt
    except ImportError:
        _cdt = None

    for p in _polys(g):
        if _cdt is not None:
            try:
                coll = _cdt(p)
                vmap: Dict[Tuple[float, float], int] = {}
                for tp in getattr(coll, "geoms", ()):
                    coords = list(tp.exterior.coords)[:-1]
                    if len(coords) != 3:
                        continue
                    t_idx = []
                    for cx, cy in coords:
                        key = (round(float(cx), 6), round(float(cy), 6))
                        idx = vmap.get(key)
                        if idx is None:
                            idx = len(pos)
                            vmap[key] = idx
                            pos.append((float(cx), float(cy)))
                        t_idx.append(idx)
                    tri.extend(t_idx)
                continue
            except Exception:
                pass
        ring = one_ring(p)
        t = _earclip_ring(ring)
        base = len(pos)
        pos.extend((float(a), float(b)) for a, b in ring)
        tri.extend(i + base for i in t)
    return pos, tri


def _body(name: str, pos: Sequence[float], tri: Sequence[int], color: Sequence[float], **kw: Any) -> Dict[str, Any]:
    return {"name": name, "color_rgb": [round(c, 3) for c in color], "positions_gz_b64": _b64(struct.pack(f"<{len(pos)}f", *pos)), "indices_gz_b64": _b64(struct.pack(f"<{len(tri)}I", *tri)), **kw}


def scene(
    pcb: Path,
    d: Mapping[str, Any],
    shape: Mapping[str, Dict[str, Any]],
    outline: Any,
    holes: Sequence[Sequence[float]],
    thick: float,
    *,
    fab: Optional[Fab] = None,
    placed_refs: Optional[Sequence[Tuple[str, Any, parts3d.Print]]] = None,
) -> Dict[str, Any]:
    """The board and its parts for the 3D viewer. Each shape is sent once and placed by a matrix."""
    from shapely.geometry import LineString
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union
    from cad_adapters.kicad.board_writer import _polys

    big = [LineString([(h[1], h[2]), (h[3] + 1e-6, h[4])]).buffer(h[0] / 2, 8) for h in holes if h[0] >= 0.6]
    cut = unary_union(big) if big else None
    face = (outline.difference(cut) if cut is not None else outline).simplify(0.01)
    pos: List[float] = []
    tri: List[int] = []
    flat, t = triangles(face)
    n = len(flat)
    pos += [v for x, y in flat for v in (x, -y, 0.0)] + [v for x, y in flat for v in (x, -y, -thick)]
    for i in range(0, len(t), 3):
        a, b, c = t[i:i + 3]
        up = (flat[b][0] - flat[a][0]) * -(flat[c][1] - flat[a][1]) + (flat[b][1] - flat[a][1]) * (flat[c][0] - flat[a][0]) > 0
        tri += [a, b, c] if up else [a, c, b]
        tri += [n + a, n + c, n + b] if up else [n + a, n + b, n + c]

    for p in (orient(q, 1.0) for q in _polys(face)):
        for r in (p.exterior, *p.interiors):
            q = list(r.coords)
            for (x0, y0), (x1, y1) in zip([z[:2] for z in q], [z[:2] for z in q[1:]]):
                k = len(pos) // 3
                pos += [x0, -y0, 0.0, x1, -y1, 0.0, x1, -y1, -thick, x0, -y0, -thick]
                tri += [k, k + 1, k + 2, k, k + 2, k + 3]

    fab = fab if fab is not None else Fab(pcb)
    board_rgb, cu_rgb, _, _ = solder_mask_palette(d.get("mask_color") or fab.mask_color)
    bodies = [_body("Board", pos, tri, board_rgb, edge_angle_deg=60)]

    for f, ly, z in (("F", d["layers"][0], 1), ("B", d["layers"][-1], -1)):
        at = (lambda e: e if z > 0 else -thick - e)  # noqa: B023
        cu, mask = fab.shape(ly).intersection(face), fab.shape(f"{f}.Mask")
        for name, g, e, c in (("Tracks", cu.difference(mask), 0.012, cu_rgb), ("Pads", cu.intersection(mask), 0.03, (0.85, 0.71, 0.38)), ("Print", fab.shape(f"{f}.SilkS").difference(mask).intersection(face), 0.02, (0.94, 0.94, 0.91))):
            fl, t = triangles(g.simplify(0.015))
            if t:
                bodies.append(_body(f"{name} {'top' if z > 0 else 'bottom'}", [v for x, y in fl for v in (x, -y, at(e))], t, c, show_edges=False, flat=True))

    protos, use = {}, []
    if placed_refs is None:
        placed_refs = []
        seen_r: set[str] = set()
        for g, p in parts3d.footprints(pcb):
            words = {str(q[1]).lower(): str(q[2]) for q in [*iter_children(g, "property"), *iter_children(g, "fp_text")] if len(q) > 2}
            ref = words.get("reference", "") or f"?{len(placed_refs)}"
            while ref in seen_r:
                ref += "'"
            seen_r.add(ref)
            placed_refs.append((ref, g, p))

    # Match 3D instances by exact placement reference (never clobber parts at same XY — KICAD-24)
    for ref, g, p in placed_refs:
        skey = p.shape_key()
        s = shape.get(skey) or shape.get(p.name)
        if not s or not s.get("tri"):
            continue
        if skey not in protos:
            pal_q, tone_q = _quantize_palette(s["palette"], s["tone"], max_colors=255)
            protos[skey] = {
                "id": f"p{len(protos)}",
                "pos": _b64(struct.pack(f"<{len(s['pos'])}f", *s["pos"])),
                "tri": _b64(struct.pack(f"<{len(s['tri'])}I", *s["tri"])),
                "tone": _b64(bytes(tone_q)),
                "palette": pal_q,
            }
        use.append([ref, protos[skey]["id"], [round(v, 5) for r in matrix(g, thick) for v in r]])
    return {"bodies": bodies, "shapes": {q["id"]: q for q in protos.values()}, "parts": use}


# --- Kept until something changes ---------------------------------------------------------------


def find(project: Path, view: Mapping[str, Any]) -> Path:
    root = Path(project).resolve()
    p = (root / str(view.get("board") or "")).resolve()
    if root not in p.parents or p.suffix != ".kicad_pcb":
        raise ValueError("This view needs `board:`, a .kicad_pcb file inside the project")
    if not p.is_file():
        raise FileNotFoundError(f"{view.get('board')} isn't there")
    return p


def _collect_schematic_sheets(root_sch: Path, seen: Optional[set[Path]] = None, depth: int = 0) -> List[Path]:
    """Walk root + hierarchical sub-sheets recursively so sub-sheet edits invalidate cache (KICAD-24)."""
    if seen is None:
        seen = set()
    p = root_sch.resolve()
    if not p.is_file() or p in seen or depth > 12:
        return []
    seen.add(p)
    out = [p]
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'\(property\s+"Sheet\s*file"\s+"([^"]+)"', text, re.I):
            sub = (p.parent / m.group(1)).resolve()
            out.extend(_collect_schematic_sheets(sub, seen, depth + 1))
    except OSError:
        pass
    return out


def stamp(project: Path, view: Mapping[str, Any]) -> str:
    pcb = find(project, view)
    h = hashlib.sha256(json.dumps([VERSION, parts3d.VERSION, {k: view.get(k) for k in ("power_w", "volts", "amps", "air_c", "limit_c", "plugs")}], sort_keys=True, default=str).encode())
    for f in (*(pcb.with_suffix(e) for e in (".kicad_pcb", ".kicad_pro", ".kicad_dru")), Path(project) / "system.yaml"):
        h.update(f.read_bytes() if f.is_file() else b"-")
    # Include root schematic + all hierarchical sub-sheets (KICAD-24)
    sch_files = _collect_schematic_sheets(pcb.with_suffix(".kicad_sch"))
    if sch_files:
        for sf in sorted(sch_files):
            h.update(sf.name.encode("utf-8"))
            h.update(sf.read_bytes())
    else:
        h.update(b"-")
    models = parts3d.lib.home() / "3dmodels"
    h.update(str(sorted(str(q.relative_to(models)) for q in models.rglob("*.step"))).encode() if models.is_dir() else b"-")
    return h.hexdigest()[:20]


def load(project: Path, view: Mapping[str, Any], step_url: str = "") -> bytes:
    keep = parts3d.home() / "boards"
    f = keep / f"{stamp(project, view)}.json"
    if not f.is_file():
        _keep(f, json.dumps(build(project, find(project, view), view), separators=(",", ":")).encode())
    raw = f.read_bytes()
    return raw[:-1] + f',"step_url":{json.dumps(step_url)}}}'.encode() if step_url else raw


def ready(project: Path, view: Mapping[str, Any]) -> bool:
    return (parts3d.home() / "boards" / f"{stamp(project, view)}.json").is_file()


def step_file(project: Path, view: Mapping[str, Any]) -> Path:
    from cad_adapters.kicad import board_step

    f = parts3d.home() / "boards" / f"{stamp(project, view)}.step"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.stem + ".part")
        board_step.write(find(project, view), tmp)
        tmp.replace(f)
    return f


def _keep(f: Path, raw: bytes, most: int = 40) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    for q in sorted((q for q in f.parent.iterdir() if q.suffix in (".json", ".step")), key=lambda q: q.stat().st_mtime)[:-most]:
        q.unlink(missing_ok=True)
    tmp = f.with_name(f.name + ".part")
    tmp.write_bytes(raw)
    tmp.replace(f)
