"""Results view: switchable fields, limits, flow & board scenes, and the one-file web page."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pytest
import pyvista as pv
import trimesh

from env_core.live_viewer import (
    build_cfd_scene,
    build_fea_scene,
    build_pcb_thermal_scene,
    interpolate_to_vertices,
    trace_streamlines,
)
from env_core.results_view import build_results_html, find_scenes, main


def _f32(b64: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype="<f4")


def _fea():
    m = trimesh.creation.box([40, 10, 5])
    vm = np.linspace(0, 30, len(m.vertices))
    disp = np.zeros_like(m.vertices)
    disp[:, 2] = -0.2
    return build_fea_scene(
        scene_id="arm", title="Arm", coords=m.vertices, surf_tris=m.faces, vm_mpa=vm, disp_mm=disp,
        stress_limit_mpa=20.0, deflection_limit_mm=1.0,
        readout=[{"label": "Safety factor", "value": 1.4, "unit": "x", "limit": 2.0, "sense": "min"}],
    )


def test_fea_scene_offers_stress_and_deflection_with_limits():
    fields = _fea()["bodies"][0]["result_fields"]
    assert [f["name"] for f in fields] == ["Von Mises Stress", "Deflection"]
    assert [f["limit"] for f in fields] == [20.0, 1.0]
    assert np.allclose(_f32(fields[1]["values_b64"]), 0.2)


def test_interpolation_is_exact_at_samples_and_bounded_between():
    src = np.random.default_rng(1).random((200, 3))
    val = src[:, 0] * 3 - 1
    assert np.allclose(interpolate_to_vertices(src, val, src), val, atol=1e-5)
    mid = interpolate_to_vertices(src, val, np.random.default_rng(2).random((50, 3)))
    assert mid.min() >= val.min() - 1e-6 and mid.max() <= val.max() + 1e-6
    with pytest.raises(ValueError):
        interpolate_to_vertices(src, val[:-1], src)


def test_streamlines_follow_solid_body_rotation():
    g = np.linspace(-1, 1, 21)
    p = np.stack(np.meshgrid(g, g, np.linspace(-0.2, 0.2, 5), indexing="ij"), -1).reshape(-1, 3)
    u = np.c_[-p[:, 1], p[:, 0], np.zeros(len(p))]
    lines = trace_streamlines(p, u, np.array([[0.5, 0, 0]]), ref_speed=0.5, step=0.02, max_steps=150)
    line = _f32(lines[0]["points_b64"]).reshape(-1, 3)
    assert abs(np.linalg.norm(line[:, :2], axis=1) - 0.5).max() < 0.03
    assert line[:, 0].min() < -0.45  # it really went round


def test_board_scene_is_closed_skips_cutouts_and_keeps_layers():
    xs, ys = np.linspace(0, 30, 16), np.linspace(0, 20, 11)
    t = np.full((11, 16), 40.0)
    t[3, 4] = 80.0
    t[6:8, 9:11] = np.nan
    sc = build_pcb_thermal_scene(scene_id="b", title="B", xs=xs, ys=ys, temp_maps_c={"F.Cu": t, "B.Cu": t - 5}, temp_limit_c=70)
    assert [b["name"] for b in sc["bodies"]] == ["F.Cu", "B.Cu"]
    b = sc["bodies"][0]
    faces = np.frombuffer(base64.b64decode(b["indices_b64"]), dtype="<u4").reshape(-1, 3)
    m = trimesh.Trimesh(_f32(b["positions_b64"]).reshape(-1, 3), faces, process=False)
    assert m.is_watertight and m.volume > 0
    assert m.volume < 30 * 20 * 0.8 * 0.99  # the cutout is missing from the solid
    assert _f32(b["result_field"]["values_b64"]).max() == pytest.approx(80.0)


def test_page_is_self_contained_and_escapes_hostile_names(tmp_path: Path, capsys):
    evil = _fea()
    evil["title"] = "</script><script>alert(1)</script>"
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x_scene3d.json").write_text(json.dumps(evil), encoding="utf-8")
    out = tmp_path / "r.html"
    assert main([str(tmp_path / "a"), "-o", str(out), "--title", "<b>Rig</b>"]) == 0
    page = out.read_text(encoding="utf-8")
    assert "<script>alert(1)" not in page and "<b>Rig</b>" not in page.split("<style>")[0]
    assert "<!--__" not in page and 'src="http' not in page
    (tmp_path / "empty").mkdir()
    assert main([str(tmp_path / "empty")]) == 1
    assert "Run a solver first" in capsys.readouterr().out


def test_scene_search_and_empty_page(tmp_path: Path):
    assert find_scenes([tmp_path]) == []
    with pytest.raises(ValueError):
        build_results_html([])


def test_flow_scene_carries_readout_and_drag_pins():
    sc = build_cfd_scene(
        trimesh.creation.box([10, 10, 10]), scene_id="c", domain_min=[-50] * 3, domain_max=[50] * 3,
        cp_vertices=np.zeros(8), hotspots=[{"xyz": [1, 2, 3], "label": "1 N"}],
        readout=[{"label": "Drag", "value": 1.0, "unit": "N"}],
    )
    assert sc["readout"][0]["label"] == "Drag" and sc["result_overlays"]["hotspots"][0]["label"] == "1 N"


def test_demo_page_has_every_method_and_no_pictures(tmp_path: Path):
    from env_core import results3d as r3

    scenes = r3.demo()
    assert {"stress", "after", "shape", "flow", "pattern", "heat", "contact"} <= {s["scene_id"] for s in scenes}
    out = tmp_path / "demo.html"
    assert main(["--demo", str(out)]) == 0
    page = out.read_text(encoding="utf-8")
    assert '"image":' not in page and 'src="http' not in page


def test_shapes_are_scaled_and_need_one_vector_per_vertex():
    import gzip

    from env_core import results3d as r3

    m = trimesh.creation.box([10, 2, 2])
    s = np.zeros((2, len(m.vertices), 3))
    s[0, :, 2], s[1, 3, 1] = 0.5, -4.0
    b = r3.modes("Arm", m.vertices, m.faces, s)
    q = [np.frombuffer(gzip.decompress(base64.b64decode(c)), np.int8).reshape(-1, 3) for c in b["cases_gz_b64"]]
    assert (q[0][:, 2] == 127).all() and q[1][3, 1] == -127
    with pytest.raises(ValueError):
        r3.modes("Arm", m.vertices, m.faces, s[:, :-1])
    with pytest.raises(ValueError):
        r3.body("Arm", m.vertices, m.faces, fields=[r3.field("Stress", [1.0, 2.0], "MPa")])


def test_mirrored_half_keeps_values_and_points_outwards():
    pv = pytest.importorskip("pyvista")
    from env_core import results3d as r3

    half = pv.Sphere(radius=1.0, theta_resolution=24, phi_resolution=24).clip("-y", origin=(0, 0, 0))
    half["v"] = np.asarray(half.points)[:, 1]
    v, t, a = r3.from_vtk(half, 1000, ["v"], "y")
    assert abs(v[:, 1].min() + v[:, 1].max()) < 1e-3 and np.allclose(a["v"], np.abs(v[:, 1]) / 1000, atol=1e-5)
    c = v[t].mean(1)
    n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    same = np.sign((n * c).sum(1))
    assert (same >= 0).all() and same.mean() > 0.9  # a clip leaves a few triangles without area


def test_curves_meet_and_results_become_a_view(tmp_path: Path):
    from env_core import results3d as r3, views
    from env_core.results_view import write_view

    x = np.linspace(0, 10, 11)
    assert r3.meet(x, 10 - x, x) == pytest.approx((5, 5))
    with pytest.raises(ValueError):
        r3.meet(x, x, x + 1)
    (tmp_path / "system.yaml").write_text("project: {name: T}\n", encoding="utf-8")
    write_view(tmp_path, "strength", "Strength", [_fea()], summary="Holds.", order=4)
    v = next(q for q in views.load(tmp_path) if q["id"] == "strength")
    assert v["kind"] == "page" and v["folder"] == "analysis" and not v["problems"]


def test_board_surface_is_even_closed_and_keeps_its_holes():
    from shapely.geometry import Point, box

    from env_core import results3d as r3

    plate = trimesh.creation.extrude_polygon(box(0, 0, 40, 20).difference(Point(20, 10).buffer(4)), 1.6)
    v, t = r3._sheet(np.asarray(plate.vertices) - [0, 0, 1.6], np.asarray(plate.faces), 1.6)
    m = trimesh.Trimesh(v, t)
    assert m.is_watertight and m.volume == pytest.approx(plate.volume, rel=0.02) and len(t) < 4000
    sharp, f = r3.crease(*(lambda b: (b.vertices, b.faces))(trimesh.creation.box([2, 1, 1])))
    assert len(sharp) == 24 and len(f) == 12


def test_streaks_run_with_the_air_also_above_the_start_point():
    import base64

    from env_core import results3d as r3

    g = pv.ImageData(dimensions=(12, 12, 40), spacing=(0.02, 0.02, 0.02))
    down = np.zeros((g.n_points, 3))
    down[:, 2] = -3.0
    down[:, 0] = 0.3
    g.point_data["U"] = down
    lines = r3.flow_lines(g, [[0.1, 0.1, 0.4]], longest=2.0, vmax=5)["lines"]
    assert len(lines) == 1  # upstream and downstream are one path
    p = np.frombuffer(base64.b64decode(lines[0]["points_b64"]), np.float32).reshape(-1, 3)
    assert (np.diff(p[:, 2]) < 0).all() and p[0, 2] > 700 and p[-1, 2] < 100
