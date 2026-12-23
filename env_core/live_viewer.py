"""Unified Live 3D + 2D Viewer Protocol & Scene Builders (`env_core.live_viewer`).

Provides:
  1. Compact `veriment.scene3d.v1` JSON scene builders for real engineering meshes:
     - `build_cad_scene`      — Multi-body B-Rep / STL assemblies with crease normals & explode vectors
     - `build_fea_scene`      — CalculiX / voxel FEA Setup (fixed BC glyphs, load arrows, FDM Z-triad)
                                + Result (smooth vertex-colored Von Mises/deflection on real `surf_tris`)
     - `build_fdm_dfm_scene`  — 3D part on wireframe printer bed with painted flat ceilings, >45° overhangs,
                                and thin-wall hotspots
     - `build_cnc_dfm_scene`  — 3D part in wireframe billet stock with numbered ±X/±Y/±Z tool-axis arrows
                                and painted unreachable undercut faces
     - `build_cfd_scene`      — 3D hull inside wireframe wind-tunnel domain + inlet arrows + 3D Cp/streamlines
  2. `LiveSessionHub` — atomic file-based live streaming channel (`~/.veriment/live/` by default,
     overridable via `VERIMENT_LIVE_DIR`) so solvers push Setup & Result scenes in real time to the
     open `veriment_review` side-pane MCP App with zero HTTP ports and zero LLM context bloat.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from env_core.stl_cache import compute_crease_normals


SCENE_SCHEMA = "veriment.scene3d.v1"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_id(raw: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._")
    return cleaned[:64] or fallback


def _f32_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<f4")
    return base64.b64encode(a.tobytes()).decode("ascii")


def _u32_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<u4")
    return base64.b64encode(a.tobytes()).decode("ascii")


def _f32_gz_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<f4")
    return base64.b64encode(gzip.compress(a.tobytes(), compresslevel=5)).decode("ascii")


def _u32_gz_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<u4")
    return base64.b64encode(gzip.compress(a.tobytes(), compresslevel=5)).decode("ascii")


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def resolve_live_dir(explicit: Optional[str | Path] = None) -> Path:
    """Resolve the shared VeriMent live-viewer directory across CLI, solvers, and MCP server."""
    if explicit is not None and str(explicit).strip():
        p = Path(explicit).expanduser().resolve()
    elif os.environ.get("VERIMENT_LIVE_DIR", "").strip():
        p = Path(os.environ["VERIMENT_LIVE_DIR"]).expanduser().resolve()
    else:
        p = (Path.home() / ".veriment" / "live").resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _pack_mesh_triangles(
    mesh: trimesh.Trimesh,
    *,
    crease_angle_deg: float = 38.0,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return `(positions_f32, normals_f32)` with crisp crease-angle normals."""
    if len(mesh.faces) == 0:
        return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.float32)
    return compute_crease_normals(mesh, crease_angle_deg=crease_angle_deg)


def _pack_face_subset(mesh: trimesh.Trimesh, face_mask: np.ndarray) -> Tuple[str, str]:
    """Pack a subset of triangles `(face_mask)` as flat-shaded positions + face normals."""
    fidx = np.flatnonzero(face_mask)
    if len(fidx) == 0:
        return "", ""
    tris = np.asarray(mesh.vertices[mesh.faces[fidx]], dtype=np.float32)  # (K, 3, 3)
    fn = np.asarray(mesh.face_normals[fidx], dtype=np.float32)            # (K, 3)
    nrms = np.repeat(fn[:, None, :], 3, axis=1)                           # (K, 3, 3)
    return _f32_b64(tris.reshape(-1, 3)), _f32_b64(nrms.reshape(-1, 3))


# ==============================================================================
# 1. Domain-Agnostic 3D Engineering Scene Builders
# ==============================================================================

_PALETTE_RGB: List[List[float]] = [
    [0.72, 0.76, 0.82],
    [0.52, 0.62, 0.74],
    [0.85, 0.45, 0.22],
    [0.44, 0.68, 0.56],
    [0.68, 0.60, 0.78],
    [0.76, 0.70, 0.48],
]


def decimate_cad_for_viewer(
    mesh: trimesh.Trimesh,
    *,
    max_faces: int = 18000,
    agg: int = 5,
) -> trimesh.Trimesh:
    """Zero-crater planar-preserving CAD decimation for 3D WebGL viewer display ONLY.

    HARD ENGINEERING RULE:
      NEVER use voxel / vertex-grid clustering or coordinate averaging on B-Rep CAD meshes!
      Voxel averaging pulls flat-plane vertices out of plane and turns thin ribs into cratered
      staircases. Strictly use (1) direct coarse B-Rep tessellation, (2) Garland-Heckbert
      Quadric Error Metrics (`fast_simplification`, agg<=6, <0.01 mm planar error), or
      (3) lossless undecimated geometry if QEM is unavailable.
    """
    if mesh is None or len(mesh.faces) <= max_faces:
        return mesh
    try:
        import fast_simplification  # type: ignore

        v_in = np.asarray(mesh.vertices, dtype=np.float32)
        f_in = np.asarray(mesh.faces, dtype=np.int32)
        v_out, f_out = fast_simplification.simplify(
            v_in,
            f_in,
            target_count=int(max_faces),
            agg=int(max(3, min(7, agg))),
        )
        if len(f_out) >= 24 and len(v_out) >= 12:
            return trimesh.Trimesh(vertices=v_out, faces=f_out, process=False)
    except Exception:
        pass
    # Safe lossless fallback — NEVER fall back to destructive voxel clustering!
    return mesh


