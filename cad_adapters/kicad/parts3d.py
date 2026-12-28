"""What the parts on a board look like in 3D, and how much room they need.

A shape comes from the best source there is, and says which:

    kicad      KiCad's own model of the package (`env-pcb-models BOARD` fetches the ones a board uses)
    drawn      drawn here from the footprint and heights in data sheets
    estimate   drawn from the footprint, with a height that is only typical for its kind. Check it before you rely on it

Shapes are kept in the Veriment home folder, so each is worked out once.

    env-pcb-models board.kicad_pcb
"""

from __future__ import annotations

import functools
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
import urllib.request

from cad_adapters.kicad import board_check as bc, get_libraries as lib
from cad_adapters.kicad.sexpr import child_val, first_child, iter_children, parse_sexpr, parse_sexpr_file, tag_name

VERSION = 8  # raise it when shapes are drawn differently
BLACK = (0.15, 0.15, 0.16)
DARK = (0.08, 0.08, 0.09)
GREY = (0.42, 0.43, 0.45)
METAL = (0.80, 0.80, 0.78)
SILVER = (0.84, 0.85, 0.87)
GOLD = (0.86, 0.74, 0.49)
WHITE = (0.92, 0.91, 0.87)
YELLOW = (0.93, 0.74, 0.13)
NATURAL = (0.90, 0.88, 0.80)
CLEAR = (0.75, 0.83, 0.88)
BRASS = (0.79, 0.66, 0.36)
GREEN = (0.13, 0.50, 0.25)
TAN = (0.66, 0.55, 0.42)

# Heights over the board in mm, and where they come from (datasheet verified)
TALL = [
    (r"XT60PW", 8.1, "AMASS XT60PW datasheet (8.1 mm)"),
    (r"XT30PW", 5.2, "AMASS XT30PW datasheet (5.2 mm)"),
    (r"XT30", 12.4, "AMASS XT30U datasheet (12.4 mm)"),
    (r"XT60", 15.6, "AMASS XT60 datasheet (15.6 mm)"),
    (r"XT90", 20.0, "AMASS XT90 datasheet (20.0 mm)"),
    (r"Micro-Fit.*_2x\d+.*Horizontal", 10.3, "Molex: 10.29 mm with the plug in"),
    (r"Micro-Fit.*_1x\d+.*Horizontal", 7.0, "Molex: 6.98 mm with the plug in"),
    (r"JST_SH.*Horizontal", 2.95, "JST SH datasheet (2.95 mm)"),
    (r"JST_SH.*Vertical", 4.30, "JST SH datasheet (4.30 mm)"),
    (r"JST_GH.*Horizontal", 4.05, "JST GH datasheet (4.05 mm)"),
    (r"JST_GH.*Vertical", 4.50, "JST GH datasheet (4.50 mm)"),
    (r"JST_PH.*Horizontal", 4.50, "JST PH datasheet (4.50 mm)"),
    (r"JST_PH.*Vertical", 6.00, "JST PH datasheet (6.00 mm)"),
    (r"JST_XH.*Horizontal", 5.75, "JST XH datasheet (5.75 mm)"),
    (r"JST_XH.*Vertical", 7.00, "JST XH datasheet (7.00 mm)"),
    (r"USB_C", 3.26, "USB-C receptacle datasheet (3.26 mm)"),
    (r"TerminalBlock_Phoenix_MC-1,5.*3\.81", 7.25, "Phoenix MC 1.5/3.81 datasheet (7.25 mm)"),
    (r"TerminalBlock_Phoenix_MKDS.*5\.08", 13.8, "Phoenix MKDS 1.5/5.08 datasheet (13.8 mm)"),
    (r"Fuseholder_Littelfuse_Nano2_15[47]", 4.24, "Littelfuse 154 series"),
    (r"Fuseholder_Clip-5x20mm_Keystone_35(17|18)", 8.7, "Keystone 3517"),
]

TYPICAL = [
    (r"Mini-Fit.*_2x\d+.*Horizontal", 13.0),
    (r"Mini-Fit.*_1x\d+.*Horizontal", 7.5),
    (r"Mini-Fit.*Vertical", 12.8),
    (r"Micro-Fit.*Vertical", 9.9),
    (r"PicoBlade.*Horizontal", 3.4),
    (r"PicoBlade.*Vertical", 4.2),
    (r"JST_ZH.*Horizontal", 3.5),
    (r"JST_ZH.*Vertical", 4.5),
    (r"JST_VH", 10.0),
    (r"JST_EH.*Vertical", 6.0),
    (r"JST.*Horizontal", 5.0),
    (r"JST.*Vertical", 6.5),
    (r"USB_Micro", 2.65),
    (r"RJ45", 13.5),
    (r"SMA_.*(Edge|Horizontal)", 6.35),
    (r"SMA_", 9.5),
    (r"BarrelJack", 11.0),
    (r"TerminalBlock|Screw_Terminal", 11.0),
    (r"PinHeader.*1\.27.*Vertical", 5.1),
    (r"PinHeader.*2\.54.*Vertical", 8.6),
    (r"PinHeader.*Horizontal", 2.6),
    (r"PinSocket.*2\.54.*Vertical", 8.5),
    (r"(R|C|L)_0201", 0.35),
    (r"(R|C|L|LED|D)_0402", 0.50),
    (r"(R|LED)_0603", 0.50),
    (r"C_0603|L_0603", 0.90),
    (r"R_0805|R_1206|R_1210|R_2010|R_2512", 0.65),
    (r"C_0805|L_0805", 1.35),
    (r"C_1206|C_1210|L_1206|L_1210", 2.00),
    (r"C_18|C_22", 2.60),
    (r"LED_", 1.00),
    (r"SOT-23|SOT-323|SOT-363|SC-70|TSOT", 1.15),
    (r"SOT-223", 1.80),
    (r"SOT-89", 1.60),
    (r"TO-252|DPAK", 2.40),
    (r"TO-263|D2PAK", 4.60),
    (r"TO-220.*Horizontal", 4.60),
    (r"TO-220.*Vertical", 19.0),
    (r"TO-220", 19.0),
    (r"TO-92", 5.20),
    (r"SOD-\d", 1.10),
    (r"D_SM[ABC]", 2.40),
    (r"[HMTLSV]*SSOP|MSOP", 1.20),
    (r"[HV]*SO(IC|P)?-\d|SOIC", 1.75),
    (r"QFN|DFN|WSON|SON-|LGA", 0.90),
    (r"[LTV]*QFP", 1.60),
    (r"BGA|WLCSP|CSP", 1.20),
    (r"ESP32|WROOM|RF_Module", 3.20),
    (r"Crystal.*SMD|Oscillator", 0.90),
    (r"Crystal_HC49", 4.50),
    (r"DIP-", 4.60),
    (r"Relay", 15.0),
    (r"Buzzer", 9.50),
    (r"Fuse_", 1.00),
    (r"Fuseholder", 8.00),
    (r"SW_", 4.30),
    (r"Potentiometer", 9.00),
]

