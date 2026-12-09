"""Register all built-in Environment solver plugins."""

from __future__ import annotations


def load_all_solvers() -> None:
    """Import every solver module so its `@REGISTRY.register` hooks execute."""
    from solvers import cad_bridge          # noqa: F401
    from solvers import thin_wall_audit     # noqa: F401
    from solvers import analysis_situs_cnc  # noqa: F401
    from solvers import eda_kicad           # noqa: F401
    from solvers import harness_power       # noqa: F401
    from solvers import thermal_enclosure   # noqa: F401
    from solvers import pressure_hull       # noqa: F401
    from solvers import software_stack_audit  # noqa: F401
    from solvers import integrity_audit     # noqa: F401
    from solvers import stress_holdout      # noqa: F401

    # Phase C & Phase B solvers are imported gracefully once present
    try:
        from solvers import tolerance_sim   # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import rov_hydrodynamics  # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import rov_control_sim    # noqa: F401
    except ImportError:
        pass
    # Heavy Linux/Docker Tier-2 multiphysics & firmware SITL solvers
    try:
        from solvers import openfoam_drag      # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import calculix_fea       # noqa: F401
    except ImportError:
        pass
    try:
        from solvers import ardusub_sitl       # noqa: F401
    except ImportError:
        pass