def load_or_cache_stl_npz(stl_path: str | Path) -> trimesh.Trimesh:
    """Load an STL with an automatic binary `.npz` sidecar cache (~25-40x faster warm reloads)."""
    p = Path(stl_path)
    npz_p = p.with_suffix(".veriment_cache.npz")
    try:
        if npz_p.is_file() and npz_p.stat().st_mtime >= p.stat().st_mtime:
            with np.load(npz_p) as data:
                return trimesh.Trimesh(vertices=data["v"], faces=data["f"], process=False)
    except Exception:
        pass
    mesh = trimesh.load(str(p), force="mesh")
    try:
        np.savez(
            npz_p,
            v=np.asarray(mesh.vertices, dtype=np.float32),
            f=np.asarray(mesh.faces, dtype=np.uint32),
        )
    except Exception:
        pass
    return mesh


def cache_viewer_lod_meshes(
    bodies_full: Dict[str, trimesh.Trimesh],
    cache_npz_path: str | Path,
    *,
    max_faces: int = 5000,
    agg: int = 6,
    fingerprints: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, trimesh.Trimesh], Dict[str, Any]]:
    """Incremental zero-crater QEM viewer-LOD disk cache (~150x faster on unchanged parts between iterations!).

    Only runs Garland-Heckbert QEM (`decimate_cad_for_viewer`) on parts whose content fingerprint changed;
    all unchanged parts reload pre-decimated meshes from `cache_npz_path` in ~15 ms.
    """
    import hashlib

    cp = Path(cache_npz_path)
    meta_p = cp.with_suffix(".meta.json")
    t0 = time.perf_counter()

    def _fp(m: trimesh.Trimesh) -> str:
        v = np.ascontiguousarray(m.vertices, dtype=np.float32)
        f = np.ascontiguousarray(m.faces, dtype=np.uint32)
        h = hashlib.blake2b(digest_size=10)
        h.update(f"{len(v)}:{len(f)}:{max_faces}:{agg}".encode("ascii"))
        if len(v) > 0:
            h.update(v.tobytes())
        return h.hexdigest()

    curr_fp = {k: (fingerprints[k] if (fingerprints and k in fingerprints) else _fp(m)) for k, m in bodies_full.items()}
    prev_fp: Dict[str, str] = {}
    cached_lod: Dict[str, trimesh.Trimesh] = {}
    if cp.is_file() and meta_p.is_file():
        try:
            prev_fp = json.loads(meta_p.read_text(encoding="utf-8"))
            with np.load(cp) as data:
                for k in bodies_full:
                    if prev_fp.get(k) == curr_fp.get(k) and f"{k}__v" in data and f"{k}__f" in data:
                        cached_lod[k] = trimesh.Trimesh(vertices=data[f"{k}__v"], faces=data[f"{k}__f"], process=False)
        except Exception:
            cached_lod = {}

    out: Dict[str, trimesh.Trimesh] = {}
    rebuilt: List[str] = []
    for k, m in bodies_full.items():
        if k in cached_lod:
            out[k] = cached_lod[k]
        else:
            out[k] = decimate_cad_for_viewer(m, max_faces=max_faces, agg=agg)
            rebuilt.append(k)

    if rebuilt or not cp.is_file():
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            arrays: Dict[str, np.ndarray] = {}
            for k, m in out.items():
                arrays[f"{k}__v"] = np.asarray(m.vertices, dtype=np.float32)
                arrays[f"{k}__f"] = np.asarray(m.faces, dtype=np.uint32)
            np.savez(cp, **arrays)
            meta_p.write_text(json.dumps(curr_fp, indent=2), encoding="utf-8")
        except Exception:
            pass

    stats = {
        "cached_bodies": len(cached_lod),
        "rebuilt_bodies": len(rebuilt),
        "rebuilt_names": rebuilt,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    return out, stats


def build_cad_scene(
    meshes: Dict[str, trimesh.Trimesh],
    *,
    scene_id: str = "cad_preview",
    title: str = "CAD Assembly",
    caption: str = "",
    bed_size_xy: Optional[Tuple[float, float]] = None,
    colors: Optional[Dict[str, Sequence[float]]] = None,
    crease_angle_deg: float = 38.0,
    fast_indexed: bool = False,
    show_edges: bool = True,
    viewer_max_faces: Optional[int] = None,
    body_pack_cache: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Pack 1+ CAD meshes into a `veriment.scene3d.v1` scene with sharp edges & explode vectors.

    Set ``fast_indexed=True`` (or automatically engaged above 12k faces/body) to emit compact
    gzipped indexed buffers (`positions_gz_b64` + `indices_gz_b64`).
    Set ``viewer_max_faces`` (e.g. 18000) to engage zero-crater Garland-Heckbert QEM viewer LOD.
    Pass ``body_pack_cache`` across iterations to reuse pre-gzipped buffers for unchanged parts (<15 ms!).
    """
    import hashlib

    bodies: List[Dict[str, Any]] = []
    all_mins: List[np.ndarray] = []
    all_maxs: List[np.ndarray] = []

    for idx, (name, raw_mesh) in enumerate(meshes.items()):
        if raw_mesh is None or len(raw_mesh.faces) == 0:
            continue
        rgb = list(colors[name]) if (colors and name in colors) else _PALETTE_RGB[idx % len(_PALETTE_RGB)]
        # Reuse pre-gzipped body entry across iterations when geometry + color are unchanged!
        ckey = None
        if body_pack_cache is not None:
            v_r = np.ascontiguousarray(raw_mesh.vertices, dtype=np.float32)
            eff_max = viewer_max_faces if (viewer_max_faces and len(raw_mesh.faces) > viewer_max_faces) else None
            h = hashlib.blake2b(digest_size=8)
            h.update(f"{len(v_r)}:{len(raw_mesh.faces)}:{eff_max}:{rgb[:3]}".encode("ascii"))
            h.update(v_r.tobytes())
            ckey = h.hexdigest()
            cached = body_pack_cache.get(str(name))
            if cached and cached[0] == ckey:
                b_copy = dict(cached[1])
                bodies.append(b_copy)
                all_mins.append(raw_mesh.bounds[0])
                all_maxs.append(raw_mesh.bounds[1])
                continue

        mesh = decimate_cad_for_viewer(raw_mesh, max_faces=viewer_max_faces) if viewer_max_faces else raw_mesh
        all_mins.append(mesh.bounds[0])
        all_maxs.append(mesh.bounds[1])
        use_idx = fast_indexed or (len(mesh.faces) > 12000)
        if use_idx:
            verts = np.asarray(mesh.vertices, dtype=np.float32)
            faces = np.asarray(mesh.faces, dtype=np.uint32)
            # Omit normals & gzip-compress indexed meshes >1.2k tris -> ~4-5x smaller, client computes normals in <15ms!
            if len(mesh.faces) > 1200:
                b_dict: Dict[str, Any] = {
                    "name": str(name),
                    "color_rgb": [float(c) for c in rgb[:3]],
                    "alpha": 1.0,
                    "show_edges": show_edges,
                    "edge_angle_deg": 35,
                    "positions_gz_b64": _f32_gz_b64(verts),
                    "indices_gz_b64": _u32_gz_b64(faces.ravel()),
                }
            else:
                nrms = np.asarray(mesh.vertex_normals, dtype=np.float32)
                b_dict = {
                    "name": str(name),
                    "color_rgb": [float(c) for c in rgb[:3]],
                    "alpha": 1.0,
                    "show_edges": show_edges,
                    "edge_angle_deg": 35,
                    "positions_b64": _f32_b64(verts),
                    "normals_b64": _f32_b64(nrms),
                    "indices_b64": _u32_b64(faces.ravel()),
                }
        else:
            pos, nrm = _pack_mesh_triangles(mesh, crease_angle_deg=crease_angle_deg)
            b_dict = {
                "name": str(name),
                "color_rgb": [float(c) for c in rgb[:3]],
                "alpha": 1.0,
                "show_edges": show_edges,
                "positions_b64": _f32_b64(pos),
                "normals_b64": _f32_b64(nrm),
            }
        bodies.append(b_dict)
        if body_pack_cache is not None and ckey is not None:
            body_pack_cache[str(name)] = (ckey, dict(b_dict))

    setup: Dict[str, Any] = {}
    if bed_size_xy is not None and all_mins:
        gmin = np.min(np.vstack(all_mins), axis=0)
        gmax = np.max(np.vstack(all_maxs), axis=0)
        cx = float(0.5 * (gmin[0] + gmax[0]))
        cy = float(0.5 * (gmin[1] + gmax[1]))
        setup["bed_plate"] = {
            "size_x": float(bed_size_xy[0]),
            "size_y": float(bed_size_xy[1]),
            "z": float(gmin[2]),
            "center": [round(cx, 2), round(cy, 2)],
            "label": f"Build Plate ({int(bed_size_xy[0])}×{int(bed_size_xy[1])} mm)",
        }

    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "cad"),
        "title": title,
        "kind": "cad",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": "both" if setup else "setup",
        "caption": caption or f"{len(bodies)} body(ies) · Orbit, section, or explode",
        "bodies": bodies,
        "setup": setup,
        "result_overlays": {},
    }


def build_fea_scene(
    *,
    scene_id: str,
    title: str,
    coords: np.ndarray,
    surf_tris: np.ndarray,
    fixed_idx: Optional[np.ndarray] = None,
    vm_mpa: Optional[np.ndarray] = None,
    disp_mm: Optional[np.ndarray] = None,
    load_arrows: Optional[Sequence[Dict[str, Any]]] = None,
    hotspots: Optional[Sequence[Dict[str, Any]]] = None,
    part_name: str = "Part",
    caption: str = "",
    fdm_z_axis: bool = False,
    vmax_mpa: Optional[float] = None,
    default_layer: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a solid shaded 3D FEA Setup + Result scene from indexed surface triangles.

    Deduplicates `coords` down to surface nodes only (typically 4–6x smaller than full tet
    node arrays) so CalculiX scenes load in milliseconds with smooth stress + live deflection morphing.
    """
    coords_arr = np.asarray(coords, dtype=np.float32)
    tris_arr = np.asarray(surf_tris, dtype=np.int64)
    if len(tris_arr) == 0 or len(coords_arr) == 0:
        raise ValueError("build_fea_scene requires non-empty coords and surf_tris")

    # Compact to surface vertices only
    uniq_nodes, inv = np.unique(tris_arr.ravel(), return_inverse=True)
    compact_tris = inv.reshape(-1, 3).astype(np.uint32)
    surf_pos = coords_arr[uniq_nodes]

    # Compute smooth vertex normals via trimesh
    tm = trimesh.Trimesh(vertices=surf_pos, faces=compact_tris, process=False)
    surf_nrm = np.asarray(tm.vertex_normals, dtype=np.float32)

    bmin = surf_pos.min(axis=0)
    bmax = surf_pos.max(axis=0)
    span = float(np.max(bmax - bmin)) if len(surf_pos) else 100.0

    body: Dict[str, Any] = {
        "name": str(part_name),
        "color_rgb": [0.73, 0.77, 0.82],
        "alpha": 1.0,
        "show_edges": True,
        "edge_angle_deg": 32,
        "positions_b64": _f32_b64(surf_pos),
        "normals_b64": _f32_b64(surf_nrm),
        "indices_b64": _u32_b64(compact_tris.ravel()),
    }

    has_result = False
    if vm_mpa is not None and len(vm_mpa) == len(coords_arr):
        has_result = True
        vm_surf = np.asarray(vm_mpa[uniq_nodes], dtype=np.float32)
        hi = float(vmax_mpa) if vmax_mpa is not None else max(float(np.percentile(vm_surf, 99.5)), 0.5)
        body["result_field"] = {
            "name": "Von Mises Stress",
            "unit": "MPa",
            "cmap": "inferno",
            "vmin": 0.0,
            "vmax": round(hi, 3),
            "values_b64": _f32_b64(vm_surf),
        }

    if disp_mm is not None and len(disp_mm) == len(coords_arr):
        disp_surf = np.asarray(disp_mm[uniq_nodes], dtype=np.float32)
        u_max = float(np.max(np.linalg.norm(disp_surf, axis=1))) if len(disp_surf) else 0.0
        exag = min(200.0, max(1.0, (0.12 * span) / max(u_max, 1e-6))) if u_max > 1e-7 else 0.0
        body["disp_b64"] = _f32_b64(disp_surf)
        body["default_disp_scale"] = round(float(exag), 1)

    # Setup markers (fixed BC nodes) & load arrows
    setup: Dict[str, Any] = {"arrows": [], "markers": []}
    if fixed_idx is not None and len(fixed_idx) > 0:
        fidx = np.asarray(fixed_idx, dtype=np.int64)
        fidx = fidx[(fidx >= 0) & (fidx < len(coords_arr))]
        if len(fidx) > 600:
            fidx = fidx[:: max(1, len(fidx) // 600)]
        if len(fidx) > 0:
            setup["markers"].append(
                {
                    "points_b64": _f32_b64(coords_arr[fidx]),
                    "color_rgb": [0.13, 0.77, 0.37],
                    "size": 5.5,
                    "label": f"Fixed BC ({int(len(fixed_idx))} nodes)",
                }
            )

    for arr in (load_arrows or []):
        setup["arrows"].append(
            {
                "origin": [float(v) for v in arr["origin"]],
                "dir": [float(v) for v in arr["dir"]],
                "length": float(arr.get("length", max(8.0, 0.24 * span))),
                "color_rgb": [float(c) for c in arr.get("color_rgb", [0.94, 0.27, 0.27])],
                "label": str(arr.get("label", "Load")),
                "kind": str(arr.get("kind", "force")),
            }
        )

    if fdm_z_axis:
        setup["triad"] = {
            "origin": [round(float(bmin[0] - 0.12 * span), 2), round(float(bmin[1] - 0.12 * span), 2), round(float(bmin[2]), 2)],
            "axis": [0.0, 0.0, 1.0],
            "label": "FDM Z-Layer (Weak Axis)",
        }

    # Result hotspots
    hs_out: List[Dict[str, Any]] = []
    for idx_h, h in enumerate((hotspots or [])[:5]):
        xyz = h.get("xyz_mm") or h.get("xyz")
        if not xyz or len(xyz) < 3:
            continue
        vm_v = h.get("vm_MPa")
        lbl = h.get("label") or (f"#{idx_h + 1} {float(vm_v):.1f} MPa" if vm_v is not None else f"#{idx_h + 1}")
        hs_out.append(
            {
                "id": f"hs_{idx_h + 1}",
                "xyz": [float(v) for v in xyz[:3]],
                "label": lbl,
                "detail": str(h.get("detail") or f"Von Mises={vm_v} MPa, Z-peel={h.get('szz_MPa', 'n/a')} MPa"),
                "severity": "critical" if idx_h == 0 else "warn",
            }
        )

    layer_def = default_layer or ("result" if has_result else "setup")
    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "fea"),
        "title": title,
        "kind": "fea",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": layer_def,
        "caption": caption or (f"{part_name} · Toggle Setup (BCs/loads) vs Result (stress/deflection)"),
        "bodies": [body],
        "setup": setup,
        "result_overlays": {"hotspots": hs_out},
    }


def build_fdm_dfm_scene(
    mesh: trimesh.Trimesh,
    *,
    scene_id: str,
    part_name: str,
    title: Optional[str] = None,
    bed_size_xy: Tuple[float, float] = (256.0, 256.0),
    overhang_deg: float = 45.0,
    bed_z_tol_mm: float = 0.40,
    audit_result: Optional[Dict[str, Any]] = None,
    caption: str = "",
) -> Dict[str, Any]:
    """Build a 3D FDM manufacturability scene: part on printer bed + painted flat ceilings & overhangs."""
    pos, nrm = _pack_mesh_triangles(mesh, crease_angle_deg=38.0)
    bmin = mesh.bounds[0]
    bmax = mesh.bounds[1]
    z_bed = float(bmin[2])
    cx = float(0.5 * (bmin[0] + bmax[0]))
    cy = float(0.5 * (bmin[1] + bmax[1]))
    span = float(np.max(bmax - bmin)) if len(mesh.vertices) else 50.0

    # Auto-size bed plate cleanly so part never overhangs the visual grid
    bx = max(float(bed_size_xy[0]), float(bmax[0] - bmin[0]) * 1.35)
    by = max(float(bed_size_xy[1]), float(bmax[1] - bmin[1]) * 1.35)

    fn = np.asarray(mesh.face_normals, dtype=np.float64)
    fc = np.asarray(mesh.triangles_center, dtype=np.float64)
    fa = np.asarray(mesh.area_faces, dtype=np.float64)

    above_bed = fc[:, 2] > (z_bed + bed_z_tol_mm)
    flat_ceil_mask = above_bed & (fn[:, 2] < -0.95)
    nz_ov = -float(np.cos(np.deg2rad(90.0 - overhang_deg)))  # ~ -0.707 for 45 deg
    steep_ov_mask = above_bed & (fn[:, 2] >= -0.95) & (fn[:, 2] < nz_ov)

    flat_area = float(np.sum(fa[flat_ceil_mask])) if np.any(flat_ceil_mask) else 0.0
    ov_area = float(np.sum(fa[steep_ov_mask])) if np.any(steep_ov_mask) else 0.0

    highlights: List[Dict[str, Any]] = []
    if np.any(flat_ceil_mask):
        p_b64, n_b64 = _pack_face_subset(mesh, flat_ceil_mask)
        highlights.append(
            {
                "id": "flat_ceilings",
                "label": f"Unsupported Flat Ceiling ({flat_area:.0f} mm²)",
                "layer": "result",
                "color_rgb": [0.94, 0.27, 0.27],
                "positions_b64": p_b64,
                "normals_b64": n_b64,
            }
        )
    if np.any(steep_ov_mask):
        p_b64, n_b64 = _pack_face_subset(mesh, steep_ov_mask)
        highlights.append(
            {
                "id": "steep_overhangs",
                "label": f">{overhang_deg:.0f}° Overhang ({ov_area:.0f} mm²)",
                "layer": "result",
                "color_rgb": [0.96, 0.62, 0.04],
                "positions_b64": p_b64,
                "normals_b64": n_b64,
            }
        )

    hotspots: List[Dict[str, Any]] = []
    if audit_result:
        for idx_t, h in enumerate((audit_result.get("thin_wall_hotspots") or [])[:4]):
            xyz = h.get("xyz_mm")
            if xyz and len(xyz) >= 3:
                t_val = h.get("min_mm", h.get("thickness_mm"))
                hotspots.append(
                    {
                        "id": f"tw_{idx_t}",
                        "xyz": [float(v) for v in xyz[:3]],
                        "label": f"Thin wall {float(t_val):.2f} mm" if t_val is not None else "Thin wall",
                        "detail": f"3D ray-cast wall thickness = {t_val} mm",
                        "severity": "critical",
                    }
                )
        for idx_f, h in enumerate((audit_result.get("flat_ceiling_hotspots") or [])[:3]):
            xyz = h.get("xyz_mm")
            if xyz and len(xyz) >= 3:
                hotspots.append(
                    {
                        "id": f"fc_{idx_f}",
                        "xyz": [float(v) for v in xyz[:3]],
                        "label": f"Flat ceiling {float(h.get('area_mm2', 0)):.0f} mm²",
                        "detail": f"Horizontal downward face at Z={h.get('z_mm')} mm",
                        "severity": "critical" if float(h.get("area_mm2", 0)) >= 900 else "warn",
                    }
                )

    setup = {
        "bed_plate": {
            "size_x": round(bx, 1),
            "size_y": round(by, 1),
            "z": round(z_bed, 3),
            "center": [round(cx, 2), round(cy, 2)],
            "label": f"Print Bed ({int(bed_size_xy[0])}×{int(bed_size_xy[1])} mm)",
        },
        "arrows": [
            {
                "origin": [round(cx, 2), round(cy, 2), round(float(bmax[2]) + 0.08 * span, 2)],
                "dir": [0.0, 0.0, 1.0],
                "length": round(max(10.0, 0.22 * span), 2),
                "color_rgb": [0.98, 0.75, 0.14],
                "label": "+Z Print Build Axis",
                "kind": "bed_normal",
            }
        ],
    }

    auto_cap = caption or (
        f"{part_name} on print bed · Flat ceilings: {flat_area:.0f} mm² · >{overhang_deg:.0f}° overhangs: {ov_area:.0f} mm²"
    )
    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "dfm_fdm"),
        "title": title or f"FDM Printability — {part_name}",
        "kind": "dfm_fdm",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": "both",
        "caption": auto_cap,
        "bodies": [
            {
                "name": part_name,
                "color_rgb": [0.73, 0.77, 0.82],
                "alpha": 1.0,
                "show_edges": True,
                "positions_b64": _f32_b64(pos),
                "normals_b64": _f32_b64(nrm),
                "face_highlights": highlights,
            }
        ],
        "setup": setup,
        "result_overlays": {"hotspots": hotspots},
    }


