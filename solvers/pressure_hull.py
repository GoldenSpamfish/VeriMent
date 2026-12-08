"""External Hydrostatic Pressure Hull Buckling, Hoop Stress & Pour-Foam Crush Solver.

Implements:
  - Lamé thick-wall compressive hoop stress in cylindrical pressure housings
  - Timoshenko / Windenburg-Trilling elastic lobar buckling (minimized over circumferential mode n >= 2)
  - Zoelly spherical dome external buckling with NASA SP-8032 real-world imperfection knockdown (0.25)
  - Marine pour-foam hydrostatic compressive crush check
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _von_mises_buckling_cyl_mpa(e_mpa: float, nu: float, r_mean: float, t: float, length: float) -> tuple[float, int]:
    """Full von Mises / Timoshenko simply-supported cylindrical shell external pressure buckling (MPa)."""
    best_p = 1e12
    best_n = 2
    lam = math.pi * r_mean / length
    for n in range(2, 16):
        n2 = float(n * n)
        lam2 = lam * lam
        term1 = (t / r_mean) * (lam2 * lam2) / ((n2 - 1.0 + 0.5 * lam2) * ((n2 + lam2) ** 2))
        term2 = ((t / r_mean) ** 3) / (12.0 * (1.0 - nu * nu)) * (
            ((n2 + lam2) ** 2 - 2.0 * n2 + 1.0) / (n2 - 1.0 + 0.5 * lam2)
        )
        p_cr = e_mpa * (term1 + term2)
        if p_cr < best_p:
            best_p = p_cr
            best_n = n
    return best_p, best_n


@REGISTRY.register(
    solver_id="pressure_hull",
    check_ids=["rov.pressure_hull_buckling"],
    tier=Tier.T0_ANALYTICAL,
    description="Checks cylindrical hull elastic buckling, Lamé hoop stress, dome buckling, and foam crush depth.",
)
def run_pressure_hull(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    fl = design.fluids or {}
    hcfg = fl.get("pressure_hull")
    if not hcfg:
        return []

    rho_water = float(fl.get("water_density_kg_m3", 1025.0))
    g = 9.80665
    target_depth_m = float(design.requirements.get("target_depth_m", 40.0))
    req_sf = float(design.requirements.get("min_hull_depth_sf", 2.0))
    p_op_mpa = (rho_water * g * target_depth_m) / 1e6

    # Cylinder parameters
    od_mm = float(hcfg.get("tube_od_mm", 114.3))
    id_mm = float(hcfg.get("tube_id_mm", 101.6))
    l_mm = float(hcfg.get("unsupported_length_mm", 400.0))
    e_mpa = float(hcfg.get("E_MPa", 3100.0))
    nu = float(hcfg.get("nu", 0.37))
    sigma_y_mpa = float(hcfg.get("compressive_yield_MPa", 90.0))
    knockdown_cyl = float(hcfg.get("cyl_knockdown", 0.75))  # Out-of-roundness & creep knockdown

    ro = 0.5 * od_mm
    ri = 0.5 * id_mm
    t = ro - ri
    rm = 0.5 * (ro + ri)

    p_buck_ideal_mpa, mode_n = _von_mises_buckling_cyl_mpa(e_mpa, nu, rm, t, l_mm)
    p_buck_design_mpa = p_buck_ideal_mpa * knockdown_cyl
    depth_buck_m = (p_buck_design_mpa * 1e6) / (rho_water * g)

    # Lamé inner-wall compressive hoop stress at operating depth
    k_lame = (2.0 * ro * ro) / (ro * ro - ri * ri)
    hoop_op_mpa = p_op_mpa * k_lame
    p_yield_mpa = sigma_y_mpa / k_lame
    depth_yield_m = (p_yield_mpa * 1e6) / (rho_water * g)

    # Hemispherical dome (Zoelly buckling with NASA SP-8032 knockdown 0.25)
    # Supports hybrid hulls (e.g. 6061-T6 aluminum tube + cast acrylic dome) via optional dome_E_MPa / dome_nu.
    dome_r_mm = float(hcfg.get("dome_outer_radius_mm", 57.15))
    dome_t_mm = float(hcfg.get("dome_thickness_mm", 4.75))
    dome_e_mpa = float(hcfg.get("dome_E_MPa", e_mpa))
    dome_nu = float(hcfg.get("dome_nu", nu))
    p_dome_zoelly = (2.0 * dome_e_mpa / math.sqrt(3.0 * (1.0 - dome_nu * dome_nu))) * ((dome_t_mm / dome_r_mm) ** 2)
    p_dome_design_mpa = p_dome_zoelly * 0.25
    depth_dome_m = (p_dome_design_mpa * 1e6) / (rho_water * g)

    # Marine pour foam compressive rating
    foam_crush_mpa = float(hcfg.get("foam_compressive_MPa", 2.2)) * 0.50  # 50% long-term hydrostatic safety derate
    depth_foam_m = (foam_crush_mpa * 1e6) / (rho_water * g)

    limits = {
        f"Tube Elastic Buckling (n={mode_n})": depth_buck_m,
        "Tube Compressive Yield": depth_yield_m,
        "Dome Knockdown Buckling": depth_dome_m,
        "12 lb/ft³ Pour-Foam Crush": depth_foam_m,
    }
    governing_name = min(limits, key=limits.get)
    governing_depth_m = limits[governing_name]
    sf_depth = governing_depth_m / max(target_depth_m, 1e-6)

    culprits: List[Culprit] = []
    if sf_depth < req_sf:
        status = Status.FAIL
        culprits.append(
            Culprit(
                entity=governing_name,
                message=f"Governing collapse depth {governing_depth_m:.1f} m gives SF={sf_depth:.2f}x at {target_depth_m:.0f} m target (< {req_sf:.1f}x required).",
                severity=Status.FAIL,
                suggested_fix="Increase acrylic tube wall thickness, add internal stiffening rings, or switch to 6061 aluminum WTE tube.",
            )
        )
    elif sf_depth < req_sf * 1.25:
        status = Status.MARGINAL
    else:
        status = Status.PASS

    # Bar chart of collapse depth vs target depth
    plot_path = out_dir / "pressure_hull_margins.png"
    fig, ax = plt.subplots(figsize=(8.6, 3.8), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    ax.set_facecolor("#1e293b")
    ax.tick_params(colors="#cbd5e1", labelsize=8.5)
    for sp in ax.spines.values():
        sp.set_color("#334155")

    labels = list(limits.keys())
    vals = [limits[k] for k in labels]
    y = np.arange(len(labels))
    cols = ["#ef4444" if v < target_depth_m * req_sf else "#22c55e" for v in vals]
    ax.barh(y, vals, color=cols, alpha=0.9)
    ax.axvline(target_depth_m, color="#38bdf8", ls="--", lw=1.6, label=f"Target Depth ({target_depth_m:.0f} m)")
    ax.axvline(target_depth_m * req_sf, color="#f59e0b", ls="--", lw=1.6, label=f"{req_sf:.1f}x Required Limit ({target_depth_m*req_sf:.0f} m)")
    ax.set_yticks(y)
    ax.set_yticklabels(labels)
    ax.invert_yaxis()
    ax.set_xlabel("Predicted Design Collapse / Crush Depth (m seawater)", color="#e2e8f0")
    ax.set_title("Subsea Pressure Hull & Buoyancy Foam Depth Margins", color="#f8fafc", fontsize=10, fontweight="bold")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)
    for i, v in enumerate(vals):
        ax.text(v + 3.0, i, f"{v:.0f} m ({v/target_depth_m:.1f}x)", va="center", color="#f1f5f9", fontsize=8.5)

    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    return [
        GradeCard(
            check_id="rov.pressure_hull_buckling",
            title="Pressure Hull External Buckling, Hoop Stress & Foam Crush",
            discipline="structure",
            tier=Tier.T0_ANALYTICAL,
            status=status,
            summary=(
                f"Governing mode: {governing_name} @ {governing_depth_m:.1f} m "
                f"(SF={sf_depth:.2f}x at {target_depth_m:.0f} m target; hoop stress={hoop_op_mpa:.2f} MPa)."
            ),
            solver="env.pressure_hull",
            margin=round(sf_depth - req_sf, 2),
            confidence_note="Von Mises/Timoshenko shell buckling with 0.75 imperfection knockdown; dome with NASA SP-8032 0.25 knockdown.",
            metrics=[
                Metric("Target Operating Depth", target_depth_m, "m"),
                Metric("Governing Collapse Depth", round(governing_depth_m, 1), "m", f">= {target_depth_m*req_sf:.0f} m", round(sf_depth - req_sf, 2), status),
                Metric("Depth Safety Factor", round(sf_depth, 2), "x", f">= {req_sf:.1f}x", round(sf_depth - req_sf, 2), status),
                Metric("Tube Buckling Depth", round(depth_buck_m, 1), "m", f"n={mode_n} lobes"),
                Metric("Op. Hoop Stress (Lamé)", round(hoop_op_mpa, 2), "MPa", f"<= {sigma_y_mpa/req_sf:.1f} MPa"),
                Metric("Foam Crush Depth (50% derate)", round(depth_foam_m, 1), "m"),
            ],
            culprits=culprits,
            artifacts=[ArtifactRef("Pressure Hull Depth Margin Chart", str(plot_path), "image")],
            raw={"limits_m": limits, "sf_depth": sf_depth},
        )
    ]
