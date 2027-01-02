"""Cables that move: the shape of a free cable against known answers, and a check that never passes what nobody wrote down."""
import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import yaml
from scipy.optimize import brentq
from scipy.special import ellipe, ellipk

from env_core import cable_rod as cr, cable_view, cables as cb, play, views
from env_core.coverage import load_design_blueprint
from env_core.schema import DesignIR, Status


# --- The rod against known answers ---------------------------------------------


def test_slopes_match_the_energy():
    rng = np.random.default_rng(1)
    r = cr.Rod(300, 900, 4e-4, rests_on=((0, 0, -60), (0, 0, 1)))
    s = r.start((0, 0, 0), (1, 0, 0.3), (120, 30, 10), (-1, 0.2, 0.5))
    x = s.points[1:-1].ravel() + rng.normal(0, 1, r.size)
    sides = (s.sides[0], cr.turn(s.sides[1], s.ends[3], 80))
    _, tw = r._energy(x, s.ends, sides, 0.0)
    g, _, _ = r._slopes(x, s.ends, tw)
    d = rng.normal(size=x.size)
    f = lambda h: r._energy(x + h * d, s.ends, sides, tw)[0]
    assert (f(1e-5) - f(-1e-5)) / 2e-5 == pytest.approx(g @ d, rel=1e-6)


def test_a_held_end_sags_as_a_beam():
    q = cr.Rod(100, 2000, 1e-3, free_end=True).start((0, 0, 0), (1, 0, 0))
    assert -q.points[-1, 2] == pytest.approx(1e-3 * 100**4 / 8 / 2000, rel=0.01)


@pytest.mark.parametrize("short", [0.1, 0.3, 0.5])
def test_pushed_together_it_is_the_elastica(short):
    """Both ends held straight and pushed together: height and force from elliptic integrals."""
    L, EI = 200.0, 2000.0
    k = brentq(lambda k: 2 * (1 - ellipe(k * k) / ellipk(k * k)) - short, 1e-4, 0.95)
    q = cr.Rod(L, EI, 0).start((0, 0, 0), (1, 0, 0), (L * (1 - short), 0, 0), (1, 0, 0), bulge=(0, 0, 1))
    assert q.points[:, 2].max() == pytest.approx(k * L / ellipk(k * k), rel=0.005)
    assert q.force_b[0] == pytest.approx(16 * ellipk(k * k) ** 2 * EI / L**2, rel=0.02)


def test_a_half_circle_stays_one():
    D = 400 / math.pi
    q = cr.Rod(200, 2000, 0).start((0, 0, 0), (0, 0, -1), (D, 0, 0), (0, 0, 1))
    assert q.radius.min() == pytest.approx(D / 2, rel=0.01) and q.radius.max() == pytest.approx(D / 2, rel=0.01)
    assert abs(q.moment_b[1]) == pytest.approx(2000 / (D / 2), rel=0.01)


def test_a_limp_cable_hangs_as_a_chain():
    L, X, w = 300.0, 200.0, 1e-3
    a = brentq(lambda a: 2 * a * math.sinh(X / 2 / a) - L, 20, 2000)
    q = cr.Rod(L, 1.0, w, n=90).start((0, 0, 0), (1, 0, -1), (X, 0, 0), (1, 0, 1))
    assert -q.points[:, 2].min() == pytest.approx(a * (math.cosh(X / 2 / a) - 1), rel=0.01)
    assert q.force_b[0] == pytest.approx(-w * a, rel=0.03) and q.force_b[2] == pytest.approx(-w * L / 2, rel=0.01)


def test_twist_throws_a_loop_where_theory_says():
    """Held at both ends with a hair of slack, a rod pushes its ends apart until the twisting moment is 8.99 EI/L. From there it pulls them together."""
    L, EI, GJ = 200.0, 1000.0, 300.0
    r = cr.Rod(L, EI, 0, gj=GJ)
    s = q = r.start((0, 0, 0), (1, 0, 0), (L - 0.1, 0, 0), (1, 0, 0), bulge=(0, 0, 1))
    push = []
    for i in range(1, 76):
        q = r.follow(q, (0, 0, 0), (1, 0, 0), (L - 0.1, 0, 0), (1, 0, 0), (s.sides[0], cr.turn(s.sides[1], (1, 0, 0), 30 * i)))
        push.append((GJ * math.radians(q.twist_deg) / L * L / EI, q.force_b[0]))
    m, f = np.array(push).T
    i = int(np.argmax(f < 0))
    assert i > 0 and m[i] == pytest.approx(8.987, rel=0.03)