_AXIS_DIRS: Dict[str, List[float]] = {
    "+Z": [0.0, 0.0, 1.0],
    "-Z": [0.0, 0.0, -1.0],
    "+X": [1.0, 0.0, 0.0],
    "-X": [-1.0, 0.0, 0.0],
    "+Y": [0.0, 1.0, 0.0],
    "-Y": [0.0, -1.0, 0.0],
}


def build_cnc_dfm_scene(
    mesh: trimesh.Trimesh,
    *,
    scene_id: str,
    part_name: str,
    setups: Sequence[str] = ("+Z",),
    undercut_face_mask: Optional[np.ndarray] = None,
    undercut_pct: float = 0.0,
    title: Optional[str] = None,
    caption: str = "",
) -> Dict[str, Any]:
    """Build a 3D CNC machinability scene: billet stock box, numbered setup arrows, and red undercuts."""
    pos, nrm = _pack_mesh_triangles(mesh, crease_angle_deg=38.0)
    bmin = mesh.bounds[0]
    bmax = mesh.bounds[1]
    ctr = 0.5 * (bmin + bmax)
    ext = bmax - bmin
    span = float(np.max(ext)) if len(mesh.vertices) else 50.0
    pad = max(1.5, 0.04 * span)

    arrows: List[Dict[str, Any]] = []
    for s_idx, s_name in enumerate(setups):
        axis = _AXIS_DIRS.get(str(s_name).upper())
        if not axis:
            continue
        ax_np = np.asarray(axis, dtype=np.float64)
        # Arrow starts outside stock billet and points inward along tool approach direction (-ax)
        half_proj = float(0.5 * np.abs(ax_np) @ ext) + pad + 0.30 * span
        origin = ctr + ax_np * half_proj
        arrows.append(
            {
                "origin": [round(float(v), 2) for v in origin],
                "dir": [float(-v) for v in axis],
                "length": round(max(10.0, 0.24 * span), 2),
                "color_rgb": [0.23, 0.51, 0.96],
                "label": f"Setup {s_idx + 1}: {s_name} Tool",
                "kind": "tool_axis",
            }
        )

    highlights: List[Dict[str, Any]] = []
    if undercut_face_mask is not None and len(undercut_face_mask) == len(mesh.faces) and np.any(undercut_face_mask):
        p_b64, n_b64 = _pack_face_subset(mesh, undercut_face_mask)
        highlights.append(
            {
                "id": "cnc_undercuts",
                "label": f"Unreachable 3-Axis Undercuts ({undercut_pct:.1f}%)",
                "layer": "result",
                "color_rgb": [0.94, 0.27, 0.27],
                "positions_b64": p_b64,
                "normals_b64": n_b64,
            }
        )

    setup = {
        "boxes": [
            {
                "min": [round(float(v - pad), 2) for v in bmin],
                "max": [round(float(v + pad), 2) for v in bmax],
                "color_rgb": [0.58, 0.64, 0.72],
                "label": f"Billet Stock ({ext[0]:.0f}×{ext[1]:.0f}×{ext[2]:.0f} mm)",
            }
        ],
        "arrows": arrows,
    }

    auto_cap = caption or f"{part_name} · {len(setups)} CNC setup(s) ({', '.join(setups)}) · Undercut: {undercut_pct:.1f}%"
    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "dfm_cnc"),
        "title": title or f"CNC Machinability — {part_name}",
        "kind": "dfm_cnc",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": "both",
        "caption": auto_cap,
        "bodies": [
            {
                "name": part_name,
                "color_rgb": [0.76, 0.79, 0.84],
                "alpha": 1.0,
                "show_edges": True,
                "positions_b64": _f32_b64(pos),
                "normals_b64": _f32_b64(nrm),
                "face_highlights": highlights,
            }
        ],
        "setup": setup,
        "result_overlays": {},
    }


