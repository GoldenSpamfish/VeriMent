"""Write a finished KiCad board without KiCad: footprints, tracks, vias, and copper zones that are already filled.

It takes the same recipe as `pcbnew_bridge.py`, which does this with KiCad's own library, and is used where KiCad isn't
installed. The file is in KiCad 7's format, which KiCad 7 and everything newer opens, so anybody can review and edit it.

Zones are filled the way KiCad does it: keep the clearance of the net classes and custom rules, leave out holes and keep-out
areas, open thermal reliefs, drop slivers thinner than the zone allows, and drop islands that touch nothing.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

from cad_adapters.kicad import board_check as bc
from cad_adapters.kicad.sexpr import Sym, child_val, dump_sexpr, first_child, iter_children, parse_sexpr, tag_name

S = Sym
VERSION, SCH_VERSION = 20221018, 20230121
CURVE = 0.01  # mm: how far a filled curve may cut inside the true one
LAYERS = [
    (32, "B.Adhes", "user", "B.Adhesive"), (33, "F.Adhes", "user", "F.Adhesive"), (34, "B.Paste", "user", None), (35, "F.Paste", "user", None),
    (36, "B.SilkS", "user", "B.Silkscreen"), (37, "F.SilkS", "user", "F.Silkscreen"), (38, "B.Mask", "user", None), (39, "F.Mask", "user", None),
    (40, "Dwgs.User", "user", "User.Drawings"), (41, "Cmts.User", "user", "User.Comments"), (42, "Eco1.User", "user", "User.Eco1"), (43, "Eco2.User", "user", "User.Eco2"),
    (44, "Edge.Cuts", "user", None), (45, "Margin", "user", None), (46, "B.CrtYd", "user", "B.Courtyard"), (47, "F.CrtYd", "user", "F.Courtyard"), (48, "B.Fab", "user", None), (49, "F.Fab", "user", None),
]
SILK = {"F.Silkscreen": "F.SilkS", "B.Silkscreen": "B.SilkS", "F.Courtyard": "F.CrtYd", "B.Courtyard": "B.CrtYd"}
_NEW = {"show_name", "duplicate_pin_numbers_are_jumpers", "placement", "generator_version", "embedded_fonts", "embedded_files", "exclude_from_sim", "units", "tedit", "duplicate_pad_numbers_are_jumpers", "do_not_autoplace", "body_styles", "in_pos_files", "component_classes", "point", "net_tie_pad_groups"}
_FLAG = {"hide", "bold", "italic", "locked", "knockout", "unlocked"}


def _id() -> List[Any]:
    return [S("tstamp"), S(str(uuid.uuid4()))]


def _n(v: float) -> float:
    return round(float(v), 6) + 0.0


def older(node: Any, board: bool = True) -> Any:
    """Newer files say some things that KiCad 7 can't read. Leave those out, and say the rest its way."""
    if not isinstance(node, list):
        return node
    out: List[Any] = []
    for x in node:
        t = tag_name(x) if isinstance(x, list) else None
        if t in _NEW:
            continue
        if t in _FLAG and len(x) <= 2:
            if len(x) == 1 or str(x[1]) == "yes":
                out.append(S(t))
            continue
        if t in ("fields_autoplaced", "remove_unused_layers", "keep_end_layers"):
            if len(x) == 1 or str(x[1]) == "yes":
                out.append([S(t)])
        elif t == "power" and not board:
            out.append([S("power")])
        elif board and t == "uuid":
            out.append([S("tstamp"), S(str(x[1]))])
        elif t == "fill" and board and len(x) == 2 and str(x[1]) in ("yes", "no"):
            out.append([S("fill"), S("solid" if str(x[1]) == "yes" else "none")])
        else:
            out.append(older(x, board))
    return out


