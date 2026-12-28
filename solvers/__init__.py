"""Register all built-in domain-agnostic Veriment solver plugins (lazy by default)."""

from __future__ import annotations

import importlib
from typing import Optional, Tuple

from env_core.registry import REGISTRY
from env_core.schema import Tier


# (solver_id, module_path, check_ids, tier, requires_backend, optional, description)
_BUILTIN_SOLVERS: Tuple[Tuple[str, str, Tuple[str, ...], Tier, Optional[str], bool, str], ...] = (
    (
        "adversarial_critic_gate",
        "solvers.adversarial_critic_gate",
        ("sys.independent_adversarial_critic",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Audits the mandatory read-only Independent Adversarial Hardware Critic ledger (freshness, scope, evidence completeness, and 0 open CRITICAL defects).",
    ),
    (
        "analysis_situs_cnc",
        "solvers.analysis_situs_cnc",
        ("printer.cnc_machinability", "mech.cnc_machinability"),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "OCCT B-Rep / 3D mesh CNC machinability auditor (3-axis undercuts, internal pocket corners, min setups, thin walls).",
    ),
    (
        "cad_bridge",
        "solvers.cad_bridge",
        (
            "mech.sketch_hygiene",
            "mech.dfm_lint",
            "mech.mate_continuity",
            "mech.retention_graph",
            "mech.assembly_sequence",
            "mech.parametric_adapt",
            "mech.fea_static_contact",
        ),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Bridges the active CAD platform adapter (SolidCraft, STEP/STL, or custom plugin) into GradeCards.",
    ),
    (
        "calculix_fea",
        "solvers.calculix_fea",
        ("mech.fea_heavy_modal",),
        Tier.T2_HEAVY_SIM,
        "tier2_container",
        True,
        "Gmsh 3D tetrahedral meshing + CalculiX continuum static stress/deflection & modal eigenfrequency solver.",
    ),
    (
        "eda_kicad_spice",
        "solvers.eda_kicad",
        ("elec.kicad_erc_drc", "elec.conducted_emi_spice"),
        Tier.T1_LIVE_GEOM,
        "kicad_ngspice",
        False,
        "Runs live KiCad 10 schematic ERC & PCB DRC plus live parameterized ngspice.dll conducted EMI / stability / surge.",
    ),
    (
        "harness_power",
        "solvers.harness_power",
        ("elec.harness_power_flow",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Computes harness voltage drop, wire heating, ampacity margins, and fuse coordination from CAD wire lengths.",
    ),
    (
        "requirements_integrity",
        "solvers.integrity_audit",
        ("sys.requirements_integrity",),
        Tier.T0_ANALYTICAL,
        None,
        False,
        "Enforces hard domain engineering safety floors and detects loosened requirements vs `requirements.lock.json`.",
    ),
    (
        "artifact_provenance_audit",
        "solvers.integrity_audit",
        ("sys.artifact_provenance_and_consistency",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Audits report freshness against CAD/KiCad source timestamps, cross-domain physics conservation, and real CAD/KiCad ground-truth parity.",
    ),
    (
        "openfoam_drag",
        "solvers.openfoam_drag",
        ("rov.cfd_rans_drag", "fluids.cfd_rans_drag"),
        Tier.T2_HEAVY_SIM,
        "tier2_container",
        True,
        "Parallel OpenFOAM k-omega SST RANS drag, pressure/viscous split, per-component breakdown & wake diagnostics.",
    ),
    (
        "pcb_2d_em_si",
        "solvers.pcb_em_si",
        ("elec.pcb_3d_em_si",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Geometry-extracted 2D Laplace FEM cross-section EM, S21/TDR, PRBS-7 Eye, RPD, Via Stub, Crosstalk & PDN audit.",
    ),
    (
        "pcb_power_thermal",
        "solvers.pcb_physics",
        ("elec.pcb_power_thermal",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Geometry-extracted multi-layer DC IR-drop, via crowding, 2.5D thermal PDE, hot-loop L & HV clearance.",
    ),
    (
        "pressure_hull",
        "solvers.pressure_hull",
        ("rov.pressure_hull_buckling",),
        Tier.T0_ANALYTICAL,
        None,
        False,
        "Checks cylindrical hull elastic buckling, Lame hoop stress, dome buckling, and foam crush depth.",
    ),
    (
        "propeller_lab",
        "solvers.propeller_lab",
        ("prop.bemt_and_structural_fea",),
        Tier.T2_HEAVY_SIM,
        None,
        True,
        "Coupled ducted/open propeller & rotor BEMT, cavitation, structural/Blevins modal screening, and optional CalculiX FEA.",
    ),
    (
        "seam_protrusion_audit",
        "solvers.seam_protrusion_audit",
        ("mech.seam_protrusion_and_macro_audit",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Detects buried-loft root caps, pocket boolean stubs, envelope overhangs, and FEA seam notch spikes.",
    ),
    (
        "software_stack_audit",
        "solvers.software_stack_audit",
        ("sw.stack_compatibility_and_observability",),
        Tier.T0_ANALYTICAL,
        None,
        False,
        "Audits MCU/firmware targets, peripheral drivers, bus/voltage/penetrator budgets, sensor observability, and firmware dev burden.",
    ),
    (
        "adversarial_stress_suite",
        "solvers.stress_holdout",
        ("sys.adversarial_stress_suite",),
        Tier.T2_HEAVY_SIM,
        None,
        False,
        "Runs stacked off-nominal stress tests (hot thermal, aged 20% SoC brownout, 115% pressure vessel, lot-drift tolerance).",
    ),
    (
        "thermal_enclosure",
        "solvers.thermal_enclosure",
        ("elec.thermal_enclosure",),
        Tier.T0_ANALYTICAL,
        None,
        False,
        "Solves transient multi-node thermal soak for sealed/shrouded enclosures, bulkhead bays, and conduction bridges.",
    ),
    (
        "thin_wall_audit",
        "solvers.thin_wall_audit",
        ("mech.thin_wall_sharp_edges",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "3D ray-cast thin-wall, acute knife-edge (<55 deg wedge), and exposed sharp-corner CAD quality audit.",
    ),
    (
        "fillet_audit",
        "solvers.fillet_audit",
        ("mech.fillets",),
        Tier.T1_LIVE_GEOM,
        None,
        False,
        "Fillets that stop short, corners that miss each other, and sharp inside corners, read from the CAD's own faces.",
    ),
    (
        "tolerance_sim",
        "solvers.tolerance_sim",
        ("mech.tolerance_stackup",),
        Tier.T2_HEAVY_SIM,
        None,
        True,
        "Monte Carlo feature-correlated tolerance-perturbed assembly, binding force, and MuJoCo motion checker.",
    ),
    (
        "firmware_emulation",
        "emulation.sitl_solver",
        ("sw.firmware_sitl",),
        Tier.T2_HEAVY_SIM,
        None,
        True,
        "Domain-agnostic firmware-in-the-loop & virtual-MCU emulation harness (ArduPilot, PX4, Arduino/Klipper/Renode).",
    ),
)


def load_all_solvers(*, eager: bool = False) -> None:
    """Register every core solver in `REGISTRY`.

    By default registers lightweight lazy metadata (<1 ms) so CLI commands like
    `env-grade --discipline software` or cached runs do not pay the ~4 s startup
    cost of importing `trimesh`, `matplotlib`, and `mujoco` up front. Pass
    `eager=True` to force immediate module imports (import before registration so
    unavailable `optional=True` solvers are never left dangling in `REGISTRY`).
    """
    imported_mods: set[str] = set()
    failed_optional_mods: set[str] = set()
    for solver_id, mod_path, check_ids, tier, backend, optional, desc in _BUILTIN_SOLVERS:
        if eager:
            if mod_path in failed_optional_mods:
                continue
            if mod_path not in imported_mods:
                try:
                    importlib.import_module(mod_path)
                    imported_mods.add(mod_path)
                except ImportError:
                    if optional:
                        failed_optional_mods.add(mod_path)
                        continue
                    raise
            # If the module's decorator already registered this solver_id, avoid redundant lazy registration
            if solver_id in REGISTRY._solvers and REGISTRY._solvers[solver_id].fn is not None:
                continue
        REGISTRY.register_lazy(
            solver_id=solver_id,
            check_ids=check_ids,
            tier=tier,
            module_path=mod_path,
            requires_backend=backend,
            description=desc,
            optional=optional,
        )
