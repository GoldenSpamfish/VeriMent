#!/usr/bin/env python3
"""Stateful Unsupervised CAD QA + Vision-Critic + Bounded-Retry Gate (`unsupervised_cad_gate.py`).

Turns one-shot CAD verification into a self-healing, regression-guarded, bounded-retry commit gate
built for long unsupervised agentic hardware runs (works across any SolidCraft or Veriment project
with zero project hardcoding).

Features:
  1. Incremental SHA-256 Change Detection — only rescans modified `.sc` parts unless `--force` / `--parts`.
  2. False-Positive-Filtered Geometry QA (`visual_geometry_qa.py` v2.0) — suppresses pocket-corner fillet
     & non-fastener wire-chase T-junction false positives transparently while keeping real blowthroughs,
     blade edges, buildplate fillets, thin walls, and floating/gapped ribs strict.
  3. Automatic Regression Blocker — catches if a "fix" dropped `min_wall_mm`, created a new CRITICAL
     or buildplate fillet, or spiked the pathology score.
  4. Bounded Retry Budget (`--max-retries 3`) — prevents infinite token thrashing by escalating non-converging
     parts cleanly to `ESCALATE_TO_HUMAN`.
  5. Calibrated Aesthetic & Engineering Multimodal Vision Critic Rubric — checks for bulky flanges,
     awkward nozzle silhouettes, silly cut-ins, unexpanded Warren trusses, and non-smooth blends even
     when B-Rep math passes.
  6. Hash-Pinned Visual Approvals — editing a `.sc` file automatically invalidates prior Vision approval!

Subcommands:
  check          Scan changed/specified parts, update `qa_state.json`, print machine-readable action queue.
  vision-prompt  Emit calibrated Multimodal Vision Critic prompt & JSON schema for parts awaiting review.
  record-vision  Ingest Vision Critic JSON verdicts into `qa_state.json` (hash-pinned!).
  checkpoint     Stage milestone screenshots into an artifact dir & write skim-first `live_checkpoint.md`.
  steer          Record human steering overrides (freeze/unfreeze parts, decide trade-offs, add taste notes).
  decisions      Add engineering trade-off decisions with `auto_default`, list, or auto-apply after grace window.
  report         Render skim-first `qa_loop_report.md` trajectory table across all tracked parts.

Exit codes:
  0 = All active parts are Math-QA clean AND Vision-Critic APPROVED (or FROZEN_BY_HUMAN).
  2 = Action needed (`RETRY_FIX` or `DISPATCH_VISION_CRITIC`).
  3 = `ESCALATE_TO_HUMAN` (at least one part hit `max_retries` without converging).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

VERIMENT_ROOT = Path(__file__).resolve().parent.parent
if str(VERIMENT_ROOT) not in sys.path:
    sys.path.insert(0, str(VERIMENT_ROOT))

from solvers import visual_geometry_qa as VQA  # noqa: E402


VISION_RUBRIC_SPEC = """You are a ruthless, skeptical Principal Industrial & Mechanical Design Vision Critic.
Inspect BOTH the 6-panel Pathology Macro Sheet (`qa_<part>.png`) AND (if provided) the 4-panel Orthographic Silhouette Sheet (`qa_ortho_<part>.png`) via `read_file`.

Judge EVERY part against TWO strict standards — DO NOT wave through ugly-but-manifold CAD:

### A. Hard Mechanical & Printability Defects (verdict = "REVISE_GEOMETRY")
1. **Heat-set / fastener bore blowthroughs:** Any circular bore breaking out through a curved fillet, loft wall, or adjacent pocket.
2. **Buildplate-touching fillets:** Curled overhanging fillet along the bottom print-bed face (MUST be a crisp 0.4-0.6 mm 45-deg chamfer, NEVER a fillet!).
3. **Blade edges / razor wedges / severed barbs:** Knife-thin tips, floating disconnected shells, or spline-overshoot barbs.
4. **Floating / gapped / useless ribs & nubs:** Ribs with visible gaps to parent walls, unmerged box nubs poking through opposite faces, or tiny tabs carrying zero load.
5. **Broken transitions / jagged steps:** Choppy misaligned loft seams, crescent poke-through shelves, or abrupt partial-fillet breaks.

### B. Aesthetic, Silhouette & Craftsmanship Standards (verdict = "REVISE_AESTHETICS")
6. **"Silly cut-ins" & boxy clutter:** Pointless rectangular notches, awkward steps, or raw unfilleted 90-deg blocks on FDM parts (add rolling fillets everywhere except buildplate edges).
7. **Monolithic flow & clean tapering:** Structural ducts/toolheads should be wide & stiff at the top mount and taper smoothly toward the working tip — call out overly bulky separate flanges or clunky blunt nozzle ends.
8. **Lightening pockets (Warren truss / Onshape Lighten style):** Lightening pockets should expand cleanly toward the offset outer perimeter with rounded inner corners, filleted pocket interior rims, and crisp ~0.5 mm outer edge chamfers (not tiny lonely round holes in thick flat slabs).
9. **Part-count & elegance check:** Flag obvious two-part stacks or bolted-on sub-flanges that would be stiffer, cleaner, and fewer parts if carved monolithically.

