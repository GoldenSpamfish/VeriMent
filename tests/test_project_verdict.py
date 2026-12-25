"""The project verdict must never say GO for work that nobody checked."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from env_core.coverage import evaluate_coverage
from env_core.registry import REGISTRY
from env_core.schema import DesignIR
from env_core.workbench_server import _parse_critic_ledger, _parse_grade_cards, project_verdict
from solvers.adversarial_critic_gate import classify_finding


def _verdict(root: Path, ledger=None, cards=None, coverage=None) -> str:
    dossier = root / "reports" / "env_dossier"
    dossier.mkdir(parents=True)
    for path, doc in (
        (root / "reports" / "adversarial_critic_ledger.json", ledger),
        (dossier / "grade_cards.json", cards),
        (dossier / "coverage_report.json", coverage),
    ):
        if doc is not None:
            path.write_text(json.dumps(doc), encoding="utf-8")
    return project_verdict(_parse_grade_cards(root), _parse_critic_ledger(root))


def _finding(severity: str, status: str) -> dict:
    return {"findings": [{"id": "C1", "severity": severity, "status": status}]}


PASSED = [{"check_id": "a", "status": "PASS"}]


@pytest.mark.parametrize(
    "ledger, cards, coverage, expected",
    [
        (None, None, None, "NOT_CHECKED"),
        ({"findings": []}, None, None, "NOT_CHECKED"),
        ({"summary": {"verdict": "GO"}, "findings": []}, None, None, "NOT_CHECKED"),
        (_finding("CRITICAL", "RESOLVED"), None, None, "NOT_CHECKED"),
        (None, [], {"verdict": "GO"}, "NOT_CHECKED"),
        (None, [{"check_id": "a", "status": "UNVERIFIED"}], {"verdict": "CONDITIONAL_GO"}, "NOT_CHECKED"),
        # One pass with no coverage report: nobody knows which required checks are missing
        (None, PASSED, None, "CONDITIONAL_GO"),
        (None, PASSED, {"verdict": "GO"}, "GO"),
        (None, [{"check_id": "a", "status": "FAIL"}], None, "NO_GO"),
        # The critic can block a pass, but can't create one
        (_finding("CRITICAL", "OPEN"), PASSED, {"verdict": "GO"}, "NO_GO"),
        (_finding("CRITICAL", "DEFERRED"), PASSED, {"verdict": "GO"}, "NO_GO"),
        ({**_finding("CRITICAL", "DEFERRED"), "verdict": "GO"}, None, None, "NO_GO"),
        ({"verdict": "NO-GO", "findings": []}, PASSED, {"verdict": "GO"}, "NO_GO"),
        (_finding("CRITICAL", "WAIVED_BY_HUMAN"), PASSED, {"verdict": "GO"}, "GO"),
    ],
)
def test_project_verdict(tmp_path: Path, ledger, cards, coverage, expected) -> None:
    assert _verdict(tmp_path, ledger, cards, coverage) == expected


@pytest.mark.parametrize("status", ["OPEN", "PARTIAL", "DEFERRED", "DISMISSED", "WONTFIX", "", None])
def test_only_resolved_or_human_waived_findings_are_closed(status) -> None:
    assert classify_finding({"severity": "CRITICAL", "status": status}) == ("CRITICAL", True)
    assert classify_finding({"severity": "CRITICAL", "status": "RESOLVED"}) == ("CRITICAL", False)
    assert classify_finding({"severity": "CRITICAL", "status": "WAIVED_BY_HUMAN"}) == ("CRITICAL", False)


def test_checklist_with_no_results_is_not_a_conditional_go() -> None:
    root = Path(__file__).resolve().parent.parent
    cov = evaluate_coverage(DesignIR.load(root / "examples" / "general_starter.yaml"), [], REGISTRY)
    assert cov.verdict == "NOT_CHECKED"
    assert cov.coverage_pct == 0.0
