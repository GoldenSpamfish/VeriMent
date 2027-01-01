"""A recorded run: it keeps where parts were, and the page moves them there."""
import json
import re
import shutil
import subprocess

import numpy as np
import pytest

from env_core import play, views
from env_core.snapshot import SCRIPTS


def _turn(deg, x=0.0):
    a = np.radians(deg)
    return np.array([[np.cos(a), -np.sin(a), 0, x], [np.sin(a), np.cos(a), 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])


def _project(tmp_path):
    (tmp_path / "views").mkdir()
    (tmp_path / "make.py").write_text("1")
    r = play.Recorder()
    r.say(0, "It turns")
    r.say(2, "It slides")
    for i in range(21):
        r.pose(["Arm", "Hand"], i / 10, _turn(9 * i))
    for i in range(11):
        r.pose(["Arm", "Hand"], 2 + i / 10, _turn(180, 10 * i))
    r.show(["Box"], 0, False)
    r.show(["Box"], 1, True)
    d = r.save("views/run.play.json", root=tmp_path, made_from=["make.py"])
    (tmp_path / "views" / "run.yaml").write_text("title: Run\nkind: play\nsummary: Speeds are assumed\n")
    return d


def test_it_keeps_only_the_poses_it_needs(tmp_path):
    d = _project(tmp_path)
    assert d["seconds"] == 3 and len(d["tracks"][0]["keys"]) <= 6
    v = views.load(tmp_path)[0]
    assert v["play"] == "run.play.json" and v["layout"] == "card" and not v["problems"]
    (tmp_path / "make.py").write_text("2")
    assert "out of date" in views.load(tmp_path)[0]["problems"][0]


def test_a_part_cannot_be_in_two_groups():
    r = play.Recorder()
    r.pose(["A"], 0, np.eye(4))
    r.pose(["A", "B"], 0, np.eye(4))
    with pytest.raises(ValueError, match="two groups"):
        r.data()


def test_a_broken_run_says_so(tmp_path):
    _project(tmp_path)
    (tmp_path / "views" / "run.play.json").write_text('{"seconds": 3}')
    assert "isn't a run" in views.load(tmp_path)[0]["problems"][0]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_page_moves_parts_there(tmp_path):
    d = _project(tmp_path)
    js = (play.Path(play.__file__).parent / "assets" / "play.js").read_text(encoding="utf-8")
    code = f"global.window={{}};{js};const P=window.__VERIMENT_PLAY__,k={json.dumps(d['tracks'][0]['keys'])};console.log(JSON.stringify([0.5,1,2.5,3].map(t=>P.pose(k,t,P.at(k,t)))))"
    got = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    for t, m in zip((0.5, 1, 2.5, 3), got):
        deg = np.degrees(2 * np.arctan2(m[5], m[6])) % 360
        assert deg == pytest.approx(min(180, 90 * t), abs=0.5) and m[0] == pytest.approx(max(0, 100 * (t - 2)), abs=0.5)


def test_copies_of_the_workbench_carry_the_player():
    assert "play.js" in SCRIPTS
    assert re.search(r"play\.js", (play.Path(play.__file__).parent / "workbench.html").read_text(encoding="utf-8"))


def test_a_step_can_say_where_to_look(tmp_path):
    from env_core.play import Recorder

    r = Recorder()
    r.say(0, "Start")
    r.say(1, "Hook", look=((60, -90, 40), (0, 0, 10)))
    r.pose(["Hook"], 0, __import__("numpy").eye(4))
    r.pose(["Hook"], 2, __import__("numpy").eye(4))
    d = r.data()
    assert "look" not in d["steps"][0] and d["steps"][1]["look"] == {"from": [60.0, -90.0, 40.0], "at": [0.0, 0.0, 10.0]}
