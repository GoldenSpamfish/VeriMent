"""Tier-2 Adversarial Off-Nominal Stress-Test Holdout Suite (`sys.adversarial_stress_suite`).

Automatically subjects any hardware design to harsh, stacked real-world off-nominal perturbations
that CANNOT be disabled or tuned down inside `system.yaml`. Catches brittle designs that barely
scrape past nominal Gate-1 checks (or were overfit to nominal parameters):

  1. Hot-Day + Fouled Thermal Soak:
       +10 °C ambient water, +8 °C bench air, +20% sustained heat dissipation, -25% internal convection.
  2. Cold Aged Battery (20% SoC) + High-Current Harness Brownout:
       1.40x pack ESR, 0.93x battery resting voltage (20% SoC), +15% peak current, 80 °C hot copper.
  3. Pressure Hull Out-of-Roundness + 115% Depth Overshoot:
       1.15x rated operating depth, 0.85x extra buckling knockdown, 0.95x thin-wall tolerance.
  4. 1,024-Sample Lot-Drift Tolerance Cliff Audit:
       8x denser Monte Carlo with +15% manufacturing sigma inflation (humid filament / outer-lot bends).
  5. ROV Simultaneous Emergency Compounding Fault (ROV domain):
       +25% drag + 1.8 kt cross-current + single-thruster-out + aged 25% SoC pack + 50% reduced buoyancy
       -> must still achieve headway & surface upright without 12S brownout!
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
import tempfile
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.harness_power import run_harness_power
from solvers.pressure_hull import run_pressure_hull
from solvers.rov_control_sim import FossenROVSimulator, _quat_to_euler
from solvers.rov_hydrodynamics import build_dynamics_model, load_project_force_plugins
from solvers.software_stack_audit import audit_software_observability
from solvers.thermal_enclosure import _simulate_thermal_case
from solvers.tolerance_sim import (
    _eval_bolt_pattern_interface,
    _eval_compliant_pad_preload_interface,
    _eval_cylindrical_slide_interface,
)


def _clone_design(design: DesignIR) -> DesignIR:
    return DesignIR(
        project_id=design.project_id,
        name=design.name,
        domain=design.domain,
        version=design.version,
        manifest_path=design.manifest_path,
        project_root=design.project_root,
        description=design.description,
        requirements=copy.deepcopy(design.requirements),
        mechanical=copy.deepcopy(design.mechanical),
        electronics=copy.deepcopy(design.electronics),
        software=copy.deepcopy(design.software),
        harness=copy.deepcopy(design.harness),
        thermal=copy.deepcopy(design.thermal),
        fluids=copy.deepcopy(design.fluids),
        tolerance=copy.deepcopy(design.tolerance),
        bom_staging=copy.deepcopy(design.bom_staging),
        visuals=copy.deepcopy(design.visuals),
        raw=copy.deepcopy(design.raw),
    )


@REGISTRY.register(
    solver_id="adversarial_stress_suite",
    check_ids=["sys.adversarial_stress_suite"],
    tier=Tier.T2_HEAVY_SIM,
    description="Runs stacked off-nominal stress tests (hot thermal, aged 20% SoC brownout, 115% depth hull, 1024-sample lot-drift tolerance, ROV emergency fault).",
)
def run_adversarial_stress_suite(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    scenarios: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    metrics: List[Metric] = []

    with tempfile.TemporaryDirectory(prefix="ag_stress_") as tmp:
        tmp_dir = Path(tmp)

        # ------------------------------------------------------------------
        # Stress 1: Hot-Day + Fouled Thermal Soak
        # ------------------------------------------------------------------
        if design.thermal:
            tcfg = copy.deepcopy(design.thermal)
            t_water_hot = float(tcfg.get("water_ambient_c", 22.0)) + 10.0
            t_air_hot = float(tcfg.get("bench_air_ambient_c", 25.0)) + 8.0
            tcfg["h_internal_w_m2k"] = float(tcfg.get("h_internal_w_m2k", 7.5)) * 0.75
            for hl in tcfg.get("heat_loads", []):
                hl["power_w"] = float(hl.get("power_w", 0.0)) * 1.20
            delta_ic = float(tcfg.get("hottest_ic_delta_above_air_c", 22.0)) * 1.15
            sled_hdt = float(tcfg.get("sled_hdt_c", 95.0))

            res_sub = _simulate_thermal_case(tcfg, ambient_c=t_water_hot, h_ext_wall=400.0, h_ext_endcap=450.0, duration_s=3600.0)
            res_bench = _simulate_thermal_case(tcfg, ambient_c=t_air_hot, h_ext_wall=8.0, h_ext_endcap=10.0, duration_s=900.0)
            t_sub_air = float(res_sub["final_air_c"])
            t_sub_ic = t_sub_air + delta_ic
            t_bench_air = float(res_bench["final_air_c"])

            # Hard survival limits under extreme +10C / +20% heat / fouled convection
            ic_limit = 92.0
            sled_limit = sled_hdt - 10.0
            margin_th = min((ic_limit - t_sub_ic) / 20.0, (sled_limit - t_sub_air) / 20.0)
            st_th = Status.FAIL if (t_sub_ic > ic_limit or t_sub_air > sled_limit) else (Status.WARN if (t_sub_ic > 82.0 or t_bench_air > sled_limit) else Status.PASS)
            scenarios.append({
                "name": "Hot Thermal (+10°C / +20% W)",
                "margin": round(margin_th, 2),
                "status": st_th.value,
                "detail": f"Sub Air={t_sub_air:.1f}°C, IC={t_sub_ic:.1f}°C (lim {ic_limit:.0f}°C) | 15m Hot Bench={t_bench_air:.1f}°C",
            })
            metrics.append(Metric("Stress Thermal (Hot Sub IC / Air)", f"{t_sub_ic:.1f} / {t_sub_air:.1f}", "°C", f"IC<{ic_limit:.0f}, Air<{sled_limit:.0f}", round(margin_th, 2), st_th))
            if st_th != Status.PASS:
                culprits.append(
                    Culprit(
                        "Stress_Hot_Thermal",
                        f"Under +10°C ambient & +20% heat load, submerged hotspot IC hits {t_sub_ic:.1f}°C (air={t_sub_air:.1f}°C, 15m bench={t_bench_air:.1f}°C).",
                        st_th,
                        suggested_fix="Improve direct ESC/Pi thermal conduction to aluminum endcap/wall or keep bench runs <10 min on hot days.",
                    )
                )

        # ------------------------------------------------------------------
        # Stress 2: Aged Cold Battery (20% SoC, 1.4x ESR) + 80°C Copper + 115% Current
        # ------------------------------------------------------------------
        if design.harness and design.harness.get("branches"):
            d_har = _clone_design(design)
            d_har.harness["copper_temp_c"] = 80.0
            d_har.harness["pack_internal_resistance_ohm"] = float(d_har.harness.get("pack_internal_resistance_ohm", 0.036)) * 1.40
            for br in d_har.harness["branches"]:
                if float(br.get("nominal_v", 0.0)) > 20.0:
                    # 20% SoC resting pack voltage (~3.45 V/cell = 0.93 * 3.7 V nominal)
                    br["nominal_v"] = round(float(br["nominal_v"]) * 0.93, 2)
                fuse_cap = float(br.get("upstream_fuse_a", 999.0))
                br["peak_a"] = round(min(float(br.get("peak_a", 0.0)) * 1.15, fuse_cap * 0.98), 2)
                # Slightly allow deep-discharge floor on traction bus (3.0V/cell = 36V on 12S)
                if float(br.get("min_load_v", 0.0)) > 20.0:
                    br["min_load_v"] = round(float(br["min_load_v"]) * 0.94, 2)
            h_cards = run_harness_power(d_har, tmp_dir)
            if h_cards:
                hc = h_cards[0]
                v_fails = [c for c in hc.culprits if "brownout" in c.message.lower() or "below" in c.message.lower() or c.severity == Status.FAIL]
                st_h = Status.FAIL if v_fails else (Status.WARN if hc.status in (Status.WARN, Status.MARGINAL) else Status.PASS)
                m_val = float(hc.margin) if hc.margin is not None else 0.0
                scenarios.append({
                    "name": "Aged 20% SoC + 1.4x ESR + 80°C Cu",
                    "margin": round(m_val, 2),
                    "status": st_h.value,
                    "detail": hc.summary[:95],
                })
                metrics.append(Metric("Stress Harness (20% SoC / 1.4x ESR)", st_h.value, "", "No brownout", round(m_val, 2), st_h))
                if st_h != Status.PASS:
                    culprits.append(
                        Culprit(
                            "Stress_Cold_Aged_Brownout",
                            f"Under 20% SoC + 1.4x aged ESR + 80°C copper + 15% surge: {v_fails[0].message if v_fails else hc.summary}",
                            st_h,
                            suggested_fix="Increase wire gauge, shorten high-current stubs, or set low-SoC ESC current derating in firmware.",
                        )
                    )

        # ------------------------------------------------------------------
        # Stress 3: Pressure Hull 115% Overshoot Depth + 0.85x Ovality + 0.95x Thin Wall
        # ------------------------------------------------------------------
        if design.fluids and design.fluids.get("pressure_hull"):
            d_ph = _clone_design(design)
            target_d = float(d_ph.requirements.get("target_depth_m", 40.0))
            d_ph.requirements["target_depth_m"] = target_d * 1.15
            d_ph.requirements["min_hull_depth_sf"] = 1.50
            ph = d_ph.fluids["pressure_hull"]
            ph["cyl_knockdown"] = float(ph.get("cyl_knockdown", 0.75)) * 0.85
            # Reduce tube wall thickness by 5% (outer tolerance minus inner tolerance)
            od = float(ph.get("tube_od_mm", 114.3))
            id_m = float(ph.get("tube_id_mm", 101.6))
            wall = 0.5 * (od - id_m)
            ph["tube_id_mm"] = od - 2.0 * (wall * 0.95)
            ph["dome_thickness_mm"] = float(ph.get("dome_thickness_mm", 4.75)) * 0.93
            ph_cards = run_pressure_hull(d_ph, tmp_dir)
            if ph_cards:
                pc = ph_cards[0]
                sf_st = float(pc.raw.get("sf_depth", float(pc.margin or 0.0) + 1.5)) if pc.raw else (float(pc.margin or 0.0) + 1.5)
                st_ph = Status.FAIL if sf_st < 1.50 else (Status.WARN if sf_st < 2.0 else Status.PASS)
                scenarios.append({
                    "name": "Pressure Hull (115% Depth / Ovality)",
                    "margin": round(sf_st - 1.5, 2),
                    "status": st_ph.value,
                    "detail": f"Worst-case collapse SF = {sf_st:.2f}x @ {target_d*1.15:.0f}m (req >= 1.50x)",
                })
                metrics.append(Metric("Stress Pressure Hull SF (@115% Depth)", round(sf_st, 2), "x", ">= 1.50x", round(sf_st - 1.5, 2), st_ph))
                if st_ph != Status.PASS:
                    culprits.append(
                        Culprit(
                            "Stress_Pressure_Hull",
                            f"At 115% depth ({target_d*1.15:.0f}m) + 15% extra ovality knockdown + 5% thin wall, collapse SF drops to {sf_st:.2f}x!",
                            st_ph,
                            suggested_fix="Increase wall/dome thickness or upgrade tube alloy / foam crush rating.",
                        )
                    )

        # ------------------------------------------------------------------
        # Stress 4: 1,024-Sample Lot-Drift Tolerance Cliff Audit (+15% Process Sigma)
        # ------------------------------------------------------------------
        if design.tolerance and design.tolerance.get("interfaces"):
            worst_y = 100.0
            worst_iface = ""
            worst_fix = ""
            for idx, iface in enumerate(design.tolerance["interfaces"]):
                kind = iface.get("kind", "bolt_pattern")
                if kind == "cylindrical_slide":
                    r = _eval_cylindrical_slide_interface(iface, n_samples=1024, seed=777 + idx * 17, sigma_scale=1.15)
                elif kind == "compliant_pad_preload":
                    r = _eval_compliant_pad_preload_interface(iface, n_samples=1024, seed=777 + idx * 17, sigma_scale=1.15)
                else:
                    r = _eval_bolt_pattern_interface(iface, n_samples=1024, seed=777 + idx * 17, sigma_scale=1.15)
                if r["yield_pct"] < worst_y:
                    worst_y = r["yield_pct"]
                    worst_iface = r["id"]
                    worst_fix = r.get("suggested_fix", "")
            st_tol = Status.FAIL if worst_y < 80.0 else (Status.WARN if worst_y < 90.0 else Status.PASS)
            scenarios.append({
                "name": "1,024x Tolerance (+15% Lot Drift)",
                "margin": round((worst_y - 80.0) / 20.0, 2),
                "status": st_tol.value,
                "detail": f"Worst lot-drift yield = {worst_y:.1f}% on `{worst_iface}`",
            })
            metrics.append(Metric("Stress Tolerance Yield (1024x, +15% σ)", round(worst_y, 1), "%", ">= 90.0%", round((worst_y - 90.0) / 10.0, 2), st_tol))
            if st_tol != Status.PASS:
                culprits.append(
                    Culprit(
                        f"Stress_Tolerance_Cliff:{worst_iface}",
                        f"Tolerance cliff detected: under +15% lot-drift sigma (1,024 trials), `{worst_iface}` yield drops to {worst_y:.1f}%!",
                        st_tol,
                        suggested_fix=worst_fix or "Add +0.2 mm radial clearance or elongate slots so assembly stays robust to real printer/lot drift.",
                    )
                )

        # ------------------------------------------------------------------
        # Stress 5: ROV Simultaneous Compounding Emergency Fault
        # ------------------------------------------------------------------
        if design.domain == "rov" and design.fluids:
            dyn = build_dynamics_model(design)
            # Compounding stress: +25% drag, 50% less net buoyancy, 1.4x battery ESR, 1.8 kt current, T1 killed!
            dyn["quad_drag_diag"] = [round(v * 1.25, 4) for v in dyn["quad_drag_diag"]]
            dyn["linear_drag_diag"] = [round(v * 1.25, 4) for v in dyn["linear_drag_diag"]]
            net_b = max(0.0, dyn["buoyancy_N"] - dyn["weight_N"])
            dyn["buoyancy_N"] = dyn["weight_N"] + 0.50 * net_b
            dyn["battery"]["esr_ohm"] = float(dyn["battery"]["esr_ohm"]) * 1.40

            plugins = load_project_force_plugins(design)
            sw_audit = audit_software_observability(design)
            obs_states = sw_audit["observable_states"] if sw_audit.get("configured") else None

            sim = FossenROVSimulator(dyn, force_plugins=plugins, observable_states=obs_states)
            sim.reset(depth_m=12.0, yaw_rad=0.0)
            sim.soc = 0.25
            sim.pack_v = sim.v_nom * 0.94
            sim.v_current_ned = np.array([0.0, 0.93, 0.0])  # 1.8 kt cross-current

            dt = 0.02
            min_v = 999.0
            max_roll = 0.0
            max_u = 0.0
            for k in range(int(30.0 / dt)):
                if k == int(2.0 / dt):
                    sim.thruster_health[0] = 0.0  # Kill T1_UR mid-emergency!
                # Emergency surface climb at 65% surge + nose-up pitch
                w_cmd = sim.compute_autopilot_wrench(mode="STABILIZE", surge_cmd=0.65, pitch_cmd=0.55, target_yaw_rad=0.0, dt=dt)
                sim.step(sim.allocate_wrench(w_cmd), dt)
                rl, _, _ = _quat_to_euler(sim.quat)
                max_roll = max(max_roll, abs(math.degrees(rl)))
                min_v = min(min_v, float(sim.pack_v))
                max_u = max(max_u, float(sim.nu[0]))
                if sim.pos[2] <= 0.6 and k > int(6.0 / dt):
                    break

            surfaced = bool(sim.pos[2] <= 1.5)
            no_brownout = bool(min_v >= 35.0)
            upright = bool(max_roll <= 65.0)
            ok_emg = surfaced and no_brownout and upright
            st_rov = Status.PASS if ok_emg else (Status.WARN if (surfaced and no_brownout) else Status.FAIL)
            scenarios.append({
                "name": "ROV Compound Fault (T1-Out+1.8kt+25%SoC)",
                "margin": 1.0 if ok_emg else -1.0,
                "status": st_rov.value,
                "detail": f"End depth={sim.pos[2]:.1f}m, minV={min_v:.1f}V, maxRoll={max_roll:.0f}°, peak u={max_u:.2f} m/s",
            })
            metrics.append(Metric("Stress ROV Compound Fault Recovery", "PASS" if ok_emg else "FAIL", "", f"z={sim.pos[2]:.1f}m, Vmin={min_v:.1f}V", 1.0 if ok_emg else -1.0, st_rov))
            if st_rov != Status.PASS:
                culprits.append(
                    Culprit(
                        "Stress_ROV_Compound_Emergency",
                        f"Under +25% drag + 1.8kt current + 25% SoC + T1-out at 12m: ended at z={sim.pos[2]:.1f}m, minV={min_v:.1f}V, maxRoll={max_roll:.1f}°!",
                        st_rov,
                        suggested_fix="Verify BG righting margin, N-1 torque allocation, and low-SoC surge current cap.",
                    )
                )

    if not scenarios:
        return []

    # Render Adversarial Stress-Test Survival Dashboard PNG
    out_dir.mkdir(parents=True, exist_ok=True)
    plot_path = out_dir / "adversarial_stress_suite.png"
    fig, ax = plt.subplots(figsize=(11.2, max(3.6, 0.58 * len(scenarios) + 1.3)), dpi=140)
    fig.patch.set_facecolor("#121212")
    ax.set_facecolor("#1a1a1a")
    for sp in ax.spines.values():
        sp.set_color("#333333")
    ax.tick_params(colors="#b8b8b8", labelsize=8.4)

    col_map = {"PASS": "#4ec968", "WARN": "#e5b53a", "MARGINAL": "#e5b53a", "FAIL": "#f15b5b"}
    yy = np.arange(len(scenarios))
    cols = [col_map.get(s["status"], "#989898") for s in scenarios]
    ax.barh(yy, [1.0] * len(scenarios), color=cols, alpha=0.88, height=0.60)
    ax.set_yticks(yy)
    ax.set_yticklabels([s["name"] for s in scenarios], fontweight="bold", color="#e6e6e6")
    ax.invert_yaxis()
    ax.set_xlim(0, 1.02)
    ax.set_xticks([])
    for i, s in enumerate(scenarios):
        ax.text(0.02, i, f"{s['status']}  |  {s['detail'][:88]}", va="center", color="#121212", fontsize=8.0, fontweight="bold")
    ax.set_title("Adversarial Off-Nominal Holdout Stress Suite (Immutable Perturbations)", color="#f26c1d", fontsize=10.2, fontweight="bold")
    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    n_pass = sum(1 for s in scenarios if s["status"] == "PASS")
    n_fail = sum(1 for s in scenarios if s["status"] == "FAIL")
    has_warn = any(s["status"] in ("WARN", "MARGINAL") for s in scenarios)
    status = Status.FAIL if n_fail > 0 else (Status.WARN if has_warn else Status.PASS)

    return [
        GradeCard(
            check_id="sys.adversarial_stress_suite",
            title="Adversarial Off-Nominal Stress-Test Holdout Suite",
            discipline="dynamics",
            tier=Tier.T2_HEAVY_SIM,
            status=status,
            summary=f"Survived {n_pass}/{len(scenarios)} stacked off-nominal stress scenarios ({n_fail} FAIL, {len(scenarios) - n_pass - n_fail} WARN).",
            solver="env.stress_holdout",
            margin=min((float(s["margin"]) for s in scenarios), default=0.0),
            confidence_note="Immutable perturbations (+10°C thermal, 20% SoC 1.4x ESR, 115% depth/ovality, 1024x +15%σ tolerances, ROV compound fault).",
            metrics=metrics,
            culprits=culprits,
            artifacts=[ArtifactRef("Adversarial Stress-Test Survival Dashboard", str(plot_path), "image")],
            raw={"scenarios": scenarios},
        )
    ]