def schematic_for_everyone(text: str) -> str:
    """The same schematic, in the format that KiCad 7 and newer open."""
    tree = older(parse_sexpr(text, coerce_numbers=True), board=False)
    for i, x in enumerate(tree):
        if tag_name(x) == "version":
            tree[i] = [S("version"), SCH_VERSION]
        elif tag_name(x) == "generator":
            tree[i] = [S("generator"), S("veriment")]

    def fix(n: Any) -> None:
        for x in n if isinstance(n, list) else []:
            if tag_name(x) == "property":
                bare = [y for y in x if isinstance(y, Sym) and str(y) == "hide"]
                if bare:
                    x[:] = [y for y in x if not (isinstance(y, Sym) and str(y) == "hide")]
                    e = first_child(x, "effects")
                    if e is None:
                        e = [S("effects"), [S("font"), [S("size"), 1.27, 1.27]]]
                        x.append(e)
                    if not any(isinstance(y, Sym) and str(y) == "hide" for y in e):
                        e.append(S("hide"))
            fix(x)

    fix(tree)
    for sym in iter_children(first_child(tree, "lib_symbols") or [], "symbol"):
        if first_child(sym, "power") is None:
            continue
        for unit in iter_children(sym, "symbol"):
            for pin in iter_children(unit, "pin"):
                name = first_child(pin, "name")
                if name is not None and str(name[1]) in ("", "~"):
                    name[1] = str(sym[1]).split(":")[-1]
    return dump_sexpr(tree) + "\n"


# --- Footprints -------------------------------------------------------------------------------


def _swap(name: str) -> str:
    return "B." + name[2:] if name.startswith("F.") else "F." + name[2:] if name.startswith("B.") else name


def _find(fp_id: str, folders: Sequence[Path]) -> Path:
    lib, _, name = fp_id.partition(":")
    pretty = lib if lib.endswith(".pretty") else f"{lib}.pretty"
    for base in folders:
        for p in (Path(base) / pretty / f"{name}.kicad_mod", Path(base) / f"{name}.kicad_mod"):
            if p.is_file():
                return p
    from cad_adapters.kicad.libraries import packed_footprint

    if got := packed_footprint(fp_id):
        return got
    raise FileNotFoundError(f"Footprint {fp_id} isn't in {', '.join(map(str, folders))}")


def _flip_back(node: Any, *, in_pad: bool = False) -> None:
    """Explicit Y-flip matching KiCad's `B.Cu` local frame (fixes KICAD-14 chamfer & drill-offset flip).

    In KiCad's `.kicad_pcb` representation, a `B.Cu` footprint is stored with `(at fx fy (180-rot)%360)` and
    local geometry reflected across the horizontal X-axis: `y -> -y`, `at[3] -> -at[3]`, `chamfer` swaps
    `top`/`bottom`, `rect_delta` negates `dy`, `(drill (offset dx dy))` negates `dy`, and layers swap `F.` <-> `B.`.
    """
    for x in node if isinstance(node, list) else []:
        if not isinstance(x, list):
            continue
        t = tag_name(x)
        if t == "model":
            continue
        if t == "layer" and len(x) > 1:
            x[1] = _swap(str(x[1]))
            continue
        if t == "layers":
            x[1:] = [_swap(str(y)) for y in x[1:]]
            continue
        if t in ("start", "mid", "end", "center", "xy") and len(x) > 2:
            if not in_pad:
                x[2] = _n(-float(x[2]))
            continue
        if t == "at" and len(x) > 2:
            x[2] = _n(-float(x[2]))
            if len(x) > 3 and not isinstance(x[3], Sym):
                x[3] = _n(-float(x[3]))
            continue
        if t == "offset" and len(x) > 2:
            x[2] = _n(-float(x[2]))
            continue
        if t == "rect_delta" and len(x) > 2:
            x[2] = _n(-float(x[2]))
            continue
        if t == "chamfer":
            x[1:] = [S(str(y).replace("top", "#").replace("bottom", "top").replace("#", "bottom")) for y in x[1:]]
            continue
        _flip_back(x, in_pad=(in_pad or t == "pad"))


