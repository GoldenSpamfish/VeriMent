"""Two versions of the CAD over each other: only real changes may light up."""
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest
import trimesh

from env_core import cad_diff, cad_model


def tri(m):
    return np.asarray(m.triangles, np.float32)


def block(depth=0.0, at=(0, 0, 0)):
    """A 40 x 30 x 10 plate, with a square pocket cut from the top."""
    from shapely.geometry import Polygon

    ring = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)], [[(10, 10), (20, 10), (20, 20), (10, 20)]])
    if not depth:
        m = trimesh.creation.box([40, 30, 10], trimesh.transformations.translation_matrix([20, 15, 5]))
    else:
        low = trimesh.creation.box([40, 30, 10 - depth], trimesh.transformations.translation_matrix([20, 15, (10 - depth) / 2]))
        top = trimesh.creation.extrude_polygon(ring, depth)
        top.apply_translation([0, 0, 10 - depth])
        t = np.concatenate([low.triangles, top.triangles])
        flat = np.abs(t[:, :, 2] - (10 - depth)).max(axis=1) < 1e-6  # the face between the two halves
        keep = t[~flat]
        floor = np.array([[[10, 10, 10 - depth], [20, 10, 10 - depth], [20, 20, 10 - depth]], [[10, 10, 10 - depth], [20, 20, 10 - depth], [10, 20, 10 - depth]]])
        m = trimesh.Trimesh(**trimesh.triangles.to_kwargs(np.concatenate([keep, floor])))
    m.apply_translation(at)
    return m


def area(t):
    return np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2


def test_a_new_pocket_lights_only_the_pocket():
    pytest.importorskip("shapely")
    pytest.importorskip("mapbox_earcut")
    (r,) = cad_diff.compare({"P": tri(block())}, {"P": tri(block(3))})
    assert r["state"] == "changed"
    assert area(r["gone"]) == pytest.approx(100, rel=0.12)  # the skin that was there
    assert area(r["new"]) == pytest.approx(100 + 4 * 30, rel=0.08)  # its floor and four walls
    assert r["volume"][0] - r["volume"][1] == pytest.approx(300, rel=0.01)


def test_other_triangles_on_the_same_surface_are_no_change():
    a = block()
    assert cad_diff.compare({"P": tri(a)}, {"P": tri(a.subdivide())}) == []


def test_moved_renamed_new_and_gone():
    a, b = block(), trimesh.creation.icosphere(radius=4)
    away = b.copy()
    away.apply_translation([0, 0, 25])
    old = {"Plate": tri(a), "Ball": tri(b), "Cone": tri(trimesh.creation.cone(3, 8))}
    new = {"Plate_2": tri(a), "Ball": tri(away), "Rod": tri(trimesh.creation.cylinder(2, 9))}
    got = {r["name"]: r for r in cad_diff.compare(old, new)}
    assert {n: r["state"] for n, r in got.items()} == {"Ball": "moved", "Cone": "gone", "Rod": "new"}
    assert got["Ball"]["by"] == pytest.approx(25, abs=0.01)


def test_packed_corners_come_back_where_they_were():
    import base64
    import gzip

    t = tri(trimesh.creation.icosphere(radius=40))
    p = cad_diff._pack(t)

    def back(s, kind):
        u = np.frombuffer(gzip.decompress(base64.b64decode(s)), np.uint8).reshape(kind().itemsize, -1).T
        return np.cumsum(np.ascontiguousarray(u).reshape(-1).view(kind).astype(np.int64)).astype(kind).reshape(3, -1).T

    v = back(p["p"], np.uint16) * p["step"] + p["at"]
    i = back(p["i"], np.uint32 if p["wide"] else np.uint16)
    assert [len(v), len(i)] == p["n"] and len(i) == len(t)
    assert np.allclose(np.sort(v[i].mean(axis=1), axis=0), np.sort(t.mean(axis=1), axis=0), atol=0.01)


