"""Standard COTS Hardware Lookup Tables & Gland Validators (`env_core.cots_standards`).

Provides zero-hallucination SAE AS568 O-ring dimensions (`-001` through `-475`),
pattern parsing for CAD body names (`Ref_ORing_AS568_156`), nearest-size matching,
distinct axial-face / radial-piston / radial-rod / dynamic gland validation,
plus standard COTS tables for IP68 cable glands (Metric M & PG), panel-mount
connector cutouts, PCB hex standoffs, heat-set inserts, and DIN-rail profiles.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple


_INCH_MM = 25.4


def _in_to_mm(inches: float) -> float:
    return round(float(inches) * _INCH_MM, 2)


# Exact published SAE AS568B inch IDs for -013 through -028 (CS = 0.070")
_AS568_013_028_IN: Dict[int, float] = {
    13: 0.426,
    14: 0.489,
    15: 0.551,
    16: 0.614,
    17: 0.676,
    18: 0.739,
    19: 0.801,
    20: 0.864,
    21: 0.926,
    22: 0.989,
    23: 1.051,
    24: 1.114,
    25: 1.176,
    26: 1.239,
    27: 1.301,
    28: 1.364,
}


def _build_as568_table() -> Dict[str, Dict[str, float]]:
    """Construct complete SAE AS568B O-ring size table (`001`..`475`) in inches & mm."""
    in_map: Dict[str, Tuple[float, float]] = {}

    # 0xx series
    in_map["001"] = (0.029, 0.040)
    in_map["002"] = (0.042, 0.050)
    in_map["003"] = (0.056, 0.060)
    cs0 = 0.070
    in_map["004"] = (0.070, cs0)
    in_map["005"] = (0.101, cs0)
    in_map["006"] = (0.114, cs0)
    in_map["007"] = (0.145, cs0)
    in_map["008"] = (0.176, cs0)
    in_map["009"] = (0.208, cs0)
    in_map["010"] = (0.239, cs0)
    in_map["011"] = (0.301, cs0)
    in_map["012"] = (0.364, cs0)
    for d, id_in in _AS568_013_028_IN.items():
        in_map[f"{d:03d}"] = (id_in, cs0)
    for d in range(29, 41):
        in_map[f"{d:03d}"] = (round(1.5 + (d - 29) * 0.125 - 0.011, 3), cs0)
    for d in range(41, 51):
        in_map[f"{d:03d}"] = (round(3.0 + (d - 41) * 0.250 - 0.011, 3), cs0)

    # 1xx series
    cs1 = 0.103
    small_1xx = {
        "102": 0.049,
        "103": 0.081,
        "104": 0.112,
        "105": 0.143,
        "106": 0.174,
        "107": 0.206,
        "108": 0.237,
        "109": 0.299,
    }
    for dash, id_in in small_1xx.items():
        in_map[dash] = (id_in, cs1)
    for d in range(110, 151):
        if d == 149:
            id_in = 2.800
        elif d == 150:
            id_in = 2.862
        else:
            nom = 0.375 + (d - 110) * 0.0625
            id_in = round(nom - 0.013, 3)
        in_map[str(d)] = (id_in, cs1)
    for d in range(151, 179):
        in_map[str(d)] = (round(3.0 + (d - 151) * 0.250 - 0.013, 3), cs1)

    # 2xx series
    cs2 = 0.139
    for d in range(201, 223):
        nom = 3.0 / 16.0 + (d - 201) * 0.0625
        id_in = math.floor((nom - 0.016) * 1000.0 + 0.05) / 1000.0 if (d % 2 == 1 and d <= 209) else round(nom - 0.016, 3)
        in_map[str(d)] = (id_in, cs2)
    for d in range(223, 259):
        in_map[str(d)] = (round(1.625 + (d - 223) * 0.125 - 0.016, 3), cs2)
    for d in range(259, 275):
        in_map[str(d)] = (round(6.25 + (d - 259) * 0.250 - 0.016, 3), cs2)
    for d in range(275, 285):
        if d <= 278:
            nom = 10.5 + (d - 275) * 0.5
        else:
            nom = 13.0 + (d - 279) * 1.0
        off = 0.016 if nom < 15.5 else (0.045 if nom <= 18.0 else 0.060)
        in_map[str(d)] = (round(nom - off, 3), cs2)

    # 3xx series
    cs3 = 0.210
    in_map["309"] = (0.412, cs3)
    in_map["310"] = (0.475, cs3)
    for d in range(311, 325):
        nom = 0.5625 + (d - 311) * 0.0625
        id_in = math.floor((nom - 0.025) * 1000.0 + 0.05) / 1000.0 if (d % 2 == 1) else round(nom - 0.025, 3)
        in_map[str(d)] = (id_in, cs3)
    for d in range(325, 362):
        in_map[str(d)] = (round(1.500 + (d - 325) * 0.125 - 0.025, 3), cs3)
    for d in range(362, 378):
        in_map[str(d)] = (round(6.250 + (d - 362) * 0.250 - 0.025, 3), cs3)
    for d in range(378, 396):
        if d <= 381:
            nom = 10.5 + (d - 378) * 0.5
        else:
            nom = 13.0 + (d - 382) * 1.0
        off = 0.025 if nom < 15.5 else (0.045 if nom <= 18.0 else 0.060)
        in_map[str(d)] = (round(nom - off, 3), cs3)

    # 4xx series
    cs4 = 0.275
    for d in range(425, 438):
        in_map[str(d)] = (round(4.50 + (d - 425) * 0.125 - 0.025, 3), cs4)
    for d in range(438, 446):
        in_map[str(d)] = (round(6.25 + (d - 438) * 0.250 - 0.025, 3), cs4)
    for d in range(446, 461):
        in_map[str(d)] = (round(8.50 + (d - 446) * 0.500 - 0.025, 3), cs4)
    for d in range(461, 476):
        if d <= 469:
            nom = 16.0 + (d - 461) * 0.5
        else:
            nom = 21.0 + (d - 470) * 1.0
        off = 0.045 if nom <= 21.0 else 0.060
        in_map[str(d)] = (round(nom - off, 3), cs4)

    table: Dict[str, Dict[str, float]] = {}
    for dash, (id_in, cs_in) in in_map.items():
        id_mm = _in_to_mm(id_in)
        cs_mm = _in_to_mm(cs_in)
        od_mm = round(id_mm + 2.0 * cs_mm, 2)
        table[dash] = {
            "dash": dash,  # type: ignore[dict-item]
            "id_in": id_in,
            "cs_in": cs_in,
            "od_in": round(id_in + 2.0 * cs_in, 3),
            "id_mm": id_mm,
            "cs_mm": cs_mm,
            "od_mm": od_mm,
            "mean_dia_mm": round(id_mm + cs_mm, 2),
        }
    return table


AS568_TABLE: Dict[str, Dict[str, float]] = _build_as568_table()

_AS568_RE = re.compile(r"(?<![A-Za-z0-9])(?:AS\s*-?\s*568|AS568)\s*[-_ ]?\s*(\d{3})(?!\d)", re.IGNORECASE)


def parse_as568_dash(text: str) -> Optional[str]:
    """Extract normalized 3-digit AS568 dash string (e.g., `'156'`) from a SKU or CAD body name."""
    m = _AS568_RE.search(str(text or ""))
    if not m:
        return None
    dash = m.group(1)
    return dash if dash in AS568_TABLE else None


def lookup_as568(dash: str | int) -> Optional[Dict[str, float]]:
    """Return exact AS568 dimensions (`id_mm`, `cs_mm`, `od_mm`, `mean_dia_mm`) or None."""
    key = str(dash).strip().lstrip("-")
    if key.isdigit() and len(key) < 3:
        key = key.zfill(3)
    entry = AS568_TABLE.get(key)
    return dict(entry) if entry else None


def find_nearest_as568(
    od_mm: float,
    *,
    cs_mm: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Find the closest standard AS568 O-ring by outer diameter (optionally filtered by cross-section)."""
    best: Optional[Dict[str, Any]] = None
    best_err = 1e9
    for dash, info in AS568_TABLE.items():
        if cs_mm is not None and abs(float(info["cs_mm"]) - float(cs_mm)) > 0.35:
            continue
        err = abs(float(info["od_mm"]) - float(od_mm))
        if err < best_err:
            best_err = err
            best = dict(info)
            best["od_error_mm"] = round(float(info["od_mm"]) - float(od_mm), 2)
    return best


