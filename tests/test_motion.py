"""Moving an axis: the stop must be where geometry says it is, and nothing may be called clear that wasn't checked."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import time
import urllib.request

import numpy as np
import pytest

from env_core import cad_model, motion, workbench_modes
from env_core.live_viewer import build_cad_scene, register_project, resolve_project_live_dir
from env_core.workbench_server import start_workbench_server

SLIDE = {"type": "slide", "direction": [0.0, 0.0, 1.0], "point": [0.0, 0.0, 0.0]}
TURN = {"type": "turn", "direction": [0.0, 0.0, 1.0], "point": [0.0, 0.0, 0.0]}


def _box(lo, hi) -> np.ndarray:
    import trimesh

    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    m = trimesh.creation.box(hi - lo)
    m.apply_translation((lo + hi) / 2)
    return np.asarray(m.triangles)


def test_nearest_things_are_found_first_and_those_behind_them_too() -> None:
    tris = {"m": _box((0, 0, 0), (10, 10, 10)), "near": _box((0, 0, 30), (3, 3, 32)), "far": _box((0, 0, 60), (10, 10, 70)), "beside": _box((20, 0, 0), (30, 10, 90))}
    got = motion.candidates(tris, ["m"], ["near", "far", "beside"], SLIDE, 100)
    assert [(f, round(g)) for g, _, f in got] == [("near", 20), ("far", 50)]
    assert motion.candidates(tris, ["m"], ["near", "far", "beside"], SLIDE, 15) == []
    assert motion.candidates(tris, ["m"], ["near", "far", "beside"], SLIDE, -100) == []


def test_direction_can_be_slanted_and_reversed() -> None:
    d = np.array([1.0, 2.0, 2.0]) / 3
    a = {**SLIDE, "direction": d.tolist()}
    ball = _box((-1, -1, -1), (1, 1, 1))
    got = motion.candidates({"m": ball, "f": ball + d * 40}, ["m"], ["f"], a, 60)
    assert 35 < got[0][0] < 40
    assert motion.candidates({"m": ball, "f": ball + d * 40}, ["m"], ["f"], {**a, "direction": (-d).tolist()}, -60)[0][0] == pytest.approx(got[0][0], abs=0.6)


@pytest.mark.parametrize("reach, where", [(180, 90), (-300, 270)])
def test_turning_finds_what_is_round_the_corner(reach: float, where: float) -> None:
    arm, post = _box((10, -0.5, 0), (40, 0.5, 5)), _box((-0.5, 25, 0), (0.5, 30, 5))
    got = motion.candidates({"arm": arm, "post": post}, ["arm"], ["post"], TURN, reach)
    assert got[0][0] == pytest.approx(where - 2 * math.degrees(math.atan(0.5 / 25)), abs=1.0)


def test_a_face_that_only_slides_past_is_not_in_the_way() -> None:
    assert motion.candidates({"m": _box((0, 0, 0), (10, 10, 10)), "rail": _box((10, 0, -50), (12, 10, 90))}, ["m"], ["rail"], SLIDE, 50) == []


def test_sweeps_stay_within_the_limit_and_cover_every_pair() -> None:
    pairs = [(1.0, f"m{i}", f"f{j}") for i in range(300) for j in (i, (i * 7) % 260, 3)] + [(1.0, "big", f"f{j}") for j in range(500)]
    groups = motion._groups(pairs)
    assert all(len(a) + len(b) <= motion.MAX_BODIES for a, b in groups)
    assert all(any(m in a and f in b for a, b in groups) for _, m, f in pairs)


def _yaml(root: Path, text: str) -> None:
    (root / "system.yaml").write_text("project:\n  name: demo\nmechanical:\n  assembly_sc: cad/asm.sc\n" + text, encoding="utf-8")


TREE = [{"name": "Carriage", "bodies": ["Block", "Wire_A"]}, {"name": "Frame", "bodies": ["Post"]}]


def test_axes_say_what_is_wrong_with_them(tmp_path: Path) -> None:
    _yaml(tmp_path, """motion:
  flexible: ["Wire_*"]
  axes:
    - {name: Z, direction: [0, 0, 2], travel: [0, 50], moves: [Carriage]}
    - {name: Typo, direction: [0, 0, 1], travel: [0, 50], moves: [Carriag]}
    - {name: Turn, type: turn, direction: [0, 0, 1], travel: [0, 50], moves: [Carriage]}
    - {name: Far, direction: up, travel: [10, 50], moves: [Carriage]}
    - {name: Empty, direction: [0, 0, 1], travel: [0, 50], moves: [Carriage], stays: [Block]}
