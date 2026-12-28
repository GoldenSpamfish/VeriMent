"""Automated Structural Connectivity, Fastener Engagement & 6-DOF Retention Auditor (`antigravity_cad.retention_audit`).

Answers the fundamental mechanical question that interference checks, DFM linters, and
disassembly/assembleability planners CANNOT answer on their own:
    "Once this design is built, will EVERY part actually STAY ATTACHED to ground under load?"

How it works (100% grounded in exact world-frame B-Rep geometry from `model.faces` — never trusts comments):
  1. Extracts exact world cylindrical faces (axis, origin, radius, axial span) for every body in a `.sc` assembly.
  2. Automatically identifies physical fastener bodies (`Screw_*`, `Bolt_*`, `Pin_*`) and heat-set inserts (`Insert_*`),
     measuring each screw's true 3D shank axis, shank radius, head radius, and axial reach `[t0, t1]`.
  3. Geometrically verifies which structural bodies each screw physically penetrates through coaxial cylindrical bores
     (clearance hole, tapped bore, or coaxial brass heat-set insert bore):
       - Flags `ORPHAN_FASTENER` if a screw engages < 2 distinct structural bodies.
       - Flags `ORPHAN_INSERT` if a heat-set insert has no coaxial host bore.
       - Flags `INSUFFICIENT_ENGAGEMENT` if thread/shank overlap into the receiving body is < min_engage_mm.
  4. Builds the global assembly retention graph combining:
       - Geometrically verified `BOLTED` edges (each carrying bolt origin, unit axis, diameter, and engagement depths),
       - Optional explicitly declared non-bolt physical joints (factory O-ring flanges, threaded COTS penetrators,
         Velcro battery straps, bonded lenses) via `--config` JSON — ZERO silent/implicit assumptions!
  5. Runs Global Connectivity & 6-DOF Rigidity Checks from `GROUND`:
       - `DETACHED_ISLAND` (CRITICAL): any structural body or sub-assembly with NO mechanical load path back to ground.
       - `SINGLE_BOLT_SPIN_DOF` (FAIL): any body held to the rest of the structure solely by 1 bolt (or strictly
         collinear bolts along a single axis) with no secondary bolt, keyway, or dual-face capture to resist spin.
       - Prints a crisp ASCII Load-Path Tree from GROUND + detailed defect list + optional JSON report.

CLI Usage:
    python -m antigravity_cad.retention_audit path/to/asm.sc --config retention_config.json [--out report.json]

Exit code: 0 if PASS (0 CRITICAL and 0 FAIL), 1 otherwise.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import trimesh

from . import sc_client as SC

Vec3 = Tuple[float, float, float]


def _vsub(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vdot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vcross(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vlen(a: Sequence[float]) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _vnorm(a: Sequence[float]) -> Vec3:
    n = _vlen(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-12 else (0.0, 0.0, 0.0)


def _line_point_dist(p: Vec3, line_o: Vec3, line_u: Vec3) -> float:
    d = _vsub(p, line_o)
    proj = _vdot(d, line_u)
    perp = (d[0] - proj * line_u[0], d[1] - proj * line_u[1], d[2] - proj * line_u[2])
    return _vlen(perp)


def _canonical_axis(u: Vec3) -> Vec3:
    u = _vnorm(u)
    for c in u:
        if abs(c) > 1e-6:
            return u if c > 0 else (-u[0], -u[1], -u[2])
    return u


def _resolve_captive_drive_pins(cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Collect explicitly declared captive pre-installed shear/drive pins from config.

    Supports both:
      1. `captive_drive_pins`: list of pin body names OR dicts
         `{"pin": "Pin_...", "shaft": "Shaft_...", "hub": "Hub_...", "assembly_axis": "+X"}`
      2. `declared_joints` entries with mechanism in `{"captive_shear_pin_and_nut", "captive_drive_pin"}`
         referencing `pin_body` / `pin_bodies` / `drive_pins` / `locating_pins` / `clamp_fasteners`.
    """
    specs: Dict[str, Dict[str, Any]] = {}
    for entry in (cfg.get("captive_drive_pins") or []):
        if isinstance(entry, str) and entry.strip():
            specs[entry.strip()] = {"pin": entry.strip()}
        elif isinstance(entry, dict):
            pn = str(entry.get("pin") or entry.get("pin_body") or entry.get("body") or "").strip()
            if pn:
                specs[pn] = dict(entry, pin=pn)
    for dj in (cfg.get("declared_joints") or []):
        if not isinstance(dj, dict):
            continue
        mech = str(dj.get("mechanism", "")).strip().lower()
        if mech not in {"captive_shear_pin_and_nut", "captive_drive_pin"}:
            continue
        pins: List[str] = []
        if dj.get("pin_body"):
            pins.append(str(dj["pin_body"]).strip())
        for k in ("pin_bodies", "drive_pins", "locating_pins", "clamp_fasteners"):
            for x in (dj.get(k) or []):
                if str(x).strip():
                    pins.append(str(x).strip())
        for pn in pins:
            specs.setdefault(pn, {
                "pin": pn,
                "shaft": str(dj.get("a", "")).strip() or None,
                "hub": str(dj.get("b", "")).strip() or None,
                "assembly_axis": dj.get("assembly_axis"),
                "nut_body": dj.get("nut_body") or dj.get("retainer_body"),
            })
    return specs


