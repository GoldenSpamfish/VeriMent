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
from cad_adapters.kicad.fab import Fab, _fast_union, load_fab
from cad_adapters.kicad.schematic import sym_pin_world
from cad_adapters.kicad.sexpr import Sym, child_float, child_val, first_child, iter_children, parse_sexpr, parse_sexpr_file, tag_name
from cad_adapters.kicad.stackup import solder_mask_palette

VERSION = 5
_IPC2152_COEFFS: Optional[Tuple[float, float, float, float, float]] = None


def _r(v: float, n: int = 3) -> float:
    return round(float(v), n) + 0.0


def _pin(name: Optional[str], num: str) -> str:
    """A pin's name as people read it: `~{CS}` gets its bar, and names that only repeat the number are left out."""
    if not name or name == "~" or name == num or re.fullmatch(rf"Pin_{re.escape(num)}", name):
        return ""
    return re.sub(r"~\{([^}]*)\}", lambda m: "".join(c + "\u0305" for c in m[1]), name)


def _rings(g: Any, tol: float = 0.01) -> List[List[float]]:
    """Outlines and holes as flat lists of numbers."""
    import numpy as np
    import shapely
    from cad_adapters.kicad.board_writer import _polys

    if g is None or g.is_empty:
        return []
    out: List[List[float]] = []
    for p in _polys(g.simplify(tol, preserve_topology=False) if tol else g):
        for r in (p.exterior, *p.interiors):
            arr = shapely.get_coordinates(r)[:-1]
            if len(arr):
                rounded = np.round(arr, 3) + 0.0
                out.append(rounded.ravel().tolist())
    return out


def extras(project: Path, pcb: Path, view: Mapping[str, Any]) -> Dict[str, Any]:
    """What the project says about this board outside the KiCad files."""
    out: Dict[str, Any] = {"power_w": {}, "volts": {}, "amps": {}, "plugs": {}, "air_c": None, "limit_c": None, "top": 12.0, "bottom": 10.0, "rails": []}
    sys_path = Path(project) / "system.yaml"
    if sys_path.is_file():
        try:
            from env_core.fast_yaml import load_yaml_file

            sys_yaml = load_yaml_file(sys_path, copy_result=False) or {}
            boards = ((sys_yaml.get("electronics") or {}).get("boards")) or []
        except Exception:  # noqa: BLE001
            boards = []
    else:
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


def _get_ipc2152_coeffs() -> Tuple[float, float, float, float, float]:
    global _IPC2152_COEFFS
    if _IPC2152_COEFFS is None:
        try:
            std_path = Path(__file__).resolve().parents[2] / "library" / "pcb" / "pcb_standards.yaml"
            if std_path.is_file():
                txt = std_path.read_text(encoding="utf-8")
                keys = (
                    "k_external_no_plane",
                    "b_temp_exp",
                    "c_area_exp",
                    "internal_multiplier_no_plane",
                    "plane_proximity_multiplier",
                )
                vals = []
                for k in keys:
                    m = re.search(rf"^\s*{k}\s*:\s*([0-9.eE+-]+)", txt, re.M)
                    if m:
                        vals.append(float(m.group(1)))
                if len(vals) == 5:
                    _IPC2152_COEFFS = (vals[0], vals[1], vals[2], vals[3], vals[4])
                    return _IPC2152_COEFFS
        except Exception:
            pass
        try:
            from env_core.electronics_lib import _ipc2152_params

            _, k, b, c, int_mult, plane_mult, _ = _ipc2152_params()
            _IPC2152_COEFFS = (float(k), float(b), float(c), float(int_mult), float(plane_mult))
        except Exception:
            _IPC2152_COEFFS = (0.0647, 0.4281, 0.6732, 0.80, 1.38)
    return _IPC2152_COEFFS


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
    k, b, c, int_mult, plane_mult = _get_ipc2152_coeffs()
    # Canonical IPC-2152 universal curve is already the no-plane baseline (1.6 mm FR-4, still air)
    inner_mod = int_mult if inner else 1.0
    plane_mod = plane_mult if has_plane else 1.0
    thick_mod = min(1.25, max(0.80, (board_thick_mm / 1.6) ** 0.18))
    return float(k * inner_mod * plane_mod * thick_mod * (dt ** b) * (area_mil2 ** c))


