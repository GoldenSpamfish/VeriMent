"""Automated 5-Gate + Full-Suite SolidCraft B-Rep Verification Engine (`antigravity_cad.verify_design`).

Enforces 5 mechanical & parametric B-Rep verification gates plus optional extended engineering tools
(Sketch Hygiene Audit, 5-Check DFM Linter, Autonomous Assembly Planner, Unilateral-Contact Voxel FEA)
on any SolidCraft `.sc` assembly or standalone part file.

The 5 Core Verification Gates:
  Gate 1 — Exact Static B-Rep Interference & Bottom-Up Hygiene
           (0 timeline errors, 0 open bodies, 0 leaked Ref_* bodies, 0 collisions)
  Gate 2 — Multi-Axis Full-Slew & 360-deg Gear Rotation B-Rep Collision Sweep
           (Manifest-configured linear axis sweeps, 2D corner sweeps, and 8-angle gear rotations)
  Gate 3 — Screw Insertion & Hex-Driver Access Check
           (Builds solid clearance cylinders of `head_dia + 1.2 mm` x `driver_reach_mm`
            along each fastener's outward axis; verifies bench vs on-host access!)
  Gate 4 — Part Assembly Slide-On Path Check
           (Sweeps each part along single- or multi-segment install vectors to prove
            collision-free assembly without disassembling the host!)
  Gate 5 — Parametric Ratio Swap Stress Test + Quantitative Compactness/Mass Scorecard
           (Verifies `--param` swaps produce 0 errors & 0 collisions, and reports volume/mass/bbox)

CLI Usage:
  python -m antigravity_cad.verify_design <target.sc> --manifest <manifest.json> [manifest2.json ...]
      [--context auto|none|file1.sc,file2.sc]
      [--gates 1,2,3,4,5]
      [--full-suite] [--run-sketch-audit] [--run-dfm] [--run-planner] [--fea-loadcases lc.json]
      [--min-overlap-mm3 0.05]
      [--out report.json]

Exit code: 0 if ALL requested gates/tools PASS, 1 if ANY gate/tool FAILS.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from antigravity_cad import sc_client as SC

# Project-agnostic defaults (override per-project via manifest JSON fields:
# `ref_bodies`, `ref_only_allowed_pairs`, `ref_bbox`, `context_files`).
DEFAULT_REF_BODIES: set[str] = set()
DEFAULT_REF_ONLY_ALLOWED_PAIRS: set[frozenset[str]] = set()


def _vec_norm(v: Sequence[float]) -> List[float]:
    n = math.sqrt(sum(float(c) ** 2 for c in v))
    if n < 1e-12:
        raise ValueError(f"Zero-length vector: {v}")
    return [float(c) / n for c in v]


def _merge_manifests(paths: Sequence[Path]) -> Dict[str, Any]:
    """Merge 1 or more manifest JSON files cleanly."""
    merged: Dict[str, Any] = {
        "name": "",
        "ref_bodies": [],
        "ref_only_allowed_pairs": [],
        "ref_bbox": None,
        "context_files": [],
        "context_inserts": [],
        "mod_bodies": [],
        "printed_bodies": [],
        "ignore_pairs": [],
        "slew": {
            "stage_x_bodies": [],
            "stage_x_travels": [],
            "stage_yz_bodies": [],
            "stage_yz_corners": [],
            "rotating_gears": [],
        },
        "fasteners": [],
        "assembly_paths": [],
        "ratio_swaps": [],
    }
    names: List[str] = []
    for p in paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        if data.get("name"):
            names.append(str(data["name"]))
        if data.get("ref_bbox") and merged["ref_bbox"] is None:
            merged["ref_bbox"] = data["ref_bbox"]
        for k in (
            "ref_bodies", "ref_only_allowed_pairs", "context_files", "context_inserts",
            "mod_bodies", "printed_bodies", "ignore_pairs",
            "fasteners", "assembly_paths", "ratio_swaps",
        ):
            if data.get(k):
                merged[k].extend(data[k])
        if "slew" in data and isinstance(data["slew"], dict):
            s = data["slew"]
            if s.get("stage_x_bodies"):
                merged["slew"]["stage_x_bodies"] = list(dict.fromkeys(
                    merged["slew"]["stage_x_bodies"] + list(s["stage_x_bodies"])
                ))
            if s.get("stage_x_travels"):
                merged["slew"]["stage_x_travels"] = list(s["stage_x_travels"])
            if s.get("stage_yz_bodies"):
                merged["slew"]["stage_yz_bodies"] = list(dict.fromkeys(
                    merged["slew"]["stage_yz_bodies"] + list(s["stage_yz_bodies"])
                ))
            if s.get("stage_yz_corners"):
                merged["slew"]["stage_yz_corners"] = list(s["stage_yz_corners"])
            if s.get("rotating_gears"):
                merged["slew"]["rotating_gears"].extend(s["rotating_gears"])
    merged["name"] = " + ".join(names) if names else "Unnamed Design"
    merged["ref_bodies"] = list(dict.fromkeys(merged["ref_bodies"]))
    merged["mod_bodies"] = list(dict.fromkeys(merged["mod_bodies"]))
    merged["printed_bodies"] = list(dict.fromkeys(merged["printed_bodies"]))
    return merged


def _resolve_path(p_str: str) -> Path:
    p = Path(p_str)
    if p.is_absolute():
        return p
    return p.resolve()


def _is_standalone_part_file(
    target_sc: Path,
    eval_bodies: Sequence[str],
    context_arg: str,
    manifest: Optional[Dict[str, Any]] = None,
) -> bool:
    if context_arg == "none":
        return False
    if context_arg != "auto":
        return True
    stem = target_sc.stem.lower()
    if stem.startswith("asm_") or stem.endswith("_master"):
        return False
    ref_set = set((manifest or {}).get("ref_bodies") or DEFAULT_REF_BODIES)
    if ref_set and any(b in ref_set for b in eval_bodies):
        return False
    return bool((manifest or {}).get("context_files") or (manifest or {}).get("context_inserts"))


def _build_context_prefix(
    target_sc: Path,
    standalone_mode: bool,
    context_arg: str,
    manifest: Dict[str, Any],
) -> Tuple[Optional[Path], List[SC.Cmd]]:
    """Return `(in_file, prefix_cmds)` to initialize the full verification scene."""
    if not standalone_mode:
        return target_sc, []

    cmds: List[SC.Cmd] = []
    cmds.append(SC.cmd("component.insert_design", path=str(target_sc.resolve()), name=f"Target_{target_sc.stem}"))

    if context_arg == "auto":
        for cf in manifest.get("context_files", []):
            cp = _resolve_path(str(cf))
            if cp.exists():
                cmds.append(SC.cmd("component.insert_design", path=str(cp), name=f"Ctx_{cp.stem}"))
    else:
        for raw in context_arg.split(","):
            raw = raw.strip()
            if raw:
                cp = _resolve_path(raw)
                cmds.append(SC.cmd("component.insert_design", path=str(cp), name=f"Ctx_{cp.stem}"))

    for idx, item in enumerate(manifest.get("context_inserts", [])):
        ip = _resolve_path(item["path"])
        ins_kw: Dict[str, Any] = {
            "path": str(ip),
            "name": item.get("name", f"CtxExtra_{idx+1}"),
        }
        for opt in ("translate", "axis", "angle", "origin", "matrix", "reuse"):
            if opt in item and item[opt] is not None:
                ins_kw[opt] = item[opt]
        cmds.append(SC.cmd("component.insert_design", **ins_kw))

    return None, cmds


def _ref_base_name(name: str, ref_set: Optional[Sequence[str]] = None) -> str:
    """Strip SolidCraft duplicate suffix like ' (2)' or ' (occ:1)' to match base reference names."""
    refs = ref_set if ref_set is not None else DEFAULT_REF_BODIES
    for r in refs:
        if name == r or name.startswith(r + " ("):
            return r
    return name


def _is_ref_body(name: str, ref_set: Optional[Sequence[str]] = None) -> bool:
    refs = set(ref_set) if ref_set is not None else DEFAULT_REF_BODIES
    if name.lower().startswith("ref_"):
        return True
    return _ref_base_name(name, refs) in refs


def _classify_bodies(
    all_body_names: Sequence[str],
    manifest: Dict[str, Any],
) -> Tuple[List[str], List[str], List[str]]:
    """Partition world body names into `(ref_bodies, mod_bodies, printed_bodies)`."""
    all_set = list(all_body_names)
    ref_cfg = manifest.get("ref_bodies") or []
    ref_bodies = [b for b in all_set if _is_ref_body(b, ref_cfg)]
    if manifest.get("mod_bodies"):
        wanted = set(manifest["mod_bodies"])
        mod_bodies = [b for b in all_set if b in wanted or any(b.startswith(w + " ") for w in wanted)]
        for b in all_set:
            if not _is_ref_body(b, ref_cfg) and b not in mod_bodies:
                mod_bodies.append(b)
    else:
        mod_bodies = [b for b in all_set if not _is_ref_body(b, ref_cfg)]

    if manifest.get("printed_bodies"):
        pw = set(manifest["printed_bodies"])
        printed_bodies = [b for b in mod_bodies if b in pw or any(b.startswith(w + " ") for w in pw)]
    else:
        printed_bodies = [b for b in mod_bodies if "servo" not in b.lower() and "motor" not in b.lower()]

    return ref_bodies, mod_bodies, printed_bodies


def _is_ignored_pair(
    a: str,
    b: str,
    extra_ignore: Sequence[Sequence[str]],
    *,
    ref_bodies: Optional[Sequence[str]] = None,
    ref_allowed_pairs: Optional[Sequence[Sequence[str]]] = None,
) -> bool:
    pair = frozenset((a, b))
    refs = set(ref_bodies) if ref_bodies is not None else DEFAULT_REF_BODIES
    allowed_ref = {frozenset((p[0], p[1])) for p in (ref_allowed_pairs or []) if len(p) == 2} | DEFAULT_REF_ONLY_ALLOWED_PAIRS
    if _is_ref_body(a, refs) and _is_ref_body(b, refs):
        base_pair = frozenset((_ref_base_name(a, refs), _ref_base_name(b, refs)))
        if base_pair in allowed_ref or _ref_base_name(a, refs) == _ref_base_name(b, refs):
            return True
    for ig in extra_ignore:
        if len(ig) == 2 and frozenset((ig[0], ig[1])) == pair:
            return True
    return False


def _filter_overlaps(
    overlaps: Sequence[Dict[str, Any]],
    *,
    min_overlap_mm3: float,
    extra_ignore: Sequence[Sequence[str]],
    only_involving: Optional[Sequence[str]] = None,
    ref_bodies: Optional[Sequence[str]] = None,
    ref_allowed_pairs: Optional[Sequence[Sequence[str]]] = None,
) -> List[Dict[str, Any]]:
    """Filter raw SolidCraft overlap records to genuine collisions >= min_overlap_mm3."""
    inv_set = set(only_involving) if only_involving is not None else None
    out: List[Dict[str, Any]] = []
    for ov in overlaps:
        a, b = str(ov.get("a", "")), str(ov.get("b", ""))
        vol = float(ov.get("volume_mm3", 0.0))
        if vol < min_overlap_mm3:
            continue
        if _is_ignored_pair(a, b, extra_ignore, ref_bodies=ref_bodies, ref_allowed_pairs=ref_allowed_pairs):
            continue
        if inv_set is not None and (a not in inv_set and b not in inv_set):
            continue
        out.append({
            "a": a,
            "b": b,
            "volume_mm3": round(vol, 4),
            "center": [round(float(c), 2) for c in ov.get("center", [0, 0, 0])],
            "bbox": ov.get("bbox"),
        })
    return out


def _build_body_occ_map(
    comp_list_res: Dict[str, Any],
    scene_body_names: Sequence[str],
) -> Dict[str, Dict[str, Any]]:
    """Map each world body name -> {occ_id, occ_name, comp_body_count, comp_occ_count}."""
    name_set = set(scene_body_names)
    mapping: Dict[str, Dict[str, Any]] = {}
    comps = comp_list_res.get("components", [])
    for comp in comps:
        raw_bodies = comp.get("bodies", [])
        if not isinstance(raw_bodies, list) or not raw_bodies:
            continue
        occs = comp.get("occurrences", [])
        if not occs:
            continue
        for idx, occ in enumerate(occs):
            oid = occ["id"]
            oname = occ["name"]
            for bname in raw_bodies:
                # SolidCraft names world bodies:
                #   1st occurrence -> bname (unless taken, then "bname (occ_name)" or "bname (2)")
                #   2nd+ occurrence -> "bname (occ_name)" or "bname (k)"
                cand_tagged = f"{bname} ({oname})"
                cand_num = f"{bname} ({idx + 1})"
                chosen: Optional[str] = None
                if cand_tagged in name_set and cand_tagged not in mapping:
                    chosen = cand_tagged
                elif idx == 0 and bname in name_set and bname not in mapping:
                    chosen = bname
                elif cand_num in name_set and cand_num not in mapping:
                    chosen = cand_num
                elif bname in name_set and bname not in mapping:
                    chosen = bname
                if chosen is not None:
                    mapping[chosen] = {
                        "occ_id": oid,
                        "occ_name": oname,
                        "comp_body_count": len(raw_bodies),
                        "comp_occ_count": len(occs),
                    }
    return mapping


def _emit_move_cmds(
    bodies: Sequence[str],
    body_occ_map: Dict[str, Dict[str, Any]],
    *,
    translate: Optional[Sequence[float]] = None,
    axis: Optional[Sequence[float]] = None,
    angle_deg: Optional[float] = None,
    origin: Optional[Sequence[float]] = None,
) -> List[SC.Cmd]:
    """Emit fast (~15 ms), multi-instance-safe move commands for a set of world bodies.

    - Uses `occurrence.move(..., space="world", move_grounded=True)` whenever a body is
      in a 1-body component OR a multi-occurrence component (e.g. reused Pinion / XL430),
      so shared instances move independently in world coordinates without mutating siblings.
    - Uses one-body-at-a-time `solid.move(bodies=[b], ...)` when moving a single body
      inside a multi-body single-occurrence component (avoids SolidCraft's slow multi-component
      `solid.move` rebuild).
    """
    cmds: List[SC.Cmd] = []
    moved_occs: set = set()
    for b in bodies:
        info = body_occ_map.get(b)
        use_occ = (
            info is not None
            and (info["comp_body_count"] == 1 or info["comp_occ_count"] > 1)
        )
        if use_occ and info is not None:
            oid = info["occ_id"]
            if oid in moved_occs:
                continue
            moved_occs.add(oid)
            kw: Dict[str, Any] = {
                "occurrence": oid,
                "space": "world",
                "move_grounded": True,
            }
            if translate is not None:
                kw["translate"] = [float(c) for c in translate]
            if axis is not None and angle_deg is not None:
                kw["axis"] = [float(c) for c in axis]
                kw["angle"] = f"{float(angle_deg)} deg"
                if origin is not None:
                    kw["origin"] = [float(c) for c in origin]
            cmds.append(SC.cmd("occurrence.move", **kw))
        else:
            kw2: Dict[str, Any] = {"bodies": [b]}
            if translate is not None:
                kw2["translate"] = [float(c) for c in translate]
            if axis is not None and angle_deg is not None:
                kw2["axis"] = [float(c) for c in axis]
                kw2["angle"] = float(angle_deg)
                if origin is not None:
                    kw2["origin"] = [float(c) for c in origin]
            cmds.append(SC.cmd("solid.move", **kw2))
    return cmds


def _unlock_joints_cmds(scene_info: Dict[str, Any]) -> List[SC.Cmd]:
    """Delete joints inside temporary headless verification runs so occurrence.move isn't reverted."""
    return [SC.cmd("joint.delete", joint=jid) for jid in scene_info.get("joint_ids", [])]


