"""Adversarial & Positive B-Rep Proof Tests for the Retention Audit Anti-Gamification Gate.

Tests all 3 layers promoted into `Environment/`:
  1. Explicit Clamp Force-Source & Compliance Proof (`solvers.retention_joint_proof`):
     - Missing `clamp_fasteners` & `clamp_band` -> FAIL (`MISSING_CLAMP_FORCE_SOURCE`)
     - Valid 2-piece clamshell tube clamp (>= 180 deg wrap, liner gap, 0.60 mm split preload gap, 4x M4 bolts, SF >= 2.0) -> PASS
     - Dead-flush 0.0 mm split gap 2-piece clamshell -> FAIL (`RIGID_UNSPLIT_CLAMP`)
     - Rigid unbroken 360-deg cylinder pretending to be a 1-piece clamp -> FAIL (`RIGID_UNSPLIT_CLAMP`)
     - Real 1-piece split collar with radial relief slit kerf + pinch bolt -> PASS
     - Hose clamp with >= 300 deg `clamp_band` vs partial < 180 deg band -> PASS vs FAIL (`INCOMPLETE_CLAMP_BAND`)
     - Insufficient axial slip-friction SF < 2.0 -> FAIL (`INSUFFICIENT_CLAMP_SLIP_SF`)
  2. Mechanism-Specific B-Rep Escape & Overlap Proofs:
     - Blind aft spinner cap (`prop_nut_clamped`) with no nut behind it -> FAIL (`UNBACKED_DECLARED_JOINT`); with modeled M8 nut behind flange -> PASS
     - Smooth slip-fit bezel ring (`bayonet_lock`) with open +X pull-off -> FAIL (`UNBACKED_DECLARED_JOINT`); with bayonet shoulder blocking +X -> PASS
     - Coaxial `factory_thread` seated vs floating -> PASS vs FAIL
     - `vhb_nonmagnetic_mount` valid small compass vs heavy > 50 g block vs floating -> PASS vs FAIL (`ADHESIVE_MASS_CAP_EXCEEDED` / `UNBACKED_DECLARED_JOINT`)
  3. Human-Lock Quarantine (`env_core.requirements_lock`) & Readiness Dossier Quarantine Table (`env_core.dossier`).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import trimesh
import yaml

from env_core.coverage import evaluate_coverage
from env_core.dossier import generate_dossier
from env_core.registry import REGISTRY
from env_core.requirements_lock import evaluate_requirements_integrity, write_requirements_lock
from env_core.schema import DesignIR, GradeCard, Status, Tier
from solvers.retention_joint_proof import verify_declared_joints_against_meshes


ENV_ROOT = Path(__file__).resolve().parent.parent
GENERIC_ROV_YAML = ENV_ROOT / "examples" / "generic_rov.yaml"


def _make_x_tube(x0: float, x1: float, r_outer: float, r_inner: float = 0.0, sections: int = 48) -> trimesh.Trimesh:
    """Create a cylinder or hollow tube aligned with the X axis spanning [x0, x1]."""
    length = x1 - x0
    if r_inner > 0.0:
        m = trimesh.creation.annulus(r_min=r_inner, r_max=r_outer, height=length, sections=sections)
    else:
        m = trimesh.creation.cylinder(radius=r_outer, height=length, sections=sections)
    # trimesh cylinders are along Z centered at 0 -> rotate +90 deg around Y to align with +X
    rot = trimesh.transformations.rotation_matrix(math.pi / 2.0, [0, 1, 0])
    m.apply_transform(rot)
    m.apply_translation([0.5 * (x0 + x1), 0.0, 0.0])
    return m


def _make_x_arc_shell(
    x0: float,
    x1: float,
    r_inner: float,
    r_outer: float,
    ang_start_deg: float,
    ang_end_deg: float,
    *,
    z_offset: float = 0.0,
    n_seg: int = 36,
) -> trimesh.Trimesh:
    """Pure-NumPy watertight cylindrical arc sector aligned with X (for clamshell halves / split collars)."""
    angles = np.linspace(math.radians(ang_start_deg), math.radians(ang_end_deg), n_seg + 1)
    ca, sa = np.cos(angles), np.sin(angles)

    # 4 rings of (n_seg + 1) vertices:
    #   0: x0 inner, 1: x0 outer, 2: x1 inner, 3: x1 outer
    m = n_seg + 1
    v_0i = np.column_stack([np.full(m, x0), r_inner * ca, r_inner * sa + z_offset])
    v_0o = np.column_stack([np.full(m, x0), r_outer * ca, r_outer * sa + z_offset])
    v_1i = np.column_stack([np.full(m, x1), r_inner * ca, r_inner * sa + z_offset])
    v_1o = np.column_stack([np.full(m, x1), r_outer * ca, r_outer * sa + z_offset])
    verts = np.vstack([v_0i, v_0o, v_1i, v_1o])

    off_0i, off_0o, off_1i, off_1o = 0, m, 2 * m, 3 * m
    faces: list[list[int]] = []
    for k in range(n_seg):
        # Outer cylindrical wall (+radial normal)
        a, b, c, d = off_0o + k, off_0o + k + 1, off_1o + k + 1, off_1o + k
        faces.extend([[a, c, b], [a, d, c]])
        # Inner cylindrical wall (-radial normal)
        a, b, c, d = off_0i + k, off_0i + k + 1, off_1i + k + 1, off_1i + k
        faces.extend([[a, b, c], [a, c, d]])
        # x0 endcap (-X normal)
        a, b, c, d = off_0i + k, off_0o + k, off_0o + k + 1, off_0i + k + 1
        faces.extend([[a, b, c], [a, c, d]])
        # x1 endcap (+X normal)
        a, b, c, d = off_1i + k, off_1o + k, off_1o + k + 1, off_1i + k + 1
        faces.extend([[a, c, b], [a, d, c]])

    # Start-angle and end-angle flat radial split faces!
    faces.extend([
        [off_0i, off_1i, off_1o], [off_0i, off_1o, off_0o],
        [off_0i + n_seg, off_1o + n_seg, off_1i + n_seg], [off_0i + n_seg, off_0o + n_seg, off_1o + n_seg],
    ])
    mesh = trimesh.Trimesh(vertices=verts, faces=np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(mesh)
    return mesh


def _make_z_bolt(x: float, y: float, z0: float, z1: float, r: float = 2.0) -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=r, height=z1 - z0, sections=16)
    m.apply_translation([x, y, 0.5 * (z0 + z1)])
    return m


def test_clamp_missing_force_source_and_low_slip_sf() -> None:
    """Clamp with no clamp_fasteners/clamp_band OR insufficient axial slip SF must FAIL."""
    res_missing = verify_declared_joints_against_meshes(
        [{"a": "WTE_Tube", "b": "Nose_Bezel", "mechanism": "flange_clamped"}],
        meshes=None,
    )
    assert res_missing["pass"] is False
    assert res_missing["joints"][0]["code"] == "MISSING_CLAMP_FORCE_SOURCE"

    res_low_sf = verify_declared_joints_against_meshes(
        [{
            "a": "WTE_Tube",
            "b": "Shell_Upper",
            "mechanism": "clamshell_tube_clamp",
            "clamp_fasteners": ["Screw_M2_1"],  # ~110 N * mu 0.15 = 16.5 N slip << 200 N axial load!
            "axial_load_n": 200.0,
        }],
        meshes=None,
    )
    assert res_low_sf["pass"] is False
    assert res_low_sf["joints"][0]["code"] == "INSUFFICIENT_CLAMP_SLIP_SF"


def test_twopiece_clamshell_valid_vs_zero_split_gap() -> None:
    """Valid 2-piece clamshell with 0.60mm split gap + 4x M4 bolts PASSES; 0.0mm dead-flush seam FAILS."""
    tube = _make_x_tube(-80.0, 80.0, r_outer=56.0, r_inner=50.0)
    # Upper and lower halves around R=57.5 (1.5mm EPDM liner) with 0.60mm split gap (+0.30 / -0.30 Z)
    upper_ok = _make_x_arc_shell(-30.0, 30.0, r_inner=57.5, r_outer=72.0, ang_start_deg=0.0, ang_end_deg=180.0, z_offset=+0.30)
    lower_ok = _make_x_arc_shell(-30.0, 30.0, r_inner=57.5, r_outer=72.0, ang_start_deg=180.0, ang_end_deg=360.0, z_offset=-0.30)
    # 4x M4 equator bolts physically spanning across Z=0 through both halves at Y=±65, X=±15
    bolts = {
        "Screw_Clamp_M4_1": _make_z_bolt(-15.0, +65.0, -10.0, +10.0, r=2.0),
        "Screw_Clamp_M4_2": _make_z_bolt(+15.0, +65.0, -10.0, +10.0, r=2.0),
        "Screw_Clamp_M4_3": _make_z_bolt(-15.0, -65.0, -10.0, +10.0, r=2.0),
        "Screw_Clamp_M4_4": _make_z_bolt(+15.0, -65.0, -10.0, +10.0, r=2.0),
    }

    dj = {
        "a": "WTE_Tube",
        "b": "Clamshell_Upper",
        "mechanism": "clamshell_tube_clamp",
        "clamp_mate": "Clamshell_Lower",
        "clamp_fasteners": list(bolts.keys()),
        "liner_mm": 1.5,
        "axial_load_n": 180.0,
    }
    meshes_ok = {"WTE_Tube": tube, "Clamshell_Upper": upper_ok, "Clamshell_Lower": lower_ok, **bolts}
    res_ok = verify_declared_joints_against_meshes([dj], meshes=meshes_ok)
    assert res_ok["pass"] is True, f"Valid 2-piece clamshell should PASS, got: {res_ok['joints']}"
    assert "split gap" in res_ok["joints"][0]["proof_summary"]

    # Now remove split gap (dead-flush Z=0.00 seam) -> MUST FAIL RIGID_UNSPLIT_CLAMP!
    upper_zero = _make_x_arc_shell(-30.0, 30.0, r_inner=57.5, r_outer=72.0, ang_start_deg=0.0, ang_end_deg=180.0, z_offset=0.0)
    lower_zero = _make_x_arc_shell(-30.0, 30.0, r_inner=57.5, r_outer=72.0, ang_start_deg=180.0, ang_end_deg=360.0, z_offset=0.0)
    meshes_bad = {"WTE_Tube": tube, "Clamshell_Upper": upper_zero, "Clamshell_Lower": lower_zero, **bolts}
    res_bad = verify_declared_joints_against_meshes([dj], meshes=meshes_bad)
    assert res_bad["pass"] is False
    assert res_bad["joints"][0]["code"] == "RIGID_UNSPLIT_CLAMP"


def test_single_piece_rigid_cylinder_rejected_vs_slit_collar_and_hose_band() -> None:
    """Rigid unbroken 360-deg cylinder MUST FAIL; real radial relief slit + bolt or >=300-deg band PASSES."""
    tube = _make_x_tube(-50.0, 50.0, r_outer=25.0, r_inner=20.0)

    # 1. Fake rigid unbroken 360-deg cylinder + bolt
    rigid_ring = _make_x_tube(-15.0, 15.0, r_outer=33.0, r_inner=25.4)
    pinch_bolt = _make_z_bolt(0.0, 29.0, -8.0, 8.0, r=2.0)
    dj_collar = {
        "a": "Tube",
        "b": "Collar",
        "mechanism": "split_collar_clamp",
        "clamp_fasteners": ["Screw_Pinch_M4"],
        "axial_load_n": 30.0,
    }
    res_rigid = verify_declared_joints_against_meshes([dj_collar], meshes={"Tube": tube, "Collar": rigid_ring, "Screw_Pinch_M4": pinch_bolt})
    assert res_rigid["pass"] is False
    assert res_rigid["joints"][0]["code"] == "RIGID_UNSPLIT_CLAMP"

    # 2. Real 1-piece split collar with 10-deg radial relief slit (centered at Y=+29, Z=0 -> -5..+5 deg open) + pinch bolt
    slit_collar = _make_x_arc_shell(-15.0, 15.0, r_inner=25.4, r_outer=33.0, ang_start_deg=5.0, ang_end_deg=355.0)
    res_slit = verify_declared_joints_against_meshes([dj_collar], meshes={"Tube": tube, "Collar": slit_collar, "Screw_Pinch_M4": pinch_bolt})
    assert res_slit["pass"] is True, f"Valid 1-piece split collar should PASS, got: {res_slit['joints']}"

    # 3. Hose clamp with real >= 300-deg clamp_band vs incomplete 120-deg fake band
    band_full = _make_x_arc_shell(-8.0, 8.0, r_inner=33.2, r_outer=34.4, ang_start_deg=0.0, ang_end_deg=340.0)
    band_short = _make_x_arc_shell(-8.0, 8.0, r_inner=33.2, r_outer=34.4, ang_start_deg=0.0, ang_end_deg=120.0)
    dj_hose = {"a": "Tube", "b": "Collar", "mechanism": "hose_clamp", "clamp_band": "Clamp_Band_SS", "axial_load_n": 80.0}

    res_hose_ok = verify_declared_joints_against_meshes([dj_hose], meshes={"Tube": tube, "Collar": slit_collar, "Clamp_Band_SS": band_full})
    assert res_hose_ok["pass"] is True, f"Valid hose clamp band should PASS, got: {res_hose_ok['joints']}"

    res_hose_bad = verify_declared_joints_against_meshes([dj_hose], meshes={"Tube": tube, "Collar": slit_collar, "Clamp_Band_SS": band_short})
    assert res_hose_bad["pass"] is False
    assert res_hose_bad["joints"][0]["code"] == "INCOMPLETE_CLAMP_BAND"


def test_6dir_escape_proof_catches_blind_spinner_and_slipfit_ring() -> None:
    """Blind aft spinner & smooth slip-fit bezel MUST FAIL 6-dir escape proof; physically captured versions PASS."""
    # Scenario A: Motor_AftSpinner seated flush behind Ref_Propeller_Hub at X=-245 (extending to -275)
    hub = _make_x_tube(-245.0, -210.0, r_outer=18.0, r_inner=4.0)
    spinner = _make_x_tube(-275.0, -245.0, r_outer=16.0, r_inner=5.0)
    dj_spin = {"a": "Ref_Propeller_Hub", "b": "Motor_AftSpinner", "mechanism": "prop_nut_clamped"}

    # Without any nut/stop behind spinner (-X is completely open!) -> MUST FAIL UNBACKED_DECLARED_JOINT!
    res_unbacked = verify_declared_joints_against_meshes([dj_spin], meshes={"Ref_Propeller_Hub": hub, "Motor_AftSpinner": spinner})
    assert res_unbacked["pass"] is False
    assert res_unbacked["joints"][0]["code"] == "UNBACKED_DECLARED_JOINT"
    assert "-X" in res_unbacked["joints"][0]["proof_summary"]

    # Now model an actual M8 prop locknut + washer physically behind the spinner flange at X=[-282, -275.5]
    # plus central motor shaft running through the bore blocking ±Y/±Z!
    shaft = _make_x_tube(-282.0, -205.0, r_outer=4.0)
    prop_nut = _make_x_tube(-282.0, -275.5, r_outer=10.0, r_inner=4.0)
    res_captured = verify_declared_joints_against_meshes(
        [dj_spin],
        meshes={"Ref_Propeller_Hub": hub, "Motor_AftSpinner": spinner, "Motor_Shaft": shaft, "Nut_Prop_M8": prop_nut},
    )
    assert res_captured["pass"] is True, f"Nut-retained spinner should PASS, got: {res_captured['joints']}"

    # Scenario B: Smooth slip-fit Nose_Bezel_Fairing on Ref_WTE_Flange_Fore (+X open) vs real bayonet stop shoulder
    flange = _make_x_tube(180.0, 200.0, r_outer=56.0, r_inner=48.0)
    bezel_ring = _make_x_tube(190.0, 210.0, r_outer=64.0, r_inner=56.3)
    dj_bay = {"a": "Ref_WTE_Flange_Fore", "b": "Nose_Bezel_Fairing", "mechanism": "bayonet_lock"}

    res_slip = verify_declared_joints_against_meshes([dj_bay], meshes={"Ref_WTE_Flange_Fore": flange, "Nose_Bezel_Fairing": bezel_ring})
    assert res_slip["pass"] is False
    assert res_slip["joints"][0]["code"] == "UNBACKED_DECLARED_JOINT"

    # Add physical bayonet locking collar/pins blocking both +X and -X travel
    front_stop = _make_x_tube(210.5, 215.0, r_outer=62.0, r_inner=54.0)
    rear_stop = _make_x_tube(185.0, 189.5, r_outer=62.0, r_inner=54.0)
    res_bay_ok = verify_declared_joints_against_meshes(
        [dj_bay],
        meshes={"Ref_WTE_Flange_Fore": flange, "Nose_Bezel_Fairing": bezel_ring, "Bayonet_Front_Stop": front_stop, "Bayonet_Rear_Stop": rear_stop},
    )
    assert res_bay_ok["pass"] is True, f"Physically captured bayonet ring should PASS, got: {res_bay_ok['joints']}"


def test_adhesive_contact_mass_cap_and_factory_thread_overlap() -> None:
    """Verify adhesive >=50 mm^2 contact + <=50 g cap, and factory_thread coaxial proximity."""
    sled = trimesh.creation.box(extents=[120.0, 60.0, 6.0])
    # Small 20x20x5 mm compass (2.4 g) seated 0.3 mm above sled (+Z face of sled at Z=+3.0 -> compass Z=[3.3, 8.3])
    compass_ok = trimesh.creation.box(extents=[20.0, 20.0, 5.0])
    compass_ok.apply_translation([0.0, 0.0, 5.8])
    dj_vhb = {"a": "Sled", "b": "Compass", "mechanism": "vhb_nonmagnetic_mount"}
    res_ok = verify_declared_joints_against_meshes([dj_vhb], meshes={"Sled": sled, "Compass": compass_ok})
    assert res_ok["pass"] is True, f"Small flush VHB compass should PASS, got: {res_ok['joints']}"

    # Heavy 150 g brick -> FAIL ADHESIVE_MASS_CAP_EXCEEDED
    dj_heavy = dict(dj_vhb, mass_g=150.0)
    res_heavy = verify_declared_joints_against_meshes([dj_heavy], meshes={"Sled": sled, "Compass": compass_ok})
    assert res_heavy["pass"] is False
    assert res_heavy["joints"][0]["code"] == "ADHESIVE_MASS_CAP_EXCEEDED"

    # Floating compass 4 mm above sled -> FAIL UNBACKED_DECLARED_JOINT
    compass_float = trimesh.creation.box(extents=[20.0, 20.0, 5.0])
    compass_float.apply_translation([0.0, 0.0, 9.5])
    res_float = verify_declared_joints_against_meshes([dj_vhb], meshes={"Sled": sled, "Compass": compass_float})
    assert res_float["pass"] is False
    assert res_float["joints"][0]["code"] == "UNBACKED_DECLARED_JOINT"

    # Factory thread: seated penetrator vs floating penetrator
    endcap = _make_x_tube(-10.0, 0.0, r_outer=50.0)
    pen_ok = _make_x_tube(-18.0, 5.0, r_outer=5.0)
    pen_far = _make_x_tube(-40.0, -25.0, r_outer=5.0)
    dj_th = {"a": "Endcap", "b": "Penetrator", "mechanism": "factory_thread"}
    assert verify_declared_joints_against_meshes([dj_th], meshes={"Endcap": endcap, "Penetrator": pen_ok})["pass"] is True
    assert verify_declared_joints_against_meshes([dj_th], meshes={"Endcap": endcap, "Penetrator": pen_far})["pass"] is False


def test_lockfile_quarantine_and_dossier_declared_joints_table(tmp_path: Path) -> None:
    """Adding or tampering with `declared_joints` after `env-lock` must FAIL, and Dossier must render quarantine table."""
    cfg_data = yaml.safe_load(GENERIC_ROV_YAML.read_text(encoding="utf-8"))
    ret_cfg_path = tmp_path / "retention_config.json"
    ret_cfg_data = {
        "ground_bodies": ["WTE_Tube"],
        "declared_joints": [
            {
                "a": "WTE_Tube",
                "b": "Clamshell_Upper",
                "mechanism": "clamshell_tube_clamp",
                "clamp_mate": "Clamshell_Lower",
                "clamp_fasteners": ["Screw_Clamp_M4_1", "Screw_Clamp_M4_2"],
                "split_gap_mm": 0.60,
                "liner_mm": 1.5,
                "note": "Split tube clamp",
            }
        ],
    }
    ret_cfg_path.write_text(json.dumps(ret_cfg_data, indent=2), encoding="utf-8")
    cfg_data.setdefault("mechanical", {})["retention_config"] = "retention_config.json"
    mp = tmp_path / "system.yaml"
    mp.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    # 1. Lock clean project -> MATCH + PASS
    design = DesignIR.load(mp)
    lp = write_requirements_lock(design)
    st1, _, _, raw1 = evaluate_requirements_integrity(design, lock_path=lp)
    assert st1 == Status.PASS and raw1["lock_state"] == "MATCH"
    assert raw1["declared_joints_count"] == 1 and raw1["declared_joints_sha256"]

    # 2. Secretly append a new unapproved `flange_clamped` declared joint -> MUST FAIL vs lockfile!
    ret_cfg_data["declared_joints"].append(
        {"a": "WTE_Tube", "b": "Nose_Bezel_Fairing", "mechanism": "flange_clamped", "note": "Sneaky slip-fit ring"}
    )
    ret_cfg_path.write_text(json.dumps(ret_cfg_data, indent=2), encoding="utf-8")
    st2, _, culprits2, raw2 = evaluate_requirements_integrity(DesignIR.load(mp), lock_path=lp)
    assert st2 == Status.FAIL and raw2["loosened_count"] >= 1
    assert any("Nose_Bezel_Fairing" in c.entity for c in culprits2)

    # 3. Render Readiness Dossier -> verify dedicated Declared Joints Human Sign-Off Quarantine table appears!
    cov = evaluate_coverage(DesignIR.load(mp), [], REGISTRY)
    html_path = generate_dossier(DesignIR.load(mp), [], cov, tmp_path / "dossier_out")
    html_txt = html_path.read_text(encoding="utf-8")
    assert "Non-Bolted Declared Joints" in html_txt
    assert "Clamshell_Upper" in html_txt
    assert "LOCKED" in html_txt
    assert "UNAPPROVED" in html_txt
    assert "NONE DECLARED" in html_txt


def test_reqs_studio_declared_joints_tab_selective_lock_and_remove(tmp_path: Path) -> None:
    """Requirements Studio must support selective declared-joint lock sign-off and safe joint removal."""
    from env_core.reqs_studio import build_requirements_state, remove_declared_joint

    cfg_data = yaml.safe_load(GENERIC_ROV_YAML.read_text(encoding="utf-8"))
    ret_cfg_path = tmp_path / "retention_config.json"
    ret_cfg_data = {
        "ground_bodies": ["WTE_Tube"],
        "declared_joints": [
            {
                "a": "WTE_Tube",
                "b": "Clamshell_Upper",
                "mechanism": "clamshell_tube_clamp",
                "clamp_mate": "Clamshell_Lower",
                "clamp_fasteners": ["Screw_Clamp_M4_1", "Screw_Clamp_M4_2"],
                "split_gap_mm": 0.60,
                "liner_mm": 1.5,
            },
            {
                "a": "WTE_Tube",
                "b": "Nose_Bezel_SlipFit",
                "mechanism": "flange_clamped",
                "note": "Missing force source!",
            },
        ],
    }
    ret_cfg_path.write_text(json.dumps(ret_cfg_data, indent=2), encoding="utf-8")
    cfg_data.setdefault("mechanical", {})["retention_config"] = "retention_config.json"
    mp = tmp_path / "system.yaml"
    mp.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    # Selectively approve ONLY the passing clamp joint — leave the failing slip-fit ring quarantined!
    design = DesignIR.load(mp)
    write_requirements_lock(design, approved_joint_keys=["WTE_Tube|Clamshell_Upper"])

    st1 = build_requirements_state(mp)
    dj1 = st1["declared_joints"]
    assert dj1["exists"] is True
    assert dj1["total"] == 2
    assert dj1["locked_count"] == 1
    assert dj1["unapproved_count"] == 1
    assert dj1["brep_fail_count"] == 1  # Nose_Bezel_SlipFit fails MISSING_CLAMP_FORCE_SOURCE immediately!
    by_b = {it["b"]: it for it in dj1["items"]}
    assert by_b["Clamshell_Upper"]["lock_status"] == "LOCKED"
    assert by_b["Nose_Bezel_SlipFit"]["lock_status"] == "UNAPPROVED"
    assert by_b["Nose_Bezel_SlipFit"]["brep_code"] == "MISSING_CLAMP_FORCE_SOURCE"

    # Now remove the bogus slip-fit ring cleanly -> backup created + lockfile immediately returns to MATCH!
    rem = remove_declared_joint(mp, "WTE_Tube|Nose_Bezel_SlipFit")
    assert rem["removed"] is True
    assert Path(rem["backup_path"]).exists()
    st2 = rem["state"]
    assert st2["declared_joints"]["total"] == 1
    assert st2["declared_joints"]["locked_count"] == 1
    assert st2["declared_joints"]["unapproved_count"] == 0
    assert st2["integrity"]["lock_state"] == "MATCH"