### Output Format (Strict JSON Array — one object per inspected part)
Return ONLY a valid JSON array matching:
```json
[
  {
    "part": "<exact part stem without .sc>",
    "verdict": "APPROVE | REVISE_GEOMETRY | REVISE_AESTHETICS",
    "summary": "<1-sentence crisp visual verdict>",
    "defects": [
      {
        "severity": "CRITICAL | MAJOR | COSMETIC",
        "tile": "<e.g. FULL REAR-UNDER 3/4, MACRO #2, ORTHO SIDE>",
        "issue": "<exact visual defect or aesthetic criticism>",
        "fix": "<concrete CAD edit to resolve it>"
      }
    ]
  }
]
```
Only return `APPROVE` if the part has ZERO hard defects AND looks clean, intentional, well-filleted, and production-worthy!
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _load_state(state_path: Path) -> Dict[str, Any]:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"schema_version": 2, "updated_utc": _utc_now(), "parts": {}}


def _save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state["updated_utc"] = _utc_now()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _load_steering(out_dir: Path) -> Dict[str, Any]:
    sp = out_dir / "steering_overrides.json"
    if sp.exists():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            data.setdefault("freeze_parts", [])
            data.setdefault("taste_notes", [])
            data.setdefault("decisions", [])
            return data
        except Exception:
            pass
    return {
        "schema_version": 1,
        "updated_utc": _utc_now(),
        "freeze_parts": [],
        "taste_notes": [],
        "decisions": [],
    }


def _save_steering(out_dir: Path, steering: Dict[str, Any]) -> Path:
    steering["updated_utc"] = _utc_now()
    out_dir.mkdir(parents=True, exist_ok=True)
    sp = out_dir / "steering_overrides.json"
    sp.write_text(json.dumps(steering, indent=2), encoding="utf-8")
    return sp


def _steering_prompt_block(steering: Dict[str, Any]) -> str:
    lines: List[str] = []
    frozen = steering.get("freeze_parts") or []
    notes = steering.get("taste_notes") or []
    decs = [d for d in (steering.get("decisions") or []) if d.get("status") in ("DECIDED_BY_HUMAN", "AUTO_DEFAULTED")]
    if frozen:
        lines.append(f"- **Frozen parts (DO NOT MODIFY):** {', '.join(f'`{p}`' for p in frozen)}")
    if notes:
        lines.append("- **Human Taste & Engineering Directives (MANDATORY):**")
        for n in notes:
            lines.append(f"  - {n}")
    if decs:
        lines.append("- **Resolved Architectural Decisions:**")
        for d in decs:
            tag = "HUMAN" if d["status"] == "DECIDED_BY_HUMAN" else "AUTO-DEFAULT (AFK)"
            lines.append(f"  - `{d['id']}` ({d.get('part','general')}): **{d.get('choice')}** [{tag}] — {d.get('question')}")
    return "\n".join(lines)


def _detect_regressions(prev_rec: Optional[Dict[str, Any]], cur_rep: Dict[str, Any]) -> List[str]:
    """Compare current QA metrics against the part's previous scan to block fix spirals."""
    if not prev_rec or not prev_rec.get("last_report"):
        return []
    prev = prev_rec["last_report"]
    pm = prev.get("metrics", {})
    cm = cur_rep.get("metrics", {})
    regs: List[str] = []

    p_wall = float(pm.get("min_wall_mm", 99.0))
    c_wall = float(cm.get("min_wall_mm", 99.0))
    rel_drop = ((p_wall - c_wall) / p_wall) if (0.0 < p_wall < 90.0 and c_wall < 90.0) else 0.0
    if (c_wall < 1.55 and (p_wall - c_wall) > 0.12) or (rel_drop >= 0.15 and (p_wall - c_wall) > 0.12):
        regs.append(f"min_wall REGRESSED: {p_wall:.2f} mm -> {c_wall:.2f} mm")

    p_knife = float(pm.get("knife_edge_mm", 0.0))
    c_knife = float(cm.get("knife_edge_mm", 0.0))
    if c_knife > 2.0 and (c_knife - p_knife) >= 1.5:
        regs.append(f"knife_edge_mm REGRESSED: {p_knife:.1f} mm -> {c_knife:.1f} mm")

    prev_crit_codes = {f["code"] for f in prev.get("findings", []) if f.get("severity") == "CRITICAL"}
    cur_crit_codes = {f["code"] for f in cur_rep.get("findings", []) if f.get("severity") == "CRITICAL"}
    new_crits = sorted(cur_crit_codes - prev_crit_codes)
    if new_crits:
        regs.append(f"NEW CRITICAL defect(s) introduced: {', '.join(new_crits)}")

    prev_codes = {f["code"] for f in prev.get("findings", [])}
    cur_codes = {f["code"] for f in cur_rep.get("findings", [])}
    for guard_code in ("BUILDPLATE_FILLET_OVERHANG", "DETACHED_FLOATING_BODY", "BORE_SIDEWALL_BLOWTHROUGH"):
        if guard_code in cur_codes and guard_code not in prev_codes and guard_code not in new_crits:
            regs.append(f"NEW {guard_code} introduced by edit!")

    p_score = int(prev.get("pathology_score", 0))
    c_score = int(cur_rep.get("pathology_score", 0))
    if c_score >= p_score + 25:
        regs.append(f"pathology_score spiked +{c_score - p_score} ({p_score} -> {c_score})")

    return regs