# --- Schematic ----------------------------------------------------------------------------------


def schematic(path: Path, *, schematic_obj: Optional[bc.Schematic] = None) -> Dict[str, Any]:
    """The drawing as simple strokes and words, each tagged with its part or net."""
    s = schematic_obj if schematic_obj is not None else bc.load_schematic(path)
    net_at = {k: n for n, ps in s.nets.items() for k in {s._find(p["key"]) for p in ps}}
    sheets: List[Dict[str, Any]] = []
    sym_cls = Sym
    list_cls = list

    def sheet(file: Path, where: str, title: str, depth: int) -> None:
        tree = parse_sexpr_file(file, coerce_numbers=True)
        name = lambda p: net_at.get(s._find((where, round(p[0], 2), round(p[1], 2))), "").lstrip("/")  # noqa: E731
        L: List[Any] = []
        libs: Dict[str, List[Any]] = {}
        sym_nodes: List[List[Any]] = []
        sheet_nodes: List[List[Any]] = []
        page = "A4"
        tb_title = ""

        # Single pass over tree[1:]
        for ch in tree[1:]:
            if type(ch) is list_cls and ch:
                h = ch[0]
                ct = h.name if type(h) is sym_cls else str(h)
                if ct == "wire":
                    pts = bc._pts(ch)
                    a, b = pts[0], pts[-1]
                    L.append(["w", name(a), _r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])])
                elif ct == "bus":
                    pts = bc._pts(ch)
                    a, b = pts[0], pts[-1]
                    L.append(["b", "", _r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])])
                elif ct == "junction":
                    jp = bc._pt(ch, "at")
                    L.append(["j", name(jp), _r(jp[0]), _r(jp[1])])
                elif ct == "no_connect":
                    np_pt = bc._pt(ch, "at")
                    L.append(["x", "", _r(np_pt[0]), _r(np_pt[1])])
                elif ct in ("label", "global_label", "hierarchical_label"):
                    k = "l" if ct == "label" else "g" if ct == "global_label" else "h"
                    a = first_child(ch, "at")
                    p = (float(a[1]), float(a[2]))
                    L.append([k, name(p), _r(p[0]), _r(p[1]), float(a[3]) if len(a) > 3 else 0, str(ch[1]), str(child_val(ch, "shape", "")), _size(ch)])
                elif ct == "text":
                    a = first_child(ch, "at")
                    L.append(["t", "", _r(a[1]), _r(a[2]), float(a[3]) if len(a) > 3 else 0, str(ch[1]), "l", _size(ch)])
                elif ct == "lib_symbols":
                    for q in ch[1:]:
                        if type(q) is list_cls and len(q) > 1:
                            libs[str(q[1])] = q
                elif ct == "symbol":
                    sym_nodes.append(ch)
                elif ct == "sheet":
                    sheet_nodes.append(ch)
                elif ct == "paper" and len(ch) > 1:
                    page = bc._val_str(ch[1])
                elif ct == "title_block":
                    tb_title = str(child_val(ch, "title", ""))

        units_cache: Dict[str, List[Tuple[int, int, Any]]] = {}

        def units(lib: str, seen: Tuple[str, ...] = ()) -> List[Tuple[int, int, Any]]:
            if not seen:
                hit = units_cache.get(lib)
                if hit is not None:
                    return hit
            q = libs.get(lib)
            if q is None or lib in seen:
                return []
            up = child_val(q, "extends", None)
            rows = list(units(str(up), (*seen, lib))) if up else []
            for u in iter_children(q, "symbol"):
                m = re.search(r"_(\d+)_(\d+)$", str(u[1]))
                if m:
                    rows.append((int(m[1]), int(m[2]), u))
            if not seen:
                units_cache[lib] = rows
            return rows

        refs = {(round(p["at"][0], 2), round(p["at"][1], 2)): p["ref"] for p in s.pins if p["key"][0] == where}
        for sy in sym_nodes:
            lib_name = ""
            lib_id = ""
            x, y, rot = 0.0, 0.0, 0.0
            mir = ""
            unit, style = 1, 1
            props: Dict[str, List[Any]] = {}
            for ch in sy[1:]:
                if type(ch) is list_cls and ch:
                    h = ch[0]
                    ct = h.name if type(h) is sym_cls else str(h)
                    if ct == "property" and len(ch) > 1:
                        props[str(ch[1])] = ch
                    elif ct == "at":
                        x, y = float(ch[1]), float(ch[2])
                        rot = float(ch[3]) if len(ch) > 3 else 0.0
                    elif ct == "lib_name" and len(ch) > 1:
                        lib_name = bc._val_str(ch[1])
                    elif ct == "lib_id" and len(ch) > 1:
                        lib_id = bc._val_str(ch[1])
                    elif ct == "mirror" and len(ch) > 1:
                        mir = bc._val_str(ch[1])
                    elif ct == "unit" and len(ch) > 1:
                        unit = int(bc._val_float(ch[1], 1.0))
                    elif ct == "convert" and len(ch) > 1:
                        style = int(bc._val_float(ch[1], 1.0) or 1)
            lib = lib_name or lib_id
            raw = libs.get(lib)
            power = raw is not None and first_child(raw, "power") is not None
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
                    fill = {"background": 1, "outline": 2, "color": 1}.get(str(child_val(first_child(g, "fill") or [None], "type", "")), 0) if type(g) is list_cls else 0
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
                        if _hides(g, "hide") or any(str(z) == "hide" for z in g[1:] if type(z) is not list_cls):
                            continue
                        dx, dy = math.cos(math.radians(pr)), math.sin(math.radians(pr))
                        foot, inn, mid = put(px + n * dx, py + n * dy), put(px + (n + off) * dx, py + (n + off) * dy), put(px + n * dx / 2, py + n * dy / 2)
                        num, nm = str((first_child(g, "number") or [0, ""])[1]), str((first_child(g, "name") or [0, ""])[1])
                        mine.append(["n", name(tip), *tip, *foot, "" if hide_n or power else num, "" if hide_m or power else _pin(nm, num), *inn, *mid])
            words = []
            for k in ("Reference", "Value"):
                q = props.get(k)
                if q is None:
                    continue
                q_eff = first_child(q, "effects")
                if _hides(q, "hide") or (q_eff is not None and (_hides(q_eff, "hide") or any(str(z) == "hide" for z in q_eff[1:] if type(z) is not list_cls))):
                    continue
                qa = first_child(q, "at")
                js = [str(z) for z in (first_child(q_eff, "justify") or [None])[1:]] if q_eff is not None else []
                words.append([k[0], _r(qa[1]), _r(qa[2]), (float(qa[3]) + rot) % 180 if len(qa) > 3 else 0, str(q[2]), "l" if "left" in js else "r" if "right" in js else "c", _size(q)])
            if power:
                pin = next((m for m in mine if m[0] == "n"), None)
                L.append(["P", pin[1] if pin else str(props["Value"][2]).lstrip("/"), mine, words[-1:] if words else []])
            else:
                real = next((refs[(m[2], m[3])] for m in mine if m[0] == "n" and (m[2], m[3]) in refs and refs[(m[2], m[3])].rstrip("0123456789") == ref.rstrip("0123456789")), ref) if depth else ref
                L.append(["S", real, mine, words])
        sheets.append({"title": title or tb_title or file.stem.replace("_", " "), "items": L, "paper": page})
        if depth < 6:
            for sh in sheet_nodes:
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
    fab = load_fab(pcb)
    B = fab.board
    tree = B.tree
    rules = bc.load_rules(pcb)
    say = extras(project, pcb, view)
    thick = fab.thick_mm
    copper: Dict[str, float] = {}
    stack: List[Dict[str, Any]] = []
    net_name: Dict[str, str] = {}
    via_nodes: List[List[Any]] = []
    sym_cls = Sym
    list_cls = list
    for ch in tree[1:]:
        if type(ch) is list_cls and ch:
            h = ch[0]
            ct = h.name if type(h) is sym_cls else str(h)
            if ct == "net" and len(ch) > 2:
                net_name[str(ch[1])] = str(ch[2])
            elif ct == "via":
                via_nodes.append(ch)
            elif ct == "setup":
                st_node = first_child(ch, "stackup")
                if st_node is not None:
                    for ly in iter_children(st_node, "layer"):
                        ly_type = str(child_val(ly, "type", ""))
                        ly_t = child_float(ly, "thickness", 0.0)
                        if ly_type == "copper":
                            copper[str(ly[1])] = ly_t or 0.035
                        if ly_t:
                            stack.append({"name": str(ly[1]), "type": ly_type, "mm": ly_t, "material": str(child_val(ly, "material", ""))})
    sch_path = pcb.with_suffix(".kicad_sch")
    sch = bc.load_schematic(sch_path) if sch_path.is_file() else None

    # Parts (parsed once from shared `tree`)
    fp_pairs = parts3d.footprints(pcb, tree=tree)
    names = [p for _, p in fp_pairs]
    shape = parts3d.shapes(names, board_thick=thick)
    pin_name = {(p["ref"], p["num"]): p for p in (sch.pins if sch else []) if not p["power"]}
    parts: Dict[str, Dict[str, Any]] = {}
    placed_refs: List[Tuple[str, Any, parts3d.Print]] = []

    def net_from_node(c: Optional[List[Any]]) -> str:
        return "" if not c or len(c) < 2 else str(c[2]) if len(c) > 2 else net_name.get(str(c[1]), str(c[1]))

    def net_of(q: Any) -> str:
        return net_from_node(first_child(q, "net"))

    for g, p in fp_pairs:
        words: Dict[str, str] = {}
        fp_texts: List[Tuple[str, str]] = []
        extra: Dict[str, str] = {}
        pad_nodes: List[List[Any]] = []
        x, y, rot = 0.0, 0.0, 0.0
        back = False
        for q in g[1:]:
            if type(q) is list_cls and q:
                h = q[0]
                qt = h.name if type(h) is sym_cls else str(h)
                if qt == "pad":
                    pad_nodes.append(q)
                elif qt == "property" and len(q) > 2:
                    k_orig = str(q[1])
                    v_str = str(q[2])
                    words[k_orig.lower()] = v_str
                    if k_orig not in ("Reference", "Value", "Footprint", "Description", "KiLib_Generator") and not k_orig.startswith("ki_") and v_str and v_str != "~" and len(v_str) < 200:
                        extra[k_orig] = v_str
                elif qt == "fp_text" and len(q) > 2:
                    fp_texts.append((str(q[1]).lower(), str(q[2])))
                elif qt == "at":
                    x, y = float(q[1]), float(q[2])
                    rot = float(q[3]) if len(q) > 3 else 0.0
                elif qt == "layer" and len(q) > 1:
                    back = bc._val_str(q[1]) == "B.Cu"
        for k, v in fp_texts:
            words[k] = v
        ref = words.get("reference", "") or f"?{len(parts)}"
        while ref in parts:
            ref += "'"
        placed_refs.append((ref, g, p))
        a_rad = math.radians(rot)
        ca, sa = math.cos(a_rad), math.sin(a_rad)
        m = [[ca, sa, 0, x], [sa, -ca, 0, -y], [0, 0, -1, -thick]] if back else [[ca, -sa, 0, x], [sa, ca, 0, -y], [0, 0, 1, 0]]
        s = shape[p.shape_key()]
        pins, seen = [], set()
        for q in pad_nodes:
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
        pad_ring_cache: Dict[int, List[Any]] = {}
        for s, at, fn, n, pin in L.flashes:
            if fn == "ViaPad":
                continue
            sid = id(s)
            local_rings = pad_ring_cache.get(sid)
            if local_rings is None:
                import numpy as np
                import shapely
                from cad_adapters.kicad.board_writer import _polys

                local_rings = []
                for poly in _polys(s.simplify(0.004, preserve_topology=False)):
                    for ring in (poly.exterior, *poly.interiors):
                        arr = shapely.get_coordinates(ring)[:-1]
                        if len(arr):
                            local_rings.append(arr)
                pad_ring_cache[sid] = local_rings
            ax, ay = float(at[0]), float(at[1])
            translated = [((arr + (ax, ay)).round(3) + 0.0).ravel().tolist() for arr in local_rings]
            draw[ly]["pads"].append([n.lstrip("/"), pin.replace(",", "."), _r(ax), _r(ay), translated])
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
    for v in via_nodes:
        vx, vy, vsize, vdrill = 0.0, 0.0, 0.0, 0.0
        vn = ""
        for ch in v[1:]:
            if type(ch) is list_cls and ch:
                h = ch[0]
                ct = h.name if type(h) is sym_cls else str(h)
                if ct == "at":
                    vx, vy = float(ch[1]), float(ch[2])
                elif ct == "size" and len(ch) > 1:
                    vsize = bc._val_float(ch[1], 0.0)
                elif ct == "drill" and len(ch) > 1:
                    vdrill = bc._val_float(ch[1], 0.0)
                elif ct == "net":
                    vn = net_from_node(ch).lstrip("/")
        vias.append([vn, _r(vx), _r(vy), vsize, vdrill])
        if vn:
            of(vn)["vias"] += 1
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

    import shapely

    outline_pad5 = B.outline.buffer(5, quad_segs=4)
    shapely.prepare(outline_pad5)
    side = {}
    for f in "FB":
        words = []
        for w in ("SilkS", "Mask", "Paste"):
            sh_g = fab.shape(f"{f}.{w}")
            if sh_g.is_empty:
                words.append([])
            else:
                clipped = sh_g if outline_pad5.contains(sh_g) else sh_g.intersection(outline_pad5)
                words.append(_rings(clipped, 0.02))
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
    return base64.b64encode(gzip.compress(raw, 1, mtime=0)).decode()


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


