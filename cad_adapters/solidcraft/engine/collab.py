"""Human <-> AI Collaborative CAD Engine (`antigravity_cad.collab`).

Makes the `.sc` file itself the protected Single Source of Truth during collaborative work:
  1. **Automatic Timestamped Snapshots** (`<dir>/.sc_backups/<stem>_YYYYMMDD_HHMMSS_<tag>.sc`)
     before any agent write, with automatic retention pruning (default: 25 snapshots per design).
  2. **Human-Edit Conflict Guard** (`HumanEditConflictError`): tracks the SHA-256 hash of the
     last agent-written version in `<dir>/.sc_backups/<stem>.collab.json`. If a human edited
     and saved the `.sc` file in SolidCraft GUI since the last agent write, any from-scratch
     rebuild (`in_file=None`) is BLOCKED before touching disk!
  3. **Human-Edit Ingestion & Diff (`diff_designs`)**: compares the human-edited `.sc` file
     against the last agent snapshot to report exact parameter edits, added/deleted/suppressed/
     modified features, sketch changes, human-touched components, and (with `--eval`) exact
     solid body bounding-box & volume shifts.
  4. **Live Geometry Inspector (`inspect_design`)**: reads the current `.sc` timeline,
     parameters, bodies, and (with `--faces`) exact world-space face coordinates/normals so
     the agent can build incrementally ON TOP of the human's latest geometry (`in_file=target`).

CLI Usage:
  python -m antigravity_cad.collab status <design.sc>
  python -m antigravity_cad.collab diff <design.sc> [--against <older.sc>] [--eval] [--json-out diff.json]
  python -m antigravity_cad.collab inspect <design.sc> [--component Name] [--body Name] [--faces]
  python -m antigravity_cad.collab snapshot <design.sc> [--label "before_clamp_mod"]
  python -m antigravity_cad.collab restore <design.sc> [--list | --backup <file.sc>]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

BACKUP_DIR_NAME = ".sc_backups"
DEFAULT_MAX_BACKUPS = 25


class HumanEditConflictError(RuntimeError):
    """Raised when an agent attempts a from-scratch overwrite of a `.sc` file that has un-ingested human edits."""


# ==============================================================================
# 1. Backup Storage, Hashing & Baseline Manifest
# ==============================================================================

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_dir_for(sc_path: Path) -> Path:
    return sc_path.resolve().parent / BACKUP_DIR_NAME


def manifest_path_for(sc_path: Path) -> Path:
    p = sc_path.resolve()
    return backup_dir_for(p) / f"{p.stem}.collab.json"


def load_collab_manifest(sc_path: Path) -> Dict[str, Any]:
    mp = manifest_path_for(sc_path)
    if not mp.exists():
        return {}
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_collab_manifest(sc_path: Path, data: Dict[str, Any]) -> Path:
    mp = manifest_path_for(sc_path)
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return mp


def _sanitize_tag(tag: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in tag.strip())
    return clean[:40] or "snap"


def list_backups(sc_path: Path) -> List[Path]:
    import re

    p = sc_path.resolve()
    bdir = backup_dir_for(p)
    if not bdir.exists():
        return []
    # Strict timestamp regex so `frame.sc` NEVER matches or prunes `frame_v2.sc` backups!
    pat = re.compile(rf"^{re.escape(p.stem)}_\d{{8}}_\d{{6}}_.*\.sc$")
    matches = [f for f in bdir.iterdir() if f.is_file() and pat.match(f.name)]
    matches.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return matches


def _prune_backups(sc_path: Path, max_keep: int = DEFAULT_MAX_BACKUPS) -> None:
    if max_keep <= 0:
        return
    backups = list_backups(sc_path)
    # Always preserve the `last_agent_snapshot` referenced by manifest so `diff` never breaks
    manifest = load_collab_manifest(sc_path)
    protected = {
        str(Path(v).resolve())
        for k in ("last_agent_snapshot", "last_human_snapshot")
        if (v := manifest.get(k))
    }
    kept = 0
    for b in backups:
        if str(b.resolve()) in protected:
            continue
        kept += 1
        if kept > max_keep:
            try:
                b.unlink()
            except OSError:
                pass


def snapshot_design(
    sc_path: Path,
    *,
    tag: str = "manual",
    record_as_agent_baseline: bool = False,
    record_as_human_snapshot: bool = False,
    max_backups: int = DEFAULT_MAX_BACKUPS,
) -> Optional[Path]:
    """Create a timestamped backup copy of `sc_path` inside `<dir>/.sc_backups/`.

    Returns the backup file path, or None if `sc_path` does not exist yet.
    """
    p = Path(sc_path).resolve()
    if not p.exists():
        return None

    bdir = backup_dir_for(p)
    bdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
    safe_tag = _sanitize_tag(tag)
    dst = bdir / f"{p.stem}_{ts}_{safe_tag}.sc"
    shutil.copy2(p, dst)

    digest = sha256_file(p)
    meta = _quick_doc_summary(p)
    manifest = load_collab_manifest(p)
    manifest["design_path"] = str(p)
    manifest["design_name"] = p.name
    history = list(manifest.get("history", []))
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "tag": safe_tag,
        "backup_path": str(dst),
        "sha256": digest,
        "size_bytes": p.stat().st_size,
        **meta,
    }
    history.append(entry)
    manifest["history"] = history[-50:]

    if record_as_agent_baseline:
        manifest["last_agent_sha256"] = digest
        manifest["last_agent_timestamp"] = entry["timestamp"]
        manifest["last_agent_snapshot"] = str(dst)
        manifest["last_agent_feature_count"] = meta.get("feature_count", 0)
    if record_as_human_snapshot:
        manifest["last_human_sha256"] = digest
        manifest["last_human_timestamp"] = entry["timestamp"]
        manifest["last_human_snapshot"] = str(dst)

    save_collab_manifest(p, manifest)
    _prune_backups(p, max_keep=max_backups)
    return dst


def check_human_edits(sc_path: Path) -> Dict[str, Any]:
    """Check whether `sc_path` has been modified externally (e.g. in SolidCraft GUI) since the last agent write."""
    p = Path(sc_path).resolve()
    if not p.exists():
        return {
            "exists": False,
            "status": "NEW_FILE",
            "human_edited": False,
            "path": str(p),
        }

    cur_hash = sha256_file(p)
    manifest = load_collab_manifest(p)
    last_agent_hash = manifest.get("last_agent_sha256")
    last_agent_snap = manifest.get("last_agent_snapshot")

    if not last_agent_hash:
        return {
            "exists": True,
            "status": "UNTRACKED_EXISTING",
            "human_edited": False,
            "untracked": True,
            "path": str(p),
            "current_sha256": cur_hash,
            "last_agent_sha256": None,
            "last_agent_snapshot": None,
            "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            **_quick_doc_summary(p),
        }

    changed = (cur_hash != last_agent_hash)
    return {
        "exists": True,
        "status": "HUMAN_EDITS_DETECTED" if changed else "CLEAN",
        "human_edited": changed,
        "untracked": False,
        "path": str(p),
        "current_sha256": cur_hash,
        "last_agent_sha256": last_agent_hash,
        "last_agent_timestamp": manifest.get("last_agent_timestamp"),
        "last_agent_snapshot": last_agent_snap,
        "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
        **_quick_doc_summary(p),
    }


def guard_before_save(
    save_path: Path,
    *,
    is_from_scratch: bool,
    force_overwrite: bool = False,
    backup: bool = True,
) -> Optional[Path]:
    """Protect `save_path` before an agent writes to it.

    - If `is_from_scratch` (`in_file is None`) and `save_path` has un-ingested human edits
      (different SHA-256 from last agent write) and `force_overwrite=False`, raises
      `HumanEditConflictError` BEFORE touching the file!
    - Always creates a timestamped snapshot of the existing file first when `backup=True`.
    """
    p = Path(save_path).resolve()
    if not p.exists():
        return None

    # A part somebody else has checked out, or a released one, is not the agent's to change
    from env_core import cad_repo

    root = next((d for d in p.parents if (d / "system.yaml").is_file() or (d / ".git").exists()), None)
    if root is not None:
        cad_repo.guard(root, p)

    st = check_human_edits(p)
    if is_from_scratch and not force_overwrite:
        if st["human_edited"]:
            snap_ref = st.get("last_agent_snapshot") or "(no baseline snapshot)"
            raise HumanEditConflictError(
                f"REFUSING from-scratch overwrite of '{p.name}': human edits detected since last agent write "
                f"({st.get('last_agent_timestamp')})!\n"
                f"  1. Run: python -m antigravity_cad.collab diff \"{p}\" --eval\n"
                f"  2. Build incrementally ON TOP of the user's file using `in_file=\"{p}\"` (or live `exec_live`) "
                f"instead of regenerating from scratch.\n"
                f"  3. Only pass `force_overwrite=True` if the user explicitly asked to discard their manual edits.\n"
                f"  (Last agent baseline snapshot: {snap_ref})"
            )
        if st.get("status") == "UNTRACKED_EXISTING":
            raise HumanEditConflictError(
                f"REFUSING from-scratch overwrite of untracked existing file '{p.name}' "
                f"(no `.collab.json` agent baseline — may contain human-authored CAD work)!\n"
                f"  1. Build incrementally with `in_file=\"{p}\"`, OR\n"
                f"  2. Pass `force_overwrite=True` if you explicitly intend to replace this file."
            )

    if backup:
        # Also commit any un-committed human edits into `.sc_history/` BEFORE modifying the file!
        if st["human_edited"]:
            try:
                from antigravity_cad import history

                history.commit_design(p, author="human", auto_init=True)
            except Exception:
                pass
        tag = "pre_human_merge" if st["human_edited"] else ("pre_rebuild" if is_from_scratch else "pre_incremental")
        return snapshot_design(p, tag=tag, record_as_human_snapshot=st["human_edited"])
    return None


def record_agent_save(save_path: Path, *, tag: str = "agent_save", backup_baseline: bool = True) -> Optional[Path]:
    """Record the freshly written `save_path` as the new agent baseline (and keep a baseline snapshot for future diffs)."""
    p = Path(save_path).resolve()
    if not p.exists():
        return None
    if backup_baseline:
        return snapshot_design(p, tag=tag, record_as_agent_baseline=True)
    digest = sha256_file(p)
    meta = _quick_doc_summary(p)
    manifest = load_collab_manifest(p)
    manifest["design_path"] = str(p)
    manifest["design_name"] = p.name
    manifest["last_agent_sha256"] = digest
    manifest["last_agent_timestamp"] = datetime.now().isoformat(timespec="seconds")
    manifest["last_agent_feature_count"] = meta.get("feature_count", 0)
    save_collab_manifest(p, manifest)
    return None


def restore_backup(sc_path: Path, backup_path: Path) -> Path:
    """Safely restore `backup_path` onto `sc_path` (taking a safety snapshot of current `sc_path` first)."""
    p = Path(sc_path).resolve()
    b = Path(backup_path).resolve()
    if not b.exists():
        raise FileNotFoundError(f"Backup file not found: {b}")
    if p.exists():
        snapshot_design(p, tag="pre_restore")
    shutil.copy2(b, p)
    return p


# ==============================================================================
# 2. Structural & Geometric Diff Engine (Ingest Human Edits!)
# ==============================================================================

def _read_document_json(sc_path: Path) -> Dict[str, Any]:
    with zipfile.ZipFile(sc_path, "r") as zf:
        return json.loads(zf.read("document.json"))


def _quick_doc_summary(sc_path: Path) -> Dict[str, Any]:
    try:
        doc = _read_document_json(sc_path)
        params = doc.get("params") if "params" in doc else doc.get("parameters", [])
        return {
            "component_count": len(doc.get("components", [])),
            "feature_count": len(doc.get("features", [])),
            "parameter_count": len(params),
        }
    except Exception:
        return {}


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _feature_signature(feat: Dict[str, Any]) -> Dict[str, Any]:
    """Extract a clean, comparable summary of a SolidCraft feature for diffing."""
    ftype = feat.get("type", "unknown")
    sig: Dict[str, Any] = {
        "id": feat.get("id"),
        "name": feat.get("name"),
        "type": ftype,
        "component": feat.get("component"),
        "suppressed": bool(feat.get("suppressed", False)),
    }
    if ftype == "sketch":
        sk = feat.get("sketch", {})
        sig["plane"] = feat.get("plane")
        sig["points_count"] = len(sk.get("points", []))
        sig["curves_count"] = len(sk.get("curves", []))
        sig["constraints_count"] = len(sk.get("constraints", []))
        sig["sketch_hash"] = hashlib.sha256(_canonical_json(sk).encode("utf-8")).hexdigest()[:12]
    else:
        # Hash all feature fields except volatile UI metadata
        clean = {k: v for k, v in feat.items() if k not in ("id",)}
        sig["body_hash"] = hashlib.sha256(_canonical_json(clean).encode("utf-8")).hexdigest()[:12]
    return sig


def _index_parameters(doc: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    params = doc.get("params") if "params" in doc else doc.get("parameters", [])
    if isinstance(params, dict):
        for k, v in params.items():
            out[str(k)] = v if isinstance(v, dict) else {"expr": str(v)}
    elif isinstance(params, list):
        for p in params:
            if isinstance(p, dict) and p.get("name"):
                out[str(p["name"])] = p
    return out


def diff_designs(
    current_sc: Path,
    baseline_sc: Optional[Path] = None,
    *,
    run_eval: bool = False,
) -> Dict[str, Any]:
    """Compute a detailed human-edit diff between `baseline_sc` and `current_sc`.

    If `baseline_sc` is omitted, automatically loads `last_agent_snapshot` from
    `<dir>/.sc_backups/<stem>.collab.json`.
    """
    cur_p = Path(current_sc).resolve()
    if not cur_p.exists():
        raise FileNotFoundError(f"Design not found: {cur_p}")

    if baseline_sc is None:
        manifest = load_collab_manifest(cur_p)
        snap = manifest.get("last_agent_snapshot")
        if snap and Path(snap).exists():
            base_p = Path(snap).resolve()
        else:
            backups = list_backups(cur_p)
            if not backups:
                raise FileNotFoundError(
                    f"No baseline snapshot found for {cur_p.name}. Pass `--against <older.sc>` "
                    f"or run `agcad-collab snapshot \"{cur_p}\"` first."
                )
            base_p = backups[0]
    else:
        base_p = Path(baseline_sc).resolve()

    doc_old = _read_document_json(base_p)
    doc_new = _read_document_json(cur_p)

    # 1. Components diff
    comps_old = {c["id"]: c.get("name", f"comp_{c['id']}") for c in doc_old.get("components", [])}
    comps_new = {c["id"]: c.get("name", f"comp_{c['id']}") for c in doc_new.get("components", [])}
    old_cnames = set(comps_old.values())
    new_cnames = set(comps_new.values())

    # 2. Parameters diff
    p_old = _index_parameters(doc_old)
    p_new = _index_parameters(doc_new)
    params_added = {k: p_new[k] for k in sorted(set(p_new) - set(p_old))}
    params_removed = {k: p_old[k] for k in sorted(set(p_old) - set(p_new))}
    params_changed: Dict[str, Dict[str, Any]] = {}
    for k in sorted(set(p_old) & set(p_new)):
        if _canonical_json(p_old[k]) != _canonical_json(p_new[k]):
            params_changed[k] = {"old": p_old[k], "new": p_new[k]}

    # 3. Features diff (matched by feature ID first, then by (component_name, feature_name) fallback)
    def _feat_map(doc: Dict[str, Any], cmap: Dict[Any, str]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
        out: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for f in doc.get("features", []):
            fid = f.get("id")
            cname = cmap.get(f.get("component"), "ROOT")
            key = f"id:{fid}" if fid is not None else f"{cname}::{f.get('name')}"
            out[key] = (cname, _feature_signature(f))
        return out

    f_old = _feat_map(doc_old, comps_old)
    f_new = _feat_map(doc_new, comps_new)

    feats_added: List[Dict[str, Any]] = []
    feats_removed: List[Dict[str, Any]] = []
    feats_suppressed: List[Dict[str, Any]] = []
    feats_unsuppressed: List[Dict[str, Any]] = []
    feats_modified: List[Dict[str, Any]] = []
    touched_components: set[str] = set()

    for k in sorted(set(f_new) - set(f_old)):
        cname, sig = f_new[k]
        feats_added.append({"component": cname, **sig})
        touched_components.add(cname)

    for k in sorted(set(f_old) - set(f_new)):
        cname, sig = f_old[k]
        feats_removed.append({"component": cname, **sig})
        touched_components.add(cname)

    for k in sorted(set(f_old) & set(f_new)):
        cname_o, sig_o = f_old[k]
        cname_n, sig_n = f_new[k]
        if sig_o["suppressed"] != sig_n["suppressed"]:
            rec = {"component": cname_n, "id": sig_n["id"], "name": sig_n["name"], "type": sig_n["type"]}
            if sig_n["suppressed"]:
                feats_suppressed.append(rec)
            else:
                feats_unsuppressed.append(rec)
            touched_components.add(cname_n)
        # Check geometry/sketch/param modification
        cmp_o = {kk: vv for kk, vv in sig_o.items() if kk != "suppressed"}
        cmp_n = {kk: vv for kk, vv in sig_n.items() if kk != "suppressed"}
        if _canonical_json(cmp_o) != _canonical_json(cmp_n):
            feats_modified.append({
                "component": cname_n,
                "id": sig_n["id"],
                "name": sig_n["name"],
                "type": sig_n["type"],
                "old": cmp_o,
                "new": cmp_n,
            })
            touched_components.add(cname_n)

    # 4. Optional live B-Rep geometry comparison (`solidcraft-cli eval`)
    body_deltas: List[Dict[str, Any]] = []
    if run_eval:
        from antigravity_cad import sc_client as SC

        ev_old = SC.eval_design(base_p, timeout=240)
        ev_new = SC.eval_design(cur_p, timeout=240)
        b_old = {b["name"]: b for b in ev_old.get("bodies", [])}
        b_new = {b["name"]: b for b in ev_new.get("bodies", [])}
        for bn in sorted(set(b_old) | set(b_new)):
            if bn not in b_old:
                body_deltas.append({"body": bn, "change": "ADDED", "new_bbox": b_new[bn].get("bbox")})
            elif bn not in b_new:
                body_deltas.append({"body": bn, "change": "REMOVED", "old_bbox": b_old[bn].get("bbox")})
            else:
                vo = float(b_old[bn].get("volume_mm3", 0.0))
                vn = float(b_new[bn].get("volume_mm3", 0.0))
                bbo = b_old[bn].get("bbox", {})
                bbn = b_new[bn].get("bbox", {})
                max_bb_d = 0.0
                if "min" in bbo and "min" in bbn:
                    for key in ("min", "max"):
                        for i in range(3):
                            max_bb_d = max(max_bb_d, abs(float(bbn[key][i]) - float(bbo[key][i])))
                if abs(vn - vo) > 0.5 or max_bb_d > 0.05:
                    body_deltas.append({
                        "body": bn,
                        "change": "MODIFIED",
                        "old_volume_mm3": round(vo, 2),
                        "new_volume_mm3": round(vn, 2),
                        "delta_volume_mm3": round(vn - vo, 2),
                        "max_bbox_delta_mm": round(max_bb_d, 3),
                        "old_bbox": bbo,
                        "new_bbox": bbn,
                    })

    has_changes = bool(
        (old_cnames != new_cnames)
        or params_added
        or params_removed
        or params_changed
        or feats_added
        or feats_removed
        or feats_suppressed
        or feats_unsuppressed
        or feats_modified
        or body_deltas
    )

    return {
        "current_sc": str(cur_p),
        "baseline_sc": str(base_p),
        "has_changes": has_changes,
        "touched_components": sorted(touched_components),
        "components_added": sorted(new_cnames - old_cnames),
        "components_removed": sorted(old_cnames - new_cnames),
        "parameters_added": params_added,
        "parameters_removed": params_removed,
        "parameters_changed": params_changed,
        "features_added": feats_added,
        "features_removed": feats_removed,
        "features_suppressed": feats_suppressed,
        "features_unsuppressed": feats_unsuppressed,
        "features_modified": feats_modified,
        "body_deltas": body_deltas,
    }


# ==============================================================================
# 3. Live Design & Face Inspector (Work Directly on Top of Human Edits!)
# ==============================================================================

def inspect_design(
    sc_path: Path,
    *,
    component_filter: Optional[str] = None,
    body_filter: Optional[str] = None,
    include_faces: bool = False,
) -> Dict[str, Any]:
    """Inspect a `.sc` file's components, feature IDs, parameters, and optionally exact live B-Rep faces."""
    p = Path(sc_path).resolve()
    doc = _read_document_json(p)
    comps = {c["id"]: c.get("name", f"comp_{c['id']}") for c in doc.get("components", [])}

    by_comp: Dict[str, List[Dict[str, Any]]] = {}
    for idx, f in enumerate(doc.get("features", [])):
        cname = comps.get(f.get("component"), "ROOT")
        if component_filter and component_filter.lower() not in cname.lower():
            continue
        by_comp.setdefault(cname, []).append({
            "timeline_index": idx,
            "id": f.get("id"),
            "name": f.get("name"),
            "type": f.get("type"),
            "suppressed": bool(f.get("suppressed", False)),
        })

    result: Dict[str, Any] = {
        "path": str(p),
        "collab_status": check_human_edits(p)["status"],
        "parameters": _index_parameters(doc),
        "components": by_comp,
    }

    if include_faces or body_filter:
        from antigravity_cad import sc_client as SC

        meas_res = SC.run_script([SC.cmd("inspect.measure")], in_file=p, results=True, param_check="strict")
        meas = meas_res[0] if isinstance(meas_res, list) else meas_res
        bodies_info = meas.get("bodies", [])
        if body_filter:
            bodies_info = [b for b in bodies_info if body_filter.lower() in b["name"].lower()]
        result["bodies"] = bodies_info

        if include_faces and bodies_info:
            fcmds = [SC.cmd("model.faces", body=b["name"]) for b in bodies_info]
            fres = SC.run_script(fcmds, in_file=p, results=True, param_check="strict")
            if not isinstance(fres, list):
                fres = [fres]
            faces_by_body: Dict[str, Any] = {}
            for b, fr in zip(bodies_info, fres):
                faces_list = fr.get("faces", []) if isinstance(fr, dict) else []
                # Keep concise pickable summary (name, type, center/point, normal, area)
                compact = []
                for fc in faces_list:
                    cyl_info = fc.get("cylinder") if isinstance(fc.get("cylinder"), dict) else {}
                    compact.append({
                        "name": fc.get("name"),
                        "type": fc.get("type") or fc.get("surface_type"),
                        "center": fc.get("centroid") or fc.get("center") or fc.get("point"),
                        "normal": fc.get("plane_normal") or fc.get("normal") or cyl_info.get("axis") or fc.get("axis"),
                        "area_mm2": fc.get("area_mm2") or fc.get("area"),
                    })
                faces_by_body[b["name"]] = compact
            result["faces_by_body"] = faces_by_body

    return result


