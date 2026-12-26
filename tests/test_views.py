"""Views a project adds: reading and checking them, solver values, pages, and part materials."""

import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from env_core import parts_info, views

CORE = Path(__file__).resolve().parents[1] / "env_core"
GOOD = """
title: Cooling loop
area: Thermal
tab: cooling
nodes:
  - {id: pump, label: Pump, symbol: pump, col: 1}
  - {id: plate, label: Cold plate, parts: [Plate]}
links:
  - {id: L1, from: pump, to: plate, colors: [blu], parts: [Tube_A]}
"""


def put(root: Path, name: str, text: str) -> None:
    (root / "views").mkdir(exist_ok=True)
    (root / "views" / name).write_text(text, encoding="utf-8")


def test_a_good_diagram_has_no_problems(tmp_path):
    put(tmp_path, "loop.yaml", GOOD)
    (v,) = views.load(tmp_path)
    assert (v["title"], v["area"], v["tab"], v["problems"]) == ("Cooling loop", "Thermal", "cooling", [])
    assert v["links"][0]["colors"] == ["BLU"] and v["nodes"][1]["parts"] == ["Plate"]


def test_mistakes_are_named_and_the_rest_still_draws(tmp_path):
    put(tmp_path, "loop.yaml", GOOD + "  - {id: L2, from: pump, to: radiator}\n  - {id: L1, from: pump, to: plate}\n")
    (v,) = views.load(tmp_path)
    assert [l["id"] for l in v["links"]] == ["L1"]
    assert any("radiator" in p for p in v["problems"]) and any("twice" in p for p in v["problems"])
    for bad in ("[1, 2]", "title: [", "nodes: 5"):
        put(tmp_path, "loop.yaml", bad)
        assert views.load(tmp_path)[0]["problems"]


HARNESS = """
title: Wiring
tab: wiring
kind: harness
images: {board: {file: img/board.webp, pins: {CAN_1: [0.1, 0.5], CAN_2: [0.1, 0.6]}}}
harnesses:
  - {id: H-CAN, type: twisted, colors: [ylw, grn], length: 880 mm, parts: [Wire_CAN]}
sheets:
  - title: Whole machine
    boxes: [{id: q1, image: board, at: [400, 200, 380, 340], label: Quadrant board, text: [590, 180, middle]}]
    runs:
      - harness: H-CAN
        trunk: [[200, 300], [360, 300]]
        b: {at: [360, 300, R], wires: [{to: q1.CAN_1, dir: L, color: ylw}, {to: q1.CAN_2, color: GRN}]}
"""


def picture(root: Path) -> None:
    (root / "views" / "img").mkdir(parents=True, exist_ok=True)
    (root / "views" / "img" / "board.webp").write_bytes(b"x")


def test_a_harness_drawing_reads_boards_bundles_and_pins(tmp_path):
    picture(tmp_path)
    put(tmp_path, "wiring.yaml", HARNESS)
    (v,) = views.load(tmp_path)
    assert v["problems"] == [] and v["nodes"][0]["label"] == "Quadrant board"
    assert (v["links"][0]["type"], v["links"][0]["colors"], v["links"][0]["length"]) == ("twisted", ["YLW", "GRN"], "880 mm")
    (run,) = v["sheets"][0]["runs"]
    assert [w["to"] for w in run["b"]["wires"]] == ["q1.CAN_1", "q1.CAN_2"] and run["a"] is None


def test_a_wire_to_a_pin_that_is_not_there_is_named_and_left_out(tmp_path):
    put(tmp_path, "wiring.yaml", HARNESS.replace("q1.CAN_2", "q1.CAN_9").replace("twisted", "spaghetti"))
    (v,) = views.load(tmp_path)
    text = " ".join(v["problems"])
    assert "CAN_9" in text and "spaghetti" in text and "picture for board is missing" in text
    assert len(v["sheets"][0]["runs"][0]["b"]["wires"]) == 1


@pytest.mark.parametrize("bad", ["sheets: 5", "sheets: [5]", "sheets: [{boxes: 3, runs: x, wires: 1}]", "sheets: [{boxes: [1], runs: [2], wires: [{harness: H}]}]", "harnesses: {a: 1}", "images: [1]"])
def test_a_broken_harness_file_reports_and_does_not_stop_the_page(tmp_path, bad):
    put(tmp_path, "wiring.yaml", f"title: W\nkind: harness\n{bad}\n")
    assert views.load(tmp_path)[0]["problems"]


def test_pictures_stay_inside_the_views_folder(tmp_path):
    picture(tmp_path)
    (tmp_path / "secret.png").write_bytes(b"x")
    assert views.picture(tmp_path, "img/board.webp")
    assert views.picture(tmp_path, "../secret.png") is None and views.picture(tmp_path, "wiring.yaml") is None


def test_every_bundle_type_can_be_drawn():
    js = (CORE / "assets" / "views.js").read_text(encoding="utf-8")
    block = js[js.index("JACKET = {"):]
    block = block[:block.index("};")]
    assert [b for b in views.BUNDLES if not re.search(rf"\b{b}\b", block)] == []


