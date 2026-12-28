"""End-to-end automated verification tests for `Environment/` (Core, Phase A, Phase C, Phase B)."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import numpy as np
import pytest
import trimesh

from env_core.coverage import evaluate_coverage, load_domain_blueprint
from env_core.dossier import generate_dossier
from env_core.registry import REGISTRY
from env_core.schema import DesignIR, Status
from solvers import load_all_solvers
from solvers.pressure_hull import run_pressure_hull
from solvers.software_stack_audit import audit_software_observability, run_software_stack_audit
from solvers.tolerance_sim import (
    _eval_bolt_pattern_interface,
    load_process_card,
    perturb_mesh_by_process,
    run_mujoco_stroke_bind_check,
)


ENV_ROOT = Path(__file__).resolve().parent.parent
REF_YAML = ENV_ROOT / "examples" / "reference_mechatronic_system.yaml"
DRONE_YAML = ENV_ROOT / "examples" / "autonomous_drone.yaml"


def test_domain_blueprints_load_cleanly() -> None:
    for dom in ("general", "multi_axis_printer", "pressure_fed_rocket"):
        bp = load_domain_blueprint(dom)
        assert len(bp) >= 2
    for dom in ("multi_axis_printer", "pressure_fed_rocket"):
        bp = load_domain_blueprint(dom)
        assert len(bp) >= 12, f"Expected inherited checks for {dom}"
        ids = {c["id"] for c in bp}
        assert "mech.tolerance_stackup" in ids
        assert "elec.harness_power_flow" in ids


def test_tolerance_correlated_mesh_perturbation() -> None:
    box = trimesh.creation.box(extents=[120.0, 60.0, 20.0])
    rng = np.random.default_rng(123)

    asa_card = load_process_card("bambu_asa")
    pert_asa, err_asa = perturb_mesh_by_process(box, asa_card, rng)
    assert pert_asa.vertices.shape == box.vertices.shape
    assert "scale_x_pct" in err_asa and "warp_bow_mm" in err_asa
    assert not np.allclose(pert_asa.vertices, box.vertices)

    scs_card = load_process_card("sendcutsend_laser_bend")
    pert_scs, err_scs = perturb_mesh_by_process(
        box, scs_card, rng, bend_plane_axis=0, bend_plane_coord_mm=10.0, bend_rot_axis=np.array([0.0, 1.0, 0.0])
    )
    assert "bend_angle_err_deg" in err_scs
    # Unbent side (x <= 10) must stay rigidly unrotated while flange (x > 10) rotates!
    unbent_mask = box.vertices[:, 0] <= 10.0
    assert np.allclose(pert_scs.vertices[unbent_mask], box.vertices[unbent_mask])


def test_sendcutsend_bend_binding_and_slot_fix() -> None:
    """Classic 3D printer gantry failure: SendCutSend ±1° bend on a 60mm flange jams round M3 holes; slots fix it!"""
    iface_round = {
        "id": "gantry_bracket_round",
        "title": "SendCutSend Bent Gantry Bracket -> Bambu Carriage (Round M3 Holes)",
        "part_a": "Gantry_Bracket_SCS",
        "process_a": "sendcutsend_laser_bend",
        "part_b": "Carriage_ASA",
        "process_b": "bambu_asa",
        "fastener_dia_mm": 3.0,
        "clearance_hole_dia_mm": 3.4,
        "pattern_radius_mm": 30.0,
        "n_bolts": 4,
        "bend_lever_arm_a_mm": 60.0,
        "stiffness_n_per_mm": 500.0,
    }
    res_round = _eval_bolt_pattern_interface(iface_round, n_samples=128, seed=7)
    assert res_round["yield_pct"] < 80.0, f"Expected poor yield from +/-1 deg bend, got {res_round['yield_pct']}"
    assert "bend angle" in res_round["pareto"][0][0].lower()

    # Apply the AI-suggested fix: add +/-1.2 mm X-adjustment slots + 3.6 mm ASA clearance bore!
    iface_slotted = dict(iface_round, id="gantry_bracket_slotted", slot_half_xy_mm=[1.2, 0.0], clearance_hole_dia_mm=3.6)
    res_slot = _eval_bolt_pattern_interface(iface_slotted, n_samples=128, seed=7)
    assert res_slot["yield_pct"] >= 99.0, f"Expected slotted + ASA-compensated holes to recover >=99% yield, got {res_slot['yield_pct']}"


def test_mujoco_stroke_bind_check() -> None:
    if importlib.util.find_spec("mujoco") is None:
        pytest.skip("mujoco optional dependency not installed")
    free = run_mujoco_stroke_bind_check(misalignment_mm=0.0, stiffness_n_per_mm=400.0, drive_force_n=25.0, stroke_m=0.20)
    assert free["ran"] is True and free["stalled"] is False

    jammed = run_mujoco_stroke_bind_check(misalignment_mm=0.50, stiffness_n_per_mm=400.0, mu_slide=0.25, drive_force_n=25.0, stroke_m=0.20)
    assert jammed["ran"] is True and jammed["stalled"] is True


def test_full_reference_system_grade_and_dossier(tmp_path: Path) -> None:
    load_all_solvers()
    design = DesignIR.load(REF_YAML)
    cards = REGISTRY.run_all(design, tmp_path, max_tier=2, use_cache=False)
    cov = evaluate_coverage(design, cards, REGISTRY)
    html_path = generate_dossier(design, cards, cov, tmp_path)

    assert html_path.exists()
    cids = {c.check_id for c in cards}
    for required_id in (
        "sw.stack_compatibility_and_observability",
        "elec.harness_power_flow",
        "elec.thermal_enclosure",
        "mech.tolerance_stackup",
        "sw.firmware_sitl",
    ):
        assert required_id in cids
    assert (tmp_path / "tolerance_sim.png").exists()
    assert (tmp_path / "software_compatibility_matrix.png").exists()
    assert (tmp_path / "mcu_emulation_verification.png").exists()


def test_software_compatibility_and_observability_anticheat(tmp_path: Path) -> None:
    # 1. Incompatible board/firmware (TBS Lucid H7 + PX4) + Over-voltage (48V on 8S-max FC) + I2C collision
    bad = DesignIR.load(DRONE_YAML)
    bad.software["controller"] = "tbs_lucid_h7"
    bad.software["firmware"] = "px4"
    bad.software["controller_supply_v"] = 48.0
    bad.software["peripherals"].append({"id": "ina238", "i2c_bus": 1, "i2c_addr": "0x45"})
    audit_bad = audit_software_observability(bad)
    assert audit_bad["dev_burden"] == "UNSUPPORTED_PORT"
    fail_entities = " ".join(c.entity for c in audit_bad["hard_failures"])
    assert "px4" in fail_entities
    assert "VIN" in fail_entities
    assert "ina238" in fail_entities

    # 2. Anti-cheat: Removing NTC thermistor while declaring `thermal_runaway_protection` must FAIL observability!
    no_therm = DesignIR.load(REF_YAML)
    no_therm.software["peripherals"] = [p for p in no_therm.software["peripherals"] if p["id"] != "ntc_thermistor_100k"]
    sw_cards = run_software_stack_audit(no_therm, tmp_path)
    assert sw_cards[0].status == Status.FAIL
    assert any("thermal_runaway_protection" in c.entity for c in sw_cards[0].culprits)


def test_hybrid_aluminum_tube_acrylic_dome_pressure_vessel(tmp_path: Path) -> None:
    d = DesignIR.load(REF_YAML)
    d.requirements["target_depth_m"] = 40.0
    d.requirements["min_hull_depth_sf"] = 2.0
    d.fluids = {
        "water_density_kg_m3": 1025.0,
        "pressure_hull": {
            "tube_od_mm": 114.3,
            "tube_id_mm": 101.6,
            "tube_length_mm": 298.0,
            "dome_outer_r_mm": 57.15,
            "dome_wall_mm": 4.5,
            "cyl_knockdown": 0.75,
            "dome_knockdown": 0.45,
            "E_MPa": 68900.0,        # 6061-T6 aluminum tube
            "nu": 0.33,
            "compressive_yield_MPa": 276.0,
            "dome_E_MPa": 3100.0,    # Cast acrylic dome!
            "dome_nu": 0.37,
        },
    }
    cards = run_pressure_hull(d, tmp_path)
    lims = cards[0].raw["limits_m"]
    # Aluminum tube must have much deeper elastic buckling limit than cast-acrylic dome,
    # and passing dome_E_MPa=3100 must lower dome limit ~22x vs using aluminum modulus!
    tube_key = next(k for k in lims if "Tube Elastic Buckling" in k)
    assert lims[tube_key] > 4.0 * lims["Dome Knockdown Buckling"]
    assert 500.0 < lims["Dome Knockdown Buckling"] < 800.0


def test_composable_general_domain_and_discipline_scoped_grade(tmp_path: Path) -> None:
    """Verify `domain: general` organic module activation and `--discipline` scoped `env-grade` runs."""
    import yaml
    from env_core.cli import cmd_grade
    from env_core.coverage import load_design_blueprint

    # 1. Minimal `domain: general` starter loads with core checks only (no forced ROV/printer/rocket checks!)
    starter = ENV_ROOT / "examples" / "general_starter.yaml"
    d_min = DesignIR.load(starter)
    bp_min = {c["id"] for c in load_design_blueprint(d_min)}
    assert "sys.requirements_integrity" in bp_min
    assert "rov.pressure_hull_buckling" not in bp_min
    assert "elec.thermal_enclosure" not in bp_min

    # 2. Populating `thermal:` + `modules: [software]` organically activates only those checks
    raw = yaml.safe_load(starter.read_text(encoding="utf-8"))
    raw["project"]["modules"] = ["software"]
    raw["thermal"] = {
        "enclosure_outer_area_m2": 0.08,
        "wall_thickness_m": 0.004,
        "wall_k_w_mk": 0.2,
        "water_ambient_c": 22.0,
        "bench_air_ambient_c": 25.0,
        "max_internal_air_c": 60.0,
        "max_hotspot_ic_c": 80.0,
        "sled_hdt_c": 90.0,
        "heat_loads": [{"name": "MCU", "power_w": 5.0}],
    }
    mp = tmp_path / "system.yaml"
    mp.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    d_org = DesignIR.load(mp)
    bp_org = {c["id"] for c in load_design_blueprint(d_org)}
    assert "elec.thermal_enclosure" in bp_org
    assert "sw.stack_compatibility_and_observability" in bp_org
    assert "rov.pressure_hull_buckling" not in bp_org

    # 3. Scoped `--discipline thermal` writes `subsystem_thermal.html` without touching `readiness_dossier.html`!
    out_dir = tmp_path / "scoped_out"
    rc = cmd_grade([str(REF_YAML), "--discipline", "thermal", "--out", str(out_dir)])
    assert rc in (0, 1)
    assert (out_dir / "subsystem_thermal.html").exists()
    assert (out_dir / "subsystem_thermal_cards.json").exists()
    assert (out_dir / "subsystem_thermal_coverage.json").exists()
    assert not (out_dir / "readiness_dossier.html").exists()


def test_compliant_pad_preload_dual_bound_retention(tmp_path: Path) -> None:
    """Verify compliant_pad_preload dual-bound LHS Monte Carlo catches loose preload, bottom-out, and passes sweet-spot EPDM pads."""
    from solvers.tolerance_sim import _eval_compliant_pad_preload_interface

    base_iface = {
        "id": "epdm_drawer_pads",
        "title": "WTE Drawer EPDM Preload Pads",
        "kind": "compliant_pad_preload",
        "inner_part": "Avionics_Drawer",
        "inner_process": "bambu_asa",
        "outer_part": "WTE_Tube",
        "outer_process": "cnc_iso2768m",
        "inner_od_mm": 98.0,
        "outer_id_mm": 101.6,  # radial gap = 1.80 mm
        "span_mm": 160.0,
        "pad_thickness_mm": 3.0,  # nominal compression = 1.20 mm = 40%!
        "pad_thickness_std_mm": 0.12,
        "pad_count": 6,
        "pad_area_mm2": 100.0,
        "pad_modulus_mpa": 0.35,
        "pad_mu_slide": 0.55,
        "retained_mass_kg": 1.6,
        "shock_g": 2.0,
        "max_insert_force_n": 180.0,
        "min_compression_pct": 15.0,
        "max_compression_pct": 70.0,
    }
    res_ok = _eval_compliant_pad_preload_interface(base_iface, n_samples=256, seed=42)
    assert res_ok["yield_pct"] >= 95.0
    assert res_ok["p05_compression_pct"] >= 15.0
    assert res_ok["p95_compression_pct"] <= 70.0
    assert res_ok["p05_hold_force_n"] >= res_ok["required_hold_force_n"]

    # Loose lower-bound failure: thin 1.9mm pad in 1.8mm gap -> loses preload under tolerance!
    loose = dict(base_iface, pad_thickness_mm=1.9)
    res_lo = _eval_compliant_pad_preload_interface(loose, n_samples=256, seed=42)
    assert res_lo["yield_pct"] < 50.0
    assert "Lower-bound" in res_lo["suggested_fix"]

    # Upper-bound bottom-out / excessive insert force: thick 5.5mm pad in 1.8mm gap!
    tight = dict(base_iface, pad_thickness_mm=5.5, max_insert_force_n=80.0)
    res_hi = _eval_compliant_pad_preload_interface(tight, n_samples=256, seed=42)
    assert res_hi["yield_pct"] < 50.0
    assert "Upper-bound" in res_hi["suggested_fix"]


def test_project_git_bootstrap_and_hygiene_check(tmp_path: Path, monkeypatch) -> None:
    """Verify `bootstrap_new_project` creates `.gitignore`, `.gitattributes`, `.git/`, and clears hygiene warning."""
    monkeypatch.delenv("VERIMENT_NO_GIT")
    monkeypatch.setenv("HOME", str(tmp_path))
    from env_core.project_git import bootstrap_new_project, check_project_git_hygiene
    from solvers.integrity_audit import run_artifact_provenance_audit

    proj_dir = tmp_path / "MyNewBot"
    # Before git init: hygiene check flags missing .git
    proj_dir.mkdir()
    (proj_dir / "system.yaml").write_text(
        (ENV_ROOT / "examples" / "general_starter.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cards_no_git = run_artifact_provenance_audit(DesignIR.load(proj_dir / "system.yaml"), tmp_path / "out1")
    assert any(c.entity == "Project_Git_Hygiene" and c.severity == Status.WARN for c in cards_no_git[0].culprits)

    # Bootstrap creates .gitignore, .gitattributes, PROJECT_STATE.md, and git repo on main
    res = bootstrap_new_project(proj_dir, name="MyNewBot")
    assert res["git"]["has_git"] is True
    assert (proj_dir / ".gitignore").exists()
    assert (proj_dir / ".gitattributes").exists()
    assert (proj_dir / "PROJECT_STATE.md").exists()
    hyg = check_project_git_hygiene(proj_dir)
    assert hyg["has_git"] and hyg["has_gitignore"] and hyg["has_gitattributes"]

    cards_with_git = run_artifact_provenance_audit(DesignIR.load(proj_dir / "system.yaml"), tmp_path / "out2")
    assert not any(c.entity == "Project_Git_Hygiene" for c in cards_with_git[0].culprits)


