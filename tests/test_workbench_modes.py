"""The five workbench modes: what sits beside the 3D view must match the project's files, and never claim too much."""

from __future__ import annotations

import http.client
import json
import math
from pathlib import Path
import shutil
import subprocess

import pytest

from env_core import cad_model, harnesses, workbench_modes as wm
from env_core.live_viewer import register_project, resolve_project_live_dir
from env_core.workbench_server import start_workbench_server
from tests.test_part_edit import _sc

EYE = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def _wire(length: float, r: float = 2.0) -> dict:
    return {"size_mm": [length, 2 * r, 2 * r], "center_mm": [0, 0, 0], "closed": True,
            "volume_mm3": math.pi * r * r * length, "area_mm2": 2 * math.pi * r * length + 2 * math.pi * r * r}


WIRES = {"Wire_MotZ": _wire(300), "Wire_EndX": _wire(200), "Wire_EndY": _wire(500), "Wire_Trunk": _wire(700), "Frame": _wire(9)}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    _sc(root / "cad" / "parts" / "frame.sc", {"features": []})
    _sc(root / "cad" / "asm.sc", {
        "features": [
            {"id": 3, "type": "import", "component": 1, "name": "Q1_Frame", "body_names": ["Frame"], "components": [{"bodies": [0], "transform": EYE}]},
            {"id": 4, "type": "import", "component": 2, "name": "Harness", "body_names": [w for w in WIRES if w != "Frame"]},
            {"id": 5, "type": "import", "component": 3, "name": "Off", "body_names": ["Spare"], "suppressed": True},
        ],
        "links": {"1": {"feature": 3, "path": "parts/frame.sc"}, "2": {"feature": 4, "path": "parts/gone.sc"}},
    })
    (root / "docs").mkdir()
    (root / "system.yaml").write_text("project:\n  name: demo\nmechanical:\n  assembly_sc: cad/asm.sc\n", encoding="utf-8")
    return root


def _harness(root: Path, routes: str = "", rows: str = "H-MOTZ,400,2\nH-END,1100,1\n") -> dict:
    (root / "docs" / "order.csv").write_text("Harness_ID,Length_mm,Qty\n" + rows, encoding="utf-8")
    (root / "system.yaml").write_text("mechanical:\n  assembly_sc: cad/asm.sc\nharness:\n  routes: " + (routes or "{}") + "\n", encoding="utf-8")
    d = harnesses.load(root, WIRES)
    return {**d, "by": {h["id"]: h for h in d["harnesses"]}}


# --- Harnesses ---------------------------------------------------------------


@pytest.mark.parametrize("length, r", [(22, 1.2), (320, 1.95), (1500, 2.75), (5000, 0.5)])
def test_wire_length_comes_from_its_shape(length: float, r: float) -> None:
    w = _wire(length, r)
    assert harnesses.tube_length(w["volume_mm3"], w["area_mm2"]) == pytest.approx(length, rel=1e-3)


def test_things_that_are_not_wires_get_no_length() -> None:
    assert harnesses.tube_length(1000, 600) is None  # a 10 mm cube
    assert harnesses.tube_length(0, 5) is None
    assert harnesses.tube_length(10 * 1 * 300, 2 * (10 * 300 + 300 + 10), thinnest=1) is None  # a flat ribbon would read far too long


def test_routes_add_up_and_shared_bundles_count_for_each_harness(project: Path) -> None:
    h = _harness(project, "{H-MOTZ: [Wire_MotZ], H-END: {X: [Wire_EndX, Wire_Trunk], Y: [Wire_EndY, Wire_Trunk]}}")["by"]
    assert (h["H-MOTZ"]["routes"][0]["routed_mm"], h["H-MOTZ"]["state"]) == (300, "ok")
    assert [(r["name"], r["routed_mm"], r["state"]) for r in h["H-END"]["routes"]] == [("X", 900, "ok"), ("Y", 1200, "short")]
    assert h["H-END"]["state"] == "short"  # the longest copy decides


@pytest.mark.parametrize("cut, routed, state", [(1200, 1000, "ok"), (900, 1000, "short"), (1020, 1000, "close"), (985, 1000, "close"), (None, 1000, "unknown"), (900, None, "unknown")])
def test_length_is_not_judged_inside_the_measuring_error(cut, routed, state) -> None:
    assert harnesses.judge(cut, routed) == state