def test_it_follows_without_jumping():
    """A cable straight up the middle of a turning joint takes the whole turn as twist."""
    r = cr.Rod(320, 3000, 1e-4)
    s = q = r.start((0, 0, 0), (0, 0, 1), (150, 0, 50), (0, 0, -1), bulge=(0, 0, 1))
    for i in range(0, 181, 6):
        a = math.radians(i)
        q = r.follow(q, (0, 0, 0), (0, 0, 1), (150 * math.cos(a), 150 * math.sin(a), 50), (0, 0, -1), (s.sides[0], cr.turn(s.sides[1], (0, 0, 1), i)))
        assert q.ok and q.jumped < 5
    length = np.linalg.norm(np.diff(q.points, axis=0), axis=1).sum()
    assert length == pytest.approx(320, rel=1e-3)


# --- A small machine ----------------------------------------------------------------


WIRING = {
    "title": "W", "kind": "harness",
    "devices": {"box": {"label": "Control box", "ports": {"A": {"pins": {1: "+"}}}}, "motor": {"label": "Arm motor", "ports": {"A": {"pins": {1: "+"}}}}, "fan": {"label": "Fan", "ports": {"A": {"pins": {1: "+"}}}}},
    "harnesses": [{"id": "H1", "label": "Motor", "pins": [{"color": "RED", "a": "box.A.1", "b": "motor.A.1"}]}, {"id": "H2", "label": "Fan", "pins": [{"color": "RED", "a": "box.A.1", "b": "fan.A.1"}]}],
}
AXIS = {"name": "Arm", "type": "turn", "direction": [0, 0, 1], "point": [0, 0, 0], "travel": [-90, 90], "moves": ["Arm_*"]}


def project(tmp_path: Path, cables=None, **over) -> Path:
    (tmp_path / "views").mkdir(exist_ok=True)
    (tmp_path / "system.yaml").write_text(yaml.safe_dump({"project": {"id": "m", "name": "M", "domain": "general"}, "motion": {"axes": [AXIS]}}))
    (tmp_path / "views" / "wiring.yaml").write_text(yaml.safe_dump(WIRING))
    if cables is not None:
        d = {"groups": {"arm": {"axis": "Arm"}}, "devices": {"box": "world", "fan": "world", "motor": "arm"}, "cables": cables, "stand_ins": [{"name": "Table", "on": "world", "box": [[-400, -400, -210], [400, 400, -200]]}], **over}
        (tmp_path / "cables.yaml").write_text(yaml.safe_dump(d, sort_keys=False))
    return tmp_path


def cable(length=260.0, **over):
    a = {"on": "world", "at": [0, 0, 0], "way": [0, 0, -1], "tie": "clip", "plug_slack": 10, "then": {"kind": "loop", "length": length}}
    b = {"on": "arm", "at": [120, 0, 0], "way": [0, 0, 1], "tie": "clip", "plug_slack": 10}
    return {"id": "K1", "what": "Motor power", "harnesses": ["H1"], "wires": [{"count": 2, "od": 1.4, "gauge": "22 AWG", "jacket": "FEP"}], "bend": {"min": 15, "from": "sheet"}, "twist": {"max": 800, "from": "sheet"},
            "life": {"strokes": 1e7, "from": "sheet"}, "strokes_per_day": 100, "path": [a, b], **over}


def state(res, cid):
    return cb.worst(c["status"] for l in res.legs for c in l.checks if c["id"] == cid)


def test_a_good_cable_is_good(tmp_path):
    r = cb.run(project(tmp_path, [cable()]))
    assert not r.missing and not r.problems
    assert {k: state(r, k) for k in ("length", "bend", "twist", "plug", "gap", "pinch", "life")} == dict.fromkeys(("length", "bend", "twist", "plug", "gap", "pinch", "life"), "ok")
    assert len(r.legs[0].poses) > 20


