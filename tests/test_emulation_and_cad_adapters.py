"""Tests for VeriMent's Pluggable CAD Adapters (`cad_adapters/`), Generic Firmware/MCU
Emulation Scaffolding (`emulation/`), and Project-Local Domain/Solver Plugin Extensibility.
"""

from __future__ import annotations

import json
from pathlib import Path
import struct

import numpy as np
import trimesh
import yaml

import antigravity_cad
from cad_adapters import CAD_ADAPTERS, list_cad_adapters, resolve_cad_adapter
from emulation.ardupilot_lockstep import (
    ESCNeutralArmingGate,
    MAGIC_16CH,
    encode_ardupilot_state_packet,
    unpack_ardupilot_servo_packet,
)
from emulation.base import Generic6DOFPlant, GenericMechatronicPlant, MissionPhase
from emulation.dataflash_log import ArduPilotLogWriter, verify_bin_log
from emulation.mavlink_bridge import MavlinkStreamParser, pack_mavlink2
from emulation.mcu_harness import run_mcu_emulation_suite
from emulation.px4_bridge import (
    MSG_HIL_SENSOR,
    PX4LockstepBridge,
    unpack_hil_actuator_controls,
)
from emulation.sitl_solver import run_generic_emulation
from env_core.coverage import load_design_blueprint
from env_core.registry import REGISTRY
from env_core.schema import DesignIR, Status


ENV_ROOT = Path(__file__).resolve().parent.parent
REF_YAML = ENV_ROOT / "examples" / "reference_mechatronic_system.yaml"
DRONE_YAML = ENV_ROOT / "examples" / "autonomous_drone.yaml"


def test_cad_adapters_registry_and_single_repo_solidcraft_shim(tmp_path: Path) -> None:
    """Verify both `solidcraft` and `step_stl` adapters register, auto-detect, and `antigravity_cad` resolves inside VeriMent."""
    assert "solidcraft" in CAD_ADAPTERS
    assert "step_stl" in CAD_ADAPTERS
    listed = {a["adapter_id"]: a for a in list_cad_adapters()}
    assert listed["step_stl"]["available"] is True

    # Single-repo self-sufficiency: `antigravity_cad` shim MUST point into `cad_adapters/solidcraft/engine`!
    shim_path = Path(antigravity_cad.__path__[0]).resolve()
    assert shim_path == (ENV_ROOT / "cad_adapters" / "solidcraft" / "engine").resolve()
    from antigravity_cad import sc_client  # noqa: F401

    # Auto-detection: `.sc` -> solidcraft; `.stl` -> step_stl
    d_sc = DesignIR.load(REF_YAML)
    d_sc.mechanical = {"assembly_sc": "cad/asm.sc"}
    assert resolve_cad_adapter(d_sc).adapter_id == "solidcraft"

    # End-to-end kernel-agnostic STEP/STL declared-joint check with real STL meshes!
    mesh_dir = tmp_path / "meshes"
    mesh_dir.mkdir()
    sled = trimesh.creation.box(extents=[80.0, 50.0, 6.0])
    sensor = trimesh.creation.box(extents=[18.0, 18.0, 4.0])
    sensor.apply_translation([0.0, 0.0, 5.2])  # 0.2 mm VHB gap above sled top (Z=3.0)
    sled.export(mesh_dir / "Chassis_Plate.stl")
    sensor.export(mesh_dir / "IMU_Module.stl")

    ret_cfg = tmp_path / "retention_config.json"
    ret_cfg.write_text(
        json.dumps({
            "declared_joints": [
                {"a": "Chassis_Plate", "b": "IMU_Module", "mechanism": "adhesive", "note": "3M VHB pad"}
            ]
        }),
        encoding="utf-8",
    )
    d_stl = DesignIR.load(REF_YAML)
    d_stl.project_root = tmp_path
    d_stl.mechanical = {"stl_dir": "meshes", "retention_config": "retention_config.json"}
    ad = resolve_cad_adapter(d_stl)
    assert ad.adapter_id == "step_stl"
    assert set(ad.discover_bodies(mesh_dir, tmp_path)) == {"Chassis_Plate", "IMU_Module"}
    cards = ad.run_cad_checks(d_stl, tmp_path / "out")
    assert len(cards) == 1 and cards[0].check_id == "mech.retention_graph"
    assert cards[0].status == Status.PASS


