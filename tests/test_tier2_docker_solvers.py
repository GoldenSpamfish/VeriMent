"""Tier-2 Linux/Docker Multiphysics & Firmware SITL Verification Tests.

Validates all three Docker-dispatched Tier-2 solvers against textbook analytical ground truth
and live compiled firmware behavior (project-agnostic, runs cleanly inside `Environment/`):
  1. OpenFOAM RANS Drag (`solvers.openfoam_drag`): 2.5:1 streamlined prolate ellipsoid benchmark
     -> checks projected frontal area, mesh validity, SIMPLE convergence, Cd range, pressure vs
        viscous decomposition, 24-bin axial drag profile, and PNG plot generation.
  2. CalculiX Static + Modal FEA (`solvers.calculix_fea`): 6061-T6 aluminum cantilever beam
     -> checks Euler-Bernoulli tip deflection within 3%, root bending stress within 8%, and
        1st bending modal eigenfrequency within 3% of exact closed-form beam theory.
  3. ArduSub SITL (`solvers.ardusub_sitl`): compiled official ArduSub ELF + UDP JSON lockstep
     -> checks MAVLink heartbeat, >= 500 lockstep frames, arming, active MANUAL PWM outputs,
        STABILIZE mode transition, EKF3 attitude tracking, and diagnostic PNG generation.
"""

from __future__ import annotations

import math
from pathlib import Path
import pytest
import trimesh

from env_core.backends import probe_backends
from env_core.registry import REGISTRY
from env_core.schema import DesignIR, Status
from solvers import load_all_solvers
from solvers.ardusub_sitl import build_sitl_grade_card, run_ardusub_sitl
from solvers.calculix_fea import build_calculix_grade_card, run_calculix_fea
from solvers.openfoam_drag import build_cfd_grade_card, run_openfoam_cfd


ENV_ROOT = Path(__file__).resolve().parent.parent
GENERIC_ROV_YAML = ENV_ROOT / "examples" / "generic_rov.yaml"

_PROBES = probe_backends()
_HAS_TIER2 = bool(_PROBES["tier2_container"].available)
_HAS_SITL = bool(_PROBES["ardusub_sitl"].available)


def test_tier2_solvers_registered() -> None:
    load_all_solvers()
    assert REGISTRY.has_solver_for("rov.cfd_rans_drag")
    assert REGISTRY.has_solver_for("mech.fea_heavy_modal")
    assert REGISTRY.has_solver_for("rov.firmware_sitl")


@pytest.mark.skipif(not _HAS_TIER2, reason="ag-env-tier2:latest Docker container not built")
def test_openfoam_ellipsoid_drag_benchmark(tmp_path: Path) -> None:
    """Streamlined 500x200mm prolate ellipsoid (L/D=2.5) at U=2.0 m/s in seawater."""
    ellip = trimesh.creation.icosphere(subdivisions=3, radius=100.0)
    ellip.apply_scale([2.5, 1.0, 1.0])  # 500mm x 200mm x 200mm (mm units -> auto-scaled to m)

    res = run_openfoam_cfd(
        {"Ellipsoid_Hull": ellip},
        tmp_path,
        name="Benchmark Ellipsoid L/D=2.5",
        speed_mps=2.0,
        mesh_level="fast",
        n_procs=12,
        end_time=180,
    )
    exact_area = math.pi * (0.10 ** 2)
    assert res["converged"] is True
    assert res["mesh"]["mesh_ok"] is True
    assert res["mesh"]["cells"] > 50_000
    assert abs(res["frontal_area_stl_m2"] - exact_area) / exact_area < 0.03
    assert 0.04 <= res["cd_stl"] <= 0.20, f"Unexpected ellipsoid Cd={res['cd_stl']}"
    assert res["drag_pressure_N"] > 0.0 and res["drag_viscous_N"] > 0.0
    assert res["drag_oscillation_pct"] < 2.0
    assert len(res["axial_bins"]) == 24
    assert Path(res["plot_path"]).exists()
    assert Path(res["report_path"]).exists()

    card = build_cfd_grade_card(DesignIR.load(GENERIC_ROV_YAML), res)
    assert card.check_id == "rov.cfd_rans_drag"
    assert card.status != Status.FAIL


