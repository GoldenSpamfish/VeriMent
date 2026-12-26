"""What the parts on a board look like in 3D, and how much room they need.

A shape comes from the best source there is, and says which:

    kicad      KiCad's own model of the package (`env-pcb-models BOARD` fetches the ones a board uses)
    drawn      drawn here from the footprint and heights in data sheets
    estimate   drawn from the footprint, with a height that is only typical for its kind. Check it before you rely on it

Shapes are kept in the VeriMent home folder, so each is worked out once.

    env-pcb-models board.kicad_pcb
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from cad_adapters.kicad import board_check as bc, get_libraries as lib
from cad_adapters.kicad.sexpr import child_val, first_child, iter_children, parse_sexpr, tag_name

VERSION = 7  # raise it when shapes are drawn differently
BLACK, GREY, METAL, GOLD, WHITE, YELLOW, NATURAL, CLEAR, BRASS = (0.15, 0.15, 0.16), (0.42, 0.43, 0.45), (0.8, 0.8, 0.78), (0.86, 0.74, 0.49), (0.9, 0.89, 0.84), (0.93, 0.74, 0.13), (0.9, 0.88, 0.8), (0.75, 0.83, 0.88), (0.79, 0.66, 0.36)

# Heights over the board in mm, and where they come from
TALL = [
    (r"XT60PW", 8.1, "XT60 housing height"), (r"Micro-Fit.*_2x\d+.*Horizontal", 10.3, "Molex: 10.29 mm with the plug in"), (r"Micro-Fit.*_1x\d+.*Horizontal", 7.0, "Molex: 6.98 mm with the plug in"),
    (r"Fuseholder_Littelfuse_Nano2_15[47]", 4.24, "Littelfuse 154 series"), (r"Fuseholder_Clip-5x20mm_Keystone_35(17|18)", 8.7, "Keystone 3517"),
]
TYPICAL = [
    (r"Mini-Fit.*_2x\d+.*Horizontal", 13.0), (r"Mini-Fit.*_1x\d+.*Horizontal", 7.5), (r"Mini-Fit.*Vertical", 12.8), (r"Micro-Fit.*Vertical", 9.9), (r"JST_XH.*Vertical", 7.0), (r"JST_PH.*Vertical", 6.0), (r"JST.*Horizontal", 7.0),
    (r"USB_C", 3.3), (r"USB_Micro", 2.7), (r"RJ45", 13.5), (r"BarrelJack", 11.0), (r"TerminalBlock", 11.0), (r"PinHeader.*2\.54.*Vertical", 8.6), (r"PinHeader.*Horizontal", 2.6), (r"PinSocket.*2\.54.*Vertical", 8.5), (r"Screw_Terminal", 11.0),
    (r"(R|C|L)_0201", 0.35), (r"(R|C|L|LED|D)_0402", 0.5), (r"(R|LED)_0603", 0.5), (r"C_0603|L_0603", 0.9), (r"R_0805|R_1206|R_1210|R_2010|R_2512", 0.65), (r"C_0805|L_0805", 1.35), (r"C_1206|C_1210|L_1206|L_1210", 2.0), (r"C_18|C_22", 2.6), (r"LED_", 1.0),
    (r"SOT-23|SOT-323|SOT-363|SC-70|TSOT", 1.2), (r"SOT-223", 1.8), (r"SOT-89", 1.6), (r"TO-252|DPAK", 2.4), (r"TO-263|D2PAK", 4.6), (r"TO-220.*Vertical", 19.0), (r"TO-92", 5.2), (r"SOD-\d", 1.1), (r"D_SM[ABC]", 2.4),
    (r"[HMTLSV]*SSOP|MSOP", 1.2), (r"[HV]*SO(IC|P)?-\d|SOIC", 1.75), (r"QFN|DFN|WSON|SON-|LGA", 1.0), (r"[LTV]*QFP", 1.6), (r"BGA|WLCSP|CSP", 1.2), (r"ESP32|WROOM|RF_Module", 3.2), (r"Crystal.*SMD|Oscillator", 1.0), (r"Crystal_HC49", 4.5), (r"DIP-", 4.6), (r"Relay", 15.0), (r"Fuse_", 1.0), (r"Fuseholder", 8.0), (r"SW_", 4.3), (r"Potentiometer", 9.0),
]
# How far a mated plug reaches past the housing, and the straight run its wires want before they bend. Rules of thumb: a view can set its own
PLUGS = [(r"XT60|XT90", 16.0, 25.0), (r"XT30", 14.0, 20.0), (r"Mini-Fit", 14.0, 20.0), (r"Micro-Fit", 11.0, 15.0), (r"JST_(XH|VH|EH)", 4.0, 12.0), (r"JST", 3.0, 10.0), (r"USB", 24.0, 25.0), (r"RJ45", 22.0, 25.0), (r"BarrelJack", 25.0, 25.0), (r"TerminalBlock|Screw_Terminal", 0.0, 15.0), (r"Pin(Header|Socket)", 14.0, 12.0)]
KINDS = [("connector", r"^Connector|^TerminalBlock|USB|XT\d\d"), ("ic", r"^Package_|^RF_Module|^Sensor|^Converter|^Regulator|^Display"), ("capacitor", r"^Capacitor"), ("resistor", r"^Resistor"), ("inductor", r"^Inductor|^Ferrite|^Transformer"), ("diode", r"^Diode|^LED"), ("fuse", r"^Fuse"), ("hole", r"^MountingHole"), ("mark", r"^Fiducial|^TestPoint|^NetTie|^Jumper")]


def kind_of(fp: str) -> str:
    return next((k for k, p in KINDS if re.search(p, fp)), "other")


def home() -> Path:
    return Path(os.environ.get("VERIMENT_PARTS3D") or lib.home().parent / "parts3d")


# --- What a footprint says about itself ---------------------------------------------------------


class Print:
    """A footprint around its own origin, x right and y up, as its 3D model is drawn."""

    def __init__(self, node: Any) -> None:
        self.name = str(node[1])
        up = 1.0 if str(child_val(node, "layer", "F.Cu")) == "B.Cu" else -1.0  # a part on the back is kept mirrored in the file
        fa = first_child(node, "at") or []
        turned = float(fa[3]) if len(fa) > 3 and isinstance(fa[3], (int, float)) else 0.0  # pads carry the part's own turn too
        self.pads: List[Dict[str, Any]] = []
        self.box: Dict[str, List[float]] = {}
        self.models: List[Dict[str, Any]] = []
        for q in node[1:]:
            t = tag_name(q)
            if t == "pad":
                at, sz, d = first_child(q, "at"), first_child(q, "size"), first_child(q, "drill")
                nums = [float(z) for z in (d or [])[1:] if isinstance(z, (int, float))]
                self.pads.append({"n": str(q[1]), "kind": str(q[2]), "shape": str(q[3]), "x": float(at[1]), "y": up * float(at[2]), "a": 0.0 if len(at) < 4 or not isinstance(at[3], (int, float)) else round(float(at[3]) - turned, 3), "w": float(sz[1]), "h": float(sz[2]), "drill": min(nums) if nums else 0.0})
            elif t and t.startswith("fp_") and t != "fp_text":
                ly = {"F.Courtyard": "CrtYd", "F.CrtYd": "CrtYd", "F.Fab": "Fab", "B.Courtyard": "CrtYd", "B.CrtYd": "CrtYd", "B.Fab": "Fab"}.get(str(child_val(q, "layer", "")))
                if ly:
                    ps = bc._pts(q) if t == "fp_poly" else [bc._pt(q, k) for k in ("start", "end") if first_child(q, k)]
                    if t == "fp_circle":
                        c, e = bc._pt(q, "center"), bc._pt(q, "end")
                        r = math.dist(c, e)
                        ps = [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
                    b = self.box.setdefault(ly, [1e9, 1e9, -1e9, -1e9])
                    for x, y in ps:
                        b[0], b[1], b[2], b[3] = min(b[0], x), min(b[1], up * y), max(b[2], x), max(b[3], up * y)
            elif t == "model":
                get = lambda k, d: [float(v) for v in (first_child(first_child(q, k) or [None], "xyz") or [None, d, d, d])[1:4]]  # noqa: E731,B023
                self.models.append({"path": str(q[1]), "offset": get("offset", 0), "scale": get("scale", 1), "rotate": get("rotate", 0), "hide": any(str(z) == "hide" for z in q[2:] if not isinstance(z, list)) or str(child_val(q, "hide", "no")) == "yes"})
        if not self.box.get("Fab"):
            c = self.box.get("CrtYd")
            if c:
                self.box["Fab"] = [c[0] + 0.25, c[1] + 0.25, c[2] - 0.25, c[3] - 0.25]
            elif self.pads:
                self.box["Fab"] = [min(p["x"] - p["w"] / 2 for p in self.pads), min(p["y"] - p["h"] / 2 for p in self.pads), max(p["x"] + p["w"] / 2 for p in self.pads), max(p["y"] + p["h"] / 2 for p in self.pads)]

    @property
    def body(self) -> List[float]:
        return self.box.get("Fab") or [-0.5, -0.5, 0.5, 0.5]

    def key(self) -> str:
        return hashlib.sha256(json.dumps([VERSION, self.name, self.pads, self.box], sort_keys=True).encode()).hexdigest()[:16]


def height_of(name: str) -> Tuple[float, str, str]:
    """Height, its source, and in words where it comes from."""
    m = re.search(r"CP_(?:Elec|Radial).*?_?(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)", name) if "CP_Elec" in name else None
    if m:
        return float(m[2]), "drawn", "From the package name"
    for p, h, why in TALL:
        if re.search(p, name):
            return h, "drawn", why
    m = re.search(r"(?:^|[_-])H(\d+(?:\.\d+)?)mm", name)
    if m:
        return float(m[1]), "drawn", "From the package name"
    return next(((h, "estimate", "Typical for this kind of package") for p, h in TYPICAL if re.search(p, name)), (2.0, "estimate", "A guess: nothing is known about this package"))


def mating(p: Print) -> Optional[Dict[str, Any]]:
    """Which way the plug comes out: a unit direction in the footprint's frame, and the room it needs."""
    if kind_of(p.name) != "connector":
        return None
    reach = next(((a, b) for q, a, b in PLUGS if re.search(q, p.name)), (10.0, 15.0))
    if "Horizontal" not in p.name and not re.search(r"USB|RJ45|BarrelJack|XT\d\dPW", p.name):
        return {"dir": [0, 0, 1], "plug": reach[0], "wire": reach[1]}
    b = p.body
    c = p.box.get("CrtYd") or b
    xs, ys = [q["x"] for q in p.pads if q["n"]] or [0], [q["y"] for q in p.pads if q["n"]] or [0]
    out = {(-1, 0, 0): min(xs) - c[0], (1, 0, 0): c[2] - max(xs), (0, -1, 0): min(ys) - c[1], (0, 1, 0): c[3] - max(ys)}
    return {"dir": list(max(out, key=lambda k: out[k])), "plug": reach[0], "wire": reach[1]}


