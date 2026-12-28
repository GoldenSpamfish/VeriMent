"""Pure-stdlib Bambu Lab LAN TLS :6000 (`BambuTunnelLocal`) eMMC/storage client.

Provides direct framed TLS control & file-transfer access on port 6000 for Bambu Lab
printers (such as H2D/H2D Pro/H2S/H2C with `sdcard: False` when no USB flash drive is
mounted and FTPS :990 fails with 553). Zero third-party dependencies.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import json
import pathlib
import random
import socket
import ssl
import struct
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

# Client -> printer (byte 7 of magic = 0x01). Server replies use 0x00.
MAGIC_LOGIN = 0x0101013F
MAGIC_CTRL = 0x0102013F

MTYPE_CTRL_SETUP = 12291
MTYPE_CTRL_JSON = 12289

RESULT_OK = 0
RESULT_CONTINUE = 1
RESULT_OK_ALT = 19


class BambuTunnelError(OSError):
    """Raised when the Bambu TLS :6000 file-transfer session fails."""


@dataclass(frozen=True)
class TunnelFileEntry:
    name: str
    path: str
    size: int
    time: int = 0
    date: str = ""
    storage: str = ""


def build_frame_header(payload_len: int, magic: int, seq: int) -> bytes:
    """Pack a 16-byte BambuTunnelLocal frame header."""
    hdr = bytearray(16)
    struct.pack_into("<I", hdr, 0, payload_len)
    struct.pack_into("<I", hdr, 4, magic)
    struct.pack_into("<I", hdr, 8, seq)
    return bytes(hdr)


def build_login_payload(username: str, access_code: str) -> bytes:
    """Pack the 16-byte login payload (8-byte username + 8-byte LAN access code)."""
    user = username.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
    code = access_code.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
    return user + code


def build_ctrl_setup_json(pid: str, *, client_ver: str = "02.03.00.00") -> bytes:
    """Build the channel-0x02 control-session setup JSON payload."""
    obj = {
        "sequence": 0,
        "mtype": MTYPE_CTRL_SETUP,
        "req": {
            "t_av": 1,
            "mtype": MTYPE_CTRL_JSON,
            "peer_t": 3,
            "pid": pid,
            "ver": client_ver,
        },
    }
    return json.dumps(obj, separators=(",", ":")).encode("ascii")


def wrap_ctrl_json(obj: Dict[str, Any]) -> bytes:
    """Encode a control JSON object with default `mtype=MTYPE_CTRL_JSON`."""
    if "mtype" not in obj:
        obj = {"mtype": MTYPE_CTRL_JSON, **obj}
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def parse_frames(data: bytes) -> List[Tuple[int, int, int, bytes]]:
    """Parse all complete framed packets from `data` -> list of `(len, magic, seq, body)`."""
    out: List[Tuple[int, int, int, bytes]] = []
    i = 0
    while i + 16 <= len(data):
        pl = struct.unpack_from("<I", data, i)[0]
        magic = struct.unpack_from("<I", data, i + 4)[0]
        seq = struct.unpack_from("<I", data, i + 8)[0]
        frame_len = 16 + pl
        if i + frame_len > len(data):
            break
        out.append((pl, magic, seq, data[i + 16 : i + frame_len]))
        i += frame_len
    return out


def _json_prefix_end(data: bytes) -> Optional[int]:
    if not data.startswith(b"{"):
        return None
    depth = 0
    in_str = False
    esc = False
    for i, b in enumerate(data):
        if in_str:
            if esc:
                esc = False
            elif b == ord("\\"):
                esc = True
            elif b == ord('"'):
                in_str = False
            continue
        if b == ord('"'):
            in_str = True
        elif b == ord("{"):
            depth += 1
        elif b == ord("}"):
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def split_text_and_binary(data: bytes) -> Tuple[Optional[str], bytes]:
    """Split a frame body into leading JSON text (if any) and trailing binary chunk."""
    if not data:
        return None, b""

    jend = _json_prefix_end(data)
    if jend is not None:
        try:
            text = data[:jend].decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            i = jend
            if i + 1 < len(data) and data[i : i + 2] == b"\n\n":
                i += 2
            elif i + 3 < len(data) and data[i : i + 4] == b"\r\n\r\n":
                i += 4
            return text, data[i:]

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, data
    if text.isprintable() or all(c in "\n\r\t" for c in text):
        return text, b""
    return None, data


def _parse_file_entries(reply: Dict[str, Any], storage: str = "") -> List[TunnelFileEntry]:
    resp = reply.get("reply") or {}
    raw = resp.get("file_lists")
    if not isinstance(raw, list):
        return []
    out: List[TunnelFileEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(
            TunnelFileEntry(
                name=str(item.get("name") or ""),
                path=str(item.get("path") or ""),
                size=int(item.get("size") or 0),
                time=int(item.get("time") or 0),
                date=str(item.get("date") or ""),
                storage=storage,
            )
        )
    return out


class BambuTunnelSession:
    """Framed TLS :6000 file-transfer session (`BambuTunnelLocal`)."""

    def __init__(
        self,
        ssl_sock: Any,
        *,
        seq_base: Optional[int] = None,
        quiet: bool = True,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._ssl = ssl_sock
        self._frame_seq = seq_base if seq_base is not None else random.randint(1, 0x7FFFFFFF)
        self._cmd_seq = 1
        self._quiet = quiet
        self._log = log or (lambda msg: print(msg, flush=True))
        self._stop = threading.Event()
        self._sync_depth = 0
        self._rx_buf = bytearray()
        self._lock = threading.Lock()
        self._rx_cv = threading.Condition(self._lock)
        self._reader = threading.Thread(target=self._recv_loop, daemon=True)

    def __enter__(self) -> "BambuTunnelSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def pid(self) -> str:
        return f"{self._frame_seq & 0xFFFFFFFF:08x}"

    def start(self) -> None:
        self._reader.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._ssl.close()
        except OSError:
            pass
        with self._rx_cv:
            self._rx_cv.notify_all()

    def _next_frame_seq(self) -> int:
        s = self._frame_seq
        self._frame_seq += 1
        return s

    def _next_cmd_seq(self) -> int:
        s = self._cmd_seq
        self._cmd_seq += 1
        return s

    def _emit(self, msg: str) -> None:
        if not self._quiet:
            self._log(msg)

    def _send_frame(self, magic: int, payload: bytes) -> None:
        hdr = build_frame_header(len(payload), magic, self._next_frame_seq())
        with self._lock:
            self._ssl.sendall(hdr)
            if payload:
                self._ssl.sendall(payload)

    def _recv_once(self, timeout: float = 2.0) -> bytes:
        self._ssl.settimeout(timeout)
        chunks: List[bytes] = []
        try:
            while True:
                chunk = self._ssl.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        except socket.timeout:
            pass
        finally:
            self._ssl.settimeout(None)
        return b"".join(chunks)

    @contextmanager
    def _sync_recv(self) -> Iterator[None]:
        with self._lock:
            self._sync_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._sync_depth -= 1

    def _pop_body_frame(self, timeout: float) -> Tuple[Optional[Dict[str, Any]], bytes]:
        deadline = time.monotonic() + timeout
        with self._rx_cv:
            while time.monotonic() < deadline:
                if len(self._rx_buf) >= 16:
                    pl = struct.unpack_from("<I", self._rx_buf, 0)[0]
                    frame_len = 16 + pl
                    if len(self._rx_buf) >= frame_len:
                        body = bytes(self._rx_buf[16:frame_len])
                        del self._rx_buf[:frame_len]
                        text, binary = split_text_and_binary(body)
                        if text:
                            try:
                                obj = json.loads(text)
                            except json.JSONDecodeError:
                                return None, binary
                            if isinstance(obj, dict):
                                return obj, binary
                if self._stop.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._rx_cv.wait(timeout=min(0.5, remaining))
        return None, b""

    def _pop_json_frame(self, timeout: float) -> Optional[Dict[str, Any]]:
        obj, _bin = self._pop_body_frame(timeout)
        return obj

    def _recv_loop(self) -> None:
        self._ssl.settimeout(0.5)
        raw_rx = bytearray()
        try:
            while not self._stop.is_set():
                try:
                    data = self._ssl.recv(65536)
                except (ssl.SSLWantReadError, BlockingIOError, socket.timeout):
                    continue
                except OSError as exc:
                    if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        continue
                    if not self._stop.is_set():
                        self._emit(f"<< recv error: {exc}")
                    break
                if not data:
                    self._stop.set()
                    break
                # Always accumulate and parse whole length-prefixed frames so unsolicited traffic
                # outside `_sync_recv()` never splits a frame mid-header and desynchronizes `_rx_buf`!
                raw_rx.extend(data)
                while len(raw_rx) >= 16:
                    pl = struct.unpack_from("<I", raw_rx, 0)[0]
                    if pl > 64 * 1024 * 1024:
                        # Guard against corrupt stream framing
                        self._emit(f"<< bogus tunnel frame length {pl}; closing")
                        self._stop.set()
                        break
                    frame_len = 16 + pl
                    if len(raw_rx) < frame_len:
                        break
                    frame = bytes(raw_rx[:frame_len])
                    del raw_rx[:frame_len]
                    with self._rx_cv:
                        if self._sync_depth > 0:
                            self._rx_buf.extend(frame)
                            self._rx_cv.notify_all()
        finally:
            self._stop.set()
            with self._rx_cv:
                self._rx_cv.notify_all()

    def handshake(self, username: str, access_code: str, *, settle_timeout: float = 2.0) -> None:
        """Perform the two-stage login + CTRL setup handshake."""
        self._send_frame(MAGIC_LOGIN, build_login_payload(username, access_code))
        self._recv_once(settle_timeout)
        self._send_frame(MAGIC_CTRL, build_ctrl_setup_json(self.pid))
        self._recv_once(min(3.0, settle_timeout + 1.0))

    def send_ctrl_json(self, obj: Dict[str, Any]) -> None:
        self._send_frame(MAGIC_CTRL, wrap_ctrl_json(obj))

    def list_files(self, file_type: str = "model", storage: str = "emmc", *, timeout: float = 30.0) -> List[TunnelFileEntry]:
        req: Dict[str, Any] = {"type": file_type, "api_version": 2, "notify": "DETAIL"}
        if storage:
            req["storage"] = storage
        with self._sync_recv():
            seq = self._next_cmd_seq()
            self.send_ctrl_json({"cmdtype": 1, "sequence": seq, "req": req})
            reply = self._pop_json_frame(timeout)
            if reply is None:
                raise BambuTunnelError("list_files: no reply from printer")
            result = reply.get("result")
            if result not in (RESULT_OK, RESULT_CONTINUE):
                raise BambuTunnelError(f"list_files failed (result={result})")
            return _parse_file_entries(reply, storage=storage)

    def delete_by_name(self, remote_name: str, storage: str = "emmc", *, timeout: float = 30.0) -> None:
        req: Dict[str, Any] = {"delete": [remote_name], "storage": storage}
        with self._sync_recv():
            seq = self._next_cmd_seq()
            self.send_ctrl_json({"cmdtype": 3, "sequence": seq, "req": req})
            reply = self._pop_json_frame(timeout)
            if reply is None:
                raise BambuTunnelError("delete_by_name: no reply from printer")
            result = reply.get("result")
            if result not in (RESULT_OK, RESULT_CONTINUE, RESULT_OK_ALT):
                raise BambuTunnelError(f"delete_by_name failed (result={result})")

    def upload_bytes(
        self,
        data: bytes,
        storage: str,
        remote_name: str,
        *,
        init_timeout: float = 30.0,
        finish_timeout: float = 180.0,
    ) -> None:
        """Stream `data` into `storage` (e.g. `'emmc'`) using `cmdtype=5` chunked upload."""
        with self._sync_recv():
            seq = self._next_cmd_seq()
            init_req = {
                "type": "model",
                "storage": storage,
                "path": remote_name,
                "total": len(data),
            }
            self.send_ctrl_json({"cmdtype": 5, "sequence": seq, "req": init_req})
            reply = self._pop_json_frame(init_timeout)
            if reply is None:
                raise BambuTunnelError("upload: no init reply from printer")
            result = reply.get("result")
            if result not in (RESULT_CONTINUE, RESULT_OK_ALT):
                raise BambuTunnelError(f"upload init failed (result={result})")

            resp = reply.get("reply") or {}
            chunk_kb = int(resp.get("chunk_size") or 0)
            offset = int(resp.get("offset") or 0)
            if chunk_kb <= 0:
                raise BambuTunnelError("upload: printer reply missing valid chunk_size")
            chunk_size = chunk_kb * 1024

            md5 = hashlib.md5()
            if offset > 0:
                md5.update(data[:offset])
            frag_id = 0
            while offset < len(data):
                end = min(offset + chunk_size, len(data))
                chunk = data[offset:end]
                md5.update(chunk)
                frag_req: Dict[str, Any] = {
                    "frag_id": frag_id,
                    "offset": offset,
                    "size": len(chunk),
                }
                if end >= len(data):
                    frag_req["file_md5"] = md5.hexdigest().lower()
                body = wrap_ctrl_json({"cmdtype": 5, "sequence": seq, "req": frag_req})
                self._send_frame(MAGIC_CTRL, body + b"\n\n" + chunk)
                offset = end
                frag_id += 1

            if len(data) == 0:
                frag_req = {"frag_id": 0, "offset": 0, "size": 0, "file_md5": md5.hexdigest().lower()}
                body = wrap_ctrl_json({"cmdtype": 5, "sequence": seq, "req": frag_req})
                self._send_frame(MAGIC_CTRL, body + b"\n\n")

            chunk_reply = self._pop_json_frame(finish_timeout)
            if chunk_reply is None:
                raise BambuTunnelError("upload: no completion reply after chunks")
            cr = chunk_reply.get("result")
            if cr not in (RESULT_OK, RESULT_OK_ALT):
                raise BambuTunnelError(f"upload failed after chunks (result={cr})")

    def upload_file(
        self,
        local_path: pathlib.Path | str,
        storage: str,
        remote_name: str,
    ) -> None:
        data = pathlib.Path(local_path).read_bytes()
        self.upload_bytes(data, storage, remote_name)


def connect_tls_6000(
    host: str,
    port: int = 6000,
    *,
    serial: Optional[str] = None,
    timeout: float = 10.0,
) -> ssl.SSLSocket:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=timeout)
    return ctx.wrap_socket(raw, server_hostname=serial or host)


def connect_tunnel_6000(
    host: str,
    access_code: str,
    *,
    port: int = 6000,
    username: str = "bblp",
    serial: Optional[str] = None,
    timeout: float = 10.0,
    quiet: bool = True,
) -> BambuTunnelSession:
    """Open, handshake, and start a live `BambuTunnelSession` on port 6000."""
    ssl_sock = connect_tls_6000(host, port=port, serial=serial, timeout=timeout)
    session = BambuTunnelSession(ssl_sock, quiet=quiet)
    try:
        session.handshake(username, access_code)
        session.start()
        return session
    except Exception:
        session.close()
        raise


def upload_tunnel_6000(
    ip: str,
    access_code: str,
    local_file: pathlib.Path,
    remote_name: Optional[str] = None,
    *,
    storage: str = "emmc",
    serial: Optional[str] = None,
    port: int = 6000,
    settle_s: float = 0.5,
) -> str:
    """Upload a `.gcode.3mf` file to printer eMMC/internal storage via TLS port 6000."""
    rname = (remote_name or pathlib.Path(local_file).name).lstrip("/")
    with connect_tunnel_6000(ip, access_code, port=port, serial=serial, quiet=True) as sess:
        if settle_s > 0:
            time.sleep(settle_s)
        sess.upload_file(local_file, storage, rname)
    return rname