# ==============================================================================
# GATE 1 — Exact Static B-Rep Interference & Bottom-Up Hygiene
# ==============================================================================

def run_gate1(
    target_sc: Path,
    standalone_mode: bool,
    in_file: Optional[Path],
    prefix_cmds: Sequence[SC.Cmd],
    manifest: Dict[str, Any],
    min_overlap_mm3: float,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run Gate 1 and return `(gate1_result, scene_info)`."""
    t0 = time.time()
    errors: List[str] = []

    # 1A. Direct evaluation of target_sc itself
    eval_target = SC.eval_design(target_sc, timeout=180)
    target_errors = eval_target.get("errors") or []
    target_bodies = eval_target.get("bodies", [])
    target_body_names = [b["name"] for b in target_bodies]
    open_bodies = [b["name"] for b in target_bodies if not b.get("closed", False)]

    if target_errors:
        errors.append(f"Timeline/eval errors in {target_sc.name}: {target_errors}")
    if open_bodies:
        errors.append(f"Non-closed (open) solid bodies: {open_bodies}")

    # Check zero leaked Ref_* or host reference bodies in standalone part files
    leaked_ref_bodies: List[str] = []
    ref_cfg = manifest.get("ref_bodies") or []
    if standalone_mode:
        for bn in target_body_names:
            if _is_ref_body(bn, ref_cfg) or bn.lower().startswith("ref_") or "ref_" in bn.lower():
                leaked_ref_bodies.append(bn)
        if leaked_ref_bodies:
            errors.append(
                f"Leaked reference bodies in standalone part {target_sc.name} "
                f"(forgot `solid.remove` at end of timeline!): {leaked_ref_bodies}"
            )

    # 1B. Full scene measure + component/joint map + exact B-Rep interference
    cmds: List[SC.Cmd] = list(prefix_cmds)
    cmds.append(SC.cmd("inspect.measure"))
    cmds.append(SC.cmd("component.list", compact=True, bodies=True))
    cmds.append(SC.cmd("joint.list"))
    cmds.append(SC.cmd("inspect.interference"))
    res = SC.run_script(cmds, in_file=in_file, results=True, param_check="strict", timeout=240)
    meas_res = res[-4]
    comp_res = res[-3]
    joint_res = res[-2]
    interf_res = res[-1]

    scene_bodies = meas_res.get("bodies", [])
    scene_body_names = [b["name"] for b in scene_bodies]
    ref_bodies, mod_bodies, printed_bodies = _classify_bodies(scene_body_names, manifest)
    body_occ_map = _build_body_occ_map(comp_res, scene_body_names)
    joint_ids = [j["id"] for j in joint_res.get("joints", [])]

    extra_ignore = manifest.get("ignore_pairs", [])
    ref_allowed_pairs = manifest.get("ref_only_allowed_pairs", [])
    try:
        raw_overlaps, interf_meta = SC._validate_interference_payload([interf_res])
    except RuntimeError as exc:
        raw_overlaps = interf_res.get("interferences", interf_res.get("overlaps", [])) if isinstance(interf_res, dict) else []
        interf_meta = interf_res if isinstance(interf_res, dict) else {}
        errors.append(str(exc))
    mod_collisions = _filter_overlaps(
        raw_overlaps,
        min_overlap_mm3=min_overlap_mm3,
        extra_ignore=extra_ignore,
        only_involving=mod_bodies,
        ref_bodies=ref_bodies,
        ref_allowed_pairs=ref_allowed_pairs,
    )
    unchecked = interf_meta.get("unchecked", [])
    if unchecked:
        errors.append(f"Unchecked bodies in inspect.interference: {unchecked}")
    if mod_collisions:
        for c in mod_collisions:
            errors.append(
                f"Static collision: {c['a']} <-> {c['b']} "
                f"(vol={c['volume_mm3']} mm3 @ {c['center']})"
            )

    gate1 = {
        "gate": "Gate 1 — Static B-Rep Interference & Hygiene",
        "passed": len(errors) == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "standalone_mode": standalone_mode,
        "target_body_count": len(target_body_names),
        "scene_body_count": len(scene_body_names),
        "open_bodies": open_bodies,
        "leaked_ref_bodies": leaked_ref_bodies,
        "checked_bodies": interf_res.get("checked", len(scene_body_names)),
        "unchecked_bodies": unchecked,
        "total_raw_overlaps": len(raw_overlaps),
        "mod_collisions": mod_collisions,
        "errors": errors,
    }
    scene_info = {
        "eval_target": eval_target,
        "scene_bodies": scene_bodies,
        "scene_body_names": scene_body_names,
        "ref_bodies": ref_bodies,
        "mod_bodies": mod_bodies,
        "printed_bodies": printed_bodies,
        "body_occ_map": body_occ_map,
        "joint_ids": joint_ids,
    }
    return gate1, scene_info


# ==============================================================================
# GATE 2 — Multi-Axis Full-Slew & 360-deg Gear Rotation B-Rep Collision Sweep
# ==============================================================================

def _run_sc_rigid_check(
    commands: Sequence[SC.Cmd],
    *,
    in_file: Optional[Path] = None,
    timeout: int = 600,
) -> List[Dict[str, Any]]:
    """Run rigid-body transform / driver-probe clearance checks with `--validation off`
    (skips redundant per-move SMLib topology validation on pure transforms while keeping
    100% exact B-Rep `inspect.clearance` math!)."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="sc_rigid_") as td:
        script_path = Path(td) / "script.json"
        json_out = Path(td) / "out.json"
        script_path.write_text(json.dumps({"commands": list(commands)}, indent=2), encoding="utf-8")
        args = [
            SC.SC_EXE, "run", str(script_path),
            "--param-check", "strict",
            "--validation", "off",
            "--json-out", str(json_out),
            "--results",
        ]
        if in_file is not None:
            args.extend(["--in", str(in_file)])
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out_data = json.loads(json_out.read_text(encoding="utf-8")) if json_out.exists() else {}
        if proc.returncode != 0:
            raise RuntimeError(
                f"solidcraft-cli run failed (rc={proc.returncode})\n"
                f"STDERR: {proc.stderr.strip()}\n"
                f"JSON_OUT: {json.dumps(out_data)[:1000]}"
            )
        return out_data.get("results", out_data) if isinstance(out_data, dict) else out_data


def run_gate2(
    in_file: Optional[Path],
    prefix_cmds: Sequence[SC.Cmd],
    manifest: Dict[str, Any],
    scene_info: Dict[str, Any],
    min_overlap_mm3: float,
) -> Dict[str, Any]:
    """Batch ALL slew corners + Stage X travel + 8-angle gear rotations in ONE headless run."""
    t0 = time.time()
    all_names = set(scene_info["scene_body_names"])
    mod_bodies = scene_info["mod_bodies"]
    body_occ_map = scene_info.get("body_occ_map", {})
    extra_ignore = manifest.get("ignore_pairs", [])
    slew_cfg = manifest.get("slew", {})

    cmds: List[SC.Cmd] = list(prefix_cmds) + _unlock_joints_cmds(scene_info)
    check_tags: List[Tuple[int, str, Optional[List[str]], Optional[List[List[str]]]]] = []

    # 2A. Linear Stage X travel sweep (manifest-driven; empty default for project-agnostic builds)
    x_bodies = [b for b in slew_cfg.get("stage_x_bodies", []) if b in all_names]
    x_travels = [float(x) for x in slew_cfg.get("stage_x_travels", [])]
    if x_bodies and x_travels and mod_bodies:
        cur_x = 0.0
        for dx in x_travels:
            if abs(dx - cur_x) > 1e-6:
                cmds.extend(_emit_move_cmds(x_bodies, body_occ_map, translate=[dx - cur_x, 0.0, 0.0]))
                cur_x = dx
            if abs(dx) > 1e-6:  # dX=0 already verified in Gate 1
                cmds.append(SC.cmd(
                    "inspect.clearance",
                    bodies=mod_bodies,
                    against=x_bodies,
                    clearance=0.0,
                    min_volume=min_overlap_mm3,
                ))
                check_tags.append((len(cmds) - 1, f"Stage_X dX={dx:+.1f} mm", mod_bodies, []))
        if abs(cur_x) > 1e-6:
            cmds.extend(_emit_move_cmds(x_bodies, body_occ_map, translate=[-cur_x, 0.0, 0.0]))

    # 2B. Stage Y + Z extreme corners (manifest-driven; zero hardcoded project part names)
    yz_listed = list(slew_cfg.get("stage_yz_bodies", []))
    yz_exclude = set(slew_cfg.get("stage_yz_exclude_bodies", []))
    yz_bodies: List[str] = []
    for cand in yz_listed:
        for bn in scene_info["scene_body_names"]:
            if not (bn == cand or bn.startswith(cand + " ")):
                continue
            if bn in yz_bodies or bn in yz_exclude:
                continue
            yz_bodies.append(bn)

    yz_moving_mod = [b for b in yz_bodies if b in mod_bodies]
    yz_static = [b for b in scene_info["scene_body_names"] if b not in yz_bodies]
    yz_corners = slew_cfg.get("stage_yz_corners", [])

    if yz_bodies and yz_static and (yz_moving_mod or mod_bodies):
        # Check ONLY moving mod bodies against static bodies (+ moving ref against static mod!)
        yz_check_a = yz_moving_mod if yz_moving_mod else yz_bodies
        yz_static_mod = [b for b in yz_static if b in mod_bodies]
        yz_moving_ref = [b for b in yz_bodies if b not in mod_bodies]

        cur_y, cur_z = 0.0, 0.0
        for dy, dz in yz_corners:
            dy, dz = float(dy), float(dz)
            step_y, step_z = dy - cur_y, dz - cur_z
            if abs(step_y) > 1e-6 or abs(step_z) > 1e-6:
                cmds.extend(_emit_move_cmds(yz_bodies, body_occ_map, translate=[0.0, step_y, step_z]))
                cur_y, cur_z = dy, dz
            if yz_moving_mod:
                cmds.append(SC.cmd(
                    "inspect.clearance",
                    bodies=yz_moving_mod,
                    against=yz_static,
                    clearance=0.0,
                    min_volume=min_overlap_mm3,
                ))
                check_tags.append((len(cmds) - 1, f"Stage_YZ mod (dY={dy:+.1f}, dZ={dz:+.1f}) mm", mod_bodies, []))
            if yz_moving_ref and yz_static_mod:
                cmds.append(SC.cmd(
                    "inspect.clearance",
                    bodies=yz_moving_ref,
                    against=yz_static_mod,
                    clearance=0.0,
                    min_volume=min_overlap_mm3,
                ))
                check_tags.append((len(cmds) - 1, f"Stage_YZ ref->focus (dY={dy:+.1f}, dZ={dz:+.1f}) mm", mod_bodies, []))
        if abs(cur_y) > 1e-6 or abs(cur_z) > 1e-6:
            cmds.extend(_emit_move_cmds(yz_bodies, body_occ_map, translate=[0.0, -cur_y, -cur_z]))

    # 2C. 360-deg Split-Collar Clamp Gear Rotation Sweep (8 angles: 0, 45, ..., 315 deg)
    rot_gears = slew_cfg.get("rotating_gears", [])
    angles = [45.0 * i for i in range(1, 8)]  # 0 deg already verified in Gate 1
    for g in rot_gears:
        g_name = g.get("name", g.get("body", "Gear"))
        g_body = g["body"]
        if g_body not in all_names:
            continue
        origin = [float(c) for c in g["origin"]]
        axis = _vec_norm(g["axis"])
        coupled = g.get("coupled_pinion")
        g_ignore = set(g.get("ignore_bodies", []))
        # The concentric shaft/knob clamped inside this split-collar gear rotates rigidly WITH
        # the gear (bore fit is already verified in Gate 1); declare `clamped_knob` or `ignore_bodies` in manifest.
        if g.get("clamped_knob"):
            g_ignore.add(str(g["clamped_knob"]))
        coupled_body: Optional[str] = None
        coupled_origin: Optional[List[float]] = None
        coupled_axis: Optional[List[float]] = None
        coupled_ratio: float = 0.0

        if coupled and coupled.get("body") in all_names:
            coupled_body = coupled["body"]
            coupled_origin = [float(c) for c in coupled["origin"]]
            coupled_axis = _vec_norm(coupled["axis"])
            coupled_ratio = float(coupled["ratio"])

        against_bodies = [
            b for b in scene_info["scene_body_names"]
            if b != g_body and b != coupled_body and b not in g_ignore
        ]
        cur_ang = 0.0
        for ang in angles:
            d_ang = ang - cur_ang
            cmds.extend(_emit_move_cmds([g_body], body_occ_map, axis=axis, angle_deg=d_ang, origin=origin))
            if coupled_body and coupled_origin and coupled_axis:
                cmds.extend(_emit_move_cmds(
                    [coupled_body], body_occ_map,
                    axis=coupled_axis, angle_deg=d_ang * coupled_ratio, origin=coupled_origin,
                ))
            cur_ang = ang
            # Check rotating split-collar clamp gear (pinch ear!) against ALL surroundings
            # (brackets, servos, bellows, frame, base, coarse knob, other gear)
            cmds.append(SC.cmd(
                "inspect.clearance",
                bodies=[g_body],
                against=against_bodies,
                clearance=0.0,
                min_volume=min_overlap_mm3,
            ))
            check_tags.append((len(cmds) - 1, f"Gear {g_name} @ {ang:.0f} deg", [g_body], []))
            # Also check gear <-> coupled pinion tooth mesh if coupled_pinion is given
            if coupled_body:
                cmds.append(SC.cmd(
                    "inspect.clearance",
                    bodies=[g_body],
                    against=[coupled_body],
                    clearance=0.0,
                    min_volume=min_overlap_mm3,
                ))
                check_tags.append((len(cmds) - 1, f"Gear {g_name}<->Pinion @ {ang:.0f} deg", [g_body, coupled_body], []))
        # Restore to 0 deg
        cmds.extend(_emit_move_cmds([g_body], body_occ_map, axis=axis, angle_deg=-cur_ang, origin=origin))
        if coupled_body and coupled_origin and coupled_axis:
            cmds.extend(_emit_move_cmds(
                [coupled_body], body_occ_map,
                axis=coupled_axis, angle_deg=-cur_ang * coupled_ratio, origin=coupled_origin,
            ))

    if not check_tags:
        return {
            "gate": "Gate 2 — Multi-Axis Full-Slew & 360-deg Rotation Sweep",
            "passed": True,
            "elapsed_s": round(time.time() - t0, 2),
            "poses_checked": 0,
            "note": "No slew bodies or rotating gears configured/present in scene.",
            "failures": [],
        }

    res = _run_sc_rigid_check(cmds, in_file=in_file, timeout=600)
    failures: List[Dict[str, Any]] = []
    pose_summary: List[Dict[str, Any]] = []
    for step_idx, label, involving, pose_ign in check_tags:
        cl = res[step_idx]
        cols = _filter_overlaps(
            cl.get("overlaps", []),
            min_overlap_mm3=min_overlap_mm3,
            extra_ignore=list(extra_ignore) + list(pose_ign or []),
            only_involving=involving,
            ref_bodies=scene_info.get("ref_bodies"),
            ref_allowed_pairs=manifest.get("ref_only_allowed_pairs", []),
        )
        pose_summary.append({"pose": label, "collisions": len(cols)})
        if cols:
            failures.append({"pose": label, "collisions": cols})

    return {
        "gate": "Gate 2 — Multi-Axis Full-Slew & 360-deg Rotation Sweep",
        "passed": len(failures) == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "poses_checked": len(check_tags),
        "pose_summary": pose_summary,
        "failures": failures,
    }


# ==============================================================================
# GATE 3 — Screw Insertion & Hex-Driver Access Check
# ==============================================================================

def run_gate3(
    in_file: Optional[Path],
    prefix_cmds: Sequence[SC.Cmd],
    manifest: Dict[str, Any],
    scene_info: Dict[str, Any],
    min_overlap_mm3: float,
) -> Dict[str, Any]:
    """Build temporary driver clearance cylinders for every fastener and check access."""
    t0 = time.time()
    fasteners = manifest.get("fasteners", [])
    if not fasteners:
        return {
            "gate": "Gate 3 — Screw Insertion & Hex-Driver Access",
            "passed": True,
            "elapsed_s": 0.0,
            "fasteners_checked": 0,
            "note": "No fasteners listed in manifest.",
            "failures": [],
        }

    all_bodies = list(scene_info["scene_body_names"])
    mod_bodies = list(scene_info["mod_bodies"])

    cmds: List[SC.Cmd] = list(prefix_cmds)
    cmds.append(SC.cmd("component.activate", component=0))

    probe_meta: List[Tuple[str, Dict[str, Any], List[str]]] = []
    # (probe_body_name, fastener_dict, against_bodies)

    for idx, f in enumerate(fasteners):
        fname = str(f.get("name", f"Fastener_{idx+1}"))
        safe_name = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in fname)
        probe_name = f"DriverProbe_{idx+1}_{safe_name}"

        origin = [float(c) for c in f["origin_xyz"]]
        axis = _vec_norm(f["axis_dir"])
        head_dia = float(f.get("head_dia", 5.5))
        shaft_len = float(f.get("shaft_len", 16.0))
        reach = float(f.get("driver_reach_mm", max(40.0, shaft_len + 15.0)))
        start_offset = float(f.get("start_offset_mm", 0.6))
        stage = str(f.get("stage", "on_host")).lower()
        ignore_b = set(f.get("ignore_bodies", [])) | set(f.get("installed_after", []))

        probe_dia = head_dia + 1.2
        base_pt = [origin[i] + axis[i] * start_offset for i in range(3)]

        cmds.append(SC.cmd(
            "solid.cylinder",
            diameter=probe_dia,
            height=reach,
            base=base_pt,
            axis=axis,
            operation="new_body",
            body_name=probe_name,
        ))

        if stage == "bench":
            against = [b for b in mod_bodies if b not in ignore_b]
        else:
            against = [b for b in all_bodies if b not in ignore_b]

        probe_meta.append((probe_name, f, against))

    # Run per-stage clearance checks in the SAME headless script (fast!)
    # Group by identical `against` tuple to minimize inspect.clearance calls
    groups: Dict[Tuple[str, ...], List[str]] = {}
    for pname, _, against in probe_meta:
        key = tuple(sorted(against))
        groups.setdefault(key, []).append(pname)

    check_steps: List[Tuple[int, List[str]]] = []
    for against_tuple, pnames in groups.items():
        if not against_tuple:
            continue
        cmds.append(SC.cmd(
            "inspect.clearance",
            bodies=pnames,
            against=list(against_tuple),
            clearance=0.0,
            min_volume=min_overlap_mm3,
        ))
        check_steps.append((len(cmds) - 1, pnames))

    res = SC.run_script(cmds, in_file=in_file, results=True, param_check="strict", timeout=240)

    # Map probe_name -> blocking overlaps
    hits_by_probe: Dict[str, List[Dict[str, Any]]] = {p[0]: [] for p in probe_meta}
    for step_idx, _ in check_steps:
        cl = res[step_idx]
        for ov in cl.get("overlaps", []):
            vol = float(ov.get("volume_mm3", 0.0))
            if vol < min_overlap_mm3:
                continue
            a, b = str(ov.get("a", "")), str(ov.get("b", ""))
            if a in hits_by_probe:
                hits_by_probe[a].append({
                    "blocker": b,
                    "volume_mm3": round(vol, 3),
                    "center": [round(float(c), 2) for c in ov.get("center", [0, 0, 0])],
                })
            elif b in hits_by_probe:
                hits_by_probe[b].append({
                    "blocker": a,
                    "volume_mm3": round(vol, 3),
                    "center": [round(float(c), 2) for c in ov.get("center", [0, 0, 0])],
                })

    details: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for pname, f, _ in probe_meta:
        hits = hits_by_probe[pname]
        rec = {
            "name": f.get("name", pname),
            "stage": f.get("stage", "on_host"),
            "probe_dia_mm": round(float(f.get("head_dia", 5.5)) + 1.2, 2),
            "reach_mm": float(f.get("driver_reach_mm", 40.0)),
            "passed": len(hits) == 0,
            "blockers": hits,
        }
        details.append(rec)
        if hits:
            failures.append(rec)

    return {
        "gate": "Gate 3 — Screw Insertion & Hex-Driver Access",
        "passed": len(failures) == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "fasteners_checked": len(probe_meta),
        "details": details,
        "failures": failures,
    }


