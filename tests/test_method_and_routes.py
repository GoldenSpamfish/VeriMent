"""How a result was solved, the hand calculation beside it, and square wire routes."""
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import trimesh

from env_core import method, views

ASSETS = Path(views.__file__).parent / "assets"


def test_a_square_bar_matches_the_textbook():
    bar = trimesh.creation.box([10, 6, 200])
    c = method.cantilever(bar, [0, 0, -100], [0, 0, 100], [20, 0, 0], 70000)
    i = 6 * 10**3 / 12
    assert c["deflection_mm"] == pytest.approx(20 * 200**3 / (3 * 70000 * i), rel=0.01)
    assert c["stress_mpa"] == pytest.approx(20 * 200 * 5 / i, rel=0.03)
    side = method.cantilever(bar, [0, 0, -100], [0, 0, 100], [0, 20, 0], 70000)
    assert side["deflection_mm"] == pytest.approx(20 * 200**3 / (3 * 70000 * 10 * 6**3 / 12), rel=0.01)


def test_holes_are_taken_out_of_the_section():
    tube = trimesh.creation.annulus(r_min=8, r_max=10, height=100, sections=128)
    s = method.section(tube, [3, 1, 0], [0, 0, 1])
    assert s["area"] == pytest.approx(np.pi * 36, rel=0.01)
    assert np.allclose(s["I"], np.eye(2) * np.pi / 4 * (10**4 - 8**4), rtol=0.01, atol=5)


def test_a_stubby_part_or_a_straight_pull_gets_no_beam_answer():
    block = trimesh.creation.box([40, 40, 40])
    assert method.cantilever(block, [0, 0, -20], [0, 0, 20], [10, 0, 0], 2000) is None
    bar = trimesh.creation.box([10, 6, 200])
    assert method.cantilever(bar, [0, 0, -100], [0, 0, 100], [0, 0, 10], 2000) is None


def page(tmp_path, extra=""):
    d = tmp_path / "views"
    d.mkdir(exist_ok=True)
    (d / "arm.yaml").write_text("title: Arm\nkind: page\npage: arm.html\n" + extra, encoding="utf-8")
    (d / "arm.html").write_text("<h1>Arm</h1>", encoding="utf-8")
    (tmp_path / "in.txt").write_text("1")


def test_the_solver_can_say_how_and_the_page_shows_it(tmp_path):
    page(tmp_path)
    how = {"solver": "CalculiX", "analysis": "Static", "mesh": "3 mm </script>"}
    views.write_values(tmp_path, "arm", {"tip": {"text": "1 mm"}}, uses=["in.txt"], method=how, hand=[{"what": "Tip", "by_hand": 1.1, "solved": 1, "unit": "mm"}])
    v = views.load(tmp_path)[0]
    assert v["problems"] == [] and v["method"]["mesh"].startswith("3 mm") and v["hand"][0]["by_hand"] == 1.1
    html = views.page_html(tmp_path, "arm")
    assert "VMMethod.make" in html and "3 mm </script>" not in html


def test_missing_or_wrong_method_is_named(tmp_path, capsys):
    page(tmp_path)
    views.write_values(tmp_path, "arm", {"tip": {"text": "1 mm"}}, uses=["in.txt"])
    views.main(["--project", str(tmp_path), "check"])
    assert "not how" in capsys.readouterr().out
    page(tmp_path, "method: {solver: CalculiX, mush: 3 mm}\nhand: [{what: Tip}]\n")
    said = " ".join(views.load(tmp_path)[0]["problems"])
    assert "mush" in said and "analysis" in said and "by_hand" in said
    with pytest.raises(ValueError):
        views.write_values(tmp_path, "arm", {}, uses=["in.txt"], method={"analysis": "Static"})


node = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


def run(js, *files):
    r = subprocess.run(["node", "-e", "global.window={};" + js, *map(str, files)], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@node
def test_routes_are_square_clear_of_boxes_and_reach_every_end():
    d = run("""require(process.argv[1]);const e=(x,y,d)=>({at:[x,y],dir:d});
      const boxes=[[0,0,100,100],[300,0,400,100],[150,-40,250,140]];
      const nets=[{id:'a',ends:[e(120,30,'R'),e(280,30,'L')]},{id:'b',ends:[e(120,60,'R'),e(280,60,'L'),e(350,120,'D')]}];
      const g=window.VMRoutes.route(nets,boxes,[]);console.log(JSON.stringify({boxes,nets,g:[...g]}))""", ASSETS / "routes.js")
    got = dict(d["g"])
    assert len(got["a"]) == 1 and len(got["b"]) == 2
    for net in d["nets"]:
        ends = [p for path in got[net["id"]] for p in (path[0], path[-1])]
        for e in net["ends"]:
            assert e["at"] in ends
        for path in got[net["id"]]:
            for (x0, y0), (x1, y1) in zip(path, path[1:]):
                assert x0 == x1 or y0 == y1
                for bx0, by0, bx1, by1 in d["boxes"]:
                    assert max(x0, x1) <= bx0 or min(x0, x1) >= bx1 or max(y0, y1) <= by0 or min(y0, y1) >= by1


@node
def test_the_gap_is_worded_plainly():
    assert run("require(process.argv[1]);const a=window.VMMethod.apart;console.log(JSON.stringify([a(9.1,10.3),a(1,3),a(0,3)]))", ASSETS / "method.js") == ["Within 13%", "3 times apart", ""]
