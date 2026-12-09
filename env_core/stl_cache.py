"""Shared Content-Hashed SolidCraft STL Cache (`env_core.stl_cache`).

Prevents redundant `solidcraft-cli` tessellation across `thin_wall_audit`, `dfm_lint`,
`cavity_audit`, `openfoam_drag`, and `calculix_fea` by caching exported per-body STL
meshes under `<project_root>/.stl_cache/` keyed by the exact SHA-256 content hash of
each `.sc` file and export quality.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import trimesh


def _safe_body_stem(body_name: str) -> str:
    """Convert any CAD body name (including instanced names with `:`) into a Windows-safe filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", body_name).strip().strip(".")
    if cleaned != body_name:
        h = hashlib.sha256(body_name.encode("utf-8")).hexdigest()[:6]
        return f"{cleaned}_{h}"
    return cleaned or "body"


def find_solidcraft_cli() -> Optional[str]:
    found = shutil.which("solidcraft-cli")
    if found:
        return found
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


def discover_sc_bodies(
    sc_path: Path,
    *,
    cache_root: Optional[Path] = None,
    sc_exe: Optional[str] = None,
) -> List[str]:
    """Return body names in a `.sc` file, using content-hashed metadata cache when available."""
    sc_path = Path(sc_path).resolve()
    sha = file_content_sha256(sc_path)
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
            timeout=180,
        )
        if proc.returncode != 0 or not jout.exists():
            return []
        data = json.loads(jout.read_text(encoding="utf-8"))
        bodies = [str(b["name"]) for b in data.get("bodies", []) if b.get("name")]

    if meta_file is not None:
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(
            json.dumps({"source": str(sc_path), "sha256": sha, "bodies": bodies}, indent=2),
            encoding="utf-8",
        )
    return bodies


def get_cached_sc_stls(
    sc_path: Path,
    body_names: Sequence[str],
    cache_root: Path,
    *,
    quality: str = "standard",
    sc_exe: Optional[str] = None,
) -> Dict[str, Path]:
    """Return `{body_name: stl_path}` from shared content-hashed STL cache, exporting ONLY missing bodies."""
    sc_path = Path(sc_path).resolve()
    sha = file_content_sha256(sc_path)
    bucket = Path(cache_root).resolve() / f"{sc_path.stem}_{sha}_{quality}"
    bucket.mkdir(parents=True, exist_ok=True)

    wanted = [str(b) for b in dict.fromkeys(body_names)]
    path_for = {b: bucket / f"{_safe_body_stem(b)}.stl" for b in wanted}
    missing = [b for b in wanted if not path_for[b].exists()]

    if missing:
        exe = sc_exe or find_solidcraft_cli()
        if not exe:
            raise RuntimeError("solidcraft-cli not found on PATH; cannot export `.sc` bodies to STL.")
        cmds = [
            {
                "command": "file.export",
                "params": {
                    "path": str(path_for[b]),
                    "format": "stl",
                    "quality": quality,
                    "bodies": [b],
                },
            }
            for b in missing
        ]
        with tempfile.TemporaryDirectory(prefix="env_sc_exp_") as td:
            script_path = Path(td) / f"export_{sc_path.stem}.json"
            script_path.write_text(json.dumps({"commands": cmds}, indent=2), encoding="utf-8")
            proc = subprocess.run(
                [exe, "run", str(script_path), "--in", str(sc_path)],
                capture_output=True,
                text=True,
                timeout=240,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"solidcraft-cli STL export failed for {sc_path.name}: {proc.stderr.strip()[:400]}"
                )

    return {b: path_for[b] for b in wanted if path_for[b].exists()}


def load_cached_sc_meshes(
    sc_path: Path,
    body_names: Sequence[str],
    cache_root: Path,
    *,
    quality: str = "standard",
    sc_exe: Optional[str] = None,
) -> Dict[str, trimesh.Trimesh]:
    """Load `{body_name: trimesh.Trimesh}` via the shared content-hashed STL cache."""
    stl_map = get_cached_sc_stls(sc_path, body_names, cache_root, quality=quality, sc_exe=sc_exe)
    out: Dict[str, trimesh.Trimesh] = {}
    for bname, stl_p in stl_map.items():
        m = trimesh.load(str(stl_p), force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
            out[bname] = m
    return out