# ==============================================================================
# GATE 4 — Part Assembly Slide-On Path Check
# ==============================================================================

def run_gate4(
    in_file: Optional[Path],
    prefix_cmds: Sequence[SC.Cmd],
    manifest: Dict[str, Any],
    scene_info: Dict[str, Any],
    min_overlap_mm3: float,
) -> Dict[str, Any]:
    """Sweep each mod part along its physical installation path to prove no disassembly needed."""
    t0 = time.time()
    paths_cfg = manifest.get("assembly_paths", [])
    if not paths_cfg:
        return {
            "gate": "Gate 4 — Part Assembly Slide-On Path Check",
            "passed": True,
            "elapsed_s": 0.0,
            "paths_checked": 0,
            "note": "No assembly_paths listed in manifest.",
            "failures": [],
        }

    all_names = set(scene_info["scene_body_names"])
    ref_bodies = list(scene_info["ref_bodies"])
    body_occ_map = scene_info.get("body_occ_map", {})
    extra_ignore = manifest.get("ignore_pairs", [])

    cmds: List[SC.Cmd] = list(prefix_cmds) + _unlock_joints_cmds(scene_info)
    check_tags: List[Tuple[int, str, List[str]]] = []

    for p_idx, item in enumerate(paths_cfg):
        pname = str(item.get("name", f"Path_{p_idx+1}"))
        moving = [b for b in item.get("bodies", []) if b in all_names]
        if not moving:
            continue

        # Optional temporary stage Z-raise before installing (manifest-driven `stage_z_bodies`)
        stage_z_off = float(item.get("stage_z_offset_mm", 0.0))
        stage_z_bodies = [
            b for b in item.get("stage_z_bodies", [])
            if b in all_names and b not in moving
        ]
        if abs(stage_z_off) > 1e-6 and stage_z_bodies:
            cmds.extend(_emit_move_cmds(stage_z_bodies + moving, body_occ_map, translate=[0.0, 0.0, stage_z_off]))

        # Determine blocking bodies: by default all host ref bodies + optional already_installed
        against_spec = item.get("against", "host")
        already_installed = [b for b in item.get("already_installed", []) if b in all_names]
        ignore_b = set(item.get("ignore_bodies", []))
        if against_spec in ("host", "microscope"):
            against = [b for b in ref_bodies + already_installed if b not in moving and b not in ignore_b]
        elif against_spec == "all_other":
            against = [b for b in scene_info["scene_body_names"] if b not in moving and b not in ignore_b]
        elif isinstance(against_spec, list):
            against = [b for b in against_spec if b in all_names and b not in moving and b not in ignore_b]
        else:
            against = [b for b in ref_bodies if b not in moving and b not in ignore_b]

        # Build segments: either multi-segment `waypoints` [[vx, vy, vz, dist, steps?], ...]
        # or single segment `vector` + `distance_mm` + `steps`
        segments: List[Tuple[List[float], float, int]] = []
        if item.get("waypoints"):
            for wp in item["waypoints"]:
                vec = _vec_norm(wp[:3])
                dist = float(wp[3])
                steps = int(wp[4]) if len(wp) > 4 else max(4, int(math.ceil(dist / 6.0)))
                segments.append((vec, dist, steps))
        else:
            vec = _vec_norm(item["vector"])
            dist = float(item.get("distance_mm", 50.0))
            steps = int(item.get("steps", max(6, int(math.ceil(dist / 6.0)))))
            segments.append((vec, dist, steps))

        total_shift = [0.0, 0.0, 0.0]
        cum_dist = 0.0
        for seg_i, (vec, dist, steps) in enumerate(segments):
            d_step = dist / max(1, steps)
            for s in range(1, steps + 1):
                delta = [vec[k] * d_step for k in range(3)]
                cmds.extend(_emit_move_cmds(moving, body_occ_map, translate=delta))
                for k in range(3):
                    total_shift[k] += delta[k]
                cum_dist += d_step
                if against:
                    cmds.append(SC.cmd(
                        "inspect.clearance",
                        bodies=moving,
                        against=against,
                        clearance=0.0,
                        min_volume=min_overlap_mm3,
                    ))
                    check_tags.append((
                        len(cmds) - 1,
                        f"{pname} [seg{seg_i+1} @ {cum_dist:.1f} mm]",
                        moving,
                    ))

        # Restore moving bodies (and stage Z offset) back to installed pose
        cmds.extend(_emit_move_cmds(moving, body_occ_map, translate=[-total_shift[0], -total_shift[1], -total_shift[2]]))
        if abs(stage_z_off) > 1e-6 and stage_z_bodies:
            cmds.extend(_emit_move_cmds(stage_z_bodies + moving, body_occ_map, translate=[0.0, 0.0, -stage_z_off]))

    if not check_tags:
        return {
            "gate": "Gate 4 — Part Assembly Slide-On Path Check",
            "passed": True,
            "elapsed_s": round(time.time() - t0, 2),
            "paths_checked": 0,
            "failures": [],
        }

    res = _run_sc_rigid_check(cmds, in_file=in_file, timeout=600)
    failures: List[Dict[str, Any]] = []
    for step_idx, label, moving in check_tags:
        cl = res[step_idx]
        cols = _filter_overlaps(
            cl.get("overlaps", []),
            min_overlap_mm3=min_overlap_mm3,
            extra_ignore=extra_ignore,
            only_involving=moving,
            ref_bodies=ref_bodies,
            ref_allowed_pairs=manifest.get("ref_only_allowed_pairs", []),
        )
        if cols:
            failures.append({"step": label, "collisions": cols})

    return {
        "gate": "Gate 4 — Part Assembly Slide-On Path Check",
        "passed": len(failures) == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "paths_checked": len(paths_cfg),
        "sweep_samples_checked": len(check_tags),
        "failures": failures,
    }


