"""Reports about Veriment itself: what they hold, what they leave out, and the separate copy to fix one in."""

from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from env_core import bugs

REPO = Path(bugs.__file__).parents[1]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    return tmp_path


def test_private_things_are_taken_out():
    b = bugs.new("It broke on /home/sam/Acme Rover/cad/arm.sc", errors=[
        r"C:\Users\Sam\Acme\arm.sc not found", "GET http://127.0.0.1:8787/api/project/acme_rover/checks 500", "Acme Rover has no parts", "token ghp_abcdefghijklmnop1234"], names=["acme_rover", "Acme Rover"])
    t = bugs.text(b)
    for private in ("sam", "Users", "/home", "127.0.0.1", "acme_rover", "Acme Rover has", "ghp_"):
        assert private not in t, private
    assert "the project has no parts" in t and "arm.sc" in t


def test_reports_are_numbered_and_need_words():
    assert [bugs.new("a")["number"], bugs.new("b")["number"]] == [1, 2]
    assert [b["what"] for b in bugs.load_all()] == ["a", "b"]
    with pytest.raises(ValueError):
        bugs.new("  ")
    with pytest.raises(ValueError):
        bugs.load(9)


def test_the_link_fills_in_fields_the_form_has():
    q = parse_qs(urlparse(bugs.url(bugs.new("Mass is wrong & big\nmore", "2 kg, weighed", tab="checks"))).query)
    form = yaml.safe_load((REPO / ".github/ISSUE_TEMPLATE" / q["template"][0]).read_text(encoding="utf-8"))
    assert set(q) - {"template", "title"} <= {f.get("id") for f in form["body"]}
    assert q["title"] == ["Mass is wrong & big"] and q["right"] == ["2 kg, weighed"] and "Tab: checks" in q["details"][0]
    assert len(bugs.url(bugs.new("é" * 9000, "x" * 9000))) < 20000


def test_a_fix_starts_in_a_separate_copy(home, monkeypatch):
    git = lambda *a, cwd: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
    up, mine = home / "up", home / "mine"
    up.mkdir()
    git("init", "-q", "-b", "main", cwd=up)
    (up / "a.txt").write_text("old")
    git("add", ".", cwd=up), git("commit", "-qm", "one", cwd=up)
    git("clone", "-q", str(up), str(mine), cwd=home)
    (up / "a.txt").write_text("new")
    git("commit", "-qam", "two", cwd=up)
    (mine / "a.txt").write_text("in use")
    monkeypatch.setattr(bugs, "_git", lambda *a, cwd=mine: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True))
    n = bugs.new("The mass; is $(wrong)!")["number"]
    s = bugs.start(n, source=str(up), into=home / "fix")
    assert s["branch"] == f"fix/the-mass-is-wrong-{n}"
    assert (home / "fix/a.txt").read_text() == "new" and (mine / "a.txt").read_text() == "in use"
    assert git("branch", "--show-current", cwd=home / "fix") == s["branch"]
    assert bugs.start(n, source=str(up), into=home / "fix")["new"] == ""


def test_agents_are_told_the_rules():
    say = bugs.ask(bugs.new("Broken"))
    assert "env-bug start 1" in say and "Show me the fix before anything goes to GitHub" in say
    guide = (REPO / bugs.GUIDE).read_text(encoding="utf-8")
    assert "never merge" in guide and "clear yes" in guide
    for f in ("AGENTS.md", "CLAUDE.md", "plugin/rules/AGENTS.md"):
        assert "env-bug start N" in (REPO / f).read_text(encoding="utf-8")