def _convex_fan_orient(coords: Any) -> int:
    """Return +1 (CCW convex), -1 (CW convex), or 0 (concave / non-simple / degenerate) for a closed ring without closing duplicate."""
    import numpy as np

    n = len(coords)
    if n < 3:
        return 0
    if n == 3:
        x0, y0 = float(coords[0, 0]), float(coords[0, 1])
        x1, y1 = float(coords[1, 0]), float(coords[1, 1])
        x2, y2 = float(coords[2, 0]), float(coords[2, 1])
        cr = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        if cr > 1e-12:
            return 1
        if cr < -1e-12:
            return -1
        return 0
    if n == 4:
        x0, y0 = float(coords[0, 0]), float(coords[0, 1])
        x1, y1 = float(coords[1, 0]), float(coords[1, 1])
        x2, y2 = float(coords[2, 0]), float(coords[2, 1])
        x3, y3 = float(coords[3, 0]), float(coords[3, 1])
        dx0, dy0 = x1 - x0, y1 - y0
        dx1, dy1 = x2 - x1, y2 - y1
        dx2, dy2 = x3 - x2, y3 - y2
        dx3, dy3 = x0 - x3, y0 - y3
        c0 = dx0 * dy1 - dy0 * dx1
        c1 = dx1 * dy2 - dy1 * dx2
        c2 = dx2 * dy3 - dy2 * dx3
        c3 = dx3 * dy0 - dy3 * dx0
        lo = min(c0, c1, c2, c3)
        hi = max(c0, c1, c2, c3)
        if lo >= -1e-12 and hi > 1e-12:
            return 1
        if hi <= 1e-12 and lo < -1e-12:
            return -1
        return 0

    nxt = np.empty_like(coords)
    nxt[:-1] = coords[1:]
    nxt[-1] = coords[0]
    edges = nxt - coords
    ex = edges[:, 0]
    ey = edges[:, 1]
    ex_nxt = np.empty_like(ex)
    ey_nxt = np.empty_like(ey)
    ex_nxt[:-1] = ex[1:]
    ex_nxt[-1] = ex[0]
    ey_nxt[:-1] = ey[1:]
    ey_nxt[-1] = ey[0]
    cr = ex * ey_nxt - ey * ex_nxt
    lo = float(cr.min())
    hi = float(cr.max())
    if lo >= -1e-12 and hi > 1e-12:
        orient_sign = 1
    elif hi <= 1e-12 and lo < -1e-12:
        orient_sign = -1
    else:
        return 0
    # Guarantee winding number == 1 (rules out self-intersecting star pentagrams):
    # A closed convex curve with winding k crosses dx > 0 -> dx < 0 exactly k times!
    nz_x = ex[np.abs(ex) > 1e-12]
    if len(nz_x) >= 2:
        pos_x = nz_x > 0.0
        pos_nxt = np.empty_like(pos_x)
        pos_nxt[:-1] = pos_x[1:]
        pos_nxt[-1] = pos_x[0]
        if int(np.count_nonzero(pos_x & ~pos_nxt)) > 1:
            return 0
    return orient_sign


