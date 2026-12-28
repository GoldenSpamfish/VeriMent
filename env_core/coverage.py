"""Domain Verification Blueprint Loader & Blind-Spot Coverage Evaluator.

Compares executed `GradeCard` results against the authoritative domain checklist (`domains/*.yaml`)
so that every Go/No-Go Readiness Dossier explicitly exposes:
  - What PASSED (with margin)
  - What is MARGINAL / WARN
  - What FAILED (hard blocker)
  - What is UNVERIFIED / NOT YET MODELED (blind spots before spending money!)
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Tuple

from env_core import fast_yaml
from env_core.registry import SolverRegistry
from env_core.schema import CoverageItem, CoverageReport, DesignIR, GradeCard, Status


ENV_ROOT = Path(__file__).resolve().parent.parent
DOMAINS_DIR = ENV_ROOT / "domains"

# Friendly discipline aliases for subsystem-scoped verification (`env-grade --discipline ...`)
DISCIPLINE_ALIASES: Dict[str, List[str]] = {
    "mechanical": ["structure", "dfm", "assembly"],
    "mech": ["structure", "dfm", "assembly"],
    "cad": ["dfm", "assembly"],
    "structure": ["structure"],
    "fea": ["structure"],
    "dfm": ["dfm"],
    "assembly": ["assembly"],
    "tolerance": ["assembly"],
    "electronics": ["power", "emi"],
    "elec": ["power", "emi"],
    "pcb": ["power", "emi"],
    "power": ["power"],
    "harness": ["power"],
    "emi": ["emi"],
    "thermal": ["thermal"],
    "software": ["software"],
    "firmware": ["software"],
    "sw": ["software"],
    "fluids": ["fluids", "dynamics"],
    "hydro": ["fluids", "dynamics"],
    "aero": ["fluids", "dynamics"],
    "dynamics": ["dynamics"],
    "control": ["dynamics"],
}

# Composable capability modules -> underlying blueprint files (or filtered check IDs)
MODULE_BLUEPRINTS: Dict[str, str] = {
    "mechanical": "common_mechanical",
    "electronics": "common_electronics",
    "motion": "multi_axis_printer",
    "printer": "multi_axis_printer",
    "multi_axis_printer": "multi_axis_printer",
    "rocket": "pressure_fed_rocket",
    "pressure_fed_rocket": "pressure_fed_rocket",
}


def expand_disciplines(names: Optional[List[str]]) -> Optional[set[str]]:
    """Expand friendly subsystem names (e.g. 'electronics', 'mechanical') into canonical check disciplines."""
    if not names:
        return None
    out: set[str] = set()
    for raw in names:
        k = str(raw).strip().lower()
        if not k:
            continue
        if k in DISCIPLINE_ALIASES:
            out.update(DISCIPLINE_ALIASES[k])
        else:
            out.add(k)
    return out or None


_BLUEPRINT_CACHE_LOCK = threading.Lock()
_BLUEPRINT_CACHE: Dict[Tuple[str, str], Tuple[Tuple[Tuple[str, int, int], ...], Tuple[Dict[str, Any], ...]]] = {}
_MAX_BLUEPRINT_CACHE = 128


def _copy_blueprint_items(items: Tuple[Dict[str, Any], ...]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in items:
        d = dict(item)
        for k, v in d.items():
            if isinstance(v, (dict, list)):
                d[k] = copy.deepcopy(v)
        out.append(d)
    return out


def _resolve_blueprint_file(domain: str, project_root: Optional[Path]) -> Tuple[str, Path]:
    norm = "general" if str(domain).strip().lower() in ("general", "generic", "") else str(domain).strip()
    fp = DOMAINS_DIR / f"{norm}.yaml"
    if not fp.is_file() and project_root is not None:
        cand1 = Path(norm) if Path(norm).is_absolute() else (project_root / norm)
        cand2 = project_root / "domains" / f"{norm}.yaml"
        if cand1.is_file():
            fp = cand1
        elif cand2.is_file():
            fp = cand2
    if not fp.is_file():
        raise FileNotFoundError(
            f"Unknown domain blueprint: {domain!r} (expected {DOMAINS_DIR / f'{norm}.yaml'} or project-local `project.domain_blueprint`)"
        )
    return norm, fp


def _load_blueprint_with_deps(
    domain: str,
    project_root: Optional[Path],
    deps: List[Tuple[str, int, int]],
    visited: set[str],
) -> Dict[str, Dict[str, Any]]:
    _norm, fp = _resolve_blueprint_file(domain, project_root)
    fp_key = str(fp.resolve())
    if fp_key in visited:
        return {}
    visited.add(fp_key)
    st = os.stat(fp_key)
    deps.append((fp_key, st.st_mtime_ns, st.st_size))
    data = fast_yaml.load_yaml_file(fp, copy_result=False) or {}
    checks: Dict[str, Dict[str, Any]] = {}
    for parent in data.get("inherits", []):
        checks.update(_load_blueprint_with_deps(parent, project_root, deps, visited))
    for item in data.get("checks", []):
        checks[item["id"]] = item
    return checks


def load_domain_blueprint(domain: str, *, project_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load domain checklist, recursively resolving `inherits` blueprints (built-in or project-local)."""
    norm = "general" if str(domain).strip().lower() in ("general", "generic", "") else str(domain).strip()
    root_key = str(project_root.resolve()) if project_root is not None else ""
    cache_key = (norm, root_key)

    with _BLUEPRINT_CACHE_LOCK:
        hit = _BLUEPRINT_CACHE.get(cache_key)
    if hit is not None:
        dep_sigs, cached_items = hit
        valid = True
        for p_str, mtime_ns, size in dep_sigs:
            try:
                st = os.stat(p_str)
                if st.st_mtime_ns != mtime_ns or st.st_size != size:
                    valid = False
                    break
            except OSError:
                valid = False
                break
        if valid:
            return _copy_blueprint_items(cached_items)

    deps: List[Tuple[str, int, int]] = []
    checks = _load_blueprint_with_deps(domain, project_root, deps, set())
    frozen_items = tuple(_copy_blueprint_items(tuple(checks.values())))
    with _BLUEPRINT_CACHE_LOCK:
        if len(_BLUEPRINT_CACHE) >= _MAX_BLUEPRINT_CACHE:
            _BLUEPRINT_CACHE.pop(next(iter(_BLUEPRINT_CACHE)))
        _BLUEPRINT_CACHE[cache_key] = (tuple(deps), frozen_items)
    return _copy_blueprint_items(frozen_items)


