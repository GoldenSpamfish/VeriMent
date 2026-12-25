"""Two copies of one project share it through a Git remote: check-outs, updates and check-ins never lose anyone's work."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import zipfile

import pytest

from env_core import part_edit, sync
from env_core.live_viewer import register_project, resolve_project_live_dir
from env_core.workbench_server import start_workbench_server

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git is not installed")
EYE = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
ASM, BASE, LID = "cad/asm.sc", "cad/parts/base.sc", "cad/parts/lid.sc"


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("document.json", json.dumps(doc))


def _doc(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("document.json"))


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(root: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """(first copy, second copy, remote). The project sits in a subfolder of its repository."""
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(k, str(tmp_path / "none"))
    remote = tmp_path / "shared copy.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    a = tmp_path / "ann"
    git(tmp_path, "clone", "-q", str(remote), str(a))
    git(a, "checkout", "-q", "-B", "main")
    root = a / "robot é"
    for p in (BASE, LID):
        _write(root / p, {"features": [], "params": [{"name": "d1", "expr": "8 mm"}]})
    _write(root / ASM, {
        "features": [{"id": i, "type": "import", "component": i, "body_names": [f"P{i}"], "components": [{"bodies": [0], "transform": EYE}]} for i in (1, 2)],
        "links": {"1": {"feature": 1, "path": "parts/base.sc", "source_names": ["Base"]}, "2": {"feature": 2, "path": "parts/lid.sc", "source_names": ["Lid"]}},
        "occurrences": [{"component": i, "parent": 0, "transform": EYE} for i in (1, 2)],
        "has": {"1": _hash(root / BASE), "2": _hash(root / LID)}, "note": "",
    })
    (root / "system.yaml").write_text("project:\n  name: demo\nmechanical:\n  assembly_sc: cad/asm.sc\n", encoding="utf-8")
    (root / ".gitignore").write_text(".sc_backups/\nout/\n", encoding="utf-8")
    b = tmp_path / "ben"
    for r, who in ((a, "Ann"), (b, "Ben")):
        if r is b:
            git(a, "add", "-A")
            git(a, "commit", "-qm", "Start")
            git(a, "push", "-q", "origin", "main")
            git(tmp_path, "clone", "-q", str(remote), str(b))
        git(r, "config", "user.name", who)
        git(r, "config", "user.email", f"{who}@example.com")

    def run(sc_in, sc_out, command, params):
        doc = _doc(sc_in)
        if command == "parameters.change":
            for p in doc["params"]:
                p["expr"] = params["changes"].get(p["name"], p["expr"])
        else:
            for i in params["components"]:
                doc["has"][str(i)] = _hash(sc_in.parent / doc["links"][str(i)]["path"])
        _write(sc_out, doc)
        return {}

    def changed(asm):
        doc = _doc(asm)
        return [int(i) for i, link in doc["links"].items() if doc["has"][i] != _hash(asm.parent / link["path"])]

    monkeypatch.setattr(part_edit, "_run", run)
    monkeypatch.setattr(part_edit, "changed_links", changed)
    monkeypatch.setattr(sync, "CHECK_EVERY_S", 0)
    sync._seen.clear()
    return a / "robot é", b / "robot é", remote


@pytest.fixture(autouse=True)
def _identity(monkeypatch: pytest.MonkeyPatch):
    for k, v in (("GIT_AUTHOR_NAME", "Ann"), ("GIT_AUTHOR_EMAIL", "a@example.com"), ("GIT_COMMITTER_NAME", "Ann"), ("GIT_COMMITTER_EMAIL", "a@example.com")):
        monkeypatch.setenv(k, v)


def _live(root: Path) -> Path:
    return Path(resolve_project_live_dir(root))


def _edit(root: Path, part: str, value: str) -> dict:
    p = root / part
    return part_edit.apply(root, _live(root), {
        "blockers": [], "warnings": [], "script": "", "scenes": [], "part_file": part, "part_sha": part_edit._sha(p),
        "changes": [{"param": "d1", "old": _doc(p)["params"][0]["expr"], "new": value}],
    })


def _size(root: Path, part: str) -> str:
    return _doc(root / part)["params"][0]["expr"]


def _current(root: Path) -> bool:
    """The assembly holds both parts as they are now."""
    return _doc(root / ASM)["has"] == {"1": _hash(root / BASE), "2": _hash(root / LID)}


def _state(root: Path) -> dict:
    sync.refresh(sync.Repo(root))
    return sync.state(root, _live(root), ask=False)


def test_two_people_change_different_parts_of_one_assembly(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE, "Bearing fit")
    sync.check_out(ben, LID)
    seen = {x["path"]: x for x in _state(ben)["locks"]}
    assert seen[BASE]["who"] == "Ann" and not seen[BASE]["mine"] and seen[BASE]["note"] == "Bearing fit" and seen[LID]["mine"]
    _edit(ann, BASE, "9 mm")
    _edit(ben, LID, "5 mm")
    assert sorted(sync.check_in(ann, _live(ann), [BASE])["files"]) == [ASM, BASE]
    s = _state(ben)
    assert sorted(s["update"]["files"]) == [ASM, BASE] and not s["update"]["blocked"] and [x["path"] for x in s["locks"]] == [LID]
    got = sync.get_update(ben, _live(ben))
    assert not got["warnings"] and _size(ben, BASE) == "9 mm" and _size(ben, LID) == "5 mm" and _current(ben)
    assert sorted(sync.check_in(ben, _live(ben), [LID])["files"]) == [ASM, LID]
    sync.get_update(ann, _live(ann))
    assert _size(ann, LID) == "5 mm" and _current(ann)
    for r in (ann, ben):
        assert git(r, "status", "--porcelain") == "" and _state(r)["locks"] == [] and not _state(r)["update"]["files"]
    assert git(ann, "log", "-1", "--format=%s") == "lid: d1 8 mm to 5 mm"


def test_check_in_gets_the_update_first(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE)
    sync.check_out(ben, LID)
    _edit(ann, BASE, "9 mm")
    _edit(ben, LID, "5 mm")
    sync.check_in(ann, _live(ann), [BASE])
    sync.check_in(ben, _live(ben), [LID], "Thinner lid")
    assert _size(ben, BASE) == "9 mm" and _current(ben) and git(ben, "log", "-1", "--format=%s") == "Thinner lid"


def test_a_part_can_be_taken_only_once(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE)
    with pytest.raises(sync.SyncError, match="Ann on .* has base.sc checked out"):
        sync.check_out(ben, BASE)
    with pytest.raises(sync.SyncError, match="has base.sc checked out"):
        _edit(ben, BASE, "9 mm")
    with pytest.raises(sync.SyncError, match="not this copy"):
        sync.release(ben, BASE)
    sync.check_out(ann, BASE)  # again is fine
    assert sync.release(ann, BASE) == {"path": BASE, "changed": False}
    sync.check_out(ben, BASE)


def test_both_reach_for_it_at_the_same_moment(shared) -> None:
    ann, ben, _ = shared
    won, lost, gate = [], [], threading.Barrier(2)

    def go(root: Path) -> None:
        gate.wait()
        try:
            sync.check_out(root, BASE)
            won.append(root)
        except sync.SyncError as exc:
            lost.append(str(exc))

    ts = [threading.Thread(target=go, args=(r,)) for r in (ann, ben)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(won) == 1 and len(lost) == 1 and "checked out" in lost[0]
    assert [x["mine"] for x in _state(won[0])["locks"]] == [True]


def test_different_parts_at_the_same_moment_both_succeed(shared) -> None:
    ann, ben, _ = shared
    errors = []

    def go(root: Path, part: str) -> None:
        try:
            sync.check_out(root, part)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=go, args=x) for x in ((ann, BASE), (ben, LID))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(_state(ann)["locks"]) == 2


def test_taking_over_stops_the_first_person_from_sending(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_out(ben, BASE, take_over=True)
    with pytest.raises(sync.SyncError, match="so yours can't be sent"):
        sync.check_in(ann, _live(ann), [BASE])
    assert _size(ann, BASE) == "9 mm"
    assert "Take over robot é/cad/parts/base.sc from Ann" in git(ben, "log", "-1", "--format=%s", sync.REF)


def test_an_old_version_cannot_be_checked_out(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    with pytest.raises(sync.SyncError, match="Get the update first"):
        sync.check_out(ben, BASE)


def test_same_part_changed_twice_stops_and_loses_nothing(shared) -> None:
    ann, ben, _ = shared
    _edit(ben, BASE, "5 mm")  # without checking it out
    assert _state(ben)["loose"] == [BASE]
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    assert _state(ben)["update"]["blocked"] == [BASE]
    before = {p: (ben / p).read_bytes() for p in (ASM, BASE, LID)}
    with pytest.raises(sync.SyncError, match="Changed both here and by someone else"):
        sync.get_update(ben, _live(ben))
    assert before == {p: (ben / p).read_bytes() for p in before}


def test_real_changes_to_an_assembly_are_never_replaced(shared) -> None:
    ann, ben, _ = shared
    _edit(ben, LID, "5 mm")
    d = _doc(ben / ASM)
    d["note"] = "Ben moved something"
    _write(ben / ASM, d)
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    with pytest.raises(sync.SyncError, match="asm.sc"):
        sync.get_update(ben, _live(ben))
    assert _doc(ben / ASM)["note"] == "Ben moved something"


def test_an_assembly_someone_holds_is_left_to_them(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ben, ASM)
    d = _doc(ben / ASM)
    d["note"] = "New bracket"
    _write(ben / ASM, d)
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    assert sync.check_in(ann, _live(ann), [BASE])["files"] == [BASE]
    sync.check_in(ben, _live(ben), [ASM])
    assert _current(ben) and _doc(ben / ASM)["note"] == "New bracket"
    sync.get_update(ann, _live(ann))
    assert _current(ann) and _doc(ann / ASM)["note"] == "New bracket" and git(ann, "status", "--porcelain") == ""


def test_parts_that_share_an_assembly_go_together(shared) -> None:
    ann, _, _ = shared
    for p, v in ((BASE, "9 mm"), (LID, "5 mm")):
        sync.check_out(ann, p)
        _edit(ann, p, v)
    assert {x["path"]: x["together"] for x in _state(ann)["locks"]} == {BASE: [LID], LID: [BASE]}
    assert sorted(sync.check_in(ann, _live(ann), [BASE])["files"]) == [ASM, BASE, LID]
    assert _state(ann)["locks"] == []


def test_own_commits_are_combined_with_the_update(shared) -> None:
    """The connected AI may commit by itself, so both sides can have commits."""
    ann, ben, _ = shared
    _edit(ben, LID, "5 mm")
    git(ben, "commit", "-qam", "By hand")
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    sync.get_update(ben, _live(ben))
    assert _size(ben, BASE) == "9 mm" and _size(ben, LID) == "5 mm" and _current(ben)
    sync.check_out(ben, LID)
    sync.check_in(ben, _live(ben), [LID])
    sync.get_update(ann, _live(ann))
    assert _size(ann, LID) == "5 mm" and _current(ann)


def test_failed_send_puts_everything_back(shared) -> None:
    ann, _, remote = shared
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    (ann / "other.txt").write_text("mine", encoding="utf-8")
    git(ann, "add", "other.txt")
    hook = remote / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/*) echo "main is protected" >&2; exit 1;; esac\n', encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    head, before = git(ann, "rev-parse", "HEAD"), git(ann, "status", "--porcelain")
    with pytest.raises(sync.SyncError, match="main is protected"):
        sync.check_in(ann, _live(ann), [BASE])
    assert git(ann, "rev-parse", "HEAD") == head and git(ann, "status", "--porcelain") == before
    assert _size(ann, BASE) == "9 mm" and _state(ann)["locks"][0]["mine"]
    hook.unlink()
    assert "other.txt" not in sync.check_in(ann, _live(ann), [BASE])["files"]
    left = git(ann, "status", "--porcelain")
    assert left.startswith("A ") and left.endswith('other.txt"') and "\n" not in left


def test_ignored_file_in_the_way_is_not_overwritten(shared) -> None:
    ann, ben, _ = shared
    (ben / "out").mkdir()
    (ben / "out" / "result.txt").write_text("Ben's", encoding="utf-8")
    (ann / "out").mkdir()
    (ann / "out" / "result.txt").write_text("Ann's", encoding="utf-8")
    git(ann, "add", "-f", "out/result.txt")
    git(ann, "commit", "-qm", "Results")
    git(ann, "push", "-q", "origin", "main")
    with pytest.raises(sync.SyncError, match="out/result.txt"):
        sync.get_update(ben, _live(ben))
    assert (ben / "out" / "result.txt").read_text(encoding="utf-8") == "Ben's"


@pytest.mark.skipif(os.name != "nt", reason="Only Windows keeps open files from being replaced")
def test_update_waits_for_a_file_open_elsewhere(shared) -> None:
    ann, ben, _ = shared
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    with open(ben / BASE, "rb"), pytest.raises(sync.SyncError, match="Close .*base.sc"):
        sync.get_update(ben, _live(ben))
    assert git(ben, "status", "--porcelain") == ""
    assert sync.get_update(ben, _live(ben))["files"]


def test_nothing_lands_on_a_branch_with_another_name(shared) -> None:
    ann, _, remote = shared
    main = git(remote, "rev-parse", "main")
    git(ann, "checkout", "-q", "-b", "trial", "--track", "origin/main")
    sync.check_out(ann, BASE)
    _edit(ann, BASE, "9 mm")
    sync.check_in(ann, _live(ann), [BASE])
    assert git(remote, "rev-parse", "main") == main and git(remote, "rev-parse", "trial") == git(ann, "rev-parse", "HEAD")


def test_says_why_it_cannot_share(shared, tmp_path: Path) -> None:
    ann, _, remote = shared
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "no Git history" in sync.state(plain, tmp_path / "live")["why"]
    remote.rename(tmp_path / "gone.git")
    with pytest.raises(sync.SyncError, match="can't be reached"):
        sync.check_out(ann, BASE)
    assert "can't be reached" in sync.state(ann, _live(ann), ask=False)["error"]
    git(ann, "remote", "remove", "origin")
    assert "isn't connected" in sync.state(ann, _live(ann))["why"]
    assert _edit(ann, BASE, "9 mm")  # working alone still works


def test_paths_and_secrets_stay_inside(shared) -> None:
    ann, _, _ = shared
    for bad in ("../../x.sc", "", ".", "cad"):
        with pytest.raises(sync.SyncError, match="not in this project"):
            sync.check_out(ann, bad)
    assert "hunter2" not in sync._plain("fatal: bad thing at https://ann:hunter2@example.com/x.git")


def test_assembly_with_older_parts_is_pointed_out_and_refreshed(shared) -> None:
    ann, ben, _ = shared
    d = _doc(ann / LID)
    d["params"][0]["expr"] = "3 mm"
    _write(ann / LID, d)  # changed outside the workbench, so the assembly doesn't know

    def look() -> dict:
        for _ in range(200):
            a = sync.old_links(ann)[0]
            if a["state"] != "checking":
                return a
            time.sleep(0.05)
        raise AssertionError("never finished")

    assert look()["parts"] == [LID]
    sync.check_out(ben, ASM)
    sync.refresh(sync.Repo(ann))
    with pytest.raises(sync.SyncError, match="has asm.sc checked out"):
        sync.act(ann, _live(ann), "refresh_links", [ASM])
    sync.release(ben, ASM)
    sync.refresh(sync.Repo(ann))
    sync.act(ann, _live(ann), "refresh_links", [ASM])
    assert _current(ann) and look()["parts"] == []
    with pytest.raises(sync.SyncError, match="not in this project"):
        sync.act(ann, _live(ann), "refresh_links", [BASE])


def test_an_unreadable_list_is_never_taken_for_an_empty_one(shared) -> None:
    ann, ben, _ = shared
    empty = subprocess.run(["git", "-C", str(ann), "mktree"], input=b"", capture_output=True, check=True).stdout.decode().strip()
    git(ann, "push", "-q", "origin", git(ann, "commit-tree", empty, "-m", "x") + ":" + sync.REF)
    with pytest.raises(sync.SyncError, match="can't be read"):
        sync.check_out(ben, BASE)


def test_over_http_and_on_the_command_line(shared, capsys: pytest.CaptureFixture) -> None:
    ann, ben, _ = shared
    entry = register_project(ann, name="Demo")
    with start_workbench_server(port=19480, auto_port=True, background=True, write_lock=False) as s:
        host = s.base_url.split("//")[1].strip("/")

        def call(method: str, path: str, body=None):
            c = http.client.HTTPConnection(host, timeout=30)
            c.request(method, f"/api/project/{entry['id']}{path}", json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read())

        def act(**body):
            code, r = call("POST", "/sync", body)
            assert code == 202
            for _ in range(200):
                j = call("GET", f"/edit/{r['job']}")[1]
                if j["state"] != "working":
                    return j
                time.sleep(0.05)
            raise AssertionError("never finished")

        assert act(what="check_out", paths=[BASE])["state"] == "done"
        assert call("GET", "/sync")[1]["locks"][0]["mine"]
        assert act(what="format_disk", paths=[BASE]) ["error"] == "Unknown action"
    assert sync.main(["--project", str(ben), "status"]) == 0
    assert "Ann on" in capsys.readouterr().out
    assert sync.main(["--project", str(ben), "checkout", str(ben / BASE)]) == 1
    assert "has base.sc checked out" in capsys.readouterr().err
