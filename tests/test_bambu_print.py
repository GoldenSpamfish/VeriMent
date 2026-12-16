"""Unit tests for generic Bambu Lab LAN printer control (P1/A1/X1/H2D) — fully offline/mocked."""

from __future__ import annotations

import ftplib
import hashlib
import json
import pathlib
import socket
import struct
import threading
import zipfile

import pytest

from cad_adapters.solidcraft.engine import bambu_print as bp
from cad_adapters.solidcraft.engine import bambu_tunnel as bt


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


def _make_fake_h2d_bambu_root(tmp_path: pathlib.Path) -> pathlib.Path:
    bs_root = tmp_path / "BambuStudio"
    mdir = bs_root / "system" / "BBL" / "machine"
    pdir = bs_root / "system" / "BBL" / "process"
    fdir = bs_root / "system" / "BBL" / "filament"
    for d in (mdir, pdir, fdir):
        d.mkdir(parents=True, exist_ok=True)

    (mdir / "Bambu Lab H2D.json").write_text(
        json.dumps({"type": "machine_model", "name": "Bambu Lab H2D", "model_id": "O1D"}),
        encoding="utf-8",
    )
    (mdir / "fdm_bbl_3dp_002_common.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "fdm_bbl_3dp_002_common",
                "machine_start_gcode": "M109 S205 ; generic fallback",
                "machine_end_gcode": "; generic end",
            }
        ),
        encoding="utf-8",
    )
    (mdir / "Bambu Lab H2D 0.4 nozzle template machine_start_gcode.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "Bambu Lab H2D 0.4 nozzle template machine_start_gcode",
                "machine_start_gcode": ";===== machine: H2D\nM141 S[chamber_temperature]\nM191 S[chamber_temperature]",
            }
        ),
        encoding="utf-8",
    )
    (mdir / "Bambu Lab H2D 0.4 nozzle template machine_end_gcode.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "Bambu Lab H2D 0.4 nozzle template machine_end_gcode",
                "machine_end_gcode": ";===== H2D end",
            }
        ),
        encoding="utf-8",
    )
    (mdir / "Bambu Lab H2D 0.4 nozzle template layer_change_gcode.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "Bambu Lab H2D 0.4 nozzle template layer_change_gcode",
                "layer_change_gcode": "; H2D layer change",
            }
        ),
        encoding="utf-8",
    )
    (mdir / "Bambu Lab H2D 0.4 nozzle.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "Bambu Lab H2D 0.4 nozzle",
                "inherits": "fdm_bbl_3dp_002_common",
                "printer_model": "Bambu Lab H2D",
                "support_chamber_temp_control": "1",
                "include": [
                    "Bambu Lab H2D 0.4 nozzle template machine_start_gcode",
                    "Bambu Lab H2D 0.4 nozzle template machine_end_gcode",
                ],
            }
        ),
        encoding="utf-8",
    )
    (mdir / "Bambu Lab H2D 0.6 nozzle.json").write_text(
        json.dumps(
            {
                "type": "machine",
                "name": "Bambu Lab H2D 0.6 nozzle",
                "inherits": "Bambu Lab H2D 0.4 nozzle",
                "printer_model": "Bambu Lab H2D",
                "nozzle_diameter": ["0.6", "0.6"],
            }
        ),
        encoding="utf-8",
    )
    (pdir / "0.20mm Standard @BBL H2D.json").write_text(
        json.dumps({"type": "process", "name": "0.20mm Standard @BBL H2D", "layer_height": "0.2"}),
        encoding="utf-8",
    )
    (fdir / "fdm_filament_template_dual.json").write_text(
        json.dumps(
            {
                "type": "filament",
                "name": "fdm_filament_template_dual",
                "slow_down_min_speed": ["10"],
                "filament_flow_ratio": ["0.95"],
            }
        ),
        encoding="utf-8",
    )
    (fdir / "PolyLite ASA @BBL H2D.json").write_text(
        json.dumps(
            {
                "type": "filament",
                "name": "PolyLite ASA @BBL H2D",
                "include": ["fdm_filament_template_dual"],
                "chamber_temperatures": ["60"],
                "slow_down_min_speed": ["20"],
                "nozzle_temperature": ["260"],
            }
        ),
        encoding="utf-8",
    )
    return bs_root


def test_resolve_bambu_preset_merges_h2d_templates_and_override_precedence(tmp_path: pathlib.Path):
    bs_root = _make_fake_h2d_bambu_root(tmp_path)

    # 0.4 nozzle resolves both explicit `include` templates AND sibling `<name> template *` files
    m04 = bp.resolve_bambu_preset(bs_root, "Bambu Lab H2D 0.4 nozzle", "machine")
    assert ";===== machine: H2D" in m04["machine_start_gcode"]
    assert "M109 S205" not in m04["machine_start_gcode"]
    assert ";===== H2D end" in m04["machine_end_gcode"]
    assert m04["layer_change_gcode"] == "; H2D layer change"
    assert "include" not in m04 and "inherits" not in m04
    assert bp.resolve_printer_model_id(bs_root, m04) == "O1D"

    # 0.6 nozzle inherits 0.4 nozzle -> still receives all H2D G-code templates
    m06 = bp.resolve_bambu_preset(bs_root, "Bambu Lab H2D 0.6 nozzle", "machine")
    assert ";===== machine: H2D" in m06["machine_start_gcode"]
    assert m06["layer_change_gcode"] == "; H2D layer change"
    assert m06["nozzle_diameter"] == ["0.6", "0.6"]

    # Filament explicit key overrides included template key
    f_asa = bp.resolve_bambu_preset(bs_root, "PolyLite ASA @BBL H2D", "filament")
    assert f_asa["filament_flow_ratio"] == ["0.95"]
    assert f_asa["slow_down_min_speed"] == ["20"]