def validate_as568_gland(
    dash: str | int,
    groove_id_mm: float,
    groove_od_mm: float,
    groove_depth_mm: float,
    *,
    seal_type: str = "face",
) -> Dict[str, Any]:
    """Audit a machined/printed O-ring gland against official SAE AS568B & Parker O-Ring Handbook rules.

    `seal_type`:
      - `'face'` (default): axial static face seal (squeeze 15-30% target, 12-35% hard window)
      - `'radial'` / `'radial_piston'`: static piston groove sealing against outer bore (stretch 1-5%, squeeze 10-25%)
      - `'radial_rod'`: static rod groove sealing against inner shaft (OD compression <= 3%, squeeze 10-25%)
      - `'dynamic_radial'`: reciprocating radial seal (tighter squeeze 8-20%, fill <= 80% warn / 90% fail)
    """
    info = lookup_as568(dash)
    if info is None:
        return {
            "status": "FAIL",
            "dash": str(dash),
            "issues": [f"Unknown AS568 dash size '{dash}'."],
        }

    st = str(seal_type or "face").strip().lower()
    ring_id = float(info["id_mm"])
    ring_cs = float(info["cs_mm"])
    ring_od = float(info["od_mm"])
    g_id = float(groove_id_mm)
    g_od = float(groove_od_mm)
    g_depth = float(groove_depth_mm)
    g_width = 0.5 * (g_od - g_id)

    issues: List[str] = []
    warnings: List[str] = []
    excess_circ_mm = round(math.pi * (ring_id - g_od), 2) if ring_id > g_od else 0.0
    stretch_pct = round(100.0 * (g_id - ring_id) / max(ring_id, 1e-6), 1)
    # Parker Handbook: ~0.5% CS thinning per 1% stretch on radial piston seals
    eff_cs = ring_cs * (1.0 - 0.005 * max(0.0, stretch_pct)) if st in ("radial", "radial_piston", "dynamic_radial") else ring_cs
    squeeze_pct = round(100.0 * (eff_cs - g_depth) / max(eff_cs, 1e-6), 1)
    ring_area = math.pi * (0.5 * eff_cs) ** 2
    gland_area = max(g_width * g_depth, 1e-6)
    fill_pct = round(100.0 * ring_area / gland_area, 1)

    if g_width <= 0.0 or g_depth <= 0.0:
        issues.append(f"Invalid gland dimensions: width={g_width:.2f} mm, depth={g_depth:.2f} mm.")

    if st in ("radial", "radial_piston", "dynamic_radial"):
        if stretch_pct < 0.0:
            issues.append(
                f"AS568-{info['dash']} ID ({ring_id:.2f} mm) exceeds radial groove root ({g_id:.2f} mm); "
                f"loose ring ({stretch_pct:.1f}% stretch) will roll/pinch during assembly."
            )
        elif stretch_pct > 8.0:
            issues.append(
                f"AS568-{info['dash']} radial stretch {stretch_pct:.1f}% exceeds 8% maximum (severe CS thinning & stress relaxation)."
            )
        elif stretch_pct > 5.0:
            warnings.append(f"AS568-{info['dash']} radial stretch {stretch_pct:.1f}% exceeds 5% recommended target.")
        if ring_id > g_od:
            issues.append(f"AS568-{info['dash']} ID ({ring_id:.2f} mm) exceeds bore/groove OD ({g_od:.2f} mm).")
    elif st == "radial_rod":
        od_comp_pct = round(100.0 * (ring_od - g_od) / max(g_od, 1e-6), 1)
        if ring_id > g_id + 0.5:
            issues.append(f"AS568-{info['dash']} ID ({ring_id:.2f} mm) is larger than rod diameter ({g_id:.2f} mm); loss of rod contact.")
        if od_comp_pct > 5.0:
            issues.append(f"AS568-{info['dash']} OD ({ring_od:.2f} mm) has {od_comp_pct:.1f}% peripheral compression in bore ({g_od:.2f} mm); buckling risk.")
        elif od_comp_pct > 3.0:
            warnings.append(f"AS568-{info['dash']} OD compression {od_comp_pct:.1f}% exceeds 3% recommended rod-gland limit.")
    else:
        # Static axial face seal
        if ring_id > g_od:
            issues.append(
                f"AS568-{info['dash']} ID ({ring_id:.2f} mm) exceeds groove outer wall ({g_od:.2f} mm) "
                f"(+{excess_circ_mm:.1f} mm excess circumference — will buckle/pinch!)."
            )
        elif ring_od > g_od + 0.65:
            issues.append(
                f"AS568-{info['dash']} OD ({ring_od:.2f} mm) is oversized for groove OD ({g_od:.2f} mm)."
            )
        elif ring_id < g_id - 1.2:
            warnings.append(
                f"AS568-{info['dash']} ID ({ring_id:.2f} mm) is >1.2 mm smaller than groove inner wall ({g_id:.2f} mm); high stretch."
            )

    if st == "dynamic_radial":
        sq_fail_lo, sq_fail_hi, sq_warn_lo, sq_warn_hi = 6.0, 25.0, 8.0, 20.0
        fill_warn, fill_fail = 80.0, 90.0
    elif st in ("radial", "radial_piston", "radial_rod"):
        sq_fail_lo, sq_fail_hi, sq_warn_lo, sq_warn_hi = 8.0, 30.0, 10.0, 25.0
        fill_warn, fill_fail = 85.0, 95.0
    else:
        sq_fail_lo, sq_fail_hi, sq_warn_lo, sq_warn_hi = 12.0, 35.0, 15.0, 30.0
        fill_warn, fill_fail = 85.0, 95.0

    if squeeze_pct < sq_fail_lo or squeeze_pct > sq_fail_hi:
        issues.append(
            f"O-ring squeeze {squeeze_pct:.1f}% outside safe {st} elastomer window "
            f"({sq_fail_lo:g}–{sq_fail_hi:g}%, CS={eff_cs:.2f} mm vs depth={g_depth:.2f} mm)."
        )
    elif squeeze_pct < sq_warn_lo or squeeze_pct > sq_warn_hi:
        warnings.append(f"O-ring squeeze {squeeze_pct:.1f}% sits near margin of {sq_warn_lo:g}–{sq_warn_hi:g}% {st} target.")

    if fill_pct > fill_fail:
        issues.append(f"Gland volume fill {fill_pct:.1f}% > {fill_fail:g}% (extrusion/overfill hydraulic lock risk).")
    elif fill_pct > fill_warn:
        warnings.append(f"Gland volume fill {fill_pct:.1f}% > {fill_warn:g}% (tight tolerance margin).")

    nearest = find_nearest_as568(g_od - 0.5, cs_mm=ring_cs)
    if issues and (ring_id > g_od or ring_od > g_od + 0.65) and nearest is not None:
        issues.append(
            f"Nearest matching size for groove OD {g_od:.2f} mm is AS568-{nearest['dash']} "
            f"(ID {nearest['id_mm']:.2f} / OD {nearest['od_mm']:.2f} mm)."
        )

    status = "FAIL" if issues else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "seal_type": st,
        "dash": info["dash"],
        "ring_id_mm": ring_id,
        "ring_od_mm": ring_od,
        "ring_cs_mm": ring_cs,
        "groove_id_mm": round(g_id, 2),
        "groove_od_mm": round(g_od, 2),
        "groove_depth_mm": round(g_depth, 2),
        "stretch_pct": stretch_pct,
        "squeeze_pct": squeeze_pct,
        "fill_pct": fill_pct,
        "excess_circumference_mm": excess_circ_mm,
        "issues": issues,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# IP68 Cable Glands (Metric EN 62444 & PG DIN 40430)
