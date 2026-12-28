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

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _von_mises_buckling_cyl_mpa(e_mpa: float, nu: float, r_mean: float, t: float, length: float) -> tuple[float, int]:
    """Full von Mises / Timoshenko simply-supported cylindrical shell external pressure buckling (MPa)."""
    if e_mpa <= 0.0 or r_mean <= 0.0 or t <= 0.0 or length <= 0.0 or not (-1.0 < nu < 0.5):
        raise ValueError("Invalid cylindrical shell geometry or elastic constants for buckling calculation.")
    best_p = float("inf")
    best_n = 2
    lam = math.pi * r_mean / length
    lam2 = lam * lam
    rising_streak = 0
    for n in range(2, 65):
        n2 = float(n * n)
        denom = n2 - 1.0 + 0.5 * lam2
        term1 = (t / r_mean) * (lam2 * lam2) / (denom * ((n2 + lam2) ** 2))
        term2 = ((t / r_mean) ** 3) / (12.0 * (1.0 - nu * nu)) * (
            ((n2 + lam2) ** 2 - 2.0 * n2 + 1.0) / denom
        )
        p_cr = e_mpa * (term1 + term2)
        if p_cr < best_p:
            best_p = p_cr
            best_n = n
            rising_streak = 0
        else:
            rising_streak += 1
            if n >= 20 and rising_streak >= 6:
                break
    return best_p, best_n


