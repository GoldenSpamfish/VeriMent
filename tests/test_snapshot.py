"""The copy without a server: complete, and free of this computer's folder names."""
import json
import subprocess

import pytest

from env_core import snapshot


def test_folder_names_are_cut_to_the_last_part(tmp_path):
    t = snapshot._clean(json.dumps({"a": f"{tmp_path}/cad/x.sc", "b": "C:\\Users\\Someone\\Engineering\\m.sc", "c": "/home/someone/deep/n.sc"}), tmp_path)
    assert "someone" not in t.lower().replace("deep", "") and "x.sc" in t and "m.sc" in t and "n.sc" in t
    assert not snapshot.LEAK.search(t)


def test_a_small_project_becomes_a_page(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    p = tmp_path / "Tiny"
    p.mkdir()
    (p / "system.yaml").write_text("project: {id: tiny, name: Tiny}\n")
    (p / "views").mkdir()
    (p / "views" / "loop.yaml").write_text("title: Loop\nnodes: [{id: a, label: A}, {id: b, label: B}]\nlinks: [{id: L, from: a, to: b}]\n")
    subprocess.run(["git", "init", "-q", str(p)], check=True)
    r = snapshot.export(p, tmp_path / "page", lite=True, say=lambda *_: None)
    page = (tmp_path / "page" / "index.html").read_text(encoding="utf-8")
    files = json.loads(page.split("const FILES=")[1].split(";const MODELS")[0])
    assert r["files"] > 15 and all((tmp_path / "page" / f).is_file() for f in files.values())
    views = json.loads((tmp_path / "page" / files["/api/project/tiny/views"]).read_text(encoding="utf-8"))
    assert views["views"][0]["title"] == "Loop"
    assert str(tmp_path) not in "".join((tmp_path / "page" / f).read_text(encoding="utf-8") for f in files.values())
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "keep.txt").write_text("x")
    with pytest.raises(FileExistsError):
        snapshot.export(p, tmp_path / "mine", lite=True, say=lambda *_: None)


def test_a_copy_to_try_can_be_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    from env_core.project_git import bootstrap_new_project

    bootstrap_new_project(tmp_path / "p", name="Slider", init_git=False)
    snapshot.export(tmp_path / "p", tmp_path / "page", lite=True, tryout=True, say=lambda *_: None)
    page = (tmp_path / "page/index.html").read_text(encoding="utf-8")
    assert (tmp_path / "page/assets/tryout.js").is_file() and page.index("assets/tryout.js") < page.index("__VERIMENT_SNAPSHOT__")
    snapshot.export(tmp_path / "p", tmp_path / "plain", lite=True, say=lambda *_: None)
    assert "assets/tryout.js" not in (tmp_path / "plain/index.html").read_text(encoding="utf-8")


def test_a_project_that_did_not_change_is_not_worked_out_again(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    ps = []
    for n in ("one", "two"):
        p = tmp_path / n
        (p / "views").mkdir(parents=True)
        (p / "system.yaml").write_text(f"project: {{id: {n}, name: {n}}}\n")
        (p / "views" / "loop.yaml").write_text(f"title: Loop {n}\nnodes: [{{id: a, label: A}}]\nlinks: []\n")
        ps.append(p)
    worked, real = [], snapshot._one
    monkeypatch.setattr(snapshot, "_one", lambda ask, project, *a, **k: worked.append(project.name) or real(ask, project, *a, **k))

    def page(**k):
        worked.clear()
        snapshot.export(ps, tmp_path / "page", lite=True, say=lambda *_: None, **k)
        t = (tmp_path / "page" / "index.html").read_text(encoding="utf-8")
        files = json.loads(t.split("const FILES=")[1].split(";const MODELS")[0])
        assert all((tmp_path / "page" / f).is_file() for f in files.values())
        return {n: json.loads((tmp_path / "page" / files[f"/api/project/{n}/views"]).read_text(encoding="utf-8"))["views"][0]["title"] for n in ("one", "two")}

    first = page()
    assert sorted(worked) == ["one", "two"]
    page()  # opening a new project may still write files of its own the first time
    assert page() == first == {"one": "Loop one", "two": "Loop two"} and worked == []
    (ps[1] / "views" / "loop.yaml").write_text("title: Another loop\nnodes: [{id: a, label: A}]\nlinks: []\n")
    assert page() == {"one": "Loop one", "two": "Another loop"} and worked == ["two"]
    page(fresh=True)
    assert sorted(worked) == ["one", "two"]