def build_cfd_scene(
    hull_mesh: trimesh.Trimesh,
    *,
    scene_id: str,
    title: str = "3D CFD Flow & Domain",
    part_name: str = "Hull",
    domain_min: Sequence[float],
    domain_max: Sequence[float],
    flow_dir: Sequence[float] = (-1.0, 0.0, 0.0),
    speed_mps: float = 3.5,
    cp_vertices: Optional[np.ndarray] = None,
    streamlines: Optional[Sequence[Dict[str, Any]]] = None,
    caption: str = "",
) -> Dict[str, Any]:
    """Build a 3D CFD Setup (domain + inlet arrows) & Result (surface Cp + streamlines) scene."""
    verts = np.asarray(hull_mesh.vertices, dtype=np.float32)
    faces = np.asarray(hull_mesh.faces, dtype=np.uint32)
    nrms = np.asarray(hull_mesh.vertex_normals, dtype=np.float32)

    body: Dict[str, Any] = {
        "name": part_name,
        "color_rgb": [0.72, 0.76, 0.82],
        "alpha": 1.0,
        "show_edges": False,
        "positions_b64": _f32_b64(verts),
        "normals_b64": _f32_b64(nrms),
        "indices_b64": _u32_b64(faces.ravel()),
    }
    if cp_vertices is not None and len(cp_vertices) == len(verts):
        body["result_field"] = {
            "name": "Surface Pressure Cp",
            "unit": "Cp",
            "cmap": "coolwarm",
            "vmin": -1.0,
            "vmax": 1.0,
            "values_b64": _f32_b64(np.asarray(cp_vertices, dtype=np.float32)),
        }

    dmin = np.asarray(domain_min, dtype=np.float64)
    dmax = np.asarray(domain_max, dtype=np.float64)
    dctr = 0.5 * (dmin + dmax)
    fdir = np.asarray(flow_dir, dtype=np.float64)
    fdir = fdir / max(float(np.linalg.norm(fdir)), 1e-9)
    hspan = float(np.max(hull_mesh.extents)) if len(hull_mesh.vertices) else 100.0

    # Place 3 inlet arrows on the upstream face of the part's near-field
    hb_min, hb_max = hull_mesh.bounds[0], hull_mesh.bounds[1]
    hctr = 0.5 * (hb_min + hb_max)
    up_origin = hctr - fdir * (0.95 * hspan)
    lat_offset = np.array([0.0, 0.0, 0.35 * hspan]) if abs(fdir[2]) < 0.8 else np.array([0.35 * hspan, 0.0, 0.0])
    arrows = []
    for k, off in enumerate((-lat_offset, np.zeros(3), lat_offset)):
        arrows.append(
            {
                "origin": [round(float(v), 2) for v in (up_origin + off)],
                "dir": [float(v) for v in fdir],
                "length": round(0.32 * hspan, 2),
                "color_rgb": [0.23, 0.51, 0.96],
                "label": f"Inlet U∞={speed_mps:.1f} m/s" if k == 1 else "",
                "kind": "flow",
            }
        )

    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "cfd"),
        "title": title,
        "kind": "cfd",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": "both",
        "caption": caption or f"3D CFD @ {speed_mps:.1f} m/s · Setup shows wind-tunnel domain & inlet vector",
        "bodies": [body],
        "setup": {
            "boxes": [
                {
                    "min": [round(float(v), 2) for v in dmin],
                    "max": [round(float(v), 2) for v in dmax],
                    "color_rgb": [0.38, 0.65, 0.98],
                    "label": "CFD Domain",
                }
            ],
            "arrows": arrows,
        },
        "result_overlays": {"streamlines": list(streamlines or [])},
    }


