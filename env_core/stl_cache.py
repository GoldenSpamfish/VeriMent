"""Shared Content-Hashed SolidCraft STL Cache & WebGL B-Rep CAD Mesh Pipeline (`env_core.stl_cache`).

Prevents redundant `solidcraft-cli` tessellation across `thin_wall_audit`, `dfm_lint`,
`cavity_audit`, `openfoam_drag`, `calculix_fea`, and WebGL visualizers by caching exported
per-body STL meshes under `<project_root>/.stl_cache/` keyed by exact SHA-256 content hash
and export quality / analytical B-Rep chordal tolerance (`chord`).

WebGL B-Rep CAD Pipeline (`export_webgl_cad_bundle`):
  - NEVER uses voxel / vertex-grid clustering decimation (which collapses thin walls and
    creates non-manifold / inverted triangles).
  - Exports directly from analytical B-Rep via `solidcraft-cli`'s native `file.export`
    `"chord"` parameter (`0.04–0.12 mm` per body).
  - Verifies strict manifold & outward-winding invariants (`bnd=0`, `>2=0`, `wind=0`, `svol>0`).
  - Computes area-weighted crease-angle (`38°`) vertex normals so machined/printed chamfers
    stay sharp while curved lofts/cylinders shade smoothly.
  - Emits opaque (`alpha=1.0`, `BLEND=false`, `CULL_FACE=BACK`) 3-point Blinn-Phong studio
    rendering metadata for WebGL visualizers.
"""

from __future__ import annotations

import base64
from collections import deque
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import numpy as np
import trimesh


WEBGL_STUDIO_RENDER_SPEC: Dict[str, Any] = {
    "opaque_solid_defaults": {
        "alpha": 1.0,
        "blend": False,
        "cull_face": True,
        "cull_mode": "BACK",
        "depth_test": True,
        "depth_write": True,
    },
    "lighting": {
        "model": "blinn_phong_3point_studio",
        "ambient": [0.16, 0.16, 0.17],
        "shininess": 42.0,
        "specular_strength": 0.28,
        "lights": [
            {"name": "key", "dir": [0.55, 0.72, 0.42], "color": [1.0, 0.98, 0.95], "intensity": 0.88},
            {"name": "fill", "dir": [-0.65, 0.35, 0.67], "color": [0.78, 0.84, 0.94], "intensity": 0.40},
            {"name": "rim", "dir": [-0.25, -0.82, 0.52], "color": [1.0, 0.72, 0.52], "intensity": 0.36},
        ],
    },
}


def _safe_body_stem(body_name: str) -> str:
    """Convert any CAD body name (including instanced names with `:`) into a Windows-safe filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", body_name).strip().strip(".")
    if cleaned != body_name:
        h = hashlib.sha256(body_name.encode("utf-8")).hexdigest()[:6]
        return f"{cleaned}_{h}"
    return cleaned or "body"


def find_solidcraft_cli() -> Optional[str]:
    env_exe = os.environ.get("SOLIDCRAFT_EXE")
    if env_exe and Path(env_exe).exists():
        return env_exe
    found = shutil.which("solidcraft-cli")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        user_win = Path(local_app) / "Programs" / "SolidCraft" / "solidcraft-cli.exe"
        if user_win.exists():
            return str(user_win)
    default_win = Path(r"C:\Program Files\SolidCraft\solidcraft-cli.exe")
    if default_win.exists():
        return str(default_win)
    return None


def file_content_sha256(path: Path, length: int = 16) -> str:
    """Fast streaming SHA-256 of file contents (immune to mtime-only touches)."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:length]