# --- Drawing a part from its footprint ----------------------------------------------------------
# A shape is a list of solids: ("box", x0, y0, z0, x1, y1, z1, color), ("cyl", x, y, z, dx, dy, dz, r, color) or ("poly", points, z0, z1, color)


def draw(p: Print) -> List[Tuple[Any, ...]]:
    h, _, _ = height_of(p.name)
    x0, y0, x1, y1 = p.body
    w, d = x1 - x0, y1 - y0
    k = kind_of(p.name)
    smd = [q for q in p.pads if q["kind"] == "smd" and q["n"]]
    tht = [q for q in p.pads if q["kind"] == "thru_hole" and q["n"]]
    out: List[Tuple[Any, ...]] = []
    if k in ("hole", "mark") or w <= 0 or d <= 0:
        return out
    if k == "connector" and tht:
        return _connector(p, h)
    if "Clip-5x20" in p.name and tht:
        cx = [q["x"] for q in tht]
        a, b, y = min(cx), max(cx), sum(q["y"] for q in tht) / len(tht)
        z = h - 3.2  # the fuse sits near the top of its clips
        for lo, hi in ((x0, x0 + 6.25), (x1 - 6.25, x1)):
            out += [("box", lo, y - 3.0, 0, hi, y + 3.0, 0.5, BRASS), ("box", lo, y - 3.2, 0, hi, y - 2.65, h, BRASS), ("box", lo, y + 2.65, 0, hi, y + 3.2, h, BRASS)]
        mid = (a + b) / 2
        out += [("cyl", mid - 5.2, y, z, 10.4, 0, 0, 2.35, CLEAR), ("cyl", mid - 10, y, z, 4.8, 0, 0, 2.6, METAL), ("cyl", mid + 5.2, y, z, 4.8, 0, 0, 2.6, METAL)]
        return out + [("cyl", q["x"], q["y"], -2.8, 0, 0, 2.8, min(0.75, q["drill"] / 2 * 0.9 or 0.5), BRASS) for q in tht]
    if "CP_Elec" in p.name or ("CP_Radial" in p.name):
        r = min(w, d) / 2
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        base = min(1.6, h * 0.2)
        return [("box", x0, y0, 0, x1, y1, base, BLACK), ("cyl", cx, cy, base, 0, 0, h - base, r * 0.97, METAL)]
    small = k in ("resistor", "capacitor", "inductor", "diode") and len(smd) == 2
    if small and re.search(r"_(0201|0402|0603|0805|1206|1210|1806|1812|2010|2220|2512)_", p.name):
        across = abs(smd[0]["x"] - smd[1]["x"]) >= abs(smd[0]["y"] - smd[1]["y"])
        cap = 0.18 * (w if across else d)
        tone = {"resistor": BLACK, "capacitor": (0.66, 0.55, 0.42)}.get(k, WHITE if "LED" in p.name else GREY)
        if across:
            return [("box", x0 + cap, y0, 0.02, x1 - cap, y1, h, tone), ("box", x0, y0, 0, x0 + cap, y1, h, METAL), ("box", x1 - cap, y0, 0, x1, y1, h, METAL)]
        return [("box", x0, y0 + cap, 0.02, x1, y1 - cap, h, tone), ("box", x0, y0, 0, x1, y0 + cap, h, METAL), ("box", x0, y1 - cap, 0, x1, y1, h, METAL)]
    tone = BLACK if k in ("ic", "diode", "inductor", "fuse", "resistor") else GREY
    flat = bool(re.search(r"QFN|DFN|SON|LGA|BGA|CSP|Module", p.name))
    lift = 0.02 if flat or not smd else min(0.1, h * 0.1)
    out.append(("box", x0, y0, lift, x1, y1, h, tone))
    for q in smd:  # a lead from the body to its pad
        a = math.radians(q["a"])
        hw, hh = (q["w"], q["h"]) if abs(math.cos(a)) > 0.7 else (q["h"], q["w"])
        if x0 < q["x"] - hw / 2 and q["x"] + hw / 2 < x1 and y0 < q["y"] - hh / 2 and q["y"] + hh / 2 < y1:
            continue
        side = max((x0 - q["x"], 0), (q["x"] - x1, 1), (y0 - q["y"], 2), (q["y"] - y1, 3))[1]
        t, z = min(0.2, h * 0.15), h * 0.45
        lw = (hh if side < 2 else hw) * 0.68
        if side < 2:
            inn, tip = (x0, max(q["x"] - hw * 0.3, q["x"] - 1.0)) if side == 0 else (x1, min(q["x"] + hw * 0.3, q["x"] + 1.0))
            s = -1 if side == 0 else 1
            knee = inn + s * max(0.12, abs(tip - inn) * 0.35)
            out += [("box", min(inn, knee), q["y"] - lw / 2, z, max(inn, knee), q["y"] + lw / 2, z + t, METAL), ("box", min(knee, knee + s * t), q["y"] - lw / 2, 0, max(knee, knee + s * t), q["y"] + lw / 2, z + t, METAL), ("box", min(knee, tip), q["y"] - lw / 2, 0, max(knee, tip), q["y"] + lw / 2, t, METAL)]
        else:
            inn, tip = (y0, q["y"] - hh * 0.3) if side == 2 else (y1, q["y"] + hh * 0.3)
            s = -1 if side == 2 else 1
            knee = inn + s * max(0.12, abs(tip - inn) * 0.35)
            out += [("box", q["x"] - lw / 2, min(inn, knee), z, q["x"] + lw / 2, max(inn, knee), z + t, METAL), ("box", q["x"] - lw / 2, min(knee, knee + s * t), 0, q["x"] + lw / 2, max(knee, knee + s * t), z + t, METAL), ("box", q["x"] - lw / 2, min(knee, tip), 0, q["x"] + lw / 2, max(knee, tip), t, METAL)]
    out += [("cyl", q["x"], q["y"], -2.8, 0, 0, 2.8 + lift + 0.05, max(0.2, q["drill"] / 2 * 0.75), METAL) for q in tht if q["drill"]]
    if k == "ic" and w > 2 and d > 2:  # the dot at pin 1
        one = next((q for q in p.pads if q["n"] == "1"), None)
        if one:
            r = min(w, d) * 0.06
            cx, cy = min(max(one["x"], x0 + 3 * r), x1 - 3 * r), min(max(one["y"], y0 + 3 * r), y1 - 3 * r)
            out.append(("cyl", cx, cy, h, 0, 0, 0.01, r, WHITE))
    return out


