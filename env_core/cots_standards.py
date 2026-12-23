"""Standard COTS Hardware Lookup Tables & Gland Validators (`env_core.cots_standards`).

Provides zero-hallucination SAE AS568 O-ring dimensions (`-001` through `-475`),
pattern parsing for CAD body names (`Ref_ORing_AS568_156`), nearest-size matching,
and static face / radial gland validation (circumference mismatch, squeeze %, fill %).
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Optional, Tuple


_INCH_MM = 25.4


def _in_to_mm(inches: float) -> float:
    return round(float(inches) * _INCH_MM, 2)


def _trunc_or_half_even_in(val: float) -> float:
    # SAE AS568 drops the half-thou on .001/.006/.009/.012 in specific standard increments
    return round(val + 1e-9, 3)


def _build_as568_table() -> Dict[str, Dict[str, float]]:
    """Construct complete SAE AS568 O-ring size table (`001`..`475`) in inches & mm."""
    # Exact AS568 inch IDs -> cross-section inches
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
    for d in range(13, 29):
        nom = 7.0 / 16.0 + (d - 13) / 16.0
        # Standard AS568-013..028 round down on exact .xxx5
        id_in = round(nom - 0.011 - 1e-6, 3) if (d % 2 == 1 and d >= 13) else round(nom - 0.011, 3)
        # Keep exact published table values (-013=0.426, -028=1.364)
        if d == 28:
            id_in = 1.364
        elif d == 13:
            id_in = 0.426
        else:
            id_in = round(nom - 0.011, 3)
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
        # AS568 alternates .xxx1/.xxx4/.xxx6/.xxx9 for 1/16 steps minus 0.0165/0.016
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
    """Audit a machined/printed O-ring gland against official SAE AS568 dimensions.

    Checks ID/OD wall clearance, excess-circumference buckling, squeeze %, and volume fill %.
    """
    info = lookup_as568(dash)
    if info is None:
        return {
            "status": "FAIL",
            "dash": str(dash),
            "issues": [f"Unknown AS568 dash size '{dash}'."],
        }

    ring_id = float(info["id_mm"])
    ring_cs = float(info["cs_mm"])
    ring_od = float(info["od_mm"])
    g_id = float(groove_id_mm)
    g_od = float(groove_od_mm)
    g_depth = float(groove_depth_mm)
    g_width = 0.5 * (g_od - g_id)

    issues = []
    warnings = []
    excess_circ_mm = round(math.pi * (ring_id - g_od), 2) if ring_id > g_od else 0.0
    squeeze_pct = round(100.0 * (ring_cs - g_depth) / max(ring_cs, 1e-6), 1)
    ring_area = math.pi * (0.5 * ring_cs) ** 2
    gland_area = max(g_width * g_depth, 1e-6)
    fill_pct = round(100.0 * ring_area / gland_area, 1)

    if g_width <= 0.0 or g_depth <= 0.0:
        issues.append(f"Invalid gland dimensions: width={g_width:.2f} mm, depth={g_depth:.2f} mm.")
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

    if squeeze_pct < 12.0 or squeeze_pct > 35.0:
        issues.append(
            f"O-ring squeeze {squeeze_pct:.1f}% outside safe static elastomer window (12–35%, CS={ring_cs:.2f} mm vs depth={g_depth:.2f} mm)."
        )
    elif squeeze_pct < 15.0 or squeeze_pct > 30.0:
        warnings.append(f"O-ring squeeze {squeeze_pct:.1f}% sits near margin of 15–30% static target.")

    if fill_pct > 95.0:
        issues.append(f"Gland volume fill {fill_pct:.1f}% > 95% (extrusion/overfill hydraulic lock risk).")
    elif fill_pct > 85.0:
        warnings.append(f"Gland volume fill {fill_pct:.1f}% > 85% (tight tolerance margin).")

    nearest = find_nearest_as568(g_od - 0.5, cs_mm=ring_cs)
    if issues and (ring_id > g_od or ring_od > g_od + 0.65) and nearest is not None:
        issues.append(f"Nearest matching size for groove OD {g_od:.2f} mm is AS568-{nearest['dash']} (ID {nearest['id_mm']:.2f} / OD {nearest['od_mm']:.2f} mm).")

    status = "FAIL" if issues else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "seal_type": seal_type,
        "dash": info["dash"],
        "ring_id_mm": ring_id,
        "ring_od_mm": ring_od,
        "ring_cs_mm": ring_cs,
        "groove_id_mm": round(g_id, 2),
        "groove_od_mm": round(g_od, 2),
        "groove_depth_mm": round(g_depth, 2),
        "squeeze_pct": squeeze_pct,
        "fill_pct": fill_pct,
        "excess_circumference_mm": excess_circ_mm,
        "issues": issues,
        "warnings": warnings,
    }
