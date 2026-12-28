"""Solver Plugin Registry, Tier-Gated DAG Orchestrator, and Content-Hash Cache."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from env_core.schema import DesignIR, GradeCard, Status, Tier


def _json_default(obj: Any) -> Any:
    """Safely convert numpy scalars/arrays to native JSON types."""
    if hasattr(obj, "item"):
        return obj.item()
    if hasattr(obj, "tolist"):
        return obj.tolist()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


SolverFn = Callable[[DesignIR, Path], List[GradeCard]]


@dataclass
class SolverSpec:
    solver_id: str
    fn: Optional[SolverFn]
    check_ids: Sequence[str]
    tier: Tier
    requires_backend: Optional[str] = None
    description: str = ""
    module_path: Optional[str] = None
    optional: bool = False


class SolverRegistry:
    def __init__(self) -> None:
        self._solvers: Dict[str, SolverSpec] = {}
        self._check_to_solver: Dict[str, str] = {}
        self._loaded_plugin_paths: set[str] = set()

    def load_project_plugins(self, design: DesignIR) -> List[str]:
        """Dynamically import project-local solver plugins declared in `project.solver_plugins`."""
        loaded: List[str] = []
        if not design.solver_plugins:
            return loaded
        proj_root_str = str(design.project_root.resolve())
        if proj_root_str not in sys.path:
            sys.path.insert(0, proj_root_str)
        for rel in design.solver_plugins:
            fp = design.resolve_path(rel)
            if not fp.exists() or not fp.is_file():
                continue
            key = str(fp.resolve())
            if key in self._loaded_plugin_paths:
                loaded.append(key)
                continue
            mod_name = f"veriment_proj_plugin_{design.project_id}_{fp.stem}"
            spec = importlib.util.spec_from_file_location(mod_name, key)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                self._loaded_plugin_paths.add(key)
                loaded.append(key)
        return loaded

    def register(
        self,
        solver_id: str,
        check_ids: Sequence[str],
        tier: Tier,
        requires_backend: Optional[str] = None,
        description: str = "",
    ) -> Callable[[SolverFn], SolverFn]:
        def _decorator(fn: SolverFn) -> SolverFn:
            spec = SolverSpec(
                solver_id=solver_id,
                fn=fn,
                check_ids=tuple(check_ids),
                tier=tier,
                requires_backend=requires_backend,
                description=description,
            )
            self._solvers[solver_id] = spec
            for cid in check_ids:
                self._check_to_solver[cid] = solver_id
            return fn
        return _decorator

    def register_lazy(
        self,
        solver_id: str,
        check_ids: Sequence[str],
        tier: Tier,
        module_path: str,
        *,
        requires_backend: Optional[str] = None,
        description: str = "",
        optional: bool = False,
    ) -> None:
        """Register a solver's metadata without importing heavy dependencies until needed."""
        existing = self._solvers.get(solver_id)
        if existing is not None and existing.fn is not None:
            return
        spec = SolverSpec(
            solver_id=solver_id,
            fn=None,
            check_ids=tuple(check_ids),
            tier=tier,
            requires_backend=requires_backend,
            description=description,
            module_path=module_path,
            optional=optional,
        )
        self._solvers[solver_id] = spec
        for cid in check_ids:
            self._check_to_solver.setdefault(cid, solver_id)

    def _resolve_spec(self, spec: SolverSpec) -> Optional[SolverSpec]:
        """Materialize a lazily-registered solver on first execution."""
        if spec.fn is not None:
            return spec
        if not spec.module_path:
            raise RuntimeError(f"Solver '{spec.solver_id}' has neither a callable nor a module_path.")
        try:
            importlib.import_module(spec.module_path)
        except ImportError:
            if spec.optional:
                self._solvers.pop(spec.solver_id, None)
                for cid in spec.check_ids:
                    if self._check_to_solver.get(cid) == spec.solver_id:
                        self._check_to_solver.pop(cid, None)
                return None
            raise
        resolved = self._solvers.get(spec.solver_id)
        if resolved is None or resolved.fn is None:
            raise RuntimeError(
                f"Lazy solver module '{spec.module_path}' did not register solver_id='{spec.solver_id}'."
            )
        return resolved

    def get(self, solver_id: str) -> SolverSpec:
        spec = self._solvers[solver_id]
        resolved = self._resolve_spec(spec)
        if resolved is None:
            raise KeyError(solver_id)
        return resolved

    def all_specs(self) -> List[SolverSpec]:
        return sorted(self._solvers.values(), key=lambda s: (int(s.tier), s.solver_id))

    def has_solver_for(self, check_id: str) -> bool:
        return check_id in self._check_to_solver

    def solvers_for_checks(self, check_ids: Iterable[str]) -> List[str]:
        """Resolve unique registered solver IDs needed to evaluate a given subset of check IDs."""
        out: List[str] = []
        seen: set[str] = set()
        for cid in check_ids:
            sid = self._check_to_solver.get(cid)
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
        return out

    def run_all(
        self,
        design: DesignIR,
        out_dir: Path,
        *,
        max_tier: int = 2,
        only_solvers: Optional[Iterable[str]] = None,
        use_cache: bool = True,
        force: bool = False,
        cards_filename: str = "grade_cards.json",
    ) -> List[GradeCard]:
        out_dir.mkdir(parents=True, exist_ok=True)
        cache_dir = out_dir / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        selected = set(only_solvers) if only_solvers is not None else None
        cards: List[GradeCard] = []

        self.load_project_plugins(design)

        from env_core import check_freshness

        # Collect all referenced CAD, KiCad, lockfile, evidence, CFD, report & plugin files so cache auto-invalidates on ANY edit!
        tracked_files: List[Path] = []
        if design.domain_blueprint:
            tracked_files.append(design.resolve_path(design.domain_blueprint))
        for sp_rel in (design.solver_plugins or []):
            tracked_files.append(design.resolve_path(sp_rel))
        lock_fp = design.manifest_path.parent / "requirements.lock.json"
        if lock_fp.exists():
            tracked_files.append(lock_fp)
        ev_fp = design.project_root / "evidence.yaml"
        if ev_fp.exists():
            tracked_files.append(ev_fp)
        mech = design.mechanical or {}
        if "assembly_sc" in mech and mech["assembly_sc"]:
            tracked_files.append(design.resolve_path(mech["assembly_sc"]))
        for cfg_k in ("retention_config", "cavity_config"):
            if cfg_k in mech and mech[cfg_k]:
                tracked_files.append(design.resolve_path(mech[cfg_k]))
        for pf in mech.get("part_files", []):
            tracked_files.append(design.resolve_path(pf))
        for rp in (mech.get("reports") or {}).values():
            if rp:
                tracked_files.append(design.resolve_path(rp))
        # Include recursively linked .sc child parts so child edits invalidate solver caches
        cad_file_map = check_freshness.cad_files(design.project_root)
        tracked_files.extend(cad_file_map.values())
        elec = design.electronics or {}
        elec_entries = [elec]
        raw_boards = elec.get("boards")
        if isinstance(raw_boards, list):
            elec_entries.extend(b for b in raw_boards if isinstance(b, dict))
        for e_cfg in elec_entries:
            for ek in ("erc_report", "drc_report", "ngspice_summary", "kicad_sch", "kicad_pcb"):
                if ek in e_cfg and e_cfg[ek]:
                    p = design.resolve_path(e_cfg[ek])
                    tracked_files.append(p)
                    if p.parent.exists():
                        tracked_files.extend(sorted(p.parent.glob("*.kicad_sch")))
                        tracked_files.extend(sorted(p.parent.glob("*.kicad_pcb")))
        if "wire_lengths_json" in (design.harness or {}) and design.harness["wire_lengths_json"]:
            tracked_files.append(design.resolve_path(design.harness["wire_lengths_json"]))
        fluids_cfg = design.fluids or {}
        for fp_spec in fluids_cfg.get("force_plugins", []):
            rel = fp_spec["path"] if isinstance(fp_spec, dict) else fp_spec
            if rel:
                tracked_files.append(design.resolve_path(rel))
        cfd_cfg = fluids_cfg.get("cfd") if isinstance(fluids_cfg.get("cfd"), dict) else {}
        for cfd_k in ("hull_stl", "stl_path"):
            if cfd_cfg.get(cfd_k):
                tracked_files.append(design.resolve_path(cfd_cfg[cfd_k]))
        comp_stls = cfd_cfg.get("component_stls")
        if isinstance(comp_stls, dict):
            for sp in comp_stls.values():
                if sp:
                    tracked_files.append(design.resolve_path(sp))
        elif isinstance(comp_stls, list):
            for sp in comp_stls:
                if sp:
                    tracked_files.append(design.resolve_path(sp))
        # Include adversarial critic ledger candidate paths so ledger updates always invalidate solver caches
        raw_proj = design.raw.get("project") if isinstance(design.raw.get("project"), dict) else {}
        explicit_critic = raw_proj.get("critic_ledger") or (mech.get("reports") or {}).get("adversarial_critic_ledger")
        if explicit_critic:
            tracked_files.append(design.resolve_path(explicit_critic))
        for critic_rel in (
            "reports/adversarial_critic_ledger.json",
            "reports/env_dossier/adversarial_critic_ledger.json",
        ):
            tracked_files.append(design.project_root / critic_rel)
        tracked_files.append(out_dir / "adversarial_critic_ledger.json")
        # Include software.emulation / software.sitl report, plugin, binary, and source files
        sw_cfg = design.software or {}
        emul_cfgs = [c for c in (sw_cfg.get("emulation"), sw_cfg.get("sitl")) if isinstance(c, dict)]
        for ecfg in emul_cfgs:
            for sk in ("report_json", "plant_plugin", "parm_file", "firmware_binary", "elf_path", "hex_path"):
                if ecfg.get(sk):
                    tracked_files.append(design.resolve_path(str(ecfg[sk])))
            for lk in ("firmware_sources", "lua_scripts"):
                for item in (ecfg.get(lk) or []):
                    p = design.resolve_path(str(item))
                    if p.is_file():
                        tracked_files.append(p)
                    elif p.is_dir():
                        tracked_files.extend(sorted(c for c in p.rglob("*") if c.is_file()))
            em_target = str(ecfg.get("target") or "mcu_sim").strip().lower()
            if em_target != "mcu_sim":
                tracked_files.append(out_dir / f"{em_target}_report.json")
                tracked_files.append(out_dir / "sitl_report.json")
                tracked_files.append(out_dir / "emulation_report.json")
        # Include scripts/build_*.py and shared interfaces.yaml so critic freshness checks never serve stale cache
        scripts_dir = design.project_root / "scripts"
        if scripts_dir.exists():
            tracked_files.extend(sorted(scripts_dir.rglob("build_*.py")))
        for iface_cand in (design.project_root / "interfaces.yaml", design.project_root.parent / "interfaces.yaml"):
            if iface_cand.exists():
                tracked_files.append(iface_cand)
        tracked_files = list(dict.fromkeys(p for p in tracked_files if p.exists() and p.is_file()))

        # Taken before the run, so CAD edited while checks are running counts as changed
        cad_seen = {rel: check_freshness._sha(p) for rel, p in cad_file_map.items()}
        base_hash = design.content_hash(extra_files=tracked_files)

        for spec in self.all_specs():
            if int(spec.tier) > max_tier:
                continue
            if selected is not None and spec.solver_id not in selected:
                continue

            ckey = hashlib.sha256(f"{base_hash}:{spec.solver_id}:v2".encode("utf-8")).hexdigest()[:16]
            cache_file = cache_dir / f"{spec.solver_id}_{ckey}.json"

            if use_cache and not force and cache_file.exists():
                try:
                    cached_raw = json.loads(cache_file.read_text(encoding="utf-8"))
                    loaded = [GradeCard.from_dict(c) for c in cached_raw]
                    if not (spec.requires_backend and any(c.status == Status.SKIPPED for c in loaded)):
                        for c in loaded:
                            c.cached = True
                        cards.extend(loaded)
                        continue
                except Exception:
                    pass

            t0 = time.perf_counter()
            try:
                resolved = self._resolve_spec(spec)
                if resolved is None or resolved.fn is None:
                    continue
                produced = resolved.fn(design, out_dir)
                dt = time.perf_counter() - t0
                for c in produced:
                    if c.elapsed_s <= 0.0:
                        c.elapsed_s = dt / max(len(produced), 1)
                    c.cache_key = ckey
                    c.cached = False
                # Skipped because Docker or another machine was off: that can change without the design changing
                if use_cache and not (spec.requires_backend and any(c.status == Status.SKIPPED for c in produced)):
                    cache_file.write_text(
                        json.dumps([c.to_dict() for c in produced], indent=2, default=_json_default),
                        encoding="utf-8",
                    )
                cards.extend(produced)
            except Exception as exc:
                dt = time.perf_counter() - t0
                cids = list(spec.check_ids) if spec.check_ids else [spec.solver_id]
                for cid in cids:
                    cards.append(
                        GradeCard(
                            check_id=cid,
                            title=f"Solver Error: {spec.solver_id}",
                            discipline="system",
                            tier=spec.tier,
                            status=Status.ERROR,
                            summary=f"{type(exc).__name__}: {exc}",
                            solver=spec.solver_id,
                            elapsed_s=dt / max(len(cids), 1),
                        )
                    )

        # Save aggregated cards JSON
        (out_dir / cards_filename).write_text(
            json.dumps([c.to_dict() for c in cards], indent=2, default=_json_default),
            encoding="utf-8",
        )
        if cad_seen:
            fresh_ids = [
                c.check_id
                for c in cards
                if not c.cached and c.status not in (Status.ERROR, Status.SKIPPED, Status.UNVERIFIED)
            ]
            if fresh_ids:
                check_freshness.record(out_dir, cad_seen, fresh_ids)
        return cards


REGISTRY = SolverRegistry()
