"""Stress on every core gives the same answer, and a wrong answer doesn't get through."""

import shutil
from pathlib import Path

import pytest

import solvers.calculix_fea as fea

trimesh = pytest.importorskip("trimesh")
needs_ccx = pytest.mark.skipif(not shutil.which("ccx"), reason="CalculiX isn't on this machine")


@pytest.fixture(autouse=True)
def _here(monkeypatch) -> None:
    monkeypatch.setenv("VERIMENT_LOCAL_SOLVERS", "1")  # solve on this machine, not in the Docker image


def beam(out: Path):
    out.mkdir(exist_ok=True)
    m = trimesh.creation.box(extents=[100.0, 20.0, 10.0])
    m.apply_translation([50, 0, 0])
    return fea.run_calculix_fea(
        m, out, name="Beam", material="aluminum_6061_t6", mesh_size_mm=6.0,
        fixed_regions=[{"kind": "plane", "axis": "x", "side": "min", "tol_mm": 0.5}],
        load_regions=[{"kind": "plane", "axis": "x", "side": "max", "tol_mm": 0.5, "force_N": [0, 0, -100]}],
    )


@needs_ccx
def test_forces_balance_and_the_panel_says_so(tmp_path: Path) -> None:
    r = beam(tmp_path)
    assert r["force_balance"] is not None and r["force_balance"] < 1e-5
    assert "balance" in r["method"]["checked"]
    assert r["equation_solver"].startswith("PARDISO" if shutil.which("ccx-pardiso") else "SPOOLES, 1 core")


@needs_ccx
@pytest.mark.skipif(not shutil.which("ccx-pardiso"), reason="The faster CalculiX isn't built here")
def test_both_solvers_agree(tmp_path: Path, monkeypatch) -> None:
    fast = beam(tmp_path / "a")
    monkeypatch.setattr(fea, "_CONTAINER_CCX_PY", fea._CONTAINER_CCX_PY.replace("HAVE_PARDISO = _pardiso()", "HAVE_PARDISO = False"))
    slow = beam(tmp_path / "b")
    assert (fast["equation_solver"][:7], slow["equation_solver"]) == ("PARDISO", "SPOOLES, 1 core")
    assert fast["vm_max_MPa"] == pytest.approx(slow["vm_max_MPa"], rel=1e-5)
    assert fast["first_mode_hz"] == pytest.approx(slow["first_mode_hz"], rel=1e-5)


@needs_ccx
def test_a_wrong_answer_is_stopped(tmp_path: Path, monkeypatch) -> None:
    """Spoil one node's force, as a solver fault does, and the run has to stop."""
    spoil = "    left[np.asarray(fixed_idx, dtype=int)] = 0.0\n"
    assert spoil in fea._CONTAINER_CCX_PY
    monkeypatch.setattr(fea, "_CONTAINER_CCX_PY", fea._CONTAINER_CCX_PY.replace(spoil, "    left[:, 0] += 5.0\n" + spoil))
    with pytest.raises(Exception, match="balance"):
        beam(tmp_path)