def footprint(comp: Dict[str, Any], folders: Sequence[Path], net_of: Dict[Tuple[str, str], str], codes: Dict[str, int], full: Dict[str, set]) -> List[Any]:
    ref, side, rot = comp["ref"], comp.get("side", "F"), float(comp.get("rot", 0.0))
    src = older(parse_sexpr(_find(comp["footprint"], folders).read_text(encoding="utf-8"), coerce_numbers=True))
    back = side == "B"
    turn = (180.0 - rot) % 360.0 if back else rot % 360.0
    if back:
        _flip_back(src)
    out: List[Any] = [S("footprint"), comp["footprint"], [S("layer"), "B.Cu" if back else "F.Cu"], _id(), [S("at"), _n(comp["x"]), _n(comp["y"]), *([_n(turn)] if turn else [])]]
    for t in ("descr", "tags"):
        x = first_child(src, t)
        if x:
            out.append(x)
    for k, v in (comp.get("fields") or {}).items():
        if k and v:
            out.append([S("property"), str(k), str(v)])
    if comp.get("sheet_path"):
        out.append([S("path"), comp["sheet_path"]])
    flags = [str(y) for x in iter_children(src, "attr") for y in x[1:]]
    if not comp.get("in_bom", True):
        flags.append("exclude_from_bom")
    if comp.get("exclude_from_pos_files"):
        flags.append("exclude_from_pos_files")
    flags = [f for f in dict.fromkeys(flags) if f in ("smd", "through_hole", "board_only", "exclude_from_bom", "exclude_from_pos_files", "allow_missing_courtyard")]
    if flags:
        out.append([S("attr"), *[S(f) for f in flags]])

    def words(kind: str, text: str, x: Any, show: bool, at: Optional[Sequence[float]] = None, size: float = 0.0) -> List[Any]:
        a = first_child(x, "at") if x else None
        spin = float(a[3]) if a and len(a) > 3 and not isinstance(a[3], Sym) else 0.0
        pos = [_n(a[1]), _n(a[2])] if a else [0.0, 0.0]
        ang = (spin + turn) % 360.0
        if at:
            dx, dy = float(at[0]) - float(comp["x"]), float(at[1]) - float(comp["y"])
            t = math.radians(turn)
            pos, ang = [_n(dx * math.cos(t) - dy * math.sin(t)), _n(dx * math.sin(t) + dy * math.cos(t))], float(comp.get("ref_rot_deg", 0.0))
        ly = str(child_val(x, "layer", "F.SilkS")) if x else "F.SilkS"
        eff = first_child(x, "effects") if x else None
        if size or eff is None:
            size = size or 1.0
            eff = [S("effects"), [S("font"), [S("size"), size, size], [S("thickness"), 0.15]]]
        eff = [y for y in eff if not (isinstance(y, Sym) and str(y) == "hide") and tag_name(y) != "justify"]
        if ly.startswith("B."):
            eff.append([S("justify"), S("mirror")])
        return [S("fp_text"), S(kind), text, [S("at"), *pos, *([_n(ang)] if ang else [])], [S("layer"), ly], *([] if show else [S("hide")]), eff, _id()]

    old = {str(x[1]).lower(): x for x in [*iter_children(src, "fp_text"), *iter_children(src, "property")] if len(x) > 2}
    out.append(words("reference", ref, old.get("reference"), bool(comp.get("show_ref_silk")), comp.get("ref_pos") if comp.get("show_ref_silk") else None, float(comp.get("ref_size_mm", 0.8)) if comp.get("show_ref_silk") else 0.0))
    out.append(words("value", str(comp["value"]), old.get("value"), False))
    for x in src[1:]:
        t = tag_name(x)
        if t == "fp_text" and str(x[1]) == "user":
            out.append(words("user", str(x[2]), x, not any(isinstance(y, Sym) and str(y) == "hide" for y in x)))
        elif t in ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "solder_mask_margin", "solder_paste_margin", "solder_paste_ratio", "clearance", "zone_connect", "thermal_width", "thermal_gap"):
            x = [y for y in x if tag_name(y) != "tstamp"]
            out.append([*x, _id()] if t.startswith("fp_") else x)
        elif t == "pad":
            a = first_child(x, "at")
            ang = ((float(a[3]) if len(a) > 3 else 0.0) + turn) % 360.0
            row = [x[0], str(x[1]), x[2], x[3], [S("at"), _n(a[1]), _n(a[2]), *([_n(ang)] if ang else [])]]
            row += [y for y in x[4:] if tag_name(y) not in ("at", "net", "tstamp", "pinfunction", "pintype")]
            net = net_of.get((ref, str(x[1])))
            if net in codes:
                row.append([S("net"), codes[net], net])
            if ref in full and (not full[ref] or str(x[1]) in full[ref]):
                row = [y for y in row if tag_name(y) != "zone_connect"] + [[S("zone_connect"), 2]]
            out.append([*row, _id()])
        elif t == "model" and not comp.get("custom_3d_model"):
            out.append(x)
    if comp.get("custom_3d_model"):
        off = comp.get("custom_3d_offset") or (0, 0, 0)
        sc = comp.get("custom_3d_scale") or (1, 1, 1)
        rt = comp.get("custom_3d_rotate") or (0, 0, 0)
        out.append([
            S("model"), str(comp["custom_3d_model"]),
            [S("offset"), [S("xyz"), _n(off[0]), _n(off[1]), _n(off[2])]],
            [S("scale"), [S("xyz"), _n(sc[0]), _n(sc[1]), _n(sc[2])]],
            [S("rotate"), [S("xyz"), _n(rt[0]), _n(rt[1]), _n(rt[2])]],
        ])
    return out


