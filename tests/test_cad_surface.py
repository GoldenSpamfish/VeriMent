"""Drawing CAD: true surface directions, real edges, and which commit a branch is compared with."""

import base64
import gzip
import json
import struct
import subprocess

import numpy as np
import pytest

from env_core import cad_surface, connectors, reach, tools, whatchanged


def glb(path, points, normals, tris, **node):
    p, n, f = np.asarray(points, "<f4"), np.asarray(normals, "<f4"), np.asarray(tris, "<u4")
    blob = p.tobytes() + n.tobytes() + f.tobytes()
    at = np.cumsum([0, p.nbytes, n.nbytes])
    doc = {
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"children": [1], "scale": [0.001] * 3}, {"mesh": 0, **node}],
        "meshes": [{"name": "Part", "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2}]}],
        "bufferViews": [{"byteOffset": int(a)} for a in at],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(p), "type": "VEC3"}, {"bufferView": 1, "componentType": 5126, "count": len(n), "type": "VEC3"}, {"bufferView": 2, "componentType": 5125, "count": f.size, "type": "SCALAR"}],
    }
    j = json.dumps(doc).encode()
    j += b" " * (-len(j) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 20 + len(j) + 8 + len(blob)) + struct.pack("<I", len(j)) + b"JSON" + j + struct.pack("<I", len(blob)) + b"BIN\0" + blob)
    return path


# Two flats that meet at a corner, and a third that carries on smoothly from the second. Faces don't share points.
CORNER = ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)] + [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)] + [(1, 0, 1), (1, 1, 1), (1.1, 1, 2), (1.1, 0, 2)],
          [(0, 0, 1)] * 4 + [(1, 0, 0)] * 4 + [(0.995, 0, -0.0995)] * 4, [q for i in (0, 4, 8) for q in ((i, i + 1, i + 2), (i, i + 2, i + 3))])


def test_real_edges_are_sharp_or_smooth(tmp_path):
    s = cad_surface.read_glb(glb(tmp_path / "a.glb", *CORNER))["Part"]
    sharp, soft = cad_surface.edges(s)
    ends = lambda e: {tuple(sorted(map(tuple, s[0][q].round(3).tolist()))) for q in e}  # noqa: E731
    assert ends(soft) == {((1.0, 0.0, 1.0), (1.0, 1.0, 1.0))}
    assert ((1.0, 0.0, 0.0), (1.0, 1.0, 0.0)) in ends(sharp)
    assert not ends(sharp) & ends(soft)


def test_parts_land_where_the_assembly_puts_them_and_mirrors_stay_right_side_out(tmp_path):
    m = np.diag([-1.0, 1, 1, 1])
    m[:3, 3] = [10, 0, 5]
    p, n, f = cad_surface.read_glb(glb(tmp_path / "a.glb", *CORNER, matrix=m.T.ravel().tolist()))["Part"]
    assert p.min(axis=0).round(3).tolist() == [8.9, 0, 5]
    t = p[f]
    assert (np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), n[f[:, 0]]) > 0).all()


def test_directions_survive_packing(tmp_path):
    r = np.random.default_rng(1).normal(size=(300, 3))
    r /= np.linalg.norm(r, axis=1, keepdims=True)
    raw = gzip.decompress(base64.b64decode(cad_surface.pack("a", (r, r, np.arange(300).reshape(-1, 3)), (1, 1, 1))["normals_oct_gz_b64"]))
    q = np.frombuffer(raw, "u1").reshape(2, -1).astype(int)
    x, y = ((q[0] << 8 | q[1]).reshape(2, -1) - 2048) / 2047
    z = 1 - abs(x) - abs(y)
    a, b = np.where(z < 0, (1 - abs(y)) * np.where(x >= 0, 1, -1), x), np.where(z < 0, (1 - abs(x)) * np.where(y >= 0, 1, -1), y)
    v = np.stack([a, b, z], axis=1)
    assert (np.einsum("ij,ij->i", v / np.linalg.norm(v, axis=1, keepdims=True), r) > np.cos(np.radians(0.1))).all()


def test_a_broken_export_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr("env_core.stl_cache.find_solidcraft_cli", lambda: "false")
    assert cad_surface.export(tmp_path / "a.sc", tmp_path, chord=0.1) == {}


# --- Screw heads, own tools, thick wire, and what a branch is compared with ---


def screw(tall, top=2.75):
    from tests.test_assembly import tube

    return np.asarray(tube(0, 0, 0, 10, 1.5, 0, 32) + tube(0, 0, 10, 10 + tall, 2.75, 0, 32), float)


@pytest.mark.parametrize("tall,style", [(3.0, "cap"), (2.0, "low"), (1.6, "short")])
def test_screw_heads_are_named_only_when_the_shape_says_so(tall, style):
    assert reach.screw(screw(tall))["style"] == style


def test_a_person_keeps_their_own_drill_and_favorites(tmp_path):
    home, project = tmp_path / "home", tmp_path / "p"
    project.mkdir()
    tools.keep_kit(home, {"favor": ["cordless_drill"], "own": ["cordless_drill"], "tool": {"bit": 60, "bit_dia": 4, "ext": 300}})
    book = tools.load(project, home)
    mine = [k for k in book["tools"] if k.startswith("my_")]
    assert len(mine) == 1 and mine[0] in book["own"] and "cordless_drill" in book["favor"]
    assert max(s["to"][2] for s in book["tools"][mine[0]]["shape"]) > 360


