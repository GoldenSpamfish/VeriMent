"""Tier-2 OpenFOAM RANS External Hydrodynamics & Drag-Reduction Diagnostics Solver (`rov.cfd_rans_drag`).

Executes parallel steady-state incompressible RANS (`simpleFoam` + `kOmegaSST`) with automatic
`blockMesh` + `snappyHexMesh` meshing inside the `ag-env-tier2:latest` Docker container (WSL2/Linux).

Key Design-Optimization Outputs (built to directly inform CAD drag reduction):
  1. Exact STL projected frontal area (m^2), wetted surface area (m^2), and true RANS Cd
     (compared against the analytical Tier-1 estimate in `system.yaml`).
  2. Pressure (form/wake) vs. Viscous (skin-friction) drag decomposition.
  3. Multi-component / per-patch drag waterfall (when multiple body STLs or SolidCraft body groups
     are provided — e.g. ForeBlend, QuadShroud, DorsalCowl, VentralKeel, Tailboom, WTE_Core).
  4. Exact axial drag distribution `dF_d / dx` along hull station X (mm) extracted from wall face
     forces & centers, plus recirculation wake length and pressure-coefficient Cp hotspots.
  5. Strict convergence & mesh-quality guardrails (no fake PASS on unconverged/oscillating runs!).
  6. 4-panel high-contrast engineering diagnostic PNG (`openfoam_cfd_drag.png`) + structured JSON.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.tri import Triangulation
import numpy as np
import trimesh

from env_core.backends import probe_backends, run_in_docker
from env_core.plot_style import apply_veriment_plot_style
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


# ==============================================================================
# 1. Mesh & Geometry Preprocessing Helpers
# ==============================================================================

def _safe_patch_name(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_]", "_", str(name).strip())
    if not clean or clean[0].isdigit():
        clean = f"p_{clean}"
    return f"hull_{clean}" if not clean.startswith("hull_") else clean


def _factor_procs_3d(n_procs: int) -> Tuple[int, int, int]:
    """Factor `n_procs` into a balanced `(nx, ny, nz)` decomposition for OpenFOAM `simple` method."""
    n = max(1, int(n_procs))
    best = (n, 1, 1)
    best_score = n + 2
    for nx in range(1, int(round(n ** (1.0 / 3.0))) + 2):
        if n % nx != 0:
            continue
        rem = n // nx
        for ny in range(1, int(math.isqrt(rem)) + 1):
            if rem % ny != 0:
                continue
            nz = rem // ny
            dims = sorted((nx, ny, nz), reverse=True)
            score = dims[0] + dims[1] + dims[2]
            if score < best_score:
                best_score = score
                best = (dims[0], dims[1], dims[2])
    return best


def _compute_projected_frontal_area_m2(
    mesh: trimesh.Trimesh,
    flow_axis: int = 0,
    resolution: int = 320,
) -> float:
    """Compute exact projected silhouette area perpendicular to `flow_axis` via fast rasterization."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) == 0:
        return 0.0
    axes = [a for a in (0, 1, 2) if a != flow_axis]
    u = verts[:, axes[0]]
    v = verts[:, axes[1]]
    u_min, u_max = float(u.min()), float(u.max())
    v_min, v_max = float(v.min()), float(v.max())
    du = max(u_max - u_min, 1e-6)
    dv = max(v_max - v_min, 1e-6)
    span = max(du, dv)
    px = span / float(resolution)
    nu = max(8, int(math.ceil(du / px)) + 2)
    nv = max(8, int(math.ceil(dv / px)) + 2)

    tri_u = (u[faces] - u_min) / px
    tri_v = (v[faces] - v_min) / px

    # Vectorized pre-filter skipping zero-area projected triangles (edge-on to flow_axis)
    area2 = np.abs(
        (tri_u[:, 1] - tri_u[:, 0]) * (tri_v[:, 2] - tri_v[:, 0])
        - (tri_u[:, 2] - tri_u[:, 0]) * (tri_v[:, 1] - tri_v[:, 0])
    )
    valid = area2 > 1e-6
    if not np.any(valid):
        return 0.0
    tu = tri_u[valid]
    tv = tri_v[valid]

    # Fast C-backed PIL polygon rasterization (<50 ms even on 250k triangles!)
    try:
        from PIL import Image, ImageDraw

        img = Image.new("1", (nu, nv), 0)
        draw = ImageDraw.Draw(img)
        coords_arr = np.stack([tu, tv], axis=2).tolist()
        for poly in coords_arr:
            draw.polygon([(poly[0][0], poly[0][1]), (poly[1][0], poly[1][1]), (poly[2][0], poly[2][1])], fill=1)
        return float(np.count_nonzero(np.asarray(img, dtype=bool))) * (px * px)
    except Exception:
        grid = np.zeros((nv, nu), dtype=bool)
        for k in range(len(tu)):
            u0, u1, u2 = tu[k]
            v0, v1, v2 = tv[k]
            iu0 = max(0, int(math.floor(min(u0, u1, u2))))
            iu1 = min(nu - 1, int(math.ceil(max(u0, u1, u2))))
            iv0 = max(0, int(math.floor(min(v0, v1, v2))))
            iv1 = min(nv - 1, int(math.ceil(max(v0, v1, v2))))
            if iu1 < iu0 or iv1 < iv0:
                continue
            denom = (v1 - v2) * (u0 - u2) + (u2 - u1) * (v0 - v2)
            if abs(denom) < 1e-12:
                continue
            us = np.arange(iu0, iu1 + 1, dtype=np.float64) + 0.5
            vs = np.arange(iv0, iv1 + 1, dtype=np.float64) + 0.5
            uu, vv = np.meshgrid(us, vs)
            w0 = ((v1 - v2) * (uu - u2) + (u2 - u1) * (vv - v2)) / denom
            w1 = ((v2 - v0) * (uu - u2) + (u0 - u2) * (vv - v2)) / denom
            w2 = 1.0 - w0 - w1
            grid[iv0 : iv1 + 1, iu0 : iu1 + 1] |= (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        return float(np.count_nonzero(grid)) * (px * px)


def _normalize_mesh_to_meters(mesh: trimesh.Trimesh, unit: str = "auto") -> Tuple[trimesh.Trimesh, float]:
    """Return a copy scaled to meters and the applied scale factor (e.g. 0.001 if mm->m)."""
    m = mesh.copy()
    ext = float(np.max(m.extents)) if len(m.vertices) else 0.0
    if unit == "mm":
        scale = 0.001
    elif unit == "m":
        scale = 1.0
    else:
        # Auto-detect: CAD hulls/parts exported from SolidCraft/Fusion are > 15 units when in mm
        scale = 0.001 if ext > 15.0 else 1.0
    if scale != 1.0:
        m.apply_scale(scale)
    if m.is_watertight and m.volume < 0:
        m.invert()
    return m, scale


def _prepare_component_stls(
    components: Dict[str, trimesh.Trimesh],
    stl_out_dir: Path,
    unit: str = "auto",
) -> Tuple[Dict[str, Path], trimesh.Trimesh, float]:
    """Export normalized meter-scale STL files for OpenFOAM `constant/triSurface/`."""
    stl_out_dir.mkdir(parents=True, exist_ok=True)
    # Detect unified scale across entire assembly so small parts don't get mis-scaled!
    combined_raw = trimesh.util.concatenate(list(components.values()))
    _, scale = _normalize_mesh_to_meters(combined_raw, unit=unit)

    patch_stls: Dict[str, Path] = {}
    used_pnames: set[str] = set()
    scaled_meshes: List[trimesh.Trimesh] = []
    for comp_name, raw_m in components.items():
        base_pname = _safe_patch_name(comp_name)
        pname = base_pname
        suffix_idx = 2
        while pname in used_pnames:
            pname = f"{base_pname}_{suffix_idx}"
            suffix_idx += 1
        used_pnames.add(pname)
        m = raw_m.copy()
        if scale != 1.0:
            m.apply_scale(scale)
        # Ensure clean ASCII STL with explicit solid name matching patch name
        stl_path = stl_out_dir / f"{pname}.stl"
        ascii_bytes = trimesh.exchange.stl.export_stl_ascii(m)
        lines = ascii_bytes.splitlines()
        if lines and lines[0].startswith("solid"):
            lines[0] = f"solid {pname}"
        if lines and lines[-1].startswith("endsolid"):
            lines[-1] = f"endsolid {pname}"
        stl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        patch_stls[pname] = stl_path
        scaled_meshes.append(m)

    combined_m = trimesh.util.concatenate(scaled_meshes)
    return patch_stls, combined_m, scale


# ==============================================================================
# 2. OpenFOAM Case Dictionary Generators (v2606 OpenCFD ESI)
# ==============================================================================

_FOAM_HEADER = """FoamFile
{{
    version     2.0;
    format      ascii;
    class       {cls};
    object      {obj};
}}
"""


def _mesh_preset(level: str) -> Dict[str, Any]:
    lvl = str(level).lower().strip()
    if lvl == "fine":
        return {
            "bg_cells_per_L": 14,
            "surf_min": 3,
            "surf_max": 4,
            "feat_level": 4,
            "wake_level": 2,
            "add_layers": True,
            "n_layers": 3,
            "end_time": 650,
        }
    if lvl == "standard":
        return {
            "bg_cells_per_L": 10,
            "surf_min": 2,
            "surf_max": 3,
            "feat_level": 3,
            "wake_level": 2,
            "add_layers": True,
            "n_layers": 2,
            "end_time": 420,
        }
    # "fast" — crisp ~80k-200k cells, converges in ~20-45s on 16 cores
    return {
        "bg_cells_per_L": 8,
        "surf_min": 2,
        "surf_max": 3,
        "feat_level": 2,
        "wake_level": 1,
        "add_layers": False,
        "n_layers": 0,
        "end_time": 280,
    }


def _write_openfoam_case(
    case_dir: Path,
    patch_names: List[str],
    bounds_m: np.ndarray,
    *,
    speed_mps: float,
    rho: float,
    nu_kinematic: float,
    flow_sign_x: int,
    mesh_level: str,
    n_procs: int,
    end_time_override: Optional[int] = None,
) -> Dict[str, Any]:
    """Generate a complete, robust OpenFOAM v2606 steady RANS k-omega SST case."""
    preset = _mesh_preset(mesh_level)
    end_time = int(end_time_override or preset["end_time"])

    xmin, ymin, zmin = [float(v) for v in bounds_m[0]]
    xmax, ymax, zmax = [float(v) for v in bounds_m[1]]
    Lx = max(xmax - xmin, 0.05)
    Ly = max(ymax - ymin, 0.05)
    Lz = max(zmax - zmin, 0.05)
    L_ref = max(Lx, Ly, Lz)
    xc = 0.5 * (xmin + xmax)
    yc = 0.5 * (ymin + ymax)
    zc = 0.5 * (zmin + zmax)

    # Wind/water tunnel bounding box:
    # If flow_sign_x == -1 (nose at +X, flow from +X -> -X): upstream is +X, wake is -X!
    # If flow_sign_x == +1 (nose at -X, flow from -X -> +X): upstream is -X, wake is +X!
    up_pad = 3.0 * L_ref
    wake_pad = 6.0 * L_ref
    lat_pad = max(3.5 * max(Ly, Lz), 2.2 * L_ref)

    if flow_sign_x < 0:
        bx0, bx1 = xmin - wake_pad, xmax + up_pad
        inlet_patch, outlet_patch = "xmax_face", "xmin_face"
        wake_x0, wake_x1 = xmin - 2.6 * L_ref, xmax + 0.5 * L_ref
    else:
        bx0, bx1 = xmin - up_pad, xmax + wake_pad
        inlet_patch, outlet_patch = "xmin_face", "xmax_face"
        wake_x0, wake_x1 = xmin - 0.5 * L_ref, xmax + 2.6 * L_ref

    by0, by1 = ymin - lat_pad, ymax + lat_pad
    bz0, bz1 = zmin - lat_pad, zmax + lat_pad

    # Pick clean isotropic background cell size based on L_ref
    cell_bg = L_ref / float(preset["bg_cells_per_L"])
    nx = max(18, min(96, int(round((bx1 - bx0) / cell_bg))))
    ny = max(12, min(64, int(round((by1 - by0) / cell_bg))))
    nz = max(12, min(64, int(round((bz1 - bz0) / cell_bg))))

    # Location in mesh strictly outside hull (upstream near inlet)
    loc_x = xmax + 0.85 * up_pad if flow_sign_x < 0 else xmin - 0.85 * up_pad
    loc_y = yc + 0.35 * lat_pad
    loc_z = zc + 0.35 * lat_pad

    # Freestream turbulence quantities (k-omega SST, I = 1.5%, mu_t/mu ~ 5)
    U_vec = (flow_sign_x * speed_mps, 0.0, 0.0)
    turb_I = 0.015
    k_inf = max(1e-6, 1.5 * (speed_mps * turb_I) ** 2)
    l_turb = 0.07 * max(Ly, Lz)
    omega_inf = max(0.1, math.sqrt(k_inf) / (0.09 ** 0.25 * max(l_turb, 1e-3)))

    for sub in ("0", "constant", "system"):
        (case_dir / sub).mkdir(parents=True, exist_ok=True)

    # 1. blockMeshDict
    block_dict = _FOAM_HEADER.format(cls="dictionary", obj="blockMeshDict") + f"""
scale 1.0;

vertices
(
    ({bx0:.6f} {by0:.6f} {bz0:.6f})
    ({bx1:.6f} {by0:.6f} {bz0:.6f})
    ({bx1:.6f} {by1:.6f} {bz0:.6f})
    ({bx0:.6f} {by1:.6f} {bz0:.6f})
    ({bx0:.6f} {by0:.6f} {bz1:.6f})
    ({bx1:.6f} {by0:.6f} {bz1:.6f})
    ({bx1:.6f} {by1:.6f} {bz1:.6f})
    ({bx0:.6f} {by1:.6f} {bz1:.6f})
);

blocks
(
    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)
);

boundary
(
    xmin_face
    {{
        type patch;
        faces ( (0 4 7 3) );
    }}
    xmax_face
    {{
        type patch;
        faces ( (1 2 6 5) );
    }}
    farfield_walls
    {{
        type patch;
        faces
        (
            (0 1 5 4)
            (3 7 6 2)
            (0 3 2 1)
            (4 5 6 7)
        );
    }}
);
"""
    (case_dir / "system" / "blockMeshDict").write_text(block_dict, encoding="utf-8")

    # 2. surfaceFeatureExtractDict
    sfe_entries = []
    for p in patch_names:
        sfe_entries.append(f"""    {p}.stl
    {{
        extractionMethod extractFromSurface;
        includedAngle    150;
        writeObj         no;
    }}""")
    (case_dir / "system" / "surfaceFeatureExtractDict").write_text(
        _FOAM_HEADER.format(cls="dictionary", obj="surfaceFeatureExtractDict") + "\n".join(sfe_entries) + "\n",
        encoding="utf-8",
    )

    # 3. snappyHexMeshDict
    geom_entries = []
    feat_entries = []
    surf_entries = []
    layer_entries = []
    for p in patch_names:
        geom_entries.append(f"""    {p}.stl
    {{
        type triSurfaceMesh;
        name {p};
    }}""")
        feat_entries.append(f"""        {{
            file "{p}.eMesh";
            level {preset['feat_level']};
        }}""")
        surf_entries.append(f"""        {p}
        {{
            level ({preset['surf_min']} {preset['surf_max']});
            patchInfo {{ type wall; }}
        }}""")
        layer_entries.append(f"""        "{p}"
        {{
            nSurfaceLayers {preset['n_layers']};
        }}""")

    wake_y0, wake_y1 = ymin - 0.85 * Ly, ymax + 0.85 * Ly
    wake_z0, wake_z1 = zmin - 0.85 * Lz, zmax + 0.85 * Lz

    snappy_dict = _FOAM_HEADER.format(cls="dictionary", obj="snappyHexMeshDict") + f"""
castellatedMesh true;
snap            true;
addLayers       {"true" if preset['add_layers'] else "false"};

geometry
{{
{chr(10).join(geom_entries)}
    wakeBox
    {{
        type searchableBox;
        min ({wake_x0:.6f} {wake_y0:.6f} {wake_z0:.6f});
        max ({wake_x1:.6f} {wake_y1:.6f} {wake_z1:.6f});
    }}
}};

castellatedMeshControls
{{
    maxLocalCells       1500000;
    maxGlobalCells      4000000;
    minRefinementCells  10;
    maxLoadUnbalance    0.15;
    nCellsBetweenLevels 3;

    features
    (
{chr(10).join(feat_entries)}
    );

    refinementSurfaces
    {{
{chr(10).join(surf_entries)}
    }}

    resolveFeatureAngle 35;

    refinementRegions
    {{
        wakeBox
        {{
            mode inside;
            levels ((1E15 {preset['wake_level']}));
        }}
    }}

    locationInMesh ({loc_x:.6f} {loc_y:.6f} {loc_z:.6f});
    allowFreeStandingZoneFaces true;
}}

snapControls
{{
    nSmoothPatch    3;
    tolerance       2.0;
    nSolveIter      40;
    nRelaxIter      5;
    nFeatureSnapIter 8;
    implicitFeatureSnap false;
    explicitFeatureSnap true;
    multiRegionFeatureSnap false;
}}

addLayersControls
{{
    relativeSizes true;
    layers
    {{
{chr(10).join(layer_entries)}
    }}
    expansionRatio 1.25;
    finalLayerThickness 0.45;
    minThickness 0.08;
    nGrow 0;
    featureAngle 60;
    nRelaxIter 4;
    nSmoothSurfaceNormals 1;
    nSmoothNormals 3;
    nSmoothThickness 10;
    maxFaceThicknessRatio 0.5;
    maxThicknessToMedialRatio 0.3;
    minMedialAxisAngle 90;
    nBufferCellsNoExtrude 0;
    nLayerIter 30;
}}

meshQualityControls
{{
    maxNonOrtho 65;
    maxBoundarySkewness 20;
    maxInternalSkewness 4;
    maxConcave 80;
    minVol 1e-13;
    minTetQuality -1e30;
    minArea -1;
    minTwist 0.02;
    minDeterminant 0.001;
    minFaceWeight 0.02;
    minVolRatio 0.01;
    minTriangleTwist -1;
    nSmoothScale 4;
    errorReduction 0.75;
}}

writeFlags ( scalarLevels layerSets layerFields );
mergeTolerance 1e-6;
"""
    (case_dir / "system" / "snappyHexMeshDict").write_text(snappy_dict, encoding="utf-8")

    # 4. decomposeParDict
    decomp_dict = _FOAM_HEADER.format(cls="dictionary", obj="decomposeParDict") + f"""
numberOfSubdomains {int(n_procs)};
method          scotch;
"""
    (case_dir / "system" / "decomposeParDict").write_text(decomp_dict, encoding="utf-8")

    # 5. fvSchemes & fvSolution (robust upwind->linearUpwind bounded steady SIMPLE)
    fv_schemes = _FOAM_HEADER.format(cls="dictionary", obj="fvSchemes") + """
ddtSchemes
{
    default         steadyState;
}

gradSchemes
{
    default         cellLimited Gauss linear 1;
    grad(U)         cellLimited Gauss linear 1;
}

divSchemes
{
    default         none;
    div(phi,U)      bounded Gauss linearUpwindV grad(U);
    div(phi,k)      bounded Gauss upwind;
    div(phi,omega)  bounded Gauss upwind;
    div((nuEff*dev2(T(grad(U))))) Gauss linear;
}

laplacianSchemes
{
    default         Gauss linear limited corrected 0.5;
}

interpolationSchemes
{
    default         linear;
}

snGradSchemes
{
    default         limited corrected 0.5;
}

wallDist
{
    method          meshWave;
}
"""
    (case_dir / "system" / "fvSchemes").write_text(fv_schemes, encoding="utf-8")

    fv_solution = _FOAM_HEADER.format(cls="dictionary", obj="fvSolution") + """
solvers
{
    p
    {
        solver          GAMG;
        smoother        GaussSeidel;
        tolerance       1e-6;
        relTol          0.05;
    }

    "(U|k|omega)"
    {
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-7;
        relTol          0.05;
        nSweeps         1;
    }
}

SIMPLE
{
    nNonOrthogonalCorrectors 1;
    consistent      yes;
    residualControl
    {
        p               1e-4;
        U               1e-5;
        "(k|omega)"     1e-4;
    }
}

relaxationFactors
{
    fields
    {
        p               0.3;
    }
    equations
    {
        U               0.7;
        k               0.5;
        omega           0.5;
    }
}
"""
    (case_dir / "system" / "fvSolution").write_text(fv_solution, encoding="utf-8")

    # 6. controlDict (total forces + per-component forces + wallShearStress + yPlus + slice surfaces!)
    patch_list_str = " ".join(patch_names)
    per_comp_funcs = []
    if len(patch_names) > 1:
        for p in patch_names:
            per_comp_funcs.append(f"""
    forces_{p}
    {{
        type            forces;
        libs            ("libforces.so");
        writeControl    timeStep;
        writeInterval   10;
        log             off;
        patches         ({p});
        rho             rhoInf;
        rhoInf          {rho:.4f};
        CofR            ({xc:.6f} {yc:.6f} {zc:.6f});
        writeFields     false;
    }}""")

    control_dict = _FOAM_HEADER.format(cls="dictionary", obj="controlDict") + f"""
application     simpleFoam;
startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         {end_time};
deltaT          1;
writeControl    timeStep;
writeInterval   {end_time};
purgeWrite      2;
writeFormat     ascii;
writePrecision  7;
writeCompression off;
timeFormat      general;
timePrecision   6;
runTimeModifiable true;

functions
{{
    forces_total
    {{
        type            forces;
        libs            ("libforces.so");
        writeControl    timeStep;
        writeInterval   1;
        log             off;
        patches         ({patch_list_str});
        rho             rhoInf;
        rhoInf          {rho:.4f};
        CofR            ({xc:.6f} {yc:.6f} {zc:.6f});
        writeFields     true;
    }}
{"".join(per_comp_funcs)}

    wallShearStress1
    {{
        type            wallShearStress;
        libs            ("libfieldFunctionObjects.so");
        writeControl    writeTime;
        patches         ({patch_list_str});
        log             off;
    }}

    yPlus1
    {{
        type            yPlus;
        libs            ("libfieldFunctionObjects.so");
        writeControl    writeTime;
        patches         ({patch_list_str});
        log             off;
    }}

    flowSlices
    {{
        type            surfaces;
        libs            ("libsampling.so");
        writeControl    writeTime;
        surfaceFormat   raw;
        interpolationScheme cellPoint;
        fields          (p U);
        surfaces
        {{
            sliceY0
            {{
                type            cuttingPlane;
                planeType       pointAndNormal;
                pointAndNormalDict
                {{
                    basePoint    ({xc:.6f} {yc:.6f} {zc:.6f});
                    normalVector (0 1 0);
                }}
                interpolate     true;
            }}
            sliceZ0
            {{
                type            cuttingPlane;
                planeType       pointAndNormal;
                pointAndNormalDict
                {{
                    basePoint    ({xc:.6f} {yc:.6f} {zc:.6f});
                    normalVector (0 0 1);
                }}
                interpolate     true;
            }}
        }}
    }}
}}
"""
    (case_dir / "system" / "controlDict").write_text(control_dict, encoding="utf-8")

    # 7. constant/transportProperties & turbulenceProperties
    (case_dir / "constant" / "transportProperties").write_text(
        _FOAM_HEADER.format(cls="dictionary", obj="transportProperties")
        + f"transportModel  Newtonian;\nnu              [0 2 -1 0 0 0 0] {nu_kinematic:.6e};\n",
        encoding="utf-8",
    )
    (case_dir / "constant" / "turbulenceProperties").write_text(
        _FOAM_HEADER.format(cls="dictionary", obj="turbulenceProperties")
        + "simulationType  RAS;\nRAS\n{\n    RASModel        kOmegaSST;\n    turbulence      on;\n    printCoeffs     off;\n}\n",
        encoding="utf-8",
    )

    # 8. Initial / boundary conditions in 0/
    hull_wall_u = "\n".join([f"    {p} {{ type noSlip; }}" for p in patch_names])
    hull_wall_p = "\n".join([f"    {p} {{ type zeroGradient; }}" for p in patch_names])
    hull_wall_k = "\n".join([f"    {p} {{ type kqRWallFunction; value uniform {k_inf:.6e}; }}" for p in patch_names])
    hull_wall_om = "\n".join([f"    {p} {{ type omegaWallFunction; value uniform {omega_inf:.6e}; }}" for p in patch_names])
    hull_wall_nut = "\n".join([f"    {p} {{ type nutkWallFunction; value uniform 0; }}" for p in patch_names])

    (case_dir / "0" / "U").write_text(
        _FOAM_HEADER.format(cls="volVectorField", obj="U")
        + f"""dimensions      [0 1 -1 0 0 0 0];
internalField   uniform ({U_vec[0]:.6f} {U_vec[1]:.6f} {U_vec[2]:.6f});
boundaryField
{{
    {inlet_patch}
    {{
        type            fixedValue;
        value           uniform ({U_vec[0]:.6f} {U_vec[1]:.6f} {U_vec[2]:.6f});
    }}
    {outlet_patch}
    {{
        type            inletOutlet;
        inletValue      uniform ({U_vec[0]:.6f} {U_vec[1]:.6f} {U_vec[2]:.6f});
        value           uniform ({U_vec[0]:.6f} {U_vec[1]:.6f} {U_vec[2]:.6f});
    }}
    farfield_walls
    {{
        type            slip;
    }}
{hull_wall_u}
}}
""",
        encoding="utf-8",
    )

    (case_dir / "0" / "p").write_text(
        _FOAM_HEADER.format(cls="volScalarField", obj="p")
        + f"""dimensions      [0 2 -2 0 0 0 0];
internalField   uniform 0;
boundaryField
{{
    {inlet_patch}
    {{
        type            zeroGradient;
    }}
    {outlet_patch}
    {{
        type            fixedValue;
        value           uniform 0;
    }}
    farfield_walls
    {{
        type            zeroGradient;
    }}
{hull_wall_p}
}}
""",
        encoding="utf-8",
    )

    (case_dir / "0" / "k").write_text(
        _FOAM_HEADER.format(cls="volScalarField", obj="k")
        + f"""dimensions      [0 2 -2 0 0 0 0];
internalField   uniform {k_inf:.6e};
boundaryField
{{
    {inlet_patch}
    {{
        type            fixedValue;
        value           uniform {k_inf:.6e};
    }}
    {outlet_patch}
    {{
        type            inletOutlet;
        inletValue      uniform {k_inf:.6e};
        value           uniform {k_inf:.6e};
    }}
    farfield_walls
    {{
        type            slip;
    }}
{hull_wall_k}
}}
""",
        encoding="utf-8",
    )

    (case_dir / "0" / "omega").write_text(
        _FOAM_HEADER.format(cls="volScalarField", obj="omega")
        + f"""dimensions      [0 0 -1 0 0 0 0];
internalField   uniform {omega_inf:.6e};
boundaryField
{{
    {inlet_patch}
    {{
        type            fixedValue;
        value           uniform {omega_inf:.6e};
    }}
    {outlet_patch}
    {{
        type            inletOutlet;
        inletValue      uniform {omega_inf:.6e};
        value           uniform {omega_inf:.6e};
    }}
    farfield_walls
    {{
        type            slip;
    }}
{hull_wall_om}
}}
""",
        encoding="utf-8",
    )

    (case_dir / "0" / "nut").write_text(
        _FOAM_HEADER.format(cls="volScalarField", obj="nut")
        + f"""dimensions      [0 2 -1 0 0 0 0];
internalField   uniform 0;
boundaryField
{{
    {inlet_patch}  {{ type calculated; value uniform 0; }}
    {outlet_patch} {{ type calculated; value uniform 0; }}
    farfield_walls {{ type calculated; value uniform 0; }}
{hull_wall_nut}
}}
""",
        encoding="utf-8",
    )

    return {
        "bounds_m": {"min": [xmin, ymin, zmin], "max": [xmax, ymax, zmax], "center": [xc, yc, zc]},
        "dims_m": [Lx, Ly, Lz],
        "domain_m": {"x": [bx0, bx1], "y": [by0, by1], "z": [bz0, bz1], "bg_cells": [nx, ny, nz]},
        "end_time": end_time,
    }


# ==============================================================================
# 3. Container-Side Runner & Fast Post-Processing Script
# ==============================================================================

_CONTAINER_POST_PY = r'''
import json, math, os, re, sys
from pathlib import Path
import numpy as np

case_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
meta = json.loads((case_dir / "case_meta.json").read_text())
out_dir.mkdir(parents=True, exist_ok=True)

flow_sign = int(meta["flow_sign_x"])
rho = float(meta["rho"])
U_inf = float(meta["speed_mps"])
q_dyn = 0.5 * rho * U_inf * U_inf
patches = list(meta["patch_names"])

def parse_force_dat(path: Path):
    """Parse OpenFOAM v2606 postProcessing/forces/.../force.dat -> list of dicts."""
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        # OpenFOAM v2606 format: time  (total_x total_y total_z)  (pressure_x p_y p_z)  (viscous_x v_y v_z)
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s)]
        if len(nums) >= 10:
            rows.append({
                "iter": int(round(nums[0])),
                "total": nums[1:4],
                "pressure": nums[4:7],
                "viscous": nums[7:10],
            })
    return rows

def find_latest_time_dir(root: Path):
    times = []
    for d in root.iterdir():
        if d.is_dir():
            try:
                val = float(d.name)
                if val > 0:
                    times.append((val, d))
            except ValueError:
                pass
    if not times:
        return None
    times.sort(key=lambda t: t[0])
    return times[-1][1]

def find_force_dat(func_name: str):
    base = case_dir / "postProcessing" / func_name
    if not base.exists():
        return None
    cands = list(base.rglob("force.dat"))
    return sorted(cands)[-1] if cands else None

# 1. Total force history
tot_rows = parse_force_dat(find_force_dat("forces_total")) if find_force_dat("forces_total") else []
if not tot_rows:
    raise RuntimeError("No force.dat output produced by simpleFoam!")

# Average over last min(50, len//3) iterations for clean steady drag
n_avg = max(5, min(50, len(tot_rows) // 3))
tail = tot_rows[-n_avg:]

def drag_of(vec):
    return float(vec[0] * flow_sign)

fd_tot_series = [drag_of(r["total"]) for r in tot_rows]
fd_p_series = [drag_of(r["pressure"]) for r in tot_rows]
fd_v_series = [drag_of(r["viscous"]) for r in tot_rows]
iters = [r["iter"] for r in tot_rows]

fd_tot = float(np.mean([drag_of(r["total"]) for r in tail]))
fd_p = float(np.mean([drag_of(r["pressure"]) for r in tail]))
fd_v = float(np.mean([drag_of(r["viscous"]) for r in tail]))
fd_std = float(np.std([drag_of(r["total"]) for r in tail]))
fd_osc_pct = 100.0 * fd_std / max(abs(fd_tot), 1e-6)
lift_z = float(np.mean([r["total"][2] for r in tail]))
side_y = float(np.mean([r["total"][1] for r in tail]))

# 2. Per-component forces
comp_breakdown = []
if len(patches) > 1:
    for p in patches:
        fp = find_force_dat(f"forces_{p}")
        rows = parse_force_dat(fp) if fp else []
        if rows:
            t_c = rows[-max(1, min(10, len(rows))):]
            c_tot = float(np.mean([drag_of(r["total"]) for r in t_c]))
            c_p = float(np.mean([drag_of(r["pressure"]) for r in t_c]))
            c_v = float(np.mean([drag_of(r["viscous"]) for r in t_c]))
            comp_breakdown.append({
                "patch": p,
                "name": p[5:] if p.startswith("hull_") else p,
                "drag_total_N": round(c_tot, 4),
                "drag_pressure_N": round(c_p, 4),
                "drag_viscous_N": round(c_v, 4),
                "share_pct": round(100.0 * c_tot / max(abs(fd_tot), 1e-6), 2),
                "pressure_frac_pct": round(100.0 * c_p / max(abs(c_tot), 1e-6), 1),
            })
    comp_breakdown.sort(key=lambda d: d["drag_total_N"], reverse=True)
else:
    p0 = patches[0]
    comp_breakdown.append({
        "patch": p0,
        "name": p0[5:] if p0.startswith("hull_") else p0,
        "drag_total_N": round(fd_tot, 4),
        "drag_pressure_N": round(fd_p, 4),
        "drag_viscous_N": round(fd_v, 4),
        "share_pct": 100.0,
        "pressure_frac_pct": round(100.0 * fd_p / max(abs(fd_tot), 1e-6), 1),
    })

# 3. Parse residuals & checkMesh stats from logs
def parse_residuals(log_path: Path):
    res = {}
    if not log_path.exists():
        return res
    for line in log_path.read_text(errors="ignore").splitlines():
        m = re.search(r"Solving for (\w+), Initial residual = ([0-9eE.+\-]+), Final residual = ([0-9eE.+\-]+)", line)
        if m:
            res[m.group(1)] = float(m.group(2))
    return res

def parse_checkmesh(log_path: Path):
    info = {"cells": 0, "max_non_ortho": 0.0, "max_skewness": 0.0, "failed_checks": -1, "mesh_ok": False}
    if not log_path.exists():
        return info
    txt = log_path.read_text(errors="ignore")
    m = re.search(r"cells:\s+(\d+)", txt)
    if m: info["cells"] = int(m.group(1))
    m = re.search(r"Max non-orthogonality\s*=\s*([0-9.eE+\-]+)", txt)
    if m: info["max_non_ortho"] = float(m.group(1))
    m = re.search(r"Max skewness\s*=\s*([0-9.eE+\-]+)", txt)
    if m: info["max_skewness"] = float(m.group(1))
    m_fail = re.search(r"Failed\s+(\d+)\s+mesh\s+checks?", txt, flags=re.IGNORECASE)
    if m_fail:
        info["failed_checks"] = int(m_fail.group(1))
    elif "Mesh OK." in txt:
        info["failed_checks"] = 0
    info["mesh_ok"] = ("Mesh OK." in txt) and (info["failed_checks"] == 0)
    return info

def parse_yplus():
    yp_base = case_dir / "postProcessing" / "yPlus1"
    if not yp_base.exists():
        return {}
    cands = sorted(yp_base.rglob("yPlus.dat"))
    if not cands:
        return {}
    vals = []
    for line in cands[-1].read_text(errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        if len(toks) >= 5:
            try:
                vals.append((toks[1], float(toks[2]), float(toks[3]), float(toks[4])))
            except ValueError:
                pass
    if not vals:
        return {}
    return {
        "min": round(min(v[1] for v in vals), 2),
        "max": round(max(v[2] for v in vals), 2),
        "mean": round(float(np.mean([v[3] for v in vals])), 2),
    }

def _strip_foam_comments(txt: str) -> str:
    """Remove OpenFOAM C/C++ style `/* ... */` and `// ...` comments before dictionary parsing."""
    txt = re.sub(r"/\*.*?\*/", "", txt, flags=re.S)
    txt = re.sub(r"//[^\n]*", "", txt)
    return txt

# 4. Extract axial drag distribution dF_d/dx directly from reconstructed boundary face force & center fields!
def parse_foam_patch_vectors(field_path: Path, target_patches):
    """Parse OpenFOAM ASCII volVectorField boundaryField nonuniform List<vector> for target patches."""
    if not field_path.exists():
        return {}
    txt = _strip_foam_comments(field_path.read_text(errors="ignore"))
    bf_idx = txt.find("boundaryField")
    if bf_idx < 0:
        return {}
    sub = txt[bf_idx:]
    out = {}
    for pname in target_patches:
        m = re.search(rf"\b{re.escape(pname)}\s*\{{", sub)
        if not m:
            continue
        start = m.end()
        depth = 1
        i = start
        while i < len(sub) and depth > 0:
            if sub[i] == "{": depth += 1
            elif sub[i] == "}": depth -= 1
            i += 1
        blk = sub[start:i-1]
        m_list = re.search(r"nonuniform\s+List<vector>\s*(\d+)\s*\((.*?)\)\s*;", blk, re.S)
        if m_list:
            pts = re.findall(r"\(\s*([^)\s]+)\s+([^)\s]+)\s+([^)\s]+)\s*\)", m_list.group(2))
            if pts:
                out[pname] = np.array([[float(a), float(b), float(c)] for a, b, c in pts], dtype=np.float64)
        else:
            m_uni = re.search(r"uniform\s*\(\s*([^)\s]+)\s+([^)\s]+)\s+([^)\s]+)\s*\)", blk)
            if m_uni:
                out[pname] = np.array([[float(m_uni.group(1)), float(m_uni.group(2)), float(m_uni.group(3))]], dtype=np.float64)
    return out

latest = find_latest_time_dir(case_dir)
axial_bins = []
drag_hotspots = []
force_field_scale_warning = None
if latest is not None:
    c_vecs = parse_foam_patch_vectors(latest / "C", patches)
    f_vecs = parse_foam_patch_vectors(latest / "force", patches)
    all_pts = []
    all_fd = []
    all_pnames = []
    for p in patches:
        if p in c_vecs and p in f_vecs and len(c_vecs[p]) == len(f_vecs[p]) and len(c_vecs[p]) > 1:
            all_pts.append(c_vecs[p])
            all_fd.append(f_vecs[p][:, 0] * flow_sign)
            all_pnames.extend([p] * len(c_vecs[p]))
    if all_pts:
        pts = np.vstack(all_pts)
        fds = np.concatenate(all_fd)
        # Validate wall force field sign and magnitude before rescaling to fd_tot
        raw_sum = float(np.sum(fds))
        if abs(raw_sum) > 1e-9:
            if (raw_sum * fd_tot) <= 0.0:
                force_field_scale_warning = f"Wall force field sum ({raw_sum:.3f} N) has opposite sign to integrated drag ({fd_tot:.3f} N); skipping blind sign flip."
            else:
                ratio_f = fd_tot / raw_sum
                if abs(ratio_f - 1.0) > 0.15:
                    force_field_scale_warning = f"Wall force field sum ({raw_sum:.3f} N) differs from integrated drag ({fd_tot:.3f} N) by {abs(ratio_f - 1.0)*100:.1f}%."
                fds = fds * ratio_f
        xmin, xmax = float(pts[:, 0].min()), float(pts[:, 0].max())
        n_bins = 24
        edges = np.linspace(xmin, xmax, n_bins + 1)
        for b in range(n_bins):
            mask = (pts[:, 0] >= edges[b]) & (pts[:, 0] <= edges[b + 1] if b == n_bins - 1 else pts[:, 0] < edges[b + 1])
            bin_f = float(np.sum(fds[mask])) if np.any(mask) else 0.0
            axial_bins.append({
                "x_mid_m": round(0.5 * (edges[b] + edges[b + 1]), 5),
                "x_start_m": round(float(edges[b]), 5),
                "x_end_m": round(float(edges[b + 1]), 5),
                "drag_N": round(bin_f, 4),
                "share_pct": round(100.0 * bin_f / max(abs(fd_tot), 1e-6), 2),
            })
        # Find top 5 spatially separated drag-contributing axial/3D regions (grouped by 40mm voxels)
        vox_sz = max(0.03, 0.05 * (xmax - xmin))
        keys = np.floor(pts / vox_sz).astype(int)
        vox_map = {}
        for idx in range(len(pts)):
            k = (int(keys[idx, 0]), int(keys[idx, 1]), int(keys[idx, 2]))
            if k not in vox_map:
                vox_map[k] = [0.0, np.zeros(3), 0, all_pnames[idx]]
            vox_map[k][0] += float(fds[idx])
            vox_map[k][1] += pts[idx]
            vox_map[k][2] += 1
        ranked_vox = sorted(vox_map.values(), key=lambda v: v[0], reverse=True)
        for val_f, psum, cnt, pn in ranked_vox[:6]:
            if val_f <= 0:
                continue
            ctr = (psum / max(cnt, 1)).tolist()
            drag_hotspots.append({
                "patch": pn[5:] if pn.startswith("hull_") else pn,
                "drag_N": round(val_f, 3),
                "share_pct": round(100.0 * val_f / max(abs(fd_tot), 1e-6), 2),
                "xyz_m": [round(v, 4) for v in ctr],
            })

# 5. Export lightweight subsampled slice data (Y=0 & Z=0) for Matplotlib contour plotting on Windows
def export_slice(slice_name: str):
    base = case_dir / "postProcessing" / "flowSlices"
    if not base.exists():
        return None
    tdirs = [d for d in base.iterdir() if d.is_dir()]
    if not tdirs:
        return None
    tdirs.sort(key=lambda d: float(d.name))
    tdir = tdirs[-1]
    p_file = tdir / f"p_{slice_name}.raw"
    u_file = tdir / f"U_{slice_name}.raw"
    if not p_file.exists() or not u_file.exists():
        return None
    p_arr = np.loadtxt(p_file, comments="#")
    u_arr = np.loadtxt(u_file, comments="#")
    if p_arr.ndim != 2 or u_arr.ndim != 2 or len(p_arr) != len(u_arr):
        return None
    # Crop tightly around vehicle [-2.2L .. +1.0L] so plots stay razor-sharp & files stay small
    bmin = meta["bounds_m"]["min"]
    bmax = meta["bounds_m"]["max"]
    L = max(bmax[0] - bmin[0], 0.1)
    if flow_sign < 0:
        xlo, xhi = bmin[0] - 2.0 * L, bmax[0] + 0.8 * L
    else:
        xlo, xhi = bmin[0] - 0.8 * L, bmax[0] + 2.0 * L
    lat_span = max(bmax[1] - bmin[1], bmax[2] - bmin[2], 0.35 * L)
    yc = 0.5 * (bmin[1] + bmax[1])
    zc = 0.5 * (bmin[2] + bmax[2])
    mask = (
        (p_arr[:, 0] >= xlo) & (p_arr[:, 0] <= xhi)
        & (p_arr[:, 1] >= yc - 1.5 * lat_span) & (p_arr[:, 1] <= yc + 1.5 * lat_span)
        & (p_arr[:, 2] >= zc - 1.5 * lat_span) & (p_arr[:, 2] <= zc + 1.5 * lat_span)
    )
    p_sub = p_arr[mask]
    u_sub = u_arr[mask]
    # Subsample cleanly if > 18,000 points
    if len(p_sub) > 18000:
        step = max(1, len(p_sub) // 18000)
        p_sub = p_sub[::step]
        u_sub = u_sub[::step]
    # Compute Cp = (p_kinematic * rho) / (0.5 * rho * U^2) = p_kinematic / (0.5 * U^2)
    cp = p_sub[:, 3] / max(0.5 * U_inf * U_inf, 1e-6)
    umag = np.linalg.norm(u_sub[:, 3:6], axis=1) / max(U_inf, 1e-6)
    u_stream = (u_sub[:, 3] * flow_sign) / max(U_inf, 1e-6)  # < 0 means reverse-flow recirculation wake!

    # Estimate wake recirculation extent behind vehicle
    wake_mask = u_stream < -0.02
    wake_len_m = 0.0
    if np.any(wake_mask):
        wx = p_sub[wake_mask, 0]
        if flow_sign < 0:
            wake_len_m = max(0.0, float(bmin[0] - wx.min()))
        else:
            wake_len_m = max(0.0, float(wx.max() - bmax[0]))

    npz_path = out_dir / f"{slice_name}.npz"
    np.savez_compressed(
        npz_path,
        x=p_sub[:, 0].astype(np.float32),
        y=p_sub[:, 1].astype(np.float32),
        z=p_sub[:, 2].astype(np.float32),
        cp=cp.astype(np.float32),
        umag_norm=umag.astype(np.float32),
        u_stream_norm=u_stream.astype(np.float32),
    )
    return {
        "n_points": int(len(p_sub)),
        "cp_min": round(float(np.percentile(cp, 1)), 3) if len(cp) else 0.0,
        "cp_max": round(float(np.percentile(cp, 99)), 3) if len(cp) else 0.0,
        "umag_max_norm": round(float(np.percentile(umag, 99)), 3) if len(umag) else 0.0,
        "wake_recirc_length_m": round(wake_len_m, 4),
        "wake_recirc_frac_pct": round(100.0 * float(np.mean(wake_mask)), 2) if len(u_stream) else 0.0,
    }

# 6. Export surface pressure (at boundary face centres) & near-body volume velocity for the solid 3D result view
def _brace_block(txt, start):
    depth, i = 1, start
    while i < len(txt) and depth > 0:
        depth += {"{": 1, "}": -1}.get(txt[i], 0)
        i += 1
    return txt[start:i - 1]

def parse_patch_scalars(field_path: Path, pname: str, n: int):
    if not field_path.exists():
        return None
    txt = _strip_foam_comments(field_path.read_text(errors="ignore"))
    bf_idx = txt.find("boundaryField")
    if bf_idx < 0:
        return None
    m = re.search(rf"\b{re.escape(pname)}\s*\{{", txt[bf_idx:])
    if not m:
        return None
    blk = _brace_block(txt, bf_idx + m.end())
    ml = re.search(r"nonuniform\s+List<scalar>\s*\d+\s*\((.*?)\)\s*;", blk, re.S)
    if ml:
        return np.array(ml.group(1).split(), dtype=np.float64)
    if re.search(r"type\s+zeroGradient\s*;", blk):
        return wall_cell_scalars(txt, pname, n)  # OpenFOAM writes no values here: wall value = owner-cell value
    mu = re.search(r"value\s+uniform\s+([-+.\deE]+)", blk)
    return np.full(n, float(mu.group(1))) if mu else None

def wall_cell_scalars(txt, pname, n):
    """Internal-field value of the cell that owns each face of patch `pname`."""
    mesh = case_dir / "constant" / "polyMesh"
    bnd_path = mesh / "boundary"
    own_path = mesh / "owner"
    if not bnd_path.exists() or not own_path.exists():
        return None
    bnd_txt = _strip_foam_comments(bnd_path.read_text(errors="ignore"))
    mb = re.search(rf"\b{re.escape(pname)}\s*\{{", bnd_txt)
    mi = re.search(r"internalField\s+nonuniform\s+List<scalar>\s*\d+\s*\((.*?)\)\s*;", txt, re.S)
    if not mb or not mi:
        return None
    blk = _brace_block(bnd_txt, mb.end())
    m_sf = re.search(r"startFace\s+(\d+)", blk)
    m_nf = re.search(r"nFaces\s+(\d+)", blk)
    if not m_sf or not m_nf:
        return None
    start = int(m_sf.group(1))
    if int(m_nf.group(1)) != n:
        return None
    own_txt = _strip_foam_comments(own_path.read_text(errors="ignore"))
    # Skip FoamFile { ... } header block cleanly before locating the owner list
    m_hdr = re.search(r"FoamFile\s*\{", own_txt)
    search_from = 0
    if m_hdr:
        hdr_blk = _brace_block(own_txt, m_hdr.end())
        search_from = m_hdr.end() + len(hdr_blk) + 1
    mo = re.search(r"\b\d+\s*\((.*?)\)", own_txt[search_from:], re.S)
    if not mo:
        return None
    owner = np.array(mo.group(1).split(), dtype=np.int64)
    if start + n > len(owner):
        return None
    internal_vals = np.array(mi.group(1).split(), dtype=np.float64)
    return internal_vals[owner[start:start + n]]

def parse_internal_vectors(field_path: Path):
    if not field_path.exists():
        return None
    txt = _strip_foam_comments(field_path.read_text(errors="ignore"))
    m = re.search(r"internalField\s+nonuniform\s+List<vector>\s*\d+\s*\((.*?)\)\s*;", txt, re.S)
    if not m:
        return None
    return np.array(m.group(1).replace("(", " ").replace(")", " ").split(), dtype=np.float64).reshape(-1, 3)

if latest is not None and (latest / "C").exists():
    surf_xyz, surf_cp = [], []
    for pn, ctr in parse_foam_patch_vectors(latest / "C", patches).items():
        # kinematic pressure -> Cp
        pv = parse_patch_scalars(latest / "p", pn, len(ctr))
        if pv is not None and len(pv) == len(ctr):
            surf_xyz.append(ctr)
            surf_cp.append(pv / max(0.5 * U_inf * U_inf, 1e-9))
    if surf_xyz:
        np.savez_compressed(out_dir / "surface_cp.npz", xyz=np.vstack(surf_xyz).astype(np.float32), cp=np.concatenate(surf_cp).astype(np.float32))
    vc, vu = parse_internal_vectors(latest / "C"), parse_internal_vectors(latest / "U")
    if vc is not None and vu is not None and len(vc) == len(vu):
        blo, bhi = np.array(meta["bounds_m"]["min"]), np.array(meta["bounds_m"]["max"])
        Lm = float((bhi - blo).max())
        clo, chi = blo - 0.9 * Lm, bhi + 0.9 * Lm
        if flow_sign < 0: clo[0] = blo[0] - 2.0 * Lm
        else: chi[0] = bhi[0] + 2.0 * Lm
        keep = np.all((vc >= clo) & (vc <= chi), axis=1)
        np.savez_compressed(out_dir / "flow_volume.npz", xyz=vc[keep].astype(np.float32), u=vu[keep].astype(np.float32))

slice_y0_stats = export_slice("sliceY0")
slice_z0_stats = export_slice("sliceZ0")

result = {
    "iterations_completed": int(iters[-1]),
    "drag_total_N": round(fd_tot, 4),
    "drag_pressure_N": round(fd_p, 4),
    "drag_viscous_N": round(fd_v, 4),
    "pressure_drag_share_pct": round(100.0 * fd_p / max(abs(fd_tot), 1e-6), 2),
    "viscous_drag_share_pct": round(100.0 * fd_v / max(abs(fd_tot), 1e-6), 2),
    "lift_z_N": round(lift_z, 4),
    "side_y_N": round(side_y, 4),
    "drag_oscillation_pct": round(fd_osc_pct, 3),
    "residuals": parse_residuals(case_dir / "log.simpleFoam"),
    "mesh": parse_checkmesh(case_dir / "log.checkMesh"),
    "yPlus": parse_yplus(),
    "components": comp_breakdown,
    "axial_bins": axial_bins,
    "drag_hotspots": drag_hotspots,
    "force_field_scale_warning": force_field_scale_warning,
    "slice_y0": slice_y0_stats,
    "slice_z0": slice_z0_stats,
    "history": {
        "iter": iters,
        "drag_total_N": [round(v, 4) for v in fd_tot_series],
        "drag_pressure_N": [round(v, 4) for v in fd_p_series],
        "drag_viscous_N": [round(v, 4) for v in fd_v_series],
    },
}
(out_dir / "foam_summary.json").write_text(json.dumps(result, indent=2))
print("POST_OK", result["drag_total_N"], result["drag_pressure_N"], result["drag_viscous_N"])
'''


# ==============================================================================
# 4. Diagnostic Plotter & Drag-Reduction Recommendation Engine
# ==============================================================================

def _render_cfd_diagnostics_plot(
    summary: Dict[str, Any],
    work_out_dir: Path,
    plot_path: Path,
    *,
    title: str,
    speed_mps: float,
    a_frontal_m2: float,
    rho: float,
    flow_sign_x: int = -1,
    hull_mesh_m: Optional[trimesh.Trimesh] = None,
    scale_to_mm: float = 1000.0,
) -> List[Path]:
    """Render clean single-chart Veriment light-theme OpenFOAM RANS diagnostic PNGs (1 chart per image)."""
    q_dyn = 0.5 * rho * speed_mps * speed_mps
    yc_m = float(summary["bounds_m"]["center"][1])
    nose_lbl = "+X = Nose" if flow_sign_x < 0 else "-X = Nose"
    axial_dir_lbl = "+X = Nose -> -X = Tail" if flow_sign_x < 0 else "-X = Nose -> +X = Tail"
    out_dir = plot_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    extra_plots: List[Path] = []

    # Extract exact hull cross-section polygon at Y=yc_m for silhouette overlay
    hull_y0_polys: List[np.ndarray] = []
    if hull_mesh_m is not None:
        try:
            sec = hull_mesh_m.section(plane_origin=[0.0, yc_m, 0.0], plane_normal=[0.0, 1.0, 0.0])
            if sec is not None:
                for disc in sec.discrete:
                    if len(disc) >= 3:
                        hull_y0_polys.append(np.column_stack([disc[:, 0], disc[:, 2]]) * scale_to_mm)
        except Exception:
            pass

    cd_val = summary["drag_total_N"] / max(q_dyn * a_frontal_m2, 1e-6)

    # Primary Chart (plot_path): Per-Component Drag Waterfall OR RANS Convergence History (1 chart!)
    fig_br, ax_br = plt.subplots(figsize=(7.6, 5.2), dpi=150)
    pal = apply_veriment_plot_style(
        fig_br,
        ax_br,
        theme="light",
        grid_axis="x",
        despine_top_right=True,
    )
    comps = summary.get("components", [])
    if len(comps) > 1:
        top_c = comps[:9]
        names = [c["name"][:24] for c in top_c]
        p_vals = np.array([float(c["drag_pressure_N"]) for c in top_c])
        v_vals = np.array([float(c["drag_viscous_N"]) for c in top_c])
        yy = np.arange(len(names))
        ax_br.barh(yy, p_vals, color="#D97706", alpha=0.90, height=0.58, label="Pressure (Form/Wake)")
        ax_br.barh(yy, v_vals, left=np.maximum(0.0, p_vals), color=pal["primary"], alpha=0.90, height=0.58, label="Viscous (Skin Friction)")
        ax_br.set_yticks(yy)
        ax_br.set_yticklabels(names, fontsize=9.0, color=pal["fg"])
        ax_br.invert_yaxis()
        ax_br.axvline(0.0, color=pal["spine"], lw=0.8)
        max_bar = max([max(float(c["drag_total_N"]), float(c["drag_pressure_N"]), 0.0) for c in top_c] + [1.0])
        min_bar = min([min(float(c["drag_total_N"]), float(c["drag_pressure_N"]), 0.0) for c in top_c] + [0.0])
        ax_br.set_xlim(min_bar * 1.15 if min_bar < 0 else 0.0, max_bar * 1.38)
        for i, c in enumerate(top_c):
            x_txt = max(float(c["drag_total_N"]), float(c["drag_pressure_N"]), 0.0) + max_bar * 0.025
            ax_br.text(x_txt, i, f"{c['drag_total_N']:.1f} N ({c['share_pct']:.0f}%)", va="center", color=pal["fg"], fontsize=8.4)
        ax_br.set_xlabel("Drag Force Contribution (N)", color=pal["fg"], fontsize=10.0)
        ax_br.set_title(
            f"Drag Breakdown — {title[:32]}\n(Fd={summary['drag_total_N']:.1f} N, Cd={cd_val:.3f}, Form={summary['pressure_drag_share_pct']:.0f}%)",
            color=pal["fg"], fontsize=11.0, fontweight="bold", pad=10,
        )
        ax_br.legend(frameon=True, facecolor=pal["ax_bg"], edgecolor=pal["grid"], fontsize=8.4, loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=2)
    else:
        hist = summary.get("history", {})
        it = np.array(hist.get("iter", []))
        denom = max(q_dyn * a_frontal_m2, 1e-6)
        ax_br.grid(True, axis="both", color=pal["grid"], lw=0.75)
        ax_br.plot(it, np.array(hist.get("drag_total_N", [])) / denom, color=pal["tertiary"], lw=2.0, label=f"Total Cd ({summary['drag_total_N']/denom:.3f})")
        ax_br.plot(it, np.array(hist.get("drag_pressure_N", [])) / denom, color="#D97706", lw=1.6, ls="--", label=f"Pressure Cd ({summary['drag_pressure_N']/denom:.3f})")
        ax_br.plot(it, np.array(hist.get("drag_viscous_N", [])) / denom, color=pal["primary"], lw=1.5, ls=":", label=f"Viscous Cd ({summary['drag_viscous_N']/denom:.3f})")
        ax_br.set_xlabel("SIMPLE Iteration", color=pal["fg"], fontsize=10.0)
        ax_br.set_ylabel("Drag Coefficient Cd", color=pal["fg"], fontsize=10.0)
        ax_br.set_title(
            f"RANS Convergence — {title[:32]}\n(Fd={summary['drag_total_N']:.1f} N, Cd={cd_val:.3f}, Osc={summary['drag_oscillation_pct']:.2f}%)",
            color=pal["fg"], fontsize=11.0, fontweight="bold", pad=10,
        )
        ax_br.legend(frameon=True, facecolor=pal["ax_bg"], edgecolor=pal["grid"], fontsize=8.6, loc="best")
    fig_br.tight_layout()
    fig_br.savefig(plot_path, facecolor=pal["fig_bg"], bbox_inches="tight")
    plt.close(fig_br)

    def _save_slice_png(out_png: Path, npz_file: Path, field_key: str, axis2: str, cmap: str, vmin: float, vmax: float, cbar_lbl: str, panel_title: str) -> None:
        if not npz_file.exists():
            return
        with np.load(npz_file) as d:
            x = d["x"] * scale_to_mm
            y2 = (d["z"] if axis2 == "z" else d["y"]) * scale_to_mm
            val = np.clip(d[field_key], vmin, vmax)
            u_str = d["u_stream_norm"]
        if len(x) < 12:
            return
        fig_s, ax = plt.subplots(figsize=(7.6, 5.0), dpi=150)
        pal_s = apply_veriment_plot_style(
            fig_s,
            ax,
            theme="light",
            title=panel_title,
            xlabel=f"Axial X (mm, {nose_lbl})",
            ylabel="Vertical Z (mm)" if axis2 == "z" else "Lateral Y (mm)",
            grid_axis="both",
        )
        tri = Triangulation(x, y2)
        pts_xy = np.column_stack([x, y2])
        e0 = np.linalg.norm(pts_xy[tri.triangles[:, 0]] - pts_xy[tri.triangles[:, 1]], axis=1)
        e1 = np.linalg.norm(pts_xy[tri.triangles[:, 1]] - pts_xy[tri.triangles[:, 2]], axis=1)
        e2 = np.linalg.norm(pts_xy[tri.triangles[:, 2]] - pts_xy[tri.triangles[:, 0]], axis=1)
        max_e = np.maximum(np.maximum(e0, e1), e2)
        med_e = float(np.median(max_e))
        tri.set_mask(max_e > max(med_e * 3.2, 22.0))
        cf = ax.tricontourf(tri, val, levels=28, cmap=cmap, vmin=vmin, vmax=vmax, extend="both")
        if np.any(u_str < -0.02):
            try:
                ax.tricontour(tri, u_str, levels=[0.0], colors=["#DB2777"], linewidths=1.5, linestyles="--")
            except Exception:
                pass
        if axis2 == "z" and hull_y0_polys:
            for poly in hull_y0_polys:
                ax.fill(poly[:, 0], poly[:, 1], facecolor="#FFFFFF", edgecolor=pal_s["fg"], lw=1.2, zorder=6)
        cb = fig_s.colorbar(cf, ax=ax, fraction=0.042, pad=0.03, shrink=0.88)
        cb.set_label(cbar_lbl, color=pal_s["fg"], fontsize=8.8)
        cb.ax.tick_params(colors=pal_s["fg"], labelsize=8.0)
        ax.set_aspect("equal", "box")
        fig_s.tight_layout()
        fig_s.savefig(out_png, facecolor=pal_s["fig_bg"])
        plt.close(fig_s)
        extra_plots.append(out_png)

    # Extra Chart 2: Velocity slice
    sy = summary.get("slice_y0") or {}
    _save_slice_png(
        out_dir / "openfoam_cfd_velocity.png",
        work_out_dir / "sliceY0.npz",
        "umag_norm",
        "z",
        "viridis",
        0.0,
        1.45,
        "|U| / U_inf",
        f"Centerline (Y=0) Velocity |U|/U∞ (Wake={sy.get('wake_recirc_length_m', 0)*1000:.0f} mm)",
    )

    # Extra Chart 3: Pressure Cp slice
    _save_slice_png(
        out_dir / "openfoam_cfd_pressure.png",
        work_out_dir / "sliceY0.npz",
        "cp",
        "z",
        "coolwarm",
        -1.0,
        1.0,
        "Pressure Coeff Cp",
        "Centerline (Y=0) Pressure Cp (Red=Stag, Blue=Suction)",
    )

    # Extra Chart 4: Axial Drag Distribution
    bins = summary.get("axial_bins", [])
    if bins:
        axial_png = out_dir / "openfoam_cfd_axial_drag.png"
        fig_ax, ax_ax = plt.subplots(figsize=(7.6, 4.8), dpi=150)
        pal_a = apply_veriment_plot_style(
            fig_ax,
            ax_ax,
            theme="light",
            title="Axial Drag Distribution (Red=Drag Peak, Green=Recovery)",
            xlabel=f"Hull Axial Station X (mm, {axial_dir_lbl})",
            ylabel="Section Drag Force ΔFx (N)",
            grid_axis="both",
            despine_top_right=True,
        )
        xs = np.array([b["x_mid_m"] * scale_to_mm for b in bins])
        dfs = np.array([b["drag_N"] for b in bins])
        w_mm = max(5.0, (bins[0]["x_end_m"] - bins[0]["x_start_m"]) * scale_to_mm * 0.85)
        cols = ["#DC2626" if v > 0 else pal_a["tertiary"] for v in dfs]
        ax_ax.bar(xs, dfs, width=w_mm, color=cols, alpha=0.88, edgecolor="none")
        ax_ax.axhline(0.0, color=pal_a["spine"], lw=0.9)
        y_lo = min(0.0, float(dfs.min()) * 1.15)
        y_hi = max(1.0, float(dfs.max()) * 1.32)
        ax_ax.set_ylim(y_lo, y_hi)
        top_idx = list(np.argsort(dfs)[::-1][:2])
        x_span = max(float(xs.max() - xs.min()), 1.0)
        for rank_k, idx in enumerate(top_idx):
            if dfs[idx] > 0.05 * max(summary["drag_total_N"], 1e-3):
                dx_off = 0
                dy_off = 5
                if rank_k == 1 and abs(xs[idx] - xs[top_idx[0]]) < 0.22 * x_span:
                    dx_off = 28 if xs[idx] >= xs[top_idx[0]] else -28
                    dy_off = 12
                ax_ax.annotate(
                    f"X={xs[idx]:.0f}mm\n({dfs[idx]:.1f}N)",
                    xy=(xs[idx], dfs[idx]),
                    xytext=(dx_off, dy_off),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    color="#B91C1C",
                    fontsize=8.0,
                    fontweight="bold",
                )
        fig_ax.tight_layout()
        fig_ax.savefig(axial_png, facecolor=pal_a["fig_bg"])
        plt.close(fig_ax)
        extra_plots.append(axial_png)

    return extra_plots


def _generate_drag_reduction_culprits(
    summary: Dict[str, Any],
    *,
    cd_stl: float,
    cd_analytical: Optional[float],
    a_stl_m2: float,
    a_analytical_m2: Optional[float],
    converged: bool,
) -> List[Culprit]:
    """Turn raw OpenFOAM pressure/viscous/component/axial data into concrete CAD design recommendations."""
    culprits: List[Culprit] = []

    mesh_info = summary.get("mesh") or {}
    mesh_problems: List[str] = []
    if "mesh_ok" in mesh_info and not mesh_info.get("mesh_ok", False):
        mesh_problems.append("checkMesh did NOT report 'Mesh OK.'")
    fc_cnt = mesh_info.get("failed_checks")
    if fc_cnt is not None and int(fc_cnt) != 0:
        mesh_problems.append(f"failed_checks={int(fc_cnt)} (must be 0)")
    skew_v = float(mesh_info.get("max_skewness", 0.0))
    if skew_v >= 4.0:
        mesh_problems.append(f"max_skewness={skew_v:.2f} (>= 4.0)")
    no_v = float(mesh_info.get("max_non_ortho", 0.0))
    if no_v >= 70.0:
        mesh_problems.append(f"max_non_ortho={no_v:.1f}° (>= 70.0°)")
    if mesh_problems:
        culprits.append(
            Culprit(
                entity="OpenFOAM_CheckMesh_Quality",
                message=f"OpenFOAM checkMesh quality gate FAILED: {'; '.join(mesh_problems)}!",
                severity=Status.FAIL,
                suggested_fix="Fix sharp/non-manifold CAD slivers or tighten snappyHexMesh surface/layer controls until checkMesh reports 'Mesh OK.' with skewness < 4.0 and non-orthogonality < 70°.",
            )
        )

    if not converged:
        diag = summary.get("convergence_diagnostics") or []
        diag_str = f" [{'; '.join(diag)}]" if diag else ""
        culprits.append(
            Culprit(
                entity="OpenFOAM_Convergence",
                message=(
                    f"RANS convergence guard tripped{diag_str} (drag_osc={summary['drag_oscillation_pct']:.2f}%, "
                    f"residuals={summary.get('residuals', {})}). Treat drag numbers as directional until mesh/iterations are refined."
                ),
                severity=Status.FAIL if mesh_problems else Status.MARGINAL,
                suggested_fix="Re-run with `mesh_level='standard'` or `'fine'`, clean mesh quality, and >= 450 SIMPLE iterations.",
            )
        )

    if summary.get("force_field_scale_warning"):
        culprits.append(
            Culprit(
                entity="OpenFOAM_ForceField_Parity",
                message=str(summary["force_field_scale_warning"]),
                severity=Status.WARN,
                suggested_fix="Inspect OpenFOAM boundary `force` field vs integrated `forces_total` output.",
            )
        )

    p_share = float(summary.get("pressure_drag_share_pct", 0.0))
    if p_share >= 75.0:
        culprits.append(
            Culprit(
                entity="Form_Pressure_Drag",
                message=f"Pressure/wake drag accounts for {p_share:.1f}% of total drag (viscous skin friction is only {100.0 - p_share:.1f}%).",
                severity=Status.WARN if cd_stl > 0.35 else Status.PASS,
                suggested_fix="Prioritize aft boat-tail tapering (<=12-15 deg half-angle), smooth inlet fairing transitions, and closing open blunt steps/cavities rather than sanding surface finish.",
            )
        )

    # Top component drag contributors (when multi-body)
    comps = summary.get("components", [])
    if len(comps) > 1:
        for c in comps[:3]:
            if c["share_pct"] >= 18.0:
                culprits.append(
                    Culprit(
                        entity=c["name"],
                        message=(
                            f"Top drag contributor: {c['drag_total_N']:.2f} N ({c['share_pct']:.1f}% of total drag; "
                            f"{c['pressure_frac_pct']:.0f}% pressure / {100.0 - c['pressure_frac_pct']:.0f}% viscous)."
                        ),
                        severity=Status.WARN if c["share_pct"] >= 28.0 else Status.PASS,
                        contribution_pct=c["share_pct"],
                        suggested_fix=(
                            f"Streamline leading/trailing edges of {c['name']} and close wake steps behind it."
                            if c["pressure_frac_pct"] >= 65.0
                            else f"Reduce wetted surface area or fairing cross-section on {c['name']}."
                        ),
                    )
                )

    # Top axial station hotspot
    bins = summary.get("axial_bins", [])
    if bins:
        peak_bin = max(bins, key=lambda b: b["drag_N"])
        if peak_bin["share_pct"] >= 10.0:
            culprits.append(
                Culprit(
                    entity=f"Axial_Station_X={peak_bin['x_mid_m']*1000:.0f}mm",
                    message=(
                        f"Peak localized axial drag band at X=[{peak_bin['x_start_m']*1000:.0f}, {peak_bin['x_end_m']*1000:.0f}] mm "
                        f"produces {peak_bin['drag_N']:.2f} N ({peak_bin['share_pct']:.1f}% of total hull drag)."
                    ),
                    severity=Status.WARN,
                    location_xyz_mm=[round(peak_bin["x_mid_m"] * 1000.0, 1), 0.0, 0.0],
                    contribution_pct=peak_bin["share_pct"],
                    suggested_fix="Inspect CAD cross-section change, blunt step, shroud lip, or exposed hardware at this X station.",
                )
            )

    # Compare analytical vs RANS Cd*A (true effective drag area!)
    if cd_analytical is not None and a_analytical_m2 is not None:
        cda_cfd = cd_stl * a_stl_m2
        cda_ana = cd_analytical * a_analytical_m2
        ratio = cda_cfd / max(cda_ana, 1e-6)
        if ratio > 1.25:
            culprits.append(
                Culprit(
                    entity="Analytical_CdA_Underestimate",
                    message=(
                        f"RANS effective drag area Cd*A = {cda_cfd*1e4:.1f} cm² (Cd={cd_stl:.3f}, A={a_stl_m2*1e4:.1f} cm²) "
                        f"is {ratio:.2f}x HIGHER than Tier-1 analytical Cd*A = {cda_ana*1e4:.1f} cm²!"
                    ),
                    severity=Status.WARN,
                    suggested_fix=f"Update `fluids.hull_dims_m.frontal_area_m2` ({a_stl_m2:.4f}) & `cd_surge` ({cd_stl:.3f}) in system.yaml, or streamline top culprit parts.",
                )
            )

    return culprits


# ==============================================================================
# 5. Public Python API & Registry Entrypoint
# ==============================================================================

def default_openfoam_n_procs() -> int:
    """Choose default MPI rank count matching physical CPU cores (avoiding SMT oversubscription)."""
    env_val = os.environ.get("VERIMENT_CFD_PROCS", "").strip()
    if env_val.isdigit() and int(env_val) >= 1:
        return int(env_val)
    logical = os.cpu_count() or 8
    return max(2, min(16, logical // 2))


def build_result_scene(
    summary: Dict[str, Any],
    work_out: Path,
    hull_mesh_m: trimesh.Trimesh,
    *,
    name: str,
    speed_mps: float,
    flow_sign_x: int,
    domain_m: Dict[str, Any],
) -> Dict[str, Any]:
    """Map solved surface Cp & streamlines onto the hull as a `veriment.scene3d.v1` scene (mm)."""
    from env_core.live_viewer import build_cfd_scene, interpolate_to_vertices, trace_streamlines

    ext = hull_mesh_m.extents
    span = float(ext.max())
    if len(hull_mesh_m.faces) < 40000:
        area_budget_edge = math.sqrt(max(float(hull_mesh_m.area), 1e-6) / 40000.0)
        eff_max_edge = max(span / 60.0, area_budget_edge, 1e-5)
        verts, faces = trimesh.remesh.subdivide_to_size(
            hull_mesh_m.vertices, hull_mesh_m.faces, max_edge=eff_max_edge, max_iter=4
        )
    else:
        verts, faces = hull_mesh_m.vertices, hull_mesh_m.faces
    with np.load(work_out / "surface_cp.npz") as d:
        cp = interpolate_to_vertices(d["xyz"], d["cp"], verts)
    lines: List[Dict[str, Any]] = []
    vol = work_out / "flow_volume.npz"
    if vol.exists():
        with np.load(vol) as d:
            xyz, u = d["xyz"], d["u"]
        lo, hi = hull_mesh_m.bounds
        x0 = lo[0] - 0.6 * span if flow_sign_x > 0 else hi[0] + 0.6 * span
        pad = 0.1 * span
        gy, gz = np.meshgrid(np.linspace(lo[1] - pad, hi[1] + pad, 6), np.linspace(lo[2] - pad, hi[2] + pad, 7))
        seeds = np.c_[np.full(gy.size, x0), gy.ravel(), gz.ravel()]
        lines = trace_streamlines(xyz, u, seeds, ref_speed=speed_mps, step=0.015 * span, out_scale=1000.0)
    dom = np.array([domain_m["x"], domain_m["y"], domain_m["z"]], dtype=float) * 1000.0
    readout = [
        {"label": "Drag", "value": summary["drag_total_N"], "unit": "N"},
        {"label": "Pressure drag", "value": summary["drag_pressure_N"], "unit": "N"},
        {"label": "Viscous drag", "value": summary["drag_viscous_N"], "unit": "N"},
        {"label": "Drag coefficient", "value": summary["cd_stl"], "unit": ""},
        {"label": "Drag oscillation", "value": summary["drag_oscillation_pct"], "unit": "%", "limit": 8.0, "sense": "max"},
        {"label": "Cells", "value": summary.get("mesh", {}).get("cells", 0), "unit": ""},
        {"label": "Converged", "value": "yes" if summary.get("converged") else "no", "unit": "", "ok": bool(summary.get("converged"))},
    ]
    return build_cfd_scene(
        trimesh.Trimesh(np.asarray(verts) * 1000.0, faces, process=False),
        scene_id=f"cfd_{re.sub(r'[^a-zA-Z0-9]+', '_', name.lower()).strip('_')[:28] or 'part'}",
        title=f"OpenFOAM CFD — {name}",
        part_name=name,
        domain_min=dom[:, 0],
        domain_max=dom[:, 1],
        flow_dir=(float(flow_sign_x), 0.0, 0.0),
        speed_mps=speed_mps,
        cp_vertices=cp,
        streamlines=lines,
        hotspots=[
            {"id": f"hs_{i + 1}", "xyz": [1000.0 * v for v in h["xyz_m"]], "label": f"{h['drag_N']:.2f} N ({h['share_pct']:.0f}%)", "severity": "warn"}
            for i, h in enumerate(summary.get("drag_hotspots", [])[:3])
        ],
        readout=readout,
        method=summary.get("method"),
        hand=summary.get("hand"),
    )


def run_openfoam_cfd(
    components: Dict[str, trimesh.Trimesh],
    out_dir: Path,
    *,
    name: str = "External Hydrodynamics",
    speed_mps: float = 2.0,
    rho: float = 1025.0,
    nu_kinematic: float = 1.05e-6,
    flow_sign_x: int = -1,
    stl_unit: str = "auto",
    mesh_level: str = "fast",
    n_procs: Optional[int] = None,
    end_time: Optional[int] = None,
    analytical_cd: Optional[float] = None,
    analytical_frontal_area_m2: Optional[float] = None,
    timeout: int = 900,
) -> Dict[str, Any]:
    """Run an automated OpenFOAM RANS external drag simulation in Docker and return full diagnostics."""
    n_procs = default_openfoam_n_procs() if n_procs is None else max(1, int(n_procs))
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    probes = probe_backends()
    if not probes["tier2_container"].available:
        raise RuntimeError(f"Tier-2 Docker container not ready: {probes['tier2_container'].detail}")

    with tempfile.TemporaryDirectory(prefix="ag_foam_host_") as tmp_host:
        host_dir = Path(tmp_host)
        case_dir = host_dir / "case"
        tri_dir = case_dir / "constant" / "triSurface"
        patch_stls, combined_m, scale = _prepare_component_stls(components, tri_dir, unit=stl_unit)
        patch_names = list(patch_stls.keys())

        a_frontal_m2 = _compute_projected_frontal_area_m2(combined_m, flow_axis=0, resolution=320)
        a_wetted_m2 = float(combined_m.area)
        bounds_m = np.asarray(combined_m.bounds, dtype=np.float64)

        case_info = _write_openfoam_case(
            case_dir,
            patch_names,
            bounds_m,
            speed_mps=speed_mps,
            rho=rho,
            nu_kinematic=nu_kinematic,
            flow_sign_x=flow_sign_x,
            mesh_level=mesh_level,
            n_procs=n_procs,
            end_time_override=end_time,
        )

        meta = {
            "name": name,
            "speed_mps": speed_mps,
            "rho": rho,
            "nu_kinematic": nu_kinematic,
            "flow_sign_x": flow_sign_x,
            "patch_names": patch_names,
            "bounds_m": case_info["bounds_m"],
            "dims_m": case_info["dims_m"],
            "a_frontal_m2": a_frontal_m2,
            "a_wetted_m2": a_wetted_m2,
            "scale_applied": scale,
        }
        (case_dir / "case_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        (host_dir / "post_process.py").write_text(_CONTAINER_POST_PY, encoding="utf-8")

        # Run inside container native /tmp ext4 filesystem (5-10x faster than NTFS 9p mount!)
        dx_p, dy_p, dz_p = _factor_procs_3d(int(n_procs))
        run_sh = f"""#!/usr/bin/env bash
set -euo pipefail
export OMPI_ALLOW_RUN_AS_ROOT=1
export OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1
export OMP_NUM_THREADS=1
WORK=/tmp/ag_foam_run_$$
rm -rf "$WORK"
mkdir -p "$WORK" /workspace/out
_on_err() {{
  cp "$WORK"/log.checkMesh "$WORK"/log.simpleFoam "$WORK"/log.snappyHexMesh /workspace/out/ 2>/dev/null || true
  last_log="$(ls -t "$WORK"/log.* 2>/dev/null | head -1 || true)"
  if [ -n "$last_log" ] && [ -f "$last_log" ]; then
    tail -n 20 "$last_log" >&2 || true
  fi
}}
trap _on_err ERR
cp -r /workspace/case/* "$WORK"/
cd "$WORK"
MPI=(mpirun --allow-run-as-root --oversubscribe)
if [ -d "${{WM_PROJECT_DIR:-/none}}/lib/dummy" ]; then
  # conda-forge's build: MPICH, with stand-ins for its parallel and splitting libraries that have to be swapped out
  export CONDA_PREFIX="$WM_PROJECT_DIR"; set +u; . "$WM_PROJECT_DIR/etc/conda/activate.d/openfoam_activate.sh"; set -u
  PSTREAM_SO="$(ls "$WM_PROJECT_DIR"/lib/mpich*/libPstream.so | tail -1)"
  MPI=(mpirun -genv LD_PRELOAD "$PSTREAM_SO")
  sed -i 's/^method .*/method simple; simpleCoeffs {{ n ({dx_p} {dy_p} {dz_p}); delta 0.001; }}/' system/decomposeParDict
fi
blockMesh > log.blockMesh 2>&1
surfaceFeatureExtract > log.surfaceFeatureExtract 2>&1
snappyHexMesh -overwrite > log.snappyHexMesh 2>&1
checkMesh > log.checkMesh 2>&1 || true
decomposePar -force > log.decomposePar 2>&1
"${{MPI[@]}}" -np {int(n_procs)} simpleFoam -parallel > log.simpleFoam 2>&1
reconstructPar -latestTime > log.reconstructPar 2>&1
postProcess -func writeCellCentres -latestTime > log.cellCentres 2>&1 || true
python3 /workspace/post_process.py "$WORK" /workspace/out
cp log.checkMesh log.simpleFoam log.snappyHexMesh /workspace/out/ 2>/dev/null || true
rm -rf "$WORK"
"""
        (host_dir / "run_foam.sh").write_text(run_sh, encoding="utf-8", newline="\n")

        from env_core import compute

        asked = compute.before("cfd", compute.CFD_CELLS.get(str(mesh_level).lower(), compute.CFD_CELLS["fast"]), steps=int(end_time or _mesh_preset(mesh_level)["end_time"]))
        t_run = time.perf_counter()
        proc = run_in_docker(
            "bash /workspace/run_foam.sh",
            host_dir,
            image="ag-env-tier2:latest",
            timeout=timeout,
            container_name=f"veriment_foam_{os.getpid()}",
        )
        work_out = host_dir / "out"
        # Persist diagnostic logs into out_dir BEFORE TemporaryDirectory is deleted!
        for log_name in ("log.checkMesh", "log.simpleFoam", "log.snappyHexMesh"):
            src_log = work_out / log_name
            if src_log.exists():
                shutil.copy2(src_log, out_dir / log_name)
        if proc.returncode != 0:
            err_tail = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-2500:]
            raise RuntimeError(f"OpenFOAM container run failed (RC={proc.returncode}):\n{err_tail}")

        summary = json.loads((work_out / "foam_summary.json").read_text(encoding="utf-8"))
        compute.after(asked, float((summary.get("mesh") or {}).get("cells") or 0), time.perf_counter() - t_run)
        if (out_dir / "log.checkMesh").exists():
            summary["checkmesh_log_path"] = str(out_dir / "log.checkMesh")
        if (out_dir / "log.simpleFoam").exists():
            summary["simplefoam_log_path"] = str(out_dir / "log.simpleFoam")
        summary["ran_on"] = getattr(proc, "ran_on", "")
        summary["bounds_m"] = case_info["bounds_m"]
        summary["dims_m"] = case_info["dims_m"]
        summary["speed_mps"] = speed_mps
        summary["rho_kg_m3"] = rho
        summary["frontal_area_stl_m2"] = round(a_frontal_m2, 6)
        summary["wetted_area_stl_m2"] = round(a_wetted_m2, 6)

        q_dyn = 0.5 * rho * speed_mps * speed_mps
        cd_stl = summary["drag_total_N"] / max(q_dyn * a_frontal_m2, 1e-6)
        cd_p = summary["drag_pressure_N"] / max(q_dyn * a_frontal_m2, 1e-6)
        cd_v = summary["drag_viscous_N"] / max(q_dyn * a_frontal_m2, 1e-6)
        cda_m2 = summary["drag_total_N"] / max(q_dyn, 1e-6)
        dq_surge = summary["drag_total_N"] / max(speed_mps * speed_mps, 1e-6)

        summary["cd_stl"] = round(cd_stl, 4)
        summary["cd_pressure"] = round(cd_p, 4)
        summary["cd_viscous"] = round(cd_v, 4)
        summary["cda_m2"] = round(cda_m2, 6)
        summary["quad_drag_surge_kg_m"] = round(dq_surge, 4)
        summary["reynolds_number"] = round((speed_mps * case_info["dims_m"][0]) / nu_kinematic, 0)
        summary["elapsed_s"] = round(time.perf_counter() - t0, 2)
        summary["mesh_level"] = mesh_level
        summary["n_procs"] = n_procs

        if analytical_frontal_area_m2:
            summary["cd_ref_analytical_area"] = round(
                summary["drag_total_N"] / max(q_dyn * analytical_frontal_area_m2, 1e-6), 4
            )

        # Strict convergence & checkMesh quality sanity check
        res = summary.get("residuals", {})
        res_p = float(res.get("p", 1.0))
        res_u = max(float(res.get("Ux", 1.0)), float(res.get("Uy", 0.0)), float(res.get("Uz", 0.0)))
        osc = float(summary.get("drag_oscillation_pct", 100.0))
        mesh_info = summary.get("mesh", {}) or {}
        cells = int(mesh_info.get("cells", 0))
        mesh_ok = bool(mesh_info.get("mesh_ok", False))
        failed_checks = int(mesh_info.get("failed_checks", 0 if mesh_ok else -1))
        max_skew = float(mesh_info.get("max_skewness", 0.0))
        max_non_ortho = float(mesh_info.get("max_non_ortho", 0.0))

        conv_diags: List[str] = []
        if not mesh_ok:
            conv_diags.append("checkMesh did not report Mesh OK.")
        if failed_checks != 0:
            conv_diags.append(f"checkMesh failed_checks={failed_checks}")
        if max_skew >= 4.0:
            conv_diags.append(f"max_skewness={max_skew:.2f} >= 4.0")
        if max_non_ortho >= 70.0:
            conv_diags.append(f"max_non_ortho={max_non_ortho:.1f} >= 70.0")
        if cells <= 1000:
            conv_diags.append(f"cells={cells} <= 1000")
        if osc > 8.0:
            conv_diags.append(f"drag_osc={osc:.2f}% > 8.0%")
        if res_p > 0.05:
            conv_diags.append(f"res_p={res_p:.3e} > 0.05")
        if res_u > 0.02:
            conv_diags.append(f"res_u={res_u:.3e} > 0.02")
        if summary["drag_total_N"] <= 0:
            conv_diags.append(f"drag_total_N={summary['drag_total_N']} <= 0")

        mesh_quality_ok = mesh_ok and (failed_checks == 0) and (max_skew < 4.0) and (max_non_ortho < 70.0)
        converged = mesh_quality_ok and (len(conv_diags) == 0)
        summary["mesh_quality_ok"] = bool(mesh_quality_ok)
        summary["converged"] = bool(converged)
        summary["convergence_diagnostics"] = conv_diags

        plot_path = out_dir / "openfoam_cfd_drag.png"
        extra_plots = _render_cfd_diagnostics_plot(
            summary,
            work_out,
            plot_path,
            title=f"OpenFOAM RANS (k-ω SST) — {name}",
            speed_mps=speed_mps,
            a_frontal_m2=a_frontal_m2,
            rho=rho,
            flow_sign_x=flow_sign_x,
            hull_mesh_m=combined_m,
        )
        summary["plot_path"] = str(plot_path)
        summary["extra_plot_paths"] = [str(p) for p in extra_plots]

        pre = _mesh_preset(mesh_level)
        summary["method"] = {
            "solver": "OpenFOAM, simpleFoam",
            "analysis": "Steady flow (RANS), k-omega SST turbulence",
            "mesh": f"{cells:,} cells from snappyHexMesh, {pre['bg_cells_per_L']} per body length, split {pre['surf_min']} to {pre['surf_max']} times at the surface, " + (f"{pre['n_layers']} wall layers" if pre["add_layers"] else "no wall layers"),
            "loads": f"{speed_mps:g} m/s, density {rho:g} kg/m³",
            "held": "Far walls slip, body does not",
            "assumes": "Smooth, rigid body. No gusts or unsteady wake",
            "accuracy": ("Settled: " if converged else "Not settled: ") + f"drag still moves {osc:.1f}%. One mesh, not checked in a tunnel",
        }
        if summary["reynolds_number"] < 5e5:
            summary["method"]["accuracy"] += f". Treats the flow at the skin as turbulent. At this size and speed (Reynolds {summary['reynolds_number']:,.0f}) it may not be, and a smooth round shape can then drag several times more"
        plate = 1.17 * q_dyn * a_frontal_m2
        summary["hand"] = [{"what": "Drag, upper guide", "by_hand": round(plate, 3), "solved": summary["drag_total_N"], "unit": "N", "how": "½ ρ V² A × 1.17, a flat plate with the same outline", "note": "A shaped body should come out below this"}]
        if analytical_cd:
            area = analytical_frontal_area_m2 or a_frontal_m2
            summary["hand"].insert(0, {"what": "Drag", "by_hand": round(analytical_cd * q_dyn * area, 3), "solved": summary["drag_total_N"], "unit": "N", "how": f"½ ρ V² A × {analytical_cd:g}, the design's own drag coefficient"})

        # Solid 3D result view. The drag numbers above stand on their own, so a failure here is reported, not fatal.
        try:
            scene = build_result_scene(
                summary, work_out, combined_m, name=name, speed_mps=speed_mps, flow_sign_x=flow_sign_x, domain_m=case_info["domain_m"]
            )
            scene_path = out_dir / "openfoam_cfd_scene3d.json"
            scene_path.write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
            summary["scene3d_path"] = str(scene_path)
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                from env_core.live_viewer import LiveSessionHub

                LiveSessionHub().publish_scene3d(
                    scene["scene_id"], f"CFD · {name}", scene, badge="Converged" if converged else "Not converged", status="ready"
                )
        except Exception as exc:  # noqa: BLE001
            summary["scene3d_error"] = f"{type(exc).__name__}: {exc}"

        report_path = out_dir / "openfoam_drag_report.json"
        summary["report_path"] = str(report_path)
        report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary


def _load_design_cfd_components(design: DesignIR, cfd_cfg: Dict[str, Any], out_dir: Path) -> Dict[str, trimesh.Trimesh]:
    """Resolve hull STL components from `fluids.cfd` config (explicit STLs or SolidCraft body export)."""
    components: Dict[str, trimesh.Trimesh] = {}

    # Option 1: explicit dict of named component STLs `{ForeBlend: "path/to/fore.stl", ...}`
    if "component_stls" in cfd_cfg:
        for cname, rel_p in cfd_cfg["component_stls"].items():
            p = design.resolve_path(rel_p)
            m = trimesh.load(p, force="mesh")
            if isinstance(m, trimesh.Scene):
                m = trimesh.util.concatenate(list(m.geometry.values()))
            components[str(cname)] = m
        return components

    # Option 2: single outer hull STL
    if "hull_stl" in cfd_cfg:
        p = design.resolve_path(cfd_cfg["hull_stl"])
        m = trimesh.load(p, force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        components["Hull"] = m
        return components

    # Option 3: auto-export named body groups directly from SolidCraft assembly `.sc` via shared STL cache!
    sc_rel = cfd_cfg.get("assembly_sc") or (design.mechanical or {}).get("assembly_sc")
    body_groups = cfd_cfg.get("body_groups")  # dict[group_name -> list[body_names]]
    body_names = cfd_cfg.get("bodies")        # list[body_names]
    if sc_rel and (body_groups or body_names):
        from env_core.stl_cache import load_cached_sc_meshes

        sc_path = design.resolve_path(sc_rel)
        cache_dir = design.project_root / ".stl_cache"
        qual = cfd_cfg.get("stl_quality", "standard")
        if body_groups:
            all_bodies = [b for blist in body_groups.values() for b in blist]
            raw_map = load_cached_sc_meshes(sc_path, all_bodies, cache_dir, quality=qual)
            for gname, blist in body_groups.items():
                parts = [raw_map[b] for b in blist if b in raw_map]
                if parts:
                    components[str(gname)] = trimesh.util.concatenate(parts) if len(parts) > 1 else parts[0]
        elif body_names:
            raw_map = load_cached_sc_meshes(sc_path, body_names, cache_dir, quality=qual)
            components.update(raw_map)
        return components

    return components


def build_cfd_grade_card(design: DesignIR, summary: Dict[str, Any]) -> GradeCard:
    """Convert an OpenFOAM RANS summary dict into a standardized `GradeCard` with top-speed impact."""
    dims = (design.fluids or {}).get("hull_dims_m", {})
    cd_ana = float(dims["cd_surge"]) if "cd_surge" in dims else None
    a_ana = float(dims["frontal_area_m2"]) if "frontal_area_m2" in dims else None

    cd_stl = float(summary["cd_stl"])
    a_stl = float(summary["frontal_area_stl_m2"])
    converged = bool(summary["converged"])

    culprits = _generate_drag_reduction_culprits(
        summary,
        cd_stl=cd_stl,
        cd_analytical=cd_ana,
        a_stl_m2=a_stl,
        a_analytical_m2=a_ana,
        converged=converged,
    )

    # Deterministically load project hydrodynamics plugin (do not rely on sys.modules import order!)
    v_cfd_bare = None
    v_cfd_teth = None
    req_cruise = float(design.requirements.get("min_cruise_speed_mps", 1.5))
    if design.fluids:
        import sys as _sys

        if design.solver_plugins:
            try:
                REGISTRY.load_project_plugins(design)
            except Exception:
                pass
        hyd_mod = next(
            (
                m for m in list(_sys.modules.values())
                if m is not None
                and hasattr(m, "build_dynamics_model")
                and hasattr(m, "compute_effective_thrust_and_power")
                and hasattr(m, "load_project_force_plugins")
            ),
            None,
        )
        if hyd_mod is not None and design.fluids.get("thrusters"):
            dyn = hyd_mod.build_dynamics_model(design)
            plugins = hyd_mod.load_project_force_plugins(design)
            dq_cfd = float(summary["quad_drag_surge_kg_m"])
            dq_ext = sum(float(p.surge_drag_quad_coeff()) for p in plugins if hasattr(p, "surge_drag_quad_coeff"))
            dl_x = 0.08 * dq_cfd
            v_grid = np.linspace(0.05, 12.0, 480)
            t_avail = np.array([hyd_mod.compute_effective_thrust_and_power(dyn, float(v), 1.0)["thrust_N"] for v in v_grid])
            v_cfd_bare = float(v_grid[int(np.argmin(np.abs(t_avail - (dq_cfd * v_grid**2 + dl_x * v_grid))))])
            v_cfd_teth = float(v_grid[int(np.argmin(np.abs(t_avail - ((dq_cfd + dq_ext) * v_grid**2 + dl_x * v_grid))))])
            summary["revised_v_max_bare_mps"] = round(v_cfd_bare, 2)
            summary["revised_v_max_tethered_mps"] = round(v_cfd_teth, 2)
            if v_cfd_teth < req_cruise:
                culprits.append(
                    Culprit(
                        entity="CFD_Top_Speed_Deficit",
                        message=(
                            f"CFD-revised tethered top speed ({v_cfd_teth:.2f} m/s; bare {v_cfd_bare:.2f} m/s) "
                            f"falls below required cruise speed ({req_cruise:.2f} m/s)!"
                        ),
                        severity=Status.FAIL,
                        suggested_fix="Reduce hull frontal area / form drag (streamline top drag culprit parts) or increase propulsion thrust.",
                    )
                )

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_marg = any(c.severity == Status.MARGINAL for c in culprits)
    has_warn = any(c.severity == Status.WARN for c in culprits)
    status = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else (Status.WARN if has_warn else Status.PASS))

    metrics = [
        Metric("RANS Total Drag Force", summary["drag_total_N"], "N", f"@ {summary['speed_mps']:.2f} m/s", status=Status.PASS if converged else Status.MARGINAL),
        Metric("RANS Drag Coeff Cd (STL Area)", cd_stl, "", f"A={a_stl*1e4:.1f} cm²", status=Status.PASS if cd_stl <= 0.50 else Status.WARN),
        Metric("Effective Drag Area Cd·A", round(summary["cda_m2"] * 1e4, 1), "cm²", f"vs ana {cd_ana*a_ana*1e4:.1f} cm²" if (cd_ana and a_ana) else ""),
        Metric("Pressure vs Viscous Share", f"{summary['pressure_drag_share_pct']:.0f}% / {summary['viscous_drag_share_pct']:.0f}%", "", "Form / Friction"),
        Metric("Mesh Cells / Drag Osc", f"{summary['mesh'].get('cells', 0):,} / {summary['drag_oscillation_pct']:.2f}%", "", "<= 8.0% osc", status=Status.PASS if converged else Status.MARGINAL),
    ]
    if v_cfd_teth is not None:
        metrics.append(
            Metric(
                "CFD-Revised Top Speed (Teth / Bare)",
                f"{v_cfd_teth:.2f} / {v_cfd_bare:.2f}",
                "m/s",
                f">= {req_cruise:.1f} m/s",
                round((v_cfd_teth - req_cruise) / max(req_cruise, 0.5), 2),
                Status.PASS if v_cfd_teth >= req_cruise else Status.FAIL,
            )
        )

    top_comp = summary["components"][0] if summary.get("components") else None
    comp_note = f" Top drag part: {top_comp['name']} ({top_comp['share_pct']:.0f}%)." if top_comp and len(summary["components"]) > 1 else ""
    spd_note = f" Revised top speed: {v_cfd_teth:.2f} m/s tethered ({v_cfd_bare:.2f} m/s bare)." if v_cfd_teth is not None else ""

    return GradeCard(
        check_id="rov.cfd_rans_drag",
        title="High-Fidelity OpenFOAM RANS Drag & Wake Diagnostics",
        discipline="fluids",
        tier=Tier.T2_HEAVY_SIM,
        status=status,
        summary=(
            f"OpenFOAM k-ω SST ({summary['mesh'].get('cells', 0):,} cells @ {summary['speed_mps']:.2f} m/s): "
            f"Fd={summary['drag_total_N']:.1f} N (Cd={cd_stl:.3f}, Cd·A={summary['cda_m2']*1e4:.1f} cm², "
            f"{summary['pressure_drag_share_pct']:.0f}% form / {summary['viscous_drag_share_pct']:.0f}% viscous).{comp_note}{spd_note}"
        ),
        solver="env.openfoam_drag (OpenFOAM v2606)",
        backend="docker:ag-env-tier2" + (f" on {summary['ran_on']}" if summary.get("ran_on") else ""),
        margin=round((0.55 - cd_stl) / 0.55, 2) if converged else -0.25,
        confidence_note=f"Parallel steady RANS k-ω SST ({summary['mesh_level']} mesh, {summary['n_procs']} MPI cores, Re={summary['reynolds_number']:.2e}).",
        elapsed_s=float(summary.get("elapsed_s", 0.0)),
        metrics=metrics,
        culprits=culprits,
        artifacts=[
            a for a in [
                ArtifactRef("OpenFOAM Drag Breakdown / Convergence", summary.get("plot_path", ""), "image") if summary.get("plot_path") else None,
                *[ArtifactRef(f"OpenFOAM CFD Chart ({Path(ep).stem})", ep, "image") for ep in (summary.get("extra_plot_paths") or []) if ep],
                ArtifactRef("OpenFOAM Drag Diagnostics JSON", summary.get("report_path", ""), "json") if summary.get("report_path") else None,
            ] if a is not None
        ],
        raw=summary,
    )


def _check_cached_cfd_freshness(design: DesignIR, cfd_cfg: Dict[str, Any], cached_report: Path) -> Optional[Culprit]:
    """Return a FAIL Culprit if CAD or system.yaml is newer than cached OpenFOAM report."""
    mech = design.mechanical or {}
    sources: List[Path] = []
    if design.manifest_path.exists():
        sources.append(design.manifest_path)
    for raw_rel in (cfd_cfg.get("hull_stl"), cfd_cfg.get("assembly_sc"), mech.get("assembly_sc")):
        if raw_rel:
            p = design.resolve_path(raw_rel)
            if p.exists():
                sources.append(p)
    if isinstance(cfd_cfg.get("component_stls"), dict):
        for rel_p in cfd_cfg["component_stls"].values():
            p = design.resolve_path(rel_p)
            if p.exists():
                sources.append(p)
    rep_mt = cached_report.stat().st_mtime
    for src in sources:
        lag = src.stat().st_mtime - rep_mt
        if lag > 90.0:
            return Culprit(
                entity=f"StaleCFDReport:{cached_report.name}",
                message=f"Cached OpenFOAM report `{cached_report.name}` is older than `{src.name}` by {lag / 60.0:.1f} min — re-run CFD!",
                severity=Status.FAIL,
                suggested_fix="Re-run OpenFOAM CFD (`env-cfd`) after editing CAD or system.yaml.",
            )
    return None


@REGISTRY.register(
    solver_id="openfoam_drag",
    check_ids=["rov.cfd_rans_drag", "fluids.cfd_rans_drag"],
    tier=Tier.T2_HEAVY_SIM,
    requires_backend="tier2_container",
    description="Parallel OpenFOAM k-omega SST RANS drag, pressure/viscous split, per-component breakdown & wake diagnostics.",
)
def run_openfoam_drag_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    fl = design.fluids or {}
    cfd_cfg = fl.get("cfd", {})
    cached_report = out_dir / "openfoam_drag_report.json"

    # If user didn't enable live CFD in system.yaml, ingest a fresh pre-computed report if present
    if not cfd_cfg.get("enabled", False):
        if cached_report.exists():
            try:
                summary = json.loads(cached_report.read_text(encoding="utf-8"))
                if not isinstance(summary, dict):
                    raise ValueError(f"Expected JSON object in `{cached_report.name}`, got {type(summary).__name__}")
                summary.setdefault("report_path", str(cached_report))
                if not summary.get("plot_path") and (out_dir / "openfoam_cfd_drag.png").exists():
                    summary["plot_path"] = str(out_dir / "openfoam_cfd_drag.png")
                card = build_cfd_grade_card(design, summary)
                stale_culp = _check_cached_cfd_freshness(design, cfd_cfg, cached_report)
                if stale_culp is not None:
                    card.culprits.append(stale_culp)
                    card.status = Status.FAIL
                return [card]
            except Exception as exc:
                return [
                    GradeCard(
                        check_id="rov.cfd_rans_drag",
                        title="High-Fidelity OpenFOAM RANS Drag & Wake Diagnostics",
                        discipline="fluids",
                        tier=Tier.T2_HEAVY_SIM,
                        status=Status.FAIL,
                        summary=f"Corrupt cached OpenFOAM report `{cached_report.name}`: {type(exc).__name__}: {exc}",
                        solver="env.openfoam_drag",
                        margin=-1.0,
                        culprits=[
                            Culprit(
                                entity=f"CorruptCFDReport:{cached_report.name}",
                                message=f"Failed to parse `{cached_report.name}`: {type(exc).__name__}: {exc}",
                                severity=Status.FAIL,
                                suggested_fix="Delete corrupt report and re-run OpenFOAM CFD.",
                            )
                        ],
                    )
                ]
        return []

    probes = probe_backends()
    if not probes["tier2_container"].available:
        return [
            GradeCard(
                check_id="rov.cfd_rans_drag",
                title="High-Fidelity OpenFOAM RANS Drag & Wake Diagnostics",
                discipline="fluids",
                tier=Tier.T2_HEAVY_SIM,
                status=Status.SKIPPED,
                summary=f"Skipped: {probes['tier2_container'].detail}",
                solver="env.openfoam_drag",
                backend="docker:ag-env-tier2",
            )
        ]

    components = _load_design_cfd_components(design, cfd_cfg, out_dir)
    if not components:
        return [
            GradeCard(
                check_id="rov.cfd_rans_drag",
                title="High-Fidelity OpenFOAM RANS Drag & Wake Diagnostics",
                discipline="fluids",
                tier=Tier.T2_HEAVY_SIM,
                status=Status.SKIPPED,
                summary="No hull_stl, component_stls, or body_groups configured under `fluids.cfd`.",
                solver="env.openfoam_drag",
                backend="docker:ag-env-tier2",
            )
        ]

    dims = fl.get("hull_dims_m", {})
    is_subsea = (design.domain == "rov") or ("water_density_kg_m3" in fl)
    default_rho = float(fl.get("water_density_kg_m3", 1025.0)) if is_subsea else float(fl.get("air_density_kg_m3", 1.225))
    default_nu = 1.05e-6 if is_subsea else 1.5e-5
    rho = float(cfd_cfg.get("rho_kg_m3", fl.get("fluid_density_kg_m3", default_rho)))
    nu_kin = float(cfd_cfg.get("nu_kinematic", fl.get("nu_kinematic", default_nu)))

    summary = run_openfoam_cfd(
        components,
        out_dir,
        name=design.name,
        speed_mps=float(cfd_cfg.get("speed_mps", design.requirements.get("min_cruise_speed_mps", 2.0))),
        rho=rho,
        nu_kinematic=nu_kin,
        flow_sign_x=int(cfd_cfg.get("flow_sign_x", -1)),
        stl_unit=str(cfd_cfg.get("stl_unit", "auto")),
        mesh_level=str(cfd_cfg.get("mesh_level", "fast")),
        n_procs=int(cfd_cfg["n_procs"]) if "n_procs" in cfd_cfg else None,
        end_time=int(cfd_cfg["end_time"]) if "end_time" in cfd_cfg else None,
        analytical_cd=float(dims["cd_surge"]) if "cd_surge" in dims else None,
        analytical_frontal_area_m2=float(dims["frontal_area_m2"]) if "frontal_area_m2" in dims else None,
    )
    return [build_cfd_grade_card(design, summary)]