def _connector(p: Print, h: float) -> List[Tuple[Any, ...]]:
    """A housing that is open where the plug goes in, with its contacts inside."""
    x0, y0, x1, y1 = p.body
    tht = [q for q in p.pads if q["kind"] == "thru_hole" and q["n"]]
    m = mating(p) or {"dir": [0, 0, 1]}
    tone = YELLOW if "XT" in p.name and "AMASS" in p.name else NATURAL if re.search(r"Mini-Fit|JST", p.name) else BLACK
    metal = GOLD if "AMASS" in p.name else METAL
    t = min(1.1, 0.12 * min(x1 - x0, y1 - y0, h))
    out: List[Tuple[Any, ...]] = []
    pin = lambda q: max(0.25, min(q["drill"] / 2 * 0.8, 1.35))  # noqa: E731
    if m["dir"][2]:
        floor = min(2.5, h * 0.25)
        if "PinHeader" in p.name:
            out = [("box", x0, y0, 0, x1, y1, 2.54, tone)] + [("box", q["x"] - 0.32, q["y"] - 0.32, -2.8, q["x"] + 0.32, q["y"] + 0.32, h, GOLD) for q in tht]
            return out
        out = [("box", x0, y0, 0, x1, y1, floor, tone), ("box", x0, y0, floor, x0 + t, y1, h, tone), ("box", x1 - t, y0, floor, x1, y1, h, tone), ("box", x0 + t, y0, floor, x1 - t, y0 + t, h, tone), ("box", x0 + t, y1 - t, floor, x1 - t, y1, h, tone)]
        return out + [("cyl", q["x"], q["y"], -2.8, 0, 0, h * 0.8 + 2.8, pin(q), metal) for q in tht]
    # Lying down. Work in a frame where the plug comes out along +u, and v runs along the housing
    ux, uy = m["dir"][0], m["dir"][1]
    to = lambda u, v: (u * ux - v * uy, u * uy + v * ux)  # noqa: E731
    back = lambda x, y: (x * ux + y * uy, -x * uy + y * ux)  # noqa: E731
    (ua, va), (ub, vb) = back(x0, y0), back(x1, y1)
    u0, u1, v0, v1 = min(ua, ub), max(ua, ub), min(va, vb), max(va, vb)

    def box(a: float, b: float, z: float, c: float, e: float, f: float, tone: Any) -> None:
        (ax, ay), (cx, cy) = to(a, b), to(c, e)
        out.append(("box", min(ax, cx), min(ay, cy), z, max(ax, cx), max(ay, cy), f, tone))

    if "XT" in p.name and "AMASS" in p.name:  # chamfered on one side, so it only goes in one way
        c = 0.28 * h
        wall = u0 + 0.35 * (u1 - u0)
        box(u0, v0, 0, wall, v1, h, tone)
        for z, f in ((0, t), (h - t, h)):
            box(wall, v0 + (c if z else 0), z, u1, v1, f, tone)
        box(wall, v1 - t, t, u1, v1, h - t, tone)
        box(wall, v0, t, u1, v0 + t, h - c, tone)
    else:
        wall = u0 + 0.3 * (u1 - u0)
        latch = 0.0 if not re.search(r"-Fit", p.name) else min(1.4, 0.13 * h)
        top = h - latch
        box(u0, v0, 0, wall, v1, top, tone)
        for z, f in ((0, t), (top - t, top)):
            box(wall, v0, z, u1, v1, f, tone)
        for a, b in ((v0, v0 + t), (v1 - t, v1)):
            box(wall, a, t, u1, b, top - t, tone)
        if latch:
            c = (v0 + v1) / 2
            box(u1 - 0.55 * (u1 - u0), c - 1.0, top, u1 - 0.2 * (u1 - u0), c + 1.0, h, tone)
    spots = [(q, *back(q["x"], q["y"])) for q in tht]
    rows = sorted({round(u, 1) for _, u, _ in spots}, reverse=True)
    for q, u, v in spots:
        z = h * 0.5 if len(rows) == 1 else (h - (1.2 if "-Fit" in p.name else 0)) * (rows.index(round(u, 1)) + 0.5) / len(rows)
        r = pin(q)
        (ax, ay), L = to(u, v), u1 - 1.0 - u
        out.append(("cyl", ax, ay, -2.8, 0, 0, z + 2.8, r, metal))
        if L > 0:
            out.append(("cyl", ax, ay, z, L * ux, L * uy, 0, r, metal))
    return out


