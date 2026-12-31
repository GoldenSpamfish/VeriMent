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

from cad_adapters.kicad import board_check as bc, parts3d
from cad_adapters.kicad.fab import Fab
from cad_adapters.kicad.sexpr import child_float, child_val, first_child, iter_children, parse_sexpr, tag_name

VERSION = 4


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
    except Exception:  # noqa: BLE001 - a broken system.yaml has its own place to complain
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
    """Amps for a copper track that warms by `rise` °C (IPC-2221)."""
    mils2 = (width / 0.0254) * (thick / 0.0254)
    return (0.024 if inner else 0.048) * rise**0.44 * mils2**0.725


# --- Schematic ----------------------------------------------------------------------------------


def schematic(path: Path) -> Dict[str, Any]:
    """The drawing as simple strokes and words, each tagged with its part or net."""
    s = bc.Schematic(path)
    net_at = {k: n for n, ps in s.nets.items() for k in {s._find(p["key"]) for p in ps}}
    sheets: List[Dict[str, Any]] = []

    def sheet(file: Path, where: str, title: str, depth: int) -> None:
        tree = parse_sexpr(file.read_text(encoding="utf-8"), coerce_numbers=True)
        name = lambda p: net_at.get(s._find((where, round(p[0], 2), round(p[1], 2))), "").lstrip("/")  # noqa: E731
        L: List[Any] = []  # [kind, tag, ...]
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
            c, sn = math.cos(math.radians(rot)), math.sin(math.radians(rot))

            def put(px: float, py: float) -> Tuple[float, float]:
                if mir == "x":
                    py = -py
                elif mir == "y":
                    px = -px
                qx, qy = (px * c - py * sn, px * sn + py * c)
                return _r(x + qx), _r(y - qy)  # library drawings have y up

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
                props = {str(q[1]): str(q[2]) for q in iter_children(sh, "property")}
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
    # Turned over about its own y axis (the file keeps such a part turned by half a turn more), then turned with the board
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


