"""Anti-Reward-Hacking Integrity, Provenance & Source-of-Truth Cross-Verification Suite.

Prevents accidental or adversarial "reward hacking" across multi-domain hardware projects before
committing real hardware spend:
  1. `sys.requirements_integrity` (Tier 0):
       Enforces hard engineering safety floors AND compares `system.yaml` against human-approved
       `requirements.lock.json` (`env-lock.exe`). Any loosened safety factor, lowered depth,
       inflated plastic HDT, or dropped control mode triggers a Gate-1 FAIL.
  2. `sys.artifact_provenance_and_consistency` (Tier 1):
       - Artifact Freshness / Provenance: rejects stale pre-computed CAD/FEA/DFM/Retention/KiCad
         JSON reports that predate newer `.sc` or `.kicad_sch`/`.kicad_pcb` source edits!
       - Cross-Domain Physics Conservation: checks WTE tube geometry parity (`thermal` <-> `pressure_hull`),
         battery ESR parity (`harness` <-> `fluids`), thermal vs avionics power conservation,
         bus fuse vs propulsion current parity, hydrostatics CG/BG parity, and Tier-2 CFD sync.
       - Direct CAD Ground-Truth Cross-Check: inspects `assembly_sc` bodies directly to verify
         hull dimensions, penetrator count, thruster count/positions, and tolerance part presence.
       - Direct KiCad Schematic Cross-Check: parses placed symbols in `.kicad_sch` to confirm
         declared on-board ICs/regulators/fuses actually exist and flags hidden ERC/DRC waivers.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.backends import probe_backends
from env_core.registry import REGISTRY
from env_core.requirements_lock import evaluate_requirements_integrity
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


# ==============================================================================
# 1. KiCad S-Expression Placed-Component Parser (Zero External Dependencies)
# ==============================================================================

def discover_all_kicad_boards(design: DesignIR) -> List[Tuple[str, Optional[Path], Optional[Path], Optional[Path], Optional[Path]]]:
    """Return `[(board_name, sch_path, pcb_path, erc_report, drc_report)]` for single or multi-board configs."""
    elec = design.electronics or {}
    raw_boards = elec.get("boards")
    entries = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else ([elec] if elec else [])
    out: List[Tuple[str, Optional[Path], Optional[Path], Optional[Path], Optional[Path]]] = []

    for idx, entry in enumerate(entries):
        bname = str(entry.get("pcb_name", elec.get("pcb_name", f"PCB_{idx+1}")))
        sch: Optional[Path] = None
        pcb: Optional[Path] = None
        if "kicad_sch" in entry:
            p = design.resolve_path(entry["kicad_sch"])
            if p.exists():
                sch = p
        if "kicad_pcb" in entry:
            p = design.resolve_path(entry["kicad_pcb"])
            if p.exists():
                pcb = p

        search_dirs: List[Path] = []
        for k in ("erc_report", "drc_report", "schematic_pdf"):
            if k in entry:
                parent = design.resolve_path(entry[k]).parent
                if parent.exists() and parent not in search_dirs:
                    search_dirs.append(parent)
                    if parent.parent.exists() and parent.parent not in search_dirs:
                        search_dirs.append(parent.parent)
        for d in search_dirs:
            if sch is None:
                cands = sorted(d.glob("*.kicad_sch"))
                if cands:
                    sch = cands[0]
            if pcb is None:
                cands = sorted(d.glob("*.kicad_pcb"))
                if cands:
                    pcb = cands[0]

        erc_p = design.resolve_path(entry["erc_report"]) if "erc_report" in entry else None
        drc_p = design.resolve_path(entry["drc_report"]) if "drc_report" in entry else None
        out.append((bname, sch, pcb, erc_p, drc_p))
    return out


def discover_kicad_sources(design: DesignIR) -> Tuple[Optional[Path], Optional[Path]]:
    """Locate `.kicad_sch` and `.kicad_pcb` from explicit `electronics:` paths or report siblings."""
    boards = discover_all_kicad_boards(design)
    if boards:
        return boards[0][1], boards[0][2]
    return None, None


def _find_matching_paren(text: str, start_idx: int) -> int:
    """Return index of matching ')' for '(' at `start_idx`, respecting quoted strings and escapes."""
    if start_idx < 0 or start_idx >= len(text) or text[start_idx] != "(":
        return -1
    depth = 0
    in_str = False
    esc = False
    n = len(text)
    for i in range(start_idx, n):
        ch = text[i]
        if esc:
            esc = False
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def parse_kicad_placed_symbols(sch_path: Path) -> List[Dict[str, str]]:
    """Extract placed component `(Reference, Value, Footprint)` strictly outside `(lib_symbols ...)`."""
    txt = sch_path.read_text(encoding="utf-8", errors="ignore")
    placed: List[Dict[str, str]] = []
    n = len(txt)
    i = 0
    in_str = False
    esc = False
    while i < n:
        ch = txt[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "(":
            if txt.startswith("(lib_symbols", i) and (i + 12 >= n or txt[i + 12] in (" ", "\t", "\r", "\n", ")")):
                end_lib = _find_matching_paren(txt, i)
                if end_lib >= 0:
                    i = end_lib + 1
                    continue
            if txt.startswith("(symbol", i) and (i + 7 < n and txt[i + 7] in (" ", "\t", "\r", "\n")):
                end_sym = _find_matching_paren(txt, i)
                if end_sym >= 0:
                    blk = txt[i : end_sym + 1]
                    m_lib = re.match(r'\(symbol\s+\(lib_id\s+"((?:[^"\\]|\\.)*)"\)', blk)
                    if m_lib:
                        m_ref = re.search(r'\(property\s+"Reference"\s+"((?:[^"\\]|\\.)*)"', blk)
                        m_val = re.search(r'\(property\s+"Value"\s+"((?:[^"\\]|\\.)*)"', blk)
                        m_fp = re.search(r'\(property\s+"Footprint"\s+"((?:[^"\\]|\\.)*)"', blk)
                        ref = m_ref.group(1) if m_ref else ""
                        val = m_val.group(1) if m_val else ""
                        if ref and not ref.startswith("#"):
                            placed.append({
                                "ref": ref,
                                "value": val,
                                "lib_id": m_lib.group(1),
                                "footprint": m_fp.group(1) if m_fp else "",
                            })
                        i = end_sym + 1
                        continue
        i += 1
    return placed


# ==============================================================================
# 2. Cached SolidCraft Assembly Metadata Extractor
# ==============================================================================

def _eval_cad_assembly_cached(asm_sc: Path, out_dir: Path) -> Optional[Dict[str, Any]]:
    """Run `SC.eval_design(asm_sc)` with mtime-keyed JSON caching (fast on repeat runs)."""
    if not asm_sc.exists():
        return None
    if not probe_backends()["solidcraft"].available:
        return None

    st = asm_sc.stat()
    key = hashlib.sha256(f"{asm_sc.resolve()}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:12]
    cache_dir = out_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"cad_eval_{asm_sc.stem}_{key}.json"
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    try:
        from cad_adapters.solidcraft.engine import sc_client as SC

        data = SC.eval_design(asm_sc)
        cache_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data
    except Exception:
        return None


# ==============================================================================
# 3. Tier-0 Gate: Immutable Requirements Integrity & Tamper Check
# ==============================================================================

@REGISTRY.register(
    solver_id="requirements_integrity",
    check_ids=["sys.requirements_integrity"],
    tier=Tier.T0_ANALYTICAL,
    description="Enforces hard domain engineering safety floors and detects loosened requirements vs `requirements.lock.json`.",
)
def run_requirements_integrity(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    status, metrics, culprits, raw = evaluate_requirements_integrity(design)
    lock_st = raw["lock_state"]
    fv = raw["floor_violations"]
    lc = raw["loosened_count"]

    if status == Status.PASS:
        summary = f"All hard safety floors intact (0 violations) and system.yaml matches human-locked requirements.lock.json ({raw['current_sha256'][:12]})."
    elif status == Status.WARN:
        summary = f"0 hard floor violations, but lockfile status is {lock_st} ({len(culprits)} notice(s) — pin via `env-lock.exe`)."
    else:
        summary = f"INTEGRITY BLOCK: {fv} hard safety-floor violation(s), {lc} loosened/tampered locked requirement(s) (lock={lock_st})!"

    return [
        GradeCard(
            check_id="sys.requirements_integrity",
            title="Requirements Lockfile & Hard Safety-Floor Anti-Tamper Gate",
            discipline="software",
            tier=Tier.T0_ANALYTICAL,
            status=status,
            summary=summary,
            solver="env.requirements_lock",
            margin=1.0 if status == Status.PASS else (0.0 if status == Status.WARN else -float(fv + lc)),
            confidence_note="Guards against silent loosening of safety factors, thermal ceilings, HDT, or required control modes.",
            metrics=metrics,
            culprits=culprits,
            raw=raw,
        )
    ]


# ==============================================================================
# 4. Tier-1 Gate: Artifact Provenance, Staleness & CAD/KiCad Cross-Consistency
# ==============================================================================

def _fmt_delta_min(delta_s: float) -> str:
    if abs(delta_s) < 120:
        return f"{delta_s:.0f} s"
    if abs(delta_s) < 7200:
        return f"{delta_s / 60.0:.1f} min"
    return f"{delta_s / 3600.0:.1f} hr"


@REGISTRY.register(
    solver_id="artifact_provenance_audit",
    check_ids=["sys.artifact_provenance_and_consistency"],
    tier=Tier.T1_LIVE_GEOM,
    description="Audits report freshness against CAD/KiCad source timestamps, cross-domain physics conservation, and real CAD/KiCad ground-truth parity.",
)
def run_artifact_provenance_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    mech = design.mechanical or {}
    elec = design.electronics or {}
    th = design.thermal or {}
    fl = design.fluids or {}
    har = design.harness or {}
    sw = design.software or {}
    tol = design.tolerance or {}

    culprits: List[Culprit] = []
    pillar_scores: Dict[str, str] = {
        "CAD Provenance": "PASS",
        "EDA Provenance": "PASS",
        "Physics Parity": "PASS",
        "CAD/KiCad Truth": "PASS",
    }

    def _bump(pillar: str, sev: Status) -> None:
        cur = pillar_scores[pillar]
        if sev == Status.FAIL:
            pillar_scores[pillar] = "FAIL"
        elif sev in (Status.WARN, Status.MARGINAL) and cur != "FAIL":
            pillar_scores[pillar] = "WARN"

    # ------------------------------------------------------------------
    # Pillar A: CAD Report Provenance & Staleness Detection
    # ------------------------------------------------------------------
    cad_sources: List[Path] = []
    asm_sc = design.resolve_path(mech["assembly_sc"]) if "assembly_sc" in mech else None
    if asm_sc and asm_sc.exists():
        cad_sources.append(asm_sc)
    for pf in mech.get("part_files", []):
        p = design.resolve_path(pf)
        if p.exists():
            cad_sources.append(p)

    newest_cad_file: Optional[Path] = None
    newest_cad_mtime = 0.0
    for cs in cad_sources:
        mt = cs.stat().st_mtime
        if mt > newest_cad_mtime:
            newest_cad_mtime = mt
            newest_cad_file = cs

    stale_reports: List[Dict[str, Any]] = []
    checked_reports = 0
    parity_checks = 0
    parity_fails = 0
    truth_checks = 0
    truth_issues = 0
    reports_cfg = mech.get("reports", {})
    # Critical CAD JSON reports that MUST NOT be stale after editing CAD!
    critical_mech_keys = {
        "verification_summary",
        "sketch_audit",
        "mate_check",
        "retention_audit",
        "cavity_audit",
        "dfm_lint",
        "thin_wall_audit",
        "fea_static",
    }
    staleness_grace_s = 90.0  # Allow small batch-script write skew

    for rkey, rrel in reports_cfg.items():
        rp = design.resolve_path(rrel)
        if not rp.exists() or rp.suffix.lower() != ".json":
            continue
        checked_reports += 1
        rep_mtime = rp.stat().st_mtime

        # Smart per-source mtime check: if report embeds its specific source `.sc` path, check THAT file!
        ref_file = newest_cad_file
        ref_mtime = newest_cad_mtime
        try:
            rdata = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(rdata, dict) and rdata.get("sc_file"):
                specific = Path(str(rdata["sc_file"]))
                if specific.exists():
                    ref_file = specific
                    ref_mtime = specific.stat().st_mtime
        except Exception as exc:
            sev = Status.FAIL if rkey in critical_mech_keys else Status.WARN
            _bump("CAD Provenance", sev)
            culprits.append(
                Culprit(
                    entity=f"CorruptReport:{rp.name}",
                    message=f"Failed to parse CAD JSON report `{rp.name}`: {type(exc).__name__}: {exc}",
                    severity=sev,
                )
            )

        if ref_file is not None and (ref_mtime - rep_mtime) > staleness_grace_s:
            lag = ref_mtime - rep_mtime
            sev = Status.FAIL if rkey in critical_mech_keys else Status.WARN
            _bump("CAD Provenance", sev)
            stale_reports.append({"report": rkey, "file": rp.name, "newer_source": ref_file.name, "lag_s": round(lag, 1), "severity": sev.value})
            culprits.append(
                Culprit(
                    entity=f"StaleReport:{rp.name}",
                    message=f"STALE REPORT: `{rp.name}` is older than CAD source `{ref_file.name}` by {_fmt_delta_min(lag)} — ingested PASS/metrics may no longer match current CAD!",
                    severity=sev,
                    suggested_fix=f"Re-run the CAD check (or `env-grade.exe system.yaml --force --live-cad`) after editing `{ref_file.name}`.",
                )
            )

    # Check builder script staleness against built .sc files (catches partial script rebuilds)
    explicit_bmap = mech.get("builder_map") if isinstance(mech.get("builder_map"), dict) else {}
    script_files: List[Path] = []
    if (design.project_root / "scripts").exists():
        script_files = sorted((design.project_root / "scripts").glob("build_*.py"))
    script_texts: Dict[Path, str] = {}
    for sf in script_files:
        try:
            script_texts[sf] = sf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            script_texts[sf] = ""

    for sc_src in cad_sources:
        sc_mt = sc_src.stat().st_mtime
        matched_builder: Optional[Path] = None
        for k_map, v_map in explicit_bmap.items():
            if Path(str(k_map)).name.lower() == sc_src.name.lower() or str(k_map) == str(sc_src.relative_to(design.project_root)).replace("\\", "/"):
                cand_b = design.resolve_path(v_map)
                if cand_b.exists():
                    matched_builder = cand_b
                break
        if matched_builder is None and script_files:
            # Match a build_*.py that cites this exact .sc filename and looks like its owning generator
            stem_toks = [t for t in re.split(r"[^a-z0-9]+", sc_src.stem.lower()) if len(t) >= 2]
            for sf, stxt in script_texts.items():
                if sc_src.name not in stxt:
                    continue
                sf_low = sf.stem.lower()
                is_master_builder = ("master" in sf_low or "assembly" in sf_low) and not (asm_sc and sc_src.resolve() == asm_sc.resolve())
                if is_master_builder:
                    continue
                shares_prefix = len(stem_toks) >= 2 and stem_toks[0] in sf_low and stem_toks[1] in sf_low
                looks_like_output = bool(
                    re.search(rf'(?:OUT|SAVE|TARGET|PART)[^=\n]*=[^\n]*{re.escape(sc_src.name)}|save_file\s*=\s*[^\n]*{re.escape(sc_src.name)}', stxt, re.IGNORECASE)
                )
                if shares_prefix or looks_like_output:
                    matched_builder = sf
                    break
        if matched_builder is not None and matched_builder.exists():
            lag_b = matched_builder.stat().st_mtime - sc_mt
            if lag_b > staleness_grace_s:
                _bump("CAD Provenance", Status.FAIL)
                stale_reports.append({"report": f"cad_builder:{sc_src.name}", "file": sc_src.name, "newer_source": matched_builder.name, "lag_s": round(lag_b, 1), "severity": "FAIL"})
                culprits.append(
                    Culprit(
                        entity=f"StaleCADFromBuilder:{sc_src.name}",
                        message=f"STALE CAD PART: `{sc_src.name}` predates its builder `{matched_builder.name}` by {_fmt_delta_min(lag_b)}!",
                        severity=Status.FAIL,
                        suggested_fix=f"Re-run `{matched_builder.name}` so `{sc_src.name}` reflects current source code.",
                    )
                )

    # Check retention_config.json freshness against retention_audit.json so edits cannot hide behind stale PASS
    ret_cfg_p = design.resolve_path(mech["retention_config"]) if "retention_config" in mech else None
    ret_rep_p = design.resolve_path(reports_cfg["retention_audit"]) if "retention_audit" in reports_cfg else None
    if ret_cfg_p and ret_cfg_p.exists() and ret_rep_p and ret_rep_p.exists():
        lag_rc = ret_cfg_p.stat().st_mtime - ret_rep_p.stat().st_mtime
        if lag_rc > staleness_grace_s:
            _bump("CAD Provenance", Status.FAIL)
            stale_reports.append({"report": "retention_audit", "file": ret_rep_p.name, "newer_source": ret_cfg_p.name, "lag_s": round(lag_rc, 1), "severity": "FAIL"})
            culprits.append(
                Culprit(
                    entity=f"StaleReport:{ret_rep_p.name}",
                    message=f"STALE RETENTION AUDIT: `{ret_rep_p.name}` predates edited `{ret_cfg_p.name}` by {_fmt_delta_min(lag_rc)}!",
                    severity=Status.FAIL,
                    suggested_fix="Re-run retention audit (`env-grade.exe --force --live-cad`) after editing retention_config.json.",
                )
            )

    # ------------------------------------------------------------------
    # Pillar A2: Auto-Discovered Cross-Artifact Freshness, CFD checkMesh,
    #            FEA Mass/Deflection Parity & Shared-Assembly Retention Scope
    # ------------------------------------------------------------------
    proj_root = design.project_root

    # A2.1: Auto-discover manufacturing/sendcutsend/*_dfm_report.json vs sibling .step
    scs_dir = proj_root / "manufacturing" / "sendcutsend"
    if scs_dir.exists():
        step_files = sorted(list(scs_dir.glob("*.step")) + list(scs_dir.glob("*.stp")))
        newest_step_mtime = max((p.stat().st_mtime for p in step_files), default=0.0)
        newest_step_file = max(step_files, key=lambda p: p.stat().st_mtime) if step_files else None
        for rep_p in sorted(scs_dir.glob("*_dfm_report.json")):
            checked_reports += 1
            base_stem = rep_p.name.replace("_dfm_report.json", "")
            sib_step = None
            for ext in (".step", ".stp"):
                cand = scs_dir / f"{base_stem}{ext}"
                if cand.exists():
                    sib_step = cand
                    break
            if sib_step is None:
                # STEP names often add the stock: 02_bracket_dfm_report.json goes with 02_bracket_5052_0080in.step
                named = [p for p in step_files if p.stem.startswith(f"{base_stem}_")]
                sib_step = max(named, key=lambda p: p.stat().st_mtime) if named else None
            ref_step = sib_step or newest_step_file
            if ref_step is not None:
                lag_scs = ref_step.stat().st_mtime - rep_p.stat().st_mtime
                if lag_scs > staleness_grace_s:
                    _bump("CAD Provenance", Status.FAIL)
                    stale_reports.append({"report": f"sendcutsend:{rep_p.name}", "file": rep_p.name, "newer_source": ref_step.name, "lag_s": round(lag_scs, 1), "severity": "FAIL"})
                    culprits.append(
                        Culprit(
                            entity=f"StaleSendCutSend:{rep_p.name}",
                            message=f"STALE SENDCUTSEND DFM REPORT: `{rep_p.name}` predates `{ref_step.name}` by {_fmt_delta_min(lag_scs)}!",
                            severity=Status.FAIL,
                            suggested_fix=f"Re-run `agcad-sheetmetal` on `{ref_step.name}`.",
                        )
                    )
            try:
                sdata = json.loads(rep_p.read_text(encoding="utf-8"))
                scs_pass = sdata.get("pass", sdata.get("overall_status", "PASS") != "FAIL")
                if scs_pass is False or str(sdata.get("status", "")).upper() == "FAIL":
                    _bump("CAD Provenance", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity=f"SendCutSend_DFM_Fail:{rep_p.name}",
                            message=f"SendCutSend DFM report `{rep_p.name}` records FAIL status!",
                            severity=Status.FAIL,
                            suggested_fix="Resolve bend-radius, flange-length, or kerf-spacing violations before ordering.",
                        )
                    )
            except Exception as exc:
                _bump("CAD Provenance", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity=f"CorruptSendCutSend:{rep_p.name}",
                        message=f"Failed to parse SendCutSend DFM report `{rep_p.name}`: {type(exc).__name__}: {exc}",
                        severity=Status.FAIL,
                    )
                )

    # A2.2: Auto-discover cfd/**/cfd_*_summary.json & log.checkMesh (0 failed checks, maxSkewness < 4.0)
    cfd_roots = [d for d in (proj_root / "cfd", proj_root / "reports") if d.exists()]
    seen_cfd_files: set[Path] = set()
    for croot in cfd_roots:
        for csum in sorted(croot.rglob("cfd_*_summary.json")):
            if csum in seen_cfd_files:
                continue
            seen_cfd_files.add(csum)
            checked_reports += 1
            if newest_cad_file is not None and (newest_cad_mtime - csum.stat().st_mtime) > staleness_grace_s:
                lag_c = newest_cad_mtime - csum.stat().st_mtime
                _bump("CAD Provenance", Status.FAIL)
                stale_reports.append({"report": f"cfd:{csum.name}", "file": csum.name, "newer_source": newest_cad_file.name, "lag_s": round(lag_c, 1), "severity": "FAIL"})
                culprits.append(
                    Culprit(
                        entity=f"StaleCFD:{csum.name}",
                        message=f"STALE CFD SUMMARY: `{csum.name}` predates CAD `{newest_cad_file.name}` by {_fmt_delta_min(lag_c)}!",
                        severity=Status.FAIL,
                        suggested_fix="Re-run OpenFOAM CFD on the latest exported CAD geometry.",
                    )
                )
        for cm_log in sorted(croot.rglob("log.checkMesh")):
            if cm_log in seen_cfd_files:
                continue
            seen_cfd_files.add(cm_log)
            checked_reports += 1
            truth_checks += 1
            if newest_cad_file is not None and (newest_cad_mtime - cm_log.stat().st_mtime) > staleness_grace_s:
                lag_m = newest_cad_mtime - cm_log.stat().st_mtime
                _bump("CAD Provenance", Status.WARN)
                stale_reports.append({"report": f"checkMesh:{cm_log.parent.name}", "file": cm_log.name, "newer_source": newest_cad_file.name, "lag_s": round(lag_m, 1), "severity": "WARN"})
            txt_cm = cm_log.read_text(encoding="utf-8", errors="ignore")
            m_fail = re.search(r"Failed\s+(\d+)\s+mesh\s+checks?", txt_cm, flags=re.IGNORECASE)
            if m_fail and int(m_fail.group(1)) > 0:
                truth_issues += 1
                _bump("CAD/KiCad Truth", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity=f"CFD_CheckMesh_Failed:{cm_log.parent.name}",
                        message=f"OpenFOAM `{cm_log.parent.name}/log.checkMesh` reported `Failed {m_fail.group(1)} mesh checks` (must be 0)!",
                        severity=Status.FAIL,
                        suggested_fix="Refine snappyHexMesh surface/layer settings or fix sharp/non-manifold CAD slivers until `checkMesh` reports `Mesh OK`.",
                    )
                )
            m_skew = re.search(r"Max\s+skewness\s*=\s*([0-9.eE+-]+)", txt_cm, flags=re.IGNORECASE)
            if m_skew:
                skew_val = float(m_skew.group(1))
                if skew_val >= 4.0:
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity=f"CFD_CheckMesh_Skewness:{cm_log.parent.name}",
                            message=f"OpenFOAM `{cm_log.parent.name}/log.checkMesh` Max skewness = {skew_val:.2f} (>= 4.0 invalidates RANS pressure/drag solution)!",
                            severity=Status.FAIL,
                            suggested_fix="Improve boundary-layer/cell snap quality in snappyHexMesh until Max skewness < 4.0.",
                        )
                    )

    # A2.3: Auto-discover fea/**/fea_*_summary.json -> freshness, moving-mass parity & locked deflection anti-loosening!
    fea_roots = [d for d in (proj_root / "fea", proj_root / "reports") if d.exists()]
    seen_fea_files: set[Path] = set()
    sys_max_defl = (
        design.requirements.get("max_deflection_mm")
        if design.requirements.get("max_deflection_mm") is not None
        else mech.get("max_deflection_mm")
    )
    ref_moving_mass = (
        mech.get("cad_moving_mass_kg")
        or mech.get("moving_mass_kg")
        or design.requirements.get("moving_mass_kg")
    )
    for froot in fea_roots:
        for fsum in sorted(froot.rglob("fea_*_summary.json")):
            if fsum in seen_fea_files:
                continue
            seen_fea_files.add(fsum)
            checked_reports += 1
            if newest_cad_file is not None and (newest_cad_mtime - fsum.stat().st_mtime) > staleness_grace_s:
                lag_f = newest_cad_mtime - fsum.stat().st_mtime
                _bump("CAD Provenance", Status.FAIL)
                stale_reports.append({"report": f"fea:{fsum.name}", "file": fsum.name, "newer_source": newest_cad_file.name, "lag_s": round(lag_f, 1), "severity": "FAIL"})
                culprits.append(
                    Culprit(
                        entity=f"StaleFEA:{fsum.name}",
                        message=f"STALE FEA SUMMARY: `{fsum.name}` predates CAD `{newest_cad_file.name}` by {_fmt_delta_min(lag_f)}!",
                        severity=Status.FAIL,
                        suggested_fix="Re-run FEA on the current CAD geometry.",
                    )
                )
            try:
                fdata = json.loads(fsum.read_text(encoding="utf-8"))
            except Exception as exc:
                _bump("CAD Provenance", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity=f"CorruptFEA:{fsum.name}",
                        message=f"Failed to parse FEA summary `{fsum.name}`: {type(exc).__name__}: {exc}",
                        severity=Status.FAIL,
                    )
                )
                continue
            if not isinstance(fdata, dict):
                continue

            # Moving mass parity vs CAD / declared mass budget (catches 2x understated FEA inertial/gravity mass!)
            fea_mass = fdata.get("moving_mass_kg", fdata.get("applied_mass_kg"))
            if fea_mass is not None and ref_moving_mass is not None:
                parity_checks += 1
                ratio_m = float(fea_mass) / max(float(ref_moving_mass), 1e-6)
                if ratio_m < 0.75:
                    parity_fails += 1
                    _bump("Physics Parity", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity=f"FEA_Mass_Understated:{fsum.name}",
                            message=(
                                f"FEA MASS PARITY FAIL: `{fsum.name}` applied moving_mass_kg={float(fea_mass):.2f} kg, "
                                f"which is only {100.0*ratio_m:.0f}% of CAD/system moving mass ({float(ref_moving_mass):.2f} kg)!"
                            ),
                            severity=Status.FAIL,
                            suggested_fix="Update FEA gravity/inertial point-mass BCs to match full CAD assembly moving mass.",
                        )
                    )

            # Forbid local deflection-limit loosening vs locked system.yaml max_deflection_mm!
            if sys_max_defl is not None:
                sys_lim = float(sys_max_defl)
                loc_lim = fdata.get("max_deflection_mm", fdata.get("deflection_limit_mm", fdata.get("allowable_deflection_mm")))
                if loc_lim is not None:
                    parity_checks += 1
                    if float(loc_lim) > sys_lim * 1.01:
                        parity_fails += 1
                        _bump("Physics Parity", Status.FAIL)
                        culprits.append(
                            Culprit(
                                entity=f"FEA_Local_Limit_Loosened:{fsum.name}",
                                message=(
                                    f"LOCAL LIMIT LOOSENING: `{fsum.name}` uses deflection limit {float(loc_lim):.3f} mm, "
                                    f"which is LOOSER than locked `system.yaml` limit ({sys_lim:.3f} mm)!"
                                ),
                                severity=Status.FAIL,
                                suggested_fix=f"Enforce the locked system.yaml deflection ceiling ({sys_lim:.3f} mm) inside FEA post-processing.",
                            )
                        )
                peak_d = fdata.get("peak_deflection_mm", fdata.get("max_disp_mm"))
                if peak_d is not None:
                    parity_checks += 1
                    if float(peak_d) > sys_lim:
                        parity_fails += 1
                        _bump("Physics Parity", Status.FAIL)
                        culprits.append(
                            Culprit(
                                entity=f"FEA_Deflection_Exceeds_Spec:{fsum.name}",
                                message=f"`{fsum.name}` peak deflection {float(peak_d):.3f} mm > locked limit {sys_lim:.3f} mm!",
                                severity=Status.FAIL,
                                suggested_fix="Stiffen structural load path or add ribs/gussets until peak deflection <= locked spec.",
                            )
                        )

    # A2.4: Multi-module / shared-assembly retention scope check
    shared_asm_rel = mech.get("shared_assembly_sc") or mech.get("full_assembly_sc")
    if shared_asm_rel and ret_rep_p and ret_rep_p.exists():
        shared_asm = design.resolve_path(shared_asm_rel)
        if shared_asm.exists():
            truth_checks += 1
            try:
                rr = json.loads(ret_rep_p.read_text(encoding="utf-8"))
                audited_sc = str(rr.get("sc_path", rr.get("sc_file", "")))
                if audited_sc and Path(audited_sc).name.lower() != shared_asm.name.lower():
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity="Retention_SingleModule_Only",
                            message=(
                                f"Retention audit (`{ret_rep_p.name}`) only audited `{Path(audited_sc).name}`, "
                                f"NOT the full shared multi-module assembly `{shared_asm.name}` — cross-seam fasteners/interferences unverified!"
                            ),
                            severity=Status.FAIL,
                            suggested_fix=f"Run `agcad-retention` on `{shared_asm.name}` so cross-module interfaces are verified together.",
                        )
                    )
            except Exception as exc:
                truth_issues += 1
                _bump("CAD/KiCad Truth", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity=f"CorruptRetentionReport:{ret_rep_p.name}",
                        message=f"Failed to parse retention report `{ret_rep_p.name}`: {type(exc).__name__}: {exc}",
                        severity=Status.FAIL,
                    )
                )

    # Also check harness wire_lengths_json freshness against assembly_sc
    if "wire_lengths_json" in har and asm_sc and asm_sc.exists():
        wp = design.resolve_path(har["wire_lengths_json"])
        if wp.exists():
            checked_reports += 1
            lag = asm_sc.stat().st_mtime - wp.stat().st_mtime
            if lag > staleness_grace_s:
                _bump("CAD Provenance", Status.WARN)
                stale_reports.append({"report": "wire_lengths_json", "file": wp.name, "newer_source": asm_sc.name, "lag_s": round(lag, 1), "severity": "WARN"})
                culprits.append(
                    Culprit(
                        entity=f"StaleHarness:{wp.name}",
                        message=f"Harness CAD wire lengths (`{wp.name}`) predate `{asm_sc.name}` by {_fmt_delta_min(lag)}.",
                        severity=Status.WARN,
                        suggested_fix="Re-export CAD harness wire lengths if routing or sled positions changed.",
                    )
                )

    # ------------------------------------------------------------------
    # Pillar B: KiCad EDA Provenance & Hidden Waiver Audit (single or multi-board)
    # ------------------------------------------------------------------
    all_boards = discover_all_kicad_boards(design)
    sch_path, pcb_path = (all_boards[0][1], all_boards[0][2]) if all_boards else (None, None)
    excluded_count = 0

    multi_board = len(all_boards) > 1
    from solvers.eda_kicad import _check_ignored_kicad_rules
    for bname, b_sch, b_pcb, b_erc, b_drc in all_boards:
        sfx = f":{bname}" if multi_board else ""
        if b_sch and b_sch.exists() and not (b_erc and b_erc.exists()):
            _bump("EDA Provenance", Status.FAIL)
            culprits.append(
                Culprit(
                    entity=f"MissingERC{sfx}",
                    message=f"Missing KiCad ERC report ({bname}): `{b_sch.name}` exists without an ERC report!",
                    severity=Status.FAIL,
                    suggested_fix="Run `kicad-cli sch erc --format json` (or `env-grade.exe --force`) before grading.",
                )
            )
        if b_pcb and b_pcb.exists() and not (b_drc and b_drc.exists()):
            _bump("EDA Provenance", Status.FAIL)
            culprits.append(
                Culprit(
                    entity=f"MissingDRC{sfx}",
                    message=f"Missing KiCad DRC report ({bname}): `{b_pcb.name}` exists without a DRC report!",
                    severity=Status.FAIL,
                    suggested_fix="Run `kicad-cli pcb drc --format json --schematic-parity` before grading.",
                )
            )
        if b_sch and b_erc and b_erc.exists():
            checked_reports += 1
            lag = b_sch.stat().st_mtime - b_erc.stat().st_mtime
            if lag > staleness_grace_s:
                _bump("EDA Provenance", Status.FAIL)
                stale_reports.append({"report": f"{bname}:erc", "file": b_erc.name, "newer_source": b_sch.name, "lag_s": round(lag, 1), "severity": "FAIL"})
                culprits.append(
                    Culprit(
                        entity=f"StaleERC{sfx}",
                        message=f"STALE ERC ({bname}): `{b_erc.name}` is older than `{b_sch.name}` by {_fmt_delta_min(lag)}!",
                        severity=Status.FAIL,
                        suggested_fix="Re-run `kicad-cli sch erc --format json` (or `env-grade.exe --force`) to verify current schematic.",
                    )
                )
        if b_pcb and b_drc and b_drc.exists():
            checked_reports += 1
            lag = b_pcb.stat().st_mtime - b_drc.stat().st_mtime
            if lag > staleness_grace_s:
                _bump("EDA Provenance", Status.FAIL)
                stale_reports.append({"report": f"{bname}:drc", "file": b_drc.name, "newer_source": b_pcb.name, "lag_s": round(lag, 1), "severity": "FAIL"})
                culprits.append(
                    Culprit(
                        entity=f"StaleDRC{sfx}",
                        message=f"STALE DRC ({bname}): `{b_drc.name}` is older than `{b_pcb.name}` by {_fmt_delta_min(lag)}!",
                        severity=Status.FAIL,
                        suggested_fix="Re-run `kicad-cli pcb drc --schematic-parity --format json` (or `env-grade.exe --force`) to verify current layout.",
                    )
                )
        for rpath, kind in ((b_erc, "ERC"), (b_drc, "DRC")):
            if rpath and rpath.exists():
                try:
                    jd = json.loads(rpath.read_text(encoding="utf-8"))
                    if not isinstance(jd, dict):
                        raise ValueError(f"{kind} JSON root is not an object")
                    bad_ign = _check_ignored_kicad_rules(jd, kind)
                    if bad_ign:
                        _bump("EDA Provenance", Status.FAIL)
                        culprits.append(
                            Culprit(
                                entity=f"Ignored{kind}{sfx}",
                                message=f"Critical KiCad {kind} check(s) suppressed via `ignored_checks` on {bname}: {bad_ign}",
                                severity=Status.FAIL,
                                suggested_fix=f"Re-enable {bad_ign} in `.kicad_pro` and regenerate `{rpath.name}`.",
                            )
                        )
                    ex_list = []
                    if kind == "ERC":
                        for sh in jd.get("sheets", []):
                            ex_list.extend([v for v in sh.get("violations", []) if v.get("excluded") or v.get("severity") == "exclusion"])
                    else:
                        if "unconnected_items" not in jd or "schematic_parity" not in jd:
                            _bump("EDA Provenance", Status.FAIL)
                            culprits.append(
                                Culprit(
                                    entity=f"IncompleteDRC{sfx}",
                                    message=f"DRC report `{rpath.name}` on {bname} is missing `unconnected_items` or `schematic_parity` (must run with `--schematic-parity`)!",
                                    severity=Status.FAIL,
                                    suggested_fix="Re-run `kicad-cli pcb drc --format json --schematic-parity`.",
                                )
                            )
                        elif "schematic_parity" in jd:
                            p_items = jd.get("schematic_parity", [])
                            p_errs = [v for v in p_items if v.get("severity") == "error" and not v.get("excluded")]
                            p_warns = [v for v in p_items if v.get("severity") != "error" and not v.get("excluded")]
                            if p_errs:
                                _bump("EDA Provenance", Status.FAIL)
                                culprits.append(
                                    Culprit(
                                        entity=f"ParityDRC{sfx}",
                                        message=f"DRC report `{rpath.name}` on {bname} has {len(p_errs)} schematic-to-PCB parity ERROR(s)!",
                                        severity=Status.FAIL,
                                        suggested_fix="Sync `.kicad_sch` netlist/fields/BOM flags to `.kicad_pcb` cleanly.",
                                    )
                                )
                            elif p_warns:
                                _bump("EDA Provenance", Status.WARN)
                                culprits.append(
                                    Culprit(
                                        entity=f"ParityDRC_Warn{sfx}",
                                        message=f"DRC report `{rpath.name}` on {bname} has {len(p_warns)} schematic parity warning(s) (non-error).",
                                        severity=Status.WARN,
                                        suggested_fix="Align symbol footprint_filters if zero-warning ERC/DRC parity is required.",
                                    )
                                )
                        ex_list.extend([v for v in jd.get("violations", []) if v.get("excluded") or v.get("severity") == "exclusion"])
                    if ex_list:
                        excluded_count += len(ex_list)
                        _bump("EDA Provenance", Status.WARN)
                        culprits.append(
                            Culprit(
                                entity=f"KiCad_{kind}_Exclusions:{bname}",
                                message=f"Found {len(ex_list)} excluded/waived KiCad {kind} violation(s) on {bname} — verify no real short or clearance error was hidden.",
                                severity=Status.WARN,
                                suggested_fix=f"Inspect excluded violations in `{rpath.name}` before ordering PCBs.",
                            )
                        )
                except Exception as exc:
                    _bump("EDA Provenance", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity=f"Corrupt{kind}{sfx}",
                            message=f"Failed to parse KiCad {kind} report `{rpath.name}` on {bname}: {type(exc).__name__}: {exc}",
                            severity=Status.FAIL,
                        )
                    )

    # ------------------------------------------------------------------
    # Pillar C: Cross-Domain Physics Conservation & Parameter Parity
    # ------------------------------------------------------------------

    # C1. Pressure Hull <-> Thermal WTE Geometry & Material Parity
    ph = fl.get("pressure_hull", {})
    if th and ph:
        parity_checks += 1
        th_id = 2.0 * float(th.get("inner_radius_mm", 0.0))
        th_od = 2.0 * float(th.get("outer_radius_mm", 0.0))
        ph_id = float(ph.get("tube_id_mm", 0.0))
        ph_od = float(ph.get("tube_od_mm", 0.0))
        if abs(th_id - ph_id) > 0.6 or abs(th_od - ph_od) > 0.6:
            parity_fails += 1
            _bump("Physics Parity", Status.FAIL)
            culprits.append(
                Culprit(
                    entity="WTE_Tube_Geometry_Mismatch",
                    message=f"Tube geometry disagrees between `thermal` (ID={th_id:.1f}/OD={th_od:.1f} mm) and `fluids.pressure_hull` (ID={ph_id:.1f}/OD={ph_od:.1f} mm)!",
                    severity=Status.FAIL,
                    suggested_fix="Unify WTE tube ID/OD across `thermal` and `fluids.pressure_hull` in system.yaml.",
                )
            )
        th_len = float(th.get("length_mm", 0.0))
        ph_len = float(ph.get("unsupported_length_mm", 0.0))
        if th_len > 0 and ph_len > 0 and abs(th_len - ph_len) > 25.0:
            parity_fails += 1
            _bump("Physics Parity", Status.WARN)
            culprits.append(
                Culprit(
                    entity="WTE_Length_Mismatch",
                    message=f"Tube length differs between `thermal.length_mm` ({th_len:.0f} mm) and `pressure_hull.unsupported_length_mm` ({ph_len:.0f} mm).",
                    severity=Status.WARN,
                    suggested_fix="Verify unsupported buckling span matches physical WTE tube length.",
                )
            )
        # Material conductivity vs modulus sanity (catches aluminum in one solver, acrylic in the other!)
        k_wall = float(th.get("wall_k_w_mk", 0.2))
        e_wall = float(ph.get("E_MPa", 3100.0))
        if (e_wall > 40000.0 and k_wall < 5.0) or (e_wall < 10000.0 and k_wall > 20.0):
            parity_fails += 1
            _bump("Physics Parity", Status.FAIL)
            culprits.append(
                Culprit(
                    entity="WTE_Material_Contradiction",
                    message=f"Material contradiction: `pressure_hull.E_MPa={e_wall:.0f}` vs `thermal.wall_k_w_mk={k_wall:.2f}` (metal in one domain, polymer in the other!).",
                    severity=Status.FAIL,
                    suggested_fix="Ensure both `thermal` and `fluids.pressure_hull` use the exact same physical WTE tube material.",
                )
            )

    # C2. Battery ESR Parity (`harness` <-> `fluids.battery`)
    batt = fl.get("battery", {})
    if har and batt and "pack_internal_resistance_ohm" in har and "esr_ohm" in batt:
        parity_checks += 1
        esr_h = float(har["pack_internal_resistance_ohm"])
        esr_b = float(batt["esr_ohm"])
        if abs(esr_h - esr_b) / max(esr_h, esr_b, 1e-6) > 0.08:
            parity_fails += 1
            _bump("Physics Parity", Status.FAIL)
            culprits.append(
                Culprit(
                    entity="Battery_ESR_Mismatch",
                    message=f"Pack ESR disagrees: `harness.pack_internal_resistance_ohm={esr_h}` Ω vs `fluids.battery.esr_ohm={esr_b}` Ω!",
                    severity=Status.FAIL,
                    suggested_fix="Use identical pack internal resistance in both `harness` and `fluids.battery`.",
                )
            )

    # C3. Power / Heat-Load Conservation (`thermal.heat_loads` <-> `fluids.battery.avionics_power_w`)
    if th and batt and th.get("heat_loads") and "avionics_power_w" in batt:
        parity_checks += 1
        tot_heat_w = sum(float(h.get("power_w", 0.0)) for h in th["heat_loads"])
        non_esc_heat_w = sum(
            float(h.get("power_w", 0.0))
            for h in th["heat_loads"]
            if "esc" not in str(h.get("name", "")).lower()
        )
        av_w = float(batt["avionics_power_w"])
        if tot_heat_w < av_w * 0.65:
            parity_fails += 1
            _bump("Physics Parity", Status.FAIL)
            culprits.append(
                Culprit(
                    entity="Thermal_Power_Conservation",
                    message=f"CONSERVATION VIOLATION: `thermal.heat_loads` sums to only {tot_heat_w:.1f} W while `fluids.battery.avionics_power_w` draws {av_w:.1f} W (missing heat inside sealed hull!).",
                    severity=Status.FAIL,
                    suggested_fix="Account for all internal avionics & converter dissipation inside `thermal.heat_loads`.",
                )
            )
        elif av_w < non_esc_heat_w * 0.70:
            parity_fails += 1
            _bump("Physics Parity", Status.FAIL)
            culprits.append(
                Culprit(
                    entity="Avionics_Power_Underestimate",
                    message=f"CONSERVATION VIOLATION: `fluids.battery.avionics_power_w` ({av_w:.1f} W) is lower than non-ESC internal heat loads ({non_esc_heat_w:.1f} W)!",
                    severity=Status.FAIL,
                    suggested_fix="Raise `fluids.battery.avionics_power_w` to at least match real avionics power draw.",
                )
            )

    # C4. Bus Fuse / Traction Current Parity (`harness.branches` <-> `fluids.battery.bus_current_limit_a`)
    if har and batt and "bus_current_limit_a" in batt:
        traction_branches = [
            b for b in har.get("branches", [])
            if any(tok in str(b.get("name", "")).lower() for tok in ("traction", "main", "esc", "pack"))
            and float(b.get("peak_a", 0.0)) >= 20.0
        ]
        if traction_branches:
            parity_checks += 1
            tb = max(traction_branches, key=lambda b: float(b.get("peak_a", 0.0)))
            fuse_a = float(tb.get("upstream_fuse_a", 999.0))
            peak_h = float(tb.get("peak_a", 0.0))
            bus_cap = float(batt["bus_current_limit_a"])
            if bus_cap > fuse_a * 1.02:
                parity_fails += 1
                _bump("Physics Parity", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity="Bus_Limit_Exceeds_Fuse",
                        message=f"`fluids.battery.bus_current_limit_a` ({bus_cap:.0f} A) exceeds main harness fuse `{tb['name']}` ({fuse_a:.0f} A)!",
                        severity=Status.FAIL,
                        suggested_fix=f"Cap `bus_current_limit_a <= {fuse_a * 0.95:.0f}` A or upgrade wire gauge + fuse.",
                    )
                )
            elif peak_h < bus_cap * 0.75:
                parity_fails += 1
                _bump("Physics Parity", Status.WARN)
                culprits.append(
                    Culprit(
                        entity="Harness_Peak_vs_Propulsion_Cap",
                        message=f"Main harness branch `{tb['name']}` was checked at `peak_a={peak_h:.0f} A` while propulsion allows `bus_current_limit_a={bus_cap:.0f} A`.",
                        severity=Status.WARN,
                        suggested_fix=f"Set harness branch `peak_a >= {bus_cap:.0f}` A so worst-case voltage drop & wire heating are verified at full bus limit.",
                    )
                )

    # C5. Tier-2 OpenFOAM Drag Sync Check (if an OpenFOAM report exists in project dossier!)
    dims = fl.get("hull_dims_m", {})
    if dims and "cd_surge" in dims and "frontal_area_m2" in dims:
        cfd_cands = [out_dir / "openfoam_drag_report.json"]
        if (out_dir / "tier2_early_tests").exists():
            cfd_cands.extend(sorted((out_dir / "tier2_early_tests").rglob("openfoam_drag_report.json")))
        cfd_file = next((p for p in cfd_cands if p.exists()), None)
        if cfd_file:
            parity_checks += 1
            try:
                cfd_d = json.loads(cfd_file.read_text(encoding="utf-8"))
                cda_cfd = float(cfd_d.get("cda_m2", 0.0))
                cda_ana = float(dims["cd_surge"]) * float(dims["frontal_area_m2"])
                if cda_cfd > 0 and cda_ana > 0 and (cda_cfd / cda_ana) > 1.25:
                    _bump("Physics Parity", Status.WARN)
                    culprits.append(
                        Culprit(
                            entity="Analytical_vs_CFD_Drag_Drift",
                            message=(
                                f"UNSYNCED CFD DRAG: Tier-2 OpenFOAM measured Cd·A = {cda_cfd*1e4:.1f} cm² "
                                f"(A={cfd_d.get('frontal_area_stl_m2', 0)*1e4:.1f} cm², Cd={cfd_d.get('cd_stl', 0):.3f}) — "
                                f"{cda_cfd/cda_ana:.2f}x higher than `system.yaml` analytical Cd·A = {cda_ana*1e4:.1f} cm²!"
                            ),
                            severity=Status.WARN,
                            suggested_fix="Either streamline hull CAD & re-run `env-cfd.exe`, or update `fluids.hull_dims_m` in system.yaml to match OpenFOAM so mission range/speed are honest.",
                        )
                    )
            except Exception as exc:
                _bump("Physics Parity", Status.WARN)
                culprits.append(
                    Culprit(
                        entity=f"CorruptCFDReport:{cfd_file.name}",
                        message=f"Failed to parse OpenFOAM drag report `{cfd_file.name}`: {type(exc).__name__}: {exc}",
                        severity=Status.WARN,
                    )
                )

    # ------------------------------------------------------------------
    # Pillar D: Direct CAD & KiCad Source-of-Truth Ground-Truth Checks
    # ------------------------------------------------------------------

    # D1. Real CAD Assembly Inspection (Zero Trust in Self-Reported Counts/Sizes)
    cad_eval = _eval_cad_assembly_cached(asm_sc, out_dir) if asm_sc else None
    if cad_eval and cad_eval.get("bodies"):
        bodies = cad_eval["bodies"]
        body_names = [str(b.get("name", "")) for b in bodies]

        # Audit CAD O-ring body dimensions against SAE AS568 lookup table
        from env_core.cots_standards import find_nearest_as568, lookup_as568, parse_as568_dash, validate_as568_gland

        for b in bodies:
            bname_str = str(b.get("name", ""))
            dash = parse_as568_dash(bname_str)
            if not dash:
                continue
            bb = b.get("bbox_mm") or b.get("bbox")
            if not (isinstance(bb, dict) and "min" in bb and "max" in bb):
                continue
            ext = [abs(float(bb["max"][i]) - float(bb["min"][i])) for i in range(3)]
            rendered_od = max(ext)
            std = lookup_as568(dash)
            if std and rendered_od > 1.0:
                truth_checks += 1
                err_od = rendered_od - float(std["od_mm"])
                if abs(err_od) > 2.5:
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.FAIL)
                    near = find_nearest_as568(rendered_od, cs_mm=float(std["cs_mm"]))
                    near_hint = f" (matches AS568-{near['dash']} OD={near['od_mm']:.2f} mm)" if near else ""
                    culprits.append(
                        Culprit(
                            entity=f"CAD_AS568_ORing_Mismatch:{bname_str}",
                            message=(
                                f"CAD O-ring body `{bname_str}` has rendered OD={rendered_od:.2f} mm vs standard "
                                f"AS568-{dash} OD={std['od_mm']:.2f} mm (error {err_od:+.2f} mm){near_hint}!"
                            ),
                            severity=Status.FAIL,
                            suggested_fix=f"Update the SKU/label to match the gland's true AS568 dash size{near_hint} or re-size the groove.",
                        )
                    )

        # Count real wet penetrator bodies in CAD vs `software.available_wet_penetrators`
        pen_bodies = [n for n in body_names if n.lower().startswith("ref_pen_") or "penetrator" in n.lower()]
        if pen_bodies and sw.get("available_wet_penetrators") is not None:
            truth_checks += 1
            decl_pen = int(sw["available_wet_penetrators"])
            if decl_pen > len(pen_bodies):
                truth_issues += 1
                _bump("CAD/KiCad Truth", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity="CAD_Penetrator_Count_Mismatch",
                        message=f"`system.yaml` claims {decl_pen} available wet penetrators, but CAD assembly only contains {len(pen_bodies)} penetrator bodies ({pen_bodies})!",
                        severity=Status.FAIL,
                        suggested_fix="Model all physical wet penetrators in CAD or correct `software.available_wet_penetrators`.",
                    )
                )

        # Count real motor bodies in CAD vs `fluids.thrusters`
        thrusters = fl.get("thrusters", [])
        if thrusters:
            motor_bodies = [
                b for b in bodies
                if ("motor" in str(b.get("name", "")).lower() or "thruster" in str(b.get("name", "")).lower())
                and not any(
                    ex in str(b.get("name", "")).lower()
                    for ex in ("nosecone", "spinner", "cone", "fairing", "shroud", "mount", "bracket", "cable", "wire", "screw", "insert")
                )
            ]
            if motor_bodies:
                truth_checks += 1
                if len(motor_bodies) != len(thrusters):
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity="CAD_Thruster_Count_Mismatch",
                            message=f"`fluids.thrusters` declares {len(thrusters)} thrusters, but CAD contains {len(motor_bodies)} motor bodies!",
                            severity=Status.FAIL,
                            suggested_fix="Sync thruster count between CAD assembly and `fluids.thrusters`.",
                        )
                    )

        # Check overall hull envelope against `fluids.hull_dims_m`
        if dims and any(b.get("bbox") or b.get("bbox_mm") for b in bodies):
            truth_checks += 1
            mins, maxs = [], []
            for b in bodies:
                n_lo = str(b.get("name", "")).lower()
                if any(skip in n_lo for skip in ("tether", "cable", "wire", "propexclusion")):
                    continue
                bb = b.get("bbox_mm") or b.get("bbox")
                if isinstance(bb, dict) and "min" in bb and "max" in bb:
                    mins.append(bb["min"])
                    maxs.append(bb["max"])
            if mins and maxs:
                gmin = np.min(np.asarray(mins, dtype=float), axis=0)
                gmax = np.max(np.asarray(maxs, dtype=float), axis=0)
                ext_m = (gmax - gmin) / 1000.0
                for idx_a, key_a in ((0, "length"), (1, "width"), (2, "height")):
                    if key_a in dims:
                        decl_m = float(dims[key_a])
                        if abs(ext_m[idx_a] - decl_m) / max(ext_m[idx_a], 0.05) > 0.15:
                            truth_issues += 1
                            _bump("CAD/KiCad Truth", Status.WARN)
                            culprits.append(
                                Culprit(
                                    entity=f"CAD_Hull_{key_a}_Drift",
                                    message=f"CAD hull {key_a} is {ext_m[idx_a]:.3f} m vs `fluids.hull_dims_m.{key_a}={decl_m:.3f} m` (>15% discrepancy).",
                                    severity=Status.WARN,
                                    suggested_fix=f"Update `fluids.hull_dims_m.{key_a}` to {ext_m[idx_a]:.3f} m.",
                                )
                            )

    # Validate explicitly declared mechanical.o_ring_glands against AS568 standard (independent of CAD eval)
    if mech.get("o_ring_glands"):
        from env_core.cots_standards import validate_as568_gland

        for gland in (mech.get("o_ring_glands") or []):
            if not isinstance(gland, dict) or "dash" not in gland:
                continue
            truth_checks += 1
            gres = validate_as568_gland(
                gland["dash"],
                float(gland.get("groove_id_mm", 0.0)),
                float(gland.get("groove_od_mm", 0.0)),
                float(gland.get("groove_depth_mm", 0.0)),
                seal_type=str(gland.get("seal_type", "face")),
            )
            if gres["status"] == "FAIL":
                truth_issues += 1
                _bump("CAD/KiCad Truth", Status.FAIL)
                culprits.append(
                    Culprit(
                        entity=f"CAD_ORing_Gland_Mismatch:{gland.get('name', gland['dash'])}",
                        message="; ".join(gres["issues"]),
                        severity=Status.FAIL,
                        suggested_fix="Match AS568 dash number and groove ID/OD/depth dimensions cleanly.",
                    )
                )
            elif gres["status"] == "WARN":
                truth_issues += 1
                _bump("CAD/KiCad Truth", Status.WARN)
                culprits.append(
                    Culprit(
                        entity=f"CAD_ORing_Gland_Margin:{gland.get('name', gland['dash'])}",
                        message="; ".join(gres["warnings"]),
                        severity=Status.WARN,
                    )
                )

    # D2. Real KiCad Schematic Placed-Symbol Ground-Truth Audit (all boards)
    kicad_placed_count = 0
    placed_all: List[Dict[str, str]] = []
    for _, b_sch, _, _, _ in all_boards:
        if b_sch and b_sch.exists():
            placed_all.extend(parse_kicad_placed_symbols(b_sch))
    if placed_all:
        placed = placed_all
        kicad_placed_count = len(placed)
        val_blob = " ".join(f"{p['ref']} {p['value']} {p['lib_id']}" for p in placed).lower()

        # Verify on-PCB ICs declared in `software.peripherals` actually appear on the schematic!
        on_pcb_keywords = {
            "ina238": "ina238",
            "ina219": "ina219",
            "lm393_bilge_leak": "lm393",
        }
        for p_entry in (sw.get("peripherals") or []):
            pid = p_entry["id"] if isinstance(p_entry, dict) else str(p_entry)
            kw = on_pcb_keywords.get(pid)
            if kw:
                truth_checks += 1
                if kw not in val_blob:
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.FAIL)
                    culprits.append(
                        Culprit(
                            entity=f"KiCad_Missing_{pid}",
                            message=f"BOM/Software claims on-PCB `{pid}`, but NO `{kw.upper()}` symbol is placed in `{sch_path.name if sch_path else 'schematic'}`!",
                            severity=Status.FAIL,
                            suggested_fix=f"Add `{kw.upper()}` to the KiCad schematic or remove `{pid}` from `software.peripherals`.",
                        )
                    )

        # Verify named IC converters referenced in `thermal.heat_loads` (e.g. "U1 TRACO THL 40-4812WI") exist on schematic
        for hl in (th.get("heat_loads") or []):
            hname = str(hl.get("name", ""))
            m_ref = re.match(r"^(U\d+)\s+", hname)
            if m_ref:
                ref_id = m_ref.group(1)
                truth_checks += 1
                if not any(p["ref"] == ref_id for p in placed):
                    truth_issues += 1
                    _bump("CAD/KiCad Truth", Status.WARN)
                    culprits.append(
                        Culprit(
                            entity=f"KiCad_Missing_{ref_id}",
                            message=f"`thermal.heat_loads` references `{hname}`, but refdes `{ref_id}` was not found in `{sch_path.name if sch_path else 'schematic'}`.",
                            severity=Status.WARN,
                            suggested_fix="Sync PCB refdes labels between KiCad schematic and `thermal.heat_loads`.",
                        )
                    )

    # D3. COTS BOM Datasheet Provenance Check (guards against unverified COTS placeholder dimensions/ratings)
    raw_bom = design.raw.get("bom_specs")
    if not raw_bom:
        raw_bom = getattr(design, "bom_specs", None)
    if not raw_bom:
        raw_bom = mech.get("bom_specs")
    bom_entries: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(raw_bom, dict):
        bom_entries = [(str(k), v) for k, v in raw_bom.items() if isinstance(v, dict)]
    elif isinstance(raw_bom, list):
        for idx_b, v in enumerate(raw_bom):
            if isinstance(v, dict):
                label_b = str(v.get("sku") or v.get("part") or v.get("name") or f"bom_{idx_b}")
                bom_entries.append((label_b, v))
    if bom_entries:
        truth_checks += 1
        unverified_skus: List[str] = []
        for sku_key, sku_val in bom_entries:
            has_ver = bool(
                sku_val.get("datasheet_verified") is True
                or sku_val.get("datasheet_url")
                or sku_val.get("verified_source")
            )
            if not has_ver:
                unverified_skus.append(sku_key)
        if unverified_skus:
            truth_issues += 1
            _bump("CAD/KiCad Truth", Status.WARN)
            sample = ", ".join(unverified_skus[:8]) + (" ..." if len(unverified_skus) > 8 else "")
            culprits.append(
                Culprit(
                    entity="COTS_Unverified_Specs",
                    message=(
                        f"{len(unverified_skus)}/{len(bom_entries)} COTS entries in `bom_specs` lack "
                        f"`datasheet_verified: true` / `datasheet_url` / `verified_source`: {sample}"
                    ),
                    severity=Status.WARN,
                    suggested_fix="Verify dimensions, electrical limits, and masses from official datasheets and mark `datasheet_verified: true` + `datasheet_url`.",
                )
            )

    # ------------------------------------------------------------------
    # Pillar E (Non-blocking hygiene): Project Git Repo & Source Tracking
    # ------------------------------------------------------------------
    from env_core.project_git import check_project_git_hygiene

    git_hygiene = check_project_git_hygiene(design.project_root)
    is_builtin_example = "examples" in design.project_root.parts
    if not is_builtin_example and not git_hygiene["has_git"]:
        culprits.append(
            Culprit(
                entity="Project_Git_Hygiene",
                message="Project root has no `.git/` repository — CAD sources (`*.sc`), KiCad files, firmware, and `system.yaml` are not version-controlled!",
                severity=Status.WARN,
                suggested_fix="Run `env-init <project_dir>` or `git init -b main` with `Environment/templates/project.gitignore` + `project.gitattributes`.",
            )
        )

    # Non-vacuous guard: do not silently pass 0/0 when real CAD/EDA/manufacturing files exist on disk!
    if not is_builtin_example and checked_reports == 0 and parity_checks == 0 and truth_checks == 0:
        has_design_files = any(
            (proj_root / d).exists() and any((proj_root / d).iterdir())
            for d in ("cad", "eda", "manufacturing", "fea", "cfd")
        )
        if has_design_files:
            _bump("CAD Provenance", Status.WARN)
            culprits.append(
                Culprit(
                    entity="Vacuous_Provenance_Audit",
                    message="Provenance audit checked 0 reports & 0 parity invariants despite design files on disk (preventing vacuous 0/0 PASS)!",
                    severity=Status.WARN,
                    suggested_fix="Declare `mechanical.assembly_sc`, `mechanical.reports`, or `electronics.kicad_sch` in `system.yaml` so freshness & parity are verified.",
                )
            )

    # ------------------------------------------------------------------
    # Render 4-Pillar Anti-Reward-Hacking Audit Summary Plot
    # ------------------------------------------------------------------
    out_dir.mkdir(parents=True, exist_ok=True)
    plot_path = out_dir / "integrity_provenance_audit.png"
    fig, ax = plt.subplots(figsize=(10.4, 3.6), dpi=140)
    fig.patch.set_facecolor("#121212")
    ax.set_facecolor("#1a1a1a")
    for sp in ax.spines.values():
        sp.set_color("#333333")
    ax.tick_params(colors="#d4d4d4", labelsize=8.8)

    p_names = list(pillar_scores.keys())
    p_cols = [{"PASS": "#4ec968", "WARN": "#e5b53a", "FAIL": "#e05252"}[pillar_scores[k]] for k in p_names]
    yy = np.arange(len(p_names))
    ax.barh(yy, [1.0] * len(p_names), color=p_cols, alpha=0.88, height=0.58)
    ax.set_yticks(yy)
    ax.set_yticklabels(p_names, fontweight="bold")
    ax.invert_yaxis()
    ax.set_xlim(0, 1.02)
    ax.set_xticks([])
    details = [
        f"{pillar_scores['CAD Provenance']}  |  {len([s for s in stale_reports if 'ERC' not in s['report'].upper() and 'DRC' not in s['report'].upper()])} stale CAD report(s) / {checked_reports} checked",
        f"{pillar_scores['EDA Provenance']}  |  {excluded_count} hidden ERC/DRC exclusion(s) | sch={sch_path.name if sch_path else 'N/A'}",
        f"{pillar_scores['Physics Parity']}  |  {parity_checks - parity_fails}/{parity_checks} cross-domain conservation checks passed",
        f"{pillar_scores['CAD/KiCad Truth']}  |  {truth_checks - truth_issues}/{truth_checks} source-of-truth checks ({kicad_placed_count} KiCad parts)",
    ]
    for i, txt in enumerate(details):
        ax.text(0.03, i, txt, va="center", color="#121212", fontsize=8.4, fontweight="bold")
    ax.set_title("Anti-Reward-Hacking Provenance & Cross-Domain Source-of-Truth Audit", color="#f26c1d", fontsize=10.2, fontweight="bold")
    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    status = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    n_stale_fail = sum(1 for s in stale_reports if s["severity"] == "FAIL")
    return [
        GradeCard(
            check_id="sys.artifact_provenance_and_consistency",
            title="Artifact Provenance, Freshness & CAD/KiCad Cross-Verification",
            discipline="assembly",
            tier=Tier.T1_LIVE_GEOM,
            status=status,
            summary=(
                f"Audited {checked_reports} ingested report(s) ({len(stale_reports)} stale, {n_stale_fail} critical), "
                f"{parity_checks} cross-domain physics parity checks ({parity_fails} mismatch), "
                f"{truth_checks} direct CAD/KiCad ground-truth checks ({truth_issues} issue), {excluded_count} hidden KiCad waiver(s)."
            ),
            solver="env.integrity_audit",
            margin=-float(n_stale_fail + parity_fails + truth_issues) if has_fail else (0.0 if has_warn else 1.0),
            confidence_note="Verifies reports are fresher than CAD/KiCad source edits and cross-checks system.yaml against real CAD bodies & placed KiCad symbols.",
            metrics=[
                Metric("Stale Critical Reports", n_stale_fail, "", "0", 1.0 if n_stale_fail == 0 else -float(n_stale_fail), Status.PASS if n_stale_fail == 0 else Status.FAIL),
                Metric("Cross-Domain Parity Checks", f"{parity_checks - parity_fails}/{parity_checks}", "", "100%", status=Status.PASS if parity_fails == 0 else Status.FAIL),
                Metric("Direct CAD/KiCad Ground-Truth", f"{truth_checks - truth_issues}/{truth_checks}", "", "100%", status=Status.PASS if truth_issues == 0 else Status.FAIL),
                Metric("Hidden KiCad ERC/DRC Waivers", excluded_count, "", "0", status=Status.PASS if excluded_count == 0 else Status.WARN),
                Metric("Placed KiCad Schematic Parts", kicad_placed_count, ""),
            ],
            culprits=culprits,
            artifacts=[ArtifactRef("Anti-Cheat Provenance & Parity Dashboard", str(plot_path), "image")],
            raw={
                "pillars": pillar_scores,
                "stale_reports": stale_reports,
                "excluded_eda_waivers": excluded_count,
                "kicad_placed_count": kicad_placed_count,
            },
        )
    ]
