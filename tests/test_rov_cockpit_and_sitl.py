"""Unit tests for promoted 6-DOF ROV physics, quaternion autopilot, WebGL2 cockpit, MAVLink v2, and DataFlash logs."""

from __future__ import annotations

import math
from pathlib import Path
import struct

import numpy as np
import pytest

from env_core.schema import DesignIR
from solvers.ardupilot_log_writer import ArduPilotLogWriter, verify_bin_log
from solvers.mavlink_sitl_bridge import MavlinkStreamParser, pack_mavlink2
from solvers.rov_control_sim import (
    EstimatedState,
    FossenROVSimulator,
    PilotCommand,
    _quat_to_euler,
)
from solvers.rov_hydrodynamics import build_dynamics_model


ENV_ROOT = Path(__file__).resolve().parent.parent
GENERIC_ROV_YAML = ENV_ROOT / "examples" / "generic_rov.yaml"


def test_coriolis_separation_and_imu_specific_force() -> None:
    """Verify exact C_RB(nu)+C_A(nu_rel) separation and +omega x v_body IMU kinematics."""
    dyn = build_dynamics_model(DesignIR.load(GENERIC_ROV_YAML))
    sim = FossenROVSimulator(dyn)
    sim.reset(depth_m=5.0, yaw_rad=0.0)

    # Pure body-frame forward + yaw motion -> IMU specific force must equal dv/dt + omega x v!
    # With zero lateral force, dv/dt = -(M_x/M_y) * r * u ~ -1.23 m/s^2, while r*u = +2.00 m/s^2,
    # so true specific force a_y = dv/dt + r*u ~ +0.70 m/s^2 (OLD buggy code omitted +omega x v and gave -1.23!)
    sim.nu = np.array([2.0, 0.0, 0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    a_body_0 = sim._body_accel(sim.pos, sim.quat, sim.nu, np.zeros(sim.n_t))
    sim.step(np.zeros(sim.n_t), dt=0.01)
    assert a_body_0[1] < -1.0, f"Expected negative body Coriolis recoil dv/dt < -1.0, got {a_body_0[1]}"
    assert sim.last_accel_body[1] > 0.5, f"Expected positive specific force (dv/dt + omega x v) > 0.5 m/s^2, got {sim.last_accel_body}"
    assert sim.last_accel_body[2] < -8.0, f"Expected -g in body Z when upright, got {sim.last_accel_body[2]}"

    # Stationary body (nu=0) in diagonal water current -> C_A(nu_rel) Munk yaw moment must be nonzero
    sim.reset(depth_m=5.0, yaw_rad=0.0)
    sim.v_current_ned = np.array([-2.0, -1.0, 0.0])  # nu_rel = [+2, +1, 0]
    acc = sim._body_accel(sim.pos, sim.quat, np.zeros(6), np.zeros(sim.n_t))
    assert abs(acc[5]) > 1.0, f"Expected nonzero water-relative yaw hydrodynamic/Munk acceleration, got {acc[5]}"


def test_quadratic_esc_cavitation_and_erpm_n1_fault_detector() -> None:
    """Verify ESC deadband, shallow vs deep cavitation derating, and eRPM N-1 fault detection."""
    dyn = build_dynamics_model(DesignIR.load(GENERIC_ROV_YAML))

    # 1. Shallow vs Deep cavitation under identical full DShot command
    sim_shallow = FossenROVSimulator(dyn, realistic_sensors=False)
    sim_shallow.reset(depth_m=0.2)
    sim_deep = FossenROVSimulator(dyn, realistic_sensors=False)
    sim_deep.reset(depth_m=20.0)

    # Deadband check first
    sim_shallow.step_dshot(np.full(4, 0.01), dt=0.02)
    assert float(np.max(np.abs(sim_shallow.rpm_act))) == 0.0

    # Ramp to full throttle at 0.2m vs 20m depth (keep u ~ 0 by short 0.24s burst)
    for _ in range(12):
        sim_shallow.step_dshot(np.ones(4), dt=0.02)
        sim_deep.step_dshot(np.ones(4), dt=0.02)

    assert float(np.mean(sim_shallow.cav_sigma)) < float(np.mean(sim_deep.cav_sigma))
    assert float(np.mean(sim_shallow.cav_factor)) < 0.99, f"Expected shallow cavitation derating, got {sim_shallow.cav_factor}"
    assert float(np.mean(sim_deep.cav_factor)) == 1.0

    # 2. Noisy IMU/Bar30 observer + real-time eRPM N-1 thruster fault detection
    sim = FossenROVSimulator(dyn, realistic_sensors=True, seed=7)
    sim.reset(depth_m=6.0)
    dshot = np.full(4, 0.45)
    sens = sim.read_sensors(0.02)
    for k in range(35):
        if k == 10:
            sim.thruster_health[0] = 0.0  # Kill T1 physically!
        sens = sim.step_dshot(dshot, dt=0.02)
        assert sens is not None
        est = sim.observer.update(sens, dshot, None, dt=0.02)
    assert est.thruster_health_est[0] == 0.0, f"eRPM observer failed to latch T1 fault: {est.thruster_health_est}"
    assert all(est.thruster_health_est[i] == 1.0 for i in (1, 2, 3))


def test_bg_safe_n1_allocator_reverse_depth_and_ilos() -> None:
    """Verify BG-safe N-1 surge cap, reverse-safe depth hold sign flip, and ILOS cross-current crabbing."""
    dyn = build_dynamics_model(DesignIR.load(GENERIC_ROV_YAML))
    sim = FossenROVSimulator(dyn)

    # 1. BG-safe N-1 surge cap keeps roll well bounded when T1 is dead under full surge
    sim.reset(depth_m=8.0)
    sim.thruster_health[0] = 0.0
    sim.observer.health_est[0] = 0.0
    max_roll = 0.0
    for _ in range(250):
        w = sim.compute_autopilot_wrench(mode="ANGLE_HOLD", surge_cmd=1.0, target_yaw_rad=0.0, dt=0.02)
        t_cmd = sim.allocate_wrench(w)
        sim.step(t_cmd, dt=0.02)
        rl, _, _ = _quat_to_euler(sim.quat)
        max_roll = max(max_roll, abs(math.degrees(rl)))
    assert sim.last_ctrl_diag.get("roll_shed") == 1.0
    assert sim.last_ctrl_diag.get("n1_fx_cap_N", 999.0) < 60.0
    assert max_roll < 25.0, f"Expected BG-safe N-1 surge cap to prevent roll flip (<25 deg), got {max_roll:.1f} deg"

    # 2. Reverse-safe depth hold: backing up (surge < 0, u_est < 0) to dive deeper must pitch NOSE-UP (theta_ref > 0)!
    est_rev = EstimatedState(
        quat=np.array([1.0, 0.0, 0.0, 0.0]),
        euler_rad=(0.0, 0.0, 0.0),
        omega_body=np.zeros(3),
        depth_m=4.0,
        vz_ned=0.0,
        u_est=-0.8,
        depth_valid=True,
        pos_ned_hint=None,
        thruster_health_est=np.ones(4),
    )
    _, diag_rev = sim.controller.compute_wrench(
        PilotCommand(mode="DEPTH_CRUISE", surge=-0.35, target_depth_m=9.0),
        est_rev,
        dt=0.02,
    )
    assert diag_rev["theta_ref_deg"] > 5.0, f"Reverse dive must command nose-UP pitch (>5 deg), got {diag_rev['theta_ref_deg']}"

    # 3. ILOS cross-current tracking with DVL observable crabs into starboard current and limits drift
    sim_dvl = FossenROVSimulator(dyn, observable_states={"water_depth_m", "position_xy_ned", "motor_rpm_telem", "bilge_leak_flag"})
    sim_dvl.reset(depth_m=8.0, yaw_rad=0.0)
    sim_dvl.v_current_ned = np.array([0.0, 0.75, 0.0])  # 1.5 kt starboard current
    max_y = 0.0
    for _ in range(500):
        w = sim_dvl.compute_autopilot_wrench(mode="TRACK_HOLD", surge_cmd=0.32, target_depth_m=8.0, target_yaw_rad=0.0, target_track_y_m=0.0, dt=0.02)
        sim_dvl.step(sim_dvl.allocate_wrench(w), dt=0.02)
        max_y = max(max_y, abs(float(sim_dvl.pos[1])))
    _, _, yaw_end = _quat_to_euler(sim_dvl.quat)
    assert math.degrees(yaw_end) < -5.0, f"Expected ILOS to crab into +Y current (yaw < -5 deg), got {math.degrees(yaw_end):.1f}"
    assert max_y < 3.5, f"Expected ILOS cross-current drift < 3.5 m, got {max_y:.2f} m"


def test_mavlink_v2_framing_and_crc_verification() -> None:
    """Verify pure-Python MAVLink v2 pack/parse round-trip and CRC rejection."""
    parser = MavlinkStreamParser()
    hb_payload = struct.pack("<IBBBBB", 19, 12, 3, 0x81, 4, 3)
    st_payload = struct.pack("<B50s", 6, b"Lua: controller ready".ljust(50, b"\x00"))
    nv_payload = struct.pack("<If10s", 1234, 12.5, b"ROV_PIT".ljust(10, b"\x00"))

    stream = b"\x00\x99" + pack_mavlink2(0, hb_payload, seq=1, sysid=1, compid=1) + pack_mavlink2(253, st_payload, seq=2, sysid=1, compid=1) + pack_mavlink2(251, nv_payload, seq=3, sysid=1, compid=1)
    frames = parser.feed(stream)
    assert [f.msgid for f in frames] == [0, 253, 251]
    assert frames[0].sysid == 1 and frames[2].seq == 3

    # Corrupt 1 byte inside payload -> CRC check must drop the frame cleanly!
    bad_pkt = bytearray(pack_mavlink2(0, hb_payload, seq=4, sysid=1, compid=1))
    bad_pkt[10] ^= 0xFF
    assert parser.feed(bytes(bad_pkt)) == []


def test_ardupilot_dataflash_bin_roundtrip(tmp_path: Path) -> None:
    """Verify zero-dependency ArduPilot DataFlash `.bin` write + independent byte-for-byte parser."""
    bin_p = tmp_path / "test_flight.bin"
    with ArduPilotLogWriter(bin_p) as lw:
        lw.write("MSG", 1000, "SITL test start")
        lw.write("MODE", 2000, 19, 19, 1)
        lw.write("ATT", 20000, 0.0, 1.5, 5.0, 4.8, 90.0, 89.2, 0.2, 0.8, 3)
        lw.write("RCOU", 20000, 1550, 1550, 1520, 1520, *([1500] * 10))
        lw.write("BARO", 20000, 0, -5.0, 151600.0, 18.0, 0.0, 20, 0.0, 18.0, 1)

    res = verify_bin_log(bin_p, strict=True)
    assert res["valid"] is True
    assert res["defined_types"] >= 11
    assert res["message_counts"]["ATT"] == 1
    assert res["message_counts"]["RCOU"] == 1
    assert bin_p.with_suffix(".log").exists()

    # Corrupt sync header -> strict verifier must raise ValueError
    bad_p = tmp_path / "corrupt.bin"
    raw = bytearray(bin_p.read_bytes())
    raw[0] = 0x00
    bad_p.write_bytes(bytes(raw))
    with pytest.raises(ValueError):
        verify_bin_log(bad_p, strict=True)


def test_pilot_ui_webgl2_and_project_agnostic_hygiene() -> None:
    """Ensure promoted GPU WebGL2 pilot_ui.html uses minimal dark-orange theme and zero project leakage."""
    html = (ENV_ROOT / "solvers" / "pilot_ui.html").read_text(encoding="utf-8")
    assert "#version 300 es" in html
    assert "webgl2" in html
    assert "#121212" in html and "#f26c1d" in html
    assert "__WS_PORT__" in html and "__ROV_NAME__" in html and "__MAX_THRUST_N__" in html
    for forbidden in ("Squid", "squid", "F5085", "SQID_"):
        assert forbidden not in html, f"Found project-specific leak `{forbidden}` in Environment/solvers/pilot_ui.html!"