# ---------------------------------------------------------------------------

CABLE_GLANDS: Dict[str, Dict[str, Any]] = {
    "M12": {"thread": "M12x1.5", "panel_hole_mm": 12.2, "cable_od_min_mm": 3.0, "cable_od_max_mm": 6.5, "wrench_hex_mm": 15.0, "locknut_od_mm": 17.5, "ip": "IP68"},
    "M16": {"thread": "M16x1.5", "panel_hole_mm": 16.2, "cable_od_min_mm": 4.0, "cable_od_max_mm": 8.0, "wrench_hex_mm": 19.0, "locknut_od_mm": 22.0, "ip": "IP68"},
    "M20": {"thread": "M20x1.5", "panel_hole_mm": 20.2, "cable_od_min_mm": 6.0, "cable_od_max_mm": 12.0, "wrench_hex_mm": 24.0, "locknut_od_mm": 27.5, "ip": "IP68"},
    "M25": {"thread": "M25x1.5", "panel_hole_mm": 25.2, "cable_od_min_mm": 13.0, "cable_od_max_mm": 18.0, "wrench_hex_mm": 33.0, "locknut_od_mm": 37.0, "ip": "IP68"},
    "M32": {"thread": "M32x1.5", "panel_hole_mm": 32.2, "cable_od_min_mm": 18.0, "cable_od_max_mm": 25.0, "wrench_hex_mm": 42.0, "locknut_od_mm": 46.5, "ip": "IP68"},
    "M40": {"thread": "M40x1.5", "panel_hole_mm": 40.3, "cable_od_min_mm": 22.0, "cable_od_max_mm": 32.0, "wrench_hex_mm": 53.0, "locknut_od_mm": 58.0, "ip": "IP68"},
    "PG7": {"thread": "PG7", "panel_hole_mm": 12.7, "cable_od_min_mm": 3.0, "cable_od_max_mm": 6.5, "wrench_hex_mm": 15.0, "locknut_od_mm": 18.5, "ip": "IP68"},
    "PG9": {"thread": "PG9", "panel_hole_mm": 15.4, "cable_od_min_mm": 4.0, "cable_od_max_mm": 8.0, "wrench_hex_mm": 19.0, "locknut_od_mm": 22.0, "ip": "IP68"},
    "PG11": {"thread": "PG11", "panel_hole_mm": 18.8, "cable_od_min_mm": 5.0, "cable_od_max_mm": 10.0, "wrench_hex_mm": 22.0, "locknut_od_mm": 25.0, "ip": "IP68"},
    "PG13.5": {"thread": "PG13.5", "panel_hole_mm": 20.6, "cable_od_min_mm": 6.0, "cable_od_max_mm": 12.0, "wrench_hex_mm": 24.0, "locknut_od_mm": 27.5, "ip": "IP68"},
    "PG16": {"thread": "PG16", "panel_hole_mm": 22.7, "cable_od_min_mm": 10.0, "cable_od_max_mm": 14.0, "wrench_hex_mm": 27.0, "locknut_od_mm": 31.0, "ip": "IP68"},
    "PG21": {"thread": "PG21", "panel_hole_mm": 28.5, "cable_od_min_mm": 13.0, "cable_od_max_mm": 18.0, "wrench_hex_mm": 33.0, "locknut_od_mm": 37.0, "ip": "IP68"},
    "PG29": {"thread": "PG29", "panel_hole_mm": 37.2, "cable_od_min_mm": 18.0, "cable_od_max_mm": 25.0, "wrench_hex_mm": 42.0, "locknut_od_mm": 47.0, "ip": "IP68"},
}