def _match_captive_pin_spec(body_name: str, captive_map: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if body_name in captive_map:
        return captive_map[body_name]
    # Support instanced SolidCraft bodies like `Pin_PropDrive (Asm_Quad:2)` matching base `Pin_PropDrive`
    base = body_name.split(" (", 1)[0].strip()
    if base in captive_map:
        return captive_map[base]
    return None


def _parse_axis_vec(axis_spec: Any) -> List[Tuple[str, np.ndarray]]:
    table = {
        "+X": np.array([1.0, 0.0, 0.0]), "-X": np.array([-1.0, 0.0, 0.0]),
        "+Y": np.array([0.0, 1.0, 0.0]), "-Y": np.array([0.0, -1.0, 0.0]),
        "+Z": np.array([0.0, 0.0, 1.0]), "-Z": np.array([0.0, 0.0, -1.0]),
    }
    if axis_spec is None:
        return list(table.items())
    if isinstance(axis_spec, str):
        s = axis_spec.strip().upper()
        if s in table:
            return [(s, table[s])]
        if s in {"X", "Y", "Z"}:
            return [(f"+{s}", table[f"+{s}"]), (f"-{s}", table[f"-{s}"])]
    if isinstance(axis_spec, (list, tuple)) and len(axis_spec) == 3:
        v = np.asarray(axis_spec, dtype=float)
        n = float(np.linalg.norm(v))
        if n > 1e-9:
            return [(f"({v[0]:.2f},{v[1]:.2f},{v[2]:.2f})", v / n)]
    return list(table.items())


def check_captive_pin_mesh_assembly(
    pin_mesh: trimesh.Trimesh,
    shaft_mesh: trimesh.Trimesh,
    hub_mesh: trimesh.Trimesh,
    *,
    pin_axis: Optional[Sequence[float]] = None,
    assembly_axis: Any = None,
    max_engage_gap_mm: float = 1.0,
) -> Dict[str, Any]:
    """Verify a captive pre-installed cross-drive shear pin in 3D:
      (1) Pin physically engages BOTH shaft and hub (surface distance <= max_engage_gap_mm OR containment),
      (2) Hub has an unobstructed axial slide-off direction orthogonal to the pin axis (cradle slot open on >= 1 side).
    """
    from scipy.spatial import cKDTree

    # Determine pin principal axis via PCA if not provided
    verts = np.asarray(pin_mesh.vertices, dtype=np.float64)
    center = verts.mean(axis=0)
    if pin_axis is not None and np.linalg.norm(pin_axis) > 1e-9:
        u_pin = np.asarray(pin_axis, dtype=np.float64)
        u_pin = u_pin / np.linalg.norm(u_pin)
    else:
        _, _, vt = np.linalg.svd(verts - center, full_matrices=False)
        u_pin = vt[0] / max(float(np.linalg.norm(vt[0])), 1e-12)

    # Sample surface points deterministically
    rng_pts_pin, _ = trimesh.sample.sample_surface(pin_mesh, min(600, max(120, len(pin_mesh.faces) * 4)), seed=42)
    rng_pts_shaft, _ = trimesh.sample.sample_surface(shaft_mesh, min(1500, max(200, len(shaft_mesh.faces) * 3)), seed=43)
    rng_pts_hub, _ = trimesh.sample.sample_surface(hub_mesh, min(1500, max(200, len(hub_mesh.faces) * 3)), seed=44)

    def _tris_pack(m: trimesh.Trimesh) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        v0 = np.asarray(m.triangles[:, 0, :], dtype=np.float64)
        return v0, np.asarray(m.triangles[:, 1, :], dtype=np.float64) - v0, np.asarray(m.triangles[:, 2, :], dtype=np.float64) - v0

    def _ray_hits(orig: np.ndarray, d: np.ndarray, pack: Tuple[np.ndarray, np.ndarray, np.ndarray], t_min: float = 0.0) -> np.ndarray:
        v0, e1, e2 = pack
        pvec = np.cross(np.broadcast_to(d, e2.shape), e2)
        det = np.einsum("ij,ij->i", e1, pvec)
        mask = np.abs(det) > 1e-9
        inv_det = np.zeros_like(det)
        inv_det[mask] = 1.0 / det[mask]
        tvec = orig - v0
        uu = np.einsum("ij,ij->i", tvec, pvec) * inv_det
        mask &= (uu >= -1e-6) & (uu <= 1.0 + 1e-6)
        qvec = np.cross(tvec, e1)
        vv = np.einsum("ij,ij->i", np.broadcast_to(d, qvec.shape), qvec) * inv_det
        mask &= (vv >= -1e-6) & (uu + vv <= 1.0 + 1e-6)
        t = np.einsum("ij,ij->i", e2, qvec) * inv_det
        mask &= (t > t_min)
        return t[mask]

    def _engages(target_pts: np.ndarray, target_mesh: trimesh.Trimesh) -> Tuple[bool, float]:
        tree = cKDTree(target_pts)
        dists, _ = tree.query(rng_pts_pin, k=1)
        min_d = float(np.min(dists))
        if min_d <= max_engage_gap_mm:
            return True, min_d
        # Also detect pin passing directly through a solid (undrilled) Ref_* shaft via odd-parity ray test
        pack = _tris_pack(target_mesh)
        ray_d = np.array([0.37139, 0.74278, 0.55709], dtype=np.float64)
        ray_d /= np.linalg.norm(ray_d)
        for p in rng_pts_pin[::25]:
            hits = _ray_hits(p, ray_d, pack, t_min=1e-4)
            if len(hits) % 2 == 1:
                return True, 0.0
        return False, min_d

    eng_shaft, d_shaft = _engages(rng_pts_shaft, shaft_mesh)
    eng_hub, d_hub = _engages(rng_pts_hub, hub_mesh)

    # Axial hub slide-off clearance check:
    # Select outer protruding ear segments of pin (|s| >= 0.50 * half_span along u_pin) that engage the hub cradle
    s_proj = (rng_pts_pin - center) @ u_pin
    half_span = max(float(np.max(np.abs(s_proj))), 1e-3)
    ear_pts = rng_pts_pin[np.abs(s_proj) >= 0.50 * half_span]
    if len(ear_pts) < 12:
        ear_pts = rng_pts_pin
    # Subsample up to 48 ear points evenly for fast vectorized raycast
    step = max(1, len(ear_pts) // 48)
    ear_sub = ear_pts[::step]

    hub_pack = _tris_pack(hub_mesh)
    # Also compute pin radius estimate so rays start cleanly past immediate contact wall
    rad_est = float(np.percentile(np.linalg.norm((rng_pts_pin - center) - np.outer(s_proj, u_pin), axis=1), 90))
    t_clear_min = max(0.6, rad_est * 0.75)

    candidates = [
        (lbl, vec) for lbl, vec in _parse_axis_vec(assembly_axis)
        if abs(float(np.dot(vec, u_pin))) < 0.35
    ]
    clear_dirs: List[str] = []
    blocked_dirs: Dict[str, float] = {}
    for lbl, d_off in candidates:
        # Hub sliding OFF in direction +d_off hits pin iff hub material lies along -d_off from pin ears!
        ray_dir = -d_off
        blocked = 0
        for pt in ear_sub:
            hits = _ray_hits(pt, ray_dir, hub_pack, t_min=t_clear_min)
            if len(hits) > 0:
                blocked += 1
        hit_frac = blocked / max(len(ear_sub), 1)
        if hit_frac <= 0.15:
            clear_dirs.append(lbl)
        else:
            blocked_dirs[lbl] = round(hit_frac, 2)

    return {
        "engaged_shaft": eng_shaft,
        "engaged_hub": eng_hub,
        "shaft_gap_mm": round(d_shaft, 3),
        "hub_gap_mm": round(d_hub, 3),
        "axial_clear_dirs": clear_dirs,
        "axial_blocked_dirs": blocked_dirs,
        "passed": bool(eng_shaft and eng_hub and len(clear_dirs) > 0),
    }


@dataclass
class CylFeature:
    body: str
    origin: Vec3
    axis: Vec3
    radius: float
    t_min: float
    t_max: float
    area: float
    sample_pt: Optional[Vec3] = None
    is_blend: bool = False

    @property
    def length(self) -> float:
        return max(0.0, self.t_max - self.t_min)

    @property
    def mid_point(self) -> Vec3:
        tm = 0.5 * (self.t_min + self.t_max)
        return (
            self.origin[0] + tm * self.axis[0],
            self.origin[1] + tm * self.axis[1],
            self.origin[2] + tm * self.axis[2],
        )


@dataclass
class ScrewSpec:
    body: str
    origin: Vec3
    axis: Vec3
    shank_r: float
    head_r: float
    t_min: float
    t_max: float
    head_tip: Vec3 = (0.0, 0.0, 0.0)
    extract_dir: Vec3 = (0.0, 0.0, 1.0)
    engaged_bodies: Dict[str, Tuple[float, float, str]] = field(default_factory=dict)
    # body -> (overlap_mm, bore_radius_mm, role)


@dataclass
class InsertSpec:
    body: str
    origin: Vec3
    axis: Vec3
    od_r: float
    id_r: float
    t_min: float
    t_max: float
    host_body: Optional[str] = None


@dataclass
class JointEdge:
    a: str
    b: str
    kind: str  # "BOLTED", "DECLARED_*"
    detail: str
    bolt_points: List[Vec3] = field(default_factory=list)
    bolt_axes: List[Vec3] = field(default_factory=list)


@dataclass
class Finding:
    severity: str  # "CRITICAL", "FAIL", "WARN"
    code: str
    body: str
    message: str


def _extract_cylinders(body: str, faces: Sequence[Dict[str, Any]]) -> List[CylFeature]:
    """Extract exact world cylindrical features and their axial extents from `model.faces`."""
    cyls: List[CylFeature] = []
    for f in faces:
        if f.get("surface_type") != "cylinder":
            continue
        c = f.get("cylinder")
        if not c:
            continue
        r = float(c["radius"])
        if r < 0.3:
            continue
        u = _vnorm(tuple(float(v) for v in c["axis"]))
        o = tuple(float(v) for v in c["origin"])
        cen = tuple(float(v) for v in f["centroid"])
        pt_raw = f.get("point")
        spt = tuple(float(v) for v in pt_raw) if pt_raw and len(pt_raw) == 3 else None
        fname = str(f.get("name", ""))
        area = float(f.get("area", 0.0))
        # Exact full-cylinder length estimate; partial/split cylinders (e.g. two 180-deg halves) get merged below.
        t_c = _vdot(_vsub(cen, o), u)
        est_len = area / (2.0 * math.pi * r) if r > 1e-6 else 0.0
        cyls.append(CylFeature(
            body=body,
            origin=o,
            axis=u,
            radius=r,
            t_min=t_c - 0.5 * est_len,
            t_max=t_c + 0.5 * est_len,
            area=area,
            sample_pt=spt,
            is_blend=(":blend(" in fname),
        ))
    # Merge coaxial split cylinder faces (same body, same radius within 0.08mm, coaxial within 0.15mm)
    merged: List[CylFeature] = []
    for cf in cyls:
        hit = None
        for m in merged:
            if abs(m.radius - cf.radius) > 0.08:
                continue
            if abs(_vdot(m.axis, cf.axis)) < 0.998:
                continue
            if _line_point_dist(cf.mid_point, m.origin, m.axis) > 0.15:
                continue
            # Project cf endpoints onto m's frame
            t0 = _vdot(_vsub(cf.mid_point, m.origin), m.axis)
            # Check proximity along axis
            if t0 + 0.5 * cf.length < m.t_min - 1.5 or t0 - 0.5 * cf.length > m.t_max + 1.5:
                continue
            hit = m
            break
        if hit is None:
            merged.append(cf)
        else:
            tot_area = hit.area + cf.area
            tot_len = tot_area / (2.0 * math.pi * hit.radius)
            t_cf = _vdot(_vsub(cf.mid_point, hit.origin), hit.axis)
            t_hi_c = 0.5 * (hit.t_min + hit.t_max)
            # Weighted centroid along axis
            t_new_c = (t_hi_c * hit.area + t_cf * cf.area) / max(tot_area, 1e-9)
            hit.area = tot_area
            hit.t_min = min(hit.t_min, t_new_c - 0.5 * tot_len)
            hit.t_max = max(hit.t_max, t_new_c + 0.5 * tot_len)
    return merged


def _classify_body(name: str, cfg: Dict[str, Any]) -> str:
    """Return 'fastener', 'insert', 'ignore', or 'structural'."""
    ignore_prefixes = tuple(cfg.get("ignore_prefixes", ("Cable_", "Wire_", "Ref_PropExclusion")))
    ignore_exact = set(cfg.get("ignore_bodies", ()))
    fastener_prefixes = tuple(cfg.get("fastener_prefixes", ("Screw_", "Bolt_", "Pin_")))
    insert_prefixes = tuple(cfg.get("insert_prefixes", ("Insert_",)))

    if name in ignore_exact or name.startswith(ignore_prefixes):
        return "ignore"
    if name.startswith(fastener_prefixes):
        return "fastener"
    if name.startswith(insert_prefixes):
        return "insert"
    return "structural"


def _overlap_1d(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def audit_retention(
    sc_path: Path,
    *,
    config: Optional[Dict[str, Any]] = None,
    min_engage_mm: float = 1.5,
) -> Dict[str, Any]:
    """Run full B-Rep retention & structural load-path audit on a SolidCraft assembly."""
    t0 = time.time()
    cfg = dict(config or {})
    ev = SC.eval_design(sc_path)
    all_bodies = [b["name"] for b in ev.get("bodies", [])]

    roles: Dict[str, str] = {b: _classify_body(b, cfg) for b in all_bodies}
    active_bodies = [b for b in all_bodies if roles[b] != "ignore"]
    structural_bodies = [b for b in all_bodies if roles[b] == "structural"]
    fastener_bodies = [b for b in all_bodies if roles[b] == "fastener"]
    insert_bodies = [b for b in all_bodies if roles[b] == "insert"]

    # Single batched call to fetch exact world B-Rep faces for all active bodies!
    face_cmds = [SC.cmd("model.faces", body=b) for b in active_bodies]
    face_results = SC.run_script(face_cmds, in_file=sc_path, results=True, timeout=180)
    body_cyls: Dict[str, List[CylFeature]] = {}
    for b, res in zip(active_bodies, face_results):
        body_cyls[b] = _extract_cylinders(b, res.get("faces", []))

    # 1. Parse all physical screws (longest cylinder = shank, widest cylinder = head)
    screws: List[ScrewSpec] = []
    for sb in fastener_bodies:
        cs = body_cyls.get(sb, [])
        if not cs:
            continue
        # Shank is the longest cylindrical feature; head is the widest cylindrical feature
        shank = max(cs, key=lambda c: c.length)
        head = max(cs, key=lambda c: c.radius)
        h_mid = head.mid_point
        s_mid = shank.mid_point
        h_ax = head.axis
        dot_hs = _vdot(_vsub(h_mid, s_mid), h_ax)
        ext_dir = h_ax if dot_hs >= 0.0 else (-h_ax[0], -h_ax[1], -h_ax[2])
        t_tip = head.t_max if _vdot(head.axis, ext_dir) > 0.0 else head.t_min
        h_tip = (
            head.origin[0] + t_tip * head.axis[0],
            head.origin[1] + t_tip * head.axis[1],
            head.origin[2] + t_tip * head.axis[2],
        )
        screws.append(ScrewSpec(
            body=sb,
            origin=shank.origin,
            axis=shank.axis,
            shank_r=shank.radius,
            head_r=head.radius,
            t_min=shank.t_min,
            t_max=shank.t_max,
            head_tip=h_tip,
            extract_dir=ext_dir,
        ))

    # 2. Parse all heat-set inserts & match each to its coaxial host structural body
    inserts: List[InsertSpec] = []
    findings: List[Finding] = []
    # Pre-index structural hole cylinders (0.7mm <= r <= 6.5mm -> M1.6 to M12 bores!)
    struct_bores: List[CylFeature] = []
    for b in structural_bodies:
        for cf in body_cyls.get(b, []):
            if 0.7 <= cf.radius <= 6.5:
                struct_bores.append(cf)

    for ib in insert_bodies:
        cs = body_cyls.get(ib, [])
        if not cs:
            continue
        outer = max(cs, key=lambda c: c.radius)
        inner = min(cs, key=lambda c: c.radius)
        ins = InsertSpec(
            body=ib,
            origin=outer.origin,
            axis=outer.axis,
            od_r=outer.radius,
            id_r=inner.radius,
            t_min=outer.t_min,
            t_max=outer.t_max,
        )
        best_host: Optional[str] = None
        best_ov = 0.0
        for bf in struct_bores:
            if abs(_vdot(ins.axis, bf.axis)) < 0.992:
                continue
            if _line_point_dist(bf.mid_point, ins.origin, ins.axis) > 0.45:
                continue
            if not (ins.od_r - 0.15 <= bf.radius <= ins.od_r + 0.45):
                continue
            # Project bore interval onto insert axis
            sgn = 1.0 if _vdot(ins.axis, bf.axis) > 0 else -1.0
            tc = _vdot(_vsub(bf.mid_point, ins.origin), ins.axis)
            ov = _overlap_1d(ins.t_min, ins.t_max, tc - 0.5 * bf.length, tc + 0.5 * bf.length)
            if ov > best_ov:
                best_ov = ov
                best_host = bf.body
        ins.host_body = best_host
        inserts.append(ins)
        if best_host is None or best_ov < 1.5:
            findings.append(Finding(
                "FAIL", "ORPHAN_INSERT", ib,
                f"Heat-set insert `{ib}` (OD={2*ins.od_r:.1f}mm) has no coaxial host bore in any structural body.",
            ))

    # Resolve explicitly declared captive pre-installed shear/drive pins (exempt from radial hex-driver raycast)
    captive_pin_map = _resolve_captive_drive_pins(cfg)

    # 3. Match every physical screw to all coaxial structural bores (and coaxial inserts) it physically spans!
    pair_bolts: Dict[Tuple[str, str], List[Tuple[str, Vec3, Vec3, float]]] = defaultdict(list)
    for sc in screws:
        captive_spec = _match_captive_pin_spec(sc.body, captive_pin_map)
        # Check direct coaxial bores in structural bodies
        for bf in struct_bores:
            if abs(_vdot(sc.axis, bf.axis)) < 0.992:
                continue
            if _line_point_dist(bf.mid_point, sc.origin, sc.axis) > 0.50:
                continue
            # Allow clearance, tap, or brass-insert host bore radius (r_shank - 0.2 .. r_shank + 1.4mm)
            if not (sc.shank_r - 0.25 <= bf.radius <= sc.shank_r + 1.45):
                continue
            tc = _vdot(_vsub(bf.mid_point, sc.origin), sc.axis)
            ov = _overlap_1d(sc.t_min, sc.t_max, tc - 0.5 * bf.length, tc + 0.5 * bf.length)
            if ov >= min_engage_mm:
                prev = sc.engaged_bodies.get(bf.body)
                if prev is None or ov > prev[0]:
                    role = "tapped/clearance"
                    sc.engaged_bodies[bf.body] = (ov, bf.radius, role)

        # Also check coaxial brass inserts engaged by the screw shank -> tags host body as THREADED_INSERT
        for ins in inserts:
            if ins.host_body is None:
                continue
            if abs(_vdot(sc.axis, ins.axis)) < 0.992:
                continue
            if _line_point_dist(ins.origin, sc.origin, sc.axis) > 0.45:
                continue
            if not (sc.shank_r - 0.25 <= ins.id_r <= sc.shank_r + 0.45):
                continue
            tc_i = _vdot(_vsub(
                (ins.origin[0] + 0.5 * (ins.t_min + ins.t_max) * ins.axis[0],
                 ins.origin[1] + 0.5 * (ins.t_min + ins.t_max) * ins.axis[1],
                 ins.origin[2] + 0.5 * (ins.t_min + ins.t_max) * ins.axis[2]),
                sc.origin,
            ), sc.axis)
            len_i = ins.t_max - ins.t_min
            ov_i = _overlap_1d(sc.t_min, sc.t_max, tc_i - 0.5 * len_i, tc_i + 0.5 * len_i)
            if ov_i >= min_engage_mm:
                prev = sc.engaged_bodies.get(ins.host_body)
                sc.engaged_bodies[ins.host_body] = (max(ov_i, prev[0] if prev else 0.0), ins.od_r, f"insert:{ins.body}")

        engaged = sorted(sc.engaged_bodies.keys())
        if len(engaged) < 2 and captive_spec is None:
            findings.append(Finding(
                "FAIL", "ORPHAN_FASTENER", sc.body,
                f"Fastener `{sc.body}` only engages {len(engaged)} structural body ({engaged}) — does NOT join two parts!",
            ))
        elif len(engaged) >= 2:
            tm = 0.5 * (sc.t_min + sc.t_max)
            mid_pt = (
                sc.origin[0] + tm * sc.axis[0],
                sc.origin[1] + tm * sc.axis[1],
                sc.origin[2] + tm * sc.axis[2],
            )
            u_can = _canonical_axis(sc.axis)
            for i in range(len(engaged)):
                for j in range(i + 1, len(engaged)):
                    pair = (engaged[i], engaged[j])
                    pair_bolts[pair].append((sc.body, mid_pt, u_can, 2.0 * sc.shank_r))

    # 4. Build Mechanical Connectivity Graph
    edges: List[JointEdge] = []
    adj: Dict[str, List[JointEdge]] = defaultdict(list)

    for (a, b), blist in sorted(pair_bolts.items()):
        e = JointEdge(
            a=a, b=b, kind="BOLTED",
            detail=f"{len(blist)}x screw(s): {', '.join(x[0] for x in blist[:4])}{'...' if len(blist) > 4 else ''}",
            bolt_points=[x[1] for x in blist],
            bolt_axes=[x[2] for x in blist],
        )
        edges.append(e)
        adj[a].append(e)
        adj[b].append(e)

    # Add explicitly declared non-bolt physical joints (factory seals, threaded COTS penetrators, Velcro straps)
    struct_set = set(structural_bodies)
    for dj in cfg.get("declared_joints", []):
        a, b = dj["a"], dj["b"]
        if a in struct_set and b in struct_set:
            e = JointEdge(a=a, b=b, kind=f"DECLARED_{dj.get('mechanism', 'PHYS').upper()}", detail=dj.get("note", ""))
            edges.append(e)
            adj[a].append(e)
            adj[b].append(e)

    # 5. Global Connectivity BFS from GROUND bodies
    cfg_ground = list(cfg.get("ground_bodies", []) or [])
    ground_bodies = [b for b in cfg_ground if b in struct_set]
    if cfg_ground and not ground_bodies:
        findings.append(Finding(
            "CRITICAL", "INVALID_GROUND_BODIES", str(cfg_ground[0]),
            f"Configured ground_bodies {cfg_ground} matched 0 structural bodies in assembly (fail-closed)!",
        ))
    elif not cfg_ground and not ground_bodies and structural_bodies:
        ground_bodies = [structural_bodies[0]]
    ground_set = set(ground_bodies)

    visited: Set[str] = set(ground_set)
    parent_edge: Dict[str, Tuple[str, JointEdge]] = {}
    depth: Dict[str, int] = {g: 0 for g in ground_set}
    q: deque[str] = deque(ground_bodies)
    while q:
        cur = q.popleft()
        for e in adj[cur]:
            nxt = e.b if e.a == cur else e.a
            if nxt not in visited:
                visited.add(nxt)
                depth[nxt] = depth[cur] + 1
                parent_edge[nxt] = (cur, e)
                q.append(nxt)

    # Identify every disconnected island!
    unreached = [b for b in structural_bodies if b not in visited]
    islands: List[List[str]] = []
    seen_u: Set[str] = set()
    for u in unreached:
        if u in seen_u:
            continue
        comp: List[str] = []
        dq = deque([u])
        seen_u.add(u)
        while dq:
            c = dq.popleft()
            comp.append(c)
            for e in adj[c]:
                nxt = e.b if e.a == c else e.a
                if nxt not in seen_u and nxt not in visited:
                    seen_u.add(nxt)
                    dq.append(nxt)
        islands.append(sorted(comp))
        findings.append(Finding(
            "CRITICAL", "DETACHED_ISLAND", comp[0],
            f"Detached floating sub-assembly ({len(comp)} body(s) with ZERO load path to ground): {comp}",
        ))

    # 6. Per-Body 6-DOF Spin / Under-Constraint Check (for every grounded non-ground body!)
    #    Evaluate ONLY the support cut separating `b` (and any ungrounded children dangling off `b`)
    #    from `GROUND` — i.e., edges connecting `b` to neighbors that can still reach `GROUND`
    #    WITHOUT traversing `b`. This closes both bypasses:
    #      (a) child-body bolts joining `b` to its own ungrounded child `C` CANNOT satisfy `b`'s spin check;
    #      (b) a declared joint to a child `C` (or an unverified/rotary declared joint) CANNOT exempt `b`!
    _NON_ANTI_ROT_DECLARED = frozenset({
        "DECLARED_PHYS",
        "DECLARED_UNVERIFIED",
        "DECLARED_UNKNOWN",
        "DECLARED_PIVOT",
        "DECLARED_HINGE",
        "DECLARED_REVOLUTE",
        "DECLARED_PIN",
        "DECLARED_SINGLE_PIN",
        "DECLARED_SLIP",
        "DECLARED_SLIP_FIT",
        "DECLARED_ADHESIVE_UNVERIFIED",
    })

    def _grounded_without(excluded: str) -> Set[str]:
        reach: Set[str] = set(g for g in ground_set if g != excluded)
        dq_g: deque[str] = deque(reach)
        while dq_g:
            cur_g = dq_g.popleft()
            for eg in adj[cur_g]:
                ng = eg.b if eg.a == cur_g else eg.a
                if ng != excluded and ng not in reach:
                    reach.add(ng)
                    dq_g.append(ng)
        return reach

    keyed_bodies = set(cfg.get("keyed_or_captured_bodies", ()))
    for b in structural_bodies:
        if b in ground_set or b not in visited:
            continue
        support_nodes = _grounded_without(b)
        support_edges = [
            e for e in adj[b]
            if (e.b if e.a == b else e.a) in support_nodes
        ]
        has_verified_non_bolt = any(
            (not e.kind.startswith("BOLTED"))
            and (e.kind.upper() not in _NON_ANTI_ROT_DECLARED)
            for e in support_edges
        )
        all_pts: List[Vec3] = []
        all_axes: List[Vec3] = []
        for e in support_edges:
            if e.kind == "BOLTED":
                all_pts.extend(e.bolt_points)
                all_axes.extend(e.bolt_axes)
        if not has_verified_non_bolt and b not in keyed_bodies:
            if len(all_pts) == 1:
                findings.append(Finding(
                    "FAIL", "SINGLE_BOLT_SPIN_DOF", b,
                    f"Body `{b}` is attached to grounded structure by only 1 bolt with no verified anti-rotation key or second fastener (free to spin!).",
                ))
            elif len(all_pts) >= 2:
                # Verify bolts in the support cut are not all strictly collinear along one single axis!
                p0, a0 = all_pts[0], all_axes[0]
                max_perp = max(_line_point_dist(p, p0, a0) for p in all_pts[1:])
                min_align = min(abs(_vdot(a, a0)) for a in all_axes[1:])
                if max_perp < 4.0 and min_align > 0.98:
                    findings.append(Finding(
                        "FAIL", "COLLINEAR_BOLTS_SPIN_DOF", b,
                        f"Body `{b}` has {len(all_pts)} support bolts all collinear within {max_perp:.2f} mm (free to spin around bolt axis!).",
                    ))
            elif len(all_pts) == 0:
                findings.append(Finding(
                    "FAIL", "UNVERIFIED_NON_BOLT_RETENTION", b,
                    f"Body `{b}` has 0 bolts to grounded structure and only unverified/rotary declared joint(s) ({[e.kind for e in support_edges]}).",
                ))

    # 7. Exact 3D Own-Joint Tool-Access Raycast Check (catches trapped screws walled over by their own part!)
    # 8. Exact Unused / Orphan Hole Check (`UNUSED_ORPHAN_HOLE` — catches forgotten C4-duplicate or abandoned bores!)
    # 9. Exact Fastener Bearing-Seat Contact Check (`PARTIAL_FASTENER_SEAT` — catches breached/overhanging bolt seats!)
    check_tool_access = bool(cfg.get("check_tool_access", True))
    check_orphan_holes = bool(cfg.get("check_orphan_holes", True))
    check_seats = bool(cfg.get("check_fastener_seats", True))
    min_tool_clear_mm = float(cfg.get("min_tool_clearance_mm", 40.0))

    # Gather bounding boxes for ignored wires/cables + Ref_* bodies so Check #8 knows every physical occupant!
    occupant_boxes: List[Tuple[str, np.ndarray, np.ndarray]] = []
    if check_orphan_holes:
        meas_res = SC.run_script([SC.cmd("inspect.measure")], in_file=sc_path, results=True, timeout=120)
        meas_all = meas_res[0] if isinstance(meas_res, list) else meas_res
        for mb in meas_all.get("bodies", []):
            mn = mb.get("name", "")
            bb = mb.get("bbox")
            if bb and (roles.get(mn) == "ignore" or mn.startswith("Ref_")):
                occupant_boxes.append((mn, np.asarray(bb["min"], dtype=float), np.asarray(bb["max"], dtype=float)))

    if (check_orphan_holes and structural_bodies) or ((check_tool_access or check_seats) and screws):
        printed_non_ref = [b for b in structural_bodies if not b.startswith("Ref_")]
        captive_extra: Set[str] = set()
        for sc in screws:
            cspec = _match_captive_pin_spec(sc.body, captive_pin_map)
            if cspec is not None:
                captive_extra.add(sc.body)
                for k in ("shaft", "hub"):
                    bn = cspec.get(k)
                    if bn and bn in all_bodies:
                        captive_extra.add(bn)
        mesh_bodies = sorted(set(printed_non_ref) | {b for sc in screws for b in sc.engaged_bodies} | captive_extra)
        if mesh_bodies:
            with tempfile.TemporaryDirectory() as td:
                exp_cmds = [
                    SC.cmd("file.export", path=str(Path(td) / f"b_{idx}.stl"), bodies=[b])
                    for idx, b in enumerate(mesh_bodies)
                ]
                SC.run_script(exp_cmds, in_file=sc_path, timeout=240)
                tris_by_body: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
                mesh_by_body: Dict[str, trimesh.Trimesh] = {}
                for idx, b in enumerate(mesh_bodies):
                    m = trimesh.load(str(Path(td) / f"b_{idx}.stl"), force="mesh")
                    if hasattr(m, "triangles") and len(m.triangles) > 0:
                        mesh_by_body[b] = m
                        v0 = m.triangles[:, 0, :]
                        tris_by_body[b] = (v0, m.triangles[:, 1, :] - v0, m.triangles[:, 2, :] - v0)

                def _first_hit(bname: str, orig: Vec3, u: Vec3, t_min_hit: float = 1.0) -> Optional[float]:
                    pack = tris_by_body.get(bname)
                    if pack is None:
                        return None
                    v0, e1, e2 = pack
                    d = np.asarray(u, dtype=float)
                    o = np.asarray(orig, dtype=float)
                    pvec = np.cross(np.broadcast_to(d, e2.shape), e2)
                    det = np.einsum("ij,ij->i", e1, pvec)
                    mask = np.abs(det) > 1e-8
                    inv_det = np.zeros_like(det)
                    inv_det[mask] = 1.0 / det[mask]
                    tvec = o - v0
                    uu = np.einsum("ij,ij->i", tvec, pvec) * inv_det
                    mask &= (uu >= -1e-6) & (uu <= 1.0 + 1e-6)
                    qvec = np.cross(tvec, e1)
                    vv = np.einsum("ij,ij->i", np.broadcast_to(d, qvec.shape), qvec) * inv_det
                    mask &= (vv >= -1e-6) & (uu + vv <= 1.0 + 1e-6)
                    t = np.einsum("ij,ij->i", e2, qvec) * inv_det
                    mask &= (t > t_min_hit)
                    return float(np.min(t[mask])) if np.any(mask) else None

                # --- CHECK 7: Own-Joint Tool-Access Raycast (with Captive Pre-Installed Shear/Drive Pin Path) ---
                if check_tool_access and screws:
                    for sc in screws:
                        cspec = _match_captive_pin_spec(sc.body, captive_pin_map)
                        if cspec is not None:
                            # Captive shear/drive pins are intentionally radially trapped inside spinning hubs!
                            # Instead of radial hex-driver access, prove (a) dual-body engagement in BOTH shaft & hub,
                            # AND (b) unobstructed axial hub slide-off assembly clearance.
                            eng_list = sorted(sc.engaged_bodies.keys())
                            shaft_b = cspec.get("shaft")
                            hub_b = cspec.get("hub")
                            if (not shaft_b or not hub_b) and len(eng_list) >= 2:
                                # Pick Ref_* or ground-closer body as shaft, remaining as hub
                                refs = [b for b in eng_list if b.startswith("Ref_")]
                                non_refs = [b for b in eng_list if not b.startswith("Ref_")]
                                shaft_b = shaft_b or (refs[0] if refs else eng_list[0])
                                hub_b = hub_b or (non_refs[0] if non_refs else [b for b in eng_list if b != shaft_b][0])
                            pin_m = mesh_by_body.get(sc.body)
                            shaft_m = mesh_by_body.get(shaft_b) if shaft_b else None
                            hub_m = mesh_by_body.get(hub_b) if hub_b else None
                            if pin_m is not None and shaft_m is not None and hub_m is not None:
                                cp_res = check_captive_pin_mesh_assembly(
                                    pin_m,
                                    shaft_m,
                                    hub_m,
                                    pin_axis=sc.axis,
                                    assembly_axis=cspec.get("assembly_axis"),
                                )
                                if not (cp_res["engaged_shaft"] and cp_res["engaged_hub"]):
                                    findings.append(Finding(
                                        "FAIL", "CAPTIVE_PIN_UNENGAGED", sc.body,
                                        f"Captive drive pin `{sc.body}` does NOT physically engage both shaft `{shaft_b}` (gap={cp_res['shaft_gap_mm']:.2f}mm) and hub `{hub_b}` (gap={cp_res['hub_gap_mm']:.2f}mm)!",
                                    ))
                                elif not cp_res["axial_clear_dirs"]:
                                    findings.append(Finding(
                                        "FAIL", "CAPTIVE_PIN_NO_AXIAL_ASSEMBLY", sc.body,
                                        f"Captive drive pin `{sc.body}` inside hub `{hub_b}` has ZERO unobstructed axial slide-off assembly clearance (blocked={cp_res['axial_blocked_dirs']}) — impossible to slide hub onto pre-installed pin!",
                                    ))
                            elif len(eng_list) < 2:
                                findings.append(Finding(
                                    "FAIL", "CAPTIVE_PIN_UNENGAGED", sc.body,
                                    f"Captive drive pin `{sc.body}` only engages {len(eng_list)} body ({eng_list}) and missing explicit shaft/hub meshes!",
                                ))
                            continue

                        for b in sorted(sc.engaged_bodies.keys()):
                            hit_d = _first_hit(b, sc.head_tip, sc.extract_dir)
                            if hit_d is not None and hit_d < min_tool_clear_mm:
                                findings.append(Finding(
                                    "FAIL", "TRAPPED_FASTENER_NO_TOOL_ACCESS", sc.body,
                                    f"Fastener `{sc.body}` is TRAPPED: own joint body `{b}` blocks hex-driver/insertion path at {hit_d:.1f} mm (< {min_tool_clear_mm:.0f} mm)!",
                                ))

                # --- CHECK 9: Fastener Head Bearing-Seat Contact (360-deg ring check) ---
                if check_seats and screws:
                    for sc in screws:
                        if _match_captive_pin_spec(sc.body, captive_pin_map) is not None:
                            continue  # Cylindrical shear/dowel pins have no screw head bearing seat!
                        # Identify the clamped (head-side) body: engaged body closest to head_tip
                        if len(sc.engaged_bodies) < 2:
                            continue
                        ed = np.asarray(sc.extract_dir, dtype=float)
                        # Seat center lies along -extract_dir from head_tip by head_height (~0.7..1.05 * head_r)
                        # Better: find shank end closest to head_tip!
                        p_t0 = np.asarray(sc.origin) + sc.t_min * np.asarray(sc.axis)
                        p_t1 = np.asarray(sc.origin) + sc.t_max * np.asarray(sc.axis)
                        ht = np.asarray(sc.head_tip, dtype=float)
                        seat_c = p_t0 if np.linalg.norm(p_t0 - ht) < np.linalg.norm(p_t1 - ht) else p_t1
                        # Pick ortho basis for 12-point bearing ring at mid-flange radius
                        ref_v = np.array([1.0, 0.0, 0.0]) if abs(ed[0]) < 0.85 else np.array([0.0, 1.0, 0.0])
                        u_b = np.cross(ed, ref_v); u_b /= max(np.linalg.norm(u_b), 1e-12)
                        v_b = np.cross(ed, u_b); v_b /= max(np.linalg.norm(v_b), 1e-12)
                        r_ring = 0.55 * sc.shank_r + 0.45 * sc.head_r
                        # Test ray from 1.2mm above seat pointing down (-ed) into any engaged body within 3.5mm
                        hits = 0
                        n_ring = 12
                        for k in range(n_ring):
                            ang = 2.0 * math.pi * k / n_ring
                            rp = seat_c + r_ring * (math.cos(ang) * u_b + math.sin(ang) * v_b) + 1.2 * ed
                            ok = False
                            for b in sc.engaged_bodies.keys():
                                hd = _first_hit(b, tuple(rp), tuple(-ed), t_min_hit=0.05)
                                if hd is not None and hd < 3.5:
                                    ok = True
                                    break
                            if ok:
                                hits += 1
                        seat_pct = 100.0 * hits / n_ring
                        if seat_pct < 85.0:
                            findings.append(Finding(
                                "WARN", "PARTIAL_FASTENER_SEAT", sc.body,
                                f"Fastener `{sc.body}` head bearing ring only {seat_pct:.0f}% supported ({hits}/{n_ring} probes) at ({seat_c[0]:.1f}, {seat_c[1]:.1f}, {seat_c[2]:.1f}) — check counterbore breach or edge overhang!",
                            ))

                # --- CHECK 8: Unused / Orphan Hole Detector across all non-Ref printed parts ---
                if check_orphan_holes:
                    declared_open = cfg.get("declared_open_holes", [])
                    # Deduplicate instanced bodies (audit one representative per unique base shape? No, check ALL printed bodies!)
                    for b in printed_non_ref:
                        m = mesh_by_body.get(b)
                        if m is None:
                            continue
                        tri_centers = m.triangles_center
                        tri_normals = m.face_normals
                        for cf in body_cyls.get(b, []):
                            if cf.is_blend or not (1.0 <= cf.radius <= 8.5) or cf.length < 2.2:
                                continue
                            # Verify it is a CONCAVE hole (normal at surface point points INWARD toward axis!)
                            if cf.sample_pt is None:
                                continue
                            sp = np.asarray(cf.sample_pt, dtype=float)
                            ax = np.asarray(cf.axis, dtype=float)
                            org = np.asarray(cf.origin, dtype=float)
                            proj = org + float(np.dot(sp - org, ax)) * ax
                            rad_out = sp - proj
                            rn = float(np.linalg.norm(rad_out))
                            if rn < 0.5:
                                continue
                            rad_out /= rn
                            # Closest triangle normal to sample_pt
                            d2 = np.einsum("ij,ij->i", tri_centers - sp, tri_centers - sp)
                            ci = int(np.argmin(d2))
                            if float(np.dot(tri_normals[ci], rad_out)) > -0.55:
                                continue  # Convex boss or exterior fillet — NOT a hole!
                            # Must span >= 210 deg around the cylinder axis (distinguishes real circular bores from 90-deg concave pocket fillets!)
                            mp = np.asarray(cf.mid_point, dtype=float)
                            ref_h = np.array([1.0, 0.0, 0.0]) if abs(ax[0]) < 0.85 else np.array([0.0, 1.0, 0.0])
                            uh = np.cross(ax, ref_h); uh /= max(np.linalg.norm(uh), 1e-12)
                            vh = np.cross(ax, uh); vh /= max(np.linalg.norm(vh), 1e-12)
                            radial_hits = 0
                            for rk in range(6):
                                ang = 2.0 * math.pi * rk / 6.0
                                rdir = math.cos(ang) * uh + math.sin(ang) * vh
                                hd = _first_hit(b, tuple(mp), tuple(rdir), t_min_hit=max(0.2, cf.radius - 0.55))
                                if hd is not None and abs(hd - cf.radius) <= 0.55:
                                    radial_hits += 1
                            if radial_hits < 4:
                                continue  # 90-deg or 180-deg concave fillet/channel, NOT a circular bore!
                            # Check occupants:
                            occupied = False
                            # 1) Coaxial Screw (shank, counterbore, or wrench extraction channel)
                            for sc in screws:
                                if abs(_vdot(sc.axis, cf.axis)) < 0.985:
                                    continue
                                if _line_point_dist(cf.mid_point, sc.origin, sc.axis) <= max(1.2, cf.radius - sc.shank_r + 0.8):
                                    # Check if along screw shank OR along extraction ray from head_tip!
                                    tc = _vdot(_vsub(cf.mid_point, sc.origin), sc.axis)
                                    if sc.t_min - 8.0 <= tc <= sc.t_max + 8.0:
                                        occupied = True
                                        break
                                    # Check extraction direction (counterbore / wrench access tunnel!)
                                    t_ext = _vdot(_vsub(cf.mid_point, sc.head_tip), sc.extract_dir)
                                    if -6.0 <= t_ext <= 130.0:
                                        occupied = True
                                        break
                            if occupied:
                                continue
                            # 2) Coaxial Insert
                            for ins in inserts:
                                if abs(_vdot(ins.axis, cf.axis)) < 0.985:
                                    continue
                                if _line_point_dist(cf.mid_point, ins.origin, ins.axis) <= 1.2:
                                    tc = _vdot(_vsub(cf.mid_point, ins.origin), ins.axis)
                                    if ins.t_min - 4.0 <= tc <= ins.t_max + 4.0:
                                        occupied = True
                                        break
                            if occupied:
                                continue
                            # 3) Wire / Cable / Ref_* COTS body passing through hole segment
                            p_a = org + cf.t_min * ax
                            p_b = org + cf.t_max * ax
                            seg_min = np.minimum(p_a, p_b) - (cf.radius + 1.5)
                            seg_max = np.maximum(p_a, p_b) + (cf.radius + 1.5)
                            for _, ob_min, ob_max in occupant_boxes:
                                if np.all(seg_max >= ob_min) and np.all(seg_min <= ob_max):
                                    occupied = True
                                    break
                            if occupied:
                                continue
                            # 4) Explicitly declared open functional holes (shackle pin holes, drain vents, etc.)
                            for dh in declared_open:
                                dp = np.asarray(dh["center"], dtype=float)
                                if np.linalg.norm(mp - dp) <= float(dh.get("tol_mm", 6.0)):
                                    occupied = True
                                    break
                            if not occupied:
                                findings.append(Finding(
                                    "WARN", "UNUSED_ORPHAN_HOLE", b,
                                    f"Unoccupied concave bore Ø{2*cf.radius:.1f}mm (len {cf.length:.1f}mm) on `{b}` at ({mp[0]:.1f}, {mp[1]:.1f}, {mp[2]:.1f}) — no screw, insert, cable, COTS part, or declared function!",
                                ))

    # Build clean summary metrics
    crit = sum(1 for f in findings if f.severity == "CRITICAL")
    fail = sum(1 for f in findings if f.severity == "FAIL")
    warn = sum(1 for f in findings if f.severity == "WARN")
    passed = (crit == 0 and fail == 0)

    load_paths = []
    for b in sorted(visited, key=lambda x: (depth[x], x)):
        if b in ground_set:
            load_paths.append({"body": b, "depth": 0, "via": "GROUND"})
        else:
            p_body, e = parent_edge[b]
            load_paths.append({"body": b, "depth": depth[b], "parent": p_body, "kind": e.kind, "detail": e.detail})

    return {
        "sc_path": str(sc_path),
        "pass": passed,
        "elapsed_s": round(time.time() - t0, 2),
        "counts": {
            "total_bodies": len(all_bodies),
            "structural_bodies": len(structural_bodies),
            "grounded_structural": len(visited),
            "detached_structural": len(unreached),
            "detached_islands": len(islands),
            "fasteners_audited": len(screws),
            "inserts_audited": len(inserts),
            "bolted_edges": sum(1 for e in edges if e.kind == "BOLTED"),
            "declared_edges": sum(1 for e in edges if not e.kind.startswith("BOLTED")),
            "critical": crit,
            "fail": fail,
            "warn": warn,
        },
        "detached_islands": islands,
        "findings": [f.__dict__ for f in findings],
        "load_paths": load_paths,
    }


def print_report(rep: Dict[str, Any]) -> None:
    c = rep["counts"]
    print("=" * 78)
    print(f"ANTIGRAVITY-CAD 6-DOF STRUCTURAL RETENTION AUDIT: {Path(rep['sc_path']).name}")
    print("=" * 78)
    print(
        f"Structural bodies: {c['grounded_structural']}/{c['structural_bodies']} grounded "
        f"({c['detached_structural']} detached across {c['detached_islands']} island(s)) | "
        f"Fasteners: {c['fasteners_audited']} | Inserts: {c['inserts_audited']} | "
        f"Bolted joints: {c['bolted_edges']} | Declared joints: {c['declared_edges']}"
    )
    if rep["detached_islands"]:
        print("\n--- DETACHED / FLOATING SUB-ASSEMBLIES (WOULD SEPARATE UNDER LOAD!) ---")
        for i, isl in enumerate(rep["detached_islands"], start=1):
            print(f"  [CRITICAL] Island {i} ({len(isl)} bodies): {', '.join(isl)}")
    if rep["findings"]:
        print("\n--- FINDINGS ---")
        for f in rep["findings"]:
            print(f"  [{f['severity']:8s}] {f['code']:26s} | {f['body']}: {f['message']}")
    else:
        print("\n--- LOAD-PATH TREE FROM GROUND (100% VERIFIED!) ---")
        for lp in rep["load_paths"]:
            if lp["depth"] == 0:
                print(f"  [GROUND] {lp['body']}")
            else:
                indent = "  " + "  " * lp["depth"]
                print(f"{indent}<- [{lp['kind']}] {lp['body']} (via {lp['parent']}: {lp['detail']})")
    print("-" * 78)
    verdict = "PASS" if rep["pass"] else "FAIL"
    print(f"OVERALL RETENTION VERDICT: {verdict} (CRIT={c['critical']} FAIL={c['fail']} WARN={c['warn']}, {rep['elapsed_s']}s)")
    print("=" * 78)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Automated 6-DOF Assembly Retention & Load-Path Auditor")
    ap.add_argument("sc_file", type=Path, help="SolidCraft .sc assembly file")
    ap.add_argument("--config", type=Path, default=None, help="Optional JSON retention config (ground_bodies, declared_joints)")
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON output report path")
    ap.add_argument("--min-engage", type=float, default=1.5, help="Minimum axial bore engagement (mm)")
    args = ap.parse_args(argv)

    cfg = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    rep = audit_retention(args.sc_file, config=cfg, min_engage_mm=args.min_engage)
    print_report(rep)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
