"""Boards made without KiCad: written, filled, checked and exported. Where an old KiCad is around, it's asked for its opinion."""

from __future__ import annotations

import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import zipfile

import pytest

from cad_adapters.kicad import board_check as bc, board_writer as bw, fab
from cad_adapters.kicad.libraries import find_footprint_dir, find_symbol_dir

ROOT = Path(__file__).parents[1]
SAVED = Path(__file__).parent / "data" / "board" / "toolhead_breakout.kicad_pcb"  # saved by KiCad 10
parts = pytest.mark.skipif(not find_footprint_dir() or not find_symbol_dir(), reason="KiCad's libraries aren't here (env-pcb-libraries)")
kicad = shutil.which("kicad-cli")


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("VERIMENT_KICAD", "off")
    out = tmp_path_factory.mktemp("fan")
    got = runpy.run_path(str(ROOT / "examples" / "fan_switch_board.py"))["build"](out)
    mp.undo()
    return out, got


@parts
def test_a_board_from_nothing(made) -> None:
    out, got = made
    assert got["made_with"] == "VeriMent" and got["component_count"] == 14
    assert (got["erc_errors"], got["drc_errors"], got["unconnected_items"], got["parity_errors"], got["vias_in_pads"]) == (0, 0, 0, 0, 0)
    names = zipfile.ZipFile(got["exports"]["gerbers_zip"]).namelist()
    assert {"fan_switch-F_Cu.gtl", "fan_switch-Edge_Cuts.gm1", "fan_switch-PTH.drl", "fan_switch-NPTH.drl"} <= set(names)
    rows = Path(got["exports"]["cpl_csv"]).read_text().splitlines()
    assert sum(r.startswith(("Q1", "D1", "R1")) for r in rows) == 3 and not any(r.startswith("H1") for r in rows)


@parts
def test_filled_copper_keeps_its_distance_and_reaches_its_pads(made) -> None:
    b = bc.Board(made[0] / "fan_switch.kicad_pcb")
    zone = [i for i in b.items if i.type == "Zone"]
    assert zone and all(i.net == "GND" for i in zone)
    others = [i for i in b.items if i.net != "GND" and "B.Cu" in i.shapes]
    assert min(z.shapes["B.Cu"].distance(o.shapes["B.Cu"]) for z in zone for o in others) >= 0.25
    for ref in ("J1", "J3"):
        pad = next(i for i in b.items if i.type == "Pad" and i.ref == ref and i.net == "GND")
        assert any(z.shapes["B.Cu"].intersects(pad.shapes["B.Cu"]) for z in zone)


@parts
@pytest.mark.skipif(not kicad, reason="no KiCad here to ask")
def test_kicad_reads_the_same_nets(made, tmp_path: Path) -> None:
    from cad_adapters.kicad.pcb_builder import parse_kicad_netlist

    r = subprocess.run([kicad, "sch", "export", "netlist", "-o", str(tmp_path / "n.net"), str(made[0] / "fan_switch.kicad_sch")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    f = lambda n: {k: sorted(set(v)) for k, v in n.items()}  # noqa: E731
    assert f(parse_kicad_netlist(tmp_path / "n.net")[1]) == f(bw.netlist(made[0] / "fan_switch.kicad_sch")[1])
    r = subprocess.run([kicad, "pcb", "export", "drill", "-o", f"{tmp_path}/", str(made[0] / "fan_switch.kicad_pcb")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_a_board_kicad_saved_exports_too(tmp_path: Path) -> None:
    got = fab.export(SAVED, tmp_path)
    g = Path(got["gerbers_dir"])
    top = (g / "toolhead_breakout-F_Cu.gtl").read_text()
    assert "%TF.FileFunction,Copper,L1,Top*%" in top and top.rstrip().endswith("M02*") and "%TO.N,HEATER_+24V*%" in top
    holes = sum(len(re.findall(r"^X", p.read_text(), re.M)) for p in g.glob("*.drl"))
    assert holes == sum(1 for i in bc.Board(SAVED).items if i.hole)
    assert Path(got["picture_top"]).read_text().startswith("<svg")


def test_a_zone_with_holes_becomes_one_outline() -> None:
    from shapely.geometry import Point, Polygon, box

    s = box(0, 0, 20, 10).difference(Point(5, 5).buffer(2)).difference(Point(12, 5).buffer(2)).difference(box(16, 2, 18, 8))
    ring = bw.one_ring(s)
    assert abs(Polygon(ring).area - s.area) < 1e-9
    assert Polygon(ring).buffer(0).symmetric_difference(s).area < 1e-6


def test_every_character_on_a_board_has_strokes() -> None:
    import string

    for ch in string.ascii_letters + string.digits + string.punctuation:
        if ch != "`":
            assert ch in fab.GLYPHS, ch
    a, b = (fab.letters("AB", (10, 5), (1, 1), mirror=m) for m in (False, True))
    assert min(p[0] for s in a for p in s) == pytest.approx(20 - max(p[0] for s in b for p in s))


@parts
def test_the_board_shows_up_in_the_workbench(made, tmp_path: Path) -> None:
    from env_core import views

    shutil.copytree(made[0], tmp_path / "eda")
    fab.view(tmp_path / "eda" / "fan_switch.kicad_pcb", tmp_path)
    v = views.load(tmp_path)
    assert [(x["id"], x["kind"], x["board"]) for x in v] == [("board-fan-switch", "board", "eda/fan_switch.kicad_pcb")] and not v[0]["problems"]
    with pytest.raises(ValueError):
        fab.view(made[0] / "fan_switch.kicad_pcb", tmp_path)


@parts
def test_the_recipe_is_kept(made) -> None:
    assert json.loads((made[0] / "_pcbnew_build_spec.json").read_text())["nets"] == ["+24V", "FAN-", "GATE", "GND", "LED_A", "PWM"]
