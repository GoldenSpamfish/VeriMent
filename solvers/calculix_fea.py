"""Tier-2 CalculiX Heavy Continuum Static & Modal Eigenfrequency FEA Solver (`mech.fea_heavy_modal`).

Meshes any watertight CAD STL (or SolidCraft assembly body) into quadratic 10-node tetrahedra (`C3D10`)
via `Gmsh` and solves both:
  1. Static 3D Continuum Structural Analysis (`*STATIC`) — supports isotropic AND FDM orthotropic
     (`*ELASTIC, TYPE=ENGINEERING CONSTANTS`) materials, geometric box/cylinder/plane boundary
     conditions, distributed forces + torque couples, peak & p99 Von Mises stress, interlayer Z-peel
     stress, max deflection, safety factors, and 3D stress hotspot localization.
  2. Structural Modal Eigenfrequency Analysis (`*FREQUENCY`) — extracts the first N natural vibration
     modes (Hz) and checks resonance separation against motor/propeller blade-pass harmonics or
     3D-printer input-shaper bandwidths.

Executes inside `ag-env-tier2:latest` (CalculiX `ccx` 2.21 + Gmsh 4.12.1, multi-threaded via OMP).
Consistent FEA unit system inside CalculiX: mm, N, tonne (1e-12 kg/m^3), s -> MPa, mm, Hz.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import yaml

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import trimesh

from env_core.backends import probe_backends, run_in_docker
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


ENV_ROOT = Path(__file__).resolve().parent.parent
MATERIALS_PATH = ENV_ROOT / "library" / "materials" / "materials.yaml"


def load_material_spec(material: str | Dict[str, Any]) -> Dict[str, Any]:
    """Resolve material properties from `library/materials/materials.yaml` or inline dict."""
    if isinstance(material, dict):
        m = dict(material)
    else:
        db = (yaml.safe_load(MATERIALS_PATH.read_text(encoding="utf-8")) or {}).get("materials", {})
        if material not in db:
            raise KeyError(f"Unknown material {material!r}; available: {sorted(db.keys())}")
        m = dict(db[material])
        m.setdefault("id", material)

    e_xy = float(m.get("E_xy_MPa", m.get("E_MPa", 2100.0)))
    e_z = float(m.get("E_z_MPa", e_xy))
    nu = float(m.get("nu_xy", m.get("nu", 0.35)))
    rho = float(m.get("density_kg_m3", 1070.0))
    y_mp = float(m.get("yield_MPa", m.get("tensile_yield_MPa", 45.0)))
    iz_mp = float(m.get("interlayer_yield_MPa", y_mp))
    return {
        "name": str(m.get("name", m.get("id", "Custom Material"))),
        "E_xy_MPa": e_xy,
        "E_z_MPa": e_z,
        "nu": nu,
        "density_kg_m3": rho,
        "yield_MPa": y_mp,
        "interlayer_yield_MPa": iz_mp,
        "orthotropic": abs(e_z - e_xy) > 1e-3,
    }


# ==============================================================================
# 1. Container-Side Gmsh Meshing + CalculiX Deck Generator + FRD/DAT Parser
# ==============================================================================

_CONTAINER_CCX_PY = r'''
import json, math, os, re, shutil, subprocess, sys
from pathlib import Path
import numpy as np
import gmsh

work_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
cfg = json.loads((work_dir / "fea_job.json").read_text())
out_dir.mkdir(parents=True, exist_ok=True)

stl_path = str(work_dir / "part.stl")
mesh_size = float(cfg.get("mesh_size_mm", 5.0))
elem_order = int(cfg.get("element_order", 2))  # 2 = C3D10 (quadratic tet, no shear locking!)
n_modes = int(cfg.get("n_modes", 6))
n_threads = int(cfg.get("n_threads") or 0) or min(16, os.cpu_count() or 1)  # 0: every core
mat = cfg["material"]

# ------------------------------------------------------------------
# 1. Mesh STL -> 3D Tetrahedra with Gmsh
# ------------------------------------------------------------------
gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.option.setNumber("Mesh.CharacteristicLengthMin", max(0.3, mesh_size * 0.35))
gmsh.option.setNumber("Mesh.CharacteristicLengthMax", mesh_size)
gmsh.option.setNumber("Mesh.Algorithm3D", 1)  # Delaunay 3D (very robust on STL volumes)
gmsh.option.setNumber("Mesh.Optimize", 1)
gmsh.option.setNumber("Mesh.OptimizeNetgen", 0)  # Avoid Netgen hangs/inversions on quadratic thin flexures

gmsh.merge(stl_path)
surfs = gmsh.model.getEntities(2)
if not surfs:
    raise RuntimeError("Gmsh failed to read surface triangles from STL.")
loop = gmsh.model.geo.addSurfaceLoop([s[1] for s in surfs])
vol = gmsh.model.geo.addVolume([loop])
gmsh.model.geo.synchronize()
gmsh.model.mesh.generate(3)
if elem_order == 2:
    gmsh.model.mesh.setOrder(2)

# Extract nodes and tetrahedra directly from Gmsh API (zero file-format ambiguity!)
node_tags, node_coords, _ = gmsh.model.mesh.getNodes()
node_tags = np.asarray(node_tags, dtype=np.int64)
coords = np.asarray(node_coords, dtype=np.float64).reshape(-1, 3)

# Re-index nodes compactly 1..N for clean CalculiX indexing
tag_to_idx = {int(t): i + 1 for i, t in enumerate(node_tags)}
n_nodes = len(node_tags)

tet_type = 11 if elem_order == 2 else 4  # Gmsh: 4=4-node tet, 11=10-node tet
elem_types, elem_tags_list, elem_nodes_list = gmsh.model.mesh.getElements(3)
tets = None
for et, en in zip(elem_types, elem_nodes_list):
    if et == tet_type:
        npe = 10 if elem_order == 2 else 4
        raw = np.asarray(en, dtype=np.int64).reshape(-1, npe)
        # Map Gmsh node IDs to compact 1..N
        mapped = np.vectorize(tag_to_idx.__getitem__)(raw)
        if elem_order == 2:
            # CRITICAL: Gmsh 10-node tet swaps nodes 8 and 9 (0-based) vs CalculiX/Abaqus C3D10!
            # Gmsh order:   (0,1,2,3, 4(0-1), 5(1-2), 6(2-0), 7(0-3), 8(2-3), 9(1-3))
            # CalculiX C3D10: (0,1,2,3, 4(0-1), 5(1-2), 6(2-0), 7(0-3), 8(1-3), 9(2-3))
            mapped = mapped[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]
        tets = mapped
        break

# Also grab surface triangles (from 2D entities) for fast 3D rendering on Windows
surf_types, _, surf_nodes_list = gmsh.model.mesh.getElements(2)
surf_tris = []
for et, en in zip(surf_types, surf_nodes_list):
    if et == 2:   # 3-node triangle
        raw = np.asarray(en, dtype=np.int64).reshape(-1, 3)
        surf_tris.append(np.vectorize(tag_to_idx.__getitem__)(raw) - 1)
    elif et == 9: # 6-node triangle -> take 3 corner nodes for plotting
        raw = np.asarray(en, dtype=np.int64).reshape(-1, 6)[:, :3]
        surf_tris.append(np.vectorize(tag_to_idx.__getitem__)(raw) - 1)
surf_tris_arr = np.vstack(surf_tris) if surf_tris else np.zeros((0, 3), dtype=np.int32)

gmsh.finalize()

if tets is None or len(tets) == 0:
    raise RuntimeError(f"Gmsh generated 0 3D tetrahedral elements (type={tet_type}). Ensure STL is closed/watertight.")

# Check positive Jacobian orientation on C3D4/C3D10 corner nodes (swap nodes 1 & 2 if inverted!)
v0 = coords[tets[:, 0] - 1]
v1 = coords[tets[:, 1] - 1]
v2 = coords[tets[:, 2] - 1]
v3 = coords[tets[:, 3] - 1]
vol6 = np.einsum("ij,ij->i", np.cross(v1 - v0, v2 - v0), v3 - v0)
inv_mask = vol6 < 0
if np.any(inv_mask):
    if elem_order == 2:
        # Swap corners 1<->2 and corresponding midside edges: (4<->6, 8<->9)
        tets[inv_mask] = tets[inv_mask][:, [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]]
    else:
        tets[inv_mask] = tets[inv_mask][:, [0, 2, 1, 3]]
total_vol_mm3 = float(np.sum(np.abs(vol6)) / 6.0)

# ------------------------------------------------------------------
# 2. Geometric Node-Set Selection (Fixed BCs & Load Regions)
# ------------------------------------------------------------------
bmin = coords.min(axis=0)
bmax = coords.max(axis=0)
axis_map = {"x": 0, "y": 1, "z": 2}

def select_nodes(sel: dict) -> np.ndarray:
    """Return 0-based indices into `coords` matching box/cylinder/plane selector."""
    kind = str(sel.get("kind", "plane")).lower()
    if kind == "box":
        lo = np.asarray(sel["min_mm"], dtype=np.float64)
        hi = np.asarray(sel["max_mm"], dtype=np.float64)
        mask = np.all((coords >= lo) & (coords <= hi), axis=1)
    elif kind == "cylinder":
        ctr = np.asarray(sel["center_mm"], dtype=np.float64)
        ax = axis_map[str(sel.get("axis", "x")).lower()]
        r_max = float(sel["radius_mm"])
        r_min = float(sel.get("inner_radius_mm", 0.0))
        hlen = float(sel.get("half_len_mm", 1e6))
        d = coords - ctr
        axial = np.abs(d[:, ax])
        rad_axes = [i for i in (0, 1, 2) if i != ax]
        rad = np.sqrt(d[:, rad_axes[0]]**2 + d[:, rad_axes[1]]**2)
        mask = (axial <= hlen) & (rad <= r_max) & (rad >= r_min)
    elif kind == "plane":
        ax = axis_map[str(sel.get("axis", "x")).lower()]
        side = str(sel.get("side", "min")).lower()
        tol = float(sel.get("tol_mm", max(1.5, mesh_size * 0.45)))
        if "coord_mm" in sel:
            ref = float(sel["coord_mm"])
        else:
            ref = float(bmin[ax] if side == "min" else bmax[ax])
        mask = np.abs(coords[:, ax] - ref) <= tol
    else:
        raise ValueError(f"Unsupported selector kind: {kind}")
    idx = np.where(mask)[0]
    # Fallback: expand tolerance once if exact selector caught 0 nodes
    if len(idx) == 0 and kind == "plane":
        ax = axis_map[str(sel.get("axis", "x")).lower()]
        ref = float(sel.get("coord_mm", bmin[ax] if sel.get("side", "min") == "min" else bmax[ax]))
        order = np.argsort(np.abs(coords[:, ax] - ref))
        idx = order[:max(6, min(24, n_nodes // 20))]
    return idx

fixed_idx_set = set()
for fs in cfg.get("fixed_regions", []):
    for i in select_nodes(fs):
        fixed_idx_set.add(int(i))
fixed_idx = np.array(sorted(fixed_idx_set), dtype=np.int64)
if len(fixed_idx) < 3:
    raise RuntimeError(f"Fixed boundary condition matched only {len(fixed_idx)} nodes (need >= 3 to constrain rigid-body motion).")

# Compute nodal CLOAD vectors [Fx, Fy, Fz] per node (0-based)
nodal_loads = {}  # node_1based -> [fx, fy, fz]
total_applied_force = np.zeros(3, dtype=np.float64)
for ls in cfg.get("load_regions", []):
    l_idx = select_nodes(ls)
    # Exclude fixed nodes from loaded set
    l_idx = np.array([i for i in l_idx if i not in fixed_idx_set], dtype=np.int64)
    if len(l_idx) == 0:
        raise RuntimeError(f"Load region matched 0 non-fixed nodes: {ls}")
    f_vec = np.asarray(ls.get("force_N", [0.0, 0.0, 0.0]), dtype=np.float64)
    if np.linalg.norm(f_vec) > 0:
        f_per = f_vec / float(len(l_idx))
        total_applied_force += f_vec
        for i in l_idx:
            nid = int(i + 1)
            prev = nodal_loads.get(nid, np.zeros(3))
            nodal_loads[nid] = prev + f_per
    tau_nm = np.asarray(ls.get("torque_Nm", [0.0, 0.0, 0.0]), dtype=np.float64)
    if np.linalg.norm(tau_nm) > 0:
        tau_nmm = tau_nm * 1000.0  # N*m -> N*mm
        ctr = np.asarray(ls.get("center_mm", coords[l_idx].mean(axis=0)), dtype=np.float64)
        rel = coords[l_idx] - ctr
        # Nodal tangential force f_i = alpha * (tau x r_i) so sum(r_i x f_i) = tau_nmm!
        raw_f = np.cross(tau_nmm[None, :], rel)
        raw_tau = np.sum(np.cross(rel, raw_f), axis=0)
        tau_dir = tau_nmm / max(np.linalg.norm(tau_nmm), 1e-12)
        proj = float(np.dot(raw_tau, tau_dir))
        if abs(proj) > 1e-9:
            scale_t = float(np.linalg.norm(tau_nmm)) / proj
            for k_pos, i in enumerate(l_idx):
                nid = int(i + 1)
                prev = nodal_loads.get(nid, np.zeros(3))
                nodal_loads[nid] = prev + raw_f[k_pos] * scale_t

# ------------------------------------------------------------------
# 3. Write Shared Mesh & Material Include Files for CalculiX
# ------------------------------------------------------------------
def write_mesh_inc(path: Path):
    lines = ["*NODE, NSET=NALL"]
    for i, c in enumerate(coords, start=1):
        lines.append(f"{i}, {c[0]:.6f}, {c[1]:.6f}, {c[2]:.6f}")
    ccx_el = "C3D10" if elem_order == 2 else "C3D4"
    lines.append(f"*ELEMENT, TYPE={ccx_el}, ELSET=EALL")
    for ei, row in enumerate(tets, start=1):
        lines.append(f"{ei}, " + ", ".join(str(int(n)) for n in row))
    lines.append("*NSET, NSET=NFIXED")
    f1 = [str(int(i + 1)) for i in fixed_idx]
    for k in range(0, len(f1), 16):
        lines.append(", ".join(f1[k:k+16]))
    path.write_text("\n".join(lines) + "\n")

write_mesh_inc(work_dir / "mesh.inc")

# Density in tonne/mm^3 = kg/m^3 * 1e-12
rho_t_mm3 = float(mat["density_kg_m3"]) * 1e-12
e_xy = float(mat["E_xy_MPa"])
e_z = float(mat["E_z_MPa"])
nu = float(mat["nu"])

if mat.get("orthotropic", False):
    nu_xz = min(0.32, nu * math.sqrt(e_z / max(e_xy, 1.0)))
    g_xy = e_xy / (2.0 * (1.0 + nu))
    g_xz = e_z / (2.0 * (1.0 + nu_xz))
    mat_block = f"""*MATERIAL, NAME=MAT1
