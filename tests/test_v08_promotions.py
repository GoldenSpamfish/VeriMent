"""Comprehensive unit tests for VeriMent v0.8.0 Promotion Queue features:
  1. Upgraded thermal enclosure solver (shrouded wall_sectors, trapped-air sensitivity,
     enclosed endcap_bay convection, and 4-stage component conduction_bridges).
  2. Captive pre-installed shear/drive pin retention verification (dual-body bore engagement
     + unobstructed axial hub slide-off clearance, anti-gamification checks).
  3. Gate-1 CAD seam-protrusion, void-intrusion, envelope & FEA notch-spike auditor
     + 6-tile macro contact sheet renderer.
  4. Domain-agnostic propeller/rotor BEMT + multi-material structural/Blevins modal lab
     + Form Now / JLC3DP material catalog + `env-prop` CLI.
"""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pytest
import trimesh

from env_core.cli import cmd_prop
from env_core.schema import DesignIR, Status
from solvers.thermal_enclosure import _simulate_thermal_case, run_thermal_enclosure
from cad_adapters.solidcraft.engine.retention_audit import check_captive_pin_mesh_assembly
from solvers.retention_joint_proof import verify_declared_joints_against_meshes
from solvers.seam_protrusion_audit import (
    audit_mesh_seams,
    render_macro_seam_contact_sheet,
    run_seam_protrusion_audit,
)
from solvers.propeller_lab import (
    DEFAULT_ADDITIVE_MATERIAL_IDS,
    FluidMedium,
    RotorDesign,
    load_material_catalog,
    run_propeller_lab_solver,
    run_propeller_study,
    solve_bemt_point,
)


