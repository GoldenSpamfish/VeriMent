"""Loading bars: estimates come from what this computer did before, and a bar never claims to be done early."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from env_core import waits

JS = Path(waits.__file__).parent / "assets" / "wait.js"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path))


def test_an_estimate_learns_this_computers_speed() -> None:
    first = waits.guess("draw", 10_000_000, "a.sc")
    assert first and not first["sure"]
    waits.learn("draw", 10_000_000, "a.sc", 3 * first["s"])
    assert waits.guess("draw", 10_000_000, "a.sc") == {"s": pytest.approx(3 * first["s"], abs=0.1), "sure": True}
    other = waits.guess("draw", 20_000_000, "b.sc")
    assert other["s"] == pytest.approx(3 * (4 + 20_000_000 * waits.FIRST["draw"][1]), rel=0.01), "another file, at the speed seen here"
    assert waits.guess("something new") is None


def test_running_work_is_listed_and_an_error_teaches_nothing(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        with waits.on(tmp_path, "model", kind="draw", size=5, what="x") as w:
            w.at(3, 10, "3 of 10")
            row = waits.active(tmp_path)[0]
            assert row["key"] == "model" and row["share"] == 0.3 and row["expect_s"]
            raise RuntimeError
    assert waits.active(tmp_path) == [] and not waits.guess("draw", 5, "x")["sure"]


@pytest.mark.parametrize("s, text", [(2, "5 s"), (43, "45 s"), (70, "1 min"), (1500, "25 min"), (3600, "1 hour"), (5400, "1.5 hours")])
def test_words(s: float, text: str) -> None:
    assert waits.words(s) == text


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_the_bar_is_honest() -> None:
    code = """global.window={};global.document={querySelectorAll:()=>[],getElementById:()=>null};global.setInterval=()=>0;require(process.argv[1]);const l=window.VMWait.look;
    console.log(JSON.stringify([l({for_s:10,expect_s:100,sure:true}),l({for_s:10,expect_s:100,sure:false}),l({for_s:99,expect_s:100,sure:true}),l({for_s:400,expect_s:100,sure:true}),l({for_s:9,expect_s:null}),window.VMWait.words(5400),window.VMWait.words(3600)]))"""
    a, b, c, d, e, f, g = json.loads(subprocess.run(["node", "-e", code, str(JS)], capture_output=True, text=True, check=True).stdout)
    assert a["text"] == "About 2 min left" and b["text"] == "Usually about 2 min"
    assert a["full"] == pytest.approx(0.1) and c["full"] < 1 and d["full"] < 1
    assert d["text"].startswith("Longer than usual, 7 min") and e == {"full": None, "text": "10 s so far"} and (f, g) == ("1.5 hours", "1 hour")
