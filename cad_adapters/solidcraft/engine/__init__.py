"""Antigravity CAD — project-agnostic AI CAD engineering & verification toolkit for SolidCraft.

Modules:
  - `sc_client`: Headless CLI + live SolidCraft bridge, native timeline/sketch/fillet helpers,
    and parametric ISO 53 spur + herringbone (`arcuate_3sec` / `ruled_v`) gear builders.
  - `sketch_audit`: Sketch hygiene auditor (0 hidden fixed points, 0 DOF, 0 floating custom planes,
    visible projected-edge dimension enforcement).
  - `dfm_lint`: 6-check B-Rep DFM linter (hole ligaments, 3-axis/lobe necks, interior-first rolling
    fillets + chamfer-chain breaks + pinched junctions, auto tilted bed/overhangs, mating corner
    matches, and clean-boolean slivers / hole-fillet collisions / dead-end concave fillets).
  - `fea_check`: 3D unilateral-contact & Coulomb-friction Hex8 voxel FEA with VDI-2230 bolt preload.
  - `assembly_planner`: Autonomous backward-disassembly motion planner + GIF/storyboard generator.
  - `retention_audit`: Exact B-Rep 6-DOF structural retention, load-path, own-joint tool-access,
    unused/orphan hole, and 360-deg fastener bearing-seat auditor (Checks 1–9).
  - `part_gallery`: Autonomous standalone 4-view part contact-sheet renderer + opposing-normal
    thin-wall & acute convex knife-edge wedge detector across every unique printed part.
  - `cavity_audit`: 3D voxel flood-fill watertight pour-foam / ballast / fluid cavity leak detector
    & exact volume/centroid calculator.
  - `sheetmetal_dfm`: 9-gate SendCutSend sheet-metal DFM auditor, analytical ISO-10303-21 STEP B-Rep
    unfolder, 2D flat-pattern DXF exporter/validator, and annotated pre-flight drawing renderer.
  - `verify_design`: Multi-gate B-Rep, kinematic sweep, fastener tool-clearance, and full-suite verifier.
  - `wiring_cutout`: SolidCraft studio gradient-to-alpha cutout stripper, sub-pixel connector pin/cavity
    & 2D grid/bright-screw centroid detectors, visual verification grid renderer, and offline WebP
    data-URI packager for Mode-B Pin-Mapped All-CAD wiring diagrams.
"""

from . import sc_client

__version__ = "0.2.2"
__all__ = ["sc_client", "__version__"]