def load_design_blueprint(design: DesignIR) -> List[Dict[str, Any]]:
    """Load a project's verification checklist, composing explicit `modules` and organic subsystems for `general`."""
    checks: Dict[str, Dict[str, Any]] = {}
    base_dom = "general" if str(design.domain).strip().lower() in ("general", "generic", "") else design.domain

    def _merge(items: List[Dict[str, Any]]) -> None:
        for item in items:
            checks[item["id"]] = item

    if design.domain_blueprint:
        _merge(load_domain_blueprint(str(design.domain_blueprint), project_root=design.project_root))
    else:
        _merge(load_domain_blueprint(base_dom, project_root=design.project_root))

    # Merge any explicitly declared composable capability modules
    mods = [str(m).strip().lower() for m in (design.modules or []) if str(m).strip()]
    elec_all = {c["id"]: c for c in load_domain_blueprint("common_electronics")}
    mech_all = {c["id"]: c for c in load_domain_blueprint("common_mechanical")}

    for mod in mods:
        if mod in MODULE_BLUEPRINTS:
            _merge(load_domain_blueprint(MODULE_BLUEPRINTS[mod], project_root=design.project_root))
        elif mod == "thermal" and "elec.thermal_enclosure" in elec_all:
            _merge([elec_all["elec.thermal_enclosure"]])
        elif mod in ("software", "firmware") and "sw.stack_compatibility_and_observability" in elec_all:
            _merge([elec_all["sw.stack_compatibility_and_observability"]])
        elif mod in ("emulation", "sitl") and "sw.firmware_sitl" in elec_all:
            _merge([elec_all["sw.firmware_sitl"]])
        elif mod == "tolerance" and "mech.tolerance_stackup" in mech_all:
            _merge([mech_all["mech.tolerance_stackup"]])
        elif mod == "fea":
            _merge([c for cid, c in mech_all.items() if cid in ("mech.fea_static_contact", "mech.fea_heavy_modal")])
        elif mod in ("pressure_vessel", "pressure_hull"):
            _merge([{
                "id": "rov.pressure_hull_buckling",
                "title": "Pressure Vessel / Sealed Hull Buckling & Yield Audit",
                "discipline": "structure",
                "tier": 0,
                "gate": "gate1_cdr",
                "required": True,
                "rationale": "Verifies external/internal pressure vessel wall buckling, collapse depth/pressure, and endcap/dome margin.",
            }])
        elif mod in ("propeller", "rotor", "propulsion"):
            _merge([{
                "id": "prop.bemt_and_structural_fea",
                "title": "Propeller / Rotor BEMT, Cavitation & Multi-Material Structural/Modal Lab",
                "discipline": "fluids",
                "tier": 2,
                "gate": "gate1_cdr",
                "required": True,
                "rationale": "Verifies thrust, efficiency, cavitation margin, blade/pin stress, and Blevins submerged added-mass resonance.",
            }])

    # For `general` projects, organically activate relevant subsystem checks as sections appear in system.yaml
    if base_dom == "general" and not design.domain_blueprint:
        if design.mechanical:
            _merge(load_domain_blueprint("common_mechanical"))
        elif design.tolerance:
            _merge([mech_all["mech.tolerance_stackup"]])
        if design.electronics:
            _merge([c for cid, c in elec_all.items() if cid in ("elec.kicad_erc_drc", "elec.pcb_power_thermal", "elec.conducted_emi_spice", "elec.pcb_3d_em_si", "elec.bench_hitl")])
        if design.harness:
            _merge([elec_all["elec.harness_power_flow"]])
        if design.thermal:
            _merge([elec_all["elec.thermal_enclosure"]])
        if design.software:
            _merge([elec_all["sw.stack_compatibility_and_observability"]])
            if (design.software.get("emulation") or design.software.get("sitl")) and "sw.firmware_sitl" in elec_all:
                _merge([elec_all["sw.firmware_sitl"]])
        if (design.fluids or {}).get("pressure_hull"):
            _merge([{
                "id": "rov.pressure_hull_buckling",
                "title": "Pressure Vessel / Sealed Enclosure Collapse & Yield Margin",
                "discipline": "structure",
                "tier": 0,
                "gate": "gate1_cdr",
                "required": True,
                "rationale": "Checks tube buckling, dome/endcap collapse, and safety factor under external pressure.",
            }])
        if (design.fluids or {}).get("propeller") or design.raw.get("propeller"):
            _merge([{
                "id": "prop.bemt_and_structural_fea",
                "title": "Propeller / Rotor BEMT, Cavitation & Multi-Material Structural/Modal Lab",
                "discipline": "fluids",
                "tier": 2,
                "gate": "gate1_cdr",
                "required": True,
                "rationale": "Verifies thrust, efficiency, cavitation margin, blade/pin stress, and Blevins submerged added-mass resonance.",
            }])

    # Promote seam_audit & geometry-extracted PCB physics/EM checks when explicitly configured
    if (design.mechanical or {}).get("seam_audit") and "mech.seam_protrusion_and_macro_audit" in checks:
        checks["mech.seam_protrusion_and_macro_audit"] = {**checks["mech.seam_protrusion_and_macro_audit"], "required": True}
    elec = design.electronics or {}
    boards = elec.get("boards") or [elec]
    if any(b.get("pcb_physics") or b.get("power_thermal") for b in boards if isinstance(b, dict)):
        if "elec.pcb_power_thermal" in checks:
            checks["elec.pcb_power_thermal"] = {**checks["elec.pcb_power_thermal"], "required": True}
    if any(b.get("em_si") or b.get("pcb_em_si") for b in boards if isinstance(b, dict)):
        if "elec.pcb_3d_em_si" in checks:
            checks["elec.pcb_3d_em_si"] = {**checks["elec.pcb_3d_em_si"], "required": True}

    return list(checks.values())


