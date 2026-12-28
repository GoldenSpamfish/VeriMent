"""SolidCraft Sketch Hygiene Auditor — enforces clean, editable, face-chained parametric sketches.

Inspects every sketch inside a `.sc` design (`document.json` + optional `solidcraft-cli eval` DOF) and verifies:
  1. ZERO hidden non-origin, non-projected `fixed: true` points (which SolidCraft creates silently
     when coordinate expression strings are passed into `sketch.rectangle.two_point` or `sketch.line`,
     or when `sketch.constraint.fix` / `sketch.finish_auto_constrain` is misused).
  2. `dof == 0` and `status == "solved"` (fully constrained black sketches).
  3. ZERO floating unnamed `type: "custom"` inline sketch planes (every sketch should sit on a real
     solid face, standard plane `XY`/`YZ`/`XZ`, or explicit named `construct.plane.offset`).
  4. Visible engineering dimensions (preferring projected-edge / local dimensions over world-origin
     dimensions) or explicit projected reference geometry.

CLI usage:
    python -m antigravity_cad.sketch_audit design.sc
    python -m antigravity_cad.sketch_audit design.sc --components BracketA BracketB --no-origin-dims
    python -m antigravity_cad.sketch_audit design.sc --skip-components Ref_Host --json-out audit.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from . import sc_client as SC

VISIBLE_DIM_TYPES = frozenset({
    "distance_x",
    "distance_y",
    "distance",
    "diameter",
    "radius",
    "length",
    "point_line_distance",
    "offset_distance",
    "angle",
})


def _is_procedural_tooth_sketch(sk_name: str, n_pts: int, *, min_pts: int = 100) -> bool:
    """Identify procedural multi-tooth involute/herringbone loft profiles that are intentionally un-dimensioned."""
    low = sk_name.lower()
    return ("_hb_botsk" in low or "_hb_midsk" in low or "_hb_topsk" in low or n_pts >= min_pts)


def _is_axis_aligned_custom_plane(pl: Any) -> bool:
    """Return True if a `custom` plane's x_dir and y_dir are axis-aligned (meaning standard XY/YZ/XZ or
    `construct.plane.offset` should have been used instead of an inline custom plane)."""
    if not isinstance(pl, dict) or pl.get("type") != "custom":
        return False
    pinfo = pl.get("plane")
    if not isinstance(pinfo, dict):
        return False
    xd = pinfo.get("x_dir") or []
    yd = pinfo.get("y_dir") or []
    if len(xd) != 3 or len(yd) != 3:
        return False
    return (max(abs(float(v)) for v in xd) > 0.999) and (max(abs(float(v)) for v in yd) > 0.999)


def audit_sketch_hygiene(
    sc_path: Path,
    *,
    components: Optional[Sequence[str]] = None,
    skip_components: Optional[Sequence[str]] = None,
    allow_custom_planes: Optional[Sequence[str]] = None,
    allow_compound_custom_planes: bool = False,
    skip_procedural_gears: bool = True,
    procedural_min_pts: int = 100,
    disallow_origin_dims: bool = False,
    eval_data: Optional[Dict[str, Any]] = None,
    run_eval: bool = True,
    timeout: int = 240,
) -> Dict[str, Any]:
    """Run a comprehensive sketch hygiene audit on a SolidCraft `.sc` design.

    Args:
        sc_path: Path to the `.sc` file.
        components: If provided, only audit sketches belonging to these component names.
        skip_components: Component names to exclude from auditing (e.g., imported reference parts).
        allow_custom_planes: Component names exempted from the `custom` plane check.
        skip_procedural_gears: Skip high-vertex procedural involute gear loft sketches (`>= 100` pts or `_HB_*Sk`).
        disallow_origin_dims: If True, also fail any sketch that dimensions to the world origin (`id == 0`).
        eval_data: Optional precomputed `SC.eval_design(sc_path)` dictionary.
        run_eval: If True (default) and `eval_data` is None, runs `solidcraft-cli eval` to check solver DOF/status.

    Returns:
        Structured report dict with `pass`, `summary`, `per_component`, `offenders`, and `custom_plane_offenders`.
    """
    sc_path = Path(sc_path)
    t0 = time.time()

    if eval_data is None and run_eval:
        eval_data = SC.eval_design(sc_path, timeout=timeout)

    dof_by_id: Dict[int, Dict[str, Any]] = {}
    if isinstance(eval_data, dict):
        for s in eval_data.get("sketches", []):
            if "id" in s:
                dof_by_id[int(s["id"])] = s

    with zipfile.ZipFile(sc_path) as zf:
        doc = json.loads(zf.read("document.json"))

    comp_filter: Optional[Set[str]] = set(components) if components else None
    skip_set: Set[str] = set(skip_components or [])
    allow_custom_set: Set[str] = set(allow_custom_planes or [])

    comps = {c["id"]: c["name"] for c in doc.get("components", [])}
    per_comp: Dict[str, Dict[str, Any]] = {}
    offenders: List[Dict[str, Any]] = []
    custom_plane_offenders: List[Dict[str, Any]] = []
    compound_custom_planes_allowed: List[Dict[str, Any]] = []
    root_sketches = 0

    for feat in doc.get("features", []):
        if feat.get("type") != "sketch":
            continue
        fid = int(feat.get("id", -1))
        raw_comp = feat.get("component")
        cname = comps.get(raw_comp, str(raw_comp))
        if comp_filter is not None and cname not in comp_filter:
            continue
        if cname in skip_set:
            continue
        if raw_comp is None:
            root_sketches += 1

        sname = str(feat.get("name", f"sketch_{fid}"))
        pl = feat.get("plane")
        plane_type = pl.get("type") if isinstance(pl, dict) else str(pl)
        sk = feat.get("sketch", {})
        pts = sk.get("points", [])
        curves = sk.get("curves", [])
        cons = sk.get("constraints", [])

        bad_fixed = [
            p["id"]
            for p in pts
            if p.get("fixed") and str(p.get("id")) not in ("origin", "0") and not p.get("link")
        ]
        proj_pts = [p["id"] for p in pts if p.get("link")]
        proj_curves = [c["id"] for c in curves if c.get("link")]
        dims = [c for c in cons if c.get("type") in VISIBLE_DIM_TYPES]
        orig_dims = [
            c
            for c in dims
            if str(c.get("a")) in ("0", "origin")
            or str(c.get("b")) in ("0", "origin")
            or str(c.get("p")) in ("0", "origin")
        ]
        local_or_edge_dims = len(dims) - len(orig_dims)

        ev = dof_by_id.get(fid, {})
        dof = ev.get("dof")
        status = ev.get("status")
        is_suppressed = bool(feat.get("suppressed", False))
        is_proc = skip_procedural_gears and _is_procedural_tooth_sketch(sname, len(pts), min_pts=procedural_min_pts)

        c_rec = per_comp.setdefault(cname, {
            "sketches_total": 0,
            "sketches_audited": 0,
            "procedural_sketches_skipped": 0,
            "custom_planes": 0,
            "axis_aligned_custom_planes": 0,
            "bad_fixed_sketches": 0,
            "bad_fixed_pts": 0,
            "nonzero_dof_sketches": 0,
            "bad_status_sketches": 0,
            "zero_dim_no_proj_sketches": 0,
            "visible_dims": 0,
            "edge_or_local_dims": 0,
            "origin_dims": 0,
            "proj_curves": 0,
            "proj_pts": 0,
        })
        c_rec["sketches_total"] += 1

        if plane_type == "custom":
            c_rec["custom_planes"] += 1
            is_axis = _is_axis_aligned_custom_plane(pl)
            if is_axis:
                c_rec["axis_aligned_custom_planes"] += 1
            entry = {
                "component": cname,
                "sketch": sname,
                "id": fid,
                "axis_aligned": is_axis,
                "plane": pl,
            }
            if cname not in allow_custom_set:
                if allow_compound_custom_planes and not is_axis:
                    compound_custom_planes_allowed.append(entry)
                else:
                    custom_plane_offenders.append(entry)

        if is_proc:
            c_rec["procedural_sketches_skipped"] += 1
            continue

        c_rec["sketches_audited"] += 1
        c_rec["bad_fixed_pts"] += len(bad_fixed)
        if bad_fixed:
            c_rec["bad_fixed_sketches"] += 1
        c_rec["visible_dims"] += len(dims)
        c_rec["edge_or_local_dims"] += local_or_edge_dims
        c_rec["origin_dims"] += len(orig_dims)
        c_rec["proj_curves"] += len(proj_curves)
        c_rec["proj_pts"] += len(proj_pts)

        reasons: List[str] = []
        if bad_fixed:
            reasons.append(f"BAD_FIX={len(bad_fixed)}({','.join(str(x) for x in bad_fixed[:4])})")
        if run_eval and not is_suppressed:
            if dof is None:
                c_rec["nonzero_dof_sketches"] += 1
                reasons.append("MISSING_EVAL_DOF")
            elif int(dof) != 0:
                c_rec["nonzero_dof_sketches"] += 1
                reasons.append(f"DOF={dof}")
            if status is None:
                c_rec["bad_status_sketches"] += 1
                reasons.append("MISSING_EVAL_STATUS")
            elif str(status) != "solved":
                c_rec["bad_status_sketches"] += 1
                reasons.append(f"STATUS={status}")
        else:
            if dof is not None and int(dof) != 0:
                c_rec["nonzero_dof_sketches"] += 1
                reasons.append(f"DOF={dof}")
            if status is not None and str(status) != "solved":
                c_rec["bad_status_sketches"] += 1
                reasons.append(f"STATUS={status}")
        if len(dims) == 0 and len(proj_curves) == 0:
            c_rec["zero_dim_no_proj_sketches"] += 1
            reasons.append("ZERO_DIMS_AND_NO_PROJ")
        if disallow_origin_dims and len(orig_dims) > 0:
            reasons.append(f"ORIGIN_DIMS={len(orig_dims)}")

        if reasons:
            offenders.append({
                "component": cname,
                "sketch": sname,
                "id": fid,
                "plane_type": plane_type,
                "bad_fixed_pts": len(bad_fixed),
                "bad_fixed_ids": bad_fixed,
                "dof": dof,
                "status": status,
                "visible_dims": len(dims),
                "edge_or_local_dims": local_or_edge_dims,
                "origin_dims": len(orig_dims),
                "proj_curves": len(proj_curves),
                "reasons": reasons,
            })

    tot_audited = sum(v["sketches_audited"] for v in per_comp.values())
    tot_proc_skipped = sum(v["procedural_sketches_skipped"] for v in per_comp.values())
    tot_bad_fix = sum(v["bad_fixed_pts"] for v in per_comp.values())
    tot_nonzero_dof = sum(v["nonzero_dof_sketches"] for v in per_comp.values())
    tot_dims = sum(v["visible_dims"] for v in per_comp.values())
    tot_edge_dims = sum(v["edge_or_local_dims"] for v in per_comp.values())
    tot_orig_dims = sum(v["origin_dims"] for v in per_comp.values())
    tot_proj_curves = sum(v["proj_curves"] for v in per_comp.values())
    tot_custom_planes = len(custom_plane_offenders)

    tot_axis_custom = sum(v["axis_aligned_custom_planes"] for v in per_comp.values())
    unverified_zero = (tot_audited == 0 and tot_proc_skipped == 0)
    passed = (len(offenders) == 0) and (len(custom_plane_offenders) == 0) and (not unverified_zero)
    report: Dict[str, Any] = {
        "sc_path": str(sc_path),
        "pass": passed,
        "unverified": unverified_zero or (not run_eval and eval_data is None),
        "elapsed_s": round(time.time() - t0, 2),
        "summary": {
            "components_audited": len(per_comp),
            "sketches_audited": tot_audited,
            "procedural_sketches_skipped": tot_proc_skipped,
            "offending_sketches": len(offenders),
            "bad_fixed_pts": tot_bad_fix,
            "nonzero_dof_sketches": tot_nonzero_dof,
            "custom_planes": tot_custom_planes,
            "axis_aligned_custom_planes": tot_axis_custom,
            "compound_custom_planes_allowed": len(compound_custom_planes_allowed),
            "root_sketches": root_sketches,
            "visible_dims": tot_dims,
            "edge_or_local_dims": tot_edge_dims,
            "origin_dims": tot_orig_dims,
            "proj_curves": tot_proj_curves,
        },
        "per_component": per_comp,
        "offenders": offenders,
        "custom_plane_offenders": custom_plane_offenders,
        "compound_custom_planes_allowed": compound_custom_planes_allowed,
    }
    return report


def _print_report(report: Dict[str, Any]) -> None:
    s = report["summary"]
    status = "PASS" if report["pass"] else "FAIL"
    print(
        f"[SketchAudit] {status} ({report['elapsed_s']}s) | "
        f"sketches={s['sketches_audited']} offenders={s['offending_sketches']} | "
        f"bad_fix={s['bad_fixed_pts']} dof!=0={s['nonzero_dof_sketches']} custom_planes={s['custom_planes']} | "
        f"dims={s['visible_dims']} (edge/loc={s['edge_or_local_dims']}, orig={s['origin_dims']}) proj={s['proj_curves']}"
    )
    for cname, rec in report["per_component"].items():
        print(
            f"  - {cname:<28s} audited={rec['sketches_audited']:2d} (proc={rec['procedural_sketches_skipped']:2d}) | "
            f"bad_fix={rec['bad_fixed_pts']:2d} dof!=0={rec['nonzero_dof_sketches']:2d} custom={rec['custom_planes']:2d} | "
            f"dims={rec['visible_dims']:3d} (edge={rec['edge_or_local_dims']:3d}, orig={rec['origin_dims']:2d}) proj={rec['proj_curves']:3d}"
        )
    for o in report["offenders"][:20]:
        print(f"  [OFFENDER] {o['component']}/{o['sketch']} (id={o['id']}): {', '.join(o['reasons'])}")
    for cp in report["custom_plane_offenders"][:20]:
        print(f"  [CUSTOM_PLANE] {cp['component']}/{cp['sketch']} (id={cp['id']})")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit SolidCraft `.sc` sketch hygiene (0 fixed pts, 0 DOF, 0 custom planes, visible dims).")
    ap.add_argument("sc_path", type=Path, help="Path to SolidCraft `.sc` design file")
    ap.add_argument("--components", nargs="*", default=None, help="Only audit sketches in these component names")
    ap.add_argument("--skip-components", nargs="*", default=None, help="Exclude these component names")
    ap.add_argument("--allow-custom-planes", nargs="*", default=None, help="Allow inline custom planes in these components")
    ap.add_argument("--allow-compound-custom-planes", action="store_true", help="Allow genuinely compound-angled revolve custom planes while still failing axis-aligned custom planes")
    ap.add_argument("--include-procedural-gears", action="store_true", help="Do not skip procedural gear loft profiles")
    ap.add_argument("--no-origin-dims", action="store_true", help="Fail if any audited sketch dimensions to the world origin")
    ap.add_argument("--no-eval", action="store_true", help="Skip `solidcraft-cli eval` (JSON-only check, no solver DOF check)")
    ap.add_argument("--json-out", type=Path, default=None, help="Optional path to save full JSON audit report")
    args = ap.parse_args(argv)

    rep = audit_sketch_hygiene(
        args.sc_path,
        components=args.components,
        skip_components=args.skip_components,
        allow_custom_planes=args.allow_custom_planes,
        allow_compound_custom_planes=args.allow_compound_custom_planes,
        skip_procedural_gears=not args.include_procedural_gears,
        disallow_origin_dims=args.no_origin_dims,
        run_eval=not args.no_eval,
    )
    _print_report(rep)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
