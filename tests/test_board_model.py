"""What the board viewer and the CAD export say about a board."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil

import pytest

from cad_adapters.kicad import board_check as bc, board_model as bm, board_step, parts3d
from cad_adapters.kicad.sexpr import parse_sexpr

SAVED = Path(__file__).parent / "data" / "board" / "toolhead_breakout.kicad_pcb"
gmsh = pytest.importorskip("gmsh", reason="the mesher isn't installed")


@pytest.fixture(autouse=True)
def _own_shapes(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("VERIMENT_PARTS3D", str(tmp_path_factory.getbasetemp() / "parts3d"))


@pytest.fixture(scope="module")
def board(tmp_path_factory):
    d = tmp_path_factory.mktemp("proj")
    for f in SAVED.parent.glob("toolhead_breakout.*"):
        shutil.copy(f, d)
    return d, bm.build(d, d / SAVED.name, {"amps": {"HEATER_+24V": 99}, "plugs": {"J1": {"plug": 20, "wire": 40}}})


def test_it_knows_the_parts_and_nets(board) -> None:
    _, d = board
    parts, nets = {p["ref"]: p for p in d["parts"]}, {n["name"]: n for n in d["nets"]}
    assert d["size"] == [32, 22] and not [q for q in d["issues"] if q["bad"]]
    assert parts["J1"]["kind"] == "connector" and parts["J1"]["height"] > 5 and parts["J1"]["shape"] in ("kicad", "drawn", "estimate")
    n = nets["HEATER_+24V"]
    assert n["amps"] == 99 and n["thin"]["amps"] > 0 and all(p.rsplit(".", 1)[0] in parts for p in n["pads"])
    assert parts["J1"]["plug"]["given"] and parts["J1"]["plug"]["room"][5] - parts["J1"]["box3"][5] == pytest.approx(60)


@pytest.mark.parametrize("side,rot", [("F", 0), ("F", 90), ("B", 0), ("B", 37)])
def test_a_shape_lands_on_its_own_pads(side: str, rot: float) -> None:
    """A lopsided part, turned and on either face: its model has to end up where the board has its holes."""
    f = 1 if side == "F" else -1  # a part on the back is kept mirrored in the file
    pads = "".join(f'(pad "{i}" thru_hole circle (at {x} {f * y} {rot}) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask"))' for i, (x, y) in enumerate([(0, 0), (5, 0), (0, 3)], 1))
    g = parse_sexpr(f'(footprint "X:Y" (layer "{side}.Cu") (at 20 30 {rot}) {pads})', coerce_numbers=True)
    p, m = parts3d.Print(g), bm.matrix(g, 1.6)
    for q, (x, y) in zip(p.pads, [(0, 0), (5, 0), (0, 3)]):
        assert (q["x"], q["y"]) == pytest.approx((x, -y))  # the same in its own frame, whichever face it is on
        dx, dy = bc._turn((x, f * y), rot)
        assert bm.move(m, (q["x"], q["y"], 0))[:2] == pytest.approx((20 + dx, -(30 + dy)))
    assert bm.turn(m, [0, 0, 1])[2] == f


def test_the_largest_heatsink_stops_at_taller_parts() -> None:
    def part(x0, y0, x1, y1, h):
        return {"side": "top", "box3": [x0, y0, 0, x1, y1, h]}

    parts = {"U1": part(-2, -2, 2, 2, 1), "L1": part(6, -20, 12, 20, 5), "C1": part(-20, 8, 20, 10, 3), "R1": part(3, -1, 4, 1, 0.5)}
    s = bm.heatsink("U1", parts, gap=0.5)
    assert (s["w"], s["d"], s["seat"]) == (11, 15, 1) and s["stops"] == ["L1", "C1"]  # the low resistor doesn't matter
    assert bm.heatsink("U1", {"U1": parts["U1"], "R1": parts["R1"]})["open"]


def test_track_current_matches_the_published_formula() -> None:
    # IPC-2221, outer layer, 1 mm wide, 35 um, 10 degrees: about 2.4 A. Half of that inside the board
    assert bm.carries(1.0, 0.035, False) == pytest.approx(0.048 * 10**0.44 * (39.37 * 1.378) ** 0.725, rel=1e-3)
    assert 2.2 < bm.carries(1.0, 0.035, False) < 2.6 and bm.carries(1, 0.035, True) == pytest.approx(bm.carries(1, 0.035, False) / 2)


def test_every_part_is_in_the_step_file_where_the_board_has_it(board, tmp_path: Path) -> None:
    d, data = board
    out = tmp_path / "b.step"
    board_step.write(d / SAVED.name, out, {"J1": [0, 0, 10, 5, 5, 20]})
    text = out.read_text()
    for p in data["parts"]:
        assert not p.get("box3") or f"'{p['ref']} " in text, p["ref"]
    assert "ROOM J1" in text
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(out))
        gmsh.model.occ.synchronize()
        solids = [gmsh.model.occ.getBoundingBox(3, t) for _, t in gmsh.model.getEntities(3)]
    finally:
        gmsh.finalize()
    for p in data["parts"]:
        b = p.get("box3")
        if b:
            mine = [s for s in solids if all(s[i] > b[i] - 0.15 and s[i + 3] < b[i + 3] + 0.15 for i in range(3))]
            assert mine, p["ref"]
            assert [min(s[i] for s in mine) for i in range(3)] + [max(s[i] for s in mine) for i in range(3, 6)] == pytest.approx(b, abs=0.15), p["ref"]


def test_a_drawn_shape_is_closed_and_faces_outwards() -> None:
    m = parts3d.solids_mesh([("box", 0, 0, 0, 2, 3, 4, parts3d.BLACK), ("cyl", 10, 0, 0, 0, 0, 5, 1, parts3d.METAL)])
    vol = 0.0
    p = [m["pos"][i:i + 3] for i in range(0, len(m["pos"]), 3)]
    for i in range(0, len(m["tri"]), 3):
        a, b, c = (p[k] for k in m["tri"][i:i + 3])
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6
    assert vol == pytest.approx(24 + 5 * math.pi, rel=0.06)


def test_pins_read_as_people_write_them() -> None:
    assert bm._pin("~{CS}", "2") == "C\u0305S\u0305" and bm._pin("Pin_3", "3") == "" and bm._pin("VIN", "1") == "VIN"


def test_the_copy_follows_the_files(board) -> None:
    d, _ = board
    v = {"board": SAVED.name}
    first = json.loads(bm.load(d, v, step_url="/x"))
    assert first["step_url"] == "/x" and bm.ready(d, v)
    f = d / SAVED.name
    f.write_text(f.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert not bm.ready(d, v)


def test_a_board_may_lie_beside_the_project_in_the_same_repository(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    for d in ("repo/machine", "repo/board", "elsewhere"):
        (tmp_path / d).mkdir()
    for d in ("repo/board", "elsewhere"):
        shutil.copy(SAVED, tmp_path / d)
    at = tmp_path / "repo" / "machine"
    assert bm.find(at, {"board": f"../board/{SAVED.name}"}) == (tmp_path / "repo" / "board" / SAVED.name).resolve()
    with pytest.raises((ValueError, FileNotFoundError)):
        bm.find(at, {"board": f"../../elsewhere/{SAVED.name}"})
