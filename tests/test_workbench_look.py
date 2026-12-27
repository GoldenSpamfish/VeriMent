"""The workbench's shared look: one set of colors, readable names, and report pictures that load."""

import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from env_core.workbench_server import _html_with_pictures

CORE = Path(__file__).resolve().parents[1] / "env_core"
PANELS = ("modes.js", "views.js", "method.js", "comments.js", "dimensions.js", "motion.js", "inspect.js", "build3d.js", "art.js", "plan.js", "bugs.js")


def _css(name: str) -> str:
    return re.search(r"const CSS = `(.*?)`;", (CORE / "assets" / name).read_text(encoding="utf-8"), re.S)[1]


@pytest.mark.parametrize("name", PANELS)
def test_panels_use_only_colors_the_page_defines(name: str) -> None:
    tokens = set(re.findall(r"(--[a-z0-9]+):light-dark\(", (CORE / "workbench.html").read_text(encoding="utf-8")))
    assert {"--ink", "--panel", "--accent"} <= tokens
    assert set(re.findall(r"var\((--[a-z0-9]+)\)", _css(name))) - {"--i", "--e", "--s", "--fc"} <= tokens  # icons, a label size, and the folder's color
    # a fixed grey would vanish in one of the two themes; white is fine on a colored pin
    assert not re.findall(r"(?<![\w-])color:#([4-9a-e])\1\1\b|(?<![\w-])color:#([4-9a-e][0-9a-f])\2\2|background:#([12][0-9a-f])\3\3", _css(name))


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_names_and_pins_read_plainly() -> None:
    js = """global.window={};require(process.argv[1]);const m=window.__VERIMENT_MODES__;
    console.log(JSON.stringify([m.nice('Q1_Ref_MGN9C_LowerY','Q1_'),m.nice('Q1_LGantry_Box_PACF','Q1_'),m.nice('Frame',''),m.nice('Q1_','Q1_'),
    m.pinRows('P1=+48V ORG, P3+P4=+24V RED (twin)'),m.pinRows('P1->A; see drawing'),m.pinRows('')]))"""
    out = subprocess.run(["node", "-e", js, str(CORE / "assets" / "modes.js")], capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    a, b, c, d, pins, loose, none = json.loads(out.stdout)
    assert (a, b, c, d) == ("MGN9C lower Y", "L gantry box PACF", "Frame", "Q1_")
    assert [(p["pin"], bool(p["color"])) for p in pins] == [("P1", True), ("P3+P4", True)]
    assert loose is None and none is None


def test_report_pictures_come_with_the_page(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "reports" / "assets").mkdir(parents=True)
    (root / "reports" / "assets" / "a b.png").write_bytes(b"PIC")
    (tmp_path / "secret.png").write_bytes(b"NO")
    page = root / "reports" / "r.html"
    page.write_text('<img class="x" src="assets/a%20b.png"><img src="../../secret.png"><img src="https://x.test/c.png"><img src="/etc/d.png"><img src="gone.png">', encoding="utf-8")
    out = _html_with_pictures(page, root).decode()
    assert '<img class="x" src="data:image/png;base64,UElD">' in out
    for same in ("../../secret.png", "https://x.test/c.png", "/etc/d.png", "gone.png"):
        assert f'src="{same}"' in out
    page.write_text("<p>No pictures</p>", encoding="utf-8")
    assert _html_with_pictures(page, root) is None


def test_the_loading_cover_goes_away_for_a_model_that_is_already_up():
    """Going back to a loaded model skips the load, so it has to take the cover away itself."""
    page = (CORE / "workbench.html").read_text(encoding="utf-8")
    assert "MD&&MD.there();return qaR();" in page
    assert "if(s3Id&&!vpB)MD.drawn();" in page  # it can finish loading before the rest of the workbench is ready
    assert "there: () => { loadNote.hidden = true; }" in (CORE / "assets" / "modes.js").read_text(encoding="utf-8")
