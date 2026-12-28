"""Direct Bambu Lab LAN-Mode Discovery, Slicing, Camera Inspection, FTPS Upload & MQTT Print CLI.

Supports Bambu Lab LAN-mode printers across P1/A1, X1, and H2D/H2D Pro series:
  agcad-bambu discover
  agcad-bambu status
  agcad-bambu camera --out bed.jpg [--protocol auto|rtsps|p1]
  agcad-bambu slice <file.stl|file.sc> [--body BodyName] [--machine ...] [--process ...] [--filament ...] --out out.gcode.3mf
  agcad-bambu print <file.gcode.3mf> [--ams-tray 0 | --external] [--no-leveling]

Reads printer connection details from environment variables or a local gitignored
`.env` / `~/.veriment.env` file (recommended: `~/.veriment.env` outside any Git repo):
  BAMBU_IP           (LAN IPv4 address, or `auto` to discover by serial via LAN SSDP)
  BAMBU_SERIAL       (printer serial number; optional if only one printer answers SSDP)
  BAMBU_ACCESS_CODE  (8-character LAN access code from the printer screen)

Optional slicer defaults (also read from env / `.veriment.env`):
  BAMBU_MACHINE, BAMBU_PROCESS, BAMBU_FILAMENT, BAMBU_BED_TYPE
"""

from __future__ import annotations

import argparse
import ftplib
import json
import os
import pathlib
import re
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from cad_adapters.solidcraft.engine.bambu_tunnel import (
    BambuTunnelError,
    BambuTunnelSession,
    connect_tunnel_6000,
    upload_tunnel_6000,
)


MODEL_NAMES: Dict[str, str] = {
    "BL-P001": "Bambu Lab X1 Carbon",
    "BL-P002": "Bambu Lab X1",
    "C11": "Bambu Lab P1P",
    "C12": "Bambu Lab P1S",
    "C13": "Bambu Lab X1E",
    "N1": "Bambu Lab A1 mini",
    "N2S": "Bambu Lab A1",
    "O1D": "Bambu Lab H2D",
    "O1D2": "Bambu Lab H2D Pro",
    "O1DP": "Bambu Lab H2D Pro",
    "O1S": "Bambu Lab H2S",
    "O1C": "Bambu Lab H2C",
    "O1C2": "Bambu Lab H2C Pro",
}

DEFAULT_MACHINE = "Bambu Lab P1S 0.4 nozzle"
DEFAULT_PROCESS = "0.20mm Standard @BBL X1C"
DEFAULT_FILAMENT = "Generic PLA"
DEFAULT_BED_TYPE = "Textured PEI Plate"


def _read_env_files(env_path: Optional[pathlib.Path] = None) -> Dict[str, str]:
    """Load key=value pairs from ~/.veriment.env and ./.env (cwd overrides home)."""
    vals: Dict[str, str] = {}
    if env_path is not None:
        candidates = [env_path]
    else:
        # Read lower-precedence home file first, then project-local .env so project overrides home
        # without an unrelated project .env hiding ~/.veriment.env keys.
        candidates = [
            pathlib.Path.home() / ".veriment.env",
            pathlib.Path.cwd() / ".env",
        ]
    for p in candidates:
        if p and p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def load_bambu_settings(env_path: Optional[pathlib.Path] = None) -> Dict[str, str]:
    """Load optional slicer defaults (`machine`, `process`, `filament`, `bed_type`)."""
    vals = _read_env_files(env_path)
    return {
        "machine": os.environ.get("BAMBU_MACHINE") or vals.get("BAMBU_MACHINE") or DEFAULT_MACHINE,
        "process": os.environ.get("BAMBU_PROCESS") or vals.get("BAMBU_PROCESS") or DEFAULT_PROCESS,
        "filament": os.environ.get("BAMBU_FILAMENT") or vals.get("BAMBU_FILAMENT") or DEFAULT_FILAMENT,
        "bed_type": os.environ.get("BAMBU_BED_TYPE") or vals.get("BAMBU_BED_TYPE") or DEFAULT_BED_TYPE,
    }


def _parse_ssdp_packet(data: bytes, sender_ip: str) -> Optional[Dict[str, str]]:
    """Parse a Bambu Lab SSDP discovery packet into a normalized printer dict."""
    txt = data.decode("utf-8", errors="replace")
    headers: Dict[str, str] = {}
    for line in txt.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    usn = headers.get("usn", "")
    if not usn:
        return None
    model_code = headers.get("devmodel.bambu.com", "")
    return {
        "serial": usn,
        "ip": headers.get("location") or sender_ip,
        "model_code": model_code,
        "model_name": MODEL_NAMES.get(model_code, model_code or "Unknown Bambu"),
        "name": headers.get("devname.bambu.com", ""),
        "bind": headers.get("devbind.bambu.com", ""),
        "seclink": headers.get("devseclink.bambu.com", ""),
        "version": headers.get("devversion.bambu.com", ""),
    }


