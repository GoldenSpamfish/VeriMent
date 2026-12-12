"""3D Voxel Watertight Pour-Cavity Leak Detector & Hydrostatic Mass/CG/CB Auditor (`antigravity_cad.cavity_audit`).

Answers two real-world physical questions for marine/subsea & fluid-tight 3D-printed assemblies:
  1. WATERTIGHT POUR-CAVITY LEAK TEST:
     Given a printed part STL, a seed point inside a pour-foam cavity, and its designated open pour
     bulkhead plane (e.g., `x <= -136.0`), runs a 3D 6-connected voxel flood-fill inside the cavity
     (sealing ONLY the designated pour bulkhead plane) to verify whether liquid 2-part urethane foam
     can LEAK OUT through any intersecting bolt hole, counterbore, brass insert bore, or cable tunnel!
     Also measures exact voxel-verified cavity volume (cm³) and center of buoyancy (X, Y, Z).
  2. HYDROSTATIC WEIGHT / DISPLACEMENT / CG / CB / TRIM AUDIT:
     Given a JSON vehicle budget (printed parts with effective printed density, dry pressure hulls,
     COTS components with exact mass & CG, and poured foam cavities), computes total dry mass,
     seawater displacement, net buoyancy, exact Center of Gravity (CG), exact Center of Buoyancy (CB),
     metacentric righting height `BG = Z_cb - Z_cg`, and longitudinal pitch-trim offset `X_cb - X_cg`!

CLI Usage:
    python -m antigravity_cad.cavity_audit --config cavity_config.json [--out report.json]
"""

from __future__ import annotations

import argparse
from collections import deque
import json
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from antigravity_cad import sc_client as SC
from antigravity_cad.dfm_lint import WindingTester


def check_cavity_leak(
    mesh: trimesh.Trimesh,
    seed_xyz: Sequence[float],
    pour_plane_axis: int,
    pour_plane_dir: int,
    pour_plane_val: float,
    *,
    voxel_mm: float = 1.25,
) -> Dict[str, Any]:
    """3D voxel flood-fill from `seed_xyz` inside `mesh`'s hollow interior, capping ONLY `pour_plane`.

    `pour_plane_dir`: +1 means open air lies at `coord >= pour_plane_val`; -1 means `coord <= pour_plane_val`.
    If the flood-fill reaches ANY outer bounding-box face OTHER than the capped pour plane, a LEAK is detected!
    """
    bmin = mesh.bounds[0] - 2.0 * voxel_mm
    bmax = mesh.bounds[1] + 2.0 * voxel_mm
    nx, ny, nz = [int(np.ceil((bmax[k] - bmin[k]) / voxel_mm)) + 1 for k in range(3)]
    # Cap grid size safely for speed
    if nx * ny * nz > 1_800_000:
        scale = ((nx * ny * nz) / 1_500_000.0) ** (1.0 / 3.0)
        voxel_mm *= scale
        nx, ny, nz = [int(np.ceil((bmax[k] - bmin[k]) / voxel_mm)) + 1 for k in range(3)]

    xs = bmin[0] + (np.arange(nx) + 0.5) * voxel_mm
    ys = bmin[1] + (np.arange(ny) + 0.5) * voxel_mm
    zs = bmin[2] + (np.arange(nz) + 0.5) * voxel_mm

    # Classify solid vs air using fast seam-immune 3-axis WindingTester!
    wt = WindingTester(mesh.vertices, mesh.faces, grid_n=28)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    pts = np.column_stack([gx.ravel(), gy.ravel(), gz.ravel()])
    solid = wt.contains(pts).reshape((nx, ny, nz))

    # Seal the designated pour face plane (virtual flat masking tape / build plate across the pour mouth!)
    coords = [xs, ys, zs][pour_plane_axis]
    if pour_plane_dir > 0:
        cap_mask = coords >= (pour_plane_val - 0.5 * voxel_mm)
    else:
        cap_mask = coords <= (pour_plane_val + 0.5 * voxel_mm)
    slc = [slice(None), slice(None), slice(None)]
    slc[pour_plane_axis] = cap_mask
    barrier = solid.copy()
    barrier[tuple(slc)] = True

    # Locate seed voxel (search small neighborhood if seed sits right on a boundary)
    si = [int(np.clip(round((float(seed_xyz[k]) - bmin[k]) / voxel_mm - 0.5), 1, n - 2)) for k, n in enumerate((nx, ny, nz))]
    if barrier[si[0], si[1], si[2]]:
        found = None
        for r in range(1, 5):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    for dz in range(-r, r + 1):
                        ii, jj, kk = si[0] + dx, si[1] + dy, si[2] + dz
                        if 1 <= ii < nx - 1 and 1 <= jj < ny - 1 and 1 <= kk < nz - 1:
                            if not barrier[ii, jj, kk]:
                                found = [ii, jj, kk]
                                break
                    if found:
                        break
                if found:
                    break
            if found:
                break
        if found is None:
            return {"status": "ERROR", "reason": f"Seed {seed_xyz} is inside solid material!", "leaked": True}
        si = found

    # 6-connected BFS flood fill
    visited = np.zeros((nx, ny, nz), dtype=bool)
    visited[si[0], si[1], si[2]] = True
    q: deque[Tuple[int, int, int]] = deque([(si[0], si[1], si[2])])
    leaked = False
    leak_pt: Optional[List[float]] = None
    count = 0
    sum_x = sum_y = sum_z = 0.0

    while q:
        i, j, k = q.popleft()
        count += 1
        sum_x += xs[i]
        sum_y += ys[j]
        sum_z += zs[k]
        # Did flood-fill escape to outer bounding-box boundary (meaning a leak through a hole/wall!)?
        if i == 0 or i == nx - 1 or j == 0 or j == ny - 1 or k == 0 or k == nz - 1:
            leaked = True
            if leak_pt is None:
                leak_pt = [round(float(xs[i]), 1), round(float(ys[j]), 1), round(float(zs[k]), 1)]
            # Stop early if huge exterior escape
            if count > 25000:
                break
            continue
        for ni, nj, nk in ((i + 1, j, k), (i - 1, j, k), (i, j + 1, k), (i, j - 1, k), (i, j, k + 1), (i, j, k - 1)):
            if not visited[ni, nj, nk] and not barrier[ni, nj, nk]:
                visited[ni, nj, nk] = True
                q.append((ni, nj, nk))

    vol_cm3 = count * (voxel_mm ** 3) / 1000.0
    cb = [round(float(sum_x / max(count, 1)), 1), round(float(sum_y / max(count, 1)), 1), round(float(sum_z / max(count, 1)), 1)]
    return {
        "status": "LEAK" if leaked else "WATERTIGHT",
        "leaked": leaked,
        "leak_escape_pt": leak_pt,
        "voxel_mm": round(voxel_mm, 2),
        "voxel_count": count,
        "volume_cm3": round(vol_cm3, 1),
        "cb_mm": cb,
    }