*ELASTIC, TYPE=ENGINEERING CONSTANTS
{e_xy:.4f}, {e_xy:.4f}, {e_z:.4f}, {nu:.4f}, {nu_xz:.4f}, {nu_xz:.4f}, {g_xy:.4f}, {g_xz:.4f}
{g_xz:.4f}
*DENSITY
{rho_t_mm3:.6e}
*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1
"""
else:
    mat_block = f"""*MATERIAL, NAME=MAT1
*ELASTIC
{e_xy:.4f}, {nu:.4f}
*DENSITY
{rho_t_mm3:.6e}
*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1
"""

# Static deck
cload_lines = []
for nid, fv in sorted(nodal_loads.items()):
    for dof, val in enumerate(fv, start=1):
        if abs(val) > 1e-12:
            cload_lines.append(f"{nid}, {dof}, {val:.6e}")

static_inp = f"""*INCLUDE, INPUT=mesh.inc
{mat_block}
*BOUNDARY
NFIXED, 1, 3, 0.0
*STEP
*STATIC
*CLOAD
{chr(10).join(cload_lines)}
*NODE FILE
U, RF
*EL FILE
S
*END STEP
"""
(work_dir / "job_static.inp").write_text(static_inp)

# Modal deck (same mesh + BCs, no external load)
modal_inp = f"""*INCLUDE, INPUT=mesh.inc
{mat_block}
*BOUNDARY
NFIXED, 1, 3, 0.0
*STEP
*FREQUENCY
{n_modes}
*END STEP
"""
(work_dir / "job_modal.inp").write_text(modal_inp)

_CONSTRAINT_CARD_RE = re.compile(r"^\s*\*(?:EQUATION|MPC|RIGID\s*BODY)\b", re.IGNORECASE | re.MULTILINE)
_INCLUDE_CARD_RE = re.compile(r"^\s*\*INCLUDE\s*,\s*INPUT\s*=\s*([^\s,]+)", re.IGNORECASE | re.MULTILINE)


def _deck_has_constraints(inp_path: Path) -> bool:
    visited = set()
    queue = [inp_path]
    while queue:
        cur = queue.pop()
        if cur in visited or not cur.exists():
            continue
        visited.add(cur)
        txt = cur.read_text(encoding="utf-8", errors="ignore")
        if _CONSTRAINT_CARD_RE.search(txt):
            return True
        for inc in _INCLUDE_CARD_RE.findall(txt):
            inc_name = inc.strip().strip('"').strip("'")
            if inc_name:
                queue.append((cur.parent / inc_name).resolve())
    return False


def _pardiso() -> bool:
    """Is the CalculiX with PARDISO here (scripts/build_fast_ccx.sh), and does it start?"""
    try:
        return "Version" in subprocess.run(["ccx-pardiso", "-v"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return False


HAVE_PARDISO = _pardiso()


def run_ccx(job_name: str, fast: bool = HAVE_PARDISO):
    env = os.environ.copy()
    thr_s = str(max(1, min(n_threads, os.cpu_count() or 1)))
    env["OMP_NUM_THREADS"] = thr_s
    env["CCX_NPROC_STIFFNESS"] = thr_s
    # PARDISO solves on every core. The ordinary `ccx` solves with SPOOLES, and on one core only: with more it gives a
    # wrong stress in about 1 run of 100 (11 of 600 identical runs on 4 cores, up to 54,000 MPa for 59), and says nothing
    env["CCX_NPROC_EQUATION_SOLVER"] = thr_s if fast else "1"
    exe = "ccx-pardiso" if fast else "ccx"
    p = subprocess.run([exe, "-i", job_name], cwd=str(work_dir), env=env, capture_output=True, text=True)
    if p.returncode != 0:
        if fast and shutil.which("ccx"):
            return run_ccx(job_name, False)
        raise RuntimeError(f"{exe} -i {job_name} failed (RC={p.returncode}):\n{(p.stdout + p.stderr)[-2000:]}")
    used[job_name] = "PARDISO, " + thr_s + (" cores" if thr_s != "1" else " core") if fast else "SPOOLES, 1 core"
    return p.stdout


def force_balance(frd_path: Path):
    """The worst leftover force at any free node, as a share of the whole load. In a right answer the stresses around
    each node add up to the load on it, so this is close to zero whatever the shape. None if there's nothing to compare."""
    total = sum(float(np.linalg.norm(v)) for v in nodal_loads.values())
    if total <= 0 or not frd_path.exists():
        return None
    left = np.zeros((n_nodes, 3))
    for nid, v in nodal_loads.items():
        left[nid - 1] -= v
    seen = False; on = False
    with open(frd_path, errors="ignore") as fh:
        for ln in fh:
            if ln.startswith(" -4"):
                on = ln.split()[1] == "FORC"; seen = seen or on
            elif ln.startswith(" -3"):
                on = False
            elif on and ln.startswith(" -1"):
                left[int(ln[3:13]) - 1] += [float(ln[13:25]), float(ln[25:37]), float(ln[37:49])]
    if not seen:
        return None
    left[np.asarray(fixed_idx, dtype=int)] = 0.0
    worst = float(np.abs(left).max())
    return worst / total if np.isfinite(worst) else float("inf")


