"""Register all built-in domain-agnostic Veriment solver plugins (lazy by default)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from env_core.registry import FastSkipFn, REGISTRY
from env_core.schema import DesignIR, GradeCard, Tier


# ==============================================================================
# Zero-import deterministic `fast_skip` predicates for built-in lazy solvers.
# Each predicate returns `[]` ONLY when the real solver would 100%
# unconditionally return `[]` without emitting PASS/WARN/FAIL/UNVERIFIED.
# ==============================================================================

def _skip_adversarial_critic_gate(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    raw_proj = design.raw.get("project") if isinstance(design.raw.get("project"), dict) else {}
    mech_reps = (design.mechanical or {}).get("reports") or {}
    if raw_proj.get("critic_ledger") or mech_reps.get("adversarial_critic_ledger"):
        return None
    for rel in (
        "reports/adversarial_critic_ledger.json",
        "reports/env_dossier/adversarial_critic_ledger.json",
    ):
        if (design.project_root / rel).exists():
            return None
    return []


def _skip_analysis_situs_cnc(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    return [] if not ((design.mechanical or {}).get("cnc") or {}) else None


def _skip_cad_bridge(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    mech = design.mechanical or {}
    if (
        mech.get("cad_adapter")
        or mech.get("assembly_sc")
        or mech.get("retention_config")
        or any(str(p).lower().endswith(".sc") for p in (mech.get("part_files") or []))
    ):
        return None
    return []


def _skip_calculix_fea(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    ccx_cfg = (design.mechanical or {}).get("calculix") or {}
    if isinstance(ccx_cfg, dict) and ccx_cfg.get("enabled", False):
        return None
    if (out_dir / "calculix_fea_report.json").exists():
        return None
    return []


def _skip_eda_kicad_spice(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    elec = design.electronics or {}
    if not elec:
        return []
    if "ngspice_summary" in elec or (isinstance(elec.get("ngspice"), dict) and elec["ngspice"].get("enabled", True)):
        return None
    raw_boards = elec.get("boards")
    entries = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else [elec]
    for entry in entries:
        if isinstance(entry.get("ngspice"), dict) and entry["ngspice"].get("enabled", True):
            return None
        for k in ("kicad_sch", "kicad_pcb", "erc_report", "drc_report", "schematic_pdf"):
            if k in entry and entry[k]:
                return None
    return []


def _skip_harness_power(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    return [] if not (design.harness or {}).get("branches") else None


def _skip_openfoam_drag(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    cfd_cfg = (design.fluids or {}).get("cfd") or {}
    if isinstance(cfd_cfg, dict) and cfd_cfg.get("enabled", False):
        return None
    if (out_dir / "openfoam_drag_report.json").exists():
        return None
    return []


def _skip_pcb_2d_em_si(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    elec = design.electronics or {}
    raw_boards = elec.get("boards")
    boards = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else [elec]
    for b in boards:
        cfg = b.get("em_si") or b.get("pcb_em_si")
        pcb_rel = b.get("kicad_pcb")
        if isinstance(cfg, dict) and pcb_rel and design.resolve_path(pcb_rel).exists():
            return None
    return []


def _skip_pcb_power_thermal(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    elec = design.electronics or {}
    raw_boards = elec.get("boards")
    boards = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else [elec]
    for b in boards:
        cfg = b.get("pcb_physics") or b.get("power_thermal")
        pcb_rel = b.get("kicad_pcb")
        if isinstance(cfg, dict) and pcb_rel and design.resolve_path(pcb_rel).exists():
            return None
    return []


def _skip_pressure_hull(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    return [] if not (design.fluids or {}).get("pressure_hull") else None


def _skip_propeller_lab(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    prop_cfg = (design.fluids or {}).get("propeller") or design.raw.get("propeller")
    return [] if not isinstance(prop_cfg, dict) or not prop_cfg else None


def _skip_seam_protrusion_audit(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    raw_cfg = (design.mechanical or {}).get("seam_audit")
    if not raw_cfg:
        return []
    targets = raw_cfg if isinstance(raw_cfg, list) else [raw_cfg]
    return [] if not any(isinstance(t, dict) for t in targets) else None


def _skip_adversarial_stress_suite(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    if (
        design.thermal
        or (design.harness and design.harness.get("branches"))
        or (design.fluids and design.fluids.get("pressure_hull"))
        or (design.tolerance and design.tolerance.get("interfaces"))
        or design.solver_plugins
    ):
        return None
    return []


def _skip_thermal_enclosure(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    return [] if not (design.thermal or {}) else None


def _skip_thin_wall_audit(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    mech = design.mechanical or {}
    if not mech:
        return []
    for p in mech.get("part_files") or []:
        rp = design.resolve_path(p)
        if rp.suffix.lower() == ".sc" and rp.exists():
            return None
    for p in mech.get("stl_files") or []:
        rp = design.resolve_path(p)
        if rp.suffix.lower() == ".stl" and rp.exists():
            return None
    return []


def _skip_fillet_audit(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    mech = design.mechanical or {}
    for p in mech.get("part_files") or []:
        rp = design.resolve_path(p)
        if rp.suffix.lower() == ".sc" and rp.is_file():
            return None
    return []


def _skip_tolerance_sim(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    return [] if not (design.tolerance or {}).get("interfaces") else None


def _skip_firmware_emulation(design: DesignIR, out_dir: Path) -> Optional[List[GradeCard]]:
    sw = design.software or {}
    return [] if not (sw.get("emulation") or sw.get("sitl")) else None


_FAST_SKIP_BY_SOLVER: Dict[str, FastSkipFn] = {
    "adversarial_critic_gate": _skip_adversarial_critic_gate,
    "analysis_situs_cnc": _skip_analysis_situs_cnc,
    "cad_bridge": _skip_cad_bridge,
    "calculix_fea": _skip_calculix_fea,
    "eda_kicad_spice": _skip_eda_kicad_spice,
    "harness_power": _skip_harness_power,
    "openfoam_drag": _skip_openfoam_drag,
    "pcb_2d_em_si": _skip_pcb_2d_em_si,
    "pcb_power_thermal": _skip_pcb_power_thermal,
    "pressure_hull": _skip_pressure_hull,
    "propeller_lab": _skip_propeller_lab,
    "seam_protrusion_audit": _skip_seam_protrusion_audit,
    "adversarial_stress_suite": _skip_adversarial_stress_suite,
    "thermal_enclosure": _skip_thermal_enclosure,
    "thin_wall_audit": _skip_thin_wall_audit,
    "fillet_audit": _skip_fillet_audit,
    "tolerance_sim": _skip_tolerance_sim,
    "firmware_emulation": _skip_firmware_emulation,
}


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
            fast_skip=_FAST_SKIP_BY_SOLVER.get(solver_id),
        )