def discover_printers(timeout_s: float = 4.0) -> List[Dict[str, str]]:
    """Discover Bambu Lab printers on the local LAN via standard SSDP (UDP 1990/2021)."""
    ips: List[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass

    found: Dict[str, Dict[str, str]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        try:
            sock.bind(("", 2021))
        except OSError:
            sock.bind(("", 0))

        for iface in ips:
            try:
                mreq = socket.inet_aton("239.255.255.250") + socket.inet_aton(iface)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError:
                pass

        msearch = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1990\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 3\r\n"
            "ST: urn:bambulab-com:device:3dprinter:1\r\n\r\n"
        ).encode("ascii")

        def _broadcast() -> None:
            if not ips:
                try:
                    sock.sendto(msearch, ("239.255.255.250", 1990))
                except OSError:
                    pass
                return
            for iface in ips:
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
                    sock.sendto(msearch, ("239.255.255.250", 1990))
                except OSError:
                    pass

        _broadcast()
        sock.settimeout(0.8)
        t0 = time.monotonic()
        resent = False
        while time.monotonic() - t0 < timeout_s:
            if not resent and not found and (time.monotonic() - t0) > min(1.8, timeout_s * 0.45):
                _broadcast()
                resent = True
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = _parse_ssdp_packet(data, addr[0])
            if parsed:
                # Prefer actual packet source IP over raw Location header
                parsed["ip"] = addr[0]
                found[parsed["serial"]] = parsed
    finally:
        sock.close()
    return list(found.values())


def load_bambu_config(
    env_path: Optional[pathlib.Path] = None,
    *,
    allow_ssdp: bool = True,
) -> Tuple[str, str, str]:
    """Load (ip, serial, access_code) from env vars, `.env`, or `~/.veriment.env`.

    If `BAMBU_IP` is omitted or set to `auto`, resolves the printer's current LAN IP
    via standard Bambu SSDP discovery (matching `BAMBU_SERIAL` when specified).
    """
    vals = _read_env_files(env_path)
    ip = os.environ.get("BAMBU_IP") or vals.get("BAMBU_IP", "")
    serial = os.environ.get("BAMBU_SERIAL") or vals.get("BAMBU_SERIAL", "")
    code = os.environ.get("BAMBU_ACCESS_CODE") or vals.get("BAMBU_ACCESS_CODE", "")

    if allow_ssdp and (not ip or ip.lower() == "auto" or not serial):
        printers = discover_printers(timeout_s=4.5)
        match = None
        if serial:
            match = next((p for p in printers if p["serial"] == serial), None)
        elif len(printers) == 1:
            match = printers[0]
        if match:
            if not ip or ip.lower() == "auto":
                ip = match["ip"]
            if not serial:
                serial = match["serial"]

    if not (ip and serial and code):
        raise RuntimeError(
            "Missing BAMBU_IP, BAMBU_SERIAL, or BAMBU_ACCESS_CODE "
            "(set in env or ~/.veriment.env — never commit credentials to a public repo)."
        )
    return ip, serial, code


# ---------------------------------------------------------------------------
# 1. Implicit FTPS with TLS Session Reuse (required by Bambu Lab vsftpd)
# ---------------------------------------------------------------------------

class ImplicitFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS subclass supporting implicit TLS on port 990 + TLS session reuse on data sockets."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value)
        self._sock = value

    def ntransfercmd(self, cmd: str, rest: Optional[int] = None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session,
            )
        return conn, size

    def storbinary(self, cmd: str, fp, blocksize: int = 8192, callback=None, rest=None):
        """Override storbinary to avoid Bambu vsftpd TLS `conn.unwrap()` hang after EOF."""
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while True:
                buf = fp.read(blocksize)
                if not buf:
                    break
                conn.sendall(buf)
                if callback:
                    callback(buf)
        return self.voidresp()


def upload_ftps(
    ip: str,
    access_code: str,
    local_file: pathlib.Path,
    remote_name: Optional[str] = None,
    *,
    remote_dir: str = "/",
) -> str:
    """Upload a `.gcode.3mf` file to the printer via Implicit FTPS (port 990)."""
    rname = remote_name or local_file.name
    rdir = "/" + remote_dir.strip("/") if remote_dir.strip("/") else ""
    remote_path = f"{rdir}/{rname}" if rdir else f"/{rname}"

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    ftp = ImplicitFTP_TLS(context=ctx)
    ftp.connect(host=ip, port=990, timeout=15)
    ftp.login(user="bblp", passwd=access_code)
    ftp.prot_p()
    with local_file.open("rb") as f:
        ftp.storbinary(f"STOR {remote_path}", f, blocksize=65536)
    try:
        ftp.quit()
    except Exception:
        ftp.close()
    return remote_path.lstrip("/")


# ---------------------------------------------------------------------------
# 2. Chamber Camera Snapshot (H2D/X1C RTSPS port 322 + P1S/A1 JPEG port 6000)
# ---------------------------------------------------------------------------

def _find_ffmpeg() -> Optional[str]:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _port_open(ip: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def capture_camera_frame_rtsps(
    ip: str,
    access_code: str,
    out_jpg: pathlib.Path,
    timeout: float = 15.0,
    *,
    stream_path: str = "/streaming/live/1",
) -> pathlib.Path:
    """Capture a live JPEG frame via RTSPS on port 322 (Bambu Lab H2D / X1C / X1E)."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "RTSPS camera capture requires ffmpeg (install system ffmpeg or `pip install -e .[bambu]`)."
        )
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    url = f"rtsps://bblp:{access_code}@{ip}:322{stream_path}"
    cmd = [
        ffmpeg,
        "-y",
        "-tls_verify", "0",
        "-rtsp_transport", "tcp",
        "-i", url,
        "-frames:v", "1",
        "-q:v", "2",
        str(out_jpg),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if res.returncode != 0 or not out_jpg.exists() or out_jpg.stat().st_size == 0:
        err = (res.stderr or "").replace(access_code, "***").replace(ip, "<printer-ip>")
        raise RuntimeError(f"RTSPS camera capture failed (rc={res.returncode}): {err[-400:]}")
    return out_jpg


def capture_camera_frame_p1(
    ip: str,
    access_code: str,
    out_jpg: pathlib.Path,
    timeout: float = 15.0,
    skip_frames: int = 2,
) -> pathlib.Path:
    """Capture a fresh JPEG snapshot from the Bambu Lab P1S/A1 chamber camera (port 6000)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    # 80-byte Bambu P1 camera auth packet:
    # uint32(0x40), uint32(0x3000), uint32(0), uint32(0), 32-byte username ("bblp"), 32-byte access_code
    user_b = b"bblp".ljust(32, b"\x00")[:32]
    pass_b = access_code.encode("ascii").ljust(32, b"\x00")[:32]
    auth_pkt = struct.pack("<IIII", 0x40, 0x3000, 0, 0) + user_b + pass_b

    jpeg_bytes = b""
    with socket.create_connection((ip, 6000), timeout=timeout) as raw_sock:
        with ctx.wrap_socket(raw_sock) as ssock:
            ssock.settimeout(timeout)
            ssock.sendall(auth_pkt)

            def _recv_exact(n: int) -> bytes:
                buf = bytearray()
                while len(buf) < n:
                    chunk = ssock.recv(n - len(buf))
                    if not chunk:
                        raise RuntimeError("Camera stream closed before frame received")
                    buf.extend(chunk)
                return bytes(buf)

            for _ in range(max(1, skip_frames + 1)):
                hdr = _recv_exact(16)
                payload_size, _itrack, _flags, _res = struct.unpack("<IIII", hdr)
                if payload_size == 0 or payload_size > 10_000_000:
                    raise RuntimeError(f"Unexpected camera payload size: {payload_size}")
                jpeg_bytes = _recv_exact(payload_size)

    if len(jpeg_bytes) < 2 or jpeg_bytes[:2] != b"\xff\xd8":
        raise RuntimeError(
            "Port 6000 did not return a valid JPEG frame (H2D/X1C printers use RTSPS on port 322)."
        )
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(jpeg_bytes)
    return out_jpg


def capture_camera_frame(
    ip: str,
    access_code: str,
    out_jpg: pathlib.Path,
    timeout: float = 15.0,
    skip_frames: int = 2,
    *,
    protocol: str = "auto",
) -> pathlib.Path:
    """Capture a chamber camera JPEG snapshot (auto-selects RTSPS 322 for H2D/X1C or port 6000 for P1/A1)."""
    proto = protocol.lower()
    if proto == "rtsps":
        return capture_camera_frame_rtsps(ip, access_code, out_jpg, timeout=timeout)
    if proto == "p1":
        return capture_camera_frame_p1(ip, access_code, out_jpg, timeout=timeout, skip_frames=skip_frames)
    if proto != "auto":
        raise ValueError(f"Unknown camera protocol {protocol!r} (expected auto, rtsps, or p1)")

    if _port_open(ip, 322, timeout=1.5):
        return capture_camera_frame_rtsps(ip, access_code, out_jpg, timeout=timeout)
    return capture_camera_frame_p1(ip, access_code, out_jpg, timeout=timeout, skip_frames=skip_frames)


# ---------------------------------------------------------------------------
# 3. MQTT Live Status & Print Command (port 8883 TLS)
# ---------------------------------------------------------------------------

def _connect_mqtt(ip: str, serial: str, access_code: str, on_msg):
    try:
        import paho.mqtt.client as mqtt  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "paho-mqtt is required for Bambu MQTT commands (install with `pip install -e .[bambu]`)."
        ) from exc

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("bblp", access_code)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    client.tls_set_context(ctx)

    connected = threading.Event()
    connect_err: List[Any] = []

    def _on_connect(c, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            c.subscribe(f"device/{serial}/report")
            connected.set()
        else:
            connect_err.append(reason_code)
            connected.set()

    client.on_connect = _on_connect
    client.on_message = on_msg
    client.connect(ip, 8883, keepalive=30)
    client.loop_start()
    if not connected.wait(timeout=8.0):
        client.loop_stop()
        raise RuntimeError("Timed out connecting to Bambu MQTT on port 8883")
    if connect_err:
        client.loop_stop()
        client.disconnect()
        raise RuntimeError(f"Bambu MQTT connection refused (reason_code={connect_err[0]})")
    return client


def fetch_status(ip: str, serial: str, access_code: str, wait_s: float = 5.0) -> Dict[str, Any]:
    """Request `pushall` and `get_version` over MQTT and return merged printer state dict."""
    state: Dict[str, Any] = {}
    got_pushall = threading.Event()

    def _on_msg(c, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except Exception:
            return
        if "print" in payload:
            state.setdefault("print", {}).update(payload["print"])
            if "gcode_state" in payload["print"] and (
                "ams" in payload["print"]
                or "vt_tray" in payload["print"]
                or "device" in payload["print"]
            ):
                got_pushall.set()
        if "info" in payload:
            state.setdefault("info", {}).update(payload["info"])

    client = _connect_mqtt(ip, serial, access_code, _on_msg)
    try:
        client.publish(
            f"device/{serial}/request",
            json.dumps({"pushing": {"sequence_id": "1", "command": "pushall"}}),
        )
        client.publish(
            f"device/{serial}/request",
            json.dumps({"info": {"sequence_id": "2", "command": "get_version"}}),
        )
        got_pushall.wait(timeout=wait_s)
        time.sleep(0.5)
    finally:
        client.loop_stop()
        client.disconnect()
    return state


def build_ams_mapping2(ams_mapping: Sequence[int]) -> List[Dict[str, int]]:
    """Convert flat Bambu tray indices (`0..15` AMS, `254`/`255` external) to H2D `ams_mapping2` entries."""
    out: List[Dict[str, int]] = []
    for raw in ams_mapping:
        tray = int(raw)
        if tray in (254, 255):
            out.append({"ams_id": 255, "slot_id": 254})
        elif tray < 0:
            out.append({"ams_id": 255, "slot_id": 255})
        else:
            out.append({"ams_id": tray // 4, "slot_id": tray % 4})
    return out


def build_project_file_payload(
    remote_3mf_name: str,
    *,
    storage: str = "sdcard",
    plate_idx: int = 1,
    ams_mapping: Optional[Sequence[int]] = None,
    ams_mapping2: Optional[List[Dict[str, int]]] = None,
    use_ams: bool = True,
    bed_type: str = "auto",
    bed_leveling: bool = True,
    timelapse: bool = False,
    subtask_name: Optional[str] = None,
    sequence_id: str = "1001",
) -> Dict[str, Any]:
    """Build the MQTT `project_file` JSON payload for classic SD/FTPS or H2D eMMC (`brtc://emmc/...`)."""
    rel_path = remote_3mf_name.lstrip("/")
    stor = storage.strip().lower()
    if stor not in ("sdcard", "ftp", "emmc", "internal"):
        raise ValueError(f"Unsupported storage mode {storage!r} (expected 'sdcard' or 'emmc')")
    is_emmc = stor in ("emmc", "internal")

    resolved_map = list(ams_mapping) if ams_mapping is not None else ([0] if use_ams else [254])
    url = f"brtc://emmc/{rel_path}" if is_emmc else f"ftp:///{rel_path}"
    md5_val = "from_sd_card" if is_emmc else ""
    pr_obj: Dict[str, Any] = {
        "sequence_id": str(sequence_id),
        "command": "project_file",
        "param": f"Metadata/plate_{plate_idx}.gcode",
        "project_id": "0",
        "profile_id": "0",
        "task_id": "0",
        "subtask_id": "0",
        "subtask_name": subtask_name or pathlib.Path(rel_path).stem,
        "file": "",
        "url": url,
        "md5": md5_val,
        "timelapse": timelapse,
        "bed_type": bed_type,
        "bed_levelling": bed_leveling,
        "flow_cali": False,
        "vibration_cali": False,
        "layer_inspect": False,
        "use_ams": use_ams,
        "ams_mapping": resolved_map,
    }
    if is_emmc:
        pr_obj["auto_bed_leveling"] = 2 if bed_leveling else 0
        pr_obj["ams_mapping2"] = ams_mapping2 if ams_mapping2 is not None else build_ams_mapping2(resolved_map)
        pr_obj["skip_objects"] = None
    elif ams_mapping2 is not None:
        pr_obj["ams_mapping2"] = ams_mapping2
    return {"print": pr_obj}


def upload_print_file(
    ip: str,
    serial: str,
    access_code: str,
    local_file: pathlib.Path,
    remote_name: Optional[str] = None,
    *,
    storage: str = "auto",
    remote_dir: str = "/",
    printer_state: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """Upload a `.gcode.3mf` via FTPS (`sdcard`) or TLS `:6000` (`emmc`), returning `(remote_path, storage_used)`.

    In `storage='auto'` mode, checks printer MQTT `sdcard` status (routing directly to TLS `:6000` eMMC when
    `sdcard` is `False`, e.g. H2D with no USB flash drive) and falls back from FTPS `553`/connection errors to
    TLS `:6000` eMMC automatically.
    """
    stor = storage.strip().lower()
    if stor not in ("auto", "emmc", "internal", "sdcard", "ftp"):
        raise ValueError(f"Unsupported storage mode {storage!r} (expected auto, emmc, or sdcard)")

    if stor in ("emmc", "internal"):
        rname = upload_tunnel_6000(ip, access_code, local_file, remote_name=remote_name, storage="emmc", serial=serial)
        return rname, "emmc"

    if stor in ("sdcard", "ftp"):
        rpath = upload_ftps(ip, access_code, local_file, remote_name=remote_name, remote_dir=remote_dir)
        return rpath, "sdcard"

    # Auto-detect: prefer eMMC immediately if printer telemetry reports `sdcard: False`
    state = printer_state
    if state is None:
        try:
            state = fetch_status(ip, serial, access_code, wait_s=3.5)
        except Exception:
            state = {}
    pr = (state or {}).get("print") or {}
    if pr.get("sdcard") is False:
        rname = upload_tunnel_6000(ip, access_code, local_file, remote_name=remote_name, storage="emmc", serial=serial)
        return rname, "emmc"

    try:
        rpath = upload_ftps(ip, access_code, local_file, remote_name=remote_name, remote_dir=remote_dir)
        return rpath, "sdcard"
    except (ftplib.error_perm, OSError) as ftps_err:
        if _port_open(ip, 6000, timeout=1.5):
            rname = upload_tunnel_6000(ip, access_code, local_file, remote_name=remote_name, storage="emmc", serial=serial)
            return rname, "emmc"
        raise ftps_err


def start_print_mqtt(
    ip: str,
    serial: str,
    access_code: str,
    remote_3mf_name: str,
    *,
    storage: str = "sdcard",
    plate_idx: int = 1,
    ams_mapping: Optional[List[int]] = None,
    ams_mapping2: Optional[List[Dict[str, int]]] = None,
    use_ams: bool = True,
    bed_type: str = "auto",
    bed_leveling: bool = True,
    timelapse: bool = False,
    subtask_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Send MQTT `project_file` command to start printing an already-uploaded `.3mf`."""
    reply: Dict[str, Any] = {}
    got_reply = threading.Event()
    seq_id = "1001"

    def _on_msg(c, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except Exception:
            return
        pr = payload.get("print", {})
        rep_seq = str(pr.get("sequence_id", "")).strip()
        if (rep_seq == seq_id) or (pr.get("command") == "project_file" and not rep_seq):
            reply.update(pr)
            got_reply.set()

    cmd_obj = build_project_file_payload(
        remote_3mf_name,
        storage=storage,
        plate_idx=plate_idx,
        ams_mapping=ams_mapping,
        ams_mapping2=ams_mapping2,
        use_ams=use_ams,
        bed_type=bed_type,
        bed_leveling=bed_leveling,
        timelapse=timelapse,
        subtask_name=subtask_name,
        sequence_id=seq_id,
    )
    client = _connect_mqtt(ip, serial, access_code, _on_msg)
    try:
        client.publish(f"device/{serial}/request", json.dumps(cmd_obj))
        got_reply.wait(timeout=8.0)
    finally:
        client.loop_stop()
        client.disconnect()
    return reply


# ---------------------------------------------------------------------------
# 4. Bambu Studio CLI Slicer (with full `inherits` preset resolution)
# ---------------------------------------------------------------------------

def _find_bambu_studio() -> Tuple[pathlib.Path, pathlib.Path]:
    """Locate Bambu Studio CLI executable and Roaming preset directory."""
    exe_env = os.environ.get("BAMBU_STUDIO_EXE")
    if exe_env:
        bs_exe = pathlib.Path(exe_env)
    else:
        candidates = [
            pathlib.Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe"),
            pathlib.Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
        ]
        found = shutil.which("bambu-studio") or shutil.which("bambu-studio.exe")
        if found:
            bs_exe = pathlib.Path(found)
        else:
            bs_exe = next((p for p in candidates if p.exists()), candidates[0])

    if os.name == "nt":
        bs_root = pathlib.Path.home() / "AppData/Roaming/BambuStudio"
    elif pathlib.Path.home().joinpath("Library/Application Support/BambuStudio").exists():
        bs_root = pathlib.Path.home() / "Library/Application Support/BambuStudio"
    else:
        bs_root = pathlib.Path.home() / ".config/BambuStudio"
    return bs_exe, bs_root


_PRESET_META_KEYS = frozenset({"name", "instantiation", "type", "from", "include", "inherits"})


def _build_preset_index(bs_root: pathlib.Path, kind: str) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    bases = [bs_root / "system/BBL" / kind]
    user_root = bs_root / "user"
    if user_root.exists():
        for udir in user_root.iterdir():
            if udir.is_dir() and (udir / kind).exists():
                bases.append(udir / kind)
    for base in bases:
        if base.exists():
            for p in sorted(base.glob("*.json")):
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                    idx[d.get("name") or p.stem] = d
                except Exception:
                    pass
    return idx


def resolve_bambu_preset(bs_root: pathlib.Path, name: str, kind: str) -> Dict[str, Any]:
    """Resolve full Bambu Studio `inherits` chain, `"include"` templates, and sibling machine G-code templates.

    Matches Bambu Studio's precedence: for each preset from root ancestor to leaf, merges any
    referenced `"include"` template JSONs (plus sibling `<name> template *.json` G-code files
    for `kind == 'machine'`), then overlays the preset's own explicit keys on top.
    """
    idx = _build_preset_index(bs_root, kind)
    if name not in idx:
        sample = [k for k in sorted(idx.keys()) if any(tok.lower() in k.lower() for tok in name.split()[:2])][:8]
        raise RuntimeError(
            f"Bambu Studio {kind} preset {name!r} not found under {bs_root}. Similar presets: {sample}"
        )

    seen: set[str] = set()
    chain: List[Tuple[str, Dict[str, Any]]] = []
    cur: Optional[str] = name
    while cur and cur not in seen and cur in idx:
        seen.add(cur)
        d = idx[cur]
        chain.append((cur, d))
        cur = d.get("inherits")

    merged: Dict[str, Any] = {}

    def _merge_template(tname: str, visited_inc: set[str]) -> None:
        if tname in visited_inc or tname not in idx:
            return
        visited_inc.add(tname)
        tdict = idx[tname]
        for sub_inc in tdict.get("include") or []:
            if isinstance(sub_inc, str):
                _merge_template(sub_inc, visited_inc)
        for gk, gv in tdict.items():
            if gk not in _PRESET_META_KEYS and gv not in (None, ""):
                merged[gk] = gv

    for pname, d in reversed(chain):
        visited_inc: set[str] = set()
        for inc_name in d.get("include") or []:
            if isinstance(inc_name, str):
                _merge_template(inc_name, visited_inc)
        if kind == "machine":
            prefix = f"{pname} template "
            for tname in sorted(idx.keys()):
                if tname.startswith(prefix):
                    _merge_template(tname, visited_inc)
        merged.update(d)

    merged["type"] = kind
    merged["from"] = "system"
    merged.pop("inherits", None)
    merged.pop("include", None)
    return merged


def resolve_printer_model_id(bs_root: pathlib.Path, m_cfg: Dict[str, Any]) -> Optional[str]:
    """Resolve the Bambu `printer_model_id` (e.g. `'O1D'` for H2D) from Bambu Studio machine_model metadata."""
    pmodel = str(m_cfg.get("printer_model") or "").strip()
    if pmodel:
        model_json = bs_root / "system/BBL/machine" / f"{pmodel}.json"
        if model_json.exists():
            try:
                doc = json.loads(model_json.read_text(encoding="utf-8"))
                mid = str(doc.get("model_id") or "").strip()
                if mid:
                    return mid
            except Exception:
                pass
        idx = _build_preset_index(bs_root, "machine")
        doc = idx.get(pmodel)
        if isinstance(doc, dict) and str(doc.get("model_id") or "").strip():
            return str(doc["model_id"]).strip()

    # Fallback: longest-name match against MODEL_NAMES (ensures 'H2D Pro' matches before 'H2D')
    haystack = pmodel or str(m_cfg.get("name") or "")
    for code, friendly in sorted(MODEL_NAMES.items(), key=lambda kv: len(kv[1]), reverse=True):
        if friendly and (haystack == friendly or haystack.startswith(f"{friendly} ")):
            return code
    return None


def patch_gcode_3mf_model_id(gcode_3mf: pathlib.Path, model_id: str) -> bool:
    """Patch empty `key="printer_model_id" value=""` in `Metadata/slice_info.config` to `model_id`."""
    if not model_id:
        return False
    target = 'key="printer_model_id" value=""'
    replacement = f'key="printer_model_id" value="{model_id}"'
    with zipfile.ZipFile(gcode_3mf, "r") as zin:
        if "Metadata/slice_info.config" not in zin.namelist():
            return False
        raw_si = zin.read("Metadata/slice_info.config").decode("utf-8", errors="replace")
        if target not in raw_si:
            return False

    tmp_out = gcode_3mf.with_name(f".{gcode_3mf.stem}_modelid_tmp{gcode_3mf.suffix}")
    try:
        with zipfile.ZipFile(gcode_3mf, "r") as zin, zipfile.ZipFile(
            tmp_out, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "Metadata/slice_info.config":
                    data = data.decode("utf-8", errors="replace").replace(target, replacement).encode("utf-8")
                zout.writestr(item, data)
        tmp_out.replace(gcode_3mf)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
    return True


def _filament_requests_chamber_temp(f_cfg: Dict[str, Any]) -> bool:
    """Return True if a filament preset declares a positive target chamber temperature."""
    for key in ("chamber_temperatures", "chamber_temperature"):
        val = f_cfg.get(key)
        vals = val if isinstance(val, list) else ([val] if val is not None else [])
        for v in vals:
            try:
                if float(v) > 0.0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _parse_3mf_transform(attr: Optional[str]):
    import numpy as np

    mat = np.eye(4, dtype=np.float64)
    if not attr:
        return mat
    vals = [float(x) for x in attr.strip().split()]
    if len(vals) != 12:
        return mat
    # 3MF core spec uses row-vector 4x3 matrix [m00 m01 m02 m10 m11 m12 m20 m21 m22 tx ty tz]
    mat[0, :3] = vals[0:3]
    mat[1, :3] = vals[3:6]
    mat[2, :3] = vals[6:9]
    mat[3, :3] = vals[9:12]
    return mat


def _register_xml_namespaces(xml_bytes: bytes) -> None:
    head = xml_bytes[:4096].decode("utf-8", errors="ignore")
    for prefix, uri in re.findall(r'xmlns(?::([A-Za-z0-9_.-]+))?\s*=\s*"([^"]+)"', head):
        ET.register_namespace(prefix, uri)


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def paint_3mf_supports(
    input_3mf: pathlib.Path,
    output_3mf: pathlib.Path,
    *,
    regions: Optional[Sequence[Dict[str, float]]] = None,
    predicate: Optional[Callable[[Sequence[float], Sequence[float], str], bool]] = None,
    max_normal_z: float = -0.5,
    min_z_mm: float = 0.2,
    paint_value: str = "4",
) -> Dict[str, Any]:
    """Tag downward-facing overhang triangles in a `.3mf` with `paint_supports` attributes.

    `paint_value="4"` marks Bambu Studio manual support enforcers (`"2"` marks blockers).
    Preserves all 3MF namespaces and non-model ZIP entries without optional geometry deps.
    """
    import numpy as np
    import warnings

    in_path = pathlib.Path(input_3mf)
    out_path = pathlib.Path(output_3mf)
    if not in_path.exists():
        raise FileNotFoundError(f"Input 3MF not found: {in_path}")

    p_ns = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
    obj_world_xfs: Dict[Tuple[str, str], List[np.ndarray]] = {}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".paint3mf_", suffix=".3mf", dir=str(out_path.parent))
    os.close(tmp_fd)
    tmp_path = pathlib.Path(tmp_name)

    try:
        with zipfile.ZipFile(in_path, "r") as zin:
            names = zin.namelist()
            main_model = "3D/3dmodel.model"
            if main_model in names:
                main_root = ET.fromstring(zin.read(main_model))
                item_xfs: Dict[str, List[np.ndarray]] = {}
                for item in main_root.iter():
                    if _local_tag(item.tag) == "item":
                        oid = str(item.attrib.get("objectid", "")).strip()
                        if oid:
                            item_xfs.setdefault(oid, []).append(_parse_3mf_transform(item.attrib.get("transform")))

                for obj in main_root.iter():
                    if _local_tag(obj.tag) != "object":
                        continue
                    parent_id = str(obj.attrib.get("id", "")).strip()
                    base_xfs = item_xfs.get(parent_id) or [np.eye(4, dtype=np.float64)]
                    if len(base_xfs) > 1:
                        warnings.warn(
                            f"paint_3mf_supports: object {parent_id!r} has {len(base_xfs)} build-plate instances; "
                            "support painting evaluates all instance transforms against regions.",
                            RuntimeWarning,
                            stacklevel=2,
                        )
                    comp_list = [c for c in obj.iter() if _local_tag(c.tag) == "component"]
                    if not comp_list and parent_id:
                        obj_world_xfs[(main_model, parent_id)] = list(base_xfs)
                    for comp in comp_list:
                        c_path = (comp.attrib.get(p_ns) or comp.attrib.get("path") or main_model).lstrip("/")
                        c_oid = str(comp.attrib.get("objectid", "")).strip()
                        c_xf = _parse_3mf_transform(comp.attrib.get("transform"))
                        if c_oid:
                            obj_world_xfs[(c_path, c_oid)] = [c_xf @ bxf for bxf in base_xfs]

            models_scanned = 0
            total_triangles = 0
            painted_triangles = 0

            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for name in names:
                    raw = zin.read(name)
                    if not name.lower().endswith(".model"):
                        zout.writestr(name, raw)
                        continue

                    models_scanned += 1
                    _register_xml_namespaces(raw)
                    root = ET.fromstring(raw)

                    for obj in root.iter():
                        if _local_tag(obj.tag) != "object":
                            continue
                        oid = str(obj.attrib.get("id", "")).strip()
                        xfs = obj_world_xfs.get((name, oid)) or obj_world_xfs.get((main_model, oid)) or [np.eye(4, dtype=np.float64)]

                        for elem in obj.iter():
                            if _local_tag(elem.tag) != "mesh":
                                continue
                            verts_el = next((ch for ch in elem if _local_tag(ch.tag) == "vertices"), None)
                            tris_el = next((ch for ch in elem if _local_tag(ch.tag) == "triangles"), None)
                            if verts_el is None or tris_el is None:
                                continue
                            verts = np.array(
                                [
                                    [
                                        float(v.attrib["x"]),
                                        float(v.attrib["y"]),
                                        float(v.attrib["z"]),
                                    ]
                                    for v in verts_el
                                    if _local_tag(v.tag) == "vertex"
                                ],
                                dtype=np.float64,
                            )
                            if len(verts) == 0:
                                continue
                            verts_w_list = [verts @ xf[:3, :3] + xf[3, :3] for xf in xfs]

                            for tri in tris_el:
                                if _local_tag(tri.tag) != "triangle":
                                    continue
                                total_triangles += 1
                                i1 = int(tri.attrib["v1"])
                                i2 = int(tri.attrib["v2"])
                                i3 = int(tri.attrib["v3"])
                                should_paint = False
                                for verts_w in verts_w_list:
                                    p1, p2, p3 = verts_w[i1], verts_w[i2], verts_w[i3]
                                    n = np.cross(p2 - p1, p3 - p1)
                                    n_norm = float(np.linalg.norm(n))
                                    if n_norm <= 1e-12:
                                        continue
                                    n_unit = n / n_norm
                                    centroid = (p1 + p2 + p3) / 3.0

                                    if float(n_unit[2]) > max_normal_z or float(centroid[2]) < min_z_mm:
                                        continue
                                    if regions is not None:
                                        in_any = False
                                        cx, cy, cz = float(centroid[0]), float(centroid[1]), float(centroid[2])
                                        for box in regions:
                                            if (
                                                cx >= float(box.get("xmin", float("-inf")))
                                                and cx <= float(box.get("xmax", float("inf")))
                                                and cy >= float(box.get("ymin", float("-inf")))
                                                and cy <= float(box.get("ymax", float("inf")))
                                                and cz >= float(box.get("zmin", float("-inf")))
                                                and cz <= float(box.get("zmax", float("inf")))
                                            ):
                                                in_any = True
                                                break
                                        if not in_any:
                                            continue
                                    if predicate is not None and not bool(predicate(centroid.tolist(), n_unit.tolist(), name)):
                                        continue
                                    should_paint = True
                                    break

                                if should_paint:
                                    tri.set("paint_supports", str(paint_value))
                                    painted_triangles += 1

                    zout.writestr(name, ET.tostring(root, encoding="utf-8", xml_declaration=True))
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {
        "input_3mf": str(in_path),
        "output_3mf": str(out_path),
        "models_scanned": models_scanned,
        "total_triangles": total_triangles,
        "painted_triangles": painted_triangles,
        "paint_value": str(paint_value),
    }


def slice_for_bambu(
    input_path: pathlib.Path,
    out_3mf: pathlib.Path,
    *,
    body: Optional[str] = None,
    machine: Optional[str] = None,
    process: Optional[str] = None,
    filament: Optional[str] = None,
    interface_filament: Optional[str] = None,
    bed_type: Optional[str] = None,
    brim_type: Optional[str] = None,
    activate_chamber: Optional[bool] = None,
    support_type: Optional[str] = None,
    support_interface_layers: int = 2,
    support_z_distance: float = 0.0,
    wipe_tower_xy: Optional[Tuple[float, float]] = None,
    timeout: int = 300,
) -> pathlib.Path:
    """Slice an `.stl`, `.3mf`, or `.sc` (optionally isolating `body`) using Bambu Studio CLI.

    Automatically merges sibling/included H2D G-code template JSONs, activates chamber heating
    when supported by the machine and requested by the filament (or `activate_chamber=True`),
    configures optional manual/painted multi-material support interfaces (`interface_filament`),
    and patches empty `printer_model_id` in `Metadata/slice_info.config` (e.g. `'O1D'` for H2D).
    """
    defaults = load_bambu_settings()
    machine = machine or defaults["machine"]
    process = process or defaults["process"]
    filament = filament or defaults["filament"]
    bed_type = bed_type or defaults["bed_type"]

    bs_exe, bs_root = _find_bambu_studio()
    if not bs_exe.exists():
        raise RuntimeError(f"Bambu Studio executable not found at {bs_exe} (set BAMBU_STUDIO_EXE to override).")

    m_cfg = resolve_bambu_preset(bs_root, machine, "machine")
    p_cfg = resolve_bambu_preset(bs_root, process, "process")
    f_cfg = resolve_bambu_preset(bs_root, filament, "filament")
    f2_cfg = resolve_bambu_preset(bs_root, interface_filament, "filament") if interface_filament else None

    m_cfg["curr_bed_type"] = bed_type
    p_cfg["curr_bed_type"] = bed_type
    if brim_type:
        p_cfg["brim_type"] = brim_type

    if support_type:
        p_cfg["enable_support"] = "1"
        p_cfg["support_type"] = str(support_type)
        p_cfg.setdefault("support_style", "snug")
        p_cfg["support_filament"] = "1"

    if f2_cfg is not None:
        p_cfg["enable_support"] = "1"
        p_cfg["support_filament"] = "1"
        p_cfg["support_interface_filament"] = "2"
        p_cfg["support_top_z_distance"] = str(support_z_distance)
        p_cfg["support_bottom_z_distance"] = str(support_z_distance)
        p_cfg["support_interface_top_layers"] = str(int(support_interface_layers))
        p_cfg["support_interface_bottom_layers"] = str(int(support_interface_layers))
        p_cfg["support_interface_spacing"] = "0"
        p_cfg["enable_prime_tower"] = "1"
        if not support_type and not p_cfg.get("support_type"):
            p_cfg["support_type"] = "normal(manual)"

    if wipe_tower_xy is not None:
        p_cfg["wipe_tower_x"] = [str(wipe_tower_xy[0])]
        p_cfg["wipe_tower_y"] = [str(wipe_tower_xy[1])]

    model_id = resolve_printer_model_id(bs_root, m_cfg)
    supports_chamber = (
        str(m_cfg.get("support_chamber_temp_control", "")).strip() == "1"
        or (model_id or "") in ("O1D", "O1D2", "O1DP", "O1S", "O1C", "O1C2", "C13")
    )
    if activate_chamber is True or (
        activate_chamber is None and supports_chamber and _filament_requests_chamber_temp(f_cfg)
    ):
        m_cfg["support_chamber_temp_control"] = "1"
        f_cfg["activate_chamber_temp_control"] = ["1"]
        if f2_cfg is not None:
            f2_cfg["activate_chamber_temp_control"] = ["1"]
    elif activate_chamber is False:
        f_cfg["activate_chamber_temp_control"] = ["0"]

    with tempfile.TemporaryDirectory(prefix="agcad_slice_") as td:
        tdp = pathlib.Path(td)
        stl_to_slice = input_path
        if input_path.suffix.lower() == ".sc":
            from . import sc_client as SC

            stl_to_slice = tdp / f"{SC.sanitize_filename(body or input_path.stem)}.stl"
            cmds = []
            if body:
                ev = SC.eval_design(input_path)
                others = [b["name"] for b in ev["bodies"] if b["name"] != body]
                target_b = [b for b in ev["bodies"] if b["name"] == body]
                if not target_b:
                    raise RuntimeError(f"Body {body!r} not found in {input_path}")
                z_min = target_b[0]["bbox"]["min"][2]
                if others:
                    cmds.append(SC.remove_bodies(others))
                if abs(z_min) > 1e-4:
                    cmds.append(SC.cmd("solid.move", bodies=[body], translate=[0.0, 0.0, -z_min]))
            SC.run_script(cmds, in_file=input_path, save_file=None, out_files=[stl_to_slice])

        mp, pp, fp = tdp / "machine.json", tdp / "process.json", tdp / "filament.json"
        mp.write_text(json.dumps(m_cfg, indent=2), encoding="utf-8")
        pp.write_text(json.dumps(p_cfg, indent=2), encoding="utf-8")
        fp.write_text(json.dumps(f_cfg, indent=2), encoding="utf-8")
        filament_arg = str(fp)
        if f2_cfg is not None:
            fp2 = tdp / "filament_interface.json"
            fp2.write_text(json.dumps(f2_cfg, indent=2), encoding="utf-8")
            filament_arg = f"{fp};{fp2}"

        out_3mf.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(bs_exe),
            "--arrange", "1",
            "--ensure-on-bed",
            "--load-settings", f"{mp};{pp}",
            "--load-filaments", filament_arg,
            "--slice", "0",
            "--outputdir", str(out_3mf.parent),
            "--export-3mf", out_3mf.name,
            str(stl_to_slice),
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except TypeError:
            res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Bambu Studio CLI slice failed (rc={res.returncode}): {res.stderr[-600:]}")
        if not out_3mf.exists() or out_3mf.stat().st_size == 0:
            raise RuntimeError(
                f"Bambu Studio CLI returned rc=0 but produced no output 3MF at {out_3mf}: {res.stderr[-400:]}"
            )

    if model_id and out_3mf.exists():
        patch_gcode_3mf_model_id(out_3mf, model_id)
    return out_3mf


# ---------------------------------------------------------------------------
# 5. Status Formatting (Classic P1/X1/A1 + Dual-Nozzle H2D Telemetry + HMS)
# ---------------------------------------------------------------------------

def _unpack_packed_temp(raw: Any) -> Tuple[Optional[float], Optional[float]]:
    """Unpack H2D bit-packed integer temp (`(target << 16) | current`) or plain float."""
    if raw is None:
        return None, None
    if isinstance(raw, float):
        return raw, None
    if isinstance(raw, int):
        if raw > 0xFFFF:
            return float(raw & 0xFFFF), float((raw >> 16) & 0xFFFF)
        return float(raw), 0.0
    return None, None


def format_hms_code(attr: int, code: int) -> str:
    """Format raw MQTT HMS `(attr, code)` ints into Bambu `XXXX-XXXX-XXXX-XXXX` notation."""
    a_hi = (int(attr) >> 16) & 0xFFFF
    a_lo = int(attr) & 0xFFFF
    c_hi = (int(code) >> 16) & 0xFFFF
    c_lo = int(code) & 0xFFFF
    return f"{a_hi:04X}-{a_lo:04X}-{c_hi:04X}-{c_lo:04X}"


def _lookup_hms_text(formatted_code: str) -> Optional[str]:
    """Best-effort lookup of HMS human description from local Bambu Studio HMS tables."""
    _, bs_root = _find_bambu_studio()
    hms_dir = bs_root / "hms"
    if not hms_dir.exists():
        return None
    flat = formatted_code.replace("-", "").lower()
    for p in sorted(hms_dir.rglob("*en*.json")):
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
            if flat not in raw.lower():
                continue
            data = json.loads(raw)
        except Exception:
            continue
        stack: List[Any] = [data]
        while stack:
            obj = stack.pop()
            if isinstance(obj, dict):
                if str(obj.get("ecode", "")).lower() == flat and obj.get("intro"):
                    return str(obj["intro"])
                stack.extend(obj.values())
            elif isinstance(obj, list):
                stack.extend(obj)
    return None


def summarize_status_lines(state: Dict[str, Any]) -> List[str]:
    """Build human-readable status lines supporting both single-nozzle and H2D dual-nozzle telemetry."""
    pr = state.get("print", {})
    info = state.get("info", {})
    dev = pr.get("device") or {}
    lines: List[str] = []

    lines.append(
        f"State:        {pr.get('gcode_state')} (stage={pr.get('stg_cur')}, progress={pr.get('mc_percent')}%)"
    )

    # Dual-nozzle (H2D) vs single-nozzle (P1/X1/A1) temperatures
    ext_info = (dev.get("extruder") or {}).get("info")
    noz_meta = {int(n.get("id", i)): n for i, n in enumerate((dev.get("nozzle") or {}).get("info") or [])}
    bed_cur = pr.get("bed_temper")
    bed_tgt = pr.get("bed_target_temper")
    if bed_cur is None and isinstance((dev.get("bed") or {}).get("info"), dict):
        bed_cur, bed_tgt = _unpack_packed_temp(dev["bed"]["info"].get("temp"))

    chamber_cur = pr.get("chamber_temper")
    chamber_tgt = None
    if chamber_cur is None and isinstance((dev.get("ctc") or {}).get("info"), dict):
        chamber_cur, chamber_tgt = _unpack_packed_temp(dev["ctc"]["info"].get("temp"))

    if isinstance(ext_info, list) and ext_info:
        noz_parts = []
        for idx, e in enumerate(ext_info):
            eid = int(e.get("id", idx))
            cur_t, tgt_t = _unpack_packed_temp(e.get("temp"))
            meta = noz_meta.get(eid, {})
            spec = ""
            if meta.get("diameter"):
                noz_type = f" {meta['type']}" if meta.get("type") else ""
                spec = f" [{meta['diameter']}mm{noz_type}]"
            tgt_s = f"/{tgt_t:.0f}" if tgt_t else ""
            noz_parts.append(f"N{eid}={cur_t:.0f}{tgt_s}°C{spec}" if cur_t is not None else f"N{eid}=?{spec}")
        bed_s = f"bed={bed_cur}°C (target {bed_tgt}°C)" if bed_cur is not None else "bed=?"
        ch_s = ""
        if chamber_cur is not None:
            ch_s = f" | chamber={chamber_cur:.0f}°C" + (f" (target {chamber_tgt:.0f}°C)" if chamber_tgt else "")
        lines.append(f"Temps:        {', '.join(noz_parts)} | {bed_s}{ch_s}")
    else:
        ch_s = f" | chamber={chamber_cur}°C" if chamber_cur is not None else ""
        lines.append(
            f"Temps:        nozzle={pr.get('nozzle_temper')}°C (target {pr.get('nozzle_target_temper')}°C) "
            f"| bed={bed_cur}°C (target {bed_tgt}°C){ch_s}"
        )

    plate = (dev.get("plate") or {}).get("cur_id")
    if plate:
        lines.append(f"Build Plate:  {plate}")

    fname = pr.get("subtask_name") or pr.get("gcode_file")
    if fname:
        lines.append(f"File:         {fname}")

    hms_list = pr.get("hms") or []
    if hms_list:
        hms_parts = []
        for h in hms_list:
            fcode = format_hms_code(h.get("attr", 0), h.get("code", 0))
            desc = _lookup_hms_text(fcode)
            hms_parts.append(f"{fcode} ({desc})" if desc else fcode)
        lines.append(f"Print Error:  {pr.get('print_error')} | HMS ({len(hms_list)}):")
        for hp in hms_parts:
            lines.append(f"  - {hp}")
    else:
        lines.append(f"Print Error:  {pr.get('print_error')} | HMS: none")

    for mod in info.get("module", []):
        if mod.get("name") in ("ota", "mc", "ams/0", "th", "ext"):
            lines.append(f"Firmware:     {mod.get('name')} = {mod.get('sw_ver')}")

    ams = pr.get("ams", {})
    units = ams.get("ams", [])
    if units:
        lines.append("AMS Trays:")
        for unit in units:
            uid = int(unit.get("id", 0))
            u_temp = unit.get("temp")
            u_hum = unit.get("humidity_raw") or unit.get("humidity")
            meta_s = f" (temp={u_temp}°C, hum={u_hum}%)" if u_temp is not None else ""
            lines.append(f"  Unit {uid}{meta_s}:")
            for t in unit.get("tray", []):
                tid = int(t.get("id", 0))
                ttype = t.get("tray_type")
                if not ttype:
                    lines.append(f"    Slot {uid * 4 + tid}: [empty]")
                else:
                    lines.append(
                        f"    Slot {uid * 4 + tid}: type={ttype} brand={t.get('tray_sub_brands')} "
                        f"color=#{t.get('tray_color')} remain={t.get('remain')}%"
                    )

    vt = pr.get("vt_tray")
    if vt and vt.get("tray_type"):
        lines.append(
            f"External Spool (254): type={vt.get('tray_type')} brand={vt.get('tray_sub_brands')} color=#{vt.get('tray_color')}"
        )
    for vs in pr.get("vir_slot") or []:
        if vs.get("tray_type"):
            lines.append(
                f"External Spool ({vs.get('id')}): type={vs.get('tray_type')} "
                f"brand={vs.get('tray_sub_brands')} color=#{vs.get('tray_color')}"
            )
    return lines


def _summarize_status(state: Dict[str, Any]) -> None:
    for line in summarize_status_lines(state):
        print(line)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Direct Bambu Lab LAN-Mode Slicer & Printer Control (P1/A1/X1/H2D)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover Bambu Lab printers on the local LAN via SSDP")
    p_disc.add_argument("--timeout", type=float, default=4.0)

    sub.add_parser("status", help="Query live printer state, dual/single nozzle temps, chamber, firmware, HMS, and AMS trays")

    p_cam = sub.add_parser("camera", help="Capture a live JPEG frame from the chamber camera (RTSPS 322 or P1 port 6000)")
    p_cam.add_argument("--out", required=True, type=pathlib.Path)
    p_cam.add_argument("--protocol", choices=["auto", "rtsps", "p1"], default="auto")

    p_sl = sub.add_parser("slice", help="Slice an STL, 3MF, or .sc body with Bambu Studio CLI")
    p_sl.add_argument("input", type=pathlib.Path)
    p_sl.add_argument("--body", default=None)
    p_sl.add_argument("--out", required=True, type=pathlib.Path)
    p_sl.add_argument("--machine", default=None, help="Bambu Studio machine preset (default: BAMBU_MACHINE or P1S)")
    p_sl.add_argument("--filament", default=None, help="Bambu Studio filament preset (default: BAMBU_FILAMENT)")
    p_sl.add_argument("--interface-filament", default=None, help="Optional 2nd filament preset for support interfaces (slot 2)")
    p_sl.add_argument("--process", default=None, help="Bambu Studio process preset (default: BAMBU_PROCESS)")
    p_sl.add_argument("--bed-type", default=None, help="Build plate type (default: BAMBU_BED_TYPE or Textured PEI Plate)")
    p_sl.add_argument("--brim-type", default=None, help="Optional brim override (e.g. no_brim, outer_only)")
    p_sl.add_argument("--chamber", choices=["auto", "on", "off"], default="auto", help="Active chamber heating control")
    p_sl.add_argument("--support-type", default=None, help="Optional support mode (e.g. normal(manual), normal(auto), tree(auto))")
    p_sl.add_argument("--support-z-distance", type=float, default=0.0, help="Support top/bottom Z gap mm when interface filament is set")
    p_sl.add_argument("--support-interface-layers", type=int, default=2, help="Support interface layer count (default: 2)")
    p_sl.add_argument("--wipe-tower-xy", default=None, help="Optional dual-nozzle prime tower center 'X,Y' in mm")

    p_paint = sub.add_parser("paint-supports", help="Paint manual support enforcer triangles (paint_supports='4') inside a .3mf")
    p_paint.add_argument("input", type=pathlib.Path)
    p_paint.add_argument("--out", required=True, type=pathlib.Path)
    p_paint.add_argument(
        "--region",
        action="append",
        default=None,
        help="Optional bbox 'xmin,xmax,ymin,ymax,zmin,zmax' (repeatable; paints all overhang faces if omitted)",
    )
    p_paint.add_argument("--max-normal-z", type=float, default=-0.5)
    p_paint.add_argument("--min-z", type=float, default=0.2)
    p_paint.add_argument("--paint-value", default="4")

    p_prev = sub.add_parser("preview", help="Render Z-buffered 3D G-code preview PNG from .gcode or .gcode.3mf")
    p_prev.add_argument("input", type=pathlib.Path)
    p_prev.add_argument("--out", required=True, type=pathlib.Path)
    p_prev.add_argument("--plate", type=int, default=1)
    p_prev.add_argument("--azim", type=float, default=35.0)
    p_prev.add_argument("--elev", type=float, default=28.0)
    p_prev.add_argument("--width", type=int, default=1280)
    p_prev.add_argument("--height", type=int, default=860)
    p_prev.add_argument("--include-prime-tower", action="store_true")

    p_pr = sub.add_parser("print", help="Upload a sliced .gcode.3mf (FTPS or TLS :6000 eMMC) and start printing via MQTT")
    p_pr.add_argument("file", type=pathlib.Path)
    p_pr.add_argument("--ams-tray", type=int, default=None, help="AMS slot index (0-15)")
    p_pr.add_argument("--external", action="store_true", help="Use external spool (no AMS)")
    p_pr.add_argument("--storage", choices=["auto", "emmc", "sdcard"], default="auto", help="Upload target storage (default: auto)")
    p_pr.add_argument("--bed-type", default="auto", help="MQTT bed_type (e.g. auto, textured_plate)")
    p_pr.add_argument("--subtask-name", default=None, help="Optional display name for the print job")
    p_pr.add_argument("--remote-dir", default="/", help="FTPS upload directory when using sdcard (default: /; e.g. /cache)")
    p_pr.add_argument("--no-leveling", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "discover":
        printers = discover_printers(timeout_s=args.timeout)
        if not printers:
            print("No Bambu Lab printers responded to LAN SSDP discovery.")
            return
        for p in printers:
            print(
                f"{p['model_name']} ({p['model_code']}) | name={p['name']} | "
                f"ip={p['ip']} | serial={p['serial']} | fw={p['version']} | bind={p['bind']}"
            )
        return

    if args.cmd == "paint-supports":
        boxes: Optional[List[Dict[str, float]]] = None
        if args.region:
            boxes = []
            for raw_box in args.region:
                vals = [float(v.strip()) for v in raw_box.split(",")]
                if len(vals) != 6:
                    raise SystemExit(f"Expected 6 comma floats xmin,xmax,ymin,ymax,zmin,zmax, got {raw_box!r}")
                boxes.append({
                    "xmin": vals[0], "xmax": vals[1],
                    "ymin": vals[2], "ymax": vals[3],
                    "zmin": vals[4], "zmax": vals[5],
                })
        info = paint_3mf_supports(
            args.input,
            args.out,
            regions=boxes,
            max_normal_z=args.max_normal_z,
            min_z_mm=args.min_z,
            paint_value=args.paint_value,
        )
        print(json.dumps(info, indent=2))
        return

    if args.cmd == "preview":
        from cad_adapters.solidcraft.engine.gcode_preview import render_gcode_3d_preview

        info = render_gcode_3d_preview(
            args.input,
            args.out,
            width=args.width,
            height=args.height,
            azim_deg=args.azim,
            elev_deg=args.elev,
            plate_idx=args.plate,
            include_prime_tower=args.include_prime_tower,
        )
        print(json.dumps(info, indent=2))
        return

    if args.cmd == "slice":
        ch_opt = None if args.chamber == "auto" else (args.chamber == "on")
        wt_xy = None
        if args.wipe_tower_xy:
            parts = [float(v.strip()) for v in args.wipe_tower_xy.split(",")]
            if len(parts) != 2:
                raise SystemExit(f"Expected 'X,Y' for --wipe-tower-xy, got {args.wipe_tower_xy!r}")
            wt_xy = (parts[0], parts[1])
        out = slice_for_bambu(
            args.input,
            args.out,
            body=args.body,
            machine=args.machine,
            filament=args.filament,
            interface_filament=args.interface_filament,
            process=args.process,
            bed_type=args.bed_type,
            brim_type=args.brim_type,
            activate_chamber=ch_opt,
            support_type=args.support_type,
            support_interface_layers=args.support_interface_layers,
            support_z_distance=args.support_z_distance,
            wipe_tower_xy=wt_xy,
        )
        print("Sliced:", out)
        return

    ip, serial, code = load_bambu_config()
    if args.cmd == "status":
        st = fetch_status(ip, serial, code)
        _summarize_status(st)
    elif args.cmd == "camera":
        out = capture_camera_frame(ip, code, args.out, protocol=args.protocol)
        print(f"Captured chamber frame ({out.stat().st_size} bytes) -> {out}")
    elif args.cmd == "print":
        rname, storage_used = upload_print_file(
            ip,
            serial,
            code,
            args.file,
            storage=args.storage,
            remote_dir=args.remote_dir,
        )
        proto_label = "TLS :6000 (emmc)" if storage_used == "emmc" else "FTPS (sdcard)"
        print(f"Uploaded via {proto_label} -> {rname}")
        use_ams = not args.external
        ams_map = [args.ams_tray] if args.ams_tray is not None else ([254] if args.external else [0])
        rep = start_print_mqtt(
            ip,
            serial,
            code,
            rname,
            storage=storage_used,
            ams_mapping=ams_map,
            use_ams=use_ams,
            bed_type=args.bed_type,
            bed_leveling=not args.no_leveling,
            subtask_name=args.subtask_name,
        )
        print("MQTT print reply:", json.dumps(rep))


if __name__ == "__main__":
    main()