def test_what_nobody_wrote_down_never_passes(tmp_path):
    root = project(tmp_path)
    from solvers.moving_cables import run_moving_cables

    d = DesignIR.load(root / "system.yaml")
    card = run_moving_cables(d, tmp_path / "out")[0]
    assert card.status is Status.UNVERIFIED and any("Motor" in c.message or "motor" in c.message for c in card.culprits)
    assert "mech.moving_cables" in {c["id"] for c in load_design_blueprint(d)}
    # the file is there, and one cable and one device are not
    project(tmp_path, [cable(harnesses=[])], devices={"box": "world", "motor": "arm"})
    card = run_moving_cables(DesignIR.load(root / "system.yaml"), tmp_path / "out")[0]
    assert card.status is Status.FAIL
    said = " ".join(c.message for c in card.culprits)
    assert "how H1, Motor, moves at arm" in said and "whether Fan moves" in said


def test_an_axis_nobody_took_up_is_named(tmp_path):
    root = project(tmp_path, [cable()], groups={})
    r = cb.run(root)
    assert any(m["what"] == "Arm" for m in r.missing)
    project(tmp_path, [], groups={"arm": {"axis": "Arm", "nothing": "Plastic only"}}, devices={"box": "world", "fan": "world", "motor": "world"})
    assert not cb.run(root).missing


def test_something_powered_in_cad_that_the_wiring_forgot(tmp_path):
    d = {"groups": {"arm": {"axis": "Arm"}}, "devices": {"box": "world", "fan": "world", "motor": "world"}}
    root = project(tmp_path)
    G = cb.groups(root, d)
    m = cb.forgotten(root, d, G, ["Arm_Plate", "Arm_Limit_Switch", "Arm_Motor_Screw_1"])
    assert any("Arm_Limit_Switch" in q["says"] and "Screw" not in q["says"] for q in m)


@pytest.mark.parametrize("change,cid", [
    (dict(length=125.0), "length"),            # too short for a reserve
    (dict(length=560.0), "gap"),               # hangs onto the table
    (dict(bend={"min": 60, "from": "sheet"}), "bend"),
    (dict(twist={"max": 20, "from": "sheet"}), "twist"),
    (dict(life={"strokes": 1000, "from": "sheet"}), "life"),
])
def test_each_fault_is_found(tmp_path, change, cid):
    r = cb.run(project(tmp_path, [cable(**change)]))
    assert state(r, cid) == "fail"
    c = next(c for l in r.legs for c in l.checks if c["id"] == cid and c["status"] == "fail")
    assert c["fix"] or cid == "life"


def test_a_plug_nobody_ties_fails(tmp_path):
    c = cable()
    del c["path"][1]["tie"]
    assert state(cb.run(project(tmp_path, [c])), "plug") == "fail"


def test_numbers_nobody_looked_up_are_called_assumed(tmp_path):
    r = cb.run(project(tmp_path, [cable(bend={"min": 15}, twist={})]))
    assert state(r, "bend") == "assumed" and state(r, "twist") in ("assumed", "fail")
    assert r.cables()[0]["status"] != "ok"


def test_an_entry_with_a_hole_is_not_known(tmp_path):
    c = cable()
    c["path"][1]["at"] = ["?", "?", "?"]
    assert cb.run(project(tmp_path, [c])).cables()[0]["status"] == "unknown"


def test_a_gap_that_closes_on_the_cable(tmp_path):
    """The arm brings a plate up to a wall, and the loop hangs between them."""
    wall = [{"name": "Wall", "on": "world", "box": [[-60, 75, -120], [60, 80, 20]]}, {"name": "Plate", "on": "arm", "box": [[63, -60, -120], [67, 60, -20]]}]
    r = cb.run(project(tmp_path, [cable()], stand_ins=wall))
    assert state(r, "pinch") == "fail"


def test_distance_to_a_body_is_the_true_one():
    B = cb.Bodies()
    B.add("world", "Box", cb.box_tri([0, 0, 0], [500, 400, 30]))
    d, q, who, names = B.closest("world", np.array([[250.0, 200, 37], [-3, -4, 15], [250, 200, 900]]), 20)
    assert d[:2] == pytest.approx([7, 5]) and math.isinf(d[2]) and names[who[0]] == "Box"