def solids_mesh(solids: Sequence[Tuple[Any, ...]]) -> Dict[str, Any]:
    pos: List[Tuple[float, float, float]] = []
    tri: List[Tuple[int, int, int]] = []
    tone: List[int] = []
    pal: List[Tuple[float, float, float]] = []

    def face(ix: Sequence[int], c: int) -> None:
        for i in range(1, len(ix) - 1):
            tri.append((ix[0], ix[i], ix[i + 1]))
            tone.append(c)

    for s in solids:
        c = tuple(s[-1])
        if c not in pal:
            pal.append(c)
        ci, n0 = pal.index(c), len(pos)
        if s[0] == "box":
            a, b, z, d, e, f = s[1:7]
            pos += [(a, b, z), (d, b, z), (d, e, z), (a, e, z), (a, b, f), (d, b, f), (d, e, f), (a, e, f)]
            for q in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
                face([n0 + i for i in q], ci)
        else:
            x, y, z, dx, dy, dz, r = s[1:8]
            L = math.sqrt(dx * dx + dy * dy + dz * dz)
            ax = (dx / L, dy / L, dz / L)
            p = (0.0, 0.0, 1.0) if abs(ax[2]) < 0.9 else (1.0, 0.0, 0.0)
            u = (ax[1] * p[2] - ax[2] * p[1], ax[2] * p[0] - ax[0] * p[2], ax[0] * p[1] - ax[1] * p[0])
            ul = math.sqrt(sum(q * q for q in u))
            u = tuple(q / ul for q in u)
            v = (ax[1] * u[2] - ax[2] * u[1], ax[2] * u[0] - ax[0] * u[2], ax[0] * u[1] - ax[1] * u[0])
            n = 20 if r > 1.5 else 12 if r > 0.4 else 8
            for e in (0, 1):
                for i in range(n):
                    a = 2 * math.pi * i / n
                    pos.append(tuple((x, y, z)[k] + e * (dx, dy, dz)[k] + r * (math.cos(a) * u[k] + math.sin(a) * v[k]) for k in range(3)))
            face([n0 + n - 1 - i for i in range(n)], ci)
            face([n0 + n + i for i in range(n)], ci)
            for i in range(n):
                j = (i + 1) % n
                face([n0 + i, n0 + j, n0 + n + j, n0 + n + i], ci)
    return _packed(pos, tri, tone, pal)