# ==============================================================================
# GATE 5 — Parametric Ratio Swap Stress Test + Quantitative Comparison Scorecard
# ==============================================================================

def run_gate5(
    target_sc: Path,
    standalone_mode: bool,
    context_arg: str,
    manifest: Dict[str, Any],
    scene_info: Dict[str, Any],
    min_overlap_mm3: float,
) -> Dict[str, Any]:
    """Run parametric ratio swaps AND compute quantitative comparison scorecard."""
    t0 = time.time()
    swaps = manifest.get("ratio_swaps", [])
    extra_ignore = manifest.get("ignore_pairs", [])
    swap_results: List[Dict[str, Any]] = []
    failures: List[str] = []

    for s_idx, sw in enumerate(swaps):
        sw_name = str(sw.get("name", f"Swap_{s_idx+1}"))
        params = {str(k): str(v) for k, v in sw.get("params", {}).items()}
        sw_sc = _resolve_path(sw["sc_file"]) if sw.get("sc_file") else target_sc
        st0 = time.time()

        try:
            # Evaluate the parametric part/assembly with --param overrides
            ev = SC.eval_design(sw_sc, params=params, timeout=240)
            ev_errors = ev.get("errors") or []
            ev_open = [b["name"] for b in ev.get("bodies", []) if not b.get("closed", False)]

            # Also run interference check with those swapped parameters!
            # If sw_sc is a standalone part file, save a temp mutated .sc and check against microscope context
            sw_is_standalone = _is_standalone_part_file(sw_sc, [b["name"] for b in ev.get("bodies", [])], context_arg, manifest)
            if sw_is_standalone:
                with tempfile.TemporaryDirectory(prefix="sc_swap_") as td:
                    tmp_sc = Path(td) / sw_sc.name
                    SC.run_script(
                        [],
                        in_file=sw_sc,
                        save_file=tmp_sc,
                        params=params,
                        param_check="strict",
                        backup=False,
                        track_baseline=False,
                        timeout=240,
                    )
                    _, pfx = _build_context_prefix(tmp_sc, True, context_arg, manifest)
                    icmds = list(pfx) + [SC.cmd("inspect.measure"), SC.cmd("inspect.interference")]
                    ires = SC.run_script(icmds, results=True, param_check="strict", timeout=240)
                    sw_all = [b["name"] for b in ires[-2].get("bodies", [])]
                    sw_ref, sw_mod, _ = _classify_bodies(sw_all, manifest)
                    raw_sw_overlaps, _ = SC._validate_interference_payload([ires[-1]])
                    sw_cols = _filter_overlaps(
                        raw_sw_overlaps,
                        min_overlap_mm3=min_overlap_mm3,
                        extra_ignore=extra_ignore,
                        only_involving=sw_mod,
                        ref_bodies=sw_ref,
                        ref_allowed_pairs=manifest.get("ref_only_allowed_pairs", []),
                    )
            else:
                icmds = [SC.cmd("inspect.interference")]
                ires = SC.run_script(icmds, in_file=sw_sc, params=params, results=True, param_check="strict", timeout=240)
                raw_sw_overlaps, _ = SC._validate_interference_payload([ires[-1]])
                sw_cols = _filter_overlaps(
                    raw_sw_overlaps,
                    min_overlap_mm3=min_overlap_mm3,
                    extra_ignore=extra_ignore,
                    only_involving=scene_info["mod_bodies"],
                    ref_bodies=scene_info.get("ref_bodies"),
                    ref_allowed_pairs=manifest.get("ref_only_allowed_pairs", []),
                )

            ok = (len(ev_errors) == 0) and (len(ev_open) == 0) and (len(sw_cols) == 0)
            rec = {
                "name": sw_name,
                "sc_file": str(sw_sc.name),
                "params": params,
                "passed": ok,
                "elapsed_s": round(time.time() - st0, 2),
                "eval_errors": ev_errors,
                "open_bodies": ev_open,
                "collisions": sw_cols,
            }
            swap_results.append(rec)
            if not ok:
                failures.append(f"Ratio swap '{sw_name}' failed: errors={ev_errors} open={ev_open} cols={len(sw_cols)}")
        except Exception as exc:
            rec = {
                "name": sw_name,
                "sc_file": str(sw_sc.name),
                "params": params,
                "passed": False,
                "elapsed_s": round(time.time() - st0, 2),
                "exception": str(exc),
            }
            swap_results.append(rec)
            failures.append(f"Ratio swap '{sw_name}' raised exception: {exc}")

    # Quantitative Comparison Scorecard
    scene_bodies = scene_info["scene_bodies"]
    mod_set = set(scene_info["mod_bodies"])
    printed_set = set(scene_info["printed_bodies"])
    body_by_name = {b["name"]: b for b in scene_bodies}

    # Printed volume & mass (PETG 1.27 g/cm3 solid / ~62% effective w/ 4-5 perimeters + 35% gyroid)
    printed_vol_mm3 = 0.0
    per_part_stats: List[Dict[str, Any]] = []
    bracket_curved_faces = 0
    bracket_total_faces = 0
    all_printed_curved_faces = 0
    all_printed_total_faces = 0

    for bn in scene_info["printed_bodies"]:
        b = body_by_name.get(bn)
        if not b:
            continue
        vol = float(b.get("volume_mm3", 0.0))
        printed_vol_mm3 += vol
        ft = b.get("face_types", {})
        total_f = sum(int(v) for v in ft.values()) or int(b.get("faces", 0))
        planar_f = int(ft.get("plane", 0))
        curved_f = max(0, total_f - planar_f)
        all_printed_curved_faces += curved_f
        all_printed_total_faces += total_f

        is_gear = ("gear" in bn.lower()) or ("pinion" in bn.lower())
        if not is_gear:
            bracket_curved_faces += curved_f
            bracket_total_faces += total_f

        per_part_stats.append({
            "body": bn,
            "volume_cm3": round(vol / 1000.0, 2),
            "mass_g_solid_petg": round((vol / 1000.0) * 1.27, 1),
            "est_print_mass_g": round((vol / 1000.0) * 1.27 * 0.65, 1),
            "faces": total_f,
            "curved_face_pct": round(100.0 * curved_f / total_f, 1) if total_f else 0.0,
            "bbox": {
                "min": [round(float(v), 2) for v in b["bbox"]["min"]],
                "max": [round(float(v), 2) for v in b["bbox"]["max"]],
            },
        })

    # Mod overall bounding box & optional overhang past manifest reference envelope
    mod_bboxes = [body_by_name[bn]["bbox"] for bn in scene_info["mod_bodies"] if bn in body_by_name]
    if mod_bboxes:
        m_min = [min(bb["min"][i] for bb in mod_bboxes) for i in range(3)]
        m_max = [max(bb["max"][i] for bb in mod_bboxes) for i in range(3)]
        overhang: Dict[str, Any] = {
            "mod_bbox_min_mm": [round(v, 2) for v in m_min],
            "mod_bbox_max_mm": [round(v, 2) for v in m_max],
            "total_X_span_mm": round(m_max[0] - m_min[0], 2),
            "total_Y_span_mm": round(m_max[1] - m_min[1], 2),
            "total_Z_span_mm": round(m_max[2] - m_min[2], 2),
        }
        ref_bbox = manifest.get("ref_bbox")
        if isinstance(ref_bbox, dict) and "min" in ref_bbox and "max" in ref_bbox:
            overhang["plus_X_past_ref_mm"] = round(max(0.0, m_max[0] - float(ref_bbox["max"][0])), 2)
            overhang["minus_X_past_ref_mm"] = round(max(0.0, float(ref_bbox["min"][0]) - m_min[0]), 2)
            overhang["plus_Y_past_ref_mm"] = round(max(0.0, m_max[1] - float(ref_bbox["max"][1])), 2)
            overhang["minus_Y_past_ref_mm"] = round(max(0.0, float(ref_bbox["min"][1]) - m_min[1]), 2)
    else:
        overhang = {}

    scorecard = {
        "printed_part_count": len(per_part_stats),
        "total_printed_volume_cm3": round(printed_vol_mm3 / 1000.0, 2),
        "total_printed_mass_g_solid_petg": round((printed_vol_mm3 / 1000.0) * 1.27, 1),
        "est_printed_mass_g_65pct": round((printed_vol_mm3 / 1000.0) * 1.27 * 0.65, 1),
        "bracket_curved_face_ratio_pct": (
            round(100.0 * bracket_curved_faces / bracket_total_faces, 1) if bracket_total_faces else 0.0
        ),
        "all_printed_curved_face_ratio_pct": (
            round(100.0 * all_printed_curved_faces / all_printed_total_faces, 1) if all_printed_total_faces else 0.0
        ),
        "compactness": overhang,
        "per_part": per_part_stats,
    }

    return {
        "gate": "Gate 5 — Parametric Ratio Swaps & Comparison Scorecard",
        "passed": len(failures) == 0,
        "elapsed_s": round(time.time() - t0, 2),
        "swaps_checked": len(swap_results),
        "swap_results": swap_results,
        "scorecard": scorecard,
        "failures": failures,
    }