def test_drag_chain(tmp_path):
    axis = {**AXIS, "name": "Slide", "type": "slide", "direction": [1, 0, 0], "travel": [0, 400]}
    chain = {"kind": "chain", "length": 480, "radius": 38, "inner": [20, 15], "outer": 19, "pitch": 30, "out": [0, 0, 1], "unsupported": 700, "from": "sheet", "brackets": "two"}
    c = cable(path=[{"on": "world", "at": [200, 50, 0], "tie": "bracket", "plug_slack": 20, "then": chain}, {"on": "sled", "at": [0, 50, 76], "tie": "bracket", "plug_slack": 20}])
    root = project(tmp_path, [c], groups={"sled": {"slide": axis}, "arm": {"axis": "Arm", "nothing": "-"}}, devices={"box": "world", "fan": "world", "motor": "sled"})
    r = cb.run(root)
    assert state(r, "length") == "ok" and state(r, "chain") == "ok" and state(r, "bend") == "ok"
    p = r.legs[0].poses[0]["points"]
    assert np.linalg.norm(np.diff(p, axis=0), axis=1).sum() == pytest.approx(480, rel=0.01)  # the chain keeps its length
    c["path"][0]["then"] = {**chain, "length": 300, "inner": [3, 2]}
    r = cb.run(project(tmp_path, [c], groups={"sled": {"slide": axis}, "arm": {"axis": "Arm", "nothing": "-"}}, devices={"box": "world", "fan": "world", "motor": "sled"}))
    assert state(r, "length") == "fail" and state(r, "chain") == "fail"


def test_poses_of_a_recorded_run_and_the_view(tmp_path):
    root = project(tmp_path, [cable()])
    rec = play.Recorder()
    rec.say(0, "It turns")
    for i in range(21):
        m = np.eye(4)
        m[:3, :3] = cr._rot(np.array([0, 0, math.radians(8 * i)]))
        rec.pose(["Arm_Plate"], i, m)
    rec.save("views/go.play.json", root=root)
    (root / "views" / "go.yaml").write_text("title: Go\nkind: play\n")
    d = yaml.safe_load((root / "cables.yaml").read_text())
    d.update(runs=[{"file": "views/go.play.json", "per_day": 50}], groups={"arm": {"axis": "Arm", "part": "Arm_Plate"}})
    del d["cables"][0]["strokes_per_day"]
    (root / "cables.yaml").write_text(yaml.safe_dump(d))
    r = cb.run(root)
    assert any(p["run"] for p in r.legs[0].poses)
    life = next(c for c in r.legs[0].checks if c["id"] == "life")
    assert "25 times a day" in life["says"]  # one way is half a stroke
    out = cable_view.write(root, r, cameras=False)
    v = next(v for v in views.load(root) if v["id"] == cable_view.VIEW)
    assert not v["problems"] and v["folder"] == "analysis"
    s = json.loads(out.read_text())["soft"][0]
    assert s["limit"] == 15 and len(s["t"]) > 10
    if shutil.which("node"):
        a = Path(cb.__file__).parent / "assets" / "soft.js"
        js = "global.window={};global.atob=(s)=>Buffer.from(s,'base64').toString('binary');require(%r);const S=window.__VERIMENT_SOFT__;const s=S.read(%s);const q=S.between(s,s.t[0]);console.log(JSON.stringify([...q.P.slice(0,3),...q.P.slice(-3)]),S.color(1.2)[2])" % (str(a), json.dumps(s))
        got = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout.split()
        assert np.allclose(json.loads(got[0])[:3], [0, 0, 0], atol=0.05) and float(got[1]) == 0.85  # starts at the clip, and too tight is magenta


def test_draft_asks_and_rooms_are_boxes(tmp_path):
    root = project(tmp_path)
    t = cb.draft(root)
    assert "motor: '?'" in t
    project(tmp_path, [])
    assert "H1-arm" in cb.draft(root) and "?" in cb.draft(root)
    yaml.safe_load(cb.draft(root))
    project(tmp_path, [cable()])
    q = cb.rooms(cb.run(root))[0]
    assert q["on"] == "world" and q["box"][0][2] < -60


def test_a_route_follows_the_named_part(tmp_path):
    """Places given on a part move with its drawing, and a part that is gone is said."""
    d = {"cables": [{"id": "K", "path": [{"on": "world", "at": {"part": "Plate", "spot": [1, 0.5, 0], "off": [2, 0, 0]}}, {"on": "world", "at": {"part": "Door"}}]}]}
    lost = cb.places(d, {"Plate": (np.zeros(3), np.array([10.0, 20, 30]))})
    assert d["cables"][0]["path"][0]["at"] == [12, 10, 0] and len(lost) == 1 and "Door" in lost[0]