def _compute_part_status(rec: Dict[str, Any], max_retries: int, frozen_set: Optional[set] = None) -> str:
    if frozen_set and rec.get("part") in frozen_set:
        return "FROZEN_BY_HUMAN"
    rep = rec.get("last_report") or {}
    gdec = rep.get("gate_decision", "RETRY_REQUIRED")
    attempts = int(rec.get("attempt_count", 0))
    vis = rec.get("vision_review")
    vis_fresh = bool(vis and vis.get("sc_sha256") == rec.get("sc_sha256"))

    if gdec == "RETRY_REQUIRED" or bool(rec.get("last_regressions")):
        return "ESCALATE_TO_HUMAN" if attempts >= max_retries else "RETRY_FIX"

    # Require fresh Vision Critic review for ALL parts (including CNC and sheet-metal) on first pass or shape change
    if not vis_fresh:
        return "DISPATCH_VISION_CRITIC"

    v_verdict = str(vis.get("verdict", "")).strip().upper()
    if v_verdict in ("APPROVE", "APPROVED"):
        return "APPROVED"
    return "ESCALATE_TO_HUMAN" if attempts >= max_retries else "RETRY_FIX"


def _resolve_requested_parts(project_root: Path, stems: Sequence[str]) -> List[Path]:
    """Resolve requested `--parts` stems via `system.yaml` `mechanical.part_files` as well as `cad/parts/*.sc`."""
    by_stem: Dict[str, Path] = {}
    sy = project_root / "system.yaml"
    if sy.exists():
        try:
            import yaml

            data = yaml.safe_load(sy.read_text(encoding="utf-8")) or {}
            for rel in (data.get("mechanical") or {}).get("part_files") or []:
                cand = (project_root / str(rel)).resolve()
                if cand.exists() and cand.suffix.lower() == ".sc":
                    by_stem[cand.stem] = cand
        except Exception:
            pass
    parts_dir = project_root / "cad" / "parts"
    if parts_dir.exists():
        for cand in parts_dir.glob("*.sc"):
            by_stem.setdefault(cand.stem, cand)

    out: List[Path] = []
    for raw in stems:
        s = raw.strip()
        if not s:
            continue
        p_direct = Path(s)
        if p_direct.exists() and p_direct.suffix.lower() == ".sc":
            out.append(p_direct)
            continue
        stem = s[:-3] if s.lower().endswith(".sc") else s
        if stem in by_stem:
            out.append(by_stem[stem])
        else:
            cand = parts_dir / f"{stem}.sc"
            if cand.exists():
                out.append(cand)
    return out