BOOKKEEPING = {"sys.requirements_integrity", "sys.artifact_provenance_and_consistency", "sys.independent_adversarial_critic"}


def _with_requirements(design: DesignIR, cards: List[GradeCard], verdict: str, reason: str) -> tuple[str, str]:
    """A design that misses what was asked for is no GO, and one nobody compared with it isn't a full GO."""
    from env_core import requirement_checks as rc

    d = rc.load(design.project_root, [c.to_dict() for c in cards])
    fixed = [x for x in d["items"] if x["status"] == "fixed"]
    missed = [x["id"] for x in fixed if x["state"] in ("failed", "failed_paper")]
    if missed:
        return "NO_GO", f"{len(missed)} fixed requirement(s) not met: {', '.join(missed[:8])}. {reason}"
    if not d["items"]:
        return verdict, f"{reason} {rc.NONE_WRITTEN}"
    unsettled = [x for x in d["items"] if x["state"] == "open" or x["status"] == "fixed" and (x["state"] != "met" or x["outdated"])]
    return ("CONDITIONAL_GO" if verdict == "GO" and unsettled else verdict), f"{reason} {rc.summary(d)}."


_STATUS_SEVERITY: Dict[Status, int] = {
    Status.ERROR: 6,
    Status.FAIL: 5,
    Status.MARGINAL: 4,
    Status.WARN: 3,
    Status.PASS: 2,
    Status.UNVERIFIED: 1,
    Status.SKIPPED: 0,
}


