"""A check that could not look must say so, and a check must judge the right thing."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import trimesh

from env_core import backends
from env_core.schema import DesignIR, Status
from solvers import eda_kicad
from solvers.integrity_audit import run_artifact_provenance_audit
from solvers.thin_wall_audit import analyze_mesh


def test_a_board_from_a_newer_kicad_is_not_called_broken(tmp_path: Path, monkeypatch) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text('(kicad_pcb\n\t(version 20260206)\n\t(generator "pcbnew")\n\t(generator_version "10.0")\n', encoding="utf-8")
    cli = tmp_path / "kicad-cli"
    cli.write_text("#!/bin/sh\necho 7.0.11\n", encoding="utf-8")
    cli.chmod(0o755)
    if os.name == "nt":
        monkeypatch.setattr(eda_kicad.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "7.0.11"})())
    assert "KiCad 10" in eda_kicad._needs_newer_kicad(cli, [board]) and "KiCad 7" in eda_kicad._needs_newer_kicad(cli, [board])
    board.write_text('(kicad_pcb (version 20221018) (generator pcbnew)\n', encoding="utf-8")
    assert eda_kicad._needs_newer_kicad(cli, [board]) == ""


def test_a_sheet_metal_report_is_compared_with_its_own_part(tmp_path: Path) -> None:
    d = tmp_path / "manufacturing" / "sendcutsend"
    d.mkdir(parents=True)
    for name, age in (("02_a_dfm_report.json", 5000), ("02_a_5052_0080in.step", 6000), ("02_b_dfm_report.json", 5000), ("02_b_5052_0080in.step", 0)):
        f = d / name
        f.write_text("{}", encoding="utf-8")
        t = 1_700_000_000 - age
        os.utime(f, (t, t))
    (tmp_path / "system.yaml").write_text("project: {id: t, name: T}\n", encoding="utf-8")
    cards = run_artifact_provenance_audit(DesignIR.load(tmp_path / "system.yaml"), tmp_path / "out")
    stale = [c.entity for card in cards for c in card.culprits if c.entity.startswith("StaleSendCutSend")]
    assert stale == ["StaleSendCutSend:02_b_dfm_report.json"]


def test_a_short_bridge_is_fine_but_a_ledge_is_not() -> None:
    block = trimesh.creation.box(extents=[120.0, 40.0, 40.0])
    slot = trimesh.creation.box(extents=[10.0, 60.0, 20.0])
    slot.apply_translation([0.0, 0.0, -8.0])
    bridge = trimesh.boolean.difference([block, slot], engine="manifold")
    r = analyze_mesh(bridge, "Bridge", policy={"sharp_corner_warn_len_mm": 1e6})
    assert r["flat_ceiling_area_mm2"] == 0.0 and abs(r["bridge_area_mm2"] - 400.0) < 1.0
    shelf = trimesh.creation.box(extents=[10.0, 40.0, 10.0])
    shelf.apply_translation([65.0, 0.0, 15.0])
    ledge = trimesh.boolean.union([block, shelf], engine="manifold")
    r = analyze_mesh(ledge, "Ledge", policy={"sharp_corner_warn_len_mm": 1e6})
    assert r["bridge_area_mm2"] == 0.0 and r["flat_ceiling_area_mm2"] > 390.0


def test_solvers_run_here_only_when_asked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VERIMENT_LOCAL_SOLVERS", raising=False)
    monkeypatch.setattr(backends, "MACHINE", tmp_path / "machine")  # not what setup_cloud.sh wrote on this computer
    assert backends.local_solvers() is False


def test_retention_that_saw_no_parts_is_unverified(tmp_path: Path, monkeypatch) -> None:
    from cad_adapters.solidcraft import adapter

    (tmp_path / "system.yaml").write_text("project: {id: t, name: T}\nmechanical: {reports: {retention_audit: r.json}}\n", encoding="utf-8")
    (tmp_path / "r.json").write_text('{"pass": true, "counts": {"structural_bodies": 0}}', encoding="utf-8")
    cards = adapter.SolidCraftAdapter().run_cad_checks(DesignIR.load(tmp_path / "system.yaml"), tmp_path)
    assert [c.status for c in cards if c.check_id == "mech.retention_graph"] == [Status.UNVERIFIED]


def test_a_gap_under_a_screw_is_found() -> None:
    from env_core import mate_gap

    def body(m: trimesh.Trimesh):
        return m.vertices, None, m.faces

    def plate(z0: float, z1: float, hole: float) -> trimesh.Trimesh:
        p = trimesh.creation.box(extents=[20, 20, z1 - z0])
        h = trimesh.creation.cylinder(radius=hole / 2, height=50)
        p.apply_translation([0, 0, (z0 + z1) / 2])
        return trimesh.boolean.difference([p, h], engine="manifold")

    head = trimesh.creation.cylinder(radius=2.75, height=3)
    head.apply_translation([0, 0, 11.5])
    shank = trimesh.creation.cylinder(radius=1.5, height=11)
    shank.apply_translation([0, 0, 5.0])
    bolt = body(trimesh.boolean.union([head, shank], engine="manifold"))
    snug = mate_gap.check({"Bolt_1": bolt, "Top": body(plate(6, 10, 3.4)), "Base": body(plate(-4, 6, 2.6))})
    assert snug["measured"] == 1 and snug["loose"] == []
    open_ = mate_gap.check({"Bolt_1": bolt, "Top": body(plate(6, 10, 3.4)), "Base": body(plate(-4, 5, 2.6))})
    assert [(g["after"], g["before"], g["mm"]) for g in open_["loose"]] == [("Top", "Base", 1.0)]
    assert mate_gap.check({"Bolt_1": bolt})["nothing"] == ["Bolt_1"]


def test_the_reviewers_traps_are_closed() -> None:
    """Each of these once passed: a far gap, a screw with no thread, an open alcove, and supports sealed inside."""
    from env_core import mate_gap

    def body(m: trimesh.Trimesh):
        return m.vertices, None, m.faces

    def plate(z0: float, z1: float, hole: float) -> trimesh.Trimesh:
        p = trimesh.creation.box(extents=[20, 20, z1 - z0])
        h = trimesh.creation.cylinder(radius=hole / 2, height=80)
        p.apply_translation([0, 0, (z0 + z1) / 2])
        return trimesh.boolean.difference([p, h], engine="manifold")

    head = trimesh.creation.cylinder(radius=2.75, height=3)
    head.apply_translation([0, 0, 11.5])
    shank = trimesh.creation.cylinder(radius=1.5, height=30)
    shank.apply_translation([0, 0, -4.5])
    screw = trimesh.boolean.union([head, shank], engine="manifold")
    tilt = trimesh.transformations.rotation_matrix(0.52, [0.7, 0.7, 0])
    for turn in (np.eye(4), tilt):
        s, top, low = (m.copy().apply_transform(turn) for m in (screw, plate(6, 10, 3.4), plate(-20, -2, 2.6)))
        far = mate_gap.check({"Bolt_1": body(s), "Top": body(top), "Base": body(low)})
        assert [round(g["mm"], 1) for g in far["loose"]] == [8.0]
        assert mate_gap.check({"Bolt_1": body(s), "Top": body(top)})["single"] == ["Bolt_1"]

    quiet = {"sharp_corner_warn_len_mm": 1e6}
    block = trimesh.creation.box(extents=[240.0, 60.0, 60.0])
    alcove = trimesh.creation.box(extents=[200.0, 10.0, 30.0])
    alcove.apply_translation([0.0, 25.1, 0.0])
    assert analyze_mesh(trimesh.boolean.difference([block, alcove], engine="manifold"), "Alcove", policy=quiet)["flat_ceiling_area_mm2"] > 1900
    room = trimesh.creation.box(extents=[100.0, 40.0, 30.0])
    sealed = trimesh.boolean.difference([block, room], engine="manifold")
    assert analyze_mesh(sealed, "Sealed", policy={**quiet, "_print_up": [0, 0, 1], "_print_supports": True})["status"] == "FAIL"


def test_docker_without_our_image_uses_the_solvers_here(tmp_path, monkeypatch):
    """GitHub's machines, and some cloud ones, have Docker running but not the image, which can't be downloaded."""
    monkeypatch.setenv("VERIMENT_LOCAL_SOLVERS", "1")
    monkeypatch.setattr(backends.shutil, "which", lambda n, **_k: f"/usr/bin/{n}")
    monkeypatch.setattr(backends, "_run_quick", lambda args, **_k: (0, "" if "images" in args else "27.0"))
    monkeypatch.setattr(backends, "_run_here", lambda command, *_a: command)
    assert backends.run_in_docker("ccx job", tmp_path) == "ccx job"
