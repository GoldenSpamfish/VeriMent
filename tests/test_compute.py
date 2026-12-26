"""Before a simulation: does it fit, how long will it take, and where could a bigger one run."""

from __future__ import annotations

from pathlib import Path

import pytest

from env_core import compute, waits

SMALL = {"name": "this computer", "cores": 2, "memory_gb": 16, "gpu": ""}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path))
    monkeypatch.delenv("VERIMENT_RUN_ON", raising=False)


@pytest.mark.parametrize("nodes, seconds, gb", [(6309, 3.7, 0.19), (32742, 30.1, 1.11), (90195, 226.6, 4.46)])
def test_the_first_guess_matches_what_was_measured(nodes: int, seconds: float, gb: float) -> None:
    a = compute.advise("fea", nodes, SMALL)
    assert a["time_s"] == pytest.approx(seconds, rel=0.35) and a["memory_gb"] == pytest.approx(gb, rel=0.25, abs=0.1) and a["fits"]


def test_a_run_that_cant_fit_stops_before_it_starts_and_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compute, "where", lambda: SMALL)
    said = []
    with pytest.raises(compute.TooBig, match="coarser mesh.*docs/COMPUTE.md"):
        compute.before("fea", 900_000, said.append)
    assert "900,000 nodes" in said[0]
    monkeypatch.setenv("VERIMENT_TOO_BIG", "run")
    assert compute.before("fea", 900_000, said.append)["never"]
    assert compute.before("cfd", 400_000, said.append)["fits"]


def test_the_size_it_suggests_does_fit() -> None:
    for kind in compute.MEMORY:
        for gb in (8, 16, 64, 256):
            n = compute.largest(kind, gb)
            assert n > 0 and compute.advise(kind, n, {**SMALL, "memory_gb": gb})["fits"]


def test_it_learns_each_computer_by_itself() -> None:
    lab = {"name": "lab", "cores": 32, "memory_gb": 128, "gpu": ""}
    compute.after({"kind": "fea", "at": lab}, 90_000, 20)
    assert compute.advise("fea", 90_000, lab)["time_s"] == pytest.approx(20, rel=0.05)
    assert compute.advise("fea", 90_000, SMALL)["time_s"] > 100 and waits.guess("fea@lab")