# ==============================================================================
# 4. CLI Entrypoint (`agcad-collab`)
# ==============================================================================

def _print_diff(d: Dict[str, Any]) -> None:
    print("=" * 72)
    print(f"ANTIGRAVITY CAD COLLAB DIFF : {Path(d['current_sc']).name}")
    print(f"  Baseline : {Path(d['baseline_sc']).name}")
    print(f"  Changed  : {d['has_changes']}")
    if d["touched_components"]:
        print(f"  Human-Touched Components (PRESERVE & BUILD AROUND): {d['touched_components']}")
    print("=" * 72)
    if d["parameters_added"]:
        print(f"  + Parameters added   : {list(d['parameters_added'].keys())}")
    if d["parameters_removed"]:
        print(f"  - Parameters removed : {list(d['parameters_removed'].keys())}")
    if d["parameters_changed"]:
        for k, v in d["parameters_changed"].items():
            print(f"  ~ Parameter changed  : {k}: {v['old']} -> {v['new']}")
    for f in d["features_added"]:
        print(f"  + Feature added      : [{f['component']}] {f['name']} (id={f['id']}, type={f['type']})")
    for f in d["features_removed"]:
        print(f"  - Feature removed    : [{f['component']}] {f['name']} (id={f['id']}, type={f['type']})")
    for f in d["features_suppressed"]:
        print(f"  ! Feature suppressed : [{f['component']}] {f['name']} (id={f['id']})")
    for f in d["features_unsuppressed"]:
        print(f"  ! Feature unsuppr.   : [{f['component']}] {f['name']} (id={f['id']})")
    for f in d["features_modified"]:
        print(f"  ~ Feature modified   : [{f['component']}] {f['name']} (id={f['id']}, type={f['type']})")
    for bd in d["body_deltas"]:
        if bd["change"] == "MODIFIED":
            print(
                f"  ~ Body geometry      : {bd['body']} | dVol={bd['delta_volume_mm3']:+.1f} mm3 | "
                f"max_bbox_delta={bd['max_bbox_delta_mm']:.3f} mm"
            )
        else:
            print(f"  ! Body {bd['change']:<8s}      : {bd['body']}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Human <-> AI Collaborative CAD backup, diff, ingestion & inspector CLI.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_stat = sub.add_parser("status", help="Check whether a .sc file has un-ingested human edits since last agent write")
    p_stat.add_argument("sc_path", type=Path)

    p_snap = sub.add_parser("snapshot", help="Take a timestamped backup snapshot of a .sc file")
    p_snap.add_argument("sc_path", type=Path)
    p_snap.add_argument("--label", type=str, default="manual", help="Short label for the snapshot filename")
    p_snap.add_argument("--set-baseline", action="store_true", help="Also mark this snapshot as the agent baseline")

    p_diff = sub.add_parser("diff", help="Diff a human-edited .sc file against the last agent baseline (or --against)")
    p_diff.add_argument("sc_path", type=Path)
    p_diff.add_argument("--against", type=Path, default=None, help="Explicit older .sc file to diff against")
    p_diff.add_argument("--eval", action="store_true", help="Also evaluate both files via solidcraft-cli for exact body volume/bbox deltas")
    p_diff.add_argument("--json-out", type=Path, default=None, help="Write full JSON diff report")

    p_insp = sub.add_parser("inspect", help="Inspect feature tree, parameters, bodies, and live faces of a .sc file")
    p_insp.add_argument("sc_path", type=Path)
    p_insp.add_argument("--component", type=str, default=None, help="Filter components by substring")
    p_insp.add_argument("--body", type=str, default=None, help="Filter bodies by substring")
    p_insp.add_argument("--faces", action="store_true", help="Query exact live B-Rep face centers/normals via solidcraft-cli")
    p_insp.add_argument("--json-out", type=Path, default=None, help="Write full JSON inspection output")

    p_rest = sub.add_parser("restore", help="List or restore timestamped .sc_backups snapshots")
    p_rest.add_argument("sc_path", type=Path)
    p_rest.add_argument("--list", action="store_true", help="List available backups")
    p_rest.add_argument("--backup", type=Path, default=None, help="Backup .sc file path to restore")

    # Onshape-style lightweight infinite version history (.sc_history/) commands
    p_hinit = sub.add_parser("init", help="Initialize lightweight .sc_history/ infinite version store in a folder")
    p_hinit.add_argument("target_dir", type=Path)

    p_watch = sub.add_parser("watch", help="Watch a folder and auto-commit every SolidCraft Ctrl+S save (~1-5 KB delta)")
    p_watch.add_argument("watch_dir", type=Path)
    p_watch.add_argument("--interval", type=float, default=1.5)
    p_watch.add_argument("--debounce", type=float, default=0.6)
    p_watch.add_argument("--recursive", action="store_true")
    p_watch.add_argument("--once", action="store_true")

    p_hist = sub.add_parser("history", help="Show Onshape-style version history log for a .sc file")
    p_hist.add_argument("sc_path", type=Path)
    p_hist.add_argument("--limit", type=int, default=30)

    p_co = sub.add_parser("checkout", help="Losslessly restore any historical commit from .sc_history/ back into a .sc file")
    p_co.add_argument("sc_path", type=Path)
    p_co.add_argument("rev", type=str)
    p_co.add_argument("--to", type=Path, default=None, help="Optional side-by-side output .sc path")

    p_drev = sub.add_parser("diff-rev", help="Diff any two historical revisions (or <rev_a> vs live file)")
    p_drev.add_argument("sc_path", type=Path)
    p_drev.add_argument("rev_a", type=str)
    p_drev.add_argument("rev_b", type=str, nargs="?", default=None)

    p_hstats = sub.add_parser("stats", help="Show .sc_history/ disk usage and total commit count")
    p_hstats.add_argument("target_dir", type=Path)

    args = ap.parse_args(argv)

    if args.cmd in ("init", "watch", "history", "checkout", "diff-rev", "stats"):
        from antigravity_cad import history as H

        mapped = {"history": "log", "diff-rev": "diff"}.get(args.cmd, args.cmd)
        fwd: List[str] = [mapped]
        if args.cmd in ("init", "stats"):
            fwd.append(str(args.target_dir))
        elif args.cmd == "watch":
            fwd.extend([str(args.watch_dir), "--interval", str(args.interval), "--debounce", str(args.debounce)])
            if args.recursive:
                fwd.append("--recursive")
            if args.once:
                fwd.append("--once")
        elif args.cmd == "history":
            fwd.extend([str(args.sc_path), "--limit", str(args.limit)])
        elif args.cmd == "checkout":
            fwd.extend([str(args.sc_path), args.rev])
            if args.to is not None:
                fwd.extend(["--to", str(args.to)])
        elif args.cmd == "diff-rev":
            fwd.extend([str(args.sc_path), args.rev_a])
            if args.rev_b is not None:
                fwd.append(args.rev_b)
        return H.main(fwd)

    if args.cmd == "status":
        st = check_human_edits(args.sc_path)
        print(json.dumps(st, indent=2))
        return 0

    if args.cmd == "snapshot":
        dst = snapshot_design(args.sc_path, tag=args.label, record_as_agent_baseline=args.set_baseline)
        if dst is None:
            print(f"ERROR: File not found: {args.sc_path}", file=sys.stderr)
            return 2
        print(f"[Snapshot] Saved -> {dst}")
        return 0

    if args.cmd == "diff":
        d = diff_designs(args.sc_path, args.against, run_eval=args.eval)
        _print_diff(d)
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(d, indent=2), encoding="utf-8")
        return 0

    if args.cmd == "inspect":
        info = inspect_design(
            args.sc_path,
            component_filter=args.component,
            body_filter=args.body,
            include_faces=args.faces,
        )
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(info, indent=2), encoding="utf-8")
            print(f"[Inspect] Saved -> {args.json_out}")
        else:
            print(json.dumps(info, indent=2))
        return 0

    if args.cmd == "restore":
        if args.list or args.backup is None:
            bks = list_backups(args.sc_path)
            if not bks:
                print(f"No backups found in {backup_dir_for(args.sc_path)}")
                return 0
            for b in bks:
                ts = datetime.fromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                print(f"  {ts} | {b.stat().st_size:10,d} B | {b}")
            return 0
        restored = restore_backup(args.sc_path, args.backup)
        print(f"[Restore] Restored {args.backup.name} -> {restored}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
