"""Universal CAD Adapter Bridge Solver (`solvers.cad_bridge`).

Dispatches CAD-level checks (`mech.sketch_hygiene`, `mech.dfm_lint`, `mech.mate_continuity`,
`mech.retention_graph`, `mech.assembly_sequence`, `mech.parametric_adapt`, `mech.fea_static_contact`)
through the active `CADAdapter` resolved from `cad_adapters` (`solidcraft`, `step_stl`, or a
contributor/project-supplied CAD adapter plugin).
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from cad_adapters import resolve_cad_adapter
from env_core.registry import REGISTRY
from env_core.schema import DesignIR, GradeCard, Tier


@REGISTRY.register(
    solver_id="cad_bridge",
    check_ids=[
        "mech.sketch_hygiene",
        "mech.dfm_lint",
        "mech.mate_continuity",
        "mech.retention_graph",
        "mech.assembly_sequence",
        "mech.parametric_adapt",
        "mech.fea_static_contact",
    ],
    tier=Tier.T1_LIVE_GEOM,
    description="Bridges the active CAD platform adapter (SolidCraft, STEP/STL, or custom plugin) into GradeCards.",
)
def run_cad_bridge(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    adapter = resolve_cad_adapter(design)
    return adapter.run_cad_checks(design, out_dir)
