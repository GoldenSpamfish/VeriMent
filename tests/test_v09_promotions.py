"""Comprehensive unit tests for VeriMent v0.9.0 Promotion Queue items:
  1. `env-reqs` Windows port-collision guard (`bind_requirements_server`).
  2. Klipper & multi-MCU `compatibility_db.yaml` additions (`btt_skr_pico`, `btt_octopus_pro_h723` ADC,
     `ads1220_load_cell`, `usb_camera_uvc` Klipper support, `secondary_controllers`).
  3. WebGL analytical B-Rep CAD mesh pipeline (`verify_mesh_manifold_winding`, `compute_crease_normals`,
     `export_webgl_cad_bundle` with opaque 3-point Blinn-Phong studio spec).
  4. `sc_client.eval_design(..., commands=...)` fail-closed guard + `_validate_interference_payload`
     + live positive-control overlap canary (when `solidcraft-cli` is installed).
  5. Cross-artifact freshness/parity in `integrity_audit.py` (SendCutSend DFM, CFD `log.checkMesh`
     skewness/failed checks, FEA moving mass & local limit loosening, full-assembly retention scope,
     and non-vacuous `0/0` guard) + flat-ceiling FDM overhang check (`n_z < -0.95`) in `thin_wall_audit.py`.
  6. Default Gate-1 Independent Adversarial Hardware Critic gate (`solvers/adversarial_critic_gate.py`).
"""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import threading
import time

import numpy as np
import pytest
import trimesh

from cad_adapters.solidcraft.engine import sc_client as SC
from env_core.reqs_studio import bind_requirements_server
from env_core.schema import DesignIR, Status
from env_core.stl_cache import (
    compute_crease_normals,
    export_webgl_cad_bundle,
    pack_webgl_mesh,
    verify_mesh_manifold_winding,
)
from solvers.adversarial_critic_gate import run_adversarial_critic_gate
from solvers.integrity_audit import run_artifact_provenance_audit
from solvers.software_stack_audit import audit_software_observability
from solvers.thin_wall_audit import analyze_mesh


def _make_design(tmp_path: Path, **sections) -> DesignIR:
    mp = tmp_path / "system.yaml"
    if not mp.exists():
        mp.write_text("project:\n  id: test_v09\n  name: Test v09\n  domain: general\n", encoding="utf-8")
    return DesignIR(
        project_id="test_v09",
        name="Test v0.9 Hardware",
        domain="general",
        version="0.9.0",
        manifest_path=mp,
        project_root=tmp_path,
        description="Unit test design",
        requirements=sections.get("requirements", {}),
        mechanical=sections.get("mechanical", {}),
        electronics=sections.get("electronics", {}),
        software=sections.get("software", {}),
        harness=sections.get("harness", {}),
        thermal=sections.get("thermal", {}),
        fluids=sections.get("fluids", {}),
        tolerance=sections.get("tolerance", {}),
        raw=sections.get("raw", {}),
    )


# ==============================================================================
# 1. `env-reqs` Windows Port Collision Guard
# ==============================================================================


def test_env_reqs_port_collision_guard_autosteps_and_strict_fails():
    # Occupy an ephemeral loopback port with an active listening socket (simulating another project's env-reqs)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(2)
    busy_port = blocker.getsockname()[1]

    class _NoopHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

    try:
        # Strict mode MUST fail-fast on an occupied port
        with pytest.raises(OSError):
            bind_requirements_server("127.0.0.1", busy_port, _NoopHandler, auto_port=False)

        # Default auto_port mode detects the occupied port and steps to the next free port
        httpd, bound_port, occupied = bind_requirements_server("127.0.0.1", busy_port, _NoopHandler, auto_port=True)
        try:
            assert occupied == busy_port
            assert bound_port > busy_port
        finally:
            httpd.server_close()
    finally:
        blocker.close()


# ==============================================================================
# 2. Klipper & Multi-MCU Compatibility DB
# ==============================================================================


