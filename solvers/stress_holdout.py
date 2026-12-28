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
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.harness_power import run_harness_power
from solvers.pressure_hull import run_pressure_hull
from solvers.thermal_enclosure import _infer_thermal_medium, _simulate_thermal_case
from solvers.tolerance_sim import (
    _eval_bolt_pattern_interface,
    _eval_compliant_pad_preload_interface,
    _eval_cylindrical_slide_interface,
)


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


def _clone_design(design: DesignIR, *, deepcopy_sections: Optional[set[str]] = None) -> DesignIR:
    def _sec(name: str, val: Any) -> Any:
        if deepcopy_sections is None or name in deepcopy_sections:
            return copy.deepcopy(val)
        return val

    return DesignIR(
        project_id=design.project_id,
        name=design.name,
        domain=design.domain,
        version=design.version,
        manifest_path=design.manifest_path,
        project_root=design.project_root,
        description=design.description,
        requirements=_sec("requirements", design.requirements),
        mechanical=_sec("mechanical", design.mechanical),
        electronics=_sec("electronics", design.electronics),
        software=_sec("software", design.software),
        harness=_sec("harness", design.harness),
        thermal=_sec("thermal", design.thermal),
        fluids=_sec("fluids", design.fluids),
        tolerance=_sec("tolerance", design.tolerance),
        bom_staging=_sec("bom_staging", design.bom_staging),
        visuals=_sec("visuals", design.visuals),
        raw=_sec("raw", design.raw),
    )