def build(project: Path, pcb: Path, view: Mapping[str, Any]) -> Dict[str, Any]:
    """All of it, as plain data."""
    project, pcb = Path(project).resolve(), Path(pcb).resolve()
    tree = parse_sexpr(pcb.read_text(encoding="utf-8"), coerce_numbers=True)
    fab, rules = Fab(pcb), bc.Rules(pcb)
    B = fab.board
    say = extras(project, pcb, view)
    thick = child_float(first_child(tree, "general") or [None], "thickness", 1.6)
    copper = {}
    for ly in iter_children(first_child(first_child(tree, "setup") or [None], "stackup") or [None], "layer"):
        if str(child_val(ly, "type", "")) == "copper":
            copper[str(ly[1])] = child_float(ly, "thickness", 0.035)
    stack = [{"name": str(ly[1]), "type": str(child_val(ly, "type", "")), "mm": child_float(ly, "thickness", 0.0), "material": str(child_val(ly, "material", ""))} for ly in iter_children(first_child(first_child(tree, "setup") or [None], "stackup") or [None], "layer") if child_float(ly, "thickness", 0.0)]
    sch_path = pcb.with_suffix(".kicad_sch")
    sch = bc.Schematic(sch_path) if sch_path.is_file() else None

    # Parts
    names = [p for _, p in parts3d.footprints(pcb)]
    shape = parts3d.shapes(names)
    pin_name = {(p["ref"], p["num"]): p for p in (sch.pins if sch else []) if not p["power"]}
    parts: Dict[str, Dict[str, Any]] = {}
    net_name = {str(n[1]): str(n[2]) for n in iter_children(tree, "net") if len(n) > 2}

    def net_of(q: Any) -> str:
        c = first_child(q, "net")
        return "" if not c or len(c) < 2 else str(c[2]) if len(c) > 2 else net_name.get(str(c[1]), str(c[1]))

    for g, p in parts3d.footprints(pcb):
        words = {str(q[1]).lower(): str(q[2]) for q in [*iter_children(g, "property"), *iter_children(g, "fp_text")] if len(q) > 2}
        ref = words.get("reference", "") or f"?{len(parts)}"
        while ref in parts:
            ref += "'"
        x, y, rot, back = _place(g)
        m = matrix(g, thick)
        s = shape[p.name]
        pins, seen = [], set()
        for q in iter_children(g, "pad"):
            n = str(q[1])
            if n and n not in seen:
                seen.add(n)
                sp = pin_name.get((ref, n)) or {}
                pins.append({"n": n, "name": _pin(sp.get("name"), n), "net": net_of(q).lstrip("/"), "type": sp.get("kind", "")})
        kind = parts3d.kind_of(p.name)
        row = {"ref": ref, "value": words.get("value", ""), "package": p.name.split(":")[-1], "kind": kind, "side": "bottom" if back else "top", "x": _r(x), "y": _r(y), "rot": _r(rot, 1), "pins": pins, "height": s["height"], "shape": s["source"], "why": s["why"], "fp": p.name}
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
            out = {(1, 0): r[3] - e[2], (-1, 0): e[0] - r[0], (0, 1): r[4] + e[1], (0, -1): -e[3] - r[1]}.get((round(d[0]), round(d[1])))
            p["plug"]["past_edge"] = _r(max(out, 0), 1) if out is not None else None
        if p.get("watts") or p["kind"] == "ic":
            h = heatsink(ref, parts)
            if h:
                p["sink"] = h
                if p.get("watts") and say["air_c"] is not None and say["limit_c"] is not None and p["watts"] > 0:
                    h["need"] = _r((float(say["limit_c"]) - float(say["air_c"])) / p["watts"], 1)

    # Nets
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
                a = carries(w, copper.get(ly, 0.035), ly not in outer)
                if e["thin"] is None or a < e["thin"]["amps"]:
                    e["thin"] = {"mm": _r(w), "layer": ly, "amps": _r(a, 1), "at": [_r(v) for v in pts[0]]}
        for s, at, fn, n, pin in L.flashes:
            if fn == "ViaPad":
                continue
            from shapely import affinity

            draw[ly]["pads"].append([n.lstrip("/"), pin.replace(",", "."), _r(at[0]), _r(at[1]), _rings(affinity.translate(s, *at), 0.004)])
            if n and fn.startswith("SMD"):  # a through-hole pin is on every layer, which says nothing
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
    # Everything else that is drawn
    side = {}
    for f in "FB":
        words = []
        for w in ("SilkS", "Mask", "Paste"):
            words.append(_rings(fab.shape(f"{f}.{w}").intersection(B.outline.buffer(5)), 0.02))
        side[f] = {"silk": words[0], "mask": words[1], "paste": words[2]}
    holes = [[_r(d), *map(_r, (a[0], a[1], b[0], b[1])), int(pl)] for d, a, b, pl, _ in fab.drills]
    rep = bc.check_board(pcb, sch_path if sch else None)
    issues = [{"text": v["description"], "type": v["type"], "bad": v["severity"] == "error", "items": [i["description"] for i in v["items"]], "at": [_r(v["items"][0]["pos"]["x"]), _r(v["items"][0]["pos"]["y"])] if v["items"] and v["items"][0].get("pos") else None} for v in [*rep["violations"], *rep["unconnected_items"], *rep["schematic_parity"]] if not v.get("excluded")]
    b = B.outline.bounds
    tall = {s: max((p["height"] for p in parts.values() if p["side"] == s), default=0.0) for s in ("top", "bottom")}
    under = max((-3.0 for p in names if any(q["kind"] == "thru_hole" for q in p.pads)), default=0.0)
    out = {"name": pcb.stem, "size": [_r(b[2] - b[0], 2), _r(b[3] - b[1], 2)], "box": [_r(v) for v in b], "thick": _r(thick, 2), "layers": B.layers, "copper": {k: _r(v, 4) for k, v in copper.items()}, "stack": stack, "outline": _rings(B.outline, 0.005), "parts": list(parts.values()), "nets": sorted(nets.values(), key=lambda n: (not n["power"], n["name"])), "draw": draw, "vias": vias, "holes": holes, "side": side, "issues": issues, "tall": tall, "tails": under, "air_c": say["air_c"], "limit_c": say["limit_c"], "schematic": schematic(sch_path) if sch else None, "file": pcb.relative_to(project).as_posix() if project in pcb.parents else pcb.name}
    out["models_wanted"] = len(parts3d.wanted(names))
    out["heat"] = heat(pcb, say)
    for ref, t in ((out["heat"] or {}).get("parts") or {}).items():
        if ref in parts:
            parts[ref]["temp"] = t
    out["scene"] = scene(pcb, out, shape, B.outline, holes, thick)
    return out


def _room(b: Sequence[float], d: Sequence[float], plug: float, wire: float, p: Any, m: Any) -> List[float]:
    """The space a plug and its wires take: the housing's own section, carried on in the plug's direction."""
    r = list(b)
    k = max(range(3), key=lambda i: abs(d[i]))
    if d[k] > 0:
        r[k], r[k + 3] = b[k + 3], b[k + 3] + plug + wire
    else:
        r[k], r[k + 3] = b[k] - plug - wire, b[k]
    if k != 2:  # tails under the board aren't part of the plug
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
    except Exception as exc:  # noqa: BLE001 - the view still shows the rest, and says this is missing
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


def triangles(g: Any) -> Tuple[List[Tuple[float, float]], List[int]]:
    """A flat shape as triangles."""
    import mapbox_earcut as ec
    import numpy as np

    from cad_adapters.kicad.board_writer import _polys

    pos: List[Tuple[float, float]] = []
    tri: List[int] = []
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


