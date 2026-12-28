"""Zero-Dependency Pure-Python MAVLink v2 Bridge for ArduPilot & PX4 SITL / HITL.

Provides bidirectional MAVLink v2 communication between Veriment harnesses/cockpits (or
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
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple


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
    """Incremental MAVLink v1 (`0xFE`) + v2 (`0xFD`) byte-stream parser with CRC validation."""

    def __init__(self, crc_extra: Optional[Dict[int, int]] = None) -> None:
        self._buf = bytearray()
        self._crc_extra = dict(CRC_EXTRA if crc_extra is None else crc_extra)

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
                if msgid in self._crc_extra:
                    if x25_crc(hdr_crc_bytes + payload, self._crc_extra[msgid]) != rx_crc:
                        # Advance 1 byte to resync instead of dropping the entire candidate window
                        del buf[:1]
                        continue
                del buf[:total]
                frames.append(MavlinkFrame(2, seq, sysid, compid, msgid, payload))
            elif stx == 0xFE:
                plen = buf[1]
                total = 6 + plen + 2
                if len(buf) < total:
                    break
                hdr_and_payload = bytes(buf[1 : 6 + plen])
                seq = buf[2]
                sysid = buf[3]
                compid = buf[4]
                msgid = buf[5]
                payload = bytes(buf[6 : 6 + plen])
                rx_crc = buf[6 + plen] | (buf[7 + plen] << 8)
                if msgid in self._crc_extra:
                    if x25_crc(hdr_and_payload, self._crc_extra[msgid]) != rx_crc:
                        del buf[:1]
                        continue
                else:
                    # Reject unknown unverified MAVLink v1 frames so stray 0xFE noise cannot inject frames
                    del buf[:1]
                    continue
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
    """Thread-safe bidirectional MAVLink v2 GCS client for ArduPilot & PX4 SITL / HITL."""

    def __init__(self, endpoint: str = "udp:0.0.0.0:14550", *, gcs_sysid: int = 255, quiet: bool = False) -> None:
        self.endpoint = endpoint
        self.proto, self.host, self.port = parse_endpoint(endpoint)
        self.gcs_sysid = gcs_sysid
        self.gcs_compid = 190  # MAV_COMP_ID_MISSIONPLANNER
        self.quiet = quiet

        self._seq = 0
        self._lock = threading.Lock()
        self._tx_lock = threading.Lock()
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
        self.custom_mode: int = 0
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
        return self.last_hb_monotonic > 0.0 and (time.monotonic() - self.last_hb_monotonic) < 3.5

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
        with self._lock:
            s = self._seq
            self._seq = (self._seq + 1) & 0xFF
            return s

    def _close_sock_if_same(self, sock: Optional[socket.socket]) -> None:
        with self._lock:
            if sock is not None and self._sock is sock:
                try:
                    sock.close()
                except OSError:
                    pass
                self._sock = None

    def _send_raw(self, pkt: bytes) -> bool:
        with self._tx_lock:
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
                with self._lock:
                    self.tx_packets += 1
                return True
            except OSError:
                if self.proto == "tcp":
                    self._close_sock_if_same(sock)
                return False

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            if self.proto == "tcp":
                with self._lock:
                    sock = self._sock
                if sock is None:
                    try:
                        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        s.settimeout(1.5)
                        s.connect((self.host, self.port))
                        s.settimeout(0.25)
                        with self._lock:
                            if self._stop.is_set():
                                s.close()
                                break
                            self._sock = s
                            sock = s
                    except OSError:
                        time.sleep(0.3)
                        continue
                try:
                    data = sock.recv(2048)
                    if not data:
                        self._close_sock_if_same(sock)
                        continue
                    self._handle_bytes(data)
                except socket.timeout:
                    if self.last_hb_monotonic > 0.0 and (time.monotonic() - self.last_hb_monotonic) > 4.5:
                        self._close_sock_if_same(sock)
                    continue
                except OSError:
                    self._close_sock_if_same(sock)
                    time.sleep(0.3)
            else:
                with self._lock:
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
            with self._lock:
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
                        print(f"[MAVLink Bridge] Connected to autopilot sysid={fr.sysid} (custom_mode={int(custom_mode)}, armed={new_armed})")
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
        channels: Sequence[int],
    ) -> bool:
        """Send domain-agnostic MAVLink v2 RC_CHANNELS_OVERRIDE (up to 18 channels in µs; 0 = ignore)."""
        ch = [max(0, min(65535, int(v))) for v in list(channels)[:18]]
        if len(ch) < 18:
            ch.extend([0] * (18 - len(ch)))

        payload = struct.pack(
            "<8HBB10H",
            ch[0], ch[1], ch[2], ch[3], ch[4], ch[5], ch[6], ch[7],
            self.target_sysid,
            self.target_compid,
            ch[8], ch[9], ch[10], ch[11], ch[12], ch[13], ch[14], ch[15], ch[16], ch[17],
        )
        pkt = pack_mavlink2(70, payload, seq=self._next_seq(), sysid=self.gcs_sysid, compid=self.gcs_compid)
        return self._send_raw(pkt)

    def status_snapshot(self) -> Dict[str, Any]:
        """Return a thread-safe, domain-agnostic telemetry snapshot."""
        with self._lock:
            return {
                "mavlink_connected": self.connected,
                "armed": self.armed,
                "custom_mode": self.custom_mode,
                "base_mode": self.base_mode,
                "system_status": self.system_status,
                "attitude_rad": self.attitude_rad,
                "attitude_rate_rps": self.attitude_rate_rps,
                "servo_raw": list(self.servo_raw),
                "named_floats": dict(self.named_floats),
                "messages": list(self.statustext_log)[-8:],
                "rx_packets": self.rx_packets,
                "tx_packets": self.tx_packets,
            }