def test_klipper_multi_mcu_compatibility_and_observability(tmp_path: Path):
    design = _make_design(
        tmp_path,
        software={
            "controller": "btt_octopus_pro_h723",
            "secondary_controllers": [{"controller": "btt_skr_pico", "supply_v": 24.0}],
            "companion": "raspberry_pi_5",
            "firmware": "klipper",
            "firmware_version": "0.12.0",
            "controller_supply_v": 24.0,
            "frame_type": "corexy",
            "peripherals": [
                {"id": "ntc_thermistor_100k"},
                {"id": "ads1220_load_cell"},
                {"id": "adxl345_imu"},
                {"id": "usb_camera_uvc"},
            ],
            "required_modes": [
                "bed_mesh_leveling",
                "input_shaping_calibration",
                "thermal_runaway_protection",
            ],
        },
    )
    res = audit_software_observability(design)
    assert res["hard_failures"] == [], f"Unexpected failures: {[c.message for c in res['hard_failures']]}"
    obs = res["observable_states"]
    assert {"heater_temp_c", "bed_z_height", "gantry_vibration_fft", "pilot_video_feed"}.issubset(obs)

    # Standalone SKR Pico check
    pico = _make_design(
        tmp_path,
        software={
            "controller": "btt_skr_pico",
            "firmware": "klipper",
            "firmware_version": "0.12.0",
            "controller_supply_v": 24.0,
            "frame_type": "corexy",
            "peripherals": [{"id": "ntc_thermistor_100k"}, {"id": "ads1220_load_cell"}],
            "required_modes": ["bed_mesh_leveling", "thermal_runaway_protection"],
        },
    )
    res_p = audit_software_observability(pico)
    assert res_p["hard_failures"] == []


# ==============================================================================
# 3. WebGL B-Rep CAD Mesh Pipeline (Manifold, Winding, Crease Normals & Bundle)
# ==============================================================================


def test_webgl_brep_cad_bundle_manifold_winding_and_crease_normals(tmp_path: Path):
    box = trimesh.creation.box(extents=[20.0, 15.0, 10.0])
    cyl = trimesh.creation.cylinder(radius=12.0, height=30.0, sections=32)

    topo_box = verify_mesh_manifold_winding(box)
    assert topo_box["boundary_edges"] == 0
    assert topo_box["non_manifold_edges"] == 0
    assert topo_box["winding_errors"] == 0
    assert topo_box["signed_volume_mm3"] == pytest.approx(3000.0, rel=1e-3)
    assert topo_box["valid"] is True

    # Auto-fix uniformly inverted winding
    inv_box = box.copy()
    inv_box.invert()
    assert verify_mesh_manifold_winding(inv_box)["valid"] is False
    packed_fixed = pack_webgl_mesh(inv_box, name="InvBox", auto_fix_winding=True, strict_manifold=True)
    assert packed_fixed["topology"]["valid"] is True
    assert packed_fixed["alpha"] == 1.0 and packed_fixed["opaque"] is True

    # Open damaged mesh (like voxel clustering damage) MUST fail strict manifold check
    broken = box.copy()
    broken.update_faces(np.arange(len(broken.faces) - 1))
    assert verify_mesh_manifold_winding(broken)["boundary_edges"] > 0
    with pytest.raises(ValueError, match="manifold/winding"):
        pack_webgl_mesh(broken, name="BrokenMesh", strict_manifold=True)

    # Crease-angle normals (38 deg): sharp 90-deg cube corners stay exact flat face normals!
    _, n_box = compute_crease_normals(box, crease_angle_deg=38.0)
    # Every cube normal must be strictly axis-aligned (max abs component == 1.0)
    assert np.all(np.max(np.abs(n_box), axis=1) > 0.999)

    # Full bundle export + JSON serialization + opaque 3-point Blinn-Phong render spec
    out_json = tmp_path / "cad_bundle.json"
    bundle = export_webgl_cad_bundle(
        {"Frame_Box": box, "Shaft_Cyl": cyl},
        body_specs=[{"name": "Frame_Box", "chord_mm": 0.08, "color_rgb": [200, 100, 40]}, "Shaft_Cyl"],
        out_json=out_json,
        strict_manifold=True,
    )
    assert out_json.exists()
    assert bundle["all_manifold_outward"] is True
    assert bundle["body_count"] == 2
    assert bundle["render_spec"]["opaque_solid_defaults"]["blend"] is False
    assert bundle["render_spec"]["opaque_solid_defaults"]["cull_mode"] == "BACK"
    assert len(bundle["render_spec"]["lighting"]["lights"]) == 3


# ==============================================================================
# 4. `sc_client.eval_design` Fail-Closed Fix & `check_interference` Validation
# ==============================================================================


