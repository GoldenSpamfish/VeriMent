"""Default Gate-1 Independent Adversarial Design Critic Gate (`sys.independent_adversarial_critic`).

Enforces a fresh, read-only independent critic review BEFORE Gate-1 hardware spend.
Deterministic scripts alone can pass while missing real physical defects (e.g., silent
fail-open test harnesses, thermal clearances like a plastic duct sitting beside a 300 °C
hotend, missing real mechanical internals like gearless mounts or thrustless leadscrews,
understated FEA moving mass, or skewed CFD meshes).

Ingests `reports/adversarial_critic_ledger.json` (or `project.critic_ledger` in `system.yaml`)
and enforces:
  1. Independent read-only review provenance (`reviewer_mode == "independent_read_only_subagent"`).
  2. Non-vacuous audit scope (empty `findings: []` requires non-empty `reviewed_files` / `checks_performed` / `audit_scope`).
  3. Freshness against `system.yaml`, CAD `.sc`/STEP/STL/builder scripts, `interfaces.yaml`,
     `retention_config.json`, and multi-board KiCad `.kicad_sch`/`.kicad_pcb` sources.
  4. Structured evidence on every finding (`id`, `severity`, `file`, `location`, `evidence`, `status`)
     plus explicit human approval proof (`waiver_reason` + `waived_by` + timestamp/lockfile proof)
     before accepting `WAIVED_BY_HUMAN` on `CRITICAL` findings, and verification evidence for `RESOLVED`.
  5. ZERO open `CRITICAL` findings required for Gate-1 GO (`FAIL` if any `CRITICAL` is `OPEN` or stale!).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

VALID_SEVERITIES = {"CRITICAL", "MAJOR", "MINOR"}
CLOSED_STATUSES = {"RESOLVED", "WAIVED_BY_HUMAN"}
VALID_STATUSES = CLOSED_STATUSES | {"OPEN"}
_NON_HUMAN_APPROVERS = {"", "agent", "ai", "llm", "subagent", "bot", "assistant", "self", "auto", "system"}


def classify_finding(finding: Dict[str, Any]) -> tuple[str, bool]:
    """Return `(severity, is_open)`. Any status other than resolved or human-waived is still open."""
    sev = str(finding.get("severity") or "MAJOR").strip().upper()
    status = str(finding.get("status") or "OPEN").strip().upper()
    return (sev if sev in VALID_SEVERITIES else "MAJOR"), status not in CLOSED_STATUSES


def _read_requirements_lock_sha(design: DesignIR) -> Optional[str]:
    """Return SHA-256 digest stored in `requirements.lock.json`, if present and valid."""
    for cand in (
        design.manifest_path.parent / "requirements.lock.json",
        design.project_root / "requirements.lock.json",
    ):
        if cand.exists():
            try:
                ldata = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(ldata, dict):
                    sha = ldata.get("snapshot_sha256") or ldata.get("sha256") or ldata.get("digest")
                    if sha:
                        return str(sha).strip().lower()
            except Exception:
                return None
    return None


def _validate_finding_closure(
    finding: Dict[str, Any],
    sev: str,
    lock_sha: Optional[str],
) -> Tuple[bool, Optional[str]]:
    """Verify closure proof for `RESOLVED` and `WAIVED_BY_HUMAN` findings.

    Returns `(closure_valid, failure_reason)`.
    """
    status = str(finding.get("status") or "OPEN").strip().upper()
    if status == "RESOLVED":
        res_ev = str(
            finding.get("resolution_evidence")
            or finding.get("verification_evidence")
            or finding.get("reverified_evidence")
            or ""
        ).strip()
        fpath = str(finding.get("file", "")).strip()
        ev = str(finding.get("evidence", "")).strip()
        if not res_ev and not (fpath and ev):
            return False, (
                "status='RESOLVED' lacks verification proof — supply `resolution_evidence` "
                "(or non-empty `file` + `evidence` confirming the fix was re-verified)."
            )
        return True, None

    if status == "WAIVED_BY_HUMAN":
        reason = str(
            finding.get("waiver_reason")
            or finding.get("waiver_rationale")
            or finding.get("rationale")
            or ""
        ).strip()
        approver = str(
            finding.get("waived_by")
            or finding.get("approved_by")
            or finding.get("human_approver")
            or ""
        ).strip()
        waived_at = str(finding.get("waived_at") or finding.get("approved_at") or "").strip()
        supplied_sha = str(
            finding.get("requirements_lock_sha256")
            or finding.get("lockfile_sha256")
            or finding.get("lock_sha256")
            or ""
        ).strip().lower()

        if len(reason) < 8:
            return False, "status='WAIVED_BY_HUMAN' requires an explicit `waiver_reason` / `waiver_rationale` (>= 8 chars)."
        if approver.lower() in _NON_HUMAN_APPROVERS:
            return False, (
                f"status='WAIVED_BY_HUMAN' requires a named human approver in `waived_by` "
                f"(got {approver!r}). Agents cannot waive defects!"
            )
        if sev == "CRITICAL":
            if not waived_at and not supplied_sha:
                return False, (
                    "CRITICAL `WAIVED_BY_HUMAN` requires either `waived_at` approval timestamp "
                    "or `requirements_lock_sha256` lockfile proof."
                )
            if supplied_sha:
                is_valid_hex = (
                    12 <= len(supplied_sha) <= 64
                    and all(ch in "0123456789abcdef" for ch in supplied_sha)
                )
                if not is_valid_hex:
                    return False, (
                        f"CRITICAL waiver `requirements_lock_sha256` ({supplied_sha!r}) must be a valid "
                        "hex SHA-256 prefix of at least 12 characters."
                    )
                if lock_sha and not lock_sha.startswith(supplied_sha):
                    return False, (
                        f"CRITICAL waiver `requirements_lock_sha256` ({supplied_sha[:12]}) does NOT match "
                        f"current `requirements.lock.json` ({lock_sha[:12]})."
                    )
        return True, None

    return False, None


def _newest_project_source_mtime(design: DesignIR) -> tuple[float, Optional[Path]]:
    candidates: List[Path] = []
    if design.manifest_path.exists():
        candidates.append(design.manifest_path)

    mech = design.mechanical or {}
    for k in ("assembly_sc", "shared_assembly_sc", "full_assembly_sc", "retention_config", "cavity_config"):
        if k in mech and mech[k]:
            p = design.resolve_path(mech[k])
            if p.exists():
                candidates.append(p)
    for list_k in ("part_files", "stl_files", "step_files"):
        for pf in (mech.get(list_k) or []):
            p = design.resolve_path(pf)
            if p.exists():
                candidates.append(p)

    # CNC & CalculiX geometry inputs
    cnc_cfg = mech.get("cnc") if isinstance(mech.get("cnc"), dict) else {}
    for list_k in ("step_files", "stl_files"):
        for pf in (cnc_cfg.get(list_k) or []):
            p = design.resolve_path(pf)
            if p.exists():
                candidates.append(p)
    ccx_cfg = mech.get("calculix") if isinstance(mech.get("calculix"), dict) else {}
    if ccx_cfg.get("stl_path"):
        p = design.resolve_path(ccx_cfg["stl_path"])
        if p.exists():
            candidates.append(p)

    # Multi-board & single-board KiCad sources (plus sibling .kicad_sch / .kicad_pro / .kicad_dru)
    elec = design.electronics or {}
    elec_entries: List[Dict[str, Any]] = []
    raw_boards = elec.get("boards")
    if isinstance(raw_boards, list) and raw_boards:
        elec_entries.extend(b for b in raw_boards if isinstance(b, dict))
    if elec:
        elec_entries.append(elec)
    seen_eda_dirs: set[Path] = set()
    for e_cfg in elec_entries:
        for k in ("kicad_sch", "kicad_pcb"):
            if k in e_cfg and e_cfg[k]:
                p = design.resolve_path(e_cfg[k])
                if p.exists():
                    candidates.append(p)
                    if p.parent not in seen_eda_dirs:
                        seen_eda_dirs.add(p.parent)
                        for pat in ("*.kicad_sch", "*.kicad_pro", "*.kicad_dru"):
                            candidates.extend(sorted(p.parent.glob(pat)))

    # CAD builder scripts & shared interfaces.yaml
    scripts_dir = design.project_root / "scripts"
    if scripts_dir.exists():
        candidates.extend(sorted(scripts_dir.rglob("build_*.py")))
    for iface_cand in (design.project_root / "interfaces.yaml", design.project_root.parent / "interfaces.yaml"):
        if iface_cand.exists():
            candidates.append(iface_cand)
    ret_default = design.project_root / "retention_config.json"
    if ret_default.exists():
        candidates.append(ret_default)

    # Include recursively linked .sc child parts so child edits always mark critic ledger stale
    try:
        from env_core import check_freshness

        candidates.extend(check_freshness.cad_files(design.project_root).values())
    except Exception:
        pass

    candidates = [p for p in candidates if p.exists() and p.is_file()]
    if not candidates:
        return 0.0, None
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    return newest.stat().st_mtime, newest


def _explicit_critic_ledger_path(design: DesignIR) -> Optional[Path]:
    raw_proj = design.raw.get("project") if isinstance(design.raw.get("project"), dict) else {}
    mech_reps = (design.mechanical or {}).get("reports") or {}
    explicit = raw_proj.get("critic_ledger") or mech_reps.get("adversarial_critic_ledger")
    if explicit:
        return design.resolve_path(explicit)
    return None


def resolve_critic_ledger_path(design: DesignIR) -> Optional[Path]:
    explicit = _explicit_critic_ledger_path(design)
    if explicit is not None:
        return explicit if explicit.exists() else None
    for rel in (
        "reports/adversarial_critic_ledger.json",
        "reports/env_dossier/adversarial_critic_ledger.json",
    ):
        cand = design.project_root / rel
        if cand.exists():
            return cand
    return None


def _fail_card(summary: str, culprits: List[Culprit], ledger_path: Optional[Path] = None) -> List[GradeCard]:
    return [
        GradeCard(
            check_id="sys.independent_adversarial_critic",
            title="Independent Adversarial Hardware Critic Gate (Read-Only Subagent)",
            discipline="assembly",
            tier=Tier.T1_LIVE_GEOM,
            status=Status.FAIL,
            summary=summary,
            solver="env.adversarial_critic_gate",
            margin=-1.0,
            culprits=culprits,
            artifacts=[ArtifactRef("Adversarial Critic Ledger JSON", str(ledger_path), "json")] if ledger_path and ledger_path.exists() else [],
        )
    ]


@REGISTRY.register(
    solver_id="adversarial_critic_gate",
    check_ids=["sys.independent_adversarial_critic"],
    tier=Tier.T1_LIVE_GEOM,
    description="Audits the mandatory read-only Independent Adversarial Hardware Critic ledger (freshness, scope, evidence completeness, and 0 open CRITICAL defects).",
)
def run_adversarial_critic_gate(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    explicit_path = _explicit_critic_ledger_path(design)
    ledger_path = resolve_critic_ledger_path(design)
    if ledger_path is None:
        if explicit_path is not None:
            return _fail_card(
                f"Configured adversarial critic ledger `{explicit_path}` does not exist!",
                [
                    Culprit(
                        entity=f"MissingCriticLedger:{explicit_path.name}",
                        message=f"`project.critic_ledger` points to `{explicit_path}`, which does not exist on disk.",
                        severity=Status.FAIL,
                        suggested_fix="Run the independent read-only adversarial critic subagent to generate the ledger or fix the configured path.",
                    )
                ],
            )
        # Leave UNVERIFIED in coverage evaluation until the independent critic subagent writes its ledger!
        return []

    try:
        doc = json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _fail_card(
            f"Malformed adversarial critic ledger `{ledger_path.name}`: {exc}",
            [Culprit(ledger_path.name, f"JSON parse error: {exc}", Status.FAIL)],
            ledger_path=ledger_path,
        )

    if not isinstance(doc, dict):
        return _fail_card(
            f"Malformed adversarial critic ledger `{ledger_path.name}`: expected JSON object at root, got {type(doc).__name__}.",
            [
                Culprit(
                    entity=ledger_path.name,
                    message=f"Critic ledger JSON root must be an object (`dict`), got `{type(doc).__name__}`.",
                    severity=Status.FAIL,
                    suggested_fix="Write a structured JSON object with `reviewer_mode`, `reviewed_files`, and `findings`.",
                )
            ],
            ledger_path=ledger_path,
        )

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

    # Freshness check vs newest CAD / EDA / builder / interfaces / system.yaml source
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

    raw_findings = doc.get("findings")
    malformed_findings = 0
    if raw_findings is None:
        findings: List[Any] = []
    elif isinstance(raw_findings, list):
        findings = list(raw_findings)
    else:
        malformed_findings += 1
        findings = []
        culprits.append(
            Culprit(
                entity="Critic_Malformed_Findings",
                message=f"Ledger `findings` must be a JSON array, got `{type(raw_findings).__name__}`.",
                severity=Status.FAIL,
                suggested_fix="Format `findings` as a list of structured finding objects.",
            )
        )

    # Reject empty / vacuous ledgers that omit audit scope metadata (`reviewed_files` / `checks_performed` / `audit_scope`)
    reviewed_files = doc.get("reviewed_files") or doc.get("files_inspected")
    checks_performed = doc.get("checks_performed")
    audit_scope = doc.get("audit_scope")
    has_scope = (
        (isinstance(reviewed_files, list) and any(str(x).strip() for x in reviewed_files))
        or (isinstance(checks_performed, list) and any(str(x).strip() for x in checks_performed))
        or (isinstance(audit_scope, str) and bool(audit_scope.strip()))
        or (isinstance(audit_scope, (list, dict)) and bool(audit_scope))
    )
    vacuous_ledger = (len(findings) == 0 and malformed_findings == 0 and not has_scope)
    if vacuous_ledger:
        culprits.append(
            Culprit(
                entity="Critic_Vacuous_Ledger",
                message=(
                    f"Empty critic ledger `{ledger_path.name}` (`findings: []`) declares NO `reviewed_files`, "
                    f"`files_inspected`, `checks_performed`, or `audit_scope` — vacuous pass rejected!"
                ),
                severity=Status.FAIL,
                suggested_fix="Record non-empty `reviewed_files` and `checks_performed` documenting what the independent critic actually inspected.",
            )
        )

    lock_sha = _read_requirements_lock_sha(design)
    open_crit = 0
    open_major = 0
    open_minor = 0
    resolved_cnt = 0
    missing_evidence = 0
    unverified_closures = 0

    for idx, f in enumerate(findings):
        if not isinstance(f, dict):
            malformed_findings += 1
            culprits.append(
                Culprit(
                    entity=f"Critic_Malformed_Finding:{idx}",
                    message=f"Finding entry #{idx + 1} is `{type(f).__name__}` instead of a JSON object — malformed critic ledger!",
                    severity=Status.FAIL,
                    suggested_fix="Ensure every entry in `findings` is a structured object with id, severity, file, evidence, and status.",
                )
            )
            continue

        fid = str(f.get("id", f"F-{idx + 1:02d}"))
        sev, is_open = classify_finding(f)
        summary = str(f.get("summary", f.get("message", ""))).strip()
        fpath = str(f.get("file", "")).strip()
        loc = str(f.get("location", "")).strip()
        ev = str(f.get("evidence", "")).strip()

        if not fpath or not ev:
            missing_evidence += 1

        if not is_open:
            closure_ok, closure_err = _validate_finding_closure(f, sev, lock_sha)
            if not closure_ok:
                unverified_closures += 1
                is_open = True
                culprits.append(
                    Culprit(
                        entity=f"Critic_Unverified_Closure:{fid}",
                        message=f"[{sev}] {fid} cannot be closed: {closure_err}",
                        severity=Status.FAIL if sev == "CRITICAL" else Status.WARN,
                        suggested_fix="Provide verified `resolution_evidence` (for RESOLVED) or human `waiver_reason` + `waived_by` + `waived_at`/`requirements_lock_sha256` (for WAIVED_BY_HUMAN).",
                    )
                )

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
    has_fail = (
        (not independent_ok)
        or stale
        or vacuous_ledger
        or malformed_findings > 0
        or open_crit > 0
        or (strict_major and open_major > 0)
    )
    has_warn = (open_major > 0) or (missing_evidence > 0) or (unverified_closures > 0)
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
                + (" [VACUOUS!]" if vacuous_ledger else "")
                + (" [STALE!]" if stale else "")
                + "."
            ),
            solver="env.adversarial_critic_gate",
            margin=1.0 if not has_fail else -float(max(1, open_crit + malformed_findings + (1 if vacuous_ledger else 0))),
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
                "vacuous": vacuous_ledger,
                "malformed_findings": malformed_findings,
                "unverified_closures": unverified_closures,
                "open_critical": open_crit,
                "open_major": open_major,
                "open_minor": open_minor,
                "resolved": resolved_cnt,
            },
        )
    ]