def cmd_check(args: argparse.Namespace) -> int:
    t0 = time.time()
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = out_dir / "qa_state.json"
    state = _load_state(state_path)
    steering = _load_steering(out_dir)
    frozen_set = set(steering.get("freeze_parts") or [])
    stl_cache = out_dir / "_stl_cache"
    sheets_dir = out_dir / "sheets"
    existing_stl = args.project / "manufacturing" / "stl"
    if not existing_stl.exists():
        existing_stl = None

    if args.parts:
        stems = [s.strip() for s in args.parts.split(",") if s.strip()]
        part_paths = _resolve_requested_parts(args.project, stems)
        if not part_paths:
            print(f"ERROR: None of the requested --parts ({args.parts}) matched any .sc file in {args.project}", file=sys.stderr, flush=True)
            return 1
    else:
        prefs = tuple(s.strip() for s in args.include_prefixes.split(",") if s.strip())
        part_paths = VQA.discover_project_parts(args.project, include_prefixes=prefs)
        if not part_paths:
            print(f"ERROR: No .sc parts discovered under {args.project} (include_prefixes={prefs})", file=sys.stderr, flush=True)
            return 1

    print(f"=== Unsupervised CAD QA Gate: {args.project.name} ({len(part_paths)} parts, max_retries={args.max_retries}) ===", flush=True)
    action_queue: List[Dict[str, Any]] = []
    scanned_n = 0
    cached_n = 0

    for p in part_paths:
        stem = p.stem
        cur_hash = _sha256_file(p)
        prev_rec = state["parts"].get(stem)
        unchanged = bool(
            (not args.force)
            and prev_rec
            and prev_rec.get("sc_sha256") == cur_hash
            and prev_rec.get("last_report")
        )

        if unchanged:
            cached_n += 1
            rec = prev_rec
            rep = rec["last_report"]
            regs = rec.get("last_regressions", [])
        else:
            scanned_n += 1
            rep = VQA.audit_single_part(
                p,
                stl_cache,
                sheets_dir,
                render_sheet=(not args.no_render),
                render_aesthetic=args.aesthetic_sheet,
                run_dfm=(not args.no_dfm),
                waive_flat_ceilings=args.waive_flat_ceilings,
                project_root=args.project,
                existing_stl_dir=existing_stl,
            )
            regs = _detect_regressions(prev_rec, rep)
            is_new_edit = bool(prev_rec and prev_rec.get("sc_sha256") != cur_hash)
            prev_attempts = int(prev_rec.get("attempt_count", 0)) if prev_rec else 0
            attempt_count = prev_attempts + 1 if (is_new_edit or prev_attempts == 0) else prev_attempts
            score_hist = list(prev_rec.get("score_history", [])) if prev_rec else []
            if is_new_edit or not score_hist:
                score_hist.append(int(rep["pathology_score"]))
            wall_hist = list(prev_rec.get("min_wall_history", [])) if prev_rec else []
            if is_new_edit or not wall_hist:
                wall_hist.append(float(rep["metrics"]["min_wall_mm"]))

            # Preserve vision review ONLY if hash did not change
            vis_rev = prev_rec.get("vision_review") if (prev_rec and not is_new_edit) else None
            rec = {
                "part": stem,
                "sc_file": str(p),
                "sc_sha256": cur_hash,
                "attempt_count": attempt_count,
                "score_history": score_hist[-10:],
                "min_wall_history": wall_hist[-10:],
                "last_regressions": regs,
                "last_scanned_utc": _utc_now(),
                "last_report": rep,
                "vision_review": vis_rev,
            }
            state["parts"][stem] = rec

        status = _compute_part_status(rec, args.max_retries, frozen_set=frozen_set)
        rec["gate_status"] = status
        m = rep.get("metrics", {})
        tag = "FROZEN" if status == "FROZEN_BY_HUMAN" else ("CACHED" if unchanged else f"ATTEMPT #{rec['attempt_count']}")
        reg_txt = f" | REGRESSION: {'; '.join(regs)}" if regs else ""
        fp_n = len(rep.get("suppressed_false_positives", []))
        fp_txt = f" | fp_filtered={fp_n}" if fp_n else ""
        print(
            f"  [{status:22s}] {stem:28s} ({tag:10s}) | {rep['verdict']:8s} | score={rep['pathology_score']:3d} | "
            f"wall={m.get('min_wall_mm', 0):.2f}mm | knife={m.get('knife_edge_mm', 0):.1f}mm{fp_txt}{reg_txt}",
            flush=True,
        )
        if status not in ("APPROVED", "FROZEN_BY_HUMAN"):
            action_queue.append({
                "part": stem,
                "gate_status": status,
                "attempt_count": rec["attempt_count"],
                "max_retries": args.max_retries,
                "sc_file": rec["sc_file"],
                "sc_sha256": rec["sc_sha256"],
                "pathology_score": rep["pathology_score"],
                "regressions": regs,
                "contact_sheet_png": rep.get("contact_sheet_png"),
                "aesthetic_sheet_png": rep.get("aesthetic_sheet_png"),
                "hard_findings": [
                    f for f in rep.get("findings", [])
                    if f.get("severity") in ("CRITICAL", "FAIL")
                ][:6],
                "vision_review": rec.get("vision_review"),
            })

    _save_state(state_path, state)

    # Also write machine-readable action queue JSON for workflow/agent consumption
    queue_path = out_dir / "action_queue.json"
    summary_payload = {
        "project": args.project.name,
        "checked_utc": _utc_now(),
        "elapsed_s": round(time.time() - t0, 1),
        "scanned": scanned_n,
        "cached": cached_n,
        "counts": {
            "APPROVED": sum(1 for p in part_paths if state["parts"][p.stem]["gate_status"] == "APPROVED"),
            "FROZEN_BY_HUMAN": sum(1 for p in part_paths if state["parts"][p.stem]["gate_status"] == "FROZEN_BY_HUMAN"),
            "DISPATCH_VISION_CRITIC": sum(1 for p in part_paths if state["parts"][p.stem]["gate_status"] == "DISPATCH_VISION_CRITIC"),
            "RETRY_FIX": sum(1 for p in part_paths if state["parts"][p.stem]["gate_status"] == "RETRY_FIX"),
            "ESCALATE_TO_HUMAN": sum(1 for p in part_paths if state["parts"][p.stem]["gate_status"] == "ESCALATE_TO_HUMAN"),
        },
        "steering": {
            "freeze_parts": sorted(frozen_set),
            "taste_notes": steering.get("taste_notes", []),
            "pending_decisions": [d for d in steering.get("decisions", []) if d.get("status") == "PENDING"],
        },
        "action_queue": action_queue,
    }
    queue_path.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
    _write_loop_report(out_dir, state, sorted(state["parts"].keys()), args.max_retries)

    c = summary_payload["counts"]
    print(
        f"\nGate Summary ({summary_payload['elapsed_s']:.1f}s | scanned={scanned_n}, cached={cached_n}): "
        f"APPROVED={c['APPROVED']} | FROZEN={c['FROZEN_BY_HUMAN']} | VISION_REVIEW={c['DISPATCH_VISION_CRITIC']} | "
        f"RETRY_FIX={c['RETRY_FIX']} | ESCALATE={c['ESCALATE_TO_HUMAN']} -> {queue_path}",
        flush=True,
    )
    if c["ESCALATE_TO_HUMAN"] > 0:
        return 3
    if c["RETRY_FIX"] > 0 or c["DISPATCH_VISION_CRITIC"] > 0:
        return 2
    return 0


def cmd_vision_prompt(args: argparse.Namespace) -> int:
    state_path = args.out_dir / "qa_state.json"
    state = _load_state(state_path)
    steering = _load_steering(args.out_dir)
    target_parts: List[Dict[str, Any]] = []
    filter_set = {s.strip() for s in args.parts.split(",") if s.strip()} if args.parts else None
    for stem, rec in sorted(state.get("parts", {}).items()):
        if filter_set and stem not in filter_set:
            continue
        if args.all or rec.get("gate_status") == "DISPATCH_VISION_CRITIC":
            rep = rec.get("last_report", {})
            target_parts.append({
                "part": stem,
                "process": rep.get("process", "fdm"),
                "verdict": rep.get("verdict"),
                "pathology_score": rep.get("pathology_score"),
                "contact_sheet_png": rep.get("contact_sheet_png"),
                "aesthetic_sheet_png": rep.get("aesthetic_sheet_png"),
                "top_findings": [f"{f['severity']} {f['code']}: {f['summary'][:90]}" for f in rep.get("findings", [])[:4]],
            })
    lines = [VISION_RUBRIC_SPEC.strip()]
    steer_blk = _steering_prompt_block(steering)
    if steer_blk:
        lines.extend(["", "## Human Steering Overrides & Taste Directives (Honor Strictly)", steer_blk])
    lines.extend(["", "## Parts to Inspect"])
    if not target_parts:
        lines.append("(None currently awaiting Vision Critic review.)")
    for tp in target_parts:
        lines.append(f"\n### `{tp['part']}` (process={tp['process']}, math_verdict={tp['verdict']}, score={tp['pathology_score']})")
        if tp.get("contact_sheet_png"):
            lines.append(f"- Pathology Macro Sheet: `{tp['contact_sheet_png']}`")
        if tp.get("aesthetic_sheet_png"):
            lines.append(f"- Ortho Silhouette Sheet: `{tp['aesthetic_sheet_png']}`")
        for tf in tp["top_findings"]:
            lines.append(f"  - Note: {tf}")
    prompt_txt = "\n".join(lines) + "\n"
    if args.save:
        Path(args.save).write_text(prompt_txt, encoding="utf-8")
        print(f"Saved Vision Critic prompt ({len(target_parts)} parts) -> {args.save}")
    else:
        print(prompt_txt)
    return 0