def test_sc_client_eval_design_fail_closed_and_interference_payload():
    # Passing `commands` to `eval_design` MUST raise ValueError (closes silent fail-open bug!)
    with pytest.raises(ValueError, match="command_results"):
        SC.eval_design("dummy.sc", commands=[SC.cmd("inspect.interference")])

    # Payload validator rejects malformed / empty / budget_exceeded responses fail-closed
    with pytest.raises(RuntimeError):
        SC._validate_interference_payload({})
    with pytest.raises(RuntimeError):
        SC._validate_interference_payload([{"unexpected_key": []}])
    with pytest.raises(RuntimeError, match="budget_exceeded"):
        SC._validate_interference_payload([{"interferences": [], "budget_exceeded": True}])

    hits, meta = SC._validate_interference_payload([{"interferences": [{"body_a": "A", "body_b": "B", "volume_mm3": 1.2}], "budget_exceeded": False}])
    assert len(hits) == 1
    assert meta["budget_exceeded"] is False

    # Live positive-control canary when solidcraft-cli is installed on this host
    exe = SC.resolve_solidcraft_exe()
    if exe and Path(exe).exists():
        canary = SC.verify_interference_canary(sc_exe=exe, force=True)
        assert canary["passed"] is True
        assert canary["overlap_mm3"] >= 450.0


# ==============================================================================
# 5. Integrity Audit Cross-Artifact Parity & Flat-Ceiling FDM Overhang Check
# ==============================================================================


def test_integrity_audit_cross_artifact_parity_and_non_vacuous_guard(tmp_path: Path):
    now = time.time()
    # Create CAD source + shared assembly
    cad_dir = tmp_path / "cad"
    cad_dir.mkdir()
    quad_sc = cad_dir / "quad_module.sc"
    full_sc = cad_dir / "full_shared_assembly.sc"
    quad_sc.write_text("dummy quad", encoding="utf-8")
    full_sc.write_text("dummy full", encoding="utf-8")
    os.utime(quad_sc, (now, now))
    os.utime(full_sc, (now, now))

    # 1. Stale SendCutSend DFM report predating .step by 10 min
    scs_dir = tmp_path / "manufacturing" / "sendcutsend"
    scs_dir.mkdir(parents=True)
    step_p = scs_dir / "frame_plate.step"
    scs_rep = scs_dir / "frame_plate_dfm_report.json"
    step_p.write_text("ISO-10303-21;", encoding="utf-8")
    scs_rep.write_text(json.dumps({"pass": True}), encoding="utf-8")
    os.utime(scs_rep, (now - 600, now - 600))
    os.utime(step_p, (now, now))

    # 2. CFD checkMesh log with failed checks + bad skewness 5.74
    cfd_dir = tmp_path / "cfd" / "toolhead_duct"
    cfd_dir.mkdir(parents=True)
    (cfd_dir / "log.checkMesh").write_text(
        "Checking geometry...\nMax skewness = 5.74, 14 highly skew faces detected.\nFailed 2 mesh checks.\n",
        encoding="utf-8",
    )

    # 3. FEA summary with 2x understated moving mass AND loosened local deflection limit
    fea_dir = tmp_path / "fea" / "gantry"
    fea_dir.mkdir(parents=True)
    (fea_dir / "fea_gantry_summary.json").write_text(
        json.dumps({"moving_mass_kg": 1.4, "max_deflection_mm": 0.25, "peak_deflection_mm": 0.14}),
        encoding="utf-8",
    )

    # 4. Single-module retention report when shared_assembly_sc is declared
    rep_dir = tmp_path / "reports"
    rep_dir.mkdir()
    ret_p = rep_dir / "retention_audit.json"
    ret_p.write_text(json.dumps({"sc_path": str(quad_sc), "pass": True}), encoding="utf-8")

    design = _make_design(
        tmp_path,
        requirements={"max_deflection_mm": 0.10},
        mechanical={
            "assembly_sc": "cad/quad_module.sc",
            "shared_assembly_sc": "cad/full_shared_assembly.sc",
            "cad_moving_mass_kg": 3.2,
            "reports": {"retention_audit": "reports/retention_audit.json"},
        },
    )
    cards = run_artifact_provenance_audit(design, tmp_path / "out")
    assert len(cards) == 1
    assert cards[0].status == Status.FAIL
    ents = " | ".join(c.entity for c in cards[0].culprits)
    assert "StaleSendCutSend:frame_plate_dfm_report.json" in ents
    assert "CFD_CheckMesh_Failed:toolhead_duct" in ents
    assert "CFD_CheckMesh_Skewness:toolhead_duct" in ents
    assert "FEA_Mass_Understated:fea_gantry_summary.json" in ents
    assert "FEA_Local_Limit_Loosened:fea_gantry_summary.json" in ents
    assert "Retention_SingleModule_Only" in ents

    # 5. Non-vacuous guard on unconfigured project with real CAD file on disk
    vac_dir = tmp_path / "vacuous_proj"
    (vac_dir / "cad").mkdir(parents=True)
    (vac_dir / "cad" / "part.sc").write_text("x", encoding="utf-8")
    vac_design = _make_design(vac_dir)
    vac_cards = run_artifact_provenance_audit(vac_design, vac_dir / "out")
    assert any(c.entity == "Vacuous_Provenance_Audit" for c in vac_cards[0].culprits)