@REGISTRY.register(
    solver_id="adversarial_stress_suite",
    check_ids=["sys.adversarial_stress_suite"],
    tier=Tier.T2_HEAVY_SIM,
    description="Runs stacked off-nominal stress tests (hot thermal, aged 20% SoC brownout, 115% pressure vessel, 1024-sample lot-drift tolerance, and optional project fault plugins).",
)
def run_adversarial_stress_suite(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    scenarios: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    metrics: List[Metric] = []

    with tempfile.TemporaryDirectory(prefix="ag_stress_") as tmp:
        tmp_dir = Path(tmp)

        # ------------------------------------------------------------------
        # Stress 1: Hot-Day + Fouled Thermal Soak (Medium-Aware + Conduction Bridges!)
        # ------------------------------------------------------------------
        if design.thermal:
            tcfg = copy.deepcopy(design.thermal)
            op_is_liquid, med_label, h_wall_nom, h_cap_nom = _infer_thermal_medium(tcfg, domain=design.domain)
            t_op_hot = (
                float(tcfg.get("water_ambient_c", 22.0)) + 10.0
                if op_is_liquid
                else float(tcfg.get("ambient_c", tcfg.get("bench_air_ambient_c", 25.0))) + 8.0
            )
            t_air_hot = float(tcfg.get("bench_air_ambient_c", tcfg.get("ambient_c", 25.0))) + 8.0
            tcfg["h_internal_w_m2k"] = float(tcfg.get("h_internal_w_m2k", 7.5)) * 0.75
            for hl in tcfg.get("heat_loads", []):
                hl["power_w"] = float(hl.get("power_w", 0.0)) * 1.20
            # Also scale conduction bridge powers by +20% so bridged MOSFETs/ESCs are stressed honestly!
            for br in tcfg.get("conduction_bridges") or []:
                if isinstance(br, dict) and br.get("power_w") is not None:
                    br["power_w"] = float(br["power_w"]) * 1.20
            tcfg["hottest_ic_delta_above_air_c"] = float(tcfg.get("hottest_ic_delta_above_air_c", 22.0)) * 1.15
            sled_hdt = float(tcfg.get("sled_hdt_c", 95.0))
            max_ic_nom = float(tcfg.get("max_hotspot_ic_c", 80.0))
            max_air_nom = float(tcfg.get("max_internal_air_c", 60.0))

            # Fouled nominal external HTCs (20% degradation; NEVER dunks air enclosures in 400 W/m^2K water!)
            h_wall_fouled = h_wall_nom * 0.80
            h_cap_fouled = h_cap_nom * 0.80
            res_sub = _simulate_thermal_case(
                tcfg,
                ambient_c=t_op_hot,
                h_ext_wall=h_wall_fouled,
                h_ext_endcap=h_cap_fouled,
                duration_s=3600.0,
                is_liquid=op_is_liquid,
            )
            res_bench = (
                _simulate_thermal_case(
                    tcfg,
                    ambient_c=t_air_hot,
                    h_ext_wall=float(tcfg.get("h_ext_wall_air_w_m2k", 8.0)) * 0.80,
                    h_ext_endcap=float(tcfg.get("h_ext_endcap_air_w_m2k", 10.0)) * 0.80,
                    duration_s=900.0,
                    is_liquid=False,
                )
                if op_is_liquid
                else res_sub
            )
            t_sub_air = float(res_sub["final_air_c"])
            t_worst_br = float(res_sub["worst_bridge_c"]) if res_sub.get("worst_bridge_c") is not None else 0.0
            t_sub_ic = max(float(res_sub["final_hotspot_c"]), t_worst_br)
            t_bench_air = float(res_bench["final_air_c"])

            # Honor project IC limit & per-bridge limits under off-nominal stress (+10C survival allowance max)
            ic_limit = min(92.0, max_ic_nom + 12.0)
            sled_limit = min(sled_hdt - 10.0, max_air_nom + 12.0)
            bridge_fail = any(
                float(b["final_temp_c"]) > (float(b["max_temp_c"]) + 10.0)
                for b in res_sub.get("bridges", [])
            )
            bridge_margins = [
                ((float(b["max_temp_c"]) + 10.0) - float(b["final_temp_c"])) / 20.0
                for b in res_sub.get("bridges", [])
            ]
            margin_th = min(
                [(ic_limit - t_sub_ic) / 20.0, (sled_limit - t_sub_air) / 20.0] + bridge_margins
            )
            st_th = (
                Status.FAIL
                if (t_sub_ic > ic_limit or t_sub_air > sled_limit or bridge_fail)
                else (Status.WARN if (t_sub_ic > max_ic_nom or t_bench_air > sled_limit) else Status.PASS)
            )
            scenarios.append({
                "name": f"Hot Thermal ({med_label}, +20% W)",
                "margin": round(margin_th, 2),
                "status": st_th.value,
                "detail": (
                    f"{med_label} Air={t_sub_air:.1f}°C, IC={t_sub_ic:.1f}°C (lim {ic_limit:.0f}°C)"
                    + (f" | 15m Bench={t_bench_air:.1f}°C" if op_is_liquid else "")
                ),
            })
            metrics.append(Metric("Stress Thermal (Hot IC / Air)", f"{t_sub_ic:.1f} / {t_sub_air:.1f}", "°C", f"IC<{ic_limit:.0f}, Air<{sled_limit:.0f}", round(margin_th, 2), st_th))
            if st_th != Status.PASS:
                culprits.append(
                    Culprit(
                        "Stress_Hot_Thermal",
                        f"Under hot ambient + 20% fouled HTC + 20% heat load ({med_label}), hotspot IC hits {t_sub_ic:.1f}°C (lim {ic_limit:.0f}°C, air={t_sub_air:.1f}°C).",
                        st_th,
                        suggested_fix="Improve direct power-stage conduction bridge to metallic hull/heatsink or increase cooling area.",
                    )
                )

        # ------------------------------------------------------------------
        # Stress 2: Aged Cold Battery (20% SoC, 1.4x ESR) + 80°C Copper + 115% Current
        #           (NO fuse-trip clamping and NO UVLO min_load_v relaxation!)
        # ------------------------------------------------------------------
        if design.harness and design.harness.get("branches"):
            d_har = _clone_design(design, deepcopy_sections={"harness"})
            d_har._skip_plots = True  # type: ignore[attr-defined]
            d_har.harness["_skip_plots"] = True
            d_har.harness["copper_temp_c"] = 80.0
            d_har.harness["pack_internal_resistance_ohm"] = float(d_har.harness.get("pack_internal_resistance_ohm", 0.036)) * 1.40
            for br in d_har.harness["branches"]:
                if float(br.get("nominal_v", 0.0)) > 20.0:
                    # 20% SoC resting pack voltage (~3.45 V/cell = 0.93 * 3.7 V nominal)
                    br["nominal_v"] = round(float(br["nominal_v"]) * 0.93, 2)
                br["peak_a"] = round(float(br.get("peak_a", 0.0)) * 1.15, 2)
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
                metrics.append(Metric("Stress Harness (20% SoC / 1.4x ESR)", st_h.value, "", "No brownout/trip", round(m_val, 2), st_h))
                if st_h != Status.PASS:
                    culprits.append(
                        Culprit(
                            "Stress_Cold_Aged_Brownout",
                            f"Under 20% SoC + 1.4x aged ESR + 80°C copper + 15% surge: {v_fails[0].message if v_fails else hc.summary}",
                            st_h,
                            suggested_fix="Increase wire gauge, shorten high-current stubs, upsize fuse coordination margin, or set low-SoC ESC current derating.",
                        )
                    )

        # ------------------------------------------------------------------
        # Stress 3: Pressure Hull 115% Overshoot Depth + 0.85x Ovality + 0.95x Thin Wall
        # ------------------------------------------------------------------
        if design.fluids and design.fluids.get("pressure_hull"):
            d_ph = _clone_design(design, deepcopy_sections={"requirements", "fluids"})
            d_ph._skip_plots = True  # type: ignore[attr-defined]
            d_ph.fluids["pressure_hull"]["_skip_plots"] = True
            target_d = float(d_ph.requirements.get("target_depth_m", 40.0))
            req_sf_nom = float(design.requirements.get("min_hull_depth_sf", 2.0))
            stress_sf_floor = max(1.50, round(0.75 * req_sf_nom, 2))
            d_ph.requirements["target_depth_m"] = target_d * 1.15
            d_ph.requirements["min_hull_depth_sf"] = stress_sf_floor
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
                sf_st = float(pc.raw.get("sf_depth", float(pc.margin or 0.0) + stress_sf_floor)) if pc.raw else (float(pc.margin or 0.0) + stress_sf_floor)
                st_ph = Status.FAIL if sf_st < stress_sf_floor else (Status.WARN if sf_st < req_sf_nom else Status.PASS)
                scenarios.append({
                    "name": "Pressure Hull (115% Depth / Ovality)",
                    "margin": round(sf_st - stress_sf_floor, 2),
                    "status": st_ph.value,
                    "detail": f"Worst-case collapse SF = {sf_st:.2f}x @ {target_d*1.15:.0f}m (req >= {stress_sf_floor:.2f}x)",
                })
                metrics.append(Metric("Stress Pressure Hull SF (@115% Depth)", round(sf_st, 2), "x", f">= {stress_sf_floor:.2f}x", round(sf_st - stress_sf_floor, 2), st_ph))
                if st_ph != Status.PASS:
                    culprits.append(
                        Culprit(
                            "Stress_Pressure_Hull",
                            f"At 115% depth ({target_d*1.15:.0f}m) + 15% extra ovality knockdown + 5% thin wall, collapse SF drops to {sf_st:.2f}x (< {stress_sf_floor:.2f}x floor)!",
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
        # Stress 5: Optional Project-Local Compounding Fault Stress Hook
        #           Explicitly load project.solver_plugins so standalone --check discovers hooks!
        # ------------------------------------------------------------------
        import sys as _sys

        allowed_plugin_files: set[Path] = set()
        if getattr(design, "solver_plugins", None):
            for rel in design.solver_plugins:
                try:
                    fp = design.resolve_path(rel).resolve()
                    if fp.exists() and fp.is_file():
                        allowed_plugin_files.add(fp)
                except Exception:
                    continue
            try:
                REGISTRY.load_project_plugins(design)
            except Exception as exc:
                culprits.append(Culprit("Project_Stress_Plugin", f"Failed to load project solver_plugins: {exc}", Status.WARN))

        if allowed_plugin_files:
            for mod in list(_sys.modules.values()):
                if mod is None or not getattr(mod, "__name__", "").startswith("veriment_proj_plugin_") or not hasattr(mod, "run_project_stress_scenario"):
                    continue
                mod_file = getattr(mod, "__file__", None)
                if not mod_file:
                    continue
                try:
                    if Path(mod_file).resolve() not in allowed_plugin_files:
                        continue
                except Exception:
                    continue
                try:
                    extra = mod.run_project_stress_scenario(design, tmp_dir)
                    if isinstance(extra, dict):
                        if extra.get("scenario"):
                            scenarios.append(extra["scenario"])
                        if extra.get("metric"):
                            metrics.append(extra["metric"])
                        if extra.get("culprit"):
                            culprits.append(extra["culprit"])
                except Exception as exc:
                    culprits.append(Culprit("Project_Stress_Plugin", f"Project stress hook failed: {exc}", Status.WARN))

    if not scenarios:
        return []

    # Render true signed-margin horizontal bar chart styled via env_core.plot_style (SOL-34)
    artifacts: List[ArtifactRef] = []
    if not _should_skip_plots(design):
        out_dir.mkdir(parents=True, exist_ok=True)
        plot_path = out_dir / "adversarial_stress_suite.png"
        theme = "dark"
        pal = get_palette(theme)
        fig, ax = plt.subplots(figsize=(7.6, max(4.0, 0.62 * len(scenarios) + 1.8)), dpi=100)
        apply_veriment_plot_style(
            fig,
            ax,
            theme=theme,
            title="Adversarial Off-Nominal Holdout Stress Margins",
            xlabel="Normalized Stress Margin  (< 0 = Fail, >= 0 = Survives)",
            grid_axis="x",
            despine_top_right=True,
        )

        col_map = {"PASS": pal["tertiary"], "WARN": "#f2a93b", "MARGINAL": "#f2a93b", "FAIL": "#ef4444"}
        yy = np.arange(len(scenarios))
        margins = [float(s.get("margin", 0.0)) for s in scenarios]
        cols = [col_map.get(s["status"], pal["bar_muted"]) for s in scenarios]
        ax.barh(yy, margins, color=cols, alpha=0.92, height=0.56, edgecolor="none")
        ax.axvline(0.0, color=pal["limit"], ls="--", lw=1.3, label="Survival Limit (0.0)")
        ax.set_yticks(yy)
        ax.set_yticklabels([s["name"] for s in scenarios], fontsize=9.0, color=pal["fg"])
        ax.invert_yaxis()
        m_lo = min(min(margins, default=0.0) - 0.35, -0.5)
        m_hi = max(max(margins, default=0.0) + 0.55, 1.0)
        span_m = max(m_hi - m_lo, 1.0)
        ax.set_xlim(m_lo, m_hi + 0.25 * span_m)
        pad = 0.02 * span_m
        for i, (s, mv) in enumerate(zip(scenarios, margins)):
            x_txt = mv + pad if mv >= 0.0 else pad
            ax.text(x_txt, i, f"{s['status']} ({mv:+.2f})", va="center", ha="left", color=pal["fg"], fontsize=8.6, fontweight="bold")
        ax.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
        fig.tight_layout()
        fig.savefig(plot_path, dpi=100, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
        plt.close(fig)
        artifacts.append(ArtifactRef("Adversarial Stress-Test Survival Dashboard", str(plot_path), "image"))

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
            confidence_note="Immutable perturbations (+10°C thermal, 20% SoC 1.4x ESR, 115% pressure/ovality, 1024x +15%σ tolerances, plus optional project fault hooks).",
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw={"scenarios": scenarios},
        )
    ]
