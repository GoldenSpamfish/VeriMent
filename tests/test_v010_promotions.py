"""Focused unit tests for v0.10.0 promoted fixes and Bambu slicing/preview helpers."""

from __future__ import annotations

import json
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from cad_adapters.solidcraft.engine import bambu_print as bp
from cad_adapters.solidcraft.engine.gcode_preview import render_gcode_3d_preview
from env_core.schema import DesignIR, Status
from solvers.software_stack_audit import run_software_stack_audit


def test_software_stack_audit_unknown_peripheral_fails_cleanly_without_keyerror(tmp_path: pathlib.Path) -> None:
    yaml_path = tmp_path / "system.yaml"
    yaml_path.write_text(
        """
project:
  name: "Unknown Peripheral Test"
  domain: general
software:
  controller: "rp2040_mcu"
  firmware: "custom_rtos"
  sim_fidelity: "COMPILED_SITL"
  controller_supply_v: 3.3
  peripherals:
    - "totally_unknown_sensor_xyz"
""",
        encoding="utf-8",
    )
    design = DesignIR.load(yaml_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = run_software_stack_audit(design, out_dir)
    assert len(cards) == 1
    card = cards[0]
    assert card.status == Status.FAIL
    assert any("totally_unknown_sensor_xyz" in c.entity or "totally_unknown_sensor_xyz" in c.message for c in card.culprits)
    assert (out_dir / "software_compatibility_matrix.png").exists()


def test_software_stack_audit_rp2040_ina219_xl330_pi_hq_csi(tmp_path: pathlib.Path) -> None:
    yaml_path = tmp_path / "system.yaml"
    yaml_path.write_text(
        """
project:
  name: "RP2040 Companion Stack Test"
  domain: general
software:
  controller: "rp2040_mcu"
  companion: "raspberry_pi_cm4"
  firmware: "custom_rtos"
  sim_fidelity: "COMPILED_SITL"
  controller_supply_v: 3.3
  required_modes:
    - "battery_health_monitor"
    - "servo_position_loop"
    - "optical_capture"
  custom_modes:
    - id: "servo_position_loop"
      title: "Servo Position Loop"
      required_states: ["actuator_pos_deg", "actuator_load_pct"]
    - id: "optical_capture"
      title: "Optical Capture"
      required_states: ["camera_video_feed"]
  peripherals:
    - "ina219_power_monitor"
    - "xl330_m288_t"
    - "pi_hq_camera_csi"
""",
        encoding="utf-8",
    )
    design = DesignIR.load(yaml_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = run_software_stack_audit(design, out_dir)
    assert len(cards) == 1
    assert cards[0].status == Status.PASS, f"Unexpected culprits: {cards[0].culprits}"
    assert (out_dir / "software_compatibility_matrix.png").exists()


def test_paint_3mf_supports_injects_enforcer_only_in_region_and_downward_faces(tmp_path: pathlib.Path) -> None:
    # Build a synthetic 3MF with:
    # - Triangle 0: downward overhang at (10, 10, 8) -> inside region -> painted
    # - Triangle 1: downward overhang at (60, 60, 8) -> outside region -> NOT painted
    # - Triangle 2: upward face at (10, 10, 12) -> wrong normal (+Z) -> NOT painted
    model_xml = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">
  <resources>
    <object id="1" type="model">
      <mesh>
        <vertices>
          <vertex x="8" y="8" z="8"/>
          <vertex x="12" y="8" z="8"/>
          <vertex x="10" y="12" z="8"/>
          <vertex x="58" y="58" z="8"/>
          <vertex x="62" y="58" z="8"/>
          <vertex x="60" y="62" z="8"/>
          <vertex x="8" y="8" z="12"/>
          <vertex x="12" y="8" z="12"/>
          <vertex x="10" y="12" z="12"/>
        </vertices>
        <triangles>
          <triangle v1="0" v2="2" v3="1"/>
          <triangle v1="3" v2="5" v3="4"/>
          <triangle v1="6" v2="7" v3="8"/>
        </triangles>
      </mesh>
    </object>
  </resources>
  <build>
    <item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>
  </build>
</model>
"""
    in_3mf = tmp_path / "part.3mf"
    out_3mf = tmp_path / "part_painted.3mf"
    with zipfile.ZipFile(in_3mf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("3D/3dmodel.model", model_xml)

    res = bp.paint_3mf_supports(
        in_3mf,
        out_3mf,
        regions=[{"xmin": 0.0, "xmax": 20.0, "ymin": 0.0, "ymax": 20.0, "zmin": 2.0, "zmax": 20.0}],
    )
    assert res["total_triangles"] == 3
    assert res["painted_triangles"] == 1

    with zipfile.ZipFile(out_3mf, "r") as zf:
        out_xml = zf.read("3D/3dmodel.model").decode("utf-8")
    assert "ns0:" not in out_xml
    root = ET.fromstring(out_xml)
    tris = [el for el in root.iter() if el.tag.endswith("triangle")]
    assert len(tris) == 3
    assert tris[0].attrib.get("paint_supports") == "4"
    assert "paint_supports" not in tris[1].attrib
    assert "paint_supports" not in tris[2].attrib


def test_slice_for_bambu_multi_material_interface_and_wipe_tower(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stl_in = tmp_path / "part.stl"
    stl_in.write_text("solid empty\nendsolid empty\n", encoding="utf-8")
    out_3mf = tmp_path / "out.gcode.3mf"

    bs_exe = tmp_path / "bambu-studio.exe"
    bs_exe.write_text("", encoding="utf-8")
    bs_root = tmp_path / "bs_res"
    bs_root.mkdir()

    monkeypatch.setattr(bp, "_find_bambu_studio", lambda: (bs_exe, bs_root))
    monkeypatch.setattr(
        bp,
        "resolve_bambu_preset",
        lambda root, name, kind: {
            "name": name,
            "type": kind,
            "chamber_temperatures": ["60"] if "ASA" in name else ["0"],
        },
    )
    monkeypatch.setattr(bp, "resolve_printer_model_id", lambda root, cfg: "O1D")

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        pp_arg = cmd[cmd.index("--load-settings") + 1].split(";")[1]
        captured["process_cfg"] = json.loads(pathlib.Path(pp_arg).read_text(encoding="utf-8"))
        captured["filaments_arg"] = cmd[cmd.index("--load-filaments") + 1]
        with zipfile.ZipFile(out_3mf, "w") as zf:
            zf.writestr(
                "Metadata/slice_info.config",
                '<config><plate><metadata key="printer_model_id" value=""/></plate></config>',
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(bp.subprocess, "run", fake_run)

    bp.slice_for_bambu(
        stl_in,
        out_3mf,
        machine="Bambu Lab H2D 0.4 nozzle",
        process="0.20mm Standard @BBL H2D",
        filament="Generic ASA @BBL H2D",
        interface_filament="Generic HIPS @BBL H2D",
        support_type="normal(manual)",
        support_interface_layers=2,
        support_z_distance=0.0,
        wipe_tower_xy=(175.0, 240.0),
    )

    p_cfg = captured["process_cfg"]
    assert p_cfg["enable_support"] == "1"
    assert p_cfg["support_type"] == "normal(manual)"
    assert p_cfg["support_filament"] == "1"
    assert p_cfg["support_interface_filament"] == "2"
    assert p_cfg["support_top_z_distance"] == "0.0"
    assert p_cfg["support_bottom_z_distance"] == "0.0"
    assert p_cfg["support_interface_top_layers"] == "2"
    assert p_cfg["support_interface_bottom_layers"] == "2"
    assert p_cfg["support_interface_spacing"] == "0"
    assert p_cfg["enable_prime_tower"] == "1"
    assert p_cfg["wipe_tower_x"] == ["175.0"]
    assert p_cfg["wipe_tower_y"] == ["240.0"]
    assert ";" in captured["filaments_arg"]


def test_render_gcode_3d_preview_synthetic_gcode_3mf(tmp_path: pathlib.Path) -> None:
    gcode = "\n".join(
        [
            "G90",
            "M83",
            "M620 S0A H-1",
            "; FEATURE: Outer wall",
            "G1 Z0.2 F1200",
            "G1 X10 Y10 E0",
            "G1 X40 Y10 E1.2",
            "G1 X40 Y40 E1.2",
            "G1 X10 Y40 E1.2",
            "G1 X10 Y10 E1.2",
            "; FEATURE: Bridge",
            "G1 Z5.0 F1200",
            "G1 X15 Y15 E0",
            "G1 X35 Y35 E1.0",
            "; FEATURE: Support",
            "G1 Z2.0 F1200",
            "G1 X5 Y5 E0",
            "G1 X25 Y5 E0.8",
            "M620 S1A H-1",
            "; FEATURE: Support interface",
            "G1 Z4.6 F1200",
            "G1 X14 Y14 E0",
            "G1 X36 Y14 E0.8",
        ]
    )
    in_3mf = tmp_path / "sliced.gcode.3mf"
    with zipfile.ZipFile(in_3mf, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)

    out_png = tmp_path / "preview.png"
    res = render_gcode_3d_preview(in_3mf, out_png, width=640, height=480)
    assert out_png.exists()
    assert res["width"] == 640
    assert res["height"] == 480
    assert res["segments_rendered"] == 7
    assert res["tool_ids"] == [0, 1]
    assert set(res["feature_counts"].keys()) == {"Outer wall", "Bridge", "Support", "Support interface"}

    arr = np.asarray(Image.open(out_png).convert("RGB"))
    assert arr.shape == (480, 640, 3)
    view = arr[: 480 - 38]
    bg_mask = (view[:, :, 0] == 20) & (view[:, :, 1] == 20) & (view[:, :, 2] == 20)
    assert int(np.sum(~bg_mask)) > 100


def test_calculix_solver_env_pins_equation_solver_for_constraint_cards(tmp_path: pathlib.Path) -> None:
    from solvers.calculix_fea import calculix_deck_uses_equation_solver, calculix_solver_env_for_deck

    mesh_inc = tmp_path / "mesh.inc"
    mesh_inc.write_text("*NODE, NSET=NALL\n1, 0.0, 0.0, 0.0\n", encoding="utf-8")
    plain_inp = tmp_path / "plain.inp"
    plain_inp.write_text("*INCLUDE, INPUT=mesh.inc\n*STEP\n*STATIC\n*END STEP\n", encoding="utf-8")

    assert calculix_deck_uses_equation_solver(plain_inp) is False
    env_plain = calculix_solver_env_for_deck(plain_inp, n_threads=4, base_env={})
    assert env_plain["OMP_NUM_THREADS"] == "4"
    assert env_plain["CCX_NPROC_STIFFNESS"] == "4"
    assert env_plain["CCX_NPROC_EQUATION_SOLVER"] == "1"  # more threads sometimes give a wrong stress

    for card in ("*EQUATION\n2\n1, 1, 1.0, 2, 1, -1.0\n", "*MPC\nBEAM, 1, 2\n", "*RIGID BODY, NSET=NRIG, REF NODE=99\n"):
        deck = tmp_path / "constrained.inp"
        deck.write_text(f"*INCLUDE, INPUT=mesh.inc\n{card}*STEP\n*STATIC\n*END STEP\n", encoding="utf-8")
        assert calculix_deck_uses_equation_solver(deck) is True
        env_con = calculix_solver_env_for_deck(deck, n_threads=4, base_env={"CCX_NPROC_EQUATION_SOLVER": "4"})
        assert env_con["OMP_NUM_THREADS"] == "4"
        assert env_con["CCX_NPROC_STIFFNESS"] == "4"
        assert env_con["CCX_NPROC_EQUATION_SOLVER"] == "1"

    inc_con = tmp_path / "constraints.inc"
    inc_con.write_text("*EQUATION\n2\n1, 1, 1.0, 2, 1, -1.0\n", encoding="utf-8")
    parent_inp = tmp_path / "parent.inp"
    parent_inp.write_text("*INCLUDE, INPUT=constraints.inc\n*STEP\n*STATIC\n*END STEP\n", encoding="utf-8")
    assert calculix_deck_uses_equation_solver(parent_inp) is True
    assert calculix_solver_env_for_deck(parent_inp, n_threads=4, base_env={})["CCX_NPROC_EQUATION_SOLVER"] == "1"


def test_docker_fea_runners_enforce_optimize_netgen_zero_and_spooles_guard() -> None:
    from solvers.calculix_fea import _CONTAINER_CCX_PY
    from solvers.propeller_lab import _build_generic_calculix_script

    for script_src in (_CONTAINER_CCX_PY, _build_generic_calculix_script()):
        assert 'gmsh.option.setNumber("Mesh.OptimizeNetgen", 0)' in script_src
        assert "CCX_NPROC_STIFFNESS" in script_src
        assert "CCX_NPROC_EQUATION_SOLVER" in script_src
        assert "EQUATION" in script_src and "RIGID" in script_src


def test_thin_wall_audit_non_fdm_passthrough_and_sla_tokens(tmp_path: pathlib.Path) -> None:
    import trimesh
    from solvers.thin_wall_audit import DEFAULT_POLICY, is_non_fdm_part, run_thin_wall_audit

    assert "non_fdm_bodies" in DEFAULT_POLICY
    assert "non_fdm_prefixes" in DEFAULT_POLICY
    assert is_non_fdm_part("SLA_Optical_Insert") is True
    assert is_non_fdm_part("Insert", source_file="optical_insert_sla.sc") is True
    assert is_non_fdm_part("Base_SLA_Frame") is True
    assert is_non_fdm_part("CustomPart", policy={"non_fdm_bodies": ["CustomPart"]}) is True
    assert is_non_fdm_part("Resin_Bracket", policy={"non_fdm_prefixes": ["Resin_"]}) is True
    assert is_non_fdm_part("Base_Slab") is False
    assert is_non_fdm_part("Bracket_ASA") is False

    # Elevated bridge box with a large horizontal downward ceiling (>2000 mm^2 at Z=15 mm)
    stl_dir = tmp_path / "parts"
    stl_dir.mkdir()
    elevated = trimesh.creation.box(extents=[60.0, 60.0, 10.0])
    elevated.apply_translation([0.0, 0.0, 20.0])  # Z=[15..25], ceiling area=3600 mm^2 > 2000
    bed_foot = trimesh.creation.box(extents=[10.0, 10.0, 15.0])
    bed_foot.apply_translation([-25.0, -25.0, 7.5])
    combined = trimesh.util.concatenate([elevated, bed_foot])
    stl_path = stl_dir / "Ceiling_Part.stl"
    combined.export(str(stl_path))

    # 1) Standard FDM: must FAIL due to unsupported flat ceiling
    yaml_fdm = tmp_path / "sys_fdm.yaml"
    yaml_fdm.write_text(
        """
project:
  name: "ThinWall FDM Ceiling"
  domain: general
mechanical:
  cad_adapter: step_stl
  stl_files:
    - "parts/Ceiling_Part.stl"
""",
        encoding="utf-8",
    )
    out_fdm = tmp_path / "out_fdm"
    out_fdm.mkdir()
    cards_fdm = run_thin_wall_audit(DesignIR.load(yaml_fdm), out_fdm)
    assert len(cards_fdm) == 1
    assert cards_fdm[0].status == Status.FAIL

    # 2) Listed in non_fdm_bodies: passes flat-ceiling exemption while still auditing min_wall
    yaml_non_fdm = tmp_path / "sys_non_fdm.yaml"
    yaml_non_fdm.write_text(
        """
project:
  name: "ThinWall Non-FDM PassThrough"
  domain: general
mechanical:
  cad_adapter: step_stl
  stl_files:
    - "parts/Ceiling_Part.stl"
  reports:
    thin_wall_audit: "thin_wall_report.json"
  thin_wall_policy:
    non_fdm_bodies:
      - "Ceiling_Part"
""",
        encoding="utf-8",
    )
    out_non = tmp_path / "out_non_fdm"
    out_non.mkdir()
    cards_non = run_thin_wall_audit(DesignIR.load(yaml_non_fdm), out_non)
    assert len(cards_non) == 1
    assert cards_non[0].status != Status.FAIL
    report_json = json.loads((tmp_path / "thin_wall_report.json").read_text(encoding="utf-8"))
    assert len(report_json["parts"]) == 1
    assert report_json["parts"][0]["flat_ceiling_area_mm2"] == 0.0

    # 3) Anti-reward-hacking check: SLA parts STILL fail thin-wall raycast (< 1.5 mm) even when FDM ceiling check is exempted
    wafer_sla = trimesh.creation.box(extents=[30.0, 30.0, 0.9])
    wafer_stl = stl_dir / "SLA_Thin_Plate.stl"
    wafer_sla.export(str(wafer_stl))
    yaml_sla_thin = tmp_path / "sys_sla_thin.yaml"
    yaml_sla_thin.write_text(
        """
project:
  name: "ThinWall SLA Thin Wafer Must Fail"
  domain: general
mechanical:
  cad_adapter: step_stl
  stl_files:
    - "parts/SLA_Thin_Plate.stl"
  reports:
    thin_wall_audit: "thin_wall_sla_report.json"
""",
        encoding="utf-8",
    )
    out_sla = tmp_path / "out_sla"
    out_sla.mkdir()
    cards_sla = run_thin_wall_audit(DesignIR.load(yaml_sla_thin), out_sla)
    assert len(cards_sla) == 1
    assert cards_sla[0].status == Status.FAIL
    sla_json = json.loads((tmp_path / "thin_wall_sla_report.json").read_text(encoding="utf-8"))
    assert sla_json["parts"][0]["min_wall_mm"] < 1.2
