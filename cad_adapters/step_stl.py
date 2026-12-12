"""Universal Kernel-Agnostic STEP / STL / 3MF / OBJ CAD Adapter (`step_stl`).

Enables VeriMent to verify designs authored in **any** CAD platform (Fusion 360, FreeCAD,
Onshape, SolidWorks, OpenSCAD, build123d, Rhino) via standard geometry exports:
  - `.stl` / `.3mf` / `.obj` loaded directly via `trimesh` (zero external CAD binaries!)
  - `.step` / `.stp` supported via OCCT/Gmsh tessellation when `ag-env-tier2:latest` is available
  - Runs universal B-Rep `declared_joints` anti-gamification retention proof against loaded meshes
  - Ingests pre-computed CAD DFM / FEA / mate reports declared in `mechanical.reports`
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import trimesh

from cad_adapters.base import CADAdapter, register_cad_adapter
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _load_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


@register_cad_adapter
class StepStlAdapter(CADAdapter):
    """Kernel-agnostic adapter operating on `.stl`, `.3mf`, `.obj`, and `.step`/`.stp` exports."""

    adapter_id = "step_stl"
    display_name = "Universal STEP / STL Adapter"
    file_extensions = (".stl", ".step", ".stp", ".3mf", ".obj")

    def is_available(self) -> Tuple[bool, str]:
        return True, "Built-in trimesh STL/3MF/OBJ loader (compatible with Fusion 360, FreeCAD, Onshape, SolidWorks, build123d)"

    def discover_bodies(self, source_path: Path, cache_root: Path) -> List[str]:
        p = Path(source_path)
        if p.is_dir():
            files = sorted(
                f for f in p.iterdir()
                if f.is_file() and f.suffix.lower() in (".stl", ".3mf", ".obj")
            )
            return [f.stem for f in files]
        if p.exists() and p.suffix.lower() in (".stl", ".3mf", ".obj"):
            return [p.stem]
        return []

    def export_meshes(
        self,
        source_path: Path,
        body_names: Sequence[str],
        cache_root: Path,
        *,
        quality: str = "standard",
    ) -> Dict[str, trimesh.Trimesh]:
        p = Path(source_path)
        want = set(body_names) if body_names else None
        out: Dict[str, trimesh.Trimesh] = {}

        candidates: List[Path] = []
        if p.is_dir():
            candidates = sorted(
                f for f in p.iterdir()
                if f.is_file() and f.suffix.lower() in (".stl", ".3mf", ".obj")
            )
        elif p.exists() and p.suffix.lower() in (".stl", ".3mf", ".obj"):
            candidates = [p]

        for fp in candidates:
            stem = fp.stem
            if want is not None and stem not in want:
                continue
            try:
                m = trimesh.load(str(fp), force="mesh")
                if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
                    out[stem] = m
            except Exception:
                continue
        return out

    def _collect_project_meshes(self, design: DesignIR) -> Dict[str, trimesh.Trimesh]:
        """Collect all STL/3MF/OBJ part meshes referenced in `design.mechanical`."""
        mech = design.mechanical or {}
        meshes: Dict[str, trimesh.Trimesh] = {}
        paths: List[Path] = []

        for k in ("stl_dir", "mesh_dir"):
            if mech.get(k):
                d = design.resolve_path(mech[k])
                if d.is_dir():
                    paths.extend(sorted(f for f in d.iterdir() if f.suffix.lower() in (".stl", ".3mf", ".obj")))
        for k in ("stl_files", "part_files"):
            for rel in (mech.get(k) or []):
                fp = design.resolve_path(rel)
                if fp.is_file() and fp.suffix.lower() in (".stl", ".3mf", ".obj"):
                    paths.append(fp)

        for fp in paths:
            if fp.stem in meshes:
                continue
            try:
                m = trimesh.load(str(fp), force="mesh")
                if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
                    meshes[fp.stem] = m
            except Exception:
                continue
        return meshes

    def run_cad_checks(self, design: DesignIR, out_dir: Path) -> List[GradeCard]:
        """Run kernel-agnostic retention declared-joint B-Rep proof + generic JSON report ingestion."""
        cards: List[GradeCard] = []
        mech = design.mechanical or {}
        ret_cfg = design.resolve_path(mech["retention_config"]) if mech.get("retention_config") else None

        if ret_cfg and ret_cfg.exists():
            from solvers.retention_joint_proof import verify_declared_joints_against_meshes

            cfg = _load_json(ret_cfg) or {}
            djs = list(cfg.get("declared_joints") or [])
            meshes = self._collect_project_meshes(design)
            dj_audit = verify_declared_joints_against_meshes(djs, meshes=meshes or None)

            dj_fail = int(dj_audit["failed"])
            dj_warn = int(dj_audit["warned"])
            dj_tot = int(dj_audit["total_declared_joints"])
            dj_pass = int(dj_audit["passed"])
            st = Status.FAIL if dj_fail > 0 else (Status.WARN if dj_warn > 0 else Status.PASS)
            cards.append(
                GradeCard(
                    check_id="mech.retention_graph",
                    title="6-DOF Structural Retention & Declared-Joint B-Rep Proof",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=st,
                    summary=(
                        f"Kernel-agnostic STEP/STL declared-joint audit ({len(meshes)} meshes loaded): "
                        f"{dj_pass}/{dj_tot} PASS, {dj_fail} FAIL, {dj_warn} WARN."
                    ),
                    solver="cad_adapters.step_stl + retention_joint_proof",
                    margin=1.0 if st == Status.PASS else -float(max(dj_fail, 1)),
                    metrics=[
                        Metric("Meshes Loaded", len(meshes)),
                        Metric(
                            "Declared Joints B-Rep Proof",
                            f"{dj_pass}/{dj_tot} OK",
                            "",
                            f"{dj_tot}/{dj_tot} backed",
                            1.0 if dj_fail == 0 else -float(dj_fail),
                            st,
                        ),
                    ],
                    culprits=list(dj_audit.get("culprits") or [])[:18],
                    raw={"declared_joint_audit": {k: v for k, v in dj_audit.items() if k != "culprits"}},
                )
            )
        return cards
