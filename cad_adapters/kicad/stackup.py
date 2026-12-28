"""Parametric PCB Stackup Presets, Physical Z-Coordinates & KiCad 10 Stackup Serialization.

Provides factory-accurate physical layer thicknesses, dielectric constants (Er),
loss tangents (tanD), copper foil roughness, solder mask color palettes, and KiCad
`(setup (stackup ...))` S-expression generation for 2-, 4-, and 6-layer boards
(plus Rogers RF & Heavy-Cu).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


OZ_TO_MM = 0.035  # Standard 1 oz/ft^2 nominal finished thickness (35 um)

SOLDER_MASK_COLORS: Dict[str, Tuple[Tuple[float, float, float], Tuple[float, float, float], str, str]] = {
    # name_lower -> (board_rgb, copper_under_mask_rgb, board_hex, copper_hex)
    "green": ((0.09, 0.33, 0.22), (0.12, 0.42, 0.29), "#14523a", "#1d6b4c"),
    "matte green": ((0.08, 0.30, 0.20), (0.11, 0.38, 0.26), "#124b33", "#1b6143"),
    "black": ((0.11, 0.12, 0.13), (0.18, 0.19, 0.21), "#1c1e21", "#2e3035"),
    "matte black": ((0.10, 0.10, 0.11), (0.16, 0.17, 0.19), "#191a1c", "#292b30"),
    "blue": ((0.08, 0.22, 0.46), (0.12, 0.31, 0.58), "#143875", "#1f4f94"),
    "red": ((0.52, 0.11, 0.11), (0.64, 0.16, 0.15), "#851c1c", "#a32926"),
    "white": ((0.88, 0.89, 0.87), (0.78, 0.80, 0.77), "#e0e3de", "#c7ccc4"),
    "yellow": ((0.76, 0.58, 0.08), (0.85, 0.67, 0.14), "#c29414", "#d9ab24"),
    "purple": ((0.27, 0.13, 0.38), (0.36, 0.19, 0.49), "#452161", "#5c307d"),
}


def solder_mask_palette(color_name: Optional[str]) -> Tuple[Tuple[float, float, float], Tuple[float, float, float], str, str]:
    """Return `(board_rgb, copper_under_mask_rgb, board_hex, copper_hex)` for a KiCad solder mask color."""
    key = (color_name or "").strip().lower()
    if key in SOLDER_MASK_COLORS:
        return SOLDER_MASK_COLORS[key]
    for name, val in SOLDER_MASK_COLORS.items():
        if name in key:
            return val
    return SOLDER_MASK_COLORS["green"]


@dataclass(frozen=True)
class StackupLayer:
    name: str
    kind: str                 # "copper" | "core" | "prepreg" | "mask" | "silk" | "paste"
    thickness_mm: float
    er: float = 4.5
    tan_d: float = 0.02
    material: str = "FR4"
    roughness_um: float = 0.7  # RMS copper tooth roughness (0.5-1.5 um typical)
    role: str = "signal"       # "signal" | "plane" | "mixed" (used for copper layers)
    color: str = ""

    @property
    def thickness_um(self) -> float:
        return self.thickness_mm * 1000.0


@dataclass(frozen=True)
class StackupSpec:
    name: str
    description: str
    layers: Tuple[StackupLayer, ...]
    copper_finish: str = "ENIG"
    board_thickness_nominal_mm: float = 1.6
    mask_color: str = "Green"

    @property
    def copper_layers(self) -> List[StackupLayer]:
        return [ly for ly in self.layers if ly.kind == "copper"]

    @property
    def copper_layer_count(self) -> int:
        return len(self.copper_layers)

    @property
    def total_thickness_mm(self) -> float:
        return sum(ly.thickness_mm for ly in self.layers if ly.kind in ("copper", "core", "prepreg"))

    @property
    def solder_mask_color(self) -> str:
        for ly in self.layers:
            if ly.kind == "mask" and ly.color:
                return ly.color
        return self.mask_color or "Green"

    def copper_z_spans_mm(self) -> Dict[str, Tuple[float, float]]:
        """Return `(z_top_surface_to_layer_top_mm, z_top_surface_to_layer_bot_mm)` for each copper layer.

        Z=0 is the top face of F.Cu (excluding solder mask), increasing downward to B.Cu.
        """
        spans: Dict[str, Tuple[float, float]] = {}
        z = 0.0
        for ly in self.layers:
            if ly.kind not in ("copper", "core", "prepreg"):
                continue
            z0 = z
            z1 = z + ly.thickness_mm
            if ly.kind == "copper":
                spans[ly.name] = (z0, z1)
            z = z1
        return spans

    def via_stubs_mm(self, start_layer: str, end_layer: str) -> Tuple[float, float]:
        """Return `(top_stub_mm, bottom_stub_mm)` unused barrel lengths for a through-via connecting `start_layer` <-> `end_layer`."""
        spans = self.copper_z_spans_mm()
        if start_layer not in spans or end_layer not in spans:
            return (0.0, 0.0)
        z_a0, z_a1 = spans[start_layer]
        z_b0, z_b1 = spans[end_layer]
        z_min = min(z_a0, z_b0)
        z_max = max(z_a1, z_b1)
        board_bot = max(v[1] for v in spans.values())
        return (max(0.0, z_min), max(0.0, board_bot - z_max))

    def via_stub_length_mm(self, start_layer: str, end_layer: str, launch_layer: Optional[str] = None) -> float:
        """Compute unused open via stub length (mm) for a through-hole via connecting `start_layer` <-> `end_layer`.

        When `launch_layer` is provided and is an outer layer (`F.Cu` or `B.Cu`), returns the
        stub extending past the destination layer toward the opposite outer face. For inner-to-inner
        transitions, returns the longer of the top/bottom open stubs (which sets the lowest quarter-wave
        resonance frequency), or if `launch_layer` is specified as one endpoint, accounts for the exit tail.
        """
        stub_top, stub_bot = self.via_stubs_mm(start_layer, end_layer)
        if launch_layer:
            spans = self.copper_z_spans_mm()
            if launch_layer in spans and start_layer in spans and end_layer in spans:
                other = end_layer if launch_layer == start_layer else (start_layer if launch_layer == end_layer else None)
                if other is not None:
                    z_launch = 0.5 * (spans[launch_layer][0] + spans[launch_layer][1])
                    z_other = 0.5 * (spans[other][0] + spans[other][1])
                    # Signal travels from launch -> other; open stub past `other` is on the far side,
                    # plus if launch itself is an inner layer, there is also a stub behind launch.
                    far_stub = stub_bot if z_other >= z_launch else stub_top
                    near_stub = stub_top if z_other >= z_launch else stub_bot
                    return max(far_stub, near_stub)
        return max(stub_top, stub_bot)

    def adjacent_dielectric(self, copper_layer: str, toward: str = "inner") -> Optional[StackupLayer]:
        """Return nearest dielectric layer adjacent to `copper_layer` (`toward`: 'inner'|'down'|'up')."""
        idx = next((i for i, ly in enumerate(self.layers) if ly.name == copper_layer), None)
        if idx is None:
            return None
        step = 1 if (toward == "down" or (toward == "inner" and idx < len(self.layers) // 2)) else -1
        j = idx + step
        while 0 <= j < len(self.layers):
            if self.layers[j].kind in ("core", "prepreg"):
                return self.layers[j]
            if self.layers[j].kind == "copper":
                break
            j += step
        return None

    def nearest_reference_plane_gap(self, signal_layer: str, ref_layer: Optional[str] = None) -> Tuple[Optional[str], float, float, float]:
        """Return `(ref_layer_name, h_mm, er, tan_d)` to the nearest plane layer (or explicit `ref_layer`)."""
        idx = next((i for i, ly in enumerate(self.layers) if ly.name == signal_layer), None)
        if idx is None:
            return (None, 0.2, 4.5, 0.02)

        def _scan(direction: int) -> Optional[Tuple[str, float, float, float]]:
            h = 0.0
            er_num = 0.0
            tand_num = 0.0
            j = idx + direction
            while 0 <= j < len(self.layers):
                ly = self.layers[j]
                if ly.kind in ("core", "prepreg"):
                    h += ly.thickness_mm
                    er_num += ly.thickness_mm * ly.er
                    tand_num += ly.thickness_mm * ly.tan_d
                elif ly.kind == "copper":
                    if ref_layer is not None:
                        if ly.name == ref_layer and h > 0:
                            return (ly.name, h, er_num / h, tand_num / h)
                    elif ly.role in ("plane", "mixed") and h > 0:
                        return (ly.name, h, er_num / h, tand_num / h)
                    # Stop if blocked by another signal copper layer
                    if ref_layer is None:
                        break
                j += direction
            return None

        cands = [r for r in (_scan(1), _scan(-1)) if r is not None]
        if not cands:
            d = self.adjacent_dielectric(signal_layer)
            if d is not None:
                return ("GND", d.thickness_mm, d.er, d.tan_d)
            return ("GND", 0.21, 4.5, 0.02)
        return min(cands, key=lambda x: x[1])

    def to_kicad_sexpr_lines(self) -> List[str]:
        """Emit native KiCad `(stackup ...)` block lines for `.kicad_pcb` `(setup ...)`."""
        lines = ["\t\t(stackup"]
        diel_idx = 1
        default_mask = self.mask_color or "Green"
        for ly in self.layers:
            if ly.kind == "silk":
                sname = "Top Silk Screen" if ly.name.startswith("F.") else "Bottom Silk Screen"
                lines.append(f'\t\t\t(layer "{ly.name}" (type "{sname}"))')
                continue
            if ly.kind == "mask":
                tname = "Top Solder Mask" if ly.name.startswith("F.") else "Bottom Solder Mask"
                col = ly.color or default_mask
                lines.append(
                    f'\t\t\t(layer "{ly.name}" (type "{tname}") (color "{col}") (thickness {ly.thickness_mm:.4f}) '
                    f'(material "Solder Resist") (epsilon_r {ly.er:.3f}) (loss_tangent {ly.tan_d:.4f}))'
                )
                continue
            if ly.kind == "copper":
                lines.append(
                    f'\t\t\t(layer "{ly.name}" (type "copper") (thickness {ly.thickness_mm:.4f}))'
                )
                continue
            if ly.kind in ("core", "prepreg"):
                tname = "core" if ly.kind == "core" else "prepreg"
                lines.append(
                    f'\t\t\t(layer "dielectric {diel_idx}" (type "{tname}") (thickness {ly.thickness_mm:.4f}) '
                    f'(material "{ly.material}") (epsilon_r {ly.er:.3f}) (loss_tangent {ly.tan_d:.4f}))'
                )
                diel_idx += 1
        lines.extend([
            f'\t\t\t(copper_finish "{self.copper_finish}")',
            "\t\t\t(dielectric_constraints no)",
            "\t\t)",
        ])
        return lines

    def to_kicad_layers_dict(self, *, kicad_version: int = 7) -> List[Tuple[int, str, str]]:
        """Return KiCad copper layer declarations `(kicad_layer_id, name, type)` preserving layer roles.

        KiCad 7/8 format (`kicad_version <= 8`): `F.Cu=0`, `In1.Cu..In30.Cu=1..N-2`, `B.Cu=31`.
        KiCad 9/10 format (`kicad_version >= 9`): `F.Cu=0`, `B.Cu=2` (for 2L) or even inner IDs `2, 4, ...`.
        """
        cu = self.copper_layers
        n = len(cu)
        out: List[Tuple[int, str, str]] = []
        for idx, ly in enumerate(cu):
            ltype = "power" if ly.role == "plane" else ("mixed" if ly.role == "mixed" else "signal")
            if idx == 0:
                out.append((0, ly.name, ltype))
            elif idx == n - 1:
                b_id = 31 if kicad_version <= 8 else (2 * idx)
                out.append((b_id, ly.name, ltype))
            else:
                in_id = idx if kicad_version <= 8 else (2 * idx)
                out.append((in_id, ly.name, ltype))
        return out


# ==============================================================================
# Factory & High-Speed / High-Power Stackup Presets
# ==============================================================================

def _make_mask(name: str, er: float = 3.5, thickness_mm: float = 0.020, color: str = "Green") -> StackupLayer:
    return StackupLayer(name, "mask", thickness_mm, er=er, tan_d=0.025, material="Solder Resist", color=color)


STACKUP_PRESETS: Dict[str, StackupSpec] = {
    "JLC_2L_1OZ": StackupSpec(
        name="JLC_2L_1OZ",
        description="JLCPCB 2-Layer 1.6 mm FR-4 (1 oz / 1 oz Cu)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.8, role="mixed"),
            StackupLayer("dielectric 1", "core", 1.530, er=4.5, tan_d=0.020, material="FR4"),
            StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.8, role="mixed"),
            _make_mask("B.Mask"),
        ),
    ),
    "JLC_2L_2OZ": StackupSpec(
        name="JLC_2L_2OZ",
        description="JLCPCB 2-Layer 1.6 mm Heavy-Power FR-4 (2 oz / 2 oz Cu)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.070, roughness_um=1.0, role="mixed"),
            StackupLayer("dielectric 1", "core", 1.460, er=4.5, tan_d=0.020, material="FR4"),
            StackupLayer("B.Cu", "copper", 0.070, roughness_um=1.0, role="mixed"),
            _make_mask("B.Mask"),
        ),
    ),
    "JLC_4L_7628_1OZ": StackupSpec(
        name="JLC_4L_7628_1OZ",
        description="JLCPCB JLC04161H-7628 4-Layer 1.6 mm (1 oz / 0.5 oz / 0.5 oz / 1 oz)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.8, role="signal"),
            StackupLayer("dielectric 1", "prepreg", 0.2104, er=4.6, tan_d=0.020, material="FR4 7628"),
            StackupLayer("In1.Cu", "copper", 0.0175, roughness_um=0.8, role="plane"),
            StackupLayer("dielectric 2", "core", 1.0650, er=4.6, tan_d=0.020, material="FR4 Core"),
            StackupLayer("In2.Cu", "copper", 0.0175, roughness_um=0.8, role="plane"),
            StackupLayer("dielectric 3", "prepreg", 0.2104, er=4.6, tan_d=0.020, material="FR4 7628"),
            StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.8, role="signal"),
            _make_mask("B.Mask"),
        ),
    ),
    "JLC_4L_7628_2OZ": StackupSpec(
        name="JLC_4L_7628_2OZ",
        description="JLCPCB JLC04162H-7628 4-Layer 1.6 mm Heavy-Power (2 oz / 1 oz / 1 oz / 2 oz)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.070, roughness_um=1.0, role="mixed"),
            StackupLayer("dielectric 1", "prepreg", 0.2104, er=4.6, tan_d=0.020, material="FR4 7628"),
            StackupLayer("In1.Cu", "copper", 0.035, roughness_um=0.9, role="plane"),
            StackupLayer("dielectric 2", "core", 0.9950, er=4.6, tan_d=0.020, material="FR4 Core"),
            StackupLayer("In2.Cu", "copper", 0.035, roughness_um=0.9, role="plane"),
            StackupLayer("dielectric 3", "prepreg", 0.2104, er=4.6, tan_d=0.020, material="FR4 7628"),
            StackupLayer("B.Cu", "copper", 0.070, roughness_um=1.0, role="mixed"),
            _make_mask("B.Mask"),
        ),
    ),
    "JLC_4L_3313_1OZ": StackupSpec(
        name="JLC_4L_3313_1OZ",
        description="JLCPCB JLC04161H-3313 4-Layer High-Speed 1.6 mm (0.0994 mm Er=4.05 prepreg)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
            StackupLayer("dielectric 1", "prepreg", 0.0994, er=4.05, tan_d=0.015, material="FR4 3313"),
            StackupLayer("In1.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
            StackupLayer("dielectric 2", "core", 1.2650, er=4.50, tan_d=0.018, material="FR4 Core"),
            StackupLayer("In2.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
            StackupLayer("dielectric 3", "prepreg", 0.0994, er=4.05, tan_d=0.015, material="FR4 3313"),
            StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
            _make_mask("B.Mask"),
        ),
    ),
    "JLC_6L_3313_HS": StackupSpec(
        name="JLC_6L_3313_HS",
        description="JLCPCB JLC06161H-3313 6-Layer High-Speed (F/GND/In2/In3(PWR)/GND/B, Er=4.05)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
            StackupLayer("dielectric 1", "prepreg", 0.0994, er=4.05, tan_d=0.014, material="FR4 3313"),
            StackupLayer("In1.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
            StackupLayer("dielectric 2", "core", 0.5000, er=4.35, tan_d=0.016, material="FR4 Core"),
            StackupLayer("In2.Cu", "copper", 0.0175, roughness_um=0.5, role="signal"),
            StackupLayer("dielectric 3", "prepreg", 0.2104, er=4.40, tan_d=0.016, material="FR4 7628"),
            StackupLayer("In3.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
            StackupLayer("dielectric 4", "core", 0.5000, er=4.35, tan_d=0.016, material="FR4 Core"),
            StackupLayer("In4.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
            StackupLayer("dielectric 5", "prepreg", 0.0994, er=4.05, tan_d=0.014, material="FR4 3313"),
            StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
            _make_mask("B.Mask"),
        ),
    ),
    "ROGERS_4L_4350B": StackupSpec(
        name="ROGERS_4L_4350B",
        description="4-Layer Hybrid Rogers RO4350B RF/10+Gbps Low-Loss (Er=3.48, tanD=0.0037)",
        board_thickness_nominal_mm=1.6,
        layers=(
            _make_mask("F.Mask", er=3.3),
            StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.4, role="signal"),
            StackupLayer("dielectric 1", "prepreg", 0.168, er=3.48, tan_d=0.0037, material="Rogers RO4350B"),
            StackupLayer("In1.Cu", "copper", 0.035, roughness_um=0.4, role="plane"),
            StackupLayer("dielectric 2", "core", 1.124, er=4.30, tan_d=0.015, material="FR4 Core"),
            StackupLayer("In2.Cu", "copper", 0.035, roughness_um=0.4, role="plane"),
            StackupLayer("dielectric 3", "prepreg", 0.168, er=3.48, tan_d=0.0037, material="Rogers RO4350B"),
            StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.4, role="signal"),
            _make_mask("B.Mask", er=3.3),
        ),
    ),
    "HEAVY_CU_4L_3OZ": StackupSpec(
        name="HEAVY_CU_4L_3OZ",
        description="4-Layer High-Power Busbar Stackup (3 oz / 2 oz / 2 oz / 3 oz Cu, 1.8 mm)",
        board_thickness_nominal_mm=1.8,
        layers=(
            _make_mask("F.Mask"),
            StackupLayer("F.Cu", "copper", 0.105, roughness_um=1.2, role="mixed"),
            StackupLayer("dielectric 1", "prepreg", 0.250, er=4.5, tan_d=0.020, material="High-Tg FR4"),
            StackupLayer("In1.Cu", "copper", 0.070, roughness_um=1.0, role="plane"),
            StackupLayer("dielectric 2", "core", 0.950, er=4.5, tan_d=0.020, material="High-Tg FR4"),
            StackupLayer("In2.Cu", "copper", 0.070, roughness_um=1.0, role="plane"),
            StackupLayer("dielectric 3", "prepreg", 0.250, er=4.5, tan_d=0.020, material="High-Tg FR4"),
            StackupLayer("B.Cu", "copper", 0.105, roughness_um=1.2, role="mixed"),
            _make_mask("B.Mask"),
        ),
    ),
}


def resolve_stackup(spec: str | StackupSpec | None) -> StackupSpec:
    if isinstance(spec, StackupSpec):
        return spec
    if not spec:
        return STACKUP_PRESETS["JLC_4L_7628_1OZ"]
    key = str(spec).strip().upper()
    if key in STACKUP_PRESETS:
        return STACKUP_PRESETS[key]
    raise KeyError(f"Unknown stackup preset {spec!r}. Available: {sorted(STACKUP_PRESETS.keys())}")
