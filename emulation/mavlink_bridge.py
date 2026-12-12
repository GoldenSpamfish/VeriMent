"""Zero-Dependency Pure-Python MAVLink v2 Bridge for ArduPilot & PX4 SITL / HITL.

Provides bidirectional MAVLink v2 communication between VeriMent harnesses/cockpits (or
automated regression scripts) and compiled ArduPilot / PX4 SITL/HITL over UDP or TCP
without requiring `pymavlink` or `MAVProxy`.

Supported outbound messages:
  - HEARTBEAT (msgid 0) at 2 Hz so ArduPilot sees an active GCS
  - SET_MODE (msgid 11)
  - PARAM_SET (msgid 23) for live gain tuning
  - RC_CHANNELS_OVERRIDE (msgid 70, CH1..CH12) for pilot controls, flight modes & switches
  - COMMAND_LONG (msgid 76) for MAV_CMD_COMPONENT_ARM_DISARM (400)

Supported inbound telemetry:
  - HEARTBEAT (msgid 0): armed flag, custom_mode, system_status
  - ATTITUDE (msgid 30): roll, pitch, yaw, rollspeed, pitchspeed, yawspeed
  - GLOBAL_POSITION_INT / VFR_HUD (msgid 33 / 74): depth/alt & heading
  - COMMAND_ACK (msgid 77): arming & command result tracking
  - NAMED_VALUE_FLOAT (msgid 251): live Lua script target/diagnostic HUD values
  - STATUSTEXT (msgid 253): real-time firmware & Lua script console alerts
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import socket
import struct
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple


# Standard MAVLink v2 CRC_EXTRA bytes per message ID (verified against mavlink/common.xml)
CRC_EXTRA: Dict[int, int] = {
    0: 50,     # HEARTBEAT
    11: 89,    # SET_MODE
    22: 220,   # PARAM_VALUE
    23: 168,   # PARAM_SET
    30: 39,    # ATTITUDE
    33: 104,   # GLOBAL_POSITION_INT
    36: 222,   # SERVO_OUTPUT_RAW
    70: 124,   # RC_CHANNELS_OVERRIDE
    74: 20,    # VFR_HUD
    76: 152,   # COMMAND_LONG
    77: 143,   # COMMAND_ACK
    93: 47,    # HIL_ACTUATOR_CONTROLS (PX4 lockstep)
    107: 108,  # HIL_SENSOR (PX4 lockstep)
    113: 124,  # HIL_GPS (PX4 lockstep)
    251: 170,  # NAMED_VALUE_FLOAT
    253: 83,   # STATUSTEXT
}

# Full un-truncated MAVLink v2 payload sizes (for zero-extension on decode)
PAYLOAD_SIZES: Dict[int, int] = {
    0: 9,
    11: 6,
    22: 25,
    23: 23,
    30: 28,
    33: 28,
    36: 37,
    70: 38,
    74: 20,
    76: 33,
    77: 10,
    93: 81,
    107: 64,
    113: 36,
    251: 18,
    253: 54,
}

ARDUSUB_MODE_NAMES: Dict[int, str] = {
    0: "STABILIZE",
    1: "ACRO",
    2: "ALT_HOLD",
    3: "AUTO",
    4: "GUIDED",
    7: "CIRCLE",
    9: "SURFACE",
    16: "POSHOLD",
    19: "MANUAL",
    20: "MOTOR_DETECT",
    21: "SURFTRAK",
}

LUA_MODE_PWM: Dict[str, int] = {
    "ANGLE_HOLD": 1100,
    "DEPTH_CRUISE": 1300,
    "TRACK_HOLD": 1450,
    "STABILIZE": 1600,
    "ACRO": 1750,
    "MANUAL": 1900,
}

LUA_ID_TO_MODE: Dict[int, str] = {
    1: "ANGLE_HOLD",
    2: "DEPTH_CRUISE",
    3: "TRACK_HOLD",
    4: "STABILIZE",
    5: "ACRO",
    6: "MANUAL",
}

MAV_SEVERITY_NAMES: Dict[int, str] = {
    0: "EMERG",
    1: "ALERT",
    2: "CRIT",
    3: "ERR",
    4: "WARN",
    5: "NOTICE",
    6: "INFO",
    7: "DEBUG",
}


def x25_crc(data: bytes, crc_extra: int) -> int:
    """MAVLink X.25 CRC-16/MCRF4XX with CRC_EXTRA seed byte."""
    crc = 0xFFFF
    for b in data:
        tmp = b ^ (crc & 0xFF)
        tmp ^= (tmp << 4) & 0xFF
        crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xFFFF
    tmp = crc_extra ^ (crc & 0xFF)
    tmp ^= (tmp << 4) & 0xFF
    crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xFFFF
    return crc


def pack_mavlink2(
    msgid: int,
    payload: bytes,
    *,
    seq: int = 0,
    sysid: int = 255,
    compid: int = 190,
) -> bytes:
    """Pack a MAVLink v2 frame (with trailing zero-byte truncation per MAVLink v2 spec)."""
    trimmed = payload.rstrip(b"\x00")
    if not trimmed:
        trimmed = b"\x00"
    hdr = struct.pack(
        "<BBBBBBBHB",
        0xFD,
        len(trimmed),
        0,  # incompat_flags
        0,  # compat_flags
        seq & 0xFF,
        sysid & 0xFF,
        compid & 0xFF,
        msgid & 0xFFFF,
        (msgid >> 16) & 0xFF,
    )
    crc = x25_crc(hdr[1:] + trimmed, CRC_EXTRA[msgid])
    return hdr + trimmed + struct.pack("<H", crc)


@dataclass
class MavlinkFrame:
    version: int
    seq: int
    sysid: int
    compid: int
    msgid: int
    payload: bytes


class MavlinkStreamParser:
    """Incremental MAVLink v1 (`0xFE`) + v2 (`0xFD`) byte-stream parser."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> List[MavlinkFrame]:
        self._buf.extend(data)
        frames: List[MavlinkFrame] = []
        buf = self._buf
        while len(buf) >= 8:
            stx = buf[0]
            if stx == 0xFD:
                if len(buf) < 12:
                    break
                plen = buf[1]
                incompat = buf[2]
                sig_len = 13 if (incompat & 0x01) else 0
                total = 10 + plen + 2 + sig_len
                if len(buf) < total:
                    break
                hdr_crc_bytes = bytes(buf[1:10])
                seq = buf[4]
                sysid = buf[5]
                compid = buf[6]
                msgid = buf[7] | (buf[8] << 8) | (buf[9] << 16)
                payload = bytes(buf[10 : 10 + plen])
                rx_crc = buf[10 + plen] | (buf[11 + plen] << 8)
                del buf[:total]
                if msgid in CRC_EXTRA:
                    if x25_crc(hdr_crc_bytes + payload, CRC_EXTRA[msgid]) != rx_crc:
                        continue
                frames.append(MavlinkFrame(2, seq, sysid, compid, msgid, payload))
            elif stx == 0xFE:
                plen = buf[1]
                total = 6 + plen + 2
                if len(buf) < total:
                    break
                seq = buf[2]
                sysid = buf[3]
                compid = buf[4]
                msgid = buf[5]
                payload = bytes(buf[6 : 6 + plen])
                del buf[:total]
                frames.append(MavlinkFrame(1, seq, sysid, compid, msgid, payload))
            else:
                idx2 = buf.find(b"\xfd", 1)
                idx1 = buf.find(b"\xfe", 1)
                cands = [i for i in (idx1, idx2) if i > 0]
                if cands:
                    del buf[: min(cands)]
                else:
                    buf.clear()
                    break
        return frames