def _merge_duplicate_cards(cards: List[GradeCard]) -> Dict[str, GradeCard]:
    """Index cards by `check_id`, merging duplicates under worst-status precedence so PASS never masks FAIL."""
    merged: Dict[str, GradeCard] = {}
    for card in cards:
        cid = card.check_id
        prev = merged.get(cid)
        if prev is None:
            merged[cid] = card
            continue
        prev_rank = _STATUS_SEVERITY.get(prev.status, 0)
        cur_rank = _STATUS_SEVERITY.get(card.status, 0)
        worse, other = (card, prev) if cur_rank > prev_rank else (prev, card)
        margins = [m for m in (prev.margin, card.margin) if m is not None]
        merged[cid] = GradeCard(
            check_id=worse.check_id,
            title=worse.title,
            discipline=worse.discipline,
            tier=worse.tier,
            status=worse.status,
            summary=worse.summary if worse.summary == other.summary or not other.summary else f"{worse.summary} | {other.summary}",
            solver=worse.solver,
            backend=worse.backend,
            margin=min(margins) if margins else None,
            confidence_note=worse.confidence_note or other.confidence_note,
            elapsed_s=prev.elapsed_s + card.elapsed_s,
            cache_key=worse.cache_key,
            cached=prev.cached and card.cached,
            timestamp_utc=worse.timestamp_utc or other.timestamp_utc,
            metrics=[*prev.metrics, *card.metrics],
            culprits=[*prev.culprits, *card.culprits],
            artifacts=[*prev.artifacts, *card.artifacts],
            raw={**other.raw, **worse.raw},
        )
    return merged


