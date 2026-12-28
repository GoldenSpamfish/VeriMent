"""Canonical Design Intermediate Representation (`DesignIR`) and standardized `GradeCard` contract.

Every solver in `Environment/solvers/` consumes a `DesignIR` (loaded from a project's `system.yaml`)
and emits one or more `GradeCard` objects. This decouples thin project repositories from the
compounding verification library and gives both humans and AI agents a uniform grading surface.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from env_core import fast_yaml


class Status(str, Enum):
    PASS = "PASS"
    MARGINAL = "MARGINAL"
    WARN = "WARN"
    FAIL = "FAIL"
    UNVERIFIED = "UNVERIFIED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


class Tier(int, Enum):
    T0_ANALYTICAL = 0      # < 1s: first-principles 0D/1D sizing, controllability, thermal, pressure
    T1_LIVE_GEOM = 1       # 1-15s: B-Rep DFM, retention, mates, ERC/DRC, harness power, voxel FEA
    T2_HEAVY_SIM = 2       # 30s-15m: Monte Carlo tolerance, 6-DOF mission sim, CalculiX, OpenFOAM, EM
    T3_BENCH_HITL = 3      # Physical bench HITL & post-build sim-to-real calibration


@dataclass
class Metric:
    name: str
    value: Any
    unit: str = ""
    limit: Optional[str] = None
    margin: Optional[float] = None     # Normalized margin (>0 safe, <0 violates limit; e.g. SF - 1.0)
    status: Status = Status.PASS

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class Culprit:
    entity: str                        # Body name, net name, refdes, joint, or check item
    message: str
    severity: Status = Status.FAIL
    location_xyz_mm: Optional[List[float]] = None
    suggested_fix: Optional[str] = None
    contribution_pct: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class ArtifactRef:
    label: str
    path: str                          # Absolute or project-relative path
    kind: str = "image"                # image | gif | html | json | stl | pdf | csv

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GradeCard:
    check_id: str                      # Matches domain blueprint check id (e.g., "rov.hydrostatics")
    title: str
    discipline: str                    # structure | dfm | assembly | fluids | dynamics | power | emi | thermal | software
    tier: Tier
    status: Status
    summary: str
    solver: str
    backend: str = "windows-native"
    margin: Optional[float] = None     # Headline safety margin (min across critical metrics)
    confidence_note: str = ""          # Calibration error bar or modeling caveat
    elapsed_s: float = 0.0
    cache_key: str = ""
    cached: bool = False
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metrics: List[Metric] = field(default_factory=list)
    culprits: List[Culprit] = field(default_factory=list)
    artifacts: List[ArtifactRef] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_id": self.check_id,
            "title": self.title,
            "discipline": self.discipline,
            "tier": int(self.tier),
            "status": self.status.value,
            "summary": self.summary,
            "solver": self.solver,
            "backend": self.backend,
            "margin": self.margin,
            "confidence_note": self.confidence_note,
            "elapsed_s": round(self.elapsed_s, 3),
            "cache_key": self.cache_key,
            "cached": self.cached,
            "timestamp_utc": self.timestamp_utc,
            "metrics": [m.to_dict() for m in self.metrics],
            "culprits": [c.to_dict() for c in self.culprits],
            "artifacts": [a.to_dict() for a in self.artifacts],
            "raw": self.raw,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GradeCard":
        return cls(
            check_id=data["check_id"],
            title=data["title"],
            discipline=data["discipline"],
            tier=Tier(int(data["tier"])),
            status=Status(data["status"]),
            summary=data["summary"],
            solver=data["solver"],
            backend=data.get("backend", "windows-native"),
            margin=data.get("margin"),
            confidence_note=data.get("confidence_note", ""),
            elapsed_s=float(data.get("elapsed_s", 0.0)),
            cache_key=data.get("cache_key", ""),
            cached=bool(data.get("cached", False)),
            timestamp_utc=data.get("timestamp_utc", ""),
            metrics=[
                Metric(
                    name=m["name"],
                    value=m["value"],
                    unit=m.get("unit", ""),
                    limit=m.get("limit"),
                    margin=m.get("margin"),
                    status=Status(m.get("status", "PASS")),
                )
                for m in data.get("metrics", [])
            ],
            culprits=[
                Culprit(
                    entity=c["entity"],
                    message=c["message"],
                    severity=Status(c.get("severity", "FAIL")),
                    location_xyz_mm=c.get("location_xyz_mm"),
                    suggested_fix=c.get("suggested_fix"),
                    contribution_pct=c.get("contribution_pct"),
                )
                for c in data.get("culprits", [])
            ],
            artifacts=[
                ArtifactRef(label=a["label"], path=a["path"], kind=a.get("kind", "image"))
                for a in data.get("artifacts", [])
            ],
            raw=data.get("raw", {}),
        )


@dataclass
class CoverageItem:
    check_id: str
    title: str
    discipline: str
    tier: int
    gate: str                          # gate1_cdr | gate2_hitl | gate3_build
    required: bool
    status: Status
    solver_available: bool
    rationale: str = ""
    card: Optional[GradeCard] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_id": self.check_id,
            "title": self.title,
            "discipline": self.discipline,
            "tier": self.tier,
            "gate": self.gate,
            "required": self.required,
            "status": self.status.value,
            "solver_available": self.solver_available,
            "rationale": self.rationale,
        }


@dataclass
class CoverageReport:
    project_id: str
    domain: str
    verdict: str                       # GO | CONDITIONAL_GO | NO_GO | NOT_CHECKED
    verdict_reason: str
    gate1_pass_count: int
    gate1_marginal_count: int
    gate1_fail_count: int
    gate1_unverified_count: int
    gate1_total_required: int
    coverage_pct: float
    items: List[CoverageItem] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project_id": self.project_id,
            "domain": self.domain,
            "verdict": self.verdict,
            "verdict_reason": self.verdict_reason,
            "gate1_pass_count": self.gate1_pass_count,
            "gate1_marginal_count": self.gate1_marginal_count,
            "gate1_fail_count": self.gate1_fail_count,
            "gate1_unverified_count": self.gate1_unverified_count,
            "gate1_total_required": self.gate1_total_required,
            "coverage_pct": round(self.coverage_pct, 1),
            "items": [i.to_dict() for i in self.items],
        }


@dataclass
class DesignIR:
    """Loaded canonical design manifest (`system.yaml`) for any hardware project."""

    project_id: str
    name: str
    domain: str                        # general | multi_axis_printer | pressure_fed_rocket | <custom>
    version: str
    manifest_path: Path
    project_root: Path
    description: str = ""
    domain_blueprint: Optional[str] = None
    solver_plugins: List[str] = field(default_factory=list)
    modules: List[str] = field(default_factory=list)
    bom_specs: List[Dict[str, Any]] = field(default_factory=list)
    requirements: Dict[str, Any] = field(default_factory=dict)
    mechanical: Dict[str, Any] = field(default_factory=dict)
    electronics: Dict[str, Any] = field(default_factory=dict)
    software: Dict[str, Any] = field(default_factory=dict)
    harness: Dict[str, Any] = field(default_factory=dict)
    thermal: Dict[str, Any] = field(default_factory=dict)
    fluids: Dict[str, Any] = field(default_factory=dict)
    tolerance: Dict[str, Any] = field(default_factory=dict)
    bom_staging: Dict[str, Any] = field(default_factory=dict)
    visuals: List[Dict[str, str]] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)

    def resolve_path(self, rel_or_abs: str | Path) -> Path:
        p = Path(rel_or_abs)
        if p.is_absolute():
            return p
        return (self.project_root / p).resolve()

    def content_hash(self, extra_files: Optional[List[Path]] = None, salt: str = "") -> str:
        h = hashlib.sha256()
        h.update(salt.encode("utf-8"))
        h.update(json.dumps(self.raw, sort_keys=True, default=str).encode("utf-8"))
        for fp in extra_files or []:
            if fp and fp.exists() and fp.is_file():
                st = fp.stat()
                h.update(f"{fp.resolve()}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
        return h.hexdigest()[:16]

    @classmethod
    def load(cls, path: str | Path) -> "DesignIR":
        mp = Path(path).resolve()
        if mp.is_dir():
            mp = mp / "system.yaml"
        loaded = fast_yaml.load_yaml_file(mp, copy_result=True)
        if loaded is None:
            data: Dict[str, Any] = {}
        elif isinstance(loaded, dict):
            data = loaded
        else:
            raise ValueError(f"Manifest {mp} must be a YAML mapping, got {type(loaded).__name__}")

        def _dict_section(key: str) -> Dict[str, Any]:
            val = data.get(key)
            if not isinstance(val, dict):
                val = {}
                data[key] = val
            return val

        def _list_section(raw_val: Any) -> List[Any]:
            if isinstance(raw_val, list):
                return list(raw_val)
            return []

        proj = _dict_section("project")
        root_raw = proj.get("root") or str(mp.parent)
        root = Path(str(root_raw))
        if not root.is_absolute():
            root = (mp.parent / root).resolve()

        sp_raw = proj.get("solver_plugins") if proj.get("solver_plugins") is not None else data.get("solver_plugins")
        mod_raw = proj.get("modules") if proj.get("modules") is not None else data.get("modules")
        return cls(
            project_id=str(proj.get("id") or mp.parent.name),
            name=str(proj.get("name") or mp.parent.name),
            domain=str(proj.get("domain") or "general"),
            version=str(proj.get("version") if proj.get("version") is not None else "0.1"),
            manifest_path=mp,
            project_root=root,
            description=str(proj.get("description") or ""),
            domain_blueprint=(proj.get("domain_blueprint") or data.get("domain_blueprint") or None),
            solver_plugins=[str(x) for x in _list_section(sp_raw) if x],
            modules=[str(x) for x in _list_section(mod_raw) if x],
            bom_specs=[x for x in _list_section(data.get("bom_specs")) if isinstance(x, dict)],
            requirements=_dict_section("requirements"),
            mechanical=_dict_section("mechanical"),
            electronics=_dict_section("electronics"),
            software=_dict_section("software"),
            harness=_dict_section("harness"),
            thermal=_dict_section("thermal"),
            fluids=_dict_section("fluids"),
            tolerance=_dict_section("tolerance"),
            bom_staging=_dict_section("bom_staging"),
            visuals=[x for x in _list_section(data.get("visuals")) if isinstance(x, dict)],
            raw=data,
        )


_KNOWN_MANIFEST_TOP_KEYS = frozenset({
    "project",
    "domain_blueprint",
    "solver_plugins",
    "modules",
    "bom_specs",
    "requirements",
    "mechanical",
    "electronics",
    "software",
    "harness",
    "thermal",
    "fluids",
    "tolerance",
    "bom_staging",
    "visuals",
    "propeller",
    "motion",
    "views",
    "parts",
    "notes",
    "meta",
    "metadata",
})

_DICT_SECTIONS = (
    "project",
    "requirements",
    "mechanical",
    "electronics",
    "software",
    "harness",
    "thermal",
    "fluids",
    "tolerance",
    "bom_staging",
)

_VALID_REQ_OPERATORS = frozenset({">=", "<=", ">", "<", "==", "!="})
_VALID_REQ_STATUSES = frozenset({"fixed", "flexible", "open"})


def validate_manifest(design_or_path: "DesignIR | str | Path") -> Dict[str, Any]:
    """Validate a `system.yaml` manifest (or loaded `DesignIR`) and return structured errors and warnings."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    def _err(code: str, path: str, message: str) -> None:
        errors.append({"code": code, "path": path, "message": message})

    def _warn(code: str, path: str, message: str) -> None:
        warnings.append({"code": code, "path": path, "message": message})

    raw_doc: Optional[Dict[str, Any]] = None
    design: Optional[DesignIR] = None

    if isinstance(design_or_path, DesignIR):
        design = design_or_path
        mp = design.manifest_path
        if mp and mp.is_file():
            try:
                parsed = fast_yaml.load_yaml_file(mp, copy_result=False)
                if isinstance(parsed, dict):
                    raw_doc = parsed
                elif parsed is not None:
                    _err("INVALID_ROOT", "system.yaml", f"Root YAML must be a mapping, got {type(parsed).__name__}.")
            except Exception as exc:
                _err("YAML_PARSE_ERROR", str(mp), f"Failed to parse YAML: {exc}")
        if raw_doc is None:
            raw_doc = design.raw if isinstance(design.raw, dict) else {}
    else:
        mp = Path(design_or_path).resolve()
        if mp.is_dir():
            mp = mp / "system.yaml"
        if not mp.is_file():
            _err("MANIFEST_NOT_FOUND", str(mp), f"Manifest file not found: {mp}")
            return {
                "valid": False,
                "manifest_path": str(mp),
                "project_id": "",
                "domain": "",
                "errors": errors,
                "warnings": warnings,
            }
        try:
            parsed = fast_yaml.load_yaml_file(mp, copy_result=False)
        except Exception as exc:
            _err("YAML_PARSE_ERROR", str(mp), f"Failed to parse YAML: {exc}")
            return {
                "valid": False,
                "manifest_path": str(mp),
                "project_id": "",
                "domain": "",
                "errors": errors,
                "warnings": warnings,
            }
        if parsed is None:
            raw_doc = {}
            _warn("EMPTY_MANIFEST", str(mp), "Manifest file is empty.")
        elif not isinstance(parsed, dict):
            _err("INVALID_ROOT", str(mp), f"Root YAML must be a mapping, got {type(parsed).__name__}.")
            return {
                "valid": False,
                "manifest_path": str(mp),
                "project_id": "",
                "domain": "",
                "errors": errors,
                "warnings": warnings,
            }
        else:
            raw_doc = parsed
        try:
            design = DesignIR.load(mp)
        except Exception as exc:
            _err("LOAD_ERROR", str(mp), str(exc))
            return {
                "valid": False,
                "manifest_path": str(mp),
                "project_id": "",
                "domain": "",
                "errors": errors,
                "warnings": warnings,
            }

    # Check raw section types before coercion masked them
    for sec in _DICT_SECTIONS:
        if sec in raw_doc and raw_doc[sec] is not None and not isinstance(raw_doc[sec], dict):
            _err("INVALID_SECTION_TYPE", sec, f"Section `{sec}` must be a mapping, got {type(raw_doc[sec]).__name__}.")

    for top_k in sorted(raw_doc.keys()):
        if top_k not in _KNOWN_MANIFEST_TOP_KEYS:
            _warn("UNKNOWN_TOP_KEY", str(top_k), f"Unrecognized top-level key `{top_k}` in system.yaml.")

    proj_raw = raw_doc.get("project") if isinstance(raw_doc.get("project"), dict) else {}
    if not str(proj_raw.get("id") or "").strip():
        _warn("MISSING_PROJECT_ID", "project.id", "Missing `project.id`; falling back to directory name.")
    if not str(proj_raw.get("name") or "").strip():
        _warn("MISSING_PROJECT_NAME", "project.name", "Missing `project.name`; falling back to directory name.")

    # Validate domain / domain_blueprint resolution
    try:
        from env_core.coverage import load_domain_blueprint

        target_dom = str(design.domain_blueprint or design.domain or "general")
        load_domain_blueprint(target_dom, project_root=design.project_root)
    except FileNotFoundError as exc:
        _err("UNKNOWN_DOMAIN", "project.domain", str(exc))
    except Exception as exc:
        _err("BLUEPRINT_ERROR", "project.domain_blueprint", f"Failed to load domain blueprint: {exc}")

    # Validate declared solver_plugins exist
    for idx, sp in enumerate(design.solver_plugins):
        p = design.resolve_path(sp)
        if not p.is_file():
            _err("MISSING_SOLVER_PLUGIN", f"project.solver_plugins[{idx}]", f"Solver plugin not found: {sp}")

    # Validate mechanical paths
    mech = design.mechanical or {}
    for mk in ("assembly_sc", "full_assembly_sc", "shared_assembly_sc", "retention_config", "cavity_config"):
        if mech.get(mk):
            p = design.resolve_path(str(mech[mk]))
            if not p.is_file():
                _warn("MISSING_FILE", f"mechanical.{mk}", f"Referenced file does not exist: {mech[mk]}")
    if "part_files" in mech:
        if not isinstance(mech["part_files"], list):
            _err("INVALID_TYPE", "mechanical.part_files", "`mechanical.part_files` must be a list of file paths.")
        else:
            for idx, pf in enumerate(mech["part_files"]):
                p = design.resolve_path(str(pf))
                if not p.is_file():
                    _warn("MISSING_FILE", f"mechanical.part_files[{idx}]", f"Part file does not exist: {pf}")

    # Validate electronics paths
    elec = design.electronics or {}
    boards = elec.get("boards")
    elec_entries: List[tuple[str, Dict[str, Any]]] = [("electronics", elec)]
    if boards is not None:
        if not isinstance(boards, list):
            _err("INVALID_TYPE", "electronics.boards", "`electronics.boards` must be a list.")
        else:
            for idx, b in enumerate(boards):
                if isinstance(b, dict):
                    elec_entries.append((f"electronics.boards[{idx}]", b))
                else:
                    _err("INVALID_TYPE", f"electronics.boards[{idx}]", "Board entry must be a mapping.")
    for prefix, e_cfg in elec_entries:
        for ek in ("kicad_sch", "kicad_pcb"):
            if e_cfg.get(ek):
                p = design.resolve_path(str(e_cfg[ek]))
                if not p.is_file():
                    _warn("MISSING_FILE", f"{prefix}.{ek}", f"Referenced KiCad file does not exist: {e_cfg[ek]}")

    # Validate custom_requirements structure
    reqs = design.requirements or {}
    creqs = reqs.get("custom_requirements")
    if creqs is not None:
        if not isinstance(creqs, list):
            _err("INVALID_TYPE", "requirements.custom_requirements", "`custom_requirements` must be a list.")
        else:
            seen_ids: set[str] = set()
            for idx, r in enumerate(creqs):
                rpath = f"requirements.custom_requirements[{idx}]"
                if not isinstance(r, dict):
                    _err("INVALID_REQUIREMENT", rpath, "Each custom requirement must be a mapping.")
                    continue
                rid = str(r.get("id") or r.get("name") or "").strip()
                if not rid:
                    _err("MISSING_REQ_ID", rpath, "Custom requirement is missing `id` and `name`.")
                else:
                    if rid.lower() in seen_ids:
                        _err("DUPLICATE_REQ_ID", rpath, f"Duplicate requirement ID `{rid}`.")
                    seen_ids.add(rid.lower())
                op = r.get("operator")
                if op is not None and str(op).strip() not in _VALID_REQ_OPERATORS:
                    _err("INVALID_OPERATOR", f"{rpath}.operator", f"Invalid operator {op!r}; expected one of {sorted(_VALID_REQ_OPERATORS)}.")
                st = r.get("status")
                if st is not None and str(st).strip().lower() not in _VALID_REQ_STATUSES:
                    _err("INVALID_STATUS", f"{rpath}.status", f"Invalid status {st!r}; expected fixed, flexible, or open.")
                if r.get("value") is None and not str(r.get("target") or "").strip():
                    _warn("MISSING_TARGET", rpath, f"Requirement `{rid or idx}` has neither numeric `value` nor text `target`.")

    # Validate tolerance numeric sanity
    tol = design.tolerance or {}
    if "n_samples" in tol:
        try:
            ns = int(tol["n_samples"])
            if ns <= 0:
                _err("INVALID_VALUE", "tolerance.n_samples", "`tolerance.n_samples` must be > 0.")
        except (TypeError, ValueError):
            _err("INVALID_VALUE", "tolerance.n_samples", "`tolerance.n_samples` must be an integer.")
    if "target_yield_pct" in tol:
        try:
            ty = float(tol["target_yield_pct"])
            if not (0.0 < ty <= 100.0):
                _err("INVALID_VALUE", "tolerance.target_yield_pct", "`tolerance.target_yield_pct` must be in (0, 100].")
        except (TypeError, ValueError):
            _err("INVALID_VALUE", "tolerance.target_yield_pct", "`tolerance.target_yield_pct` must be numeric.")

    return {
        "valid": len(errors) == 0,
        "manifest_path": str(design.manifest_path),
        "project_id": design.project_id,
        "domain": design.domain,
        "errors": errors,
        "warnings": warnings,
    }