def parse_endpoint(spec: str) -> Tuple[str, str, int]:
    """Parse `udp:0.0.0.0:14550`, `udpout:127.0.0.1:14550`, or `tcp:127.0.0.1:5760`."""
    parts = spec.strip().split(":")
    if len(parts) == 3:
        proto, host, port_s = parts
        return proto.lower(), host, int(port_s)
    if len(parts) == 2:
        return "udp", parts[0], int(parts[1])
    return "udp", "0.0.0.0", int(parts[0])


class MavlinkSitlBridge:
    """Thread-safe bidirectional MAVLink v2 GCS client for live ArduSub/ArduPilot SITL & HITL."""

    def __init__(self, endpoint: str = "udp:0.0.0.0:14550", *, gcs_sysid: int = 255, quiet: bool = False) -> None:
        self.endpoint = endpoint
        self.proto, self.host, self.port = parse_endpoint(endpoint)
        self.gcs_sysid = gcs_sysid
        self.gcs_compid = 190  # MAV_COMP_ID_MISSIONPLANNER
        self.quiet = quiet

        self._seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._udp_peer: Optional[Tuple[str, int]] = None
        if self.proto == "udpout":
            self._udp_peer = (self.host, self.port)

        self._parser = MavlinkStreamParser()

        # Live inbound telemetry state
        self.target_sysid: int = 1
        self.target_compid: int = 1
        self.last_hb_monotonic: float = 0.0
        self.armed: bool = False
        self.custom_mode: int = 19
        self.base_mode: int = 0
        self.system_status: int = 0
        self.attitude_rad: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.attitude_rate_rps: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.servo_raw: List[int] = [1500] * 8
        self.named_floats: Dict[str, float] = {}
        self.statustext_log: Deque[Dict[str, Any]] = deque(maxlen=48)
        self.rx_packets: int = 0
        self.tx_packets: int = 0

        self._rx_thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None

    @property
    def connected(self) -> bool:
        return (time.monotonic() - self.last_hb_monotonic) < 3.5

    def start(self) -> None:
        if self.proto in ("udp", "udpout"):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if self.proto == "udp":
                sock.bind((self.host, self.port))
            else:
                sock.bind(("0.0.0.0", 0))
            sock.settimeout(0.25)
            self._sock = sock
            if not self.quiet:
                print(f"[MAVLink Bridge] Listening {self.proto.upper()} on {self.host}:{self.port} (GCS sysid={self.gcs_sysid})")
        elif self.proto == "tcp":
            if not self.quiet:
                print(f"[MAVLink Bridge] TCP client targeting {self.host}:{self.port} (auto-reconnect)")
        else:
            raise ValueError(f"Unsupported MAVLink protocol: {self.proto}")

        self._rx_thread = threading.Thread(target=self._rx_loop, name="mavlink-rx", daemon=True)
        self._hb_thread = threading.Thread(target=self._hb_loop, name="mavlink-hb", daemon=True)
        self._rx_thread.start()
        self._hb_thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None

    def _next_seq(self) -> int:
        s = self._seq
        self._seq = (self._seq + 1) & 0xFF
        return s

    def _send_raw(self, pkt: bytes) -> bool:
        with self._lock:
            sock = self._sock
            peer = self._udp_peer
        if sock is None:
            return False
        try:
            if self.proto in ("udp", "udpout"):
                if peer is None:
                    return False
                sock.sendto(pkt, peer)
            else:
                sock.sendall(pkt)
            self.tx_packets += 1
            return True
        except OSError:
            if self.proto == "tcp":
                with self._lock:
                    if self._sock is sock:
                        try:
                            sock.close()
                        except OSError:
                            pass
                        self._sock = None
            return False

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            if self.proto == "tcp":
                if self._sock is None:
                    try:
                        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        s.settimeout(1.5)
                        s.connect((self.host, self.port))
                        s.settimeout(0.25)
                        with self._lock:
                            self._sock = s
                    except OSError:
                        time.sleep(0.3)
                        continue
                try:
                    data = self._sock.recv(2048)
                    if not data:
                        with self._lock:
                            if self._sock:
                                self._sock.close()
                                self._sock = None
                        continue
                    self._handle_bytes(data)
                except socket.timeout:
                    if self.last_hb_monotonic > 0.0 and (time.monotonic() - self.last_hb_monotonic) > 4.5:
                        with self._lock:
                            if self._sock:
                                try:
                                    self._sock.close()
                                except OSError:
                                    pass
                                self._sock = None
                    continue
                except OSError:
                    with self._lock:
                        if self._sock:
                            try:
                                self._sock.close()
                            except OSError:
                                pass
                            self._sock = None
                    time.sleep(0.3)
            else:
                sock = self._sock
                if sock is None:
                    break
                try:
                    data, addr = sock.recvfrom(2048)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if data:
                    with self._lock:
                        self._udp_peer = addr
                    self._handle_bytes(data)

    def _hb_loop(self) -> None:
        while not self._stop.is_set():
            self.send_heartbeat()
            time.sleep(0.5)

    def _handle_bytes(self, data: bytes) -> None:
        for fr in self._parser.feed(data):
            self.rx_packets += 1
            pad_len = PAYLOAD_SIZES.get(fr.msgid, len(fr.payload))
            p = fr.payload.ljust(pad_len, b"\x00")
            if fr.msgid == 0:
                custom_mode, mav_type, autopilot, base_mode, sys_stat, _ = struct.unpack_from("<IBBBBB", p, 0)
                if fr.compid != 1 or autopilot == 8 or mav_type in (6, 18, 30) or fr.sysid == self.gcs_sysid:
                    continue
                new_armed = bool(base_mode & 0x80)
                first_conn = (self.last_hb_monotonic == 0.0)
                arm_changed = (not first_conn) and (new_armed != self.armed)
                with self._lock:
                    self.target_sysid = fr.sysid
                    self.target_compid = fr.compid
                    self.custom_mode = int(custom_mode)
                    self.base_mode = int(base_mode)
                    self.armed = new_armed
                    self.system_status = int(sys_stat)
                    self.last_hb_monotonic = time.monotonic()
                if not self.quiet:
                    if first_conn:
                        m_name = ARDUSUB_MODE_NAMES.get(int(custom_mode), str(custom_mode))
                        print(f"[MAVLink Bridge] Connected to autopilot sysid={fr.sysid} (mode={m_name}, armed={new_armed})")
                    elif arm_changed:
                        print(f"[MAVLink Bridge] Autopilot state -> {'ARMED' if new_armed else 'DISARMED'}")
            elif fr.msgid == 30:
                _, rl, pit, yw, p_r, q_r, r_r = struct.unpack_from("<Iffffff", p, 0)
                with self._lock:
                    self.attitude_rad = (float(rl), float(pit), float(yw))
                    self.attitude_rate_rps = (float(p_r), float(q_r), float(r_r))
            elif fr.msgid == 36:
                vals = struct.unpack_from("<I8HB", p, 0)
                with self._lock:
                    self.servo_raw = [int(v) for v in vals[1:9]]
            elif fr.msgid == 253:
                sev, raw_txt = struct.unpack_from("<B50s", p, 0)
                txt = raw_txt.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
                if txt:
                    sev_lbl = MAV_SEVERITY_NAMES.get(int(sev), str(sev))
                    if not self.quiet:
                        print(f"[Autopilot {sev_lbl}] {txt}")
                    with self._lock:
                        self.statustext_log.append({
                            "t": round(time.time() % 100000.0, 1),
                            "sev": sev_lbl,
                            "sev_num": int(sev),
                            "text": txt,
                        })
            elif fr.msgid == 251:
                _, val, raw_name = struct.unpack_from("<If10s", p, 0)
                nm = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
                if nm:
                    with self._lock:
                        self.named_floats[nm] = float(val)
            elif fr.msgid == 77:
                cmd_id, res = struct.unpack_from("<HB", p, 0)
                if cmd_id == 400 and res != 0:
                    with self._lock:
                        self.statustext_log.append({
                            "t": round(time.time() % 100000.0, 1),
                            "sev": "WARN",
                            "sev_num": 4,
                            "text": f"ARM/DISARM CMD_ACK result={res}",
                        })

    # ---- Outbound MAVLink Commands ----

    def send_heartbeat(self) -> bool:
        payload = struct.pack("<IBBBBB", 0, 6, 8, 0, 4, 3)  # MAV_TYPE_GCS=6, INVALID=8, ACTIVE=4
        pkt = pack_mavlink2(0, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def send_arm(self, arm: bool, *, force: bool = True) -> bool:
        p1 = 1.0 if arm else 0.0
        p2 = 21196.0 if force else 0.0  # ArduPilot force arm/disarm magic value for SITL/bench
        payload = struct.pack(
            "<fffffffHBBB",
            p1, p2, 0.0, 0.0, 0.0, 0.0, 0.0,
            400,  # MAV_CMD_COMPONENT_ARM_DISARM
            self.target_sysid,
            self.target_compid,
            0,
        )
        pkt = pack_mavlink2(76, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def send_set_mode(self, custom_mode: int) -> bool:
        payload = struct.pack("<IBB", int(custom_mode), self.target_sysid, 1)
        pkt = pack_mavlink2(11, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def send_param_set(self, param_id: str, value: float) -> bool:
        pid = param_id.encode("ascii", errors="ignore")[:16].ljust(16, b"\x00")
        payload = struct.pack(
            "<fBB16sB",
            float(value),
            self.target_sysid,
            self.target_compid,
            pid,
            9,  # MAV_PARAM_TYPE_REAL32
        )
        pkt = pack_mavlink2(23, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def send_rc_override(
        self,
        *,
        roll: float = 0.0,
        pitch: float = 0.0,
        heave: float = 0.0,
        yaw: float = 0.0,
        surge: float = 0.0,
        lateral: float = 0.0,
        flight_mode: str = "ANGLE_HOLD",
        level_pitch_pulse: bool = False,
        target_depth_m: float = 3.5,
        cav_guard: bool = True,
        bg_ff: bool = True,
        teth_ff: bool = True,
        bank_turn: bool = False,
        bilge_leak: bool = False,
        thruster_health: Optional[List[int]] = None,
    ) -> bool:
        """Encode normalized pilot controls & auxiliary flags into MAVLink v2 RC_CHANNELS_OVERRIDE (CH1..CH12)."""
        def _axis_pwm(v: float) -> int:
            return max(1100, min(1900, int(round(1500.0 + max(-1.0, min(1.0, v)) * 400.0))))

        ch1 = _axis_pwm(roll)
        ch2 = _axis_pwm(pitch)
        ch3 = _axis_pwm(heave)
        ch4 = _axis_pwm(yaw)
        ch5 = _axis_pwm(surge)
        ch6 = _axis_pwm(lateral)
        ch7 = LUA_MODE_PWM.get(flight_mode.upper(), 1100)
        ch8 = 1900 if level_pitch_pulse else 1000
        ch9 = max(1000, min(2000, int(round(1000.0 + max(0.0, min(20.0, target_depth_m)) * 50.0))))

        flags = (1 if cav_guard else 0) | (2 if bg_ff else 0) | (4 if teth_ff else 0) | (8 if bank_turn else 0)
        ch10 = 1050 + flags * 50
        ch11 = 1900 if bilge_leak else 1000

        h_mask = 15
        if thruster_health is not None and len(thruster_health) >= 4:
            h_mask = 0
            for idx in range(4):
                if thruster_health[idx]:
                    h_mask |= (1 << idx)
        ch12 = 1050 + h_mask * 50

        payload = struct.pack(
            "<8HBB10H",
            ch1, ch2, ch3, ch4, ch5, ch6, ch7, ch8,
            self.target_sysid,
            self.target_compid,
            ch9, ch10, ch11, ch12, 0, 0, 0, 0, 0, 0,
        )
        pkt = pack_mavlink2(70, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def _get_named(self, *keys: str, default: Optional[float] = None) -> Optional[float]:
        for k in keys:
            if k in self.named_floats:
                return self.named_floats[k]
        return default

    def status_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            lua_mode_raw = self._get_named("ROV_MOD", "SQ_MOD", default=0.0) or 0.0
            lua_mode_id = int(round(lua_mode_raw))
            hlth_raw = self._get_named("ROV_HLTH", "SQ_HLTH", default=4.0) or 4.0
            return {
                "mavlink_connected": self.connected,
                "armed": self.armed,
                "ardusub_mode": ARDUSUB_MODE_NAMES.get(self.custom_mode, f"MODE_{self.custom_mode}"),
                "custom_mode": self.custom_mode,
                "lua_mode": LUA_ID_TO_MODE.get(lua_mode_id, None),
                "lua_theta_ref_deg": self._get_named("ROV_PIT", "SQ_PIT"),
                "lua_yaw_ref_deg": self._get_named("ROV_YAW", "SQ_YAW"),
                "lua_roll_shed": float(self._get_named("ROV_SHED", "SQ_SHED", default=0.0) or 0.0),
                "lua_healthy_count": int(round(hlth_raw)),
                "messages": list(self.statustext_log)[-8:],
                "rx_packets": self.rx_packets,
                "tx_packets": self.tx_packets,
            }
