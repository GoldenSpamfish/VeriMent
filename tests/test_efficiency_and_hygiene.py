"""Regression tests for lazy solver loading, OpenFOAM core auto-sizing, and skill parity."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_lazy_load_all_solvers_skips_heavy_imports() -> None:
    """`solvers.load_all_solvers()` must register all built-ins without eagerly importing trimesh/matplotlib/mujoco."""
    code = (
        "import sys, time; "
        "t0 = time.perf_counter(); "
        "from solvers import load_all_solvers; "
        "from env_core.registry import REGISTRY; "
        "load_all_solvers(); "
        "dt_ms = (time.perf_counter() - t0) * 1000.0; "
        "heavy = [m for m in ('trimesh', 'matplotlib', 'mujoco') if m in sys.modules]; "
        "assert not heavy, f'Eagerly imported heavy libs: {heavy}'; "
        "assert REGISTRY.has_solver_for('mech.thin_wall_sharp_edges'); "
        "assert REGISTRY.has_solver_for('rov.cfd_rans_drag'); "
        "assert REGISTRY.has_solver_for('sw.stack_compatibility_and_observability'); "
        "assert len(REGISTRY.all_specs()) >= 20; "
        "spec = REGISTRY.get('software_stack_audit'); "
        "assert callable(spec.fn); "
        "print(f'LAZY_LOAD_MS={dt_ms:.1f}')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Lazy load check failed:\n{proc.stdout}\n{proc.stderr}"
    assert "LAZY_LOAD_MS=" in proc.stdout


def test_openfoam_default_n_procs_avoids_smt_oversubscription(monkeypatch) -> None:
    from solvers.openfoam_drag import default_openfoam_n_procs

    monkeypatch.delenv("VERIMENT_CFD_PROCS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    assert default_openfoam_n_procs() == 6

    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    assert default_openfoam_n_procs() == 16

    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert default_openfoam_n_procs() == 2

    monkeypatch.setenv("VERIMENT_CFD_PROCS", "4")
    assert default_openfoam_n_procs() == 4


def test_plugin_and_claude_skills_in_sync() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "sync_skills.py"), "--check"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Skill parity failed:\n{proc.stdout}\n{proc.stderr}"
    assert not (REPO_ROOT / "skills").exists(), "Legacy top-level skills/ folder should stay removed"
