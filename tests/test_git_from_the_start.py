"""A project is in Git from the first moment Veriment sees it, once, and in the right place."""
import json
import os
from pathlib import Path
import subprocess
import time
import zipfile

import pytest

from env_core import agent_hooks, project_git as pg, snapshot
from env_core.cli import cmd_init, cmd_reqs
from env_core.live_viewer import register_project

YAML = "project:\n  id: {0}\n  name: {0}\n  domain: general\n"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Git for real, but with a home of its own, so no test touches this computer's settings."""
    monkeypatch.delenv("VERIMENT_NO_GIT")
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("VERIMENT_HOME", str(h / "v"))
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _make(p: Path) -> Path:
    p.mkdir(parents=True)
    (p / "system.yaml").write_text(YAML.format(p.name))
    return p


def git(p: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(p), *a], capture_output=True, text=True, check=True).stdout.strip()


def test_the_first_command_starts_it_and_the_second_does_nothing(tmp_path):
    p = _make(tmp_path / "rover")
    (p / ".env").write_text("KEY=1")
    register_project(p)
    assert git(p, "log", "--format=%s") == "Start the project" and git(p, "status", "--porcelain") == ""
    files = git(p, "ls-files").splitlines()
    assert "system.yaml" in files and ".env" not in files and git(p, "remote") == ""
    register_project(p)
    assert git(p, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.parametrize("how", ["requirements", "hook", "init"])
def test_every_way_in(tmp_path, how):
    p = tmp_path / "arm"
    if how != "init":
        _make(p)
    if how == "requirements":
        (tmp_path / "r.csv").write_text("ID,Requirement,Target,Status,Check\nR1,Mass,900 g or less,Fixed,Scale\n")
        cmd_reqs([str(p), "--import", str(tmp_path / "r.csv")])
    elif how == "hook":
        assert "now in Git" in json.dumps(agent_hooks.run_hook_event("SessionStart", "claude", {"cwd": str(p), "session_id": "a"}))
        for _ in range(100):  # saved in the background
            if not (p / ".git" / pg.PENDING).exists():
                break
            time.sleep(0.2)
    else:
        cmd_init([str(p)])
    assert git(p, "log", "--format=%s") == "Start the project"


def test_projects_that_share_interfaces_share_a_repository(tmp_path):
    f = tmp_path / "factory"
    a, b = _make(f / "drone"), _make(f / "cell")
    (f / "interfaces.yaml").write_text("version: 1\n")
    (f / "shared.py").write_text("x = 1\n")
    register_project(a)
    register_project(b)
    assert pg.repo_of(a) == pg.repo_of(b) == f.resolve() and not (a / ".git").exists()
    assert {"drone/system.yaml", "cell/system.yaml", "shared.py"} <= set(git(f, "ls-files").splitlines())


def test_a_repository_around_it_is_used_unless_it_ignores_the_project(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path / "mono")], check=True)
    inside, ignored = _make(tmp_path / "mono" / "inside"), _make(tmp_path / "mono" / "ignored")
    (tmp_path / "mono" / ".gitignore").write_text("ignored/\n")
    assert not pg.start(inside)["started"] and not (inside / ".git").exists()
    assert pg.start(ignored)["started"] and (ignored / ".git").exists()


def test_no_git_is_remembered(tmp_path):
    p = tmp_path / "private"
    cmd_init([str(p), "--no-git"])
    register_project(p)
    assert not (p / ".git").exists()


def test_a_folder_that_is_no_project_is_left_alone(tmp_path):
    (tmp_path / "notes").mkdir()
    register_project(tmp_path / "notes")
    assert not list((tmp_path / "notes").iterdir())


def test_drawn_shapes_stay_out_of_the_first_version(tmp_path):
    p = _make(tmp_path / "part")
    with zipfile.ZipFile(p / "a.sc", "w") as z:
        z.writestr("document.json", "{}")
        z.writestr("cache/shape.bin", os.urandom(200_000))
    register_project(p)
    assert int(git(p, "cat-file", "-s", "HEAD:a.sc")) < 5_000 and (p / "a.sc").stat().st_size > 200_000
    assert git(p, "status", "--porcelain") == ""


def test_several_projects_in_one_page(tmp_path):
    a, b = _make(tmp_path / "f" / "drone"), _make(tmp_path / "f" / "cell")
    for p, title in ((a, "Loop"), (b, "Belt")):
        (p / "views").mkdir()
        (p / "views" / "v.yaml").write_text(f"title: {title}\nnodes: [{{id: a, label: A}}, {{id: b, label: B}}]\nlinks: [{{id: L, from: a, to: b}}]\n")
    out = tmp_path / "page"
    snapshot.export([a, b], out, lite=True, say=lambda *_: None)
    files = json.loads((out / "index.html").read_text(encoding="utf-8").split("const FILES=")[1].split(";const MODELS")[0])
    assert [p["id"] for p in json.loads((out / files["/api/projects"]).read_text())["projects"]] == ["drone", "cell"]
    for pid, title in (("drone", "Loop"), ("cell", "Belt")):
        assert json.loads((out / files[f"/api/project/{pid}/views"]).read_text())["views"][0]["title"] == title
    assert len(set(files.values())) == len(files)
    with pytest.raises(RuntimeError, match="twice"):
        snapshot.export([a, a], tmp_path / "page2", say=lambda *_: None)


def test_a_page_in_few_files(tmp_path):
    a = _make(tmp_path / "drone")
    r = snapshot.export(a, tmp_path / "page", lite=True, say=lambda *_: None, few=True)
    page = (tmp_path / "page" / "index.html").read_text(encoding="utf-8")
    files = json.loads(page.split("const FILES=")[1].split(";const MODELS")[0])
    small = json.loads((tmp_path / "page" / "data" / "small.json").read_text(encoding="utf-8"))
    assert r["files"] < 25 and all(n[1:] in small if n[0] == "#" else (tmp_path / "page" / n).is_file() for n in files.values())


def test_the_first_version_survives_a_hook_that_is_cut_off(tmp_path, monkeypatch):
    """Hooks get ten seconds and a big project needs more, so the first version is saved in a process of its own."""
    (tmp_path / "system.yaml").write_text("project: {id: t, name: T}\n")
    log = lambda: pg._git(tmp_path, "log", "--oneline")  # noqa: E731
    r = pg.start(tmp_path, later=True)
    assert r["started"]
    for _ in range(100):
        if log() and not (tmp_path / ".git" / pg.PENDING).exists():
            break
        time.sleep(0.2)
    assert "Start the project" in log()
    # Cut off halfway: the mark and Git's lock are still there, and nothing was saved
    other = tmp_path / "other"
    other.mkdir()
    (other / "system.yaml").write_text("project: {id: o, name: O}\n")
    pg.ensure_project_git(other)
    if not (other / ".git").exists():
        subprocess.run(["git", "init", "-q", str(other)], check=True)
    mark = other / ".git" / pg.PENDING
    mark.write_text("")
    (other / ".git" / "index.lock").write_text("")
    assert not pg.start(other)["started"] and mark.exists()  # it may still be running
    os.utime(mark, (time.time() - 4000,) * 2)
    pg.start(other)
    assert not mark.exists() and "Start the project" in pg._git(other, "log", "--oneline")
