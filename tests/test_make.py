"""Making files for a shop: what gets counted, what gets cut from what, and drawings that agree with the part."""

import csv
from pathlib import Path
import re
import shutil

import pytest
import yaml

from env_core import drawings, make

CAD = shutil.which("solidcraft-cli")
gmsh = pytest.importorskip("gmsh")


@pytest.mark.parametrize("process, material, kind", [("3D print", "ASA", "print"), ("CNC", "6061", "cnc"), ("Sheet metal", "5052", "sheet"), ("Laser", "Acrylic", "sheet"), ("Cut", "2020 extrusion", "cut"), ("Bought", "", "buy"), ("", "Bought", "buy"), ("", "", "undecided"), ("Molded", "PP", "other")])  # fmt: skip
def test_how_a_part_is_made(process, material, kind):
    assert make.kind_of(process, material) == kind


def test_cuts_fit_on_the_bars():
    items = [(400, "a"), (400, "b"), (300, "c"), (300, "d"), (550, "e")]
    bars = make.nest(items, 1000)
    assert sorted(x for b in bars for x in b) == sorted(items)
    assert all(sum(x for x, _ in b) + 3 * (len(b) - 1) <= 1000 for b in bars) and len(bars) == 3
    with pytest.raises(ValueError, match="longer than"):
        make.nest([(1200, "z")], 1000)


def test_every_wire_is_listed_with_its_length(tmp_path):
    h = {"id": "H1", "label": "Fan", "gauge": "2× 22 AWG", "length": "35 cm", "qty": 2, "ends": ["JST", "Fan"], "pins": [{"color": "RED", "a": "board.FAN.1", "b": "fan.1"}, {"color": "BLK", "a": "board.FAN.2", "b": "fan.2"}]}
    got = make.wire_files([h, {"id": "H2", "colors": ["BLU"], "length": "1 m", "qty": 1}], tmp_path)
    rows = list(csv.reader(open(tmp_path / "wire_cut_list.csv", encoding="utf-8")))[1:]
    assert rows[0] == ["H1", "1", "22 AWG", "RED", "350.0", "board.FAN.1", "fan.1", "2"] and rows[2][4] == "1000.0"
    assert got == {"harnesses": 2, "wires": 3, "without_pins": ["H2"]} and (tmp_path / "harness_drawings.pdf").stat().st_size > 5000


def _plate(step: Path, bend: bool = False) -> None:
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    o = gmsh.model.occ
    body = o.addBox(0, 0, 0, 80, 50, 3)
    cuts = [(3, o.addCylinder(x, y, -1, 0, 0, 5, r)) for x, y, r in ((10, 10, 2.75), (70, 10, 2.75), (40, 30, 6))]
    o.cut([(3, body)], cuts)
    if bend:
        o.fuse(o.getEntities(3), [(3, o.addBox(0, 0, 0, 3, 50, 30))])
    o.synchronize()
    gmsh.write(str(step))
    gmsh.finalize()


def test_flat_pattern_has_the_plates_own_holes(tmp_path):
    _plate(tmp_path / "p.step")
    assert make._thickness(tmp_path / "p.step") == pytest.approx(3, abs=0.01)
    assert make._plate(tmp_path / "p.step", 3, tmp_path / "p.dxf")
    t = (tmp_path / "p.dxf").read_text()
    circles = re.findall(r"CIRCLE\n8\nCUT\n10\n(\S+)\n20\n(\S+)\n40\n(\S+)", t)
    assert sorted(float(r) for *_, r in circles) == pytest.approx([2.75, 2.75, 6])
    small = [(float(x), float(y)) for x, y, r in circles if float(r) < 3]
    assert ((small[0][0] - small[1][0]) ** 2 + (small[0][1] - small[1][1]) ** 2) ** 0.5 == pytest.approx(60, abs=1e-3)
    assert t.count("\nLINE\n") == 4
    _plate(tmp_path / "b.step", bend=True)
    assert not make._plate(tmp_path / "b.step", 3, tmp_path / "b.dxf")  # a bent part mustn't pass as flat


@pytest.mark.skipif(not CAD, reason="needs SolidCraft")
def test_a_whole_project(tmp_path, monkeypatch):
    from cad_adapters.solidcraft.engine.sc_client import SolidCraftSession

    monkeypatch.setattr(make, "machines", lambda: [{"name": "Small mill", "kind": "cnc_mill", "size": [50.0, 50.0, 50.0]}])
    (tmp_path / "cad").mkdir()
    _plate(tmp_path / "plate.step")
    with SolidCraftSession(tmp_path / "plate.step") as s:
        s.save_design(tmp_path / "cad" / "plate.sc")
        body = s.inspect_design()
    name = re.search(r'"name": "([^"]+)"', __import__("json").dumps(body.get("bodies") or body))[1]
    (tmp_path / "parts.yaml").write_text(yaml.safe_dump({"copies": 2, "materials": [{"material": "6061-T6", "process": "CNC", "fits": {12.0: "H7"}, "threads": {5.5: "M6"}, "finish": "Clear anodize", "parts": ["*"]}]}))
    monkeypatch.setattr(make, "assembly", lambda _r: tmp_path / "cad" / "plate.sc")
    monkeypatch.setattr("env_core.workbench_modes.product_tree", lambda _r, _f: [{"name": name, "bodies": [name]}])
    monkeypatch.setattr("env_core.cad_context.find_part", lambda *_a: {"file": str(tmp_path / "cad" / "plate.sc"), "body": name})
    d = make.build(tmp_path, sets=3)
    (r,) = d["parts"]
    assert r["qty"] == 6 and r["size_mm"] == [80.0, 50.0, 3.0]
    assert r["problems"] == ["Too big for the mills in your workshop: 80 × 50 × 3 mm"]
    svg = next((tmp_path / "make" / "cnc").glob("*.svg"))
    assert (tmp_path / "make" / "cnc" / f"{svg.stem}.pdf").read_bytes()[:4] == b"%PDF"
    found, _ = drawings.holes(next((tmp_path / "make" / "cnc").glob("*.step")))
    assert [h["d"] for h in found] == pytest.approx([5.5, 5.5, 12.0])
    again = make.last(tmp_path)
    assert again["old"] == [] and again["parts"][0]["files"]
