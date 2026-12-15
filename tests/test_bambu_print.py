"""Unit tests for generic Bambu Lab LAN printer control (P1/A1/X1/H2D) — fully offline/mocked."""

from __future__ import annotations

import pathlib

import pytest

from cad_adapters.solidcraft.engine import bambu_print as bp


def test_parse_ssdp_h2d_packet():
    pkt = (
        "HTTP/1.1 200 OK\r\n"
        "Location: 192.0.2.10\r\n"
        "USN: 094000000000001\r\n"
        "DevModel.bambu.com: O1D\r\n"
        "DevName.bambu.com: Test-H2D\r\n"
        "DevBind.bambu.com: free\r\n"
        "Devseclink.bambu.com: secure\r\n"
        "DevVersion.bambu.com: 01.03.00.00\r\n\r\n"
    ).encode("utf-8")
    parsed = bp._parse_ssdp_packet(pkt, "192.0.2.10")
    assert parsed is not None
    assert parsed["serial"] == "094000000000001"
    assert parsed["ip"] == "192.0.2.10"
    assert parsed["model_code"] == "O1D"
    assert parsed["model_name"] == "Bambu Lab H2D"
    assert parsed["bind"] == "free"
    assert parsed["version"] == "01.03.00.00"


def test_load_bambu_config_from_explicit_env_and_auto_ssdp(tmp_path: pathlib.Path, monkeypatch):
    for k in ("BAMBU_IP", "BAMBU_SERIAL", "BAMBU_ACCESS_CODE", "BAMBU_MACHINE", "BAMBU_PROCESS", "BAMBU_FILAMENT"):
        monkeypatch.delenv(k, raising=False)

    env_file = tmp_path / ".veriment.env"
    env_file.write_text(
        "BAMBU_IP=auto\n"
        "BAMBU_SERIAL=094000000000001\n"
        "BAMBU_ACCESS_CODE=12345678\n"
        "BAMBU_MACHINE=Bambu Lab H2D 0.4 nozzle\n"
        "BAMBU_PROCESS=0.20mm Standard @BBL H2D\n"
        "BAMBU_FILAMENT=Bambu PLA Basic @BBL H2D\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        bp,
        "discover_printers",
        lambda timeout_s=4.5: [
            {"serial": "094000000000001", "ip": "192.0.2.42", "model_code": "O1D", "model_name": "Bambu Lab H2D"}
        ],
    )
    ip, serial, code = bp.load_bambu_config(env_path=env_file)
    assert (ip, serial, code) == ("192.0.2.42", "094000000000001", "12345678")

    cfg = bp.load_bambu_settings(env_path=env_file)
    assert cfg["machine"] == "Bambu Lab H2D 0.4 nozzle"
    assert cfg["process"] == "0.20mm Standard @BBL H2D"
    assert cfg["filament"] == "Bambu PLA Basic @BBL H2D"


def test_unpack_packed_temp_and_hms_formatting():
    # Plain idle integer temperature
    assert bp._unpack_packed_temp(43) == (43.0, 0.0)
    # Bit-packed (target=220 << 16) | current=219
    assert bp._unpack_packed_temp((220 << 16) | 219) == (219.0, 220.0)
    # Standard Bambu HMS 64-bit hex grouping
    assert bp.format_hms_code(0x07006000, 0x00020001) == "0700-6000-0002-0001"
    assert bp.format_hms_code(0x05000300, 0x0002000E) == "0500-0300-0002-000E"


def test_summarize_status_lines_h2d_dual_nozzle():
    state = {
        "print": {
            "gcode_state": "RUNNING",
            "stg_cur": 0,
            "mc_percent": 42,
            "bed_temper": 60.0,
            "bed_target_temper": 60.0,
            "print_error": 0,
            "hms": [{"attr": 0x07006000, "code": 0x00020001}],
            "device": {
                "extruder": {
                    "info": [
                        {"id": 0, "temp": (220 << 16) | 219},
                        {"id": 1, "temp": 42},
                    ]
                },
                "nozzle": {
                    "info": [
                        {"id": 0, "diameter": 0.4, "type": "HS01"},
                        {"id": 1, "diameter": 0.4, "type": "HS01"},
                    ]
                },
                "ctc": {"info": {"temp": (50 << 16) | 48}},
                "plate": {"cur_id": "P0101"},
            },
            "ams": {
                "ams": [
                    {
                        "id": "0",
                        "temp": 29.0,
                        "humidity_raw": 38,
                        "tray": [{"id": "0", "tray_type": "PLA", "tray_sub_brands": "PLA Basic", "tray_color": "00AE42FF", "remain": 80}],
                    }
                ]
            },
            "vir_slot": [{"id": "254", "tray_type": "HIPS", "tray_sub_brands": "", "tray_color": "FFFFFFFF"}],
        },
        "info": {"module": [{"name": "ota", "sw_ver": "01.03.00.00"}]},
    }
    text = "\n".join(bp.summarize_status_lines(state))
    assert "N0=219/220°C [0.4mm HS01]" in text
    assert "N1=42°C [0.4mm HS01]" in text
    assert "chamber=48°C (target 50°C)" in text
    assert "Build Plate:  P0101" in text
    assert "0700-6000-0002-0001" in text
    assert "External Spool (254): type=HIPS" in text


def test_camera_protocol_auto_dispatch(tmp_path: pathlib.Path, monkeypatch):
    called = []
    monkeypatch.setattr(bp, "_port_open", lambda ip, port, timeout=1.5: port == 322)
    monkeypatch.setattr(
        bp,
        "capture_camera_frame_rtsps",
        lambda ip, code, out, timeout=15.0: (called.append("rtsps"), out)[1],
    )
    monkeypatch.setattr(
        bp,
        "capture_camera_frame_p1",
        lambda ip, code, out, timeout=15.0, skip_frames=2: (called.append("p1"), out)[1],
    )

    out = tmp_path / "shot.jpg"
    bp.capture_camera_frame("192.0.2.10", "12345678", out, protocol="auto")
    assert called == ["rtsps"]

    monkeypatch.setattr(bp, "_port_open", lambda ip, port, timeout=1.5: False)
    bp.capture_camera_frame("192.0.2.10", "12345678", out, protocol="auto")
    assert called == ["rtsps", "p1"]

    with pytest.raises(ValueError):
        bp.capture_camera_frame("192.0.2.10", "12345678", out, protocol="bogus")
