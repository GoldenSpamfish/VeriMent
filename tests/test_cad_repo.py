"""CAD in Git: small files, links that follow a moved part, revisions, search, and two changes to one part put together."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import zipfile

import pytest

from env_core import cad_merge, cad_repo, sc_git_filter as filt, sync
from env_core.live_viewer import resolve_project_live_dir

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git is not installed")


def git(root: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def own_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "Ann")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "a@example.com")


def sc(path: Path, doc: dict, shape: bytes = b"drawn" * 4000, extra: dict | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in (extra or {}).items():
            z.writestr(n, b)
        z.writestr("document.json", json.dumps(doc))
        z.writestr("container.json", '{"format":"solidcraft-container/1"}')
        if shape:
            z.writestr("cache/bodies.bin", shape)


def asm(*paths: str, times: int = 1) -> dict:
    return {
        "features": [{"id": i, "type": "import", "component": i, "body_names": [f"B{i}"]} for i in range(1, len(paths) + 1)],
        "links": {str(i): {"feature": i, "path": p} for i, p in enumerate(paths, 1)},
        "occurrences": [{"component": i, "parent": 0} for i in range(1, len(paths) + 1) for _ in range(times)],
    }


# --- The filter -------------------------------------------------------------------------------


def test_git_gets_the_design_and_this_computer_keeps_the_drawing(tmp_path: Path) -> None:
    a, b = tmp_path / "a.sc", tmp_path / "b.sc"
    sc(a, {"features": [{"id": 1}]}, os.urandom(50_000), {"blobs/x.records": b"r" * 9000})
    sc(b, {"features": [{"id": 1}]}, os.urandom(50_000), {"blobs/x.records": b"r" * 9000})
    small = filt.slim(a.read_bytes())
    assert small == filt.slim(b.read_bytes()) == filt.slim(small), "one design is always the same bytes"
    assert not filt.drawn(small) and len(small) < 11_000
    store = filt.Store(tmp_path / "store")
    assert filt.convert("clean", a.read_bytes(), store) == small
    back = filt.convert("smudge", small, store)
    assert filt.drawn(back) and filt.slim(back) == small
    assert zipfile.ZipFile(io.BytesIO(back)).read("cache/bodies.bin") == zipfile.ZipFile(a).read("cache/bodies.bin")


def test_a_file_that_is_no_design_passes_untouched(tmp_path: Path) -> None:
    store = filt.Store(tmp_path / "s")
    for data in (b"", b"version https://git-lfs", b"PK\x03\x04 broken", os.urandom(3000)):
        assert filt.convert("clean", data, store) == data == filt.convert("smudge", data, store)


def test_the_filter_speaks_gits_protocol(tmp_path: Path) -> None:
    """Large files take many packets."""
    f = tmp_path / "a.sc"
    sc(f, {"features": []}, b"x", {"blobs/big": os.urandom(200_000)})
    data = f.read_bytes()
    pkt = lambda b: b"%04x" % (len(b) + 4) + b  # noqa: E731
    body = b"".join(pkt(data[i:i + 60000]) for i in range(0, len(data), 60000))
    src = io.BytesIO(pkt(b"git-filter-client\n") + pkt(b"version=2\n") + b"0000" + pkt(b"capability=clean\n") + b"0000" + pkt(b"command=clean\n") + pkt(b"pathname=a.sc\n") + b"0000" + body + b"0000")
    dst = io.BytesIO()
    filt.serve(src, dst, filt.Store(tmp_path / "s"))
    dst.seek(0)
    rows = [filt._until_end(dst) for _ in range(5)]
    assert rows[0] == [b"git-filter-server\n", b"version=2\n"] and rows[2] == [b"status=success\n"]
    assert b"".join(rows[3]) == filt.slim(data) and rows[4] == []


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "robot é"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    sc(root / "cad/parts/base.sc", {"features": [{"id": 1, "body_names": ["Base_Plate"]}], "materials": {"Base_Plate": "Aluminum 6061"}}, os.urandom(40_000))
    sc(root / "cad/parts/lid.sc", {"features": [{"id": 2, "body_names": ["Lid"]}]}, os.urandom(40_000))
    sc(root / "cad/sub.sc", asm("parts/base.sc", times=2))
    sc(root / "cad/asm.sc", asm("sub.sc", "parts/lid.sc", times=2))
    (root / "system.yaml").write_text("project: {name: demo}\nmechanical: {assembly_sc: cad/asm.sc}\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Start")
    return root


def test_setup_shrinks_what_git_stores_and_leaves_the_files_alone(repo: Path) -> None:
    was = {p: p.read_bytes() for p in cad_repo.files(repo)}
    got = cad_repo.setup(repo)
    assert got["after"] < got["before"] / 5
    assert {p: p.read_bytes() for p in was} == was
    git(repo, "commit", "-qm", "Small")
    size = int(git(repo, "cat-file", "-s", "HEAD:cad/parts/base.sc"))
    assert size < 1500
    p = repo / "cad/parts/base.sc"
    assert git(repo, "rev-parse", "HEAD:cad/parts/base.sc") == cad_repo.blob_id(p), "VeriMent works out the same id without Git's help"
    p.unlink()
    git(repo, "checkout", "-q", "--", "cad/parts/base.sc")
    assert filt.drawn(p.read_bytes()), "the drawing comes back from this computer"
    assert cad_repo.setup(repo)["before"] == 0, "running it again changes nothing"
    assert cad_repo.undrawn(repo) == []


def test_a_foreign_hook_is_left_alone(repo: Path) -> None:
    h = repo / ".git/hooks/pre-commit"
    h.parent.mkdir(exist_ok=True)
    h.write_text("#!/bin/sh\necho mine\n")
    assert "already has" in cad_repo.install_hook(repo)
    assert h.read_text() == "#!/bin/sh\necho mine\n"


# --- Links ------------------------------------------------------------------------------------


@pytest.fixture
def fake_relink(monkeypatch: pytest.MonkeyPatch):
    def relink(root, a, moves):
        cad_repo.guard(root, a)
        with zipfile.ZipFile(a) as z:
            doc = json.loads(z.read("document.json"))
        for ln in doc["links"].values():
            if ln["feature"] in moves:
                ln["path"] = Path(os.path.relpath(moves[ln["feature"]], a.parent)).as_posix()
        sc(a, doc)

    monkeypatch.setattr(cad_repo, "relink", relink)


def test_moving_a_part_takes_its_assemblies_along(repo: Path, fake_relink) -> None:
    got = cad_repo.move(repo, "cad/parts/base.sc", "cad/plates/ground plate.sc")
    assert got["files"] == ["cad/plates/ground plate.sc", "cad/sub.sc"]
    assert cad_repo.broken(repo) == []
    assert [r["times"] for r in cad_repo.used(repo, "ground plate")] == [2, 4]


@pytest.mark.parametrize("how", ["git", "content", "name", "capitals"])
def test_a_part_moved_some_other_way_is_found(repo: Path, fake_relink, how: str) -> None:
    old, new = repo / "cad/parts/base.sc", repo / {"git": "cad/x/first.sc", "content": "cad/x/second.sc", "name": "cad/x/base.sc", "capitals": "cad/parts/Base.sc"}[how]
    new.parent.mkdir(exist_ok=True)
    if how == "git":
        git(repo, "mv", str(old), str(new))
        git(repo, "commit", "-qm", "move")
    else:
        old.rename(new)
    if how == "name":  # changed as well, so neither Git nor its content can tell
        sc(new, {"features": [{"id": 9, "type": "other", "body_names": ["Q"] * 90}]})
    if how == "capitals" and old.exists():
        pytest.skip("This disk doesn't tell capitals apart")
    b = cad_repo.broken(repo)
    assert [(x["assembly"], x["to"]) for x in b] == [("cad/sub.sc", new.relative_to(repo).as_posix())] and b[0]["why"]
    assert cad_repo.fix_links(repo)["files"] == ["cad/sub.sc"] and cad_repo.broken(repo) == []


def test_two_files_that_could_be_it_are_not_guessed(repo: Path) -> None:
    sc(repo / "cad/x/lid.sc", {"features": [{"id": 1}]})
    sc(repo / "cad/y/lid.sc", {"features": [{"id": 2}]})
    (repo / "cad/parts/lid.sc").unlink()
    b = cad_repo.broken(repo)
    assert len(b) == 1 and b[0]["to"] == ""


# --- Commits ----------------------------------------------------------------------------------


def test_a_commit_without_a_part_the_assembly_needs_is_stopped(repo: Path) -> None:
    sc(repo / "cad/parts/new.sc", {"features": []})
    sc(repo / "cad/asm.sc", asm("sub.sc", "parts/lid.sc", "parts/new.sc"))
    git(repo, "add", "cad/asm.sc")
    why = cad_repo.check_commit(repo)
    assert len(why) == 1 and "parts/new.sc" in why[0] and "not in Git yet" in why[0]
    git(repo, "add", "-A")
    assert cad_repo.check_commit(repo) == []


def test_the_hook_runs_on_a_real_commit(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(cad_repo.__file__).resolve().parent.parent))
    cad_repo.install_hook(repo)
    git(repo, "rm", "-q", "cad/parts/lid.sc")
    r = subprocess.run(["git", "-C", str(repo), "commit", "-qm", "oops"], capture_output=True, text=True)
    assert r.returncode == 1 and "asm.sc uses parts/lid.sc" in r.stderr and "--no-verify" in r.stderr


# --- Revisions --------------------------------------------------------------------------------


def test_letters_skip_the_ones_that_look_like_numbers() -> None:
    seq, x = [], ""
    for _ in range(23):
        x = cad_repo.next_letter(x)
        seq.append(x)
    assert "".join(seq[:20]) == cad_repo.LETTERS and seq[20:] == ["AA", "AB", "AC"]


def test_a_released_part_is_locked_until_the_next_revision(repo: Path) -> None:
    p, rel = repo / "cad/parts/base.sc", "cad/parts/base.sc"
    assert cad_repo.release(repo, rel, "first article")["rev"] == "A"
    assert cad_repo.state_of(repo, rel)["state"] == "released"
    assert not p.stat().st_mode & stat.S_IWUSR, "SolidCraft can't save over it"
    with pytest.raises(cad_repo.CadError, match="Start Rev B"):
        cad_repo.guard(repo, p)
    git(repo, "add", "-A")
    assert cad_repo.check_commit(repo) == []
    git(repo, "commit", "-qm", "Rev A")
    # drawn again without a change: still Rev A
    p.chmod(0o644)
    sc(p, {"features": [{"id": 1, "body_names": ["Base_Plate"]}], "materials": {"Base_Plate": "Aluminum 6061"}}, b"other drawing")
    assert cad_repo.state_of(repo, rel)["state"] == "released"
    sc(p, {"features": [{"id": 1, "body_names": ["Base_Plate"]}, {"id": 5}]})
    assert cad_repo.state_of(repo, rel)["state"] == "changed"
    git(repo, "add", "-A")
    assert "released as Rev A" in cad_repo.check_commit(repo)[0]
    assert cad_repo.revise(repo, rel, "longer slot")["rev"] == "B"
    cad_repo.guard(repo, p)
    git(repo, "add", "-A")
    assert cad_repo.check_commit(repo) == []
    assert cad_repo.release(repo, rel)["rev"] == "B" and [r["rev"] for r in cad_repo.state_of(repo, rel)["released"]] == ["B", "A"]
    cad_repo.revise(repo, rel)
    assert p.stat().st_mode & stat.S_IWUSR


def test_releasing_an_assembly_names_unreleased_parts(repo: Path) -> None:
    got = cad_repo.release(repo, "cad/sub.sc")
    assert got["warnings"] == ["1 of the parts in it is not released yet"]


# --- Search -----------------------------------------------------------------------------------


def test_find_and_used_across_projects(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    sc(other / "cad/borrowed.sc", {"features": [{"id": 1, "body_names": ["Base_Plate"]}], "materials": {"Base_Plate": "Aluminum 6061"}})
    hits = cad_repo.find([repo, other], "base plate")
    assert {(h["project"], h["path"]) for h in hits} == {("robot é", "cad/parts/base.sc"), ("other", "cad/borrowed.sc")}
    assert cad_repo.find([repo], "6061")[0]["kind"] == "material" and not cad_repo.find([repo], "titanium")
    rows = cad_repo.used(repo, "cad/parts/base.sc", [other])
    assert [(r["path"], r["times"]) for r in rows] == [("cad/sub.sc", 2), ("cad/asm.sc", 4), ("cad/borrowed.sc", 0)] and rows[-1]["copy"]


# --- Two people, one part ---------------------------------------------------------------------


def _d(**p: str) -> dict:
    return {"features": [{"id": 1, "name": "Box"}, {"id": 2, "name": "Hole", "d": "5"}], "params": [{"name": k, "expr": v} for k, v in p.items()], "next_id": 3}


def test_changes_to_different_things_combine_and_the_same_thing_clashes() -> None:
    base = _d(L="60", H="8")
    both, took = cad_merge.documents(base, _d(L="80", H="8"), _d(L="60", H="12"))
    assert {p["name"]: p["expr"] for p in both["params"]} == {"L": "80", "H": "12"} and took == ["H"]
    with pytest.raises(cad_merge.Clash, match="L"):
        cad_merge.documents(base, _d(L="80", H="8"), _d(L="70", H="8"))
    grown = _d(L="60", H="8")
    grown["features"].append({"id": 3, "name": "Rib"})
    grown["next_id"] = 4
    both, took = cad_merge.documents(base, _d(L="80", H="8"), grown)
    assert [f["name"] for f in both["features"]] == ["Box", "Hole", "Rib"] and both["next_id"] == 4 and both["params"][0]["expr"] == "80"
    mine = _d(L="60", H="8")
    mine["features"].append({"id": 3, "name": "Pocket"})
    with pytest.raises(cad_merge.Clash, match="adding features"):
        cad_merge.documents(base, mine, grown)
    cut = _d(L="60", H="8")
    del cut["features"][1]
    moved = _d(L="60", H="8")
    moved["features"][1]["d"] = "6"
    with pytest.raises(cad_merge.Clash, match="Hole"):
        cad_merge.documents(base, cut, moved)


# --- With SolidCraft --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def exe() -> str:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    try:
        return str(resolve_solidcraft_exe())
    except Exception:  # noqa: BLE001
        pytest.skip("SolidCraft is not installed")


def run(exe: str, *cmds: tuple, at: Path | None = None, to: Path) -> None:
    r = subprocess.run([exe, "run", "-", *(["--in", str(at)] if at else []), "--save", str(to), "--quiet"], input=json.dumps({"commands": [{"command": c, "params": p} for c, p in cmds]}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr[:400]


PLATE = (
    ("parameters.add", {"name": "L", "expression": "60 mm"}), ("parameters.add", {"name": "H", "expression": "8 mm"}),
    ("solid.box", {"length": "L", "width": 30, "height": "H", "corner": [0, 0, 0], "operation": "new_body", "body_name": "Plate"}),
)


@pytest.fixture
def two(tmp_path: Path, exe: str, monkeypatch: pytest.MonkeyPatch):
    """Ann and Ben, each with a copy of one project."""
    remote = tmp_path / "shared.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    a, b = tmp_path / "ann", tmp_path / "ben"
    git(tmp_path, "clone", "-q", str(remote), str(a))
    git(a, "checkout", "-q", "-B", "main")
    (a / "cad/parts").mkdir(parents=True)
    run(exe, *PLATE, to=a / "cad/parts/plate.sc")
    run(exe, ("component.insert_design", {"path": str(a / "cad/parts/plate.sc")}), to=a / "cad/asm.sc")
    (a / "system.yaml").write_text("project: {name: demo}\nmechanical: {assembly_sc: cad/asm.sc}\n")
    (a / ".gitignore").write_text(".sc_backups/\nout/\n")
    cad_repo.setup(a)
    git(a, "add", "-A")
    git(a, "commit", "-qm", "Start", "--no-verify")
    git(a, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(remote), str(b))
    for r, n in ((a, "Ann"), (b, "Ben")):
        git(r, "config", "user.name", n)
    monkeypatch.setattr(sync, "CHECK_EVERY_S", 0)
    sync._seen.clear()
    return a, b


def param(exe: str, p: Path, **v: str) -> None:
    tmp = p.with_name("tmp.sc")
    run(exe, ("parameters.change", {"changes": v}), at=p, to=tmp)
    os.replace(tmp, p)


def volume(p: Path) -> float:
    return sum(b["volume_mm3"] for b in cad_merge._shape(p)["bodies"].values())


def test_a_fresh_copy_is_small_opens_and_can_be_drawn(two) -> None:
    a, b = two
    p = b / "cad/parts/plate.sc"
    assert not filt.drawn(p.read_bytes()) and volume(p) == pytest.approx(60 * 30 * 8)
    assert len(cad_repo.undrawn(b)) == 2
    assert all(cad_repo.draw(q) for q in cad_repo.undrawn(b)) and cad_repo.undrawn(b) == []
    assert git(b, "rev-parse", "HEAD:cad/parts/plate.sc") == cad_repo.blob_id(p), "drawing it is not a change"


def test_moving_a_real_part_keeps_the_assembly_whole(two, exe: str) -> None:
    a, _ = two
    before = volume(a / "cad/asm.sc")
    cad_repo.move(a, "cad/parts/plate.sc", "cad/plates/ground.sc")
    assert cad_repo._links(a / "cad/asm.sc")[0]["path"] == "plates/ground.sc"
    assert cad_repo.broken(a) == [] and volume(a / "cad/asm.sc") == pytest.approx(before)
    os.renames(a / "cad/plates/ground.sc", a / "elsewhere/ground.sc")
    assert cad_repo.fix_links(a)["left"] == [] and cad_repo.broken(a) == []


def test_two_people_change_one_part_and_both_changes_arrive(two, exe: str) -> None:
    a, b = two
    part = "cad/parts/plate.sc"
    param(exe, a / part, L="80 mm")
    git(a, "commit", "-qam", "Longer", "--no-verify")
    git(a, "push", "-q", "origin", "main")
    param(exe, b / part, H="10 mm")
    live = Path(resolve_project_live_dir(b))
    with pytest.raises(sync.SyncError, match="Changed both here"):
        sync.get_update(b, live)
    got = sync.act(b, live, "combine", [part])
    assert volume(b / part) == pytest.approx(80 * 30 * 10) and "L" in got["warnings"][0]
    assert not sync.Repo(b).shas("HEAD", "origin/main")[0] == "" and part in sync.Repo(b).dirty(), "Ben's own change is still his to send"


def test_the_same_dimension_changed_twice_is_refused_and_nothing_is_lost(two, exe: str) -> None:
    a, b = two
    part = "cad/parts/plate.sc"
    param(exe, a / part, L="80 mm")
    git(a, "commit", "-qam", "Longer", "--no-verify")
    git(a, "push", "-q", "origin", "main")
    param(exe, b / part, L="70 mm")
    was = (b / part).read_bytes()
    with pytest.raises(sync.SyncError, match="Both of you changed L"):
        sync.act(b, Path(resolve_project_live_dir(b)), "combine", [part])
    assert (b / part).read_bytes() == was and not list((b / "cad/parts").glob(".*veriment*"))


def test_a_git_merge_that_stopped_can_be_combined(two, exe: str) -> None:
    a, _ = two
    part = a / "cad/parts/plate.sc"
    git(a, "checkout", "-q", "-b", "ribs")
    run(exe, ("solid.box", {"length": 5, "width": 30, "height": 20, "corner": [0, 0, 0], "operation": "join"}), at=part, to=a / "t.sc")
    os.replace(a / "t.sc", part)
    git(a, "commit", "-qam", "Rib", "--no-verify")
    git(a, "checkout", "-q", "main")
    param(exe, part, L="80 mm")
    git(a, "commit", "-qam", "Longer", "--no-verify")
    assert subprocess.run(["git", "-C", str(a), "merge", "-q", "ribs"], capture_output=True).returncode
    cad_merge.combine_staged(a, "cad/parts/plate.sc")
    assert volume(part) == pytest.approx(80 * 30 * 8 + 5 * 30 * 12)
    git(a, "commit", "-qm", "Both", "--no-verify")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