def cmd_record_vision(args: argparse.Namespace) -> int:
    state_path = args.out_dir / "qa_state.json"
    state = _load_state(state_path)
    steering = _load_steering(args.out_dir)
    frozen_set = set(steering.get("freeze_parts") or [])
    if not args.verdicts_json and not args.json:
        print("ERROR: record-vision requires either --verdicts-json FILE or --json JSON_STR", file=sys.stderr, flush=True)
        return 1
    raw = Path(args.verdicts_json).read_text(encoding="utf-8") if args.verdicts_json else args.json
    verdicts = json.loads(raw)
    if isinstance(verdicts, dict):
        verdicts = [verdicts]

    valid_verdicts = {"APPROVE", "APPROVED", "REVISE_GEOMETRY", "REVISE_AESTHETICS", "REJECT", "FAIL"}
    updated = 0
    for v in verdicts:
        stem = str(v["part"]).replace(".sc", "").strip()
        rec = state["parts"].get(stem)
        if not rec:
            print(f"  [WARN] Part '{stem}' not in qa_state.json — skipped.", flush=True)
            continue
        verdict_u = str(v.get("verdict", "REVISE_AESTHETICS")).strip().upper()
        if verdict_u not in valid_verdicts:
            print(f"ERROR: Invalid Vision verdict '{verdict_u}' for '{stem}' (expected one of {sorted(valid_verdicts)})", file=sys.stderr, flush=True)
            return 1
        if verdict_u == "APPROVED":
            verdict_u = "APPROVE"
        rec["vision_review"] = {
            "sc_sha256": rec["sc_sha256"],
            "reviewed_utc": _utc_now(),
            "verdict": verdict_u,
            "summary": str(v.get("summary", "")),
            "defects": v.get("defects", []),
        }
        rec["gate_status"] = _compute_part_status(rec, args.max_retries, frozen_set=frozen_set)
        updated += 1
        print(f"  [VISION] {stem:28s} -> {verdict_u:18s} | gate={rec['gate_status']}", flush=True)

    _save_state(state_path, state)
    _write_loop_report(args.out_dir, state, sorted(state["parts"].keys()), args.max_retries)
    print(f"Recorded {updated} Vision Critic verdict(s) into {state_path}", flush=True)

    statuses = [rec.get("gate_status") for rec in state["parts"].values()]
    if any(s == "ESCALATE_TO_HUMAN" for s in statuses):
        return 3
    if any(s in ("RETRY_FIX", "DISPATCH_VISION_CRITIC") for s in statuses):
        return 2
    return 0


def _write_loop_report(out_dir: Path, state: Dict[str, Any], stems: Sequence[str], max_retries: int) -> Path:
    lines = [
        "# Unsupervised CAD QA + Vision-Critic Gate Report",
        "",
        f"Updated: `{state.get('updated_utc')}` · Max retries/part: `{max_retries}`",
        "",
        "| Part | Gate Status | Attempts | Score History | MinWall | FP Filtered | Vision Verdict | Regressions |",
        "|---|---|---:|---|---:|---:|---|---|",
    ]
    for stem in stems:
        rec = state["parts"].get(stem)
        if not rec:
            continue
        rep = rec.get("last_report", {})
        m = rep.get("metrics", {})
        hist = " → ".join(str(x) for x in rec.get("score_history", []))
        fp_n = len(rep.get("suppressed_false_positives", []))
        vis = rec.get("vision_review")
        if vis and vis.get("sc_sha256") == rec.get("sc_sha256"):
            v_str = f"**{vis['verdict']}**"
        elif vis:
            v_str = f"STALE ({vis['verdict']})"
        else:
            v_str = "PENDING"
        regs = "; ".join(rec.get("last_regressions", [])) or "None"
        lines.append(
            f"| `{stem}` | **{rec.get('gate_status')}** | {rec.get('attempt_count',0)}/{max_retries} | "
            f"`{hist}` | {m.get('min_wall_mm',0):.2f} mm | {fp_n} | {v_str} | {regs} |"
        )
    p = out_dir / "qa_loop_report.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def cmd_report(args: argparse.Namespace) -> int:
    state = _load_state(args.out_dir / "qa_state.json")
    p = _write_loop_report(args.out_dir, state, sorted(state.get("parts", {}).keys()), args.max_retries)
    print(p.read_text(encoding="utf-8"))
    return 0


