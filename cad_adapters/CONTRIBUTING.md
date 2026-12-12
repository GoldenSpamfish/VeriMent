# Contributing a New CAD Platform Adapter to VeriMent

VeriMent decouples its multi-domain verification core (thin-wall audit, CNC machinability, CalculiX FEA, OpenFOAM CFD, Monte Carlo tolerance stackup, 6-DOF retention B-Rep proofs, electronics, thermal, firmware emulation) from any single CAD tool via the `CADAdapter` interface in [base.py](base.py).

## Built-In Adapters
| Adapter ID | Platform | Capabilities |
| :--- | :--- | :--- |
| `solidcraft` | SolidCraft (`.sc`) | Full bundled B-Rep suite (`sketch_audit`, `dfm_lint`, `mate_check`, `retention_audit`, `assembly_planner`, `adapt_check`, `cavity_audit`, `fea_check`, `sheetmetal_dfm`, `part_gallery`) + content-hashed STL cache. |
| `step_stl` | Any CAD (Fusion 360, FreeCAD, Onshape, SolidWorks, build123d, OpenSCAD) | Universal `.stl`/`.3mf`/`.obj`/`.step` loader feeding `thin_wall_audit`, `analysis_situs_cnc`, `calculix_fea`, `openfoam_drag`, `tolerance_sim`, and `retention_joint_proof`. |

## Adding a New Adapter (e.g. `freecad`, `onshape`, `fusion360`, `build123d`)

1. Create a folder `cad_adapters/<your_cad>/` with `__init__.py` and `adapter.py`.
2. Subclass `CADAdapter` and decorate with `@register_cad_adapter`:

```python
from pathlib import Path
from typing import Dict, List, Sequence, Tuple
import trimesh

from cad_adapters.base import CADAdapter, register_cad_adapter
from env_core.schema import DesignIR, GradeCard

@register_cad_adapter
class FreeCADAdapter(CADAdapter):
    adapter_id = "freecad"
    display_name = "FreeCAD Parametric CAD (.FCStd)"
    file_extensions = (".fcstd",)

    def is_available(self) -> Tuple[bool, str]:
        # Probe freecadcmd / FreeCAD Python module
        ...

    def discover_bodies(self, source_path: Path, cache_root: Path) -> List[str]:
        # Return named solid bodies inside the .FCStd assembly
        ...

    def export_meshes(
        self,
        source_path: Path,
        body_names: Sequence[str],
        cache_root: Path,
        *,
        quality: str = "standard",
    ) -> Dict[str, trimesh.Trimesh]:
        # Tessellate requested bodies into content-hashed STLs under cache_root
        ...

    def run_cad_checks(self, design: DesignIR, out_dir: Path) -> List[GradeCard]:
        # Run native sketch/constraint/mate/DFM checks and call
        # `solvers.retention_joint_proof.verify_declared_joints_against_meshes`
        ...
```

3. Import your adapter in `cad_adapters/__init__.py` (or test it immediately in any project without editing VeriMent by setting `mechanical.cad_adapter: "scripts/my_cad_adapter.py"` in `system.yaml`).
4. Add unit tests in `tests/` verifying `discover_bodies`, `export_meshes`, and `run_cad_checks`.