def test_a_name_match_or_a_missing_wire_is_never_judged(project: Path) -> None:
    d = _harness(project)
    g = d["by"]["H-MOTZ"]
    assert not g["routes"] or not g["routes"][0]["given"]
    assert g["state"] == "unknown"
    h = _harness(project, "{H-MOTZ: [Wire_MotZ, Wire_Gone]}")["by"]["H-MOTZ"]
    assert (h["state"], h["routes"][0]["missing"], h["routes"][0]["routed_mm"]) == ("unknown", ["Wire_Gone"], None)


def test_two_order_sheets_that_disagree_are_pointed_out(project: Path) -> None:
    (project / "docs" / "z_old.csv").write_text("Harness ID,Cut length (mm)\nH-MOTZ,650\n", encoding="utf-8")
    (project / "docs" / "bom.csv").write_text("Part,Qty\nScrew,4\n", encoding="utf-8")
    d = _harness(project)
    assert d["tables"] == ["docs/order.csv", "docs/z_old.csv"]
    assert d["by"]["H-MOTZ"]["conflicts"] == [{"source": "docs/z_old.csv", "cut_mm": 650.0}]


def test_table_outside_the_project_is_not_read(project: Path) -> None:
    (project.parent / "x.csv").write_text("Harness_ID,Length_mm\nH-1,5\n", encoding="utf-8")
    assert harnesses.find_tables(project, {"table": "../x.csv"}) == []


# --- Tree and checks ---------------------------------------------------------


def test_tree_lists_parts_with_their_files(project: Path) -> None:
    t = wm.product_tree(project, project / "cad" / "asm.sc")
    assert [(p["name"], p["part_file"], p["missing"]) for p in t] == [("Q1_Frame", "cad/parts/frame.sc", False), ("Harness", "cad/parts/gone.sc", True)]


def _cards(root: Path, cards: list, name: str = "grade_cards.json") -> Path:
    d = root / "reports" / "env_dossier"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(cards), encoding="utf-8")
    return d


def test_findings_point_at_real_parts_and_places(project: Path) -> None:
    card = {"check_id": "mech.x", "status": "WARN", "timestamp_utc": "2099-01-01T00:00:00Z", "culprits": [
        {"entity": "Frame", "message": "Empty bore at (7.0, 255.5, -22.0)", "severity": "WARN"},
        {"entity": "rule 7", "message": "`Q1_Frame` touches `Wire_MotZ`", "severity": "FAIL"},
        {"entity": "report.json", "message": "Old file (1, 2, 3)", "severity": "FAIL"},
    ]}
    d = _cards(project, [card, {"check_id": "mech.skipped", "status": "UNVERIFIED"}])
    (d / "coverage_report.json").write_text(json.dumps({"items": [{"check_id": c, "required": True} for c in ("mech.x", "mech.skipped", "mech.never")]}), encoding="utf-8")
    r = wm.checks(project, wm.product_tree(project, project / "cad" / "asm.sc"))
    assert [(f["bodies"], f["xyz_mm"]) for f in r["checks"][0]["findings"]] == [(["Frame"], [7.0, 255.5, -22.0]), (["Frame", "Wire_MotZ"], None), ([], None)]
    assert [c["check_id"] for c in r["checks"]] == ["mech.x"] and {n["check_id"] for n in r["never"]} == {"mech.skipped", "mech.never"}


def test_newest_subsystem_result_wins(project: Path) -> None:
    _cards(project, [{"check_id": "a", "status": "FAIL", "timestamp_utc": "2026-01-01"}], "subsystem_z_cards.json")
    _cards(project, [{"check_id": "a", "status": "PASS", "timestamp_utc": "2026-02-01"}], "subsystem_a_cards.json")
    assert [c["status"] for c in wm.checks(project, [])["checks"]] == ["PASS"]


# --- Changes and build progress ----------------------------------------------