used = {}
balance = None
if cload_lines:
    run_ccx("job_static")
    balance = force_balance(work_dir / "job_static.frd")
    if balance is not None and balance > 1e-3:  # a fault in the solver, not in the part. Try once more, the slow way
        run_ccx("job_static", False)
        balance = force_balance(work_dir / "job_static.frd")
        if balance > 1e-3:
            raise RuntimeError(f"The forces don't balance: {balance:.2%} of the load is unaccounted for at one point, so this stress can't be trusted")
if n_modes > 0:
    run_ccx("job_modal")

# ------------------------------------------------------------------
# 4. Parse CalculiX `.frd` (Displacements & Stresses) and `.dat` (Modal Hz)
# ------------------------------------------------------------------
def parse_frd(frd_path: Path, n_nodes_tot: int):
    disp = np.zeros((n_nodes_tot, 3), dtype=np.float64)
    stress = np.zeros((n_nodes_tot, 6), dtype=np.float64)  # Sxx, Syy, Szz, Sxy, Syz, Szx
    if not frd_path.exists():
        return disp, stress
    lines = frd_path.read_text(errors="ignore").splitlines()
    mode = None
    for ln in lines:
        if ln.startswith(" -4  DISP"):
            mode = "DISP"
            continue
        elif ln.startswith(" -4  STRESS"):
            mode = "STRESS"
            continue
        elif ln.startswith(" -3"):
            mode = None
            continue
        if mode == "DISP" and ln.startswith(" -1"):
            nid = int(ln[3:13])
            if 1 <= nid <= n_nodes_tot:
                disp[nid - 1, 0] = float(ln[13:25])
                disp[nid - 1, 1] = float(ln[25:37])
                disp[nid - 1, 2] = float(ln[37:49])
        elif mode == "STRESS" and ln.startswith(" -1"):
            nid = int(ln[3:13])
            if 1 <= nid <= n_nodes_tot:
                stress[nid - 1, 0] = float(ln[13:25])
                stress[nid - 1, 1] = float(ln[25:37])
                stress[nid - 1, 2] = float(ln[37:49])
                stress[nid - 1, 3] = float(ln[49:61])
                stress[nid - 1, 4] = float(ln[61:73])
                stress[nid - 1, 5] = float(ln[73:85])
    return disp, stress

def parse_modal_dat(dat_path: Path):
    modes = []
    if not dat_path.exists():
        return modes
    in_table = False
    for ln in dat_path.read_text(errors="ignore").splitlines():
        if "E I G E N V A L U E   O U T P U T" in ln:
            in_table = True
            continue
        if in_table:
            if "P A R T I C I P A T I O N" in ln or "E F F E C T I V E" in ln:
                break
            m = re.match(r"\s*(\d+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)", ln)
            if m:
                mode_no = int(m.group(1))
                freq_hz = float(m.group(4))
                modes.append({"mode": mode_no, "freq_hz": round(freq_hz, 3)})
    return modes