# ==============================================================================
# Main Orchestrator
# ==============================================================================

def verify_design(
    target_sc: Path,
    manifest_paths: Sequence[Path],
    *,
    context_arg: str = "auto",
    gates: Sequence[int] = (1, 2, 3, 4, 5),
    min_overlap_mm3: float = 0.05,
    out_json: Optional[Path] = None,
) -> Dict[str, Any]:
    t_total = time.time()
    manifest = _merge_manifests(manifest_paths) if manifest_paths else _merge_manifests([])
    gate_set = set(gates)

    print(f"======================================================================")
    print(f"5-GATE VERIFICATION: {manifest['name']}")
    print(f"  Target: {target_sc} | Gates: {sorted(gate_set)} | Context: {context_arg}")
    print(f"======================================================================")

    # Quick eval to detect standalone vs assembly
    ev0 = SC.eval_design(target_sc, timeout=180)
    ev0_names = [b["name"] for b in ev0.get("bodies", [])]
    standalone_mode = _is_standalone_part_file(target_sc, ev0_names, context_arg, manifest)
    in_file, prefix_cmds = _build_context_prefix(target_sc, standalone_mode, context_arg, manifest)

    report: Dict[str, Any] = {
        "name": manifest["name"],
        "target_sc": str(target_sc),
        "standalone_mode": standalone_mode,
        "gates": {},
    }

    # Gate 1 always runs to populate scene_info
    g1, scene_info = run_gate1(target_sc, standalone_mode, in_file, prefix_cmds, manifest, min_overlap_mm3)
    if 1 in gate_set:
        report["gates"]["gate1"] = g1
        print(f"[Gate 1] {'PASS' if g1['passed'] else 'FAIL'} ({g1['elapsed_s']}s) | "
              f"bodies={g1['scene_body_count']} mod_cols={len(g1['mod_collisions'])} "
              f"leaked_ref={len(g1['leaked_ref_bodies'])}")
        for err in g1["errors"]:
            print(f"    ! {err}")

    # Run Gates 2, 3, 4 in parallel across CPU cores!
    # For single-file editable associative masters (no prefix_cmds), wrap `in_file` once in a
    # 0-feature `component.insert_design` B-Rep cache so rigid `solid.move` & driver-probe checks
    # run in ~0.9s/op instead of triggering live associative timeline recomputes on every move!
    rigid_tmp_dir = None
    rigid_in_file = in_file
    rigid_scene_info = scene_info
    try:
        if in_file is not None and not prefix_cmds and any(g in gate_set for g in (2, 3, 4)):
            import tempfile
            rigid_tmp_dir = tempfile.TemporaryDirectory(prefix="sc_brep_cache_")
            cache_sc = Path(rigid_tmp_dir.name) / "brep_cache.sc"
            try:
                wres = SC.run_script(
                    [
                        SC.cmd("file.new", name="BRep_Cache"),
                        SC.insert_design(in_file, name="Target_BRep"),
                        SC.cmd("inspect.measure"),
                    ],
                    save_file=cache_sc,
                    results=True,
                    param_check="strict",
                    backup=False,
                    track_baseline=False,
                    timeout=180,
                )
                wbodies = wres[-1].get("bodies", [])
                wnames = [b["name"] for b in wbodies]
                if all(m in wnames for m in scene_info["mod_bodies"]):
                    rigid_in_file = cache_sc
                    rigid_scene_info = dict(scene_info)
                    rigid_scene_info["scene_body_names"] = wnames
                    rigid_scene_info["scene_bodies"] = wbodies
                    rigid_scene_info["joint_ids"] = []
                    rigid_scene_info["body_occ_map"] = {}
            except Exception:
                rigid_in_file = in_file

        futs: Dict[int, Any] = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            if 2 in gate_set:
                futs[2] = pool.submit(run_gate2, rigid_in_file, prefix_cmds, manifest, rigid_scene_info, min_overlap_mm3)
            if 3 in gate_set:
                futs[3] = pool.submit(run_gate3, rigid_in_file, prefix_cmds, manifest, rigid_scene_info, min_overlap_mm3)
            if 4 in gate_set:
                futs[4] = pool.submit(run_gate4, rigid_in_file, prefix_cmds, manifest, rigid_scene_info, min_overlap_mm3)

        if 2 in futs:
            g2 = futs[2].result()
            report["gates"]["gate2"] = g2
            print(f"[Gate 2] {'PASS' if g2['passed'] else 'FAIL'} ({g2['elapsed_s']}s) | "
                  f"poses={g2['poses_checked']} failures={len(g2['failures'])}")
            for f in g2["failures"]:
                print(f"    ! {f['pose']}: {f['collisions']}")

        if 3 in futs:
            g3 = futs[3].result()
            report["gates"]["gate3"] = g3
            print(f"[Gate 3] {'PASS' if g3['passed'] else 'FAIL'} ({g3['elapsed_s']}s) | "
                  f"fasteners={g3['fasteners_checked']} blocked={len(g3['failures'])}")
            for f in g3["failures"]:
                print(f"    ! {f['name']} ({f['stage']}): blocked by {f['blockers']}")

        if 4 in futs:
            g4 = futs[4].result()
            report["gates"]["gate4"] = g4
            print(f"[Gate 4] {'PASS' if g4['passed'] else 'FAIL'} ({g4['elapsed_s']}s) | "
                  f"paths={g4['paths_checked']} samples={g4.get('sweep_samples_checked', 0)} "
                  f"failures={len(g4['failures'])}")
            for f in g4["failures"][:10]:
                print(f"    ! {f['step']}: {f['collisions']}")
    finally:
        if rigid_tmp_dir is not None:
            rigid_tmp_dir.cleanup()

    if 5 in gate_set:
        g5 = run_gate5(target_sc, standalone_mode, context_arg, manifest, scene_info, min_overlap_mm3)
        report["gates"]["gate5"] = g5
        sc = g5["scorecard"]
        comp = sc.get("compactness", {})
        print(f"[Gate 5] {'PASS' if g5['passed'] else 'FAIL'} ({g5['elapsed_s']}s) | "
              f"swaps={g5['swaps_checked']} printed_mass~={sc['est_printed_mass_g_65pct']}g "
              f"bracket_smooth={sc['bracket_curved_face_ratio_pct']}% "
              f"X_max={comp.get('mod_bbox_max_mm', [0])[0]}mm")
        for f in g5["failures"]:
            print(f"    ! {f}")

    all_passed = all(g["passed"] for g in report["gates"].values())
    report["all_passed"] = all_passed
    report["total_elapsed_s"] = round(time.time() - t_total, 2)

    print(f"----------------------------------------------------------------------")
    print(f"OVERALL: {'ALL GATES PASSED' if all_passed else 'FAILED'} in {report['total_elapsed_s']}s")
    print(f"======================================================================")

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Saved report -> {out_json}")

    return report


