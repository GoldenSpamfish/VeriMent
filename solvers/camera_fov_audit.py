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
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh


def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v.copy()


def camera_basis_from_yaw_pitch(yaw_deg: float, pitch_deg: float, up_world: Sequence[float] = (0.0, 0.0, 1.0)) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return right-handed orthonormal (forward, right, up) vectors from world yaw/pitch (deg).

    - `yaw_deg`: azimuth in XY plane (`0° = +X`, `90° = +Y`, `180° = -X`).
    - `pitch_deg`: elevation above XY plane (`+` = up, `-` = down).
    """
    yr = math.radians(yaw_deg)
    pr = math.radians(pitch_deg)
    fwd = _normalize(np.array([math.cos(pr) * math.cos(yr), math.cos(pr) * math.sin(yr), math.sin(pr)], dtype=np.float64))
    up_w = _normalize(np.asarray(up_world, dtype=np.float64))
    right = np.cross(fwd, up_w)
    if float(np.linalg.norm(right)) < 1e-6:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    right = _normalize(right)
    up = _normalize(np.cross(right, fwd))
    return fwd, right, up


def camera_basis_from_forward(forward: Sequence[float], up_world: Sequence[float] = (0.0, 0.0, 1.0)) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal (forward, right, up) from an explicit optical forward vector."""
    fwd = _normalize(np.asarray(forward, dtype=np.float64))
    up_w = _normalize(np.asarray(up_world, dtype=np.float64))
    right = np.cross(fwd, up_w)
    if float(np.linalg.norm(right)) < 1e-6:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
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

    tan_h = math.tan(math.radians(0.5 * hfov_deg))
    tan_v = math.tan(math.radians(0.5 * vfov_deg))

    # Precompute mesh triangles + AABB for fast coarse ray-slab pruning
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    has_tris = len(tris) > 0
    if has_tris:
        v0 = tris[:, 0, :]
        e1 = tris[:, 1, :] - v0
        e2 = tris[:, 2, :] - v0
        tri_min = tris.min(axis=1)
        tri_max = tris.max(axis=1)
    else:
        v0 = e1 = e2 = tri_min = tri_max = np.zeros((0, 3), dtype=np.float64)

    n_total = len(pts)
    n_in_fov = 0
    n_unobstructed = 0
    occluder_pts: List[List[float]] = []

    for pt in pts:
        vec = pt - orig
        dist = float(np.linalg.norm(vec))
        if dist <= near_clip_mm + target_margin_mm:
            continue
        rdir = vec / dist
        z_cam = float(np.dot(vec, fwd))
        if z_cam <= 1e-6:
            continue
        x_cam = float(np.dot(vec, right))
        y_cam = float(np.dot(vec, up))
        if abs(x_cam / z_cam) > tan_h or abs(y_cam / z_cam) > tan_v:
            continue
        n_in_fov += 1

        if not has_tris:
            n_unobstructed += 1
            continue

        # Coarse segment AABB filter before Möller–Trumbore
        seg_min = np.minimum(orig, pt) - 0.5
        seg_max = np.maximum(orig, pt) + 0.5
        cand = np.all((tri_max >= seg_min) & (tri_min <= seg_max), axis=1)
        if not np.any(cand):
            n_unobstructed += 1
            continue

        t_hit = _moller_trumbore_any_hit(
            orig, rdir, v0[cand], e1[cand], e2[cand], near_clip_mm, dist - target_margin_mm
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
    elif unobstructed_pct >= 0.75 * min_unobstructed_pct:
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="VeriMent 3D Camera Line-of-Sight & FOV Occlusion Raycast Gate (`env-camera-fov`)")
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
    if mesh_path.suffix.lower() == ".sc":
        import tempfile
        from antigravity_cad import sc_client as SC

        with tempfile.TemporaryDirectory(prefix="env_fov_") as td:
            stl_tmp = Path(td) / f"{mesh_path.stem}.stl"
            SC.run_script([], in_file=mesh_path, out_files=[stl_tmp], timeout=240)
            loaded = trimesh.load(str(stl_tmp), force="mesh")
    else:
        loaded = trimesh.load(str(mesh_path), force="mesh")

    if isinstance(loaded, trimesh.Scene):
        mesh = loaded.dump(concatenate=True)
    else:
        mesh = loaded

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