# ---------------------------------------------------------------------------
# Panel-Mount Connector Cutouts (mm)
# ---------------------------------------------------------------------------

PANEL_CUTOUTS: Dict[str, Dict[str, Any]] = {
    "weipu_sp13": {"shape": "d_hole", "dia_mm": 13.0, "flat_mm": 11.7, "max_panel_mm": 4.0, "source": "Weipu SP13 Datasheet"},
    "weipu_sp17": {"shape": "d_hole", "dia_mm": 17.0, "flat_mm": 15.6, "max_panel_mm": 4.0, "source": "Weipu SP17 Datasheet"},
    "weipu_sp21": {"shape": "d_hole", "dia_mm": 21.0, "flat_mm": 19.6, "max_panel_mm": 4.0, "source": "Weipu SP21 Datasheet"},
    "gx12": {"shape": "round", "dia_mm": 12.2, "max_panel_mm": 4.0, "source": "GX12 Panel Mount Spec"},
    "gx16": {"shape": "round", "dia_mm": 16.2, "max_panel_mm": 4.5, "source": "GX16 Panel Mount Spec"},
    "gx20": {"shape": "round", "dia_mm": 20.2, "max_panel_mm": 5.0, "source": "GX20 Panel Mount Spec"},
    "neutrik_d_series": {"shape": "round", "dia_mm": 24.0, "mount_holes_mm": 3.2, "mount_xy_mm": [19.0, 24.0], "flange_mm": [26.0, 31.0], "source": "Neutrik D-Size Standard"},
    "iec_c14_snap": {"shape": "rect", "width_mm": 27.5, "height_mm": 20.0, "corner_r_mm": 2.0, "max_panel_mm": 2.0, "source": "Schurter IEC C14 Snap-In"},
    "iec_c14_flange": {"shape": "rect", "width_mm": 28.0, "height_mm": 20.5, "mount_pitch_mm": 40.0, "mount_holes_mm": 3.4, "source": "Schurter IEC C14 Screw-Flange"},
    "sma_bulkhead": {"shape": "d_hole", "dia_mm": 6.5, "flat_mm": 5.9, "max_panel_mm": 3.5, "source": "Amphenol SMA Bulkhead"},
    "wetlink_m10": {"shape": "round", "dia_mm": 10.2, "counterbore_dia_mm": 17.5, "thread": "M10x1.5", "source": "Blue Robotics WetLink M10"},
    "binder_m12_panel": {"shape": "d_hole", "dia_mm": 16.2, "flat_mm": 15.0, "thread": "M16x1.5", "source": "Binder M12 Bulkhead"},
}