def _make_design(tmp_path: Path, **sections) -> DesignIR:
    return DesignIR(
        project_id="test_v08",
        name="Test v0.8 Hardware",
        domain="general",
        version="0.8.0",
        manifest_path=tmp_path / "system.yaml",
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
# 1. Thermal Enclosure Solver Upgrades
# ==============================================================================


def test_thermal_shrouded_sectors_and_trapped_air_sensitivity(tmp_path: Path):
    base_cfg = {
        "inner_radius_mm": 50.8,
        "outer_radius_mm": 57.15,
        "length_mm": 380.0,
        "wall_k_w_mk": 0.19,
        "endcap_k_w_mk": 167.0,
        "water_ambient_c": 22.0,
        "max_internal_air_c": 58.0,
        "max_hotspot_ic_c": 78.0,
        "heat_loads": [
            {"name": "Compute", "power_w": 15.0},
            {"name": "PowerStage", "power_w": 25.0},
        ],
    }
    bare = _simulate_thermal_case(base_cfg, ambient_c=22.0, h_ext_wall=350.0, h_ext_endcap=450.0, is_liquid=True)

    shrouded_cfg = {
        **base_cfg,
        "air_bleed_vents_present": False,
        "wall_sectors": [
            {"name": "Top Buoyancy Foam", "kind": "foam_fairing", "arc_deg": 180.0, "insulation_mm": 30.0},
            {"name": "Lower Cooling Jacket", "kind": "cooling_jacket", "arc_deg": 180.0, "h_ext_w_m2k": 140.0},
        ],
        "endcap_bay": {"exposure": "stagnant_bay"},
    }
    shrouded = _simulate_thermal_case(shrouded_cfg, ambient_c=22.0, h_ext_wall=350.0, h_ext_endcap=450.0, is_liquid=True)
    trapped = _simulate_thermal_case(
        shrouded_cfg, ambient_c=22.0, h_ext_wall=350.0, h_ext_endcap=450.0, is_liquid=True, force_trapped_air=True
    )

    assert shrouded["h_ext_wall_eff_w_m2k"] < bare["h_ext_wall_eff_w_m2k"] * 0.4
    assert shrouded["h_ext_endcap_eff_w_m2k"] < bare["h_ext_endcap_eff_w_m2k"] * 0.25
    assert shrouded["final_air_c"] > bare["final_air_c"] + 5.0
    assert trapped["final_air_c"] > shrouded["final_air_c"] + 3.0

    # End-to-end solver run should flag trapped air & stagnant bulkhead bay
    design = _make_design(tmp_path, thermal=shrouded_cfg)
    cards = run_thermal_enclosure(design, tmp_path / "out")
    assert len(cards) == 1
    card = cards[0]
    assert card.status == Status.FAIL
    entities = {c.entity for c in card.culprits}
    assert "Shroud_Trapped_Air_Pocket" in entities
    assert "Bulkhead_Endcap_Bay" in entities
    assert (tmp_path / "out" / "thermal_enclosure_soak.png").exists()


def test_thermal_conduction_bridges_4stage_pass_and_bottleneck_fail(tmp_path: Path):
    # Low-resistance aluminum bridge to aft endcap -> PASS
    good_cfg = {
        "water_ambient_c": 22.0,
        "max_internal_air_c": 60.0,
        "max_hotspot_ic_c": 85.0,
        "heat_loads": [
            {"name": "Aux_Logic", "power_w": 6.0},
            {"name": "ESC_Bank", "power_w": 22.0},  # Matched by bridge name -> no double-counting!
        ],
        "conduction_bridges": [
            {
                "name": "ESC_Bank",
                "sink": "endcap",
                "power_w": 22.0,
                "max_temp_c": 85.0,
                "pad_thickness_mm": 1.0,
                "pad_k_w_mk": 6.0,
                "pad_area_cm2": 12.0,
                "bracket_length_mm": 35.0,
                "bracket_width_mm": 30.0,
                "bracket_thickness_mm": 4.0,
                "bracket_k_w_mk": 167.0,
                "n_bolts": 4,
                "greased": True,
                "r_flange_to_tube_k_w": 0.15,
            }
        ],
    }
    sim_good = _simulate_thermal_case(good_cfg, ambient_c=22.0, h_ext_wall=350.0, h_ext_endcap=450.0, is_liquid=True)
    assert sim_good["q_total_w"] == pytest.approx(28.0, abs=0.05)  # 6 + 22 (zero double counting!)
    assert len(sim_good["bridges"]) == 1
    assert sim_good["bridges"][0]["passed"] is True
    assert sim_good["bridges"][0]["final_temp_c"] < 75.0

    # High-R bottlenecked pad causes ESC bridge to fail and pinpoints R_pad
    bad_cfg = {
        **good_cfg,
        "conduction_bridges": [
            {
                "name": "ESC_Bank",
                "sink": "endcap",
                "power_w": 22.0,
                "max_temp_c": 75.0,
                "r_pad_k_w": 3.5,
                "r_bracket_k_w": 0.25,
                "r_bolt_contact_k_w": 0.20,
                "r_flange_to_tube_k_w": 0.15,
            }
        ],
    }
    design = _make_design(tmp_path, thermal=bad_cfg)
    cards = run_thermal_enclosure(design, tmp_path / "out_bridge")
    assert cards[0].status == Status.FAIL
    bridge_culprits = [c for c in cards[0].culprits if c.entity == "ThermalBridge:ESC_Bank"]
    assert len(bridge_culprits) == 1
    assert "R_pad" in bridge_culprits[0].message
    assert (tmp_path / "out_bridge" / "thermal_enclosure_soak.png").exists()


# ==============================================================================
# 2. Captive Pre-Installed Shear / Drive Pin Retention Verification
# ==============================================================================


def _make_cylinder_along_axis(radius: float, length: float, center: Sequence[float], axis: str = "X") -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=radius, height=length, sections=24)
    if axis == "X":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0]))
    elif axis == "Y":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [1, 0, 0]))
    m.apply_translation(center)
    return m


