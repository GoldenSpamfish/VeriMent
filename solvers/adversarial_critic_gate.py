"""Default Gate-1 Independent Adversarial Design Critic Gate (`sys.independent_adversarial_critic`).

Enforces a fresh, read-only independent critic review BEFORE Gate-1 hardware spend.
Deterministic scripts alone can pass while missing real physical defects (e.g., silent
fail-open test harnesses, thermal clearances like a plastic duct sitting beside a 300 °C
hotend, missing real mechanical internals like gearless mounts or thrustless leadscrews,
understated FEA moving mass, or skewed CFD meshes).

Ingests `reports/adversarial_critic_ledger.json` (or `project.critic_ledger` in `system.yaml`)
and enforces:
  1. Independent read-only review provenance (`reviewer_mode == "independent_read_only_subagent"`).
  2. Freshness against `system.yaml`, CAD `.sc`, and KiCad `.kicad_sch`/`.kicad_pcb` sources.
  3. Structured evidence on every finding (`id`, `severity`, `file`, `location`, `evidence`, `status`).
  4. ZERO open `CRITICAL` findings required for Gate-1 GO (`FAIL` if any `CRITICAL` is `OPEN` or stale!).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

VALID_SEVERITIES = {"CRITICAL", "MAJOR", "MINOR"}
CLOSED_STATUSES = {"RESOLVED", "WAIVED_BY_HUMAN"}
VALID_STATUSES = CLOSED_STATUSES | {"OPEN"}


def classify_finding(finding: Dict[str, Any]) -> tuple[str, bool]:
    """Return `(severity, is_open)`. Any status other than resolved or human-waived is still open."""
    sev = str(finding.get("severity") or "MAJOR").strip().upper()
    status = str(finding.get("status") or "OPEN").strip().upper()
    return (sev if sev in VALID_SEVERITIES else "MAJOR"), status not in CLOSED_STATUSES


def _newest_project_source_mtime(design: DesignIR) -> tuple[float, Optional[Path]]:
    candidates: List[Path] = []
    if design.manifest_path.exists():
        candidates.append(design.manifest_path)
    mech = design.mechanical or {}
    for k in ("assembly_sc", "shared_assembly_sc", "full_assembly_sc"):
        if k in mech:
            p = design.resolve_path(mech[k])
            if p.exists():
                candidates.append(p)
    for pf in mech.get("part_files", []):
        p = design.resolve_path(pf)
        if p.exists():
            candidates.append(p)
    elec = design.electronics or {}
    for k in ("kicad_sch", "kicad_pcb"):
        if k in elec:
            p = design.resolve_path(elec[k])
            if p.exists():
                candidates.append(p)
    if not candidates:
        return 0.0, None
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    return newest.stat().st_mtime, newest


def resolve_critic_ledger_path(design: DesignIR) -> Optional[Path]:
    raw_proj = design.raw.get("project") if isinstance(design.raw.get("project"), dict) else {}
    mech_reps = (design.mechanical or {}).get("reports") or {}
    explicit = raw_proj.get("critic_ledger") or mech_reps.get("adversarial_critic_ledger")
    if explicit:
        p = design.resolve_path(explicit)
        return p if p.exists() else None
    for rel in (
        "reports/adversarial_critic_ledger.json",
        "reports/env_dossier/adversarial_critic_ledger.json",
    ):
        cand = design.project_root / rel
        if cand.exists():
            return cand
    return None


@REGISTRY.register(
    solver_id="adversarial_critic_gate",
    check_ids=["sys.independent_adversarial_critic"],
    tier=Tier.T1_LIVE_GEOM,
    description="Audits the mandatory read-only Independent Adversarial Hardware Critic ledger (freshness, evidence completeness, and 0 open CRITICAL defects).",
)
def run_adversarial_critic_gate(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    ledger_path = resolve_critic_ledger_path(design)
    if ledger_path is None:
        # Leave UNVERIFIED in coverage evaluation until the independent critic subagent writes its ledger!
        return []

    try:
        doc = json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [
            GradeCard(
                check_id="sys.independent_adversarial_critic",
                title="Independent Adversarial Hardware Critic Gate (Read-Only Subagent)",
                discipline="assembly",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.FAIL,
                summary=f"Malformed adversarial critic ledger `{ledger_path.name}`: {exc}",
                solver="env.adversarial_critic_gate",
                margin=-1.0,
                culprits=[Culprit(ledger_path.name, f"JSON parse error: {exc}", Status.FAIL)],
            )
        ]

    culprits: List[Culprit] = []
    reviewer_mode = str(doc.get("reviewer_mode", "")).strip()
    independent_ok = reviewer_mode == "independent_read_only_subagent"
    if not independent_ok:
        culprits.append(
            Culprit(
                entity="Critic_Provenance",
                message=f"Ledger `reviewer_mode={reviewer_mode!r}` is NOT `independent_read_only_subagent` — self-review cannot satisfy the adversarial critic gate!",
                severity=Status.FAIL,
                suggested_fix="Dispatch a fresh, read-only independent critic subagent (see skill `adversarial-hardware-critic`) to author the ledger.",
            )
        )

    # Freshness check vs newest CAD / EDA / system.yaml source
    newest_mt, newest_src = _newest_project_source_mtime(design)
    ledger_mt = ledger_path.stat().st_mtime
    stale = False
    if newest_src is not None and (newest_mt - ledger_mt) > 90.0:
        stale = True
        lag_min = (newest_mt - ledger_mt) / 60.0
        culprits.append(
            Culprit(
                entity=f"StaleCriticLedger:{ledger_path.name}",
                message=f"Adversarial critic ledger `{ledger_path.name}` predates edited `{newest_src.name}` by {lag_min:.1f} min — re-run independent review on current files!",
                severity=Status.FAIL,
                suggested_fix="Re-run the independent read-only adversarial critic subagent after your latest CAD/EDA/spec edits.",
            )
        )

    findings = list(doc.get("findings") or [])
    open_crit = 0
    open_major = 0
    open_minor = 0
    resolved_cnt = 0
    missing_evidence = 0

    for idx, f in enumerate(findings):
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id", f"F-{idx + 1:02d}"))
        sev, is_open = classify_finding(f)
        summary = str(f.get("summary", f.get("message", ""))).strip()
        fpath = str(f.get("file", "")).strip()
        loc = str(f.get("location", "")).strip()
        ev = str(f.get("evidence", "")).strip()

        if not fpath or not ev:
            missing_evidence += 1

        if is_open:
            if sev == "CRITICAL":
                open_crit += 1
                culprits.append(
                    Culprit(
                        entity=f"{fid} ({fpath or 'design'})",
                        message=f"[CRITICAL] {summary} @ {loc or 'unspecified'} | Evidence: {ev or 'MISSING'}",
                        severity=Status.FAIL,
                        suggested_fix=str(f.get("suggested_fix", "Fix root physical/engineering defect and re-verify with the independent critic.")),
                    )
                )
            elif sev == "MAJOR":
                open_major += 1
                culprits.append(
                    Culprit(
                        entity=f"{fid} ({fpath or 'design'})",
                        message=f"[MAJOR] {summary} @ {loc or 'unspecified'} | Evidence: {ev or 'MISSING'}",
                        severity=Status.WARN,
                        suggested_fix=str(f.get("suggested_fix", "Address before Gate-1 hardware spend or record human waiver with rationale.")),
                    )
                )
            else:
                open_minor += 1
        else:
            resolved_cnt += 1

    if missing_evidence > 0:
        culprits.append(
            Culprit(
                entity="Critic_Evidence_Format",
                message=f"{missing_evidence} critic finding(s) omitted required `file` or `evidence` fields.",
                severity=Status.WARN,
                suggested_fix="Include exact file path, line/XYZ coordinates, and quantitative evidence for every finding.",
            )
        )

    strict_major = bool((design.raw.get("project") or {}).get("critic_fail_on_major", False))
    has_fail = (not independent_ok) or stale or open_crit > 0 or (strict_major and open_major > 0)
    has_warn = (open_major > 0) or (missing_evidence > 0)
    status = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    return [
        GradeCard(
            check_id="sys.independent_adversarial_critic",
            title="Independent Adversarial Hardware Critic Gate (Read-Only Subagent)",
            discipline="assembly",
            tier=Tier.T1_LIVE_GEOM,
            status=status,
            summary=(
                f"Independent read-only critic ({len(findings)} total): "
                f"{open_crit} open CRITICAL, {open_major} open MAJOR, {open_minor} open MINOR, {resolved_cnt} resolved"
                + (" [STALE!]" if stale else "")
                + "."
            ),
            solver="env.adversarial_critic_gate",
            margin=1.0 if not has_fail else -float(max(1, open_crit)),
            confidence_note="Fresh independent read-only subagent review required before Gate-1 hardware spend (0 open CRITICAL allowed).",
            metrics=[
                Metric("Open CRITICAL Defects", open_crit, "", "0", 1.0 if open_crit == 0 else -float(open_crit), Status.PASS if open_crit == 0 else Status.FAIL),
                Metric("Open MAJOR Defects", open_major, "", "0", status=Status.PASS if open_major == 0 else (Status.FAIL if strict_major else Status.WARN)),
                Metric("Resolved / Waived", resolved_cnt, ""),
                Metric("Independent Read-Only", "YES" if independent_ok else "NO", "", "YES", status=Status.PASS if independent_ok else Status.FAIL),
                Metric("Ledger Freshness", "FRESH" if not stale else "STALE", "", "FRESH", status=Status.PASS if not stale else Status.FAIL),
            ],
            culprits=culprits,
            artifacts=[ArtifactRef("Adversarial Critic Ledger JSON", str(ledger_path), "json")],
            raw={
                "ledger_path": str(ledger_path),
                "reviewer_mode": reviewer_mode,
                "stale": stale,
                "open_critical": open_crit,
                "open_major": open_major,
                "open_minor": open_minor,
                "resolved": resolved_cnt,
            },
        )
    ]