def test_wire_too_thick_for_its_plug_fails():
    def found(wire):
        ends = {k: {"label": k, "ports": {"P": {"type": "jst-ph-4", "pins": {1: "A"}}}} for k in ("motor", "board")}
        h = {"id": "H", "type": "round", "wire": wire, "gauge": "24 AWG", "pins": [{"color": "RED", "a": "motor.P.1", "b": "board.P.1"}]}
        connectors.check(h, connectors.devices(ends, {}, []))
        return [c for c in h["checks"] if c["level"] == "fail"]

    assert any("mm" in c["text"] for c in found("UL3135 silicone"))
    assert not found("UL1332 FEP thin wall")


def test_a_branch_is_compared_with_the_one_it_started_from(tmp_path):
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)  # noqa: E731
    git("init", "-b", "main")
    for name in ("main", "first", "second"):
        if name != "main":
            git("checkout", "-b", name)
        (tmp_path / f"{name}.txt").write_text(name)
        git("add", ".")
        git("commit", "-m", name)
    assert whatchanged.base(tmp_path)["name"] == "first"


# --- Fillets: rounds that stop short, and corners that miss each other ---


def prism(outline, z0, z1):
    """A straight block from an outline of (x, y, normal) runs. Each run is one CAD face."""
    P, N, F = [], [], []

    def face(p, n, tris):
        at = sum(map(len, P))
        P.append(np.asarray(p, float))
        N.append(np.asarray(n, float))
        F.extend(tuple(at + i for i in t) for t in tris)

    for run in outline:
        k = len(run)
        face([(x, y, z) for z in (z0, z1) for x, y, _ in run], [(*n, 0) for _ in (z0, z1) for _, _, n in run], [q for i in range(k - 1) for q in ((i, i + 1, k + i + 1), (i, k + i + 1, k + i))])
    ring = [(x, y) for run in outline for x, y, _ in run[:-1]]
    k = len(ring)
    for z, up in ((z0, -1), (z1, 1)):
        c = np.mean(ring, axis=0)
        face([(*c, z), *((x, y, z) for x, y in ring)], [(0, 0, up)] * (k + 1), [(0, 1 + i, 1 + (i + 1) % k)[:: up] for i in range(k)])
    return np.concatenate(P), np.concatenate(N), np.array(F)


def block(r):
    """20 mm square with one corner rounded to r, or square when r is 0."""
    side = lambda a, b, n: [(*a, n), (*b, n)]  # noqa: E731
    if not r:
        return [side((0, 0), (20, 0), (0, -1)), side((20, 0), (20, 20), (1, 0)), side((20, 20), (0, 20), (0, 1)), side((0, 20), (0, 0), (-1, 0))]
    arc = [(20 - r + r * np.cos(t), 20 - r + r * np.sin(t), (np.cos(t), np.sin(t))) for t in np.linspace(0, np.pi / 2, 9)]
    return [side((0, 0), (20, 0), (0, -1)), side((20, 0), (20, 20 - r), (1, 0)), arc, side((20 - r, 20), (0, 20), (0, 1)), side((0, 20), (0, 0), (-1, 0))]


def stack(*parts):
    P, N, F, at = [], [], [], 0
    for p, n, f in parts:
        P.append(p)
        N.append(n)
        F.append(f + at)
        at += len(p)
    return np.concatenate(P), np.concatenate(N), np.concatenate(F)


@pytest.mark.parametrize("low,high,kinds", [(0, 3, {"stops"}), (3, 3, set()), (3, 1.5, {"clash"})])
def test_a_round_has_to_run_the_whole_corner(low, high, kinds):
    from env_core import fillet_audit

    found = fillet_audit.audit(stack(prism(block(low), 0, 10), prism(block(high), 10, 16)))
    assert {q["kind"] for q in found if q["kind"] in ("stops", "clash")} == kinds
    if "stops" in kinds:
        assert np.allclose(found[0]["at"], [20, 20, 10], atol=0.01) and found[0]["length"] == 10


def test_a_leg_that_just_misses_the_rim_is_found():
    from env_core import fillet_audit

    def step(gap):  # a 10 mm wall standing on a plate, its corner `gap` short of the plate's rim
        P = [(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0)] + [(8, 0 + gap, 0), (20, 12, 0), (20, 12, 10), (8, gap, 10)] + [(0, 0, 0), (0, 0, -5), (20, 0, -5), (20, 0, 0)]
        n = np.array([12, -8, 0]) / np.hypot(12, 8)
        # plate top is split where the wall stands, so the two faces meet along its foot
        top = [(0, 0, 0), (20, 0, 0), (20, 12, 0), (8, gap, 0)]
        P[:4] = top
        return np.array(P, float), np.array([(0, 0, 1)] * 4 + [tuple(n)] * 4 + [(0, -1, 0)] * 4), np.array([(0, 1, 3), (1, 2, 3), (4, 5, 6), (4, 6, 7), (8, 9, 10), (8, 10, 11)])

    assert any(q["kind"] == "near" for q in fillet_audit.audit(step(0.3)))
    assert not any(q["kind"] == "near" for q in fillet_audit.audit(step(3.0)))


def test_the_check_reports_each_fault_where_it_is(tmp_path, monkeypatch):
    from env_core.schema import DesignIR, Status
    from solvers import fillet_audit as solver

    (tmp_path / "a.sc").write_bytes(b"x")
    monkeypatch.setattr(solver.cad_surface, "export", lambda *a, **k: {"Bracket": stack(prism(block(0), 0, 10), prism(block(3), 10, 16))})
    d = DesignIR(project_id="t", name="t", domain="general", version="1", manifest_path=tmp_path / "system.yaml", project_root=tmp_path, mechanical={"part_files": ["a.sc"]})
    card = solver.run_fillet_audit(d, tmp_path / "out")[0]
    assert card.status == Status.FAIL and card.culprits[0].entity == "Bracket" and card.culprits[0].location_xyz_mm == [20, 20, 10]
