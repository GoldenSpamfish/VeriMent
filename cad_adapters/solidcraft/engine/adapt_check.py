"""SolidCraft Parametric Adaptation Stress-Test (`antigravity_cad.adapt_check`).

Sweeps one or more user parameters across perturbation values in isolated temp copies and verifies:
  1. ZERO timeline rebuild errors (catches brittle face/edge refs and coplanar face-seam splits
     that only break when a host dimension changes).
  2. Optional fixed-body invariance (`--assert-fixed BodyA`) — confirms axis-locked parts (e.g.
     pinions, gears, optical mounts) do not drift when host clamp dimensions change.
  3. Optional gap assertions (`--check-gap BodyA:x_min-BodyB:x_max=2.0:0.05`) — confirms split-clamp
     preload gaps and flush mating faces stay exact across the sweep.

CLI usage:
    python -m antigravity_cad.adapt_check design.sc --param base_spine_width="36 mm","32 mm"
    python -m antigravity_cad.adapt_check design.sc --param base_spine_width="36 mm,32 mm" \\
        --keep-components Microscope_Frame P2_Turret_CArm_Clamp P2_Turret_Servo_Deck P2_Turret_Gears \\
        --assert-fixed P2_Turret_ObjPinion_10T \\
        --check-gap P2_Turret_CArm_Clamp_Right:x_min-P2_Turret_CArm_Clamp_Left:x_max=2.0:0.05
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import sc_client as SC

_AXIS_IDX = {"x": 0, "y": 1, "z": 2}


def _bbox_coord(bbox: Dict[str, Any], spec: str) -> float:
    """Extract e.g. 'x_min' or 'z_max' from an eval_design body bbox dict."""
    parts = spec.strip().lower().split("_")
    if len(parts) != 2 or parts[0] not in _AXIS_IDX or parts[1] not in ("min", "max"):
        raise ValueError(f"Invalid bbox coordinate spec {spec!r}; expected e.g. 'x_min' or 'y_max'")
    return float(bbox[parts[1]][_AXIS_IDX[parts[0]]])


def _parse_gap_rule(rule: str) -> Tuple[str, str, str, str, float, float]:
    """Parse 'BodyA:x_min-BodyB:x_max=2.0:0.05' -> (body_a, coord_a, body_b, coord_b, target, tol)."""
    m = re.fullmatch(
        r"\s*([^:]+):([xyz]_(?:min|max))\s*-\s*([^:]+):([xyz]_(?:min|max))\s*=\s*([-+]?\d*\.?\d+)(?::(\d*\.?\d+))?\s*",
        rule,
    )
    if not m:
        raise ValueError(
            f"Invalid --check-gap rule {rule!r}; expected 'BodyA:x_min-BodyB:x_max=target[:tol]'"
        )
    ba, ca, bb, cb, tgt, tol = m.groups()
    return ba.strip(), ca, bb.strip(), cb, float(tgt), float(tol) if tol is not None else 0.05


def _prepare_sandbox_sc(src: Path, dst: Path, keep_components: Optional[Sequence[str]]) -> None:
    """Copy `src` to `dst`, optionally suppressing components not in `keep_components` for fast sweeps."""
    with zipfile.ZipFile(src) as zin:
        doc = json.loads(zin.read("document.json"))
        extras = {nm: zin.read(nm) for nm in zin.namelist() if nm != "document.json"}

    if keep_components:
        keep_set = set(keep_components)
        keep_cids = {c["id"] for c in doc.get("components", []) if c.get("name") in keep_set}
        for feat in doc.get("features", []):
            if feat.get("component") not in keep_cids:
                feat["suppressed"] = True

    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("document.json", json.dumps(doc))
        for nm, data in extras.items():
            if nm.startswith("cache/"):
                continue
            zout.writestr(nm, data)


def run_adapt_check(
    sc_path: Path,
    *,
    param_sweeps: Sequence[Tuple[str, Sequence[str]]],
    keep_components: Optional[Sequence[str]] = None,
    assert_fixed: Optional[Sequence[str]] = None,
    gap_rules: Optional[Sequence[str]] = None,
    fixed_tol_mm: float = 0.02,
    timeout: int = 300,
) -> Dict[str, Any]:
    """Run parametric sweep assertions on isolated temp copies of `sc_path`."""
    sc_path = Path(sc_path)
    t0 = time.time()
    parsed_gaps = [_parse_gap_rule(r) for r in (gap_rules or [])]
    fixed_bodies = list(assert_fixed or [])

    if not param_sweeps:
        return {
            "sc_path": str(sc_path),
            "pass": False,
            "elapsed_s": round(time.time() - t0, 2),
            "cases": [],
            "errors": ["EMPTY_PARAM_SWEEPS: no parameters specified to sweep"],
        }

    # Read baseline parameters from document.json so misspelled or nonexistent parameters
    # are rejected fail-closed even if CLI returns exit code 0.
    doc_params: Dict[str, Any] = {}
    with zipfile.ZipFile(sc_path) as zin:
        base_doc = json.loads(zin.read("document.json"))
        raw_params = base_doc.get("parameters", [])
        if isinstance(raw_params, list):
            for pr in raw_params:
                if isinstance(pr, dict) and "name" in pr:
                    doc_params[str(pr["name"])] = pr
        elif isinstance(raw_params, dict):
            doc_params = dict(raw_params)

    base_ev = SC.eval_design(sc_path, timeout=timeout)
    base_bboxes = {b["name"]: b["bbox"] for b in base_ev.get("bodies", [])}

    cases: List[Dict[str, Any]] = []
    all_pass = True

    with tempfile.TemporaryDirectory(prefix="agcad_adapt_") as tmpdir:
        tmp_root = Path(tmpdir)
        case_idx = 0
        for pname, values in param_sweeps:
            if not values:
                all_pass = False
                cases.append({
                    "param": pname,
                    "expression": "",
                    "pass": False,
                    "elapsed_s": 0.0,
                    "errors": [f"EMPTY_SWEEP_VALUES: parameter {pname!r} has 0 sweep values"],
                    "failures": [f"EMPTY_SWEEP_VALUES:{pname}"],
                    "gaps": [],
                    "fixed": [],
                })
                continue
            for expr in values:
                case_idx += 1
                case_sc = tmp_root / f"case_{case_idx}.sc"
                _prepare_sandbox_sc(sc_path, case_sc, keep_components)
                t_c = time.time()
                errors: List[str] = []
                failures: List[str] = []
                gap_results: List[Dict[str, Any]] = []
                fixed_results: List[Dict[str, Any]] = []

                if doc_params and pname not in doc_params:
                    errors = [f"UNKNOWN_PARAMETER: {pname!r} not found in {sc_path.name} parameters"]
                    failures.append(f"UNKNOWN_PARAMETER:{pname}")
                    bm = {}
                else:
                    try:
                        run_res = SC.run_script(
                            [SC.cmd("parameters.change", name=pname, expression=expr)],
                            in_file=case_sc,
                            save_file=case_sc,
                            results=True,
                            allow_errors=False,
                            force_overwrite=True,
                            backup=False,
                            track_baseline=False,
                            timeout=timeout,
                        )
                        # Verify parameter change took effect in saved document.json
                        with zipfile.ZipFile(case_sc) as zcheck:
                            after_doc = json.loads(zcheck.read("document.json"))
                            after_raw = after_doc.get("parameters", [])
                            if isinstance(after_raw, list):
                                after_map = {str(p["name"]): p for p in after_raw if isinstance(p, dict) and "name" in p}
                            elif isinstance(after_raw, dict):
                                after_map = after_raw
                            else:
                                after_map = {}
                            if pname not in after_map:
                                errors.append(f"PARAMETER_NOT_APPLIED: {pname!r} missing after parameters.change")
                            else:
                                applied_expr = str(after_map[pname].get("expression", "")).strip()
                                if applied_expr and applied_expr.replace(" ", "") != str(expr).strip().replace(" ", ""):
                                    # Check if run_res reported an error
                                    if isinstance(run_res, dict) and run_res.get("errors"):
                                        errors.extend(str(e) for e in run_res.get("errors", []))
                        ev = SC.eval_design(case_sc, timeout=timeout)
                        errors.extend(str(e) for e in ev.get("errors", []))
                        bm = {b["name"]: b["bbox"] for b in ev.get("bodies", [])}
                    except Exception as exc:
                        errors = [str(exc)]
                        bm = {}

                if errors:
                    failures.append(f"EVAL_ERRORS={len(errors)}")

                for bn in fixed_bodies:
                    if bn not in bm or bn not in base_bboxes:
                        failures.append(f"MISSING_FIXED_BODY:{bn}")
                        continue
                    drift = max(
                        abs(bm[bn]["min"][k] - base_bboxes[bn]["min"][k])
                        for k in range(3)
                    )
                    drift = max(
                        drift,
                        max(abs(bm[bn]["max"][k] - base_bboxes[bn]["max"][k]) for k in range(3)),
                    )
                    ok = drift <= fixed_tol_mm
                    fixed_results.append({"body": bn, "max_drift_mm": round(drift, 4), "pass": ok})
                    if not ok:
                        failures.append(f"FIXED_BODY_DRIFT:{bn}={drift:.3f}mm>{fixed_tol_mm}mm")

                for (ba, ca, bb, cb, tgt, tol) in parsed_gaps:
                    if ba not in bm or bb not in bm:
                        failures.append(f"MISSING_GAP_BODY:{ba}/{bb}")
                        continue
                    val = _bbox_coord(bm[ba], ca) - _bbox_coord(bm[bb], cb)
                    ok = abs(val - tgt) <= tol
                    gap_results.append({
                        "rule": f"{ba}:{ca}-{bb}:{cb}",
                        "actual_mm": round(val, 4),
                        "target_mm": tgt,
                        "tol_mm": tol,
                        "pass": ok,
                    })
                    if not ok:
                        failures.append(f"GAP_MISMATCH:{ba}:{ca}-{bb}:{cb}={val:.3f}mm (expected {tgt}±{tol})")

                case_ok = len(failures) == 0
                if not case_ok:
                    all_pass = False
                cases.append({
                    "param": pname,
                    "expression": expr,
                    "pass": case_ok,
                    "elapsed_s": round(time.time() - t_c, 2),
                    "errors": errors,
                    "failures": failures,
                    "gaps": gap_results,
                    "fixed": fixed_results,
                })

    return {
        "sc_path": str(sc_path),
        "pass": all_pass,
        "elapsed_s": round(time.time() - t0, 2),
        "cases": cases,
    }


def _print_report(rep: Dict[str, Any]) -> None:
    status = "PASS" if rep["pass"] else "FAIL"
    print(f"[AdaptCheck] {status} ({rep['elapsed_s']}s) | cases={len(rep['cases'])}")
    for c in rep["cases"]:
        tag = "PASS" if c["pass"] else "FAIL"
        g_str = " ".join(f"{g['rule']}={g['actual_mm']:.3f}mm" for g in c["gaps"])
        f_str = " ".join(f"drift({f['body']})={f['max_drift_mm']:.3f}mm" for f in c["fixed"])
        print(f"  - [{tag}] {c['param']} = {c['expression']} ({c['elapsed_s']}s) | errs={len(c['errors'])} {g_str} {f_str}".rstrip())
        for fail in c["failures"]:
            print(f"      FAIL: {fail}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Parametric adaptation sweep gate for SolidCraft `.sc` designs.")
    ap.add_argument("sc_path", type=Path, help="Path to SolidCraft `.sc` file")
    ap.add_argument(
        "--param",
        action="append",
        required=True,
        help="Parameter sweep 'name=val1,val2' (repeatable, e.g. --param 'base_spine_width=36 mm,32 mm')",
    )
    ap.add_argument("--keep-components", nargs="*", default=None, help="Only evaluate these components during sweep (suppresses heavy unrelated parts)")
    ap.add_argument("--assert-fixed", nargs="*", default=None, help="Bodies whose bounding box must stay fixed (0 drift)")
    ap.add_argument("--check-gap", action="append", default=None, help="Gap assertion 'BodyA:x_min-BodyB:x_max=2.0:0.05' (repeatable)")
    ap.add_argument("--json-out", type=Path, default=None, help="Optional JSON report path")
    args = ap.parse_args(argv)

    sweeps: List[Tuple[str, List[str]]] = []
    for raw in args.param:
        if "=" not in raw:
            raise SystemExit(f"Invalid --param {raw!r}; expected 'name=val1,val2'")
        pname, vals = raw.split("=", 1)
        val_list = [v.strip() for v in vals.split(",") if v.strip()]
        if not val_list:
            raise SystemExit(f"Invalid --param {raw!r}; sweep value list cannot be empty")
        sweeps.append((pname.strip(), val_list))

    rep = run_adapt_check(
        args.sc_path,
        param_sweeps=sweeps,
        keep_components=args.keep_components,
        assert_fixed=args.assert_fixed,
        gap_rules=args.check_gap,
    )
    _print_report(rep)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