def _run_extended_tools(
    target_sc: Path,
    manifest_paths: Sequence[Path],
    *,
    run_sketch_audit: bool = False,
    run_dfm: bool = False,
    run_planner: bool = False,
    fea_loadcases: Sequence[Path] = (),
    exclude_bodies: Optional[Sequence[str]] = None,
    artifact_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Invoke the extended Antigravity CAD verification tools cleanly as sub-modules:
      - Sketch Hygiene Auditor: `antigravity_cad.sketch_audit`
      - B-Rep DFM Linter: `antigravity_cad.dfm_lint`
      - Autonomous Assembly Planner: `antigravity_cad.assembly_planner`
      - Contact/Friction Voxel FEA: `antigravity_cad.fea_check`
    """
    py = sys.executable
    out_root = artifact_dir or (target_sc.parent / f"verify_{target_sc.stem}")
    out_root.mkdir(parents=True, exist_ok=True)
    ext: Dict[str, Any] = {}

    if run_sketch_audit:
        t0 = time.time()
        sk_json = out_root / f"{target_sc.stem}_sketch_audit.json"
        cmd = [py, "-m", "antigravity_cad.sketch_audit", str(target_sc), "--json-out", str(sk_json)]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
        sk_data = json.loads(sk_json.read_text(encoding="utf-8")) if sk_json.exists() else {}
        passed = (proc.returncode == 0) and bool(sk_data.get("pass", False))
        ext["sketch_audit"] = {
            "passed": passed,
            "elapsed_s": round(time.time() - t0, 2),
            "summary": sk_data.get("summary", {}),
            "json": str(sk_json),
        }
        print(f"[SketchAudit] {'PASS' if passed else 'FAIL'} ({ext['sketch_audit']['elapsed_s']}s) -> {sk_json}")

    if run_dfm:
        t0 = time.time()
        dfm_json = out_root / f"{target_sc.stem}_dfm_audit.json"
        dfm_png = out_root / f"{target_sc.stem}_dfm_audit.png"
        dfm_dir = out_root / "dfm_sheets"
        cmd = [
            py, "-m", "antigravity_cad.dfm_lint", str(target_sc),
            "--out-json", str(dfm_json),
            "--out-png", str(dfm_png),
            "--out-dir", str(dfm_dir),
            "--no-fail-exit",
        ]
        if exclude_bodies:
            cmd.extend(["--exclude-bodies", ",".join(exclude_bodies)])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
        dfm_data = json.loads(dfm_json.read_text(encoding="utf-8")) if dfm_json.exists() else {}
        verdict = str(dfm_data.get("overall_status", dfm_data.get("overall_verdict", "ERROR"))).upper()
        passed = (proc.returncode == 0) and (verdict == "PASS")
        ext["dfm_lint"] = {
            "passed": passed,
            "elapsed_s": round(time.time() - t0, 2),
            "verdict": verdict,
            "json": str(dfm_json),
            "png": str(dfm_png),
        }
        print(f"[DFM Lint] {'PASS' if passed else 'FAIL'} ({ext['dfm_lint']['elapsed_s']}s) -> {dfm_png}")

    if run_planner:
        t0 = time.time()
        plan_json = out_root / f"{target_sc.stem}_assembly_plan.json"
        plan_gif = out_root / f"{target_sc.stem}_assembly.gif"
        plan_png = out_root / f"{target_sc.stem}_assembly_storyboard.png"
        cmd = [
            py, "-m", "antigravity_cad.assembly_planner", str(target_sc),
            "--out-json", str(plan_json),
            "--out-gif", str(plan_gif),
            "--out-storyboard", str(plan_png),
            "--no-fail-exit",
        ]
        if manifest_paths:
            cmd.append("--manifest")
            cmd.extend(str(m) for m in manifest_paths)
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        plan_data = json.loads(plan_json.read_text(encoding="utf-8")) if plan_json.exists() else {}
        trapped = plan_data.get("trapped", [])
        passed = (proc.returncode == 0) and (len(trapped) == 0) and bool(plan_data.get("assembleable", False))
        ext["assembly_planner"] = {
            "passed": passed,
            "elapsed_s": round(time.time() - t0, 2),
            "steps": len(plan_data.get("steps", [])),
            "trapped_count": len(trapped),
            "json": str(plan_json),
            "gif": str(plan_gif),
            "storyboard_png": str(plan_png),
        }
        print(f"[Assembly Planner] {'PASS' if passed else 'FAIL'} ({ext['assembly_planner']['elapsed_s']}s) | "
              f"steps={ext['assembly_planner']['steps']} trapped={len(trapped)}")

    if fea_loadcases:
        ext["fea"] = {}
        for lc in fea_loadcases:
            label = lc.stem
            t0 = time.time()
            fea_json = out_root / f"{target_sc.stem}_fea_{label}.json"
            fea_png = out_root / f"{target_sc.stem}_fea_{label}.png"
            cmd = [
                py, "-m", "antigravity_cad.fea_check",
                "--sc", str(target_sc),
                "--loadcase", str(lc),
                "--json-out", str(fea_json),
                "--plot", str(fea_png),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
            fea_data = json.loads(fea_json.read_text(encoding="utf-8")) if fea_json.exists() else {}
            slip = bool(fea_data.get("clamp_slip_or_liftoff", True))
            exc_def = bool(fea_data.get("excessive_deflection", True))
            sf_p99 = float(fea_data.get("safety_factor_p99", 0.0)) if fea_data else 0.0
            if not fea_data or proc.returncode not in (0, 1):
                status = "ERROR"
            elif slip:
                status = "CLAMP_SLIP_OR_LIFTOFF"
            elif sf_p99 < 1.0:
                status = "YIELD_FAILURE"
            elif exc_def:
                status = "EXCESSIVE_DEFLECTION"
            elif proc.returncode != 0:
                status = "ERROR"
            else:
                status = "OK"
            passed = (status == "OK")
            ext["fea"][label] = {
                "passed": passed,
                "status": status,
                "delta_C_max_mm": fea_data.get("delta_C_max_mm"),
                "u_max_mm": fea_data.get("u_max_mm"),
                "sigma_vm_p99_MPa": fea_data.get("sigma_vm_p99_MPa"),
                "elapsed_s": round(time.time() - t0, 2),
                "json": str(fea_json),
                "png": str(fea_png),
            }
            print(f"[FEA:{label}] {status} ({ext['fea'][label]['elapsed_s']}s) -> {fea_png}")

    return ext


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity CAD 5-Gate + Full Engineering Verification Suite")
    parser.add_argument("target_sc", type=Path, help="Path to target .sc part or assembly file")
    parser.add_argument("--manifest", type=Path, nargs="*", default=[], help="1 or more manifest JSON files")
    parser.add_argument("--context", type=str, default="auto", help="auto | none | comma-separated .sc paths")
    parser.add_argument("--gates", type=str, default="1,2,3,4,5", help="Comma-separated gate numbers (default: 1,2,3,4,5)")
    parser.add_argument("--min-overlap-mm3", type=float, default=0.05, help="Overlap volume threshold in mm3 (default: 0.05)")
    parser.add_argument("--out", type=Path, default=None, help="Output JSON report path")
    parser.add_argument("--full-suite", action="store_true", help="Also run Sketch Audit + DFM Lint + Assembly Planner + any --fea-loadcases")
    parser.add_argument("--run-sketch-audit", action="store_true", help="Run Sketch Hygiene Auditor (0 fixed pts, 0 DOF, 0 custom planes)")
    parser.add_argument("--run-dfm", action="store_true", help="Run 5-Check B-Rep DFM, Hole-Ligament, Thin-Neck & Fillet Linter")
    parser.add_argument("--run-planner", action="store_true", help="Run Autonomous Assembleability Planner + GIF/Storyboard")
    parser.add_argument("--fea-loadcases", type=Path, nargs="*", default=[], help="Unilateral-Contact Voxel FEA loadcase JSON files")
    parser.add_argument("--artifact-dir", type=Path, default=None, help="Output directory for extended suite PNGs/GIFs/JSONs")
    args = parser.parse_args()

    gates = [int(x.strip()) for x in args.gates.split(",") if x.strip()]
    resolved_manifests = [m.resolve() for m in args.manifest]
    rep = verify_design(
        args.target_sc.resolve(),
        resolved_manifests,
        context_arg=args.context,
        gates=gates,
        min_overlap_mm3=args.min_overlap_mm3,
        out_json=args.out,
    )

    merged_m = _merge_manifests(resolved_manifests) if resolved_manifests else {}
    run_sk = args.run_sketch_audit or args.full_suite
    run_dfm = args.run_dfm or args.full_suite
    run_planner = args.run_planner or args.full_suite
    if run_sk or run_dfm or run_planner or args.fea_loadcases:
        ext = _run_extended_tools(
            args.target_sc.resolve(),
            resolved_manifests,
            run_sketch_audit=run_sk,
            run_dfm=run_dfm,
            run_planner=run_planner,
            fea_loadcases=[p.resolve() for p in args.fea_loadcases],
            exclude_bodies=merged_m.get("ref_bodies") or None,
            artifact_dir=args.artifact_dir.resolve() if args.artifact_dir else None,
        )
        rep["extended_tools"] = ext
        ext_ok = True
        if "sketch_audit" in ext:
            ext_ok = ext_ok and bool(ext["sketch_audit"]["passed"])
        if "dfm_lint" in ext:
            ext_ok = ext_ok and bool(ext["dfm_lint"]["passed"])
        if "assembly_planner" in ext:
            ext_ok = ext_ok and bool(ext["assembly_planner"]["passed"])
        if "fea" in ext:
            ext_ok = ext_ok and all(bool(v["passed"]) for v in ext["fea"].values())
        rep["all_passed_with_extended"] = rep["all_passed"] and ext_ok
        if args.out is not None:
            args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        sys.exit(0 if rep["all_passed_with_extended"] else 1)

    sys.exit(0 if rep["all_passed"] else 1)


if __name__ == "__main__":
    main()
