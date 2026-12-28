"""Domain-Agnostic Ducted/Open Propeller & Rotor BEMT + Structural/Modal/CalculiX Lab (`prop.bemt_and_structural_fea`).

Supports both marine/subsea propellers (seawater/freshwater, optional accelerating Kort/shroud duct,
cavitation inception audit, Blevins submerged added-mass resonance drop) AND aerial UAV/drone rotors
(open or shrouded in air).

Capabilities:
  1. Coupled Radial BEMT (Blade-Element Momentum Theory):
     - NACA 66-modified / Kaplan foil polars with Schlichting surface-roughness drag penalty (`Ra`),
       thickness form factor, smooth post-stall blend, reverse-flow camber inversion, and Prandtl
       tip/hub losses (with shroud tip-gap vortex suppression when ducted).
     - Full advance-ratio (`J`) sweep (bollard -> cruise -> sprint) + reverse bollard thrust.
     - Local cavitation inception audit `sigma(r) / (-Cp_min(r))` across every radial station for liquids.
  2. Multi-Material Structural, Pin-Cradle & Resonance Screening (from `library/materials/materials.yaml`):
     - Evaluates Form Now (SLS/SLA) and JLC3DP (SLM metal, SLS, MJF, FDM, SLA) additive materials
       for root bending + centrifugal stress, cross-drive pin double-shear & hub cradle bearing SF,
       wet strength/modulus knockdown, high-cycle fatigue endurance, brittle notch fracture guard,
       Blevins submerged added-mass resonance separation vs 1x shaft & Zx blade-passing frequencies,
       and surface-roughness `Ra` hydrodynamic efficiency trade-off.
  3. Optional Tier-2 CalculiX `C3D10` 3D Continuum & Modal FEA (`calculix_enabled: true`):
     - Uses `*TRANSFORM, TYPE=C` free-torque cylindrical bore (`U_r = 0`, `U_theta` & `U_x` free) so
       100% of shaft torque routes honestly into the cross-drive pin cradle pockets under BEMT surface
       tractions + `*DLOAD, CENTRIF` + `*FREQUENCY` eigenanalysis inside `ag-env-tier2:latest`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import yaml

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MATERIALS_YAML = _REPO_ROOT / "library" / "materials" / "materials.yaml"

DEFAULT_ADDITIVE_MATERIAL_IDS = [
    "jlc_slm_316l",
    "jlc_slm_alsi10mg",
    "jlc_slm_ti6al4v",
    "formnow_nylon11_cf",
    "formnow_rigid_10k",
    "formnow_nylon12_gf",
    "formnow_nylon12",
    "formnow_tough_2000",
    "jlc_sls_pa12_gf",
    "jlc_mjf_pa12",
    "jlc_fdm_pa12_cf",
    "jlc_sla_8201",
]


@dataclass
class FluidMedium:
    name: str = "seawater"
    rho_kg_m3: float = 1025.0
    nu_m2_s: float = 1.19e-6
    ambient_pressure_pa: float = 101325.0
    vapor_pressure_pa: float = 2340.0
    depth_m: float = 2.0
    is_liquid: bool = True

    @classmethod
    def from_name_or_dict(cls, spec: Any = "seawater", depth_m: Optional[float] = None) -> "FluidMedium":
        presets = {
            "seawater": cls("seawater", 1025.0, 1.19e-6, 101325.0, 2340.0, 2.0, True),
            "freshwater": cls("freshwater", 998.0, 1.00e-6, 101325.0, 2340.0, 2.0, True),
            "water": cls("freshwater", 998.0, 1.00e-6, 101325.0, 2340.0, 2.0, True),
            "air": cls("air", 1.225, 1.50e-5, 101325.0, 0.0, 0.0, False),
        }
        if isinstance(spec, cls):
            out = spec
        elif isinstance(spec, str):
            out = presets.get(spec.strip().lower(), presets["seawater"])
        elif isinstance(spec, dict):
            base = presets.get(str(spec.get("name", "seawater")).strip().lower(), presets["seawater"])
            rho = float(spec.get("rho_kg_m3", base.rho_kg_m3))
            is_liq = bool(spec["is_liquid"]) if "is_liquid" in spec else (rho > 100.0)
            out = cls(
                name=str(spec.get("name", base.name)),
                rho_kg_m3=rho,
                nu_m2_s=float(spec.get("nu_m2_s", base.nu_m2_s)),
                ambient_pressure_pa=float(spec.get("ambient_pressure_pa", base.ambient_pressure_pa)),
                vapor_pressure_pa=float(spec.get("vapor_pressure_pa", base.vapor_pressure_pa if is_liq else 0.0)),
                depth_m=float(spec.get("depth_m", base.depth_m if is_liq else 0.0)),
                is_liquid=is_liq,
            )
        else:
            out = presets["seawater"]
        if depth_m is not None:
            out = cls(
                name=out.name,
                rho_kg_m3=out.rho_kg_m3,
                nu_m2_s=out.nu_m2_s,
                ambient_pressure_pa=out.ambient_pressure_pa,
                vapor_pressure_pa=out.vapor_pressure_pa,
                depth_m=float(depth_m),
                is_liquid=out.is_liquid,
            )
        return out


@dataclass
class RotorDesign:
    n_blades: int = 4
    diameter_mm: float = 100.0
    hub_dia_mm: float = 28.0
    duct_id_mm: Optional[float] = None     # None -> open propeller/rotor; float -> ducted shroud ID
    duct_length_mm: Optional[float] = None
    pd_07: float = 1.05                    # Pitch/Diameter ratio at r/R = 0.7
    pitch_tip_factor: float = 0.94         # Slight tip unloading suppresses tip cavitation/vortex loss
    ear: float = 0.62                      # Expanded Area Ratio (typical: 0.45-0.75 marine, 0.08-0.22 UAV)
    camber_max: float = 0.028              # Maximum camber ratio f/c
    t_root_mm: float = 4.6
    t_tip_mm: float = 1.5
    ra_um: float = 6.5                     # As-manufactured blade surface roughness Ra (um)
    blade_shape: str = "kaplan"            # "kaplan" (wide ducted tip) or "elliptic" (open rotor/UAV)
    ducted: Optional[bool] = None          # Auto-inferred from duct_id_mm if None

    @property
    def is_ducted(self) -> bool:
        if self.ducted is not None:
            return bool(self.ducted)
        return self.duct_id_mm is not None and float(self.duct_id_mm) > self.diameter_mm

    def radial_stations(self, n_r: int = 24) -> Dict[str, np.ndarray]:
        n_b = max(1, int(self.n_blades))
        dia_mm = max(float(self.diameter_mm), 1.0)
        hub_mm = max(0.5, min(float(self.hub_dia_mm), 0.90 * dia_mm))
        R = 0.5 * dia_mm / 1000.0
        r_hub = 0.5 * hub_mm / 1000.0
        x_hub = min(0.65, max(0.08, r_hub / max(R, 1e-4)))
        xr = np.linspace(x_hub + 0.03, 0.985, max(4, int(n_r)))
        r = xr * R
        dr = np.gradient(r)
        u = (xr - x_hub) / max(1.0 - x_hub, 1e-4)

        # Normalized chord planform scaled to hit exact Expanded Area Ratio (EAR)
        if self.blade_shape.lower() == "elliptic":
            c_raw = np.sqrt(np.maximum(0.06, 1.0 - (2.0 * u - 1.0) ** 2))
        else:
            # Kaplan wide-tip blade planform (MARIN Ka-series inspired)
            c_raw = 0.58 + 0.72 * np.sin(math.pi * np.clip(0.15 + 0.78 * u, 0.0, 1.0)) * (0.85 + 0.25 * u)
            c_raw = np.maximum(c_raw, 0.35)
        area_raw = float(n_b * np.sum(c_raw * dr))
        target_area = max(float(self.ear), 0.02) * math.pi * (R ** 2)
        chord = c_raw * (target_area / max(area_raw, 1e-9))

        # Radial pitch distribution (mild unloading toward tip)
        pd_r = self.pd_07 * (1.0 + (self.pitch_tip_factor - 1.0) * ((xr - 0.70) / 0.30))
        pd_r = np.maximum(pd_r, 0.25 * self.pd_07)
        pitch_m = pd_r * (2.0 * R)
        beta = np.arctan2(pitch_m, 2.0 * math.pi * r)

        # Smooth thickness taper & camber distribution
        thick = (self.t_root_mm + (self.t_tip_mm - self.t_root_mm) * (u ** 0.85)) / 1000.0
        tc = np.clip(thick / np.maximum(chord, 1e-4), 0.02, 0.35)
        camber = self.camber_max * (1.05 - 0.35 * u)

        return {
            "xr": xr, "r": r, "dr": dr, "R": np.array([R]), "r_hub": np.array([r_hub]),
            "chord": chord, "thick": thick, "tc": tc, "beta": beta, "pd": pd_r, "camber": camber,
        }


def foil_polars(
    alpha_rad: np.ndarray,
    tc: np.ndarray,
    camber: np.ndarray,
    re: np.ndarray,
    ra_m: float,
    chord: np.ndarray,
    reverse: bool = False,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Hydrofoil/airfoil lift Cl, roughness-penalized drag Cd(Re, Ra/c), and suction peak -Cp_min."""
    eff_camber = -camber if reverse else camber
    cl_slope = 2.0 * math.pi * (0.92 - 0.15 * tc)
    alpha_0 = -2.05 * eff_camber
    a_eff = alpha_rad - alpha_0

    a_stall = math.radians(13.5) + 0.25 * tc
    cl_lin = cl_slope * a_eff
    stall_blend = 0.5 * (1.0 + np.tanh((np.abs(a_eff) - a_stall) / math.radians(3.5)))
    cl_post = 1.15 * np.sin(2.0 * np.clip(a_eff, -math.radians(45), math.radians(45)))
    cl = np.clip((1.0 - stall_blend) * cl_lin + stall_blend * cl_post, -1.55, 1.55)

    # Schlichting smooth turbulent/transitional skin friction + equivalent sand-grain roughness ks = 2.5 * Ra
    re_safe = np.maximum(re, 2.0e4)
    cf_smooth = 0.074 / (re_safe ** 0.20)
    ks_over_c = np.maximum(2.5 * max(ra_m, 0.0) / np.maximum(chord, 1e-4), 1e-7)
    cf_rough = (1.89 + 1.62 * np.log10(1.0 / ks_over_c)) ** (-2.5)
    cf = np.maximum(cf_smooth, cf_rough)
    form_factor = 1.0 + 2.0 * tc + 60.0 * (tc ** 4)
    cd0 = 2.0 * cf * form_factor * (1.25 if reverse else 1.0)
    cd = cd0 + 0.018 * (cl ** 2) + stall_blend * (1.35 * (np.sin(a_eff) ** 2))

    # Minimum suction pressure coefficient (-Cp_min) for cavitation inception (Brockett / NACA 66-mod)
    cp_thick = 2.15 * tc + 1.4 * (tc ** 2)
    cp_lift = 0.52 * np.abs(cl) + 0.14 * (cl ** 2)
    cp_inc = 2.8 * (np.maximum(0.0, np.abs(alpha_rad) - math.radians(2.5)) ** 1.65)
    return cl, cd, cp_thick + cp_lift + cp_inc


