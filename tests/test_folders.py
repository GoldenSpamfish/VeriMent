"""Folders, requirements and blockouts: the files people and agents share."""

from pathlib import Path

import pytest
import yaml

from env_core import blockouts, folders, goals, requirement_checks
from env_core.project_git import bootstrap_new_project


@pytest.fixture
def project(tmp_path):
    bootstrap_new_project(tmp_path / "p", name="Slider", init_git=False)
    return tmp_path / "p"


def _ids(d):
    return [f["id"] for f in d["folders"]]


def test_a_new_project_starts_at_requirements(project):
    d = folders.load(project)
    assert _ids(d) == ["requirements", "blockout", "design", "analysis", "build"]
    assert d["at"] == "requirements"
    assert not (project / folders.FILE).exists()  # nothing is written until somebody changes something
    assert "You are at Requirements" in "\n".join(folders.brief(project))


def test_a_guess_stays_a_guess_until_the_person_agrees(project):
    goals.change(project, "add", name="Travel", sign=">=", value=600, unit="mm", said=True)
    s = goals.change(project, "add", name="Noise", sign="<=", value=30, unit="dB")
    assert [r["agreed"] for r in s["rows"]] == [True, False]
    assert goals.change(project, "agree", id="noise")["rows"][1]["agreed"]
    assert not goals.change(project, "set", id="noise", value=35)["rows"][1]["agreed"]  # the agent changed it
    assert goals.change(project, "set", id="noise", value=32, said=True)["rows"][1]["agreed"]


def test_lock_notices_a_changed_number(project):
    goals.change(project, "add", name="Travel", sign=">=", value=600, unit="mm", said=True)
    assert goals.change(project, "lock")["lock"] == {**goals.load(project)["lock"], "locked": True, "changed": []}
    assert goals.change(project, "set", id="travel", value=500)["lock"]["changed"] == ["travel"]


def test_the_goal_keeps_the_rest_of_the_file(project):
    before = (project / "system.yaml").read_text()
    goals.change(project, "about", text='Moves a "2 kg" camera: quietly')
    after = (project / "system.yaml").read_text()
    assert goals.load(project)["about"] == 'Moves a "2 kg" camera: quietly'
    assert [l for l in before.splitlines() if "description:" not in l] == [l for l in after.splitlines() if "description:" not in l]


def test_requirements_in_words_and_undecided_ones(project):
    goals.change(project, "add", name="Material", target="ASA", check="Inspection")
    r = goals.change(project, "agree", id="material")["rows"][0]
    assert (r["target"], r["value"], r["check"], r["agreed"]) == ("ASA", None, "Inspection", True)
    goals.change(project, "lock")
    assert goals.change(project, "set", id="material", target="PETG", said=True)["lock"]["changed"] == ["material"]
    r = goals.change(project, "set", id="material", value=3, said=True)["rows"][0]
    assert (r["target"], r["value"]) == ("", 3)
    requirement_checks.write_table(project, requirement_checks.read_table("| ID | Requirement | Target | Status | Check |\n|-|-|-|-|-|\n| D9 | Remote ID | Built in or add-on | open | Decision |\n| D4 | Parts cost | 300 USD or less | fixed | Quotes |\n"))
    by = {r["id"]: r for r in goals.load(project)["rows"]}
    assert by["D4"]["value"] == 300 and by["D4"]["agreed"] and by["D9"]["open"] and not by["D9"]["agreed"]
    with pytest.raises(ValueError):
        goals.change(project, "agree", id="D9")
    assert goals.change(project, "set", id="D9", target="Built in", said=True)["rows"][-2]["agreed"]
    assert goals.main(["--project", str(project), "add", "Color", "is", "black"]) == 0
    assert goals.main(["--project", str(project), "add", "Mass", "<=", "heavy"]) == 2
    assert [r["id"] for r in blockouts.load(project)["rows"]] == ["material", "D4"]  # options are scored on numbers


def test_analysis_isnt_done_while_a_requirement_is_only_an_estimate(project):
    goals.change(project, "add", name="Travel", sign=">=", value=600, unit="mm", check="Tape measure", said=True)
    step = lambda: next(f for f in folders.load(project)["folders"] if f["id"] == "analysis")["steps"][-1]
    assert step()["left"] == "1 not checked"
    requirement_checks.record(project, "travel", how="cad", result=620, says="Rail length")
    assert step()["left"] == "1 only on paper"
    requirement_checks.record(project, "travel", how="measurement", result=615, says="Tape measure", final=True)
    assert step()["ok"]


def test_questions(project):
    goals.change(project, "ask", ask="Vertical?", why="It needs a brake", options=["No", "Yes"])
    assert goals.load(project)["questions"][0]["options"] == ["No", "Yes"]
    assert goals.change(project, "answer", id="q1", text="No")["questions"][0]["answer"] == "No"


