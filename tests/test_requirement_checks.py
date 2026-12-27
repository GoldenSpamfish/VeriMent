"""Requirements reach the Checks tab, and nothing counts as met until the named check was really done."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from env_core import requirement_checks as rc, workbench_modes as wm
from env_core.cli import cmd_reqs
from env_core.coverage import evaluate_coverage
from env_core.registry import REGISTRY
from env_core.reqs_studio import build_requirements_state, save_requirement_edits
from env_core.requirements_lock import write_requirements_lock
from env_core.schema import DesignIR, GradeCard, Status, Tier
from env_core.workbench_server import project_verdict

DOC = """# Drone requirements

Some words.

## Whole drone

| ID | Requirement | Target | Status | Check |
|---|---|---|---|---|
| D4 | Parts cost at 20 | $300 or less | Fixed | Quotes |
| D5 | Take-off mass | 950 g or less | Flexible | Scale |
| D6 | Hover time | 10 min or more | Flexible | Flight log |

## Frame

| ID | Requirement | Target | Status | Check |
|---|---|---|---|---|
| D10 | Material | ASA, "matt" | Fixed | Inspection |
| D25 | Remote ID | Built in, add-on, or not needed | Open | Decision |
"""


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    p = tmp_path / "drone"
    (p / "calc").mkdir(parents=True)
    (p / "calc" / "cost.py").write_text("print(250)\n")
    (p / "system.yaml").write_text("project:\n  id: drone\n  name: Drone\n  domain: general\nrequirements:\n  custom_requirements: []\n# a note to keep\n")
    (p / "doc.md").write_text(DOC, encoding="utf-8")
    assert cmd_reqs([str(p), "--import", str(p / "doc.md")]) == 0
    return p


def _by_id(root: Path) -> dict:
    return {x["id"]: x for x in wm.checks(root, [])["requirements"]["items"]}


def test_a_document_becomes_requirements(root: Path) -> None:
    got = _by_id(root)
    assert list(got) == ["D4", "D5", "D6", "D10", "D25"]
    assert (got["D4"]["target"], got["D6"]["target"], got["D10"]["target"]) == ("300 USD or less", "10 min or more", 'ASA, "matt"')
    assert (got["D5"]["status"], got["D5"]["group"], got["D10"]["group"]) == ("flexible", "Whole drone", "Frame")
    assert {x["state"] for x in got.values()} == {"not_checked", "open"} and rc.problems(root) == []
    assert "# a note to keep" in (root / "system.yaml").read_text()


def test_importing_again_replaces_by_id_and_keeps_the_rest(root: Path) -> None:
    (root / "b.csv").write_text("ID,Requirement,Target,Status,Check\nD4,Parts cost,$280 or less,Fixed,Quotes\nD9,Looks,Clean,Fixed,Your review\n")
    cmd_reqs([str(root), "--import", str(root / "b.csv")])
    got = _by_id(root)
    assert list(got) == ["D4", "D5", "D6", "D10", "D25", "D9"] and got["D4"]["target"] == "280 USD or less"


def test_an_estimate_is_never_met(root: Path) -> None:
    cost = str(root / "calc" / "cost.py")
    assert cmd_reqs([str(root), "--record", "d4", "--how", "calculation", "--result", "250", "--file", cost]) == 0
    assert (_by_id(root)["D4"]["state"], _by_id(root)["D4"]["result"]) == ("paper", "250 USD")
    rc.record(root, "D4", how="quote", result=260, says="Quotes from all shops", final=True)
    rc.record(root, "D4", how="calculation", result=999, files=[cost])  # a later estimate doesn't undo the real check
    assert _by_id(root)["D4"]["state"] == "met" and _by_id(root)["D4"]["result"] == "260 USD"


def test_the_limit_decides_not_the_person_recording(root: Path) -> None:
    (root / rc.FILE).write_text(yaml.safe_dump({"evidence": [{"id": "D4", "how": "quote", "result": 320, "met": True, "says": "fine", "final": True}, {"id": "D5", "how": "test", "met": True, "says": "light", "final": True}]}))
    got = _by_id(root)
    assert got["D4"]["state"] == "failed" and got["D5"]["state"] == "not_checked" and got["D5"]["why"]


def test_results_go_old_when_their_file_changes(root: Path) -> None:
    rc.record(root, "D4", how="quote", result=250, files=["calc/cost.py"], final=True)
    assert _by_id(root)["D4"]["outdated"] == []
    (root / "calc" / "cost.py").write_text("print(251.5)\n")
    assert _by_id(root)["D4"]["outdated"] == ["calc/cost.py"]


@pytest.mark.parametrize("args, says", [
    ({"rid": "D99", "how": "test", "met": True, "says": "x"}, "No requirement"),
    ({"rid": "D4", "how": "test", "met": True, "says": "x"}, "number"),
    ({"rid": "D10", "how": "test", "result": 3, "says": "x"}, "words"),
    ({"rid": "D4", "how": "guess", "result": 3, "says": "x"}, "how must be"),
    ({"rid": "D4", "how": "test", "result": 3}, "Give the file"),
    ({"rid": "D4", "how": "test", "result": 3, "files": ["gone.py"]}, "isn't there"),
])
def test_results_nobody_could_judge_are_refused(root: Path, args: dict, says: str) -> None:
    with pytest.raises(ValueError, match=says):
        rc.record(root, args.pop("rid"), **args)


def test_a_veriment_check_settles_a_requirement_that_names_it(root: Path) -> None:
    t = (root / "system.yaml").read_text().replace("      check: \"Inspection\"\n", "      check: \"Inspection\"\n      by_check: mech.walls\n")
    (root / "system.yaml").write_text(t)
    d = root / "reports" / "env_dossier"
    d.mkdir(parents=True)
    for status, state in (("PASS", "met"), ("FAIL", "failed"), ("UNVERIFIED", "not_checked")):
        (d / "grade_cards.json").write_text(json.dumps([{"check_id": "mech.walls", "status": status, "summary": "s"}]))
        assert _by_id(root)["D10"]["state"] == state


def test_the_editor_keeps_fields_it_does_not_know(root: Path) -> None:
    st = build_requirements_state(root / "system.yaml")["custom_requirements"]
    assert [r["goal"] for r in st][:1] == ["300 USD or less"] and st[3]["value"] is None
    save_requirement_edits(root / "system.yaml", scalar_updates={}, custom_requirements=[{"id": r["id"], "name": r["name"], "group": r["group"]} for r in st])
    got = _by_id(root)
    assert (got["D4"]["target"], got["D4"]["check"], got["D10"]["target"], got["D25"]["state"]) == ("300 USD or less", "Quotes", 'ASA, "matt"', "open")


@pytest.mark.parametrize("old, new", [('ASA, \\"matt\\"', "PLA"), ("status: fixed", "status: flexible"), ("value: 300", "value: 400")])
def test_locked_requirements_cannot_move_quietly(root: Path, old: str, new: str) -> None:
    mp = root / "system.yaml"
    write_requirements_lock(DesignIR.load(mp))
    assert build_requirements_state(mp)["integrity"]["status"] != "FAIL"
    assert old in mp.read_text()
    mp.write_text(mp.read_text().replace(old, new, 1))
    assert build_requirements_state(mp)["integrity"]["status"] == "FAIL"


def test_no_requirements_is_said_out_loud(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    (tmp_path / "system.yaml").write_text("project:\n  id: x\n  name: X\n  domain: general\n")
    assert rc.problems(tmp_path) == [rc.NONE_WRITTEN]
    assert cmd_reqs([str(tmp_path), "--check"]) == 1 and rc.NONE_WRITTEN in capsys.readouterr().out


def _verdict(root: Path, *cards: GradeCard) -> str:
    return evaluate_coverage(DesignIR.load(root / "system.yaml"), list(cards), REGISTRY).verdict


def _card(check_id: str) -> GradeCard:
    return GradeCard(check_id=check_id, title=check_id, discipline="software", tier=Tier.T0_ANALYTICAL, status=Status.PASS, summary="", solver="t")


def test_the_verdict_needs_the_design_and_its_requirements(root: Path) -> None:
    lock, wall = _card("sys.requirements_integrity"), _card("mech.walls")
    assert _verdict(root, lock) == "NOT_CHECKED"  # an intact lock file says nothing about the hardware
    assert _verdict(root, lock, wall) == "CONDITIONAL_GO"  # nobody has compared it with what was asked for
    rc.record(root, "D4", how="calculation", result=400, files=["calc/cost.py"])
    assert _verdict(root, lock, wall) == "NO_GO"
    assert project_verdict({"verdict": "GO", "counts": {"PASS": 3}}, {}, missed=1) == "NO_GO"


def test_every_agent_is_told(root: Path) -> None:
    """The workflow has to be in each file an agent may read, whoever makes the agent."""
    repo = Path(rc.__file__).resolve().parent.parent
    for f in ("AGENTS.md", "CLAUDE.md", "WORKFLOW.md", "plugin/rules/AGENTS.md", "plugin/skills/veriment-design-playbook/SKILL.md"):
        t = (repo / f).read_text(encoding="utf-8")
        assert "--import" in t and "--record" in t and "--check" in t, f
    from env_core.agent_hooks import run_hook_event

    said = json.dumps(run_hook_event("SessionStart", "claude", {"cwd": str(root), "session_id": "a"}))
    assert "0 of 5 requirements met" in said and "env-reqs . --check" in said