# --- Filling zones ----------------------------------------------------------------------------


def _polys(g: Any) -> List[Any]:
    from shapely.geometry import MultiPolygon, Polygon

    if g.is_empty:
        return []
    return [g] if isinstance(g, Polygon) else [p for x in getattr(g, "geoms", []) for p in _polys(x)] if not isinstance(g, MultiPolygon) else list(g.geoms)


def one_ring(poly: Any) -> List[Tuple[float, float]]:
    """A shape with holes as one outline: each hole is spliced via a visibility-verified non-crossing cut (KICAD-15)."""
    from shapely.geometry import LineString

    ring = [tuple(p[:2]) for p in poly.exterior.coords][:-1]
    holes = sorted((list(h.coords)[:-1] for h in poly.interiors), key=lambda h: min(p[0] for p in h))
    for h_idx, raw_hole in enumerate(holes):
        hole = [tuple(p[:2]) for p in raw_hole]
        remaining_holes = [LineString(list(h) + [h[0]]) for h in holes[h_idx + 1:]]
        # Pick leftmost vertex first; if its straight-left bridge hits a later hole, try other vertices
        vert_order = sorted(range(len(hole)), key=lambda i: hole[i])
        spliced = False
        for k in vert_order:
            hx, hy = hole[k]
            best = None
            for i in range(len(ring)):
                (ax, ay), (bx, by) = ring[i], ring[(i + 1) % len(ring)]
                if ay == by:
                    if ay == hy and min(ax, bx) <= hx:
                        x = min(hx, max(ax, bx))
                    else:
                        continue
                elif min(ay, by) <= hy <= max(ay, by):
                    x = ax + (bx - ax) * (hy - ay) / (by - ay)
                else:
                    continue
                if x <= hx + 1e-9 and (best is None or x > best[0]):
                    best = (x, i)
            if best is None:
                continue
            x, i = best
            bridge = LineString([(x, hy), (hx, hy)])
            # Ensure bridge does not cross any un-spliced hole interior
            if remaining_holes and any(bridge.crosses(rh) for rh in remaining_holes):
                continue
            ring[i + 1:i + 1] = [(x, hy), *hole[k:], *hole[:k], hole[k], (x, hy)]
            spliced = True
            break
        if not spliced:
            # Fallback: nearest ring vertex whose bridge lies inside the polygon
            k = vert_order[0]
            hx, hy = hole[k]
            best_i = min(range(len(ring)), key=lambda i: math.hypot(ring[i][0] - hx, ring[i][1] - hy))
            bx, by = ring[best_i]
            ring[best_i + 1:best_i + 1] = [(bx, by), *hole[k:], *hole[:k], hole[k], (bx, by)]
    return ring