def _duct_coupling_model(j_adv: float, ducted: bool) -> Tuple[float, float, float]:
    """Accelerating shroud / Kort-19A-class duct inflow & thrust sharing vs advance ratio J."""
    if not ducted:
        return 1.0, 0.0, 0.0
    td_over_tr = max(-0.18, 0.68 * (1.0 - 0.92 * (max(j_adv, 0.0) ** 1.35)))
    k_inflow = 1.0 + 0.26 * math.exp(-1.6 * max(j_adv, 0.0))
    return k_inflow, td_over_tr, 0.012


def solve_bemt_point(
    rotor: RotorDesign,
    rpm: float,
    v_inf: float,
    medium: FluidMedium,
    *,
    ducted: Optional[bool] = None,
    reverse: bool = False,
    n_r: int = 24,
) -> Dict[str, Any]:
    """Solve coupled radial BEMT for a single (RPM, V_inf) operating point in any liquid or gas medium."""
    use_duct = rotor.is_ducted if ducted is None else bool(ducted)
    st = rotor.radial_stations(n_r)
    r, dr, xr = st["r"], st["dr"], st["xr"]
    R = float(st["R"][0])
    r_hub = float(st["r_hub"][0])
    D = 2.0 * R
    c, tc, beta, camber = st["chord"], st["tc"], st["beta"], st["camber"]
    Z = max(1, int(rotor.n_blades))

    rho = max(medium.rho_kg_m3, 1e-4)
    nu = max(medium.nu_m2_s, 1e-9)
    n_rps = max(abs(float(rpm)) / 60.0, 1e-3)
    omega = 2.0 * math.pi * n_rps
    j_adv = v_inf / max(n_rps * D, 1e-6)
    k_inflow, td_over_tr, cd_duct = _duct_coupling_model(j_adv, ducted=use_duct)
    if reverse:
        # Reverse operation: trailing edge leads into flow, accelerating Kort nozzle runs backwards (minimal duct augmentation)
        k_inflow = 1.0
        td_over_tr = 0.15 * max(0.0, td_over_tr)
        beta_eff = beta * 0.90  # reversed blunt trailing edge reduces effective zero-lift pitch efficiency
    else:
        beta_eff = beta

    duct_id_mm = float(rotor.duct_id_mm) if (use_duct and rotor.duct_id_mm) else (rotor.diameter_mm + 4.0)
    gap_m = max(0.0005, 0.5 * (duct_id_mm - rotor.diameter_mm) / 1000.0)
    tip_eff_factor = min(1.0, 0.32 + 3.2 * (gap_m / max(R, 1e-4))) if use_duct else 1.0

    v_ax = np.full_like(r, max(abs(v_inf) * k_inflow, 0.16 * omega * R))
    a_tan = np.full_like(r, 0.03)

    dT_dr = np.zeros_like(r)
    dQ_dr = np.zeros_like(r)
    alpha = np.zeros_like(r)
    w_rel = np.zeros_like(r)
    neg_cp_min = np.zeros_like(r)

    for _ in range(30):
        v_tan = omega * r * (1.0 - a_tan)
        phi = np.arctan2(v_ax, np.maximum(v_tan, 1e-3))
        alpha = beta_eff - phi
        w_rel = np.hypot(v_ax, v_tan)
        re = w_rel * c / nu
        cl, cd, neg_cp_min = foil_polars(alpha, tc, camber, re, rotor.ra_um * 1e-6, c, reverse=reverse)

        sin_phi = np.maximum(np.sin(phi), 0.10)
        if use_duct:
            r_wall = max(R + 0.0005, 0.5 * duct_id_mm / 1000.0)
            f_tip = 0.5 * Z * (r_wall - r) / (r * sin_phi) / max(tip_eff_factor, 0.35)
        else:
            f_tip = 0.5 * Z * (1.0 - xr) / (xr * sin_phi)
        f_hub = 0.5 * Z * (xr - r_hub / R) / ((r_hub / R) * sin_phi)
        F_tip = (2.0 / math.pi) * np.arccos(np.clip(np.exp(-np.clip(f_tip, 0.0, 30.0)), 0.0, 0.9999))
        F_hub = (2.0 / math.pi) * np.arccos(np.clip(np.exp(-np.clip(f_hub, 0.0, 30.0)), 0.0, 0.9999))
        F = np.maximum(F_tip * F_hub, 0.25)

        ct_elem = cl * np.cos(phi) - cd * np.sin(phi)
        cq_elem = cl * np.sin(phi) + cd * np.cos(phi)

        dT_dr = 0.5 * rho * (w_rel ** 2) * Z * c * ct_elem
        dQ_dr = 0.5 * rho * (w_rel ** 2) * Z * c * cq_elem * r

        duct_mom_denom = 1.0 + max(0.0, td_over_tr)
        rhs_ax = np.maximum(dT_dr, 0.0) / (2.0 * math.pi * r * rho * F) * (0.5 * duct_mom_denom)
        v_ax_new = 0.5 * (v_inf + np.sqrt(np.maximum(v_inf * v_inf + 4.0 * rhs_ax, 1e-6)))
        a_tan_new = dQ_dr / np.maximum(4.0 * math.pi * (r ** 3) * rho * F * np.maximum(v_ax_new, 0.2) * omega, 1e-6)
        a_tan_new = np.clip(a_tan_new, -0.25, 0.45)

        err = float(np.max(np.abs(v_ax_new - v_ax)) + np.max(np.abs(a_tan_new - a_tan)))
        v_ax = 0.55 * v_ax + 0.45 * v_ax_new
        a_tan = 0.55 * a_tan + 0.45 * a_tan_new
        if err < 5e-4:
            break

    T_rotor = float(np.sum(dT_dr * dr))
    Q_rotor = float(np.sum(dQ_dr * dr))
    P_shaft = Q_rotor * omega

    duct_len_m = (float(rotor.duct_length_mm) / 1000.0) if rotor.duct_length_mm else (0.68 * duct_id_mm / 1000.0)
    s_duct_wet = 2.0 * math.pi * (0.5 * duct_id_mm / 1000.0) * duct_len_m * 2.0
    d_duct_skin = 0.5 * rho * (v_inf ** 2) * s_duct_wet * cd_duct if use_duct else 0.0
    T_duct = (T_rotor * td_over_tr - d_duct_skin) if use_duct else 0.0
    T_total = T_rotor + T_duct

    kt_denom = max(rho * (n_rps ** 2) * (D ** 4), 1e-9)
    KT_tot = T_total / kt_denom
    KT_rot = T_rotor / kt_denom
    KQ = Q_rotor / max(kt_denom * D, 1e-9)
    eta_0 = (T_total * v_inf) / max(P_shaft, 1e-6) if (v_inf > 0.0 and T_total > 0.0) else 0.0
    a_disk = math.pi * R * R
    fm = (max(T_total, 0.0) ** 1.5) / (math.sqrt(2.0 * rho * a_disk) * max(P_shaft, 1e-6))

    # Local cavitation inception audit (liquids only!)
    if medium.is_liquid:
        p_amb = medium.ambient_pressure_pa + rho * 9.80665 * max(medium.depth_m, 0.0)
        sigma_local = (p_amb - medium.vapor_pressure_pa) / np.maximum(0.5 * rho * (w_rel ** 2), 1.0)
        cav_margin = sigma_local / np.maximum(neg_cp_min, 0.05)
        min_cav_margin = float(np.min(cav_margin))
        worst_cav_xr = float(xr[int(np.argmin(cav_margin))])
        cav_list = [round(float(x), 3) for x in cav_margin]
    else:
        min_cav_margin = None
        worst_cav_xr = None
        cav_list = []

    return {
        "rpm": round(rpm, 1),
        "v_inf_mps": round(v_inf, 3),
        "J": round(j_adv, 4),
        "ducted": use_duct,
        "reverse": reverse,
        "T_rotor_N": round(T_rotor, 3),
        "T_duct_N": round(T_duct, 3),
        "T_total_N": round(T_total, 3),
        "Q_Nm": round(Q_rotor, 4),
        "P_shaft_W": round(P_shaft, 2),
        "KT_total": round(KT_tot, 4),
        "KT_rotor": round(KT_rot, 4),
        "KQ": round(KQ, 5),
        "eta_0": round(eta_0, 4),
        "FM": round(fm, 4),
        "tip_speed_mps": round(omega * R, 2),
        "min_cav_margin": round(min_cav_margin, 3) if min_cav_margin is not None else None,
        "worst_cav_xr": round(worst_cav_xr, 3) if worst_cav_xr is not None else None,
        "r_m": r.tolist(),
        "xr": xr.tolist(),
        "dT_dr_N_per_m": dT_dr.tolist(),
        "dQ_dr_Nm_per_m": dQ_dr.tolist(),
        "alpha_deg": np.degrees(alpha).tolist(),
        "cav_margin_r": cav_list,
        "chord_mm": (c * 1000.0).tolist(),
        "thick_mm": (st["thick"] * 1000.0).tolist(),
        "beta_deg": np.degrees(beta).tolist(),
    }