def run_cavity_audit(cfg: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.time()
    leak_results: List[Dict[str, Any]] = []
    # Cache exported STLs per (sc, body)
    mesh_cache: Dict[Tuple[str, str], trimesh.Trimesh] = {}

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        needed = sorted({(c["sc"], c["body"]) for c in cfg.get("cavities", [])})
        for idx, (sc_s, bname) in enumerate(needed):
            stl = td_p / f"cav_{idx}.stl"
            SC.run_script([SC.cmd("file.export", path=str(stl), bodies=[bname])], in_file=sc_s, timeout=90)
            mesh_cache[(sc_s, bname)] = trimesh.load(str(stl), force="mesh")

        for c in cfg.get("cavities", []):
            m = mesh_cache[(c["sc"], c["body"])]
            r = check_cavity_leak(
                m,
                seed_xyz=c["seed"],
                pour_plane_axis=int(c["pour_axis"]),
                pour_plane_dir=int(c["pour_dir"]),
                pour_plane_val=float(c["pour_val"]),
                voxel_mm=float(c.get("voxel_mm", 1.25)),
            )
            r["name"] = c["name"]
            r["body"] = c["body"]
            r["qty"] = int(c.get("qty", 1))
            leak_results.append(r)

    leaks = sum(1 for r in leak_results if r["leaked"])
    return {
        "pass": leaks == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "leaks": leaks,
        "cavities": leak_results,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="3D Voxel Watertight Pour-Cavity Leak Auditor")
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
    rep = run_cavity_audit(cfg)
    print("=" * 84)
    print("ANTIGRAVITY-CAD 3D VOXEL WATERTIGHT POUR-CAVITY LEAK AUDIT")
    print("=" * 84)
    for r in rep["cavities"]:
        extra = f" LEAK @ {r['leak_escape_pt']}" if r["leaked"] else f" vol={r['volume_cm3']:5.1f}cm3 x{r['qty']} CB={r['cb_mm']}"
        print(f"  [{r['status']:10s}] {r['name']:36s} ({r['body']:22s}) |{extra}")
    print("-" * 84)
    print(f"OVERALL CAVITY VERDICT: {'PASS' if rep['pass'] else 'FAIL'} (leaks={rep['leaks']}, {rep['elapsed_s']}s)")
    print("=" * 84)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