def evaluate_coverage(
    design: DesignIR,
    cards: List[GradeCard],
    registry: SolverRegistry,
    *,
    disciplines: Optional[set[str]] = None,
) -> CoverageReport:
    blueprint = load_design_blueprint(design)
    if disciplines:
        blueprint = [
            spec for spec in blueprint
            if spec.get("discipline", "general") in disciplines or spec["id"] == "sys.requirements_integrity"
        ]
    card_by_id: Dict[str, GradeCard] = _merge_duplicate_cards(cards)

    items: List[CoverageItem] = []
    g1_pass = g1_marg = g1_fail = g1_unv = g1_req_tot = 0
    extra_fail_ids: List[str] = []

    for spec in blueprint:
        cid = spec["id"]
        card = card_by_id.get(cid)
        required = bool(spec.get("required", True))
        gate = spec.get("gate", "gate1_cdr")
        status = card.status if card is not None else Status.UNVERIFIED

        items.append(
            CoverageItem(
                check_id=cid,
                title=spec["title"],
                discipline=spec.get("discipline", "general"),
                tier=int(spec.get("tier", 1)),
                gate=gate,
                required=required,
                status=status,
                solver_available=registry.has_solver_for(cid),
                rationale=spec.get("rationale", ""),
                card=card,
            )
        )

        if gate == "gate1_cdr" and required:
            g1_req_tot += 1
            if status == Status.PASS:
                g1_pass += 1
            elif status in (Status.MARGINAL, Status.WARN):
                g1_marg += 1
            elif status in (Status.FAIL, Status.ERROR):
                g1_fail += 1
            else:
                g1_unv += 1
        elif status in (Status.FAIL, Status.ERROR):
            extra_fail_ids.append(cid)

    # Also surface any extra cards not listed in the blueprint
    known_ids = {s["id"] for s in blueprint}
    for cid, card in card_by_id.items():
        if cid not in known_ids:
            items.append(
                CoverageItem(
                    check_id=card.check_id,
                    title=card.title,
                    discipline=card.discipline,
                    tier=int(card.tier),
                    gate="gate1_cdr",
                    required=False,
                    status=card.status,
                    solver_available=True,
                    rationale="Project-specific extra check",
                    card=card,
                )
            )
            if card.status in (Status.FAIL, Status.ERROR):
                extra_fail_ids.append(card.check_id)

    verified_count = g1_pass + g1_marg + g1_fail
    cov_pct = (100.0 * verified_count / g1_req_tot) if g1_req_tot > 0 else 0.0
    extra_fail = len(extra_fail_ids)

    if g1_fail > 0 or extra_fail > 0:
        verdict = "NO_GO"
        if g1_fail > 0 and extra_fail > 0:
            reason = (
                f"{g1_fail} required Gate-1 CDR check(s) and {extra_fail} additional check(s) "
                f"({', '.join(extra_fail_ids[:6])}) FAILED/ERRORED — resolve blockers before ordering hardware."
            )
        elif g1_fail > 0:
            reason = f"{g1_fail} required Gate-1 CDR check(s) FAILED — resolve blockers before ordering hardware."
        else:
            reason = (
                f"{extra_fail} executed check(s) FAILED/ERRORED ({', '.join(extra_fail_ids[:6])}) "
                f"— resolve blockers before ordering hardware."
            )
    elif verified_count == 0:
        verdict = "NOT_CHECKED"
        reason = (
            f"None of the {g1_req_tot} required Gate-1 CDR checks has a result yet."
            if g1_req_tot
            else "This checklist has no required Gate-1 CDR checks, so nothing has been verified."
        )
    elif g1_unv > 0:
        verdict = "CONDITIONAL_GO"
        reason = (
            f"0 blockers, {g1_pass} PASS / {g1_marg} WARN, but {g1_unv} required Gate-1 check(s) "
            f"remain UNVERIFIED. Safe for Gate-2 Bench HITL electronics if blind spots are accepted."
        )
    elif g1_marg > 0:
        verdict = "CONDITIONAL_GO"
        reason = f"100% Gate-1 checklist covered with 0 FAILs and {g1_marg} MARGINAL/WARN item(s) to review."
    else:
        verdict = "GO"
        reason = f"All {g1_req_tot} required Gate-1 CDR checks PASSED with margin."

    # Bookkeeping alone (is the lock intact?) says nothing about the hardware
    if verdict != "NO_GO" and not any(c.status in (Status.PASS, Status.WARN, Status.MARGINAL) and c.check_id not in BOOKKEEPING for c in cards):
        verdict = "NOT_CHECKED"
        reason = "Nothing about the design itself has been checked yet, only that its files are in order."
    if not disciplines:
        verdict, reason = _with_requirements(design, cards, verdict, reason)

    return CoverageReport(
        project_id=design.project_id,
        domain=design.domain,
        verdict=verdict,
        verdict_reason=reason,
        gate1_pass_count=g1_pass,
        gate1_marginal_count=g1_marg,
        gate1_fail_count=g1_fail,
        gate1_unverified_count=g1_unv,
        gate1_total_required=g1_req_tot,
        coverage_pct=cov_pct,
        items=items,
    )