def test_mavlink_v2_px4_lockstep_and_ardupilot_udp_scaffolding() -> None:
    """Verify MAVLink v2 framing/CRC, PX4 HIL_SENSOR/HIL_ACTUATOR_CONTROLS bridge, and ArduPilot UDP JSON + ESC neutral gate."""
    # 1. MAVLink v2 heartbeat + parser roundtrip
    hb_payload = struct.pack("<IBBBBB", 0, 2, 3, 0x81, 4, 3)
    raw = pack_mavlink2(0, hb_payload, seq=7, sysid=1, compid=1)
    parser = MavlinkStreamParser()
    frames = parser.feed(raw)
    assert len(frames) == 1 and frames[0].msgid == 0 and frames[0].seq == 7

    # 2. PX4 lockstep bridge roundtrip against Generic6DOFPlant
    plant = Generic6DOFPlant(mass_kg=1.8, max_thrust_n=36.0)
    px4 = PX4LockstepBridge(plant)
    act_payload = struct.pack("<QQ16fB", 10000, 0, *([0.65] * 4 + [0.0] * 12), 0x81)
    decoded = unpack_hil_actuator_controls(act_payload)
    assert decoded is not None and abs(decoded["controls"][0] - 0.65) < 1e-5
    obs, hil_pkt = px4.step_from_actuator_payload(act_payload, dt_s=0.01)
    parsed_hil = MavlinkStreamParser().feed(hil_pkt)
    assert len(parsed_hil) == 1 and parsed_hil[0].msgid == MSG_HIL_SENSOR
    assert obs["timestamp"] > 0.0

    # 3. ArduPilot UDP JSON servo unpack + state encode + ESC neutral arming gate
    servo_pkt = struct.pack("<HHI16H", MAGIC_16CH, 400, 42, *([1500] * 4 + [1500] * 12))
    parsed_ap = unpack_ardupilot_servo_packet(servo_pkt)
    assert parsed_ap is not None and parsed_ap[1] == 42 and parsed_ap[2][0] == 1500
    wire = encode_ardupilot_state_packet(obs)
    assert wire.endswith(b"\n") and json.loads(wire.decode("utf-8"))["timestamp"] == obs["timestamp"]

    gate = ESCNeutralArmingGate(neutral_us=1500.0, min_neutral_frames=5)
    assert gate.update([1750, 1750, 1750, 1750]) is False  # Non-neutral boot rejected!
    for _ in range(4):
        assert gate.update([1500, 1500, 1500, 1500]) is False
    assert gate.update([1500, 1500, 1500, 1500]) is True   # Arms on 5th consecutive neutral frame!


def test_dataflash_bin_roundtrip(tmp_path: Path) -> None:
    """Verify domain-agnostic ArduPilot DataFlash `.bin`/`.log` binary packet writing & independent parser."""
    bin_p = tmp_path / "emul.bin"
    log_p = tmp_path / "emul.log"
    with ArduPilotLogWriter(bin_p, log_p) as lw:
        lw.write("MSG", 0, "VeriMent generic emulation test")
        lw.write("ATT", 100_000, 0.0, 1.2, 0.0, -2.5, 0.0, 45.0, 0.0, 0.0, 3)
        lw.write("RCOU", 100_000, 1520, 1520, 1520, 1520, 1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500)

    chk = verify_bin_log(bin_p)
    assert chk["valid"] is True
    assert chk["total_packets"] >= 3
    assert chk["message_counts"].get("ATT", 0) == 1
    assert chk["message_counts"].get("RCOU", 0) == 1


