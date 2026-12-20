"""Register all built-in domain-agnostic VeriMent solver plugins."""

from __future__ import annotations


def load_all_solvers() -> None:
    """Import every core solver module so its `@REGISTRY.register` hooks execute."""
    from solvers import cad_bridge            # noqa: F401
    from solvers import thin_wall_audit       # noqa: F401
    from solvers import seam_protrusion_audit # noqa: F401
    from solvers import analysis_situs_cnc    # noqa: F401
    from solvers import eda_kicad             # noqa: F401
    from solvers import pcb_physics           # noqa: F401
    from solvers import pcb_em_si             # noqa: F401
    from solvers import harness_power         # noqa: F401
    from solvers import thermal_enclosure     # noqa: F401
    from solvers import pressure_hull         # noqa: F401
    from solvers import software_stack_audit  # noqa: F401
    from solvers import integrity_audit       # noqa: F401
    from solvers import adversarial_critic_gate  # noqa: F401
    from solvers import stress_holdout        # noqa: F401

    try:
        from solvers import tolerance_sim     # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import openfoam_drag     # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import calculix_fea      # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import propeller_lab     # noqa: F401
    except ImportError:
        pass
    try:
        from emulation import sitl_solver     # noqa: F401
    except ImportError:
        pass