# How far a mated plug reaches past the housing, and the straight run its wires want before they bend.
PLUGS = [
    (r"XT60|XT90", 16.0, 25.0),
    (r"XT30", 14.0, 20.0),
    (r"Mini-Fit", 14.0, 20.0),
    (r"Micro-Fit", 11.0, 15.0),
    (r"JST_(XH|VH|EH)", 4.0, 12.0),
    (r"JST_(SH|GH|PH|ZH)|PicoBlade", 3.0, 10.0),
    (r"JST", 3.5, 10.0),
    (r"USB", 24.0, 25.0),
    (r"RJ45", 22.0, 25.0),
    (r"SMA", 14.0, 20.0),
    (r"BarrelJack", 25.0, 25.0),
    (r"TerminalBlock|Screw_Terminal|Phoenix", 0.0, 15.0),
    (r"Pin(Header|Socket)", 14.0, 12.0),
]

KINDS = [
    ("connector", r"^Connector|^TerminalBlock|USB_C|USB_Micro|USB_A|USB_B|JST_|Molex_|Micro-Fit|Mini-Fit|PicoBlade|Phoenix|Screw_Terminal|PinHeader|PinSocket|BarrelJack|XT\d\d|RJ45|SMA_"),
    ("transistor", r"SOT-23($|[^-])|SOT-89|TO-252|TO-263|TO-220|TO-92|DPAK|D2PAK"),
    ("ic", r"^Package_|^RF_Module|^Sensor|^Converter|^Regulator|^Display|^(?:SOIC|TSSOP|SSOP|MSOP|QFN|DFN|WSON|LQFP|TQFP|QFP|BGA|SOT-23-[56]|SOT-223|DIP-)"),
    ("capacitor", r"^Capacitor|^CP_|^C_\d{4}"),
    ("resistor", r"^Resistor|^R_\d{4}"),
    ("inductor", r"^Inductor|^Ferrite|^Transformer|^L_\d"),
    ("diode", r"^Diode|^LED|^D_(?:SM[ABC]|SOD-|0\d{3}|1\d{3}|2\d{3})"),
    ("switch", r"^Button_Switch|^SW_"),
    ("crystal", r"^Crystal|^Oscillator"),
    ("relay", r"^Relay"),
    ("fuse", r"^Fuse"),
    ("hole", r"^MountingHole"),
    ("mark", r"^Fiducial|^TestPoint|^NetTie|^Jumper"),
]

_MECH_PAD_RE = re.compile(r"^(?:|S\d*|SH\d*|MP\d*|MH\d*|G\d*|MT\d*)$", re.I)
_TALL_RE = [(re.compile(p), h, why) for p, h, why in TALL]
_TYPICAL_RE = [(re.compile(p), h) for p, h in TYPICAL]
_PLUGS_RE = [(re.compile(p), a, b) for p, a, b in PLUGS]
_KINDS_RE = [(k, re.compile(p)) for k, p in KINDS]
_CP_ELEC_RE = re.compile(r"CP_Elec_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)")
_HEIGHT_TAG_RE = re.compile(r"(?:^|[_-])H(\d+(?:\.\d+)?)(?:mm)?(?=$|[_-])")
_CP_RADIAL_RE = re.compile(r"CP_Radial_D(\d+(?:\.\d+)?)")
_VERT_EXC_RE = re.compile(r"USB|RJ45|BarrelJack|XT\d\dPW")
_HORIZ_RE = re.compile(r"Horizontal|RightAngle|Angled|SideEntry|(?:^|_)RA(?:_|$)|bornier|MKDS|Phoenix|USB|RJ45|BarrelJack|XT\d\dPW|EdgeMount")
_MODEL_PREFIX_RE = re.compile(r"^\$\{[^}]+\}[/\\]?")
_MODEL_EXT_RE = re.compile(r"\.(wrl|stp|step)$", re.I)
_KICAD_3D_ENV_RE = re.compile(r"KICAD\d*_3DMODEL_DIR")


def kind_of(fp: str) -> str:
    for k, pat in _KINDS_RE:
        if pat.search(fp):
            return k
    return "other"


def home() -> Path:
    return Path(os.environ.get("VERIMENT_PARTS3D") or lib.home().parent / "parts3d")


# --- What a footprint says about itself ---------------------------------------------------------


class Print:
    """A footprint around its own origin, x right and y up, as its 3D model is drawn."""

    def __init__(self, node: Any) -> None:
        self.name = str(node[1])
        up = 1.0 if str(child_val(node, "layer", "F.Cu")) == "B.Cu" else -1.0
        fa = first_child(node, "at") or []
        turned = float(fa[3]) if len(fa) > 3 and isinstance(fa[3], (int, float)) else 0.0
        self.pads: List[Dict[str, Any]] = []
        self.box: Dict[str, List[float]] = {}
        self.models: List[Dict[str, Any]] = []
        for q in node[1:]:
            t = tag_name(q)
            if t == "pad":
                at, sz, d = first_child(q, "at"), first_child(q, "size"), first_child(q, "drill")
                nums = [float(z) for z in (d or [])[1:] if isinstance(z, (int, float))]
                self.pads.append({
                    "n": str(q[1]),
                    "kind": str(q[2]),
                    "shape": str(q[3]),
                    "x": float(at[1]),
                    "y": up * float(at[2]),
                    "a": 0.0 if len(at) < 4 or not isinstance(at[3], (int, float)) else round(float(at[3]) - turned, 3),
                    "w": float(sz[1]),
                    "h": float(sz[2]),
                    "drill": min(nums) if nums else 0.0,
                })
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
                self.models.append({
                    "path": str(q[1]),
                    "offset": get("offset", 0),
                    "scale": get("scale", 1),
                    "rotate": get("rotate", 0),
                    "hide": any(str(z) == "hide" for z in q[2:] if not isinstance(z, list)) or str(child_val(q, "hide", "no")) == "yes",
                })
        if not self.box.get("Fab"):
            c = self.box.get("CrtYd")
            if c:
                self.box["Fab"] = [c[0] + 0.25, c[1] + 0.25, c[2] - 0.25, c[3] - 0.25]
            elif self.pads:
                self.box["Fab"] = [
                    min(p["x"] - p["w"] / 2 for p in self.pads),
                    min(p["y"] - p["h"] / 2 for p in self.pads),
                    max(p["x"] + p["w"] / 2 for p in self.pads),
                    max(p["y"] + p["h"] / 2 for p in self.pads),
                ]

    @property
    def body(self) -> List[float]:
        return self.box.get("Fab") or [-0.5, -0.5, 0.5, 0.5]

    def model_sig(self) -> str:
        vis = [m for m in self.models if not m["hide"]]
        if not vis:
            return ""
        return hashlib.sha256(json.dumps(vis, sort_keys=True).encode()).hexdigest()[:10]

    def shape_key(self) -> str:
        sig = self.model_sig()
        return f"{self.name}@@{sig}" if sig else self.name

    def key(self) -> str:
        return hashlib.sha256(json.dumps([VERSION, self.name, self.pads, self.box], sort_keys=True).encode()).hexdigest()[:16]


