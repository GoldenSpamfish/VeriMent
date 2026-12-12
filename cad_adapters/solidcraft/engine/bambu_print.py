"""Direct Bambu Lab LAN-Mode Slicing, Chamber Camera Inspection, FTPS Upload & MQTT Print CLI.

Usage:
  python -m antigravity_cad.bambu_print status
  python -m antigravity_cad.bambu_print camera --out bed.jpg
  python -m antigravity_cad.bambu_print slice <file.stl|file.sc> [--body BodyName] --out out.gcode.3mf
  python -m antigravity_cad.bambu_print print <file.gcode.3mf> [--ams-tray 0 | --external] [--no-leveling]

Reads printer connection details from environment variables or a local gitignored `.env` file:
  BAMBU_IP, BAMBU_SERIAL, BAMBU_ACCESS_CODE
"""

from __future__ import annotations

import argparse
import ftplib
import json
import os
import pathlib
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import paho.mqtt.client as mqtt


def load_bambu_config(env_path: Optional[pathlib.Path] = None) -> Tuple[str, str, str]:
    """Load (ip, serial, access_code) from env vars or nearest `.env` file."""
    vals: Dict[str, str] = {}
    candidates = [env_path] if env_path else [
        pathlib.Path.cwd() / ".env",
        pathlib.Path.home() / ".veriment.env",
    ]
    for p in candidates:
        if p and p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
            break
    ip = os.environ.get("BAMBU_IP") or vals.get("BAMBU_IP", "")
    serial = os.environ.get("BAMBU_SERIAL") or vals.get("BAMBU_SERIAL", "")
    code = os.environ.get("BAMBU_ACCESS_CODE") or vals.get("BAMBU_ACCESS_CODE", "")
    if not (ip and serial and code):
        raise RuntimeError(
            "Missing BAMBU_IP, BAMBU_SERIAL, or BAMBU_ACCESS_CODE (set in env or gitignored .env)."
        )
    return ip, serial, code


# ---------------------------------------------------------------------------
# 1. Implicit FTPS with TLS Session Reuse (required by Bambu Lab P1S/X1C vsftpd)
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


def upload_ftps(ip: str, access_code: str, local_file: pathlib.Path, remote_name: Optional[str] = None) -> str:
    """Upload a `.gcode.3mf` file to the P1S SD card root via Implicit FTPS (port 990)."""
    rname = remote_name or local_file.name
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    ftp = ImplicitFTP_TLS(context=ctx)
    ftp.connect(host=ip, port=990, timeout=15)
    ftp.login(user="bblp", passwd=access_code)
    ftp.prot_p()
    with local_file.open("rb") as f:
        ftp.storbinary(f"STOR /{rname}", f, blocksize=65536)
    try:
        ftp.quit()
    except Exception:
        ftp.close()
    return rname


# ---------------------------------------------------------------------------
# 2. P1S Chamber Camera Snapshot (port 6000 TLS binary JPEG stream)
# ---------------------------------------------------------------------------

def capture_camera_frame(
    ip: str, access_code: str, out_jpg: pathlib.Path, timeout: float = 15.0, skip_frames: int = 2
) -> pathlib.Path:
    """Capture a fresh JPEG snapshot from the Bambu Lab P1S chamber camera (port 6000).

    Discards the first `skip_frames` (default 2) frames so stale ESP32 ring-buffer
    frames from previous prints are flushed before saving.
    """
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
            # Read frames: 16-byte header -> (payload_size, itrack, flags, reserved)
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

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(jpeg_bytes)
    return out_jpg


# ---------------------------------------------------------------------------
# 3. MQTT Live Status & Print Command (port 8883 TLS)
# ---------------------------------------------------------------------------

