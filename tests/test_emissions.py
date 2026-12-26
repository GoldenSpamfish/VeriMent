"""The noise estimate: against numbers worked out another way, and the page against the solver."""

import json
import math
from pathlib import Path
import shutil
import subprocess

import pytest

from solvers import emissions as e

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("shape, face", [(1, 1.120), (1.5, 0.928), (2, 0.827), (3, 0.718), (4, 0.658)])
def test_share_against_a_charged_plate_solved_numerically(shape, face):
    """`face` is field x width / volt at the middle of a flat board alone in space, from a method of moments solution."""
    got = e.reach(1.0, 1e-3, 0.065 * shape, 0.065) / 1e-3 * 0.065
    assert face < got < face * 1.12  # a little high, as an upper bound should be


def test_pieces():
    assert e.field(1, 100e6, 3, 2) == pytest.approx(0.367, abs=0.001)  # the paper's 0.365 per volt at 3 m
    assert e.trace_cap(1.0, 0.001) == pytest.approx(e.EPS0 / 0.001, rel=0.05)  # wide and low is a parallel plate
    assert e.board_cap(math.pi) == pytest.approx(8 * e.EPS0)
    # A square wave's third harmonic is 4 A / (3 pi) over two for a swing of A
    assert e.harmonic(1, 1e6, 0.5, 1e-12, 3e6) == pytest.approx(2 / (3 * math.pi))
    for f, uv in ((50, 100), (100, 150), (500, 200), (980, 500)):  # 47 CFR 15.109(a)
        assert next(v for _a, b, v in e.LIMITS["fcc"][2] if f <= b) == pytest.approx(20 * math.log10(uv), abs=0.05)


SRC = {"id": "a", "volts": 24.0, "mhz": 0.5, "duty": 0.2, "rise_ns": 10.0, "amps": 4.0, "direct": False, "load_f": 2e-11, "share": 2e-3, "l_ret": 5e-11, "loop_m2": 8e-6}


def test_changes_go_the_right_way():
    at = lambda **k: e.level({**SRC, **k}, 100e6, 3, 1.5)  # noqa: E731
    assert at(rise_ns=20) < at() < at(volts=48)
    assert e.level(SRC, 50e6, 10, 1.5) == pytest.approx(e.level(SRC, 50e6, 3, 1.5) - 20 * math.log10(10 / 3), abs=0.01)
    assert e.level(SRC, 30e6, 3, 0.2) < e.level(SRC, 30e6, 3, 3)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_page_does_the_same_sums():
    page = (ROOT / "env_core" / "assets" / "emissions.html").read_text()
    code = page[page.index("const harmonic") : page.index("const limAt")]
    clock = {**SRC, "amps": 0, "mhz": 5}
    cases = [(s, f * 1e6, r, c, b) for s in (SRC, clock, {**SRC, "direct": True}) for f in (30, 90, 400, 1000) for r, c, b in ((3, 1.5, 0), (10, 0.3, 4e-12))]
    js = f"const PI=Math.PI,C0=299792458;{code};console.log(JSON.stringify({json.dumps(cases)}.map(([s,f,r,c,b])=>level(s,f,r,c,b,s.rise_ns,0))))"
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == pytest.approx([e.level(*c) for c in cases], abs=1e-6)