def height_of(name: str) -> Tuple[float, str, str]:
    """Height, its source, and in words where it comes from."""
    # SMD & THT Aluminum Electrolytic (`CP_Elec_6.3x7.7`, `CP_Radial_D8.0mm_P3.50mm`, `CP_Radial_D8.0mm_H11.5mm`)
    if "CP_Elec" in name or "CP_Radial" in name:
        m = _CP_ELEC_RE.search(name)
        if m:
            return float(m[2]), "drawn", "From the package name"
        m = _HEIGHT_TAG_RE.search(name)
        if m:
            return float(m[1]), "drawn", "From the package name"
        m = _CP_RADIAL_RE.search(name)
        if m:
            d = float(m[1])
            return round(max(7.0, d * 1.45), 1), "estimate", "Typical height for radial electrolytic can diameter"
    for pat, h, why in _TALL_RE:
        if pat.search(name):
            return h, "drawn", why
    m = _HEIGHT_TAG_RE.search(name)
    if m:
        return float(m[1]), "drawn", "From the package name"
    for pat, h in _TYPICAL_RE:
        if pat.search(name):
            return h, "estimate", "Typical for this kind of package"
    return (2.0, "estimate", "A guess: nothing is known about this package")


def mating(p: Print) -> Optional[Dict[str, Any]]:
    """Which way the plug comes out: a unit direction in the footprint's frame, and the room it needs."""
    if kind_of(p.name) != "connector":
        return None
    reach = (10.0, 15.0)
    for pat, a, b in _PLUGS_RE:
        if pat.search(p.name):
            reach = (a, b)
            break
    is_vert = "Vertical" in p.name and not _VERT_EXC_RE.search(p.name)
    is_horiz = (not is_vert) and bool(_HORIZ_RE.search(p.name))
    if not is_horiz:
        return {"dir": [0, 0, 1], "plug": reach[0], "wire": reach[1]}
    b = p.body
    c = p.box.get("CrtYd") or b
    # Exclude mechanical shield/anchor pads (`S1`, `SH`, `MP`, `MH`) so USB-C/JST-SH detect front opening accurately
    sig_pads = [q for q in p.pads if q["n"] and not _MECH_PAD_RE.match(q["n"])]
    use_pads = sig_pads or [q for q in p.pads if q["n"]]
    if not use_pads:
        return {"dir": [0, -1, 0], "plug": reach[0], "wire": reach[1]}
    xs = [q["x"] for q in use_pads]
    ys = [q["y"] for q in use_pads]
    # Measure body overhang past signal pins (plug enters opposite the signal pin row)
    cx_p, cy_p = sum(xs) / len(xs), sum(ys) / len(ys)
    bx_mid, by_mid = 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])
    out = {
        (-1, 0, 0): (min(xs) - c[0]) + max(0.0, cx_p - bx_mid),
        (1, 0, 0): (c[2] - max(xs)) + max(0.0, bx_mid - cx_p),
        (0, -1, 0): (min(ys) - c[1]) + max(0.0, cy_p - by_mid),
        (0, 1, 0): (c[3] - max(ys)) + max(0.0, by_mid - cy_p),
    }
    return {"dir": list(max(out, key=lambda k: out[k])), "plug": reach[0], "wire": reach[1]}


# --- Drawing a part from its footprint ----------------------------------------------------------
# A shape is a list of solids:
#   ("box", x0, y0, z0, x1, y1, z1, color)
#   ("cyl", x, y, z, dx, dy, dz, r, color)
#   ("poly", points_2d, z0, z1, color)