def test_captive_drive_pin_valid_open_cradle_and_failure_modes():
    # Shaft along X: x in [-24, 0], radius=4mm
    shaft = _make_cylinder_along_axis(4.0, 24.0, [-12.0, 0.0, 0.0], axis="X")
    # Captive cross-drive pin along Y at x=-8, y in [-7, +7], radius=1.0mm
    pin = _make_cylinder_along_axis(1.0, 14.0, [-8.0, 0.0, 0.0], axis="Y")
    # Hub with open axial cradle slot on +X side (hub bulk sits behind pin at x in [-24, -8.8], plus side ears only on -X side)
    # Hub back body seats directly against the pin at x=-8.9..-24 -> hub slides freely OFF along -X!
    hub_open = trimesh.creation.annulus(r_min=4.1, r_max=14.0, height=15.0, sections=24)
    hub_open.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0]))
    hub_open.apply_translation([-16.4, 0.0, 0.0])  # spans x in [-23.9, -8.9], touches pin surface (x=-9.0..-7.0) within 0.1mm!

    # Aft nut seated against hub back face
    nut = _make_cylinder_along_axis(6.0, 6.0, [-27.2, 0.0, 0.0], axis="X")

    cp_ok = check_captive_pin_mesh_assembly(pin, shaft, hub_open, assembly_axis="-X")
    assert cp_ok["engaged_shaft"] is True
    assert cp_ok["engaged_hub"] is True
    assert "-X" in cp_ok["axial_clear_dirs"]
    assert cp_ok["passed"] is True

    # Full retention_joint_proof verification with captive_shear_pin_and_nut PASSES
    res_pass = verify_declared_joints_against_meshes(
        [
            {
                "a": "Ref_Motor_Shaft",
                "b": "Prop_Hub",
                "mechanism": "captive_shear_pin_and_nut",
                "pin_body": "Pin_Drive",
                "nut_body": "Nut_Aft",
                "assembly_axis": "-X",
            }
        ],
        meshes={"Ref_Motor_Shaft": shaft, "Prop_Hub": hub_open, "Pin_Drive": pin, "Nut_Aft": nut},
    )
    assert res_pass["pass"] is True
    assert res_pass["passed"] == 1

    # Failure Mode A: Hub completely encases pin on BOTH +X and -X sides (impossible to slide hub onto pre-installed pin!)
    hub_front = trimesh.creation.annulus(r_min=4.1, r_max=14.0, height=6.5, sections=24)
    hub_front.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0]))
    hub_front.apply_translation([-3.5, 0.0, 0.0])  # spans x in [-6.75, -0.25], traps pin on +X too!
    hub_trapped = trimesh.util.concatenate([hub_open, hub_front])

    res_trapped = verify_declared_joints_against_meshes(
        [
            {
                "a": "Ref_Motor_Shaft",
                "b": "Prop_Hub",
                "mechanism": "captive_shear_pin_and_nut",
                "pin_body": "Pin_Drive",
                "assembly_axis": "X",
            }
        ],
        meshes={"Ref_Motor_Shaft": shaft, "Prop_Hub": hub_trapped, "Pin_Drive": pin},
    )
    assert res_trapped["pass"] is False
    assert res_trapped["joints"][0]["code"] == "CAPTIVE_PIN_NO_AXIAL_ASSEMBLY"

    # Failure Mode B: Floating unengaged pin
    pin_float = _make_cylinder_along_axis(1.0, 14.0, [-8.0, 35.0, 0.0], axis="Y")
    res_float = verify_declared_joints_against_meshes(
        [{"a": "Ref_Motor_Shaft", "b": "Prop_Hub", "mechanism": "captive_shear_pin_and_nut", "pin_body": "Pin_Drive"}],
        meshes={"Ref_Motor_Shaft": shaft, "Prop_Hub": hub_open, "Pin_Drive": pin_float},
    )
    assert res_float["pass"] is False
    assert res_float["joints"][0]["code"] == "CAPTIVE_PIN_UNENGAGED"

    # Failure Mode C: Anti-gamification — missing pin_body citation
    res_nocite = verify_declared_joints_against_meshes(
        [{"a": "Ref_Motor_Shaft", "b": "Prop_Hub", "mechanism": "captive_shear_pin_and_nut"}],
        meshes={"Ref_Motor_Shaft": shaft, "Prop_Hub": hub_open},
    )
    assert res_nocite["pass"] is False
    assert res_nocite["joints"][0]["code"] == "MISSING_CAPTIVE_PIN"


# ==============================================================================
# 3. Gate-1 CAD Seam-Protrusion & Macro Contact-Sheet Auditor
# ==============================================================================


