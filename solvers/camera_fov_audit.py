#!/usr/bin/env python3
"""Universal 3D Camera Line-of-Sight & FOV Occlusion Raycast Gate (`env-camera-fov`).

Catches cameras, optical sensors, and sonar domes that pass static B-Rep collision checks
(`0` hits) yet overshoot their target or suffer severe line-of-sight occlusion from gantries,
arms, props, hoses, or enclosures.

Uses vectorized Möller–Trumbore triangle raycasting (`numpy`) against any watertight or
non-watertight assembly mesh (`.stl` or exported SolidCraft `.sc` assembly) with zero
project hardcoding.

Usage:
    env-camera-fov --mesh asm.stl --origin 228.5,128,28 --aim-dir -0.883,-0.469,0 \
        --hfov-deg 100 --vfov-deg 64 --target-z 20.0 --target-bounds -128,128,-128,128 \
        --min-unobstructed-pct 85 --json-out reports/camera_fov.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from env_core.registry import REGISTRY
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v.copy()


def _orthogonal_fallback_right(fwd: np.ndarray) -> np.ndarray:
    """Return a unit vector strictly orthogonal to `fwd` when `fwd` is parallel to `up_world`."""
    ref = np.array([0.0, 1.0, 0.0], dtype=np.float64) if abs(float(fwd[0])) > 0.85 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
    return _normalize(np.cross(fwd, ref))


def camera_basis_from_yaw_pitch(yaw_deg: float, pitch_deg: float, up_world: Sequence[float] = (0.0, 0.0, 1.0)) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return right-handed orthonormal (forward, right, up) vectors from world yaw/pitch (deg).

    - `yaw_deg`: azimuth in XY plane (`0° = +X`, `90° = +Y`, `180° = -X`).
    - `pitch_deg`: elevation above XY plane (`+` = up, `-` = down).
    Gimbal-lock free at nadir/zenith (`pitch_deg = ±90°`): preserves `yaw_deg` roll orientation.
    """
    yr = math.radians(yaw_deg)
    pr = math.radians(pitch_deg)
    fwd = _normalize(np.array([math.cos(pr) * math.cos(yr), math.cos(pr) * math.sin(yr), math.sin(pr)], dtype=np.float64))
    up_w = _normalize(np.asarray(up_world, dtype=np.float64))
    # Default world-Z up: exact analytical `right = [sin(yaw), -cos(yaw), 0]` is continuous through pitch = ±90°
    if abs(float(up_w[2])) > 0.999999:
        sign_z = 1.0 if float(up_w[2]) >= 0.0 else -1.0
        right = _normalize(np.array([sign_z * math.sin(yr), -sign_z * math.cos(yr), 0.0], dtype=np.float64))
    else:
        right = np.cross(fwd, up_w)
        if float(np.linalg.norm(right)) < 1e-6:
            right = _orthogonal_fallback_right(fwd)
        else:
            right = _normalize(right)
    up = _normalize(np.cross(right, fwd))
    return fwd, right, up


