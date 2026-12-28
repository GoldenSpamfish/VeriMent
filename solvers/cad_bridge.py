"""Universal CAD Adapter Bridge Solver (`solvers.cad_bridge`).

Dispatches CAD-level checks (`mech.sketch_hygiene`, `mech.dfm_lint`, `mech.mate_continuity`,
`mech.retention_graph`, `mech.assembly_sequence`, `mech.parametric_adapt`, `mech.fea_static_contact`,
`mech.sealed_cavity`) through the active `CADAdapter` resolved from `cad_adapters` (`solidcraft`,
`step_stl`, or a contributor/project-supplied CAD adapter plugin), with optional check-ID filtering
and exception isolation.
"""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from cad_adapters import resolve_cad_adapter
from env_core.registry import REGISTRY
from env_core.schema import Culprit, DesignIR, GradeCard, Status, Tier

CAD_BRIDGE_CHECK_IDS: Sequence[str] = (
    "mech.sketch_hygiene",
    "mech.dfm_lint",
    "mech.mate_continuity",
    "mech.retention_graph",
    "mech.assembly_sequence",
    "mech.parametric_adapt",
    "mech.fea_static_contact",
    "mech.sealed_cavity",
)


@REGISTRY.register(
    solver_id="cad_bridge",
    check_ids=list(CAD_BRIDGE_CHECK_IDS),
    tier=Tier.T1_LIVE_GEOM,
    description="Bridges the active CAD platform adapter (SolidCraft, STEP/STL, or custom plugin) into GradeCards.",
)
def run_cad_bridge(
    design: DesignIR,
    out_dir: Path,
    *,
    only_check_ids: Optional[Iterable[str]] = None,
) -> List[GradeCard]:
    t0 = time.perf_counter()
    wanted = set(only_check_ids) if only_check_ids is not None else None
    if wanted is None:
        mech = design.mechanical or {}
        raw_only = mech.get("_only_cad_checks")
        if raw_only:
            wanted = set(str(x) for x in raw_only)

    try:
        adapter = resolve_cad_adapter(design)
    except Exception as exc:
        target_ids = sorted(wanted) if wanted else [CAD_BRIDGE_CHECK_IDS[0]]
        return [
            GradeCard(
                check_id=cid,
                title=f"CAD Adapter Resolution ({cid})",
                discipline="structure",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.FAIL,
                summary=f"Failed to resolve CAD adapter for {cid}: {exc}",
                solver="solvers.cad_bridge",
                margin=-1.0,
                elapsed_s=time.perf_counter() - t0,
                culprits=[
                    Culprit(
                        entity="cad_adapter",
                        message=f"{type(exc).__name__}: {exc}",
                        severity=Status.FAIL,
                        suggested_fix="Check mechanical.cad_adapter and declared CAD part/assembly paths in system.yaml.",
                    )
                ],
            )
            for cid in target_ids
        ]

    # Forward `only_check_ids` if the resolved adapter supports targeted check execution
    supports_filter = False
    try:
        sig = inspect.signature(adapter.run_cad_checks)
        supports_filter = "only_check_ids" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        supports_filter = False

    try:
        if supports_filter and wanted is not None:
            cards = adapter.run_cad_checks(design, out_dir, only_check_ids=wanted)
        else:
            cards = adapter.run_cad_checks(design, out_dir)
    except Exception as exc:
        target_ids = sorted(wanted) if wanted else ["mech.cad_bridge"]
        return [
            GradeCard(
                check_id=cid,
                title=f"CAD Adapter Check Error ({cid})",
                discipline="structure",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.FAIL,
                summary=f"CAD adapter '{getattr(adapter, 'adapter_id', 'unknown')}' crashed during {cid}: {exc}",
                solver="solvers.cad_bridge",
                margin=-1.0,
                elapsed_s=time.perf_counter() - t0,
                culprits=[
                    Culprit(
                        entity=getattr(adapter, "adapter_id", "cad_adapter"),
                        message=f"{type(exc).__name__}: {exc}",
                        severity=Status.FAIL,
                        suggested_fix="Inspect CAD reports and source geometry for corruption or invalid JSON.",
                    )
                ],
            )
            for cid in target_ids
        ]

    if wanted is not None:
        cards = [c for c in cards if c.check_id in wanted]
    return cards

