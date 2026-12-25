"""Changing a dimension from the workbench: preview writes nothing, apply is all or nothing, undo never erases later work."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import time
import zipfile

import pytest

from env_core import cad_model, check_freshness, part_edit
from env_core.live_viewer import register_project, resolve_project_live_dir
from env_core.workbench_server import start_workbench_server

EYE = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def _sc(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("document.json", json.dumps(doc))


def _box(height: float, name: str = "Base", closed: bool = True) -> dict:
    import trimesh

    m = trimesh.creation.box((20, 30, height))
    return {"name": name, "positions": m.vertices.tolist(), "closed": closed, "faces": [{"triangles": m.faces.tolist()}]}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    _sc(root / "cad" / "parts" / "base.sc", {"features": [{"id": 5, "type": "extrude", "name": "Floor", "body_names": ["Base"], "param_names": ["d2"]}], "params": [{"name": "d1", "expr": "8 mm"}]})
    _sc(root / "cad" / "asm.sc", {
        "features": [{"id": 3, "type": "import", "component": 1, "body_names": ["Base_1"], "components": [{"bodies": [0], "transform": EYE}]}],
        "links": {"1": {"feature": 3, "path": "parts/base.sc", "source_names": ["Base"]}},
        "occurrences": [{"component": 1, "parent": 0, "transform": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [100, 0, 0, 1]]}],
    })
    (root / "system.yaml").write_text("project:\n  name: demo\nmechanical:\n  assembly_sc: cad/asm.sc\n", encoding="utf-8")

    def snapshot(part, out, changes):
        h = float(changes.get("d1", "8 mm").split()[0])
        return {"bodies": [_box(max(h, 0.1), closed=h > 0)], "failures": []}

    def run(sc_in, sc_out, command, params):
        sc_out.write_bytes(sc_in.read_bytes() + command.encode())  # bytes after a zip's end are harmless
        return {}

    monkeypatch.setattr(part_edit, "_snapshot", snapshot)
    monkeypatch.setattr(part_edit, "_run", run)
    return root


def _files(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".sc_backups" not in p.parts and ".veriment" not in p.parts}


def _preview(root: Path, value: str = "14 mm") -> dict:
    return part_edit.preview(root, part_edit.resolve_part(root, "cad/parts/base.sc"), {"d1": value})


# --- Preview and apply -------------------------------------------------------


def test_preview_shows_the_new_shape_and_writes_nothing(project: Path) -> None:
    before = _files(project)
    r = _preview(project)
    assert r["before"]["Base"]["size_mm"] == [20, 30, 8] and r["after"]["Base"]["size_mm"] == [20, 30, 14]
    assert r["changes"] == [{"param": "d1", "old": "8 mm", "new": "14 mm"}]
    assert (r["blockers"], r["assemblies"]) == ([], ["cad/asm.sc"])
    assert [[b["name"] for b in s["bodies"]] for s in r["scenes"]] == [["Base_1"]]
    assert _files(project) == before


def test_apply_then_undo_restores_every_file(project: Path, tmp_path: Path) -> None:
    live, before = tmp_path / "live", _files(project)
    edit = part_edit.apply(project, live, _preview(project))
    changed = {k for k, v in _files(project).items() if v != before.get(k)}
    assert changed == {"cad/parts/base.sc", "cad/asm.sc"}
    note = " ".join(p.read_text(encoding="utf-8") for p in live.rglob("*.json") if "steer" in str(p))
    assert "d1 from 8 mm to 14 mm" in note
    part_edit.undo(project, live, edit["id"])
    assert _files(project) == before
    assert part_edit.history(live)[0]["undone"]
    with pytest.raises(part_edit.EditError):
        part_edit.undo(project, live, edit["id"])


def test_failure_in_the_assembly_puts_the_part_back(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before, done, ok = _files(project), _preview(project), part_edit._run

    def run(sc_in, sc_out, command, params):
        r = ok(sc_in, sc_out, command, params)
        return {"failed": ["Base_1"]} if command == "component.update_links" else r

    monkeypatch.setattr(part_edit, "_run", run)
    with pytest.raises(part_edit.EditError, match="asm.sc could not take"):
        part_edit.apply(project, tmp_path / "live", done)
    assert _files(project) == before and part_edit.history(tmp_path / "live") == []


def test_undo_that_fails_halfway_changes_nothing(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    edit = part_edit.apply(project, tmp_path / "live", _preview(project))
    applied, real = _files(project), os.replace

    def replace(a, b):
        if Path(b).name == "asm.sc":
            raise PermissionError("open in SolidCraft")
        return real(a, b)

    with monkeypatch.context() as m:
        m.setattr(part_edit.os, "replace", replace)
        with pytest.raises(PermissionError):
            part_edit.undo(project, tmp_path / "live", edit["id"])
    assert _files(project) == applied
    part_edit.undo(project, tmp_path / "live", edit["id"])


@pytest.mark.parametrize("name", ["cad/parts/base.sc", "cad/asm.sc"])
def test_undo_never_erases_later_work(project: Path, tmp_path: Path, name: str) -> None:
    edit = part_edit.apply(project, tmp_path / "live", _preview(project))
    with open(project / name, "ab") as f:
        f.write(b"later work")
    after = _files(project)
    with pytest.raises(part_edit.EditError, match="has changed since"):
        part_edit.undo(project, tmp_path / "live", edit["id"])
    assert _files(project) == after


def test_apply_needs_a_working_and_current_preview(project: Path, tmp_path: Path) -> None:
    broken = _preview(project, "0 mm")
    assert broken["blockers"] == ["Base is no longer a closed solid"]
    with pytest.raises(part_edit.EditError, match="breaks the part"):
        part_edit.apply(project, tmp_path / "live", broken)
    done = _preview(project)
    with open(project / "cad" / "parts" / "base.sc", "ab") as f:
        f.write(b"x")
    with pytest.raises(part_edit.EditError, match="Preview it again"):
        part_edit.apply(project, tmp_path / "live", done)


@pytest.mark.parametrize("rel", ["../outside.sc", "system.yaml", "cad/parts/none.sc", "", None])
def test_only_part_files_inside_the_project(project: Path, rel) -> None:
    _sc(project.parent / "outside.sc", {})
    with pytest.raises(part_edit.EditError):
        part_edit.resolve_part(project, rel)


@pytest.mark.parametrize("raw", [None, {}, [], {"d1": ""}, {"d1; x": "1"}, {"d1": "1 mm\" --out x"}, {"--in": "3"}, {"d1": "9" * 90}])
def test_odd_values_are_refused(raw) -> None:
    with pytest.raises(part_edit.EditError):
        part_edit.clean_changes(raw)


def test_unknown_dimension_is_refused(project: Path) -> None:
    with pytest.raises(part_edit.EditError, match="no dimension called d7"):
        part_edit.preview(project, project / "cad" / "parts" / "base.sc", {"d7": "3 mm"})


def test_compare_names_what_breaks() -> None:
    b = {"size_mm": [1, 1, 1], "volume_mm3": 1.0, "faces": 6, "closed": True}
    assert part_edit.compare({"A": b}, {}, [])[0] == ["A disappears"]
    assert part_edit.compare({"A": b}, {"A": b, "B": b}, [])[0] == ["A new separate body appears: B"]
    assert "Fillet" in part_edit.compare({"A": b}, {"A": b}, [{"feature_name": "Fillet"}])[0][0]
    blockers, warnings = part_edit.compare({"A": b}, {"A": {**b, "faces": 5}}, [])
    assert not blockers and "6 to 5 faces" in warnings[0]


def test_real_solidcraft_edit(tmp_path: Path) -> None:
    """Guards against SolidCraft changing how it rebuilds a part from a new value."""
    from cad_adapters.solidcraft.engine.sc_client import cmd, new_component, resolve_solidcraft_exe, run_script

    try:
        resolve_solidcraft_exe()
    except (FileNotFoundError, RuntimeError):
        pytest.skip("SolidCraft is not installed")
    root = tmp_path / "p"
    sc = root / "plate.sc"
    root.mkdir()
    run_script(
        [
            new_component("Plate", grounded=True),
            cmd("sketch.create", plane="XY", name="Sk"),
            cmd("sketch.rectangle.two_point", p0=[-20.0, -15.0], p1=[20.0, 15.0]),
            cmd("sketch.finish"),
            cmd("solid.extrude", distance="10 mm", operation="new", body_name="Plate", name="Plate_Ext"),
        ],
        save_file=sc, backup=False, track_baseline=False, timeout=120,
    )
    before = sc.read_bytes()
    from env_core import cad_context

    doc = cad_context._document(sc)
    name = next(f for f in doc["features"] if f.get("type") == "extrude")["param_names"][0]
    done = part_edit.preview(root, sc, {name: "14 mm"})
    assert done["after"]["Plate"]["size_mm"] == [40, 30, 14] and not done["blockers"] and sc.read_bytes() == before
    edit = part_edit.apply(root, tmp_path / "live", done)
    info, _ = part_edit._measure(part_edit._snapshot(sc, tmp_path / "o.json", {}))
    assert info["Plate"]["size_mm"] == [40, 30, 14]
    part_edit.undo(root, tmp_path / "live", edit["id"])
    assert sc.read_bytes() == before


# --- Which checks to run again -----------------------------------------------


def _card(check_id: str, when: str = "2020-01-01T00:00:00Z", status: str = "PASS") -> dict:
    return {"check_id": check_id, "title": check_id, "status": status, "timestamp_utc": when}


def test_recorded_run_flags_only_checks_whose_cad_changed(project: Path) -> None:
    out = project / "reports" / "env_dossier"
    out.mkdir(parents=True)
    check_freshness.record(out, check_freshness.fingerprint(project), ["mech.fea", "elec.kicad", "elec.thermal_enclosure"])
    cards = [_card("mech.fea"), _card("elec.kicad"), _card("elec.thermal_enclosure"), _card("mech.other", status="SKIPPED")]
    for p in project.rglob("*.sc"):
        os.utime(p)  # a new date alone, as after a clone, changes nothing
    assert check_freshness.outdated(project, cards) == []
    with open(project / "cad" / "parts" / "base.sc", "ab") as f:
        f.write(b"x")
    r = check_freshness.outdated(project, cards)
    assert [(x["check_id"], x["changed"], x["sure"]) for x in r] == [(c, ["cad/parts/base.sc"], True) for c in ("mech.fea", "elec.thermal_enclosure")]


def test_results_with_no_record_are_judged_by_date(project: Path) -> None:
    r = check_freshness.outdated(project, [_card("mech.old"), _card("mech.new", "2099-01-01T00:00:00Z"), _card("mech.undated", "")])
    assert [(x["check_id"], x["sure"]) for x in r] == [("mech.old", False)]


def test_undo_makes_recorded_results_current_again(project: Path, tmp_path: Path) -> None:
    out = project / "reports" / "env_dossier"
    out.mkdir(parents=True)
    check_freshness.record(out, check_freshness.fingerprint(project), ["mech.fea"])
    edit = part_edit.apply(project, tmp_path / "live", _preview(project))
    assert check_freshness.outdated(project, [_card("mech.fea")])
    part_edit.undo(project, tmp_path / "live", edit["id"])
    assert check_freshness.outdated(project, [_card("mech.fea")]) == []


# --- Server ------------------------------------------------------------------


def test_edit_over_http(project: Path) -> None:
    out = project / "reports" / "env_dossier"
    out.mkdir(parents=True)
    pid = register_project(project)["id"]
    before = _files(project)
    with start_workbench_server(port=19470, auto_port=True, background=True, write_lock=False) as srv:
        def call(method: str, path: str, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            conn.request(method, f"/api/project/{pid}{path}", json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            conn.close()
            return r.status, json.loads(raw)

        def finish(path: str, body: dict):
            code, r = call("POST", path, body)
            assert code == 202
            for _ in range(200):
                j = call("GET", f"/edit/{r['job']}")[1]
                if j["state"] != "working":
                    return r["job"], j
                time.sleep(0.05)
            raise AssertionError("the job never finished")

        assert finish("/edit", {"part_file": "../x.sc", "changes": {"d1": "3"}})[1]["error"] == "That part file is not in this project"
        assert finish("/edit/nope/apply", {})[1]["error"] == "Preview the change first"
        jid, j = finish("/edit", {"part_file": "cad/parts/base.sc", "changes": {"d1": "14 mm"}})
        assert j["state"] == "done" and j["result"]["after"]["Base"]["size_mm"][2] == 14
        assert _files(project) == before
        edit = finish(f"/edit/{jid}/apply", {})[1]["result"]
        assert call("GET", "/edits")[1]["edits"][0]["id"] == edit["id"]
        assert finish(f"/edits/{edit['id']}/undo", {})[1]["state"] == "done"
        assert _files(project) == before
        assert call("GET", "/edit/nope")[0] == 404 and call("POST", "/edit/a/b/c", {})[0] == 404


def test_changed_cad_takes_a_go_back(project: Path) -> None:
    out = project / "reports" / "env_dossier"
    out.mkdir(parents=True)
    assert resolve_project_live_dir(project) and cad_model.find_models(project)
    (out / "grade_cards.json").write_text(json.dumps([{**_card("mech.fea", "2099-01-01T00:00:00Z"), "domain": "mechanical", "summary": "ok"}]), encoding="utf-8")
    (out / "coverage_report.json").write_text('{"verdict": "GO"}', encoding="utf-8")
    check_freshness.record(out, check_freshness.fingerprint(project), ["mech.fea"])
    pid = register_project(project)["id"]

    def health(port: int) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", f"/api/project/{pid}/overview")
        body = json.loads(conn.getresponse().read())
        conn.close()
        return body["health_summary"]

    with start_workbench_server(port=19490, auto_port=True, background=True, write_lock=False) as srv:
        first = health(srv.port)
        assert (first["verdict"], first["outdated"]) == ("GO", [])
        with open(project / "cad" / "parts" / "base.sc", "ab") as f:
            f.write(b"x")
        second = health(srv.port)
        assert second["verdict"] == "CONDITIONAL_GO" and [o["check_id"] for o in second["outdated"]] == ["mech.fea"]