# ==============================================================================
# 2. Live Session Streaming Hub (Atomic File Channel for Open Side Pane)
# ==============================================================================

class LiveSessionHub:
    """Atomic file-backed publisher/reader feeding the live `veriment_review` side pane."""

    def __init__(self, live_dir: Optional[str | Path] = None) -> None:
        self.live_dir = resolve_live_dir(live_dir)
        self.scenes_dir = self.live_dir / "scenes"
        self.images_dir = self.live_dir / "images"
        self.scenes_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.live_dir / "live_state.json"
        self.control_path = self.live_dir / "live_control.json"

    def _load_state_raw(self) -> Dict[str, Any]:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "seq": 0,
            "updated_at_utc": _utc_now_iso(),
            "session_title": "VeriMent Live Workbench",
            "project": "",
            "status": "idle",
            "active_slide_id": None,
            "phase_log": [],
            "slides": [],
        }

    def _save_state_raw(self, state: Dict[str, Any]) -> Dict[str, Any]:
        state["seq"] = int(state.get("seq", 0)) + 1
        state["updated_at_utc"] = _utc_now_iso()
        _atomic_write_json(self.state_path, state)
        return state

    def start_session(self, title: str, *, project: str = "", reset_slides: bool = True) -> Dict[str, Any]:
        st = self._load_state_raw()
        st["session_title"] = str(title)
        st["project"] = str(project)
        st["status"] = "running"
        if reset_slides:
            st["slides"] = []
            st["active_slide_id"] = None
            st["phase_log"] = []
        st["phase_log"].append(
            {"ts": _utc_now_iso(), "solver": "session", "phase": "started", "detail": str(title)}
        )
        st["phase_log"] = st["phase_log"][-16:]
        return self._save_state_raw(st)

    def publish_phase(
        self,
        solver: str,
        phase: str,
        *,
        detail: str = "",
        status: str = "running",
    ) -> Dict[str, Any]:
        st = self._load_state_raw()
        st["status"] = status
        st["phase_log"] = list(st.get("phase_log") or [])
        st["phase_log"].append(
            {"ts": _utc_now_iso(), "solver": str(solver), "phase": str(phase), "detail": str(detail)}
        )
        st["phase_log"] = st["phase_log"][-16:]
        return self._save_state_raw(st)

    def publish_scene3d(
        self,
        slide_id: str,
        label: str,
        scene: Dict[str, Any],
        *,
        badge: str = "",
        status: str = "running",
        select: bool = True,
    ) -> Dict[str, Any]:
        sid = _sanitize_id(slide_id, "scene3d")
        scene_copy = dict(scene)
        scene_copy["scene_id"] = sid
        _atomic_write_json(self.scenes_dir / f"{sid}.json", scene_copy)

        st = self._load_state_raw()
        st["status"] = status
        slides = [s for s in (st.get("slides") or []) if s.get("id") != sid]
        entry = {
            "id": sid,
            "label": str(label),
            "type": "scene3d",
            "scene_id": sid,
            "kind": str(scene_copy.get("kind", "cad")),
            "caption": str(scene_copy.get("caption", "")),
            "badge": str(badge),
            "updated_at_utc": _utc_now_iso(),
        }
        slides.append(entry)
        st["slides"] = slides
        if select or not st.get("active_slide_id"):
            st["active_slide_id"] = sid
        st["phase_log"] = list(st.get("phase_log") or [])
        st["phase_log"].append(
            {
                "ts": _utc_now_iso(),
                "solver": str(scene_copy.get("kind", "3d")),
                "phase": badge or label,
                "detail": str(scene_copy.get("caption", ""))[:120],
            }
        )
        st["phase_log"] = st["phase_log"][-16:]
        return self._save_state_raw(st)

    def publish_image2d(
        self,
        slide_id: str,
        label: str,
        image_path: str | Path,
        *,
        caption: str = "",
        badge: str = "",
        layers: Optional[Sequence[Dict[str, Any]]] = None,
        status: str = "running",
        select: bool = True,
    ) -> Dict[str, Any]:
        from env_core.review_widget import encode_webp_data_uri

        sid = _sanitize_id(slide_id, "img2d")
        payload_2d: Dict[str, Any] = {
            "id": sid,
            "type": "img",
            "label": str(label),
            "caption": str(caption),
            "src": encode_webp_data_uri(image_path, max_width=1440, quality=86),
        }
        if layers:
            layer_out = []
            for ly in layers:
                if ly.get("image_path"):
                    layer_out.append(
                        {
                            "label": str(ly.get("label", "Layer")),
                            "src": encode_webp_data_uri(ly["image_path"], max_width=1440, quality=86),
                        }
                    )
                elif ly.get("src"):
                    layer_out.append({"label": str(ly.get("label", "Layer")), "src": str(ly["src"])})
            if layer_out:
                payload_2d["layers"] = layer_out

        _atomic_write_json(self.images_dir / f"{sid}.json", payload_2d)

        st = self._load_state_raw()
        st["status"] = status
        slides = [s for s in (st.get("slides") or []) if s.get("id") != sid]
        slides.append(
            {
                "id": sid,
                "label": str(label),
                "type": "img_live",
                "scene_id": sid,
                "caption": str(caption),
                "badge": str(badge),
                "updated_at_utc": _utc_now_iso(),
            }
        )
        st["slides"] = slides
        if select or not st.get("active_slide_id"):
            st["active_slide_id"] = sid
        st["phase_log"] = list(st.get("phase_log") or [])
        st["phase_log"].append(
            {"ts": _utc_now_iso(), "solver": "2d", "phase": badge or label, "detail": str(caption)[:120]}
        )
        st["phase_log"] = st["phase_log"][-16:]
        return self._save_state_raw(st)

    def read_control(self) -> Dict[str, Any]:
        if self.control_path.is_file():
            try:
                return json.loads(self.control_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"pause_at_setup": False, "setup_action": None, "setup_scene_id": None}

    def set_control(
        self,
        *,
        pause_at_setup: Optional[bool] = None,
        setup_action: Optional[str] = None,
        setup_scene_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ctrl = self.read_control()
        if pause_at_setup is not None:
            ctrl["pause_at_setup"] = bool(pause_at_setup)
        if setup_action is not None:
            ctrl["setup_action"] = str(setup_action)
        if setup_scene_id is not None:
            ctrl["setup_scene_id"] = str(setup_scene_id)
        ctrl["updated_at_utc"] = _utc_now_iso()
        _atomic_write_json(self.control_path, ctrl)
        return ctrl

    def read_state(self, *, since_seq: Optional[int] = None) -> Dict[str, Any]:
        st = self._load_state_raw()
        ctrl = self.read_control()
        cur_seq = int(st.get("seq", 0))
        if since_seq is not None and int(since_seq) == cur_seq:
            return {"changed": False, "seq": cur_seq, "control": ctrl}
        out = dict(st)
        out["changed"] = True
        out["control"] = ctrl
        return out

    def load_asset(self, asset_id: str) -> Optional[Dict[str, Any]]:
        aid = _sanitize_id(asset_id, "")
        if not aid:
            return None
        for p in (self.scenes_dir / f"{aid}.json", self.images_dir / f"{aid}.json"):
            if p.is_file():
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    return None
        return None

    def wait_if_setup_paused(self, scene_id: str, *, timeout_s: float = 180.0, poll_s: float = 0.4) -> str:
        """If the user enabled Pause-at-Setup in the side pane, wait until they click Continue or Abort."""
        ctrl = self.read_control()
        if not ctrl.get("pause_at_setup"):
            return "continue"
        # Reset stale action and announce waiting_setup
        self.set_control(setup_action="waiting", setup_scene_id=scene_id)
        self.publish_phase("setup_gate", "waiting_setup", detail=f"Paused for Setup review ({scene_id})", status="waiting_setup")
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            cur = self.read_control()
            act = cur.get("setup_action")
            if not cur.get("pause_at_setup") or act == "continue":
                self.set_control(setup_action="")
                self.publish_phase("setup_gate", "resumed", detail=f"User approved Setup ({scene_id})", status="running")
                return "continue"
            if act == "abort":
                self.set_control(setup_action="")
                self.publish_phase("setup_gate", "aborted", detail=f"User aborted Setup ({scene_id})", status="idle")
                return "abort"
            time.sleep(poll_s)
        return "continue"