def _connect_mqtt(ip: str, serial: str, access_code: str, on_msg) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("bblp", access_code)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    client.tls_set_context(ctx)

    connected = threading.Event()

    def _on_connect(c, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            c.subscribe(f"device/{serial}/report")
            connected.set()

    client.on_connect = _on_connect
    client.on_message = on_msg
    client.connect(ip, 8883, keepalive=30)
    client.loop_start()
    if not connected.wait(timeout=8.0):
        client.loop_stop()
        raise RuntimeError(f"Timed out connecting to P1S MQTT at {ip}:8883")
    return client


def fetch_status(ip: str, serial: str, access_code: str, wait_s: float = 5.0) -> Dict[str, Any]:
    """Request `pushall` over MQTT and return merged printer state dict."""
    state: Dict[str, Any] = {}
    got_pushall = threading.Event()

    def _on_msg(c, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except Exception:
            return
        if "print" in payload:
            state.setdefault("print", {}).update(payload["print"])
            if "gcode_state" in payload["print"] and ("ams" in payload["print"] or "vt_tray" in payload["print"]):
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


def start_print_mqtt(
    ip: str,
    serial: str,
    access_code: str,
    remote_3mf_name: str,
    *,
    plate_idx: int = 1,
    ams_mapping: Optional[List[int]] = None,
    use_ams: bool = True,
    bed_leveling: bool = True,
    timelapse: bool = False,
) -> Dict[str, Any]:
    """Send MQTT `project_file` command to start printing an already-uploaded `.3mf` on the P1S."""
    reply: Dict[str, Any] = {}
    got_reply = threading.Event()

    def _on_msg(c, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except Exception:
            return
        pr = payload.get("print", {})
        if pr.get("command") == "project_file" or pr.get("sequence_id") == "1001":
            reply.update(pr)
            got_reply.set()

    client = _connect_mqtt(ip, serial, access_code, _on_msg)
    try:
        cmd_obj = {
            "print": {
                "sequence_id": "1001",
                "command": "project_file",
                "param": f"Metadata/plate_{plate_idx}.gcode",
                "project_id": "0",
                "profile_id": "0",
                "task_id": "0",
                "subtask_id": "0",
                "subtask_name": pathlib.Path(remote_3mf_name).stem,
                "file": "",
                "url": f"ftp:///{remote_3mf_name}",
                "md5": "",
                "timelapse": timelapse,
                "bed_type": "auto",
                "bed_levelling": bed_leveling,
                "flow_cali": False,
                "vibration_cali": False,
                "layer_inspect": False,
                "use_ams": use_ams,
                "ams_mapping": ams_mapping if ams_mapping is not None else [0],
            }
        }
        client.publish(f"device/{serial}/request", json.dumps(cmd_obj))
        got_reply.wait(timeout=8.0)
    finally:
        client.loop_stop()
        client.disconnect()
    return reply


# ---------------------------------------------------------------------------
# 4. Bambu Studio CLI Slicer (with full `inherits` preset resolution)
# ---------------------------------------------------------------------------

def slice_for_bambu(
    input_path: pathlib.Path,
    out_3mf: pathlib.Path,
    *,
    body: Optional[str] = None,
    machine: str = "Bambu Lab P1S 0.4 nozzle",
    process: str = "0.20mm  Actual",
    filament: str = "PolyLite ASA @BBL X1C",
    bed_type: str = "Textured PEI Plate",
) -> pathlib.Path:
    """Slice an `.stl` or `.sc` (optionally isolating `body`) using Bambu Studio CLI."""
    bs_exe = pathlib.Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe")
    bs_root = pathlib.Path.home() / "AppData/Roaming/BambuStudio"

    def _build_index(kind: str) -> Dict[str, Dict[str, Any]]:
        idx: Dict[str, Dict[str, Any]] = {}
        bases = [bs_root / "system/BBL" / kind]
        user_root = bs_root / "user"
        if user_root.exists():
            for udir in user_root.iterdir():
                if udir.is_dir() and (udir / kind).exists():
                    bases.append(udir / kind)
        for base in bases:
            if base.exists():
                for p in base.glob("*.json"):
                    try:
                        d = json.loads(p.read_text(encoding="utf-8"))
                        idx[d.get("name") or p.stem] = d
                    except Exception:
                        pass
        return idx

    def _resolve(name: str, kind: str) -> Dict[str, Any]:
        idx = _build_index(kind)
        seen, chain, cur = set(), [], name
        while cur and cur not in seen and cur in idx:
            seen.add(cur)
            d = idx[cur]
            chain.append(d)
            cur = d.get("inherits")
        merged: Dict[str, Any] = {}
        for d in reversed(chain):
            merged.update(d)
        merged["type"] = kind
        merged["from"] = "system"
        merged.pop("inherits", None)
        return merged

    m_cfg = _resolve(machine, "machine")
    p_cfg = _resolve(process, "process")
    f_cfg = _resolve(filament, "filament")
    m_cfg["curr_bed_type"] = bed_type
    p_cfg["curr_bed_type"] = bed_type

    with tempfile.TemporaryDirectory(prefix="agcad_slice_") as td:
        tdp = pathlib.Path(td)
        stl_to_slice = input_path
        if input_path.suffix.lower() == ".sc":
            from antigravity_cad import sc_client as SC

            stl_to_slice = tdp / f"{body or input_path.stem}.stl"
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

        out_3mf.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(bs_exe),
            "--arrange", "1",
            "--ensure-on-bed",
            "--load-settings", f"{mp};{pp}",
            "--load-filaments", str(fp),
            "--slice", "0",
            "--outputdir", str(out_3mf.parent),
            "--export-3mf", out_3mf.name,
            str(stl_to_slice),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Bambu Studio CLI slice failed (rc={res.returncode}): {res.stderr[-600:]}")
    return out_3mf


def _summarize_status(state: Dict[str, Any]) -> None:
    pr = state.get("print", {})
    info = state.get("info", {})
    print(f"State:        {pr.get('gcode_state')} (stage={pr.get('stg_cur')}, progress={pr.get('mc_percent')}%)")
    print(f"Temps:        nozzle={pr.get('nozzle_temper')}°C (target {pr.get('nozzle_target_temper')}°C) | bed={pr.get('bed_temper')}°C (target {pr.get('bed_target_temper')}°C)")
    print(f"File:         {pr.get('subtask_name') or pr.get('gcode_file')}")
    print(f"Print Error:  {pr.get('print_error')} | HMS: {pr.get('hms')}")
    for mod in info.get("module", []):
        if mod.get("name") in ("ota", "mc", "ams/0"):
            print(f"Firmware:     {mod.get('name')} = {mod.get('sw_ver')}")
    ams = pr.get("ams", {})
    trays = []
    for unit in ams.get("ams", []):
        uid = int(unit.get("id", 0))
        for t in unit.get("tray", []):
            tid = int(t.get("id", 0))
            trays.append((uid * 4 + tid, t.get("tray_type"), t.get("tray_sub_brands"), t.get("tray_color"), t.get("remain")))
    if trays:
        print("AMS Trays:")
        for idx, ttype, brand, col, rem in trays:
            print(f"  Slot {idx}: type={ttype} brand={brand} color=#{col} remain={rem}%")
    vt = pr.get("vt_tray")
    if vt:
        print(f"External Spool (254): type={vt.get('tray_type')} brand={vt.get('tray_sub_brands')} color=#{vt.get('tray_color')}")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Direct Bambu Lab LAN-Mode Slicer & Printer Control")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Query live P1S state, temps, firmware, and AMS trays")

    p_cam = sub.add_parser("camera", help="Capture a live JPEG frame from the P1S chamber camera")
    p_cam.add_argument("--out", required=True, type=pathlib.Path)

    p_sl = sub.add_parser("slice", help="Slice an STL or .sc body with Bambu Studio CLI")
    p_sl.add_argument("input", type=pathlib.Path)
    p_sl.add_argument("--body", default=None)
    p_sl.add_argument("--out", required=True, type=pathlib.Path)
    p_sl.add_argument("--filament", default="PolyLite ASA @BBL X1C")
    p_sl.add_argument("--process", default="0.20mm  Actual")
    p_sl.add_argument("--bed-type", default="Textured PEI Plate")

    p_pr = sub.add_parser("print", help="Upload a sliced .gcode.3mf via FTPS and start printing via MQTT")
    p_pr.add_argument("file", type=pathlib.Path)
    p_pr.add_argument("--ams-tray", type=int, default=None, help="AMS slot index (0-3)")
    p_pr.add_argument("--external", action="store_true", help="Use external spool (no AMS)")
    p_pr.add_argument("--no-leveling", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "slice":
        out = slice_for_bambu(
            args.input, args.out, body=args.body,
            filament=args.filament, process=args.process, bed_type=args.bed_type,
        )
        print("Sliced:", out)
        return

    ip, serial, code = load_bambu_config()
    if args.cmd == "status":
        st = fetch_status(ip, serial, code)
        _summarize_status(st)
    elif args.cmd == "camera":
        out = capture_camera_frame(ip, code, args.out)
        print(f"Captured chamber frame ({out.stat().st_size} bytes) -> {out}")
    elif args.cmd == "print":
        rname = upload_ftps(ip, code, args.file)
        print(f"Uploaded via FTPS -> /{rname}")
        use_ams = not args.external
        ams_map = [args.ams_tray] if args.ams_tray is not None else ([254] if args.external else [0])
        rep = start_print_mqtt(
            ip, serial, code, rname,
            ams_mapping=ams_map, use_ams=use_ams, bed_leveling=not args.no_leveling,
        )
        print("MQTT print reply:", json.dumps(rep))


if __name__ == "__main__":
    main()