def _body(name: str, pos: Sequence[float], tri: Sequence[int], color: Sequence[float], **kw: Any) -> Dict[str, Any]:
    return {"name": name, "color_rgb": [round(c, 3) for c in color], "positions_gz_b64": _b64(struct.pack(f"<{len(pos)}f", *pos)), "indices_gz_b64": _b64(struct.pack(f"<{len(tri)}I", *tri)), **kw}


def scene(pcb: Path, d: Mapping[str, Any], shape: Mapping[str, Dict[str, Any]], outline: Any, holes: Sequence[Sequence[float]], thick: float) -> Dict[str, Any]:
    """The board and its parts for the 3D viewer. Each shape is sent once and placed by a matrix."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union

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
    from cad_adapters.kicad.board_writer import _polys

    from shapely.geometry.polygon import orient

    for p in (orient(q, 1.0) for q in _polys(face)):  # all walls face outwards
        for r in (p.exterior, *p.interiors):
            q = list(r.coords)
            for (x0, y0), (x1, y1) in zip([z[:2] for z in q], [z[:2] for z in q[1:]]):
                k = len(pos) // 3
                pos += [x0, -y0, 0.0, x1, -y1, 0.0, x1, -y1, -thick, x0, -y0, -thick]
                tri += [k, k + 1, k + 2, k, k + 2, k + 3]
    bodies = [_body("Board", pos, tri, (0.09, 0.33, 0.22), edge_angle_deg=60)]

    fab = Fab(pcb)
    for f, ly, z in (("F", d["layers"][0], 1), ("B", d["layers"][-1], -1)):
        at = (lambda e: e if z > 0 else -thick - e)  # noqa: B023
        cu, mask = fab.shape(ly).intersection(face), fab.shape(f"{f}.Mask")
        for name, g, e, c in (("Tracks", cu.difference(mask), 0.012, (0.12, 0.42, 0.29)), ("Pads", cu.intersection(mask), 0.03, (0.85, 0.71, 0.38)), ("Print", fab.shape(f"{f}.SilkS").difference(mask).intersection(face), 0.02, (0.94, 0.94, 0.91))):
            fl, t = triangles(g.simplify(0.015))
            if t:
                bodies.append(_body(f"{name} {'top' if z > 0 else 'bottom'}", [v for x, y in fl for v in (x, -y, at(e))], t, c, show_edges=False, flat=True))

    protos, use = {}, []
    placed = {(p["x"], p["y"], p["rot"], p["side"], p["fp"]): p["ref"] for p in d["parts"]}
    for g, p in parts3d.footprints(pcb):
        s = shape[p.name]
        if not s.get("tri"):
            continue
        if p.name not in protos:
            protos[p.name] = {"id": f"p{len(protos)}", "pos": _b64(struct.pack(f"<{len(s['pos'])}f", *s["pos"])), "tri": _b64(struct.pack(f"<{len(s['tri'])}I", *s["tri"])), "tone": _b64(bytes(s["tone"])), "palette": s["palette"]}
        x, y, rot, back = _place(g)
        ref = placed.get((_r(x), _r(y), _r(rot, 1), "bottom" if back else "top", p.name))
        if ref:
            use.append([ref, protos[p.name]["id"], [round(v, 5) for r in matrix(g, thick) for v in r]])
    return {"bodies": bodies, "shapes": {q["id"]: q for q in protos.values()}, "parts": use}


# --- Kept until something changes ---------------------------------------------------------------


def shared(project: Path) -> Path:
    """The Git repository around a project, where a board that several projects use may lie (`board: ../board/x.kicad_pcb`).
    The project itself when it has no repository of its own around it. Never the home folder or the top of the disk."""
    root = Path(project).resolve()
    for q in (root, *root.parents):
        if q == Path.home().resolve() or q.parent == q:
            break
        if (q / ".git").exists():
            return q
    return root


def find(project: Path, view: Mapping[str, Any]) -> Path:
    root = Path(project).resolve()
    p = (root / str(view.get("board") or "")).resolve()
    if p.suffix != ".kicad_pcb" or not (root in p.parents or shared(root) in p.parents):
        raise ValueError("This view needs `board:`, a .kicad_pcb file inside the project or beside it in the same Git repository")
    if not p.is_file():
        raise FileNotFoundError(f"{view.get('board')} isn't there")
    return p


def stamp(project: Path, view: Mapping[str, Any]) -> str:
    pcb = find(project, view)
    h = hashlib.sha256(json.dumps([VERSION, parts3d.VERSION, {k: view.get(k) for k in ("power_w", "volts", "amps", "air_c", "limit_c", "plugs")}], sort_keys=True, default=str).encode())
    for f in (*(pcb.with_suffix(e) for e in (".kicad_pcb", ".kicad_sch", ".kicad_pro", ".kicad_dru")), Path(project) / "system.yaml"):
        h.update(f.read_bytes() if f.is_file() else b"-")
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
