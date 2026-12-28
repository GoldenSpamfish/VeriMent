"""Multi-Node Transient Thermal Soak Solver for Sealed Enclosures (Submerged, Shrouded & Bench Air).

Solves a coupled thermal RC network over a configurable mission duration using
`scipy.integrate.solve_ivp` (Radau stiff solver):
  - Dedicated bridged power-electronics nodes (`conduction_bridges`: R_pad + R_bracket +
    R_bolt_contact + R_flange_to_tube -> endcap or hull wall, plus parallel air leakage)
  - Internal sealed air + chassis sled node
  - Cylindrical shell wall with sector-weighted external resistance (`wall_sectors`:
    bare flushed, cooling jacket, stagnant water jacket, foam buoyancy fairing,
    plastic shroud, or trapped-air pocket) + automatic trapped-air sensitivity check
    when top air-bleed vents are absent
  - Bulkhead / endcap node with enclosed-bay convection & water-exchange derating (`endcap_bay`)

100% backwards-compatible with simple bare-tube `thermal:` manifests while catching real
shrouded-hull overheating, stagnant bulkhead bays, trapped air bubbles, and bottlenecked
component-to-hull thermal bridges before hardware spend.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.integrate import solve_ivp

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _compute_sector_u_ext(
    sector: Dict[str, Any],
    *,
    h_ext_base: float,
    is_liquid: bool,
    force_trapped_air: bool = False,
) -> Tuple[float, str]:
    """Compute effective external heat-transfer coefficient U_ext (W/m²·K) for one hull arc sector."""
    kind = str(sector.get("kind", "bare_flushed")).strip().lower()
    if force_trapped_air and kind in {
        "cooling_jacket",
        "flushed_jacket",
        "stagnant_water_jacket",
        "free_flooded_shroud",
        "plastic_shroud",
    }:
        kind = "trapped_air_pocket"

    # Explicit override wins for bare_flushed, clamped to h_ext_base when operating in air!
    if not force_trapped_air and sector.get("h_ext_w_m2k") is not None and kind == "bare_flushed":
        h_val = float(sector["h_ext_w_m2k"])
        if not is_liquid:
            h_val = min(h_val, h_ext_base)
        return max(h_val, 0.2), kind

    # Outer convective film on exterior of shroud/fairing/wall
    h_outer = float(sector.get("h_ext_w_m2k", h_ext_base))
    if not is_liquid:
        h_outer = min(h_outer, h_ext_base)
    h_outer = max(h_outer, 0.5)

    r_series_m2k_w = 0.0

    if kind in {"bare_flushed", "bare", "open"}:
        r_series_m2k_w = 1.0 / h_outer

    elif kind in {"cooling_jacket", "flushed_jacket"}:
        # Passively or actively flushed water channel around enclosure wall
        if is_liquid:
            h_ch = float(sector.get("h_ext_w_m2k", min(h_ext_base, 165.0)))
        else:
            h_ch = min(h_ext_base, float(sector.get("h_air_w_m2k", 4.5)))
        r_series_m2k_w = 1.0 / max(h_ch, 0.5)

    elif kind in {"stagnant_water_jacket", "free_flooded_shroud"}:
        gap_m = float(sector.get("water_gap_mm", sector.get("gap_mm", 4.0))) / 1000.0
        shroud_t_m = float(sector.get("shroud_thickness_mm", sector.get("insulation_mm", 3.0))) / 1000.0
        shroud_k = float(sector.get("shroud_k_w_mk", sector.get("insulation_k_w_mk", 0.18)))
        if is_liquid:
            # Stagnant water annulus (k_water=0.60 W/mK, Nu~1.4 natural convection in thin gap)
            k_gap = float(sector.get("gap_k_eff_w_mk", 0.85))
        else:
            k_gap = 0.026
        r_series_m2k_w = (gap_m / max(k_gap, 1e-4)) + (shroud_t_m / max(shroud_k, 1e-4)) + (1.0 / h_outer)

    elif kind in {"foam_fairing", "buoyancy_foam", "foam_insulated"}:
        ins_m = float(sector.get("insulation_mm", 25.0)) / 1000.0
        ins_k = float(sector.get("insulation_k_w_mk", 0.035))
        shell_m = float(sector.get("shroud_thickness_mm", 2.5)) / 1000.0
        shell_k = float(sector.get("shroud_k_w_mk", 0.18))
        r_series_m2k_w = (ins_m / max(ins_k, 1e-4)) + (shell_m / max(shell_k, 1e-4)) + (1.0 / h_outer)

    elif kind in {"plastic_shroud", "cradle_shroud"}:
        shroud_t_m = float(sector.get("shroud_thickness_mm", sector.get("insulation_mm", 4.0))) / 1000.0
        shroud_k = float(sector.get("shroud_k_w_mk", sector.get("insulation_k_w_mk", 0.18)))
        gap_m = float(sector.get("contact_gap_mm", 0.5)) / 1000.0
        k_gap = 0.60 if is_liquid else 0.026
        r_series_m2k_w = (gap_m / k_gap) + (shroud_t_m / max(shroud_k, 1e-4)) + (1.0 / h_outer)

    elif kind in {"trapped_air_pocket", "air_pocket"}:
        air_gap_m = float(sector.get("air_gap_mm", sector.get("gap_mm", 6.0))) / 1000.0
        shroud_t_m = float(sector.get("shroud_thickness_mm", sector.get("insulation_mm", 3.0))) / 1000.0
        shroud_k = float(sector.get("shroud_k_w_mk", sector.get("insulation_k_w_mk", 0.18)))
        # Still air conductivity ~0.026 W/mK (with minimal ~1.1x micro-convection + radiation -> ~0.030 W/mK)
        k_air_eff = float(sector.get("air_k_eff_w_mk", 0.030))
        r_series_m2k_w = (air_gap_m / max(k_air_eff, 1e-4)) + (shroud_t_m / max(shroud_k, 1e-4)) + (1.0 / h_outer)

    else:
        # Unknown custom sector kind: use insulation_mm/k if given, else h_outer
        ins_m = float(sector.get("insulation_mm", 0.0)) / 1000.0
        ins_k = float(sector.get("insulation_k_w_mk", 0.18))
        r_series_m2k_w = (ins_m / max(ins_k, 1e-4) if ins_m > 0 else 0.0) + (1.0 / h_outer)

    return 1.0 / max(r_series_m2k_w, 1e-5), kind


def _resolve_wall_external_model(
    tcfg: Dict[str, Any],
    *,
    h_ext_wall: float,
    a_wall_out: float,
    r_wall_cond: float,
    is_liquid: bool,
    force_trapped_air: bool = False,
) -> Tuple[float, float, List[Dict[str, Any]]]:
    """Compute effective wall-to-ambient thermal resistance across weighted circumferential sectors.

    Returns:
        (r_wall_to_amb_eff_k_w, h_ext_eff_w_m2k, sector_breakdown)
    """
    sectors_raw = list(tcfg.get("wall_sectors") or [])
    if not sectors_raw:
        return (
            1.0 / max(h_ext_wall * a_wall_out, 1e-9),
            h_ext_wall,
            [{"name": "Bare Wall (360°)", "kind": "bare_flushed", "area_fraction": 1.0, "u_ext_w_m2k": round(h_ext_wall, 1)}],
        )

    parsed: List[Tuple[Dict[str, Any], float]] = []
    for idx, sec in enumerate(sectors_raw):
        if not isinstance(sec, dict):
            continue
        if sec.get("area_fraction") is not None:
            frac = max(0.0, float(sec["area_fraction"]))
        elif sec.get("arc_deg") is not None:
            frac = max(0.0, float(sec["arc_deg"]) / 360.0)
        else:
            frac = 1.0 / max(len(sectors_raw), 1)
        if frac > 0.0:
            parsed.append((sec, frac))

    if not parsed:
        return (
            1.0 / max(h_ext_wall * a_wall_out, 1e-9),
            h_ext_wall,
            [{"name": "Bare Wall (360°)", "kind": "bare_flushed", "area_fraction": 1.0, "u_ext_w_m2k": round(h_ext_wall, 1)}],
        )

    total_frac = sum(f for _, f in parsed)
    if total_frac < 0.999:
        parsed.append(({"name": "Unshrouded Remainder", "kind": "bare_flushed"}, 1.0 - total_frac))
        total_frac = 1.0
    elif total_frac > 1.001:
        parsed = [(s, f / total_frac) for s, f in parsed]

    # Implement physical `top_air_trap_arc_deg`: only the top crown of shrouded sectors can trap air bubbles
    # (never trap air underneath the bottom hull if a sector is explicitly marked non-trapping or split by crown arc)
    _TRAPPABLE_KINDS = {
        "cooling_jacket", "flushed_jacket", "stagnant_water_jacket", "free_flooded_shroud", "plastic_shroud"
    }
    has_shroud_sector = any(str(s.get("kind", "")).lower() in _TRAPPABLE_KINDS for s, _ in parsed)
    top_trap_arc_deg = tcfg.get("top_air_trap_arc_deg")
    max_trap_frac = (
        max(0.0, min(1.0, float(top_trap_arc_deg) / 360.0))
        if top_trap_arc_deg is not None
        else 1.0
    )
    remaining_trap_frac = max_trap_frac

    breakdown: List[Dict[str, Any]] = []
    # Sector-parallel conductance through [wall_cond + external resistance] avoids over-crediting
    # azimuthal heat spreading in insulating walls (acrylic/polymer) while matching exact bare-wall limit!
    r_wall_m2k_w = r_wall_cond * a_wall_out
    g_total_wall_amb = 0.0
    h_ext_weighted = 0.0

    for sec, frac in parsed:
        skind = str(sec.get("kind", "bare_flushed")).strip().lower()
        loc_tag = str(sec.get("location", "")).strip().lower()
        explicit_cant_trap = (sec.get("can_trap_air") is False) or (loc_tag in ("bottom", "keel", "lower_hull"))
        eligible_trap = (
            force_trapped_air
            and is_liquid
            and not explicit_cant_trap
            and (
                skind in _TRAPPABLE_KINDS
                or bool(sec.get("can_trap_air", False))
                or (not has_shroud_sector and skind != "bare_flushed")
            )
        )
        if eligible_trap and remaining_trap_frac > 1e-6:
            trap_frac = min(frac, remaining_trap_frac)
            rem_frac = frac - trap_frac
            remaining_trap_frac -= trap_frac
            sub_parts = [(True, trap_frac)] + ([(False, rem_frac)] if rem_frac > 1e-6 else [])
        else:
            sub_parts = [(False, frac)]

        for do_trap, sub_f in sub_parts:
            u_ext, eff_kind = _compute_sector_u_ext(
                sec, h_ext_base=h_ext_wall, is_liquid=is_liquid, force_trapped_air=do_trap
            )
            h_ext_weighted += sub_f * u_ext
            u_wall_plus_ext = 1.0 / (r_wall_m2k_w + 1.0 / max(u_ext, 1e-5))
            g_total_wall_amb += sub_f * u_wall_plus_ext * a_wall_out
            breakdown.append({
                "name": f"{sec.get('name', eff_kind)}" + (" [trapped air]" if do_trap and len(sub_parts) > 1 else ""),
                "kind": eff_kind,
                "area_fraction": round(sub_f, 3),
                "u_ext_w_m2k": round(u_ext, 2),
            })

    # Convert combined wall-to-ambient conductance back into external series resistance beyond r_wall_cond
    r_total_wall_amb = 1.0 / max(g_total_wall_amb, 1e-9)
    r_wall_to_amb_eff = max(r_total_wall_amb - r_wall_cond, 1.0 / max(h_ext_weighted * a_wall_out, 1e-9))
    return r_wall_to_amb_eff, max(h_ext_weighted, 0.2), breakdown


def _resolve_endcap_bay_model(
    tcfg: Dict[str, Any],
    *,
    h_ext_endcap: float,
    a_endcap: float,
    is_liquid: bool,
) -> Tuple[float, float, Dict[str, Any]]:
    """Compute effective external resistance for an open or enclosed aft/fore bulkhead bay.

    Returns:
        (r_cap_to_amb_k_w, h_eff_w_m2k, bay_info)
    """
    bay = tcfg.get("endcap_bay")
    if not isinstance(bay, dict) or not bay:
        return (
            1.0 / max(h_ext_endcap * a_endcap, 1e-9),
            h_ext_endcap,
            {"exposure": "open_flushed", "h_eff_w_m2k": round(h_ext_endcap, 1), "vent_ratio": 1.0, "warning": None},
        )

    exposure = str(bay.get("exposure", "open_flushed")).strip().lower()
    a_endcap_cm2 = a_endcap * 1e4
    vent_area_cm2 = bay.get("vent_area_cm2")
    vent_ratio = (float(vent_area_cm2) / max(a_endcap_cm2, 1.0)) if vent_area_cm2 is not None else None
    warning: Optional[str] = None

    if bay.get("h_ext_endcap_w_m2k") is not None and is_liquid:
        h_eff = max(float(bay["h_ext_endcap_w_m2k"]), 0.5)
    elif exposure in {"open_flushed", "open", "exposed"}:
        h_eff = h_ext_endcap
    elif exposure in {"vented_bay", "shrouded_vented"}:
        vr = vent_ratio if vent_ratio is not None else 0.18
        if is_liquid:
            # Enclosed bay behind fairing: exchange efficiency scales with vent-area-to-bulkhead ratio
            scale = min(0.85, max(0.14, 0.16 + 0.65 * min(vr / 0.25, 1.0)))
            h_eff = h_ext_endcap * scale
        else:
            h_eff = min(h_ext_endcap, 4.5 + 3.0 * min(vr / 0.25, 1.0))
        min_vr = float(bay.get("min_vent_ratio", 0.12))
        if vr < min_vr:
            warning = (
                f"Enclosed bulkhead bay vent ratio is only {vr:.2f} "
                f"({float(vent_area_cm2 or 0.0):.1f} cm² vs {a_endcap_cm2:.1f} cm² bulkhead; recommend >= {min_vr:.2f}) — stagnant warm water pocket risk."
            )
    elif exposure in {"stagnant_bay", "enclosed_flooded", "stagnant"}:
        h_eff = min(h_ext_endcap, 42.0) if is_liquid else min(h_ext_endcap, 3.5)
        warning = (
            f"Bulkhead endcap sits inside a stagnant enclosed bay (`{exposure}`, h_eff={h_eff:.0f} W/m²·K) "
            f"with minimal water exchange."
        )
    elif exposure in {"insulated_bay", "potted_bay", "dry_bay"}:
        h_eff = min(h_ext_endcap, 12.0) if is_liquid else min(h_ext_endcap, 2.5)
        warning = f"Bulkhead endcap is thermally insulated (`{exposure}`, h_eff={h_eff:.0f} W/m²·K)."
    else:
        h_eff = h_ext_endcap

    r_conv = 1.0 / max(h_eff * a_endcap, 1e-9)

    # Optional bulk water-exchange capacity resistance R_exchange = 1 / (mdot * cp_water)
    r_exchange = 0.0
    if is_liquid and bay.get("bay_water_exchange_lpm") is not None:
        flow_lpm = max(float(bay["bay_water_exchange_lpm"]), 1e-4)
        mdot_kg_s = (flow_lpm / 60.0) * 1.025  # seawater ~1.025 kg/L
        cp_sw = 3993.0
        r_exchange = 1.0 / (mdot_kg_s * cp_sw)
        if flow_lpm < 0.25 and not warning:
            warning = f"Bulkhead bay water exchange is very low ({flow_lpm:.2f} L/min -> +{r_exchange:.2f} K/W bulk pocket rise)."
    elif is_liquid and exposure in {"stagnant_bay", "enclosed_flooded", "stagnant"}:
        # Stagnant cavity heat-trapping penalty unless explicitly overridden
        r_exchange = float(bay.get("r_bay_exchange_k_w", 0.35))

    r_total = r_conv + r_exchange
    h_overall = 1.0 / max(r_total * a_endcap, 1e-9)
    return (
        r_total,
        h_overall,
        {
            "exposure": exposure,
            "h_eff_w_m2k": round(h_overall, 2),
            "r_conv_k_w": round(r_conv, 3),
            "r_exchange_k_w": round(r_exchange, 3),
            "vent_ratio": round(vent_ratio, 3) if vent_ratio is not None else None,
            "warning": warning,
        },
    )


def _compute_conduction_bridge(br: Dict[str, Any], default_max_c: float, h_int: float) -> Dict[str, Any]:
    """Resolve 4-stage series conduction resistance `R_pad + R_bracket + R_bolt_contact + R_flange_to_tube`."""
    name = str(br.get("name", "Bridged_Component")).strip()
    sink = str(br.get("sink", "endcap")).strip().lower()
    if sink not in {"endcap", "wall"}:
        sink = "endcap"
    power_w = max(0.0, float(br.get("power_w", 0.0)))
    max_temp_c = float(br.get("max_temp_c", default_max_c))
    c_j_k = max(5.0, float(br.get("thermal_mass_j_k", 45.0)))

    # Stage 1: Thermal gap pad (TIM)
    if br.get("r_pad_k_w") is not None:
        r_pad = max(0.0, float(br["r_pad_k_w"]))
    elif br.get("pad_thickness_mm") is not None or br.get("pad_area_cm2") is not None:
        t_pad_m = float(br.get("pad_thickness_mm", 1.5)) / 1000.0
        k_pad = max(float(br.get("pad_k_w_mk", 3.0)), 0.05)
        a_pad_m2 = max(float(br.get("pad_area_cm2", 6.0)), 0.1) * 1e-4
        r_pad = t_pad_m / (k_pad * a_pad_m2)
    else:
        r_pad = 0.0

    # Stage 2: Conduction bracket / busbar / cold-plate strap
    if br.get("r_bracket_k_w") is not None:
        r_bracket = max(0.0, float(br["r_bracket_k_w"]))
    elif br.get("bracket_length_mm") is not None:
        l_br_m = float(br["bracket_length_mm"]) / 1000.0
        k_br = max(float(br.get("bracket_k_w_mk", 167.0)), 0.1)  # 6061-T6 Al default
        if br.get("bracket_area_mm2") is not None:
            a_br_m2 = max(float(br["bracket_area_mm2"]), 1.0) * 1e-6
        else:
            w_mm = float(br.get("bracket_width_mm", 25.0))
            t_mm = float(br.get("bracket_thickness_mm", 3.0))
            a_br_m2 = max(w_mm * t_mm, 1.0) * 1e-6
        r_bracket = l_br_m / (k_br * a_br_m2)
    else:
        r_bracket = 0.0

    # Stage 3: Bolted mechanical joint contact resistance
    if br.get("r_bolt_contact_k_w") is not None:
        r_bolt = max(0.0, float(br["r_bolt_contact_k_w"]))
    elif br.get("bolt_contact_area_cm2") is not None or br.get("n_bolts") is not None:
        n_bolts = max(1, int(br.get("n_bolts", 2)))
        a_bolt_m2 = max(float(br.get("bolt_contact_area_cm2", n_bolts * 1.2)), 0.1) * 1e-4
        greased = bool(br.get("greased", False))
        h_contact = float(br.get("interface_conductance_w_m2k", 8000.0 if greased else 2500.0))
        r_bolt = 1.0 / (max(h_contact, 100.0) * a_bolt_m2)
    else:
        r_bolt = 0.0

    # Stage 4: Flange / saddle-to-tube (or bulkhead) spreading resistance
    if br.get("r_flange_to_tube_k_w") is not None:
        r_flange = max(0.0, float(br["r_flange_to_tube_k_w"]))
    elif br.get("flange_thickness_mm") is not None or br.get("flange_area_cm2") is not None:
        t_fl_m = float(br.get("flange_thickness_mm", 4.0)) / 1000.0
        k_fl = max(float(br.get("flange_k_w_mk", 167.0)), 0.1)
        a_fl_m2 = max(float(br.get("flange_area_cm2", 8.0)), 0.2) * 1e-4
        r_flange = t_fl_m / (k_fl * a_fl_m2)
    else:
        r_flange = 0.0

    r_total = r_pad + r_bracket + r_bolt + r_flange
    if r_total <= 1e-6:
        # Fallback if a user passed only `r_bridge_k_w`
        r_total = max(float(br.get("r_bridge_k_w", 2.0)), 0.05)

    # Parallel convective leakage to internal air
    if br.get("r_to_air_k_w") is not None:
        r_to_air = max(float(br["r_to_air_k_w"]), 0.5)
    elif br.get("air_surface_cm2") is not None:
        a_air_m2 = max(float(br["air_surface_cm2"]), 1.0) * 1e-4
        r_to_air = 1.0 / max(h_int * a_air_m2, 1e-4)
    else:
        r_to_air = 18.0

    r_jc = max(0.0, float(br.get("r_jc_k_w", 0.0)))

    stages = {
        "R_pad": r_pad,
        "R_bracket": r_bracket,
        "R_bolt_contact": r_bolt,
        "R_flange_to_tube": r_flange,
    }
    bottleneck_stage = max(stages.items(), key=lambda kv: kv[1])[0]
    bottleneck_pct = (100.0 * stages[bottleneck_stage] / r_total) if r_total > 1e-9 else 0.0

    return {
        "name": name,
        "sink": sink,
        "power_w": power_w,
        "max_temp_c": max_temp_c,
        "thermal_mass_j_k": c_j_k,
        "r_pad_k_w": round(r_pad, 4),
        "r_bracket_k_w": round(r_bracket, 4),
        "r_bolt_contact_k_w": round(r_bolt, 4),
        "r_flange_to_tube_k_w": round(r_flange, 4),
        "r_bridge_k_w": round(r_total, 4),
        "r_to_air_k_w": round(r_to_air, 3),
        "r_jc_k_w": round(r_jc, 4),
        "bottleneck_stage": bottleneck_stage,
        "bottleneck_pct": round(bottleneck_pct, 1),
    }


def _simulate_thermal_case(
    tcfg: Dict[str, Any],
    *,
    ambient_c: float,
    h_ext_wall: float,
    h_ext_endcap: float,
    duration_s: float = 3600.0,
    is_liquid: Optional[bool] = None,
    force_trapped_air: bool = False,
) -> Dict[str, Any]:
    # Infer medium automatically when callers only pass h_ext_wall (backwards-compatible with stress_holdout.py)
    if is_liquid is None:
        is_liquid = h_ext_wall >= 50.0

    duration_s = max(float(duration_s), 1.0)
    k_wall = max(float(tcfg.get("wall_k_w_mk", 0.19)), 1e-4)
    k_endcap = max(float(tcfg.get("endcap_k_w_mk", 167.0)), 1e-4)
    t_endcap = max(float(tcfg.get("endcap_thickness_mm", 14.0)) / 1000.0, 1e-4)
    n_endcaps = max(1, int(tcfg.get("n_conductive_endcaps", 1)))
    h_int = max(float(tcfg.get("h_internal_w_m2k", 7.5)), 0.1)

    # Geometry: honor generic `enclosure_outer_area_m2` + `wall_thickness_m` when provided without explicit cylinder dims
    has_cyl_dims = any(k in tcfg for k in ("inner_radius_mm", "outer_radius_mm", "length_mm"))
    if ("enclosure_outer_area_m2" in tcfg) and not has_cyl_dims:
        a_wall_out = max(float(tcfg["enclosure_outer_area_m2"]), 1e-4)
        wall_t_m = max(float(tcfg.get("wall_thickness_m", 0.004)), 1e-4)
        a_wall_in = max(float(tcfg.get("enclosure_inner_area_m2", a_wall_out * 0.92)), 1e-4)
        a_endcap = max(float(tcfg.get("endcap_area_m2", 0.15 * a_wall_out)), 1e-5)
        r_wall_cond = wall_t_m / max(k_wall * a_wall_out, 1e-9)
    else:
        r_in = max(float(tcfg.get("inner_radius_mm", 50.8)) / 1000.0, 1e-4)
        r_out = max(float(tcfg.get("outer_radius_mm", 57.15)) / 1000.0, r_in + 1e-4)
        if "wall_thickness_m" in tcfg and "outer_radius_mm" not in tcfg:
            r_out = r_in + max(float(tcfg["wall_thickness_m"]), 1e-4)
        length = max(float(tcfg.get("length_mm", 400.0)) / 1000.0, 1e-4)
        a_wall_in = 2.0 * math.pi * r_in * length
        a_wall_out = 2.0 * math.pi * r_out * length
        a_endcap = n_endcaps * math.pi * (r_in ** 2)
        r_wall_cond = math.log(max(r_out / r_in, 1.0001)) / max(2.0 * math.pi * k_wall * length, 1e-9)

    # Thermal resistances (K/W)
    r_air_to_wall = 1.0 / max(h_int * a_wall_in, 1e-9)
    r_wall_to_amb, h_ext_wall_eff, wall_sectors_info = _resolve_wall_external_model(
        tcfg,
        h_ext_wall=h_ext_wall,
        a_wall_out=a_wall_out,
        r_wall_cond=r_wall_cond,
        is_liquid=is_liquid,
        force_trapped_air=force_trapped_air,
    )

    r_air_to_cap = 1.0 / max(h_int * a_endcap, 1e-9)
    r_cap_cond = t_endcap / max(k_endcap * a_endcap, 1e-9)
    r_cap_to_amb, h_ext_cap_eff, endcap_bay_info = _resolve_endcap_bay_model(
        tcfg,
        h_ext_endcap=h_ext_endcap,
        a_endcap=a_endcap,
        is_liquid=is_liquid,
    )

    # Explicit component-to-hull conduction bridges
    max_ic_default = float(tcfg.get("max_hotspot_ic_c", 80.0))
    bridges_raw = list(tcfg.get("conduction_bridges") or [])
    bridges = [
        _compute_conduction_bridge(b, max_ic_default, h_int)
        for b in bridges_raw
        if isinstance(b, dict)
    ]
    bridged_names_lower = {b["name"].lower() for b in bridges}

    # Unbridged heat loads (avoid double-counting any load that matches a conduction_bridge by name)
    loads = tcfg.get("heat_loads", [])
    q_unbridged_w = 0.0
    for item in loads:
        nm = str(item.get("name", "")).strip().lower()
        pw = float(item.get("power_w", 0.0))
        if nm and nm in bridged_names_lower:
            for b in bridges:
                if b["name"].lower() == nm and b["power_w"] <= 0.0:
                    b["power_w"] = pw
            continue
        q_unbridged_w += pw

    q_bridged_w = sum(b["power_w"] for b in bridges)
    q_total_w = q_unbridged_w + q_bridged_w

    # Direct thermal coupling fraction only applies to unbridged lumped loads (preserves exact legacy behavior!)
    endcap_conduction_frac = float(tcfg.get("direct_endcap_coupling_frac", 0.12))
    q_to_air = q_unbridged_w * (1.0 - endcap_conduction_frac)
    q_to_cap = q_unbridged_w * endcap_conduction_frac

    # Guard positive thermal capacitances (J/K): [T_air+sled, T_wall, T_endcap, T_bridge_0, ...]
    c_air_sled = max(float(tcfg.get("internal_thermal_mass_j_k", 1150.0)), 1.0)
    c_wall = max(float(tcfg.get("wall_thermal_mass_j_k", 1500.0)), 1.0)
    c_cap = max(float(tcfg.get("endcap_thermal_mass_j_k", 300.0)), 1.0)

    n_br = len(bridges)
    # Include inner half-wall / half-endcap conduction resistance in bridge sink path (SOL-26)
    bridge_sink_r = [
        b["r_bridge_k_w"] + (0.5 * r_wall_cond if b["sink"] == "wall" else 0.5 * r_cap_cond)
        for b in bridges
    ]

    def rhs(_t: float, y: np.ndarray) -> np.ndarray:
        t_air, t_wall, t_cap = y[0], y[1], y[2]
        q_aw = (t_air - t_wall) / (r_air_to_wall + 0.5 * r_wall_cond)
        q_wa = (t_wall - ambient_c) / (0.5 * r_wall_cond + r_wall_to_amb)
        q_ac = (t_air - t_cap) / (r_air_to_cap + 0.5 * r_cap_cond)
        q_ca = (t_cap - ambient_c) / (0.5 * r_cap_cond + r_cap_to_amb)

        q_br_to_air = 0.0
        q_br_to_wall = 0.0
        q_br_to_cap = 0.0
        dt_bridges = np.zeros(n_br, dtype=np.float64)

        for idx, b in enumerate(bridges):
            t_comp = y[3 + idx]
            t_sink = t_wall if b["sink"] == "wall" else t_cap
            q_cond = (t_comp - t_sink) / max(bridge_sink_r[idx], 1e-5)
            q_leak = (t_comp - t_air) / b["r_to_air_k_w"]
            dt_bridges[idx] = (b["power_w"] - q_cond - q_leak) / max(b["thermal_mass_j_k"], 1.0)
            q_br_to_air += q_leak
            if b["sink"] == "wall":
                q_br_to_wall += q_cond
            else:
                q_br_to_cap += q_cond

        dt_air = (q_to_air + q_br_to_air - q_aw - q_ac) / c_air_sled
        dt_wall = (q_aw + q_br_to_wall - q_wa) / c_wall
        dt_cap = (q_to_cap + q_ac + q_br_to_cap - q_ca) / c_cap

        if n_br == 0:
            return np.array([dt_air, dt_wall, dt_cap], dtype=np.float64)
        return np.concatenate(([dt_air, dt_wall, dt_cap], dt_bridges))

    y0 = np.full(3 + n_br, ambient_c, dtype=np.float64)
    t_eval = np.linspace(0.0, duration_s, 181)
    sol = solve_ivp(rhs, (0.0, duration_s), y0, t_eval=t_eval, method="Radau")
    if not sol.success or sol.y.shape[1] == 0:
        raise RuntimeError(f"Thermal transient ODE solver failed: {sol.message}")

    t_air_end = float(sol.y[0, -1])
    t_wall_end = float(sol.y[1, -1])
    t_cap_end = float(sol.y[2, -1])

    # Lumped unbridged IC hotspot scales to 0°C when unbridged power is 0 W (no phantom +22°C on unpowered enclosure!)
    raw_hotspot_delta = float(tcfg.get("hottest_ic_delta_above_air_c", 22.0))
    if q_unbridged_w <= 1e-6:
        hotspot_delta_c = 0.0
    else:
        hotspot_delta_c = raw_hotspot_delta * min(1.0, q_unbridged_w / 10.0)
    t_lumped_hotspot_curve = sol.y[0] + hotspot_delta_c
    t_lumped_hotspot_end = t_air_end + hotspot_delta_c

    # Per-bridge transient results
    bridge_results: List[Dict[str, Any]] = []
    worst_bridge_c = -1e9
    worst_bridge_name = ""
    for idx, b in enumerate(bridges):
        t_node_curve = sol.y[3 + idx]
        t_junc_curve = t_node_curve + b["power_w"] * b["r_jc_k_w"]
        t_end_case = float(t_node_curve[-1])
        t_end_junc = float(t_junc_curve[-1])
        t_sink_end = t_wall_end if b["sink"] == "wall" else t_cap_end
        q_via_bridge = (t_end_case - t_sink_end) / max(bridge_sink_r[idx], 1e-5)
        q_via_air = (t_end_case - t_air_end) / b["r_to_air_k_w"]
        bridge_pct = 100.0 * q_via_bridge / max(b["power_w"], 1e-6) if b["power_w"] > 0 else 0.0
        over_limit = t_end_junc > b["max_temp_c"]
        if t_end_junc > worst_bridge_c:
            worst_bridge_c = t_end_junc
            worst_bridge_name = b["name"]
        bridge_results.append({
            **b,
            "final_case_c": round(t_end_case, 1),
            "final_temp_c": round(t_end_junc, 1),
            "sink_temp_c": round(t_sink_end, 1),
            "bridge_heat_w": round(q_via_bridge, 2),
            "air_leak_heat_w": round(q_via_air, 2),
            "bridge_share_pct": round(bridge_pct, 1),
            "margin_c": round(b["max_temp_c"] - t_end_junc, 1),
            "passed": not over_limit,
            "t_curve_c": t_junc_curve.tolist(),
        })

    # Overall hotspot tracks max(lumped IC hotspot, worst bridged component)
    if bridge_results and q_unbridged_w <= 1e-6:
        # All heat loads are explicitly modeled via bridges
        t_hotspot_end = worst_bridge_c
        t_hotspot_curve = max(bridge_results, key=lambda r: r["final_temp_c"])["t_curve_c"]
    elif bridge_results:
        t_hotspot_end = max(t_lumped_hotspot_end, worst_bridge_c)
        t_hotspot_curve = np.maximum(
            t_lumped_hotspot_curve,
            np.asarray(max(bridge_results, key=lambda r: r["final_temp_c"])["t_curve_c"]),
        ).tolist()
    else:
        t_hotspot_end = t_lumped_hotspot_end
        t_hotspot_curve = t_lumped_hotspot_curve.tolist()

    return {
        "t_min": (sol.t / 60.0).tolist(),
        "t_air_c": sol.y[0].tolist(),
        "t_wall_c": sol.y[1].tolist(),
        "t_cap_c": sol.y[2].tolist(),
        "t_hotspot_c": t_hotspot_curve,
        "q_total_w": round(q_total_w, 2),
        "q_unbridged_w": round(q_unbridged_w, 2),
        "q_bridged_w": round(q_bridged_w, 2),
        "final_air_c": round(t_air_end, 1),
        "final_wall_c": round(t_wall_end, 1),
        "final_cap_c": round(t_cap_end, 1),
        "final_lumped_ic_c": round(t_lumped_hotspot_end, 1),
        "final_hotspot_c": round(t_hotspot_end, 1),
        "h_ext_wall_eff_w_m2k": round(h_ext_wall_eff, 2),
        "h_ext_endcap_eff_w_m2k": round(h_ext_cap_eff, 2),
        "wall_sectors": wall_sectors_info,
        "endcap_bay": endcap_bay_info,
        "bridges": bridge_results,
        "worst_bridge_name": worst_bridge_name,
        "worst_bridge_c": round(worst_bridge_c, 1) if bridge_results else None,
    }


def _infer_thermal_medium(tcfg: Dict[str, Any], domain: str = "") -> Tuple[bool, str, float, float]:
    """Infer `(is_liquid, medium_label, h_ext_wall, h_ext_endcap)` without forcing seawater onto air enclosures."""
    med_str = str(tcfg.get("medium") or "").strip().lower()
    if "is_liquid" in tcfg and tcfg["is_liquid"] is not None:
        is_liq = bool(tcfg["is_liquid"])
    elif med_str in ("air", "gas", "ambient_air", "dry_air", "forced_air", "natural_air"):
        is_liq = False
    elif med_str in ("water", "seawater", "freshwater", "liquid", "coolant", "submerged"):
        is_liq = True
    elif tcfg.get("h_ext_wall_w_m2k") is not None:
        is_liq = float(tcfg["h_ext_wall_w_m2k"]) >= 50.0
    elif domain.strip().lower() in ("rov", "subsea", "marine", "auv", "usv") or ("water_ambient_c" in tcfg and "ambient_c" not in tcfg and "enclosure_outer_area_m2" not in tcfg):
        is_liq = True
    elif "water_ambient_c" in tcfg and not tcfg.get("air_cooled", False):
        # Respect legacy water_ambient_c-configured manifests unless air HTCs or air_cooled are set
        is_liq = True
    else:
        is_liq = False

    if is_liq:
        h_wall = float(tcfg.get("h_ext_wall_w_m2k", 350.0))
        h_cap = float(tcfg.get("h_ext_endcap_w_m2k", 450.0))
        lbl = med_str.title() if med_str else "Submerged"
    else:
        h_wall = float(tcfg.get("h_ext_wall_w_m2k", tcfg.get("h_ext_wall_air_w_m2k", 8.5)))
        h_cap = float(tcfg.get("h_ext_endcap_w_m2k", tcfg.get("h_ext_endcap_air_w_m2k", 10.0)))
        lbl = med_str.replace("_", " ").title() if med_str else "Air-Cooled"
    return is_liq, lbl, h_wall, h_cap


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


def _plot_soak_curve(
    out_png: Path,
    res: Dict[str, Any],
    *,
    title: str,
    max_ic_c: float,
    max_air_c: float,
    trapped_air_case: Optional[Dict[str, Any]] = None,
    theme: str = "dark",
) -> None:
    pal = get_palette(theme)
    fig, ax = plt.subplots(figsize=(6.8, 4.8), dpi=100)
    apply_veriment_plot_style(
        fig,
        ax,
        theme=theme,
        title=title,
        xlabel="Time (min)",
        ylabel="Temperature (°C)",
        grid_axis="both",
        despine_top_right=True,
    )
    ax.plot(res["t_min"], res["t_hotspot_c"], color="#f26c1d", lw=2.2, label=f"Peak Hotspot ({res['final_hotspot_c']:.1f}°C)")
    ax.plot(res["t_min"], res["t_air_c"], color=pal["primary"], lw=1.9, label=f"Internal Air ({res['final_air_c']:.1f}°C)")
    ax.plot(res["t_min"], res["t_wall_c"], color=pal["muted"], lw=1.4, ls="--", label=f"Shell Wall ({res['final_wall_c']:.1f}°C)")
    ax.plot(res["t_min"], res["t_cap_c"], color=pal["tertiary"], lw=1.4, ls=":", label=f"Endcap ({res['final_cap_c']:.1f}°C)")
    if trapped_air_case is not None:
        ax.plot(
            trapped_air_case["t_min"],
            trapped_air_case["t_hotspot_c"],
            color="#ef4444",
            lw=1.4,
            ls="-.",
            label=f"Trapped-Air Hotspot ({trapped_air_case['final_hotspot_c']:.1f}°C)",
        )
    ax.axhline(max_ic_c, color="#ef4444", ls="--", lw=1.2, alpha=0.88, label=f"IC Limit ({max_ic_c:.0f}°C)")
    ax.axhline(max_air_c, color="#f2a93b", ls=":", lw=1.2, alpha=0.88, label=f"Air Limit ({max_air_c:.0f}°C)")
    ax.legend(facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.0, loc="lower right")
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=100, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
    plt.close(fig)


@REGISTRY.register(
    solver_id="thermal_enclosure",
    check_ids=["elec.thermal_enclosure"],
    tier=Tier.T0_ANALYTICAL,
    description="Solves transient multi-node thermal soak for sealed/shrouded enclosures, bulkhead bays, trapped-air sensitivity, and component conduction bridges.",
)
def run_thermal_enclosure(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    tcfg = design.thermal or {}
    if not tcfg:
        return []

    max_air_c = float(tcfg.get("max_internal_air_c", 60.0))
    max_ic_c = float(tcfg.get("max_hotspot_ic_c", 80.0))
    sled_hdt_c = float(tcfg.get("sled_hdt_c", 95.0))
    air_amb_c = float(tcfg.get("bench_air_ambient_c", tcfg.get("ambient_c", 25.0)))
    duration_s = max(float(tcfg.get("soak_duration_s", 3600.0)), 1.0)

    op_is_liquid, med_label, h_wall_nom, h_cap_nom = _infer_thermal_medium(tcfg, domain=design.domain)
    op_amb_c = float(tcfg.get("water_ambient_c", 22.0)) if op_is_liquid else float(tcfg.get("ambient_c", air_amb_c))

    submerged = _simulate_thermal_case(
        tcfg,
        ambient_c=op_amb_c,
        h_ext_wall=h_wall_nom,
        h_ext_endcap=h_cap_nom,
        duration_s=duration_s,
        is_liquid=op_is_liquid,
        force_trapped_air=False,
    )

    # Bench-air secondary check only needed for liquid-cooled enclosures (skip duplicate for dry-air projects!)
    bench_air: Optional[Dict[str, Any]] = None
    if op_is_liquid:
        bench_air = _simulate_thermal_case(
            tcfg,
            ambient_c=air_amb_c,
            h_ext_wall=float(tcfg.get("h_ext_wall_air_w_m2k", 8.5)),
            h_ext_endcap=float(tcfg.get("h_ext_endcap_air_w_m2k", 10.0)),
            duration_s=duration_s,
            is_liquid=False,
            force_trapped_air=False,
        )

    # Automatic trapped-air sensitivity check applies ONLY to liquid-submerged shrouded/faired hulls
    has_wall_sectors = bool(tcfg.get("wall_sectors"))
    bleed_vents_val = tcfg.get("air_bleed_vents_present")
    run_trap_check = op_is_liquid and (bool(tcfg.get("trapped_air_check", False)) or (has_wall_sectors and bleed_vents_val is not True))
    trapped_air_case: Optional[Dict[str, Any]] = None
    if run_trap_check and has_wall_sectors:
        trapped_air_case = _simulate_thermal_case(
            tcfg,
            ambient_c=op_amb_c,
            h_ext_wall=h_wall_nom,
            h_ext_endcap=h_cap_nom,
            duration_s=duration_s,
            is_liquid=True,
            force_trapped_air=True,
        )

    culprits: List[Culprit] = []
    fail_triggered = False
    marginal_triggered = False

    # 1. Check nominal operating medium lumped air & hotspot limits
    if submerged["final_hotspot_c"] > max_ic_c or submerged["final_air_c"] > max_air_c:
        fail_triggered = True
        culprits.append(
            Culprit(
                entity="Sealed_Enclosure_Submerged" if op_is_liquid else "Sealed_Enclosure_AirCooled",
                message=(
                    f"In {op_amb_c:.0f}°C {med_label} medium (h_wall_eff={submerged['h_ext_wall_eff_w_m2k']:.1f}, "
                    f"h_cap_eff={submerged['h_ext_endcap_eff_w_m2k']:.1f} W/m²·K), internal air reaches "
                    f"{submerged['final_air_c']:.1f}°C (lim {max_air_c:.0f}°C) and hotspot reaches "
                    f"{submerged['final_hotspot_c']:.1f}°C (lim {max_ic_c:.0f}°C) at {submerged['q_total_w']:.1f} W!"
                ),
                severity=Status.FAIL,
                suggested_fix=(
                    "Expose more bare/flushed enclosure area, increase external heat-sink/airflow, "
                    "or add a low-resistance aluminum conduction bridge from high-heat power electronics to the metallic housing."
                ),
            )
        )

    # 2. Check every explicit component conduction bridge
    for br in submerged["bridges"]:
        if not br["passed"]:
            fail_triggered = True
            culprits.append(
                Culprit(
                    entity=f"ThermalBridge:{br['name']}",
                    message=(
                        f"Bridged component `{br['name']}` ({br['power_w']:.1f} W -> {br['sink']}) reaches "
                        f"{br['final_temp_c']:.1f}°C > {br['max_temp_c']:.0f}°C limit "
                        f"(R_bridge={br['r_bridge_k_w']:.2f} K/W; bottleneck: {br['bottleneck_stage']} = {br['bottleneck_pct']:.0f}% of chain)!"
                    ),
                    severity=Status.FAIL,
                    suggested_fix=(
                        f"Reduce `{br['bottleneck_stage']}` on `{br['name']}` "
                        f"(thinner/higher-k gap pad, thicker aluminum strap, thermal grease at bolted joint, or larger contact area)."
                    ),
                )
            )

    # 3. Sled HDT margin enforcement (SOL-26: wire into status & culprits instead of toothless metric!)
    hdt_margin_c = sled_hdt_c - submerged["final_air_c"]
    if hdt_margin_c < 5.0:
        fail_triggered = True
        culprits.append(
            Culprit(
                entity="Sled_HDT_Margin",
                message=f"Internal air ({submerged['final_air_c']:.1f}°C) is within {hdt_margin_c:.1f}°C of polymer sled HDT ({sled_hdt_c:.0f}°C) — creep/softening risk!",
                severity=Status.FAIL,
                suggested_fix="Switch internal chassis/sled to higher-HDT material (e.g., ASA/PA-CF/aluminum) or reduce enclosure air temperature.",
            )
        )
    elif hdt_margin_c < 20.0:
        marginal_triggered = True
        culprits.append(
            Culprit(
                entity="Sled_HDT_Margin",
                message=f"Polymer sled HDT margin is only {hdt_margin_c:.1f}°C (< 20°C recommended; air={submerged['final_air_c']:.1f}°C vs HDT={sled_hdt_c:.0f}°C).",
                severity=Status.WARN,
                suggested_fix="Improve enclosure cooling or use a higher-HDT chassis polymer/metal.",
            )
        )

    # 4. Trapped-air sensitivity audit on submerged shrouded/faired hulls without top air-bleed vents
    if trapped_air_case is not None:
        trap_bridge_fail = any(not b["passed"] for b in trapped_air_case["bridges"])
        trap_over = (
            trapped_air_case["final_hotspot_c"] > max_ic_c
            or trapped_air_case["final_air_c"] > max_air_c
            or trap_bridge_fail
        )
        if trap_over:
            sev = Status.FAIL if bleed_vents_val is False else Status.MARGINAL
            if sev == Status.FAIL:
                fail_triggered = True
            else:
                marginal_triggered = True
            culprits.append(
                Culprit(
                    entity="Shroud_Trapped_Air_Pocket",
                    message=(
                        f"Trapped-air sensitivity check: without top air-bleed vents (`air_bleed_vents_present={bleed_vents_val}`), "
                        f"air trapped under the shroud drops h_wall_eff from {submerged['h_ext_wall_eff_w_m2k']:.1f} to "
                        f"{trapped_air_case['h_ext_wall_eff_w_m2k']:.1f} W/m²·K, pushing air to "
                        f"{trapped_air_case['final_air_c']:.1f}°C and hotspot to {trapped_air_case['final_hotspot_c']:.1f}°C!"
                    ),
                    severity=sev,
                    suggested_fix="Add >= 6 mm top-crown air-bleed vent holes at the highest point of the shroud/fairing and set `air_bleed_vents_present: true` once verified in CAD.",
                )
            )

    # 5. Enclosed bulkhead bay exchange warning
    bay_warn = submerged["endcap_bay"].get("warning")
    if bay_warn:
        marginal_triggered = True
        culprits.append(
            Culprit(
                entity="Bulkhead_Endcap_Bay",
                message=bay_warn,
                severity=Status.WARN,
                suggested_fix="Enlarge inlet/exhaust vent openings around the bulkhead bay to >= 15–25% of bulkhead area for passive flushing.",
            )
        )

    # 6. Bench-air soak warning (for liquid-cooled enclosures only)
    if bench_air is not None:
        bench_over = (
            bench_air["final_hotspot_c"] > max_ic_c
            or bench_air["final_air_c"] > max_air_c
            or any(not b["passed"] for b in bench_air["bridges"])
        )
        if bench_over:
            if bool(tcfg.get("bench_air_required", False)):
                fail_triggered = True
                b_sev = Status.FAIL
            else:
                marginal_triggered = True
                b_sev = Status.MARGINAL
            culprits.append(
                Culprit(
                    entity="Sealed_Enclosure_BenchAir",
                    message=(
                        f"Submerged operation status: air={submerged['final_air_c']:.1f}°C / hotspot={submerged['final_hotspot_c']:.1f}°C, "
                        f"but sealed BENCH AIR soak reaches air={bench_air['final_air_c']:.1f}°C / hotspot={bench_air['final_hotspot_c']:.1f}°C within {duration_s/60.0:.0f} min!"
                    ),
                    severity=b_sev,
                    suggested_fix="Limit full-power sealed bench tests in still air to <15 min (or open enclosure / run external fan); strengthen thermal bridge to metallic endcap.",
                )
            )

    if fail_triggered:
        status = Status.FAIL
    elif marginal_triggered:
        status = Status.MARGINAL
    else:
        status = Status.PASS

    # Render standalone Veriment `plot_style` charts (strictly 1 chart per PNG!)
    artifacts: List[ArtifactRef] = []
    if not _should_skip_plots(design, tcfg):
        out_dir.mkdir(parents=True, exist_ok=True)
        theme = str(tcfg.get("plot_theme", "dark"))
        pal = get_palette(theme)

        plot_path = out_dir / "thermal_enclosure_soak.png"
        _plot_soak_curve(
            plot_path,
            submerged,
            title=f"{med_label} Thermal Soak ({op_amb_c:.0f}°C, {submerged['q_total_w']:.1f} W)",
            max_ic_c=max_ic_c,
            max_air_c=max_air_c,
            trapped_air_case=trapped_air_case,
            theme=theme,
        )
        artifacts.append(ArtifactRef(f"{med_label} Transient Thermal Soak", str(plot_path), "image"))

        if bench_air is not None:
            bench_png = out_dir / "thermal_enclosure_bench_air.png"
            _plot_soak_curve(
                bench_png,
                bench_air,
                title=f"Sealed Bench-Air Soak ({air_amb_c:.0f}°C Air, {bench_air['q_total_w']:.1f} W)",
                max_ic_c=max_ic_c,
                max_air_c=max_air_c,
                theme=theme,
            )
            artifacts.append(ArtifactRef("Bench-Air Thermal Soak", str(bench_png), "image"))

        if submerged["bridges"]:
            br_png = out_dir / "thermal_enclosure_bridges.png"
            brs = submerged["bridges"]
            y_pos = np.arange(len(brs))
            names = [b["name"][:22] for b in brs]
            temps = [b["final_temp_c"] for b in brs]
            lims = [b["max_temp_c"] for b in brs]
            bar_cols = [pal["primary"] if b["passed"] else "#ef4444" for b in brs]
            fig_b, ax_b = plt.subplots(figsize=(6.8, max(3.6, 0.55 * len(brs) + 1.6)), dpi=100)
            apply_veriment_plot_style(
                fig_b,
                ax_b,
                theme=theme,
                title="Conduction Bridges (4-Stage Chain)",
                xlabel="Final Junction/Case Temp (°C) | Red tick = Limit",
                grid_axis="x",
                despine_top_right=True,
            )
            ax_b.barh(y_pos, temps, color=bar_cols, height=0.55, edgecolor="none")
            xmax_b = max(max(temps + lims) * 1.48, 100.0)
            pad_b = xmax_b * 0.02
            for idx, (t_v, lim_v, b) in enumerate(zip(temps, lims, brs)):
                ax_b.plot([lim_v, lim_v], [idx - 0.35, idx + 0.35], color="#ef4444", lw=2.0)
                ax_b.text(t_v + pad_b, idx, f"{t_v:.1f}°C ({b['r_bridge_k_w']:.2f} K/W)", va="center", ha="left", color=pal["fg"], fontsize=8.2)
            ax_b.set_yticks(y_pos)
            ax_b.set_yticklabels(names, color=pal["fg"], fontsize=8.8)
            ax_b.invert_yaxis()
            ax_b.set_xlim(0.0, xmax_b)
            fig_b.tight_layout()
            fig_b.savefig(br_png, dpi=100, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
            plt.close(fig_b)
            artifacts.append(ArtifactRef("Conduction Bridge Temperatures", str(br_png), "image"))

    margin_sub = (max_ic_c - submerged["final_hotspot_c"]) / max(max_ic_c - op_amb_c, 1.0)
    metrics = [
        Metric("Internal Power Load", submerged["q_total_w"], "W"),
        Metric(
            f"{med_label} Air (Soak)",
            submerged["final_air_c"],
            "°C",
            f"<= {max_air_c:.0f}°C",
            round((max_air_c - submerged["final_air_c"]) / 30.0, 2),
            Status.PASS if submerged["final_air_c"] <= max_air_c else Status.FAIL,
        ),
        Metric(
            f"{med_label} Hotspot (Soak)",
            submerged["final_hotspot_c"],
            "°C",
            f"<= {max_ic_c:.0f}°C",
            round(margin_sub, 2),
            Status.PASS if submerged["final_hotspot_c"] <= max_ic_c else Status.FAIL,
        ),
        Metric(
            "Effective External HTC (Wall / Cap)",
            f"{submerged['h_ext_wall_eff_w_m2k']:.1f} / {submerged['h_ext_endcap_eff_w_m2k']:.1f}",
            "W/m²·K",
        ),
    ]
    if bench_air is not None:
        metrics.append(
            Metric(
                "Bench-Air Hotspot (Soak)",
                bench_air["final_hotspot_c"],
                "°C",
                f"<= {max_ic_c:.0f}°C",
                round((max_ic_c - bench_air["final_hotspot_c"]) / 50.0, 2),
                Status.PASS if bench_air["final_hotspot_c"] <= max_ic_c else Status.MARGINAL,
            )
        )
    metrics.append(
        Metric(
            "Sled HDT Margin",
            round(hdt_margin_c, 1),
            "°C",
            ">= 20°C",
            round((hdt_margin_c - 20.0) / 20.0, 2),
            Status.FAIL if hdt_margin_c < 5.0 else (Status.WARN if hdt_margin_c < 20.0 else Status.PASS),
        )
    )
    if trapped_air_case is not None:
        trap_ok = (
            trapped_air_case["final_hotspot_c"] <= max_ic_c
            and trapped_air_case["final_air_c"] <= max_air_c
            and all(b["passed"] for b in trapped_air_case["bridges"])
        )
        metrics.append(
            Metric(
                "Trapped-Air Hotspot Sensitivity",
                trapped_air_case["final_hotspot_c"],
                "°C",
                f"<= {max_ic_c:.0f}°C",
                round((max_ic_c - trapped_air_case["final_hotspot_c"]) / 30.0, 2),
                Status.PASS if trap_ok else (Status.FAIL if bleed_vents_val is False else Status.MARGINAL),
            )
        )
    if submerged["bridges"]:
        wb = max(submerged["bridges"], key=lambda b: b["final_temp_c"] - b["max_temp_c"])
        metrics.append(
            Metric(
                f"Worst Bridge ({wb['name']})",
                wb["final_temp_c"],
                "°C",
                f"<= {wb['max_temp_c']:.0f}°C",
                round((wb["max_temp_c"] - wb["final_temp_c"]) / 25.0, 2),
                Status.PASS if wb["passed"] else Status.FAIL,
            )
        )

    trap_txt = (
        f" Trapped-Air -> {trapped_air_case['final_hotspot_c']:.1f}°C;"
        if trapped_air_case is not None
        else ""
    )
    bridge_txt = (
        f" {len(submerged['bridges'])} bridge(s) max={submerged['worst_bridge_c']:.1f}°C;"
        if submerged["bridges"]
        else ""
    )
    bench_txt = (
        f" Bench Air -> Air {bench_air['final_air_c']:.1f}°C / Hotspot {bench_air['final_hotspot_c']:.1f}°C."
        if bench_air is not None
        else ""
    )
    return [
        GradeCard(
            check_id="elec.thermal_enclosure",
            title="Sealed Enclosure Thermal Soak (Shrouded Wall, Bulkhead Bay & Conduction Bridges)",
            discipline="thermal",
            tier=Tier.T0_ANALYTICAL,
            status=status,
            summary=(
                f"Load={submerged['q_total_w']:.1f} W ({med_label}, h_eff={submerged['h_ext_wall_eff_w_m2k']:.1f}/{submerged['h_ext_endcap_eff_w_m2k']:.1f} W/m²K): "
                f"Air {submerged['final_air_c']:.1f}°C / Hotspot {submerged['final_hotspot_c']:.1f}°C;"
                f"{bridge_txt}{trap_txt}{bench_txt}"
            ),
            solver="env.thermal_enclosure",
            margin=round(margin_sub, 2),
            confidence_note=(
                f"Multi-node Radau RC ODE ({3 + len(submerged['bridges'])} nodes, medium={med_label}, "
                f"{len(submerged['wall_sectors'])} wall sector(s), bay={submerged['endcap_bay']['exposure']}). "
                f"Validate with bench resistor-in-enclosure soak coupon."
            ),
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw={
                "medium": med_label,
                "is_liquid": op_is_liquid,
                "submerged": submerged,
                "bench_air": bench_air,
                "trapped_air_sensitivity": trapped_air_case,
            },
        )
    ]