# ---------------------------------------------------------------------------
# PCB Standoffs, Brass Heat-Set Inserts & DIN Rail Profiles (mm)
# ---------------------------------------------------------------------------

PCB_STANDOFFS: Dict[str, Dict[str, Any]] = {
    "M2": {"thread": "M2x0.4", "hex_af_mm": 4.0, "pcb_hole_mm": 2.2, "pad_keepout_mm": 4.8, "std_lengths_mm": [4, 5, 6, 8, 10, 12, 15, 20]},
    "M2.5": {"thread": "M2.5x0.45", "hex_af_mm": 4.5, "pcb_hole_mm": 2.75, "pad_keepout_mm": 5.6, "std_lengths_mm": [5, 6, 8, 10, 11, 12, 15, 20]},
    "M3": {"thread": "M3x0.5", "hex_af_mm": 5.5, "pcb_hole_mm": 3.2, "pad_keepout_mm": 6.4, "std_lengths_mm": [5, 6, 8, 10, 12, 15, 20, 25, 30]},
    "M4": {"thread": "M4x0.7", "hex_af_mm": 7.0, "pcb_hole_mm": 4.3, "pad_keepout_mm": 8.0, "std_lengths_mm": [6, 8, 10, 12, 15, 20, 25, 30]},
}

HEAT_SET_INSERTS: Dict[str, Dict[str, Any]] = {
    "M2": {"hole_dia_mm": 3.2, "min_depth_mm": 4.5, "min_boss_od_mm": 6.4, "insert_od_mm": 3.5, "source": "CNC Kitchen / Ruthex M2"},
    "M2.5": {"hole_dia_mm": 4.0, "min_depth_mm": 5.5, "min_boss_od_mm": 7.6, "insert_od_mm": 4.6, "source": "CNC Kitchen / Ruthex M2.5"},
    "M3": {"hole_dia_mm": 4.0, "min_depth_mm": 6.5, "min_boss_od_mm": 8.0, "insert_od_mm": 4.6, "source": "CNC Kitchen / Voron M3x5x4"},
    "M4": {"hole_dia_mm": 5.6, "min_depth_mm": 9.0, "min_boss_od_mm": 10.8, "insert_od_mm": 6.3, "source": "CNC Kitchen / Ruthex M4"},
    "M5": {"hole_dia_mm": 6.4, "min_depth_mm": 10.5, "min_boss_od_mm": 12.5, "insert_od_mm": 7.1, "source": "CNC Kitchen / Ruthex M5"},
    "M6": {"hole_dia_mm": 8.0, "min_depth_mm": 13.5, "min_boss_od_mm": 15.5, "insert_od_mm": 8.7, "source": "Ruthex M6"},
}

