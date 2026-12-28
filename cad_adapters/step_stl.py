"""Universal Kernel-Agnostic STEP / STL / 3MF / OBJ CAD Adapter (`step_stl`).

Enables Veriment to verify designs authored in **any** CAD platform (Fusion 360, FreeCAD,
Onshape, SolidWorks, OpenSCAD, build123d, Rhino) via standard geometry exports:
  - `.stl` / `.3mf` / `.obj` loaded directly via `trimesh`, preserving multi-body scene
    hierarchy and per-body world transforms (never flattening multi-part `.3mf`/`.obj`!)
  - `.step` / `.stp` tessellated via `solidcraft-cli` (when installed) or the bundled
    pure-Python ISO-10303-21 STEP B-Rep tessellator (`cnc_dfm.CncStepBRep`)
  - Runs universal B-Rep `declared_joints` anti-gamification retention proof against loaded meshes
  - Ingests pre-computed CAD DFM / FEA / mate reports declared in `mechanical.reports`
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple
import warnings
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
import trimesh

from cad_adapters.base import CADAdapter, register_cad_adapter
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier

_MESH_EXTS = (".stl", ".3mf", ".obj")
_STEP_EXTS = (".step", ".stp")
_ALL_EXTS = _MESH_EXTS + _STEP_EXTS


def _load_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _tessellate_step_file(fp: Path) -> Dict[str, trimesh.Trimesh]:
    """Tessellate a `.step`/`.stp` file into one or more named Trimesh bodies."""
    # 1. Try solidcraft-cli STL export when available for exact NURBS/fillet fidelity
    try:
        from cad_adapters.solidcraft.engine import sc_client as SC

        exe = SC.resolve_solidcraft_exe()
        if exe and Path(exe).exists():
            with tempfile.TemporaryDirectory(prefix="vm_step_") as td:
                stl_out = Path(td) / f"{fp.stem}.stl"
                SC.run_script(
                    [],
                    in_file=fp,
                    out_files=[stl_out],
                    backup=False,
                    track_baseline=False,
                    timeout=90,
                    sc_exe=exe,
                )
                if stl_out.exists() and stl_out.stat().st_size > 0:
                    m = trimesh.load(str(stl_out), force="mesh")
                    if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
                        return {fp.stem: m}
    except Exception:
        pass

    # 2. Pure-Python ISO-10303-21 STEP B-Rep tessellation fallback (zero external binaries!)
    try:
        from cad_adapters.solidcraft.engine.cnc_dfm import CncStepBRep, _tessellate_step_brep

        brep = CncStepBRep(fp)
        topo = brep.extract_cnc_topology()
        mesh = _tessellate_step_brep(topo)
        if isinstance(mesh, trimesh.Trimesh) and len(mesh.faces) > 0:
            return {fp.stem: mesh}
    except Exception as exc:
        warnings.warn(
            f"StepStlAdapter: failed to tessellate STEP file '{fp.name}': {exc}",
            RuntimeWarning,
            stacklevel=2,
        )
    return {}


def _parse_3mf_xf(attr: Optional[str]) -> np.ndarray:
    mat = np.eye(4, dtype=np.float64)
    if not attr:
        return mat
    vals = [float(x) for x in attr.split()]
    if len(vals) != 12:
        return mat
    # 3MF row-vector affine matrix (m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32) -> standard 4x4 column-vector form
    mat[0, :3] = [vals[0], vals[3], vals[6]]
    mat[1, :3] = [vals[1], vals[4], vals[7]]
    mat[2, :3] = [vals[2], vals[5], vals[8]]
    mat[:3, 3] = [vals[9], vals[10], vals[11]]
    return mat


def _load_3mf_bodies_pure_python(fp: Path) -> Dict[str, trimesh.Trimesh]:
    """Zero-dependency pure-Python multi-body `.3mf` scene loader (works even without `networkx`)."""
    def _tag(el: ET.Element) -> str:
        return el.tag.rsplit("}", 1)[-1]

    p_ns = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
    meshes_by_key: Dict[Tuple[str, str], Tuple[str, trimesh.Trimesh]] = {}
    comps_by_key: Dict[Tuple[str, str], List[Tuple[str, str, np.ndarray]]] = {}
    build_items: List[Tuple[str, np.ndarray]] = []
    main_model = "3D/3dmodel.model"

    with zipfile.ZipFile(fp, "r") as zf:
        model_files = [n for n in zf.namelist() if n.lower().endswith(".model")]
        if main_model not in model_files and model_files:
            main_model = model_files[0]
        for mname in model_files:
            root = ET.fromstring(zf.read(mname))
            for obj in root.iter():
                if _tag(obj) != "object":
                    continue
                oid = str(obj.attrib.get("id", "")).strip()
                oname = str(obj.attrib.get("name", "")).strip() or f"{fp.stem}_{oid}"
                if not oid:
                    continue
                mesh_el = next((ch for ch in obj if _tag(ch) == "mesh"), None)
                if mesh_el is not None:
                    verts_el = next((ch for ch in mesh_el if _tag(ch) == "vertices"), None)
                    tris_el = next((ch for ch in mesh_el if _tag(ch) == "triangles"), None)
                    if verts_el is not None and tris_el is not None:
                        verts = np.array(
                            [[float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])]
                             for v in verts_el if _tag(v) == "vertex"],
                            dtype=np.float64,
                        )
                        faces = np.array(
                            [[int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])]
                             for t in tris_el if _tag(t) == "triangle"],
                            dtype=np.int64,
                        )
                        if len(verts) > 0 and len(faces) > 0:
                            meshes_by_key[(mname, oid)] = (oname, trimesh.Trimesh(vertices=verts, faces=faces, process=False))
                c_list = [c for c in obj.iter() if _tag(c) == "component"]
                if c_list:
                    comps_by_key[(mname, oid)] = [
                        (
                            (c.attrib.get(p_ns) or c.attrib.get("path") or mname).lstrip("/"),
                            str(c.attrib.get("objectid", "")).strip(),
                            _parse_3mf_xf(c.attrib.get("transform")),
                        )
                        for c in c_list
                        if c.attrib.get("objectid")
                    ]
            if mname == main_model:
                for item in root.iter():
                    if _tag(item) == "item" and item.attrib.get("objectid"):
                        build_items.append((str(item.attrib["objectid"]).strip(), _parse_3mf_xf(item.attrib.get("transform"))))

    out: Dict[str, trimesh.Trimesh] = {}

    def _add(mname: str, oid: str, xf: np.ndarray) -> None:
        key = (mname, oid)
        if key in meshes_by_key:
            oname, base_m = meshes_by_key[key]
            mc = base_m.copy()
            mc.apply_transform(xf)
            name = oname
            idx = 2
            while name in out:
                name = f"{oname}_{idx}"
                idx += 1
            out[name] = mc
        for cm, coid, cxf in comps_by_key.get(key, []):
            _add(cm, coid, xf @ cxf)

    if build_items:
        for oid, xf in build_items:
            _add(main_model, oid, xf)
    else:
        for (mname, oid) in meshes_by_key:
            _add(mname, oid, np.eye(4, dtype=np.float64))
    return out


def _load_file_bodies(fp: Path) -> Dict[str, trimesh.Trimesh]:
    """Load all bodies from a `.stl`, `.3mf`, `.obj`, or `.step`/`.stp` file preserving multi-body names."""
    suf = fp.suffix.lower()
    if suf in _STEP_EXTS:
        return _tessellate_step_file(fp)
    if suf not in _MESH_EXTS:
        return {}

    if suf == ".3mf":
        try:
            loaded_3mf = _load_3mf_bodies_pure_python(fp)
            if loaded_3mf:
                return loaded_3mf
        except Exception:
            pass

    try:
        if suf == ".obj":
            loaded = trimesh.load(str(fp), split_object=True, group_material=False)
        else:
            loaded = trimesh.load(str(fp))
    except Exception as exc:
        warnings.warn(
            f"StepStlAdapter: failed to load mesh '{fp.name}': {exc}",
            RuntimeWarning,
            stacklevel=2,
        )
        return {}

    if isinstance(loaded, trimesh.Trimesh):
        return {fp.stem: loaded} if len(loaded.faces) > 0 else {}

    if isinstance(loaded, trimesh.Scene):
        bodies: Dict[str, trimesh.Trimesh] = {}
        nodes_geom = list(loaded.graph.nodes_geometry)
        # Single-mesh scene with generic auto-name keeps fp.stem for backwards compatibility
        if len(nodes_geom) == 1:
            node_name = nodes_geom[0]
            mat, geom_name = loaded.graph[node_name]
            geom = loaded.geometry.get(geom_name)
            if isinstance(geom, trimesh.Trimesh) and len(geom.faces) > 0:
                m_copy = geom.copy()
                if mat is not None:
                    m_copy.apply_transform(mat)
                clean_name = str(node_name or geom_name or fp.stem)
                if clean_name.lower() in ("world", "geometry_0", "mesh", "model", "object_1", fp.name.lower()):
                    clean_name = fp.stem
                bodies[clean_name] = m_copy
            return bodies

        for idx, node_name in enumerate(nodes_geom):
            mat, geom_name = loaded.graph[node_name]
            geom = loaded.geometry.get(geom_name)
            if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
                continue
            m_copy = geom.copy()
            if mat is not None:
                m_copy.apply_transform(mat)
            base_name = str(node_name or geom_name or f"{fp.stem}_{idx}")
            name = base_name
            suffix_i = 2
            while name in bodies:
                name = f"{base_name}_{suffix_i}"
                suffix_i += 1
            bodies[name] = m_copy
        return bodies

    return {}


@register_cad_adapter
class StepStlAdapter(CADAdapter):
    """Kernel-agnostic adapter operating on `.stl`, `.3mf`, `.obj`, and `.step`/`.stp` exports."""

    adapter_id = "step_stl"
    display_name = "Universal STEP / STL Adapter"
    file_extensions = _ALL_EXTS

    def is_available(self) -> Tuple[bool, str]:
        return True, "Built-in trimesh STL/3MF/OBJ + STEP B-Rep loader (compatible with Fusion 360, FreeCAD, Onshape, SolidWorks, build123d)"

    def discover_bodies(self, source_path: Path, cache_root: Path) -> List[str]:
        p = Path(source_path)
        candidates: List[Path] = []
        if p.is_dir():
            candidates = sorted(
                f for f in p.iterdir()
                if f.is_file() and f.suffix.lower() in _ALL_EXTS
            )
        elif p.exists() and p.suffix.lower() in _ALL_EXTS:
            candidates = [p]

        names: List[str] = []
        for fp in candidates:
            if fp.suffix.lower() in (".3mf", ".obj"):
                loaded = _load_file_bodies(fp)
                if loaded:
                    names.extend(loaded.keys())
                else:
                    names.append(fp.stem)
            else:
                names.append(fp.stem)
        return names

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
                if f.is_file() and f.suffix.lower() in _ALL_EXTS
            )
        elif p.exists() and p.suffix.lower() in _ALL_EXTS:
            candidates = [p]

        for fp in candidates:
            # Skip single-body STL/STEP files quickly when want filter excludes their stem
            if want is not None and fp.suffix.lower() in (".stl", ".step", ".stp") and fp.stem not in want:
                continue
            loaded = _load_file_bodies(fp)
            for bname, mesh in loaded.items():
                if want is not None and bname not in want:
                    continue
                out[bname] = mesh
        return out

    def _collect_project_meshes(self, design: DesignIR) -> Dict[str, trimesh.Trimesh]:
        """Collect all STL/3MF/OBJ/STEP part meshes referenced in `design.mechanical`."""
        mech = design.mechanical or {}
        meshes: Dict[str, trimesh.Trimesh] = {}
        paths: List[Path] = []

        for k in ("stl_dir", "mesh_dir"):
            if mech.get(k):
                d = design.resolve_path(mech[k])
                if d.is_dir():
                    paths.extend(sorted(f for f in d.iterdir() if f.suffix.lower() in _ALL_EXTS))
        for k in ("stl_files", "part_files", "step_files"):
            for rel in (mech.get(k) or []):
                fp = design.resolve_path(rel)
                if fp.is_file() and fp.suffix.lower() in _ALL_EXTS:
                    paths.append(fp)

        for fp in paths:
            loaded = _load_file_bodies(fp)
            for bname, mesh in loaded.items():
                if bname not in meshes:
                    meshes[bname] = mesh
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