def test_seam_protrusion_audit_clean_and_defective_meshes_and_fea_notch(tmp_path: Path):
    # Clean hub (r=14, x in [-24, 0]) + blade box starting INSIDE hub (y in [8, 46])
    hub = _make_cylinder_along_axis(14.0, 24.0, [-12.0, 0.0, 0.0], axis="X")
    blade_ok = trimesh.creation.box(extents=[12.0, 38.0, 3.0])
    blade_ok.apply_translation([-12.0, 27.0, 0.0])  # y in [8, 46] -> bottom y=8 is INSIDE r_parent=14!
    clean_mesh = trimesh.util.concatenate([hub, blade_ok])

    spec_clean = {
        "name": "CleanRotor",
        "axis": "X",
        "parent_profile": [[-24.0, 14.0], [0.0, 14.0]],
        "duct_id_mm": 100.0,
        "min_tip_clearance_mm": 1.5,
        "axial_bounds_mm": [-24.5, 0.5],
        "pocket_voids": [
            {"name": "PinPocket", "kind": "box", "min_mm": [-10.0, -2.0, 15.0], "max_mm": [-6.0, 2.0, 22.0]},
        ],
    }
    res_ok = audit_mesh_seams(clean_mesh, spec_clean)
    assert res_ok["passed"] is True
    assert res_ok["exposed_root_cap_faces"] == 0
    sheet_ok = render_macro_seam_contact_sheet(clean_mesh, res_ok, tmp_path / "sheet_clean.png", spec=spec_clean)
    assert sheet_ok.exists() and sheet_ok.stat().st_size > 5000

    # Defective mesh:
    #  1. Floating buried-loft underside ledge outside r_parent=14 (y in [18, 49.5] -> bottom at y=18 has n·e_r = -1!)
    #  2. Protruding stub inside hollow PinPocket box
    #  3. Tip at y=49.5 violates 1.5mm tip clearance in Ø100mm duct (gap=0.5mm!)
    #  4. Synthetic FEA .npz archive with sharp non-BC notch spike (vm_max / vm_p99 = 5.0x > 2.5x)
    blade_bad = trimesh.creation.box(extents=[12.0, 31.5, 3.0])
    blade_bad.apply_translation([-12.0, 33.75, 0.0])  # y in [18.0, 49.5]
    stub_bad = trimesh.creation.box(extents=[2.5, 2.5, 4.0])
    stub_bad.apply_translation([-8.0, 0.0, 18.0])  # right inside PinPocket void!
    bad_mesh = trimesh.util.concatenate([hub, blade_bad, stub_bad])
    bad_stl = tmp_path / "bad_rotor.stl"
    bad_mesh.export(str(bad_stl))

    # Create synthetic FEA field archive with a sharp notch spike outside BC nodes
    n_pts = 200
    coords = np.column_stack([
        np.linspace(-24.0, 0.0, n_pts),
        np.full(n_pts, 18.0),
        np.zeros(n_pts),
    ])
    vm = np.full(n_pts, 20.0)
    vm[-1] = 105.0  # non-BC notch spike -> ratio ~ 5.25x > 2.5x!
    fea_npz = tmp_path / "fea_fields.npz"
    np.savez_compressed(fea_npz, coords=coords, vm_test=vm, bc_idx=np.array([0, 1, 2]))

    design = _make_design(
        tmp_path,
        mechanical={
            "seam_audit": [
                {
                    **spec_clean,
                    "name": "DefectiveRotor",
                    "mesh": str(bad_stl),
                    "fea_fields_path": str(fea_npz),
                }
            ]
        },
    )
    cards = run_seam_protrusion_audit(design, tmp_path / "seam_out")
    assert len(cards) == 1
    assert cards[0].status == Status.FAIL
    codes = {c.entity.split(":")[-1] for c in cards[0].culprits}
    assert "EXPOSED_ROOT_CAP" in codes
    assert "POCKET_STUB_INTRUSION" in codes
    assert "TIP_CLEARANCE_VIOLATION" in codes
    assert "FEA_NOTCH_SPIKE" in codes
    assert (tmp_path / "seam_out" / "seam_macro_sheet_DefectiveRotor.png").exists()


# ==============================================================================
# 4. Propeller / Rotor BEMT + Material Library + `env-prop` CLI
# ==============================================================================


def test_material_library_additive_entries_and_hygiene():
    mats = load_material_catalog()
    for mid in DEFAULT_ADDITIVE_MATERIAL_IDS:
        assert mid in mats, f"Missing expected additive material {mid}"
        m = mats[mid]
        assert float(m["density_kg_m3"]) > 500.0
        assert float(m["E_MPa"]) > 500.0
        assert float(m["yield_dry_MPa"]) > 15.0
        assert float(m["ra_um"]) > 0.0
        # Verify zero project-specific leakage in VeriMent library!
        blob = str(m).lower()
        assert "squid" not in blob
        assert "flipsky" not in blob