def fill(board: "bc.Board", rules: "bc.Rules", zones: List[Dict[str, Any]], full: Dict[str, set]) -> Dict[int, Dict[str, List[Any]]]:
    """The copper of every zone, `{zone number: {layer: [shape]}}`. Dynamically scales obstacle query distance for HV boards (KICAD-15)."""
    from shapely.geometry import LineString, Polygon, box
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    out: Dict[int, Dict[str, List[Any]]] = {}
    done: Dict[str, List[Tuple[Dict[str, Any], Any]]] = {}
    edge = rules.min.get("min_copper_edge_clearance", 0.0)
    inside = board.outline.buffer(-edge, join_style="mitre") if board.outline is not None and edge else board.outline
    hole_gap = rules.min.get("min_hole_clearance", 0.0)
    holes = [(it, it.hole[0]) for it in board.items if it.hole]

    # Dynamic obstacle search radius so >5 mm HV clearances (mains / 400V+ EV) are never missed (KICAD-15)
    max_clr = max(
        [
            5.0,
            rules.min.get("min_clearance", 0.0),
            hole_gap,
            *[float(c.get("clearance") or 0.0) for c in rules.classes.values()],
            *[float(r["min"]) for r in rules.custom if r["kind"] in ("clearance", "hole_clearance")],
            *[float(z.get("clearance_mm", 0.25)) for z in zones],
            *[float(it.clearance) for it in board.items],
        ]
    ) + 0.5

    for i in sorted(range(len(zones)), key=lambda k: -int(zones[k].get("priority", 0))):
        z = zones[i]
        if z.get("is_keepout") or not z.get("net") or len(z["poly"]) < 3:
            continue
        ly = z["layer"]
        me = bc.Item("Zone", z["net"], {}, (0, 0), "zone", clearance=float(z.get("clearance_mm", 0.25)), what="zone")
        area = Polygon(z["poly"]).buffer(0)
        if inside is not None:
            area = area.intersection(inside)
        away, near = [], []
        items = [it for it in board.items if ly in it.shapes and it.type != "Zone"]
        tree = STRtree([it.shapes[ly] for it in items]) if items else None
        spokes: List[Any] = []
        nearby_idxs = list(tree.query(area, predicate="dwithin", distance=max_clr)) if tree is not None else []
        for k in nearby_idxs:
            it = items[int(k)]
            s = it.shapes[ly]
            if it.net == z["net"]:
                near.append(s)
                forced = it.ref in full and (not full[it.ref] or it.name.split()[1] in full[it.ref])
                if it.type == "Pad" and z.get("thermal_relief", True) and not forced:
                    gap, w = float(z.get("thermal_gap_mm", 0.22)), float(z.get("thermal_spoke_mm", 0.3))
                    away.append(s.buffer(gap + CURVE, 16))
                    x0, y0, x1, y1 = s.bounds
                    cx, cy = s.centroid.x, s.centroid.y
                    far = max(x1 - x0, y1 - y0) / 2 + gap + float(z.get("min_width_mm", 0.2)) + 0.05
                    spokes += [(box(cx - far, cy - w / 2, cx, cy + w / 2), s, gap), (box(cx, cy - w / 2, cx + far, cy + w / 2), s, gap), (box(cx - w / 2, cy - far, cx + w / 2, cy), s, gap), (box(cx - w / 2, cy, cx + w / 2, cy + far), s, gap)]
                continue
            need = rules.clearance(me, it, ly)[0]
            away.append(s.buffer(need + CURVE, 16))
        foreign = list(away) if not spokes else [
            items[int(k)].shapes[ly].buffer(rules.clearance(me, items[int(k)], ly)[0] + CURVE, 16)
            for k in nearby_idxs if items[int(k)].net != z["net"]
        ]
        for it, h in holes:
            if (it.net != z["net"] or not it.plated) and h.distance(area) < max_clr:
                r = rules.rule("hole_clearance", it, me, ly)
                b = h.buffer(max(r["min"] if r else 0.0, hole_gap) + CURVE, 16)
                away.append(b)
                foreign.append(b)
        for other, copper in done.get(ly, []):
            if other["net"] != z["net"]:
                o = bc.Item("Zone", other["net"], {}, (0, 0), "zone", clearance=float(other.get("clearance_mm", 0.25)), what="zone")
                b = copper.buffer(rules.clearance(me, o, ly)[0] + CURVE, 16)
                away.append(b)
                foreign.append(b)
        for k in zones:
            if k.get("is_keepout") and k.get("keepout_copper", True) and k["layer"] == ly and len(k["poly"]) > 2:
                b = Polygon(k["poly"]).buffer(0)
                away.append(b)
                foreign.append(b)
        got = area.difference(unary_union(away)) if away else area
        half = float(z.get("min_width_mm", 0.2)) / 2
        got = got.buffer(-half + 0.0005, 16).buffer(half - 0.0005, 16).intersection(area)
        if away:
            got = got.difference(unary_union(away))
        if spokes:
            block = unary_union(foreign) if foreign else None
            good = []
            for s, pad, gap in spokes:
                s = s.intersection(area)
                s = s.difference(block) if block is not None else s
                good += [p for p in _polys(s) if p.distance(pad) < 1e-6 and p.intersection(got).area > 1e-4]
            got = unary_union([got, *good])
        pieces = [p for p in _polys(got) if p.area > 0.001]
        if not z.get("keep_islands"):
            touch = STRtree(near) if near else None
            pieces = [p for p in pieces if touch is not None and len(touch.query(p, predicate="intersects"))]
        pieces = [q for p in pieces for q in _polys(p.simplify(0.001)) if q.area > 0.001]
        out[i] = {ly: pieces}
        done.setdefault(ly, []).append((z, unary_union(pieces) if pieces else LineString()))
    return out


