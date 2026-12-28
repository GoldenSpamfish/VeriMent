"""How much radio noise a circuit board's cables give off, against the limits for consumer electronics (`env-emissions`).

A view asks for it. `views/<id>.yaml` is `kind: page`, and holds what the board file can't say:

    emissions:
      board: eda/hat/hat.kicad_pcb
      cables: 8                 # leaving the board. With one, the board itself is the other half of the antenna
      cable_m: 1.5
      supply: Central_Spine_HAT # optional: the `ngspice` block in system.yaml, for noise back into the supply cable
      sources:
        - {id: buck, name: 5 V converter, net: BUCK_SW, volts: 24, mhz: 0.538, duty: 0.21, rise_ns: 10, amps: 4, loop: [C_IN2.1, U1.2, U1.8, D1.1]}
        - {id: clock, name: SPI clock, net: SCLK, volts: 3.3, mhz: 5, rise_ns: 3, load_pf: 10}
        - {id: can, name: CAN pair, net: [CAN_H, CAN_L], volts: 0.25, mhz: 0.5, rise_ns: 35, direct: true}   # volts common to both wires, already on a cable
      assumed: [What nobody has measured yet, such as edge times]
      left_out: [What else makes noise in the product and isn't on this board]

`env-emissions <project> <id>` writes the page and its numbers. It is an estimate of the worst case before a lab test, from
closed formulas, not a field solution. The formulas are Fu and Hubing, "Analysis of Radiated Emissions From a Printed Circuit
Board Using Expert System Algorithms", IEEE Trans. EMC 49(1), 2007; their equation numbers are given below. They call the
result an upper bound, and say it can be many decibels high below a few hundred MHz.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import shutil
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

EPS0, MU0, C0 = 8.8541878128e-12, 4e-7 * math.pi, 299792458.0
# Name, distance in m, and (from MHz, to MHz, dBuV/m). FCC: 47 CFR 15.109(a), 100/150/200/500 uV/m. CISPR 32: quasi-peak
LIMITS = {
    "fcc": ("FCC Part 15, Class B", 3.0, [(30, 88, 40.0), (88, 216, 43.5), (216, 960, 46.0), (960, 1000, 54.0)]),
    "cispr": ("CISPR 32, Class B", 10.0, [(30, 230, 30.0), (230, 1000, 37.0)]),
}


# --- One source -------------------------------------------------------------------------------


def harmonic(volts: float, hz: float, duty: float, rise_s: float, f: float) -> float:
    """Top of the harmonics of a trapezoid wave at `f`: peak of one sine. Real ones reach it or stay under."""
    d = max(0.0, min(float(duty), 1.0 - float(duty)))
    f_eff = max(float(f), 1.0)
    tr_eff = max(float(rise_s), 1e-15)
    return 2 * float(volts) * min(d, float(hz) / (math.pi * f_eff)) * min(1.0, 1 / (math.pi * f_eff * tr_eff))


def trace_cap(width: float, height: float) -> float:
    """Microstrip capacitance in air, F/m (8, 9)."""
    w = max(float(width), 1e-9)
    h = max(float(height), 1e-9)
    f1 = 6 + (2 * math.pi - 6) * math.exp(-((30.666 * h / w) ** 0.7528))
    return 2 * math.pi * EPS0 / math.log(f1 * h / w + math.sqrt(1 + (2 * h / w) ** 2))


def board_cap(area: float) -> float:
    """A flat board on its own in space, as a disk of the same area (5)."""
    return 8 * EPS0 * math.sqrt(area / math.pi)


def reach(cap: float, height: float, long: float, short: float) -> float:
    """Capacitance, per metre of track, that gets past the board to the world around it (6). A charged plate solved
    numerically gives 7 to 11% less, for boards from square to 4 : 1. A test holds those numbers."""
    return cap * 6.189 / math.pi * height / short / math.log(1 + 3.845 * long / short)


def field(v_cm: float, f: float, r: float, cable_m: float, c_board: float = 0.0) -> float:
    """Field in V/m at `r` from a voltage between a board and its cables (3), and with one cable (15)."""
    wave = C0 / f
    e = 1.1 * v_cm / r * (math.sin(2 * math.pi * cable_m / wave) if cable_m < wave / 4 else 1.0)
    return e if not c_board else e * 100 / math.hypot(100, 1 / (2 * math.pi * f * c_board))


def level(s: Mapping[str, Any], f: float, r: float, cable_m: float, c_board: float = 0.0) -> float:
    """dBuV/m from one source at `f` in Hz. `page` in emissions.html does the same sums, and a test compares them."""
    v = harmonic(s["volts"], s["mhz"] * 1e6, s["duty"], s["rise_ns"] * 1e-9, f)
    w = 2 * math.pi * f
    if s.get("direct"):
        v_cm, loop = v, 0.0
    else:
        i = harmonic(s["amps"], s["mhz"] * 1e6, s["duty"], s["rise_ns"] * 1e-9, f) if s["amps"] else v * min(w * s["load_f"], 1 / 50)
        v_cm = v * s["share"] + w * s["l_ret"] * i
        loop = 263e-16 * f * f * s["loop_m2"] * i / r  # the current's own loop, over a reflecting floor
    e = field(v_cm, f, r, cable_m, c_board) + loop
    return 20 * math.log10(max(e / math.sqrt(2), 1e-12) * 1e6)  # a receiver reads the effective value


# --- What the board file says -----------------------------------------------------------------


def _planes(g: Any) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, List[Tuple[str, Any, Any]]]]:
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from shapely.prepared import prep

    z_spans: Dict[str, Tuple[float, float]] = {}
    at = 0.0
    for l in g.stackup.layers:
        if l.kind not in ("copper", "core", "prepreg"):
            continue
        if l.kind == "copper":
            z_spans[l.name] = (at, at + l.thickness_mm)
        at += l.thickness_mm
    got: Dict[str, List[Tuple[str, Any, Any]]] = {}
    for zone in g.zones:
        if zone.is_keepout:
            continue
        for layer, rings in zone.filled_polygons.items():
            shape = unary_union([Polygon(q).buffer(0) for q in rings if len(q) > 2])
            if shape.area > 25:  # a small patch gives the current no way back
                got.setdefault(layer, []).append((zone.net_name, shape, prep(shape)))
    return z_spans, got


def _face_gap_mm(z_spans: Mapping[str, Tuple[float, float]], la: str, lb: str) -> float:
    """Face-to-face dielectric gap (mm) between two copper layers (excluding copper & solder mask)."""
    a0, a1 = z_spans[la]
    b0, b1 = z_spans[lb]
    return max(0.01, max(a0 - b1, b0 - a1))


def _way(
    g: Any,
    z_spans: Mapping[str, Tuple[float, float]],
    planes: Mapping[str, Any],
    x: float,
    y: float,
    layer: str,
    own: Sequence[str],
    sorted_others: Optional[Mapping[str, List[Tuple[str, float]]]] = None,
) -> Tuple[float, bool]:
    """Face-to-face height over the nearest plane, and whether there is one."""
    from shapely.geometry import Point

    if layer not in z_spans:
        return float(g.thickness_mm), False
    p = Point(x, y)
    others = (
        sorted_others[layer]
        if sorted_others is not None and layer in sorted_others
        else sorted(((k, _face_gap_mm(z_spans, layer, k)) for k in z_spans if k != layer), key=lambda kv: kv[1])
    )
    for other, gap_mm in others:
        if any(net not in own and pshape.contains(p) for net, _s, pshape in planes.get(other, [])):
            return gap_mm, True
    return float(g.thickness_mm), False


def _way_batch(
    g: Any,
    z_spans: Mapping[str, Tuple[float, float]],
    planes: Mapping[str, Any],
    xs: Sequence[float],
    ys: Sequence[float],
    layer: str,
    own: Sequence[str],
    sorted_others: Mapping[str, List[Tuple[str, float]]],
) -> Tuple[List[float], List[bool]]:
    """Vectorized plane-height lookup for a batch of `(x, y)` sample points on `layer`."""
    import numpy as np

    n = len(xs)
    if n == 0:
        return [], []
    if layer not in z_spans:
        return [float(g.thickness_mm)] * n, [False] * n

    hs = np.full(n, float(g.thickness_mm), dtype=float)
    found = np.zeros(n, dtype=bool)
    xa = np.asarray(xs, dtype=float)
    ya = np.asarray(ys, dtype=float)

    try:
        from shapely import contains_xy
        use_vec = True
    except ImportError:
        use_vec = False

    if use_vec:
        for other, gap_mm in sorted_others.get(layer, ()):
            rem = ~found
            if not np.any(rem):
                break
            rem_idx = np.where(rem)[0]
            hit = np.zeros(len(rem_idx), dtype=bool)
            for net, shape, _pshape in planes.get(other, ()):
                if net not in own:
                    hit |= contains_xy(shape, xa[rem_idx], ya[rem_idx])
            if np.any(hit):
                matched = rem_idx[hit]
                hs[matched] = gap_mm
                found[matched] = True
        return hs.tolist(), found.tolist()

    for idx in range(n):
        h_i, ov_i = _way(g, z_spans, planes, float(xs[idx]), float(ys[idx]), layer, own, sorted_others)
        hs[idx] = h_i
        found[idx] = ov_i
    return hs.tolist(), found.tolist()


def measure(g: Any, src: Mapping[str, Any]) -> Dict[str, Any]:
    """Walk a source's copper: how much of its signal reaches the board's own potential, and what the return path adds."""
    from shapely.geometry import LineString, Polygon

    nets = [src["net"]] if isinstance(src["net"], str) else list(src["net"])
    if missing := [n for n in nets if n not in {t.net_name for t in g.tracks}]:
        raise ValueError(f"{src['id']}: no tracks on net {', '.join(missing)}")
    edge = Polygon(g.board_outline)
    x0, y0, x1, y1 = edge.bounds
    long, short, area = max(x1 - x0, y1 - y0) / 1e3, min(x1 - x0, y1 - y0) / 1e3, max(edge.area / 1e6, 1e-6)
    z_spans, planes = _planes(g)
    sorted_others: Dict[str, List[Tuple[str, float]]] = {
        ly: sorted(((k, _face_gap_mm(z_spans, ly, k)) for k in z_spans if k != ly), key=lambda kv: kv[1])
        for ly in z_spans
    }
    c_t = c_line = l_ret = loop = length = bare = tall = 0.0

    def back(x: float, y: float, step: float, h: float, ux: float = 1.0, uy: float = 0.0) -> float:
        """Inductance of the return plane under `step` metres along unit direction `(ux, uy)` (10)."""
        # Plane width perpendicular to segment direction `(nx, ny) = (-uy, ux)` inside board bbox
        nx, ny = -uy, ux
        t_pos = math.inf
        t_neg = math.inf
        if abs(nx) > 1e-9:
            tx1 = (x1 - x) / nx
            tx0 = (x0 - x) / nx
            for tv in (tx0, tx1):
                if tv >= 0.0:
                    t_pos = min(t_pos, tv)
                if tv <= 0.0:
                    t_neg = min(t_neg, -tv)
        if abs(ny) > 1e-9:
            ty1 = (y1 - y) / ny
            ty0 = (y0 - y) / ny
            for tv in (ty0, ty1):
                if tv >= 0.0:
                    t_pos = min(t_pos, tv)
                if tv <= 0.0:
                    t_neg = min(t_neg, -tv)
        w_perp_mm = (0.0 if not math.isfinite(t_pos) else t_pos) + (0.0 if not math.isfinite(t_neg) else t_neg)
        if w_perp_mm <= 1e-3:
            w_perp_mm = min(x1 - x0, y1 - y0)
        return 4 / math.pi**2 * MU0 * step * h / max(w_perp_mm / 1e3, 1e-3)

    lines, pads_at = [], []
    # Group track sample points by layer for vectorized plane lookups
    track_by_layer: Dict[str, List[Tuple[Any, float, int, float, float]]] = {}
    for t in g.tracks:
        if t.net_name not in nets:
            continue
        seg_len = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        lines.append([round(v, 2) for v in (t.x1, t.y1, t.x2, t.y2, t.width_mm)])
        if seg_len <= 1e-9:
            continue
        n = max(1, math.ceil(seg_len / 0.5))
        ux, uy = (t.x2 - t.x1) / seg_len, (t.y2 - t.y1) / seg_len
        track_by_layer.setdefault(t.layer, []).append((t, seg_len, n, ux, uy))

    for ly, items_ly in track_by_layer.items():
        xs_q: List[float] = []
        ys_q: List[float] = []
        meta_q: List[Tuple[float, float, float, float, float, float]] = []
        for t, seg_len, n, ux, uy in items_ly:
            step_m = seg_len / n / 1e3
            w_m = max(t.width_mm, 1e-3) / 1e3
            for k in range(n):
                u = (k + 0.5) / n
                qx = t.x1 + (t.x2 - t.x1) * u
                qy = t.y1 + (t.y2 - t.y1) * u
                xs_q.append(qx)
                ys_q.append(qy)
                meta_q.append((qx, qy, step_m, w_m, ux, uy))
        hs_mm, overs = _way_batch(g, z_spans, planes, xs_q, ys_q, ly, nets, sorted_others)
        for (qx, qy, step_m, w_m, ux, uy), h_mm, over in zip(meta_q, hs_mm, overs):
            h_m = h_mm / 1e3
            cap = trace_cap(w_m, h_m)
            c_line += cap * step_m * 4.0  # with FR4 around it, near enough for a load
            c_t += reach(cap, h_m, long, short) * step_m
            length += step_m
            bare += 0.0 if over else step_m
            tall = max(tall, h_m)
            if not src.get("loop"):
                l_ret += back(qx, qy, step_m, h_m, ux, uy)
                loop += step_m * h_m

    def _pad_layer(fp_layer: str, pad_layers: Sequence[str]) -> str:
        if fp_layer in z_spans:
            return fp_layer
        for ply in pad_layers:
            if ply in z_spans:
                return ply
        return next(iter(z_spans), "F.Cu")

    for f in g.footprints:
        for p in f.pads:
            if p.net_name not in nets:
                continue
            wide, far = sorted((max(p.size_x, 1e-3) / 1e3, max(p.size_y, 1e-3) / 1e3))
            ply = _pad_layer(f.layer, p.layers)
            h = _way(g, z_spans, planes, p.x, p.y, ply, nets, sorted_others)[0] / 1e3
            c_t += reach(trace_cap(wide, h), h, long, short) * far
            c_line += trace_cap(wide, h) * far * 4.0
            pads_at.append([round(p.x, 2), round(p.y, 2), p.size_x, p.size_y, round(p.angle_deg, 1), round(h * 1e3, 3)])

    path = []
    if src.get("loop"):  # a converter's fast current goes round its capacitor, switch and diode, not along the net
        pads_with_ly = {(p.ref, str(p.number)): (p, _pad_layer(f.layer, p.layers)) for f in g.footprints for p in f.pads}
        path_ly: List[Tuple[Any, str]] = []
        for name in src["loop"]:
            ref, _, num = name.partition(".")
            if (ref, num) not in pads_with_ly:
                raise ValueError(f"{src['id']}: no pad {name}")
            p_obj, p_ly = pads_with_ly[ref, num]
            path.append(p_obj)
            path_ly.append((p_obj, p_ly))
        # Walk CLOSED converter current loop (including closing return leg path[-1] -> path[0])
        leg_pairs = list(zip(path_ly, path_ly[1:] + path_ly[:1])) if len(path_ly) >= 2 else []
        for (a, ly_a), (b, _ly_b) in leg_pairs:
            d = math.dist((a.x, a.y), (b.x, b.y))
            if d <= 1e-9:
                continue
            ux, uy = (b.x - a.x) / d, (b.y - a.y) / d
            n = max(1, math.ceil(d / 0.5))
            xs_l = [a.x + (b.x - a.x) * (k + 0.5) / n for k in range(n)]
            ys_l = [a.y + (b.y - a.y) * (k + 0.5) / n for k in range(n)]
            hs_l, _ = _way_batch(g, z_spans, planes, xs_l, ys_l, ly_a, nets, sorted_others)
            step_m = d / n / 1e3
            for qx, qy, h_mm in zip(xs_l, ys_l, hs_l):
                h_m = h_mm / 1e3
                l_ret += back(qx, qy, step_m, h_m, ux, uy)
                loop += step_m * h_m
    return {
        "id": str(src["id"]), "name": str(src.get("name") or src["id"]), "nets": nets, "volts": float(src["volts"]), "mhz": float(src["mhz"]),
        "duty": float(src.get("duty", 0.5)), "rise_ns": float(src["rise_ns"]), "amps": float(src.get("amps", 0)), "direct": bool(src.get("direct")),
        "load_f": float(src.get("load_pf", 10)) * 1e-12 + c_line, "share": c_t / board_cap(area), "l_ret": l_ret, "loop_m2": loop,
        "length_mm": round(length * 1e3, 1), "bare_mm": round(bare * 1e3, 1), "height_mm": round(tall * 1e3, 3), "pads": pads_at, "fix": str(src.get("fix") or ""),
        "lines": lines, "path": [[round(p.x, 2), round(p.y, 2)] for p in path],
    }  # fmt: skip


def worst(sources: Sequence[Mapping[str, Any]], limit: str, cable_m: float, c_board: float) -> Dict[str, Any]:
    """The smallest room under a limit, looked for between 30 MHz and 1 GHz. Each source's lines fall at their own frequencies."""
    _, r, steps = LIMITS[limit]
    got: Dict[str, Any] = {"room": math.inf}
    rss_worst_room = math.inf
    rss_worst_mhz = 30.0
    rss_worst_level = -120.0
    for k in range(401):
        f = 30e6 * (1000 / 30) ** (k / 400)
        most = next((v for _a, b, v in steps if f / 1e6 <= b), steps[-1][2])
        rss_sq = 0.0
        any_src = False
        for s in sources:
            if f < s["mhz"] * 1e6:
                continue
            any_src = True
            lv = level(s, f, r, cable_m, c_board)
            rss_sq += (10.0 ** (lv / 20.0)) ** 2
            room = most - lv
            if room < got["room"]:
                got = {"room": round(room, 1), "mhz": round(f / 1e6, 1), "id": s["id"], "level": round(most - room, 1), "limit": most}
        if any_src and rss_sq > 0.0:
            lv_rss = 20.0 * math.log10(math.sqrt(rss_sq))
            room_rss = most - lv_rss
            if room_rss < rss_worst_room:
                rss_worst_room = room_rss
                rss_worst_mhz = f / 1e6
                rss_worst_level = lv_rss
    if not math.isfinite(got["room"]):
        return {"room": None, "mhz": None, "id": None, "level": None, "limit": None, "rss_room": None}
    if math.isfinite(rss_worst_room):
        got["rss_room"] = round(rss_worst_room, 1)
        got["rss_level"] = round(rss_worst_level, 1)
        got["rss_mhz"] = round(rss_worst_mhz, 1)
    return got