def load_material_catalog(material_ids: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
    """Load additive/engineering materials from `library/materials/materials.yaml`."""
    raw = yaml.safe_load(_MATERIALS_YAML.read_text(encoding="utf-8")) or {}
    all_mats = raw.get("materials") or {}
    if material_ids:
        return {k: dict(all_mats[k]) for k in material_ids if k in all_mats}
    picked = {k: dict(all_mats[k]) for k in DEFAULT_ADDITIVE_MATERIAL_IDS if k in all_mats}
    return picked or dict(all_mats)


def evaluate_materials_analytical(
    rotor: RotorDesign,
    medium: FluidMedium,
    cont_pt: Dict[str, Any],
    peak_pt: Dict[str, Any],
    materials: Dict[str, Dict[str, Any]],
    *,
    shock_factor: float = 1.5,
    drive_pin: Optional[Dict[str, Any]] = None,
    tip_gap_nom_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Analytical multi-material structural, pin-bearing, Blevins wet-modal & roughness trade matrix."""
    st = rotor.radial_stations(24)
    r = st["r"]
    dr = st["dr"]
    R = float(st["R"][0])
    r_hub = float(st["r_hub"][0])
    L_blade = max(R - r_hub, 0.005)
    c_root = float(st["chord"][0])
    t_root = float(st["thick"][0])
    c_bar = float(np.mean(st["chord"]))
    t_bar = float(np.mean(st["thick"]))
    # Cross-section properties of hydrofoil/airfoil root (approx 0.68*c*t area, 0.048*c*t^3 flapwise I)
    a_root = 0.68 * c_root * t_root
    i_root = 0.048 * c_root * (t_root ** 3)
    z_root = i_root / max(0.5 * t_root, 1e-5)  # section modulus m^3
    a_bar = 0.68 * c_bar * t_bar
    i_bar = 0.048 * c_bar * (t_bar ** 3)
    # Approximate solid rotor volume (blades + hub cylinder)
    vol_blades_m3 = rotor.n_blades * float(np.sum(0.68 * st["chord"] * st["thick"] * dr))
    hub_len_m = max(0.015, 0.25 * 2.0 * R)
    vol_hub_m3 = math.pi * ((r_hub ** 2) - ((0.28 * r_hub) ** 2)) * hub_len_m
    vol_total_m3 = vol_blades_m3 + max(vol_hub_m3, 1e-7)

    # Per-blade hydrodynamic root bending moment (flapwise + edgewise resultant)
    def _root_moment_nm(pt: Dict[str, Any], scale: float) -> Tuple[float, float]:
        dT = np.asarray(pt["dT_dr_N_per_m"], dtype=np.float64) * scale / rotor.n_blades
        dQ = np.asarray(pt["dQ_dr_Nm_per_m"], dtype=np.float64) * scale / rotor.n_blades
        lever = np.maximum(r - r_hub, 0.0)
        m_flap = float(np.sum(dT * lever * dr))
        dF_tan = dQ / np.maximum(r, 1e-4)
        m_edge = float(np.sum(dF_tan * lever * dr))
        return m_flap, m_edge

    m_flap_c, m_edge_c = _root_moment_nm(cont_pt, 1.0)
    m_flap_p, m_edge_p = _root_moment_nm(peak_pt, shock_factor)
    # Root stress concentration factor Kt ~ 1.45 for filleted blade root junction
    kt_root = 1.45
    sigma_hydro_c_MPa = kt_root * math.hypot(m_flap_c, 0.45 * m_edge_c) / max(z_root, 1e-11) / 1e6
    sigma_hydro_p_MPa = kt_root * math.hypot(m_flap_p, 0.45 * m_edge_p) / max(z_root, 1e-11) / 1e6

    omega_c = 2.0 * math.pi * float(cont_pt["rpm"]) / 60.0
    omega_p = 2.0 * math.pi * float(peak_pt["rpm"]) / 60.0
    # Centrifugal tension factor per unit density: int(0.68*c*t*r dr) / a_root
    centrif_geom = float(np.sum(0.68 * st["chord"] * st["thick"] * r * dr)) / max(a_root, 1e-9)

    f_shaft_hz = float(peak_pt["rpm"]) / 60.0
    f_bpf_hz = rotor.n_blades * f_shaft_hz

    # Optional cross-drive pin double-shear & hub-cradle bearing check
    q_peak_shock = float(peak_pt["Q_Nm"]) * shock_factor
    q_cont = float(cont_pt["Q_Nm"])
    pin_info: Optional[Dict[str, Any]] = None
    pin_bearing_area_m2: Optional[float] = None
    pin_lever_m: Optional[float] = None
    if isinstance(drive_pin, dict) and drive_pin:
        pin_d_mm = float(drive_pin.get("pin_dia_mm", 2.0))
        shaft_d_mm = float(drive_pin.get("shaft_dia_mm", 8.0))
        cradle_each_mm = float(drive_pin.get("cradle_engagement_each_side_mm", 3.0))
        pin_allow_shear = float(drive_pin.get("pin_shear_allow_MPa", 300.0))
        r_shaft_m = 0.5 * shaft_d_mm / 1000.0
        a_pin_mm2 = math.pi * ((0.5 * pin_d_mm) ** 2)
        tau_pin_shock_MPa = (q_peak_shock / max(2.0 * r_shaft_m, 1e-5)) / max(a_pin_mm2, 1e-4)
        pin_lever_m = (0.5 * shaft_d_mm + 0.5 * cradle_each_mm) / 1000.0
        pin_bearing_area_m2 = 2.0 * (pin_d_mm * 1e-3) * (cradle_each_mm * 1e-3)
        pin_info = {
            "pin_dia_mm": pin_d_mm,
            "shaft_dia_mm": shaft_d_mm,
            "tau_shock_MPa": round(tau_pin_shock_MPa, 1),
            "pin_shear_sf": round(pin_allow_shear / max(tau_pin_shock_MPa, 1e-3), 2),
        }

    # Cache roughness-adjusted BEMT efficiency per distinct Ra
    ra_perf_cache: Dict[float, Dict[str, float]] = {}
    v_cruise = float(cont_pt["v_inf_mps"])
    rpm_ref = float(cont_pt["rpm"])

    def _ra_perf(ra_um: float) -> Dict[str, float]:
        rk = round(float(ra_um), 1)
        if rk not in ra_perf_cache:
            r_mod = RotorDesign(**{**asdict(rotor), "ra_um": rk})
            p_cr = solve_bemt_point(r_mod, rpm_ref, max(v_cruise, 0.0), medium)
            p_bol = solve_bemt_point(r_mod, rpm_ref, 0.0, medium)
            ra_perf_cache[rk] = {
                "eta_0": p_cr["eta_0"],
                "FM": p_bol["FM"],
                "T_bollard_N": p_bol["T_total_N"],
            }
        return ra_perf_cache[rk]

    rows: List[Dict[str, Any]] = []
    for mid, m in materials.items():
        rho_mat = float(m.get("density_kg_m3", 1200.0))
        e_dry = float(m.get("E_MPa", m.get("E_xy_MPa", 3000.0)))
        e_z = float(m.get("E_z_MPa", e_dry))
        e_eff_dry = min(e_dry, 0.65 * e_dry + 0.35 * e_z)
        wm = float(m.get("wet_modulus_factor", 1.0)) if medium.is_liquid else 1.0
        ws = float(m.get("wet_strength_factor", 1.0)) if medium.is_liquid else 1.0
        e_wet_MPa = e_eff_dry * wm
        y_dry = float(m.get("yield_dry_MPa", m.get("yield_MPa", 45.0)))
        y_wet = y_dry * ws
        fat_lim = y_wet * float(m.get("fatigue_endurance_ratio", 0.35))
        sf_req = float(m.get("brittle_notch_sf_req", 2.0))
        elong = float(m.get("elongation_pct", 10.0))
        is_brittle = elong < 3.0
        ra_um = float(m.get("ra_um", rotor.ra_um))

        # Centrifugal root stress (MPa) + hydrodynamic bending stress
        sigma_cf_c = rho_mat * (omega_c ** 2) * centrif_geom / 1e6
        sigma_cf_p = rho_mat * (omega_p ** 2) * centrif_geom / 1e6
        vm_blade_c = sigma_hydro_c_MPa + sigma_cf_c
        vm_blade_p = sigma_hydro_p_MPa + sigma_cf_p

        sf_blade_shock = y_wet / max(vm_blade_p, 1e-3)
        sf_blade_fatigue = fat_lim / max(vm_blade_c, 1e-3)

        # Hub pin-cradle bearing stress (if drive_pin configured; Kt_cradle=1.5 for corner concentration)
        sf_hub_shock: Optional[float] = None
        sf_hub_fatigue: Optional[float] = None
        if pin_bearing_area_m2 is not None and pin_lever_m is not None:
            sig_pin_p = 1.5 * (q_peak_shock / max(pin_lever_m * pin_bearing_area_m2, 1e-10)) / 1e6
            sig_pin_c = 1.5 * (q_cont / max(pin_lever_m * pin_bearing_area_m2, 1e-10)) / 1e6
            sf_hub_shock = y_wet / max(sig_pin_p, 1e-3)
            sf_hub_fatigue = fat_lim / max(sig_pin_c, 1e-3)

        # Cantilever first-flap natural frequency + Blevins submerged added-mass knockdown
        # f1_dry = (1.875^2 / (2*pi*L^2)) * sqrt(E_wet * I_bar / (rho_mat * A_bar))
        f1_dry_hz = (3.516 / (2.0 * math.pi * (L_blade ** 2))) * math.sqrt(
            max((e_wet_MPa * 1e6) * i_bar / max(rho_mat * a_bar, 1e-9), 1.0)
        )
        if medium.is_liquid:
            # Blevins submerged added-mass ratio for foil section (area = 0.68 * c * t) vibrating normal to chord:
            # m_a / m_s = ((pi/4) * rho_f * c^2) / (0.68 * rho_s * c * t) * C_aspect
            c_aspect = min(0.92, max(0.72, 1.0 - 0.18 * (c_bar / max(L_blade, 1e-4))))
            am_ratio = ((math.pi / 4.0) / 0.68) * (medium.rho_kg_m3 / max(rho_mat, 100.0)) * (c_bar / max(t_bar, 1e-4)) * c_aspect
        else:
            am_ratio = 0.0
        f1_wet_hz = f1_dry_hz / math.sqrt(1.0 + am_ratio)
        bpf_ratio = f1_wet_hz / max(f_bpf_hz, 1e-3)
        resonance_risk = (0.80 <= bpf_ratio <= 1.20) or (0.80 <= (f1_wet_hz / max(f_shaft_hz, 1e-3)) <= 1.20)

        # Peak tip flapwise deflection estimate (cantilever distributed load)
        f_blade_p = (float(peak_pt["T_rotor_N"]) * shock_factor) / rotor.n_blades
        u_tip_mm = 1000.0 * (f_blade_p * (L_blade ** 3)) / max(8.0 * (e_wet_MPa * 1e6) * i_bar, 1e-6)
        u_rad_est_mm = 0.15 * u_tip_mm
        tip_gap_rem = (tip_gap_nom_mm - u_rad_est_mm) if tip_gap_nom_mm is not None else None

        r_perf = _ra_perf(ra_um)
        reasons: List[str] = []
        if sf_blade_shock < sf_req:
            reasons.append(f"Blade shock SF {sf_blade_shock:.2f}x < {sf_req:.1f}x")
        if sf_blade_fatigue < 1.5:
            reasons.append(f"Blade fatigue SF {sf_blade_fatigue:.2f}x < 1.5x")
        if sf_hub_shock is not None and sf_hub_shock < sf_req:
            reasons.append(f"Pin-cradle shock SF {sf_hub_shock:.2f}x < {sf_req:.1f}x")
        if sf_hub_fatigue is not None and sf_hub_fatigue < 1.25:
            reasons.append(f"Pin-cradle fatigue SF {sf_hub_fatigue:.2f}x < 1.25x")
        if resonance_risk:
            reasons.append(f"f1={f1_wet_hz:.0f} Hz within ±20% of BPF ({f_bpf_hz:.0f} Hz) / 1x shaft")
        if tip_gap_rem is not None and tip_gap_rem < 0.8:
            reasons.append(f"Tip rub risk (rem gap {tip_gap_rem:.2f} mm)")
        if is_brittle:
            reasons.append(f"Brittle ({elong:.1f}% elongation — impact/debris fracture risk)")

        verdict = "PASS" if not reasons else ("CONDITIONAL" if (len(reasons) == 1 and (is_brittle or resonance_risk)) else "FAIL")
        rows.append({
            "material_id": mid,
            "name": str(m.get("name", mid)),
            "vendor": str(m.get("vendor", "")),
            "process": str(m.get("process", "")),
            "category": str(m.get("category", "")),
            "density_kg_m3": rho_mat,
            "mass_est_g": round(vol_total_m3 * rho_mat * 1000.0, 1),
            "ra_um": ra_um,
            "y_wet_MPa": round(y_wet, 1),
            "vm_blade_shock_MPa": round(vm_blade_p, 2),
            "sf_blade_shock": round(sf_blade_shock, 2),
            "sf_blade_fatigue": round(sf_blade_fatigue, 2),
            "sf_hub_shock": round(sf_hub_shock, 2) if sf_hub_shock is not None else None,
            "sf_hub_fatigue": round(sf_hub_fatigue, 2) if sf_hub_fatigue is not None else None,
            "sf_req": sf_req,
            "f1_dry_hz": round(f1_dry_hz, 1),
            "f1_wet_hz": round(f1_wet_hz, 1),
            "bpf_hz": round(f_bpf_hz, 1),
            "bpf_ratio": round(bpf_ratio, 2),
            "u_tip_mm": round(u_tip_mm, 3),
            "eta_0_ra": r_perf["eta_0"],
            "FM_ra": r_perf["FM"],
            "T_bollard_ra_N": r_perf["T_bollard_N"],
            "verdict": verdict,
            "reasons": reasons,
        })

    rows.sort(key=lambda x: (0 if x["verdict"] == "PASS" else (1 if x["verdict"] == "CONDITIONAL" else 2), -x["sf_blade_shock"]))
    return {
        "f_shaft_hz": round(f_shaft_hz, 2),
        "f_bpf_hz": round(f_bpf_hz, 2),
        "pin_check": pin_info,
        "materials": rows,
        "n_pass": sum(1 for r in rows if r["verdict"] == "PASS"),
        "recommended": rows[0]["material_id"] if rows else None,
    }


def _build_generic_calculix_script() -> str:
    """Generic container-side Gmsh C3D10 + CalculiX 2.21 *TRANSFORM, TYPE=C propeller FEA runner.

    Applies BOTH BEMT radial hydrodynamic thrust/torque nodal loads (`*CLOAD`) AND centrifugal body
    load (`*DLOAD, CENTRIF`), runs a `*FREQUENCY` modal step for `n_modes`, and parses non-BC nodal
    von Mises stress, peak displacement, and eigenfrequencies from `.frd`/`.dat`.
    """
    return r'''
import json, math, os, re, shutil, subprocess, sys
from pathlib import Path
import numpy as np
import gmsh

work_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
cfg = json.loads((work_dir / "prop_fea_job.json").read_text())
out_dir.mkdir(parents=True, exist_ok=True)

geom_path = str(work_dir / cfg["geom_filename"])
mesh_size = float(cfg.get("mesh_size_mm", 2.8))
elem_order = int(cfg.get("element_order", 2))
n_modes = max(1, int(cfg.get("n_modes", 6)))

gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.option.setNumber("Mesh.CharacteristicLengthMin", max(0.75, mesh_size * 0.30))
gmsh.option.setNumber("Mesh.CharacteristicLengthMax", mesh_size)
gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 10)
gmsh.option.setNumber("Mesh.Algorithm", 6)
gmsh.option.setNumber("Mesh.Algorithm3D", 1)
gmsh.option.setNumber("Mesh.Optimize", 1)
gmsh.option.setNumber("Mesh.OptimizeNetgen", 0)

if geom_path.lower().endswith((".step", ".stp")):
    gmsh.model.occ.importShapes(geom_path)
    gmsh.model.occ.synchronize()
else:
    gmsh.merge(geom_path)
    surfs = gmsh.model.getEntities(2)
    loop = gmsh.model.geo.addSurfaceLoop([s[1] for s in surfs])
    gmsh.model.geo.addVolume([loop])
    gmsh.model.geo.synchronize()

gmsh.model.mesh.generate(3)
if elem_order == 2:
    gmsh.model.mesh.setOrder(2)

node_tags, node_coords, _ = gmsh.model.mesh.getNodes()
node_tags = np.asarray(node_tags, dtype=np.int64)
coords = np.asarray(node_coords, dtype=np.float64).reshape(-1, 3)
tag_to_idx = {int(t): i + 1 for i, t in enumerate(node_tags)}
n_nodes = len(node_tags)
tet_type = 11 if elem_order == 2 else 4
elem_types, _, elem_nodes_list = gmsh.model.mesh.getElements(3)
tets = None
for et, en in zip(elem_types, elem_nodes_list):
    if et == tet_type:
        npe = 10 if elem_order == 2 else 4
        raw = np.asarray(en, dtype=np.int64).reshape(-1, npe)
        mapped = np.vectorize(tag_to_idx.__getitem__)(raw)
        if elem_order == 2:
            mapped = mapped[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]
        tets = mapped
        break
gmsh.finalize()
if tets is None or len(tets) == 0:
    raise RuntimeError("Gmsh generated 0 tetrahedra.")

v0, v1, v2, v3 = coords[tets[:, 0]-1], coords[tets[:, 1]-1], coords[tets[:, 2]-1], coords[tets[:, 3]-1]
vol6 = np.einsum("ij,ij->i", np.cross(v1 - v0, v2 - v0), v3 - v0)
inv = vol6 < 0
if np.any(inv):
    tets[inv] = tets[inv][:, [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]] if elem_order == 2 else tets[inv][:, [0, 2, 1, 3]]

x_c, y_c, z_c = coords[:, 0], coords[:, 1], coords[:, 2]
r_yz = np.hypot(y_c, z_c)
bc = cfg.get("bc", {})
bore_r = float(bc.get("bore_radius_mm", 4.2))
pz = bc.get("pin_zone") or {}
if pz:
    x0, x1 = pz.get("x_range_mm", [-10.0, -6.0])
    y0, y1 = pz.get("abs_y_range_mm", [bore_r - 0.3, bore_r + 3.5])
    z_lim = float(pz.get("abs_z_max_mm", 1.5))
    pin_idx = np.where((x_c >= x0) & (x_c <= x1) & (np.abs(y_c) >= y0) & (np.abs(y_c) <= y1) & (np.abs(z_c) <= z_lim))[0]
else:
    pin_idx = np.where(r_yz <= bore_r + 0.35)[0]
pin_set = set(int(i) for i in pin_idx)
bore_idx = np.array([int(i) for i in np.where(r_yz <= bore_r + 0.35)[0] if int(i) not in pin_set], dtype=np.int64)
bc_set = pin_set | set(int(i) for i in bore_idx)

# Build BEMT radial thrust & tangential torque *CLOAD cards across blade nodes (r > hub_radius)
bemt = cfg.get("bemt_loads") or {}
cload_lines = []
total_bemt_thrust_n = 0.0
total_bemt_torque_nm = 0.0
if bemt and bemt.get("r_mm") and bemt.get("dT_dr_N_per_m") and bemt.get("dQ_dr_Nm_per_m"):
    r_st = np.asarray(bemt["r_mm"], dtype=np.float64)
    dT_st = np.asarray(bemt["dT_dr_N_per_m"], dtype=np.float64)
    dQ_st = np.asarray(bemt["dQ_dr_Nm_per_m"], dtype=np.float64)
    shock = float(bemt.get("shock_factor", 1.5))
    dr_m = np.gradient(r_st / 1000.0)
    edges_r = np.zeros(len(r_st) + 1, dtype=np.float64)
    edges_r[1:-1] = 0.5 * (r_st[:-1] + r_st[1:])
    edges_r[0] = max(float(bemt.get("hub_radius_mm", bore_r + 2.0)), r_st[0] - 0.5 * (r_st[1] - r_st[0]))
    edges_r[-1] = r_st[-1] + 0.5 * (r_st[-1] - r_st[-2]) + 1.0
    for k in range(len(r_st)):
        in_bin = np.where((r_yz >= edges_r[k]) & (r_yz < edges_r[k + 1]))[0]
        in_bin = np.array([i for i in in_bin if int(i) not in bc_set], dtype=np.int64)
        if len(in_bin) == 0:
            continue
        f_ax_bin = float(dT_st[k] * dr_m[k] * shock)
        r_k_m = max(float(r_st[k]) / 1000.0, 1e-4)
        f_tan_bin = float((dQ_st[k] / r_k_m) * dr_m[k] * shock)
        total_bemt_thrust_n += f_ax_bin
        total_bemt_torque_nm += float(dQ_st[k] * dr_m[k] * shock)
        fx_n = f_ax_bin / len(in_bin)
        ft_n = f_tan_bin / len(in_bin)
        for ni in in_bin:
            rn = max(float(r_yz[ni]), 1e-4)
            # Tangential unit vector around X-axis: e_theta = (0, -z/r, y/r)
            fy_n = ft_n * (-float(z_c[ni]) / rn)
            fz_n = ft_n * (float(y_c[ni]) / rn)
            nid = int(ni + 1)
            cload_lines.append(f"{nid}, 1, {fx_n:.6e}")
            cload_lines.append(f"{nid}, 2, {fy_n:.6e}")
            cload_lines.append(f"{nid}, 3, {fz_n:.6e}")

lines = ["*NODE, NSET=NALL"]
for i, c in enumerate(coords, start=1):
    lines.append(f"{i}, {c[0]:.5f}, {c[1]:.5f}, {c[2]:.5f}")
lines.append(f"*ELEMENT, TYPE={'C3D10' if elem_order == 2 else 'C3D4'}, ELSET=EALL")
for ei, row in enumerate(tets, start=1):
    lines.append(f"{ei}, " + ", ".join(str(int(n)) for n in row))
def _nset(nm, arr):
    lines.append(f"*NSET, NSET={nm}")
    s = [str(int(i + 1)) for i in arr]
    for k in range(0, len(s), 16):
        lines.append(", ".join(s[k:k+16]))
_nset("NPIN", pin_idx)
if len(bore_idx):
    _nset("NBORE", bore_idx)
    lines.append("*TRANSFORM, NSET=NBORE, TYPE=C")
    lines.append("0.0, 0.0, 0.0, 1.0, 0.0, 0.0")
(work_dir / "mesh.inc").write_text("\n".join(lines) + "\n")

def _parse_frd_stress_disp(frd_path: Path, n_nodes_tot: int, exclude_set: set):
    u_mag = np.zeros(n_nodes_tot, dtype=np.float64)
    vm_arr = np.zeros(n_nodes_tot, dtype=np.float64)
    if not frd_path.exists():
        return 0.0, 0.0, 0.0
    mode = None
    with frd_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for ln in fh:
            if ln.startswith(" -4  DISP"):
                mode = "DISP"
                continue
            if ln.startswith(" -4  STRESS"):
                mode = "STRESS"
                continue
            if ln.startswith(" -3"):
                mode = None
                continue
            if mode and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13]) - 1
                    if not (0 <= nid < n_nodes_tot):
                        continue
                    if mode == "DISP":
                        ux, uy, uz = float(ln[13:25]), float(ln[25:37]), float(ln[37:49])
                        u_mag[nid] = math.sqrt(ux * ux + uy * uy + uz * uz)
                    elif mode == "STRESS":
                        sxx, syy, szz = float(ln[13:25]), float(ln[25:37]), float(ln[37:49])
                        sxy, syz, szx = float(ln[49:61]), float(ln[61:73]), float(ln[73:85])
                        vm_v = math.sqrt(
                            0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                            + 3.0 * (sxy * sxy + syz * syz + szx * szx)
                        )
                        if vm_v > vm_arr[nid]:
                            vm_arr[nid] = vm_v
                except ValueError:
                    continue
    keep = np.ones(n_nodes_tot, dtype=bool)
    for bi in exclude_set:
        if 0 <= bi < n_nodes_tot:
            keep[bi] = False
    vm_clean = vm_arr[keep] if np.any(keep) else vm_arr
    return float(np.max(u_mag)), float(np.max(vm_clean)), float(np.percentile(vm_clean, 99.0))

def _parse_dat_modes(dat_path: Path):
    modes = []
    if not dat_path.exists():
        return modes
    in_ev = False
    for ln in dat_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "E I G E N V A L U E" in ln:
            in_ev = True
            continue
        if in_ev:
            parts = ln.split()
            if len(parts) >= 4 and parts[0].isdigit():
                try:
                    modes.append(round(float(parts[3]), 2))
                except ValueError:
                    pass
    return modes

_CONSTRAINT_CARD_RE = re.compile(r"^\s*\*(?:EQUATION|MPC|RIGID\s*BODY)\b", re.IGNORECASE | re.MULTILINE)
_INCLUDE_CARD_RE = re.compile(r"^\s*\*INCLUDE\s*,\s*INPUT\s*=\s*([^\s,]+)", re.IGNORECASE | re.MULTILINE)

def _deck_has_constraints(inp_path: Path) -> bool:
    visited = set()
    queue = [inp_path]
    while queue:
        cur = queue.pop()
        if cur in visited or not cur.exists():
            continue
        visited.add(cur)
        txt = cur.read_text(encoding="utf-8", errors="ignore")
        if _CONSTRAINT_CARD_RE.search(txt):
            return True
        for inc in _INCLUDE_CARD_RE.findall(txt):
            inc_name = inc.strip().strip('"').strip("'")
            if inc_name:
                queue.append((cur.parent / inc_name).resolve())
    return False

ccx_thr = str(max(1, int(cfg.get("n_threads", 4))))
omega_sq = (2.0 * math.pi * float(cfg["rpm_peak"]) / 60.0) ** 2
cload_block = ("*CLOAD\n" + "\n".join(cload_lines) + "\n") if cload_lines else ""
results = {}
for mid, m in cfg["materials"].items():
    rho_t = float(m["density_kg_m3"]) * 1e-12
    bc_txt = "*BOUNDARY\nNPIN, 1, 3, 0.0\n" + ("NBORE, 1, 1, 0.0\n" if len(bore_idx) else "")
    inp_txt = (
        f"*INCLUDE, INPUT=mesh.inc\n*MATERIAL, NAME=PMAT\n*ELASTIC\n{m['E_MPa']:.2f}, {m['nu']:.4f}\n"
        f"*DENSITY\n{rho_t:.6e}\n*SOLID SECTION, ELSET=EALL, MATERIAL=PMAT\n{bc_txt}"
        f"*STEP\n*STATIC\n*DLOAD\nEALL, CENTRIF, {omega_sq:.6e}, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0\n"
        f"{cload_block}*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n"
        f"*STEP\n*FREQUENCY\n{n_modes}\n*NODE FILE\nU\n*END STEP\n"
    )
    job_inp = work_dir / "job.inp"
    job_inp.write_text(inp_txt)
    ccx_env = os.environ.copy()
    ccx_env["OMP_NUM_THREADS"] = ccx_thr
    ccx_env["CCX_NPROC_STIFFNESS"] = ccx_thr
    has_constraints = _deck_has_constraints(job_inp)
    fast = (
        not has_constraints
        and shutil.which("ccx-pardiso") is not None
        and "Version" in subprocess.run(["ccx-pardiso", "-v"], capture_output=True, text=True).stdout
    )
    ccx_env["CCX_NPROC_EQUATION_SOLVER"] = ccx_thr if fast else "1"
    subprocess.run(["ccx-pardiso" if fast else "ccx", "-i", "job"], cwd=work_dir, env=ccx_env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    u_max_mm, vm_max_mpa, vm_p99_mpa = _parse_frd_stress_disp(work_dir / "job.frd", n_nodes, bc_set)
    modes_hz = _parse_dat_modes(work_dir / "job.dat")
    y_wet = float(m.get("y_wet_MPa", 45.0))
    results[mid] = {
        "solved": True,
        "bemt_loads_applied": bool(cload_lines),
        "applied_thrust_N": round(total_bemt_thrust_n, 2),
        "applied_torque_Nm": round(total_bemt_torque_nm, 3),
        "u_max_mm": round(u_max_mm, 3),
        "vm_max_MPa": round(vm_max_mpa, 2),
        "vm_p99_MPa": round(vm_p99_mpa, 2),
        "sf_p99": round(y_wet / max(vm_p99_mpa, 1e-3), 2),
        "sf_max": round(y_wet / max(vm_max_mpa, 1e-3), 2),
        "modes_hz": modes_hz,
        "f1_dry_hz": modes_hz[0] if modes_hz else None,
    }
(out_dir / "prop_ccx_results.json").write_text(json.dumps({"n_nodes": n_nodes, "n_tets": len(tets), "materials": results}, indent=2))
'''


def run_propeller_calculix_fea(
    geom_path: Path,
    peak_rpm: float,
    materials: Dict[str, Dict[str, Any]],
    out_dir: Path,
    *,
    bc_cfg: Optional[Dict[str, Any]] = None,
    mesh_size_mm: float = 2.8,
    bemt_peak: Optional[Dict[str, Any]] = None,
    shock_factor: float = 1.5,
    hub_dia_mm: float = 28.0,
) -> Dict[str, Any]:
    """Run optional Tier-2 Gmsh C3D10 + CalculiX `*TRANSFORM, TYPE=C` FEA inside `ag-env-tier2:latest`."""
    from env_core.backends import probe_backends, run_in_docker

    probes = probe_backends()
    if not probes["tier2_container"].available:
        return {"executed": False, "reason": probes["tier2_container"].detail}
    if not geom_path.exists():
        return {"executed": False, "reason": f"Geometry file not found: {geom_path}"}

    with tempfile.TemporaryDirectory(prefix="veriment_prop_ccx_") as td:
        hdir = Path(td)
        gname = geom_path.name
        shutil.copy2(geom_path, hdir / gname)
        ccx_mats = {
            mid: {
                "density_kg_m3": float(m.get("density_kg_m3", 1200.0)),
                "E_MPa": float(m.get("E_MPa", 3000.0)) * float(m.get("wet_modulus_factor", 1.0)),
                "nu": float(m.get("nu", 0.35)),
                "y_wet_MPa": float(m.get("yield_dry_MPa", m.get("yield_MPa", 45.0))) * float(m.get("wet_strength_factor", 1.0)),
            }
            for mid, m in materials.items()
        }
        bemt_loads = None
        if isinstance(bemt_peak, dict) and bemt_peak.get("r_m"):
            bemt_loads = {
                "r_mm": [round(float(x) * 1000.0, 3) for x in bemt_peak["r_m"]],
                "dT_dr_N_per_m": list(bemt_peak.get("dT_dr_N_per_m") or []),
                "dQ_dr_Nm_per_m": list(bemt_peak.get("dQ_dr_Nm_per_m") or []),
                "shock_factor": float(shock_factor),
                "hub_radius_mm": 0.5 * float(hub_dia_mm),
            }
        job = {
            "geom_filename": gname,
            "mesh_size_mm": mesh_size_mm,
            "element_order": 2,
            "n_modes": 6,
            "n_threads": 4,
            "rpm_peak": peak_rpm,
            "bc": bc_cfg or {},
            "bemt_loads": bemt_loads,
            "materials": ccx_mats,
        }
        (hdir / "prop_fea_job.json").write_text(json.dumps(job), encoding="utf-8")
        (hdir / "run_ccx.py").write_text(_build_generic_calculix_script(), encoding="utf-8")
        sh = "#!/usr/bin/env bash\nset -euo pipefail\nmkdir -p /workspace/out\npython3 /workspace/run_ccx.py /workspace /workspace/out\n"
        (hdir / "run.sh").write_text(sh, encoding="utf-8", newline="\n")
        proc = run_in_docker(
            "bash /workspace/run.sh",
            hdir,
            image="ag-env-tier2:latest",
            timeout=600,
            container_name=f"veriment_prop_ccx_{os.getpid()}",
            env_vars={"OMP_NUM_THREADS": "4", "CCX_NPROC_STIFFNESS": "4"},
        )
        if proc.returncode != 0:
            return {"executed": False, "reason": f"CalculiX exited RC={proc.returncode}: {(proc.stderr or '')[-400:]}"}
        res = json.loads((hdir / "out" / "prop_ccx_results.json").read_text(encoding="utf-8"))
        out_json = out_dir / "prop_calculix_fea.json"
        out_json.write_text(json.dumps(res, indent=2), encoding="utf-8")
        return {"executed": True, "report_path": str(out_json), **res}


def run_propeller_study(
    prop_cfg: Dict[str, Any],
    out_dir: Path,
    *,
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute full BEMT sweep + multi-material structural/modal/roughness study + diagnostic plot."""
    out_dir.mkdir(parents=True, exist_ok=True)

    medium = FluidMedium.from_name_or_dict(
        prop_cfg.get("medium", "seawater"),
        depth_m=prop_cfg.get("depth_m"),
    )
    rotor = RotorDesign(
        n_blades=int(prop_cfg.get("n_blades", 4)),
        diameter_mm=float(prop_cfg.get("diameter_mm", 100.0)),
        hub_dia_mm=float(prop_cfg.get("hub_dia_mm", 28.0)),
        duct_id_mm=float(prop_cfg["duct_id_mm"]) if prop_cfg.get("duct_id_mm") is not None else None,
        duct_length_mm=float(prop_cfg["duct_length_mm"]) if prop_cfg.get("duct_length_mm") is not None else None,
        pd_07=float(prop_cfg.get("pd_07", 1.05)),
        pitch_tip_factor=float(prop_cfg.get("pitch_tip_factor", 0.94)),
        ear=float(prop_cfg.get("ear", 0.62 if medium.is_liquid else 0.16)),
        camber_max=float(prop_cfg.get("camber_max", 0.028)),
        t_root_mm=float(prop_cfg.get("t_root_mm", 4.6)),
        t_tip_mm=float(prop_cfg.get("t_tip_mm", 1.5)),
        ra_um=float(prop_cfg.get("ra_um", 6.5)),
        blade_shape=str(prop_cfg.get("blade_shape", "kaplan" if medium.is_liquid else "elliptic")),
        ducted=prop_cfg.get("ducted"),
    )

    rpm_cont = float(prop_cfg.get("rpm_continuous", prop_cfg.get("rpm", 3500.0)))
    rpm_peak = float(prop_cfg.get("rpm_peak", rpm_cont * 1.25))
    v_cruise = float(prop_cfg.get("cruise_speed_mps", 2.0 if medium.is_liquid else 8.0))
    v_max = float(prop_cfg.get("max_speed_mps", max(v_cruise * 1.6, 0.5)))
    shock_factor = float(prop_cfg.get("shock_factor", 1.5))

    bollard_cont = solve_bemt_point(rotor, rpm_cont, 0.0, medium)
    cruise_cont = solve_bemt_point(rotor, rpm_cont, v_cruise, medium)
    bollard_peak = solve_bemt_point(rotor, rpm_peak, 0.0, medium)
    reverse_bollard = solve_bemt_point(rotor, rpm_cont, 0.0, medium, reverse=True)

    # Full advance-ratio sweep J from 0 up to zero-thrust windmilling
    v_grid = np.linspace(0.0, max(v_max, 1.3 * (rpm_cont / 60.0) * (rotor.diameter_mm / 1000.0) * rotor.pd_07), 18)
    sweep_pts = [solve_bemt_point(rotor, rpm_cont, float(v), medium) for v in v_grid]

    mat_ids = prop_cfg.get("materials")
    materials = load_material_catalog(mat_ids if isinstance(mat_ids, list) else None)
    tip_gap_nom = (
        0.5 * (float(rotor.duct_id_mm) - rotor.diameter_mm)
        if (rotor.is_ducted and rotor.duct_id_mm is not None)
        else None
    )
    mat_eval = evaluate_materials_analytical(
        rotor,
        medium,
        cruise_cont if v_cruise > 0 else bollard_cont,
        bollard_peak,
        materials,
        shock_factor=shock_factor,
        drive_pin=prop_cfg.get("drive_pin"),
        tip_gap_nom_mm=tip_gap_nom,
    )

    # Optional Tier-2 CalculiX 3D C3D10 FEA (with BEMT loads + *FREQUENCY + .frd/.dat parsing)
    ccx_out: Optional[Dict[str, Any]] = None
    if bool(prop_cfg.get("calculix_enabled", False)):
        if prop_cfg.get("geom_path"):
            gp = Path(prop_cfg["geom_path"])
            if not gp.is_absolute() and project_root is not None:
                gp = (project_root / gp).resolve()
            ccx_out = run_propeller_calculix_fea(
                gp,
                peak_rpm=rpm_peak,
                materials=materials,
                out_dir=out_dir,
                bc_cfg=prop_cfg.get("calculix_bc"),
                mesh_size_mm=float(prop_cfg.get("mesh_size_mm", 2.8)),
                bemt_peak=bollard_peak,
                shock_factor=shock_factor,
                hub_dia_mm=rotor.hub_dia_mm,
            )
        else:
            ccx_out = {"executed": False, "reason": "calculix_enabled=true but no geom_path configured"}

    # Standalone Veriment `plot_style` Diagnostic Charts (1 chart per PNG)
    plot_path = out_dir / "propeller_lab_report.png"
    extra_plots = _render_propeller_dashboard(
        rotor, medium, sweep_pts, bollard_peak, mat_eval, plot_path, theme=str(prop_cfg.get("plot_theme", "dark"))
    )

    result = {
        "rotor": asdict(rotor),
        "medium": asdict(medium),
        "operating_points": {
            "bollard_continuous": {k: v for k, v in bollard_cont.items() if not isinstance(v, list)},
            "cruise_continuous": {k: v for k, v in cruise_cont.items() if not isinstance(v, list)},
            "bollard_peak": {k: v for k, v in bollard_peak.items() if not isinstance(v, list)},
            "reverse_bollard": {k: v for k, v in reverse_bollard.items() if not isinstance(v, list)},
        },
        "j_sweep": [
            {"J": p["J"], "v_inf_mps": p["v_inf_mps"], "KT_total": p["KT_total"], "KQ": p["KQ"], "eta_0": p["eta_0"], "T_total_N": p["T_total_N"]}
            for p in sweep_pts
        ],
        "material_matrix": mat_eval,
        "calculix_fea": ccx_out,
        "plot_path": str(plot_path),
        "extra_plot_paths": [str(p) for p in extra_plots],
    }
    json_path = out_dir / "propeller_lab_results.json"
    json_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    result["report_path"] = str(json_path)
    return result


def _render_propeller_dashboard(
    rotor: RotorDesign,
    medium: FluidMedium,
    sweep_pts: List[Dict[str, Any]],
    peak_pt: Dict[str, Any],
    mat_eval: Dict[str, Any],
    plot_path: Path,
    *,
    theme: str = "dark",
) -> List[Path]:
    """Render standalone 1-chart-per-image Veriment `plot_style` propeller diagnostic charts."""
    pal = get_palette(theme)
    mode_tag = (
        f"Ducted (ID {rotor.duct_id_mm:.0f}mm)"
        if (rotor.is_ducted and rotor.duct_id_mm is not None)
        else ("Ducted" if rotor.is_ducted else "Open")
    )
    out_dir = plot_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    extra_paths: List[Path] = []

    # Chart 1 (`propeller_lab_report.png`): BEMT Open-Water / Ducted Curves
    fig1, ax1 = plt.subplots(figsize=(6.8, 4.8), dpi=150)
    apply_veriment_plot_style(
        fig1,
        ax1,
        theme=theme,
        title=f"BEMT Curves — Ø{rotor.diameter_mm:.0f}mm {rotor.n_blades}B {mode_tag} ({medium.name})",
        xlabel="Advance Ratio J = V / (n·D)",
        ylabel="Coefficient / Efficiency",
        grid_axis="both",
        despine_top_right=True,
    )
    js = [p["J"] for p in sweep_pts]
    kts = [p["KT_total"] for p in sweep_pts]
    kqs10 = [10.0 * p["KQ"] for p in sweep_pts]
    etas = [p["eta_0"] for p in sweep_pts]
    ax1.plot(js, kts, color="#f26c1d", lw=2.1, label="KT (total)")
    ax1.plot(js, kqs10, color=pal["primary"], lw=1.8, ls="--", label="10 × KQ")
    ax1.plot(js, etas, color=pal["tertiary"], lw=2.0, label="η₀ efficiency")
    ax1.set_ylim(0.0, max(max(kts + kqs10 + etas + [0.8]) * 1.15, 0.9))
    ax1.legend(facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
    fig1.tight_layout()
    fig1.savefig(plot_path, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig1)

    # Chart 2: Peak Radial Load & Cavitation/AoA (with combined twin-axis legend!)
    radial_png = out_dir / "propeller_lab_radial.png"
    fig2, ax2 = plt.subplots(figsize=(6.8, 4.8), dpi=150)
    title2 = (
        f"Peak Radial Load & Cavitation ({peak_pt['rpm']:.0f} RPM, depth={medium.depth_m:.1f}m)"
        if (medium.is_liquid and peak_pt.get("cav_margin_r"))
        else f"Peak Radial Load & AoA ({peak_pt['rpm']:.0f} RPM)"
    )
    apply_veriment_plot_style(
        fig2,
        ax2,
        theme=theme,
        title=title2,
        xlabel="Normalized Radius r / R",
        ylabel="Radial Thrust Loading dT/dr (N/m)",
        grid_axis="both",
    )
    xr = peak_pt["xr"]
    l1 = ax2.plot(xr, peak_pt["dT_dr_N_per_m"], color="#f26c1d", lw=2.1, label="dT/dr (N/m)")
    ax2_r = ax2.twinx()
    ax2_r.tick_params(colors=pal["primary"], labelsize=8.5)
    for sp in ax2_r.spines.values():
        sp.set_color(pal["spine"])
    if medium.is_liquid and peak_pt.get("cav_margin_r"):
        l2 = ax2_r.plot(xr, peak_pt["cav_margin_r"], color=pal["primary"], lw=1.8, ls="--", label="Cav Margin σ/(-Cp)")
        l3 = [ax2_r.axhline(1.0, color="#ef4444", lw=1.1, ls=":", label="Cav Inception (1.0)")]
        ax2_r.set_ylabel("Cavitation Margin σ / (-Cp_min)", color=pal["primary"], fontsize=9.5)
        handles = l1 + l2 + l3
    else:
        l2 = ax2_r.plot(xr, peak_pt["alpha_deg"], color=pal["primary"], lw=1.8, ls="--", label="AoA α (deg)")
        ax2_r.set_ylabel("Local Angle of Attack α (deg)", color=pal["primary"], fontsize=9.5)
        handles = l1 + l2
    labels_2 = [h.get_label() for h in handles]
    ax2.legend(handles, labels_2, facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.0, loc="best")
    fig2.tight_layout()
    fig2.savefig(radial_png, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig2)
    extra_paths.append(radial_png)

    # Chart 3: Multi-Material Structural SF Ranking
    mat_png = out_dir / "propeller_lab_materials.png"
    mats = mat_eval["materials"][:8]
    if mats:
        fig3, ax3 = plt.subplots(figsize=(6.8, max(4.0, 0.50 * len(mats) + 1.6)), dpi=150)
        apply_veriment_plot_style(
            fig3,
            ax3,
            theme=theme,
            title=f"Multi-Material Blade SF Matrix (BPF={mat_eval['f_bpf_hz']:.0f} Hz)",
            xlabel="Blade Peak Shock Safety Factor (capped at 15x)",
            grid_axis="x",
            despine_top_right=True,
        )
        y_pos = np.arange(len(mats))
        sfs = [min(m["sf_blade_shock"], 15.0) for m in mats]
        cols = [pal["tertiary"] if m["verdict"] == "PASS" else ("#f2a93b" if m["verdict"] == "CONDITIONAL" else "#ef4444") for m in mats]
        ax3.barh(y_pos, sfs, color=cols, height=0.58, edgecolor="none")
        xmax3 = max(max(sfs + [3.0]) * 1.42, 6.0)
        pad3 = xmax3 * 0.02
        for idx, m in enumerate(mats):
            ax3.text(min(m["sf_blade_shock"], 15.0) + pad3, idx, f"{m['sf_blade_shock']:.1f}x | f1={m['f1_wet_hz']:.0f}Hz", va="center", ha="left", color=pal["fg"], fontsize=8.0)
        ax3.set_yticks(y_pos)
        ax3.set_yticklabels([m["material_id"] for m in mats], color=pal["fg"], fontsize=8.5)
        ax3.invert_yaxis()
        ax3.axvline(2.0, color="#f2a93b", lw=1.2, ls="--", label="SF=2.0 ref")
        ax3.set_xlim(0.0, xmax3)
        ax3.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.0)
        fig3.tight_layout()
        fig3.savefig(mat_png, dpi=150, facecolor=pal["fig_bg"])
        plt.close(fig3)
        extra_paths.append(mat_png)

    # Chart 4: Surface Roughness Ra Trade (strictly deduplicated by ra_um + combined twin-axis legend!)
    ra_png = out_dir / "propeller_lab_roughness.png"
    by_ra: Dict[float, Tuple[float, float]] = {}
    for m in mat_eval["materials"]:
        rk = round(float(m["ra_um"]), 2)
        if rk not in by_ra:
            by_ra[rk] = (float(m["T_bollard_ra_N"]), float(m["FM_ra"]))
    if by_ra:
        ras = sorted(by_ra.keys())
        ts = [by_ra[r][0] for r in ras]
        fms = [by_ra[r][1] for r in ras]
        fig4, ax4 = plt.subplots(figsize=(6.8, 4.8), dpi=150)
        apply_veriment_plot_style(
            fig4,
            ax4,
            theme=theme,
            title="Manufacturing Surface Roughness (Ra) Hydro/Aero Trade",
            xlabel="As-Printed Surface Roughness Ra (µm)",
            ylabel="Bollard Figure of Merit (FM)",
            grid_axis="both",
        )
        h1 = ax4.plot(ras, fms, color="#f26c1d", lw=1.8, marker="o", ms=5, label="Figure of Merit (FM)")
        ax4_r = ax4.twinx()
        h2 = ax4_r.plot(ras, ts, color=pal["primary"], lw=1.6, ls="--", marker="s", ms=4.5, label="Bollard Thrust (N)")
        ax4_r.set_ylabel("Bollard Thrust (N)", color=pal["primary"], fontsize=9.5)
        ax4_r.tick_params(colors=pal["primary"], labelsize=8.5)
        for sp in ax4_r.spines.values():
            sp.set_color(pal["spine"])
        hs = h1 + h2
        ax4.legend(hs, [h.get_label() for h in hs], facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.0, loc="best")
        fig4.tight_layout()
        fig4.savefig(ra_png, dpi=150, facecolor=pal["fig_bg"])
        plt.close(fig4)
        extra_paths.append(ra_png)

    return extra_paths


@REGISTRY.register(
    solver_id="propeller_lab",
    check_ids=["prop.bemt_and_structural_fea"],
    tier=Tier.T2_HEAVY_SIM,
    description="Coupled ducted/open propeller & rotor BEMT, cavitation, multi-material structural/Blevins modal screening, and optional CalculiX C3D10 FEA.",
)
def run_propeller_lab_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    prop_cfg = (design.fluids or {}).get("propeller") or design.raw.get("propeller")
    if not isinstance(prop_cfg, dict) or not prop_cfg:
        return []

    res = run_propeller_study(prop_cfg, out_dir, project_root=design.project_root)
    ops = res["operating_points"]
    mat = res["material_matrix"]
    bol_peak = ops["bollard_peak"]
    bol_cont = ops["bollard_continuous"]
    cruise = ops["cruise_continuous"]

    culprits: List[Culprit] = []
    fail = False
    warn = False

    # 1. Cavitation inception check (liquids)
    min_cav_req = float(prop_cfg.get("min_cavitation_margin", 1.0))
    cav_m = bol_peak.get("min_cav_margin")
    if cav_m is not None and cav_m < min_cav_req:
        fail = True
        culprits.append(
            Culprit(
                entity="Propeller_Cavitation",
                message=(
                    f"Peak-RPM cavitation margin σ/(-Cp_min) = {cav_m:.2f} < {min_cav_req:.2f} "
                    f"at r/R={bol_peak['worst_cav_xr']:.2f} ({bol_peak['rpm']:.0f} RPM, depth={res['medium']['depth_m']:.1f} m)!"
                ),
                severity=Status.FAIL,
                suggested_fix="Increase Expanded Area Ratio (EAR), increase diameter/lower RPM, or unload tip pitch (`pitch_tip_factor < 0.92`).",
            )
        )

    # 2. Target material (or best passing material) structural & modal check
    selected_mid = prop_cfg.get("selected_material")
    sel_row: Optional[Dict[str, Any]] = None
    if selected_mid:
        sel_row = next((r for r in mat["materials"] if r["material_id"] == selected_mid), None)
        if sel_row is None:
            fail = True
            culprits.append(
                Culprit(
                    entity=f"PropMaterial:{selected_mid}",
                    message=f"Selected propeller material `{selected_mid}` was NOT found in the evaluated material catalog!",
                    severity=Status.FAIL,
                    suggested_fix=f"Use a valid material ID from library/materials/materials.yaml (recommended: `{mat['recommended']}`).",
                )
            )
        elif sel_row["verdict"] == "FAIL":
            fail = True
            culprits.append(
                Culprit(
                    entity=f"PropMaterial:{selected_mid}",
                    message=f"Selected propeller material `{selected_mid}` FAILED structural/modal screening: {'; '.join(sel_row['reasons'])}.",
                    severity=Status.FAIL,
                    suggested_fix=f"Switch to `{mat['recommended']}` or thicken blade root (`t_root_mm`) / enlarge pin cradle.",
                )
            )
        elif sel_row["verdict"] == "CONDITIONAL":
            warn = True
            culprits.append(
                Culprit(
                    entity=f"PropMaterial:{selected_mid}",
                    message=f"Selected propeller material `{selected_mid}` is CONDITIONAL: {'; '.join(sel_row['reasons'])}.",
                    severity=Status.WARN,
                    suggested_fix="Consider ductile metal or CF/GF SLS composite for debris/shock resilience.",
                )
            )
    elif mat["n_pass"] == 0:
        fail = True
        culprits.append(
            Culprit(
                entity="PropMaterialMatrix",
                message="ZERO candidate additive materials passed peak structural, pin-bearing & modal separation criteria!",
                severity=Status.FAIL,
                suggested_fix="Thicken blade root (`t_root_mm`), enlarge cross-drive pin/hub cradle, or reduce peak RPM.",
            )
        )

    # 2b. Gate on CalculiX 3D C3D10 FEA when `calculix_enabled: true` (SOL-30)
    ccx_out = res.get("calculix_fea")
    if bool(prop_cfg.get("calculix_enabled", False)):
        if not ccx_out or not ccx_out.get("executed"):
            ccx_req = bool(prop_cfg.get("calculix_required", False))
            if ccx_req:
                fail = True
            else:
                warn = True
            culprits.append(
                Culprit(
                    entity="Propeller_CalculiX_FEA",
                    message=f"CalculiX 3D FEA was enabled but did not execute: {(ccx_out or {}).get('reason', 'unknown error')}",
                    severity=Status.FAIL if ccx_req else Status.WARN,
                    suggested_fix="Verify Docker tier2 container and geom_path are available for 3D CalculiX FEA verification.",
                )
            )
        else:
            ccx_mats = ccx_out.get("materials") or {}
            target_mid = selected_mid if (selected_mid and selected_mid in ccx_mats) else (mat["recommended"] if mat.get("recommended") in ccx_mats else None)
            if target_mid and target_mid in ccx_mats:
                cm = ccx_mats[target_mid]
                req_sf = float((sel_row or {}).get("sf_req", 2.0))
                if not cm.get("bemt_loads_applied"):
                    warn = True
                    culprits.append(
                        Culprit(
                            entity=f"Propeller_CalculiX_FEA:{target_mid}",
                            message="CalculiX FEA completed without mapped BEMT blade nodal loads.",
                            severity=Status.WARN,
                        )
                    )
                if cm.get("sf_p99") is not None and float(cm["sf_p99"]) < req_sf:
                    fail = True
                    culprits.append(
                        Culprit(
                            entity=f"Propeller_CalculiX_FEA:{target_mid}",
                            message=f"CalculiX 3D FEA p99 safety factor = {cm['sf_p99']:.2f}x < {req_sf:.1f}x (vm_p99={cm.get('vm_p99_MPa')} MPa, u_max={cm.get('u_max_mm')} mm)!",
                            severity=Status.FAIL,
                            suggested_fix="Thicken blade root fillet / pin cradle or switch to higher-strength material.",
                        )
                    )

    # 3. Cross-drive pin shear check (if configured)
    if mat.get("pin_check") and mat["pin_check"]["pin_shear_sf"] < 1.5:
        fail = True
        culprits.append(
            Culprit(
                entity="DrivePin_DoubleShear",
                message=f"Cross-drive pin double-shear SF = {mat['pin_check']['pin_shear_sf']:.2f}x < 1.5x (τ={mat['pin_check']['tau_shock_MPa']:.1f} MPa)!",
                severity=Status.FAIL,
                suggested_fix="Upgrade to hardened 17-4PH / ISO 8734 dowel pin or increase pin diameter.",
            )
        )

    # 4. Target minimum thrust requirement if specified
    min_thrust_n = prop_cfg.get("min_bollard_thrust_n")
    if min_thrust_n is not None and float(bol_peak["T_total_N"]) < float(min_thrust_n):
        fail = True
        culprits.append(
            Culprit(
                entity="Propeller_Thrust",
                message=f"Peak bollard thrust {bol_peak['T_total_N']:.1f} N < {float(min_thrust_n):.1f} N target!",
                severity=Status.FAIL,
                suggested_fix="Increase pitch ratio (`pd_07`), diameter, or motor peak RPM.",
            )
        )

    status = Status.FAIL if fail else (Status.WARN if warn else Status.PASS)
    best_mat = mat["materials"][0] if mat["materials"] else None
    margin_row = sel_row if selected_mid else best_mat
    card_margin = round((margin_row["sf_blade_shock"] - margin_row["sf_req"]) if margin_row else -1.0, 2)
    artifacts = [
        ArtifactRef("Propeller BEMT Performance Curves", res["plot_path"], "image"),
        *[ArtifactRef(f"Propeller Lab Chart ({Path(ep).stem})", ep, "image") for ep in res.get("extra_plot_paths", [])],
        ArtifactRef("Propeller Lab Results JSON", res["report_path"], "json"),
    ]
    metrics = [
        Metric("Peak Bollard Thrust", bol_peak["T_total_N"], "N"),
        Metric("Continuous Bollard Thrust", bol_cont["T_total_N"], "N"),
        Metric("Cruise Efficiency η₀", round(100.0 * cruise["eta_0"], 1), "%"),
        Metric("Peak Shaft Power / Torque", f"{bol_peak['P_shaft_W']:.0f} W / {bol_peak['Q_Nm']:.2f}", "N·m"),
        Metric("Passing Additive Materials", f"{mat['n_pass']} / {len(mat['materials'])}", "", ">= 1", float(mat["n_pass"]), Status.PASS if mat["n_pass"] > 0 else Status.FAIL),
    ]
    if cav_m is not None:
        metrics.append(
            Metric(
                "Min Cavitation Margin",
                cav_m,
                "σ/(-Cp)",
                f">= {min_cav_req:.2f}",
                round(cav_m - min_cav_req, 2),
                Status.PASS if cav_m >= min_cav_req else Status.FAIL,
            )
        )
    if margin_row:
        lbl_m = f"Selected Material ({margin_row['material_id']})" if selected_mid else f"Top Material ({margin_row['material_id']})"
        metrics.append(Metric(lbl_m, margin_row["sf_blade_shock"], "x SF"))

    return [
        GradeCard(
            check_id="prop.bemt_and_structural_fea",
            title="Propeller / Rotor BEMT, Cavitation & Multi-Material Structural/Modal Lab",
            discipline="fluids",
            tier=Tier.T2_HEAVY_SIM,
            status=status,
            summary=(
                f"Ø{res['rotor']['diameter_mm']:.0f}mm {res['rotor']['n_blades']}B ({res['medium']['name']}): "
                f"Peak T={bol_peak['T_total_N']:.1f} N @ {bol_peak['rpm']:.0f} RPM, Cruise η₀={100*cruise['eta_0']:.1f}%, "
                f"{mat['n_pass']}/{len(mat['materials'])} materials PASS (top: {mat['recommended']})."
            ),
            solver="env.propeller_lab",
            margin=card_margin,
            confidence_note="Coupled BEMT (Schlichting roughness Ra + Prandtl tip loss + Brockett cavitation) + Blevins submerged added-mass resonance.",
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw=res,
        )
    ]
