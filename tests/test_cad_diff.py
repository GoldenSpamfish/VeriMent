"""Two versions of the CAD over each other: only real changes may light up."""
import subprocess

import numpy as np
import pytest
import trimesh

from env_core import cad_diff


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
