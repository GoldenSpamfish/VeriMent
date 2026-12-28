"""Machine-Readable Frozen ICD (`interfaces.yaml`), ICR Escalation & Pairwise Boundary Smoke-Tests.

Supports parallel multi-agent hardware engineering without silent cross-boundary edits:
  1. `load_icd` / `validate_icd`: validates frozen world datum, disjoint per-worker CAD file
     ownership, single-owner fastener/hole responsibility, >= 0.5 mm seam clearance budgets,
     and `Ref_KeepOut_*` boundary envelope naming conventions.
  2. `build_icr_message`: builds a structured Interface Change Request (ICR) payload from a
     failing interference result (coordinates, overlap volume, colliding pairs) so a worker
     halts edits at the frozen seam and escalates to the coordinator via `send_message`.
  3. `run_pairwise_boundary_suite`: runs fast fail-closed pairwise `check_interference` batches
     (<= 40 bodies target per call, positive-control canary + `budget_exceeded` guard) to
     isolate cross-subsystem boundary collisions in seconds before full master assembly.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
from pathlib import Path
import secrets
from typing import Any, Dict, List, Optional, Sequence
import yaml


def load_icd(icd_path: str | Path) -> Dict[str, Any]:
    """Load an `interfaces.yaml` Frozen Interface Control Document."""
    p = Path(icd_path)
    if not p.exists():
        raise FileNotFoundError(f"Frozen ICD not found: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"ICD manifest must be a YAML mapping: {p}")
    return data


def validate_icd(
    icd_or_path: Dict[str, Any] | str | Path,
    *,
    min_seam_clearance_mm: float = 0.0,
) -> Dict[str, Any]:
    """Validate frozen datum, disjoint CAD file ownership, fastener ownership, and seam clearances."""
    icd = load_icd(icd_or_path) if isinstance(icd_or_path, (str, Path)) else dict(icd_or_path)
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    datum = icd.get("world_datum")
    if not isinstance(datum, dict) or not isinstance(datum.get("origin_mm"), (list, tuple)) or len(datum.get("origin_mm", [])) != 3:
        errors.append({
            "code": "MISSING_WORLD_DATUM",
            "message": "Frozen ICD must declare `world_datum.origin_mm` as a 3-element [x, y, z] list.",
        })

    subsystems = icd.get("subsystems")
    if not isinstance(subsystems, dict) or not subsystems:
        errors.append({
            "code": "MISSING_SUBSYSTEMS",
            "message": "Frozen ICD must define at least one subsystem under `subsystems`.",
        })
        subsystems = {}

    file_owners: Dict[str, str] = {}
    for sub_name, spec in subsystems.items():
        if not isinstance(spec, dict):
            errors.append({"code": "INVALID_SUBSYSTEM", "message": f"Subsystem {sub_name!r} must be a mapping."})
            continue
        owner = str(spec.get("owner") or "").strip()
        if not owner:
            errors.append({
                "code": "MISSING_SUBSYSTEM_OWNER",
                "message": f"Subsystem {sub_name!r} is missing an explicit `owner` role.",
            })
        for rel in spec.get("cad_files") or []:
            norm = str(rel).replace("\\", "/").strip()
            if not norm:
                continue
            prev = file_owners.get(norm)
            if prev and prev != sub_name:
                errors.append({
                    "code": "DUPLICATE_FILE_OWNERSHIP",
                    "message": f"CAD file {norm!r} is claimed by both {prev!r} and {sub_name!r} (parallel builds must touch disjoint files).",
                })
            file_owners[norm] = sub_name
        for kpath in spec.get("keepout_envelopes") or []:
            kname = Path(str(kpath)).name
            if not kname.startswith("Ref_KeepOut_"):
                warnings.append({
                    "code": "KEEPOUT_NAMING_CONVENTION",
                    "message": f"Keep-out envelope {kname!r} in {sub_name!r} should use the `Ref_KeepOut_` prefix.",
                })

    seams = icd.get("shared_seams") or []
    for idx, seam in enumerate(seams):
        if not isinstance(seam, dict):
            errors.append({"code": "INVALID_SEAM", "message": f"shared_seams[{idx}] must be a mapping."})
            continue
        sid = str(seam.get("id") or f"seam_{idx + 1}")
        sa = str(seam.get("a") or "").strip()
        sb = str(seam.get("b") or "").strip()
        if not sa or not sb or sa == sb:
            errors.append({"code": "INVALID_SEAM_ENDPOINTS", "message": f"Seam {sid!r} must connect two distinct subsystems."})
        else:
            if sa not in subsystems:
                errors.append({"code": "UNKNOWN_SEAM_SUBSYSTEM", "message": f"Seam {sid!r} references unknown subsystem {sa!r}."})
            if sb not in subsystems:
                errors.append({"code": "UNKNOWN_SEAM_SUBSYSTEM", "message": f"Seam {sid!r} references unknown subsystem {sb!r}."})
        f_owner = str(seam.get("fastener_owner") or "").strip()
        if not f_owner:
            errors.append({
                "code": "MISSING_FASTENER_OWNER",
                "message": f"Seam {sid!r} must declare single-owner `fastener_owner` responsibility.",
            })
        elif f_owner not in (sa, sb):
            errors.append({
                "code": "INVALID_FASTENER_OWNER",
                "message": f"Seam {sid!r} `fastener_owner` {f_owner!r} must be either {sa!r} or {sb!r}.",
            })
        if "clearance_mm" not in seam or seam["clearance_mm"] is None:
            errors.append({"code": "MISSING_SEAM_CLEARANCE", "message": f"Seam {sid!r} must specify `clearance_mm`."})
        else:
            clr = float(seam["clearance_mm"])
            if clr < min_seam_clearance_mm:
                errors.append({
                    "code": "SEAM_CLEARANCE_NEGATIVE",
                    "message": f"Seam {sid!r} clearance_mm={clr:.3f} < {min_seam_clearance_mm:.3f} mm.",
                })
            elif clr < 0.5:
                warnings.append({
                    "code": "TIGHT_SEAM_CLEARANCE",
                    "message": f"Seam {sid!r} clearance_mm={clr:.2f} mm is below the recommended 0.5–1.5 mm tolerance budget.",
                })

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "subsystem_count": len(subsystems),
        "owned_cad_files": len(file_owners),
        "seam_count": len(seams),
    }


def build_icr_message(
    pair_id: str,
    interference_res: Dict[str, Any],
    *,
    seam_id: Optional[str] = None,
    sender: str = "",
    coordinator: str = "coordinator",
    max_hits: int = 8,
) -> Dict[str, Any]:
    """Build a structured Interface Change Request (ICR) escalation payload from an interference result."""
    raw_hits = list(interference_res.get("interferences") or [])
    collisions = []
    for h in raw_hits[:max_hits]:
        ctr = h.get("center") or [0.0, 0.0, 0.0]
        collisions.append({
            "a": str(h.get("a") or ""),
            "b": str(h.get("b") or ""),
            "volume_mm3": round(float(h.get("volume_mm3", h.get("volume", 0.0))), 3),
            "center_mm": [round(float(c), 2) for c in ctr[:3]],
        })
    return {
        "kind": "INTERFACE_CHANGE_REQUEST",
        "pair_id": pair_id,
        "seam_id": seam_id or pair_id,
        "sender": sender,
        "recipient": coordinator,
        "filtered_hits": int(interference_res.get("filtered_hits", len(raw_hits))),
        "budget_exceeded": bool(interference_res.get("budget_exceeded", False)),
        "collisions": collisions,
        "protocol_action": (
            "STOP modifying sibling/neighbor interfaces; send this ICR to the coordinator via "
            "`send_message` to arbitrate an ICD revision and push updated envelopes."
        ),
    }


def run_pairwise_boundary_suite(
    pairs: Sequence[Dict[str, Any]],
    *,
    base_dir: Optional[Path] = None,
    sc_dir: Optional[Path] = None,
    budget_s: float = 180.0,
    max_bodies_per_pair: int = 40,
    run_canary: bool = True,
    sc_client: Any = None,
) -> Dict[str, Any]:
    """Run fail-closed pairwise seam interference checks (`<= 40` bodies target per call).

    Each item in `pairs` accepts either:
      - `{"pair_id": "p03_p07", "sc_path": "cad/check_pair_p03_p07.sc"}`, OR
      - `{"pair_id": "p03_p07", "assemblies": [{"path": "parts/a.sc", "name": "A", ...}, ...]}`
        (which builds a temporary SolidCraft pair assembly, evaluates interference, and removes it).
    """
    if sc_client is None:
        from cad_adapters.solidcraft.engine import sc_client as _sc
        SC = _sc
    else:
        SC = sc_client

    root = Path(base_dir).resolve() if base_dir else Path.cwd()
    work_dir = Path(sc_dir).resolve() if sc_dir else (root / "cad")
    results: List[Dict[str, Any]] = []
    icrs: List[Dict[str, Any]] = []
    all_pass = True

    for idx, spec in enumerate(pairs):
        pid = str(spec.get("pair_id") or spec.get("id") or f"pair_{idx + 1}")
        pair_budget = float(spec.get("budget_s", budget_s))
        pair_max_bodies = int(spec.get("max_bodies", max_bodies_per_pair))
        cleanup_sc: Optional[Path] = None

        if spec.get("sc_path"):
            raw_p = Path(str(spec["sc_path"]))
            target_sc = raw_p if raw_p.is_absolute() else (root / raw_p).resolve()
        else:
            assemblies = spec.get("assemblies") or []
            if not assemblies:
                raise ValueError(f"Pair {pid!r} must provide either `sc_path` or `assemblies`.")
            work_dir.mkdir(parents=True, exist_ok=True)
            nonce = f"{os.getpid()}_{secrets.token_hex(4)}"
            target_sc = work_dir / f".check_pair_{pid}_{nonce}_tmp.sc"
            cleanup_sc = target_sc
            cmds = [SC.cmd("file.new", name=f"Check_Pair_{pid}")]
            for a in assemblies:
                raw_apath = Path(str(a["path"]))
                apath = str(raw_apath if raw_apath.is_absolute() else (work_dir / raw_apath).resolve())
                kwargs: Dict[str, Any] = {"name": str(a.get("name") or Path(apath).stem), "parent": str(a.get("parent") or "root")}
                for opt_k in ("translate", "axis", "angle", "matrix", "reuse"):
                    if opt_k in a and a[opt_k] is not None:
                        kwargs[opt_k] = a[opt_k]
                cmds.append(SC.insert_design(apath, **kwargs))
            run_kwargs: Dict[str, Any] = {"save_file": target_sc, "param_check": "strict", "force_overwrite": True}
            try:
                sig = inspect.signature(SC.run_script)
                if "cwd" in sig.parameters:
                    run_kwargs["cwd"] = work_dir
            except (TypeError, ValueError):
                pass
            SC.run_script(cmds, **run_kwargs)

        try:
            ev = SC.eval_design(target_sc)
            n_bodies = len(ev.get("bodies") or [])
            inter = SC.check_interference(
                target_sc,
                skip_within=spec.get("skip_within", "occurrence"),
                budget_s=pair_budget,
                run_canary=run_canary,
            )
            passed = (
                bool(inter.get("pass", False))
                and not bool(inter.get("budget_exceeded", False))
                and (not run_canary or bool(inter.get("canary_verified", False)))
            )
            over_budget_bodies = n_bodies > pair_max_bodies
            entry: Dict[str, Any] = {
                "pair_id": pid,
                "sc_file": str(target_sc.name),
                "bodies": n_bodies,
                "exceeds_max_bodies": over_budget_bodies,
                "filtered_hits": int(inter.get("filtered_hits", 0)),
                "budget_exceeded": bool(inter.get("budget_exceeded", False)),
                "canary_verified": bool(inter.get("canary_verified", False)),
                "pass": passed,
            }
            if not passed:
                all_pass = False
                icr = build_icr_message(pid, inter, seam_id=spec.get("seam_id"))
                entry["icr"] = icr
                icrs.append(icr)
            results.append(entry)
        finally:
            if cleanup_sc is not None and cleanup_sc.exists():
                try:
                    cleanup_sc.unlink()
                except OSError:
                    pass

    return {
        "all_pass": all_pass,
        "pairs_checked": len(results),
        "failed_pairs": [r["pair_id"] for r in results if not r["pass"]],
        "results": results,
        "icrs": icrs,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for `python -m env_core.multi_agent_icd` (`validate` | `check-pairs`)."""
    ap = argparse.ArgumentParser(
        prog="env-icd",
        description="Validate frozen interfaces.yaml ICDs and run pairwise boundary interference smoke-tests.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate an interfaces.yaml Frozen ICD manifest.")
    p_val.add_argument("icd", nargs="?", default="interfaces.yaml", help="Path to interfaces.yaml.")
    p_val.add_argument("--min-clearance", type=float, default=0.0, help="Minimum allowed seam clearance (mm).")
    p_val.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_chk = sub.add_parser("check-pairs", help="Run pairwise boundary interference checks from a JSON pair manifest.")
    p_chk.add_argument("pairs_json", help="Path to JSON file containing a list of pair specs.")
    p_chk.add_argument("--base-dir", default=".", help="Project base directory.")
    p_chk.add_argument("--sc-dir", default=None, help="Directory for temporary pair .sc files.")
    p_chk.add_argument("--budget-s", type=float, default=180.0, help="Per-pair interference time budget (s).")
    p_chk.add_argument("--max-bodies", type=int, default=40, help="Target max bodies per pair.")
    p_chk.add_argument("--no-canary", action="store_true", help="Skip positive-control interference canary.")
    p_chk.add_argument("--json", action="store_true", help="Emit JSON output.")

    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "validate":
        res = validate_icd(Path(args.icd), min_seam_clearance_mm=args.min_clearance)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            status = "PASS" if res["valid"] else "FAIL"
            print(f"ICD validate [{status}]: {res['subsystem_count']} subsystems, {res['owned_cad_files']} CAD files, {res['seam_count']} seams")
            for e in res["errors"]:
                print(f"  ERROR [{e['code']}]: {e['message']}")
            for w in res["warnings"]:
                print(f"  WARN  [{w['code']}]: {w['message']}")
        return 0 if res["valid"] else 1

    raw = json.loads(Path(args.pairs_json).read_text(encoding="utf-8"))
    pairs = raw if isinstance(raw, list) else (raw.get("pairs") if isinstance(raw, dict) else [])
    rep = run_pairwise_boundary_suite(
        pairs,
        base_dir=Path(args.base_dir),
        sc_dir=Path(args.sc_dir) if args.sc_dir else None,
        budget_s=args.budget_s,
        max_bodies_per_pair=args.max_bodies,
        run_canary=not args.no_canary,
    )
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        status = "PASS" if rep["all_pass"] else "FAIL"
        print(f"Pairwise boundary check [{status}]: {rep['pairs_checked']} pair(s) checked, {len(rep['failed_pairs'])} failed")
        for r in rep["results"]:
            tag = "PASS" if r["pass"] else "FAIL"
            print(f"  [{tag}] {r['pair_id']}: bodies={r['bodies']} hits={r['filtered_hits']} budget_exceeded={r['budget_exceeded']}")
    return 0 if rep["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