def triangles(g: Any) -> Tuple[List[Tuple[float, float]], List[int]]:
    """A flat shape as triangles (direct fan for simple hole-free convex polygons; mapbox_earcut / Shapely CDT / earclip for concave/holed)."""
    import numpy as np
    import shapely
    from cad_adapters.kicad.board_writer import _polys, one_ring

    if g is None or g.is_empty:
        return [], []

    polys = _polys(g)
    if not polys:
        return [], []

    pos: List[Tuple[float, float]] = []
    tri: List[int] = []
    complex_polys: List[Any] = []

    # Fast-path: triangulate every simple hole-free convex polygon with a direct O(n) fan!
    for p in polys:
        if not p.interiors:
            coords = shapely.get_coordinates(p.exterior)[:-1]
            orient_sign = _convex_fan_orient(coords)
            if orient_sign != 0:
                base = len(pos)
                n = len(coords)
                pos.extend(map(tuple, coords.tolist()))
                if orient_sign > 0:
                    for i in range(1, n - 1):
                        tri.append(base)
                        tri.append(base + i)
                        tri.append(base + i + 1)
                else:
                    for i in range(1, n - 1):
                        tri.append(base)
                        tri.append(base + i + 1)
                        tri.append(base + i)
                continue
        complex_polys.append(p)

    if not complex_polys:
        return pos, tri

    try:
        import mapbox_earcut as ec
    except ImportError:
        ec = None  # type: ignore[assignment]

    if ec is not None:
        for p in complex_polys:
            rings = [shapely.get_coordinates(r)[:-1] for r in (p.exterior, *p.interiors)]
            flat = np.vstack(rings)
            ends = np.cumsum([len(r) for r in rings], dtype=np.uint32)
            t = ec.triangulate_float64(np.ascontiguousarray(flat, dtype=np.float64), ends)
            base = len(pos)
            tri.extend((t + base).tolist())
            pos.extend(map(tuple, flat.tolist()))
        return pos, tri

    try:
        import manifold3d as _m3d
    except ImportError:
        _m3d = None  # type: ignore[assignment]

    if _m3d is not None and hasattr(_m3d, "triangulate"):
        all_rings: List[Any] = []
        for p in complex_polys:
            ext_c = shapely.get_coordinates(p.exterior)[:-1]
            if len(ext_c) < 3:
                continue
            if not shapely.is_ccw(p.exterior):
                ext_c = ext_c[::-1]
            all_rings.append(ext_c)
            for r in p.interiors:
                rc = shapely.get_coordinates(r)[:-1]
                if len(rc) >= 3:
                    if shapely.is_ccw(r):
                        rc = rc[::-1]
                    all_rings.append(rc)
        if all_rings:
            try:
                ts = _m3d.triangulate(all_rings)
                if len(ts) > 0:
                    flat = np.vstack(all_rings)
                    v0 = flat[ts[:, 0]]
                    v1 = flat[ts[:, 1]]
                    v2 = flat[ts[:, 2]]
                    tri_area = float(0.5 * np.abs((v1[:, 0] - v0[:, 0]) * (v2[:, 1] - v0[:, 1]) - (v1[:, 1] - v0[:, 1]) * (v2[:, 0] - v0[:, 0])).sum())
                    exp_area = sum(p.area for p in complex_polys)
                    if abs(tri_area - exp_area) <= max(1e-3, exp_area * 1e-3):
                        base = len(pos)
                        pos.extend(map(tuple, flat.tolist()))
                        tri.extend((ts.ravel() + base).tolist() if base else ts.ravel().tolist())
                        return pos, tri
            except Exception:
                pass

    try:
        from shapely import constrained_delaunay_triangles as _cdt
    except ImportError:
        _cdt = None

    if _cdt is not None:
        target = complex_polys[0] if len(complex_polys) == 1 else shapely.multipolygons(complex_polys)
        try:
            coll = _cdt(target)
        except Exception:
            try:
                coll = _cdt(target.buffer(0))
            except Exception:
                coll = None
        if coll is not None:
            n_g = int(shapely.get_num_geometries(coll))
            if n_g:
                raw = shapely.get_coordinates(coll)
                if len(raw) == n_g * 4:
                    pts = raw.reshape(n_g, 4, 2)[:, :3, :].reshape(-1, 2)
                    q = np.ascontiguousarray(np.rint(pts * 1e6), dtype=np.int64)
                    keys = q.view(np.dtype((np.void, 16))).ravel()
                    _, uniq_idx, inv = np.unique(keys, return_index=True, return_inverse=True)
                    base = len(pos)
                    pos.extend(map(tuple, pts[uniq_idx].tolist()))
                    tri.extend((inv + base).tolist() if base else inv.tolist())
                    return pos, tri
            else:
                return pos, tri

    for p in complex_polys:
        ring = one_ring(p)
        t = _earclip_ring(ring)
        base = len(pos)
        pos.extend((float(a), float(b)) for a, b in ring)
        tri.extend(i + base for i in t)
    return pos, tri


