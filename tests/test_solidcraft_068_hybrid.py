"""Tests for VeriMent's SolidCraft 0.68.0+ Hybrid CAD Engine (`v0.9.4`).

Covers:
  - Unit tests (always run): version parsing, 0.68 fillet/chamfer/save/print-face/intended-contact
    builders, fail-closed `unchecked` + `budget_exceeded` interference handling, and `--transparent`
    cutout cropping (`crop_alpha_png`).
  - Live SolidCraft 0.68.0+ integration tests (`@_SKIP_NO_SC_068`): persistent `SolidCraftSession`
    (`warm_session`), `body_topology` + `find_edges`, TypeScript Code Mode `run_ts(..., dry_run=True)`,
    `probe_fillets`, `save_design(..., linked_bodies=False)` + `HumanEditConflictError`, warm GPU
    `screenshot`, native `render_transparent_cutout`, `textconv`, `check_interference`, and warm
    `part_gallery`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw
import pytest

from cad_adapters.solidcraft.engine import (
    SolidCraftSession,
    collab,
    get_solidcraft_version,
    part_gallery,
    sc_client as SC,
    supports_068,
    textconv,
    warm_session,
    wiring_cutout,
)


def _has_sc_068() -> bool:
    try:
        exe = SC.resolve_solidcraft_exe()
        return bool(exe) and Path(exe).exists() and supports_068(exe)
    except Exception:
        return False


_SKIP_NO_SC_068 = pytest.mark.skipif(
    not _has_sc_068(), reason="solidcraft-cli >= 0.68.0 not installed on this host"
)


def _build_box_cmds(body_name: str = "TestBox") -> list[dict]:
    return [
        SC.new_component(body_name, grounded=True),
        SC.cmd("sketch.create", plane="XY", name="Box_Sk"),
        SC.cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[30.0, 20.0]),
        SC.cmd("sketch.constraint.coincident", a="l1.start", b="origin"),
        SC.cmd("sketch.dimension", entities=["l1"], type="length", value="30 mm"),
        SC.cmd("sketch.dimension", entities=["l2"], type="length", value="20 mm"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="12 mm", operation="new", body_name=body_name, name="Box_Ext"),
    ]


def test_parse_solidcraft_version_and_supports_068(monkeypatch: pytest.MonkeyPatch) -> None:
    assert SC.parse_solidcraft_version("solidcraft-cli 0.68.0") == (0, 68, 0)
    assert SC.parse_solidcraft_version("SolidCraft 1.2.3-rc1") == (1, 2, 3)
    assert SC.parse_solidcraft_version("unknown") == (0, 0, 0)

    def _fake_run(args, **kwargs):
        exe = args[0]
        if "068" in exe:
            return SimpleNamespace(stdout="solidcraft-cli 0.68.0\n", stderr="", returncode=0)
        return SimpleNamespace(stdout="solidcraft-cli 0.49.1\n", stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    SC._SC_VERSION_CACHE.clear()
    try:
        assert get_solidcraft_version("mock-sc-068") == (0, 68, 0)
        assert supports_068("mock-sc-068") is True
        assert get_solidcraft_version("mock-sc-049") == (0, 49, 1)
        assert supports_068("mock-sc-049") is False
    finally:
        SC._SC_VERSION_CACHE.clear()


def test_068_fillet_chamfer_save_print_and_intended_contact_cmds() -> None:
    f_g2 = SC.fillet_edges([[10, 0, 10]], 2.0, body="BodyA", type="curvature", turn="swept", fit="reduce", name="G2Fil")
    assert f_g2["command"] == "solid.fillet"
    assert f_g2["params"]["type"] == "curvature"
    assert f_g2["params"]["turn"] == "swept"
    assert f_g2["params"]["fit"] == "reduce"
    assert f_g2["params"]["radius"] == "2.0000 mm"

    f_2d = SC.fillet_edges([[10, 0, 10]], type="two_distance", distance=1.5, distance2=3.0, flip=True)
    assert "radius" not in f_2d["params"]
    assert f_2d["params"]["distance"] == "1.5000 mm"
    assert f_2d["params"]["distance2"] == "3.0000 mm"
    assert f_2d["params"]["flip"] is True

    with pytest.raises(ValueError):
        SC.fillet_edges([[10, 0, 10]])

    ch = SC.chamfer_edges([[10, 0, 10]], 0.5, distance2=1.0, angle=30, flip=True, body="BodyA")
    assert ch["command"] == "solid.chamfer"
    assert ch["params"]["distance"] == "0.5000 mm"
    assert ch["params"]["distance2"] == "1.0000 mm"
    assert ch["params"]["angle"] == "30.0000 deg"
    assert ch["params"]["flip"] is True

    sv = SC.save_design_cmd("asm.sc", linked_bodies=False, cache_level=1, compression="compact", also_export=["stl"])
    assert sv["command"] == "file.save_as"
    assert sv["params"]["linked_bodies"] is False
    assert sv["params"]["cache_level"] == 1
    assert sv["params"]["also_export"] == ["stl"]

    pf = SC.print_face_cmd("BodyA", [10.0, 10.0, 0.0])
    assert pf == {"command": "body.print_face", "params": {"body": "BodyA", "point": [10.0, 10.0, 0.0]}}

    ic = SC.intended_contact_cmd("Pin", "Hole", "light press fit")
    assert ic == {"command": "assembly.intended_contact.add", "params": {"a": "Pin", "b": "Hole", "reason": "light press fit"}}


def test_validate_interference_payload_and_unchecked_guard() -> None:
    with pytest.raises(RuntimeError, match="budget_exceeded=True"):
        SC._validate_interference_payload([{"interferences": [], "budget_exceeded": True}])

    raw_hits, raw_meta = SC._validate_interference_payload([
        {"interferences": [], "budget_exceeded": False, "unchecked": [{"a": "X", "b": "Y", "reason": "open body"}]}
    ])
    res_soft = SC._format_interference_result("demo.sc", raw_hits, raw_meta, fail_on_unchecked=False)
    assert res_soft["pass"] is True
    assert res_soft["unchecked_count"] == 1

    with pytest.raises(RuntimeError, match="unchecked"):
        SC._format_interference_result("demo.sc", raw_hits, raw_meta, fail_on_unchecked=True)


def test_crop_alpha_png_preserves_transparent_margin_and_opaque_white(tmp_path: Path) -> None:
    src = tmp_path / "src_alpha.png"
    dst = tmp_path / "cropped.png"
    im = Image.new("RGBA", (200, 160), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.rectangle([30, 25, 170, 135], fill=(32, 38, 48, 255))
    draw.rectangle([60, 50, 120, 80], fill=(255, 255, 255, 255))
    im.save(src)

    w, h = wiring_cutout.crop_alpha_png(src, dst, pad=4)
    assert 145 <= w <= 152
    assert 115 <= h <= 122
    arr = np.array(Image.open(dst).convert("RGBA"))
    assert arr[0, 0, 3] == 0
    assert arr[40, 55, 3] == 255
    assert tuple(arr[40, 55, :3]) == (255, 255, 255)


@_SKIP_NO_SC_068
def test_live_068_warm_session_topology_codemode_dryrun_and_probe_fillets() -> None:
    with warm_session() as sess:
        assert isinstance(sess, SolidCraftSession)
        tools = sess.list_tools()
        assert "run_script" in tools and "body_topology" in tools

        sess.batch(_build_box_cmds("TestBox"))
        insp = sess.inspect_design(measure=False, sketches=False)
        assert [b["name"] for b in insp["bodies"]] == ["TestBox"]

        meas0 = sess.measure(summary=True)
        assert abs(float(meas0["total"]["volume_mm3"]) - 7200.0) < 0.5

        topo = sess.body_topology("TestBox")
        assert len(topo["edges"]) == 12
        assert len(topo["faces"]) == 6

        long_edges = sess.find_edges("TestBox", min_length=25.0)
        assert len(long_edges) == 4

        near_edges = sess.find_edges("TestBox", near=[15.0, 0.0, 12.0], radius=1.0)
        assert near_edges and near_edges[0]["distance_mm"] < 0.1

        dry = sess.run_ts(
            'const r = solid.fillet({body: "TestBox", edges: [[15, 0, 12]], radius: "2 mm", name: "DryFil"}); ({r});',
            dry_run=True,
        )
        assert dry["ok"] is True and dry["rolled_back"] is True

        # Atomic rollback check: volume must remain exact 7200.0 mm³
        meas1 = sess.measure(summary=True)
        assert abs(float(meas1["total"]["volume_mm3"]) - 7200.0) < 0.5

        probes = sess.probe_fillets(
            "TestBox",
            [
                {"label": "const_2mm", "edges": [[15.0, 0.0, 12.0]], "radius": 2.0, "type": "constant", "fit": "exact"},
                {"label": "g2_2mm", "edges": [[15.0, 0.0, 12.0]], "radius": 2.0, "type": "curvature", "fit": "exact"},
                {"label": "oversized_exact", "edges": [[15.0, 0.0, 12.0]], "radius": 60.0, "type": "constant", "fit": "exact"},
                {"label": "oversized_reduce", "edges": [[15.0, 0.0, 12.0]], "radius": 60.0, "type": "constant", "fit": "reduce"},
            ],
        )
        assert len(probes) == 4
        assert probes[0]["ok"] is True
        assert probes[1]["ok"] is True
        assert probes[2]["ok"] is False and probes[2]["error"]
        assert probes[3]["ok"] is True
        assert abs(float(sess.measure(summary=True)["total"]["volume_mm3"]) - 7200.0) < 0.5


@_SKIP_NO_SC_068
def test_live_068_save_collab_guard_cutout_textconv_interference_and_gallery(tmp_path: Path) -> None:
    sc_path = tmp_path / "warm_box.sc"
    warm_png = tmp_path / "warm_shot.png"
    cut_png = tmp_path / "cutout.png"
    gallery_dir = tmp_path / "gallery"

    with warm_session() as sess:
        sess.batch(_build_box_cmds("TestBox"))
        sess.save_design(sc_path, linked_bodies=False)
        assert sc_path.exists()

        sess.screenshot(warm_png, view="iso", width=480, height=360)
        assert warm_png.exists()
        assert Image.open(warm_png).size == (480, 360)

        interf = sess.check_interference(skip_within="occurrence", budget_s=60)
        assert interf["pass"] is True
        assert interf["unchecked_count"] == 0

    tc = textconv(sc_path)
    assert "TestBox" in tc

    cw, ch = wiring_cutout.render_transparent_cutout(sc_path, cut_png, view="iso", width=480, height=360, quality="normal")
    assert cw > 20 and ch > 20
    arr = np.array(Image.open(cut_png).convert("RGBA"))
    assert arr[0, 0, 3] == 0
    assert arr[arr.shape[0] // 2, arr.shape[1] // 2, 3] == 255

    interf_cli = SC.check_interference(sc_path, skip_within="occurrence", budget_s=60, fail_on_unchecked=True)
    assert interf_cli["pass"] is True and interf_cli["unchecked_count"] == 0

    sheet_png = gallery_dir / "gallery_TestBox.png"
    m = part_gallery.render_part_contact_sheet(sc_path, "TestBox", sheet_png, tile_w=360, tile_h=270, use_warm=True)
    assert sheet_png.exists() and m["status"] == "PASS"

    # Simulate direct human GUI edit and confirm a blank Warm session cannot silently overwrite it
    SC.run_script(
        [SC.fillet_edges([[15.0, 0.0, 12.0]], 1.0, body="TestBox", type="curvature", name="HumanFil")],
        in_file=sc_path,
        save_file=sc_path,
        backup=False,
        track_baseline=False,
    )
    human_sha = collab.sha256_file(sc_path)
    with warm_session() as blank_sess:
        blank_sess.batch(_build_box_cmds("TestBox"))
        with pytest.raises(collab.HumanEditConflictError):
            blank_sess.save_design(sc_path)
    assert collab.sha256_file(sc_path) == human_sha