def test_patch_gcode_3mf_model_id_and_slice_chamber_activation(tmp_path: pathlib.Path, monkeypatch):
    bs_root = _make_fake_h2d_bambu_root(tmp_path)
    fake_exe = tmp_path / "bambu-studio.exe"
    fake_exe.write_text("fake", encoding="utf-8")
    monkeypatch.setattr(bp, "_find_bambu_studio", lambda: (fake_exe, bs_root))

    captured_cfgs: dict[str, dict] = {}

    def _fake_run(cmd, capture_output=True, text=True):
        # Capture generated machine/process/filament JSONs and write a minimal sliced .gcode.3mf with empty model_id
        ls_idx = cmd.index("--load-settings") + 1
        mp, pp = [pathlib.Path(s) for s in cmd[ls_idx].split(";")]
        fp = pathlib.Path(cmd[cmd.index("--load-filaments") + 1])
        captured_cfgs["machine"] = json.loads(mp.read_text(encoding="utf-8"))
        captured_cfgs["process"] = json.loads(pp.read_text(encoding="utf-8"))
        captured_cfgs["filament"] = json.loads(fp.read_text(encoding="utf-8"))

        out_dir = pathlib.Path(cmd[cmd.index("--outputdir") + 1])
        out_name = cmd[cmd.index("--export-3mf") + 1]
        out_zip = out_dir / out_name
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "Metadata/slice_info.config",
                '<config><header><header_item key="printer_model_id" value=""/></header></config>',
            )
            zf.writestr("Metadata/plate_1.gcode", ";===== machine: H2D\nM141 S60\nM191 S60\n")

        class _R:
            returncode = 0
            stdout = ""
            stderr = ""

        return _R()

    monkeypatch.setattr(bp.subprocess, "run", _fake_run)

    inp_stl = tmp_path / "part.stl"
    inp_stl.write_bytes(b"solid x\nendsolid x\n")
    out_3mf = tmp_path / "out" / "part.gcode.3mf"

    bp.slice_for_bambu(
        inp_stl,
        out_3mf,
        machine="Bambu Lab H2D 0.4 nozzle",
        process="0.20mm Standard @BBL H2D",
        filament="PolyLite ASA @BBL H2D",
        bed_type="Textured PEI Plate",
        brim_type="no_brim",
    )

    assert ";===== machine: H2D" in captured_cfgs["machine"]["machine_start_gcode"]
    assert captured_cfgs["machine"]["support_chamber_temp_control"] == "1"
    assert captured_cfgs["filament"]["activate_chamber_temp_control"] == ["1"]
    assert captured_cfgs["process"]["brim_type"] == "no_brim"

    with zipfile.ZipFile(out_3mf, "r") as zf:
        si = zf.read("Metadata/slice_info.config").decode("utf-8")
        assert 'key="printer_model_id" value="O1D"' in si
        assert "M141 S60" in zf.read("Metadata/plate_1.gcode").decode("utf-8")

    # Second patch call is idempotent and returns False
    assert bp.patch_gcode_3mf_model_id(out_3mf, "O1D") is False


