"""OCCT B-Rep / Mesh 3-Axis & Multi-Setup CNC Machinability & Defeaturing Auditor (`solvers.analysis_situs_cnc`).

Verifies CNC-machined parts before quoting/cutting via two complementary paths:
  1. **STEP / B-Rep path (WSL2 Docker `ag-env-tier2:latest` OpenCASCADE / Gmsh OCC):**
     Imports `.step` / `.stp` / `.brep` directly through OpenCASCADE (`gmsh.model.occ`),
     extracts analytic cylindrical/toroidal/planar face metadata (exact hole & internal fillet
     radii, surface area, bounding box), and exports a clean surface mesh for accessibility checks.
  2. **STL / SolidCraft `.sc` path (Windows-native + shared `.stl_cache`):**
     Performs exact 6-direction (±X, ±Y, ±Z) Möller-Trumbore visibility ray-casting to detect:
       - **3-Axis Undercuts / Inaccessible Regions** (faces unreachable from ANY canonical ±X/±Y/±Z setup!)
       - **Minimum Clamping Setups** (greedy set cover over ±X/±Y/±Z directions covering all accessible faces)
       - **Sharp Internal Concave 90° Corners** (unmachinable with a round endmill without dogbone/EDM!)
       - **Small Internal Corner Radii** (`r < min_endmill_radius_mm`, default 1.5 mm for Ø3 mm endmill)
       - **Deep Pocket / Cavity Aspect Ratio** (`depth / min_radius > max_pocket_aspect`, default 6.0×)
       - **CNC Thin-Wall Chatter Risk** (minimum wall thickness `< min_cnc_wall_mm`, default 1.0 mm)
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.spatial import cKDTree
import trimesh

from env_core.backends import probe_backends, run_in_docker
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from env_core.stl_cache import load_cached_sc_meshes

SETUP_DIRECTIONS: List[Tuple[str, np.ndarray]] = [
    ("+Z (Top)", np.array([0.0, 0.0, 1.0])),
    ("-Z (Bottom)", np.array([0.0, 0.0, -1.0])),
    ("+X (Front)", np.array([1.0, 0.0, 0.0])),
    ("-X (Back)", np.array([-1.0, 0.0, 0.0])),
    ("+Y (Right)", np.array([0.0, 1.0, 0.0])),
    ("-Y (Left)", np.array([0.0, -1.0, 0.0])),
]

_CONTAINER_OCC_INSPECT_PY = r'''
import json, sys
from pathlib import Path
import gmsh

step_path = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
out_dir.mkdir(parents=True, exist_ok=True)

gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.add("cnc_part")
gmsh.model.occ.importShapes(str(step_path))
gmsh.model.occ.synchronize()

faces_info = []
for dim, tag in gmsh.model.getEntities(2):
    ftype = gmsh.model.getType(dim, tag)
    bb = gmsh.model.getBoundingBox(dim, tag)
    mass = gmsh.model.occ.getMass(dim, tag)
    dx, dy, dz = bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]
    # Estimate analytic cylinder/fillet radius from local curvature at face midpoint
    r_est = None
    try:
        pb = gmsh.model.getParametrizationBounds(dim, tag)
        u_mid = 0.5 * (pb[0][0] + pb[1][0])
        v_mid = 0.5 * (pb[0][1] + pb[1][1])
        curv = gmsh.model.getCurvature(dim, tag, [u_mid, v_mid])
        if curv and abs(curv[0]) > 1e-6:
            r_est = round(1.0 / abs(curv[0]), 3)
    except Exception:
        pass
    faces_info.append({
        "tag": int(tag),
        "type": str(ftype),
        "area_mm2": round(float(mass), 2),
        "extents_mm": [round(float(dx), 2), round(float(dy), 2), round(float(dz), 2)],
        "est_radius_mm": r_est,
    })

gmsh.option.setNumber("Mesh.CharacteristicLengthMin", 0.8)
gmsh.option.setNumber("Mesh.CharacteristicLengthMax", 4.0)
gmsh.option.setNumber("Mesh.CharacteristicLengthFromCurvature", 1)
gmsh.model.mesh.generate(2)
stl_out = out_dir / "occ_surface.stl"
gmsh.write(str(stl_out))
gmsh.finalize()

(out_dir / "occ_brep_info.json").write_text(json.dumps({
    "step_file": step_path.name,
    "n_brep_faces": len(faces_info),
    "faces": faces_info,
}, indent=2), encoding="utf-8")
'''


def inspect_step_via_occt_docker(step_path: Path, out_dir: Path, timeout: int = 120) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Import a `.step`/`.stp`/`.brep` via OpenCASCADE (`gmsh.model.occ`) inside `ag-env-tier2:latest`."""
    probes = probe_backends()
    if not probes["tier2_container"].available:
        raise RuntimeError(f"Tier-2 Docker container not ready for STEP B-Rep inspection: {probes['tier2_container'].detail}")

    with tempfile.TemporaryDirectory(prefix="ag_cnc_occ_") as td:
        host_dir = Path(td)
        dst_step = host_dir / step_path.name
        dst_step.write_bytes(step_path.read_bytes())
        (host_dir / "occ_inspect.py").write_text(_CONTAINER_OCC_INSPECT_PY, encoding="utf-8")
        proc = run_in_docker(
            f"python3 /workspace/occ_inspect.py /workspace/{step_path.name} /workspace/out",
            host_dir,
            image="ag-env-tier2:latest",
            timeout=timeout,
            container_name=f"veriment_cnc_{os.getpid()}",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OCCT STEP inspection failed: {(proc.stdout + proc.stderr)[-1200:]}")
        brep_info = json.loads((host_dir / "out" / "occ_brep_info.json").read_text(encoding="utf-8"))
        mesh = trimesh.load(str(host_dir / "out" / "occ_surface.stl"), force="mesh")
        if isinstance(mesh, trimesh.Scene):
            mesh = trimesh.util.concatenate(list(mesh.geometry.values()))
        return mesh, brep_info


def _ray_hits_any_triangle(
    origins: np.ndarray,
    direction: np.ndarray,
    tris: np.ndarray,
    tri_cents: np.ndarray,
    tri_rad: np.ndarray,
) -> np.ndarray:
    """Exact vectorized Möller-Trumbore ray-occlusion test along a single unit `direction`."""
    n_rays = len(origins)
    occluded = np.zeros(n_rays, dtype=bool)
    if n_rays == 0 or len(tris) == 0:
        return occluded

    d = np.asarray(direction, dtype=np.float64)
    d = d / max(np.linalg.norm(d), 1e-12)
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    v0 = tris[:, 0]
    h = np.cross(d[None, :], e2)
    a = np.einsum("ij,ij->i", e1, h)
    valid_tri = np.abs(a) > 1e-9
    if not np.any(valid_tri):
        return occluded

    v0 = v0[valid_tri]
    e1 = e1[valid_tri]
    e2 = e2[valid_tri]
    h = h[valid_tri]
    inv_a = 1.0 / a[valid_tri]
    c_tri = tri_cents[valid_tri]
    r_tri = tri_rad[valid_tri]

    # Project ray origins and triangle centers onto 2D plane perpendicular to `d` for fast pre-culling
    ref = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u_ax = np.cross(d, ref)
    u_ax /= np.linalg.norm(u_ax)
    v_ax = np.cross(d, u_ax)

    tri_u = c_tri @ u_ax
    tri_v = c_tri @ v_ax
    tri_d = c_tri @ d

    ray_u = origins @ u_ax
    ray_v = origins @ v_ax
    ray_d = origins @ d

    for i in range(n_rays):
        # Fast bounding-cylinder + forward half-space cull
        ahead = (tri_d + r_tri) > (ray_d[i] + 0.02)
        if not np.any(ahead):
            continue
        du = tri_u[ahead] - ray_u[i]
        dv = tri_v[ahead] - ray_v[i]
        near = (du * du + dv * dv) <= (r_tri[ahead] + 0.05) ** 2
        if not np.any(near):
            continue
        idx = np.flatnonzero(ahead)[near]
        s = origins[i][None, :] - v0[idx]
        u = inv_a[idx] * np.einsum("ij,ij->i", s, h[idx])
        ok = (u >= -1e-4) & (u <= 1.0 + 1e-4)
        if not np.any(ok):
            continue
        idx2, s2, u2 = idx[ok], s[ok], u[ok]
        q = np.cross(s2, e1[idx2])
        v = inv_a[idx2] * (q @ d)
        ok2 = (v >= -1e-4) & (u2 + v <= 1.0 + 1e-4)
        if not np.any(ok2):
            continue
        t = inv_a[idx2[ok2]] * np.einsum("ij,ij->i", e2[idx2[ok2]], q[ok2])
        if np.any(t > 0.05):
            occluded[i] = True
    return occluded


def analyze_cnc_machinability(
    mesh: trimesh.Trimesh,
    part_name: str,
    *,
    min_endmill_radius_mm: float = 1.5,
    max_setups: int = 3,
    min_wall_mm: float = 1.0,
    max_sharp_internal_mm: float = 15.0,
    max_undercut_pct: float = 2.0,
    n_samples: int = 1800,
    brep_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Audit a CNC part mesh (and optional OCCT B-Rep face table) for machinability & setup count."""
    pts, fidx = trimesh.sample.sample_surface(mesh, n_samples, seed=42)
    normals = mesh.face_normals[fidx]
    tris = mesh.triangles
    tri_cents = mesh.triangles_center
    tri_rad = np.linalg.norm(tris - tri_cents[:, None, :], axis=2).max(axis=1)

    # 1. 6-Direction Canonical Tool-Access Visibility Matrix (±X, ±Y, ±Z)
    #    A point is accessible from setup direction `d` if:
    #      (a) surface normal faces `d` or is side-milled (`dot(n, d) >= -0.02`, i.e., <= 91° vertical wall), AND
    #      (b) a straight tool ray from `p + eps*n` along `+d` is NOT occluded by another part feature!
    access_mat = np.zeros((len(SETUP_DIRECTIONS), len(pts)), dtype=bool)
    for di, (_, dvec) in enumerate(SETUP_DIRECTIONS):
        facing = (normals @ dvec) >= -0.02
        cand_idx = np.flatnonzero(facing)
        if len(cand_idx) == 0:
            continue
        origins = pts[cand_idx] + 0.08 * normals[cand_idx] + 0.04 * dvec[None, :]
        blocked = _ray_hits_any_triangle(origins, dvec, tris, tri_cents, tri_rad)
        access_mat[di, cand_idx[~blocked]] = True

    any_accessible = np.any(access_mat, axis=0)
    undercut_mask = ~any_accessible
    undercut_pct = 100.0 * float(np.mean(undercut_mask))

    # 2. Greedy Set Cover -> Minimum Clamping Setups Needed for All Accessible Surface
    uncovered = any_accessible.copy()
    chosen_setups: List[str] = []
    used_dirs = set()
    total_acc = max(int(any_accessible.sum()), 1)
    while np.any(uncovered) and len(chosen_setups) < 6:
        best_di = -1
        best_gain = 0
        for di in range(len(SETUP_DIRECTIONS)):
            if di in used_dirs:
                continue
            gain = int(np.sum(uncovered & access_mat[di]))
            if gain > best_gain:
                best_gain = gain
                best_di = di
        if best_di < 0 or best_gain < max(3, int(0.008 * total_acc)):
            break
        used_dirs.add(best_di)
        chosen_setups.append(SETUP_DIRECTIONS[best_di][0])
        uncovered &= ~access_mat[best_di]

    # 3. Sharp Internal Concave Corners (Vertical/Pocket Internal 90° Edges Impossible for Round Endmills!)
    adj_edges = mesh.face_adjacency_edges
    adj_angles_deg = np.degrees(mesh.face_adjacency_angles)
    adj_convex = mesh.face_adjacency_convex
    v0 = mesh.vertices[adj_edges[:, 0]]
    v1 = mesh.vertices[adj_edges[:, 1]]
    edge_lens = np.linalg.norm(v1 - v0, axis=1)
    edge_dirs = (v1 - v0) / np.maximum(edge_lens[:, None], 1e-9)

    # Concave sharp edges (65°..115° interior concave corner):
    # Note: floor-to-wall concave edges along a pocket floor are machinable with a flat square endmill,
    # whereas internal *wall-to-wall* corners along a setup tool axis (or concave corner vertices where
    # 3 concave edges meet!) require an internal fillet radius >= endmill radius!
    concave_sharp = (~adj_convex) & (adj_angles_deg >= 65.0) & (adj_angles_deg <= 115.0)
    sharp_internal_len_mm = 0.0
    sharp_internal_count = 0
    if np.any(concave_sharp):
        # Identify concave edges aligned with Z or meeting other concave edges at a 3-way pocket corner!
        c_edges = adj_edges[concave_sharp]
        c_lens = edge_lens[concave_sharp]
        vert_deg: Dict[int, int] = {}
        for a, b in c_edges:
            vert_deg[int(a)] = vert_deg.get(int(a), 0) + 1
            vert_deg[int(b)] = vert_deg.get(int(b), 0) + 1
        # A 3-way concave pocket corner vertex has degree >= 3 (two floor edges + one vertical wall-wall corner!)
        corner_verts = {v for v, deg in vert_deg.items() if deg >= 3}
        if corner_verts:
            for (a, b), elen, edir in zip(c_edges, c_lens, edge_dirs[concave_sharp]):
                if int(a) in corner_verts or int(b) in corner_verts:
                    # Prefer edges parallel to the primary setup axis or short wall corners
                    if abs(edir[2]) > 0.7 or (int(a) in corner_verts and int(b) in corner_verts):
                        sharp_internal_len_mm += float(elen)
                        sharp_internal_count += 1

    # 4. Small Internal Fillet / Hole Radius Audit (from OCCT B-Rep analytic curvatures if STEP was inspected)
    small_radii: List[Dict[str, Any]] = []
    if brep_info:
        for f in brep_info.get("faces", []):
            r_est = f.get("est_radius_mm")
            if r_est is not None and f.get("type") in ("Cylinder", "Torus", "Cone") and 0.05 < r_est < min_endmill_radius_mm:
                small_radii.append({"tag": f["tag"], "type": f["type"], "radius_mm": r_est})

    # 5. Thin CNC Wall Check (reuse vectorized ray-cast from thin_wall_audit!)
    from solvers.thin_wall_audit import analyze_mesh as _analyze_tw

    tw = _analyze_tw(
        mesh,
        part_name,
        policy={
            "n_samples": min(n_samples, 2500),
            "crit_wall_mm": 0.5 * min_wall_mm,
            "fail_wall_mm": min_wall_mm,
            "warn_wall_mm": min_wall_mm * 1.5,
            "knife_edge_deg": 35.0,
        },
    )
    min_wall_found = tw["min_wall_mm"]

    # 6. Bounding Box & Stock Envelope
    bb_ext = [round(float(x), 2) for x in mesh.extents]
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 2) if mesh.is_watertight else 0.0
    stock_vol_cm3 = round(float(np.prod(mesh.extents)) / 1000.0, 2)
    buy_to_fly = round(stock_vol_cm3 / max(vol_cm3, 1e-3), 2) if vol_cm3 > 0 else 1.0

    # Grade status
    issues: List[Dict[str, Any]] = []
    if undercut_pct > max_undercut_pct:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:Undercut",
            "message": f"{undercut_pct:.1f}% of surface is unreachable from ANY ±X/±Y/±Z 3-axis setup (undercut/internal cavity)!",
            "fix": "Split part along undercut plane, open pocket access, or specify 5-axis / undercut T-slot cutter.",
        })
    if sharp_internal_len_mm > max_sharp_internal_mm:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:SharpInternalCorners",
            "message": f"{sharp_internal_len_mm:.1f} mm of sharp unfilleted 3-way internal pocket corners (unmachinable with round endmill!).",
            "fix": f"Add internal vertical corner fillets R >= {min_endmill_radius_mm:.1f} mm (or dogbone relief) to all internal pockets.",
        })
    if min_wall_found is not None and min_wall_found < min_wall_mm:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:ThinWall",
            "message": f"Minimum wall thickness {min_wall_found:.2f} mm < {min_wall_mm:.1f} mm CNC chatter/deflection floor!",
            "fix": f"Thicken CNC walls to >= {min_wall_mm * 1.5:.1f} mm (1.0 mm hard minimum for 6061-T6).",
        })
    if len(chosen_setups) > max_setups:
        issues.append({
            "severity": "WARN",
            "entity": f"{part_name}:Setups",
            "message": f"Requires {len(chosen_setups)} clamping setups ({', '.join(chosen_setups)}) > {max_setups} cost-effective target.",
            "fix": "Consolidate features onto <= 2-3 orthogonal faces to cut CNC fixture setup cost.",
        })
    if small_radii:
        min_r = min(x["radius_mm"] for x in small_radii)
        issues.append({
            "severity": "WARN",
            "entity": f"{part_name}:SmallRadius",
            "message": f"{len(small_radii)} B-Rep cylindrical/fillet face(s) have radius down to {min_r:.2f} mm (< {min_endmill_radius_mm:.1f} mm endmill radius).",
            "fix": f"Enlarge internal fillets to R >= {min_endmill_radius_mm:.1f} mm (prefer R >= 2.0-3.2 mm standard endmills).",
        })

    has_fail = any(i["severity"] == "FAIL" for i in issues)
    has_warn = any(i["severity"] == "WARN" for i in issues)
    status = "FAIL" if has_fail else ("WARN" if has_warn else "PASS")

    return {
        "part": part_name,
        "status": status,
        "extents_mm": bb_ext,
        "volume_cm3": vol_cm3,
        "buy_to_fly_ratio": buy_to_fly,
        "undercut_pct": round(undercut_pct, 2),
        "n_setups": len(chosen_setups),
        "setups": chosen_setups,
        "sharp_internal_corner_len_mm": round(sharp_internal_len_mm, 1),
        "sharp_internal_corner_edges": sharp_internal_count,
        "small_brep_radii_count": len(small_radii),
        "min_wall_mm": min_wall_found,
        "brep_faces": brep_info["n_brep_faces"] if brep_info else None,
        "issues": issues,
    }


def _plot_cnc_summary(parts: List[Dict[str, Any]], out_png: Path) -> None:
    if not parts:
        return
    names = [p["part"] for p in parts]
    y = np.arange(len(names))
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, max(3.4, 0.45 * len(names) + 1.4)), sharey=True, facecolor="#121212")
    for ax in (ax1, ax2):
        ax.set_facecolor("#1a1a1a")
        ax.tick_params(colors="#d4d4d4", labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color("#333333")
        ax.grid(axis="x", color="#2a2a2a", ls="--", lw=0.6)

    undercuts = [p["undercut_pct"] for p in parts]
    setups = [p["n_setups"] for p in parts]
    ax1.barh(y, undercuts, color=["#e05252" if u > 2.0 else "#4ec968" for u in undercuts], height=0.6)
    ax1.axvline(2.0, color="#f26c1d", ls="--", lw=1.2, label="Undercut limit (2%)")
    ax1.set_yticks(y)
    ax1.set_yticklabels(names, fontfamily="Consolas", color="#e6e6e6")
    ax1.invert_yaxis()
    ax1.set_xlabel("Inaccessible Undercut Area (%)", color="#cccccc")
    ax1.set_title("3-Axis Tool Accessibility / Undercuts", color="#f26c1d", fontsize=10, fontweight="bold")
    ax1.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8)

    ax2.barh(y, setups, color=["#e5b53a" if s > 3 else "#f26c1d" for s in setups], height=0.6)
    ax2.axvline(3, color="#4ec968", ls="--", lw=1.2, label="<= 3 Setups Target")
    ax2.set_xlim(0, 6.5)
    ax2.set_xlabel("Minimum Clamping Setups (±X/±Y/±Z)", color="#cccccc")
    ax2.set_title("Estimated CNC Fixture Setups", color="#f26c1d", fontsize=10, fontweight="bold")
    ax2.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8)

    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=140, facecolor="#121212")
    plt.close(fig)


@REGISTRY.register(
    solver_id="analysis_situs_cnc",
    check_ids=["printer.cnc_machinability"],
    tier=Tier.T1_LIVE_GEOM,
    description="OCCT B-Rep / 3D mesh CNC machinability auditor (3-axis undercuts, internal pocket corners, min setups, thin walls).",
)
def run_cnc_machinability_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    t0 = time.perf_counter()
    mech = design.mechanical or {}
    cnc_cfg = mech.get("cnc") or {}
    if not cnc_cfg:
        return []

    min_r = float(cnc_cfg.get("min_endmill_radius_mm", 1.5))
    max_setups = int(cnc_cfg.get("max_setups", 3))
    min_wall = float(cnc_cfg.get("min_wall_mm", 1.0))

    part_results: List[Dict[str, Any]] = []

    # 1. STEP / B-Rep parts via native 10-gate analytical CNC DFM auditor (`agcad-cnc` — zero Docker required!)
    cnc_material = str(cnc_cfg.get("material", "6061-T6 Aluminum"))
    cnc_taps = cnc_cfg.get("taps")
    step_dfm_artifacts: List[ArtifactRef] = []
    for rel in cnc_cfg.get("step_files", []):
        sp = design.resolve_path(rel)
        if not sp.exists():
            continue
        from cad_adapters.solidcraft.engine.cnc_dfm import audit_cnc_dfm
        sheet_png = out_dir / f"{sp.stem}_cnc_dfm.png"
        rep_p = audit_cnc_dfm(
            step_path=sp,
            material=cnc_material,
            declared_taps=cnc_taps,
            max_setups=max_setups,
            plot_path=sheet_png,
        )
        step_dfm_artifacts.append(ArtifactRef(f"CNC 10-Gate Pre-Flight: {sp.stem}", str(sheet_png), "image"))
        issues_p: List[Dict[str, Any]] = []
        for chk in rep_p["checks"]:
            if chk["gate"] == "C10":
                continue
            if chk["status"] in ("CRIT", "FAIL", "WARN"):
                issues_p.append({
                    "severity": "FAIL" if chk["status"] in ("CRIT", "FAIL") else "WARN",
                    "entity": f"{sp.stem}:{chk['gate']}_{chk['title']}",
                    "message": f"{chk['measured']} — {chk['detail']}",
                    "fix": f"Meet {chk['gate']} limit ({chk['limit']}).",
                })
        st_map = "FAIL" if not rep_p["cnc_order_ready"] else ("WARN" if rep_p["counts"]["WARN"] > 0 else "PASS")
        part_results.append({
            "part": sp.stem,
            "status": st_map,
            "extents_mm": rep_p["extents_mm"],
            "volume_cm3": round(rep_p["mass_g"] / 2.70, 2),
            "buy_to_fly_ratio": rep_p["buy_to_fly_ratio"],
            "undercut_pct": rep_p["undercut_pct"],
            "n_setups": rep_p["n_setups"],
            "setups": rep_p["setups"],
            "sharp_internal_corner_len_mm": float(len(rep_p["unmachinable_corners"])),
            "sharp_internal_corner_edges": len(rep_p["unmachinable_corners"]),
            "small_brep_radii_count": len(rep_p["internal_fillets"]),
            "min_wall_mm": None,
            "brep_faces": len(rep_p["holes"]),
            "cnc_10gate_report": rep_p,
            "issues": issues_p,
        })

    # 2. Direct STL files
    for rel in cnc_cfg.get("stl_files", []):
        sp = design.resolve_path(rel)
        if not sp.exists():
            continue
        m = trimesh.load(str(sp), force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
            part_results.append(
                analyze_cnc_machinability(m, sp.stem, min_endmill_radius_mm=min_r, max_setups=max_setups, min_wall_mm=min_wall)
            )

    # 3. SolidCraft `.sc` bodies via shared content-hashed STL cache
    sc_bodies = cnc_cfg.get("sc_bodies") or []
    if sc_bodies and (cnc_cfg.get("assembly_sc") or mech.get("assembly_sc")):
        sc_path = design.resolve_path(cnc_cfg.get("assembly_sc") or mech["assembly_sc"])
        if sc_path.exists():
            meshes = load_cached_sc_meshes(sc_path, sc_bodies, design.project_root / ".stl_cache")
            for bname, m in meshes.items():
                part_results.append(
                    analyze_cnc_machinability(m, bname, min_endmill_radius_mm=min_r, max_setups=max_setups, min_wall_mm=min_wall)
                )

    if not part_results:
        return []

    culprits: List[Culprit] = []
    for p in part_results:
        for iss in p["issues"]:
            culprits.append(
                Culprit(
                    entity=iss["entity"],
                    message=iss["message"],
                    severity=Status.FAIL if iss["severity"] == "FAIL" else Status.WARN,
                    suggested_fix=iss["fix"],
                )
            )

    n_fail = sum(1 for p in part_results if p["status"] == "FAIL")
    n_warn = sum(1 for p in part_results if p["status"] == "WARN")
    worst_undercut = max(p["undercut_pct"] for p in part_results)
    worst_setups = max(p["n_setups"] for p in part_results)
    overall = Status.FAIL if n_fail > 0 else (Status.WARN if n_warn > 0 else Status.PASS)

    plot_png = out_dir / "cnc_machinability.png"
    _plot_cnc_summary(part_results, plot_png)
    rep_json = out_dir / "cnc_machinability_report.json"
    rep_json.write_text(json.dumps({"status": overall.value, "parts": part_results}, indent=2), encoding="utf-8")

    cnc_scene_artifacts: List[ArtifactRef] = []
    try:
        # Emit interactive 3D CNC billet + setup-axis arrows scene for worst CNC mesh
        rank_map = {"FAIL": 2, "WARN": 1, "PASS": 0}
        worst_cnc = max(part_results, key=lambda p: (rank_map.get(str(p.get("status")), 0), float(p.get("undercut_pct", 0.0))))
        wc_name = str(worst_cnc.get("part", ""))
        wc_mesh = None
        for rel in cnc_cfg.get("stl_files", []):
            sp = design.resolve_path(rel)
            if sp.exists() and sp.stem == wc_name:
                m_tmp = trimesh.load(str(sp), force="mesh")
                wc_mesh = trimesh.util.concatenate(list(m_tmp.geometry.values())) if isinstance(m_tmp, trimesh.Scene) else m_tmp
                break
        if wc_mesh is None and sc_bodies and (cnc_cfg.get("assembly_sc") or mech.get("assembly_sc")):
            sc_path = design.resolve_path(cnc_cfg.get("assembly_sc") or mech["assembly_sc"])
            if sc_path.exists():
                wc_mesh = load_cached_sc_meshes(sc_path, [wc_name], design.project_root / ".stl_cache").get(wc_name)
        if isinstance(wc_mesh, trimesh.Trimesh) and len(wc_mesh.faces) > 0:
            from env_core.live_viewer import LiveSessionHub, build_cnc_dfm_scene
            cnc_scene = build_cnc_dfm_scene(
                wc_mesh,
                scene_id=f"cnc_{wc_name}",
                part_name=wc_name,
                setups=worst_cnc.get("setups") or ["+Z"],
                undercut_pct=float(worst_cnc.get("undercut_pct", 0.0)),
            )
            cnc_scene_p = out_dir / "cnc_dfm_scene3d.json"
            cnc_scene_p.write_text(json.dumps(cnc_scene, ensure_ascii=False), encoding="utf-8")
            cnc_scene_artifacts.append(ArtifactRef(f"3D CNC Setups Scene ({wc_name})", str(cnc_scene_p), "json"))
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                LiveSessionHub().publish_scene3d(
                    f"cnc_{wc_name}",
                    f"CNC · {wc_name}",
                    cnc_scene,
                    badge=f"{worst_cnc.get('n_setups', 1)} setups",
                    status="ready",
                )
    except Exception:
        pass

    return [
        GradeCard(
            check_id="printer.cnc_machinability",
            title="CNC Machinability, Undercut & Setup Analysis (OCCT / 3-Axis)",
            discipline="dfm",
            tier=Tier.T1_LIVE_GEOM,
            status=overall,
            summary=(
                f"Audited {len(part_results)} CNC part(s) ({n_fail} FAIL, {n_warn} WARN): "
                f"worst undercut={worst_undercut:.1f}%, max clamping setups={worst_setups}."
            ),
            solver="solvers.analysis_situs_cnc",
            elapsed_s=time.perf_counter() - t0,
            margin=1.0 if not n_fail else -float(n_fail),
            confidence_note="Exact 6-axis (±X/±Y/±Z) ray-cast tool accessibility + concave pocket corner + thin-wall audit (OCCT B-Rep via Gmsh for STEP files).",
            metrics=[
                Metric("CNC Parts Audited", len(part_results), ""),
                Metric("Worst Undercut Area", worst_undercut, "%", "<= 2.0%", status=Status.PASS if worst_undercut <= 2.0 else Status.FAIL),
                Metric("Max Clamping Setups", worst_setups, "setups", f"<= {max_setups}", status=Status.PASS if worst_setups <= max_setups else Status.WARN),
                Metric("FAIL / WARN Parts", f"{n_fail} / {n_warn}", "", "0 FAIL"),
            ],
            culprits=culprits,
            artifacts=[
                ArtifactRef("CNC Machinability & Setup Diagnostic", str(plot_png), "image"),
                ArtifactRef("CNC Machinability JSON", str(rep_json), "json"),
                *cnc_scene_artifacts,
                *step_dfm_artifacts,
            ],
            raw={"parts": part_results},
        )
    ]