def _packed(pos: Any, tri: Any, tone: Any, pal: Any) -> Dict[str, Any]:
    lo = [min((p[k] for p in pos), default=0.0) for k in range(3)]
    hi = [max((p[k] for p in pos), default=0.0) for k in range(3)]
    return {"pos": [round(v, 4) for p in pos for v in p], "tri": [int(i) for t in tri for i in t], "tone": [int(t) for t in tone], "palette": [[round(v, 3) for v in c] for c in pal], "box": [*map(lambda v: round(v, 4), lo), *map(lambda v: round(v, 4), hi)]}


# --- KiCad's own models -------------------------------------------------------------------------


def model_file(path: str) -> Optional[Path]:
    """The STEP file a footprint names, wherever it is on this computer."""
    tail = re.sub(r"^\$\{[^}]+\}[/\\]?", "", path).replace("\\", "/")
    names = [re.sub(r"\.(wrl|stp|step)$", e, tail, flags=re.I) for e in (".step", ".stp")]
    roots = [Path(v) for k, v in os.environ.items() if re.fullmatch(r"KICAD\d*_3DMODEL_DIR", k)] + [lib.home() / "3dmodels"]
    from cad_adapters.kicad.libraries import find_kicad_share

    share = find_kicad_share()
    if share:
        roots.append(Path(share) / "3dmodels")
    for n in names:
        if Path(n).is_absolute() and Path(n).is_file():
            return Path(n)
        for r in roots:
            f = r / n
            if ".." not in n.split("/") and f.is_file():
                return f
    return None


