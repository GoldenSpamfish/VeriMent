"""SendCutSend Sheet-Metal DFM Auditor, Analytical STEP Unfolder & DXF Validator (`antigravity_cad.sheetmetal_dfm`).

Audits bent and laser-cut sheet metal parts directly from analytical ISO-10303-21 `.step`/`.stp`
B-Rep files and/or 2D `.dxf` flat patterns against official SendCutSend manufacturing rules
(`sendcutsend.com/bending-calculator/`, `/guidelines/bending/`, `/guidelines/tapping/`,
`/guidelines/laser-cutting/`).

9 Verification Gates (S1–S9):
  S1  Single watertight sheet-metal STEP solid & valid length units
  S2  100% uniform stock thickness matching an official SendCutSend gauge + orthogonal laser cut edges
  S3  Concentric cylindrical bend recognition (`R_out = R_in + T`), max angle (<=130°), exact SendCutSend bend radius match
  S4  Continuous bend support (`>= Min Formed Flange Length @ angle` at every station) & base-to-flange ratio (`>= 2:1`)
  S5  Analytical unfolded flat-pattern bounding box vs SendCutSend bending/tapping min & max part size
  S6  Through-hole perpendicularity, laser min hole diameter (`>= 0.5T` hard / `>= 1.0T` rec.), & exact tapping pilot chart
  S7  Press-brake die-width distortion check (`d_flat_edge >= Die_Width / 2` for every hole, tap, & notch; Table 2 windows)
  S8  Minimum web/bridge spacing to outer edges & adjacent holes (`>= 0.5T` hard, `>= 1.0T` rec., `>= 1.5*tap_dia` tapped)
  S9  2D DXF flat-pattern integrity (0 open contours, 0 duplicates, valid bend layer) & STEP<->DXF equivalence

Also exports a clean unfolded SendCutSend-ready 2D `.dxf` directly from single-bend analytical STEP
models (using SendCutSend's exact empirical Bend Deduction / K-factor) and renders an annotated
engineering pre-flight verification drawing (`.png`).

CLI Usage:
    agcad-sheetmetal --step part.step --material "5052 Aluminum" --thickness-in 0.125 \\
        [--dxf part_flat.dxf] [--export-dxf out_flat.dxf] [--taps M3] [--out report.json] [--plot preflight.png]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

INCH_TO_MM = 25.4


# =============================================================================
# 1. OFFICIAL SENDCUTSEND MATERIAL, BENDING & TAPPING CATALOG
#    Verbatim from sendcutsend.com/bending-calculator/ & /guidelines/tapping/
# =============================================================================

@dataclass(frozen=True)
class BendSpec:
    material: str
    thickness_in: float
    k_factor: float
    bend_deduction_90_in: float
    effective_bend_radius_in: float
    die_width_in: float
    min_formed_flange_90_in: float
    min_corner_relief_dist_in: float
    bend_relief_depth_in: float
    min_base_flange_ratio: float = 2.0
    max_bend_angle_deg: float = 130.0
    max_bend_length_in: float = 44.0
    tappable: bool = True

    @property
    def thickness_mm(self) -> float:
        return self.thickness_in * INCH_TO_MM

    @property
    def effective_bend_radius_mm(self) -> float:
        return self.effective_bend_radius_in * INCH_TO_MM

    @property
    def die_width_mm(self) -> float:
        return self.die_width_in * INCH_TO_MM

    @property
    def half_die_width_mm(self) -> float:
        return 0.5 * self.die_width_mm

    @property
    def bend_deduction_90_mm(self) -> float:
        return self.bend_deduction_90_in * INCH_TO_MM

    @property
    def min_formed_flange_90_mm(self) -> float:
        return self.min_formed_flange_90_in * INCH_TO_MM

    @property
    def min_flat_flange_90_mm(self) -> float:
        return self.min_formed_flange_90_mm - 0.5 * self.bend_deduction_90_mm

    @property
    def bend_relief_depth_mm(self) -> float:
        return self.bend_relief_depth_in * INCH_TO_MM

    def bend_deduction_mm(self, angle_deg: float) -> float:
        """Return empirical Bend Deduction at 90 deg, or standard K-factor formula for arbitrary angle."""
        if abs(angle_deg - 90.0) <= 0.5:
            return self.bend_deduction_90_mm
        rad = math.radians(angle_deg)
        r_in = self.effective_bend_radius_mm
        t = self.thickness_mm
        ossb = (r_in + t) * math.tan(0.5 * rad)
        ba = rad * (r_in + self.k_factor * t)
        return 2.0 * ossb - ba

    def min_window_rules_mm(self) -> Tuple[float, float]:
        """Official SendCutSend Table 2: (min_window_width_mm, min_bend_to_cutout_edge_mm)."""
        dw = self.die_width_in
        if dw <= 0.50:
            return (0.450 * INCH_TO_MM, 0.55 * INCH_TO_MM)
        if dw <= 0.70:
            return (0.450 * INCH_TO_MM, 0.75 * INCH_TO_MM)
        if dw <= 1.10:
            return (0.450 * INCH_TO_MM, 1.10 * INCH_TO_MM)
        return (0.850 * INCH_TO_MM, 1.50 * INCH_TO_MM)


# Complete SendCutSend Bending Calculator catalog
_RAW_BEND_SPECS: List[BendSpec] = [
    # 5052 H32 Aluminum
    BendSpec("5052 Aluminum", 0.040, 0.45, 0.0620, 0.024, 0.472, 0.286, 0.024, 0.084, tappable=False),
    BendSpec("5052 Aluminum", 0.063, 0.42, 0.0960, 0.035, 0.472, 0.303, 0.030, 0.118, tappable=True),
    BendSpec("5052 Aluminum", 0.080, 0.48, 0.1160, 0.038, 0.472, 0.313, 0.037, 0.138, tappable=True),
    BendSpec("5052 Aluminum", 0.090, 0.37, 0.1420, 0.032, 0.472, 0.326, 0.034, 0.142, tappable=True),
    BendSpec("5052 Aluminum", 0.100, 0.40, 0.1910, 0.125, 0.630, 0.463, 0.020, 0.245, tappable=True),
    BendSpec("5052 Aluminum", 0.125, 0.44, 0.2160, 0.125, 0.630, 0.476, 0.032, 0.270, tappable=True),
    BendSpec("5052 Aluminum", 0.187, 0.43, 0.3560, 0.250, 0.984, 0.798, 0.024, 0.457, tappable=True),
    BendSpec("5052 Aluminum", 0.250, 0.42, 0.4420, 0.250, 1.575, 1.371, 0.044, 0.520, max_bend_length_in=16.0, tappable=True),
    # 304 Stainless Steel
    BendSpec("304 Stainless Steel", 0.030, 0.36, 0.0785, 0.080, 0.472, 0.294, 0.006, 0.130, tappable=False),
    BendSpec("304 Stainless Steel", 0.048, 0.36, 0.1045, 0.080, 0.472, 0.307, 0.011, 0.148, tappable=False),
    BendSpec("304 Stainless Steel", 0.060, 0.34, 0.1185, 0.070, 0.472, 0.314, 0.016, 0.150, tappable=True),
    BendSpec("304 Stainless Steel", 0.074, 0.36, 0.1370, 0.075, 0.472, 0.324, 0.021, 0.169, tappable=True),
    BendSpec("304 Stainless Steel", 0.100, 0.36, 0.2230, 0.187, 0.984, 0.732, 0.004, 0.307, tappable=True),
    BendSpec("304 Stainless Steel", 0.125, 0.38, 0.2400, 0.150, 0.984, 0.740, 0.020, 0.295, tappable=True),
    BendSpec("304 Stainless Steel", 0.187, 0.35, 0.3285, 0.130, 0.984, 0.784, 0.038, 0.337, max_bend_length_in=24.0, tappable=True),
    BendSpec("304 Stainless Steel", 0.250, 0.34, 0.4620, 0.225, 1.575, 1.381, 0.034, 0.495, max_bend_length_in=16.0, tappable=True),
    # 316 Stainless Steel
    BendSpec("316 Stainless Steel", 0.060, 0.34, 0.1185, 0.070, 0.472, 0.314, 0.016, 0.150, tappable=True),
    BendSpec("316 Stainless Steel", 0.125, 0.38, 0.2400, 0.150, 0.984, 0.740, 0.020, 0.295, tappable=True),
    BendSpec("316 Stainless Steel", 0.187, 0.35, 0.3285, 0.130, 0.984, 0.784, 0.038, 0.337, max_bend_length_in=24.0, tappable=True),
    BendSpec("316 Stainless Steel", 0.250, 0.34, 0.4620, 0.225, 1.575, 1.381, 0.034, 0.495, max_bend_length_in=16.0, tappable=True),
    # Mild Steel
    BendSpec("Mild Steel", 0.030, 0.38, 0.0610, 0.045, 0.472, 0.286, 0.015, 0.095, tappable=False),
    BendSpec("Mild Steel", 0.048, 0.38, 0.0860, 0.045, 0.472, 0.298, 0.020, 0.113, tappable=False),
    BendSpec("Mild Steel", 0.059, 0.40, 0.1080, 0.063, 0.472, 0.309, 0.020, 0.142, tappable=True),
    BendSpec("Mild Steel", 0.074, 0.40, 0.1290, 0.063, 0.472, 0.320, 0.025, 0.157, tappable=True),
    BendSpec("Mild Steel", 0.104, 0.34, 0.1815, 0.063, 0.630, 0.459, 0.028, 0.187, tappable=True),
    BendSpec("Mild Steel", 0.119, 0.38, 0.1955, 0.063, 0.630, 0.466, 0.036, 0.202, tappable=True),
    BendSpec("Mild Steel", 0.135, 0.32, 0.2440, 0.100, 0.984, 0.742, 0.028, 0.255, tappable=True),
    BendSpec("Mild Steel", 0.187, 0.36, 0.3225, 0.125, 0.984, 0.781, 0.041, 0.332, max_bend_length_in=24.0, tappable=True),
    BendSpec("Mild Steel", 0.250, 0.36, 0.4215, 0.150, 1.575, 1.361, 0.054, 0.420, max_bend_length_in=16.0, tappable=True),
    # 4130 Chromoly
    BendSpec("4130 Chromoly", 0.050, 0.38, 0.0945, 0.050, 0.472, 0.302, 0.018, 0.120, tappable=False),
    BendSpec("4130 Chromoly", 0.063, 0.41, 0.1065, 0.050, 0.472, 0.308, 0.025, 0.133, tappable=True),
    BendSpec("4130 Chromoly", 0.125, 0.43, 0.2050, 0.090, 0.984, 0.723, 0.038, 0.235, tappable=True),
    BendSpec("4130 Chromoly", 0.190, 0.37, 0.3240, 0.125, 0.984, 0.782, 0.043, 0.335, tappable=True),
    BendSpec("4130 Chromoly", 0.250, 0.36, 0.4335, 0.170, 1.575, 1.367, 0.048, 0.440, max_bend_length_in=16.0, tappable=True),
    # Brass & Copper
    BendSpec("Brass", 0.040, 0.38, 0.0740, 0.040, 0.472, 0.292, 0.018, 0.100, tappable=False),
    BendSpec("Brass", 0.063, 0.38, 0.1050, 0.040, 0.472, 0.308, 0.026, 0.123, tappable=True),
    BendSpec("Brass", 0.125, 0.36, 0.2050, 0.060, 0.630, 0.471, 0.038, 0.205, tappable=True),
    BendSpec("Copper", 0.040, 0.34, 0.0810, 0.052, 0.472, 0.296, 0.015, 0.112, tappable=False),
    BendSpec("Copper", 0.063, 0.36, 0.0990, 0.024, 0.472, 0.305, 0.029, 0.107, tappable=True),
    BendSpec("Copper", 0.125, 0.34, 0.2050, 0.050, 0.630, 0.471, 0.038, 0.195, tappable=True),
    # Titanium Grade 2 & Polycarbonate
    BendSpec("Titanium Grade 2", 0.040, 0.38, 0.0790, 0.045, 0.472, 0.295, 0.016, 0.105, tappable=False),
    BendSpec("Polycarbonate", 0.118, 0.33, 0.1950, 0.040, 0.472, 0.386, 0.083, 0.178, min_base_flange_ratio=3.0, tappable=False),
    BendSpec("Polycarbonate", 0.177, 0.33, 0.2960, 0.085, 0.984, 0.848, 0.214, 0.282, min_base_flange_ratio=3.0, tappable=False),
    BendSpec("Polycarbonate", 0.220, 0.33, 0.3670, 0.100, 0.984, 0.884, 0.235, 0.340, min_base_flange_ratio=3.0, tappable=False),
]

# Official SendCutSend Tapping Pre-Tap Pilot Chart: name -> (pilot_mm, major_mm)
SENDCUTSEND_TAPS: Dict[str, Tuple[float, float]] = {
    "M2":     (1.66, 2.00),
    "M2.5":   (2.11, 2.50),
    "M3":     (2.60, 3.00),
    "M4":     (3.41, 4.00),
    "M5":     (4.32, 5.00),
    "M6":     (5.16, 6.00),
    "4-40":   (2.32, 2.845),
    "6-32":   (3.00, 3.505),
    "8-32":   (3.51, 4.166),
    "10-32":  (4.17, 4.826),
    "1/4-20": (5.31, 6.350),
    "1/4-28": (5.62, 6.350),
    "5/16-18": (6.76, 7.938),
    "3/8-16": (8.21, 9.525),
    "1/2-13": (11.05, 12.700),
}

# SendCutSend flat size bounds (inches -> mm)
SCS_MIN_BEND_PART_MM = (0.375 * INCH_TO_MM, 1.500 * INCH_TO_MM)     # 9.525 x 38.10 mm
SCS_MIN_TAP_PART_MM  = (1.000 * INCH_TO_MM, 1.500 * INCH_TO_MM)     # 25.40 x 38.10 mm
SCS_MAX_BEND_PART_MM = (30.00 * INCH_TO_MM, 44.00 * INCH_TO_MM)     # 762.0 x 1117.6 mm
SCS_MAX_HOLE_DIA_MM  = 4.000 * INCH_TO_MM                            # 101.60 mm


def lookup_spec(material: str, thickness_in: float) -> BendSpec:
    """Resolve an official SendCutSend material/thickness row (fuzzy-matching material name)."""
    mat_norm = material.strip().lower().replace("-", " ").replace("_", " ")
    candidates = [s for s in _RAW_BEND_SPECS if mat_norm in s.material.lower() or s.material.lower() in mat_norm]
    if not candidates:
        available = sorted({s.material for s in _RAW_BEND_SPECS})
        raise ValueError(f"Unknown SendCutSend bendable material '{material}'. Available: {available}")
    best = min(candidates, key=lambda s: abs(s.thickness_in - thickness_in))
    if abs(best.thickness_in - thickness_in) > 0.006:
        avail_t = [f'{s.thickness_in:.3f}"' for s in candidates]
        raise ValueError(
            f"Thickness {thickness_in:.3f}\" not stocked for bendable {best.material}. "
            f"Official gauges: {', '.join(avail_t)}"
        )
    return best


# =============================================================================
# 2. PURE-PYTHON ISO-10303-21 STEP B-REP PARSER
# =============================================================================

def _split_top_args(arg_str: str) -> List[str]:
    """Split a STEP argument string at top-level commas (respecting nested parens & quotes)."""
    parts: List[str] = []
    depth = 0
    in_str = False
    cur: List[str] = []
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if ch == "'":
            in_str = not in_str
            cur.append(ch)
        elif not in_str:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur).strip())
    return parts


def _parse_ref_list(s: str) -> List[int]:
    return [int(m) for m in re.findall(r"#(\d+)", s)]


def _parse_single_ref(s: str) -> Optional[int]:
    m = re.search(r"#(\d+)", s)
    return int(m.group(1)) if m else None


def _parse_float_tuple(s: str) -> np.ndarray:
    s = s.strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    return np.array([float(x.strip()) for x in s.split(",") if x.strip()], dtype=float)


def _split_step_statements(data_sec: str) -> List[str]:
    """Split ISO-10303-21 DATA section on `;` outside single-quoted STEP strings (`'...'`)."""
    stmts: List[str] = []
    cur: List[str] = []
    in_str = False
    i = 0
    n = len(data_sec)
    while i < n:
        ch = data_sec[i]
        if in_str:
            cur.append(ch)
            if ch == "'":
                # STEP escapes literal apostrophe as ''
                if i + 1 < n and data_sec[i + 1] == "'":
                    cur.append("'")
                    i += 2
                    continue
                in_str = False
        else:
            if ch == "'":
                in_str = True
                cur.append(ch)
            elif ch == ";":
                stmts.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        i += 1
    if cur:
        stmts.append("".join(cur))
    return stmts


class StepBRep:
    """Analytical ISO-10303-21 STEP B-Rep extractor (exact planes, cylinders, circles, edge loops)."""

    def __init__(self, step_path: Path):
        self.path = Path(step_path)
        raw = self.path.read_text(encoding="utf-8", errors="ignore")
        # Strip /* ... */ comments
        raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
        m = re.search(r"DATA\s*;(.*)ENDSEC\s*;", raw, flags=re.S | re.I)
        if not m:
            raise ValueError(f"Invalid STEP file (no DATA section): {step_path}")
        data_sec = m.group(1)

        self.entities: Dict[int, Tuple[str, str]] = {}
        # Parse each `#id = TYPE(args);` statement respecting single-quoted strings
        for stmt in _split_step_statements(data_sec):
            stmt = stmt.strip()
            if not stmt or not stmt.startswith("#"):
                continue
            eq = stmt.find("=")
            if eq < 0:
                continue
            try:
                eid = int(stmt[1:eq].strip())
            except ValueError:
                continue
            rhs = stmt[eq + 1:].strip()
            if rhs.startswith("("):
                self.entities[eid] = ("COMPLEX", rhs)
                continue
            lp = rhs.find("(")
            rp = rhs.rfind(")")
            if lp < 0 or rp < 0:
                continue
            etype = rhs[:lp].strip().upper()
            eargs = rhs[lp + 1:rp]
            self.entities[eid] = (etype, eargs)

        self.unit_scale_mm = self._detect_unit_scale(data_sec)
        self._pt_cache: Dict[int, np.ndarray] = {}
        self._dir_cache: Dict[int, np.ndarray] = {}
        self._ax_cache: Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}

    def _detect_unit_scale(self, data_sec: str) -> float:
        """Detect length unit scale to mm from actual STEP unit entities (never raw substring match!)."""
        si_scale: Optional[float] = None
        conv_scale: Optional[float] = None

        for etype, eargs in self.entities.values():
            if etype == "CONVERSION_BASED_UNIT":
                m_cbu = re.match(r"\s*'([^']+)'", eargs)
                if m_cbu:
                    uname = m_cbu.group(1).strip().upper()
                    if uname in ("INCH", "INCHES"):
                        conv_scale = INCH_TO_MM
                    elif uname in ("FOOT", "FEET"):
                        conv_scale = 304.8
            elif etype == "SI_UNIT":
                up_a = eargs.upper().replace(" ", "")
                if ".METRE." in up_a:
                    if ".MILLI." in up_a:
                        si_scale = 1.0
                    elif ".CENTI." in up_a:
                        si_scale = 10.0
                    elif ".MICRO." in up_a:
                        si_scale = 0.001
                    elif "$,.METRE." in up_a or "*,.METRE." in up_a:
                        si_scale = 1000.0
            elif etype == "COMPLEX":
                up_c = eargs.upper()
                if "LENGTH_UNIT" in up_c:
                    m_cbu = re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']+)'", up_c)
                    if m_cbu:
                        uname = m_cbu.group(1).strip()
                        if uname in ("INCH", "INCHES"):
                            conv_scale = INCH_TO_MM
                        elif uname in ("FOOT", "FEET"):
                            conv_scale = 304.8
                    m_si = re.search(r"SI_UNIT\s*\(([^)]+)\)", up_c)
                    if m_si:
                        si_tok = m_si.group(1).replace(" ", "")
                        if ".METRE." in si_tok:
                            if ".MILLI." in si_tok:
                                si_scale = 1.0
                            elif ".CENTI." in si_tok:
                                si_scale = 10.0
                            elif ".MICRO." in si_tok:
                                si_scale = 0.001
                            elif "$,.METRE." in si_tok or "*,.METRE." in si_tok:
                                si_scale = 1000.0

        if conv_scale is not None:
            return conv_scale
        if si_scale is not None:
            return si_scale
        return 1.0

    def point(self, eid: int) -> np.ndarray:
        if eid not in self._pt_cache:
            et, args = self.entities[eid]
            if et == "VERTEX_POINT":
                ref = _parse_single_ref(_split_top_args(args)[1])
                return self.point(ref)
            a = _split_top_args(args)
            self._pt_cache[eid] = _parse_float_tuple(a[1]) * self.unit_scale_mm
        return self._pt_cache[eid]

    def direction(self, eid: int) -> np.ndarray:
        if eid not in self._dir_cache:
            _, args = self.entities[eid]
            v = _parse_float_tuple(_split_top_args(args)[1])
            n = float(np.linalg.norm(v))
            self._dir_cache[eid] = v / (n if n > 1e-12 else 1.0)
        return self._dir_cache[eid]

    def axis2(self, eid: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return (origin, z_axis, x_axis) of an AXIS2_PLACEMENT_3D."""
        if eid not in self._ax_cache:
            _, args = self.entities[eid]
            a = _split_top_args(args)
            orig = self.point(_parse_single_ref(a[1]))
            z_ax = self.direction(_parse_single_ref(a[2])) if len(a) > 2 and _parse_single_ref(a[2]) else np.array([0.0, 0.0, 1.0])
            x_ref = _parse_single_ref(a[3]) if len(a) > 3 else None
            if x_ref:
                x_ax = self.direction(x_ref)
                x_ax = x_ax - np.dot(x_ax, z_ax) * z_ax
                x_ax /= max(float(np.linalg.norm(x_ax)), 1e-12)
            else:
                tmp = np.array([1.0, 0.0, 0.0]) if abs(z_ax[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
                x_ax = np.cross(z_ax, tmp)
                x_ax /= max(float(np.linalg.norm(x_ax)), 1e-12)
            self._ax_cache[eid] = (orig, z_ax, x_ax)
        return self._ax_cache[eid]

    def sample_edge(self, oe_id: int, arc_step_deg: float = 2.0) -> Tuple[List[np.ndarray], Dict[str, Any]]:
        """Sample an ORIENTED_EDGE into ordered 3D points + analytical curve metadata."""
        _, oe_args = self.entities[oe_id]
        oa = _split_top_args(oe_args)
        ec_id = _parse_single_ref(oa[3])
        same_sense = oa[4].strip().upper() == ".T."
        _, ec_args = self.entities[ec_id]
        ea = _split_top_args(ec_args)
        v1 = self.point(_parse_single_ref(ea[1]))
        v2 = self.point(_parse_single_ref(ea[2]))
        geom_id = _parse_single_ref(ea[3])
        ec_same = ea[4].strip().upper() == ".T."
        forward = (same_sense == ec_same)
        p_start, p_end = (v1, v2) if same_sense else (v2, v1)

        gtype, gargs = self.entities[geom_id]
        # Unwrap AP214/OCCT SURFACE_CURVE / SEAM_CURVE / INTERSECTION_CURVE -> underlying 3D LINE or CIRCLE!
        while gtype in ("SURFACE_CURVE", "SEAM_CURVE", "INTERSECTION_CURVE"):
            sub_ref = _parse_single_ref(_split_top_args(gargs)[1])
            if sub_ref is None or sub_ref not in self.entities:
                break
            geom_id = sub_ref
            gtype, gargs = self.entities[geom_id]
        meta: Dict[str, Any] = {"type": gtype, "p_start": p_start, "p_end": p_end}
        if gtype == "LINE":
            return [p_start, p_end], meta

        if gtype == "CIRCLE":
            ca = _split_top_args(gargs)
            orig, z_ax, x_ax = self.axis2(_parse_single_ref(ca[1]))
            y_ax = np.cross(z_ax, x_ax)
            rad = float(ca[2]) * self.unit_scale_mm
            meta.update({"center": orig, "axis": z_ax, "radius": rad})

            def ang(pt: np.ndarray) -> float:
                d = pt - orig
                return math.atan2(float(np.dot(d, y_ax)), float(np.dot(d, x_ax)))

            is_full = float(np.linalg.norm(p_start - p_end)) < 1e-4
            if is_full:
                a0 = ang(p_start)
                sweep = (2.0 * math.pi) if forward else (-2.0 * math.pi)
                meta["is_full_circle"] = True
                meta["sweep_deg"] = 360.0
            else:
                a0 = ang(p_start)
                a1 = ang(p_end)
                if forward:
                    sweep = (a1 - a0) % (2.0 * math.pi)
                    if sweep < 1e-6:
                        sweep = 2.0 * math.pi
                else:
                    sweep = -((a0 - a1) % (2.0 * math.pi))
                    if abs(sweep) < 1e-6:
                        sweep = -2.0 * math.pi
                meta["is_full_circle"] = False
                meta["sweep_deg"] = abs(math.degrees(sweep))

            n_seg = max(4, int(math.ceil(abs(math.degrees(sweep)) / arc_step_deg)))
            pts = []
            for k in range(n_seg + 1):
                th = a0 + sweep * (k / n_seg)
                pts.append(orig + rad * (math.cos(th) * x_ax + math.sin(th) * y_ax))
            th_mid = a0 + 0.5 * sweep
            meta["p_mid"] = orig + rad * (math.cos(th_mid) * x_ax + math.sin(th_mid) * y_ax)
            return pts, meta

        # Fallback for BSPLINE or other curve types: sample control points or chord
        return [p_start, p_end], meta

    def extract_topology(self) -> Dict[str, Any]:
        """Extract all solids, shells, planar faces, cylindrical faces, and sampled loops."""
        solids = [eid for eid, (et, _) in self.entities.items() if et == "MANIFOLD_SOLID_BREP"]
        closed_shells = [eid for eid, (et, _) in self.entities.items() if et == "CLOSED_SHELL"]
        open_shells = [eid for eid, (et, _) in self.entities.items() if et == "OPEN_SHELL"]

        faces: List[Dict[str, Any]] = []
        for eid, (et, args) in self.entities.items():
            if et != "ADVANCED_FACE":
                continue
            fa = _split_top_args(args)
            bound_ids = _parse_ref_list(fa[1])
            surf_id = _parse_single_ref(fa[2])
            same_sense = fa[3].strip().upper() == ".T."
            stype, sargs = self.entities[surf_id]

            surf_info: Dict[str, Any] = {"type": stype}
            if stype == "PLANE":
                orig, normal, x_ax = self.axis2(_parse_single_ref(_split_top_args(sargs)[1]))
                out_n = normal if same_sense else -normal
                surf_info.update({"origin": orig, "normal": out_n, "x_axis": x_ax})
            elif stype == "CYLINDRICAL_SURFACE":
                sa = _split_top_args(sargs)
                orig, axis, x_ax = self.axis2(_parse_single_ref(sa[1]))
                rad = float(sa[2]) * self.unit_scale_mm
                # same_sense=True -> normal points radially OUTWARD (outer bend/boss); False -> INWARD (hole/inner bend)
                surf_info.update({
                    "origin": orig, "axis": axis, "x_axis": x_ax,
                    "radius": rad, "outward_radial": same_sense,
                })

            outer_loop: Optional[Dict[str, Any]] = None
            inner_loops: List[Dict[str, Any]] = []
            for bid in bound_ids:
                bt, bargs = self.entities[bid]
                ba = _split_top_args(bargs)
                el_id = _parse_single_ref(ba[1])
                _, el_args = self.entities[el_id]
                oe_ids = _parse_ref_list(_split_top_args(el_args)[1])
                loop_pts: List[np.ndarray] = []
                edges_meta: List[Dict[str, Any]] = []
                for oe in oe_ids:
                    epts, emeta = self.sample_edge(oe)
                    edges_meta.append(emeta)
                    if not loop_pts:
                        loop_pts.extend(epts)
                    else:
                        loop_pts.extend(epts[1:])
                loop_dict = {
                    "points": np.array(loop_pts, dtype=float) if loop_pts else np.zeros((0, 3)),
                    "edges": edges_meta,
                }
                if bt == "FACE_OUTER_BOUND" and outer_loop is None:
                    outer_loop = loop_dict
                else:
                    inner_loops.append(loop_dict)

            if outer_loop is None and inner_loops:
                outer_loop = inner_loops.pop(0)

            all_pts = outer_loop["points"] if outer_loop is not None else np.zeros((0, 3))
            area = 0.0
            if stype == "PLANE" and len(all_pts) >= 3:
                area = _polygon_area_3d(all_pts, surf_info["normal"])
                for il in inner_loops:
                    if len(il["points"]) >= 3:
                        area -= abs(_polygon_area_3d(il["points"], surf_info["normal"]))
                area = abs(area)

            faces.append({
                "id": eid,
                "surface": surf_info,
                "outer_loop": outer_loop,
                "inner_loops": inner_loops,
                "area": area,
                "points": all_pts,
            })

        return {
            "solids": solids,
            "closed_shells": closed_shells,
            "open_shells": open_shells,
            "faces": faces,
            "unit_scale_mm": self.unit_scale_mm,
        }


def _polygon_area_3d(pts: np.ndarray, normal: np.ndarray) -> float:
    if len(pts) < 3:
        return 0.0
    p0 = pts[0]
    v1 = pts[1:-1] - p0
    v2 = pts[2:] - p0
    cross = np.cross(v1, v2)
    return 0.5 * float(np.sum(np.dot(cross, normal)))


def _point_to_segment_dist_2d(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    ab = b - a
    denom = float(np.dot(ab, ab))
    if denom < 1e-12:
        return float(np.linalg.norm(p - a))
    t = max(0.0, min(1.0, float(np.dot(p - a, ab)) / denom))
    proj = a + t * ab
    return float(np.linalg.norm(p - proj))


def _dist_point_to_polyline_2d(p: np.ndarray, poly: np.ndarray, exclude_mask: Optional[Sequence[bool]] = None) -> float:
    best = float("inf")
    n = len(poly)
    for i in range(n - 1):
        if exclude_mask is not None and exclude_mask[i]:
            continue
        d = _point_to_segment_dist_2d(p, poly[i], poly[i + 1])
        if d < best:
            best = d
    return best


# =============================================================================
# 3. 2D DXF PARSER & EXACT SENDCUTSEND FLAT-PATTERN DXF WRITER
# =============================================================================

def parse_dxf(dxf_path: Path) -> Dict[str, Any]:
    """Lightweight pure-Python ASCII DXF parser for LINE, ARC, CIRCLE, LWPOLYLINE, TEXT/SPLINE."""
    lines = Path(dxf_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    pairs: List[Tuple[int, str]] = []
    i = 0
    while i + 1 < len(lines):
        try:
            code = int(lines[i].strip())
        except ValueError:
            i += 1
            continue
        val = lines[i + 1].strip()
        pairs.append((code, val))
        i += 2

    in_entities = False
    entities: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    units_code: Optional[int] = None

    idx = 0
    while idx < len(pairs):
        code, val = pairs[idx]
        if code == 9 and val.upper() == "$INSUNITS" and idx + 1 < len(pairs):
            try:
                units_code = int(pairs[idx + 1][1])
            except ValueError:
                pass
        if code == 2 and val.upper() == "ENTITIES":
            in_entities = True
            idx += 1
            continue
        if in_entities and code == 0 and val.upper() == "ENDSEC":
            if cur:
                entities.append(cur)
                cur = None
            break
        if in_entities:
            if code == 0:
                if cur:
                    entities.append(cur)
                cur = {"type": val.upper(), "layer": "0", "data": []}
            elif cur is not None:
                if code == 8:
                    cur["layer"] = val
                else:
                    cur["data"].append((code, val))
        idx += 1

    # Convert entity dicts to geometric primitives
    scale = INCH_TO_MM if units_code == 1 else 1.0  # 4=mm, 1=in, default mm
    parsed: List[Dict[str, Any]] = []
    for e in entities:
        et = e["type"]
        layer = e["layer"]
        dmap: Dict[int, List[str]] = {}
        for c, v in e["data"]:
            dmap.setdefault(c, []).append(v)

        def fget(c: int, default: float = 0.0) -> float:
            return float(dmap[c][0]) * scale if c in dmap else default

        if et == "LINE":
            p0 = np.array([fget(10), fget(20)], dtype=float)
            p1 = np.array([fget(11), fget(21)], dtype=float)
            parsed.append({"type": "LINE", "layer": layer, "p0": p0, "p1": p1})
        elif et == "CIRCLE":
            ctr = np.array([fget(10), fget(20)], dtype=float)
            rad = fget(40)
            parsed.append({"type": "CIRCLE", "layer": layer, "center": ctr, "radius": rad})
        elif et == "ARC":
            ctr = np.array([fget(10), fget(20)], dtype=float)
            rad = fget(40)
            a0 = float(dmap[50][0]) if 50 in dmap else 0.0
            a1 = float(dmap[51][0]) if 51 in dmap else 360.0
            p0 = ctr + rad * np.array([math.cos(math.radians(a0)), math.sin(math.radians(a0))])
            p1 = ctr + rad * np.array([math.cos(math.radians(a1)), math.sin(math.radians(a1))])
            parsed.append({"type": "ARC", "layer": layer, "center": ctr, "radius": rad, "a0": a0, "a1": a1, "p0": p0, "p1": p1})
        elif et == "LWPOLYLINE":
            xs = [float(v) * scale for v in dmap.get(10, [])]
            ys = [float(v) * scale for v in dmap.get(20, [])]
            closed = bool(int(dmap.get(70, ["0"])[0]) & 1)
            pts = [np.array([x, y], dtype=float) for x, y in zip(xs, ys)]
            if closed and len(pts) >= 2:
                pts.append(pts[0])
            for k in range(len(pts) - 1):
                parsed.append({"type": "LINE", "layer": layer, "p0": pts[k], "p1": pts[k + 1]})
        else:
            parsed.append({"type": et, "layer": layer})

    return {"units_code": units_code, "scale_mm": scale, "entities": parsed}


def write_sendcutsend_dxf(
    out_path: Path,
    outer_segments: Sequence[Dict[str, Any]],
    holes: Sequence[Dict[str, Any]],
    bend_lines: Sequence[Dict[str, Any]],
) -> Path:
    """Write a clean ASCII R12/R2000 DXF in millimeters (INSUNITS=4) ready for SendCutSend upload.

    Layers:
      - `CUT`  (ACI 7 white): Closed outer perimeter & circular through-holes
      - `BEND` (ACI 6 magenta, DASHED): Straight bend centerlines (exact SendCutSend convention)
    """
    out: List[str] = [
        "0", "SECTION", "2", "HEADER",
        "9", "$ACADVER", "1", "AC1015",
        "9", "$INSUNITS", "70", "4",
        "0", "ENDSEC",
        "0", "SECTION", "2", "TABLES",
        "0", "TABLE", "2", "LTYPE", "70", "2",
        "0", "LTYPE", "2", "CONTINUOUS", "70", "0", "3", "Solid line", "72", "65", "73", "0", "40", "0.0",
        "0", "LTYPE", "2", "DASHED", "70", "0", "3", "Dashed __ __ __", "72", "65", "73", "2", "40", "6.0", "49", "4.0", "49", "-2.0",
        "0", "ENDTAB",
        "0", "TABLE", "2", "LAYER", "70", "2",
        "0", "LAYER", "2", "CUT", "70", "0", "62", "7", "6", "CONTINUOUS",
        "0", "LAYER", "2", "BEND", "70", "0", "62", "6", "6", "DASHED",
        "0", "ENDTAB",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
    ]

    for seg in outer_segments:
        if seg["type"] == "LINE":
            p0, p1 = seg["p0"], seg["p1"]
            if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) < 1e-4:
                continue
            out.extend([
                "0", "LINE", "8", "CUT",
                "10", f"{p0[0]:.6f}", "20", f"{p0[1]:.6f}", "30", "0.0",
                "11", f"{p1[0]:.6f}", "21", f"{p1[1]:.6f}", "31", "0.0",
            ])
        elif seg["type"] == "ARC":
            c = seg["center"]
            r = seg["radius"]
            a0 = seg["a0"] % 360.0
            a1 = seg["a1"] % 360.0
            out.extend([
                "0", "ARC", "8", "CUT",
                "10", f"{c[0]:.6f}", "20", f"{c[1]:.6f}", "30", "0.0",
                "40", f"{r:.6f}", "50", f"{a0:.6f}", "51", f"{a1:.6f}",
            ])

    for h in holes:
        c = h["center"]
        r = h["radius"]
        out.extend([
            "0", "CIRCLE", "8", "CUT",
            "10", f"{c[0]:.6f}", "20", f"{c[1]:.6f}", "30", "0.0",
            "40", f"{r:.6f}",
        ])

    for b in bend_lines:
        p0, p1 = b["p0"], b["p1"]
        out.extend([
            "0", "LINE", "8", "BEND",
            "10", f"{p0[0]:.6f}", "20", f"{p0[1]:.6f}", "30", "0.0",
            "11", f"{p1[0]:.6f}", "21", f"{p1[1]:.6f}", "31", "0.0",
        ])

    out.extend(["0", "ENDSEC", "0", "EOF"])
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return out_path


# =============================================================================
# 4. ANALYTICAL 9-GATE SENDCUTSEND SHEET-METAL DFM AUDITOR
# =============================================================================

@dataclass
class CheckResult:
    gate: str
    title: str
    status: str  # PASS, WARN, FAIL, CRIT
    measured: str
    limit: str
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate": self.gate,
            "title": self.title,
            "status": self.status,
            "measured": self.measured,
            "limit": self.limit,
            "detail": self.detail,
        }


def _build_local_frame(normal: np.ndarray, bend_axis: Optional[np.ndarray] = None) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build orthonormal (u, v, n) frame on a planar flange; if bend_axis given, u = bend_axis."""
    n = normal / max(float(np.linalg.norm(normal)), 1e-12)
    if bend_axis is not None:
        u = bend_axis - np.dot(bend_axis, n) * n
        un = float(np.linalg.norm(u))
        if un > 1e-6:
            u = u / un
            v = np.cross(n, u)
            v /= max(float(np.linalg.norm(v)), 1e-12)
            return u, v, n
    tmp = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n, tmp)
    u /= max(float(np.linalg.norm(u)), 1e-12)
    v = np.cross(n, u)
    return u, v, n


def audit_sendcutsend_sheetmetal(
    step_path: Path,
    material: str = "5052 Aluminum",
    thickness_in: float = 0.125,
    *,
    dxf_path: Optional[Path] = None,
    export_dxf_path: Optional[Path] = None,
    declared_taps: Optional[Sequence[str]] = None,
    plot_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run all 9 official SendCutSend Sheet-Metal DFM gates on an analytical `.step` (and optional `.dxf`)."""
    spec = lookup_spec(material, thickness_in)
    T_spec = spec.thickness_mm
    brep = StepBRep(step_path)
    topo = brep.extract_topology()
    checks: List[CheckResult] = []
    tap_set = {t.strip().upper() for t in (declared_taps or []) if t.strip()}

    def add(gate: str, title: str, status: str, measured: str, limit: str, detail: str) -> None:
        checks.append(CheckResult(gate, title, status, measured, limit, detail))

    # -------------------------------------------------------------------------
    # GATE S1: Single Solid Sheet Metal Body & Valid Units
    # -------------------------------------------------------------------------
    n_solids = len(topo["solids"])
    n_closed = len(topo["closed_shells"])
    n_open = len(topo["open_shells"])
    if n_solids == 1 and n_closed == 1 and n_open == 0:
        add("S1", "STEP Solid Integrity", "PASS",
            f"1 solid, 1 closed shell, 0 open shells (scale={topo['unit_scale_mm']:.3f} mm)",
            "Exact 1 watertight sheet-metal solid",
            "Clean single-body manifold STEP ready for SendCutSend import.")
    else:
        add("S1", "STEP Solid Integrity", "CRIT",
            f"{n_solids} solids, {n_closed} closed shells, {n_open} open shells",
            "Exact 1 watertight sheet-metal solid",
            "SendCutSend requires exactly 1 watertight sheet-metal solid body per STEP file.")

    # -------------------------------------------------------------------------
    # GATE S2: Uniform Stock Thickness & Orthogonal Laser Cut Edges
    # -------------------------------------------------------------------------
    planar_faces = [f for f in topo["faces"] if f["surface"]["type"] == "PLANE"]
    cyl_faces = [f for f in topo["faces"] if f["surface"]["type"] == "CYLINDRICAL_SURFACE"]
    other_faces = [f for f in topo["faces"] if f["surface"]["type"] not in ("PLANE", "CYLINDRICAL_SURFACE")]

    # Cluster planar faces into opposing parallel sheet pairs (flanges!)
    # A flange face has large area (> 4 * T^2) and a directly opposing parallel face separated by ~T_spec!
    flanges: List[Dict[str, Any]] = []
    used_plane_ids = set()
    # Sort planar faces largest area first; exclude thin cut-edge walls orthogonal to an already-paired flange!
    sorted_planes = sorted(planar_faces, key=lambda f: -f["area"])
    max_sheet_sep = max(3.0 * T_spec, 15.0)
    for fa in sorted_planes:
        if fa["id"] in used_plane_ids or fa["area"] < 4.0 * (T_spec ** 2):
            continue
        na = fa["surface"]["normal"]
        # Skip thin laser-cut perimeter edge faces (orthogonal to a larger flange and narrow in flange-normal direction)
        is_cut_edge = False
        for existing in flanges:
            if abs(float(np.dot(na, existing["normal"]))) < 0.02:
                pts_a = fa["points"]
                if len(pts_a) > 0:
                    span_n = float(np.ptp((pts_a - existing["face_a"]["surface"]["origin"]) @ existing["normal"]))
                    if span_n <= existing["thickness_mm"] + 0.25:
                        is_cut_edge = True
                        break
        if is_cut_edge:
            continue
        pa = fa["surface"]["origin"]
        best_fb = None
        best_t_err = 1e9
        for fb in sorted_planes:
            if fb["id"] == fa["id"] or fb["id"] in used_plane_ids:
                continue
            nb = fb["surface"]["normal"]
            if float(np.dot(na, nb)) > -0.999:
                continue
            # Signed inward separation: na points outward from fa, so fb is in -na direction
            sep = float(np.dot(pa - fb["surface"]["origin"], na))
            if sep <= 0.2 or sep > max_sheet_sep:
                continue
            # Check bounding overlap in plane of fa
            pts_a = fa["points"]
            pts_b = fb["points"]
            if len(pts_a) == 0 or len(pts_b) == 0:
                continue
            u, v, _ = _build_local_frame(na)
            au, av = pts_a @ u, pts_a @ v
            bu, bv = pts_b @ u, pts_b @ v
            ov_u = min(au.max(), bu.max()) - max(au.min(), bu.min())
            ov_v = min(av.max(), bv.max()) - max(av.min(), bv.min())
            if ov_u < 2.0 or ov_v < 2.0:
                continue
            if abs(sep - T_spec) < best_t_err:
                best_t_err = abs(sep - T_spec)
                best_fb = (fb, sep)
        if best_fb is not None:
            fb, sep = best_fb
            used_plane_ids.add(fa["id"])
            used_plane_ids.add(fb["id"])
            flanges.append({
                "id": len(flanges),
                "face_a": fa,
                "face_b": fb,
                "thickness_mm": sep,
                "normal": na,  # canonical normal (points out of face_a)
            })

    flange_thicknesses = [fl["thickness_mm"] for fl in flanges]
    if not flanges:
        add("S2", "Uniform Stock Thickness", "CRIT",
            "0 opposing flange pairs found", f"{T_spec:.3f} mm ({spec.thickness_in:.3f}\") ± 0.05 mm",
            "No constant-thickness sheet metal flanges detected in STEP body.")
    else:
        t_min, t_max = min(flange_thicknesses), max(flange_thicknesses)
        t_err = max(abs(t - T_spec) for t in flange_thicknesses)
        t_spread = t_max - t_min
        if t_err <= 0.05 and t_spread <= 0.03:
            add("S2", "Uniform Stock Thickness", "PASS",
                f"{t_min:.3f}–{t_max:.3f} mm across {len(flanges)} flanges",
                f"{T_spec:.3f} mm ({spec.thickness_in:.3f}\" {spec.material}) ± 0.05 mm",
                "100% uniform stock thickness matching SendCutSend catalog gauge.")
        else:
            add("S2", "Uniform Stock Thickness", "FAIL",
                f"{t_min:.3f}–{t_max:.3f} mm (err={t_err:.3f} mm, spread={t_spread:.3f} mm)",
                f"{T_spec:.3f} mm ({spec.thickness_in:.3f}\") ± 0.05 mm",
                "Non-uniform or off-gauge thickness; SendCutSend requires exact uniform stock gauge.")

    # Verify all remaining planar cut-edge faces are strictly orthogonal to at least one flange normal (0 bevels!)
    skew_edges = []
    flange_normals = [fl["normal"] for fl in flanges]
    for pf in planar_faces:
        if pf["id"] in used_plane_ids:
            continue
        pn = pf["surface"]["normal"]
        # Cut-edge planar face must be orthogonal (|dot| < 0.01 -> within 0.57 deg) to at least one flange normal
        min_dot = min((abs(float(np.dot(pn, fn))) for fn in flange_normals), default=1.0)
        if min_dot > 0.015:
            skew_edges.append((pf["id"], math.degrees(math.asin(min(1.0, min_dot)))))
    if not skew_edges and not other_faces:
        add("S2b", "Orthogonal Laser Cut Edges", "PASS",
            f"{len(planar_faces) - len(used_plane_ids)} planar cut edges, 0 bevels/splines",
            "All cut edges 90.0° ± 0.9° to flange normal",
            "Every perimeter cut edge is perpendicular to sheet face (laser-cuttable & STEP-unfoldable).")
    else:
        add("S2b", "Orthogonal Laser Cut Edges", "FAIL",
            f"{len(skew_edges)} beveled planar faces, {len(other_faces)} freeform faces",
            "0 beveled/freeform faces on sheet metal laser edges",
            f"Detected non-orthogonal cut faces: {skew_edges[:5]}. Remove 3D chamfers/bevels on cut edges.")

    # -------------------------------------------------------------------------
    # GATE S3: Concentric Cylindrical Bend Recognition & SendCutSend Radius Match
    # -------------------------------------------------------------------------
    # Classify cylindrical faces:
    #   - BEND faces: concentric pairs (inner outward_radial=False, outer outward_radial=True) with R_out - R_in ≈ T
    #   - THROUGH-HOLE faces: inward cylindrical faces (outward_radial=False) with full 360° circular loops & axial height ≈ T
    #   - OUTER-ARC laser edges: cylindrical faces whose axis is PARALLEL to a flange normal & height ≈ T!
    bends: List[Dict[str, Any]] = []
    holes: List[Dict[str, Any]] = []
    used_cyl_ids = set()

    # First identify concentric bend pairs (axis perpendicular to TWO distinct flange normals!)
    for i, c_in in enumerate(cyl_faces):
        if c_in["id"] in used_cyl_ids or c_in["surface"]["outward_radial"]:
            continue
        ax_i = c_in["surface"]["axis"]
        # A bend axis is perpendicular to at least 2 distinct flange normals (dot ≈ 0)!
        perp_flanges = [fl for fl in flanges if abs(float(np.dot(ax_i, fl["normal"]))) < 0.02]
        if len(perp_flanges) < 2:
            continue
        # Look for matching concentric outer cylindrical face
        best_out = None
        for c_out in cyl_faces:
            if c_out["id"] in used_cyl_ids or not c_out["surface"]["outward_radial"]:
                continue
            ax_o = c_out["surface"]["axis"]
            if abs(float(np.dot(ax_i, ax_o))) < 0.999:
                continue
            # Distance between cylinder axes
            dp = c_out["surface"]["origin"] - c_in["surface"]["origin"]
            ax_dist = float(np.linalg.norm(dp - np.dot(dp, ax_i) * ax_i))
            if ax_dist > 0.08:
                continue
            r_in = c_in["surface"]["radius"]
            r_out = c_out["surface"]["radius"]
            t_ref = float(np.median(flange_thicknesses)) if flange_thicknesses else T_spec
            if abs((r_out - r_in) - t_ref) < 0.30:
                best_out = c_out
                break
        if best_out is not None:
            used_cyl_ids.add(c_in["id"])
            used_cyl_ids.add(best_out["id"])
            # Measure bend span along axis and angular sweep from its circle edges
            pts = np.vstack([c_in["points"], best_out["points"]])
            proj_ax = (pts - c_in["surface"]["origin"]) @ ax_i
            bend_len = float(proj_ax.max() - proj_ax.min())
            sweeps = [e.get("sweep_deg", 0.0) for e in c_in["outer_loop"]["edges"] if e["type"] == "CIRCLE"]
            angle_deg = max(sweeps) if sweeps else 90.0

            # Match the two flanges adjacent to this bend!
            # For each perpendicular flange, orient normal consistently relative to bend center (pointing AWAY from bend center = outer face)
            r_in = c_in["surface"]["radius"]
            r_out = best_out["surface"]["radius"]
            ctr = c_in["surface"]["origin"]
            adj_flanges = []
            for fl in perp_flanges:
                # Check which face (face_a or face_b) sits at radial distance R_out from bend axis!
                for f_out, f_in in [(fl["face_a"], fl["face_b"]), (fl["face_b"], fl["face_a"])]:
                    n_out = f_out["surface"]["normal"]
                    # Radial distance from bend axis to plane of f_out along n_out
                    d_plane = float(np.dot(f_out["surface"]["origin"] - ctr, n_out))
                    if abs(d_plane - r_out) < 0.15:
                        # Direction along flange AWAY from bend center: tangent = cross(n_out, ax) or -cross
                        t_dir = np.cross(n_out, ax_i)
                        t_dir /= max(float(np.linalg.norm(t_dir)), 1e-12)
                        # Pick sign pointing into flange points!
                        f_pts = f_out["points"]
                        if float(np.mean((f_pts - ctr) @ t_dir)) < 0:
                            t_dir = -t_dir
                        # Verify flange actually touches the bend line (min projection near 0)
                        s_vals = (f_pts - ctr) @ t_dir
                        if s_vals.min() < r_out + 1.0:
                            adj_flanges.append({
                                "flange": fl,
                                "outer_face": f_out,
                                "inner_face": f_in,
                                "outer_normal": n_out,
                                "dir_from_bend": t_dir,
                                "s_min_from_ctr": float(s_vals.min()),
                                "s_max_from_ctr": float(s_vals.max()),
                            })
                            break

            bends.append({
                "id": len(bends),
                "center": ctr,
                "axis": ax_i,
                "axis_min": float(proj_ax.min()),
                "axis_max": float(proj_ax.max()),
                "length_mm": bend_len,
                "angle_deg": angle_deg,
                "r_in_mm": r_in,
                "r_out_mm": r_out,
                "thickness_mm": r_out - r_in,
                "flanges": adj_flanges,
            })

    # Now classify remaining cylindrical faces -> through-holes vs perimeter arc cuts
    for cf in cyl_faces:
        if cf["id"] in used_cyl_ids:
            continue
        ax = cf["surface"]["axis"]
        # Find parent flange whose normal is parallel to hole axis
        parent_fl = None
        for fl in flanges:
            if abs(float(np.dot(ax, fl["normal"]))) > 0.999:
                # Check if cylinder lies within flange's axial Z-span
                pts = cf["points"]
                if len(pts) == 0:
                    continue
                proj_n = (pts - fl["face_a"]["surface"]["origin"]) @ fl["normal"]
                # face_a at 0, face_b at -T
                if proj_n.max() <= 0.15 and proj_n.min() >= -(fl["thickness_mm"] + 0.15):
                    parent_fl = fl
                    break
        if parent_fl is None:
            continue
        pts = cf["points"]
        proj_ax = (pts - cf["surface"]["origin"]) @ ax
        h_span = float(proj_ax.max() - proj_ax.min())
        # Check if full 360° closed hole (either full circle edges or two 180° semicircles -> group by axis!)
        if not cf["surface"]["outward_radial"]:
            # Group split-cylinder halves (e.g., SolidCraft splits cylinder seams into 1 or 2 faces)
            ctr = cf["surface"]["origin"]
            rad = cf["surface"]["radius"]
            matched = False
            for h in holes:
                if h["flange_id"] == parent_fl["id"] and abs(h["radius_mm"] - rad) < 0.05:
                    dp = ctr - h["center"]
                    ax_d = float(np.linalg.norm(dp - np.dot(dp, h["axis"]) * h["axis"]))
                    if ax_d < 0.05:
                        h["sweep_deg"] += sum(e.get("sweep_deg", 0.0) for e in cf["outer_loop"]["edges"] if e["type"] == "CIRCLE") * 0.5
                        h["height_mm"] = max(h["height_mm"], h_span)
                        matched = True
                        break
            if not matched:
                circ_edges = [e for e in cf["outer_loop"]["edges"] if e["type"] == "CIRCLE"]
                sweep_tot = sum(e.get("sweep_deg", 0.0) for e in circ_edges) * 0.5
                holes.append({
                    "flange_id": parent_fl["id"],
                    "flange": parent_fl,
                    "center": ctr,
                    "axis": ax,
                    "radius_mm": rad,
                    "diameter_mm": 2.0 * rad,
                    "height_mm": h_span,
                    "sweep_deg": sweep_tot,
                    "perpendicular_err_deg": math.degrees(math.acos(min(1.0, abs(float(np.dot(ax, parent_fl["normal"])))))),
                })

    # Keep only genuine full-circle through-holes (sweep >= 350 deg; smaller inward arcs are laser corner fillets!)
    through_holes = [h for h in holes if h["sweep_deg"] >= 350.0]

    # Evaluate Gate S3 (Bends)
    if not bends:
        add("S3", "Bend Recognition & Radius Match", "WARN",
            "0 bends detected (flat laser-cut part)",
            f"R_in={spec.effective_bend_radius_mm:.3f} mm ({spec.effective_bend_radius_in:.3f}\"), angle<=130°",
            "Part has no formed bends; evaluated as flat sheet.")
    else:
        s3_bad = []
        s3_msgs = []
        for b in bends:
            r_err = abs(b["r_in_mm"] - spec.effective_bend_radius_mm)
            t_err = abs(b["thickness_mm"] - T_spec)
            s3_msgs.append(
                f"Bend#{b['id']}: {b['angle_deg']:.1f}°, R_in={b['r_in_mm']:.3f}mm ({b['r_in_mm']/INCH_TO_MM:.3f}\"), "
                f"R_out={b['r_out_mm']:.3f}mm, L={b['length_mm']:.2f}mm"
            )
            if b["angle_deg"] > spec.max_bend_angle_deg + 0.5:
                s3_bad.append(f"Bend#{b['id']} angle {b['angle_deg']:.1f}° > {spec.max_bend_angle_deg}° max")
            if r_err > 0.15:
                s3_bad.append(
                    f"Bend#{b['id']} R_in={b['r_in_mm']:.3f}mm != SendCutSend {spec.effective_bend_radius_mm:.3f}mm "
                    f"({spec.effective_bend_radius_in:.3f}\")"
                )
            if t_err > 0.05:
                s3_bad.append(f"Bend#{b['id']} non-concentric wall {b['thickness_mm']:.3f}mm != {T_spec:.3f}mm")
            if b["length_mm"] > spec.max_bend_length_in * INCH_TO_MM:
                s3_bad.append(f"Bend#{b['id']} length {b['length_mm']/INCH_TO_MM:.2f}\" > {spec.max_bend_length_in}\" max")
        add("S3", "Bend Recognition & Radius Match", "FAIL" if s3_bad else "PASS",
            "; ".join(s3_msgs),
            f"R_in={spec.effective_bend_radius_mm:.3f} mm ({spec.effective_bend_radius_in:.3f}\") ± 0.15 mm, <=130°",
            "; ".join(s3_bad) if s3_bad else "Exact concentric bend radii matching SendCutSend STEP unfolder specs.")

    # -------------------------------------------------------------------------
    # GATE S4: Min Formed Flange Length (Every Station!) & Base-to-Flange Ratio
    # -------------------------------------------------------------------------
    flange_reports: List[Dict[str, Any]] = []
    s4_bad = []
    for b in bends:
        bd_mm = spec.bend_deduction_mm(b["angle_deg"])
        ossb_mm = (b["r_in_mm"] + T_spec) * math.tan(0.5 * math.radians(b["angle_deg"]))
        fl_lengths_max = []
        for bf in b["flanges"]:
            # Project outer face loop points into (y_along_bend, d_oml) where d_oml = distance from OML corner!
            # Since `ctr` is at distance `r_out` from BOTH outer planes, for 90 deg OML is at s = -r_out from ctr!
            # General angle: s_oml = -ossb_mm + (b["r_in_mm"] + T_spec) * sin? For 90 deg: tan(45)=1 -> s_oml = -r_out!
            # Even simpler: the OML line is the intersection of the two outer planes, located at s = -r_out * tan(angle/2) from ctr!
            s_oml = -b["r_out_mm"] * math.tan(0.5 * math.radians(b["angle_deg"]))
            pts = bf["outer_face"]["points"]
            y_vals = (pts - b["center"]) @ b["axis"]
            d_oml_vals = ((pts - b["center"]) @ bf["dir_from_bend"]) - s_oml

            max_oml = float(d_oml_vals.max())
            fl_lengths_max.append(max_oml)

            # Sample flange height at every 1.0 mm station along the bend span [axis_min + 0.5, axis_max - 0.5]
            # to catch U-notches or tapered flanges dipping below Min Formed Flange Length!
            n_stat = max(10, int(round(b["length_mm"])))
            y_grid = np.linspace(b["axis_min"] + 0.5, b["axis_max"] - 0.5, n_stat)
            station_heights = []
            for yq in y_grid:
                # Find all segments crossing y = yq and take the maximum d_oml (outermost material boundary at yq)
                best_h = 0.0
                for k in range(len(y_vals) - 1):
                    y0, y1 = y_vals[k], y_vals[k + 1]
                    if (y0 <= yq <= y1) or (y1 <= yq <= y0):
                        if abs(y1 - y0) < 1e-9:
                            h = max(d_oml_vals[k], d_oml_vals[k + 1])
                        else:
                            t_seg = (yq - y0) / (y1 - y0)
                            h = d_oml_vals[k] + t_seg * (d_oml_vals[k + 1] - d_oml_vals[k])
                        if h > best_h:
                            best_h = h
                station_heights.append(best_h)
            min_station_h = min(station_heights) if station_heights else 0.0
            bf["oml_max_mm"] = max_oml
            bf["oml_min_station_mm"] = min_station_h
            bf["s_oml"] = s_oml
            bf["bd_mm"] = bd_mm

            flange_reports.append({
                "flange_id": bf["flange"]["id"],
                "max_formed_mm": round(max_oml, 3),
                "min_formed_along_bend_mm": round(min_station_h, 3),
                "min_flat_from_bendline_mm": round(min_station_h - 0.5 * bd_mm, 3),
            })
            if min_station_h < spec.min_formed_flange_90_mm - 0.05:
                s4_bad.append(
                    f"Flange#{bf['flange']['id']} min formed height {min_station_h:.2f}mm ({min_station_h/INCH_TO_MM:.3f}\") "
                    f"< {spec.min_formed_flange_90_mm:.2f}mm ({spec.min_formed_flange_90_in:.3f}\") min"
                )
        if len(fl_lengths_max) == 2:
            ratio = max(fl_lengths_max) / max(min(fl_lengths_max), 1e-6)
            b["base_flange_ratio"] = ratio
            if ratio < spec.min_base_flange_ratio - 0.01:
                s4_bad.append(
                    f"Bend#{b['id']} base:flange ratio {ratio:.2f}:1 < {spec.min_base_flange_ratio:.1f}:1 SendCutSend min"
                )
    if bends:
        if flange_reports:
            min_fl_all = min(r["min_formed_along_bend_mm"] for r in flange_reports)
            ratios = [b.get("base_flange_ratio", 0.0) for b in bends]
            add("S4", "Min Flange Height & 2:1 Ratio", "FAIL" if s4_bad else "PASS",
                f"min formed={min_fl_all:.2f} mm ({min_fl_all/INCH_TO_MM:.3f}\"), ratio={min(ratios):.2f}:1",
                f">= {spec.min_formed_flange_90_mm:.2f} mm ({spec.min_formed_flange_90_in:.3f}\") everywhere, >= {spec.min_base_flange_ratio:.1f}:1",
                "; ".join(s4_bad) if s4_bad else "100% of bend length meets SendCutSend minimum formed flange height & 2:1 ratio.")
        else:
            add("S4", "Min Flange Height & 2:1 Ratio", "FAIL",
                "0 matched flanges on bend(s)",
                f">= {spec.min_formed_flange_90_mm:.2f} mm ({spec.min_formed_flange_90_in:.3f}\") everywhere",
                "Detected bend cylinder(s) but could not match planar flanges to measure formed height.")

    # -------------------------------------------------------------------------
    # GATE S6: Through-Hole Perpendicularity, Laser Min & Tapping Pilot Check
    # (Evaluated before S5 so we know whether tapping min-part-size 1.0"x1.5" applies!)
    # -------------------------------------------------------------------------
    s6_fail = []
    s6_warn = []
    hole_reports: List[Dict[str, Any]] = []
    has_tapped_holes = False
    is_aluminum = "aluminum" in spec.material.lower()

    for hi, h in enumerate(through_holes):
        dia = h["diameter_mm"]
        # Match SendCutSend tapping pilot chart
        matched_tap = None
        for tname, (pilot_mm, major_mm) in SENDCUTSEND_TAPS.items():
            if abs(dia - pilot_mm) <= 0.06:
                if (not tap_set) or (tname.upper() in tap_set):
                    matched_tap = (tname, pilot_mm, major_mm)
                    break
        is_tap = matched_tap is not None
        if is_tap:
            has_tapped_holes = True
        h["tap"] = matched_tap

        # Check perpendicularity & full thickness
        if h["perpendicular_err_deg"] > 0.5:
            s6_fail.append(f"Hole#{hi} skewed {h['perpendicular_err_deg']:.2f}° from flange normal")
        if abs(h["height_mm"] - T_spec) > 0.12:
            s6_fail.append(f"Hole#{hi} depth {h['height_mm']:.2f}mm != stock thickness {T_spec:.2f}mm (blind hole!)")
        if dia > SCS_MAX_HOLE_DIA_MM:
            s6_fail.append(f"Hole#{hi} Ø{dia:.2f}mm > 4.00\" max")
        if dia < 0.50 * T_spec - 0.02:
            s6_fail.append(f"Hole#{hi} Ø{dia:.2f}mm < 50% thickness ({0.5*T_spec:.2f}mm hard laser min)")
        elif is_tap and not spec.tappable:
            s6_fail.append(f"Hole#{hi} tapped {matched_tap[0]} not supported on {spec.thickness_in:.3f}\" {spec.material}")
        elif (not is_tap) and is_aluminum and dia < T_spec - 0.02:
            s6_warn.append(f"Hole#{hi} untapped Ø{dia:.2f}mm < 100% thickness ({T_spec:.2f}mm aluminum quality rec.)")

        hole_reports.append({
            "id": hi,
            "flange_id": h["flange_id"],
            "diameter_mm": round(dia, 3),
            "diameter_in": round(dia / INCH_TO_MM, 4),
            "height_mm": round(h["height_mm"], 3),
            "tap_spec": matched_tap[0] if matched_tap else None,
            "tap_major_mm": matched_tap[2] if matched_tap else None,
            "pct_thickness": round(100.0 * dia / T_spec, 1),
        })

    s6_status = "FAIL" if s6_fail else ("WARN" if s6_warn else "PASS")
    tap_cnt = sum(1 for r in hole_reports if r["tap_spec"])
    clr_cnt = len(hole_reports) - tap_cnt
    add("S6", "Holes, Laser Min & Tapping Spec", s6_status,
        f"{len(hole_reports)} through-holes ({tap_cnt} tapped, {clr_cnt} clearance)",
        f"Ø >= {0.5*T_spec:.2f} mm hard ({T_spec:.2f} mm Al rec.), exact tap pilot ±0.06 mm",
        "; ".join(s6_fail + s6_warn) if (s6_fail or s6_warn) else "All holes perpendicular, full-through, and compliant with SendCutSend laser & tapping charts.")

    # -------------------------------------------------------------------------
    # GATE S5: Unfolded Flat Pattern Bounding Box
    # -------------------------------------------------------------------------
    flat_w_mm = 0.0
    flat_l_mm = 0.0
    if bends and len(bends) == 1 and len(bends[0]["flanges"]) == 2:
        b0 = bends[0]
        flat_w_mm = b0["length_mm"]
        # Also check full width across both flanges along bend axis
        for bf in b0["flanges"]:
            ys = (bf["outer_face"]["points"] - b0["center"]) @ b0["axis"]
            flat_w_mm = max(flat_w_mm, float(ys.max() - ys.min()))
        bd0 = spec.bend_deduction_mm(b0["angle_deg"])
        flat_l_mm = b0["flanges"][0]["oml_max_mm"] + b0["flanges"][1]["oml_max_mm"] - bd0
    elif flanges:
        # Flat part or multi-bend sum
        all_p = np.vstack([fl["face_a"]["points"] for fl in flanges])
        spans = np.sort(all_p.max(axis=0) - all_p.min(axis=0))
        flat_w_mm, flat_l_mm = float(spans[1]), float(spans[2])

    min_dim, max_dim = sorted([flat_w_mm, flat_l_mm])
    req_min_w, req_min_l = SCS_MIN_TAP_PART_MM if has_tapped_holes else SCS_MIN_BEND_PART_MM
    s5_bad = []
    if min_dim < req_min_w - 0.1 or max_dim < req_min_l - 0.1:
        s5_bad.append(f"Flat {min_dim/INCH_TO_MM:.3f}\"×{max_dim/INCH_TO_MM:.3f}\" below min {req_min_w/INCH_TO_MM:.3f}\"×{req_min_l/INCH_TO_MM:.3f}\"")
    if min_dim > SCS_MAX_BEND_PART_MM[0] or max_dim > SCS_MAX_BEND_PART_MM[1]:
        s5_bad.append(f"Flat exceeds 30\"×44\" max")
    add("S5", "Unfolded Flat Pattern Size", "FAIL" if s5_bad else "PASS",
        f"{flat_w_mm:.2f} × {flat_l_mm:.2f} mm ({flat_w_mm/INCH_TO_MM:.3f}\" × {flat_l_mm/INCH_TO_MM:.3f}\")",
        f">= {req_min_w/INCH_TO_MM:.3f}\" × {req_min_l/INCH_TO_MM:.3f}\" ({'tap+bend' if has_tapped_holes else 'bend'}), <= 30\"×44\"",
        "; ".join(s5_bad) if s5_bad else "Unfolded flat blank comfortably within SendCutSend bending & tapping envelopes.")

    # -------------------------------------------------------------------------
    # GATE S7: Feature-to-Bend Proximity (Die-Width Distortion Zone Check!)
    # -------------------------------------------------------------------------
    s7_fail = []
    min_hole_bend_mm = float("inf")
    min_notch_bend_mm = float("inf")
    half_die = spec.half_die_width_mm

    for b in bends:
        bd_mm = spec.bend_deduction_mm(b["angle_deg"])
        for bf in b["flanges"]:
            fl_id = bf["flange"]["id"]
            s_oml = bf["s_oml"]
            # Check every hole on this flange
            for hi, h in enumerate(through_holes):
                if h["flange_id"] != fl_id:
                    continue
                d_oml_ctr = float(np.dot(h["center"] - b["center"], bf["dir_from_bend"])) - s_oml
                d_flat_ctr = d_oml_ctr - 0.5 * bd_mm
                d_flat_edge = d_flat_ctr - h["radius_mm"]
                hole_reports[hi]["flat_dist_to_bend_center_mm"] = round(d_flat_ctr, 3)
                hole_reports[hi]["flat_dist_to_bend_edge_mm"] = round(d_flat_edge, 3)
                if d_flat_edge < min_hole_bend_mm:
                    min_hole_bend_mm = d_flat_edge
                if d_flat_edge < half_die - 0.05:
                    s7_fail.append(
                        f"Hole#{hi} (Ø{h['diameter_mm']:.2f}) edge is {d_flat_edge:.2f}mm ({d_flat_edge/INCH_TO_MM:.3f}\") "
                        f"from bend line < {half_die:.2f}mm ({spec.die_width_in/2:.3f}\" half die width)"
                    )
            # Check U-notch / non-bend cutout boundary points on this flange (exclude bend tangent edge at d_oml <= r_out + 0.2)
            # Note: any outer-boundary edge whose d_oml < oml_max - 0.5 and > r_out + 0.2 is a notch/step!
            min_fl_flat = bf["oml_min_station_mm"] - 0.5 * bd_mm
            if min_fl_flat < min_notch_bend_mm:
                min_notch_bend_mm = min_fl_flat
            if min_fl_flat < half_die - 0.05:
                s7_fail.append(
                    f"Flange#{fl_id} cutout/edge dips to {min_fl_flat:.2f}mm ({min_fl_flat/INCH_TO_MM:.3f}\") "
                    f"from bend line < {half_die:.2f}mm ({spec.die_width_in/2:.3f}\" half die width)"
                )

            # Check enclosed non-circular internal windows (Table 2!)
            win_min_w, win_min_d = spec.min_window_rules_mm()
            for il in bf["outer_face"]["inner_loops"]:
                # Skip circular holes (single 360° circle or 2×180° semicircles)
                if all(e["type"] == "CIRCLE" for e in il["edges"]):
                    continue
                pts = il["points"]
                if len(pts) < 3:
                    continue
                y_w = (pts - b["center"]) @ b["axis"]
                d_w = ((pts - b["center"]) @ bf["dir_from_bend"]) - s_oml - 0.5 * bd_mm
                w_span = float(y_w.max() - y_w.min())
                d_near = float(d_w.min())
                if w_span < win_min_w - 0.05:
                    s7_fail.append(f"Internal cutout window width {w_span:.2f}mm < {win_min_w:.2f}mm")
                if d_near < win_min_d - 0.05:
                    s7_fail.append(f"Internal cutout window {d_near:.2f}mm from bend line < {win_min_d:.2f}mm Table-2 min")

    if bends:
        min_feat = min(min_hole_bend_mm, min_notch_bend_mm)
        add("S7", "Die-Width Feature Distortion Check", "FAIL" if s7_fail else "PASS",
            f"min hole edge={min_hole_bend_mm:.2f} mm ({min_hole_bend_mm/INCH_TO_MM:.3f}\"), min notch={min_notch_bend_mm:.2f} mm ({min_notch_bend_mm/INCH_TO_MM:.3f}\")",
            f">= {half_die:.2f} mm ({spec.die_width_in/2:.3f}\" = Die_Width/2)",
            "; ".join(s7_fail) if s7_fail else "Every hole, tapped bore, and U-portal cutout clears the press-brake V-die distortion zone.")

    # -------------------------------------------------------------------------
    # GATE S8: Minimum Web/Bridge Spacing & Tapped Hole-to-Edge Rule
    # -------------------------------------------------------------------------
    s8_fail = []
    s8_warn = []
    min_web_mm = float("inf")
    min_tap_edge_ratio = float("inf")

    for fl in flanges:
        fl_id = fl["id"]
        fl_holes = [(hi, h) for hi, h in enumerate(through_holes) if h["flange_id"] == fl_id]
        if not fl_holes:
            continue
        # Project outer boundary of face_a onto 2D plane of face_a
        fa = fl["face_a"]
        u, v, n = _build_local_frame(fa["surface"]["normal"])
        orig = fa["surface"]["origin"]
        pts3 = fa["outer_loop"]["points"]
        poly2 = np.column_stack([(pts3 - orig) @ u, (pts3 - orig) @ v])

        # Identify bend-tangent edge segments so we don't mistake the bend-tangent seam for a laser-cut edge!
        exclude_seg = [False] * max(0, len(poly2) - 1)
        for b in bends:
            for bf in b["flanges"]:
                if bf["flange"]["id"] == fl_id:
                    # Bend tangent edge lies along the minimum projection along dir_from_bend
                    proj_d = (pts3 - b["center"]) @ bf["dir_from_bend"]
                    d_min = float(proj_d.min())
                    for k in range(len(poly2) - 1):
                        if proj_d[k] <= d_min + 0.15 and proj_d[k + 1] <= d_min + 0.15:
                            exclude_seg[k] = True

        for hi, h in fl_holes:
            hc = np.array([float(np.dot(h["center"] - orig, u)), float(np.dot(h["center"] - orig, v))])
            d_ctr_edge = _dist_point_to_polyline_2d(hc, poly2, exclude_mask=exclude_seg)
            web_edge = d_ctr_edge - h["radius_mm"]
            # Also distance to other holes on same flange
            web_hole = float("inf")
            for hj, h2 in fl_holes:
                if hj == hi:
                    continue
                hc2 = np.array([float(np.dot(h2["center"] - orig, u)), float(np.dot(h2["center"] - orig, v))])
                w12 = float(np.linalg.norm(hc - hc2)) - h["radius_mm"] - h2["radius_mm"]
                if w12 < web_hole:
                    web_hole = w12
            w_min = min(web_edge, web_hole)
            hole_reports[hi]["min_edge_center_mm"] = round(d_ctr_edge, 3)
            hole_reports[hi]["min_web_mm"] = round(w_min, 3)
            hole_reports[hi]["min_web_xT"] = round(w_min / T_spec, 2)
            if w_min < min_web_mm:
                min_web_mm = w_min

            if w_min < 0.50 * T_spec - 0.02:
                s8_fail.append(f"Hole#{hi} web {w_min:.2f}mm < 0.5T ({0.5*T_spec:.2f}mm hard laser min)")
            elif w_min < 1.00 * T_spec - 0.02:
                s8_warn.append(f"Hole#{hi} web {w_min:.2f}mm < 1.0T ({T_spec:.2f}mm aluminum rec.)")

            if h["tap"] is not None:
                tname, _, major_mm = h["tap"]
                ratio = d_ctr_edge / major_mm
                if ratio < min_tap_edge_ratio:
                    min_tap_edge_ratio = ratio
                if d_ctr_edge < 1.50 * major_mm - 0.05:
                    s8_fail.append(
                        f"Tapped Hole#{hi} ({tname}) center-to-edge {d_ctr_edge:.2f}mm < 1.5×Ø ({1.5*major_mm:.2f}mm)"
                    )

    s8_status = "FAIL" if s8_fail else ("WARN" if s8_warn else "PASS")
    tap_note = f", min tap center-to-edge={min_tap_edge_ratio:.2f}×Ø" if min_tap_edge_ratio < 1e9 else ""
    add("S8", "Minimum Web & Tapped Edge Spacing", s8_status,
        f"min web={min_web_mm:.2f} mm ({min_web_mm/T_spec:.2f}×T){tap_note}",
        f"web >= {T_spec:.2f} mm (1.0×T rec., {0.5*T_spec:.2f} mm hard); tapped ctr >= 1.5×Ø",
        "; ".join(s8_fail + s8_warn) if (s8_fail or s8_warn) else "All webs and tapped hole edge clearances exceed SendCutSend minimums.")

    # -------------------------------------------------------------------------
    # OPTIONAL: EXACT ANALYTICAL FLAT-PATTERN UNFOLD + DXF EXPORT (Flat or Single-Bend)
    # -------------------------------------------------------------------------
    unfolded_2d: Optional[Dict[str, Any]] = None
    dxf_exported = False
    if len(bends) == 1 and len(bends[0]["flanges"]) == 2:
        unfolded_2d = _unfold_single_bend_to_2d(bends[0], through_holes, hole_reports, spec)
    elif len(bends) == 0 and flanges:
        unfolded_2d = _project_flat_flange_to_2d(flanges[0], through_holes, hole_reports)

    if export_dxf_path is not None and unfolded_2d is not None:
        write_sendcutsend_dxf(
            export_dxf_path,
            unfolded_2d["outer_segments"],
            unfolded_2d["holes"],
            unfolded_2d["bend_lines"],
        )
        dxf_exported = True
        if dxf_path is None:
            dxf_path = export_dxf_path

    # -------------------------------------------------------------------------
    # GATE S9: 2D DXF Flat-Pattern Integrity & STEP<->DXF Equivalence
    # -------------------------------------------------------------------------
    dxf_summary: Optional[Dict[str, Any]] = None
    if dxf_path is not None and Path(dxf_path).exists():
        dxf_check, dxf_summary = _audit_dxf_file(
            Path(dxf_path),
            expected_flat_dims=(flat_w_mm, flat_l_mm),
            expected_holes=hole_reports,
            expected_bends=len(bends),
        )
        checks.append(dxf_check)

    # -------------------------------------------------------------------------
    # OVERALL VERDICT
    # -------------------------------------------------------------------------
    n_crit = sum(1 for c in checks if c.status == "CRIT")
    n_fail = sum(1 for c in checks if c.status == "FAIL")
    n_warn = sum(1 for c in checks if c.status == "WARN")
    overall = "FAIL" if (n_crit > 0 or n_fail > 0) else ("PASS_WITH_WARNINGS" if n_warn > 0 else "PASS")

    report = {
        "verdict": overall,
        "sendcutsend_order_ready": (n_crit == 0 and n_fail == 0),
        "counts": {"CRIT": n_crit, "FAIL": n_fail, "WARN": n_warn, "PASS": sum(1 for c in checks if c.status == "PASS")},
        "step_file": str(step_path),
        "dxf_file": str(dxf_path) if dxf_path else None,
        "dxf_exported": dxf_exported,
        "material": spec.material,
        "thickness_in": spec.thickness_in,
        "thickness_mm": round(spec.thickness_mm, 3),
        "sendcutsend_spec": {
            "k_factor": spec.k_factor,
            "bend_deduction_90_in": spec.bend_deduction_90_in,
            "bend_deduction_90_mm": round(spec.bend_deduction_90_mm, 3),
            "effective_bend_radius_in": spec.effective_bend_radius_in,
            "effective_bend_radius_mm": round(spec.effective_bend_radius_mm, 3),
            "die_width_in": spec.die_width_in,
            "die_width_mm": round(spec.die_width_mm, 3),
            "half_die_width_mm": round(spec.half_die_width_mm, 3),
            "min_formed_flange_90_in": spec.min_formed_flange_90_in,
            "min_formed_flange_90_mm": round(spec.min_formed_flange_90_mm, 3),
            "min_flat_flange_90_mm": round(spec.min_flat_flange_90_mm, 3),
        },
        "flat_pattern_mm": {"width": round(flat_w_mm, 3), "length": round(flat_l_mm, 3)},
        "flat_pattern_in": {"width": round(flat_w_mm / INCH_TO_MM, 4), "length": round(flat_l_mm / INCH_TO_MM, 4)},
        "bends": [
            {
                "id": b["id"],
                "angle_deg": round(b["angle_deg"], 2),
                "r_in_mm": round(b["r_in_mm"], 3),
                "r_out_mm": round(b["r_out_mm"], 3),
                "length_mm": round(b["length_mm"], 3),
                "base_flange_ratio": round(b.get("base_flange_ratio", 0.0), 2),
            }
            for b in bends
        ],
        "flanges": flange_reports,
        "holes": hole_reports,
        "dxf_audit": dxf_summary,
        "checks": [c.to_dict() for c in checks],
    }

    if plot_path is not None and unfolded_2d is not None:
        _render_preflight_sheet(Path(plot_path), unfolded_2d, report, spec)

    return report


def _project_flat_flange_to_2d(
    flange: Dict[str, Any],
    through_holes: Sequence[Dict[str, Any]],
    hole_reports: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Project a flat (0-bend) sheet-metal flange directly into 2D SendCutSend DXF coordinates."""
    fa = flange["face_a"]
    u, v, _n = _build_local_frame(fa["surface"]["normal"])
    orig = fa["surface"]["origin"]

    def map_pt(p3: np.ndarray) -> np.ndarray:
        return np.array([float(np.dot(p3 - orig, u)), float(np.dot(p3 - orig, v))], dtype=float)

    outer_segs: List[Dict[str, Any]] = []
    u_min, u_max = float("inf"), float("-inf")
    v_min, v_max = float("inf"), float("-inf")
    for edge in fa["outer_loop"]["edges"]:
        p0_2 = map_pt(edge["p_start"])
        p1_2 = map_pt(edge["p_end"])
        u_min = min(u_min, p0_2[0], p1_2[0])
        u_max = max(u_max, p0_2[0], p1_2[0])
        v_min = min(v_min, p0_2[1], p1_2[1])
        v_max = max(v_max, p0_2[1], p1_2[1])
        if edge["type"] == "CIRCLE":
            c2 = map_pt(edge["center"])
            rad = edge["radius"]
            a_s = math.degrees(math.atan2(p0_2[1] - c2[1], p0_2[0] - c2[0])) % 360.0
            a_e = math.degrees(math.atan2(p1_2[1] - c2[1], p1_2[0] - c2[0])) % 360.0
            if "p_mid" in edge:
                pm2 = map_pt(edge["p_mid"])
                a_m = math.degrees(math.atan2(pm2[1] - c2[1], pm2[0] - c2[0])) % 360.0
                if ((a_m - a_s) % 360.0) <= ((a_e - a_s) % 360.0) + 1e-3:
                    a0, a1 = a_s, a_e
                else:
                    a0, a1 = a_e, a_s
            else:
                ccw_span = (a_e - a_s) % 360.0
                a0, a1 = (a_s, a_e) if ccw_span <= 180.0 else (a_e, a_s)
            outer_segs.append({"type": "ARC", "center": c2, "radius": rad, "a0": a0, "a1": a1, "p0": p0_2, "p1": p1_2})
        else:
            outer_segs.append({"type": "LINE", "p0": p0_2, "p1": p1_2})

    holes_2d: List[Dict[str, Any]] = []
    fl_id = flange["id"]
    for hi, h in enumerate(through_holes):
        if h["flange_id"] != fl_id:
            continue
        hc2 = map_pt(h["center"])
        holes_2d.append({
            "id": hi,
            "center": hc2,
            "radius": h["radius_mm"],
            "diameter_mm": h["diameter_mm"],
            "tap_spec": hole_reports[hi]["tap_spec"],
            "flat_dist_to_bend_edge_mm": 0.0,
            "min_web_mm": hole_reports[hi].get("min_web_mm", 0.0),
        })

    u_shift = -u_min if math.isfinite(u_min) else 0.0
    v_shift = -v_min if math.isfinite(v_min) else 0.0
    for seg in outer_segs:
        seg["p0"] = seg["p0"] + np.array([u_shift, v_shift])
        seg["p1"] = seg["p1"] + np.array([u_shift, v_shift])
        if seg["type"] == "ARC":
            seg["center"] = seg["center"] + np.array([u_shift, v_shift])
    for h in holes_2d:
        h["center"] = h["center"] + np.array([u_shift, v_shift])

    return {
        "outer_segments": outer_segs,
        "holes": holes_2d,
        "bend_lines": [],
        "bend_v": 0.0,
        "width_mm": (u_max - u_min) if math.isfinite(u_min) else 0.0,
        "length_mm": (v_max - v_min) if math.isfinite(v_min) else 0.0,
    }


def _unfold_single_bend_to_2d(
    bend: Dict[str, Any],
    through_holes: Sequence[Dict[str, Any]],
    hole_reports: Sequence[Dict[str, Any]],
    spec: BendSpec,
) -> Dict[str, Any]:
    """Analytically unfold a single-bend STEP body into exact 2D flat coordinates (u = bend axis, v = ±distance from bend centerline).

    Flange 0 maps to v <= 0 (`v = -(d_OML - BD/2)`), Flange 1 maps to v >= 0 (`v = +(d_OML - BD/2)`).
    """
    bd = spec.bend_deduction_mm(bend["angle_deg"])
    ctr = bend["center"]
    ax = bend["axis"]
    # Sort so longer base flange is Flange 1 (+v) and shorter flange is Flange 0 (-v)
    fls = sorted(bend["flanges"], key=lambda bf: bf["oml_max_mm"])
    signs = [-1.0, +1.0]

    outer_segs: List[Dict[str, Any]] = []
    holes_2d: List[Dict[str, Any]] = []
    u_min, u_max = float("inf"), float("-inf")
    v_min, v_max = float("inf"), float("-inf")

    # Collect per-flange non-bend perimeter segments directly from analytical STEP edges!
    flange_bend_endpoints: List[List[np.ndarray]] = []
    for sgn, bf in zip(signs, fls):
        s_oml = bf["s_oml"]
        d_dir = bf["dir_from_bend"]
        pts_all = bf["outer_face"]["points"]
        proj_d_all = (pts_all - ctr) @ d_dir
        d_tan = float(proj_d_all.min())  # exact bend tangent line on outer face!

        def map_pt(p3: np.ndarray) -> np.ndarray:
            u_val = float(np.dot(p3 - ctr, ax))
            d_oml = float(np.dot(p3 - ctr, d_dir)) - s_oml
            v_val = sgn * (d_oml - 0.5 * bd)
            return np.array([u_val, v_val], dtype=float)

        b_ends = []
        for edge in bf["outer_face"]["outer_loop"]["edges"]:
            p0_3, p1_3 = edge["p_start"], edge["p_end"]
            d0 = float(np.dot(p0_3 - ctr, d_dir))
            d1 = float(np.dot(p1_3 - ctr, d_dir))
            # Skip the internal bend-tangent seam edge!
            if d0 <= d_tan + 0.15 and d1 <= d_tan + 0.15:
                b_ends.append(map_pt(p0_3))
                b_ends.append(map_pt(p1_3))
                continue
            p0_2 = map_pt(p0_3)
            p1_2 = map_pt(p1_3)
            u_min = min(u_min, p0_2[0], p1_2[0])
            u_max = max(u_max, p0_2[0], p1_2[0])
            v_min = min(v_min, p0_2[1], p1_2[1])
            v_max = max(v_max, p0_2[1], p1_2[1])
            if edge["type"] == "CIRCLE":
                c2 = map_pt(edge["center"])
                rad = edge["radius"]
                # Preserve exact CCW DXF arc sweep using mapped 3D midpoint `p_mid`!
                a_s = math.degrees(math.atan2(p0_2[1] - c2[1], p0_2[0] - c2[0])) % 360.0
                a_e = math.degrees(math.atan2(p1_2[1] - c2[1], p1_2[0] - c2[0])) % 360.0
                if "p_mid" in edge:
                    pm2 = map_pt(edge["p_mid"])
                    a_m = math.degrees(math.atan2(pm2[1] - c2[1], pm2[0] - c2[0])) % 360.0
                    # Check whether a_m lies on the CCW arc from a_s to a_e
                    if ((a_m - a_s) % 360.0) <= ((a_e - a_s) % 360.0) + 1e-3:
                        a0, a1 = a_s, a_e
                    else:
                        a0, a1 = a_e, a_s
                else:
                    ccw_span = (a_e - a_s) % 360.0
                    a0, a1 = (a_s, a_e) if ccw_span <= 180.0 else (a_e, a_s)
                outer_segs.append({"type": "ARC", "center": c2, "radius": rad, "a0": a0, "a1": a1, "p0": p0_2, "p1": p1_2})
            else:
                outer_segs.append({"type": "LINE", "p0": p0_2, "p1": p1_2})
        flange_bend_endpoints.append(b_ends)

        # Map all holes on this flange
        fl_id = bf["flange"]["id"]
        for hi, h in enumerate(through_holes):
            if h["flange_id"] != fl_id:
                continue
            hc2 = map_pt(h["center"])
            holes_2d.append({
                "id": hi,
                "center": hc2,
                "radius": h["radius_mm"],
                "diameter_mm": h["diameter_mm"],
                "tap_spec": hole_reports[hi]["tap_spec"],
                "flat_dist_to_bend_edge_mm": hole_reports[hi].get("flat_dist_to_bend_edge_mm", 0.0),
                "min_web_mm": hole_reports[hi].get("min_web_mm", 0.0),
            })

    # Connect the two side edges across the bend zone (between Flange 0 bend-tangent endpoints & Flange 1 bend-tangent endpoints!)
    if len(flange_bend_endpoints) == 2 and flange_bend_endpoints[0] and flange_bend_endpoints[1]:
        e0 = sorted(flange_bend_endpoints[0], key=lambda p: p[0])
        e1 = sorted(flange_bend_endpoints[1], key=lambda p: p[0])
        outer_segs.append({"type": "LINE", "p0": e0[0], "p1": e1[0]})
        outer_segs.append({"type": "LINE", "p0": e0[-1], "p1": e1[-1]})

    # Shift all coordinates so bottom-left is at (0, 0) in DXF (SendCutSend best practice!)
    u_shift = -u_min
    v_shift = -v_min
    for seg in outer_segs:
        seg["p0"] = seg["p0"] + np.array([u_shift, v_shift])
        seg["p1"] = seg["p1"] + np.array([u_shift, v_shift])
        if seg["type"] == "ARC":
            seg["center"] = seg["center"] + np.array([u_shift, v_shift])
    for h in holes_2d:
        h["center"] = h["center"] + np.array([u_shift, v_shift])

    bend_v = v_shift  # v = 0 in centered coords -> v = v_shift in shifted DXF coords!
    bend_lines = [{
        "p0": np.array([bend["axis_min"] + u_shift, bend_v]),
        "p1": np.array([bend["axis_max"] + u_shift, bend_v]),
        "angle_deg": bend["angle_deg"],
    }]

    return {
        "outer_segments": outer_segs,
        "holes": holes_2d,
        "bend_lines": bend_lines,
        "bend_v": bend_v,
        "width_mm": u_max - u_min,
        "length_mm": v_max - v_min,
    }


def _audit_dxf_file(
    dxf_path: Path,
    *,
    expected_flat_dims: Tuple[float, float],
    expected_holes: Sequence[Dict[str, Any]],
    expected_bends: int,
) -> Tuple[CheckResult, Dict[str, Any]]:
    """Gate S9: Validate 2D DXF contour closure, zero duplicates, bend layer, and STEP<->DXF match."""
    dxf = parse_dxf(dxf_path)
    ents = dxf["entities"]
    cut_segs = []
    cut_circles = []
    bend_lines = []
    bad_types = []

    for e in ents:
        et = e["type"]
        lyr = e["layer"].upper()
        if et in ("TEXT", "MTEXT", "SPLINE", "DIMENSION"):
            bad_types.append(et)
            continue
        if "BEND" in lyr:
            if et == "LINE":
                bend_lines.append(e)
            continue
        if et == "CIRCLE":
            cut_circles.append(e)
        elif et in ("LINE", "ARC"):
            cut_segs.append(e)

    # Check zero-length & duplicate segments
    zero_len = 0
    dup_segs = 0
    keys_seen = set()
    endpoints: List[np.ndarray] = []
    for s in cut_segs:
        p0, p1 = s["p0"], s["p1"]
        if float(np.linalg.norm(p1 - p0)) < 0.01:
            zero_len += 1
        k1 = (round(p0[0], 3), round(p0[1], 3), round(p1[0], 3), round(p1[1], 3), s["type"])
        k2 = (round(p1[0], 3), round(p1[1], 3), round(p0[0], 3), round(p0[1], 3), s["type"])
        if k1 in keys_seen or k2 in keys_seen:
            dup_segs += 1
        keys_seen.add(k1)
        endpoints.extend([p0, p1])

    # Every vertex in a closed 2D contour must have EVEN degree (>= 2 endpoints within 0.02 mm)!
    open_verts = 0
    used_ep = [False] * len(endpoints)
    for i, p in enumerate(endpoints):
        if used_ep[i]:
            continue
        cluster = [i]
        used_ep[i] = True
        for j in range(i + 1, len(endpoints)):
            if not used_ep[j] and float(np.linalg.norm(endpoints[j] - p)) < 0.02:
                cluster.append(j)
                used_ep[j] = True
        if len(cluster) % 2 != 0:
            open_verts += 1

    # Compute DXF bounding box (including arc midpoints / circles)
    xs, ys = [], []
    for s in cut_segs:
        xs.extend([s["p0"][0], s["p1"][0]])
        ys.extend([s["p0"][1], s["p1"][1]])
        if s["type"] == "ARC":
            c, r = s["center"], s["radius"]
            a0, a1 = s["a0"] % 360.0, s["a1"] % 360.0
            span = (a1 - a0) % 360.0
            for k in range(1, 16):
                ang = math.radians(a0 + span * k / 16.0)
                xs.append(c[0] + r * math.cos(ang))
                ys.append(c[1] + r * math.sin(ang))
    dxf_w = (max(xs) - min(xs)) if xs else 0.0
    dxf_l = (max(ys) - min(ys)) if ys else 0.0

    # Compare against STEP unfolded dimensions & hole count
    s9_bad = []
    if open_verts > 0:
        s9_bad.append(f"{open_verts} open contour endpoints (not watertight closed loop!)")
    if dup_segs > 0:
        s9_bad.append(f"{dup_segs} duplicate overlapping cut entities")
    if zero_len > 0:
        s9_bad.append(f"{zero_len} zero-length entities")
    if bad_types:
        s9_bad.append(f"Unsupported entities for laser cut: {sorted(set(bad_types))}")
    if len(bend_lines) != expected_bends:
        s9_bad.append(f"{len(bend_lines)} bend lines on BEND layer != {expected_bends} STEP bends")
    if len(cut_circles) != len(expected_holes):
        s9_bad.append(f"{len(cut_circles)} DXF holes != {len(expected_holes)} STEP holes")
    exp_sorted = sorted(expected_flat_dims)
    dxf_sorted = sorted([dxf_w, dxf_l])
    dim_err = max(abs(exp_sorted[0] - dxf_sorted[0]), abs(exp_sorted[1] - dxf_sorted[1]))
    if dim_err > 0.20:
        s9_bad.append(f"DXF bbox {dxf_w:.2f}×{dxf_l:.2f}mm differs from unfolded STEP {expected_flat_dims[0]:.2f}×{expected_flat_dims[1]:.2f}mm by {dim_err:.2f}mm")

    summary = {
        "cut_segments": len(cut_segs),
        "cut_circles": len(cut_circles),
        "bend_lines": len(bend_lines),
        "open_endpoints": open_verts,
        "duplicate_segments": dup_segs,
        "zero_length_segments": zero_len,
        "bbox_mm": [round(dxf_w, 3), round(dxf_l, 3)],
        "step_bbox_err_mm": round(dim_err, 4),
    }
    chk = CheckResult(
        "S9", "2D DXF Integrity & STEP Equivalence", "FAIL" if s9_bad else "PASS",
        f"{len(cut_segs)} segs, {len(cut_circles)} holes, {len(bend_lines)} bends, {open_verts} open, d={dim_err:.3f}mm",
        "0 open contours, 0 duplicates, exact STEP flat-pattern match (<=0.20 mm)",
        "; ".join(s9_bad) if s9_bad else "Watertight closed DXF contour + dashed BEND layer matching unfolded STEP.",
    )
    return chk, summary


# =============================================================================
# 5. ANNOTATED SENDCUTSEND PRE-FLIGHT ENGINEERING DRAWING RENDERER
# =============================================================================

def _render_preflight_sheet(
    out_png: Path,
    unfolded_2d: Dict[str, Any],
    report: Dict[str, Any],
    spec: BendSpec,
) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Rectangle

    fig = plt.figure(figsize=(16, 10), dpi=130, facecolor="#ffffff")
    gs = fig.add_gridspec(1, 2, width_ratios=[1.25, 1.0], wspace=0.14, left=0.05, right=0.97, top=0.88, bottom=0.07)
    ax = fig.add_subplot(gs[0, 0])
    ax_tbl = fig.add_subplot(gs[0, 1])

    # Title bar
    verdict = report["verdict"]
    v_col = "#15803d" if verdict == "PASS" else ("#b45309" if "WARN" in verdict else "#b91c1c")
    fig.suptitle(
        f"SENDCUTSEND SHEET-METAL DFM PRE-FLIGHT — {Path(report['step_file']).name}",
        fontsize=15, fontweight="bold", x=0.05, y=0.965, ha="left", color="#0f172a",
    )
    fig.text(
        0.05, 0.925,
        f"Material: {spec.material} {spec.thickness_in:.3f}\" ({spec.thickness_mm:.3f} mm)  •  "
        f"R_in={spec.effective_bend_radius_in:.3f}\" ({spec.effective_bend_radius_mm:.2f} mm)  •  "
        f"K={spec.k_factor}  •  BD@90°={spec.bend_deduction_90_in:.3f}\" ({spec.bend_deduction_90_mm:.2f} mm)  •  "
        f"Die={spec.die_width_in:.3f}\" ({spec.die_width_mm:.2f} mm)",
        fontsize=10.5, color="#334155",
    )
    fig.text(
        0.97, 0.955, f"ORDER-READY: {verdict}",
        fontsize=13, fontweight="bold", ha="right", va="center", color="#ffffff",
        bbox=dict(boxstyle="round,pad=0.45", facecolor=v_col, edgecolor="none"),
    )

    # Left panel: Annotated 2D Unfolded Flat Pattern
    ax.set_facecolor("#f8fafc")
    ax.grid(True, which="major", color="#e2e8f0", linewidth=0.8)
    ax.set_aspect("equal", adjustable="box")
    w = unfolded_2d["width_mm"]
    l = unfolded_2d["length_mm"]
    bv = unfolded_2d["bend_v"]
    hd = spec.half_die_width_mm

    # Shaded Die-Width Distortion Keep-Out Zone (±Die_Width/2 around bend line!)
    ax.add_patch(Rectangle(
        (-4.0, bv - hd), w + 8.0, 2.0 * hd,
        facecolor="#fef3c7", edgecolor="#d97706", linestyle=":", linewidth=1.2, alpha=0.65, zorder=1,
        label=f"V-Die Distortion Zone (±{spec.die_width_in/2:.3f}\" / ±{hd:.2f} mm)",
    ))

    # Draw outer cut segments
    for seg in unfolded_2d["outer_segments"]:
        if seg["type"] == "LINE":
            p0, p1 = seg["p0"], seg["p1"]
            ax.plot([p0[0], p1[0]], [p0[1], p1[1]], color="#0f172a", linewidth=2.2, zorder=4)
        elif seg["type"] == "ARC":
            c, r = seg["center"], seg["radius"]
            a0, a1 = seg["a0"] % 360.0, seg["a1"] % 360.0
            span = (a1 - a0) % 360.0
            ths = np.radians(np.linspace(a0, a0 + span, 40))
            ax.plot(c[0] + r * np.cos(ths), c[1] + r * np.sin(ths), color="#0f172a", linewidth=2.2, zorder=4)

    # Draw bend centerline
    for b in unfolded_2d["bend_lines"]:
        p0, p1 = b["p0"], b["p1"]
        ax.plot([p0[0], p1[0]], [p0[1], p1[1]], color="#c026d3", linestyle="--", linewidth=2.0, zorder=5,
                label=f"Bend Line: {b['angle_deg']:.0f}° UP (R={spec.effective_bend_radius_in:.3f}\", K={spec.k_factor})")

    # Draw holes + callouts
    for h in unfolded_2d["holes"]:
        c = h["center"]
        r = h["radius"]
        is_tap = h["tap_spec"] is not None
        col = "#2563eb" if is_tap else "#0f766e"
        ax.add_patch(Circle((c[0], c[1]), r, facecolor="#ffffff", edgecolor=col, linewidth=2.0, zorder=6))
        if is_tap:
            ax.add_patch(Circle((c[0], c[1]), r + 0.45, facecolor="none", edgecolor=col, linestyle="--", linewidth=1.0, zorder=6))
        ax.plot(c[0], c[1], "+", color=col, markersize=6, zorder=7)
        lbl = f"{h['tap_spec']} TAP\nØ{h['diameter_mm']:.2f}" if is_tap else f"Ø{h['diameter_mm']:.2f} CLR"
        dy_txt = 4.6 if c[1] >= bv else -5.8
        ax.text(c[0], c[1] + dy_txt, f"{lbl}\nΔbend={h['flat_dist_to_bend_edge_mm']:.1f}mm",
                fontsize=7.8, fontweight="bold", color=col, ha="center", va="center",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="#ffffff", edgecolor=col, alpha=0.92), zorder=8)

    # Overall flat dimensions
    ax.annotate("", xy=(0, -6.5), xytext=(w, -6.5), arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.3))
    ax.text(w / 2, -9.0, f"FLAT WIDTH: {w:.2f} mm ({w/INCH_TO_MM:.3f}\")", ha="center", va="top", fontsize=9.5, fontweight="bold", color="#0f172a")
    ax.annotate("", xy=(-6.5, 0), xytext=(-6.5, l), arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.3))
    ax.text(-9.5, l / 2, f"FLAT LENGTH: {l:.2f} mm ({l/INCH_TO_MM:.3f}\")", ha="right", va="center", rotation=90, fontsize=9.5, fontweight="bold", color="#0f172a")

    ax.set_xlim(-15, w + 10)
    ax.set_ylim(-14, l + 12)
    ax.set_xlabel("Flat X — Along Bend Axis (mm)", fontsize=10, fontweight="bold")
    ax.set_ylabel("Flat Y — Unfolded Length (mm)", fontsize=10, fontweight="bold")
    ax.set_title("Unfolded 2D Flat Pattern + V-Die Keep-Out Zone", fontsize=11.5, fontweight="bold", pad=8)
    ax.legend(loc="upper right", fontsize=8.5, framealpha=0.95)

    # Right panel: 9-Gate SendCutSend Compliance Scorecard
    ax_tbl.axis("off")
    y_cur = 0.98
    ax_tbl.text(0.0, y_cur, "9-GATE SENDCUTSEND DFM SCORECARD", fontsize=11.5, fontweight="bold", color="#0f172a", va="top")
    y_cur -= 0.045

    for chk in report["checks"]:
        st = chk["status"]
        sc = "#15803d" if st == "PASS" else ("#b45309" if st == "WARN" else "#b91c1c")
        bg = "#f0fdf4" if st == "PASS" else ("#fffbeb" if st == "WARN" else "#fef2f2")
        ax_tbl.add_patch(Rectangle((0.0, y_cur - 0.086), 1.0, 0.082, facecolor=bg, edgecolor="#cbd5e1", linewidth=0.9, transform=ax_tbl.transAxes))
        ax_tbl.text(0.015, y_cur - 0.014, f"[{chk['gate']}] {chk['title']}", fontsize=9.3, fontweight="bold", color="#0f172a", va="top", transform=ax_tbl.transAxes)
        ax_tbl.text(0.985, y_cur - 0.014, st, fontsize=9.0, fontweight="bold", color="#ffffff", ha="right", va="top",
                    bbox=dict(boxstyle="round,pad=0.22", facecolor=sc, edgecolor="none"), transform=ax_tbl.transAxes)
        ax_tbl.text(0.015, y_cur - 0.044, f"Measured: {chk['measured']}", fontsize=8.2, color="#1e293b", va="top", transform=ax_tbl.transAxes)
        ax_tbl.text(0.015, y_cur - 0.067, f"Limit: {chk['limit']}", fontsize=7.9, color="#475569", va="top", transform=ax_tbl.transAxes)
        y_cur -= 0.095

    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=130)
    plt.close(fig)


# =============================================================================
# 6. CLI ENTRYPOINT (`agcad-sheetmetal`)
# =============================================================================

def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="SendCutSend Sheet-Metal DFM Checker (Analytical STEP + DXF).")
    ap.add_argument("--step", required=True, type=Path, help="Input 3D sheet-metal STEP file (.step/.stp)")
    ap.add_argument("--material", default="5052 Aluminum", help='SendCutSend material (default: "5052 Aluminum")')
    ap.add_argument("--thickness-in", type=float, default=0.125, help="Nominal SendCutSend stock thickness in inches (default: 0.125)")
    ap.add_argument("--dxf", type=Path, default=None, help="Optional companion 2D flat-pattern DXF to validate")
    ap.add_argument("--export-dxf", type=Path, default=None, help="Export unfolded SendCutSend-ready 2D flat DXF from STEP")
    ap.add_argument("--taps", nargs="*", default=None, help="Optional declared tap sizes (e.g. M3 M4 6-32)")
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON report output path")
    ap.add_argument("--plot", type=Path, default=None, help="Optional PNG pre-flight engineering sheet path")
    args = ap.parse_args(argv)

    rep = audit_sendcutsend_sheetmetal(
        args.step,
        material=args.material,
        thickness_in=args.thickness_in,
        dxf_path=args.dxf,
        export_dxf_path=args.export_dxf,
        declared_taps=args.taps,
        plot_path=args.plot,
    )

    print("=" * 94)
    print(f"SENDCUTSEND SHEET-METAL DFM AUDIT — {Path(args.step).name}")
    print(f"Material: {rep['material']} {rep['thickness_in']:.3f}\" ({rep['thickness_mm']:.3f} mm) | "
          f"Flat: {rep['flat_pattern_mm']['width']:.2f} x {rep['flat_pattern_mm']['length']:.2f} mm "
          f"({rep['flat_pattern_in']['width']:.3f}\" x {rep['flat_pattern_in']['length']:.3f}\")")
    print("=" * 94)
    for c in rep["checks"]:
        print(f"  [{c['status']:4s}] {c['gate']:3s} {c['title']:34s} | {c['measured']}")
        if c["status"] != "PASS":
            print(f"         Limit: {c['limit']} -> {c['detail']}")
    print("-" * 94)
    cnt = rep["counts"]
    print(f"OVERALL VERDICT: {rep['verdict']}  (CRIT={cnt['CRIT']} FAIL={cnt['FAIL']} WARN={cnt['WARN']} PASS={cnt['PASS']})  |  "
          f"ORDER-READY: {'YES' if rep['sendcutsend_order_ready'] else 'NO'}")
    print("=" * 94)

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"Saved JSON report -> {args.out}")
    if args.export_dxf is not None:
        if rep.get("dxf_exported") and Path(args.export_dxf).exists():
            print(f"Exported SendCutSend flat DXF -> {args.export_dxf}")
        else:
            print(
                f"[WARN] Flat DXF was NOT written to {args.export_dxf} "
                f"(unfolding supports 0-bend flat or 1-bend parts; detected {len(rep.get('bends', []))} bend(s)).",
                file=sys.stderr,
            )
    if args.plot is not None:
        print(f"Rendered pre-flight drawing -> {args.plot}")

    return 0 if rep["sendcutsend_order_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