def test_bambu_tunnel_6000_framing_and_chunked_upload_md5():
    client_sock, server_sock = socket.socketpair()
    payload = (b"H2D-EMMC-TEST-BLOCK-" * 600) + b"TAIL"  # > 12 KB -> multiple 4 KB chunks
    expected_md5 = hashlib.md5(payload).hexdigest().lower()
    received: dict = {"chunks": bytearray(), "init": None, "last_req": None, "login": None}

    def _recv_frame(sock: socket.socket):
        hdr = bytearray()
        while len(hdr) < 16:
            c = sock.recv(16 - len(hdr))
            if not c:
                return None
            hdr.extend(c)
        pl, magic, seq = struct.unpack_from("<III", hdr, 0)
        body = bytearray()
        while len(body) < pl:
            c = sock.recv(pl - len(body))
            if not c:
                return None
            body.extend(c)
        return magic, seq, bytes(body)

    def _send_json(sock: socket.socket, obj: dict, seq: int = 1):
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        sock.sendall(bt.build_frame_header(len(body), 0x0002013F, seq) + body)

    def _fake_printer():
        try:
            # 1. Login frame
            f_login = _recv_frame(server_sock)
            assert f_login is not None and f_login[0] == bt.MAGIC_LOGIN
            received["login"] = f_login[2]
            # 2. CTRL setup frame
            f_setup = _recv_frame(server_sock)
            assert f_setup is not None and f_setup[0] == bt.MAGIC_CTRL
            # 3. Upload init (cmdtype=5)
            f_init = _recv_frame(server_sock)
            assert f_init is not None
            txt, _ = bt.split_text_and_binary(f_init[2])
            init_obj = json.loads(txt or "{}")
            received["init"] = init_obj
            _send_json(server_sock, {"result": bt.RESULT_CONTINUE, "reply": {"chunk_size": 4, "offset": 0}})

            # 4. Stream chunks until total reached
            total = int(init_obj["req"]["total"])
            while len(received["chunks"]) < total:
                f_ch = _recv_frame(server_sock)
                assert f_ch is not None
                ctext, cbin = bt.split_text_and_binary(f_ch[2])
                cobj = json.loads(ctext or "{}")
                received["last_req"] = cobj["req"]
                received["chunks"].extend(cbin)
            _send_json(server_sock, {"result": bt.RESULT_OK})
        finally:
            server_sock.close()

    t = threading.Thread(target=_fake_printer, daemon=True)
    t.start()
    with bt.BambuTunnelSession(client_sock, seq_base=10, quiet=True) as sess:
        sess.handshake("bblp", "12345678", settle_timeout=0.05)
        sess.start()
        sess.upload_bytes(payload, "emmc", "TestPart.gcode.3mf", init_timeout=5.0, finish_timeout=5.0)
    t.join(timeout=5.0)

    assert received["login"] == b"bblp\x00\x00\x00\x0012345678"
    assert received["init"]["req"]["storage"] == "emmc"
    assert received["init"]["req"]["path"] == "TestPart.gcode.3mf"
    assert bytes(received["chunks"]) == payload
    assert received["last_req"]["file_md5"] == expected_md5


def test_upload_print_file_auto_emmc_fallback_and_mqtt_payload(tmp_path: pathlib.Path, monkeypatch):
    assert bp.build_ams_mapping2([0, 5, 254]) == [
        {"ams_id": 0, "slot_id": 0},
        {"ams_id": 1, "slot_id": 1},
        {"ams_id": 255, "slot_id": 254},
    ]

    emmc_cmd = bp.build_project_file_payload(
        "Bracket.gcode.3mf",
        storage="emmc",
        ams_mapping=[0],
        bed_type="textured_plate",
        subtask_name="Bracket_ASA",
    )["print"]
    assert emmc_cmd["url"] == "brtc://emmc/Bracket.gcode.3mf"
    assert emmc_cmd["md5"] == "from_sd_card"
    assert emmc_cmd["auto_bed_leveling"] == 2
    assert emmc_cmd["ams_mapping2"] == [{"ams_id": 0, "slot_id": 0}]
    assert emmc_cmd["bed_type"] == "textured_plate"
    assert emmc_cmd["subtask_name"] == "Bracket_ASA"

    sd_cmd = bp.build_project_file_payload("cache/Bracket.gcode.3mf", storage="sdcard")["print"]
    assert sd_cmd["url"] == "ftp:///cache/Bracket.gcode.3mf"
    assert sd_cmd["md5"] == ""

    dummy = tmp_path / "Bracket.gcode.3mf"
    dummy.write_bytes(b"PK\x03\x04dummy")
    calls: list[str] = []

    monkeypatch.setattr(
        bp,
        "upload_tunnel_6000",
        lambda ip, code, local_file, remote_name=None, storage="emmc", serial=None: (
            calls.append(f"6000:{storage}"),
            remote_name or local_file.name,
        )[1],
    )
    monkeypatch.setattr(
        bp,
        "upload_ftps",
        lambda ip, code, local_file, remote_name=None, remote_dir="/": (
            calls.append("ftps"),
            remote_name or local_file.name,
        )[1],
    )

    # Case 1: H2D reports `sdcard: False` -> routes directly to TLS :6000 eMMC without calling FTPS
    rname, used = bp.upload_print_file(
        "192.0.2.10", "094000000000001", "12345678", dummy, storage="auto", printer_state={"print": {"sdcard": False}}
    )
    assert (rname, used) == ("Bracket.gcode.3mf", "emmc")
    assert calls == ["6000:emmc"]

    # Case 2: FTPS returns 553 -> auto-falls back to TLS :6000 eMMC when port 6000 is open
    def _ftps_553(*args, **kwargs):
        calls.append("ftps_553")
        raise ftplib.error_perm("553 Could not create file")

    monkeypatch.setattr(bp, "upload_ftps", _ftps_553)
    monkeypatch.setattr(bp, "_port_open", lambda ip, port, timeout=1.5: port == 6000)
    rname2, used2 = bp.upload_print_file(
        "192.0.2.10", "094000000000001", "12345678", dummy, storage="auto", printer_state={"print": {}}
    )
    assert (rname2, used2) == ("Bracket.gcode.3mf", "emmc")
    assert calls == ["6000:emmc", "ftps_553", "6000:emmc"]
