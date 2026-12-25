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
import yaml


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
        data = yaml.safe_load(mp.read_text(encoding="utf-8")) or {}
        proj = data.get("project", {})
        root_raw = proj.get("root", str(mp.parent))
        root = Path(root_raw)
        if not root.is_absolute():
            root = (mp.parent / root).resolve()
        return cls(
            project_id=proj.get("id", mp.parent.name),
            name=proj.get("name", mp.parent.name),
            domain=proj.get("domain", "general"),
            version=str(proj.get("version", "0.1")),
            manifest_path=mp,
            project_root=root,
            description=proj.get("description", ""),
            domain_blueprint=proj.get("domain_blueprint") or data.get("domain_blueprint"),
            solver_plugins=list(proj.get("solver_plugins") or data.get("solver_plugins") or []),
            modules=list(proj.get("modules") or data.get("modules") or []),
            bom_specs=list(data.get("bom_specs") or []),
            requirements=data.get("requirements", {}),
            mechanical=data.get("mechanical", {}),
            electronics=data.get("electronics", {}),
            software=data.get("software", {}),
            harness=data.get("harness", {}),
            thermal=data.get("thermal", {}),
            fluids=data.get("fluids", {}),
            tolerance=data.get("tolerance", {}),
            bom_staging=data.get("bom_staging", {}),
            visuals=data.get("visuals", []),
            raw=data,
        )