def cmd_steer(args: argparse.Namespace) -> int:
    """Apply live human steering overrides (freeze/unfreeze parts, resolve decisions, add taste notes)."""
    steering = _load_steering(args.out_dir)
    frozen = set(steering.get("freeze_parts") or [])
    if args.freeze:
        for s in [x.strip() for x in args.freeze.split(",") if x.strip()]:
            frozen.add(s.replace(".sc", ""))
    if args.unfreeze:
        for s in [x.strip() for x in args.unfreeze.split(",") if x.strip()]:
            frozen.discard(s.replace(".sc", ""))
    steering["freeze_parts"] = sorted(frozen)

    if args.clear_notes:
        steering["taste_notes"] = []
    for note in (args.note or []):
        n = note.strip()
        if n and n not in steering["taste_notes"]:
            steering["taste_notes"].append(n)

    for dec_arg in (args.decide or []):
        if "=" not in dec_arg:
            print(f"  [WARN] Ignoring malformed --decide '{dec_arg}' (expected ID=choice)")
            continue
        did, choice = [x.strip() for x in dec_arg.split("=", 1)]
        found = False
        for d in steering["decisions"]:
            if d.get("id") == did:
                d["status"] = "DECIDED_BY_HUMAN"
                d["choice"] = choice
                d["resolved_utc"] = _utc_now()
                found = True
                print(f"  [DECIDE] {did} -> '{choice}' (DECIDED_BY_HUMAN)")
                break
        if not found:
            steering["decisions"].append({
                "id": did,
                "part": "general",
                "question": f"Human directive for {did}",
                "options": [choice],
                "auto_default": choice,
                "rationale": "Direct human steering override",
                "status": "DECIDED_BY_HUMAN",
                "choice": choice,
                "created_utc": _utc_now(),
                "resolved_utc": _utc_now(),
            })
            print(f"  [DECIDE] Added & resolved {did} -> '{choice}' (DECIDED_BY_HUMAN)")

    sp = _save_steering(args.out_dir, steering)

    # Sync qa_state.json gate statuses if state exists
    state_path = args.out_dir / "qa_state.json"
    if state_path.exists():
        state = _load_state(state_path)
        for stem, rec in state.get("parts", {}).items():
            rec["gate_status"] = _compute_part_status(rec, args.max_retries, frozen_set=frozen)
        _save_state(state_path, state)
        _write_loop_report(args.out_dir, state, sorted(state.get("parts", {}).keys()), args.max_retries)

    print(
        f"Saved steering overrides -> {sp} | frozen={steering['freeze_parts']} | "
        f"notes={len(steering['taste_notes'])} | decisions={len(steering['decisions'])}",
        flush=True,
    )
    return 0


def cmd_decisions(args: argparse.Namespace) -> int:
    """Manage architectural trade-off decisions with safe non-blocking auto_default fallback."""
    steering = _load_steering(args.out_dir)
    if args.add:
        if not (args.id and args.question and args.auto_default):
            print("ERROR: --add requires --id, --question, and --auto-default", file=sys.stderr)
            return 1
        opts = [x.strip() for x in (args.options or args.auto_default).split(",") if x.strip()]
        if args.auto_default not in opts:
            opts.insert(0, args.auto_default)
        # Update existing PENDING decision or append new
        updated = False
        for d in steering["decisions"]:
            if d.get("id") == args.id:
                if d.get("status") == "DECIDED_BY_HUMAN":
                    print(f"  [KEEP] {args.id} already DECIDED_BY_HUMAN = '{d.get('choice')}' (not overwritten)")
                    updated = True
                    break
                d.update({
                    "part": args.part or d.get("part", "general"),
                    "question": args.question,
                    "options": opts,
                    "auto_default": args.auto_default,
                    "rationale": args.rationale or d.get("rationale", ""),
                    "status": "PENDING",
                })
                updated = True
                break
        if not updated:
            steering["decisions"].append({
                "id": args.id,
                "part": args.part or "general",
                "question": args.question,
                "options": opts,
                "auto_default": args.auto_default,
                "rationale": args.rationale or "",
                "status": "PENDING",
                "choice": None,
                "created_utc": _utc_now(),
                "resolved_utc": None,
            })
        _save_steering(args.out_dir, steering)
        print(f"  [DECISION ADDED] {args.id} ({args.part or 'general'}): auto_default='{args.auto_default}' | options={opts}")

    if args.apply_defaults:
        applied = 0
        for d in steering["decisions"]:
            if d.get("status") == "PENDING":
                d["status"] = "AUTO_DEFAULTED"
                d["choice"] = d["auto_default"]
                d["resolved_utc"] = _utc_now()
                applied += 1
                print(f"  [AUTO-DEFAULT] {d['id']} -> '{d['choice']}' (grace window elapsed — reversible anytime)")
        _save_steering(args.out_dir, steering)
        print(f"Applied {applied} pending auto-default(s).")

    if args.list or (not args.add and not args.apply_defaults):
        print(json.dumps(steering["decisions"], indent=2))
    return 0


