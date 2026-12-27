"""Immutable Requirements Lockfile & Hard Engineering Safety-Floor Enforcement.

Prevents accidental or adversarial "reward hacking" where an AI agent (or tired human) silently
loosens safety factors, deletes required control modes, raises thermal ceilings, inflates plastic
HDT, or lowers Monte Carlo sample counts in `system.yaml` just to turn red GradeCards green.

Two independent layers of defense:
  1. Hard Physics & Domain Safety Floors (always enforced, even without a lockfile).
  2. Cryptographic `requirements.lock.json` (created/updated deliberately via `env-lock.exe`).
     Any loosening of a locked requirement triggers a Gate-1 FAIL (`REQUIREMENT_LOOSENED_VS_LOCK`).
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier


LOCK_FILENAME = "requirements.lock.json"

# Direction semantics for locked numeric parameters:
#   "higher_is_stricter": lowering the number loosens the requirement (e.g. target_depth_m, min_sf)
#   "lower_is_stricter" : raising the number loosens the requirement (e.g. max_internal_air_c)
_NUMERIC_DIRECTIONS: Dict[str, str] = {
    "requirements.target_depth_m": "higher_is_stricter",
    "requirements.min_hull_depth_sf": "higher_is_stricter",
    "requirements.min_bg_z_mm": "higher_is_stricter",
    "requirements.min_cruise_speed_mps": "higher_is_stricter",
    "requirements.min_mission_endurance_min": "higher_is_stricter",
    "requirements.min_tolerance_yield_pct": "higher_is_stricter",
    "tolerance.target_yield_pct": "higher_is_stricter",
    "tolerance.n_samples": "higher_is_stricter",
    "thermal.max_internal_air_c": "lower_is_stricter",
    "thermal.max_hotspot_ic_c": "lower_is_stricter",
    "thermal.sled_hdt_c": "lower_is_stricter",
    "thermal.water_ambient_c": "higher_is_stricter",
    "thermal.bench_air_ambient_c": "higher_is_stricter",
    "fluids.pressure_hull.cyl_knockdown": "lower_is_stricter",
    "fluids.propulsion.propulsive_eff": "lower_is_stricter",
}

# Process-to-published-HDT ceilings (C) so nobody can inflate plastic HDT to pass thermal soak
_PROCESS_MAX_HDT_C: Dict[str, float] = {
    "bambu_pla_cf": 62.0,
    "bambu_petg": 72.0,
    "bambu_asa": 98.0,
}


def _extract_retention_declared_joints(design: DesignIR) -> List[Dict[str, Any]]:
    """Extract canonical normalized `declared_joints` from `mechanical.retention_config` if present."""
    mech = design.mechanical or {}
    rel = mech.get("retention_config")
    if not rel:
        return []
    p = design.resolve_path(rel)
    if not p.exists():
        return []
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_list = cfg.get("declared_joints") or []
    keep_keys = (
        "clamp_fasteners",
        "clamp_band",
        "clamp_mate",
        "locating_pins",
        "stop_bodies",
        "split_gap_mm",
        "liner_mm",
        "mu",
        "axial_load_n",
        "mass_g",
        "assembly_axis",
        "bolt_preload_n",
        "bolt_torque_Nm",
        "bolt_substrate",
        "bolt_dia_mm",
    )
    out: List[Dict[str, Any]] = []
    for dj in raw_list:
        if not isinstance(dj, dict):
            continue
        item: Dict[str, Any] = {
            "a": str(dj.get("a", "")).strip(),
            "b": str(dj.get("b", "")).strip(),
            "mechanism": str(dj.get("mechanism", "unknown")).strip().lower(),
        }
        for k in keep_keys:
            if k in dj and dj[k] is not None:
                v = dj[k]
                if isinstance(v, list):
                    item[k] = sorted(str(x).strip() for x in v)
                else:
                    item[k] = v
        out.append(item)
    out.sort(key=lambda x: (x["a"], x["b"], x["mechanism"]))
    return out


def extract_lock_snapshot(
    design: DesignIR,
    *,
    approved_joint_keys: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Extract the canonical safety-critical requirement & constraint slice from `DesignIR`."""
    th = design.thermal or {}
    tol = design.tolerance or {}
    sw = design.software or {}
    fl = design.fluids or {}
    ph = fl.get("pressure_hull", {})
    prop = fl.get("propulsion", {})
    req_raw = dict(design.requirements or {})
    opt_targets = list(req_raw.pop("optimization_targets", []) or [])
    custom_reqs = list(req_raw.pop("custom_requirements", []) or [])
    req_sources = dict(req_raw.pop("sources", {}) or {})
    req_meta = dict(req_raw.pop("meta", {}) or {})
    custom_modes = list(sw.get("custom_modes") or [])

    snapshot: Dict[str, Any] = {
        "project_id": design.project_id,
        "domain": design.domain,
        "requirements": req_raw,
        "thermal_limits": {
            k: th[k]
            for k in (
                "max_internal_air_c",
                "max_hotspot_ic_c",
                "sled_hdt_c",
                "water_ambient_c",
                "bench_air_ambient_c",
            )
            if k in th
        },
        "tolerance_limits": {
            k: tol[k]
            for k in ("target_yield_pct", "n_samples")
            if k in tol
        },
        "software_required_modes": sorted(str(m) for m in (sw.get("required_modes") or [])),
        "physics_guardrails": {},
    }
    if opt_targets:
        snapshot["optimization_targets"] = opt_targets
    if custom_reqs:
        snapshot["custom_requirements"] = custom_reqs
    if req_sources:
        snapshot["requirement_sources"] = req_sources
    if req_meta:
        snapshot["requirement_meta"] = req_meta
    if custom_modes:
        snapshot["custom_modes"] = custom_modes
    if "cyl_knockdown" in ph:
        snapshot["physics_guardrails"]["cyl_knockdown"] = float(ph["cyl_knockdown"])
    if "propulsive_eff" in prop:
        snapshot["physics_guardrails"]["propulsive_eff"] = float(prop["propulsive_eff"])
    decl_joints = _extract_retention_declared_joints(design)
    if approved_joint_keys is not None:
        approved_set = {str(k).strip() for k in approved_joint_keys if str(k).strip()}
        decl_joints = [j for j in decl_joints if f"{j.get('a', '')}|{j.get('b', '')}" in approved_set]
    if decl_joints:
        snapshot["retention_declared_joints"] = decl_joints
        snapshot["retention_declared_joints_sha256"] = _canonical_sha256({"declared_joints": decl_joints})
    return snapshot