disp, stress = parse_frd(work_dir / "job_static.frd", n_nodes)
u_mag = np.linalg.norm(disp, axis=1)
sxx, syy, szz, sxy, syz, szx = [stress[:, k] for k in range(6)]
vm = np.sqrt(
    0.5 * ((sxx - syy)**2 + (syy - szz)**2 + (szz - sxx)**2)
    + 3.0 * (sxy**2 + syz**2 + szx**2)
)
z_peel = np.maximum(0.0, szz)  # Tensile interlayer Z stress

# Exclude exact fixed/loaded singularity nodes only for p99 robustness; keep true peak too!
vm_max = float(np.max(vm)) if len(vm) else 0.0
vm_p99 = float(np.percentile(vm, 99.0)) if len(vm) else 0.0
z_peel_p99 = float(np.percentile(z_peel, 99.0)) if len(z_peel) else 0.0
z_peel_max = float(np.max(z_peel)) if len(z_peel) else 0.0
u_max = float(np.max(u_mag)) if len(u_mag) else 0.0
u_max_node = int(np.argmax(u_mag)) if len(u_mag) else 0

# Find top 5 spatially distinct stress hotspots (min 15mm apart)
order_vm = np.argsort(vm)[::-1]
hotspots = []
for ni in order_vm:
    val = float(vm[ni])
    if val <= 1e-6:
        break
    pt = coords[ni]
    if all(np.linalg.norm(pt - np.asarray(h["xyz_mm"])) >= 15.0 for h in hotspots):
        hotspots.append({
            "vm_MPa": round(val, 3),
            "szz_MPa": round(float(szz[ni]), 3),
            "u_mm": round(float(u_mag[ni]), 4),
            "xyz_mm": [round(float(v), 2) for v in pt],
        })
        if len(hotspots) >= 5:
            break

modes = parse_modal_dat(work_dir / "job_modal.dat") if n_modes > 0 else []

# Save compact surface arrays for Windows 3D Matplotlib rendering
np.savez_compressed(
    out_dir / "fea_surface.npz",
    coords=coords.astype(np.float32),
    disp=disp.astype(np.float32),
    vm=vm.astype(np.float32),
    u_mag=u_mag.astype(np.float32),
    surf_tris=surf_tris_arr.astype(np.int32),
    fixed_idx=fixed_idx.astype(np.int32),
)