@REGISTRY.register(
    solver_id="pressure_hull",
    check_ids=["rov.pressure_hull_buckling"],
    tier=Tier.T0_ANALYTICAL,
    description="Checks cylindrical hull elastic buckling, Lamé hoop stress, dome buckling/yield, and optional foam crush depth.",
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

    # Cylinder parameters
    od_mm = float(hcfg.get("tube_od_mm", 114.3))
    id_mm = float(hcfg.get("tube_id_mm", 101.6))
    l_mm = float(hcfg.get("unsupported_length_mm", 400.0))
    e_mpa = float(hcfg.get("E_MPa", 3100.0))
    nu = float(hcfg.get("nu", 0.37))
    sigma_y_mpa = float(hcfg.get("compressive_yield_MPa", 90.0))
    knockdown_cyl = float(hcfg.get("cyl_knockdown", 0.75))  # Out-of-roundness & creep knockdown

    dome_r_mm = float(hcfg.get("dome_outer_radius_mm", 57.15))
    dome_t_mm = float(hcfg.get("dome_thickness_mm", 4.75))
    dome_e_mpa = float(hcfg.get("dome_E_MPa", e_mpa))
    dome_nu = float(hcfg.get("dome_nu", nu))
    dome_sigma_y_mpa = float(hcfg.get("dome_compressive_yield_MPa", sigma_y_mpa))

    # Guard invalid physical inputs before dividing
    invalid_reasons: List[str] = []
    if rho_water <= 0.0:
        invalid_reasons.append(f"water_density_kg_m3={rho_water} <= 0")
    if od_mm <= id_mm or id_mm <= 0.0:
        invalid_reasons.append(f"tube_od_mm ({od_mm}) must exceed tube_id_mm ({id_mm}) > 0")
    if l_mm <= 0.0:
        invalid_reasons.append(f"unsupported_length_mm={l_mm} <= 0")
    if e_mpa <= 0.0 or not (-1.0 < nu < 0.5):
        invalid_reasons.append(f"invalid tube E_MPa={e_mpa} or nu={nu}")
    if dome_t_mm <= 0.0 or dome_r_mm <= dome_t_mm:
        invalid_reasons.append(f"dome_outer_radius_mm ({dome_r_mm}) must exceed dome_thickness_mm ({dome_t_mm}) > 0")
    if dome_e_mpa <= 0.0 or not (-1.0 < dome_nu < 0.5):
        invalid_reasons.append(f"invalid dome E_MPa={dome_e_mpa} or nu={dome_nu}")
    if invalid_reasons:
        return [
            GradeCard(
                check_id="rov.pressure_hull_buckling",
                title="Pressure Hull External Buckling, Hoop Stress & Foam Crush",
                discipline="structure",
                tier=Tier.T0_ANALYTICAL,
                status=Status.FAIL,
                summary=f"Invalid pressure hull parameters: {'; '.join(invalid_reasons)}.",
                solver="env.pressure_hull",
                margin=-1.0,
                culprits=[
                    Culprit(
                        entity="fluids.pressure_hull",
                        message="; ".join(invalid_reasons),
                        severity=Status.FAIL,
                        suggested_fix="Provide physically positive tube OD > ID, unsupported_length_mm > 0, valid E/nu, and dome radius > thickness.",
                    )
                ],
            )
        ]

    safe_target_depth = max(target_depth_m, 1e-6)
    p_op_mpa = (rho_water * g * max(target_depth_m, 0.0)) / 1e6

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

    # Hemispherical dome: Zoelly buckling (mean radius rm = r_o - t/2, NASA SP-8032 knockdown 0.25)
    # + spherical shell compressive membrane yield (p_y = 2 * sigma_y * t / rm)
    dome_rm_mm = dome_r_mm - 0.5 * dome_t_mm
    p_dome_zoelly = (2.0 * dome_e_mpa / math.sqrt(3.0 * (1.0 - dome_nu * dome_nu))) * ((dome_t_mm / dome_rm_mm) ** 2)
    p_dome_design_mpa = p_dome_zoelly * 0.25
    depth_dome_m = (p_dome_design_mpa * 1e6) / (rho_water * g)

    p_dome_yield_mpa = (2.0 * dome_sigma_y_mpa * dome_t_mm) / dome_rm_mm
    depth_dome_yield_m = (p_dome_yield_mpa * 1e6) / (rho_water * g)

    limits: Dict[str, float] = {
        f"Tube Elastic Buckling (n={mode_n})": depth_buck_m,
        "Tube Compressive Yield": depth_yield_m,
        "Dome Knockdown Buckling": depth_dome_m,
        "Dome Compressive Yield": depth_dome_yield_m,
    }

    # Marine pour foam compressive rating ONLY when foam is actually declared on the vehicle
    depth_foam_m: float | None = None
    if "foam_compressive_MPa" in hcfg and hcfg["foam_compressive_MPa"] is not None:
        foam_crush_mpa = float(hcfg["foam_compressive_MPa"]) * 0.50  # 50% long-term hydrostatic safety derate
        depth_foam_m = (foam_crush_mpa * 1e6) / (rho_water * g)
        limits["Buoyancy Foam Crush (50% derate)"] = depth_foam_m

    governing_name = min(limits, key=limits.get)
    governing_depth_m = limits[governing_name]
    sf_depth = governing_depth_m / safe_target_depth

    culprits: List[Culprit] = []
    if sf_depth < req_sf:
        status = Status.FAIL
        culprits.append(
            Culprit(
                entity=governing_name,
                message=f"Governing collapse depth {governing_depth_m:.1f} m gives SF={sf_depth:.2f}x at {target_depth_m:.0f} m target (< {req_sf:.1f}x required).",
                severity=Status.FAIL,
                suggested_fix="Increase hull wall thickness, add internal stiffening rings, or switch to higher-modulus pressure vessel material.",
            )
        )
    elif sf_depth < req_sf * 1.25:
        status = Status.MARGINAL
    else:
        status = Status.PASS

    # Bar chart of collapse depth vs target depth (styled via env_core.plot_style)
    out_dir.mkdir(parents=True, exist_ok=True)
    plot_path = out_dir / "pressure_hull_margins.png"
    theme = str(hcfg.get("plot_theme", "dark"))
    pal = get_palette(theme)
    fig, ax = plt.subplots(figsize=(7.2, max(3.8, 0.55 * len(limits) + 1.6)), dpi=150)
    apply_veriment_plot_style(
        fig,
        ax,
        theme=theme,
        title="Pressure Hull Collapse & Yield Depth Margins",
        xlabel="Predicted Design Collapse / Yield Depth (m seawater)",
        grid_axis="x",
        despine_top_right=True,
    )

    labels = list(limits.keys())
    vals = [limits[k] for k in labels]
    y = np.arange(len(labels))
    cols = ["#e05252" if v < target_depth_m * req_sf else pal["tertiary"] for v in vals]
    ax.barh(y, vals, color=cols, height=0.58, alpha=0.92, edgecolor="none")
    ax.axvline(target_depth_m, color=pal["primary"], ls="--", lw=1.5, label=f"Target Depth ({target_depth_m:.0f} m)")
    ax.axvline(target_depth_m * req_sf, color="#f2a93b", ls="--", lw=1.5, label=f"{req_sf:.1f}x Required Limit ({target_depth_m*req_sf:.0f} m)")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9.0, color=pal["fg"])
    ax.invert_yaxis()
    xmax = max(vals + [target_depth_m * req_sf, 1.0]) * 1.28
    ax.set_xlim(0.0, xmax)
    ax.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
    pad = xmax * 0.02
    for i, v in enumerate(vals):
        ax.text(v + pad, i, f"{v:.0f} m ({v/safe_target_depth:.1f}x)", va="center", ha="left", color=pal["fg"], fontsize=8.5)

    fig.tight_layout()
    fig.savefig(plot_path, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig)

    metrics = [
        Metric("Target Operating Depth", target_depth_m, "m"),
        Metric("Governing Collapse Depth", round(governing_depth_m, 1), "m", f">= {target_depth_m*req_sf:.0f} m", round(sf_depth - req_sf, 2), status),
        Metric("Depth Safety Factor", round(sf_depth, 2), "x", f">= {req_sf:.1f}x", round(sf_depth - req_sf, 2), status),
        Metric("Tube Buckling Depth", round(depth_buck_m, 1), "m", f"n={mode_n} lobes"),
        Metric("Dome Buckling / Yield Depth", f"{depth_dome_m:.0f} / {depth_dome_yield_m:.0f}", "m"),
        Metric("Op. Hoop Stress (Lamé)", round(hoop_op_mpa, 2), "MPa", f"<= {sigma_y_mpa/max(req_sf, 1e-6):.1f} MPa"),
    ]
    if depth_foam_m is not None:
        metrics.append(Metric("Foam Crush Depth (50% derate)", round(depth_foam_m, 1), "m"))

    return [
        GradeCard(
            check_id="rov.pressure_hull_buckling",
            title="Pressure Hull External Buckling, Hoop Stress & Dome Yield",
            discipline="structure",
            tier=Tier.T0_ANALYTICAL,
            status=status,
            summary=(
                f"Governing mode: {governing_name} @ {governing_depth_m:.1f} m "
                f"(SF={sf_depth:.2f}x at {target_depth_m:.0f} m target; hoop stress={hoop_op_mpa:.2f} MPa)."
            ),
            solver="env.pressure_hull",
            margin=round(sf_depth - req_sf, 2),
            confidence_note="Von Mises/Timoshenko shell buckling (n=2..64) with imperfection knockdown; dome Zoelly (mean radius, NASA SP-8032 0.25) + compressive yield.",
            metrics=metrics,
            culprits=culprits,
            artifacts=[ArtifactRef("Pressure Hull Depth Margin Chart", str(plot_path), "image")],
            raw={"limits_m": limits, "sf_depth": sf_depth},
        )
    ]