def test_propeller_bemt_marine_vs_aerial_roughness_and_cavitation(tmp_path: Path):
    # Ducted seawater propeller
    marine_smooth = RotorDesign(n_blades=4, diameter_mm=96.0, hub_dia_mm=28.0, duct_id_mm=100.0, pd_07=1.05, ra_um=1.5)
    marine_rough = RotorDesign(n_blades=4, diameter_mm=96.0, hub_dia_mm=28.0, duct_id_mm=100.0, pd_07=1.05, ra_um=14.0)
    sw_deep = FluidMedium.from_name_or_dict("seawater", depth_m=20.0)
    sw_shallow = FluidMedium.from_name_or_dict("seawater", depth_m=0.2)

    p_bol_smooth = solve_bemt_point(marine_smooth, rpm=3200.0, v_inf=0.0, medium=sw_deep)
    p_cr_smooth = solve_bemt_point(marine_smooth, rpm=3200.0, v_inf=2.0, medium=sw_deep)
    p_cr_rough = solve_bemt_point(marine_rough, rpm=3200.0, v_inf=2.0, medium=sw_deep)
    p_shallow = solve_bemt_point(marine_smooth, rpm=4600.0, v_inf=0.0, medium=sw_shallow)
    p_deep_hi = solve_bemt_point(marine_smooth, rpm=4600.0, v_inf=0.0, medium=sw_deep)

    assert p_bol_smooth["T_rotor_N"] > 20.0
    assert p_bol_smooth["T_duct_N"] > 10.0  # Duct contributes positive bollard thrust!
    assert p_cr_smooth["eta_0"] > p_cr_rough["eta_0"]  # Rougher blades lose efficiency!
    assert p_shallow["min_cav_margin"] < p_deep_hi["min_cav_margin"]  # Deeper water suppresses cavitation!

    # Open aerial UAV rotor
    uav_rotor = RotorDesign(
        n_blades=2, diameter_mm=254.0, hub_dia_mm=22.0, duct_id_mm=None,
        pd_07=0.55, ear=0.14, t_root_mm=3.5, t_tip_mm=1.0, blade_shape="elliptic",
    )
    air = FluidMedium.from_name_or_dict("air")
    p_air = solve_bemt_point(uav_rotor, rpm=7500.0, v_inf=0.0, medium=air)
    assert p_air["ducted"] is False
    assert p_air["T_duct_N"] == 0.0
    assert p_air["T_total_N"] > 2.0
    assert p_air["min_cav_margin"] is None  # Gas medium skips liquid cavitation check!

    # Full solver GradeCard + plot + JSON
    prop_cfg = {
        "medium": "seawater",
        "depth_m": 5.0,
        "n_blades": 4,
        "diameter_mm": 96.0,
        "hub_dia_mm": 28.0,
        "duct_id_mm": 100.0,
        "pd_07": 1.05,
        "rpm_continuous": 3200.0,
        "rpm_peak": 4400.0,
        "cruise_speed_mps": 2.0,
        "drive_pin": {"pin_dia_mm": 2.0, "shaft_dia_mm": 8.0, "cradle_engagement_each_side_mm": 3.0},
    }
    design = _make_design(tmp_path, fluids={"propeller": prop_cfg})
    cards = run_propeller_lab_solver(design, tmp_path / "prop_out")
    assert len(cards) == 1
    assert cards[0].check_id == "prop.bemt_and_structural_fea"
    assert cards[0].raw["material_matrix"]["n_pass"] >= 1
    assert (tmp_path / "prop_out" / "propeller_lab_report.png").exists()
    assert (tmp_path / "prop_out" / "propeller_lab_results.json").exists()

    # Standalone `env-prop` CLI smoke test (aerial quick sizing)
    rc = cmd_prop([
        "--medium", "air", "--diameter-mm", "220", "--blades", "3",
        "--rpm", "6500", "--out", str(tmp_path / "cli_prop"),
    ])
    assert rc == 0
    assert (tmp_path / "cli_prop" / "propeller_lab_report.png").exists()