def sc_dependency_sha256(sc_path: Path, length: int = 16) -> str:
    """Composite SHA-256 covering `sc_path` and all recursively linked child `.sc` parts."""
    root_sc = Path(sc_path).resolve()
    if root_sc.suffix.lower() != ".sc":
        return file_content_sha256(root_sc, length=length)

    visited: Set[Path] = set()
    queue: deque[Path] = deque([root_sc])
    try:
        from env_core import cad_context
    except Exception:
        cad_context = None  # type: ignore[assignment]

    while queue:
        cur = queue.popleft()
        if cur in visited or not cur.is_file():
            continue
        visited.add(cur)
        if cad_context is None or cur.suffix.lower() != ".sc":
            continue
        try:
            links = cad_context._document(cur).get("links")
            if isinstance(links, dict):
                for v in links.values():
                    if isinstance(v, dict) and v.get("path"):
                        child = (cur.parent / str(v["path"])).resolve()
                        if child not in visited and child.is_file():
                            queue.append(child)
        except Exception:
            continue

    if len(visited) <= 1:
        return file_content_sha256(root_sc, length=length)

    h = hashlib.sha256()
    base_dir = root_sc.parent
    for p in sorted(visited):
        try:
            label = p.relative_to(base_dir).as_posix()
        except ValueError:
            label = p.as_posix()
        h.update(label.encode("utf-8"))
        h.update(b":")
        h.update(file_content_sha256(p, length=64).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()[:length]


def discover_sc_bodies(
    sc_path: Path,
    *,
    cache_root: Optional[Path] = None,
    sc_exe: Optional[str] = None,
) -> List[str]:
    """Return body names in a `.sc` file, using content-hashed metadata cache when available."""
    sc_path = Path(sc_path).resolve()
    sha = sc_dependency_sha256(sc_path)
    meta_file: Optional[Path] = None
    if cache_root is not None:
        bucket = Path(cache_root).resolve() / f"{sc_path.stem}_{sha}"
        meta_file = bucket / "bodies.json"
        if meta_file.exists():
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                if data.get("sha256") == sha and isinstance(data.get("bodies"), list):
                    return [str(b) for b in data["bodies"]]
            except Exception:
                pass

    exe = sc_exe or find_solidcraft_cli()
    if not exe:
        return []

    with tempfile.TemporaryDirectory(prefix="env_sc_eval_") as td:
        jout = Path(td) / "eval.json"
        proc = subprocess.run(
            [exe, "eval", str(sc_path), "--json-out", str(jout)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if proc.returncode != 0 or not jout.exists():
            return []
        data = json.loads(jout.read_text(encoding="utf-8"))
        bodies = [str(b["name"]) for b in data.get("bodies", []) if b.get("name")]

    if meta_file is not None:
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_meta = meta_file.with_name(f".bodies_{os.getpid()}_{threading.get_ident()}.tmp")
        tmp_meta.write_text(
            json.dumps({"source": str(sc_path), "sha256": sha, "bodies": bodies}, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_meta, meta_file)
    return bodies


def get_cached_sc_stls(
    sc_path: Path,
    body_names: Sequence[str],
    cache_root: Path,
    *,
    quality: str = "standard",
    chord: Optional[float] = None,
    chord_by_body: Optional[Dict[str, float]] = None,
    sc_exe: Optional[str] = None,
) -> Dict[str, Path]:
    """Return `{body_name: stl_path}` from shared content-hashed STL cache, exporting ONLY missing bodies.

    When `chord` (or `chord_by_body[body]`) is provided (e.g. `0.04–0.12` mm), exports directly using
    `solidcraft-cli`'s analytical B-Rep `"chord"` parameter instead of coarse presets or destructive
    post-hoc decimation.
    """
    sc_path = Path(sc_path).resolve()
    sha = sc_dependency_sha256(sc_path)
    wanted = [str(b) for b in dict.fromkeys(body_names)]

    def _chord_for(b: str) -> Optional[float]:
        if chord_by_body and b in chord_by_body:
            return float(chord_by_body[b])
        if chord is not None:
            return float(chord)
        return None

    path_for: Dict[str, Path] = {}
    for b in wanted:
        ch = _chord_for(b)
        tag = f"chord_{ch:.4f}mm".replace(".", "p") if ch is not None else quality
        bucket = Path(cache_root).resolve() / f"{sc_path.stem}_{sha}_{tag}"
        bucket.mkdir(parents=True, exist_ok=True)
        path_for[b] = bucket / f"{_safe_body_stem(b)}.stl"

    missing = [b for b in wanted if not path_for[b].exists()]

    if missing:
        exe = sc_exe or find_solidcraft_cli()
        if not exe:
            raise RuntimeError("solidcraft-cli not found on PATH; cannot export `.sc` bodies to STL.")
        uniq = f"{os.getpid()}_{threading.get_ident()}"
        tmp_for: Dict[str, Path] = {}
        cmds = []
        for b in missing:
            ch = _chord_for(b)
            dst = path_for[b]
            tmp_stl = dst.with_name(f".{dst.stem}_{uniq}.tmp.stl")
            tmp_for[b] = tmp_stl
            params: Dict[str, Any] = {
                "path": str(tmp_stl),
                "format": "stl",
                "bodies": [b],
            }
            if ch is not None:
                params["chord"] = float(ch)
            else:
                params["quality"] = quality
            cmds.append({"command": "file.export", "params": params})

        try:
            with tempfile.TemporaryDirectory(prefix="env_sc_exp_") as td:
                script_path = Path(td) / f"export_{sc_path.stem}.json"
                script_path.write_text(json.dumps({"commands": cmds}, indent=2), encoding="utf-8")
                proc = subprocess.run(
                    [exe, "run", str(script_path), "--in", str(sc_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=240,
                )
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"solidcraft-cli STL export failed for {sc_path.name}: {proc.stderr.strip()[:400]}"
                    )
            for b, tmp_stl in tmp_for.items():
                if tmp_stl.exists():
                    os.replace(tmp_stl, path_for[b])
        finally:
            for tmp_stl in tmp_for.values():
                if tmp_stl.exists():
                    try:
                        tmp_stl.unlink()
                    except OSError:
                        pass

    return {b: path_for[b] for b in wanted if path_for[b].exists()}


def load_cached_sc_meshes(
    sc_path: Path,
    body_names: Sequence[str],
    cache_root: Path,
    *,
    quality: str = "standard",
    chord: Optional[float] = None,
    chord_by_body: Optional[Dict[str, float]] = None,
    sc_exe: Optional[str] = None,
) -> Dict[str, trimesh.Trimesh]:
    """Load `{body_name: trimesh.Trimesh}` via the shared content-hashed STL cache."""
    stl_map = get_cached_sc_stls(
        sc_path,
        body_names,
        cache_root,
        quality=quality,
        chord=chord,
        chord_by_body=chord_by_body,
        sc_exe=sc_exe,
    )
    out: Dict[str, trimesh.Trimesh] = {}
    for bname, stl_p in stl_map.items():
        m = trimesh.load(str(stl_p), force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
            out[bname] = m
    return out


# ==============================================================================
# Analytical B-Rep WebGL Mesh Verification, Crease Normals & Bundle Packing
# ==============================================================================


def verify_mesh_manifold_winding(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Verify strict watertight manifold & outward-winding invariants (`bnd=0, >2=0, wind=0, svol>0`).

    Pure numpy edge topology audit — catches voxel-decimation damage, open cracks,
    non-manifold pinched edges, and inverted triangles.
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) == 0 or len(verts) == 0:
        return {
            "boundary_edges": 0,
            "non_manifold_edges": 0,
            "winding_errors": 0,
            "signed_volume_mm3": 0.0,
            "valid": False,
        }

    # Build directed edges (F*3, 2)
    e01 = faces[:, [0, 1]]
    e12 = faces[:, [1, 2]]
    e20 = faces[:, [2, 0]]
    dir_edges = np.vstack([e01, e12, e20])
    # Undirected key: (min(u,v), max(u,v))
    u_min = np.minimum(dir_edges[:, 0], dir_edges[:, 1])
    u_max = np.maximum(dir_edges[:, 0], dir_edges[:, 1])
    is_fwd = dir_edges[:, 0] < dir_edges[:, 1]

    # Encode edge pairs into single int64 keys for fast vectorized counting
    n_v = int(len(verts)) + 1
    undir_keys = u_min * n_v + u_max
    uniq_keys, inv_idx, counts = np.unique(undir_keys, return_inverse=True, return_counts=True)

    boundary_edges = int(np.sum(counts == 1))
    non_manifold_edges = int(np.sum(counts > 2))

    # For manifold interior edges (count == 2), consistent winding requires exactly 1 forward & 1 backward!
    fwd_sums = np.bincount(inv_idx, weights=is_fwd.astype(np.int64), minlength=len(uniq_keys))
    interior_mask = counts == 2
    winding_errors = int(np.sum(interior_mask & (fwd_sums != 1)))

    # Signed volume: sum(dot(v0, cross(v1, v2))) / 6
    v0 = verts[faces[:, 0]]
    v1 = verts[faces[:, 1]]
    v2 = verts[faces[:, 2]]
    signed_vol = float(np.sum(np.einsum("ij,ij->i", v0, np.cross(v1, v2))) / 6.0)

    valid = (
        boundary_edges == 0
        and non_manifold_edges == 0
        and winding_errors == 0
        and signed_vol > 0.0
    )
    return {
        "boundary_edges": boundary_edges,
        "non_manifold_edges": non_manifold_edges,
        "winding_errors": winding_errors,
        "signed_volume_mm3": round(signed_vol, 3),
        "valid": bool(valid),
    }


def compute_crease_normals(
    mesh: trimesh.Trimesh,
    crease_angle_deg: float = 38.0,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute unindexed triangle `(positions_f32, normals_f32)` with area-weighted crease-angle vertex normals.

    Adjacent faces meeting at `<= crease_angle_deg` smooth-blend proportionally to face area,
    while sharp machined/printed edges (`> crease_angle_deg`) remain crisp with zero shading bleed.
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.intp)
    n_faces = len(faces)
    if n_faces == 0:
        empty = np.zeros((0, 3), dtype=np.float32)
        return empty, empty

    f0 = faces[:, 0]
    f1 = faces[:, 1]
    f2 = faces[:, 2]
    v0 = verts[f0]
    e1 = verts[f1] - v0
    e2 = verts[f2] - v0

    # Component-wise cross product (3-4x faster than np.cross)
    cx = e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1]
    cy = e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2]
    cz = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]

    inv_len = 1.0 / np.maximum(np.sqrt(cx * cx + cy * cy + cz * cz), 1e-12)
    fnx = cx * inv_len
    fny = cy * inv_len
    fnz = cz * inv_len

    wx = cx * 0.5  # area-weighted normal = 0.5 * cross(e1, e2)
    wy = cy * 0.5
    wz = cz * 0.5

    n_verts = len(verts)
    vx = (
        np.bincount(f0, weights=wx, minlength=n_verts)
        + np.bincount(f1, weights=wx, minlength=n_verts)
        + np.bincount(f2, weights=wx, minlength=n_verts)
    )
    vy = (
        np.bincount(f0, weights=wy, minlength=n_verts)
        + np.bincount(f1, weights=wy, minlength=n_verts)
        + np.bincount(f2, weights=wy, minlength=n_verts)
    )
    vz = (
        np.bincount(f0, weights=wz, minlength=n_verts)
        + np.bincount(f1, weights=wz, minlength=n_verts)
        + np.bincount(f2, weights=wz, minlength=n_verts)
    )

    v_len = np.sqrt(vx * vx + vy * vy + vz * vz)
    v_good = v_len > 1e-12
    v_inv = np.where(v_good, 1.0 / np.where(v_good, v_len, 1.0), 0.0)
    vnx = vx * v_inv
    vny = vy * v_inv
    vnz = vz * v_inv

    rad = max(0.0, min(math.pi, math.radians(float(crease_angle_deg))))
    cos_thresh = math.cos(rad)
    # By spherical triangle inequality, if every incident face normal at vertex v is within
    # crease_angle/2 of the average vertex normal v_nrm[v], then every pair of incident faces
    # at v is guaranteed within crease_angle — no sorting or pairwise dot products needed!
    cos_half_safe = min(1.0, math.cos(0.5 * rad) + 1e-9)

    d0 = fnx * vnx[f0] + fny * vny[f0] + fnz * vnz[f0]
    d1 = fnx * vnx[f1] + fny * vny[f1] + fnz * vnz[f1]
    d2 = fnx * vnx[f2] + fny * vny[f2] + fnz * vnz[f2]

    crease_v = ~v_good
    bad0 = d0 < cos_half_safe
    if bad0.any():
        crease_v[f0[bad0]] = True
    bad1 = d1 < cos_half_safe
    if bad1.any():
        crease_v[f1[bad1]] = True
    bad2 = d2 < cos_half_safe
    if bad2.any():
        crease_v[f2[bad2]] = True

    corner_verts = faces.ravel()
    out_pos = np.asarray(verts, dtype=np.float32)[corner_verts]

    v_nrm = np.empty((n_verts, 3), dtype=np.float32)
    v_nrm[:, 0] = vnx
    v_nrm[:, 1] = vny
    v_nrm[:, 2] = vnz
    out_nrm = v_nrm[corner_verts]

    if not crease_v.any():
        return out_pos, out_nrm

    c_idx = np.flatnonzero(crease_v[corner_verts])
    if c_idx.size == 0:
        return out_pos, out_nrm

    c_verts = corner_verts[c_idx]
    c_faces = c_idx // 3
    order = np.argsort(c_verts, kind="quicksort")
    v_sorted = c_verts[order]
    f_sorted = c_faces[order]

    change = np.empty(len(v_sorted), dtype=bool)
    change[0] = True
    change[1:] = v_sorted[1:] != v_sorted[:-1]
    starts = np.flatnonzero(change)
    counts = np.diff(np.append(starts, len(v_sorted)))

    fn_sorted = np.column_stack((fnx[f_sorted], fny[f_sorted], fnz[f_sorted]))
    wn_sorted = np.column_stack((wx[f_sorted], wy[f_sorted], wz[f_sorted]))
    acc = np.empty((len(order), 3), dtype=np.float64)

    # Valence-bucketed batched BLAS matmul for crease vertices (k <= 24), per-hub BLAS for > 24
    for k in np.unique(counts):
        k_int = int(k)
        g_idx = np.flatnonzero(counts == k_int)
        if k_int == 1:
            idx1 = starts[g_idx]
            acc[idx1] = wn_sorted[idx1]
        elif k_int <= 24:
            idx_2d = starts[g_idx, None] + np.arange(k_int, dtype=np.intp)[None, :]
            fn_k = fn_sorted[idx_2d]
            wn_k = wn_sorted[idx_2d]
            dots = np.matmul(fn_k, fn_k.swapaxes(1, 2))
            mask = (dots >= cos_thresh).astype(np.float64)
            acc[idx_2d] = np.matmul(mask, wn_k)
        else:
            for u in g_idx:
                s = int(starts[u])
                sl = slice(s, s + k_int)
                fn_g = fn_sorted[sl]
                wn_g = wn_sorted[sl]
                mask = (fn_g @ fn_g.T) >= cos_thresh
                acc[sl] = mask.astype(np.float64) @ wn_g

    al = np.sqrt(acc[:, 0] ** 2 + acc[:, 1] ** 2 + acc[:, 2] ** 2)
    good = al > 1e-12
    res_sorted = np.where(good[:, None], acc / np.where(good, al, 1.0)[:, None], fn_sorted)
    out_nrm[c_idx[order]] = res_sorted.astype(np.float32)
    return out_pos, out_nrm


def pack_webgl_mesh(
    mesh: trimesh.Trimesh,
    *,
    name: str = "Part",
    crease_angle_deg: float = 38.0,
    color_rgb: Optional[Sequence[float]] = None,
    alpha: float = 1.0,
    auto_fix_winding: bool = True,
    strict_manifold: bool = False,
) -> Dict[str, Any]:
    """Verify manifold/winding invariants and pack one solid CAD mesh for opaque WebGL rendering."""
    work = mesh.copy()
    topo = verify_mesh_manifold_winding(work)
    if auto_fix_winding and topo["signed_volume_mm3"] < 0.0 and topo["winding_errors"] == 0:
        work.invert()
        topo = verify_mesh_manifold_winding(work)

    if strict_manifold and not topo["valid"]:
        raise ValueError(
            f"CAD mesh `{name}` failed WebGL B-Rep manifold/winding proof: "
            f"bnd={topo['boundary_edges']}, >2={topo['non_manifold_edges']}, "
            f"wind={topo['winding_errors']}, svol={topo['signed_volume_mm3']} mm^3"
        )

    pos_f32, nrm_f32 = compute_crease_normals(work, crease_angle_deg=crease_angle_deg)
    bmin = np.min(pos_f32, axis=0).tolist() if len(pos_f32) else [0.0, 0.0, 0.0]
    bmax = np.max(pos_f32, axis=0).tolist() if len(pos_f32) else [0.0, 0.0, 0.0]

    rgb = [float(c) for c in (color_rgb if color_rgb is not None else [0.74, 0.76, 0.80])]
    if any(c > 1.0 for c in rgb):
        rgb = [round(c / 255.0, 4) for c in rgb]

    return {
        "name": name,
        "triangle_count": int(len(work.faces)),
        "vertex_count": int(len(pos_f32)),
        "crease_angle_deg": float(crease_angle_deg),
        "color_rgb": rgb[:3],
        "alpha": float(alpha),
        "opaque": float(alpha) >= 0.999,
        "bbox_min_mm": [round(float(x), 3) for x in bmin],
        "bbox_max_mm": [round(float(x), 3) for x in bmax],
        "topology": topo,
        "positions_b64": base64.b64encode(np.ascontiguousarray(pos_f32, dtype="<f4").tobytes()).decode("ascii"),
        "normals_b64": base64.b64encode(np.ascontiguousarray(nrm_f32, dtype="<f4").tobytes()).decode("ascii"),
    }


def export_webgl_cad_bundle(
    source: Union[Path, str, Dict[str, trimesh.Trimesh]],
    body_specs: Optional[Sequence[Union[str, Dict[str, Any]]]] = None,
    *,
    cache_root: Optional[Path] = None,
    out_json: Optional[Path] = None,
    default_chord_mm: float = 0.08,
    crease_angle_deg: float = 38.0,
    strict_manifold: bool = False,
    sc_exe: Optional[str] = None,
) -> Dict[str, Any]:
    """Export analytical B-Rep CAD bodies to a verified, crease-shaded, opaque WebGL bundle.

    Accepts either:
      - A SolidCraft `.sc` path (exports via `solidcraft-cli` native analytical `chord` parameter,
        clamped within `[0.01, 0.50]` mm, default `0.08 mm` — NEVER voxel clustering decimation!), OR
      - An in-memory `{body_name: trimesh.Trimesh}` mapping (universal STEP/STL/test path).
    """
    chord_clamped = max(0.01, min(0.50, float(default_chord_mm)))
    specs_map: Dict[str, Dict[str, Any]] = {}
    if body_specs:
        for item in body_specs:
            if isinstance(item, str):
                specs_map[item] = {"name": item, "chord_mm": chord_clamped}
            elif isinstance(item, dict) and item.get("name"):
                nm = str(item["name"])
                specs_map[nm] = dict(item)
                specs_map[nm].setdefault("chord_mm", chord_clamped)

    meshes_by_name: Dict[str, trimesh.Trimesh]
    source_label: str
    if isinstance(source, dict):
        source_label = "in_memory_meshes"
        if specs_map:
            meshes_by_name = {nm: source[nm] for nm in specs_map if nm in source}
        else:
            meshes_by_name = dict(source)
            for nm in meshes_by_name:
                specs_map[nm] = {"name": nm, "chord_mm": chord_clamped}
    else:
        sc_path = Path(source).resolve()
        source_label = sc_path.name
        croot = Path(cache_root).resolve() if cache_root else (sc_path.parent / ".stl_cache")
        if not specs_map:
            for nm in discover_sc_bodies(sc_path, cache_root=croot, sc_exe=sc_exe):
                specs_map[nm] = {"name": nm, "chord_mm": chord_clamped}
        chord_by_body = {
            nm: max(0.01, min(0.50, float(sp.get("chord_mm", chord_clamped))))
            for nm, sp in specs_map.items()
        }
        meshes_by_name = load_cached_sc_meshes(
            sc_path,
            list(specs_map.keys()),
            croot,
            chord_by_body=chord_by_body,
            sc_exe=sc_exe,
        )

    packed_bodies: List[Dict[str, Any]] = []
    all_valid = True
    total_tris = 0
    for nm, mesh in meshes_by_name.items():
        sp = specs_map.get(nm, {})
        entry = pack_webgl_mesh(
            mesh,
            name=nm,
            crease_angle_deg=float(sp.get("crease_angle_deg", crease_angle_deg)),
            color_rgb=sp.get("color_rgb"),
            alpha=float(sp.get("alpha", 1.0)),
            strict_manifold=strict_manifold,
        )
        entry["chord_mm"] = float(sp.get("chord_mm", chord_clamped))
        if not entry["topology"]["valid"]:
            all_valid = False
        total_tris += entry["triangle_count"]
        packed_bodies.append(entry)

    bundle = {
        "schema": "veriment.webgl_cad_bundle.v1",
        "source": source_label,
        "tessellation_mode": "analytical_brep_chord",
        "crease_angle_deg": float(crease_angle_deg),
        "all_manifold_outward": all_valid,
        "body_count": len(packed_bodies),
        "total_triangles": total_tris,
        "render_spec": WEBGL_STUDIO_RENDER_SPEC,
        "bodies": packed_bodies,
    }
    if out_json is not None:
        op = Path(out_json).resolve()
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    return bundle