def test_the_stamp_changes_with_content_only(tmp_path):
    put(tmp_path, "loop.yaml", GOOD)
    first = views.load(tmp_path)[0]["stamp"]
    (tmp_path / "views" / "loop.yaml").touch()
    assert views.load(tmp_path)[0]["stamp"] == first
    (tmp_path / "in.txt").write_text("1")
    views.write_values(tmp_path, "loop", {"L1": {"text": "2 bar"}}, uses=["in.txt"])
    assert views.load(tmp_path)[0]["stamp"] != first


def test_values_say_when_their_inputs_changed(tmp_path):
    put(tmp_path, "loop.yaml", GOOD)
    (tmp_path / "in.txt").write_text("1")
    views.write_values(tmp_path, "loop", {"L1": {"text": "2 bar", "state": "ok"}}, uses=["in.txt"], made_by="solve.py")
    assert views.load(tmp_path)[0]["values"]["old"] == []
    (tmp_path / "in.txt").write_text("2")
    assert views.load(tmp_path)[0]["values"]["old"] == ["in.txt"]
    with pytest.raises(FileNotFoundError):
        views.write_values(tmp_path, "loop", {}, uses=["gone.txt"])


def test_pages_stay_inside_the_views_folder(tmp_path):
    (tmp_path / "secret.html").write_text("SECRET")
    put(tmp_path, "calc.yaml", "title: Calc\nkind: page\npage: ../secret.html\n")
    assert views.load(tmp_path)[0]["problems"] and views.page_html(tmp_path, "calc") is None
    put(tmp_path, "calc.yaml", "title: Calc\nkind: page\n")
    put(tmp_path, "calc.html", "<!doctype html><body>MINE</body>")
    page = views.page_html(tmp_path, "calc")
    assert page.count("<!DOCTYPE") == 1 and "<!doctype" not in page
    assert "--accent:" in page and "window.veriment" in page and page.endswith("<body>MINE</body>")
    assert views.page_html(tmp_path, "../calc") is None
    assert "allow-same-origin" not in views.PAGE_CSP and "default-src 'none'" in views.PAGE_CSP


def test_the_command_starts_and_checks_views(tmp_path, capsys):
    run = lambda *a: views.main(["--project", str(tmp_path), *a])  # noqa: E731
    assert run("new", "fluid", "--title", "Fluid system", "--area", "Propulsion") == 0
    assert run("new", "calc", "--title", "Sizing", "--area", "Propulsion", "--kind", "page") == 0
    assert run("check") == 0
    assert run("new", "fluid", "--title", "x", "--area", "y") == 2
    assert run("new", "../up", "--title", "x", "--area", "y") == 2
    put(tmp_path, "fluid.yaml", "title: Empty\n")
    assert run("check") == 1


def test_parts_get_material_and_group(tmp_path):
    (tmp_path / "parts.yaml").write_text("groups:\n  - {name: Frame, parts: [F_*]}\nmaterials:\n  - {material: ASA, process: 3D print, parts: [F_Base, Gone]}\n")
    tree = [{"name": "F_Base", "bodies": ["a"]}, {"name": "F_Rail", "bodies": ["b"]}, {"name": "Nut", "bodies": ["c"]}]
    out = parts_info.describe(tmp_path, tree, {"a": "Steel", "b": "Steel", "c": "Default"})
    assert [(t["material"], t["group"]) for t in tree] == [("ASA", "Frame"), ("Steel", "Frame"), ("", "")]
    assert out == {"groups": ["Frame"], "problems": ["No part is called Gone"]}


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_layout_keeps_boxes_apart_and_survives_loops():
    js = """global.window={};require(process.argv[1]);const V=window.__VERIMENT_VIEWS__;const n=(id,col)=>({id,label:id,note:'',symbol:'',col:col||null,parts:[]});const l=(id,from,to)=>({id,from,to,colors:[],parts:[]});
    const view={nodes:'abcdefgh'.split('').map(c=>n(c)),links:[l('1','a','b'),l('2','b','c'),l('3','c','a'),l('4','a','d'),l('5','a','h'),l('6','d','e'),l('7','e','f'),l('8','f','g'),l('9','g','g'),l('10','b','h')]};
    const g=V.layout(view);console.log(JSON.stringify({n:g.nodes.map(q=>[q.x,q.y,q.h]),p:g.links.map(q=>q.pts.flat()),s:V.SYMBOLS}))"""
    r = subprocess.run(["node", "-e", js, str(CORE / "assets" / "views.js")], capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert all(isinstance(v, (int, float)) for row in d["p"] for v in row)
    for i, (x, y, h) in enumerate(d["n"]):
        for X, Y, H in d["n"][i + 1:]:
            assert x != X or y + h <= Y or Y + H <= y
    assert sorted(d["s"]) == sorted(views.SYMBOLS)  # the page can draw every symbol the file format allows


def test_colors_match_the_page():
    js = (CORE / "assets" / "views.js").read_text(encoding="utf-8")
    assert set(re.findall(r"([A-Z]{2,3}): '#", js.split("const CSS")[0])) == set(views.COLORS)