def _canonical_sha256(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def write_requirements_lock(
    design: DesignIR,
    lock_path: Optional[Path] = None,
    *,
    approved_joint_keys: Optional[Sequence[str]] = None,
) -> Path:
    """Write/refresh human-approved `requirements.lock.json` pinning critical limits."""
    lp = Path(lock_path).resolve() if lock_path else (design.manifest_path.parent / LOCK_FILENAME)
    snap = extract_lock_snapshot(design, approved_joint_keys=approved_joint_keys)
    doc = {
        "schema_version": 1,
        "locked_utc": datetime.now(timezone.utc).isoformat(),
        "manifest_file": design.manifest_path.name,
        "sha256": _canonical_sha256(snap),
        "snapshot": snap,
    }
    lp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return lp


def _flatten_locked_numbers(snap: Dict[str, Any]) -> Dict[str, float]:
    flat: Dict[str, float] = {}
    for k, v in (snap.get("requirements") or {}).items():
        if isinstance(v, (int, float)):
            flat[f"requirements.{k}"] = float(v)
    for k, v in (snap.get("thermal_limits") or {}).items():
        if isinstance(v, (int, float)):
            flat[f"thermal.{k}"] = float(v)
    for k, v in (snap.get("tolerance_limits") or {}).items():
        if isinstance(v, (int, float)):
            flat[f"tolerance.{k}"] = float(v)
    pg = snap.get("physics_guardrails") or {}
    if "cyl_knockdown" in pg:
        flat["fluids.pressure_hull.cyl_knockdown"] = float(pg["cyl_knockdown"])
    if "propulsive_eff" in pg:
        flat["fluids.propulsion.propulsive_eff"] = float(pg["propulsive_eff"])
    return flat


def evaluate_requirements_integrity(
    design: DesignIR,
    lock_path: Optional[Path] = None,
) -> Tuple[Status, List[Metric], List[Culprit], Dict[str, Any]]:
    """Audit both absolute domain safety floors and lockfile drift."""
    req = design.requirements or {}
    th = design.thermal or {}
    tol = design.tolerance or {}
    fl = design.fluids or {}
    ph = fl.get("pressure_hull", {})
    prop = fl.get("propulsion", {})

    culprits: List[Culprit] = []
    floor_violations = 0

    def _floor_fail(entity: str, msg: str, fix: str) -> None:
        nonlocal floor_violations
        floor_violations += 1
        culprits.append(Culprit(entity=entity, message=msg, severity=Status.FAIL, suggested_fix=fix))

    # 1. Universal Hard Engineering Safety Floors (cannot be cheated below physics limits)
    if design.domain == "rov":
        min_sf = float(req.get("min_hull_depth_sf", 2.0))
        if min_sf < 2.0:
            _floor_fail(
                "requirements.min_hull_depth_sf",
                f"Pressure hull safety factor floor lowered to {min_sf:.2f}x (< 2.0x subsea minimum!).",
                "Restore `requirements.min_hull_depth_sf >= 2.0`.",
            )
        min_bg = float(req.get("min_bg_z_mm", 12.0))
        if min_bg < 8.0:
            _floor_fail(
                "requirements.min_bg_z_mm",
                f"ROV metacentric righting floor lowered to {min_bg:.1f} mm (< 8.0 mm roll stability minimum!).",
                "Restore `requirements.min_bg_z_mm >= 10.0` (12+ mm recommended).",
            )
        if "cyl_knockdown" in ph and float(ph["cyl_knockdown"]) > 0.85:
            _floor_fail(
                "fluids.pressure_hull.cyl_knockdown",
                f"Cylindrical buckling knockdown factor {ph['cyl_knockdown']} > 0.85 (unphysically optimistic for real tubes!).",
                "Keep `cyl_knockdown <= 0.80` (0.75 recommended for machined/extruded tubes).",
            )
        if "propulsive_eff" in prop and float(prop["propulsive_eff"]) > 0.72:
            _floor_fail(
                "fluids.propulsion.propulsive_eff",
                f"Declared propulsive efficiency {prop['propulsive_eff']} > 0.72 (exceeds realistic small-ROV thruster physics!).",
                "Use calibrated `propulsive_eff` in [0.42, 0.62] until measured on tow/bollard rig.",
            )

    min_ty = float(req.get("min_tolerance_yield_pct", 95.0))
    if min_ty < 90.0:
        _floor_fail(
            "requirements.min_tolerance_yield_pct",
            f"Tolerance assembly yield floor lowered to {min_ty:.1f}% (< 90% minimum).",
            "Keep `requirements.min_tolerance_yield_pct >= 95.0`.",
        )
    if tol:
        ty_tol = float(tol.get("target_yield_pct", min_ty))
        if ty_tol < min_ty - 1e-6:
            _floor_fail(
                "tolerance.target_yield_pct",
                f"`tolerance.target_yield_pct` ({ty_tol:.1f}%) is looser than `requirements.min_tolerance_yield_pct` ({min_ty:.1f}%)!",
                "Sync `tolerance.target_yield_pct` >= `requirements.min_tolerance_yield_pct`.",
            )
        n_samp = int(tol.get("n_samples", 128))
        if n_samp < 64:
            _floor_fail(
                "tolerance.n_samples",
                f"Monte Carlo sample count `n_samples={n_samp}` is too small (< 64) for reliable tail yield estimation.",
                "Use at least `n_samples: 128` (256+ recommended before fabrication).",
            )

    if th:
        max_air = float(th.get("max_internal_air_c", 60.0))
        if max_air > 68.0:
            _floor_fail(
                "thermal.max_internal_air_c",
                f"Internal air ceiling raised to {max_air:.1f}°C (> 68°C unsafe for LiPo packs & avionics!).",
                "Keep `max_internal_air_c <= 60.0` °C.",
            )
        max_ic = float(th.get("max_hotspot_ic_c", 80.0))
        if max_ic > 85.0:
            _floor_fail(
                "thermal.max_hotspot_ic_c",
                f"Hotspot IC ceiling raised to {max_ic:.1f}°C (> 85°C industrial rating / Pi thermal throttle!).",
                "Keep `max_hotspot_ic_c <= 80.0` °C.",
            )
        # Check sled HDT vs declared sled printing process if present in tolerance interfaces (plus absolute polymer cap)
        if "sled_hdt_c" in th:
            hdt = float(th["sled_hdt_c"])
            sled_procs = set()
            for iface in (tol.get("interfaces") or []):
                for part_k, proc_k in (("inner_part", "inner_process"), ("part_a", "process_a"), ("part_b", "process_b")):
                    if "sled" in str(iface.get(part_k, "")).lower():
                        pr = str(iface.get(proc_k, "")).lower()
                        if pr in _PROCESS_MAX_HDT_C:
                            sled_procs.add(pr)
            if sled_procs:
                for pr in sorted(sled_procs):
                    max_hdt = _PROCESS_MAX_HDT_C[pr]
                    if hdt > max_hdt:
                        _floor_fail(
                            "thermal.sled_hdt_c",
                            f"Declared `sled_hdt_c={hdt:.1f}°C` exceeds published HDT ceiling ({max_hdt:.0f}°C) for `{pr}`!",
                            f"Set `sled_hdt_c <= {max_hdt:.0f}` °C or upgrade sled material.",
                        )
            elif hdt > 110.0:
                _floor_fail(
                    "thermal.sled_hdt_c",
                    f"Declared `sled_hdt_c={hdt:.1f}°C` exceeds standard FDM/polymer HDT ceiling (110°C) without verified metal/PEEK sled material!",
                    "Use published TDS HDT (e.g. <=95°C ASA, <=69°C PETG).",
                )

    # 2. Cryptographic Lockfile Comparison (`requirements.lock.json`)
    lp = Path(lock_path).resolve() if lock_path else (design.manifest_path.parent / LOCK_FILENAME)
    cur_snap = extract_lock_snapshot(design)
    cur_hash = _canonical_sha256(cur_snap)
    lock_state = "ABSENT"
    loosened_count = 0
    changed_count = 0

    if lp.exists():
        try:
            lock_doc = json.loads(lp.read_text(encoding="utf-8"))
            lock_snap = lock_doc.get("snapshot", {})
            stored_sha = str(lock_doc.get("sha256", ""))
            recomputed_lock_sha = _canonical_sha256(lock_snap)
            if stored_sha != recomputed_lock_sha:
                lock_state = "CORRUPT_TAMPERED"
                loosened_count += 1
                culprits.append(
                    Culprit(
                        entity=lp.name,
                        message="LOCKFILE TAMPER DETECTED: `requirements.lock.json` snapshot does not match its internal SHA-256 digest!",
                        severity=Status.FAIL,
                        suggested_fix="Do not hand-edit requirements.lock.json; inspect git diff and re-lock deliberately via `env-lock.exe system.yaml`.",
                    )
                )
            elif cur_hash == stored_sha:
                lock_state = "MATCH"
            else:
                lock_state = "DRIFT"
                old_nums = _flatten_locked_numbers(lock_snap)
                new_nums = _flatten_locked_numbers(cur_snap)
                for k, old_v in old_nums.items():
                    if k not in new_nums:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=k,
                                message=f"LOCKED REQUIREMENT DELETED: `{k}` (was {old_v}) was removed from system.yaml!",
                                severity=Status.FAIL,
                                suggested_fix=f"Restore `{k}: {old_v}` or deliberately re-lock with `env-lock.exe`.",
                            )
                        )
                        continue
                    new_v = new_nums[k]
                    if abs(new_v - old_v) <= 1e-9:
                        continue
                    changed_count += 1
                    direction = _NUMERIC_DIRECTIONS.get(k, "exact")
                    is_looser = (
                        (direction == "higher_is_stricter" and new_v < old_v)
                        or (direction == "lower_is_stricter" and new_v > old_v)
                    )
                    if is_looser:
                        loosened_count += 1
                        culprits.append(
                            Culprit(
                                entity=k,
                                message=f"REQUIREMENT LOOSENED vs lockfile: `{k}` changed {old_v} -> {new_v} (weaker than locked spec)!",
                                severity=Status.FAIL,
                                suggested_fix=f"Fix the design rather than loosening `{k}`, or explicitly approve the spec change with `env-lock.exe`.",
                            )
                        )
                    else:
                        culprits.append(
                            Culprit(
                                entity=k,
                                message=f"Locked parameter `{k}` changed {old_v} -> {new_v} (tighter/neutral vs lockfile).",
                                severity=Status.WARN,
                                suggested_fix="Run `env-lock.exe system.yaml` to update requirements.lock.json once confirmed.",
                            )
                        )

                # Check deleted required control modes (anti-cheat against removing depth_hold!)
                old_modes = set(lock_snap.get("software_required_modes") or [])
                new_modes = set(cur_snap.get("software_required_modes") or [])
                dropped_modes = sorted(old_modes - new_modes)
                if dropped_modes:
                    loosened_count += len(dropped_modes)
                    changed_count += len(dropped_modes)
                    culprits.append(
                        Culprit(
                            entity="software.required_modes",
                            message=f"REQUIRED CONTROL MODE(S) DROPPED vs lockfile: {dropped_modes}!",
                            severity=Status.FAIL,
                            suggested_fix="Restore dropped control modes (and add required sensors), or intentionally re-lock via `env-lock.exe`.",
                        )
                    )

                # Check optimization targets: cannot silently delete targets or weaken reference baselines!
                old_opts = {str(t.get("id", t.get("name", i))): t for i, t in enumerate(lock_snap.get("optimization_targets") or []) if isinstance(t, dict)}
                new_opts = {str(t.get("id", t.get("name", i))): t for i, t in enumerate(cur_snap.get("optimization_targets") or []) if isinstance(t, dict)}
                for oid, ot in old_opts.items():
                    if oid not in new_opts:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"optimization_target:{oid}",
                                message=f"LOCKED OPTIMIZATION TARGET DELETED: `{ot.get('name', oid)}` was removed from system.yaml!",
                                severity=Status.FAIL,
                                suggested_fix="Restore the optimization target or intentionally re-lock via `env-reqs.exe` / `env-lock.exe`.",
                            )
                        )
                        continue
                    nt = new_opts[oid]
                    odir = str(ot.get("direction", "maximize")).lower()
                    ndir = str(nt.get("direction", "maximize")).lower()
                    if odir != ndir:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"optimization_target:{oid}",
                                message=f"Optimization target `{oid}` direction flipped ({odir} -> {ndir}) vs lockfile!",
                                severity=Status.FAIL,
                                suggested_fix="Restore direction or re-lock intentionally.",
                            )
                        )
                    oref = ot.get("reference")
                    nref = nt.get("reference")
                    if oref is not None:
                        if nref is None:
                            loosened_count += 1
                            changed_count += 1
                            culprits.append(
                                Culprit(
                                    entity=f"optimization_target:{oid}",
                                    message=f"Reference baseline ({oref}) dropped from optimization target `{oid}`!",
                                    severity=Status.FAIL,
                                    suggested_fix="Restore reference value or intentionally re-lock.",
                                )
                            )
                        else:
                            ov, nv = float(oref), float(nref)
                            if abs(ov - nv) > 1e-9:
                                changed_count += 1
                                is_weaker = (odir == "maximize" and nv < ov) or (odir == "minimize" and nv > ov)
                                if is_weaker:
                                    loosened_count += 1
                                    culprits.append(
                                        Culprit(
                                            entity=f"optimization_target:{oid}",
                                            message=f"Optimization reference weakened for `{oid}` ({odir}): {ov} -> {nv}!",
                                            severity=Status.FAIL,
                                            suggested_fix="Do not weaken reference expectations; optimize the design or re-lock explicitly.",
                                        )
                                    )
                                else:
                                    culprits.append(
                                        Culprit(
                                            entity=f"optimization_target:{oid}",
                                            message=f"Optimization reference tightened for `{oid}`: {ov} -> {nv}.",
                                            severity=Status.WARN,
                                            suggested_fix="Re-lock via `env-reqs.exe` / `env-lock.exe` to persist tightened target.",
                                        )
                                    )
                # Check locked custom requirements: cannot silently delete, flip operator, or loosen user-added hard specs!
                from env_core.requirement_checks import _status, number, target_text

                old_cust = {str(r.get("id", r.get("name", i))): r for i, r in enumerate(lock_snap.get("custom_requirements") or []) if isinstance(r, dict)}
                new_cust = {str(r.get("id", r.get("name", i))): r for i, r in enumerate(cur_snap.get("custom_requirements") or []) if isinstance(r, dict)}
                for cid, cr in old_cust.items():
                    if cid not in new_cust:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"custom_requirement:{cid}",
                                message=f"LOCKED CUSTOM REQUIREMENT DELETED: `{cr.get('name', cid)}` was removed from system.yaml!",
                                severity=Status.FAIL,
                                suggested_fix="Restore the requirement or deliberately re-lock in `env-reqs.exe`.",
                            )
                        )
                        continue
                    nr = new_cust[cid]
                    op = str(cr.get("operator", ">="))
                    nop = str(nr.get("operator", ">="))
                    ov, nv = number(cr.get("value")), number(nr.get("value"))
                    if (ov is None) != (nv is None) or str(cr.get("target") or "") != str(nr.get("target") or "") or (_status(cr) == "fixed" and _status(nr) != "fixed"):
                        # Words can't be compared for looser or tighter, so any change to them needs a person
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"custom_requirement:{cid}",
                                message=f"Custom requirement `{cr.get('name', cid)}` changed ({_status(cr)}, {target_text(cr)} -> {_status(nr)}, {target_text(nr)}) vs lockfile!",
                                severity=Status.FAIL,
                                suggested_fix="Restore it, or ask the user to approve the change and re-lock.",
                            )
                        )
                    elif ov is None:
                        continue
                    elif nop != op:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"custom_requirement:{cid}",
                                message=f"Custom requirement `{cr.get('name', cid)}` operator changed ({op} -> {nop}) vs lockfile!",
                                severity=Status.FAIL,
                                suggested_fix="Restore operator or deliberately re-lock in `env-reqs.exe`.",
                            )
                        )
                    elif abs(ov - nv) > 1e-9:
                        changed_count += 1
                        is_looser = (op == ">=" and nv < ov) or (op == "<=" and nv > ov) or (op == "==")
                        if is_looser:
                            loosened_count += 1
                            culprits.append(
                                Culprit(
                                    entity=f"custom_requirement:{cid}",
                                    message=f"Custom requirement `{cr.get('name', cid)}` loosened ({op} {ov} -> {nv}) vs lockfile!",
                                    severity=Status.FAIL,
                                    suggested_fix="Fix design instead of loosening spec, or intentionally re-lock.",
                                )
                            )
                        else:
                            culprits.append(
                                Culprit(
                                    entity=f"custom_requirement:{cid}",
                                    message=f"Custom requirement `{cr.get('name', cid)}` tightened ({op} {ov} -> {nv}) vs lockfile.",
                                    severity=Status.WARN,
                                    suggested_fix="Re-lock via `env-reqs.exe` / `env-lock.exe` to persist tightened spec.",
                                )
                            )

                # Check requirement provenance: cannot silently demote a locked PRIMARY [USER] requirement to AI-INFERRED!
                old_src = dict(lock_snap.get("requirement_sources") or {})
                new_src = dict(cur_snap.get("requirement_sources") or {})
                for spath, sval in old_src.items():
                    if sval == "user_primary" and new_src.get(spath) != "user_primary" and spath in new_nums:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"provenance:{spath}",
                                message=f"PRIMARY USER REQUIREMENT DEMOTED: `{spath}` lost its `user_primary` provenance tag vs lockfile!",
                                severity=Status.FAIL,
                                suggested_fix="Restore `user_primary` tag or deliberately re-lock in `env-reqs.exe`.",
                            )
                        )

                # Check human-locked quarantine of retention `declared_joints` (anti-gamification gate!)
                old_dj_list = list(lock_snap.get("retention_declared_joints") or [])
                new_dj_list = list(cur_snap.get("retention_declared_joints") or [])
                old_dj_map = {f"{j.get('a', '')}|{j.get('b', '')}": j for j in old_dj_list if isinstance(j, dict)}
                new_dj_map = {f"{j.get('a', '')}|{j.get('b', '')}": j for j in new_dj_list if isinstance(j, dict)}
                for jk, nj in new_dj_map.items():
                    if jk not in old_dj_map:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"declared_joint:{nj.get('b', jk)}",
                                message=(
                                    f"UNAPPROVED DECLARED JOINT vs lockfile: `{nj.get('a')} <-> {nj.get('b')}` "
                                    f"(`{nj.get('mechanism')}`) was added to retention_config.json without human lock sign-off!"
                                ),
                                severity=Status.FAIL,
                                suggested_fix="Prefer real modeled CAD fasteners, or review B-Rep capture proof in the Dossier and deliberately re-lock via `env-lock.exe system.yaml`.",
                            )
                        )
                    elif old_dj_map[jk] != nj:
                        loosened_count += 1
                        changed_count += 1
                        culprits.append(
                            Culprit(
                                entity=f"declared_joint:{nj.get('b', jk)}",
                                message=(
                                    f"MODIFIED DECLARED JOINT vs lockfile: `{nj.get('a')} <-> {nj.get('b')}` "
                                    f"changed from `{old_dj_map[jk].get('mechanism')}` to `{nj.get('mechanism')}` (or force-source/preload altered)!"
                                ),
                                severity=Status.FAIL,
                                suggested_fix="Inspect retention_config.json diff and re-approve deliberately via `env-lock.exe system.yaml`.",
                            )
                        )
                removed_dj = sorted(set(old_dj_map.keys()) - set(new_dj_map.keys()))
                if removed_dj:
                    changed_count += len(removed_dj)
                    culprits.append(
                        Culprit(
                            entity="retention_declared_joints",
                            message=f"{len(removed_dj)} previously locked declared_joint(s) removed (e.g. upgraded to bolted CAD joints): {removed_dj[:4]}.",
                            severity=Status.WARN,
                            suggested_fix="Run `env-lock.exe system.yaml` to refresh requirements.lock.json.",
                        )
                    )
        except Exception as exc:
            lock_state = "ERROR"
            loosened_count += 1
            culprits.append(Culprit(lp.name, f"Failed to parse lockfile: {exc}", Status.FAIL))
    else:
        culprits.append(
            Culprit(
                entity=LOCK_FILENAME,
                message="No `requirements.lock.json` found beside system.yaml — requirements are protected by hard domain floors only, not pinned against gradual spec drift.",
                severity=Status.WARN,
                suggested_fix="Run `env-lock.exe system.yaml` once your requirements are set so AI chats cannot silently loosen limits.",
            )
        )
        cur_dj = cur_snap.get("retention_declared_joints") or []
        if cur_dj:
            culprits.append(
                Culprit(
                    entity="retention_declared_joints",
                    message=f"{len(cur_dj)} non-bolted declared_joint(s) in retention_config.json are not yet pinned in `requirements.lock.json`.",
                    severity=Status.WARN,
                    suggested_fix="Review the Declared Joints Quarantine table in readiness_dossier.html and run `env-lock.exe system.yaml`.",
                )
            )

    has_fail = (floor_violations > 0) or (loosened_count > 0)
    has_warn = any(c.severity == Status.WARN for c in culprits)
    status = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    metrics = [
        Metric("Hard Safety Floor Violations", floor_violations, "", "0", 1.0 if floor_violations == 0 else -float(floor_violations), Status.PASS if floor_violations == 0 else Status.FAIL),
        Metric("Requirements Lockfile Status", lock_state, "", "MATCH", 1.0 if lock_state == "MATCH" else (0.0 if lock_state == "ABSENT" else -1.0), Status.PASS if lock_state == "MATCH" else (Status.WARN if lock_state == "ABSENT" else Status.FAIL)),
        Metric("Loosened Locked Limits", loosened_count, "", "0", 1.0 if loosened_count == 0 else -float(loosened_count), Status.PASS if loosened_count == 0 else Status.FAIL),
        Metric("Snapshot SHA-256 (12)", cur_hash[:12], ""),
    ]
    raw = {
        "lock_path": str(lp),
        "lock_state": lock_state,
        "floor_violations": floor_violations,
        "loosened_count": loosened_count,
        "changed_count": changed_count,
        "current_sha256": cur_hash,
        "declared_joints_count": len(cur_snap.get("retention_declared_joints") or []),
        "declared_joints_sha256": cur_snap.get("retention_declared_joints_sha256"),
    }
    return status, metrics, culprits, raw