def step_mesh(f: Path, careful: bool = False) -> Dict[str, Any]:
    """Triangles with the model's own colors. Runs in a program of its own (`_mesh_apart`): the mesher keeps one state per process."""
    import gmsh

    gmsh.initialize(interruptible=False)
    try:
        for k, v in (("General.Terminal", 0), ("Mesh.Algorithm", 5 if careful else 3), ("Mesh.MeshSizeFromCurvature", 8 if careful else 12), ("Mesh.MeshSizeExtendFromBoundary", 0), ("Mesh.MeshSizeFromPoints", 0), ("Mesh.MeshSizeMax", 1e3)):
            gmsh.option.setNumber(k, v)
        gmsh.model.occ.importShapes(str(f), highestDimOnly=False)
        gmsh.model.occ.synchronize()
        b = gmsh.model.getBoundingBox(-1, -1)
        gmsh.option.setNumber("Mesh.MeshSizeMin", max(b[3] - b[0], b[4] - b[1], 0.1) / (7 if careful else 14))
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        at = {int(t): i for i, t in enumerate(tags)}
        pos = [tuple(xyz[3 * i:3 * i + 3]) for i in range(len(tags))]
        tri, tone, pal = [], [], []
        for _, s in gmsh.model.getEntities(2):
            r, g, bl, a = gmsh.model.getColor(2, s)
            c = (r / 255, g / 255, bl / 255) if a else GREY
            if c not in pal:
                pal.append(c)
            for ty, _, nodes in zip(*gmsh.model.mesh.getElements(2, s)):
                if ty == 2:
                    ix = [at[int(n)] for n in nodes]
                    for i in range(0, len(ix), 3):
                        tri.append(tuple(ix[i:i + 3]))
                        tone.append(pal.index(c))
        return _packed(pos, tri, tone, pal)
    finally:
        gmsh.finalize()