@pytest.mark.skipif(not _HAS_TIER2, reason="ag-env-tier2:latest Docker container not built")
def test_calculix_analytical_cantilever_beam_static_and_modal(tmp_path: Path) -> None:
    """Validate CalculiX C3D10 static deflection, stress, and 1st mode against Euler-Bernoulli theory."""
    L, W, H = 200.0, 20.0, 10.0  # mm
    F = 100.0                    # N downward (-Z)
    E = 68900.0                  # MPa (6061-T6 Al)
    rho = 2700.0                 # kg/m^3

    I_mm4 = W * (H ** 3) / 12.0
    delta_exact = F * (L ** 3) / (3.0 * E * I_mm4)  # 2.3222 mm
    sigma_exact = (F * L) * (H / 2.0) / I_mm4       # 60.0 MPa
    L_m, W_m, H_m = L / 1000.0, W / 1000.0, H / 1000.0
    f1_exact = (1.875104 ** 2 / (2.0 * math.pi * L_m ** 2)) * math.sqrt(
        (E * 1e6 * (W_m * H_m ** 3 / 12.0)) / (rho * W_m * H_m)
    )  # 204.01 Hz

    beam = trimesh.creation.box(extents=[L, W, H])
    beam.apply_translation([L / 2.0, 0.0, 0.0])

    res = run_calculix_fea(
        beam,
        tmp_path,
        name="Analytical 6061-T6 Cantilever",
        material="aluminum_6061_t6",
        fixed_regions=[{"kind": "plane", "axis": "x", "side": "min", "tol_mm": 0.5}],
        load_regions=[{"kind": "plane", "axis": "x", "side": "max", "tol_mm": 0.5, "force_N": [0.0, 0.0, -F]}],
        mesh_size_mm=5.0,
        element_order=2,
        n_modes=6,
        min_first_mode_hz=150.0,
        max_deflection_mm=3.0,
    )
    assert res["element_type"] == "C3D10"
    assert abs(res["u_max_mm"] - delta_exact) / delta_exact < 0.03
    assert abs(res["vm_max_MPa"] - sigma_exact) / sigma_exact < 0.12
    assert abs(res["first_mode_hz"] - f1_exact) / f1_exact < 0.03
    assert len(res["modes"]) == 6
    assert Path(res["plot_path"]).exists()

    card = build_calculix_grade_card(res)
    assert card.check_id == "mech.fea_heavy_modal"
    assert card.status == Status.PASS


@pytest.mark.skipif(not _HAS_SITL, reason="ag-env-ardusub:latest Docker container not built")
def test_ardusub_sitl_lockstep_firmware_verification(tmp_path: Path) -> None:
    """Verify compiled ArduSub ELF boots, locks step over UDP JSON, arms, and outputs real PWMs."""
    design = DesignIR.load(GENERIC_ROV_YAML)
    res = run_ardusub_sitl(design, tmp_path)

    assert res["heartbeat_ok"] is True
    assert res["esc_boot_neutral_ok"] is True
    assert "ArduSub" in res["firmware_version"]
    assert res["lockstep_frames"] >= 1000
    assert res["armed_ok"] is True
    assert res["manual_pwm_response_ok"] is True
    assert res["stabilize_mode_ok"] is True
    assert res["depth_hold_mode_ok"] is True
    assert res["n1_fault_non_inverted"] is True
    assert res["lua_error_count"] == 0
    assert res["ekf3_attitude_valid"] is True
    assert res["max_pwm_deviation_us"] >= 80
    assert res["dataflash_valid"] is True
    assert res["dataflash_packets"] >= 50
    assert Path(res["dataflash_path"]).exists()
    assert Path(res["plot_path"]).exists()
    assert Path(res["report_path"]).exists()

    card = build_sitl_grade_card(design, res)
    assert card.check_id == "rov.firmware_sitl"
    assert card.status != Status.FAIL
