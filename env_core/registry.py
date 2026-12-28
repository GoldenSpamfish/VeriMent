"""Solver Plugin Registry, Tier-Gated DAG Orchestrator, and Content-Hash Cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import copy
from dataclasses import dataclass
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

# External-tool or shared-adapter solvers that must remain serialized
_SERIAL_SOLVER_IDS = frozenset({
    "eda_kicad_spice",
    "cad_bridge",
    "calculix_fea",
    "openfoam_drag",
})

_PYPLOT_GUARD_LOCK = threading.Lock()
_PYPLOT_GUARD_DEPTH = 0
_PYPLOT_ORIG: Dict[str, Any] = {}


@contextmanager
def _guarded_pyplot() -> Iterator[None]:
    """Serialize Matplotlib pyplot/Figure.savefig globals while worker threads run solver math in parallel."""
    global _PYPLOT_GUARD_DEPTH
    from env_core.plot_style import _PLOT_LOCK

    plt_mod = sys.modules.get("matplotlib.pyplot")
    fig_mod = sys.modules.get("matplotlib.figure")
    wrapped = False
    with _PYPLOT_GUARD_LOCK:
        if _PYPLOT_GUARD_DEPTH == 0 and plt_mod is not None:
            for attr in ("subplots", "figure", "close"):
                orig = getattr(plt_mod, attr, None)
                if callable(orig):
                    _PYPLOT_ORIG[f"plt.{attr}"] = orig

                    def _make_locked(fn: Any) -> Any:
                        def _locked(*args: Any, **kwargs: Any) -> Any:
                            with _PLOT_LOCK:
                                return fn(*args, **kwargs)
                        return _locked

                    setattr(plt_mod, attr, _make_locked(orig))
            if fig_mod is not None and hasattr(fig_mod, "Figure"):
                orig_save = getattr(fig_mod.Figure, "savefig", None)
                if callable(orig_save):
                    _PYPLOT_ORIG["Figure.savefig"] = orig_save

                    def _locked_save(self: Any, *args: Any, **kwargs: Any) -> Any:
                        with _PLOT_LOCK:
                            return orig_save(self, *args, **kwargs)

                    fig_mod.Figure.savefig = _locked_save
            wrapped = True
        if wrapped or _PYPLOT_GUARD_DEPTH > 0:
            _PYPLOT_GUARD_DEPTH += 1
    try:
        yield
    finally:
        with _PYPLOT_GUARD_LOCK:
            if wrapped or _PYPLOT_GUARD_DEPTH > 0:
                _PYPLOT_GUARD_DEPTH = max(0, _PYPLOT_GUARD_DEPTH - 1)
                if _PYPLOT_GUARD_DEPTH == 0 and _PYPLOT_ORIG:
                    if plt_mod is not None:
                        for attr in ("subplots", "figure", "close"):
                            k = f"plt.{attr}"
                            if k in _PYPLOT_ORIG:
                                setattr(plt_mod, attr, _PYPLOT_ORIG[k])
                    if fig_mod is not None and "Figure.savefig" in _PYPLOT_ORIG:
                        fig_mod.Figure.savefig = _PYPLOT_ORIG["Figure.savefig"]
                    _PYPLOT_ORIG.clear()


def _json_default(obj: Any) -> Any:
    """Safely convert numpy scalars/arrays to native JSON types."""
    if hasattr(obj, "item"):
        return obj.item()
    if hasattr(obj, "tolist"):
        return obj.tolist()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


SolverFn = Callable[[DesignIR, Path], List[GradeCard]]
FastSkipFn = Callable[[DesignIR, Path], Optional[List[GradeCard]]]

_CARD_CACHE_LOCK = threading.Lock()
_CARD_CACHE: Dict[str, Tuple[int, int, List[GradeCard]]] = {}
_SIG_CACHE: Dict[str, Tuple[int, int, str]] = {}
_MAX_CARD_CACHE = 512
_MAX_SIG_CACHE = 256


def _clone_grade_card(card: GradeCard, *, cached: bool = True) -> GradeCard:
    """Return an isolated copy of a cached GradeCard so callers cannot mutate cache state."""
    return GradeCard(
        check_id=card.check_id,
        title=card.title,
        discipline=card.discipline,
        tier=card.tier,
        status=card.status,
        summary=card.summary,
        solver=card.solver,
        backend=card.backend,
        margin=card.margin,
        confidence_note=card.confidence_note,
        elapsed_s=card.elapsed_s,
        cache_key=card.cache_key,
        cached=cached,
        timestamp_utc=card.timestamp_utc,
        metrics=[
            Metric(
                name=m.name,
                value=m.value,
                unit=m.unit,
                limit=m.limit,
                margin=m.margin,
                status=m.status,
            )
            for m in card.metrics
        ],
        culprits=[
            Culprit(
                entity=c.entity,
                message=c.message,
                severity=c.severity,
                location_xyz_mm=list(c.location_xyz_mm) if c.location_xyz_mm is not None else None,
                suggested_fix=c.suggested_fix,
                contribution_pct=c.contribution_pct,
            )
            for c in card.culprits
        ],
        artifacts=[
            ArtifactRef(label=a.label, path=a.path, kind=a.kind)
            for a in card.artifacts
        ],
        raw=copy.deepcopy(card.raw) if card.raw else {},
    )


def _read_cached_cards(cache_file: Path) -> Optional[List[GradeCard]]:
    """Read cached solver GradeCards using an in-process `(path, mtime_ns, size)` cache."""
    key = str(cache_file)
    try:
        st = os.stat(key)
    except OSError:
        return None
    mtime_ns, size = st.st_mtime_ns, st.st_size
    with _CARD_CACHE_LOCK:
        hit = _CARD_CACHE.get(key)
        if hit is not None and hit[0] == mtime_ns and hit[1] == size:
            return [_clone_grade_card(c, cached=True) for c in hit[2]]
    try:
        cached_raw = json.loads(cache_file.read_text(encoding="utf-8"))
        loaded = [GradeCard.from_dict(c) for c in cached_raw]
    except Exception:
        return None
    stored = [_clone_grade_card(c, cached=True) for c in loaded]
    with _CARD_CACHE_LOCK:
        if len(_CARD_CACHE) >= _MAX_CARD_CACHE:
            _CARD_CACHE.pop(next(iter(_CARD_CACHE)))
        _CARD_CACHE[key] = (mtime_ns, size, stored)
    return [_clone_grade_card(c, cached=True) for c in stored]


def _write_cached_cards(cache_file: Path, cards: List[GradeCard]) -> None:
    """Persist solver GradeCards to disk and populate the in-process card cache."""
    cache_file.write_text(
        json.dumps([c.to_dict() for c in cards], indent=2, default=_json_default),
        encoding="utf-8",
    )
    key = str(cache_file)
    try:
        st = os.stat(key)
    except OSError:
        return
    stored = [_clone_grade_card(c, cached=True) for c in cards]
    with _CARD_CACHE_LOCK:
        if len(_CARD_CACHE) >= _MAX_CARD_CACHE:
            _CARD_CACHE.pop(next(iter(_CARD_CACHE)))
        _CARD_CACHE[key] = (st.st_mtime_ns, st.st_size, stored)


def _read_sig_cached(sig_file: Path) -> Optional[str]:
    key = str(sig_file)
    try:
        st = os.stat(key)
    except OSError:
        return None
    mtime_ns, size = st.st_mtime_ns, st.st_size
    with _CARD_CACHE_LOCK:
        hit = _SIG_CACHE.get(key)
        if hit is not None and hit[0] == mtime_ns and hit[1] == size:
            return hit[2]
    try:
        val = sig_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    with _CARD_CACHE_LOCK:
        if len(_SIG_CACHE) >= _MAX_SIG_CACHE:
            _SIG_CACHE.pop(next(iter(_SIG_CACHE)))
        _SIG_CACHE[key] = (mtime_ns, size, val)
    return val


def _write_sig_cached(sig_file: Path, sig: str) -> None:
    try:
        sig_file.write_text(sig, encoding="utf-8")
        key = str(sig_file)
        st = os.stat(key)
        with _CARD_CACHE_LOCK:
            if len(_SIG_CACHE) >= _MAX_SIG_CACHE:
                _SIG_CACHE.pop(next(iter(_SIG_CACHE)))
            _SIG_CACHE[key] = (st.st_mtime_ns, st.st_size, sig)
    except OSError:
        pass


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
    fast_skip: Optional[FastSkipFn] = None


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
        fast_skip: Optional[FastSkipFn] = None,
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
            fast_skip=fast_skip,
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
        max_workers: Optional[int] = None,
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
        seen_eda_dirs: set[Path] = set()
        for e_cfg in elec_entries:
            for ek in ("erc_report", "drc_report", "ngspice_summary", "kicad_sch", "kicad_pcb"):
                if ek in e_cfg and e_cfg[ek]:
                    p = design.resolve_path(e_cfg[ek])
                    tracked_files.append(p)
                    pdir = p.parent
                    if pdir not in seen_eda_dirs and pdir.exists():
                        seen_eda_dirs.add(pdir)
                        tracked_files.extend(sorted(pdir.glob("*.kicad_sch")))
                        tracked_files.extend(sorted(pdir.glob("*.kicad_pcb")))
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
        tracked_files = [p for p in dict.fromkeys(tracked_files) if p.is_file()]

        # Taken before the run, so CAD edited while checks are running counts as changed
        cad_seen = {rel: check_freshness._sha(p) for rel, p in cad_file_map.items()}
        base_hash = design.content_hash(extra_files=tracked_files)

        eligible_specs = [
            spec
            for spec in self.all_specs()
            if int(spec.tier) <= max_tier and (selected is None or spec.solver_id in selected)
        ]
        results_by_idx: Dict[int, List[GradeCard]] = {}
        parallel_jobs: List[Tuple[int, SolverSpec, str, Path]] = []
        serial_jobs: List[Tuple[int, SolverSpec, str, Path]] = []
        any_cache_miss = False

        for idx, spec in enumerate(eligible_specs):
            # Zero-import deterministic fast-skip for lazily registered solvers whose inputs are absent
            fast_cards: Optional[List[GradeCard]] = None
            if spec.fn is None and spec.fast_skip is not None:
                try:
                    fast_cards = spec.fast_skip(design, out_dir)
                except Exception:
                    fast_cards = None
                if fast_cards is not None and not fast_cards:
                    results_by_idx[idx] = []
                    continue

            ckey = hashlib.sha256(f"{base_hash}:{spec.solver_id}:v2".encode("utf-8")).hexdigest()[:16]
            cache_file = cache_dir / f"{spec.solver_id}_{ckey}.json"

            if use_cache and not force:
                loaded = _read_cached_cards(cache_file)
                if loaded is not None and not (spec.requires_backend and any(c.status == Status.SKIPPED for c in loaded)):
                    results_by_idx[idx] = loaded
                    continue

            if fast_cards is not None:
                any_cache_miss = True
                for c in fast_cards:
                    c.cache_key = ckey
                    c.cached = False
                if use_cache and not (spec.requires_backend and any(c.status == Status.SKIPPED for c in fast_cards)):
                    _write_cached_cards(cache_file, fast_cards)
                results_by_idx[idx] = fast_cards
                continue

            any_cache_miss = True
            is_parallel_safe = (
                spec.tier in (Tier.T0_ANALYTICAL, Tier.T1_LIVE_GEOM)
                and not spec.requires_backend
                and spec.solver_id not in _SERIAL_SOLVER_IDS
            )
            if is_parallel_safe:
                parallel_jobs.append((idx, spec, ckey, cache_file))
            else:
                serial_jobs.append((idx, spec, ckey, cache_file))

        def _error_cards(spec: SolverSpec, exc: Exception, dt: float) -> List[GradeCard]:
            cids = list(spec.check_ids) if spec.check_ids else [spec.solver_id]
            return [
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
                for cid in cids
            ]

        def _execute_resolved(resolved: SolverSpec, ckey: str, cache_file: Path) -> List[GradeCard]:
            t0 = time.perf_counter()
            try:
                assert resolved.fn is not None
                produced = resolved.fn(design, out_dir)
                dt = time.perf_counter() - t0
                for c in produced:
                    if c.elapsed_s <= 0.0:
                        c.elapsed_s = dt / max(len(produced), 1)
                    c.cache_key = ckey
                    c.cached = False
                # Skipped because Docker or another machine was off: that can change without the design changing
                if use_cache and not (resolved.requires_backend and any(c.status == Status.SKIPPED for c in produced)):
                    _write_cached_cards(cache_file, produced)
                return produced
            except Exception as exc:
                return _error_cards(resolved, exc, time.perf_counter() - t0)

        # Pre-resolve lazy solver modules on main thread before parallel execution
        resolved_parallel: List[Tuple[int, SolverSpec, str, Path]] = []
        for idx, spec, ckey, cache_file in parallel_jobs:
            t0 = time.perf_counter()
            try:
                resolved = self._resolve_spec(spec)
            except Exception as exc:
                results_by_idx[idx] = _error_cards(spec, exc, time.perf_counter() - t0)
                continue
            if resolved is not None and resolved.fn is not None:
                resolved_parallel.append((idx, resolved, ckey, cache_file))

        eff_workers = min(4, os.cpu_count() or 2) if max_workers is None else max(1, int(max_workers))
        if eff_workers > 1 and len(resolved_parallel) > 1:
            with _guarded_pyplot():
                with ThreadPoolExecutor(max_workers=min(eff_workers, len(resolved_parallel))) as pool:
                    fut_to_idx = {
                        pool.submit(_execute_resolved, resolved, ckey, cache_file): idx
                        for idx, resolved, ckey, cache_file in resolved_parallel
                    }
                    for fut in as_completed(fut_to_idx):
                        results_by_idx[fut_to_idx[fut]] = fut.result()
        else:
            for idx, resolved, ckey, cache_file in resolved_parallel:
                results_by_idx[idx] = _execute_resolved(resolved, ckey, cache_file)

        for idx, spec, ckey, cache_file in serial_jobs:
            t0 = time.perf_counter()
            try:
                resolved = self._resolve_spec(spec)
            except Exception as exc:
                results_by_idx[idx] = _error_cards(spec, exc, time.perf_counter() - t0)
                continue
            if resolved is not None and resolved.fn is not None:
                results_by_idx[idx] = _execute_resolved(resolved, ckey, cache_file)

        for idx in range(len(eligible_specs)):
            if idx in results_by_idx:
                cards.extend(results_by_idx[idx])

        # Save aggregated cards JSON (skip redundant rewrite when all cards were cache hits and existing file matches)
        cards_path = out_dir / cards_filename
        sig_name = hashlib.sha256(cards_filename.encode("utf-8")).hexdigest()[:12]
        cards_sig_file = cache_dir / f".cards_{sig_name}.sig"
        cards_sig = hashlib.sha256(
            json.dumps(
                [(c.check_id, c.cache_key, c.timestamp_utc, c.status.value) for c in cards],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:24]
        skip_write = False
        if not any_cache_miss and cards_path.is_file():
            if _read_sig_cached(cards_sig_file) == cards_sig:
                skip_write = True
        if not skip_write:
            cards_path.write_text(
                json.dumps([c.to_dict() for c in cards], indent=2, default=_json_default),
                encoding="utf-8",
            )
            _write_sig_cached(cards_sig_file, cards_sig)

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
