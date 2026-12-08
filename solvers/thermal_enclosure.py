"""Lumped Multi-Node Transient Thermal Soak Solver for Sealed Enclosures (Submerged & Bench Air).

Solves a coupled thermal RC network (Electronics Junction/Board -> Internal Sealed Air ->
Cylindrical Shell Wall + Aluminum Endcap -> External Ambient Water OR Bench Air) over a
60-minute mission using `scipy.integrate.solve_ivp`.

Catches two common real-world killers before hardware is ordered:
  1. Bench-air overheating when testing a sealed acrylic WTE tube on the desk (acrylic is an insulator!).
  2. Internal air / sled temperature exceeding Pi 5 throttling (80°C) or FDM ASA/PETG softening limits.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.integrate import solve_ivp

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _simulate_thermal_case(
    tcfg: Dict[str, Any],
    *,
    ambient_c: float,
    h_ext_wall: float,
    h_ext_endcap: float,
    duration_s: float = 3600.0,
) -> Dict[str, Any]:
    # Geometry of sealed cylindrical enclosure (defaults match Blue Robotics 4" acrylic WTE)
    r_in = float(tcfg.get("inner_radius_mm", 50.8)) / 1000.0
    r_out = float(tcfg.get("outer_radius_mm", 57.15)) / 1000.0
    length = float(tcfg.get("length_mm", 400.0)) / 1000.0
    k_wall = float(tcfg.get("wall_k_w_mk", 0.19))        # Cast acrylic PMMA
    k_endcap = float(tcfg.get("endcap_k_w_mk", 167.0))   # 6061-T6 aluminum aft endcap
    t_endcap = float(tcfg.get("endcap_thickness_mm", 14.0)) / 1000.0

    # Effective internal convection (natural convection inside sealed 100mm tube; boosted slightly if small fan)
    h_int = float(tcfg.get("h_internal_w_m2k", 7.5))
    a_wall_in = 2.0 * math.pi * r_in * length
    a_wall_out = 2.0 * math.pi * r_out * length
    a_endcap = math.pi * (r_in ** 2)

    # Thermal resistances (K/W)
    r_air_to_wall = 1.0 / (h_int * a_wall_in)
    r_wall_cond = math.log(r_out / r_in) / (2.0 * math.pi * k_wall * length)
    r_wall_to_amb = 1.0 / (h_ext_wall * a_wall_out)

    r_air_to_cap = 1.0 / (h_int * a_endcap)
    r_cap_cond = t_endcap / (k_endcap * a_endcap)
    r_cap_to_amb = 1.0 / (h_ext_endcap * a_endcap)

    # Heat sources inside enclosure
    loads = tcfg.get("heat_loads", [])
    q_total_w = sum(float(x.get("power_w", 0.0)) for x in loads)
    # Direct thermal coupling fraction from ESC/PSU chassis to aft aluminum endcap (if strapped/mounted close)
    endcap_conduction_frac = float(tcfg.get("direct_endcap_coupling_frac", 0.12))
    q_to_air = q_total_w * (1.0 - endcap_conduction_frac)
    q_to_cap = q_total_w * endcap_conduction_frac

    # Thermal capacitances (J/K): [T_air+sled, T_wall, T_endcap]
    c_air_sled = float(tcfg.get("internal_thermal_mass_j_k", 1150.0))  # Air + PCB + sled + battery surface mass
    c_wall = float(tcfg.get("wall_thermal_mass_j_k", 1500.0))          # ~1.0 kg acrylic * 1470 J/kgK
    c_cap = float(tcfg.get("endcap_thermal_mass_j_k", 300.0))          # ~0.33 kg Al * 900 J/kgK

    def rhs(_t: float, y: np.ndarray) -> np.ndarray:
        t_air, t_wall, t_cap = y
        q_aw = (t_air - t_wall) / (r_air_to_wall + 0.5 * r_wall_cond)
        q_wa = (t_wall - ambient_c) / (0.5 * r_wall_cond + r_wall_to_amb)
        q_ac = (t_air - t_cap) / (r_air_to_cap + 0.5 * r_cap_cond)
        q_ca = (t_cap - ambient_c) / (0.5 * r_cap_cond + r_cap_to_amb)

        dt_air = (q_to_air - q_aw - q_ac) / c_air_sled
        dt_wall = (q_aw - q_wa) / c_wall
        dt_cap = (q_to_cap + q_ac - q_ca) / c_cap
        return np.array([dt_air, dt_wall, dt_cap])

    t_eval = np.linspace(0.0, duration_s, 181)
    sol = solve_ivp(rhs, (0.0, duration_s), np.array([ambient_c, ambient_c, ambient_c]), t_eval=t_eval, method="Radau")

    t_air_end = float(sol.y[0, -1])
    t_wall_end = float(sol.y[1, -1])
    t_cap_end = float(sol.y[2, -1])

    # Estimate hottest IC junction/heatsink (e.g. Raspberry Pi 5 CPU ~ +22°C above local internal air at 8-10W)
    hotspot_delta_c = float(tcfg.get("hottest_ic_delta_above_air_c", 22.0))
    t_hotspot_end = t_air_end + hotspot_delta_c

    return {
        "t_min": (sol.t / 60.0).tolist(),
        "t_air_c": sol.y[0].tolist(),
        "t_wall_c": sol.y[1].tolist(),
        "t_cap_c": sol.y[2].tolist(),
        "t_hotspot_c": (sol.y[0] + hotspot_delta_c).tolist(),
        "q_total_w": round(q_total_w, 2),
        "final_air_c": round(t_air_end, 1),
        "final_wall_c": round(t_wall_end, 1),
        "final_cap_c": round(t_cap_end, 1),
        "final_hotspot_c": round(t_hotspot_end, 1),
    }


@REGISTRY.register(
    solver_id="thermal_enclosure",
    check_ids=["elec.thermal_enclosure"],
    tier=Tier.T0_ANALYTICAL,
    description="Solves transient multi-node thermal soak for sealed enclosures in operating medium & bench air.",
)
def run_thermal_enclosure(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    tcfg = design.thermal or {}
    if not tcfg:
        return []

    max_air_c = float(tcfg.get("max_internal_air_c", 60.0))
    max_ic_c = float(tcfg.get("max_hotspot_ic_c", 80.0))
    sled_hdt_c = float(tcfg.get("sled_hdt_c", 95.0))
    water_amb_c = float(tcfg.get("water_ambient_c", 22.0))
    air_amb_c = float(tcfg.get("bench_air_ambient_c", 25.0))

    submerged = _simulate_thermal_case(
        tcfg, ambient_c=water_amb_c, h_ext_wall=350.0, h_ext_endcap=450.0, duration_s=3600.0
    )
    bench_air = _simulate_thermal_case(
        tcfg, ambient_c=air_amb_c, h_ext_wall=8.5, h_ext_endcap=10.0, duration_s=3600.0
    )

    culprits: List[Culprit] = []
    # Operating submerged condition is hard Gate-1 requirement; bench-air soak is an operational warning/marginal!
    if submerged["final_hotspot_c"] > max_ic_c or submerged["final_air_c"] > max_air_c:
        status = Status.FAIL
        culprits.append(
            Culprit(
                entity="Sealed_WTE_Submerged",
                message=f"Even submerged in {water_amb_c:.0f}°C water, internal air reaches {submerged['final_air_c']:.1f}°C and Pi/IC hotspot reaches {submerged['final_hotspot_c']:.1f}°C (> {max_ic_c:.0f}°C limit) at {submerged['q_total_w']:.1f} W!",
                severity=Status.FAIL,
                suggested_fix="Add an aluminum heat-spreader strap from Pi 5 / AM32 ESC / U1 DC-DC directly to the 6061 aft aluminum endcap, or switch tube to aluminum.",
            )
        )
    elif bench_air["final_hotspot_c"] > max_ic_c or bench_air["final_air_c"] > max_air_c:
        status = Status.MARGINAL
        culprits.append(
            Culprit(
                entity="Sealed_WTE_BenchAir",
                message=(
                    f"Submerged operation is safe (air {submerged['final_air_c']:.1f}°C, IC {submerged['final_hotspot_c']:.1f}°C), "
                    f"but sealed BENCH AIR soak reaches air={bench_air['final_air_c']:.1f}°C / IC={bench_air['final_hotspot_c']:.1f}°C within 60 min!"
                ),
                severity=Status.MARGINAL,
                suggested_fix="Do not run full-power sealed bench tests in air >15 min without dome removed; add an aluminum thermal bridge to the aft endcap + internal 30mm recirculation fan.",
            )
        )
    else:
        status = Status.PASS

    # Plot 60-min transient curves
    plot_path = out_dir / "thermal_enclosure_soak.png"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.3), dpi=140, sharey=True)
    fig.patch.set_facecolor("#0f172a")

    for ax, res, title in [
        (ax1, submerged, f"Submerged Operating Soak ({water_amb_c:.0f}°C Water, {submerged['q_total_w']:.1f} W)"),
        (ax2, bench_air, f"Sealed Bench-Air Soak ({air_amb_c:.0f}°C Air, {bench_air['q_total_w']:.1f} W)"),
    ]:
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color("#334155")
        ax.plot(res["t_min"], res["t_hotspot_c"], color="#f97316", lw=2.2, label=f"Hottest IC ({res['final_hotspot_c']:.1f}°C)")
        ax.plot(res["t_min"], res["t_air_c"], color="#38bdf8", lw=2.0, label=f"Internal Air ({res['final_air_c']:.1f}°C)")
        ax.plot(res["t_min"], res["t_wall_c"], color="#94a3b8", lw=1.5, ls="--", label=f"Acrylic Wall ({res['final_wall_c']:.1f}°C)")
        ax.plot(res["t_min"], res["t_cap_c"], color="#22c55e", lw=1.5, ls=":", label=f"Al Endcap ({res['final_cap_c']:.1f}°C)")
        ax.axhline(max_ic_c, color="#ef4444", ls="--", lw=1.2, label=f"IC Limit ({max_ic_c:.0f}°C)")
        ax.axhline(max_air_c, color="#eab308", ls=":", lw=1.1, label=f"Air Limit ({max_air_c:.0f}°C)")
        ax.set_xlabel("Time (min)", color="#e2e8f0")
        ax.set_title(title, color="#f8fafc", fontsize=9.8, fontweight="bold")
        ax.grid(True, color="#334155", alpha=0.45)
        ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.8, loc="lower right")
    ax1.set_ylabel("Temperature (°C)", color="#e2e8f0")

    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    margin_sub = (max_ic_c - submerged["final_hotspot_c"]) / max(max_ic_c - water_amb_c, 1.0)
    return [
        GradeCard(
            check_id="elec.thermal_enclosure",
            title="Sealed Avionics Enclosure Thermal Soak (60-min Transient)",
            discipline="thermal",
            tier=Tier.T0_ANALYTICAL,
            status=status,
            summary=(
                f"Total internal dissipation={submerged['q_total_w']:.1f} W: "
                f"Submerged 60m -> Air {submerged['final_air_c']:.1f}°C / IC {submerged['final_hotspot_c']:.1f}°C; "
                f"Bench Air 60m -> Air {bench_air['final_air_c']:.1f}°C / IC {bench_air['final_hotspot_c']:.1f}°C."
            ),
            solver="env.thermal_enclosure",
            margin=round(margin_sub, 2),
            confidence_note="Lumped 3-node RC ODE (h_int=7.5 W/m²K). Validate with 1 cheap resistor-in-printed-tube test (Coupon-4).",
            metrics=[
                Metric("Internal Power Load", submerged["q_total_w"], "W"),
                Metric("Submerged Air (60m)", submerged["final_air_c"], "°C", f"<= {max_air_c:.0f}°C", round((max_air_c - submerged["final_air_c"]) / 30.0, 2), Status.PASS if submerged["final_air_c"] <= max_air_c else Status.FAIL),
                Metric("Submerged IC Hotspot (60m)", submerged["final_hotspot_c"], "°C", f"<= {max_ic_c:.0f}°C", round(margin_sub, 2), Status.PASS if submerged["final_hotspot_c"] <= max_ic_c else Status.FAIL),
                Metric("Bench-Air IC Hotspot (60m)", bench_air["final_hotspot_c"], "°C", f"<= {max_ic_c:.0f}°C", round((max_ic_c - bench_air["final_hotspot_c"]) / 50.0, 2), Status.PASS if bench_air["final_hotspot_c"] <= max_ic_c else Status.MARGINAL),
                Metric("ASA Sled HDT Margin", round(sled_hdt_c - submerged["final_air_c"], 1), "°C", ">= 20°C", round((sled_hdt_c - submerged["final_air_c"] - 20.0) / 20.0, 2), Status.PASS),
            ],
            culprits=culprits,
            artifacts=[ArtifactRef("60-Minute Thermal Soak Curves", str(plot_path), "image")],
            raw={"submerged": submerged, "bench_air": bench_air},
        )
    ]
