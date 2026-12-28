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
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

import numpy as np
import trimesh

from env_core import method as how
from env_core.stl_cache import compute_crease_normals


SCENE_SCHEMA = "veriment.scene3d.v1"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_id(raw: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._")
    return cleaned[:64] or fallback


def _f32_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<f4")
    return base64.b64encode(a).decode("ascii")


def _u32_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<u4")
    return base64.b64encode(a).decode("ascii")


def _f32_gz_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<f4")
    return base64.b64encode(gzip.compress(a, compresslevel=1)).decode("ascii")


def _u32_gz_b64(arr: np.ndarray) -> str:
    a = np.ascontiguousarray(arr, dtype="<u4")
    return base64.b64encode(gzip.compress(a, compresslevel=1)).decode("ascii")


def _pack_q16_soa_gz_b64(verts: np.ndarray) -> Tuple[str, List[float], List[float]]:
    """Quantize `(N, 3)` float32 vertices into 16-bit Structure-of-Arrays gzipped base64.

    Achieves ~1.60x smaller payload than float32 gzip with ~0.004 mm precision on 250 mm parts
    and exact 0.0000 mm fidelity on zero-span flat planes (zero craters!).
    """
    v = np.asarray(verts, dtype=np.float32).reshape(-1, 3)
    if len(v) == 0:
        return base64.b64encode(gzip.compress(b"", compresslevel=1)).decode("ascii"), [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    if not np.isfinite(v).all():
        v = np.nan_to_num(v, nan=0.0, posinf=0.0, neginf=0.0)
    vmin = v.min(axis=0).astype(np.float64)
    vmax = v.max(axis=0).astype(np.float64)
    span = np.maximum(vmax - vmin, 0.0)
    safe_span = np.where(span > 1e-12, span, 1.0)
    q = np.clip(np.rint(((v.astype(np.float64) - vmin) / safe_span) * 65535.0), 0.0, 65535.0).astype("<u2")
    # Zero out degenerate axes explicitly so dequantization hits vmin exactly
    for ax in range(3):
        if span[ax] <= 1e-12:
            q[:, ax] = 0
    soa = np.ascontiguousarray(q.T, dtype="<u2")
    gz_b64 = base64.b64encode(gzip.compress(soa, compresslevel=1)).decode("ascii")
    return gz_b64, [float(vmin[0]), float(vmin[1]), float(vmin[2])], [float(span[0]), float(span[1]), float(span[2])]


def _pack_u16_shuf_gz_b64(indices: np.ndarray) -> str:
    """Pack uint16 triangle indices using high/low byte-plane shuffling (~1.22x smaller than u32 gzip)."""
    idx_in = np.asarray(indices).ravel()
    if len(idx_in) > 0:
        lo_i = int(idx_in.min())
        hi_i = int(idx_in.max())
        if lo_i < 0 or hi_i > 65535:
            raise ValueError(f"_pack_u16_shuf_gz_b64 index out of uint16 range [0, 65535]: min={lo_i}, max={hi_i}")
    u16 = np.ascontiguousarray(idx_in, dtype="<u2")
    raw_u8 = u16.view(np.uint8).reshape(-1, 2)
    shuffled = np.ascontiguousarray(raw_u8.T[::-1])
    return base64.b64encode(gzip.compress(shuffled, compresslevel=1)).decode("ascii")


_META_CACHE_LOCK = threading.Lock()
_META_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
_META_CACHE_MAX = 512


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    """Write JSON atomically via unique per-thread temp file + `os.replace` (Windows-safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
    try:
        tmp.write_text(payload, encoding="utf-8")
        last_exc: Optional[OSError] = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                with _META_CACHE_LOCK:
                    _META_CACHE.pop(str(path), None)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.004 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _safe_read_json(path: Path) -> Optional[Dict[str, Any]]:
    """Read a JSON dict tolerating brief Windows atomic-replace contention."""
    for attempt in range(4):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            return raw if isinstance(raw, dict) else None
        except (FileNotFoundError, IsADirectoryError):
            return None
        except PermissionError:
            if not path.is_file():
                return None
            time.sleep(0.003 * (attempt + 1))
        except Exception:
            return None
    return None


def _replace_with_retry(src: Path, dst: Path) -> None:
    last_exc: Optional[OSError] = None
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.004 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def _read_small_json_cached(path: Path, st: Optional[os.stat_result] = None) -> Optional[Dict[str, Any]]:
    """Stat-validated cache strictly for tiny metadata JSONs (<=16 KiB; never 3D meshes)."""
    try:
        stat_res = st if st is not None else path.stat()
    except OSError:
        return None
    key = str(path)
    mtime_ns = int(stat_res.st_mtime_ns)
    size = int(stat_res.st_size)
    if size <= 16_384:
        with _META_CACHE_LOCK:
            hit = _META_CACHE.get(key)
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                return copy.deepcopy(hit[2])
    doc = _safe_read_json(path)
    if doc is not None and size <= 16_384:
        with _META_CACHE_LOCK:
            if len(_META_CACHE) >= _META_CACHE_MAX:
                _META_CACHE.clear()
            _META_CACHE[key] = (mtime_ns, size, copy.deepcopy(doc))
        return copy.deepcopy(doc)
    return doc


def resolve_veriment_home() -> Path:
    """Resolve user Veriment config home (`VERIMENT_HOME` env var, defaulting to `~/.veriment/`)."""
    override = os.environ.get("VERIMENT_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".veriment").resolve()


_LIVE_DIR_CACHE_LOCK = threading.Lock()
_LIVE_DIR_CACHE: Dict[str, Tuple[int, Path]] = {}


def _git_marker_mtime(root: Path) -> int:
    cur = root
    for _ in range(8):
        g = cur / ".git"
        try:
            if g.exists():
                return int(g.stat().st_mtime_ns)
        except OSError:
            pass
        if cur.parent == cur:
            break
        cur = cur.parent
    return -1


def resolve_project_live_dir(project_root: str | Path, *, create: bool = True) -> Path:
    """Resolve the shared live-state directory for a hardware project across Git worktrees.

    Runs `git rev-parse --git-common-dir` (fast 3 s timeout) and returns
    `<common_git_dir>/veriment_live/` so parallel Git worktrees (e.g. Codex GUI worktrees
    and Antigravity main folder) share ONE live state with zero Git working-tree clutter.
    Falls back to `<project_root>/.veriment/live/` for non-Git projects.
    """
    root = Path(project_root).expanduser().resolve()
    if root.is_file():
        root = root.parent

    cache_key = os.path.normcase(str(root))
    git_mt = _git_marker_mtime(root) if root.exists() else -2
    with _LIVE_DIR_CACHE_LOCK:
        hit = _LIVE_DIR_CACHE.get(cache_key)
        if hit is not None and hit[0] == git_mt:
            resolved_dir = hit[1]
            if create:
                resolved_dir.mkdir(parents=True, exist_ok=True)
            return resolved_dir

    resolved_dir: Optional[Path] = None
    if root.exists():
        git_exe = shutil.which("git")
        if git_exe:
            try:
                proc = subprocess.run(
                    [git_exe, "rev-parse", "--git-common-dir"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                )
                if proc.returncode == 0:
                    raw_common = (proc.stdout or "").strip()
                    if raw_common:
                        common_path = Path(raw_common)
                        if not common_path.is_absolute():
                            common_path = (root / common_path).resolve()
                        else:
                            common_path = common_path.resolve()
                        if common_path.exists():
                            resolved_dir = (common_path / "veriment_live").resolve()
            except (OSError, subprocess.TimeoutExpired):
                pass

    if resolved_dir is None:
        resolved_dir = (root / ".veriment" / "live").resolve()

    if root.exists():
        with _LIVE_DIR_CACHE_LOCK:
            if len(_LIVE_DIR_CACHE) >= 256:
                _LIVE_DIR_CACHE.clear()
            _LIVE_DIR_CACHE[cache_key] = (git_mt, resolved_dir)

    if create:
        resolved_dir.mkdir(parents=True, exist_ok=True)
    return resolved_dir


_REGISTRY_LOCK = threading.Lock()


def get_projects_registry_path() -> Path:
    """Return `<veriment_home>/projects.json` path (respecting `VERIMENT_HOME`)."""
    return resolve_veriment_home() / "projects.json"


def _load_registry_doc() -> Dict[str, Any]:
    reg_path = get_projects_registry_path()
    doc = _safe_read_json(reg_path)
    if doc and isinstance(doc.get("projects"), list):
        return doc
    return {"schema_version": 1, "updated_at_utc": _utc_now_iso(), "projects": []}


def _norm_path_key(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def _is_safe_project_id(raw: str) -> bool:
    if not raw or not isinstance(raw, str):
        return False
    if any(tok in raw for tok in ("/", "\\", "..", "\x00")):
        return False
    return _sanitize_id(raw, "") == raw


def _read_system_yaml_meta(project_root: Path) -> Dict[str, str]:
    manifest = project_root / "system.yaml"
    if not manifest.is_file():
        return {}
    try:
        from env_core.fast_yaml import load_yaml_file

        data = load_yaml_file(manifest, copy_result=False) or {}
        if isinstance(data, dict):
            proj = data.get("project") or {}
            if isinstance(proj, dict):
                return {
                    "id": str(proj.get("id") or "").strip(),
                    "name": str(proj.get("name") or "").strip(),
                    "domain": str(proj.get("domain") or "").strip(),
                    "description": str(proj.get("description") or "").strip(),
                }
    except Exception:
        pass
    return {}


def register_project(
    project_root: str | Path,
    *,
    project_id: Optional[str] = None,
    name: Optional[str] = None,
    domain: Optional[str] = None,
    tags: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Register or update a hardware project in `<veriment_home>/projects.json` atomically."""
    root = Path(project_root).expanduser().resolve()
    if root.is_file():
        root = root.parent
    from env_core import project_git

    said = project_git.started_text(project_git.start(root))
    if said:
        print(said, file=sys.stderr)
    yaml_meta = _read_system_yaml_meta(root)
    live_dir = resolve_project_live_dir(root, create=False)
    now_iso = _utc_now_iso()

    with _REGISTRY_LOCK:
        doc = _load_registry_doc()
        projects: List[Dict[str, Any]] = [p for p in (doc.get("projects") or []) if isinstance(p, dict)]

        norm_target = _norm_path_key(root)
        existing_idx: Optional[int] = None
        existing_entry: Optional[Dict[str, Any]] = None
        for idx, entry in enumerate(projects):
            raw_r = entry.get("root")
            if raw_r and _norm_path_key(Path(str(raw_r))) == norm_target:
                existing_idx = idx
                existing_entry = entry
                break

        if project_id:
            desired_id = _sanitize_id(project_id, "project")
        elif existing_entry and existing_entry.get("id"):
            desired_id = str(existing_entry["id"])
        else:
            desired_id = _sanitize_id(yaml_meta.get("id") or root.name, "project").lower()

        used_ids = {
            str(e.get("id"))
            for i, e in enumerate(projects)
            if i != existing_idx and e.get("id")
        }
        pid = desired_id
        if pid in used_ids:
            suffix = 2
            while f"{desired_id}_{suffix}" in used_ids:
                suffix += 1
            pid = f"{desired_id}_{suffix}"

        eff_name = (
            str(name).strip()
            if name
            else (yaml_meta.get("name") or (existing_entry or {}).get("name") or root.name)
        )
        eff_domain = (
            str(domain).strip()
            if domain
            else (yaml_meta.get("domain") or (existing_entry or {}).get("domain") or "general")
        )
        eff_tags = (
            [str(t).strip() for t in tags if str(t).strip()]
            if tags is not None
            else list((existing_entry or {}).get("tags") or [])
        )

        entry_out: Dict[str, Any] = {
            "id": pid,
            "name": eff_name,
            "root": str(root),
            "domain": eff_domain,
            "live_dir": str(live_dir),
            "has_system_yaml": (root / "system.yaml").is_file(),
            "tags": eff_tags,
            "registered_at_utc": (existing_entry or {}).get("registered_at_utc") or now_iso,
            "updated_at_utc": now_iso,
        }

        if existing_idx is not None:
            projects[existing_idx] = entry_out
        else:
            projects.append(entry_out)

        doc["schema_version"] = 1
        doc["updated_at_utc"] = now_iso
        doc["projects"] = projects
        _atomic_write_json(get_projects_registry_path(), doc)

    enriched = dict(entry_out)
    enriched["exists"] = root.is_dir()
    return enriched


def list_registered_projects(*, include_missing: bool = True) -> List[Dict[str, Any]]:
    """Return registered projects from `<veriment_home>/projects.json`."""
    doc = _load_registry_doc()
    out: List[Dict[str, Any]] = []
    for raw in doc.get("projects") or []:
        if not isinstance(raw, dict):
            continue
        pid = str(raw.get("id") or "")
        root_str = str(raw.get("root") or "")
        if not pid or not root_str or not _is_safe_project_id(pid):
            continue
        root_p = Path(root_str).expanduser()
        exists = root_p.is_dir()
        if not include_missing and not exists:
            continue
        entry = dict(raw)
        entry["exists"] = exists
        entry["has_system_yaml"] = (root_p / "system.yaml").is_file() if exists else False
        out.append(entry)
    return out


def get_project_entry(project_id: str) -> Optional[Dict[str, Any]]:
    """Strict allowlist lookup for a registered project ID from `<veriment_home>/projects.json`."""
    if not _is_safe_project_id(project_id):
        return None
    for entry in list_registered_projects(include_missing=True):
        if entry.get("id") == project_id:
            return entry
    return None


def unregister_project(project_id: str) -> bool:
    """Remove a project entry by ID from `<veriment_home>/projects.json`."""
    if not _is_safe_project_id(project_id):
        return False
    with _REGISTRY_LOCK:
        doc = _load_registry_doc()
        projects = [p for p in (doc.get("projects") or []) if isinstance(p, dict)]
        kept = [p for p in projects if p.get("id") != project_id]
        if len(kept) == len(projects):
            return False
        doc["projects"] = kept
        doc["updated_at_utc"] = _utc_now_iso()
        _atomic_write_json(get_projects_registry_path(), doc)
    return True


def resolve_live_dir(explicit: Optional[str | Path] = None) -> Path:
    """Resolve the shared Veriment live-viewer directory across CLI, solvers, and MCP server."""
    if explicit is not None and str(explicit).strip():
        p = Path(explicit).expanduser().resolve()
    elif os.environ.get("VERIMENT_LIVE_DIR", "").strip():
        p = Path(os.environ["VERIMENT_LIVE_DIR"]).expanduser().resolve()
    else:
        p = (resolve_veriment_home() / "live").resolve()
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
    tmp_npz = npz_p.parent / f".{npz_p.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp_npz, "wb") as fh:
            np.savez(
                fh,
                v=np.asarray(mesh.vertices, dtype=np.float32),
                f=np.asarray(mesh.faces, dtype=np.uint32),
            )
        _replace_with_retry(tmp_npz, npz_p)
    except Exception:
        tmp_npz.unlink(missing_ok=True)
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
            h.update(v)
        if len(f) > 0:
            h.update(f)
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
        tmp_cp = cp.parent / f".{cp.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            arrays: Dict[str, np.ndarray] = {}
            for k, m in out.items():
                arrays[f"{k}__v"] = np.asarray(m.vertices, dtype=np.float32)
                arrays[f"{k}__f"] = np.asarray(m.faces, dtype=np.uint32)
            with open(tmp_cp, "wb") as fh:
                np.savez(fh, **arrays)
            _replace_with_retry(tmp_cp, cp)
            _atomic_write_json(meta_p, curr_fp)
        except Exception:
            tmp_cp.unlink(missing_ok=True)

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

    need_bounds = bed_size_xy is not None

    def _pack_one(item: Tuple[int, str, trimesh.Trimesh, List[float], Optional[str]]) -> Tuple[int, str, Optional[str], Dict[str, Any], Optional[np.ndarray], Optional[np.ndarray]]:
        slot, name, raw_mesh, rgb, ckey = item
        mesh = decimate_cad_for_viewer(raw_mesh, max_faces=viewer_max_faces) if viewer_max_faces else raw_mesh
        bmin, bmax = (mesh.bounds[0], mesh.bounds[1]) if need_bounds else (None, None)
        use_idx = fast_indexed or (len(mesh.faces) > 12000)
        if use_idx:
            verts = np.asarray(mesh.vertices, dtype=np.float32)
            faces = np.asarray(mesh.faces, dtype=np.uint32)
            # Omit normals & gzip-compress indexed meshes >1.2k tris (~5-7x smaller via 16-bit SoA + shuffled u16!)
            if len(mesh.faces) > 1200:
                q_b64, p_min, p_span = _pack_q16_soa_gz_b64(verts)
                b_dict: Dict[str, Any] = {
                    "name": str(name),
                    "color_rgb": [float(c) for c in rgb[:3]],
                    "alpha": 1.0,
                    "show_edges": show_edges,
                    "edge_angle_deg": 35,
                    "positions_q16_gz_b64": q_b64,
                    "pos_min": p_min,
                    "pos_span": p_span,
                }
                if len(verts) <= 65535 and (len(faces) == 0 or int(faces.max()) <= 65535):
                    b_dict["indices_u16_shuf_gz_b64"] = _pack_u16_shuf_gz_b64(faces.ravel())
                else:
                    b_dict["indices_gz_b64"] = _u32_gz_b64(faces.ravel())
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
        return slot, str(name), ckey, b_dict, bmin, bmax

    ordered_results: Dict[int, Tuple[Dict[str, Any], Optional[np.ndarray], Optional[np.ndarray]]] = {}
    pending: List[Tuple[int, str, trimesh.Trimesh, List[float], Optional[str]]] = []

    for idx, (name, raw_mesh) in enumerate(meshes.items()):
        if raw_mesh is None or len(raw_mesh.faces) == 0:
            continue
        rgb = list(colors[name]) if (colors and name in colors) else _PALETTE_RGB[idx % len(_PALETTE_RGB)]
        # Reuse pre-gzipped body entry across iterations when geometry + color are unchanged!
        ckey = None
        if body_pack_cache is not None:
            v_r = np.ascontiguousarray(raw_mesh.vertices, dtype=np.float32)
            f_r = np.ascontiguousarray(raw_mesh.faces, dtype=np.uint32)
            eff_max = viewer_max_faces if (viewer_max_faces and len(raw_mesh.faces) > viewer_max_faces) else None
            h = hashlib.blake2b(digest_size=8)
            h.update(
                f"q16s:{len(v_r)}:{len(f_r)}:{eff_max}:{rgb[:3]}:{bool(show_edges)}:{bool(fast_indexed)}:{float(crease_angle_deg):.4f}".encode(
                    "ascii"
                )
            )
            h.update(v_r)
            h.update(f_r)
            ckey = h.hexdigest()
            cached = body_pack_cache.get(str(name))
            if cached and cached[0] == ckey:
                bmin, bmax = (raw_mesh.bounds[0], raw_mesh.bounds[1]) if need_bounds else (None, None)
                ordered_results[idx] = (dict(cached[1]), bmin, bmax)
                continue
        pending.append((idx, str(name), raw_mesh, rgb, ckey))

    if len(pending) >= 3:
        max_workers = min(8, os.cpu_count() or 4, len(pending))
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            packed_list = list(ex.map(_pack_one, pending))
    else:
        packed_list = [_pack_one(it) for it in pending]

    for slot, bname, ckey, b_dict, bmin, bmax in packed_list:
        ordered_results[slot] = (b_dict, bmin, bmax)
        if body_pack_cache is not None and ckey is not None:
            body_pack_cache[bname] = (ckey, dict(b_dict))

    bodies: List[Dict[str, Any]] = []
    all_mins: List[np.ndarray] = []
    all_maxs: List[np.ndarray] = []
    for slot in sorted(ordered_results):
        b_dict, bmin, bmax = ordered_results[slot]
        bodies.append(b_dict)
        if bmin is not None and bmax is not None:
            all_mins.append(bmin)
            all_maxs.append(bmax)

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
    stress_limit_mpa: Optional[float] = None,
    deflection_limit_mm: Optional[float] = None,
    readout: Optional[Sequence[Dict[str, Any]]] = None,
    method: Optional[Dict[str, str]] = None,
    hand: Optional[Sequence[Dict[str, Any]]] = None,
    compress: Optional[bool] = None,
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
    use_gz = bool(compress) if compress is not None else (len(surf_pos) >= 2000)

    body: Dict[str, Any] = {
        "name": str(part_name),
        "color_rgb": [0.73, 0.77, 0.82],
        "alpha": 1.0,
        "show_edges": True,
        "edge_angle_deg": 32,
        **({
            "positions_gz_b64": _f32_gz_b64(surf_pos),
            "normals_gz_b64": _f32_gz_b64(surf_nrm),
            "indices_gz_b64": _u32_gz_b64(compact_tris.ravel()),
        } if use_gz else {
            "positions_b64": _f32_b64(surf_pos),
            "normals_b64": _f32_b64(surf_nrm),
            "indices_b64": _u32_b64(compact_tris.ravel()),
        }),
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
            ("values_gz_b64" if use_gz else "values_b64"): (_f32_gz_b64(vm_surf) if use_gz else _f32_b64(vm_surf)),
        }
        if stress_limit_mpa is not None:
            body["result_field"]["limit"] = float(stress_limit_mpa)

    if disp_mm is not None and len(disp_mm) == len(coords_arr):
        disp_surf = np.asarray(disp_mm[uniq_nodes], dtype=np.float32)
        u_max = float(np.max(np.linalg.norm(disp_surf, axis=1))) if len(disp_surf) else 0.0
        exag = min(200.0, max(1.0, (0.12 * span) / max(u_max, 1e-6))) if u_max > 1e-7 else 0.0
        body["disp_gz_b64" if use_gz else "disp_b64"] = _f32_gz_b64(disp_surf) if use_gz else _f32_b64(disp_surf)
        body["default_disp_scale"] = round(float(exag), 1)
        if has_result:
            disp_mag = np.linalg.norm(disp_surf, axis=1)
            defl: Dict[str, Any] = {
                "name": "Deflection",
                "unit": "mm",
                "cmap": "viridis",
                "vmin": 0.0,
                "vmax": max(u_max, 1e-9),
                ("values_gz_b64" if use_gz else "values_b64"): (_f32_gz_b64(disp_mag) if use_gz else _f32_b64(disp_mag)),
            }
            if deflection_limit_mm is not None:
                defl["limit"] = float(deflection_limit_mm)
            body["result_fields"] = [body["result_field"], defl]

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
        "readout": list(readout or []),
        "method": how.clean(method),
        "hand": how.clean_hand(hand),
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
    hotspots: Optional[Sequence[Dict[str, Any]]] = None,
    readout: Optional[Sequence[Dict[str, Any]]] = None,
    method: Optional[Dict[str, str]] = None,
    hand: Optional[Sequence[Dict[str, Any]]] = None,
    compress: Optional[bool] = None,
) -> Dict[str, Any]:
    """Build a 3D CFD Setup (domain + inlet arrows) & Result (surface Cp + streamlines) scene."""
    verts = np.asarray(hull_mesh.vertices, dtype=np.float32)
    faces = np.asarray(hull_mesh.faces, dtype=np.uint32)
    nrms = np.asarray(hull_mesh.vertex_normals, dtype=np.float32)
    use_gz = bool(compress) if compress is not None else (len(verts) >= 2000)

    body: Dict[str, Any] = {
        "name": part_name,
        "color_rgb": [0.72, 0.76, 0.82],
        "alpha": 1.0,
        "show_edges": False,
        **({
            "positions_gz_b64": _f32_gz_b64(verts),
            "normals_gz_b64": _f32_gz_b64(nrms),
            "indices_gz_b64": _u32_gz_b64(faces.ravel()),
        } if use_gz else {
            "positions_b64": _f32_b64(verts),
            "normals_b64": _f32_b64(nrms),
            "indices_b64": _u32_b64(faces.ravel()),
        }),
    }
    if cp_vertices is not None and len(cp_vertices) == len(verts):
        cp_arr = np.nan_to_num(np.asarray(cp_vertices, dtype=np.float32))
        body["result_field"] = {
            "name": "Surface Pressure Cp",
            "unit": "Cp",
            "cmap": "coolwarm",
            "vmin": -1.0,
            "vmax": 1.0,
            ("values_gz_b64" if use_gz else "values_b64"): (_f32_gz_b64(cp_arr) if use_gz else _f32_b64(cp_arr)),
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
        "result_overlays": {"streamlines": list(streamlines or []), "hotspots": list(hotspots or [])},
        "readout": list(readout or []),
        "method": how.clean(method),
        "hand": how.clean_hand(hand),
    }


def interpolate_to_vertices(
    src_xyz: np.ndarray, src_values: np.ndarray, vertices: np.ndarray, *, k: int = 4
) -> np.ndarray:
    """Inverse-distance interpolate solver samples (e.g. CFD face centres) onto viewer mesh vertices."""
    from scipy.spatial import cKDTree

    src = np.asarray(src_xyz, dtype=np.float64)
    val = np.asarray(src_values, dtype=np.float64)
    if len(src) == 0 or len(src) != len(val):
        raise ValueError("interpolate_to_vertices needs matching, non-empty samples and values")
    kk = min(int(k), len(src))
    dist, idx = cKDTree(src).query(np.asarray(vertices, dtype=np.float64), k=kk)
    if kk == 1:
        return val[idx].astype(np.float32)
    w = 1.0 / np.maximum(dist, 1e-9) ** 2
    return (np.sum(w * val[idx], axis=1) / np.sum(w, axis=1)).astype(np.float32)


def trace_streamlines(
    points: np.ndarray,
    velocity: np.ndarray,
    seeds: np.ndarray,
    *,
    ref_speed: float,
    step: float,
    max_steps: int = 320,
    out_scale: float = 1.0,
) -> List[Dict[str, Any]]:
    """Trace steady streamlines (midpoint rule) through a scattered solver velocity field.

    `points`/`seeds`/`step` share one length unit; returned lines are multiplied by `out_scale`.
    A line ends where it leaves the sampled region or the flow stalls. Colored by |U|/U_ref.
    """
    from scipy.spatial import cKDTree

    pts = np.asarray(points, dtype=np.float64)
    vel = np.asarray(velocity, dtype=np.float64)
    tree = cKDTree(pts)
    lo, hi = pts.min(axis=0), pts.max(axis=0)

    def sample(x: np.ndarray) -> np.ndarray:
        d, i = tree.query(x, k=min(6, len(pts)))
        w = 1.0 / np.maximum(d, 1e-9) ** 2
        return np.einsum("ij,ijk->ik", w, vel[i]) / np.sum(w, axis=1)[:, None]

    x = np.array(seeds, dtype=np.float64).reshape(-1, 3)
    alive = np.ones(len(x), dtype=bool)
    paths: List[List[np.ndarray]] = [[] for _ in x]
    speeds: List[List[float]] = [[] for _ in x]
    for _ in range(int(max_steps)):
        ids = np.flatnonzero(alive)
        if len(ids) == 0:
            break
        u1 = sample(x[ids])
        s1 = np.linalg.norm(u1, axis=1)
        for n, i in enumerate(ids):
            paths[i].append(x[i].copy())
            speeds[i].append(float(s1[n]) / max(ref_speed, 1e-9))
        u2 = sample(x[ids] + 0.5 * step * u1 / np.maximum(s1, 1e-12)[:, None])
        s2 = np.linalg.norm(u2, axis=1)
        x[ids] += step * u2 / np.maximum(s2, 1e-12)[:, None]
        inside = np.all((x[ids] >= lo) & (x[ids] <= hi), axis=1)
        alive[ids] = inside & (s2 > 0.01 * ref_speed)

    out: List[Dict[str, Any]] = []
    for path, spd in zip(paths, speeds):
        if len(path) < 8:
            continue
        out.append(
            {
                "points_b64": _f32_b64(np.asarray(path) * out_scale),
                "scalars_b64": _f32_b64(np.asarray(spd)),
                "vmin": 0.0,
                "vmax": 1.4,
                "cmap": "turbo",
                "name": "Speed / free stream",
            }
        )
    return out


def build_pcb_thermal_scene(
    *,
    scene_id: str,
    title: str,
    xs: np.ndarray,
    ys: np.ndarray,
    temp_maps_c: Dict[str, np.ndarray],
    thickness_mm: float = 1.6,
    t_amb_c: float = 25.0,
    temp_limit_c: Optional[float] = None,
    hotspot_xy: Optional[Sequence[float]] = None,
    readout: Optional[Sequence[Dict[str, Any]]] = None,
    method: Optional[Dict[str, str]] = None,
    hand: Optional[Sequence[Dict[str, Any]]] = None,
    caption: str = "",
) -> Dict[str, Any]:
    """Build a solid board colored by solved temperature, one body per copper layer (Explode separates them).

    Cells outside the board outline or in cutouts are NaN in the solver maps, and are left out of the solid.
    KiCad's Y axis points down, so it is flipped to view the top side right way round.
    """
    x = np.asarray(xs, dtype=np.float64)
    y = -np.asarray(ys, dtype=np.float64)
    names = list(temp_maps_c)
    if not names:
        raise ValueError("build_pcb_thermal_scene requires at least one layer map")
    slab = float(thickness_mm) / len(names)
    all_t = np.concatenate([np.asarray(temp_maps_c[n], dtype=np.float64).ravel() for n in names])
    t_max = float(np.nanmax(all_t))
    ny, nx = np.asarray(temp_maps_c[names[0]]).shape
    gx, gy = np.meshgrid(x, y)
    nid = np.arange(nx * ny).reshape(ny, nx)

    bodies: List[Dict[str, Any]] = []
    for li, name in enumerate(names):
        t = np.asarray(temp_maps_c[name], dtype=np.float64)
        ok = np.isfinite(t)
        cell = ok[:-1, :-1] & ok[:-1, 1:] & ok[1:, :-1] & ok[1:, 1:]
        cy, cx = np.nonzero(cell)
        if len(cy) == 0:
            continue
        a, b, c, d = nid[cy, cx], nid[cy, cx + 1], nid[cy + 1, cx + 1], nid[cy + 1, cx]
        n = nx * ny
        # +Y is flipped, so a->d->c->b is counter-clockwise seen from +Z
        top = np.vstack([np.c_[a, d, c], np.c_[a, c, b]])
        bot = top[:, ::-1] + n
        # Close the sides wherever an edge belongs to only one top triangle
        e = np.vstack([top[:, [0, 1]], top[:, [1, 2]], top[:, [2, 0]]])
        key = np.sort(e, axis=1)
        _, inv, cnt = np.unique(key[:, 0] * n + key[:, 1], return_inverse=True, return_counts=True)
        rim = e[cnt[inv] == 1]
        side = np.vstack([np.c_[rim[:, 0], rim[:, 0] + n, rim[:, 1] + n], np.c_[rim[:, 0], rim[:, 1] + n, rim[:, 1]]])
        z1 = float(thickness_mm) - li * slab
        verts = np.vstack([np.c_[gx.ravel(), gy.ravel(), np.full(n, z1)], np.c_[gx.ravel(), gy.ravel(), np.full(n, z1 - slab)]])
        vals = np.tile(np.nan_to_num(t, nan=float(t_amb_c)).ravel(), 2)
        faces = np.vstack([top, bot, side])
        used, inv_f = np.unique(faces.ravel(), return_inverse=True)
        faces, verts, vals = inv_f.reshape(-1, 3), verts[used], vals[used]
        normals = np.asarray(trimesh.Trimesh(verts, faces, process=False).vertex_normals, dtype=np.float32)
        use_gz = len(verts) >= 2000
        fld: Dict[str, Any] = {
            "name": "Temperature",
            "unit": "°C",
            "cmap": "inferno",
            "vmin": float(t_amb_c),
            "vmax": max(t_max, float(t_amb_c) + 1.0),
            ("values_gz_b64" if use_gz else "values_b64"): (_f32_gz_b64(vals) if use_gz else _f32_b64(vals)),
        }
        if temp_limit_c is not None:
            fld["limit"] = float(temp_limit_c)
        bodies.append(
            {
                "name": str(name),
                "color_rgb": [0.10, 0.42, 0.24],
                "alpha": 1.0,
                "show_edges": True,
                "edge_angle_deg": 60,
                **({
                    "positions_gz_b64": _f32_gz_b64(verts),
                    "normals_gz_b64": _f32_gz_b64(normals),
                    "indices_gz_b64": _u32_gz_b64(faces.ravel()),
                } if use_gz else {
                    "positions_b64": _f32_b64(verts),
                    "normals_b64": _f32_b64(normals),
                    "indices_b64": _u32_b64(faces.ravel()),
                }),
                "explode_dir": [0.0, 0.0, 1.0 - 2.0 * li / max(len(names) - 1, 1)],
                "result_field": fld,
            }
        )
    hot = []
    if hotspot_xy is not None:
        hot.append(
            {
                "id": "hs_1",
                "xyz": [float(hotspot_xy[0]), -float(hotspot_xy[1]), float(thickness_mm)],
                "label": f"{t_max:.1f} °C",
                "severity": "critical" if temp_limit_c is not None and t_max > temp_limit_c else "warn",
            }
        )
    return {
        "schema": SCENE_SCHEMA,
        "scene_id": _sanitize_id(scene_id, "pcb_thermal"),
        "title": title,
        "kind": "pcb_thermal",
        "units": "mm",
        "up_axis": "Z",
        "default_layer": "result",
        "caption": caption,
        "bodies": bodies,
        "setup": {},
        "result_overlays": {"hotspots": hot},
        "readout": list(readout or []),
        "method": how.clean(method),
        "hand": how.clean_hand(hand),
    }


# ==============================================================================
# 2. Live Session Streaming Hub (Atomic File Channel for Open Side Pane)
# ==============================================================================

_HUB_LOCKS_META = threading.Lock()
_HUB_LOCKS: Dict[str, threading.RLock] = {}


def _hub_lock_for(live_dir: Path) -> threading.RLock:
    key = os.path.normcase(str(live_dir.resolve()))
    with _HUB_LOCKS_META:
        lk = _HUB_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _HUB_LOCKS[key] = lk
        return lk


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
        self._lock = _hub_lock_for(self.live_dir)

    def _load_state_raw(self) -> Dict[str, Any]:
        doc = _safe_read_json(self.state_path)
        if doc is not None:
            return doc
        return {
            "seq": 0,
            "updated_at_utc": _utc_now_iso(),
            "session_title": "Veriment Live Workbench",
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
        with self._lock:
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
        with self._lock:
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
        scene_path = self.scenes_dir / f"{sid}.json"
        _atomic_write_json(scene_path, scene_copy)
        _write_scene_meta_sidecar(
            self.scenes_dir,
            sid,
            scene_copy,
            label=str(label),
            badge=str(badge),
            scene_path=scene_path,
        )

        with self._lock:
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

        with self._lock:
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
        doc = _safe_read_json(self.control_path)
        if doc is not None:
            return doc
        return {"pause_at_setup": False, "setup_action": None, "setup_scene_id": None}

    def set_control(
        self,
        *,
        pause_at_setup: Optional[bool] = None,
        setup_action: Optional[str] = None,
        setup_scene_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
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
                doc = _safe_read_json(p)
                if doc is not None:
                    return doc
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

    @classmethod
    def for_project(cls, project_root: str | Path) -> "LiveSessionHub":
        """Create a LiveSessionHub backed by a project's git-common-dir live directory."""
        return cls(live_dir=resolve_project_live_dir(project_root))


# ==============================================================================
# 3. Atomic Per-Track Multi-Chat Live State (`chats/`, `canvas2d/`, `steer/`, `handoff.json`)
# ==============================================================================

_HEAD_STR_RE = {
    "scene_id": re.compile(r'"scene_id"\s*:\s*"([^"\\]{1,128})"'),
    "title": re.compile(r'"title"\s*:\s*"([^"\\]{1,256})"'),
    "kind": re.compile(r'"kind"\s*:\s*"([^"\\]{1,64})"'),
    "caption": re.compile(r'"caption"\s*:\s*"([^"\\]{1,320})"'),
}


def _write_scene_meta_sidecar(
    scenes_dir: Path,
    sid: str,
    scene: Dict[str, Any],
    *,
    label: Optional[str] = None,
    badge: str = "",
    scene_path: Optional[Path] = None,
) -> Dict[str, Any]:
    size_bytes = 0
    mtime = time.time()
    if scene_path is not None and scene_path.is_file():
        try:
            st = scene_path.stat()
            size_bytes = int(st.st_size)
            mtime = float(st.st_mtime)
        except OSError:
            pass
    meta = {
        "scene_id": sid,
        "id": sid,
        "title": str(scene.get("title") or label or sid),
        "label": str(label or scene.get("title") or sid),
        "kind": str(scene.get("kind") or "cad"),
        "caption": str(scene.get("caption") or ""),
        "badge": str(badge or ""),
        "body_count": len(scene.get("bodies") or []) if isinstance(scene.get("bodies"), list) else 0,
        "size_bytes": size_bytes,
        "updated_at_utc": _utc_now_iso(),
        "updated_ts": mtime,
    }
    _atomic_write_json(scenes_dir / f"{sid}.meta.json", meta)
    return meta


def publish_project_scene3d(
    live_dir: str | Path,
    scene_id: str,
    scene: Dict[str, Any],
    *,
    label: Optional[str] = None,
    badge: str = "",
) -> Dict[str, Any]:
    """Atomically publish a single 3D scene (`scenes/<id>.json` + `.meta.json`) with zero shared-file contention."""
    ld = Path(live_dir).expanduser().resolve()
    scenes_dir = ld / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    sid = _sanitize_id(scene_id, "scene3d")
    scene_copy = dict(scene)
    scene_copy["scene_id"] = sid
    scene_path = scenes_dir / f"{sid}.json"
    _atomic_write_json(scene_path, scene_copy)
    return _write_scene_meta_sidecar(
        scenes_dir,
        sid,
        scene_copy,
        label=label,
        badge=badge,
        scene_path=scene_path,
    )


def publish_chat_track(
    live_dir: str | Path,
    chat_id: str,
    *,
    host: str,
    discipline: str,
    status: str,
    now: str,
    next_step: str = "",
    title: str = "",
    branch: str = "",
    worktree: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically write an isolated per-chat status file (`chats/<safe_id>.json`)."""
    ld = Path(live_dir).expanduser().resolve()
    safe_id = _sanitize_id(chat_id, "chat")
    now_ts = time.time()
    payload: Dict[str, Any] = {
        "id": safe_id,
        "chat_id": safe_id,
        "raw_chat_id": str(chat_id),
        "host": str(host),
        "discipline": str(discipline),
        "track": str(discipline),
        "label": str(title).strip() if title else f"{host} · {discipline}".strip(" ·"),
        "status": str(status),
        "phase": str(now or status),
        "now": str(now),
        "next_step": str(next_step or ""),
        "title": str(title or ""),
        "branch": str(branch or ""),
        "worktree": str(worktree or ""),
        "meta": dict(meta or {}),
        "updated_at_utc": _utc_now_iso(),
        "updated_ts": now_ts,
    }
    _atomic_write_json(ld / "chats" / f"{safe_id}.json", payload)
    return payload


def publish_canvas2d(
    live_dir: str | Path,
    cid: str,
    *,
    label: str,
    kind: str,
    html_path: Optional[str | Path] = None,
    svg: Optional[str] = None,
    image_path: Optional[str | Path] = None,
    layers: Optional[Sequence[Dict[str, Any]]] = None,
    badge: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically publish a 2D canvas item (`canvas2d/<safe_id>.json` + compact `.meta.json`)."""
    ld = Path(live_dir).expanduser().resolve()
    cdir = ld / "canvas2d"
    cdir.mkdir(parents=True, exist_ok=True)
    safe_id = _sanitize_id(cid, "canvas2d")

    resolved_html = str(Path(html_path).expanduser().resolve()) if html_path else None
    resolved_img = str(Path(image_path).expanduser().resolve()) if image_path else None
    src_uri: Optional[str] = None
    if resolved_img and Path(resolved_img).is_file():
        try:
            from env_core.review_widget import encode_webp_data_uri

            src_uri = encode_webp_data_uri(resolved_img, max_width=1440, quality=86)
        except Exception:
            src_uri = None

    resolved_layers: List[Dict[str, Any]] = []
    for ly in (layers or []):
        if not isinstance(ly, dict):
            continue
        ly_out = dict(ly)
        if ly_out.get("image_path") and not ly_out.get("src"):
            ly_p = Path(str(ly_out["image_path"])).expanduser().resolve()
            ly_out["image_path"] = str(ly_p)
            if ly_p.is_file():
                try:
                    from env_core.review_widget import encode_webp_data_uri

                    ly_out["src"] = encode_webp_data_uri(ly_p, max_width=1440, quality=86)
                except Exception:
                    pass
        if ly_out.get("html_path"):
            ly_out["html_path"] = str(Path(str(ly_out["html_path"])).expanduser().resolve())
        resolved_layers.append(ly_out)

    now_iso = _utc_now_iso()
    now_ts = time.time()
    payload: Dict[str, Any] = {
        "id": safe_id,
        "label": str(label),
        "kind": str(kind),
        "html_path": resolved_html,
        "svg": svg if svg is not None else None,
        "image_path": resolved_img,
        "src": src_uri,
        "layers": resolved_layers,
        "badge": str(badge or ""),
        "meta": dict(meta or {}),
        "updated_at_utc": now_iso,
        "updated_ts": now_ts,
    }
    _atomic_write_json(cdir / f"{safe_id}.json", payload)

    meta_summary: Dict[str, Any] = {
        "id": safe_id,
        "label": str(label),
        "kind": str(kind),
        "html_path": resolved_html,
        "image_path": resolved_img,
        "has_svg": bool(svg),
        "has_src": bool(src_uri),
        "layer_count": len(resolved_layers),
        "badge": str(badge or ""),
        "meta": dict(meta or {}),
        "updated_at_utc": now_iso,
        "updated_ts": now_ts,
    }
    _atomic_write_json(cdir / f"{safe_id}.meta.json", meta_summary)
    return payload


def write_steer_note(
    live_dir: str | Path,
    *,
    message: str,
    target_chat: str = "",
    discipline: str = "",
    pick: Optional[Dict[str, Any]] = None,
    action: str = "steer",
    project_id: str = "",
    author: str = "user",
) -> Dict[str, Any]:
    """Atomically enqueue a steer note in `steer/<ts>_<rand>.json` for hook/agent pickup."""
    ld = Path(live_dir).expanduser().resolve()
    now_ts = time.time()
    ts_ms = int(now_ts * 1000)
    rand_hex = secrets.token_hex(4)
    note_id = f"{ts_ms}_{rand_hex}"
    payload: Dict[str, Any] = {
        "id": note_id,
        "action": str(action or "steer"),
        "message": str(message or ""),
        "target_chat": str(target_chat or ""),
        "discipline": str(discipline or ""),
        "pick": pick,
        "project_id": str(project_id or ""),
        "author": str(author or "user"),
        "created_at_utc": _utc_now_iso(),
        "created_ts": now_ts,
        "status": "pending",
    }
    _atomic_write_json(ld / "steer" / f"{note_id}.json", payload)
    return payload


def consume_steer_notes(
    live_dir: str | Path,
    *,
    discipline: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Read and atomically move matching steer notes to `steer/consumed/` (exactly-once delivery)."""
    ld = Path(live_dir).expanduser().resolve()
    steer_dir = ld / "steer"
    if not steer_dir.is_dir():
        return []
    consumed_dir = steer_dir / "consumed"
    consumed_dir.mkdir(parents=True, exist_ok=True)

    want_disc = str(discipline).strip().lower() if discipline else ""
    want_chat_raw = str(chat_id).strip() if chat_id else ""
    want_chat_safe = _sanitize_id(want_chat_raw, "") if want_chat_raw else ""

    candidates: List[Path] = []
    try:
        with os.scandir(steer_dir) as it:
            for ent in it:
                if ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith("."):
                    candidates.append(Path(ent.path))
    except OSError:
        return []

    candidates.sort(key=lambda p: p.name)
    consumed: List[Dict[str, Any]] = []
    for src in candidates:
        note = _safe_read_json(src)
        if not note:
            continue
        note_target = str(note.get("target_chat") or "").strip()
        note_disc = str(note.get("discipline") or "").strip().lower()

        if want_chat_raw and note_target:
            if note_target != want_chat_raw and _sanitize_id(note_target, "") != want_chat_safe:
                continue
        if want_disc and note_disc:
            if note_disc != want_disc:
                continue

        dst = consumed_dir / src.name
        # Cross-thread AND cross-process exact-once atomic claim (Win32 CREATE_NEW / POSIX O_EXCL).
        # Note: Windows MoveFileExW/os.replace can return success to two concurrent threads racing
        # on the same src->dst handle, whereas O_CREAT|O_EXCL guarantees a single winner kernel-wide.
        try:
            fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except (FileExistsError, OSError):
            continue

        moved = False
        for attempt in range(8):
            try:
                os.replace(src, dst)
                moved = True
                break
            except PermissionError:
                time.sleep(0.005 * (attempt + 1))
            except FileNotFoundError:
                moved = True
                break
            except OSError:
                break
        if not moved:
            try:
                dst.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
                src.unlink(missing_ok=True)
            except OSError:
                pass
        with _META_CACHE_LOCK:
            _META_CACHE.pop(str(src), None)

        note_copy = dict(note)
        note_copy["status"] = "consumed"
        note_copy["consumed_at_utc"] = _utc_now_iso()
        consumed.append(note_copy)
    return consumed


def write_handoff(
    live_dir: str | Path,
    *,
    host: str,
    summary: str,
    next_steps: Sequence[str] | str,
    open_fails: int = 0,
    active_scene_id: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically write the project-level cross-host `handoff.json`."""
    ld = Path(live_dir).expanduser().resolve()
    if isinstance(next_steps, str):
        steps_list = [next_steps] if next_steps.strip() else []
    else:
        steps_list = [str(s) for s in (next_steps or []) if str(s).strip()]

    payload: Dict[str, Any] = {
        "host": str(host),
        "summary": str(summary),
        "next_steps": steps_list,
        "open_fails": int(open_fails),
        "active_scene_id": str(active_scene_id) if active_scene_id else None,
        "meta": dict(meta or {}),
        "updated_at_utc": _utc_now_iso(),
        "updated_ts": time.time(),
    }
    _atomic_write_json(ld / "handoff.json", payload)
    return payload


def _extract_scene_meta_fast(
    scene_path: Path,
    scenes_dir: Path,
    slide_hints: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Extract 3D scene metadata without parsing multi-megabyte base64 mesh payloads."""
    sid = scene_path.stem
    try:
        st = scene_path.stat()
        mtime = float(st.st_mtime)
        size_bytes = int(st.st_size)
    except OSError:
        return {"scene_id": sid, "id": sid, "title": sid, "label": sid, "kind": "cad", "size_bytes": 0, "updated_ts": 0.0}

    sidecar = scenes_dir / f"{sid}.meta.json"
    if sidecar.is_file():
        try:
            sc_st = sidecar.stat()
            if sc_st.st_mtime >= mtime - 0.05:
                meta = _read_small_json_cached(sidecar, sc_st)
                if meta:
                    meta.setdefault("scene_id", sid)
                    meta.setdefault("id", sid)
                    meta["size_bytes"] = size_bytes
                    meta["updated_ts"] = max(float(meta.get("updated_ts") or 0.0), mtime)
                    return meta
        except OSError:
            pass

    hint = slide_hints.get(sid)
    if hint:
        return {
            "scene_id": sid,
            "id": sid,
            "title": str(hint.get("label") or sid),
            "label": str(hint.get("label") or sid),
            "kind": str(hint.get("kind") or "cad"),
            "caption": str(hint.get("caption") or ""),
            "badge": str(hint.get("badge") or ""),
            "size_bytes": size_bytes,
            "updated_at_utc": str(hint.get("updated_at_utc") or ""),
            "updated_ts": mtime,
        }

    # Small scene -> parse directly; large scene -> read only the leading 4 KiB header!
    title = sid
    kind = "cad"
    caption = ""
    body_count = 0
    if size_bytes <= 131_072:
        doc = _safe_read_json(scene_path)
        if doc:
            title = str(doc.get("title") or sid)
            kind = str(doc.get("kind") or "cad")
            caption = str(doc.get("caption") or "")
            if isinstance(doc.get("bodies"), list):
                body_count = len(doc["bodies"])
    else:
        try:
            with scene_path.open("rb") as fh:
                head = fh.read(4096).decode("utf-8", errors="ignore")
            m_t = _HEAD_STR_RE["title"].search(head)
            if m_t:
                title = m_t.group(1)
            m_k = _HEAD_STR_RE["kind"].search(head)
            if m_k:
                kind = m_k.group(1)
            m_c = _HEAD_STR_RE["caption"].search(head)
            if m_c:
                caption = m_c.group(1)
        except OSError:
            pass

    return {
        "scene_id": sid,
        "id": sid,
        "title": title,
        "label": title,
        "kind": kind,
        "caption": caption,
        "badge": "",
        "body_count": body_count,
        "size_bytes": size_bytes,
        "updated_at_utc": datetime.fromtimestamp(mtime, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "updated_ts": mtime,
    }


def _is_chat_active(chat: Dict[str, Any]) -> bool:
    st = str(chat.get("status") or "").strip().lower()
    return st not in ("done", "completed", "closed", "idle", "stopped", "archived")


def read_project_heartbeat(live_dir: str | Path) -> Dict[str, Any]:
    """Ultra-fast (< 1 ms) live-state heartbeat for polling."""
    ld = Path(live_dir).expanduser().resolve()
    max_mtime = 0.0
    file_count = 0
    active_chats = 0
    latest_scene_id: Optional[str] = None
    latest_scene_mtime = -1.0
    open_fails = 0
    base_seq = 0

    # 1. live_state.json (optional legacy/LiveSessionHub seq)
    ls_path = ld / "live_state.json"
    if ls_path.is_file():
        try:
            ls_st = ls_path.stat()
            mt = ls_st.st_mtime
            if mt > max_mtime:
                max_mtime = mt
            ls = _read_small_json_cached(ls_path, ls_st)
            if ls:
                base_seq = int(ls.get("seq", 0))
                if ls.get("active_slide_id"):
                    latest_scene_id = str(ls["active_slide_id"])
        except OSError:
            pass

    # 2. handoff.json
    hf_path = ld / "handoff.json"
    if hf_path.is_file():
        try:
            hf_st = hf_path.stat()
            mt = hf_st.st_mtime
            if mt > max_mtime:
                max_mtime = mt
            file_count += 1
            hf = _read_small_json_cached(hf_path, hf_st)
            if hf:
                open_fails = int(hf.get("open_fails", 0))
                if hf.get("active_scene_id"):
                    latest_scene_id = str(hf["active_scene_id"])
        except OSError:
            pass

    # 3. chats/*.json
    chats_dir = ld / "chats"
    if chats_dir.is_dir():
        try:
            with os.scandir(chats_dir) as it:
                for ent in it:
                    if not (ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith(".")):
                        continue
                    file_count += 1
                    try:
                        ent_st = ent.stat()
                        mt = ent_st.st_mtime
                        if mt > max_mtime:
                            max_mtime = mt
                    except OSError:
                        ent_st = None
                    chat = _read_small_json_cached(Path(ent.path), ent_st)
                    if chat and _is_chat_active(chat):
                        active_chats += 1
        except OSError:
            pass

    # 4. scenes/*.json (stat-only scan!)
    scenes_dir = ld / "scenes"
    if scenes_dir.is_dir():
        try:
            with os.scandir(scenes_dir) as it:
                for ent in it:
                    if not (
                        ent.is_file()
                        and ent.name.endswith(".json")
                        and not ent.name.endswith(".meta.json")
                        and not ent.name.startswith(".")
                    ):
                        continue
                    file_count += 1
                    try:
                        mt = ent.stat().st_mtime
                        if mt > max_mtime:
                            max_mtime = mt
                        if mt > latest_scene_mtime:
                            latest_scene_mtime = mt
                            latest_scene_id = ent.name[:-5]
                    except OSError:
                        pass
        except OSError:
            pass

    # 5. canvas2d/ & steer/ stat-only scan (deduplicate canvas2d .meta.json sidecars to match snapshot!)
    cdir = ld / "canvas2d"
    if cdir.is_dir():
        try:
            seen_c2d: set[str] = set()
            with os.scandir(cdir) as it:
                for ent in it:
                    if not (ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith(".")):
                        continue
                    stem = ent.name[:-10] if ent.name.endswith(".meta.json") else ent.name[:-5]
                    if stem not in seen_c2d:
                        seen_c2d.add(stem)
                        file_count += 1
                    try:
                        mt = ent.stat().st_mtime
                        if mt > max_mtime:
                            max_mtime = mt
                    except OSError:
                        pass
        except OSError:
            pass

    steer_dir = ld / "steer"
    if steer_dir.is_dir():
        try:
            with os.scandir(steer_dir) as it:
                for ent in it:
                    if not (ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith(".")):
                        continue
                    file_count += 1
                    try:
                        mt = ent.stat().st_mtime
                        if mt > max_mtime:
                            max_mtime = mt
                    except OSError:
                        pass
        except OSError:
            pass

    # 6. Stat-only domain freshness for comments/, edits/, models/, and active waits (WB-38)
    comments_mtime = 0.0
    comments_count = 0
    c_dir = ld / "comments"
    if c_dir.is_dir():
        try:
            with os.scandir(c_dir) as it:
                for ent in it:
                    if ent.is_dir(follow_symlinks=False) and ent.name.isdigit():
                        comments_count += 1
                        try:
                            mt = ent.stat().st_mtime
                            if mt > comments_mtime:
                                comments_mtime = mt
                            ev_d = Path(ent.path) / "events"
                            if ev_d.is_dir():
                                ev_mt = ev_d.stat().st_mtime
                                if ev_mt > comments_mtime:
                                    comments_mtime = ev_mt
                            ctx_f = Path(ent.path) / "context.json"
                            if ctx_f.is_file():
                                c_mt = ctx_f.stat().st_mtime
                                if c_mt > comments_mtime:
                                    comments_mtime = c_mt
                        except OSError:
                            pass
        except OSError:
            pass

    edits_mtime = 0.0
    e_dir = ld / "edits"
    if e_dir.is_dir():
        try:
            edits_mtime = e_dir.stat().st_mtime
            with os.scandir(e_dir) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False) and ent.name.endswith(".json"):
                        try:
                            mt = ent.stat().st_mtime
                            if mt > edits_mtime:
                                edits_mtime = mt
                        except OSError:
                            pass
        except OSError:
            pass

    models_mtime = 0.0
    m_dir = ld / "models"
    if m_dir.is_dir():
        try:
            models_mtime = m_dir.stat().st_mtime
            with os.scandir(m_dir) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False) and ent.name.endswith(".json"):
                        try:
                            mt = ent.stat().st_mtime
                            if mt > models_mtime:
                                models_mtime = mt
                        except OSError:
                            pass
        except OSError:
            pass

    try:
        from env_core import waits as _waits

        active_waits = len(_waits.active(ld))
    except Exception:
        active_waits = 0

    mtime_ms = int(round(max_mtime * 1000.0))
    seq = base_seq + file_count + (mtime_ms % 1_000_000_000)
    domain_mtime_ms = int(round(max(max_mtime, comments_mtime, edits_mtime, models_mtime) * 1000.0))
    domain_seq = seq + comments_count + active_waits + (domain_mtime_ms % 1_000_000_000)
    return {
        "seq": seq,
        "domain_seq": domain_seq,
        "mtime": round(max_mtime, 6),
        "active_chats": active_chats,
        "open_fails": open_fails,
        "latest_scene_id": latest_scene_id,
        "comments_count": comments_count,
        "comments_mtime": round(comments_mtime, 6),
        "edits_mtime": round(edits_mtime, 6),
        "models_mtime": round(models_mtime, 6),
        "active_waits": active_waits,
    }


def read_project_live_snapshot(live_dir: str | Path) -> Dict[str, Any]:
    """Fast (< 2 ms) merged read of `chats/`, `scenes/` metadata, `canvas2d/` metadata, pending `steer/`, and `handoff.json`."""
    ld = Path(live_dir).expanduser().resolve()
    max_mtime = 0.0

    # 1. Optional LiveSessionHub live_state.json
    session_meta: Optional[Dict[str, Any]] = None
    slide_hints: Dict[str, Dict[str, Any]] = {}
    base_seq = 0
    ls_path = ld / "live_state.json"
    if ls_path.is_file():
        try:
            ls_st = ls_path.stat()
            max_mtime = max(max_mtime, ls_st.st_mtime)
        except OSError:
            ls_st = None
        ls = _read_small_json_cached(ls_path, ls_st)
        if ls:
            base_seq = int(ls.get("seq", 0))
            for sl in ls.get("slides") or []:
                if isinstance(sl, dict) and sl.get("id"):
                    slide_hints[str(sl["id"])] = sl
            session_meta = {
                "seq": base_seq,
                "status": ls.get("status", "idle"),
                "session_title": ls.get("session_title", ""),
                "active_slide_id": ls.get("active_slide_id"),
                "updated_at_utc": ls.get("updated_at_utc", ""),
                "phase_log": list(ls.get("phase_log") or [])[-8:],
            }

    # 2. chats/*.json
    chats: List[Dict[str, Any]] = []
    chats_dir = ld / "chats"
    if chats_dir.is_dir():
        try:
            with os.scandir(chats_dir) as it:
                for ent in it:
                    if not (ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith(".")):
                        continue
                    try:
                        ent_st = ent.stat()
                        max_mtime = max(max_mtime, ent_st.st_mtime)
                    except OSError:
                        ent_st = None
                    item = _read_small_json_cached(Path(ent.path), ent_st)
                    if item:
                        chats.append(item)
        except OSError:
            pass
    chats.sort(key=lambda c: float(c.get("updated_ts") or 0.0), reverse=True)

    # 3. scenes/*.json metadata
    scenes: List[Dict[str, Any]] = []
    scenes_dir = ld / "scenes"
    if scenes_dir.is_dir():
        try:
            with os.scandir(scenes_dir) as it:
                for ent in it:
                    if not (
                        ent.is_file()
                        and ent.name.endswith(".json")
                        and not ent.name.endswith(".meta.json")
                        and not ent.name.startswith(".")
                    ):
                        continue
                    try:
                        max_mtime = max(max_mtime, ent.stat().st_mtime)
                    except OSError:
                        pass
                    scenes.append(_extract_scene_meta_fast(Path(ent.path), scenes_dir, slide_hints))
        except OSError:
            pass
    scenes.sort(key=lambda s: float(s.get("updated_ts") or 0.0), reverse=True)

    # 4. canvas2d/*.json metadata (prefers tiny `.meta.json` sidecar!)
    canvas2d: List[Dict[str, Any]] = []
    cdir = ld / "canvas2d"
    if cdir.is_dir():
        seen_cids = set()
        try:
            with os.scandir(cdir) as it:
                entries = list(it)
            for ent in entries:
                if not (ent.is_file() and ent.name.endswith(".meta.json") and not ent.name.startswith(".")):
                    continue
                try:
                    ent_st = ent.stat()
                    max_mtime = max(max_mtime, ent_st.st_mtime)
                except OSError:
                    ent_st = None
                m = _read_small_json_cached(Path(ent.path), ent_st)
                if m and m.get("id"):
                    seen_cids.add(str(m["id"]))
                    canvas2d.append(m)
            for ent in entries:
                if not (
                    ent.is_file()
                    and ent.name.endswith(".json")
                    and not ent.name.endswith(".meta.json")
                    and not ent.name.startswith(".")
                ):
                    continue
                cid_stem = ent.name[:-5]
                if cid_stem in seen_cids:
                    continue
                try:
                    max_mtime = max(max_mtime, ent.stat().st_mtime)
                except OSError:
                    pass
                raw_c = _safe_read_json(Path(ent.path))
                if raw_c:
                    cid_val = str(raw_c.get("id") or cid_stem)
                    seen_cids.add(cid_val)
                    canvas2d.append(
                        {
                            "id": cid_val,
                            "label": str(raw_c.get("label") or cid_val),
                            "kind": str(raw_c.get("kind") or "2d"),
                            "html_path": raw_c.get("html_path"),
                            "image_path": raw_c.get("image_path"),
                            "has_svg": bool(raw_c.get("svg")),
                            "has_src": bool(raw_c.get("src")),
                            "layer_count": len(raw_c.get("layers") or []),
                            "badge": str(raw_c.get("badge") or ""),
                            "meta": dict(raw_c.get("meta") or {}),
                            "updated_at_utc": str(raw_c.get("updated_at_utc") or ""),
                            "updated_ts": float(raw_c.get("updated_ts") or 0.0),
                        }
                    )
        except OSError:
            pass
    canvas2d.sort(key=lambda c: float(c.get("updated_ts") or 0.0), reverse=True)

    # 5. pending steer/*.json
    pending_steer: List[Dict[str, Any]] = []
    steer_dir = ld / "steer"
    if steer_dir.is_dir():
        try:
            with os.scandir(steer_dir) as it:
                for ent in it:
                    if not (ent.is_file() and ent.name.endswith(".json") and not ent.name.startswith(".")):
                        continue
                    try:
                        ent_st = ent.stat()
                        max_mtime = max(max_mtime, ent_st.st_mtime)
                    except OSError:
                        ent_st = None
                    note = _read_small_json_cached(Path(ent.path), ent_st)
                    if note:
                        pending_steer.append(note)
        except OSError:
            pass
    pending_steer.sort(key=lambda n: float(n.get("created_ts") or 0.0))

    # 6. handoff.json
    handoff: Optional[Dict[str, Any]] = None
    hf_path = ld / "handoff.json"
    if hf_path.is_file():
        try:
            hf_st = hf_path.stat()
            max_mtime = max(max_mtime, hf_st.st_mtime)
        except OSError:
            hf_st = None
        handoff = _read_small_json_cached(hf_path, hf_st)

    active_chats = sum(1 for c in chats if _is_chat_active(c))
    open_fails = int((handoff or {}).get("open_fails", 0))
    latest_scene_id = (
        scenes[0]["scene_id"]
        if scenes
        else ((handoff or {}).get("active_scene_id") or (session_meta or {}).get("active_slide_id"))
    )
    mtime_ms = int(round(max_mtime * 1000.0))
    file_count = len(chats) + len(scenes) + len(canvas2d) + len(pending_steer) + (1 if handoff else 0)
    seq = base_seq + file_count + (mtime_ms % 1_000_000_000)

    return {
        "live_dir": str(ld),
        "seq": seq,
        "mtime": round(max_mtime, 6),
        "active_chats": active_chats,
        "open_fails": open_fails,
        "latest_scene_id": latest_scene_id,
        "chats": chats,
        "scenes": scenes,
        "canvas2d": canvas2d,
        "pending_steer": pending_steer,
        "handoff": handoff,
        "session": session_meta,
    }