""")
    z, typo, turn, far, empty = motion._given(tmp_path, TREE)
    assert z["bodies"] == ["Block"] and z["flexible"] == ["Wire_A"] and z["direction"] == [0, 0, 1] and not z["problem"]
    assert "Carriag" in typo["problem"] and "point" in turn["problem"] and "names nothing" in empty["problem"]
    assert "direction" in far["problem"] and "drawn pose" in far["problem"]
    for text in ("motion: fast\n", "motion:\n  axes: Z\n", "motion:\n  axes: [1, null]\n", ""):
        _yaml(tmp_path, text)
        assert motion._given(tmp_path, TREE) == []


def _fake(monkeypatch, reply) -> list:
    asked = []

    def run(asm, commands):
        asked.append(commands)
        return [reply]

    monkeypatch.setattr(motion, "_solidcraft", run)
    return asked


def _scene(**boxes) -> dict:
    import trimesh

    out = {}
    for n, (lo, hi) in boxes.items():
        m = trimesh.creation.box(np.subtract(hi, lo))
        m.apply_translation(np.add(lo, hi) / 2)
        out[n] = m
    return build_cad_scene(out, scene_id="x", fast_indexed=True)


def test_result_names_the_parts_and_never_hides_an_unfinished_check(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = _scene(block=((0, 0, 0), (10, 10, 10)), stop=((0, 0, 40), (10, 10, 45)), cable=((0, 0, 20), (10, 10, 21)), aside=((50, 0, 0), (60, 10, 90)))
    axis = {**SLIDE, "travel": [-20, 50], "bodies": ["block"], "flexible": ["cable"]}
    asked = _fake(monkeypatch, {"stopped_at": 30.0, "stopped_by": {"at": [5, 5, 40]}, "budget_exceeded": False})
    down, up = motion._check_given(Path("a.sc"), axis, scene)["ways"]
    assert up["stop"] == 30.0 and up["hits"] == [["block", "stop"]] and up["want"] == 50 and up["looked_to"] == 55
    assert down["stop"] is None and len(asked) == 1  # nothing is below, so there was nothing to ask
    assert asked[0][3][1]["bodies"] == ["block"] and asked[0][1][1]["bodies"] == ["stop"]
    _fake(monkeypatch, {"budget_exceeded": True, "stopped_at": None})
    with pytest.raises(motion.MotionError, match="ran out of time"):
        motion._check_given(Path("a.sc"), axis, scene)


def test_steps_are_small_enough_for_the_outermost_point() -> None:
    assert motion._step(1000) == 1.0 and motion._step(10) == 0.25
    assert math.radians(motion._step(360, radius=300)) * 300 <= 1.0001
    assert math.radians(motion._step(5, radius=300)) * 300 <= 0.3


# --- With SolidCraft: an arm that swings into a wall ---------------------------


@pytest.fixture(scope="module")
def arm(tmp_path_factory: pytest.TempPathFactory):
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    try:
        exe = resolve_solidcraft_exe()
    except Exception:  # noqa: BLE001
        pytest.skip("SolidCraft is not installed")
    root = tmp_path_factory.mktemp("arm")
    (root / "cad").mkdir()

    def box(name, size, corner):
        return [
            ("component.create", {"name": name, "parent": "root", "activate": True}),
            ("solid.box", dict(zip(("length", "width", "height"), size), corner=corner, name=f"{name}F", body_name=f"{name}Body")),
        ]

    cmds = [
        *box("Base", (60, 60, 10), [0, 0, 0]), *box("Wall", (10, 60, 60), [-20, 0, 10]), *box("Arm", (40, 10, 5), [5, 25, 12]),
        ("occurrence.ground", {"occurrence": "Base:1", "grounded": True}),
        ("joint.as_built", {"type": "rigid", "a": "Base", "b": "Wall", "name": "Fix"}),
        ("joint.as_built", {"type": "revolute", "a": "Base", "b": "Arm", "at": {"occurrence": "Base", "point": [5, 30, 14.5], "z": [0, -1, 0]}, "name": "Hinge", "limits": [[0, 150]]}),
    ]
    r = subprocess.run([exe, "run", "-", "--save", str(root / "cad" / "asm.sc"), "--quiet"], input=json.dumps({"commands": [{"command": c, "params": p} for c, p in cmds]}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode:
        pytest.fail(r.stderr[:400])
    _yaml(root, "motion:\n  axes:\n    - {name: Swing, type: turn, direction: [0, -1, 0], point: [5, 30, 14.5], travel: [0, 150], moves: [ArmBody]}\n")
    return root


# The arm's far corner is 40 mm out and 2.5 mm to the side, and the wall is 15 mm behind the hinge
STOP = math.degrees(math.acos(-15 / math.hypot(40, 2.5)) - math.atan2(2.5, 40))


def test_solidcraft_joint_and_given_axis_stop_at_the_calculated_angle(arm: Path) -> None:
    live = Path(resolve_project_live_dir(arm))
    model = cad_model.find_models(arm)[0]
    before = model["path"].read_bytes()
    assert cad_model.build_model(live, model)["state"] == "ready"
    tree = workbench_modes.product_tree(arm, model["path"])
    found = {a["name"]: a for a in motion.state(arm, live, model, tree)}
    assert set(found) == {"Hinge", "Swing"} and found["Hinge"]["result"] is None
    for name in found:
        r = motion.check(arm, live, model["id"], found[name]["id"])
        way = r["ways"][-1]
        assert way["stop"] == pytest.approx(STOP, abs=0.2), name
        assert set(way["hits"][0]) == {"ArmBody", "WallBody"}
        if name == "Hinge":
            assert r["travel"] == [0, 150] and [p["value"] for p in r["poses"]][-1] == 150
            quarter = next(p for p in r["poses"] if p["value"] == 90)["moves"]
            m = np.array(quarter["ArmBody"]).reshape(3, 4)
            assert set(quarter) == {"ArmBody"} and np.allclose(m @ [45, 30, 14.5, 1], [5, 30, 54.5], atol=1e-3)
    assert model["path"].read_bytes() == before
    kept = {a["name"]: a for a in motion.state(arm, live, model, tree)}
    assert not kept["Swing"]["old"] and kept["Swing"]["result"]["ways"]
    _yaml(arm, (arm / "system.yaml").read_text(encoding="utf-8").split("cad/asm.sc\n")[1].replace("150", "140"))
    assert {a["name"]: a["old"] for a in motion.state(arm, live, model, tree)} == {"Hinge": False, "Swing": True}


def test_over_http(arm: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path))
    pid = register_project(arm, name="Arm")["id"]
    model = cad_model.find_models(arm)[0]
    cad_model.build_model(Path(resolve_project_live_dir(arm)), model)
    with start_workbench_server(port=19490, auto_port=True, background=True, write_lock=False) as s:

        def call(path: str, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(f"{s.base_url.rstrip('/')}/api/project/{pid}{path}", data, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())

        def run(axis: str):
            jid = call("/motion", {"model": model["id"], "axis": axis})["job"]
            for _ in range(600):
                j = call(f"/edit/{jid}")
                if j["state"] != "working":
                    return j
                time.sleep(0.1)
            raise AssertionError("never finished")

        axes = call(f"/motion?model={model['id']}")["axes"]
        assert len(axes) == 2 and call("/motion?model=another")["axes"] == []
        assert run(axes[0]["id"])["result"]["ways"][-1]["stop"] == pytest.approx(STOP, abs=0.2)
        assert "not in this project" in run("j999")["error"]
        with urllib.request.urlopen(f"{s.base_url.rstrip('/')}/assets/motion.js", timeout=10) as r:
            assert b"__VERIMENT_MOTION__" in r.read()