def test_virtual_mcu_emulation_homing_pid_and_runaway_watchdog(tmp_path: Path) -> None:
    """Verify VirtualMCUBus + GenericMechatronicPlant closed-loop homing, thermal PID, and thermistor-open cutoff."""
    # 1. Nominal suite passes (homes to min endstop, settles to 110 C, kills heater on thermistor_open fault!)
    res_ok = run_mcu_emulation_suite(out_dir=tmp_path / "ok")
    assert res_ok.passed is True
    assert res_ok.raw["homed_ok"] is True
    assert res_ok.raw["settle_err_c"] <= 5.0
    assert res_ok.raw["fault_shutdown_ok"] is True
    assert (tmp_path / "ok" / "mcu_emulation_verification.png").exists()

    # 2. Unsafe buggy firmware that ignores thermistor open-circuit fault -> MUST FAIL!
    def unsafe_fw(bus, phase, dt):
        bus.pwm_out["heater"] = 1.0  # Bug: leaves heater full-ON even when thermistor reads -273 C!
        bus.step_rate_hz["x"] = 0.0
        return bus

    res_bad = run_mcu_emulation_suite(firmware_step_fn=unsafe_fw)
    assert res_bad.passed is False
    assert any("Watchdog" in c.entity for c in res_bad.culprits)

    # 3. Generic `sw.firmware_sitl` solver integration via reference manifest
    d_ref = DesignIR.load(REF_YAML)
    card = run_generic_emulation(d_ref, tmp_path / "solver_out")
    assert card.check_id == "sw.firmware_sitl"
    assert card.status == Status.PASS
    assert (tmp_path / "solver_out" / "emulation_report.json").exists()


def test_project_local_domain_blueprint_and_solver_plugin(tmp_path: Path) -> None:
    """Verify ANY external project can attach its own custom domain YAML & solver plugin without editing VeriMent."""
    (tmp_path / "domains").mkdir()
    (tmp_path / "sim").mkdir()
    (tmp_path / "domains" / "custom_rover.yaml").write_text(
        yaml.safe_dump({
            "domain": "custom_rover",
            "inherits": ["general"],
            "checks": [{
                "id": "rover.wheel_torque_margin",
                "title": "Rover Wheel Torque Margin",
                "discipline": "dynamics",
                "tier": 0,
                "gate": "gate1_cdr",
                "required": True,
                "rationale": "Custom project-local drivetrain torque check.",
            }],
        }),
        encoding="utf-8",
    )
    (tmp_path / "sim" / "rover_plugin.py").write_text(
        "from env_core.registry import REGISTRY\n"
        "from env_core.schema import GradeCard, Status, Tier\n"
        "@REGISTRY.register('custom_rover_torque', ['rover.wheel_torque_margin'], Tier.T0_ANALYTICAL)\n"
        "def run_custom(design, out_dir):\n"
        "    return [GradeCard('rover.wheel_torque_margin', 'Rover Torque', 'dynamics', Tier.T0_ANALYTICAL, Status.PASS, 'Torque SF=2.6x', 'sim.rover_plugin', margin=1.6)]\n",
        encoding="utf-8",
    )
    mp = tmp_path / "system.yaml"
    mp.write_text(
        yaml.safe_dump({
            "project": {
                "id": "mars_rover_demo",
                "name": "Demo Custom Rover",
                "domain": "custom_rover",
                "domain_blueprint": "domains/custom_rover.yaml",
                "solver_plugins": ["sim/rover_plugin.py"],
                "version": "0.1",
            },
            "requirements": {"min_tolerance_yield_pct": 95.0},
        }),
        encoding="utf-8",
    )
    design = DesignIR.load(mp)
    bp_ids = {c["id"] for c in load_design_blueprint(design)}
    assert "rover.wheel_torque_margin" in bp_ids
    cards = REGISTRY.run_all(design, tmp_path / "out", only_solvers=["custom_rover_torque"], use_cache=False)
    assert len(cards) == 1 and cards[0].check_id == "rover.wheel_torque_margin" and cards[0].status == Status.PASS
    assert DesignIR.load(DRONE_YAML).software["emulation"]["target"] == "ardupilot"