def _two(project):
    goals.change(project, "add", name="Noise", sign="<=", value=30, unit="dB", said=True)
    for i, n in (("belt", 26), ("screw", 41)):
        p = blockouts.new(project, i, i.capitalize())
        p.write_text(p.read_text().replace("noise: unknown", f"noise: {n}").replace(f"model: blockouts/{i}.sc\n", ""))


def test_blockouts_are_scored(project):
    _two(project)
    by = {o["id"]: o for o in blockouts.load(project)["options"]}
    assert by["belt"]["scores"]["noise"]["ok"] and by["screw"]["scores"]["noise"]["ok"] is False
    p = project / "blockouts/belt.yaml"
    p.write_text(p.read_text().replace("noise: 26", "noise: unknown\n  colour: 3"))
    belt = next(o for o in blockouts.load(project)["options"] if o["id"] == "belt")
    assert belt["scores"]["noise"] == {"value": None, "how": "", "ok": None}
    assert "colour isn't a requirement" in belt["problems"][0]


def test_picking_reopens_the_one_before_and_keeps_comments(project):
    _two(project)
    p = project / "blockouts/belt.yaml"
    p.write_text("# mine\n" + p.read_text())
    blockouts.decide(project, "screw", "picked", "Stiff")
    d = blockouts.decide(project, "belt", "picked", 'Quiet: "best"')
    assert [(o["id"], o["state"]) for o in d["options"]] == [("belt", "picked"), ("screw", "open")]
    assert d["options"][0]["because"] == 'Quiet: "best"'
    assert p.read_text().startswith("# mine\n")
    f = next(x for x in folders.load(project)["folders"] if x["id"] == "blockout")
    assert f["done"]
    with pytest.raises(ValueError):
        blockouts.decide(project, "../system", "picked")


def test_shapes_become_cad_steps():
    c = blockouts.commands([{"name": "Rail", "box": [700, 20, 20]}, {"name": "Motor", "cylinder": [42, 40], "at": [1, 2, 3], "axis": "x"}])
    assert c[0]["params"]["length"] == 700 and c[1]["params"]["axis"] == "X"
    for bad in ([], [{"name": "A", "box": [1, 2]}], [{"name": "A", "box": [1, 2, -3]}], [{"name": "A", "box": [1, 1, 1]}] * 2, ["x"]):
        with pytest.raises(ValueError):
            blockouts.commands(bad)


def _view(project, vid, **k):
    p = project / "views" / f"{vid}.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(yaml.safe_dump({"title": vid, "kind": "diagram", "nodes": [{"id": "a", "label": "A"}], **k}))


def _where(project):
    return {t: f["id"] for f in folders.load(project)["folders"] for t in f["tabs"]}


def test_views_land_in_a_folder(project):
    _view(project, "fluid")
    _view(project, "stress", folder="analysis")
    _view(project, "old", group="Electrical")
    _view(project, "mine", group="Test rig")
    w = _where(project)
    assert (w["view:fluid"], w["view:stress"], w["view:old"], w["view:mine"]) == ("design", "analysis", "design", "test-rig")


def test_people_and_agents_change_the_same_file(project):
    _view(project, "grip")
    folders.change(project, "new", name="Gripper", text="Everything about the gripper")
    folders.change(project, "move", id="gripper", tab="view:grip")
    folders.change(project, "rename", id="blockout", name="Options")
    folders.change(project, "color", id="gripper", color="teal")
    d = folders.change(project, "shift", id="gripper", way="left")
    assert _ids(d) == ["requirements", "blockout", "design", "analysis", "gripper", "build"]
    g = d["folders"][4]
    assert (g["color"], g["tabs"], g["for"]) == ("teal", ["view:grip"], "Everything about the gripper")
    assert d["folders"][1]["name"] == "Options" and d["folders"][1]["steps"]
    for op, a in (("remove", {"id": "gripper"}), ("remove", {"id": "design"}), ("move", {"id": "design", "tab": "view:none"}), ("new", {"name": "options"}), ("color", {"id": "design", "color": "red"})):
        with pytest.raises(ValueError):
            folders.change(project, op, **a)
    folders.change(project, "move", id="design", tab="view:grip")
    assert "gripper" not in _ids(folders.change(project, "remove", id="gripper"))


def test_no_tab_is_ever_lost(project):
    (project / folders.FILE).write_text("- {id: build, tabs: [checks]}\n- nonsense\n- {id: mine, color: plaid}\n")
    w = _where(project)
    assert w["checks"] == "build" and set(folders.BUILT_IN) <= set(w)
    (project / folders.FILE).write_text("{broken")
    assert set(folders.BUILT_IN) <= set(_where(project))


def test_the_guide_matches_the_code():
    assert (Path(folders.__file__).parents[1] / "docs/FOLDERS.md").read_text(encoding="utf-8") == folders.guide()