def test_flat_ceiling_fdm_overhang_detector():
    # Normal solid box on bed Z=0 -> bottom face is on bed -> 0 mm² unsupported ceiling!
    normal_box = trimesh.creation.box(extents=[40.0, 40.0, 20.0])
    normal_box.apply_translation([0.0, 0.0, 10.0])  # z in [0, 20]
    r_ok = analyze_mesh(normal_box, "NormalBox", policy={"n_samples": 1200})
    assert r_ok["flat_ceiling_area_mm2"] == 0.0

    # Inverted-T overhang: small 10x10 pedestal at Z=[0, 15] + huge 60x60 flat roof at Z=[15, 22]
    # Underside of roof at Z=15 has ~3500 mm² unsupported horizontal flat ceiling (n_z = -1)!
    pedestal = trimesh.creation.box(extents=[10.0, 10.0, 15.0])
    pedestal.apply_translation([0.0, 0.0, 7.5])
    roof = trimesh.creation.box(extents=[60.0, 60.0, 7.0])
    roof.apply_translation([0.0, 0.0, 18.5])
    overhang_part = trimesh.util.concatenate([pedestal, roof])
    r_bad = analyze_mesh(overhang_part, "FlatCeilingPart", policy={"n_samples": 1200})
    assert r_bad["flat_ceiling_area_mm2"] >= 2000.0
    assert r_bad["status"] == "FAIL"


# ==============================================================================
# 6. Default Gate-1 Independent Adversarial Hardware Critic Gate
# ==============================================================================


def test_independent_adversarial_critic_gate(tmp_path: Path):
    design = _make_design(tmp_path)
    # 1. Absent ledger -> returns [] (UNVERIFIED in coverage)
    assert run_adversarial_critic_gate(design, tmp_path / "out") == []

    rep_dir = tmp_path / "reports"
    rep_dir.mkdir()
    ledger_p = rep_dir / "adversarial_critic_ledger.json"

    # 2. Open CRITICAL finding -> FAIL
    ledger_p.write_text(
        json.dumps({
            "reviewer_mode": "independent_read_only_subagent",
            "findings": [
                {
                    "id": "CRIT-01",
                    "severity": "CRITICAL",
                    "summary": "Cooling duct sits -0.09 mm below nozzle tip",
                    "file": "cad/toolhead.sc",
                    "location": "XYZ=(12, -8, -0.09) mm",
                    "evidence": "Duct z_min=-0.09 vs Nozzle z_min=0.00",
                    "status": "OPEN",
                }
            ],
        }),
        encoding="utf-8",
    )
    c_fail = run_adversarial_critic_gate(design, tmp_path / "out")[0]
    assert c_fail.status == Status.FAIL
    assert c_fail.raw["open_critical"] == 1

    # 3. Non-independent self-review -> FAIL even with 0 open findings
    ledger_p.write_text(json.dumps({"reviewer_mode": "self_review", "findings": []}), encoding="utf-8")
    c_self = run_adversarial_critic_gate(design, tmp_path / "out")[0]
    assert c_self.status == Status.FAIL
    assert any(c.entity == "Critic_Provenance" for c in c_self.culprits)

    # 4. Stale ledger predating system.yaml -> FAIL
    now = time.time()
    ledger_p.write_text(json.dumps({"reviewer_mode": "independent_read_only_subagent", "findings": []}), encoding="utf-8")
    os.utime(ledger_p, (now - 600, now - 600))
    os.utime(design.manifest_path, (now, now))
    c_stale = run_adversarial_critic_gate(design, tmp_path / "out")[0]
    assert c_stale.status == Status.FAIL
    assert any("StaleCriticLedger" in c.entity for c in c_stale.culprits)

    # 5. Fresh independent ledger with all CRITICAL resolved -> PASS!
    ledger_p.write_text(
        json.dumps({
            "reviewer_mode": "independent_read_only_subagent",
            "findings": [
                {
                    "id": "CRIT-01",
                    "severity": "CRITICAL",
                    "summary": "Cooling duct raised +2.0 mm above nozzle",
                    "file": "cad/toolhead.sc",
                    "location": "XYZ=(12, -8, +2.0) mm",
                    "evidence": "Re-verified via inspect.measure",
                    "status": "RESOLVED",
                }
            ],
        }),
        encoding="utf-8",
    )
    os.utime(ledger_p, (now + 5, now + 5))
    c_pass = run_adversarial_critic_gate(design, tmp_path / "out")[0]
    assert c_pass.status == Status.PASS
    assert c_pass.raw["open_critical"] == 0
    assert c_pass.raw["resolved"] == 1