def cmd_checkpoint(args: argparse.Namespace) -> int:
    """Publish a non-blocking visual check-in artifact (`live_checkpoint.md`) with staged PNGs & auto-defaults."""
    state = _load_state(args.out_dir / "qa_state.json")
    steering = _load_steering(args.out_dir)
    art_dir: Path = args.artifact_dir or args.out_dir
    rnd_tag = f"round_{args.round}"
    media_dir = art_dir / "checkpoints" / rnd_tag
    media_dir.mkdir(parents=True, exist_ok=True)

    parts_map = state.get("parts", {})
    stems = [s.strip() for s in args.parts.split(",") if s.strip()] if args.parts else sorted(parts_map.keys())
    counts: Dict[str, int] = {}
    for s in stems:
        st = (parts_map.get(s) or {}).get("gate_status", "UNKNOWN")
        counts[st] = counts.get(st, 0) + 1

    def _stage_img(src_str: Optional[str], dst_name: Optional[str] = None) -> Optional[Path]:
        if not src_str:
            return None
        src = Path(src_str)
        if not src.exists():
            return None
        dst = media_dir / (dst_name or src.name)
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        return dst

    decs = steering.get("decisions") or []
    pending = [d for d in decs if d.get("status") == "PENDING"]
    resolved = [d for d in decs if d.get("status") != "PENDING"]
    effective_grace = args.grace_seconds if pending else 0
    banner_txt = (
        f"> **Non-Blocking Decision Check-In ({_utc_now()}):** `{len(pending)}` open engineering trade-off(s) below — reply in chat within **`{effective_grace}s`** to steer, **or do nothing** and the loop will auto-apply safe defaults and continue!"
        if pending
        else f"> **Live Visual Progress Check-In ({_utc_now()}):** No blocking decisions — **continuing immediately (`0s` wait)** while keeping you looped in with fresh renders right here (no need to reload SolidCraft!). Reply anytime in chat to steer the next round."
    )

    lines = [
        f"# Unsupervised CAD Check-In — Round {args.round}",
        "",
        banner_txt,
        "",
        f"**Status Summary:** "
        + " · ".join(f"`{k}: {v}`" for k, v in sorted(counts.items()))
        + f" · Tracked parts: `{len(stems)}`",
        "",
    ]

    # 1. Open & Auto-Defaulted Engineering Decisions
    if pending:
        lines.extend([
            "## Open Engineering Decisions (Auto-Default Applied If No Reply)",
            "",
            "| ID | Part | Decision Question | Options | Auto-Default (If AFK) | Rationale |",
            "|---|---|---|---|---|---|",
        ])
        for d in pending:
            opts = ", ".join(f"`{o}`" for o in (d.get("options") or []))
            lines.append(
                f"| `{d['id']}` | `{d.get('part','general')}` | {d.get('question','')} | "
                f"{opts} | **`{d.get('auto_default','')}`** | {d.get('rationale','')} |"
            )
        lines.append("")

    # 2. Trajectory & Score Table
    lines.extend([
        "## Part Quality Trajectory",
        "",
        "| Part | Gate Status | Attempts | Score History | MinWall | Vision Verdict |",
        "|---|---|---:|---|---:|---|",
    ])
    for stem in stems:
        rec = parts_map.get(stem)
        if not rec:
            continue
        rep = rec.get("last_report", {})
        m = rep.get("metrics", {})
        hist = " -> ".join(str(x) for x in rec.get("score_history", []))
        vis = rec.get("vision_review")
        v_str = f"**{vis['verdict']}**" if (vis and vis.get("sc_sha256") == rec.get("sc_sha256")) else "PENDING"
        lines.append(
            f"| `{stem}` | **{rec.get('gate_status')}** | {rec.get('attempt_count',0)} | "
            f"`{hist}` | {m.get('min_wall_mm',0):.2f} mm | {v_str} |"
        )
    lines.append("")

    # 3. Staged Hero / Assembly Renders (if provided)
    hero_paths = [x.strip() for x in (args.hero_images or "").split(",") if x.strip()]
    staged_heroes = []
    for hp in hero_paths:
        dst = _stage_img(hp)
        if dst:
            staged_heroes.append(dst)
    if staged_heroes:
        lines.extend(["## Assembly & Milestone Visuals", ""])
        for dst in staged_heroes:
            posix = dst.resolve().as_posix()
            lines.append(f"![{dst.stem}]({posix})")
            lines.append("")

    # 4. Staged Part Contact & Silhouette Sheets (up to 6 prioritized: RETRY/VISION/ESCALATE first, then latest)
    prio = {"ESCALATE_TO_HUMAN": 0, "RETRY_FIX": 1, "DISPATCH_VISION_CRITIC": 2, "APPROVED": 3, "FROZEN_BY_HUMAN": 4}
    ordered = sorted(
        [parts_map[s] for s in stems if s in parts_map],
        key=lambda r: (prio.get(r.get("gate_status", ""), 9), -int(r.get("last_report", {}).get("pathology_score", 0))),
    )[: args.max_images]

    lines.extend(["## Studio-Clay Visual Inspection Gallery", ""])
    for rec in ordered:
        stem = rec["part"]
        rep = rec.get("last_report", {})
        dst_macro = _stage_img(rep.get("contact_sheet_png"))
        dst_ortho = _stage_img(rep.get("aesthetic_sheet_png"))
        lines.append(f"### `{stem}` — `{rec.get('gate_status')}` (score `{rep.get('pathology_score', 0)}`, min_wall `{rep.get('metrics', {}).get('min_wall_mm', 0):.2f} mm`)")
        if dst_macro:
            p_abs = dst_macro.resolve().as_posix()
            lines.append(f"![{stem} pathology macros]({p_abs})")
        if dst_ortho:
            p_abs = dst_ortho.resolve().as_posix()
            lines.append(f"![{stem} ortho silhouette]({p_abs})")
        lines.append("")

    # 5. Active Steering / Reversible Auto-Defaults
    if steering.get("freeze_parts") or steering.get("taste_notes") or resolved:
        lines.extend(["## Active Steering & Prior Decisions", ""])
        if steering.get("freeze_parts"):
            lines.append(f"- **Frozen parts:** {', '.join(f'`{p}`' for p in steering['freeze_parts'])}")
        for n in steering.get("taste_notes", []):
            lines.append(f"- **Taste directive:** {n}")
        for d in resolved:
            lines.append(f"- `{d['id']}` (`{d.get('part','general')}`): **`{d.get('choice')}`** ({d.get('status')}) — {d.get('question')}")
        lines.append("")

    lines.extend([
        "## How to Intervene (Optional)",
        "- **Reply in chat** with natural instructions (e.g., *\"freeze `01_bed_cam_mount`, pick `warren_web` on `DEC-01`, make the nozzle tips thinner\"*) — the loop immediately interrupts the grace timer and applies your steering on the next round.",
        "- **Or ignore / stay AFK** — after the grace window, pending decisions auto-select their safe `auto_default` and the loop continues autonomously until all parts converge!",
    ])

    md_text = "\n".join(lines) + "\n"
    out_cp = args.out_dir / "live_checkpoint.md"
    out_cp.write_text(md_text, encoding="utf-8")
    art_cp = art_dir / "live_checkpoint.md"
    if art_cp.resolve() != out_cp.resolve():
        art_cp.write_text(md_text, encoding="utf-8")

    print(
        f"[CHECKPOINT R{args.round}] Staged {len(ordered)} part sheets + {len(staged_heroes)} hero image(s) -> {art_cp}\n"
        f"  Counts: {counts} | Pending Decisions: {len(pending)} | Recommended Wait: {effective_grace}s",
        flush=True,
    )
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Stateful Unsupervised CAD QA + Vision-Critic + Bounded-Retry Gate")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Incrementally check changed/selected CAD parts and update retry ledger")
    p_chk.add_argument("--project", type=Path, required=True)
    p_chk.add_argument("--out-dir", type=Path, required=True)
    p_chk.add_argument("--parts", type=str, default=None)
    p_chk.add_argument("--include-prefixes", type=str, default="01_,02_")
    p_chk.add_argument("--max-retries", type=int, default=3)
    p_chk.add_argument("--force", action="store_true")
    p_chk.add_argument("--no-render", action="store_true")
    p_chk.add_argument("--aesthetic-sheet", action="store_true")
    p_chk.add_argument("--waive-flat-ceilings", action="store_true")
    p_chk.add_argument("--no-dfm", action="store_true")
    p_chk.set_defaults(func=cmd_check)

    p_vp = sub.add_parser("vision-prompt", help="Emit calibrated Multimodal Vision Critic prompt for awaiting parts")
    p_vp.add_argument("--out-dir", type=Path, required=True)
    p_vp.add_argument("--parts", type=str, default=None)
    p_vp.add_argument("--all", action="store_true")
    p_vp.add_argument("--save", type=str, default=None)
    p_vp.set_defaults(func=cmd_vision_prompt)

    p_rv = sub.add_parser("record-vision", help="Record hash-pinned Vision Critic JSON verdicts")
    p_rv.add_argument("--out-dir", type=Path, required=True)
    p_rv.add_argument("--verdicts-json", type=str, default=None)
    p_rv.add_argument("--json", type=str, default=None)
    p_rv.add_argument("--max-retries", type=int, default=3)
    p_rv.set_defaults(func=cmd_record_vision)

    p_rep = sub.add_parser("report", help="Print & write Markdown trajectory report")
    p_rep.add_argument("--out-dir", type=Path, required=True)
    p_rep.add_argument("--max-retries", type=int, default=3)
    p_rep.set_defaults(func=cmd_report)

    p_st = sub.add_parser("steer", help="Record human steering overrides (freeze parts, decide trade-offs, add taste notes)")
    p_st.add_argument("--out-dir", type=Path, required=True)
    p_st.add_argument("--freeze", type=str, default=None, help="Comma-separated part stems to freeze")
    p_st.add_argument("--unfreeze", type=str, default=None, help="Comma-separated part stems to unfreeze")
    p_st.add_argument("--decide", action="append", help="Resolve decision as ID=choice (repeatable)")
    p_st.add_argument("--note", action="append", help="Add persistent engineering/aesthetic taste note (repeatable)")
    p_st.add_argument("--clear-notes", action="store_true")
    p_st.add_argument("--max-retries", type=int, default=3)
    p_st.set_defaults(func=cmd_steer)

    p_dec = sub.add_parser("decisions", help="Register trade-off decisions with auto_default, list, or auto-apply after grace window")
    p_dec.add_argument("--out-dir", type=Path, required=True)
    p_dec.add_argument("--add", action="store_true")
    p_dec.add_argument("--id", type=str, default=None)
    p_dec.add_argument("--part", type=str, default="general")
    p_dec.add_argument("--question", type=str, default=None)
    p_dec.add_argument("--options", type=str, default=None)
    p_dec.add_argument("--auto-default", type=str, default=None)
    p_dec.add_argument("--rationale", type=str, default="")
    p_dec.add_argument("--apply-defaults", action="store_true")
    p_dec.add_argument("--list", action="store_true")
    p_dec.set_defaults(func=cmd_decisions)

    p_cp = sub.add_parser("checkpoint", help="Stage milestone screenshots & render non-blocking live_checkpoint.md")
    p_cp.add_argument("--out-dir", type=Path, required=True)
    p_cp.add_argument("--artifact-dir", type=Path, default=None)
    p_cp.add_argument("--round", type=int, default=1)
    p_cp.add_argument("--grace-seconds", type=int, default=60, help="Wait window when open decisions exist (0s automatically for routine visual progress updates)")
    p_cp.add_argument("--parts", type=str, default=None)
    p_cp.add_argument("--hero-images", type=str, default=None)
    p_cp.add_argument("--max-images", type=int, default=6)
    p_cp.set_defaults(func=cmd_checkpoint)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