# --- The board --------------------------------------------------------------------------------


def _outline(spec: Dict[str, Any]) -> List[List[Any]]:
    def line(a: Sequence[float], b: Sequence[float]) -> List[Any]:
        return [S("gr_line"), [S("start"), _n(a[0]), _n(a[1])], [S("end"), _n(b[0]), _n(b[1])], [S("stroke"), [S("width"), 0.1], [S("type"), S("solid")]], [S("layer"), "Edge.Cuts"], _id()]

    poly = spec.get("outline_polygon")
    if poly:
        return [line(poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)) if tuple(poly[i]) != tuple(poly[(i + 1) % len(poly)])]
    w, h = float(spec["board_w_mm"]), float(spec["board_h_mm"])
    r = min(float(spec.get("corner_r_mm", 2.0)), 0.45 * min(w, h))
    if r <= 0.01:
        return [line(a, b) for a, b in (((0, 0), (w, 0)), ((w, 0), (w, h)), ((w, h), (0, h)), ((0, h), (0, 0)))]
    k = r * (1 - math.sqrt(0.5))
    arcs = [((0, r), (k, k), (r, 0)), ((w - r, 0), (w - k, k), (w, r)), ((w, h - r), (w - k, h - k), (w - r, h)), ((r, h), (k, h - k), (0, h - r))]
    out = [line(a, b) for a, b in (((r, 0), (w - r, 0)), ((w, r), (w, h - r)), ((w - r, h), (r, h)), ((0, h - r), (0, r)))]
    return out + [[S("gr_arc"), [S("start"), _n(a[0]), _n(a[1])], [S("mid"), _n(m[0]), _n(m[1])], [S("end"), _n(b[0]), _n(b[1])], [S("stroke"), [S("width"), 0.1], [S("type"), S("solid")]], [S("layer"), "Edge.Cuts"], _id()] for a, m, b in arcs]