@pytest.mark.skipif(not shutil.which("git"), reason="Git is not installed")
def test_git_state_covers_only_this_project(project: Path) -> None:
    top = project.parent / "repo"
    sub = top / "robot é"
    sub.mkdir(parents=True)

    def git(*a: str) -> None:
        subprocess.run(["git", "-C", str(top), "-c", "user.name=T", "-c", "user.email=t@example.com", *a], check=True, capture_output=True)

    git("init", "-b", "main")
    for n in ("arm.sc", "old name.sc", "gone.sc"):
        (sub / n).write_text(n * 20, encoding="utf-8")
    (top / "other.txt").write_text("x", encoding="utf-8")
    git("add", "-A")
    git("commit", "-m", "First")
    (sub / "arm.sc").write_text("changed", encoding="utf-8")
    (sub / "new.sc").write_text("n", encoding="utf-8")
    (sub / "gone.sc").unlink()
    git("mv", "robot é/old name.sc", "robot é/new name.sc")
    (top / "other.txt").write_text("y", encoding="utf-8")
    g = wm.git_state(sub)
    assert {(f["path"], f["kind"]) for f in g["files"]} == {("arm.sc", "changed"), ("new.sc", "new"), ("gone.sc", "deleted"), ("new name.sc", "renamed")}
    assert (g["branch"], g["commits"][0]["title"], sorted(g["commits"][0]["files"])) == ("main", "First", ["arm.sc", "gone.sc", "old name.sc"])
    assert g["to_send"] is None  # nothing to compare with


def test_project_without_git(project: Path) -> None:
    assert wm.git_state(project) == {"found": False} or shutil.which("git") is None


def test_ticked_steps_are_kept_per_guide(tmp_path: Path) -> None:
    wm.tick(tmp_path, "docs/a.md", "s1", True)
    wm.tick(tmp_path, "docs/b.md", "s1", True)
    wm.tick(tmp_path, "docs/a.md", "s1", False)
    assert [sorted(v) for v in wm.progress(tmp_path).values()] == [[], ["s1"]]
    for bad in (("docs/a.md", "../x"), ("", "s1"), (None, "s1"), ("docs/a.md", None)):
        with pytest.raises(ValueError):
            wm.tick(tmp_path, *bad, True)


# --- Server ------------------------------------------------------------------


def test_modes_over_http(project: Path) -> None:
    import trimesh

    _harness(project, "{H-MOTZ: [Rod]}")
    live = Path(resolve_project_live_dir(project))
    model = cad_model.find_models(project)[0]
    meshes = {"Rod": trimesh.creation.cylinder(2, 380, sections=128)}
    scene = {"bodies": [{"name": "Rod"}]}
    cad_model.add_measures(scene, meshes)
    p = cad_model._files(live, model["id"])[0]
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(scene), encoding="utf-8")
    pid = register_project(project)["id"]
    with start_workbench_server(port=19510, auto_port=True, background=True, write_lock=False) as srv:
        def call(method: str, path: str, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            conn.request(method, path if path.startswith("/assets") else f"/api/project/{pid}{path}", json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            conn.close()
            return r.status, raw if path.startswith("/assets") else json.loads(raw)

        assert call("GET", "/tree?model=nope")[1]["measures"]["Rod"]["size_mm"] == [4.0, 4.0, 380.0]
        h = call("GET", "/wiring")[1]["harnesses"][0]
        assert h["routes"][0]["routed_mm"] == pytest.approx(380, rel=0.02) and h["state"] == "ok"
        got = call("GET", "/checks")[1]
        assert (got["checks"], got["never"], got["requirements"]["total"]) == ([], [], 0) and got["requirements"]["problems"]
        assert call("GET", "/changes")[1]["edits"] == []
        assert call("POST", "/progress", {"guide": "docs/g.md", "step": "s1", "done": True})[0] == 200
        assert list(call("GET", "/progress")[1]["progress"]["docs/g.md"]) == ["s1"]
        assert call("POST", "/progress", {"guide": "docs/g.md", "step": "a/b", "done": True})[0] == 400
        assert call("GET", "/assets/modes.js")[0] == 200


def test_model_drawn_before_sizes_existed_is_drawn_again(project: Path, tmp_path: Path) -> None:
    m = cad_model.find_models(project)[0]
    scene_p, status_p = cad_model._files(tmp_path, m["id"])
    scene_p.parent.mkdir(parents=True)
    scene_p.write_text("{}", encoding="utf-8")
    st = {"state": "ready", "source_mtime": m["path"].stat().st_mtime}
    status_p.write_text(json.dumps(st), encoding="utf-8")
    assert cad_model.model_status(tmp_path, m)["state"] == "stale"
    status_p.write_text(json.dumps({**st, "drawn": cad_model.DRAWN}), encoding="utf-8")
    assert cad_model.model_status(tmp_path, m)["state"] == "ready"
