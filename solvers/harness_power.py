"""Unified Wiring Harness Power-Flow, Voltage-Drop, Ampacity, Connector & Fuse-Coordination Solver.

Consumes CAD-extracted wire lengths combined with declarative power-tree branches in `system.yaml` to compute:
  - Copper resistance at elevated enclosure temperature (alpha_Cu = 0.00393/K) across 0000..36 AWG and IEC mm²
  - Datasheet-grounded connector validation & 2-pole series contact resistance via `env_core.electronics_lib`
    (continuous current, peak current, rated voltage, AWG crimp range, and automatic replacement recommendations)
  - Cruise, peak-burst, and low-SOC sag voltage drops (V and %) and load-end minimum voltages
  - Bundled/enclosed wire ampacity safety factor (AS50881/NEC bundle-count & insulation-class derating) & I²R loss
  - Independent evaluation of voltage drop, low-SOC brownout, ampacity SF (>= 1.25x), connectors, fuse coordination,
    3D CAD route length audit, and regulator OCP / actuator stall margins (no `elif` masking!)
  - Domain-agnostic, 1-chart-per-image plots via `env_core.plot_style`
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.electronics_lib import recommend_connectors, resolve_connector
from env_core.plot_style import apply_veriment_plot_style
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


# Copper resistance at 20°C (Ohm / m) and conservative enclosed/bundled continuous ampacity (A)
# Covers every integer AWG gauge from 4/0 (-3) through 36 AWG.
AWG_TABLE: Dict[int, Tuple[float, float]] = {
    -3: (0.000161, 260.0),  # 0000 / 4/0 AWG
    -2: (0.000203, 225.0),  # 000 / 3/0 AWG
    -1: (0.000256, 195.0),  # 00 / 2/0 AWG
    0:  (0.000323, 170.0),  # 0 / 1/0 AWG
    1:  (0.000407, 150.0),
    2:  (0.000513, 130.0),
    3:  (0.000647, 115.0),
    4:  (0.000815, 100.0),
    5:  (0.001028, 90.0),
    6:  (0.001296, 80.0),
    7:  (0.001634, 70.0),
    8:  (0.002061, 60.0),
    9:  (0.002599, 52.0),
    10: (0.003277, 45.0),
    11: (0.004132, 38.0),
    12: (0.005211, 32.0),
    13: (0.006571, 27.0),
    14: (0.008286, 22.0),
    15: (0.010450, 18.5),
    16: (0.013170, 15.5),
    17: (0.016610, 13.0),
    18: (0.020950, 11.0),
    19: (0.026420, 9.0),
    20: (0.033310, 7.5),
    21: (0.042000, 6.2),
    22: (0.052960, 5.0),
    23: (0.066800, 4.0),
    24: (0.084220, 3.2),
    25: (0.106200, 2.5),
    26: (0.133900, 2.0),
    27: (0.168900, 1.6),
    28: (0.212900, 1.2),
    29: (0.268500, 0.95),
    30: (0.338600, 0.75),
    31: (0.426900, 0.60),
    32: (0.538300, 0.48),
    33: (0.678800, 0.38),
    34: (0.856000, 0.30),
    35: (1.079000, 0.24),
    36: (1.361000, 0.19),
}

# Standard IEC metric conductor cross-sections (mm^2) -> (Ohm/m @ 20C, conservative enclosed continuous A, equiv AWG)
METRIC_MM2_TABLE: Dict[float, Tuple[float, float, int]] = {
    0.14: (0.123100, 2.0, 26),
    0.25: (0.068960, 3.5, 24),
    0.34: (0.050710, 5.0, 22),
    0.50: (0.034480, 7.5, 20),
    0.75: (0.022990, 10.5, 18),
    1.00: (0.017240, 13.5, 17),
    1.50: (0.011490, 18.0, 16),
    2.50: (0.006896, 25.0, 14),
    4.00: (0.004310, 34.0, 12),
    6.00: (0.002873, 44.0, 10),
    10.0: (0.001724, 62.0, 8),
    16.0: (0.001078, 85.0, 6),
    25.0: (0.000690, 115.0, 4),
    35.0: (0.000493, 140.0, 2),
    50.0: (0.000345, 175.0, 0),
    70.0: (0.000246, 220.0, -2),
    95.0: (0.000181, 265.0, -3),
}

# Insulation class temperature derating multiplier relative to 125-200 C silicone/XLPE baseline
_INSULATION_CLASS_MULT: Dict[str, float] = {
    "pvc_80c": 0.78,
    "pvc": 0.78,
    "pvc_105c": 0.90,
    "xlpe_125c": 1.00,
    "xlpe": 1.00,
    "txl": 1.00,
    "gxl": 1.00,
    "etfe": 1.05,
    "tefzel": 1.05,
    "ptfe": 1.10,
    "silicone_200c": 1.05,
    "silicone": 1.05,
}


def _bundle_derating_factor(bundle_count: Optional[int], insulated_bundle: bool) -> float:
    """AS50881 / NEC bundle-count ampacity derating multiplier."""
    if bundle_count is not None and int(bundle_count) > 1:
        n = int(bundle_count)
        if n <= 3:
            return 0.85
        if n <= 6:
            return 0.75
        if n <= 9:
            return 0.68
        if n <= 20:
            return 0.60
        return 0.50
    return 0.85 if insulated_bundle else 1.0


def _parse_awg(awg_str: str | int | float | None) -> Optional[int]:
    """Parse an AWG gauge specification cleanly (fail-closed: returns `None` if invalid/out-of-range).

    Supports ints (`18`), bare numeric strings (`"26"`), suffixed strings (`"18AWG"`, `"14 G"`),
    and multi-zero gauges (`"00"`, `"2/0 AWG"`, `"4/0"`).
    """
    if awg_str is None or isinstance(awg_str, bool):
        return None
    if isinstance(awg_str, int):
        return awg_str if awg_str in AWG_TABLE else None
    if isinstance(awg_str, float):
        if math.isfinite(awg_str) and abs(awg_str - round(awg_str)) < 1e-6:
            iv = int(round(awg_str))
            return iv if iv in AWG_TABLE else None
        return None

    s = str(awg_str).strip()
    if not s:
        return None
    # Reject metric mm^2 strings here (handled by _resolve_conductor)
    if re.search(r"mm\s*(?:\^?2|²)", s, re.IGNORECASE):
        return None

    # Multi-zero gauges: 4/0, 3/0, 2/0, 1/0, 0000, 000, 00
    m_slash = re.fullmatch(r"([1-4])/0(?:\s*(?:awg|g))?", s, re.IGNORECASE)
    if m_slash:
        val = -(int(m_slash.group(1)) - 1)
        return val if val in AWG_TABLE else None
    m_zeros = re.fullmatch(r"(0{2,4})(?:\s*(?:awg|g))?", s, re.IGNORECASE)
    if m_zeros:
        val = -(len(m_zeros.group(1)) - 1)
        return val if val in AWG_TABLE else None

    # Bare numeric or AWG/G-suffixed integer
    m = re.fullmatch(r"(\d{1,2})\s*(?:awg|g)?", s, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return val if val in AWG_TABLE else None
    m_in = re.search(r"(?<![a-z0-9.])(\d{1,2})\s*(?:awg|g\b)", s, re.IGNORECASE)
    if m_in:
        val = int(m_in.group(1))
        return val if val in AWG_TABLE else None
    return None


def _resolve_conductor(spec: Any) -> Optional[Tuple[float, float, int, float, str]]:
    """Resolve AWG or IEC metric mm² conductor to `(r_ohm_per_m_20c, ampacity_a, equiv_awg, area_mm2, label)`.

    Returns `None` (fail-closed!) on any unparseable or out-of-range specification.
    """
    if spec is None:
        return None
    s = str(spec).strip()
    m_mm2 = re.fullmatch(r"(\d+(?:\.\d+)?)\s*mm\s*(?:\^?2|²)", s, re.IGNORECASE)
    if m_mm2:
        area = float(m_mm2.group(1))
        if area <= 0.0:
            return None
        # Exact or nearest standard IEC cross-section (within 5%), else analytical R = rho/A
        for std_a, (r_m, amp_a, eq_awg) in METRIC_MM2_TABLE.items():
            if abs(area - std_a) / std_a <= 0.05:
                return (r_m, amp_a, eq_awg, area, f"{area:g} mm²")
        if 0.05 <= area <= 150.0:
            r_m = 0.017241 / area
            # Conservative enclosed ampacity fit calibrated to METRIC_MM2_TABLE
            amp_a = 13.5 * (area ** 0.65)
            eq_awg = max(-3, min(36, int(round(-39.0 * math.log10(area / 0.012668) / 3.0))))
            return (r_m, round(amp_a, 2), eq_awg, area, f"{area:g} mm²")
        return None

    awg = _parse_awg(spec)
    if awg is None or awg not in AWG_TABLE:
        return None
    r_m, amp_a = AWG_TABLE[awg]
    area_mm2 = 0.012668 * (92.0 ** ((36.0 - awg) / 19.5))
    lbl = f"{1 - awg}/0 AWG" if awg < 0 else f"{awg} AWG"
    return (r_m, amp_a, awg, area_mm2, lbl)


def _format_connector_recs(
    *,
    current_a: float,
    voltage_v: float,
    awg: Optional[int],
) -> str:
    recs = recommend_connectors(current_a=current_a, voltage_v=voltage_v, awg=awg, limit=3)
    if not recs and awg is not None:
        recs = recommend_connectors(current_a=current_a, voltage_v=voltage_v, awg=None, limit=3)
    if not recs:
        return "Upsize connector family to match required continuous/peak current, voltage, and wire gauge."
    names = ", ".join(
        f"{r['id']} ({r.get('label', r['id'])}, {r.get('rated_current_a', 0):g}A/{r.get('rated_voltage_v', 0):g}V, AWG {r.get('awg_min', '?')}-{r.get('awg_max', '?')})"
        for r in recs
    )
    return f"Replace with a rated connector such as: {names}."


def _should_skip_plots(design: Optional[DesignIR] = None, cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("VERIMENT_SKIP_PLOTS", "").strip().lower() in ("1", "true", "yes"):
        return True
    if cfg and cfg.get("_skip_plots"):
        return True
    if design is not None:
        if getattr(design, "_skip_plots", False):
            return True
        if isinstance(design.raw, dict) and design.raw.get("_skip_plots"):
            return True
    return False


@REGISTRY.register(
    solver_id="harness_power",
    check_ids=["elec.harness_power_flow"],
    tier=Tier.T1_LIVE_GEOM,
    description="Computes harness voltage drop, low-SOC sag, wire heating, connector ratings, ampacity margins, and fuse coordination.",
)
def run_harness_power(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    hcfg = design.harness or {}
    branches = hcfg.get("branches", [])
    if not branches:
        return []
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    wire_lengths: Dict[str, Dict[str, Any]] = {}
    if "wire_lengths_json" in hcfg and hcfg["wire_lengths_json"]:
        wp = design.resolve_path(hcfg["wire_lengths_json"])
        if wp.exists():
            wire_lengths = json.loads(wp.read_text(encoding="utf-8"))

    cu_temp_c = float(hcfg.get("copper_temp_c", 60.0))
    temp_factor = 1.0 + 0.00393 * (cu_temp_c - 20.0)
    has_pack_esr_cfg = "pack_internal_resistance_ohm" in hcfg and hcfg["pack_internal_resistance_ohm"] is not None
    pack_esr_ohm = float(hcfg.get("pack_internal_resistance_ohm", 0.0) or 0.0)
    global_low_soc_v = hcfg.get("min_supply_v", hcfg.get("low_soc_v"))

    results: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    worst_v_margin = 10.0
    worst_amp_sf = 10.0
    tot_cruise_loss_w = 0.0
    tot_peak_loss_w = 0.0

    for br in branches:
        name = str(br["name"])
        v_nom = float(br["nominal_v"])
        v_min_req = float(br["min_load_v"])
        v_max_bus = float(br.get("max_supply_v", br.get("v_max_v", v_nom)))
        v_low_soc = br.get("min_supply_v", br.get("v_supply_min_v", br.get("low_soc_v", global_low_soc_v)))
        v_low_soc_f = float(v_low_soc) if v_low_soc is not None else None
        i_cruise = float(br["cruise_a"])
        i_peak = float(br["peak_a"])
        fuse_a = float(br.get("upstream_fuse_a", 0.0) or 0.0)
        fuse_note = str(br.get("fuse_note", "") or "")
        include_pack_esr = bool(br.get("include_pack_esr", False))
        return_factor = float(br.get("return_factor", 2.0))
        if return_factor <= 0.0:
            return_factor = 2.0

        bundle_count = br.get("bundle_count")
        bundle_factor = _bundle_derating_factor(bundle_count, bool(br.get("insulated_bundle", False)))
        ins_cls = str(br.get("insulation_class", "") or "").strip().lower()
        ins_mult = _INSULATION_CLASS_MULT.get(ins_cls, 1.0) if ins_cls else 1.0
        amp_env_mult = bundle_factor * ins_mult

        r_wire_total = 0.0
        min_awg_ampacity = 1e9
        min_awg_used: Optional[int] = None
        min_area_mm2 = 1e9
        min_cond_label = ""
        total_len_mm = 0.0
        one_way_len_mm = 0.0
        conductor_errors: List[str] = []

        segments = br.get("segments") or []
        if segments:
            # Single-segment branches represent one-way route length unless caller explicitly declares
            # `length_is_round_trip: true` (matching the `length_mm` shorthand below).
            seg_return_mult = (
                return_factor
                if len(segments) == 1 and not bool(br.get("length_is_round_trip", False))
                else 1.0
            )
            for seg in segments:
                if isinstance(seg, str):
                    w = wire_lengths.get(seg, {})
                    if not w:
                        conductor_errors.append(f"Wire segment '{seg}' not found in `wire_lengths_json`.")
                        continue
                    length_mm = float(w.get("cad_length_mm", 0.0) or 0.0)
                    raw_awg = w.get("awg")
                    mult = 1
                else:
                    w = wire_lengths.get(seg.get("wire_id", ""), {})
                    length_mm = float(seg.get("length_mm", w.get("cad_length_mm", 0.0)) or 0.0)
                    raw_awg = seg.get("awg", w.get("awg"))
                    mult = max(int(seg.get("parallel", 1) or 1), 1)
                cond = _resolve_conductor(raw_awg)
                if cond is None:
                    conductor_errors.append(f"Unparseable or out-of-range conductor gauge `{raw_awg!r}` in segment.")
                    continue
                if length_mm <= 0.0:
                    conductor_errors.append(f"Zero/negative wire length ({length_mm} mm) in segment.")
                    continue
                r_per_m, amp_base, eq_awg, area_mm2, clbl = cond
                eff_seg_len_mm = length_mm * seg_return_mult
                r_seg = (r_per_m * temp_factor * (eff_seg_len_mm / 1000.0)) / mult
                r_wire_total += r_seg
                total_len_mm += eff_seg_len_mm
                eff_amp = amp_base * mult * amp_env_mult
                if eff_amp < min_awg_ampacity:
                    min_awg_ampacity = eff_amp
                    min_awg_used = eq_awg
                    min_area_mm2 = area_mm2 * mult
                    min_cond_label = clbl
            # One-way route length for CAD audit
            one_way_len_mm = (
                float(br["length_one_way_m"]) * 1000.0
                if "length_one_way_m" in br
                else (total_len_mm / return_factor)
            )
        elif ("awg" in br or "wire_mm2" in br) and any(
            k in br for k in ("length_one_way_m", "length_one_way_mm", "length_round_trip_m", "length_loop_mm", "length_mm")
        ):
            raw_spec = br["awg"] if "awg" in br else f"{br['wire_mm2']}mm2"
            cond = _resolve_conductor(raw_spec)
            if cond is None:
                conductor_errors.append(f"Unparseable or out-of-range conductor specification `{raw_spec!r}`.")
            else:
                r_per_m, amp_base, eq_awg, area_mm2, clbl = cond
                mult = max(int(br.get("parallel", 1) or 1), 1)
                if "length_round_trip_m" in br:
                    total_len_mm = float(br["length_round_trip_m"]) * 1000.0
                    one_way_len_mm = total_len_mm / return_factor
                elif "length_loop_mm" in br:
                    total_len_mm = float(br["length_loop_mm"])
                    one_way_len_mm = total_len_mm / return_factor
                elif "length_one_way_m" in br:
                    one_way_len_mm = float(br["length_one_way_m"]) * 1000.0
                    total_len_mm = return_factor * one_way_len_mm
                elif "length_one_way_mm" in br:
                    one_way_len_mm = float(br["length_one_way_mm"])
                    total_len_mm = return_factor * one_way_len_mm
                else:
                    # `length_mm`: treat as one-way harness length (multiplied by return_factor for DC loop)
                    # unless caller explicitly declares `length_is_round_trip: true`.
                    raw_l_mm = float(br["length_mm"])
                    if bool(br.get("length_is_round_trip", False)):
                        total_len_mm = raw_l_mm
                        one_way_len_mm = raw_l_mm / return_factor
                    else:
                        one_way_len_mm = raw_l_mm
                        total_len_mm = return_factor * raw_l_mm

                if total_len_mm <= 0.0:
                    conductor_errors.append(f"Zero/negative conductor length ({total_len_mm} mm).")
                else:
                    r_wire_total = (r_per_m * temp_factor * (total_len_mm / 1000.0)) / mult
                    min_awg_used = eq_awg
                    min_awg_ampacity = amp_base * mult * amp_env_mult
                    min_area_mm2 = area_mm2 * mult
                    min_cond_label = clbl

        # Fail closed on missing/unparseable conductor definitions (prevents 1e9 A / 0 Ohm vacuous PASS!)
        if conductor_errors or total_len_mm <= 0.0 or min_awg_ampacity >= 1e8 or min_awg_used is None:
            detail_err = "; ".join(conductor_errors) if conductor_errors else (
                f"invalid/empty conductor geometry (length={total_len_mm:.1f} mm, ampacity={min_awg_ampacity:.1f} A)"
            )
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Branch '{name}' failed conductor validation: {detail_err}",
                    severity=Status.FAIL,
                    suggested_fix="Provide valid `segments` or `awg`/`wire_mm2` + `length_one_way_m`/`length_round_trip_m`/`length_mm`.",
                )
            )
            results.append({
                "name": name, "v_nom": v_nom, "v_min_req": v_min_req, "v_load_peak": 0.0,
                "dv_cruise_v": 0.0, "dv_peak_v": 0.0, "dv_peak_pct": 100.0,
                "r_branch_mohm": 0.0, "r_eff_mohm": 0.0, "length_mm": 0.0,
                "one_way_mm": 0.0, "min_awg": 0, "ampacity_cont_a": 0.0,
                "i_cruise_a": i_cruise, "i_peak_a": i_peak, "amp_sf": 0.0,
                "p_loss_cruise_w": 0.0, "p_loss_peak_w": 0.0, "status": Status.FAIL.value,
            })
            worst_amp_sf = 0.0
            worst_v_margin = min(worst_v_margin, -1.0)
            continue

        # Validate EVERY named connector against `env_core.electronics_lib` (datasheet ratings + 2-pole series resistance)
        br_status = Status.PASS
        r_conn_mohm = 0.0
        conn_names = list(br.get("connectors") or [])
        conn_audit: List[Dict[str, Any]] = []
        if conn_names:
            for cname in conn_names:
                c_spec = resolve_connector(str(cname))
                if c_spec is None:
                    br_status = Status.FAIL
                    culprits.append(
                        Culprit(
                            entity=f"Unknown_Connector:{name}:{cname}",
                            message=f"Branch '{name}' references unknown connector '{cname}' (not found in Veriment connector catalog)!",
                            severity=Status.FAIL,
                            suggested_fix=_format_connector_recs(current_a=i_cruise, voltage_v=max(v_nom, v_max_bus), awg=min_awg_used),
                        )
                    )
                    continue

                # Series contact resistance: multiply per-contact mOhm by DC poles (2 for +/- pair, 1 for 1-pole fuse/lug)
                poles_dc = int(c_spec.get("poles_dc", 1 if c_spec.get("category") == "fuse_holder" else 2) or 2)
                eff_poles = 1 if (return_factor <= 1.05) else poles_dc
                raw_mohm = c_spec.get("contact_resistance_mohm")
                c_mohm_single = 5.0 if raw_mohm is None else float(raw_mohm)
                c_mohm_series = c_mohm_single * eff_poles
                r_conn_mohm += c_mohm_series

                c_rated_i = float(c_spec.get("rated_current_a") or 0.0)
                eff_c_rated_i = c_rated_i
                awg_derated = False
                amps_by_awg = c_spec.get("amps_by_awg")
                if min_awg_used is not None and isinstance(amps_by_awg, dict) and amps_by_awg:
                    tbl = {int(k): float(v) for k, v in amps_by_awg.items()}
                    if min_awg_used in tbl:
                        awg_rated_i = tbl[min_awg_used]
                    else:
                        ks = sorted(tbl.keys())
                        if min_awg_used < ks[0]:
                            awg_rated_i = tbl[ks[0]]
                        elif min_awg_used > ks[-1]:
                            awg_rated_i = tbl[ks[-1]]
                        else:
                            k_lo = max(k for k in ks if k < min_awg_used)
                            k_hi = min(k for k in ks if k > min_awg_used)
                            frac = (min_awg_used - k_lo) / (k_hi - k_lo)
                            awg_rated_i = round(tbl[k_lo] + (tbl[k_hi] - tbl[k_lo]) * frac, 2)
                    new_eff = min(c_rated_i, awg_rated_i) if c_rated_i > 0.0 else awg_rated_i
                    if new_eff < eff_c_rated_i - 1e-6:
                        awg_derated = True
                    eff_c_rated_i = new_eff

                c_peak_i = float(c_spec.get("peak_current_a") or (eff_c_rated_i * 1.5))
                c_rated_v = float(c_spec.get("rated_voltage_v") or 0.0)
                c_awg_min = c_spec.get("awg_min")
                c_awg_max = c_spec.get("awg_max")
                c_label = str(c_spec.get("label") or c_spec["id"])

                c_issues: List[str] = []
                if eff_c_rated_i > 0.0 and i_cruise > eff_c_rated_i * 1.001:
                    if awg_derated:
                        c_issues.append(
                            f"cruise {i_cruise:.2f} A > rated {eff_c_rated_i:g} A at {min_awg_used} AWG (max {c_rated_i:g} A)"
                        )
                    else:
                        c_issues.append(f"cruise {i_cruise:.2f} A > rated {eff_c_rated_i:g} A")
                if c_peak_i > 0.0 and i_peak > c_peak_i * 1.001:
                    c_issues.append(f"peak {i_peak:.2f} A > rated peak {c_peak_i:g} A")
                if c_rated_v > 0.0 and max(v_nom, v_max_bus) > c_rated_v * 1.001:
                    c_issues.append(f"bus {max(v_nom, v_max_bus):.1f} V > rated {c_rated_v:g} V")
                if c_awg_min is not None and c_awg_max is not None:
                    if not (int(c_awg_min) <= min_awg_used <= int(c_awg_max)):
                        c_issues.append(
                            f"wire {min_cond_label} outside crimp/termination range {int(c_awg_min)}–{int(c_awg_max)} AWG"
                        )

                conn_audit.append({
                    "query": str(cname),
                    "id": c_spec["id"],
                    "label": c_label,
                    "poles_series": eff_poles,
                    "series_mohm": round(c_mohm_series, 3),
                    "rated_current_a": eff_c_rated_i,
                    "peak_current_a": c_peak_i,
                    "rated_voltage_v": c_rated_v,
                    "passed": (len(c_issues) == 0),
                    "issues": c_issues,
                })
                if c_issues:
                    br_status = Status.FAIL
                    culprits.append(
                        Culprit(
                            entity=f"Connector_Rating:{name}:{c_spec['id']}",
                            message=f"Connector '{c_label}' on branch '{name}' exceeded: {'; '.join(c_issues)}!",
                            severity=Status.FAIL,
                            suggested_fix=_format_connector_recs(
                                current_a=max(i_cruise, i_peak / 1.5),
                                voltage_v=max(v_nom, v_max_bus),
                                awg=min_awg_used,
                            ),
                        )
                    )
        else:
            r_conn_mohm = max(0.0, float(br.get("connector_mohm_total", 0.0) or 0.0))

        r_conn = r_conn_mohm / 1000.0
        if include_pack_esr and (not has_pack_esr_cfg or pack_esr_ohm <= 0.0):
            if br_status == Status.PASS:
                br_status = Status.WARN
            culprits.append(
                Culprit(
                    entity=f"Pack_ESR_Unspecified:{name}",
                    message=f"Branch '{name}' sets `include_pack_esr: true` without an explicit positive `pack_internal_resistance_ohm`.",
                    severity=Status.WARN,
                    suggested_fix="Set `harness.pack_internal_resistance_ohm` explicitly from battery cell/pack datasheet.",
                )
            )

        r_branch = r_wire_total + r_conn
        r_eff = r_branch + (pack_esr_ohm if include_pack_esr else 0.0)

        dv_cruise = i_cruise * r_eff
        dv_peak = i_peak * r_eff
        v_load_peak = v_nom - dv_peak
        v_load_low_soc = (v_low_soc_f - dv_peak) if v_low_soc_f is not None else None
        p_loss_cruise = (i_cruise ** 2) * r_branch
        p_loss_peak = (i_peak ** 2) * r_branch
        tot_cruise_loss_w += p_loss_cruise
        tot_peak_loss_w += p_loss_peak

        # Ampacity check against cruise continuous current (peak burst allowed up to 2.0x continuous)
        amp_sf_cont = min_awg_ampacity / max(i_cruise, 1e-6)
        amp_sf_peak = (2.0 * min_awg_ampacity) / max(i_peak, 1e-6)
        amp_sf = min(amp_sf_cont, amp_sf_peak)
        v_eff_min_seen = min(v_load_peak, v_load_low_soc) if v_load_low_soc is not None else v_load_peak
        v_margin_v = v_eff_min_seen - v_min_req

        worst_amp_sf = min(worst_amp_sf, amp_sf)
        worst_v_margin = min(worst_v_margin, v_margin_v / max(v_nom - v_min_req, 0.1))

        # --- INDEPENDENT CHECKS (NO mutually exclusive `elif` masking!) ---

        # 1. Nominal-bus peak voltage drop check
        if v_load_peak < v_min_req:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=f"Voltage_Drop:{name}",
                    message=(
                        f"Peak load voltage drops to {v_load_peak:.2f} V (< {v_min_req:.2f} V minimum; "
                        f"dV={dv_peak:.2f} V across R={r_eff * 1000:.1f} mΩ)."
                    ),
                    severity=Status.FAIL,
                    suggested_fix=f"Upsize conductor (currently {min_cond_label}) or shorten harness loop.",
                )
            )

        # 2. Low-SOC / minimum supply voltage sag brownout check
        if v_load_low_soc is not None and v_load_low_soc < v_min_req:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=f"Low_SOC_Brownout:{name}",
                    message=(
                        f"Low-SOC peak voltage sags to {v_load_low_soc:.2f} V from {v_low_soc_f:.2f} V supply "
                        f"(< {v_min_req:.2f} V brownout floor; dV={dv_peak:.2f} V)!"
                    ),
                    severity=Status.FAIL,
                    suggested_fix=f"Upsize conductor ({min_cond_label}), reduce connector/pack ESR, or raise low-SOC cutoff.",
                )
            )

        # 3. Unified conductor ampacity safety factor (>= 1.25x across logic, plot, and GradeCard Metric)
        if amp_sf < 1.25:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=f"Wire_Ampacity:{name}",
                    message=(
                        f"Wire ampacity margin below 1.25x: {min_cond_label} rated {min_awg_ampacity:.1f} A cont, "
                        f"sees {i_cruise:.1f} A cruise / {i_peak:.1f} A peak (SF={amp_sf:.2f}x)."
                    ),
                    severity=Status.FAIL,
                    suggested_fix="Increase conductor cross-section by at least 2 AWG steps or split across parallel conductors.",
                )
            )

        # 3b. Optional adiabatic peak-burst I^2*t thermal limit check when `peak_duration_s` is declared
        peak_dur_s = float(br.get("peak_duration_s", 0.0) or 0.0)
        if peak_dur_s > 0.0 and min_area_mm2 < 1e8:
            # Copper adiabatic temperature rise to 150 C insulation limit: dT = (I^2 * rho * t) / (A^2 * c_v_Cu)
            # c_v_Cu = 3.45e6 J/(m^3*K), rho_Cu(T) ~ 2.0e-8 Ohm*m
            area_m2 = min_area_mm2 * 1e-6
            dt_adiab = (i_peak * i_peak * 2.0e-8 * peak_dur_s) / max((area_m2 * area_m2) * 3.45e6, 1e-18)
            if cu_temp_c + dt_adiab > 150.0:
                br_status = Status.FAIL
                culprits.append(
                    Culprit(
                        entity=f"Adiabatic_Burst:{name}",
                        message=(
                            f"Peak burst {i_peak:.1f} A for {peak_dur_s:.2f} s heats {min_cond_label} adiabatically by "
                            f"+{dt_adiab:.0f} °C (to {cu_temp_c + dt_adiab:.0f} °C > 150 °C insulation limit)!"
                        ),
                        severity=Status.FAIL,
                        suggested_fix="Increase wire cross-section or shorten peak burst duration / add current limiting.",
                    )
                )

        # 4. Upstream fuse-to-wire coordination check (FAIL on grossly unprotected fire-hazard taps!)
        if fuse_a > 0.0:
            if fuse_a > 2.5 * min_awg_ampacity:
                br_status = Status.FAIL
                culprits.append(
                    Culprit(
                        entity=f"Fuse_Coordination:{name}",
                        message=(
                            f"Unprotected thin wire tap: {min_cond_label} (cont {min_awg_ampacity:.1f} A) sits downstream "
                            f"of {fuse_a:.0f} A upstream fuse (> 2.5x wire ampacity). {fuse_note}"
                        ).strip(),
                        severity=Status.FAIL,
                        suggested_fix=(
                            f"Place a dedicated <= {max(1.0, min_awg_ampacity * 1.25):.0f} A branch fuse right at the bus "
                            "takeoff point, or upsize the tap conductor to match the upstream fuse."
                        ),
                    )
                )
            elif fuse_a > 1.35 * min_awg_ampacity:
                if br_status == Status.PASS:
                    br_status = Status.WARN
                culprits.append(
                    Culprit(
                        entity=f"Fuse_Coordination:{name}",
                        message=(
                            f"Marginal fuse coordination: {fuse_a:.0f} A upstream fuse exceeds 1.35x wire continuous "
                            f"ampacity ({min_awg_ampacity:.1f} A for {min_cond_label}). {fuse_note}"
                        ).strip(),
                        severity=Status.WARN,
                        suggested_fix="Verify fuse time-current trip curve clears before conductor reaches insulation temperature limit.",
                    )
                )

        # 5. CAD 3D route length check (apples-to-apples one-way route length vs CAD 3D path)
        cad_min_len_m = float(br.get("cad_min_length_m", 0.0) or 0.0)
        decl_route_m = one_way_len_mm / 1000.0
        if cad_min_len_m > 0.0 and decl_route_m < cad_min_len_m * 0.98:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=f"Harness_Shorter_Than_CAD_Route:{name}",
                    message=f"Branch '{name}' declared one-way route ({decl_route_m:.2f} m) is shorter than CAD 3D path ({cad_min_len_m:.2f} m)!",
                    severity=Status.FAIL,
                    suggested_fix=f"Update branch one-way length in system.yaml to >= {cad_min_len_m:.2f} m + termination slack.",
                )
            )

        # 6. Regulator OCP & multi-actuator hardware stall margin checks
        reg_ocp_a = float(br.get("regulator_ocp_a", 0.0) or 0.0)
        hw_stall_a = float(br.get("hardware_stall_a", 0.0) or 0.0)
        if hw_stall_a <= 0.0 and br.get("actuator_count") and br.get("unit_stall_a"):
            hw_stall_a = float(br["actuator_count"]) * float(br["unit_stall_a"])
        seq_homing = bool(br.get("sequential_homing_enforced", False))
        if reg_ocp_a > 0.0:
            if i_peak > reg_ocp_a * 1.001:
                br_status = Status.FAIL
                culprits.append(
                    Culprit(
                        entity=f"Peak_Exceeds_Regulator_OCP:{name}",
                        message=f"Branch '{name}' peak load {i_peak:.2f} A exceeds regulator OCP limit {reg_ocp_a:.2f} A!",
                        severity=Status.FAIL,
                        suggested_fix="Upsize regulator OCP/buck rating or reduce concurrent branch peak load.",
                    )
                )
            elif i_peak >= reg_ocp_a * 0.95 and br_status != Status.FAIL:
                br_status = Status.WARN
                culprits.append(
                    Culprit(
                        entity=f"Zero_Regulator_OCP_Margin:{name}",
                        message=f"Branch '{name}' peak load {i_peak:.2f} A leaves <5% margin below regulator OCP ({reg_ocp_a:.2f} A).",
                        severity=Status.WARN,
                        suggested_fix="Upsize regulator current capability or add sequential actuator throttling.",
                    )
                )
            if hw_stall_a > reg_ocp_a * 1.001 and not seq_homing:
                if br_status == Status.PASS:
                    br_status = Status.WARN
                culprits.append(
                    Culprit(
                        entity=f"Unthrottled_Stall_Exceeds_OCP:{name}",
                        message=(
                            f"Branch '{name}' hardware stall sum ({hw_stall_a:.2f} A) exceeds regulator OCP ({reg_ocp_a:.2f} A) "
                            "without `sequential_homing_enforced: true`."
                        ),
                        severity=Status.WARN,
                        suggested_fix="Enforce single-axis sequential homing + current caps in firmware or upsize the regulator.",
                    )
                )

        results.append({
            "name": name,
            "v_nom": v_nom,
            "v_min_req": v_min_req,
            "v_load_peak": round(v_load_peak, 3),
            "v_load_low_soc": round(v_load_low_soc, 3) if v_load_low_soc is not None else None,
            "dv_cruise_v": round(dv_cruise, 3),
            "dv_peak_v": round(dv_peak, 3),
            "dv_peak_pct": round(100.0 * dv_peak / max(v_nom, 1e-6), 2),
            "r_wire_mohm": round(r_wire_total * 1000.0, 2),
            "r_conn_mohm": round(r_conn_mohm, 2),
            "r_branch_mohm": round(r_branch * 1000.0, 2),
            "r_eff_mohm": round(r_eff * 1000.0, 2),
            "length_mm": round(total_len_mm, 1),
            "one_way_mm": round(one_way_len_mm, 1),
            "min_awg": min_awg_used,
            "conductor": min_cond_label,
            "ampacity_cont_a": round(min_awg_ampacity, 2),
            "i_cruise_a": i_cruise,
            "i_peak_a": i_peak,
            "amp_sf": round(amp_sf, 2),
            "p_loss_cruise_w": round(p_loss_cruise, 2),
            "p_loss_peak_w": round(p_loss_peak, 2),
            "connectors": conn_audit,
            "status": br_status.value,
        })

    # Veriment standard 1-chart-per-image plots via `env_core.plot_style`
    artifacts: List[ArtifactRef] = []
    if not _should_skip_plots(design, hcfg):
        plot_theme = str(hcfg.get("plot_theme", "dark"))
        names = [r["name"] for r in results]
        y_pos = np.arange(len(names))
        fig_h = max(4.2, 0.55 * len(names) + 1.8)

        # Chart 1: Peak Voltage Drop (%) (also written to `harness_power_flow.png` for backwards compatibility)
        vdrop_plot = out_dir / "harness_power_flow.png"
        fig1, ax1 = plt.subplots(figsize=(6.8, fig_h), dpi=100)
        pal = apply_veriment_plot_style(
            fig1, ax1, theme=plot_theme,
            title="Harness Peak Voltage Drop (Wire + Connectors + Temp)",
            xlabel="Peak Voltage Drop (%)",
            grid_axis="x", despine_top_right=True,
        )
        dv_pcts = [r["dv_peak_pct"] for r in results]
        bar_colors = [
            "#ef4444" if r["status"] == "FAIL" else ("#f59e0b" if r["status"] == "WARN" else pal["primary"])
            for r in results
        ]
        ax1.barh(y_pos, dv_pcts, color=bar_colors, height=0.52)
        ax1.axvline(5.0, color=pal["limit"], ls="--", lw=1.2, label="5% guideline")
        ax1.set_yticks(y_pos)
        ax1.set_yticklabels(names)
        ax1.invert_yaxis()
        vmax_dv = max(max(dv_pcts, default=5.0), 5.5)
        ax1.set_xlim(0, vmax_dv * 1.32)
        ax1.legend(facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.5, loc="lower right")
        for i, r in enumerate(results):
            ax1.text(
                dv_pcts[i] + vmax_dv * 0.02, i,
                f"{r['dv_peak_v']:.2f}V ({r['v_load_peak']:.2f}V)",
                va="center", ha="left", color=pal["fg"], fontsize=8.5,
            )
        fig1.tight_layout()
        fig1.savefig(vdrop_plot, dpi=100, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
        plt.close(fig1)
        artifacts.append(ArtifactRef("Harness Peak Voltage Drop Chart", str(vdrop_plot), "image"))

        # Chart 2: Conductor Ampacity Safety Factor & Peak I²R Loss
        amp_plot = out_dir / "harness_ampacity_margin.png"
        fig2, ax2 = plt.subplots(figsize=(6.8, fig_h), dpi=100)
        pal2 = apply_veriment_plot_style(
            fig2, ax2, theme=plot_theme,
            title="Conductor Ampacity Safety Factor & Peak I²R Loss",
            xlabel="Ampacity Safety Factor (capped at 6x)",
            grid_axis="x", despine_top_right=True,
        )
        amp_sfs = [min(r["amp_sf"], 6.0) for r in results]
        sf_colors = ["#ef4444" if r["amp_sf"] < 1.25 else pal2["tertiary"] for r in results]
        ax2.barh(y_pos, amp_sfs, color=sf_colors, height=0.52)
        ax2.axvline(1.25, color="#ef4444", ls="--", lw=1.3, label="Min SF 1.25x")
        ax2.set_yticks(y_pos)
        ax2.set_yticklabels([f"{r['name']} ({r.get('conductor') or str(r['min_awg']) + ' AWG'})" for r in results])
        ax2.invert_yaxis()
        ax2.set_xlim(0, 7.6)
        ax2.legend(facecolor=pal2["ax_bg"], edgecolor=pal2["spine"], labelcolor=pal2["fg"], fontsize=8.5, loc="lower right")
        for i, r in enumerate(results):
            ax2.text(
                amp_sfs[i] + 0.12, i,
                f"{r['amp_sf']:.2f}x ({r['p_loss_peak_w']:.1f}W pk)",
                va="center", ha="left", color=pal2["fg"], fontsize=8.5,
            )
        fig2.tight_layout()
        fig2.savefig(amp_plot, dpi=100, facecolor=pal2["fig_bg"], pil_kwargs={"compress_level": 1})
        plt.close(fig2)
        artifacts.append(ArtifactRef("Harness Ampacity Safety Factor Chart", str(amp_plot), "image"))

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    overall = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    return [
        GradeCard(
            check_id="elec.harness_power_flow",
            title="Harness Power Flow, Voltage Drop, Connectors & Fuse Coordination",
            discipline="power",
            tier=Tier.T1_LIVE_GEOM,
            status=overall,
            summary=(
                f"Audited {len(results)} power branch(es) @ {cu_temp_c:.0f}°C Cu: "
                f"min ampacity SF={worst_amp_sf:.2f}x, total harness loss={tot_cruise_loss_w:.1f}W cruise / {tot_peak_loss_w:.1f}W peak, "
                f"{len(culprits)} finding(s)."
            ),
            solver="env.harness_power",
            margin=round(min(worst_amp_sf - 1.25, worst_v_margin), 2),
            confidence_note=(
                f"Uses {cu_temp_c:.0f}°C copper resistivity, catalog-verified 2-pole connector resistance & ratings "
                "(env_core.electronics_lib), and independent ampacity/brownout/fuse checks."
            ),
            metrics=[
                Metric("Branches Audited", len(results)),
                Metric(
                    "Min Ampacity SF", round(worst_amp_sf, 2), "x", ">= 1.25x",
                    round(worst_amp_sf - 1.25, 2), Status.PASS if worst_amp_sf >= 1.25 else Status.FAIL,
                ),
                Metric("Cruise Harness Loss", round(tot_cruise_loss_w, 2), "W"),
                Metric("Peak Burst Harness Loss", round(tot_peak_loss_w, 2), "W"),
            ],
            culprits=culprits,
            artifacts=artifacts,
            raw={"branches": results},
        )
    ]