def solve(project: Path, vid: str) -> Path:
    from env_core import views
    from solvers.pcb_extractor import extract_pcb_geometry

    project = Path(project).resolve()
    f = project / views.DIR / f"{vid}.yaml"
    ask = (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("emissions") or {}
    if not ask.get("board") or not ask.get("sources"):
        raise ValueError(f"{f.name} needs `emissions` with a `board` and `sources`. See the top of solvers/emissions.py")
    pcb = project / ask["board"]
    g = extract_pcb_geometry(pcb)
    src = [measure(g, s) for s in ask["sources"]]
    ring = g.board_outline
    from shapely.geometry import Polygon

    area = Polygon(ring).area / 1e6
    cable, one = float(ask.get("cable_m", 1.5)), int(ask.get("cables", 2)) < 2
    c_b = board_cap(area)
    w = {k: worst(src, k, cable, c_b if one else 0.0) for k in LIMITS}
    uses = [f"{views.DIR}/{vid}.yaml", ask["board"]]
    supply = None
    if ask.get("supply"):
        supply = _supply(project, str(ask["supply"]))
        uses.append("system.yaml")
    boxes = []
    for p in g.footprints:
        xs, ys = [q.x for q in p.pads], [q.y for q in p.pads]
        if xs:
            boxes.append([p.ref, *(round(v, 1) for v in (min(xs) - 0.6, min(ys) - 0.6, max(xs) + 0.6, max(ys) + 0.6))])
    items = {"emissions": {
        "sources": src, "c_board": c_b, "cable_m": cable, "one_cable": one, "worst": w, "supply": supply, **{k: [str(x) for x in ask.get(k) or []] for k in ("assumed", "left_out")},
        "limits": {k: {"name": n, "r": r, "steps": s} for k, (n, r, s) in LIMITS.items()},
        "board": {"name": pcb.stem.replace("_", " "), "ring": [[round(x, 2), round(y, 2)] for x, y in ring], "parts": boxes},
    }}  # fmt: skip
    page = project / views.DIR / f"{vid}.html"
    shutil.copyfile(Path(__file__).parents[1] / "env_core" / "assets" / "emissions.html", page)
    non_direct = [s for s in src if not s["direct"]]
    hand_checks: List[Dict[str, Any]] = []
    if non_direct:
        lead = max(non_direct, key=lambda s: s["share"] * s["volts"])
        # The same share by a second route: a board alone in space at 1 V has a known field at its face, and the track sits in it
        k = lead["share"]
        by_hand = _share_by_hand(g, lead, area)
        hand_checks.append({
            "what": f"Share of {lead['name']}'s voltage that drives the cables",
            "by_hand": round(by_hand * 1e3, 2),
            "solved": round(k * 1e3, 2),
            "unit": "mV per V",
            "how": "C′ l h / (4 A ε₀), from the field at the middle of a charged round plate",
        })
    return views.write_values(
        project, vid, items, uses=uses, made_by="solvers/emissions.py",
        method={"solver": "Fu and Hubing 2007, closed formulas", "analysis": "Radiated noise from cables and current loops, 30 MHz to 1 GHz, worst case", "mesh": "Tracks walked in 0.5 mm steps over the planes in the board file"},
        hand=hand_checks,
    )  # fmt: skip


def _share_by_hand(g: Any, s: Mapping[str, Any], area: float) -> float:
    """The same copper as one track of mean width: share = C' l h / (4 A eps0), from the charge at the middle of a round plate."""
    length = sum(math.dist(q[:2], q[2:4]) for q in s["lines"]) / 1e3
    track_term = 0.0
    if length > 1e-12:
        width = sum(math.dist(q[:2], q[2:4]) * q[4] for q in s["lines"]) / length / 1e6
        h = max(float(s["height_mm"]), 1e-3) / 1e3
        track_term = trace_cap(width, h) * length * h
    pad_term = sum(
        trace_cap(max(min(q[2:4]), 1e-3) / 1e3, max(q[5], 1e-3) / 1e3) * max(q[2:4]) * max(q[5], 1e-3) / 1e6
        for q in s["pads"]
    )
    return (track_term + pad_term) / (4 * max(area, 1e-9) * EPS0)


def _supply(project: Path, board: str) -> Dict[str, Any]:
    """Noise the converter sends back into its supply cable, from the circuit solver."""
    import tempfile

    from solvers.eda_kicad import run_live_ngspice_emi_suite

    d = yaml.safe_load((project / "system.yaml").read_text(encoding="utf-8")) or {}

    def look(x: Any) -> Optional[Dict[str, Any]]:
        if isinstance(x, dict):
            if x.get("pcb_name") == board and isinstance(x.get("ngspice"), dict):
                return x["ngspice"]
            x = list(x.values())
        return next((got for y in x if (got := look(y))), None) if isinstance(x, list) else None

    cfg = look(d)
    if not cfg:
        raise ValueError(f"system.yaml has no `ngspice` block for {board}")
    with tempfile.TemporaryDirectory() as tmp:
        got = run_live_ngspice_emi_suite({**cfg, "keep_spectrum": True}, Path(tmp), board_name=board)["cispr32_fft"]
    v_nom = float(cfg.get("v_bus_nom_v", 0.0) or 0.0)
    lbl = f"Noise on the {v_nom:g} V supply cable, dBµV" if v_nom > 0 else "Noise on the supply cable, dBµV"
    return {
        "lines": got["spectrum"],
        "room_qp": got["min_margin_below_class_b_qp_db"],
        "room_avg": got["min_margin_below_class_b_avg_db"],
        "volts": v_nom if v_nom > 0 else None,
        "label": lbl,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-emissions", description="Estimate a board's radio noise against consumer limits, as a workbench view.")
    ap.add_argument("project")
    ap.add_argument("view", help="the view's id, for views/<id>.yaml")
    a = ap.parse_args(argv)
    try:
        out = solve(Path(a.project), a.view)
    except (ValueError, OSError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1
    import json

    d = json.loads(out.read_text(encoding="utf-8"))
    for k, w in d["items"]["emissions"]["worst"].items():
        if w.get("room") is None or not math.isfinite(float(w["room"])):
            print(f"No in-band sources (30 MHz–1 GHz) for {LIMITS[k][0]}")
        else:
            print(f"{abs(w['room']):.0f} dB {'under' if w['room'] >= 0 else 'over'} {LIMITS[k][0]}: at most {w['level']} against {w['limit']} dBuV/m at {w['mhz']} MHz, from {w['id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