def test_the_tree_keeps_branches_in_their_own_lanes(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@b.c", *a], check=True, capture_output=True)

    git("init", "-b", "main")
    for name, branch in (("a.sc", ""), ("b.sc", "side"), ("c.txt", "main")):
        if branch == "side":
            git("checkout", "-b", "side")
        elif branch:
            git("checkout", branch)
        (tmp_path / name).write_text(name)
        git("add", ".")
        git("commit", "-m", name)
    git("merge", "side", "-m", "join")
    t = cad_diff.tree(tmp_path)
    c = {x["title"]: x for x in t["commits"]}
    assert c["join"]["here"] and len(c["join"]["from"]) == 2 and "main" in c["join"]["refs"]
    assert {c["b.sc"]["lane"], c["c.txt"]["lane"]} == {0, 1} and c["a.sc"]["lane"] == 0
    assert c["b.sc"]["cad"] == ["b.sc"] and c["c.txt"]["cad"] == [] and not t["dirty"]
    (tmp_path / "a.sc").write_text("other")
    assert cad_diff.tree(tmp_path)["dirty"]


def test_only_commits_can_be_asked_for(tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    model = {"id": "m", "rel_path": "cad/m.sc"}
    for bad in ("--output=x", "HEAD;ls", "", "../x"):
        assert "error" in cad_diff.ask(tmp_path, tmp_path / "live", model, bad, "now")


def test_a_step_file_from_another_program_is_compared_by_itself(tmp_path: Path) -> None:
    """Fusion, Onshape or SolidWorks: export STEP, commit, and see what changed."""
    import json
    import time

    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    try:
        exe = resolve_solidcraft_exe()
    except Exception:  # noqa: BLE001
        pytest.skip("SolidCraft is not installed")
    root, live = tmp_path / "p", tmp_path / "live"
    root.mkdir()
    live.mkdir()

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    ids = []
    for h in (10, 14):
        cmd = {"commands": [{"command": "solid.box", "params": {"length": 40, "width": 20, "height": h, "corner": [0, 0, 0], "operation": "new_body", "body_name": "Block"}}]}
        subprocess.run([exe, "run", "-", "--out", str(root / "block.step"), "--quiet"], input=json.dumps(cmd), text=True, check=True, capture_output=True)
        git("add", "-A")
        git("commit", "-qm", f"{h} mm")
        ids.append(git("rev-parse", "--short", "HEAD"))
    assert cad_diff.tree(root)["commits"][0]["cad"] == ["block.step"]
    model = cad_diff.one_file(root, "block.step")
    for _ in range(240):
        d = cad_diff.ask(root, live, model, *ids)
        if not d.get("working"):
            break
        time.sleep(0.5)
    assert d["alone"] == "block.step" and d["keep"] == []
    a, b = d["rows"][0]["volume"]
    assert (a, b) == (pytest.approx(8000, abs=1), pytest.approx(11200, abs=1))
    assert cad_diff.one_file(root, "../x.step") is None and cad_diff.one_file(root, "notes.md") is None


def test_a_version_that_is_on_screen_is_not_drawn_again(tmp_path: Path, monkeypatch) -> None:
    """The drawing of the files as they are now is also the drawing of the commit they were saved in."""
    root, live = tmp_path / "p", tmp_path / "live"
    root.mkdir()
    trimesh.creation.box((10, 10, 10)).export(root / "part.stl")
    git = lambda *a: subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "one")
    one = git("rev-parse", "HEAD")
    scene = {"bodies": [{"name": "Block"}]}
    drawn = []
    monkeypatch.setattr(cad_diff, "CAD", (".stl",))
    monkeypatch.setattr(cad_diff, "_bodies", lambda s: {"Block": tri(block())})
    monkeypatch.setattr(cad_model, "model_status", lambda *a: {"state": "ready"})
    (live / "s").mkdir(parents=True)
    (live / "s" / "scene.json").write_text(json.dumps(scene))
    monkeypatch.setattr(cad_model, "scene_path", lambda *a: live / "s" / "scene.json")
    monkeypatch.setattr(cad_model, "build_model", lambda *a: drawn.append(1) or {"state": "error", "error": "drawn"})
    model = {"id": "m", "rel_path": "part.stl", "path": root / "part.stl"}
    assert list(cad_diff.version(root, live, model, one)[1]) == ["Block"] and not drawn
    trimesh.creation.box((10, 10, 12)).export(root / "part.stl")
    git("commit", "-qam", "two")
    trimesh.creation.box((10, 10, 14)).export(root / "part.stl")
    with pytest.raises(RuntimeError):  # not on screen: it does have to be drawn
        cad_diff.version(root, live, model, git("rev-parse", "HEAD"))
    assert list(cad_diff.version(root, live, model, one)[1]) == ["Block"] and len(drawn) == 1  # kept from before


def test_a_hole_in_a_big_plate_is_only_a_hole() -> None:
    """Two triangles make a 1.5 m plate's face. Points too far apart on it used to read as thousands of changes."""
    from shapely.geometry import Polygon, box

    def plate(*holes):
        m = trimesh.creation.extrude_polygon(Polygon(box(0, 0, 1500, 750).exterior.coords, [list(h.exterior.coords) for h in holes]), 15)
        return {"Deck": tri(m)}

    first, second = box(200, 200, 460, 460), box(700, 300, 960, 560)
    (row,) = cad_diff.compare(plate(first), plate(first, second))
    top_and_bottom, walls = 2 * 260 * 260, 4 * 260 * 15
    assert area(row["gone"]) == pytest.approx(top_and_bottom, rel=0.05)
    assert area(row["new"]) == pytest.approx(walls, rel=0.1)
    assert sum(len(row[k]) for k in ("same", "gone", "new")) < 60_000