def _mesh_apart(files: Sequence[Tuple[Path, Path]]) -> None:
    """Mesh each file and save the result. One bad file costs only itself."""
    todo, how = list(files), "--mesh"
    while todo:
        r = subprocess.run([sys.executable, "-m", "cad_adapters.kicad.parts3d", how], input=json.dumps([[str(a), str(b)] for a, b in todo]), capture_output=True, text=True, timeout=600, cwd=Path(__file__).resolve().parents[2])
        left = [t for t in todo if not t[1].is_file()]
        if not left:
            return
        if how == "--mesh":  # the quick way crashes on some shapes
            todo, how = left, "--mesh-careful"
            continue
        left[0][1].write_text(json.dumps({"error": (r.stderr or "no shape").strip()[-300:]}), encoding="utf-8")
        todo = left[1:]


def _kept(f: Path) -> Optional[Dict[str, Any]]:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return None if "error" in d or not d.get("tri") else d
    except (OSError, ValueError):
        return None


def footprints(pcb: Path) -> List[Tuple[Any, Print]]:
    tree = parse_sexpr(Path(pcb).read_text(encoding="utf-8"), coerce_numbers=True)
    return [(g, Print(g)) for g in iter_children(tree, "footprint")]


def shapes(prints: Iterable[Print]) -> Dict[str, Dict[str, Any]]:
    """A shape for every footprint name: triangles, where it comes from, and its height over the board."""
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    kinds: Dict[str, Print] = {}
    for p in prints:
        kinds.setdefault(p.name, p)
    todo, found = [], {}
    for name, p in kinds.items():
        m = next((m for m in p.models if not m["hide"]), None)
        f = model_file(m["path"]) if m else None
        if f:
            keep = folder / (hashlib.sha256(f"{VERSION}/{f}/{f.stat().st_size}/{f.stat().st_mtime_ns}".encode()).hexdigest()[:16] + ".json")
            found[name] = (f, keep, m)
            if not keep.is_file():
                todo.append((f, keep))
    if todo:
        _mesh_apart(todo)
    out: Dict[str, Dict[str, Any]] = {}
    for name, p in kinds.items():
        if name in found:
            f, keep, m = found[name]
            d = _kept(keep)
            if d:
                d = _placed(d, m)
                out[name] = {**d, "source": "kicad", "why": "KiCad's model", "file": str(f), "model": m, "height": round(max(d["box"][5], 0.0), 2)}
                continue
        solids = draw(p)
        if not solids:
            out[name] = {"source": "none", "why": "", "height": 0.0, "tri": []}
            continue
        h, src, why = height_of(p.name)
        out[name] = {**solids_mesh(solids), "source": src, "why": why, "solids": solids, "height": round(h, 2)}
    return out


def spin(m: Dict[str, Any]) -> List[List[float]]:
    """The 3 × 4 matrix a footprint asks for around its model."""
    a, b, c = (math.radians(-v) for v in m["rotate"])
    rx = [[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]]
    ry = [[math.cos(b), 0, math.sin(b)], [0, 1, 0], [-math.sin(b), 0, math.cos(b)]]
    rz = [[math.cos(c), -math.sin(c), 0], [math.sin(c), math.cos(c), 0], [0, 0, 1]]
    mul = lambda p, q: [[sum(p[i][k] * q[k][j] for k in range(3)) for j in range(3)] for i in range(3)]  # noqa: E731
    r = mul(rz, mul(ry, rx))
    return [[r[i][j] * m["scale"][j] for j in range(3)] + [m["offset"][i]] for i in range(3)]