def draw(p: Print, board_thick: float = 1.6) -> List[Tuple[Any, ...]]:
    h, _, _ = height_of(p.name)
    x0, y0, x1, y1 = p.body
    w, d = x1 - x0, y1 - y0
    k = kind_of(p.name)
    smd = [q for q in p.pads if q["kind"] == "smd" and q["n"]]
    tht = [q for q in p.pads if q["kind"] == "thru_hole" and q["n"]]
    tail_depth = max(1.2, float(board_thick) + 1.0)
    out: List[Tuple[Any, ...]] = []

    if k in ("hole", "mark") or w <= 0 or d <= 0:
        return out

    # All connectors (BOTH SMD and THT!) get dedicated realistic procedural 3D models
    if k == "connector":
        return _connector(p, h, board_thick)

    if "Clip-5x20" in p.name and tht:
        cx = [q["x"] for q in tht]
        a, b, y = min(cx), max(cx), sum(q["y"] for q in tht) / len(tht)
        z = h - 3.2
        for lo, hi in ((x0, x0 + 6.25), (x1 - 6.25, x1)):
            out += [
                ("box", lo, y - 3.0, 0, hi, y + 3.0, 0.5, BRASS),
                ("box", lo, y - 3.2, 0, hi, y - 2.65, h, BRASS),
                ("box", lo, y + 2.65, 0, hi, y + 3.2, h, BRASS),
            ]
        mid = (a + b) / 2
        out += [
            ("cyl", mid - 5.2, y, z, 10.4, 0, 0, 2.35, CLEAR),
            ("cyl", mid - 10, y, z, 4.8, 0, 0, 2.6, METAL),
            ("cyl", mid + 5.2, y, z, 4.8, 0, 0, 2.6, METAL),
        ]
        return out + [
            ("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth, min(0.75, q["drill"] / 2 * 0.9 or 0.5), BRASS)
            for q in tht
        ]

    # Aluminum Electrolytic Cylindrical Can with Polarity Stripe
    if "CP_Elec" in p.name or "CP_Radial" in p.name:
        r = min(w, d) / 2.0
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        base = min(1.4, h * 0.18) if "CP_Elec" in p.name else 0.15
        if "CP_Elec" in p.name:
            out.append(("box", x0, y0, 0.0, x1, y1, base, BLACK))
        out.append(("cyl", cx, cy, base, 0, 0, max(0.2, h - base), r * 0.96, SILVER))
        # Dark cathode polarity stripe on negative-pad side (pin 2)
        neg = next((q for q in p.pads if q["n"] == "2"), None)
        sx = 1.0 if (neg is None or neg["x"] >= cx) else -1.0
        sw = r * 0.45
        out.append(("box", cx + (r * 0.35 if sx > 0 else -r * 0.80), cy - r * 0.55, h - 0.02, cx + (r * 0.80 if sx > 0 else -r * 0.35), cy + r * 0.55, h + 0.03, DARK))
        out += [
            ("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 0.2, max(0.25, q["drill"] / 2 * 0.75), METAL)
            for q in tht if q["drill"]
        ]
        return out

    # Shielded Power Inductors (4x4, 6x6, 10x10, 12x12 mm)
    if k == "inductor" and min(w, d) >= 3.0:
        cap = min(0.6, w * 0.14)
        out.append(("box", x0 + 0.15, y0 + 0.15, 0.05, x1 - 0.15, y1 - 0.15, h, DARK))
        out.append(("box", x0, y0 + d * 0.12, 0.0, x0 + cap, y1 - d * 0.12, min(h * 0.55, 1.4), METAL))
        out.append(("box", x1 - cap, y0 + d * 0.12, 0.0, x1, y1 - d * 0.12, min(h * 0.55, 1.4), METAL))
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        out.append(("cyl", cx, cy, h, 0, 0, 0.06, min(w, d) * 0.34, GREY))
        return out

    # Tactile Pushbutton Switch
    if k == "switch":
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        base_h = h * 0.55
        out.append(("box", x0, y0, 0.05, x1, y1, base_h, DARK))
        out.append(("box", x0 + 0.15, y0 + 0.15, base_h, x1 - 0.15, y1 - 0.15, base_h + 0.35, SILVER))
        out.append(("cyl", cx, cy, base_h + 0.35, 0, 0, max(0.4, h - base_h - 0.35), min(w, d) * 0.26, BLACK))
        for q in smd:
            out.append(("box", q["x"] - q["w"] * 0.4, q["y"] - q["h"] * 0.3, 0.0, q["x"] + q["w"] * 0.4, q["y"] + q["h"] * 0.3, 0.25, METAL))
        return out

    # SMD Crystal / Oscillator
    if k == "crystal" and smd:
        out.append(("box", x0, y0, 0.02, x1, y1, h * 0.45, BLACK))
        out.append(("box", x0 + 0.1, y0 + 0.1, h * 0.45, x1 - 0.1, y1 - 0.1, h, SILVER))
        return out

    # Standard 2-pin SMD Chip Passives / LEDs
    small = k in ("resistor", "capacitor", "inductor", "diode") and len(smd) == 2
    if small and re.search(r"_(0201|0402|0603|0805|1206|1210|1806|1812|2010|2220|2512)(?:_|$)", p.name):
        across = abs(smd[0]["x"] - smd[1]["x"]) >= abs(smd[0]["y"] - smd[1]["y"])
        cap = 0.18 * (w if across else d)
        tone = {"resistor": BLACK, "capacitor": TAN}.get(k, WHITE if "LED" in p.name else GREY)
        if across:
            return [
                ("box", x0 + cap, y0, 0.02, x1 - cap, y1, h, tone),
                ("box", x0, y0, 0, x0 + cap, y1, h, METAL),
                ("box", x1 - cap, y0, 0, x1, y1, h, METAL),
            ]
        return [
            ("box", x0, y0 + cap, 0.02, x1, y1 - cap, h, tone),
            ("box", x0, y0, 0, x1, y0 + cap, h, METAL),
            ("box", x0, y1 - cap, 0, x1, y1, h, METAL),
        ]

    # Molded SMD/THT IC, Transistor, Diode
    tone = BLACK if k in ("ic", "transistor", "diode", "inductor", "fuse", "resistor") else GREY
    flat = bool(re.search(r"QFN|DFN|SON|WSON|LGA|BGA|WLCSP|CSP|Module", p.name))
    lift = 0.04 if flat else (0.02 if not smd else min(0.10, h * 0.10))
    out.append(("box", x0, y0, lift, x1, y1, h, tone))

    if flat:
        # True leadless QFN/DFN/LGA/BGA: flush perimeter/exposed metallic pads, ZERO gull-wing spider legs!
        for q in smd:
            a = math.radians(q["a"])
            hw, hh = (q["w"], q["h"]) if abs(math.cos(a)) > 0.7 else (q["h"], q["w"])
            px0 = max(x0 - 0.05, q["x"] - hw * 0.45)
            px1 = min(x1 + 0.05, q["x"] + hw * 0.45)
            py0 = max(y0 - 0.05, q["y"] - hh * 0.45)
            py1 = min(y1 + 0.05, q["y"] + hh * 0.45)
            if px1 > px0 and py1 > py0:
                out.append(("box", px0, py0, 0.0, px1, py1, min(0.12, lift + 0.06), METAL))
    else:
        for q in smd:  # Gull-wing leads only for leaded packages (SOIC, TSSOP, LQFP, SOT, D_SMA)
            a = math.radians(q["a"])
            hw, hh = (q["w"], q["h"]) if abs(math.cos(a)) > 0.7 else (q["h"], q["w"])
            if x0 < q["x"] - hw / 2 and q["x"] + hw / 2 < x1 and y0 < q["y"] - hh / 2 and q["y"] + hh / 2 < y1:
                continue
            side = max((x0 - q["x"], 0), (q["x"] - x1, 1), (y0 - q["y"], 2), (q["y"] - y1, 3))[1]
            t, z = min(0.20, h * 0.15), h * 0.45
            lw = (hh if side < 2 else hw) * 0.68
            if side < 2:
                inn, tip = (x0, max(q["x"] - hw * 0.3, q["x"] - 1.0)) if side == 0 else (x1, min(q["x"] + hw * 0.3, q["x"] + 1.0))
                s = -1 if side == 0 else 1
                knee = inn + s * max(0.12, abs(tip - inn) * 0.35)
                out += [
                    ("box", min(inn, knee), q["y"] - lw / 2, z, max(inn, knee), q["y"] + lw / 2, z + t, METAL),
                    ("box", min(knee, knee + s * t), q["y"] - lw / 2, 0, max(knee, knee + s * t), q["y"] + lw / 2, z + t, METAL),
                    ("box", min(knee, tip), q["y"] - lw / 2, 0, max(knee, tip), q["y"] + lw / 2, t, METAL),
                ]
            else:
                inn, tip = (y0, q["y"] - hh * 0.3) if side == 2 else (y1, q["y"] + hh * 0.3)
                s = -1 if side == 2 else 1
                knee = inn + s * max(0.12, abs(tip - inn) * 0.35)
                out += [
                    ("box", q["x"] - lw / 2, min(inn, knee), z, q["x"] + lw / 2, max(inn, knee), z + t, METAL),
                    ("box", q["x"] - lw / 2, min(knee, knee + s * t), 0, q["x"] + lw / 2, max(knee, knee + s * t), z + t, METAL),
                    ("box", q["x"] - lw / 2, min(knee, tip), 0, q["x"] + lw / 2, max(knee, tip), t, METAL),
                ]

    out += [
        ("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + lift + 0.05, max(0.2, q["drill"] / 2 * 0.75), METAL)
        for q in tht if q["drill"]
    ]

    if k == "ic" and w > 2 and d > 2:  # Pin 1 indicator dot on ICs
        one = next((q for q in p.pads if q["n"] == "1"), None)
        if one:
            r = min(w, d) * 0.06
            cx = min(max(one["x"], x0 + 3 * r), x1 - 3 * r)
            cy = min(max(one["y"], y0 + 3 * r), y1 - 3 * r)
            out.append(("cyl", cx, cy, h, 0, 0, 0.02, r, WHITE))
    return out


def _connector(p: Print, h: float, board_thick: float = 1.6) -> List[Tuple[Any, ...]]:
    """Realistic procedural 3D shapes for SMD & THT connectors (USB-C, JST, Molex, XT, Phoenix, SMA, RJ45, PinHeader)."""
    x0, y0, x1, y1 = p.body
    tht = [q for q in p.pads if q["kind"] == "thru_hole" and q["n"]]
    smd = [q for q in p.pads if q["kind"] == "smd" and q["n"]]
    sig_pads = [q for q in p.pads if q["n"] and not _MECH_PAD_RE.match(q["n"])] or tht or smd
    m = mating(p) or {"dir": [0, 0, 1]}
    tail_depth = max(1.2, float(board_thick) + 1.0)
    out: List[Tuple[Any, ...]] = []
    pin_r = lambda q: max(0.22, min((q["drill"] / 2 * 0.8) if q["drill"] else 0.25, 1.35))  # noqa: E731

    # --- 1. USB-C Receptacle (Metallic Shell + Recessed Dark Tongue + Gold Contacts) ---
    if "USB_C" in p.name:
        ux, uy = m["dir"][0], m["dir"][1]
        if abs(ux) + abs(uy) < 0.5:
            ux, uy = 0.0, -1.0
        to = lambda u, v: (u * ux - v * uy, u * uy + v * ux)  # noqa: E731
        back = lambda x, y: (x * ux + y * uy, -x * uy + y * ux)  # noqa: E731
        (ua, va), (ub, vb) = back(x0, y0), back(x1, y1)
        u0, u1, v0, v1 = min(ua, ub), max(ua, ub), min(va, vb), max(va, vb)

        def box_uv(a: float, b: float, z: float, c: float, e: float, f: float, col: Any) -> None:
            (ax, ay), (cx_, cy_) = to(a, b), to(c, e)
            out.append(("box", min(ax, cx_), min(ay, cy_), z, max(ax, cx_), max(ay, cy_), f, col))

        wall_t = 0.35
        back_u = u0 + 0.22 * (u1 - u0)
        # Rear closed metallic shell + hollow front shroud
        box_uv(u0, v0, 0.05, back_u, v1, h, SILVER)
        box_uv(back_u, v0, 0.05, u1, v1, wall_t + 0.05, SILVER)
        box_uv(back_u, v0, h - wall_t, u1, v1, h, SILVER)
        box_uv(back_u, v0, wall_t + 0.05, u1, v0 + wall_t, h - wall_t, SILVER)
        box_uv(back_u, v1 - wall_t, wall_t + 0.05, u1, v1, h - wall_t, SILVER)
        # Recessed dark plastic tongue centered inside opening
        v_mid = 0.5 * (v0 + v1)
        v_half = 0.38 * (v1 - v0)
        z_mid = 0.5 * h
        box_uv(back_u, v_mid - v_half, z_mid - 0.32, u1 - 0.9, v_mid + v_half, z_mid + 0.32, DARK)
        # Subtle gold contact stripe on tongue
        box_uv(back_u + 0.4, v_mid - v_half * 0.85, z_mid + 0.32, u1 - 1.3, v_mid + v_half * 0.85, z_mid + 0.37, GOLD)
        # Rear SMD pads & THT shield tabs
        for q in smd:
            out.append(("box", q["x"] - q["w"] * 0.35, q["y"] - q["h"] * 0.35, 0.0, q["x"] + q["w"] * 0.35, q["y"] + q["h"] * 0.35, 0.25, METAL))
        for q in tht:
            out.append(("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 0.5, max(0.28, q["drill"] * 0.45), SILVER))
        return out

    # --- 2. Phoenix / Screw Terminal Blocks (Green Body + Recessed Screws + Wire Cavities) ---
    if re.search(r"TerminalBlock|Screw_Terminal|Phoenix|bornier|MKDS", p.name):
        ux, uy = m["dir"][0], m["dir"][1]
        if abs(ux) + abs(uy) < 0.5:
            ux, uy = 0.0, -1.0
        to = lambda u, v: (u * ux - v * uy, u * uy + v * ux)  # noqa: E731
        back = lambda x, y: (x * ux + y * uy, -x * uy + y * ux)  # noqa: E731
        (ua, va), (ub, vb) = back(x0, y0), back(x1, y1)
        u0, u1, v0, v1 = min(ua, ub), max(ua, ub), min(va, vb), max(va, vb)

        def box_uv(a: float, b: float, z: float, c: float, e: float, f: float, col: Any) -> None:
            (ax, ay), (cx_, cy_) = to(a, b), to(c, e)
            out.append(("box", min(ax, cx_), min(ay, cy_), z, max(ax, cx_), max(ay, cy_), f, col))

        # Main green body (slightly recessed front strip so dark cavities show cleanly)
        box_uv(u0, v0, 0.0, u1 - 0.5, v1, h, GREEN)
        box_uv(u1 - 0.5, v0, 0.0, u1, v1, h * 0.25, GREEN)
        box_uv(u1 - 0.5, v0, h * 0.78, u1, v1, h, GREEN)
        # Per-pin wire entry cavity + recessed metallic screw on top
        for q in sig_pads:
            qu, qv = back(q["x"], q["y"])
            box_uv(u1 - 0.65, qv - 1.15, h * 0.26, u1 + 0.02, qv + 1.15, h * 0.76, DARK)
            # Top recessed metallic screw head
            sx, sy = to(0.5 * (u0 + u1), qv)
            out.append(("cyl", sx, sy, h - 0.3, 0, 0, 0.35, 1.25, SILVER))
            out.append(("box", sx - 0.9, sy - 0.16, h + 0.02, sx + 0.9, sy + 0.16, h + 0.08, DARK))
        out += [
            ("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 1.0, pin_r(q), METAL)
            for q in tht
        ]
        return out

    # --- 3. Coaxial SMA Connector (Brass Hex Body + Threaded Barrel + Gold Pin) ---
    if re.search(r"^Connector_Coaxial|SMA_", p.name):
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        if m["dir"][2]:
            out.append(("box", x0, y0, 0.0, x1, y1, 2.0, BRASS))
            out.append(("cyl", cx, cy, 2.0, 0, 0, max(1.0, h - 2.0), 3.0, GOLD))
            out.append(("cyl", cx, cy, 2.0, 0, 0, max(1.0, h - 1.8), 2.1, WHITE))
            out.append(("cyl", cx, cy, 2.0, 0, 0, max(1.0, h - 1.5), 0.65, GOLD))
        else:
            ux, uy = m["dir"][0], m["dir"][1]
            out.append(("box", x0, y0, 0.0, x1, y1, h, BRASS))
            out.append(("cyl", cx, cy, h * 0.5, ux * 7.5, uy * 7.5, 0, 2.9, GOLD))
            out.append(("cyl", cx, cy, h * 0.5, ux * 7.7, uy * 7.7, 0, 0.65, WHITE))
        out += [("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 0.5, pin_r(q), GOLD) for q in tht]
        return out

    # --- 4. RJ45 Shielded Modular Jack ---
    if "RJ45" in p.name:
        ux, uy = m["dir"][0], m["dir"][1]
        if abs(ux) + abs(uy) < 0.5:
            ux, uy = 0.0, -1.0
        to = lambda u, v: (u * ux - v * uy, u * uy + v * ux)  # noqa: E731
        back = lambda x, y: (x * ux + y * uy, -x * uy + y * ux)  # noqa: E731
        (ua, va), (ub, vb) = back(x0, y0), back(x1, y1)
        u0, u1, v0, v1 = min(ua, ub), max(ua, ub), min(va, vb), max(va, vb)

        def box_uv(a: float, b: float, z: float, c: float, e: float, f: float, col: Any) -> None:
            (ax, ay), (cx_, cy_) = to(a, b), to(c, e)
            out.append(("box", min(ax, cx_), min(ay, cy_), z, max(ax, cx_), max(ay, cy_), f, col))

        box_uv(u0, v0, 0.0, u1 - 0.6, v1, h, SILVER)
        box_uv(u1 - 0.6, v0, 0.0, u1, v1, 1.2, SILVER)
        box_uv(u1 - 0.6, v0, h - 1.2, u1, v1, h, SILVER)
        box_uv(u1 - 0.6, v0, 1.2, u1, v0 + 1.4, h - 1.2, SILVER)
        box_uv(u1 - 0.6, v1 - 1.4, 1.2, u1, v1, h - 1.2, SILVER)
        box_uv(u1 - 1.5, v0 + 1.4, 1.2, u1 - 0.4, v1 - 1.4, h - 1.2, DARK)
        out += [("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 0.5, pin_r(q), METAL) for q in tht]
        return out

    # --- 5. PinHeader & PinSocket (Both THT & SMD!) ---
    if "PinHeader" in p.name or "PinSocket" in p.name:
        ins_h = min(2.54, h * 0.45) if "PinHeader" in p.name else h
        out.append(("box", x0, y0, 0.0, x1, y1, ins_h, BLACK))
        if "PinHeader" in p.name:
            post_half = 0.22 if "1.27" in p.name else 0.32
            for q in tht:
                out.append(("box", q["x"] - post_half, q["y"] - post_half, -tail_depth, q["x"] + post_half, q["y"] + post_half, h, GOLD))
            for q in smd:
                out.append(("box", q["x"] - post_half, q["y"] - post_half, 0.0, q["x"] + post_half, q["y"] + post_half, h, GOLD))
        else:
            for q in tht:
                out.append(("cyl", q["x"], q["y"], -tail_depth, 0, 0, tail_depth + 0.4, pin_r(q), METAL))
        return out

    # --- 6. Shrouded Housings: XT30/60/90, JST-SH/GH/PH/XH/VH, Molex Micro-Fit/Mini-Fit/PicoBlade ---
    is_xt = bool(re.search(r"XT(30|60|90)", p.name))
    tone = YELLOW if is_xt else (NATURAL if re.search(r"Mini-Fit|JST|PicoBlade", p.name) else BLACK)
    metal = GOLD if is_xt else BRASS if re.search(r"JST|PicoBlade|Micro-Fit|Mini-Fit", p.name) else METAL
    t = min(1.1, max(0.35, 0.12 * min(x1 - x0, y1 - y0, h)))

    if m["dir"][2]:
        floor = min(2.2, h * 0.25)
        if is_xt:
            # Vertical D-keyed XT30/60/90 housing (chamfered wall on pin 2 side)
            out += [
                ("box", x0, y0, 0.0, x1, y1, floor, tone),
                ("box", x0, y0, floor, x0 + t, y1, h, tone),
                ("box", x1 - t, y0 + t, floor, x1, y1 - t, h, tone),
                ("box", x0 + t, y0, floor, x1 - t, y0 + t, h, tone),
                ("box", x0 + t, y1 - t, floor, x1 - t, y1, h, tone),
            ]
        else:
            # Keyed front notch on shrouded vertical header (JST-XH/PH/GH/SH, Molex)
            notch_w = min(2.4, (x1 - x0) * 0.30)
            xmid = 0.5 * (x0 + x1)
            out += [
                ("box", x0, y0, 0.0, x1, y1, floor, tone),
                ("box", x0, y0, floor, x0 + t, y1, h, tone),
                ("box", x1 - t, y0, floor, x1, y1, h, tone),
                ("box", x0 + t, y1 - t, floor, x1 - t, y1, h, tone),
                ("box", x0 + t, y0, floor, xmid - notch_w * 0.5, y0 + t, h, tone),
                ("box", xmid + notch_w * 0.5, y0, floor, x1 - t, y0 + t, h, tone),
                ("box", xmid - notch_w * 0.5, y0, floor, xmid + notch_w * 0.5, y0 + t, floor + (h - floor) * 0.35, tone),
            ]
        for q in tht:
            out.append(("cyl", q["x"], q["y"], -tail_depth, 0, 0, h * 0.78 + tail_depth, pin_r(q), metal))
        for q in smd:
            if not _MECH_PAD_RE.match(q["n"]):
                out.append(("cyl", q["x"], q["y"], 0.1, 0, 0, h * 0.72, 0.22, metal))
            out.append(("box", q["x"] - q["w"] * 0.4, q["y"] - q["h"] * 0.4, 0.0, q["x"] + q["w"] * 0.4, q["y"] + q["h"] * 0.4, 0.22, METAL))
        return out

    # Horizontal shrouded connectors (SMD & THT: JST-SH/GH/PH/XH, Molex Micro-Fit/Mini-Fit/PicoBlade, XT60PW)
    ux, uy = m["dir"][0], m["dir"][1]
    to = lambda u, v: (u * ux - v * uy, u * uy + v * ux)  # noqa: E731
    back = lambda x, y: (x * ux + y * uy, -x * uy + y * ux)  # noqa: E731
    (ua, va), (ub, vb) = back(x0, y0), back(x1, y1)
    u0, u1, v0, v1 = min(ua, ub), max(ua, ub), min(va, vb), max(va, vb)

    def box_uv(a: float, b: float, z: float, c: float, e: float, f: float, col: Any) -> None:
        (ax, ay), (cx_, cy_) = to(a, b), to(c, e)
        out.append(("box", min(ax, cx_), min(ay, cy_), z, max(ax, cx_), max(ay, cy_), f, col))

    if is_xt:
        c = 0.28 * h
        wall = u0 + 0.35 * (u1 - u0)
        box_uv(u0, v0, 0.0, wall, v1, h, tone)
        for z, f in ((0.0, t), (h - t, h)):
            box_uv(wall, v0 + (c if z else 0.0), z, u1, v1, f, tone)
        box_uv(wall, v1 - t, t, u1, v1, h - t, tone)
        box_uv(wall, v0, t, u1, v0 + t, h - c, tone)
    else:
        wall = u0 + 0.30 * (u1 - u0)
        latch = 0.0 if not re.search(r"-Fit|JST_GH", p.name) else min(1.3, 0.15 * h)
        top = h - latch
        box_uv(u0, v0, 0.0, wall, v1, top, tone)
        box_uv(wall, v0, 0.0, u1, v1, t, tone)
        # Top wall with central keyed slot on JST/PicoBlade
        vm = 0.5 * (v0 + v1)
        slot_h = 0.14 * (v1 - v0) if re.search(r"JST|PicoBlade", p.name) else 0.0
        if slot_h > 0.25:
            box_uv(wall, v0, top - t, u1, vm - slot_h, top, tone)
            box_uv(wall, vm + slot_h, top - t, u1, v1, top, tone)
            box_uv(wall, vm - slot_h, top - t, wall + 0.35 * (u1 - wall), vm + slot_h, top, tone)
        else:
            box_uv(wall, v0, top - t, u1, v1, top, tone)
        for a, b in ((v0, v0 + t), (v1 - t, v1)):
            box_uv(wall, a, t, u1, b, top - t, tone)
        if latch:
            box_uv(u1 - 0.55 * (u1 - u0), vm - 0.9, top, u1 - 0.20 * (u1 - u0), vm + 0.9, h, tone)

    # Internal pin posts + THT tails / SMD anchor tabs
    spots_tht = [(q, *back(q["x"], q["y"])) for q in tht]
    rows = sorted({round(u, 1) for _, u, _ in spots_tht}, reverse=True)
    for q, u, v in spots_tht:
        z = h * 0.5 if len(rows) <= 1 else (h - (1.2 if "-Fit" in p.name else 0.0)) * (rows.index(round(u, 1)) + 0.5) / len(rows)
        r = pin_r(q)
        ax, ay = to(u, v)
        L = u1 - 1.0 - u
        out.append(("cyl", ax, ay, -tail_depth, 0, 0, z + tail_depth, r, metal))
        if L > 0.2:
            out.append(("cyl", ax, ay, z, L * ux, L * uy, 0, r, metal))

    for q in smd:
        out.append(("box", q["x"] - q["w"] * 0.38, q["y"] - q["h"] * 0.38, 0.0, q["x"] + q["w"] * 0.38, q["y"] + q["h"] * 0.38, 0.22, METAL))
        if not _MECH_PAD_RE.match(q["n"]):
            qu, qv = back(q["x"], q["y"])
            px, py = to(u0 + 0.25 * (u1 - u0), qv)
            L = max(0.0, (u1 - 0.55) - (u0 + 0.25 * (u1 - u0)))
            if L > 0.2:
                out.append(("cyl", px, py, h * 0.45, L * ux, L * uy, 0, 0.16, metal))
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
        kind = s[0]
        if kind == "box":
            a, b, z, d, e, f = s[1:7]
            if abs(d - a) < 1e-9 or abs(e - b) < 1e-9 or abs(f - z) < 1e-9:
                continue
            pos += [(a, b, z), (d, b, z), (d, e, z), (a, e, z), (a, b, f), (d, b, f), (d, e, f), (a, e, f)]
            for q in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
                face([n0 + i for i in q], ci)
        elif kind == "poly":
            pts2d, z0, z1 = s[1], float(s[2]), float(s[3])
            if len(pts2d) < 3 or abs(z1 - z0) < 1e-9:
                continue
            # Ensure CCW winding in XY
            area2 = sum(pts2d[i][0] * pts2d[(i + 1) % len(pts2d)][1] - pts2d[(i + 1) % len(pts2d)][0] * pts2d[i][1] for i in range(len(pts2d)))
            ring = list(pts2d) if area2 >= 0 else list(reversed(pts2d))
            m = len(ring)
            for x, y in ring:
                pos.append((float(x), float(y), z0))
            for x, y in ring:
                pos.append((float(x), float(y), z1))
            face([n0 + m - 1 - i for i in range(m)], ci)
            face([n0 + m + i for i in range(m)], ci)
            for i in range(m):
                j = (i + 1) % m
                face([n0 + i, n0 + j, n0 + m + j, n0 + m + i], ci)
        else:
            x, y, z, dx, dy, dz, r = s[1:8]
            L = math.sqrt(dx * dx + dy * dy + dz * dz)
            if L <= 1e-9 or r <= 1e-9:
                continue
            ax = (dx / L, dy / L, dz / L)
            p = (0.0, 0.0, 1.0) if abs(ax[2]) < 0.9 else (1.0, 0.0, 0.0)
            u = (ax[1] * p[2] - ax[2] * p[1], ax[2] * p[0] - ax[0] * p[2], ax[0] * p[1] - ax[1] * p[0])
            ul = math.sqrt(sum(q * q for q in u))
            if ul <= 1e-9:
                continue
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
    return {
        "pos": [round(v, 4) for p in pos for v in p],
        "tri": [int(i) for t in tri for i in t],
        "tone": [int(t) for t in tone],
        "palette": [[round(v, 3) for v in c] for c in pal],
        "box": [*map(lambda v: round(v, 4), lo), *map(lambda v: round(v, 4), hi)],
    }


# --- KiCad's own models -------------------------------------------------------------------------


def _existing_model_roots() -> Tuple[Tuple[str, int], ...]:
    """Return existing 3D model root directories with `(str(dir), mtime_ns)` signatures."""
    from cad_adapters.kicad.libraries import find_kicad_share

    roots = [Path(v) for k, v in os.environ.items() if _KICAD_3D_ENV_RE.fullmatch(k)] + [lib.home() / "3dmodels"]
    share = find_kicad_share()
    if share:
        roots.append(Path(share) / "3dmodels")
    sig: List[Tuple[str, int]] = []
    seen: set[str] = set()
    for r in roots:
        rs = str(r)
        if rs in seen:
            continue
        seen.add(rs)
        try:
            st = r.stat()
            if (st.st_mode & 0o170000) == 0o040000:  # directory
                sig.append((rs, st.st_mtime_ns))
        except OSError:
            pass
    return tuple(sig)


@functools.lru_cache(maxsize=1024)
def _model_file_cached(path: str, roots_sig: Tuple[Tuple[str, int], ...]) -> Optional[Path]:
    tail = _MODEL_PREFIX_RE.sub("", path).replace("\\", "/")
    names = (_MODEL_EXT_RE.sub(".step", tail), _MODEL_EXT_RE.sub(".stp", tail))
    for n in names:
        pn = Path(n)
        if pn.is_absolute() and pn.is_file():
            return pn
        if ".." in n.split("/"):
            continue
        for rs, _ in roots_sig:
            f = Path(rs) / n
            if f.is_file():
                return f
    return None


def model_file(path: str) -> Optional[Path]:
    """The STEP file a footprint names, wherever it is on this computer."""
    return _model_file_cached(path, _existing_model_roots())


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
            c = (round(r / 255, 3), round(g / 255, 3), round(bl / 255, 3)) if a else GREY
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
        if how == "--mesh":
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


def footprints(pcb: Path, tree: Optional[Any] = None) -> List[Tuple[Any, Print]]:
    if tree is None:
        tree = parse_sexpr_file(pcb, coerce_numbers=True)
    return [(g, Print(g)) for g in iter_children(tree, "footprint")]


def shapes(prints: Iterable[Print], *, board_thick: float = 1.6) -> Dict[str, Dict[str, Any]]:
    """A shape for every footprint (keyed by `p.shape_key()` AND aliased by `p.name` for backwards compatibility)."""
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    kinds: Dict[str, Print] = {}
    for p in prints:
        kinds.setdefault(p.shape_key(), p)
    roots_sig = _existing_model_roots()
    todo, found = [], {}
    for skey, p in kinds.items():
        m = next((m for m in p.models if not m["hide"]), None)
        f = _model_file_cached(m["path"], roots_sig) if m else None
        if f:
            keep = folder / (hashlib.sha256(f"{VERSION}/{f}/{f.stat().st_size}/{f.stat().st_mtime_ns}".encode()).hexdigest()[:16] + ".json")
            found[skey] = (f, keep, m)
            if not keep.is_file():
                todo.append((f, keep))
    if todo:
        _mesh_apart(todo)
    out: Dict[str, Dict[str, Any]] = {}
    for skey, p in kinds.items():
        if skey in found:
            f, keep, m = found[skey]
            d = _kept(keep)
            if d:
                d = _placed(d, m)
                entry = {**d, "source": "kicad", "why": "KiCad's model", "file": str(f), "model": m, "height": round(max(d["box"][5], 0.0), 2)}
                out[skey] = entry
                out.setdefault(p.name, entry)
                continue
        solids = draw(p, board_thick=board_thick)
        if not solids:
            entry = {"source": "none", "why": "", "height": 0.0, "tri": []}
            out[skey] = entry
            out.setdefault(p.name, entry)
            continue
        h, src, why = height_of(p.name)
        entry = {**solids_mesh(solids), "source": src, "why": why, "solids": solids, "height": round(h, 2)}
        out[skey] = entry
        out.setdefault(p.name, entry)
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


# --- Cross-Platform HTTPS Fetching --------------------------------------------------------------

URL = f"{lib.BASE}/kicad-packages3d/kicad-packages3d_{{ver}}_all.deb"
SHA256 = "c89ca48e59a6835397e55d2e5859632398ccb8b71fc187933c6f04aba55cb0e9"


def wanted(prints: Iterable[Print]) -> List[str]:
    """Models these footprints name that aren't here, and that the library may have."""
    f = lib.home() / "3dmodels" / "NOT_IN_LIBRARY.txt"
    absent = set(f.read_text(encoding="utf-8").split("\n")) if f.is_file() else set()
    roots_sig = _existing_model_roots()
    names = {
        _MODEL_EXT_RE.sub(".step", _MODEL_PREFIX_RE.sub("", m["path"]).replace("\\", "/"))
        for p in prints
        for m in p.models
        if not m["hide"] and not _model_file_cached(m["path"], roots_sig)
    }
    return sorted(names - absent)


def fetch(names: Sequence[str], *, allow_unverified: bool = False) -> Dict[str, List[str]]:
    """Fetch named 3D STEP models over HTTPS and extract purely in Python (Windows/macOS/Linux)."""
    into = lib.home() / "3dmodels"
    into.mkdir(parents=True, exist_ok=True)
    absent = into / "NOT_IN_LIBRARY.txt"
    known = set(absent.read_text(encoding="utf-8").split("\n")) if absent.is_file() else set()
    want = sorted({
        n for n in names
        if n not in known and re.fullmatch(r"[\w.+,()=-]+\.3dshapes/[\w.+,()=-]+\.step", n) and not (into / n).is_file()
    })
    if want:
        want_targets = {f"usr/share/kicad/3dmodels/{n}": n for n in want}
        last_err = ""
        fetched = False
        for base in lib.MIRRORS:
            versions = [lib.KNOWN]
            if allow_unverified:
                try:
                    page = lib._get(f"{base}/kicad-packages3d/", timeout=30).decode("utf-8", "replace")
                    seen = sorted(
                        set(re.findall(r"kicad-packages3d_(1\d\.[\d.]+-[\w.]+)_all\.deb", page)),
                        key=lambda v: [int(x) for x in re.findall(r"\d+", v)],
                        reverse=True,
                    )
                    versions = list(dict.fromkeys([lib.KNOWN, *seen]))
                except OSError:
                    pass
            for ver in versions:
                with tempfile.TemporaryDirectory(dir=into.parent) as tmp:
                    deb = Path(tmp) / "models.deb"
                    try:
                        h = hashlib.sha256()
                        req = urllib.request.Request(f"{base}/kicad-packages3d/kicad-packages3d_{ver}_all.deb", headers={"User-Agent": "Veriment-EDA/1.0"})
                        with urllib.request.urlopen(req, timeout=180) as r, deb.open("wb") as f:  # noqa: S310
                            while chunk := r.read(1 << 20):
                                h.update(chunk)
                                f.write(chunk)
                        if ver == lib.KNOWN and h.hexdigest() != SHA256:
                            raise RuntimeError("The model package SHA256 did not match, so it wasn't used")
                        lib.extract_deb(deb, Path(tmp) / "x", member_filter=lambda rel: rel in want_targets)
                        for rel, n in want_targets.items():
                            f = Path(tmp) / "x" / rel
                            if f.is_file():
                                (into / n).parent.mkdir(parents=True, exist_ok=True)
                                f.replace(into / n)
                        fetched = True
                        break
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        last_err = str(exc)
            if fetched:
                break
        if not fetched:
            raise RuntimeError(f"3D models could not be fetched: {last_err}")
        absent.write_text("\n".join(sorted(known | {n for n in want if not (into / n).is_file()})), encoding="utf-8")
        _model_file_cached.cache_clear()
    return {"here": [n for n in names if (into / n).is_file()], "missing": [n for n in names if not (into / n).is_file()]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (["--mesh"], ["--mesh-careful"]):
        for a, b in json.load(sys.stdin):
            Path(b).write_text(json.dumps(step_mesh(Path(a), argv[0] != "--mesh")), encoding="utf-8")
        return 0
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-models", description="Fetch KiCad's 3D models of the parts on a board (only what is used is kept).")
    ap.add_argument("board", type=Path)
    ap.add_argument("--allow-unverified", action="store_true")
    a = ap.parse_args(argv)
    try:
        prints = [p for _, p in footprints(a.board)]
        want = wanted(prints)
        if want:
            fetch(want, allow_unverified=a.allow_unverified)
        got = shapes(prints)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    seen = {p.name: got[p.shape_key()] for p in prints}
    count = {k: sorted({n.split(":")[-1] for n, s in seen.items() if s["source"] == k}) for k in ("kicad", "drawn", "estimate")}
    print(f"{len(count['kicad'])} packages have KiCad's own model, {len(count['drawn'])} are drawn from data sheet heights.")
    if count["estimate"]:
        print("Only a typical height, so check these: " + ", ".join(count["estimate"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
