"""Zero-Dependency ArduPilot DataFlash `.bin` + `.log` Writer & Round-Trip Verifier.

Produces 100% ArduPilot-spec binary DataFlash logs (`0xA3 0x95` framed packets + `FMT` type 128
self-describing headers) compatible with Mission Planner, MAVExplorer, PlotJuggler, and UAV LogViewer,
plus human-readable `.log` ASCII text mirrors.

Also provides `verify_bin_log(path)` to independently parse any `.bin` / `.BIN` DataFlash log from
byte 0 to EOF, validating sync headers, `FMT` payload lengths, and struct unpackability.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct
from typing import Any, Dict, List, Optional, Tuple


HEAD1 = 0xA3
HEAD2 = 0x95
FMT_TYPE = 128

# ArduPilot DataFlash format characters -> (python struct fmt, scale factor when packing float)
AP_FMT_MAP: Dict[str, Tuple[str, float]] = {
    "a": ("32h", 1.0),
    "b": ("b", 1.0),
    "B": ("B", 1.0),
    "h": ("h", 1.0),
    "H": ("H", 1.0),
    "i": ("i", 1.0),
    "I": ("I", 1.0),
    "f": ("f", 1.0),
    "d": ("d", 1.0),
    "n": ("4s", 1.0),
    "N": ("16s", 1.0),
    "Z": ("64s", 1.0),
    "c": ("h", 100.0),      # int16 * 100
    "C": ("H", 100.0),      # uint16 * 100
    "e": ("i", 100.0),      # int32 * 100
    "E": ("I", 100.0),      # uint32 * 100
    "L": ("i", 1e7),        # lat/lon int32 * 1e7
    "M": ("B", 1.0),        # flight mode uint8
    "q": ("q", 1.0),        # int64
    "Q": ("Q", 1.0),        # uint64 (TimeUS)
}


@dataclass
class _MsgDef:
    msg_type: int
    name: str
    fmt: str
    cols: List[str]
    struct_fmt: str
    packet_len: int


class ArduPilotLogWriter:
    """Writes genuine ArduPilot DataFlash `.bin` + `.log` logs with zero external dependencies."""

    def __init__(self, bin_path: str | Path, log_path: str | Path | None = None) -> None:
        self.bin_path = Path(bin_path)
        self.log_path = Path(log_path) if log_path is not None else self.bin_path.with_suffix(".log")
        self.bin_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._bin_fh = self.bin_path.open("wb")
        self._log_fh = self.log_path.open("w", encoding="utf-8", newline="\n")
        self._defs: Dict[str, _MsgDef] = {}
        self._counts: Dict[str, int] = {}

        # Always define FMT (type 128) first per ArduPilot DataFlash specification
        self._register_fmt(128, "FMT", "BBnNZ", ["Type", "Length", "Name", "Format", "Columns"])

        # Standard ArduPilot DataFlash log message schemas (AP_Logger/LogStructure.h)
        self._register_fmt(1, "ATT", "QccccCCCCB", ["TimeUS", "DesRoll", "Roll", "DesPitch", "Pitch", "DesYaw", "Yaw", "ErrRP", "ErrYaw", "AEKF"])
        self._register_fmt(2, "RATE", "Qffffffffffff", ["TimeUS", "RDes", "R", "ROut", "PDes", "P", "POut", "YDes", "Y", "YOut", "ADes", "A", "AOut"])
        self._register_fmt(3, "BARO", "QBffcfIffB", ["TimeUS", "I", "Alt", "Press", "Temp", "CRt", "SMS", "Offset", "GndTemp", "Health"])
        self._register_fmt(4, "RCOU", "QHHHHHHHHHHHHHH", ["TimeUS", "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10", "C11", "C12", "C13", "C14"])
        self._register_fmt(5, "BAT", "QBfffffcfhB", ["TimeUS", "Inst", "Volt", "VoltR", "Curr", "CurrTot", "EnrgTot", "Temp", "Res", "RemPct", "Health"])
        self._register_fmt(6, "IMU", "QBffffffIIfBB", ["TimeUS", "I", "GyrX", "GyrY", "GyrZ", "AccX", "AccY", "AccZ", "EG", "EA", "T", "GH", "AH"])
        self._register_fmt(7, "ESC", "QBifffhf", ["TimeUS", "Instance", "RPM", "RawRPM", "Volt", "Curr", "Temp", "CTot"])
        self._register_fmt(8, "MODE", "QMBB", ["TimeUS", "Mode", "ModeNum", "Rsn"])
        self._register_fmt(9, "MSG", "QZ", ["TimeUS", "Message"])
        self._register_fmt(10, "POS", "QLLfff", ["TimeUS", "Lat", "Lng", "Alt", "RelHomeAlt", "RelOriginAlt"])
        self._register_fmt(11, "CTRL", "QffffffffB", ["TimeUS", "Fx", "Tx", "Ty", "Tz", "RShed", "SScale", "SigMin", "TethN", "Degr"])

    def _register_fmt(self, msg_type: int, name: str, fmt: str, cols: List[str]) -> None:
        s_fmt = "<" + "".join(AP_FMT_MAP[ch][0] for ch in fmt)
        plen = 3 + struct.calcsize(s_fmt)
        md = _MsgDef(msg_type=msg_type, name=name, fmt=fmt, cols=cols, struct_fmt=s_fmt, packet_len=plen)
        self._defs[name] = md
        self._counts[name] = 0

        # Emit binary FMT packet (type 128, fixed 89 bytes: 3 hdr + 1+1+4+16+64)
        name_b = name.encode("ascii")[:4].ljust(4, b"\x00")
        fmt_b = fmt.encode("ascii")[:16].ljust(16, b"\x00")
        cols_b = ",".join(cols).encode("ascii")[:64].ljust(64, b"\x00")
        payload = struct.pack("<BB4s16s64s", msg_type, plen, name_b, fmt_b, cols_b)
        self._bin_fh.write(bytes([HEAD1, HEAD2, FMT_TYPE]) + payload)
        self._log_fh.write(f"FMT, {msg_type}, {plen}, {name}, {fmt}, {','.join(cols)}\n")

    def write(self, name: str, *values: Any) -> None:
        md = self._defs[name]
        if len(values) != len(md.fmt):
            raise ValueError(f"{name}: expected {len(md.fmt)} values, got {len(values)}")

        packed_vals: List[Any] = []
        txt_vals: List[str] = []
        for ch, val in zip(md.fmt, values):
            sf, scale = AP_FMT_MAP[ch]
            if sf.endswith("s"):
                nbytes = int(sf[:-1])
                s = str(val)
                packed_vals.append(s.encode("ascii", errors="replace")[:nbytes].ljust(nbytes, b"\x00"))
                txt_vals.append(s)
            elif sf in ("f", "d"):
                fval = float(val)
                packed_vals.append(fval)
                txt_vals.append(f"{fval:.4f}")
            else:
                ival = int(round(float(val) * scale))
                if sf == "b":
                    ival = max(-128, min(127, ival))
                elif sf == "B":
                    ival = max(0, min(255, ival))
                elif sf == "h":
                    ival = max(-32768, min(32767, ival))
                elif sf == "H":
                    ival = max(0, min(65535, ival))
                elif sf == "i":
                    ival = max(-2147483648, min(2147483647, ival))
                elif sf == "I":
                    ival = max(0, min(4294967295, ival))
                elif sf == "Q":
                    ival = max(0, ival)
                packed_vals.append(ival)
                if scale != 1.0:
                    txt_vals.append(f"{float(val):.7f}" if scale >= 1e6 else f"{float(val):.2f}")
                else:
                    txt_vals.append(str(ival))

        payload = struct.pack(md.struct_fmt, *packed_vals)
        self._bin_fh.write(bytes([HEAD1, HEAD2, md.msg_type]) + payload)
        self._log_fh.write(f"{name}, " + ", ".join(txt_vals) + "\n")
        self._counts[name] += 1

    def close(self) -> Dict[str, int]:
        self._bin_fh.close()
        self._log_fh.close()
        return dict(self._counts)

    def __enter__(self) -> "ArduPilotLogWriter":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def verify_bin_log(bin_path: str | Path, *, strict: bool = True) -> Dict[str, Any]:
    """Independently parse an ArduPilot `.bin`/`.BIN` DataFlash log from byte 0 to EOF.

    Works on both `ArduPilotLogWriter` outputs and native ArduPilot SITL `logs/*.BIN` files.
    When `strict=False`, stops cleanly on trailing partial bytes written during sudden SITL exit.
    """
    raw = Path(bin_path).read_bytes()
    n = len(raw)
    pos = 0
    fmts: Dict[int, Tuple[str, int, str, List[str], Optional[str]]] = {}
    counts: Dict[str, int] = {}
    total_packets = 0

    while pos < n:
        if pos + 3 > n:
            if not strict:
                break
            raise ValueError(f"Truncated header at byte {pos}/{n}")
        if raw[pos] != HEAD1 or raw[pos + 1] != HEAD2:
            if not strict and total_packets > 0:
                # Resync forward if ArduPilot flushed an incomplete tail packet on SIGTERM
                nxt = raw.find(bytes([HEAD1, HEAD2]), pos + 1)
                if nxt < 0:
                    break
                pos = nxt
                continue
            raise ValueError(f"Lost sync at byte {pos}: got {raw[pos]:#x} {raw[pos+1]:#x}")
        mtype = raw[pos + 2]
        if mtype == FMT_TYPE:
            if pos + 89 > n:
                if not strict:
                    break
                raise ValueError(f"Truncated FMT packet at byte {pos}")
            t_id, m_len, nm_b, fmt_b, cols_b = struct.unpack_from("<BB4s16s64s", raw, pos + 3)
            nm = nm_b.split(b"\x00", 1)[0].decode("ascii", errors="replace")
            fmt_s = fmt_b.split(b"\x00", 1)[0].decode("ascii", errors="replace")
            cols = cols_b.split(b"\x00", 1)[0].decode("ascii", errors="replace").split(",")
            s_fmt: Optional[str] = None
            if all(ch in AP_FMT_MAP for ch in fmt_s):
                s_fmt = "<" + "".join(AP_FMT_MAP[ch][0] for ch in fmt_s)
                expected_len = 3 + struct.calcsize(s_fmt)
                if strict and m_len != expected_len:
                    raise ValueError(f"FMT length mismatch for {nm}: header={m_len}, struct={expected_len}")
            fmts[t_id] = (nm, m_len, fmt_s, cols, s_fmt)
            counts["FMT"] = counts.get("FMT", 0) + 1
            pos += 89
        else:
            if mtype not in fmts:
                if not strict and total_packets > 0:
                    break
                raise ValueError(f"Unknown message type {mtype} at byte {pos}")
            nm, m_len, fmt_s, cols, s_fmt = fmts[mtype]
            if m_len < 3 or pos + m_len > n:
                if not strict:
                    break
                raise ValueError(f"Truncated {nm} packet at byte {pos}/{n}")
            if s_fmt is not None and (3 + struct.calcsize(s_fmt) == m_len):
                struct.unpack_from(s_fmt, raw, pos + 3)
            counts[nm] = counts.get(nm, 0) + 1
            pos += m_len
        total_packets += 1

    return {
        "valid": total_packets > 0 and len(fmts) > 0,
        "bytes": n,
        "parsed_bytes": pos,
        "total_packets": total_packets,
        "defined_types": len(fmts),
        "message_counts": counts,
    }