def camera_basis_from_forward(forward: Sequence[float], up_world: Sequence[float] = (0.0, 0.0, 1.0)) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal (forward, right, up) from an explicit optical forward vector."""
    fwd = _normalize(np.asarray(forward, dtype=np.float64))
    if float(np.linalg.norm(fwd)) < 1e-12:
        raise ValueError("Camera `forward` vector must be non-zero.")
    up_w = _normalize(np.asarray(up_world, dtype=np.float64))
    right = np.cross(fwd, up_w)
    if float(np.linalg.norm(right)) < 1e-6:
        right = _orthogonal_fallback_right(fwd)
    else:
        right = _normalize(right)
    up = _normalize(np.cross(right, fwd))
    return fwd, right, up


def _moller_trumbore_any_hit(
    ray_orig: np.ndarray,
    ray_dir: np.ndarray,
    v0: np.ndarray,
    e1: np.ndarray,
    e2: np.ndarray,
    t_min: float,
    t_max: float,
) -> Optional[float]:
    """Vectorized Möller–Trumbore ray vs triangle batch; returns nearest hit distance in (t_min, t_max) or None."""
    pvec = np.cross(ray_dir[None, :], e2)
    det = np.einsum("ij,ij->i", e1, pvec)
    valid = np.abs(det) > 1e-9
    if not np.any(valid):
        return None
    inv_det = 1.0 / det[valid]
    tvec = ray_orig[None, :] - v0[valid]
    u = np.einsum("ij,ij->i", tvec, pvec[valid]) * inv_det
    m = (u >= 0.0) & (u <= 1.0)
    if not np.any(m):
        return None
    qvec = np.cross(tvec[m], e1[valid][m])
    v = np.einsum("j,ij->i", ray_dir, qvec) * inv_det[m]
    m2 = (v >= 0.0) & ((u[m] + v) <= 1.0)
    if not np.any(m2):
        return None
    t = np.einsum("ij,ij->i", e2[valid][m][m2], qvec[m2]) * inv_det[m][m2]
    hit_t = t[(t > t_min) & (t < t_max)]
    if len(hit_t) == 0:
        return None
    return float(hit_t.min())


def build_planar_target_grid(
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    z_plane: float,
    grid_n: int = 13,
) -> np.ndarray:
    """Create a uniform (grid_n * grid_n, 3) grid of target points on horizontal plane `Z = z_plane`."""
    xs = np.linspace(float(x_bounds[0]), float(x_bounds[1]), int(grid_n))
    ys = np.linspace(float(y_bounds[0]), float(y_bounds[1]), int(grid_n))
    gx, gy = np.meshgrid(xs, ys, indexing="xy")
    gz = np.full_like(gx, float(z_plane))
    return np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1)


def audit_camera_fov(
    mesh: trimesh.Trimesh,
    origin_mm: Sequence[float],
    *,
    forward: Optional[Sequence[float]] = None,
    yaw_deg: Optional[float] = None,
    pitch_deg: float = 0.0,
    hfov_deg: float = 100.0,
    vfov_deg: float = 64.0,
    target_points_mm: np.ndarray,
    target_z_plane_mm: Optional[float] = None,
    near_clip_mm: float = 8.0,
    target_margin_mm: float = 2.5,
    min_in_fov_pct: float = 85.0,
    min_unobstructed_pct: float = 80.0,
) -> Dict[str, Any]:
    """Audit camera FOV coverage and 3D line-of-sight occlusion against an assembly triangle mesh.

    Parameters
    ----------
    mesh : trimesh.Trimesh
        Combined occluder geometry in world coordinates (mm).
    origin_mm : (3,)
        Camera optical center (lens nodal point) in world coordinates (mm).
    forward : (3,), optional
        Explicit optical axis direction; mutually exclusive with `yaw_deg`/`pitch_deg`.
    hfov_deg, vfov_deg : float
        Horizontal and vertical full field-of-view angles (degrees).
    target_points_mm : (N, 3) ndarray
        3D sample points representing the target region to observe.
    near_clip_mm : float
        Minimum distance along ray before counting hits (ignores the camera's own lens bezel/bracket).
    target_margin_mm : float
        Stop ray this far short of the target point so the target surface itself is not counted as an occluder.
    """
    orig = np.asarray(origin_mm, dtype=np.float64)
    if forward is not None:
        fwd, right, up = camera_basis_from_forward(forward)
    elif yaw_deg is not None:
        fwd, right, up = camera_basis_from_yaw_pitch(yaw_deg, pitch_deg)
    else:
        raise ValueError("Provide either `forward` or `yaw_deg`.")

    pts = np.asarray(target_points_mm, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) == 0:
        raise ValueError("target_points_mm must be a non-empty (N, 3) array.")

    if not (0.0 < float(hfov_deg) < 179.0) or not (0.0 < float(vfov_deg) < 179.0):
        raise ValueError(f"hfov_deg ({hfov_deg}) and vfov_deg ({vfov_deg}) must lie strictly in (0, 179).")

    tan_h = math.tan(math.radians(0.5 * hfov_deg))
    tan_v = math.tan(math.radians(0.5 * vfov_deg))

    # Precompute mesh triangles + AABB for fast coarse ray-slab pruning
    tris = np.asarray(mesh.triangles, dtype=np.float64) if mesh is not None and len(getattr(mesh, "faces", ())) > 0 else np.zeros((0, 3, 3), dtype=np.float64)
    has_tris = len(tris) > 0
    if has_tris:
        v0 = tris[:, 0, :]
        e1 = tris[:, 1, :] - v0
        e2 = tris[:, 2, :] - v0
        tri_min = tris.min(axis=1)
        tri_max = tris.max(axis=1)
        mesh_min = tri_min.min(axis=0) - 0.5
        mesh_max = tri_max.max(axis=0) + 0.5
    else:
        v0 = e1 = e2 = tri_min = tri_max = np.zeros((0, 3), dtype=np.float64)
        mesh_min = mesh_max = np.zeros(3, dtype=np.float64)

    n_total = len(pts)
    # Vectorized FOV classification + near-clip accounting
    vecs = pts - orig[None, :]
    dists = np.linalg.norm(vecs, axis=1)
    clipped_mask = dists <= (near_clip_mm + target_margin_mm)
    n_clipped = int(np.sum(clipped_mask))

    z_cam = vecs @ fwd
    x_cam = vecs @ right
    y_cam = vecs @ up
    in_front = (~clipped_mask) & (z_cam > 1e-6)
    in_fov_mask = np.zeros(n_total, dtype=bool)
    if np.any(in_front):
        in_fov_mask[in_front] = (
            (np.abs(x_cam[in_front] / z_cam[in_front]) <= tan_h)
            & (np.abs(y_cam[in_front] / z_cam[in_front]) <= tan_v)
        )

    fov_idx = np.flatnonzero(in_fov_mask)
    n_in_fov = int(len(fov_idx))
    n_unobstructed = 0
    occluder_pts: List[List[float]] = []

    if not has_tris:
        n_unobstructed = n_in_fov
    elif n_in_fov > 0:
        # Global frustum AABB pre-cull against all FOV rays at once
        fov_pts = pts[fov_idx]
        frust_min = np.minimum(orig, fov_pts.min(axis=0)) - 0.5
        frust_max = np.maximum(orig, fov_pts.max(axis=0)) + 0.5
        frust_cand = np.flatnonzero(np.all((tri_max >= frust_min) & (tri_min <= frust_max), axis=1))
        if len(frust_cand) == 0:
            n_unobstructed = n_in_fov
        else:
            f_v0 = v0[frust_cand]
            f_e1 = e1[frust_cand]
            f_e2 = e2[frust_cand]
            f_tmin = tri_min[frust_cand]
            f_tmax = tri_max[frust_cand]
            for idx in fov_idx:
                pt = pts[idx]
                dist = float(dists[idx])
                rdir = vecs[idx] / dist
                seg_min = np.minimum(orig, pt) - 0.5
                seg_max = np.maximum(orig, pt) + 0.5
                if np.any(seg_max < mesh_min) or np.any(seg_min > mesh_max):
                    n_unobstructed += 1
                    continue
                cand = np.all((f_tmax >= seg_min) & (f_tmin <= seg_max), axis=1)
                if not np.any(cand):
                    n_unobstructed += 1
                    continue
                t_hit = _moller_trumbore_any_hit(
                    orig, rdir, f_v0[cand], f_e1[cand], f_e2[cand], near_clip_mm, dist - target_margin_mm
                )
                if t_hit is None:
                    n_unobstructed += 1
                else:
                    hit_xyz = orig + t_hit * rdir
                    occluder_pts.append([round(float(x), 1) for x in hit_xyz])

    in_fov_pct = round(100.0 * n_in_fov / max(1, n_total), 1)
    unobstructed_pct = round(100.0 * n_unobstructed / max(1, n_total), 1)
    occluded_in_fov = n_in_fov - n_unobstructed

    # Aim-axis intersection with target horizontal plane (if specified)
    aim_plane_xyz: Optional[List[float]] = None
    if target_z_plane_mm is not None and abs(float(fwd[2])) > 1e-6:
        t_pl = (float(target_z_plane_mm) - float(orig[2])) / float(fwd[2])
        if t_pl > 0.0:
            p_int = orig + t_pl * fwd
            aim_plane_xyz = [round(float(x), 1) for x in p_int]

    # Summarize worst occluder centroid (if occluded)
    occluder_centroid: Optional[List[float]] = None
    if occluder_pts:
        occluder_centroid = [round(float(x), 1) for x in np.mean(np.asarray(occluder_pts), axis=0)]

    if unobstructed_pct >= min_unobstructed_pct and in_fov_pct >= min_in_fov_pct:
        verdict = "PASS"
    elif unobstructed_pct >= 0.75 * min_unobstructed_pct and in_fov_pct >= 0.75 * min_in_fov_pct:
        verdict = "WARN"
    else:
        verdict = "FAIL"

    return {
        "verdict": verdict,
        "camera": {
            "origin_mm": [round(float(x), 2) for x in orig],
            "forward": [round(float(x), 4) for x in fwd],
            "hfov_deg": float(hfov_deg),
            "vfov_deg": float(vfov_deg),
            "aim_target_plane_xyz_mm": aim_plane_xyz,
        },
        "coverage": {
            "samples_total": n_total,
            "samples_clipped": n_clipped,
            "samples_in_fov": n_in_fov,
            "samples_unobstructed": n_unobstructed,
            "samples_occluded_in_fov": occluded_in_fov,
            "in_fov_pct": in_fov_pct,
            "unobstructed_pct": unobstructed_pct,
            "min_in_fov_pct": float(min_in_fov_pct),
            "min_unobstructed_pct": float(min_unobstructed_pct),
        },
        "occlusion": {
            "occluder_triangles": int(len(tris)),
            "occluder_centroid_mm": occluder_centroid,
            "sample_occluder_hits_mm": occluder_pts[:12],
        },
    }


def _parse_vec3(txt: str) -> List[float]:
    parts = [float(x.strip()) for x in txt.split(",")]
    if len(parts) != 3:
        raise ValueError(f"Expected 3 comma-separated floats, got '{txt}'")
    return parts


def _parse_bounds4(txt: str) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    parts = [float(x.strip()) for x in txt.split(",")]
    if len(parts) != 4:
        raise ValueError(f"Expected 4 comma-separated floats (x0,x1,y0,y1), got '{txt}'")
    return (parts[0], parts[1]), (parts[2], parts[3])


def _load_occluder_mesh(mesh_path: Path, cache_root: Optional[Path] = None) -> trimesh.Trimesh:
    """Load an STL/OBJ/PLY or cached SolidCraft `.sc` assembly into a single Trimesh (safe on empty Scenes)."""
    if mesh_path.suffix.lower() == ".sc":
        from env_core.stl_cache import discover_sc_bodies, find_solidcraft_cli, load_cached_sc_meshes

        sc_exe = find_solidcraft_cli()
        c_root = cache_root or (mesh_path.parent / ".stl_cache")
        if sc_exe:
            bodies = discover_sc_bodies(mesh_path, cache_root=c_root, sc_exe=sc_exe)
            if bodies:
                meshes = load_cached_sc_meshes(mesh_path, bodies, c_root, sc_exe=sc_exe)
                valid = [m for m in meshes.values() if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0]
                return trimesh.util.concatenate(valid) if valid else trimesh.Trimesh()
            return trimesh.Trimesh()
        import tempfile
        from antigravity_cad import sc_client as SC

        with tempfile.TemporaryDirectory(prefix="env_fov_") as td:
            stl_tmp = Path(td) / f"{mesh_path.stem}.stl"
            SC.run_script([], in_file=mesh_path, out_files=[stl_tmp], timeout=240)
            loaded = trimesh.load(str(stl_tmp), force="mesh")
    else:
        loaded = trimesh.load(str(mesh_path), force="mesh")

    if isinstance(loaded, trimesh.Scene):
        dumped = loaded.dump(concatenate=True)
        if isinstance(dumped, trimesh.Trimesh):
            return dumped
        return trimesh.Trimesh()
    if isinstance(loaded, trimesh.Trimesh):
        return loaded
    return trimesh.Trimesh()


@REGISTRY.register(
    solver_id="camera_fov_audit",
    check_ids=["mech.camera_fov"],
    tier=Tier.T1_LIVE_GEOM,
    description="3D camera / optical sensor line-of-sight and FOV occlusion raycast gate.",
)
def run_camera_fov_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    t0 = time.perf_counter()
    mech = design.mechanical or {}
    raw_specs = mech.get("camera_fov")
    if not raw_specs:
        return []
    specs = raw_specs if isinstance(raw_specs, list) else [raw_specs]

    cache_root = design.project_root / ".stl_cache"
    results: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    worst_status = Status.PASS
    worst_margin = 100.0

    for idx, sp in enumerate(specs):
        if not isinstance(sp, dict):
            continue
        cam_name = str(sp.get("name") or f"camera_{idx + 1}")
        mesh_rel = sp.get("mesh") or mech.get("assembly_sc")
        if not mesh_rel:
            continue
        mp = design.resolve_path(str(mesh_rel))
        if not mp.exists():
            worst_status = Status.FAIL
            culprits.append(Culprit(cam_name, f"Occluder mesh not found: {mp}", Status.FAIL))
            continue
        mesh = _load_occluder_mesh(mp, cache_root=cache_root)
        tb = sp.get("target_bounds") or (-100.0, 100.0, -100.0, 100.0)
        tpts = build_planar_target_grid(
            (float(tb[0]), float(tb[1])),
            (float(tb[2]), float(tb[3])),
            float(sp.get("target_z_mm", 0.0)),
            grid_n=int(sp.get("grid_n", 13)),
        )
        res = audit_camera_fov(
            mesh,
            sp.get("origin_mm", [0.0, 0.0, 100.0]),
            forward=sp.get("forward"),
            yaw_deg=sp.get("yaw_deg"),
            pitch_deg=float(sp.get("pitch_deg", 0.0)),
            hfov_deg=float(sp.get("hfov_deg", 100.0)),
            vfov_deg=float(sp.get("vfov_deg", 64.0)),
            target_points_mm=tpts,
            target_z_plane_mm=float(sp.get("target_z_mm", 0.0)),
            near_clip_mm=float(sp.get("near_clip_mm", 8.0)),
            min_in_fov_pct=float(sp.get("min_in_fov_pct", 85.0)),
            min_unobstructed_pct=float(sp.get("min_unobstructed_pct", 80.0)),
        )
        res["name"] = cam_name
        results.append(res)
        cov = res["coverage"]
        m_cur = min(cov["unobstructed_pct"] - cov["min_unobstructed_pct"], cov["in_fov_pct"] - cov["min_in_fov_pct"])
        worst_margin = min(worst_margin, m_cur)
        if res["verdict"] == "FAIL":
            worst_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=cam_name,
                    message=f"in_fov={cov['in_fov_pct']:.1f}% (min {cov['min_in_fov_pct']:.0f}%), unobstructed={cov['unobstructed_pct']:.1f}% (min {cov['min_unobstructed_pct']:.0f}%)",
                    severity=Status.FAIL,
                    location_xyz_mm=res["occlusion"]["occluder_centroid_mm"],
                    suggested_fix="Relocate camera mount or trim occluding bracket/structure along line of sight.",
                )
            )
        elif res["verdict"] == "WARN" and worst_status != Status.FAIL:
            worst_status = Status.WARN
            culprits.append(
                Culprit(
                    entity=cam_name,
                    message=f"Marginal FOV coverage: in_fov={cov['in_fov_pct']:.1f}%, unobstructed={cov['unobstructed_pct']:.1f}%",
                    severity=Status.WARN,
                )
            )

    if not results and not culprits:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    rep_p = out_dir / "camera_fov_audit.json"
    rep_p.write_text(json.dumps({"cameras": results}, indent=2), encoding="utf-8")
    min_unob = min((r["coverage"]["unobstructed_pct"] for r in results), default=0.0)
    min_fov = min((r["coverage"]["in_fov_pct"] for r in results), default=0.0)
    return [
        GradeCard(
            check_id="mech.camera_fov",
            title="3D Camera Line-of-Sight & FOV Occlusion",
            discipline="assembly",
            tier=Tier.T1_LIVE_GEOM,
            status=worst_status,
            summary=f"Audited {len(results)} camera(s): worst in_fov={min_fov:.1f}%, unobstructed={min_unob:.1f}%.",
            solver="solvers.camera_fov_audit",
            margin=round(worst_margin, 2) if results else -1.0,
            elapsed_s=time.perf_counter() - t0,
            metrics=[
                Metric("Cameras Audited", len(results), ""),
                Metric("Worst In-FOV Coverage", round(min_fov, 1), "%"),
                Metric("Worst Unobstructed LOS", round(min_unob, 1), "%"),
            ],
            culprits=culprits,
            raw={"cameras": results},
        )
    ]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Veriment 3D Camera Line-of-Sight & FOV Occlusion Raycast Gate (`env-camera-fov`)")
    ap.add_argument("--mesh", type=Path, required=True, help="Assembly occluder mesh (.stl/.obj/.ply) or SolidCraft .sc file")
    ap.add_argument("--origin", type=str, required=True, help="Camera optical origin 'x,y,z' in mm")
    ap.add_argument("--aim-dir", type=str, default=None, help="Explicit forward vector 'dx,dy,dz' (overrides --yaw-deg/--pitch-deg)")
    ap.add_argument("--yaw-deg", type=float, default=None, help="World yaw in deg (0=+X, 90=+Y)")
    ap.add_argument("--pitch-deg", type=float, default=0.0, help="World pitch in deg (+up, -down)")
    ap.add_argument("--hfov-deg", type=float, default=100.0, help="Horizontal FOV (deg)")
    ap.add_argument("--vfov-deg", type=float, default=64.0, help="Vertical FOV (deg)")
    ap.add_argument("--target-z", type=float, required=True, help="Target horizontal plane elevation Z (mm)")
    ap.add_argument("--target-bounds", type=str, required=True, help="Target rectangle 'x0,x1,y0,y1' in mm")
    ap.add_argument("--grid-n", type=int, default=13, help="Grid samples per axis (default 13 -> 169 rays)")
    ap.add_argument("--near-clip-mm", type=float, default=8.0, help="Ignore occluders closer than this to lens (mm)")
    ap.add_argument("--min-in-fov-pct", type=float, default=85.0)
    ap.add_argument("--min-unobstructed-pct", type=float, default=80.0)
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    mesh_path = args.mesh.resolve()
    mesh = _load_occluder_mesh(mesh_path)

    orig = _parse_vec3(args.origin)
    fwd = _parse_vec3(args.aim_dir) if args.aim_dir else None
    xb, yb = _parse_bounds4(args.target_bounds)
    tpts = build_planar_target_grid(xb, yb, args.target_z, grid_n=args.grid_n)

    res = audit_camera_fov(
        mesh,
        orig,
        forward=fwd,
        yaw_deg=args.yaw_deg,
        pitch_deg=args.pitch_deg,
        hfov_deg=args.hfov_deg,
        vfov_deg=args.vfov_deg,
        target_points_mm=tpts,
        target_z_plane_mm=args.target_z,
        near_clip_mm=args.near_clip_mm,
        min_in_fov_pct=args.min_in_fov_pct,
        min_unobstructed_pct=args.min_unobstructed_pct,
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(res, indent=2), encoding="utf-8")

    cov = res["coverage"]
    print(
        f"[{res['verdict']}] Camera FOV Audit ({mesh_path.name}, {res['occlusion']['occluder_triangles']:,} tris): "
        f"in_fov={cov['in_fov_pct']:.1f}% ({cov['samples_in_fov']}/{cov['samples_total']}) | "
        f"unobstructed={cov['unobstructed_pct']:.1f}% ({cov['samples_unobstructed']}/{cov['samples_total']}) | "
        f"occluded_in_fov={cov['samples_occluded_in_fov']} | "
        f"aim_plane_xyz={res['camera']['aim_target_plane_xyz_mm']}"
    )
    return 0 if res["verdict"] != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