summary = {
    "n_nodes": int(n_nodes),
    "n_elements": int(len(tets)),
    "element_type": "C3D10" if elem_order == 2 else "C3D4",
    "mesh_size_mm": mesh_size,
    "volume_cm3": round(total_vol_mm3 / 1000.0, 3),
    "mass_g": round(total_vol_mm3 * float(mat["density_kg_m3"]) * 1e-6, 2),
    "n_fixed_nodes": int(len(fixed_idx)),
    "n_loaded_nodes": int(len(nodal_loads)),
    "total_applied_force_N": [round(float(v), 3) for v in total_applied_force],
    "u_max_mm": round(u_max, 5),
    "u_max_xyz_mm": [round(float(v), 2) for v in coords[u_max_node]],
    "u_max_vec_mm": [round(float(v), 5) for v in disp[u_max_node]],
    "vm_max_MPa": round(vm_max, 4),
    "vm_p99_MPa": round(vm_p99, 4),
    "z_peel_max_MPa": round(z_peel_max, 4),
    "z_peel_p99_MPa": round(z_peel_p99, 4),
    "hotspots": hotspots,
    "modes": modes,
    "first_mode_hz": modes[0]["freq_hz"] if modes else None,
    "equation_solver": used.get("job_static") or used.get("job_modal"),
    "force_balance": balance,
}
(out_dir / "ccx_summary.json").write_text(json.dumps(summary, indent=2))
print("CCX_OK", summary["n_elements"], summary["u_max_mm"], summary["vm_p99_MPa"], summary["first_mode_hz"])
'''


_CCX_CONSTRAINT_CARD_RE = re.compile(r"^\s*\*(?:EQUATION|MPC|RIGID\s*BODY)\b", re.IGNORECASE | re.MULTILINE)
_CCX_INCLUDE_RE = re.compile(r"^\s*\*INCLUDE\s*,\s*INPUT\s*=\s*([^\s,]+)", re.IGNORECASE | re.MULTILINE)


def calculix_deck_uses_equation_solver(inp_source: str | Path) -> bool:
    """Return True if a CalculiX `.inp` deck (or `*INCLUDE`d files) uses `*EQUATION`, `*MPC`, or `*RIGID BODY`."""
    if isinstance(inp_source, Path) or (
        isinstance(inp_source, str)
        and "\n" not in inp_source
        and Path(inp_source).exists()
        and Path(inp_source).is_file()
    ):
        root_path = Path(inp_source)
        visited: set[Path] = set()
        queue = [root_path]
        while queue:
            cur = queue.pop()
            if cur in visited or not cur.exists():
                continue
            visited.add(cur)
            txt = cur.read_text(encoding="utf-8", errors="ignore")
            if _CCX_CONSTRAINT_CARD_RE.search(txt):
                return True
            for inc in _CCX_INCLUDE_RE.findall(txt):
                inc_name = inc.strip().strip('"').strip("'")
                if inc_name:
                    queue.append((cur.parent / inc_name).resolve())
        return False
    return bool(_CCX_CONSTRAINT_CARD_RE.search(str(inp_source)))


def calculix_solver_env_for_deck(
    inp_source: str | Path,
    *,
    n_threads: int = 4,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """CalculiX's threads: several to set up the problem, one to solve it, so the answer is the same each time."""
    env = dict(os.environ if base_env is None else base_env)
    thr_s = str(max(1, int(n_threads)))
    env["OMP_NUM_THREADS"] = thr_s
    env["CCX_NPROC_STIFFNESS"] = thr_s
    env["CCX_NPROC_EQUATION_SOLVER"] = "1"  # more threads sometimes give a wrong stress. See `run_ccx`
    return env


# ==============================================================================
# 2. Diagnostic 3-Panel Engineering Plotter
# ==============================================================================

def _render_calculix_plot(
    summary: Dict[str, Any],
    surf_npz: Path,
    plot_path: Path,
    *,
    title: str,
    mat: Dict[str, Any],
    excitation_hz: Optional[float],
    min_first_mode_hz: float,
) -> None:
    with np.load(surf_npz) as d:
        coords = d["coords"]
        disp = d["disp"]
        vm = d["vm"]
        u_mag = d["u_mag"]
        tris = d["surf_tris"]
        fixed_idx = d["fixed_idx"]

    fig = plt.figure(figsize=(14.5, 4.9), dpi=145)
    fig.patch.set_facecolor("#0f172a")

    # Helper to subsample surface vertices cleanly for crisp 3D scatter/surface
    surf_nodes = np.unique(tris.ravel()) if len(tris) else np.arange(len(coords))
    if len(surf_nodes) > 12000:
        surf_nodes = surf_nodes[:: max(1, len(surf_nodes) // 12000)]

    pts = coords[surf_nodes]
    vm_s = vm[surf_nodes]
    u_s = u_mag[surf_nodes]
    d_s = disp[surf_nodes]
    span = float(np.max(pts.max(axis=0) - pts.min(axis=0))) if len(pts) else 100.0

    # Panel 1: 3D Von Mises Stress Distribution + Top Hotspot Callout
    ax1 = fig.add_subplot(131, projection="3d")
    ax1.set_facecolor("#1e293b")
    vmax_c = max(float(np.percentile(vm_s, 99.5)) if len(vm_s) else 1.0, 0.5)
    sc1 = ax1.scatter(pts[:, 0], pts[:, 1], pts[:, 2], c=np.clip(vm_s, 0, vmax_c), cmap="inferno", s=5.0, alpha=0.90)
    if summary.get("hotspots"):
        h0 = summary["hotspots"][0]
        hx, hy, hz = h0["xyz_mm"]
        ax1.scatter([hx], [hy], [hz], color="#38bdf8", edgecolor="#ffffff", s=85, zorder=10)
        ax1.text(hx, hy, hz + 0.06 * span, f" Peak: {h0['vm_MPa']:.1f} MPa", color="#38bdf8", fontsize=8.0, fontweight="bold")
    cb1 = fig.colorbar(sc1, ax=ax1, orientation="horizontal", fraction=0.048, pad=0.04, shrink=0.82)
    cb1.set_label("Von Mises Stress (MPa)", color="#e2e8f0", fontsize=8.0)
    cb1.ax.tick_params(colors="#cbd5e1", labelsize=7.5)
    ax1.set_title(f"Von Mises Stress\n(p99={summary['vm_p99_MPa']:.1f} / peak={summary['vm_max_MPa']:.1f} MPa)", color="#f8fafc", fontsize=9.2, fontweight="bold")

    # Panel 2: Exaggerated Deflection Field
    ax2 = fig.add_subplot(132, projection="3d")
    ax2.set_facecolor("#1e293b")
    u_max = max(float(summary["u_max_mm"]), 1e-6)
    exag = min(500.0, max(1.0, (0.14 * span) / u_max))
    pts_def = pts + d_s * exag
    ax2.scatter(pts[::3, 0], pts[::3, 1], pts[::3, 2], color="#475569", s=1.4, alpha=0.25, label="Undeformed")
    sc2 = ax2.scatter(pts_def[:, 0], pts_def[:, 1], pts_def[:, 2], c=u_s, cmap="turbo", s=5.0, alpha=0.92)
    if len(fixed_idx):
        fp = coords[fixed_idx[:: max(1, len(fixed_idx) // 120)]]
        ax2.scatter(fp[:, 0], fp[:, 1], fp[:, 2], color="#22c55e", marker="^", s=20, alpha=0.85, label="Fixed BC")
    cb2 = fig.colorbar(sc2, ax=ax2, orientation="horizontal", fraction=0.048, pad=0.04, shrink=0.82)
    cb2.set_label("Deflection |u| (mm)", color="#e2e8f0", fontsize=8.0)
    cb2.ax.tick_params(colors="#cbd5e1", labelsize=7.5)
    ax2.set_title(f"Exaggerated Deflection ({exag:.1f}x)\n(u_max={summary['u_max_mm']:.3f} mm)", color="#f8fafc", fontsize=9.2, fontweight="bold")

    for ax3d in (ax1, ax2):
        ax3d.tick_params(colors="#94a3b8", labelsize=7.0, pad=1)
        ax3d.xaxis.pane.fill = False
        ax3d.yaxis.pane.fill = False
        ax3d.zaxis.pane.fill = False
        ax3d.set_xlabel("X (mm)", color="#cbd5e1", fontsize=7.5, labelpad=4)
        ax3d.set_ylabel("Y (mm)", color="#cbd5e1", fontsize=7.5, labelpad=4)
        ax3d.set_zlabel("Z (mm)", color="#cbd5e1", fontsize=7.5, labelpad=4)
        ax3d.locator_params(nbins=4)
        ext = np.ptp(pts, axis=0) if len(pts) else np.array([1.0, 1.0, 1.0])
        ax3d.set_box_aspect(np.maximum(ext, 0.22 * max(float(ext.max()), 1.0)))

    # Panel 3: Structural Modal Eigenfrequency Spectrum
    ax3 = fig.add_subplot(133)
    ax3.set_facecolor("#1e293b")
    ax3.tick_params(colors="#cbd5e1", labelsize=8.2)
    for sp in ax3.spines.values():
        sp.set_color("#334155")
    modes = summary.get("modes", [])
    if modes:
        m_nums = [f"M{m['mode']}" for m in modes]
        freqs = [m["freq_hz"] for m in modes]
        bar_cols = ["#ef4444" if f < min_first_mode_hz else "#22c55e" for f in freqs]
        ax3.bar(m_nums, freqs, color=bar_cols, alpha=0.90, edgecolor="#0f172a")
        ax3.axhline(min_first_mode_hz, color="#f59e0b", ls="--", lw=1.4, label=f"Min f₁ Target ({min_first_mode_hz:.0f} Hz)")
        if excitation_hz and excitation_hz > 0:
            ax3.axhline(excitation_hz, color="#f43f5e", ls=":", lw=1.6, label=f"Excitation 1x ({excitation_hz:.0f} Hz)")
        for i, f in enumerate(freqs):
            ax3.text(i, f + max(freqs) * 0.025, f"{f:.0f} Hz", ha="center", color="#f8fafc", fontsize=8.0, fontweight="bold")
        ax3.set_ylim(0, max(max(freqs), min_first_mode_hz, excitation_hz or 0.0) * 1.22)
        ax3.grid(True, axis="y", color="#334155", alpha=0.45)
        ax3.set_ylabel("Natural Frequency (Hz)", color="#e2e8f0", fontsize=8.5)
        ax3.set_title(f"Modal Eigenfrequencies (*FREQUENCY)\n(f₁ = {freqs[0]:.1f} Hz | {summary['element_type']}: {summary['n_elements']:,} tets)", color="#f8fafc", fontsize=9.2, fontweight="bold")
        ax3.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.6)
    else:
        ax3.text(0.5, 0.5, "Modal analysis disabled", ha="center", va="center", color="#94a3b8", transform=ax3.transAxes)

    sf_p99 = mat["yield_MPa"] / max(summary["vm_p99_MPa"], 1e-6)
    mat_short = mat["name"].split("(")[0].strip()[:28]
    fig.suptitle(
        f"CalculiX 2.21 FEA — {title[:44]}  |  {mat_short}  |  SF(p99)={sf_p99:.2f}x  |  u_max={summary['u_max_mm']:.3f} mm  |  f₁={summary['first_mode_hz'] or 0:.1f} Hz",
        color="#f8fafc", fontsize=9.8, fontweight="bold", y=0.98,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)


# ==============================================================================
# 3. Public Python API & Registry Entrypoint
# ==============================================================================

def _method(summary: Dict[str, Any], mat: Dict[str, Any], size_mm: float, arrows: Sequence[Dict[str, Any]], fixed: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """How this run was solved, for the panel beside the result."""
    kind = {"C3D10": "ten-node tets", "C3D4": "four-node tets"}.get(str(summary.get("element_type")), str(summary.get("element_type")))
    return {
        "solver": "CalculiX" + (f" ({summary['equation_solver']})" if summary.get("equation_solver") else ""),
        **({"checked": f"Forces balance at every point, to {max(float(summary['force_balance']) * 100, 0.001):.2g}% of the load"} if summary.get("force_balance") is not None else {}),
        "analysis": "Static structural, linear" + (", and natural frequencies" if summary.get("modes") else ""),
        "mesh": f"{int(summary['n_elements']):,} {kind} from Gmsh, up to {size_mm:g} mm, same size target everywhere",
        "loads": ", ".join(a["label"] for a in arrows) or "None drawn",
        "held": f"{len(fixed)} region{'s' if len(fixed) != 1 else ''}, fully fixed",
        "assumes": f"{mat['name']}, {'softer between layers' if mat.get('orthotropic') else 'same in all directions'}, solid inside. Small movement. No contact, screws or fatigue",
        "accuracy": "One mesh size, so peak stress at sharp corners can be off. Not checked on a real part",
    }


def _hand_check(m: trimesh.Trimesh, summary: Dict[str, Any], mat: Dict[str, Any], coords: np.ndarray, fixed_idx: np.ndarray, loads: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same part as a bar held at one end, when there is one load with a known place and the part is slender enough."""
    from env_core.method import cantilever

    real = [q for q in loads if np.linalg.norm(q.get("force_N") or [0]) > 1e-6]
    e = next((float(mat[k]) for k in ("E_xy_MPa", "E_MPa") if mat.get(k)), 0.0)
    if len(real) != 1 or not e or not len(fixed_idx) or len(np.atleast_1d(real[0].get("center") or [])) < 3:
        return []
    root = np.asarray(coords)[fixed_idx].mean(axis=0)
    along = np.asarray(real[0]["center"][:3], float) - root
    up = float(along[2] ** 2 / max(along @ along, 1e-9))
    e = 1.0 / ((1.0 - up) / e + up / float(mat.get("E_z_MPa") or e))  # a printed bar standing on end bends across its layers
    try:
        bar = cantilever(m, root, real[0]["center"][:3], real[0]["force_N"], e)
    except Exception:  # noqa: BLE001 - a hand check that can't be made is left out, never guessed
        return []
    if not bar:
        return []
    how = f"Bar held at one end, {bar['length_mm']:.0f} mm long, using its real cross-section at 40 cuts"
    return [
        {"what": "Largest deflection", "by_hand": round(bar["deflection_mm"], 4), "solved": summary["u_max_mm"], "unit": "mm", "how": how + ": sum of M s / E I"},
        {"what": "Bending stress", "by_hand": round(bar["stress_mpa"], 3), "solved": summary["vm_p99_MPa"], "unit": "MPa", "how": "M c / I at the worst cut, without corners or holes concentrating it"},
    ]


def run_calculix_fea(
    mesh: trimesh.Trimesh,
    out_dir: Path,
    *,
    name: str = "Structural Part",
    material: str | Dict[str, Any] = "asa_fdm_bambu",
    fixed_regions: Sequence[Dict[str, Any]],
    load_regions: Sequence[Dict[str, Any]],
    mesh_size_mm: float = 5.0,
    element_order: int = 2,
    n_modes: int = 6,
    n_threads: int = 0,
    min_safety_factor: float = 2.0,
    max_deflection_mm: float = 1.5,
    min_first_mode_hz: float = 100.0,
    excitation_hz: Optional[float] = None,
    stl_unit: str = "mm",
    timeout: int = 600,
) -> Dict[str, Any]:
    """Mesh `mesh` with Gmsh and run CalculiX static + modal FEA inside `ag-env-tier2:latest`."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    probes = probe_backends()
    if not probes["tier2_container"].available:
        raise RuntimeError(f"Tier-2 Docker container not ready: {probes['tier2_container'].detail}")

    mat = load_material_spec(material)
    m = mesh.copy()
    if stl_unit == "m":
        m.apply_scale(1000.0)
    if m.is_watertight and m.volume < 0:
        m.invert()

    # Subdivide overly coarse flat faces (e.g. analytical boxes/beams) so Gmsh gets uniform boundary nodes!
    max_e = float(np.max(m.edges_unique_length)) if len(m.edges_unique_length) else 0.0
    if max_e > mesh_size_mm * 1.6 and len(m.faces) < 25000:
        verts_s, faces_s = trimesh.remesh.subdivide_to_size(
            m.vertices, m.faces, max_edge=mesh_size_mm * 1.15, max_iter=8
        )
        m = trimesh.Trimesh(vertices=verts_s, faces=faces_s, process=True)

    with tempfile.TemporaryDirectory(prefix="ag_ccx_host_") as tmp_host:
        host_dir = Path(tmp_host)
        m.export(str(host_dir / "part.stl"))
        job = {
            "name": name,
            "material": mat,
            "fixed_regions": list(fixed_regions),
            "load_regions": list(load_regions),
            "mesh_size_mm": mesh_size_mm,
            "element_order": element_order,
            "n_modes": n_modes,
            "n_threads": n_threads,
        }
        (host_dir / "fea_job.json").write_text(json.dumps(job, indent=2), encoding="utf-8")
        (host_dir / "run_ccx_job.py").write_text(_CONTAINER_CCX_PY, encoding="utf-8")

        run_sh = """#!/usr/bin/env bash
set -euo pipefail
WORK=/tmp/ag_ccx_run_$$
rm -rf "$WORK"
mkdir -p "$WORK" /workspace/out
cp /workspace/part.stl /workspace/fea_job.json "$WORK"/
python3 /workspace/run_ccx_job.py "$WORK" /workspace/out
rm -rf "$WORK"
"""
        (host_dir / "run_ccx.sh").write_text(run_sh, encoding="utf-8", newline="\n")

        # Publish pre-solve 3D FEA Setup scene to Live Workbench before launching CalculiX
        _live_slide_id = f"fea_{re.sub(r'[^a-zA-Z0-9]+', '_', name.lower()).strip('_')[:28] or 'part'}"
        _load_arrows: List[Dict[str, Any]] = []
        try:
            _bmin, _bmax = mesh.bounds[0], mesh.bounds[1]
            _ctr = 0.5 * (_bmin + _bmax)
            _span = float(np.max(_bmax - _bmin)) if len(mesh.vertices) else 50.0
            for _lr in (load_regions or []):
                _fvec = np.asarray(_lr.get("force_N") or [0.0, 0.0, 0.0], dtype=np.float64)
                _fmag = float(np.linalg.norm(_fvec))
                if _fmag <= 1e-6:
                    continue
                _orig = _ctr.copy()
                if "center" in _lr and len(_lr["center"]) >= 3:
                    _orig = np.asarray(_lr["center"][:3], dtype=np.float64)
                elif _lr.get("kind") == "plane" and _lr.get("axis") in ("x", "y", "z"):
                    _ax_i = {"x": 0, "y": 1, "z": 2}[_lr["axis"]]
                    _orig[_ax_i] = _bmin[_ax_i] if _lr.get("side") == "min" else _bmax[_ax_i]
                _load_arrows.append({
                    "origin": [round(float(v), 2) for v in _orig],
                    "dir": [round(float(v / _fmag), 4) for v in _fvec],
                    "length": round(max(10.0, 0.28 * _span), 2),
                    "color_rgb": [0.94, 0.27, 0.27],
                    "label": f"{_fmag:.1f} N",
                    "kind": "force",
                })
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                from env_core.live_viewer import LiveSessionHub, build_fea_scene
                _hub = LiveSessionHub()
                _setup_scene = build_fea_scene(
                    scene_id=_live_slide_id,
                    title=f"FEA Setup — {name}",
                    coords=np.asarray(mesh.vertices, dtype=np.float32),
                    surf_tris=np.asarray(mesh.faces, dtype=np.int64),
                    load_arrows=_load_arrows,
                    part_name=name,
                    fdm_z_axis=bool(mat.get("orthotropic")),
                    caption=f"Pre-solve setup · {mat['name']} · {len(load_regions)} load(s), {len(fixed_regions)} constraint(s)",
                    default_layer="setup",
                )
                _hub.publish_scene3d(_live_slide_id, f"FEA · {name}", _setup_scene, badge="Setup Ready", status="running")
                if _hub.wait_if_setup_paused(_live_slide_id) == "abort":
                    raise RuntimeError(f"CalculiX FEA on `{name}` aborted by user at Setup gate.")
        except RuntimeError:
            raise
        except Exception:
            pass

        from env_core import compute

        asked = compute.before("fea", compute.fea_nodes(abs(float(m.volume)), mesh_size_mm, element_order))
        t_run = time.perf_counter()
        proc = run_in_docker(
            "bash /workspace/run_ccx.sh",
            host_dir,
            image="ag-env-tier2:latest",
            timeout=timeout,
            container_name=f"veriment_ccx_{os.getpid()}",
            env_vars={
                "OMP_NUM_THREADS": str(max(1, int(n_threads) or min(16, os.cpu_count() or 1))),
                "CCX_NPROC_STIFFNESS": str(max(1, int(n_threads) or min(16, os.cpu_count() or 1))),
            },
        )
        if proc.returncode != 0:
            err_tail = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-2500:]
            raise RuntimeError(f"CalculiX container run failed (RC={proc.returncode}):\n{err_tail}")

        work_out = host_dir / "out"
        summary = json.loads((work_out / "ccx_summary.json").read_text(encoding="utf-8"))
        compute.after(asked, float(summary.get("n_nodes") or 0), time.perf_counter() - t_run)
        sf_p99 = mat["yield_MPa"] / max(summary["vm_p99_MPa"], 1e-6)
        sf_peak = mat["yield_MPa"] / max(summary["vm_max_MPa"], 1e-6)
        sf_z = mat["interlayer_yield_MPa"] / max(summary["z_peel_p99_MPa"], 1e-6)

        summary["part_name"] = name
        summary["ran_on"] = getattr(proc, "ran_on", "")
        summary["material"] = mat
        summary["safety_factor_p99"] = round(min(sf_p99, 999.0), 3)
        summary["safety_factor_peak"] = round(min(sf_peak, 999.0), 3)
        summary["safety_factor_z_peel"] = round(min(sf_z, 999.0), 3)
        summary["min_safety_factor"] = min_safety_factor
        summary["max_deflection_mm"] = max_deflection_mm
        summary["min_first_mode_hz"] = min_first_mode_hz
        summary["excitation_hz"] = excitation_hz
        summary["elapsed_s"] = round(time.perf_counter() - t0, 2)

        # Resonance separation check against optional excitation frequency (e.g. prop blade-pass)
        res_margin_pct = None
        if excitation_hz and excitation_hz > 0 and summary.get("modes"):
            closest_gap = min(abs(m_i["freq_hz"] - excitation_hz) / excitation_hz for m_i in summary["modes"])
            res_margin_pct = round(100.0 * closest_gap, 1)
        summary["resonance_separation_pct"] = res_margin_pct

        summary["method"] = _method(summary, mat, mesh_size_mm, _load_arrows, fixed_regions)
        with np.load(work_out / "fea_surface.npz") as _d_npz:
            summary["hand"] = _hand_check(m, summary, mat, _d_npz["coords"], _d_npz["fixed_idx"], load_regions)

        plot_path = out_dir / "calculix_fea_modal.png"
        _render_calculix_plot(
            summary,
            work_out / "fea_surface.npz",
            plot_path,
            title=name,
            mat=mat,
            excitation_hz=excitation_hz,
            min_first_mode_hz=min_first_mode_hz,
        )
        summary["plot_path"] = str(plot_path)

        # Emit solid-shaded 3D Setup+Result scene JSON and push live update (preserving camera!)
        try:
            from env_core.live_viewer import LiveSessionHub, build_fea_scene
            with np.load(work_out / "fea_surface.npz") as _d_npz:
                _res_scene = build_fea_scene(
                    scene_id=_live_slide_id,
                    title=f"CalculiX FEA — {name}",
                    coords=_d_npz["coords"],
                    surf_tris=_d_npz["surf_tris"],
                    fixed_idx=_d_npz["fixed_idx"],
                    vm_mpa=_d_npz["vm"],
                    disp_mm=_d_npz["disp"],
                    load_arrows=_load_arrows,
                    hotspots=summary.get("hotspots"),
                    part_name=name,
                    fdm_z_axis=bool(mat.get("orthotropic")),
                    caption=(
                        f"VM p99={summary['vm_p99_MPa']:.1f} MPa (SF={summary['safety_factor_p99']:.1f}x) · "
                        f"u_max={summary['u_max_mm']:.3f} mm"
                    ),
                    default_layer="result",
                    stress_limit_mpa=mat["yield_MPa"] / max(min_safety_factor, 1e-6),
                    deflection_limit_mm=max_deflection_mm,
                    readout=[
                        {"label": "Safety factor (p99 stress)", "value": summary["safety_factor_p99"], "unit": "x", "limit": min_safety_factor, "sense": "min"},
                        {"label": "Safety factor (peak stress)", "value": summary["safety_factor_peak"], "unit": "x"},
                        {"label": "Stress, 99th percentile", "value": summary["vm_p99_MPa"], "unit": "MPa"},
                        {"label": "Stress, peak node", "value": summary["vm_max_MPa"], "unit": "MPa"},
                        {"label": "Largest deflection", "value": summary["u_max_mm"], "unit": "mm", "limit": max_deflection_mm, "sense": "max"},
                        *([{"label": "First mode", "value": summary["first_mode_hz"], "unit": "Hz", "limit": min_first_mode_hz, "sense": "min"}] if summary.get("first_mode_hz") else []),
                        {"label": "Elements", "value": summary["n_elements"], "unit": summary["element_type"]},
                    ],
                    method=summary["method"],
                    hand=summary["hand"],
                )
            scene_path = out_dir / "calculix_fea_scene3d.json"
            scene_path.write_text(json.dumps(_res_scene, ensure_ascii=False), encoding="utf-8")
            summary["scene3d_path"] = str(scene_path)
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                LiveSessionHub().publish_scene3d(
                    _live_slide_id,
                    f"FEA · {name}",
                    _res_scene,
                    badge=f"SF {summary['safety_factor_p99']:.1f}x",
                    status="ready",
                )
        except Exception:
            pass

        report_path = out_dir / "calculix_fea_report.json"
        summary["report_path"] = str(report_path)
        report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary


def build_calculix_grade_card(summary: Dict[str, Any]) -> GradeCard:
    sf_p99 = float(summary["safety_factor_p99"])
    sf_z = float(summary["safety_factor_z_peel"])
    u_max = float(summary["u_max_mm"])
    f1 = summary.get("first_mode_hz")
    min_sf = float(summary.get("min_safety_factor", 2.0))
    max_u = float(summary.get("max_deflection_mm", 1.5))
    min_f1 = float(summary.get("min_first_mode_hz", 100.0))
    exc_hz = summary.get("excitation_hz")
    res_pct = summary.get("resonance_separation_pct")

    culprits: List[Culprit] = []
    if sf_p99 < min_sf:
        h0 = summary["hotspots"][0] if summary.get("hotspots") else None
        culprits.append(
            Culprit(
                entity=summary["part_name"],
                message=f"Von Mises p99 stress {summary['vm_p99_MPa']:.2f} MPa yields SF={sf_p99:.2f}x < {min_sf:.1f}x target!",
                severity=Status.FAIL,
                location_xyz_mm=h0["xyz_mm"] if h0 else None,
                suggested_fix="Increase wall/rib thickness or fillet radius at hotspot H1, or upgrade material.",
            )
        )
    if sf_z < min_sf and summary["material"].get("orthotropic"):
        culprits.append(
            Culprit(
                entity=f"{summary['part_name']}_FDM_Z_Layer",
                message=f"FDM interlayer Z-peel stress {summary['z_peel_p99_MPa']:.2f} MPa gives SF_z={sf_z:.2f}x < {min_sf:.1f}x.",
                severity=Status.FAIL,
                suggested_fix="Reorient print build axis or add mechanical through-bolts spanning Z layers.",
            )
        )
    if u_max > max_u:
        culprits.append(
            Culprit(
                entity=summary["part_name"],
                message=f"Peak deflection u_max={u_max:.3f} mm exceeds limit {max_u:.2f} mm.",
                severity=Status.FAIL if u_max > max_u * 1.5 else Status.MARGINAL,
                location_xyz_mm=summary.get("u_max_xyz_mm"),
                suggested_fix="Add gusset ribs along load axis to increase bending moment of inertia.",
            )
        )
    if f1 is not None and f1 < min_f1:
        culprits.append(
            Culprit(
                entity=f"{summary['part_name']}_Mode1",
                message=f"1st natural frequency f₁={f1:.1f} Hz is below minimum stiffness target {min_f1:.0f} Hz.",
                severity=Status.WARN if f1 >= min_f1 * 0.7 else Status.FAIL,
                suggested_fix="Stiffen mounting flange or reduce cantilevered mass to push f₁ higher.",
            )
        )
    if res_pct is not None and res_pct < 15.0:
        culprits.append(
            Culprit(
                entity=f"{summary['part_name']}_Resonance",
                message=f"Structural mode lies within {res_pct:.1f}% of excitation frequency {exc_hz:.1f} Hz (resonance risk; keep >= 15% separation!).",
                severity=Status.WARN,
                suggested_fix="Shift rib thickness or stator stiffness to move natural mode >15% away from blade-pass / stepper frequency.",
            )
        )

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_marg = any(c.severity == Status.MARGINAL for c in culprits)
    has_warn = any(c.severity == Status.WARN for c in culprits)
    status = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else (Status.WARN if has_warn else Status.PASS))

    metrics = [
        Metric("Max Deflection u_max", round(u_max, 4), "mm", f"<= {max_u:.2f} mm", round((max_u - u_max) / max(max_u, 1e-6), 2), Status.PASS if u_max <= max_u else Status.FAIL),
        Metric("Von Mises (p99 / Peak)", f"{summary['vm_p99_MPa']:.2f} / {summary['vm_max_MPa']:.2f}", "MPa", f"SF >= {min_sf:.1f}x", round(sf_p99 - min_sf, 2), Status.PASS if sf_p99 >= min_sf else Status.FAIL),
        Metric("Safety Factor (p99)", round(sf_p99, 2), "x", f">= {min_sf:.1f}x", round(sf_p99 - min_sf, 2), Status.PASS if sf_p99 >= min_sf else Status.FAIL),
        Metric("FDM Z-Peel Stress (p99)", round(summary["z_peel_p99_MPa"], 2), "MPa", f"SF_z={sf_z:.1f}x", status=Status.PASS if sf_z >= min_sf else Status.FAIL),
        Metric("1st Natural Frequency f₁", round(f1, 1) if f1 is not None else "N/A", "Hz", f">= {min_f1:.0f} Hz", status=Status.PASS if (f1 is None or f1 >= min_f1) else Status.WARN),
        Metric("Mesh Elements", f"{summary['n_elements']:,} ({summary['element_type']})", "", f"{summary.get('n_nodes', 0):,} nodes"),
    ]
    if res_pct is not None:
        metrics.append(
            Metric("Excitation Separation", f"{res_pct:.1f}%", "", f">= 15% from {exc_hz:.0f} Hz", status=Status.PASS if res_pct >= 15.0 else Status.WARN)
        )

    f1_str = f", f₁={f1:.1f} Hz" if f1 is not None else ""
    return GradeCard(
        check_id="mech.fea_heavy_modal",
        title="Heavy Continuum / Modal FEA (CalculiX)",
        discipline="structure",
        tier=Tier.T2_HEAVY_SIM,
        status=status,
        summary=(
            f"CalculiX {summary['element_type']} ({summary['n_elements']:,} tets) on {summary['part_name']}: "
            f"u_max={u_max:.3f} mm, VM_p99={summary['vm_p99_MPa']:.2f} MPa (SF={sf_p99:.1f}x), Z-peel={summary['z_peel_p99_MPa']:.2f} MPa{f1_str}."
        ),
        solver="env.calculix_fea (Gmsh + CalculiX 2.21)",
        backend="docker:ag-env-tier2" + (f" on {summary['ran_on']}" if summary.get("ran_on") else ""),
        margin=round(min(sf_p99 - min_sf, (max_u - u_max) / max(max_u, 1e-6)), 2),
        confidence_note=f"3D quadratic tetrahedral FEM ({summary['material']['name']}); orthotropic={summary['material']['orthotropic']}.",
        elapsed_s=float(summary.get("elapsed_s", 0.0)),
        metrics=metrics,
        culprits=culprits,
        artifacts=[
            a for a in [
                ArtifactRef("CalculiX Stress, Deflection & Modal Spectrum", summary.get("plot_path", ""), "image") if summary.get("plot_path") else None,
                ArtifactRef("CalculiX FEA Report JSON", summary.get("report_path", ""), "json") if summary.get("report_path") else None,
            ] if a is not None
        ],
        raw=summary,
    )


@REGISTRY.register(
    solver_id="calculix_fea",
    check_ids=["mech.fea_heavy_modal"],
    tier=Tier.T2_HEAVY_SIM,
    requires_backend="tier2_container",
    description="Gmsh 3D tetrahedral meshing + CalculiX continuum static stress/deflection & modal eigenfrequency solver.",
)
def run_calculix_fea_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    mech = design.mechanical or {}
    ccx_cfg = mech.get("calculix", {})
    cached_report = out_dir / "calculix_fea_report.json"

    if not ccx_cfg.get("enabled", False):
        if cached_report.exists():
            try:
                summary = json.loads(cached_report.read_text(encoding="utf-8"))
                summary.setdefault("report_path", str(cached_report))
                if not summary.get("plot_path") and (out_dir / "calculix_fea_modal.png").exists():
                    summary["plot_path"] = str(out_dir / "calculix_fea_modal.png")
                return [build_calculix_grade_card(summary)]
            except Exception:
                pass
        return []

    probes = probe_backends()
    if not probes["tier2_container"].available:
        return [
            GradeCard(
                check_id="mech.fea_heavy_modal",
                title="Heavy Continuum / Modal FEA (CalculiX)",
                discipline="structure",
                tier=Tier.T2_HEAVY_SIM,
                status=Status.SKIPPED,
                summary=f"Skipped: {probes['tier2_container'].detail}",
                solver="env.calculix_fea",
                backend="docker:ag-env-tier2",
            )
        ]

    # Resolve target STL or SolidCraft body
    mesh = None
    part_name = str(ccx_cfg.get("part_name", "Structural_Part"))
    if "stl_path" in ccx_cfg:
        m = trimesh.load(design.resolve_path(ccx_cfg["stl_path"]), force="mesh")
        mesh = trimesh.util.concatenate(list(m.geometry.values())) if isinstance(m, trimesh.Scene) else m
    elif "body_name" in ccx_cfg and (ccx_cfg.get("assembly_sc") or mech.get("assembly_sc")):
        from env_core.stl_cache import load_cached_sc_meshes

        sc_path = design.resolve_path(ccx_cfg.get("assembly_sc") or mech["assembly_sc"])
        bname = str(ccx_cfg["body_name"])
        part_name = ccx_cfg.get("part_name", bname)
        mesh = load_cached_sc_meshes(sc_path, [bname], design.project_root / ".stl_cache").get(bname)

    if mesh is None:
        return []

    summary = run_calculix_fea(
        mesh,
        out_dir,
        name=part_name,
        material=ccx_cfg.get("material", "asa_fdm_bambu"),
        fixed_regions=ccx_cfg.get("fixed_regions", [{"kind": "plane", "axis": "x", "side": "min"}]),
        load_regions=ccx_cfg.get("load_regions", [{"kind": "plane", "axis": "x", "side": "max", "force_N": [100.0, 0.0, 0.0]}]),
        mesh_size_mm=float(ccx_cfg.get("mesh_size_mm", 5.0)),
        element_order=int(ccx_cfg.get("element_order", 2)),
        n_modes=int(ccx_cfg.get("n_modes", 6)),
        n_threads=int(ccx_cfg.get("n_threads", 0)),
        min_safety_factor=float(ccx_cfg.get("min_safety_factor", 2.0)),
        max_deflection_mm=float(ccx_cfg.get("max_deflection_mm", 1.5)),
        min_first_mode_hz=float(ccx_cfg.get("min_first_mode_hz", 100.0)),
        excitation_hz=float(ccx_cfg["excitation_hz"]) if "excitation_hz" in ccx_cfg else None,
        stl_unit=str(ccx_cfg.get("stl_unit", "mm")),
    )
    return [build_calculix_grade_card(summary)]