def test_wound_round_an_axis(tmp_path):
    c = cable(path=[{"on": "world", "at": [80, 0, 0], "tie": "clip", "plug_slack": 20, "then": {"kind": "wound", "length": 1645, "turns": 3, "inner": 70, "wall": 110}}, {"on": "arm", "at": [80, 0, 40], "tie": "clip", "plug_slack": 20}], cut={"length": 2500, "fixed": 400})
    r = cb.run(project(tmp_path, [c]))
    assert state(r, "length") == "ok" and state(r, "bend") == "ok" and state(r, "cut") == "ok"
    p = [x["radius"][0] for x in r.legs[0].poses]
    assert min(p) == pytest.approx(1645 / 2 / math.pi / 3.25, rel=1e-3) and max(p) == pytest.approx(1645 / 2 / math.pi / 2.75, rel=1e-3)
    c["cut"]["fixed"] = 900
    c["path"][0]["then"]["wall"] = 90
    r = cb.run(project(tmp_path, [c]))
    assert state(r, "length") == "fail" and state(r, "cut") == "fail"


def test_each_cable_in_a_bundle_has_its_own_limits(tmp_path):
    c = cable(parts=[{"what": "Wires", "wires": [{"count": 2, "od": 1.4, "gauge": "22 AWG"}], "bend": {"min": 10, "from": "sheet"}}, {"what": "USB", "od": 5.5, "bend": {"min": 69, "from": "sheet"}}])
    del c["wires"], c["bend"]
    b = {q["says"].split(":")[0]: q["status"] for q in cb.run(project(tmp_path, [c])).legs[0].checks if q["id"] == "bend"}
    assert b == {"Wires": "ok", "USB": "fail"}


def test_a_still_cable_is_checked_against_what_moves_past(tmp_path):
    """Tied down all the way, and the arm's plate sweeps through it."""
    c = {"id": "D1", "what": "Duct", "harnesses": ["H2"], "wires": [{"count": 2, "od": 1.5}], "path": [{"on": "world", "at": [0, 100, -50], "tie": "clip", "plug_slack": 10}, {"on": "world", "at": [200, 100, -50], "tie": "clip", "plug_slack": 10}]}
    plate = [{"name": "Plate", "on": "arm", "box": [[90, -5, -80], [110, 5, -20]]}]
    root = project(tmp_path, [cable(), c], stand_ins=plate)
    rec = play.Recorder()
    rec.say(0, "It turns")
    for i in range(21):
        m = np.eye(4)
        m[:3, :3] = cr._rot(np.array([0, 0, math.radians(8 * i - 80)]))
        rec.pose(["Arm_Plate"], i, m)
    rec.save("views/go.play.json", root=root)
    d = yaml.safe_load((root / "cables.yaml").read_text())
    d.update(runs=[{"file": "views/go.play.json", "per_day": 1}], groups={"arm": {"axis": "Arm", "part": "Arm_Plate"}})
    (root / "cables.yaml").write_text(yaml.safe_dump(d))
    r = cb.run(root)
    assert next(q for q in r.cables() if q["id"] == "D1")["status"] == "fail"


def test_a_kink_between_two_ties_on_one_part(tmp_path):
    """Two loops end on the same part, and the cable would have to double back between their ties."""
    def c(way, at):
        k = cable()
        k["path"] = [{"on": "world", "at": [0, 0, 0], "way": [1, 0, 0], "tie": "clip", "plug_slack": 10}, {"on": "world", "at": at, "way": way, "tie": "clip", "plug_slack": 10}]
        return k
    for way, at, good in (([1, 0, 0], [40, 0, 0], True), ([0, 0, 1], [40, 0, 40], True), ([-1, 0, 0.1], [40, 0, 0], False)):
        r = cb.run(project(tmp_path, [c(way, at)]))
        assert (state(r, "bend") != "fail") is good
        if at[2]:  # a quarter circle of 40: the curve comes within a tenth of it
            assert next(q for q in r.legs[0].checks if q["id"] == "bend")["value"] == pytest.approx(40, rel=0.1)


def test_softer_or_stiffer_keeps_what_the_loop_rests_on(tmp_path):
    """The retry with another stiffness has the same floor under the loop, so a light cable keeps nearly the same bend."""
    k = cable(length=300.0)
    k["path"][0]["then"].update(rests_on=[[0, 0, -75], [0, 0, 1]], touches=["Table"], touches_why="it lies on a tray")
    c = next(q for q in cb.run(project(tmp_path, [k])).legs[0].checks if q["id"] == "bend")
    lo, hi = c["range"]
    assert lo - 1 <= c["value"] <= hi + 1 and hi < 1.15 * lo