def _placed(d: Dict[str, Any], m: Dict[str, Any]) -> Dict[str, Any]:
    t = spin(m)
    if t == [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]] or all(abs(t[i][j] - (i == j)) < 1e-9 for i in range(3) for j in range(4)):
        return d
    p = d["pos"]
    pos = [tuple(sum(t[r][c] * p[i + c] for c in range(3)) + t[r][3] for r in range(3)) for i in range(0, len(p), 3)]
    return _packed(pos, [tuple(d["tri"][i:i + 3]) for i in range(0, len(d["tri"]), 3)], d["tone"], d["palette"])


# --- Fetching -----------------------------------------------------------------------------------

URL = f"{lib.BASE}/kicad-packages3d/kicad-packages3d_{{ver}}_all.deb"
SHA256 = "c89ca48e59a6835397e55d2e5859632398ccb8b71fc187933c6f04aba55cb0e9"


def wanted(prints: Iterable[Print]) -> List[str]:
    """Models these footprints name that aren't here, and that the library may have."""
    f = lib.home() / "3dmodels" / "NOT_IN_LIBRARY.txt"
    absent = set(f.read_text(encoding="utf-8").split("\n")) if f.is_file() else set()
    names = {re.sub(r"\.(wrl|stp)$", ".step", re.sub(r"^\$\{[^}]+\}[/\\]?", "", m["path"]).replace("\\", "/"), flags=re.I) for p in prints for m in p.models if not m["hide"] and not model_file(m["path"])}
    return sorted(names - absent)


def fetch(names: Sequence[str]) -> Dict[str, List[str]]:
    """Fetch the named models. They come in one package of 280 MB, which isn't kept."""
    import shutil
    import urllib.request

    if not shutil.which("dpkg-deb"):
        raise RuntimeError("Fetching models needs Debian or Ubuntu. Elsewhere, install KiCad with its 3D models")
    into = lib.home() / "3dmodels"
    into.mkdir(parents=True, exist_ok=True)
    absent = into / "NOT_IN_LIBRARY.txt"
    known = set(absent.read_text(encoding="utf-8").split("\n")) if absent.is_file() else set()
    want = sorted({n for n in names if n not in known and re.fullmatch(r"[\w.+,()=-]+\.3dshapes/[\w.+,()=-]+\.step", n) and not (into / n).is_file()})
    if want:
        with tempfile.TemporaryDirectory(dir=into.parent) as tmp:
            deb = Path(tmp) / "models.deb"
            h = hashlib.sha256()
            with urllib.request.urlopen(URL.format(ver=lib.KNOWN), timeout=120) as r, deb.open("wb") as f:  # noqa: S310 - fixed address
                while chunk := r.read(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
            if h.hexdigest() != SHA256:
                raise RuntimeError("The model package isn't the file it should be, so it wasn't used")
            lst = Path(tmp) / "list"
            lst.write_text("".join(f"./usr/share/kicad/3dmodels/{n}\n" for n in want), encoding="utf-8")
            with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(deb)], stdout=subprocess.PIPE) as a:
                subprocess.run(["tar", "-xf", "-", "-C", tmp, "-T", str(lst)], stdin=a.stdout, capture_output=True, check=False)  # says so when some aren't there
            for n in want:
                f = Path(tmp) / "usr/share/kicad/3dmodels" / n
                if f.is_file():
                    (into / n).parent.mkdir(exist_ok=True)
                    f.replace(into / n)
        absent.write_text("\n".join(sorted(known | {n for n in want if not (into / n).is_file()})), encoding="utf-8")
    return {"here": [n for n in names if (into / n).is_file()], "missing": [n for n in names if not (into / n).is_file()]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (["--mesh"], ["--mesh-careful"]):
        for a, b in json.load(sys.stdin):
            Path(b).write_text(json.dumps(step_mesh(Path(a), argv[0] != "--mesh")), encoding="utf-8")
        return 0
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-models", description="Fetch KiCad's 3D models of the parts on a board (280 MB to download, only what is used is kept).")
    ap.add_argument("board", type=Path)
    a = ap.parse_args(argv)
    try:
        prints = [p for _, p in footprints(a.board)]
        want = wanted(prints)
        if want:
            fetch(want)
        got = shapes(prints)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    count = {k: sorted({n.split(":")[-1] for n, s in got.items() if s["source"] == k}) for k in ("kicad", "drawn", "estimate")}
    print(f"{len(count['kicad'])} packages have KiCad's own model, {len(count['drawn'])} are drawn from data sheet heights.")
    if count["estimate"]:
        print("Only a typical height, so check these: " + ", ".join(count["estimate"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