DIN_RAIL_PROFILES: Dict[str, Dict[str, float]] = {
    "TS35_7_5": {"width_mm": 35.0, "height_mm": 7.5, "thickness_mm": 1.0, "inner_width_mm": 27.0},
    "TS35_15": {"width_mm": 35.0, "height_mm": 15.0, "thickness_mm": 1.5, "inner_width_mm": 27.0},
    "TS15": {"width_mm": 15.0, "height_mm": 5.5, "thickness_mm": 1.0, "inner_width_mm": 10.5},
}


def lookup_cable_gland(size: str) -> Optional[Dict[str, Any]]:
    """Lookup Metric (`M12`..`M40`) or PG (`PG7`..`PG29`) IP68 cable gland dimensions."""
    key = str(size or "").strip().upper()
    entry = CABLE_GLANDS.get(key)
    return {"size": key, **entry} if entry else None


def find_cable_gland_for_od(cable_od_mm: float, *, series: str = "metric") -> Optional[Dict[str, Any]]:
    """Return the smallest standard IP68 cable gland accepting `cable_od_mm`."""
    od = float(cable_od_mm)
    prefix = "PG" if str(series).strip().lower() == "pg" else "M"
    matches = [
        {"size": k, **v}
        for k, v in CABLE_GLANDS.items()
        if k.startswith(prefix) and v["cable_od_min_mm"] <= od <= v["cable_od_max_mm"]
    ]
    if not matches:
        return None
    matches.sort(key=lambda item: float(item["panel_hole_mm"]))
    return matches[0]


def lookup_panel_cutout(name: str) -> Optional[Dict[str, Any]]:
    """Lookup standard panel-mount connector cutout geometry."""
    key = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    entry = PANEL_CUTOUTS.get(key)
    return {"id": key, **entry} if entry else None


def lookup_pcb_standoff(size: str) -> Optional[Dict[str, Any]]:
    """Lookup PCB hex standoff dimensions (`M2`, `M2.5`, `M3`, `M4`)."""
    key = str(size or "").strip().upper()
    entry = PCB_STANDOFFS.get(key)
    return {"size": key, **entry} if entry else None


def lookup_heat_set_insert(size: str) -> Optional[Dict[str, Any]]:
    """Lookup brass threaded heat-set insert hole/boss recommendations (`M2`..`M6`)."""
    key = str(size or "").strip().upper()
    entry = HEAT_SET_INSERTS.get(key)
    return {"size": key, **entry} if entry else None