def write_board(spec: Dict[str, Any], stackup: Any = None) -> Path:
    """Write the `.kicad_pcb` a recipe describes. The `.kicad_pro` and `.kicad_dru` beside it give the rules for the zones."""
    pcb = Path(spec["pcb_path"])
    n = int(spec.get("copper_layer_count", 4))
    copper = ["F.Cu", *[f"In{i}.Cu" for i in range(1, n - 1)], "B.Cu"]
    role = {ly.name: {"plane": "power", "mixed": "mixed"}.get(getattr(ly, "role", ""), "signal") for ly in stackup.copper_layers} if stackup else {}
    codes = {name: i + 1 for i, name in enumerate(spec.get("nets", []))}
    net_of = {(a, b): c for a, b, c in spec.get("pin_to_net", [])}
    full: Dict[str, set] = {}
    for f in spec.get("full_connect_pads", []):
        pads = {str(p) for p in f.get("pads", [])}
        full[f["ref"]] = full.get(f["ref"], set()) | pads if pads else set()
    folders = [Path(p) for p in [spec["footprint_dir"], *spec.get("extra_footprint_dirs", [])] if p]
    rules = spec.get("design_rules", {})
    setup: List[Any] = [S("setup")]
    if stackup:
        setup.append(older(parse_sexpr("\n".join(stackup.to_kicad_sexpr_lines()), coerce_numbers=True)))
    setup += [[S("pad_to_mask_clearance"), float(rules.get("solder_mask_clearance", 0.0))], *([[S("solder_mask_min_width"), float(rules["solder_mask_min_width"])]] if rules.get("solder_mask_min_width") else [])]
    head: List[Any] = [
        S("kicad_pcb"), [S("version"), VERSION], [S("generator"), S("veriment")], [S("general"), [S("thickness"), float(spec.get("board_thickness_mm", 1.6))]], [S("paper"), "A4"],
        [S("layers"), *[[0 if ly == "F.Cu" else 31 if ly == "B.Cu" else i, ly, S(role.get(ly, "signal"))] for i, ly in enumerate(copper)], *[[i, a, S(k), *([b] if b else [])] for i, a, k, b in LAYERS]],
        setup, [S("net"), 0, ""], *[[S("net"), c, name] for name, c in codes.items()],
    ]
    body: List[Any] = [footprint(c, folders, net_of, codes, full) for c in spec.get("components", [])]
    body += _outline(spec)
    for t in spec.get("silk_texts", []):
        ly = SILK.get(t.get("layer", "F.SilkS"), t.get("layer", "F.SilkS"))
        sz = float(t.get("size_mm", 0.9))
        body.append([S("gr_text"), str(t["text"]), [S("at"), _n(t["x"]), _n(t["y"]), *([_n(t["rot_deg"])] if t.get("rot_deg") else [])], [S("layer"), ly], _id(),
                     [S("effects"), [S("font"), [S("size"), sz, sz], [S("thickness"), float(t.get("thick_mm", 0.14))]], *([[S("justify"), S("mirror")]] if ly.startswith("B.") else [])]])
    for t in spec.get("tracks", []):
        if math.hypot(t["x1"] - t["x2"], t["y1"] - t["y2"]) >= 1e-4:
            body.append([S("segment"), [S("start"), _n(t["x1"]), _n(t["y1"])], [S("end"), _n(t["x2"]), _n(t["y2"])], [S("width"), _n(t["width_mm"])], [S("layer"), t["layer"]], [S("net"), codes.get(t["net"], 0)], _id()])
    for v in spec.get("vias", []):
        body.append([S("via"), [S("at"), _n(v["x"]), _n(v["y"])], [S("size"), _n(v["dia_mm"])], [S("drill"), _n(v["drill_mm"])], [S("layers"), "F.Cu", "B.Cu"], [S("net"), codes.get(v["net"], 0)], _id()])

    def zone(z: Dict[str, Any], copper_of: Dict[str, List[Any]]) -> List[Any]:
        keep = bool(z.get("is_keepout"))
        net = "" if keep else z.get("net", "")
        row: List[Any] = [S("zone"), [S("net"), codes.get(net, 0)], [S("net_name"), net], [S("layer"), z["layer"]], _id(), [S("hatch"), S("edge"), 0.5]]
        if z.get("priority"):
            row.append([S("priority"), int(z["priority"])])
        row.append([S("connect_pads"), *([] if z.get("thermal_relief", True) else [S("yes")]), [S("clearance"), float(z.get("clearance_mm", 0.25))]])
        row += [[S("min_thickness"), float(z.get("min_width_mm", 0.2))], [S("filled_areas_thickness"), S("no")]]
        if keep:
            row.append([S("keepout"), *[[S(k), S("not_allowed" if z.get(q, d) else "allowed")] for k, q, d in (("tracks", "keepout_tracks", False), ("vias", "keepout_vias", False), ("pads", "keepout_pads", False), ("copperpour", "keepout_copper", True), ("footprints", "keepout_footprints", False))]])
        row.append([S("fill"), *([] if keep else [S("yes")]), [S("thermal_gap"), float(z.get("thermal_gap_mm", 0.22))], [S("thermal_bridge_width"), float(z.get("thermal_spoke_mm", 0.3))], *([[S("island_removal_mode"), 1], [S("island_area_min"), 0]] if z.get("keep_islands") else [])])
        row.append([S("polygon"), [S("pts"), *[[S("xy"), _n(x), _n(y)] for x, y in z["poly"]]]])
        for ly, shapes in copper_of.items():
            for p in shapes:
                row.append([S("filled_polygon"), [S("layer"), ly], [S("pts"), *[[S("xy"), _n(x), _n(y)] for x, y in one_ring(p)]]])
        return row

    zones = spec.get("zones", [])
    pcb.parent.mkdir(parents=True, exist_ok=True)
    pcb.write_text(dump_sexpr([*head, *body, *[zone(z, {}) for z in zones]]) + "\n", encoding="utf-8")
    copper_of = fill(bc.Board(pcb), bc.Rules(pcb), zones, full)
    pcb.write_text(dump_sexpr([*head, *body, *[zone(z, copper_of.get(i, {})) for i, z in enumerate(zones)]]) + "\n", encoding="utf-8")
    return pcb


def netlist(sch: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Tuple[str, str]]]]:
    """Parts (preserving MPN/LCSC/Description custom fields — KICAD-34) and nets straight from the schematic."""
    s = bc.Schematic(Path(sch))
    comps = {
        r: {"value": p["value"], "footprint": p["footprint"], "fields": dict(p.get("fields") or {})}
        for r, p in s.parts.items()
        if p["on_board"]
    }
    nets: Dict[str, List[Tuple[str, str]]] = {}
    for name, ps in s.nets.items():
        rows = list(dict.fromkeys((p["ref"], p["num"]) for p in ps if p["ref"] in comps))
        if rows:
            nets[name.lstrip("/")] = rows
    return comps, nets


def main(argv: Optional[Sequence[str]] = None) -> int:
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: board_writer.py RECIPE.json", file=sys.stderr)
        return 2
    print(write_board(json.loads(Path(argv[0]).read_text(encoding="utf-8"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