def _body(name: str, pos: Sequence[float], tri: Sequence[int], color: Sequence[float], **kw: Any) -> Dict[str, Any]:
    import numpy as np

    pos_bytes = np.asarray(pos, dtype="<f4").tobytes()
    tri_bytes = np.asarray(tri, dtype="<u4").tobytes()
    return {"name": name, "color_rgb": [round(c, 3) for c in color], "positions_gz_b64": _b64(pos_bytes), "indices_gz_b64": _b64(tri_bytes), **kw}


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
    import numpy as np
    import shapely
    from shapely.geometry import LineString, Point
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union
    from cad_adapters.kicad.board_writer import _polys

    big = [
        Point(h[1], h[2]).buffer(h[0] / 2, 6) if (h[1] == h[3] and h[2] == h[4]) else LineString([(h[1], h[2]), (h[3], h[4])]).buffer(h[0] / 2, 6)
        for h in holes if h[0] >= 0.6
    ]
    cut = _fast_union(big) if big else None
    face = (outline.difference(cut) if cut is not None else outline).simplify(0.01)
    pos: List[float] = []
    tri: List[int] = []
    flat, t = triangles(face)
    n = len(flat)
    if n:
        flat_arr = np.asarray(flat, dtype=np.float64)
        top_v = np.empty((n, 3), dtype=np.float64)
        top_v[:, 0] = flat_arr[:, 0]
        top_v[:, 1] = -flat_arr[:, 1]
        top_v[:, 2] = 0.0
        bot_v = top_v.copy()
        bot_v[:, 2] = -thick
        pos.extend(top_v.ravel().tolist())
        pos.extend(bot_v.ravel().tolist())
        if t:
            t_arr = np.asarray(t, dtype=np.int64).reshape(-1, 3)
            a_i, b_i, c_i = t_arr[:, 0], t_arr[:, 1], t_arr[:, 2]
            fa, fb, fc = flat_arr[a_i], flat_arr[b_i], flat_arr[c_i]
            up = (fb[:, 0] - fa[:, 0]) * -(fc[:, 1] - fa[:, 1]) + (fb[:, 1] - fa[:, 1]) * (fc[:, 0] - fa[:, 0]) > 0.0
            out_t = np.empty((len(t_arr), 6), dtype=np.int64)
            out_t[:, 0] = a_i
            out_t[:, 1] = np.where(up, b_i, c_i)
            out_t[:, 2] = np.where(up, c_i, b_i)
            out_t[:, 3] = n + a_i
            out_t[:, 4] = n + np.where(up, c_i, b_i)
            out_t[:, 5] = n + np.where(up, b_i, c_i)
            tri.extend(out_t.ravel().tolist())

    for p in (orient(q, 1.0) for q in _polys(face)):
        for r in (p.exterior, *p.interiors):
            q = shapely.get_coordinates(r).tolist()
            for (x0, y0), (x1, y1) in zip(q, q[1:]):
                k = len(pos) // 3
                pos.extend((x0, -y0, 0.0, x1, -y1, 0.0, x1, -y1, -thick, x0, -y0, -thick))
                tri.extend((k, k + 1, k + 2, k, k + 2, k + 3))

    fab = fab if fab is not None else load_fab(pcb)
    board_rgb, cu_rgb, _, _ = solder_mask_palette(d.get("mask_color") or fab.mask_color)
    bodies = [_body("Board", pos, tri, board_rgb, edge_angle_deg=60)]

    if cut is not None:
        shapely.prepare(cut)
    for f, ly, z in (("F", d["layers"][0], 1), ("B", d["layers"][-1], -1)):
        at = (lambda e: e if z > 0 else -thick - e)  # noqa: B023
        cu_tracks, cu_pads, silk_vis = fab.side_visual_layers(f)
        for name, g, e, c in (("Tracks", cu_tracks, 0.012, cu_rgb), ("Pads", cu_pads, 0.03, (0.85, 0.71, 0.38)), ("Print", silk_vis, 0.02, (0.94, 0.94, 0.91))):
            if g is None or g.is_empty:
                continue
            if cut is not None and cut.intersects(g):
                g = g.difference(cut)
                if g.is_empty:
                    continue
            fl, t = triangles(g.simplify(0.015, preserve_topology=False))
            if t:
                zval = at(e)
                fl_arr = np.asarray(fl, dtype="<f4")
                v3 = np.empty((len(fl), 3), dtype="<f4")
                v3[:, 0] = fl_arr[:, 0]
                v3[:, 1] = -fl_arr[:, 1]
                v3[:, 2] = zval
                bodies.append({
                    "name": f"{name} {'top' if z > 0 else 'bottom'}",
                    "color_rgb": [round(ch, 3) for ch in c],
                    "positions_gz_b64": _b64(v3.tobytes()),
                    "indices_gz_b64": _b64(np.asarray(t, dtype="<u4").tobytes()),
                    "show_edges": False,
                    "flat": True,
                })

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
                "pos": _b64(np.asarray(s["pos"], dtype="<f4").tobytes()),
                "tri": _b64(np.asarray(s["tri"], dtype="<u4").tobytes()),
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
