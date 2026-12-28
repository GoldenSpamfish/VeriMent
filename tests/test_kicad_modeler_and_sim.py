"""Comprehensive Torture Benchmark & Fail-Canary Suite for KiCad 10 Modeler & PCB Physics/EM/SI Solvers.

Covers:
  1. Analytical & Standards Cross-Validation:
     - 4 canonical EM cross-sections (`microstrip`, `stripline`, `diff_microstrip`, `diff_stripline`) < 2.5% vs analytic.
     - 40 x 5 mm 2 oz Cu 50 A DC busbar (`solve_dc_ir_drop`) < 2.5% vs R = rho(T) * L / (W * t) at 25 C and 85 C.
     - Coupled electro-thermal `IPC-2152` trace temperature rise scaling & order-of-magnitude verification.
  2. High-Power 100 V / 80 A `HEAVY_CU_4L_3OZ` Torture Suite (+ live KiCad 10 `PCBBuilder` round-trip):
     - PASS baseline (wide 3 oz/2 oz/3 oz busbars, >= 24 stitching vias, >= 1.5 mm HV clearance).
     - FAIL Canary P1: 2.0 mm copper neckdown at 80 A (DC IR / current density / peak temperature fail).
     - FAIL Canary P2: 2 x 0.3 mm drill vias carrying 80 A F.Cu -> B.Cu (via ampacity & thermal fail).
     - FAIL Canary P3: 0.15 mm gap between 100 V HV net and GND (IPC-2221B & IEC 62368-1 HV clearance fail).
  3. High-Speed 5-10 Gbps `JLC_6L_3313_HS` Torture Suite:
     - PASS baseline (calibrated 100-ohm diff pair, short <= 0.3 mm stub, wide >= 4W spacing, balanced 1.0V PDN).
     - FAIL Canary S1: reference ground plane split/void (`In1.Cu`) -> RPD detected.
     - FAIL Canary S2: via-stub ~2.5-3.0 mm resonance on 10 Gbps transition -> via-stub resonance fail.
     - FAIL Canary S3: parallel aggressor 0.12 mm away for 35 mm -> NEXT/FEXT crosstalk fail.
     - FAIL Canary S4: gross width mismatch (1.2 mm wide & 0.07 mm narrow vs 100 ohm) -> impedance/TDR/eye fail.
     - FAIL Canary S5: PDN missing mid-frequency capacitor bank -> anti-resonance peak > Z_target fail.
  4. Performance Gate: combined extraction + `pcb_physics` + `pcb_em_si` pipeline runtime < 15.0 s per board.
  5. KiCad Modeler `schematic.py` Unit Tests: `auto_stub_label`, `auto_stub_pwr`, `auto_nc_unused`, `pre_erc_check()`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pytest

from cad_adapters.kicad.libraries import find_kicad_cli, find_ngspice_dll, kicad_can_build
from cad_adapters.kicad.pcb_builder import PCBBuilder, RouteRule, ZoneSpec
from cad_adapters.kicad.router import MultiLayerRouter, PadObstacle, point_in_poly_with_margin
from cad_adapters.kicad.schematic import NetClassSpec, SchematicBuilder
from cad_adapters.kicad.stackup import STACKUP_PRESETS, StackupLayer, StackupSpec
from env_core.registry import REGISTRY
from env_core.schema import DesignIR, Status
from solvers.integrity_audit import parse_kicad_placed_symbols
from solvers.pcb_em_si import (
    _djordjevic_sarkar_eps,
    _find_reference_planes_for_layer,
    _parse_cap_farads,
    analytic_diff_microstrip,
    analytic_diff_stripline,
    analytic_microstrip_z0,
    analytic_stripline_z0,
    audit_pcb_high_speed,
    audit_pdn_impedance,
    run_pcb_em_si,
    simulate_channel_si_eye_tdr,
    solve_2d_cross_section_em,
)
from solvers.pcb_extractor import extract_pcb_geometry
from solvers.pcb_physics import (
    ALPHA_CU,
    RHO_CU_20C,
    audit_hv_clearance_creepage,
    extract_loop_inductance,
    iec60664_altitude_factor,
    iec62368_creepage_mm,
    ipc2152_temp_rise_c,
    ipc2221b_min_clearance_mm,
    run_pcb_power_thermal,
    solve_coupled_electro_thermal,
    solve_dc_ir_drop,
    solve_pcb_thermal,
)


# ==============================================================================
# Self-Contained S-Expression Fixture Builders (No External Project Paths)
# ==============================================================================

def _make_design_ir(
    tmp_path: Path,
    pcb_path: Path,
    *,
    pcb_name: str = "BenchBoard",
    pcb_physics_cfg: Optional[Dict[str, Any]] = None,
    pcb_em_si_cfg: Optional[Dict[str, Any]] = None,
) -> DesignIR:
    manifest = tmp_path / "system.yaml"
    if not manifest.exists():
        manifest.write_text("project:\n  id: kicad_bench\n  name: KiCad Bench\n  domain: general\n", encoding="utf-8")
    elec: Dict[str, Any] = {"pcb_name": pcb_name, "kicad_pcb": str(pcb_path)}
    if pcb_physics_cfg is not None:
        elec["pcb_physics"] = pcb_physics_cfg
    if pcb_em_si_cfg is not None:
        elec["pcb_em_si"] = pcb_em_si_cfg
    return DesignIR(
        project_id="kicad_bench",
        name="KiCad Simulation Torture Benchmark",
        domain="general",
        version="1.0",
        manifest_path=manifest,
        project_root=tmp_path,
        electronics=elec,
    )


def _pts_sexpr(pts: Sequence[Tuple[float, float]]) -> str:
    return " ".join(f"(xy {x:.4f} {y:.4f})" for x, y in pts)


def _rect_poly(x0: float, y0: float, x1: float, y1: float) -> List[Tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _write_heavy_cu_power_pcb(
    pcb_path: Path,
    *,
    neckdown_width_mm: Optional[float] = None,
    few_vias_canary: bool = False,
    hv_gap_mm: float = 2.5,
) -> Path:
    """Create a 90 x 50 mm 4L HEAVY_CU_4L_3OZ 100 V / 80 A busbar board for PASS/P1/P2/P3."""
    stackup = STACKUP_PRESETS["HEAVY_CU_4L_3OZ"]
    su_sexpr = "\n".join(stackup.to_kicad_sexpr_lines())
    sink_layer = "B.Cu" if few_vias_canary else "F.Cu"

    if neckdown_width_mm is not None:
        # P1: Wide entry/exit pads forced through a single-layer narrow neckdown carrying full 80 A
        p_left = _pts_sexpr(_rect_poly(8.0, 15.0, 25.0, 35.0))
        p_right = _pts_sexpr(_rect_poly(65.0, 15.0, 82.0, 35.0))
        bus_copper = (
            f'  (zone (net 1) (net_name "HV_100V") (layer "F.Cu")\n'
            f'    (polygon (pts {p_left}))\n'
            f'    (filled_polygon (layer "F.Cu") (pts {p_left})))\n'
            f'  (zone (net 1) (net_name "HV_100V") (layer "F.Cu")\n'
            f'    (polygon (pts {p_right}))\n'
            f'    (filled_polygon (layer "F.Cu") (pts {p_right})))\n'
            f'  (segment (start 25.0 25.0) (end 65.0 25.0) (width {neckdown_width_mm:.3f}) (layer "F.Cu") (net 1))'
        )
        vias_sexpr = ""
    elif few_vias_canary:
        # P2: Current enters on F.Cu and must cross to B.Cu through ONLY 2 small 0.3 mm drill vias
        p_top = _pts_sexpr(_rect_poly(8.0, 15.0, 46.0, 35.0))
        p_bot = _pts_sexpr(_rect_poly(44.0, 15.0, 82.0, 35.0))
        bus_copper = (
            f'  (zone (net 1) (net_name "HV_100V") (layer "F.Cu")\n'
            f'    (polygon (pts {p_top}))\n'
            f'    (filled_polygon (layer "F.Cu") (pts {p_top})))\n'
            f'  (zone (net 1) (net_name "HV_100V") (layer "B.Cu")\n'
            f'    (polygon (pts {p_bot}))\n'
            f'    (filled_polygon (layer "B.Cu") (pts {p_bot})))'
        )
        vias_sexpr = (
            '  (via (at 45.0 22.0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))\n'
            '  (via (at 45.0 28.0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))'
        )
    else:
        # PASS (or P3): Wide 20 mm busbar across F.Cu (3oz) + In2.Cu (2oz) + B.Cu (3oz) + 54 stitching vias
        p_full = _pts_sexpr(_rect_poly(8.0, 15.0, 82.0, 35.0))
        bus_copper = "\n".join(
            f'  (zone (net 1) (net_name "HV_100V") (layer "{ly}")\n'
            f'    (polygon (pts {p_full}))\n'
            f'    (filled_polygon (layer "{ly}") (pts {p_full})))'
            for ly in ("F.Cu", "In2.Cu", "B.Cu")
        )
        via_lines = []
        for vx in (15.5, 17.5, 19.5, 70.5, 72.5, 74.5):
            for vy in (17.0, 19.0, 21.0, 23.0, 25.0, 27.0, 29.0, 31.0, 33.0):
                via_lines.append(
                    f'  (via (at {vx:.2f} {vy:.2f}) (size 1.1) (drill 0.6) (layers "F.Cu" "B.Cu") (net 1))'
                )
        vias_sexpr = "\n".join(via_lines)

    # GND plane on In1.Cu plus an F.Cu GND return track and exposed GND pad separated from HV_100V edge (y=35.0) by `hv_gap_mm`
    gnd_poly = _pts_sexpr(_rect_poly(2.0, 2.0, 88.0, 48.0))
    gnd_track_w = 1.0
    gnd_track_yc = 35.0 + hv_gap_mm + 0.5 * gnd_track_w
    gnd_sexpr = (
        f'  (zone (net 2) (net_name "GND") (layer "In1.Cu")\n'
        f'    (polygon (pts {gnd_poly}))\n'
        f'    (filled_polygon (layer "In1.Cu") (pts {gnd_poly})))\n'
        f'  (segment (start 12.0 {gnd_track_yc:.4f}) (end 78.0 {gnd_track_yc:.4f}) '
        f'(width {gnd_track_w:.3f}) (layer "F.Cu") (net 2))\n'
        f'  (footprint "Test:GndPad" (layer "F.Cu") (at 45.0 {gnd_track_yc:.4f})\n'
        f'    (property "Reference" "J_GND") (property "Value" "GND_TEST")\n'
        f'    (pad "1" smd rect (at 0 0) (size 4.0 {gnd_track_w:.3f}) (layers "F.Cu") (net 2 "GND"))\n'
        f'  )'
    )

    content = f'''(kicad_pcb (version 20260101) (generator "veriment_test")
  (general (thickness {stackup.total_thickness_mm:.4f}))
  (layers
    (0 "F.Cu" signal)
    (2 "In1.Cu" power)
    (4 "In2.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
{su_sexpr}
  )
  (net 0 "")
  (net 1 "HV_100V")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 90 50) (layer "Edge.Cuts") (width 0.1))
  (footprint "Test:Terminal" (layer "F.Cu") (at 12.0 25.0)
    (property "Reference" "J1") (property "Value" "PWR_IN")
    (pad "1" smd rect (at 0 0) (size 4.0 16.0) (layers "F.Cu") (net 1 "HV_100V"))
  )
  (footprint "Test:Terminal" (layer "{sink_layer}") (at 78.0 25.0)
    (property "Reference" "J2") (property "Value" "PWR_OUT")
    (pad "1" smd rect (at 0 0) (size 4.0 16.0) (layers "{sink_layer}") (net 1 "HV_100V"))
  )
{bus_copper}
{vias_sexpr}
{gnd_sexpr}
)'''
    pcb_path.write_text(content, encoding="utf-8")
    return pcb_path


def _write_high_speed_6l_pcb(
    pcb_path: Path,
    *,
    w_mm: float = 0.13,
    s_mm: float = 0.20,
    split_gnd_in1: bool = False,
    long_via_stub: bool = False,
    neighbor_gap_mm: float = 0.90,
    missing_mid_pdn: bool = False,
    include_5v_rail: bool = False,
) -> Path:
    """Create an 80 x 50 mm 6-layer JLC_6L_3313_HS board for PASS and S1-S5 canaries."""
    if long_via_stub:
        # Preserve top/bottom JLC 3313 prepreg (0.0994 mm, Er=4.05), increase inner core thickness to ~3.2 mm
        # so an F.Cu <-> In2.Cu transition via leaves a ~2.77 mm unused plated barrel stub.
        stackup = StackupSpec(
            name="JLC_6L_3313_HS_THICK_STUB",
            description="6-Layer 3.2mm HS backplane preserving 3313 outer prepreg",
            board_thickness_nominal_mm=3.2,
            layers=(
                StackupLayer("F.Mask", "mask", 0.020, er=3.5, tan_d=0.025),
                StackupLayer("F.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
                StackupLayer("dielectric 1", "prepreg", 0.0994, er=4.05, tan_d=0.014, material="FR4 3313"),
                StackupLayer("In1.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
                StackupLayer("dielectric 2", "core", 0.2000, er=4.35, tan_d=0.016, material="FR4 Core"),
                StackupLayer("In2.Cu", "copper", 0.0175, roughness_um=0.5, role="signal"),
                StackupLayer("dielectric 3", "prepreg", 1.2000, er=4.40, tan_d=0.016, material="FR4 7628"),
                StackupLayer("In3.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
                StackupLayer("dielectric 4", "core", 1.4000, er=4.35, tan_d=0.016, material="FR4 Core"),
                StackupLayer("In4.Cu", "copper", 0.0175, roughness_um=0.6, role="plane"),
                StackupLayer("dielectric 5", "prepreg", 0.0994, er=4.05, tan_d=0.014, material="FR4 3313"),
                StackupLayer("B.Cu", "copper", 0.035, roughness_um=0.5, role="signal"),
                StackupLayer("B.Mask", "mask", 0.020, er=3.5, tan_d=0.025),
            ),
        )
    else:
        stackup = STACKUP_PRESETS["JLC_6L_3313_HS"]

    su_sexpr = "\n".join(stackup.to_kicad_sexpr_lines())
    c2c = w_mm + s_mm
    yp = 25.0 - 0.5 * c2c
    yn = 25.0 + 0.5 * c2c

    # Reference ground zones on In1.Cu (and In4.Cu for B.Cu segment)
    if split_gnd_in1:
        p1 = _pts_sexpr(_rect_poly(1.0, 1.0, 32.0, 49.0))
        p2 = _pts_sexpr(_rect_poly(38.0, 1.0, 79.0, 49.0))
        gnd_zones = (
            f'  (zone (net 1) (net_name "GND") (layer "In1.Cu")\n'
            f'    (polygon (pts {p1})) (filled_polygon (layer "In1.Cu") (pts {p1})))\n'
            f'  (zone (net 1) (net_name "GND") (layer "In1.Cu")\n'
            f'    (polygon (pts {p2})) (filled_polygon (layer "In1.Cu") (pts {p2})))'
        )
    else:
        p_full = _pts_sexpr(_rect_poly(1.0, 1.0, 79.0, 49.0))
        gnd_zones = (
            f'  (zone (net 1) (net_name "GND") (layer "In1.Cu")\n'
            f'    (polygon (pts {p_full})) (filled_polygon (layer "In1.Cu") (pts {p_full})))\n'
            f'  (zone (net 5) (net_name "VDD_1V0") (layer "In3.Cu")\n'
            f'    (polygon (pts {p_full})) (filled_polygon (layer "In3.Cu") (pts {p_full})))\n'
            f'  (zone (net 1) (net_name "GND") (layer "In4.Cu")\n'
            f'    (polygon (pts {p_full})) (filled_polygon (layer "In4.Cu") (pts {p_full})))'
        )

    # Differential pair routing
    if long_via_stub:
        # S2: Transition F.Cu -> In2.Cu near top via full through-hole barrel leaving ~2.77 mm stub (+ nearby GND return vias)
        route_sexpr = (
            f'  (segment (start 15.0 {yp:.4f}) (end 35.0 {yp:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 2))\n'
            f'  (segment (start 15.0 {yn:.4f}) (end 35.0 {yn:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 3))\n'
            f'  (via (at 35.0 {yp:.4f}) (size 0.45) (drill 0.25) (layers "F.Cu" "B.Cu") (net 2))\n'
            f'  (via (at 35.0 {yn:.4f}) (size 0.45) (drill 0.25) (layers "F.Cu" "B.Cu") (net 3))\n'
            f'  (via (at 35.0 {yp - 1.2:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 1))\n'
            f'  (via (at 35.0 {yn + 1.2:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 1))\n'
            f'  (segment (start 35.0 {yp:.4f}) (end 60.0 {yp:.4f}) (width {w_mm:.4f}) (layer "In2.Cu") (net 2))\n'
            f'  (segment (start 35.0 {yn:.4f}) (end 60.0 {yn:.4f}) (width {w_mm:.4f}) (layer "In2.Cu") (net 3))'
        )
    elif not split_gnd_in1 and abs(w_mm - 0.13) < 0.025:
        # PASS (or S3/S5): F.Cu (30 mm) -> full F.Cu..B.Cu through via (0.0 mm stub <= 0.3 mm) + nearby GND return vias -> B.Cu (15 mm)
        route_sexpr = (
            f'  (segment (start 15.0 {yp:.4f}) (end 45.0 {yp:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 2))\n'
            f'  (segment (start 15.0 {yn:.4f}) (end 45.0 {yn:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 3))\n'
            f'  (via (at 45.0 {yp:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 2))\n'
            f'  (via (at 45.0 {yn:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 3))\n'
            f'  (via (at 45.0 {yp - 1.2:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 1))\n'
            f'  (via (at 45.0 {yn + 1.2:.4f}) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 1))\n'
            f'  (segment (start 45.0 {yp:.4f}) (end 60.0 {yp:.4f}) (width {w_mm:.4f}) (layer "B.Cu") (net 2))\n'
            f'  (segment (start 45.0 {yn:.4f}) (end 60.0 {yn:.4f}) (width {w_mm:.4f}) (layer "B.Cu") (net 3))'
        )
    else:
        # Single-layer F.Cu run for S1 (split plane) and S4 (width mismatch)
        route_sexpr = (
            f'  (segment (start 15.0 {yp:.4f}) (end 60.0 {yp:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 2))\n'
            f'  (segment (start 15.0 {yn:.4f}) (end 60.0 {yn:.4f}) (width {w_mm:.4f}) (layer "F.Cu") (net 3))'
        )

    # Parallel neighbor / aggressor trace for 35 mm on F.Cu
    agg_w = 0.13
    y_agg = yn + 0.5 * w_mm + neighbor_gap_mm + 0.5 * agg_w
    agg_sexpr = f'  (segment (start 18.0 {y_agg:.4f}) (end 53.0 {y_agg:.4f}) (width {agg_w:.4f}) (layer "F.Cu") (net 4))'

    # PDN capacitors bridging VDD_1V0 and GND
    if missing_mid_pdn:
        caps_spec = [
            ("C1", "100uF", "Capacitor_THT:CP_Radial_D8.0mm_P3.50mm", 10.0, 10.0),
            ("C2", "10nF", "Capacitor_SMD:C_0603_1608Metric", 20.0, 10.0),
        ]
    else:
        caps_spec = (
            [(f"CB{i}", "220uF", "Capacitor_SMD:C_1210_3225Metric", 5.0 + i * 4.0, 5.0) for i in range(2)]
            + [(f"CA{i}", "47uF", "Capacitor_SMD:C_0805_2012Metric", 5.0 + i * 3.0, 9.0) for i in range(4)]
            + [(f"CM{i}", "10uF", "Capacitor_SMD:C_0603_1608Metric", 5.0 + i * 2.5, 13.0) for i in range(6)]
            + [(f"CN{i}", "1uF", "Capacitor_SMD:C_0402_1005Metric", 5.0 + i * 2.0, 16.0) for i in range(8)]
            + [(f"CH{i}", "100nF", "Capacitor_SMD:C_0201_0603Metric", 5.0 + i * 1.8, 19.0) for i in range(12)]
            + [(f"CF{i}", "10nF", "Capacitor_SMD:C_0201_0603Metric", 5.0 + i * 1.8, 21.5) for i in range(10)]
        )

    caps_lines = []
    for ref, val, fp_id, cx, cy in caps_spec:
        caps_lines.append(
            f'  (footprint "{fp_id}" (layer "F.Cu") (at {cx:.2f} {cy:.2f})\n'
            f'    (property "Reference" "{ref}") (property "Value" "{val}")\n'
            f'    (pad "1" smd rect (at -0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 5 "VDD_1V0"))\n'
            f'    (pad "2" smd rect (at 0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 1 "GND"))\n'
            f'  )\n'
            f'  (via (at {cx - 0.50:.2f} {cy:.2f}) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 5))\n'
            f'  (via (at {cx + 0.50:.2f} {cy:.2f}) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))'
        )

    extra_rail = ""
    if include_5v_rail:
        extra_rail = (
            '  (net 6 "BUS_5V")\n'
            '  (footprint "Test:Term" (layer "F.Cu") (at 10.0 42.0) (property "Reference" "J1") (property "Value" "IN")\n'
            '    (pad "1" smd rect (at 0 0) (size 2.0 3.0) (layers "F.Cu") (net 6 "BUS_5V")))\n'
            '  (footprint "Test:Term" (layer "F.Cu") (at 70.0 42.0) (property "Reference" "J2") (property "Value" "OUT")\n'
            '    (pad "1" smd rect (at 0 0) (size 2.0 3.0) (layers "F.Cu") (net 6 "BUS_5V")))\n'
            '  (segment (start 10.0 42.0) (end 70.0 42.0) (width 3.0) (layer "F.Cu") (net 6))'
        )

    content = f'''(kicad_pcb (version 20260101) (generator "veriment_test")
  (general (thickness {stackup.total_thickness_mm:.4f}))
  (layers
    (0 "F.Cu" signal)
    (2 "In1.Cu" power)
    (4 "In2.Cu" signal)
    (6 "In3.Cu" power)
    (8 "In4.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
{su_sexpr}
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "HS_P")
  (net 3 "HS_N")
  (net 4 "AGG_CLK")
  (net 5 "VDD_1V0")
{extra_rail}
  (gr_rect (start 0 0) (end 80 50) (layer "Edge.Cuts") (width 0.1))
{gnd_zones}
{route_sexpr}
{agg_sexpr}
{chr(10).join(caps_lines)}
)'''
    pcb_path.write_text(content, encoding="utf-8")
    return pcb_path


# ==============================================================================
# 1. Analytical & Standards Cross-Validation
# ==============================================================================

def test_canonical_em_cross_sections_within_2_5_pct():
    """Verify 2D Laplace FEM solver matches Hammerstad/Wadell/Cohn analytical Z0/Zdiff within < 2.5%."""
    # 1. 50-ohm Microstrip (bare FR4, Hammerstad-Jensen reference)
    em_ms = solve_2d_cross_section_em(
        "microstrip", w_mm=0.345, h1_mm=0.20, er=4.5, t_mm=0.035, include_solder_mask=False
    )
    z_ms_ana, _ = analytic_microstrip_z0(0.345, 0.20, 4.5, 0.035)
    err_ms = abs(em_ms.z0_ohm - z_ms_ana) / z_ms_ana * 100.0
    assert 48.0 <= em_ms.z0_ohm <= 52.0
    assert err_ms < 2.5
    assert em_ms.analytic_delta_pct is not None and em_ms.analytic_delta_pct < 2.5

    # 2. 50-ohm Symmetric Stripline (Wadell/Cohn reference)
    em_sl = solve_2d_cross_section_em(
        "stripline", w_mm=0.16, h1_mm=0.20, h2_mm=0.20, er=4.35, t_mm=0.0175
    )
    z_sl_ana = analytic_stripline_z0(0.16, 0.20 + 0.0175 + 0.20, 4.35, 0.0175)
    err_sl = abs(em_sl.z0_ohm - z_sl_ana) / z_sl_ana * 100.0
    assert 48.0 <= em_sl.z0_ohm <= 52.0
    assert err_sl < 2.5
    assert em_sl.analytic_delta_pct is not None and em_sl.analytic_delta_pct < 2.5

    # 3. 100-ohm Edge-Coupled Differential Microstrip
    em_dms = solve_2d_cross_section_em(
        "diff_microstrip", w_mm=0.25, s_mm=0.25, h1_mm=0.20, er=4.5, t_mm=0.035, include_solder_mask=False
    )
    z_dms_ana, _, _ = analytic_diff_microstrip(0.25, 0.25, 0.20, 4.5, 0.035)
    err_dms = abs(em_dms.z_diff_ohm - z_dms_ana) / z_dms_ana * 100.0
    assert 96.0 <= em_dms.z_diff_ohm <= 104.0
    assert err_dms < 2.5
    assert em_dms.analytic_delta_pct is not None and em_dms.analytic_delta_pct < 2.5

    # 4. 100-ohm Edge-Coupled Differential Stripline
    em_dsl = solve_2d_cross_section_em(
        "diff_stripline", w_mm=0.115, s_mm=0.18, h1_mm=0.20, h2_mm=0.20, er=4.35, t_mm=0.0175
    )
    z_dsl_ana, _, _ = analytic_diff_stripline(0.115, 0.18, 0.20 + 0.0175 + 0.20, 4.35, 0.0175)
    err_dsl = abs(em_dsl.z_diff_ohm - z_dsl_ana) / z_dsl_ana * 100.0
    assert 96.0 <= em_dsl.z_diff_ohm <= 104.0
    assert err_dsl < 2.5
    assert em_dsl.analytic_delta_pct is not None and em_dsl.analytic_delta_pct < 2.5


def test_dc_busbar_ir_drop_matches_analytical_40x5_2oz_50a(tmp_path: Path):
    """Verify 40 x 5 mm 2 oz Cu 50 A DC busbar resistance & V_drop match R = rho(T)*L/(W*t) within < 2.5%."""
    su_sexpr = "\n".join(STACKUP_PRESETS["JLC_2L_2OZ"].to_kicad_sexpr_lines())
    L_mm, W_mm, t_mm = 40.0, 5.0, 0.070
    x0, x1 = 10.0, 10.0 + L_mm
    y0, y1 = 10.0 - 0.5 * W_mm, 10.0 + 0.5 * W_mm
    poly = _pts_sexpr(_rect_poly(x0, y0, x1, y1))

    pcb_path = tmp_path / "busbar_40x5_2oz.kicad_pcb"
    pcb_path.write_text(f'''(kicad_pcb (version 20260101) (generator "veriment_test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup
{su_sexpr}
  )
  (net 0 "")
  (net 1 "BUS_50A")
  (gr_rect (start 0 0) (end 60 20) (layer "Edge.Cuts") (width 0.1))
  (footprint "Test:Terminal" (layer "F.Cu") (at {x0} 10.0)
    (property "Reference" "J1") (property "Value" "SRC")
    (pad "1" smd rect (at 0 0) (size 0.20 {W_mm}) (layers "F.Cu") (net 1 "BUS_50A"))
  )
  (footprint "Test:Terminal" (layer "F.Cu") (at {x1} 10.0)
    (property "Reference" "J2") (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 0.20 {W_mm}) (layers "F.Cu") (net 1 "BUS_50A"))
  )
  (zone (net 1) (net_name "BUS_50A") (layer "F.Cu")
    (polygon (pts {poly}))
    (filled_polygon (layer "F.Cu") (pts {poly}))
  )
)''', encoding="utf-8")

    geom = extract_pcb_geometry(pcb_path)
    i_load = 50.0
    for temp_c in (25.0, 85.0):
        ir = solve_dc_ir_drop(
            geom, "BUS_50A", source_pads=["J1.1"], sinks={"J2.1": i_load}, v_nom_v=48.0, t_uniform_c=temp_c
        )
        rho_t = RHO_CU_20C * (1.0 + ALPHA_CU * (temp_c - 20.0))
        r_ana_mohm = rho_t * (L_mm * 1e-3) / ((W_mm * 1e-3) * (t_mm * 1e-3)) * 1e3
        v_ana_mv = i_load * r_ana_mohm

        r_err_pct = abs(ir.r_path_mohm - r_ana_mohm) / r_ana_mohm * 100.0
        v_err_pct = abs(ir.v_drop_mv - v_ana_mv) / v_ana_mv * 100.0
        assert ir.disconnected_sinks == 0
        assert r_err_pct < 2.5, f"At {temp_c}C: R_sim={ir.r_path_mohm:.4f} vs R_ana={r_ana_mohm:.4f} mOhm"
        assert v_err_pct < 2.5, f"At {temp_c}C: V_sim={ir.v_drop_mv:.2f} vs V_ana={v_ana_mv:.2f} mV"


def test_coupled_electro_thermal_ipc2152_cross_check(tmp_path: Path):
    """Verify coupled electro-thermal steady-state dT scales physically and agrees in order-of-magnitude with IPC-2152."""
    su_sexpr = "\n".join(STACKUP_PRESETS["JLC_2L_1OZ"].to_kicad_sexpr_lines())
    pcb_path = tmp_path / "ipc2152_trace.kicad_pcb"
    pcb_path.write_text(f'''(kicad_pcb (version 20260101) (generator "veriment_test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup
{su_sexpr}
  )
  (net 0 "")
  (net 1 "SIG_PWR")
  (gr_rect (start 0 0) (end 80 15) (layer "Edge.Cuts") (width 0.1))
  (footprint "Test:Pad" (layer "F.Cu") (at 5.0 7.5)
    (property "Reference" "J1") (property "Value" "SRC")
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG_PWR"))
  )
  (footprint "Test:Pad" (layer "F.Cu") (at 75.0 7.5)
    (property "Reference" "J2") (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG_PWR"))
  )
  (segment (start 5.0 7.5) (end 75.0 7.5) (width 0.5) (layer "F.Cu") (net 1))
)''', encoding="utf-8")

    geom = extract_pcb_geometry(pcb_path)
    rises: List[float] = []
    for current_a in (2.0, 3.5, 5.0):
        ir_cold = solve_dc_ir_drop(
            geom, "SIG_PWR", source_pads=["J1.1"], sinks={"J2.1": current_a}, v_nom_v=12.0, t_uniform_c=25.0
        )
        irs, th = solve_coupled_electro_thermal(
            geom,
            [{"net": "SIG_PWR", "source_pads": ["J1.1"], "sinks": {"J2.1": current_a}, "v_nom_v": 12.0}],
            t_amb_c=25.0,
            passes=3,
        )
        ipc_dt = ipc2152_temp_rise_c(current_a, 0.5, 0.035, internal=False)
        ratio = th.t_rise_c / ipc_dt
        assert 0.35 <= ratio <= 1.25, f"I={current_a}A: sim dT={th.t_rise_c:.2f}C vs IPC-2152={ipc_dt:.2f}C"
        # Positive rho(T) thermal coupling increases dissipation above isothermal 25 C baseline
        assert irs[0].p_joule_w > ir_cold.p_joule_w
        rises.append(th.t_rise_c)

    # Monotonic super-linear temperature rise with current
    assert rises[0] < rises[1] < rises[2]
    assert rises[2] / rises[0] > 5.0  # I^2 = (5/2)^2 = 6.25 plus positive rho(T) feedback


# ==============================================================================
# 2. High-Power 100 V / 80 A `HEAVY_CU_4L_3OZ` Torture Suite (+ PCBBuilder RT)
# ==============================================================================

def test_heavy_cu_100v_80a_pass_and_canaries(tmp_path: Path):
    """Test 100 V / 80 A HEAVY_CU_4L_3OZ PASS baseline and P1/P2/P3 fail canaries."""
    rail_cfg = {
        "rails": [{"net": "HV_100V", "source_pads": ["J1.1"], "sinks": {"J2.1": 80.0}, "v_nom_v": 100.0, "max_vdrop_mv": 200.0}],
        "net_voltages": {"HV_100V": 100.0, "GND": 0.0},
        "max_board_temp_c": 95.0,
        "max_current_density_a_mm2": 80.0,
        "max_via_current_a": 4.5,
    }

    # PASS: Wide 3oz/2oz/3oz busbars, 54 stitching vias (>= 24), 2.5 mm HV clearance (>= 1.5 mm)
    p_pass = _write_heavy_cu_power_pcb(tmp_path / "hp_pass.kicad_pcb", hv_gap_mm=2.5)
    geom_pass = extract_pcb_geometry(p_pass)
    assert len(geom_pass.vias_for_net("HV_100V")) >= 24
    irs_pass, th_pass = solve_coupled_electro_thermal(geom_pass, rail_cfg["rails"], t_amb_c=25.0)
    hv_ipc_pass = audit_hv_clearance_creepage(geom_pass, rail_cfg["net_voltages"], standard="IPC2221B")
    hv_iec_pass = audit_hv_clearance_creepage(geom_pass, rail_cfg["net_voltages"], standard="IEC62368")
    assert irs_pass[0].v_drop_mv < 200.0
    assert irs_pass[0].j_max_a_mm2 < 80.0
    assert irs_pass[0].i_via_max_a < 4.5
    assert th_pass.t_max_c < 95.0
    assert hv_ipc_pass.passed is True and hv_ipc_pass.min_margin_mm >= 1.5
    assert hv_iec_pass.passed is True
    cards_pass = run_pcb_power_thermal(_make_design_ir(tmp_path, p_pass, pcb_name="HP_PASS", pcb_physics_cfg=rail_cfg), tmp_path / "out_pass")
    assert len(cards_pass) == 1 and cards_pass[0].status == Status.PASS

    # FAIL Canary P1: 2.0 mm copper neckdown carrying 80 A
    p_p1 = _write_heavy_cu_power_pcb(tmp_path / "hp_p1.kicad_pcb", neckdown_width_mm=2.0)
    geom_p1 = extract_pcb_geometry(p_p1)
    irs_p1, th_p1 = solve_coupled_electro_thermal(geom_p1, rail_cfg["rails"], t_amb_c=25.0)
    assert irs_p1[0].v_drop_mv > 200.0
    assert irs_p1[0].j_max_a_mm2 > 200.0
    assert th_p1.t_max_c > 120.0
    cards_p1 = run_pcb_power_thermal(_make_design_ir(tmp_path, p_p1, pcb_name="HP_P1", pcb_physics_cfg=rail_cfg), tmp_path / "out_p1")
    assert cards_p1[0].status == Status.FAIL
    msgs_p1 = " | ".join(c.message for c in cards_p1[0].culprits)
    assert "IR drop" in msgs_p1 and "Current density" in msgs_p1 and "temperature" in msgs_p1

    # FAIL Canary P2: Only 2 x 0.3 mm drill vias carrying 80 A F.Cu -> B.Cu
    p_p2 = _write_heavy_cu_power_pcb(tmp_path / "hp_p2.kicad_pcb", few_vias_canary=True)
    geom_p2 = extract_pcb_geometry(p_p2)
    irs_p2, th_p2 = solve_coupled_electro_thermal(geom_p2, rail_cfg["rails"], t_amb_c=25.0)
    assert irs_p2[0].i_via_max_a > 30.0
    assert th_p2.t_max_c > 95.0
    cards_p2 = run_pcb_power_thermal(_make_design_ir(tmp_path, p_p2, pcb_name="HP_P2", pcb_physics_cfg=rail_cfg), tmp_path / "out_p2")
    assert cards_p2[0].status == Status.FAIL
    msgs_p2 = " | ".join(c.message for c in cards_p2[0].culprits)
    assert "Via barrel current" in msgs_p2 and "temperature" in msgs_p2

    # FAIL Canary P3: 0.15 mm gap between 100 V HV net and GND
    p_p3 = _write_heavy_cu_power_pcb(tmp_path / "hp_p3.kicad_pcb", hv_gap_mm=0.15)
    geom_p3 = extract_pcb_geometry(p_p3)
    hv_ipc_p3 = audit_hv_clearance_creepage(geom_p3, rail_cfg["net_voltages"], standard="IPC2221B")
    hv_iec_p3 = audit_hv_clearance_creepage(geom_p3, rail_cfg["net_voltages"], standard="IEC62368")
    assert hv_ipc_p3.passed is False and len(hv_ipc_p3.violations) >= 1
    assert hv_ipc_p3.violations[0].measured_mm == pytest.approx(0.15, abs=0.04)
    assert hv_iec_p3.passed is False and len(hv_iec_p3.violations) >= 1
    cards_p3 = run_pcb_power_thermal(_make_design_ir(tmp_path, p_p3, pcb_name="HP_P3", pcb_physics_cfg=rail_cfg), tmp_path / "out_p3")
    assert cards_p3[0].status == Status.FAIL
    assert any("HV clearance" in c.message for c in cards_p3[0].culprits)


def test_real_kicad10_pcb_builder_round_trip_erc_drc_and_physics(tmp_path: Path):
    """Run (with KiCad 10 where it is installed, on our own elsewhere) SchematicBuilder + PCBBuilder.build() round-trip with real ERC, DRC & physics."""
    sch = SchematicBuilder("HeavyCuRoundtrip", title="KiCad 10 Round-Trip")
    sch.design_rules["min_clearance"] = 0.25
    sch.add_netclass(NetClassSpec("HV_BUS", clearance=0.40, track_width=2.5, via_diameter=1.0, via_drill=0.5, patterns=["HV_BUS"]))

    j1 = sch.place(
        "Connector_Generic:Conn_01x02", "J1", "PWR_IN",
        "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", 80.0, 80.0,
    )
    sch.place(
        "Connector_Generic:Conn_01x02", "J2", "PWR_OUT",
        "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", 130.0, 80.0,
    )
    sch.place("Device:R", "R1", "10k", "Resistor_SMD:R_0603_1608Metric", 105.0, 65.0)
    sch.place("Device:C", "C1", "100nF", "Capacitor_SMD:C_0603_1608Metric", 105.0, 95.0)

    sch.auto_stub_label("J1", "1", "HV_BUS")
    sch.auto_stub_pwr("J1", "2", "GND")
    sch.auto_stub_label("J2", "1", "HV_BUS")
    sch.auto_stub_pwr("J2", "2", "GND")
    sch.auto_stub_label("R1", "1", "HV_BUS")
    sch.auto_stub_pwr("R1", "2", "GND")
    sch.auto_stub_label("C1", "1", "HV_BUS")
    sch.auto_stub_pwr("C1", "2", "GND")
    sch.add_pwr("PWR_FLAG", j1["2"][0] - 7.62, j1["2"][1])
    assert sch.pre_erc_check() == []

    pcb = PCBBuilder("HeavyCuRoundtrip", 60.0, 35.0, stackup="HEAVY_CU_4L_3OZ", routable_layers=["F.Cu", "B.Cu"])
    pcb.place("J1", 10.0, 17.5)
    pcb.place("J2", 50.0, 17.5)
    pcb.place("R1", 30.0, 10.0)
    pcb.place("C1", 30.0, 25.0)
    pcb.add_route_rule(RouteRule("HV_BUS", width_mm=2.5, clearance_mm=0.40, via_dia_mm=1.0, via_drill_mm=0.5))
    pcb.add_zone(ZoneSpec("In1.Cu", "GND", pcb.inset_board_polygon(0.8), clearance_mm=0.40, thermal_relief=False))
    pcb.add_zone(ZoneSpec("In2.Cu", "HV_BUS", _rect_poly(8.0, 10.0, 52.0, 22.0), clearance_mm=0.40, thermal_relief=False))

    build_dir = tmp_path / "kicad_rt"
    res = pcb.build(build_dir, sch, export_renders=False, export_manufacturing=False, fail_on_erc_drc=True)
    assert res["erc_errors"] == 0
    assert res["drc_errors"] == 0
    assert res["unconnected_items"] == 0

    geom = extract_pcb_geometry(res["pcb_path"])
    assert geom.stackup.copper_layer_count == 4
    assert geom.zones_filled is True
    irs, th = solve_coupled_electro_thermal(
        geom, [{"net": "HV_BUS", "source_pads": ["J1.1"], "sinks": {"J2.1": 25.0}, "v_nom_v": 100.0}]
    )
    hv = audit_hv_clearance_creepage(geom, {"HV_BUS": 100.0, "GND": 0.0})
    assert irs[0].disconnected_sinks == 0
    assert irs[0].v_drop_mv < 150.0
    assert th.t_max_c < 75.0
    assert hv.passed is True


# ==============================================================================
# 3. High-Speed 5-10 Gbps `JLC_6L_3313_HS` Torture Suite
# ==============================================================================

def test_high_speed_6l_3313_pass_and_canaries(tmp_path: Path):
    """Test 5-10 Gbps JLC_6L_3313_HS PASS baseline and S1/S2/S3/S4/S5 fail canaries."""
    if find_ngspice_dll() is None:
        pytest.skip("KiCad ngspice.dll not installed")

    hs_cfg_10g = [{"name": "SERDES_10G", "nets": ["HS_P", "HS_N"], "z_target_ohm": 100.0, "z_tol_pct": 10.0, "bitrate_gbps": 10.0, "rise_time_ps": 35.0, "max_crosstalk_pct": 5.0}]
    hs_cfg_5g = [{"name": "SERDES_5G", "nets": ["HS_P", "HS_N"], "z_target_ohm": 100.0, "z_tol_pct": 10.0, "bitrate_gbps": 5.0, "rise_time_ps": 45.0, "max_crosstalk_pct": 5.0}]
    pdn_cfg = [{"net": "VDD_1V0", "gnd_net": "GND", "v_nom_v": 1.0, "ripple_pct": 5.0, "i_transient_a": 1.0}]

    # PASS: Calibrated 100-ohm diff pair (0.13/0.20 mm), In1.Cu/In4.Cu GND ref, 0 mm stub via + GND return vias, >= 4W neighbor, balanced PDN
    p_pass = _write_high_speed_6l_pcb(tmp_path / "hs_pass.kicad_pcb", neighbor_gap_mm=0.90)
    geom_pass = extract_pcb_geometry(p_pass)
    hr_10g = audit_pcb_high_speed(geom_pass, hs_cfg_10g)[0]
    hr_5g = audit_pcb_high_speed(geom_pass, hs_cfg_5g)[0]
    pr_pass = audit_pdn_impedance(geom_pass, pdn_cfg)[0]
    assert hr_5g["passed"] is True and hr_5g["failures"] == []
    assert hr_10g["passed"] is True and hr_10g["failures"] == []
    assert 96.0 <= hr_10g["z_fem_ohm"] <= 104.0
    assert hr_10g["rpd_count"] == 0
    assert hr_10g["return_via_gap_mm"] <= 3.5
    assert hr_10g["worst_via_stub_mm"] <= 0.3
    assert hr_10g["eye_height_mv"] >= 350.0 and hr_10g["eye_width_ui"] >= 0.70
    assert pr_pass["passed"] is True and pr_pass["z_peak_ohm"] <= pr_pass["z_target_ohm"]
    cards_pass = run_pcb_em_si(
        _make_design_ir(tmp_path, p_pass, pcb_name="HS_PASS", pcb_em_si_cfg={"channels": hs_cfg_10g, "pdn_rails": pdn_cfg}),
        tmp_path / "out_hs_pass",
    )
    assert len(cards_pass) == 1 and cards_pass[0].status == Status.PASS

    # FAIL Canary S1: Reference ground plane split/void on In1.Cu -> RPD detected
    p_s1 = _write_high_speed_6l_pcb(tmp_path / "hs_s1.kicad_pcb", split_gnd_in1=True)
    hr_s1 = audit_pcb_high_speed(extract_pcb_geometry(p_s1), hs_cfg_10g)[0]
    assert hr_s1["passed"] is False
    assert hr_s1["rpd_count"] >= 1
    assert any("return-path discontinuity" in f for f in hr_s1["failures"])

    # FAIL Canary S2: Signal switches F.Cu <-> In2.Cu leaving ~2.5-3.0 mm open plated barrel stub at 10 Gbps
    p_s2 = _write_high_speed_6l_pcb(tmp_path / "hs_s2.kicad_pcb", long_via_stub=True)
    hr_s2 = audit_pcb_high_speed(extract_pcb_geometry(p_s2), hs_cfg_10g)[0]
    assert hr_s2["passed"] is False
    assert 2.4 <= hr_s2["worst_via_stub_mm"] <= 3.1
    assert hr_s2["via_stub_res_ghz"] is not None and hr_s2["via_stub_res_ghz"] < 20.0
    assert any("Via open stub" in f for f in hr_s2["failures"])

    # FAIL Canary S3: Parallel aggressor only 0.12 mm away for 35 mm -> NEXT/FEXT crosstalk fail
    p_s3 = _write_high_speed_6l_pcb(tmp_path / "hs_s3.kicad_pcb", neighbor_gap_mm=0.12)
    hr_s3 = audit_pcb_high_speed(extract_pcb_geometry(p_s3), hs_cfg_10g)[0]
    assert hr_s3["passed"] is False
    assert hr_s3["crosstalk"] and hr_s3["crosstalk"][0]["victim_swing_pct"] > 5.0
    assert any("Crosstalk" in f for f in hr_s3["failures"])

    # FAIL Canary S4: Gross trace width mismatch (both 1.2 mm wide and 0.07 mm narrow vs 100 ohm target)
    p_s4_wide = _write_high_speed_6l_pcb(tmp_path / "hs_s4_wide.kicad_pcb", w_mm=1.20)
    hr_s4_wide = audit_pcb_high_speed(extract_pcb_geometry(p_s4_wide), hs_cfg_10g)[0]
    assert hr_s4_wide["passed"] is False
    assert hr_s4_wide["z_fem_ohm"] < 40.0 and hr_s4_wide["z_err_pct"] > 50.0
    assert hr_s4_wide["z_tdr_min_ohm"] < 45.0
    assert hr_s4_wide["eye_height_mv"] < 0.70 * hr_10g["eye_height_mv"]
    assert any("Impedance" in f for f in hr_s4_wide["failures"])
    assert any("Eye closed" in f for f in hr_s4_wide["failures"])

    p_s4_narrow = _write_high_speed_6l_pcb(tmp_path / "hs_s4_narrow.kicad_pcb", w_mm=0.07)
    hr_s4_narrow = audit_pcb_high_speed(extract_pcb_geometry(p_s4_narrow), hs_cfg_10g)[0]
    assert hr_s4_narrow["passed"] is False
    assert hr_s4_narrow["z_fem_ohm"] > 112.0 and hr_s4_narrow["z_err_pct"] > 10.0
    assert hr_s4_narrow["z_tdr_max_ohm"] > 130.0
    assert any("Impedance" in f for f in hr_s4_narrow["failures"])

    # FAIL Canary S5: PDN missing mid-frequency capacitor bank -> anti-resonance spike above Z_target
    p_s5 = _write_high_speed_6l_pcb(tmp_path / "hs_s5.kicad_pcb", missing_mid_pdn=True)
    geom_s5 = extract_pcb_geometry(p_s5)
    pr_s5 = audit_pdn_impedance(geom_s5, pdn_cfg)[0]
    assert pr_s5["passed"] is False
    assert pr_s5["z_peak_ohm"] > pr_s5["z_target_ohm"] * 5.0
    cards_s5 = run_pcb_em_si(
        _make_design_ir(tmp_path, p_s5, pcb_name="HS_S5", pcb_em_si_cfg={"channels": hs_cfg_10g, "pdn_rails": pdn_cfg}),
        tmp_path / "out_hs_s5",
    )
    assert cards_s5[0].status == Status.FAIL
    assert any("PDN" in c.message for c in cards_s5[0].culprits)


# ==============================================================================
# 4. Performance Gate (< 15.0 s combined extraction + pcb_physics + pcb_em_si)
# ==============================================================================

def test_combined_extraction_physics_em_si_runtime_under_15s(tmp_path: Path):
    """Assert combined extract_pcb_geometry + run_pcb_power_thermal + run_pcb_em_si runs < 15.0 s."""
    if find_ngspice_dll() is None:
        pytest.skip("KiCad ngspice.dll not installed")
    pcb_path = _write_high_speed_6l_pcb(tmp_path / "perf_mixed.kicad_pcb", neighbor_gap_mm=0.90, include_5v_rail=True)
    design = _make_design_ir(
        tmp_path,
        pcb_path,
        pcb_name="MixedPerfBoard",
        pcb_physics_cfg={
            "rails": [{"net": "BUS_5V", "source_pads": ["J1.1"], "sinks": {"J2.1": 3.0}, "v_nom_v": 5.0}],
            "net_voltages": {"BUS_5V": 5.0, "GND": 0.0},
        },
        pcb_em_si_cfg={
            "channels": [{"name": "PCIE_10G", "nets": ["HS_P", "HS_N"], "z_target_ohm": 100.0, "z_tol_pct": 10.0, "bitrate_gbps": 10.0}],
            "pdn_rails": [{"net": "VDD_1V0", "gnd_net": "GND", "v_nom_v": 1.0, "ripple_pct": 5.0, "i_transient_a": 1.0}],
        },
    )

    t0 = time.perf_counter()
    geom = extract_pcb_geometry(pcb_path)
    pwr_cards = run_pcb_power_thermal(design, tmp_path / "perf_pwr")
    em_cards = run_pcb_em_si(design, tmp_path / "perf_em")
    elapsed_s = time.perf_counter() - t0

    assert len(geom.copper_layer_names) == 6
    assert pwr_cards[0].status == Status.PASS
    assert em_cards[0].status == Status.PASS
    assert elapsed_s < 15.0, f"Combined pipeline took {elapsed_s:.2f} s (limit 15.0 s)"


# ==============================================================================
# 5. KiCad Modeler `schematic.py` Unit Tests
# ==============================================================================

@pytest.mark.skipif(not kicad_can_build(), reason="compares with KiCad 10, which isn't installed")
def test_schematic_auto_stubs_nc_and_pre_erc_catches_bugs(tmp_path: Path):
    """Test auto_stub_label, auto_stub_pwr, auto_nc_unused, and pre_erc_check() wire-through-pin & shorted nets."""
    # 1. Clean schematic using auto_stub_label (local + global), auto_stub_pwr, and auto_nc_unused
    sch = SchematicBuilder("SchModelerUnit", title="Schematic Modeler Unit")
    j_pins = sch.place(
        "Connector_Generic:Conn_01x04", "J1", "HDR4",
        "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", 80.0, 80.0,
    )
    u_pins = sch.place(
        "Regulator_Linear:AMS1117-3.3", "U1", "AMS1117-3.3",
        "Package_TO_SOT_SMD:SOT-223-3_TabPin2", 140.0, 80.0,
    )
    sch.place("Device:R", "R1", "1k", "Resistor_SMD:R_0603_1608Metric", 180.0, 80.0)

    # Verify outward extension away from component center
    vin_end = sch.auto_stub_label("J1", "1", "VIN")
    gnd_end = sch.auto_stub_pwr("J1", "2", "GND")
    assert vin_end[0] < j_pins["1"][0]  # Conn_01x04 pins point left
    assert gnd_end[0] < j_pins["2"][0]

    marked_nc = sch.auto_nc_unused("J1")
    assert set(marked_nc) == {"3", "4"}

    u_gnd_end = sch.auto_stub_pwr("U1", "1", "GND")
    u_vout_end = sch.auto_stub_label("U1", "2", "VOUT_3V3", global_label=True)
    u_vin_end = sch.auto_stub_label("U1", "3", "VIN")
    assert u_gnd_end[1] > u_pins["1"][1]   # Bottom GND pin extends downward (+Y in schematic coords)
    assert u_vout_end[0] > u_pins["2"][0]  # Right output pin extends rightward
    assert u_vin_end[0] < u_pins["3"][0]   # Left input pin extends leftward

    sch.auto_stub_label("R1", "1", "VOUT_3V3", global_label=True)
    sch.auto_stub_pwr("R1", "2", "GND")
    sch.add_pwr("PWR_FLAG", gnd_end[0], gnd_end[1])
    sch.add_pwr("PWR_FLAG", vin_end[0], vin_end[1])

    assert sch.pre_erc_check() == []
    sch_files = sch.write(tmp_path / "sch_ok")
    kicad_cli = find_kicad_cli()
    assert kicad_cli is not None
    erc_json = tmp_path / "sch_ok" / "erc.json"
    subprocess.run(
        [str(kicad_cli), "sch", "erc", "--format", "json", "--severity-all", "-o", str(erc_json), str(sch_files["sch"])],
        check=False, capture_output=True, text=True, timeout=60,
    )
    erc_data = json.loads(erc_json.read_text(encoding="utf-8"))
    erc_errors = [v for s in erc_data.get("sheets", []) for v in s.get("violations", []) if v.get("severity") == "error"]
    assert erc_errors == []

    # 2. Wire-through-pin bug + accidental net short caught by pre_erc_check()
    sch_wtp = SchematicBuilder("SchWireThroughPin", title="Wire Through Pin")
    p_hdr = sch_wtp.place(
        "Connector_Generic:Conn_01x04", "J1", "HDR4",
        "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", 80.0, 80.0,
    )
    # Vertical wire from J1.1 to J1.3 passes straight through J1.2
    sch_wtp.add_wire(p_hdr["1"][0], p_hdr["1"][1], p_hdr["3"][0], p_hdr["3"][1])
    sch_wtp.add_label("SIG_A", p_hdr["1"][0], p_hdr["1"][1])
    sch_wtp.add_pwr("GND", p_hdr["3"][0], p_hdr["3"][1])
    sch_wtp.auto_nc_unused("J1")

    issues_wtp = sch_wtp.pre_erc_check()
    assert any("passes through pin J1.2" in msg for msg in issues_wtp)
    assert any("Shorted nets in schematic" in msg and "GND" in msg and "SIG_A" in msg for msg in issues_wtp)

    # 3. Direct shorted-net bug (+3V3 shorted to GND) caught by pre_erc_check()
    sch_short = SchematicBuilder("SchShortedNets", title="Shorted Nets")
    r_pins = sch_short.place("Device:R", "R1", "0R", "Resistor_SMD:R_0603_1608Metric", 100.0, 80.0)
    sch_short.auto_stub_pwr("R1", "1", "+3V3")
    sch_short.auto_stub_pwr("R1", "2", "GND")
    sch_short.add_wire(r_pins["1"][0], r_pins["1"][1], r_pins["2"][0], r_pins["2"][1])

    issues_short = sch_short.pre_erc_check()
    assert any("Shorted nets in schematic" in msg and "+3V3" in msg and "GND" in msg for msg in issues_short)



# ==============================================================================
# 6. Critic R1 Regression Unit Tests (HP-01..07, HS-01..06, KC-01/02/04/05)
# ==============================================================================

def test_critic_r1_hp01_hp02_hp03_kc02_standards_slots_vertical_and_fail_closed(tmp_path: Path):
    """Verify HP-01 (B2/B4 tables), HP-02 (IEC62368, altitude, milled slot, vertical), HP-03/KC-02 (fail-closed, cutouts, pad angle)."""
    # HP-01 & HP-02 table exactness
    assert ipc2221b_min_clearance_mm(400.0, "B2") == pytest.approx(2.50, abs=1e-6)
    assert ipc2221b_min_clearance_mm(100.0, "B2") == pytest.approx(0.60, abs=1e-6)
    assert ipc2221b_min_clearance_mm(100.0, "B4") == pytest.approx(0.13, abs=1e-6)
    assert iec62368_creepage_mm(400.0) == pytest.approx(4.00, abs=1e-6)
    assert iec60664_altitude_factor(5000.0) == pytest.approx(1.48, abs=1e-6)

    su2 = "\n".join(STACKUP_PRESETS["JLC_2L_1OZ"].to_kicad_sexpr_lines())

    # HP-01: 0.20 mm gap @ 100 V passes coated track-to-track (B4=0.13) but FAILS when an exposed pad (B2=0.60) is present
    p_coat = tmp_path / "hp01_coat.kicad_pcb"
    p_coat.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su2}\n  ) (net 0 "") (net 1 "HV_100V") (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (width 0.1))
  (segment (start 5 10) (end 35 10) (width 0.4) (layer "F.Cu") (net 1))
  (segment (start 5 10.60) (end 35 10.60) (width 0.4) (layer "F.Cu") (net 2))
)''', encoding="utf-8")
    hv_coat = audit_hv_clearance_creepage(extract_pcb_geometry(p_coat), {"HV_100V": 100.0, "GND": 0.0}, standard="IPC2221B")
    assert hv_coat.passed is True

    p_exp = tmp_path / "hp01_exp.kicad_pcb"
    p_exp.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su2}\n  ) (net 0 "") (net 1 "HV_100V") (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (width 0.1))
  (segment (start 5 10) (end 35 10) (width 0.4) (layer "F.Cu") (net 1))
  (footprint "T:P" (layer "F.Cu") (at 20 10.60) (property "Reference" "J1") (property "Value" "PAD")
    (pad "1" smd rect (at 0 0) (size 1.0 0.4) (layers "F.Cu") (net 2 "GND")))
)''', encoding="utf-8")
    hv_exp = audit_hv_clearance_creepage(extract_pcb_geometry(p_exp), {"HV_100V": 100.0, "GND": 0.0}, standard="IPC2221B")
    assert hv_exp.passed is False and hv_exp.violations[0].required_mm == pytest.approx(0.60, abs=1e-4)

    # HP-02 + KC-02: Altitude scaling (>2000 m), milled Edge.Cuts slot geodesic detour, and cutout extraction
    def _write_400v_slot_pcb(fname: str, with_slot: bool) -> Path:
        slot_sx = '  (gr_rect (start 21.3 12.0) (end 21.7 18.0) (layer "Edge.Cuts") (width 0.1))' if with_slot else ""
        p = tmp_path / fname
        p.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su2}\n  ) (net 0 "") (net 1 "HV_400V") (net 2 "GND")
  (gr_rect (start 0 0) (end 45 30) (layer "Edge.Cuts") (width 0.1))
{slot_sx}
  (footprint "T:P" (layer "F.Cu") (at 19.5 15.0 90)
    (property "Reference" "J1") (property "Value" "HV")
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "HV_400V")))
  (footprint "T:P" (layer "F.Cu") (at 23.5 15.0 90)
    (property "Reference" "J2") (property "Value" "GND")
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "GND")))
  (footprint "T:P" (layer "F.Cu") (at 40.0 25.0 90)
    (property "Reference" "J_ROT") (property "Value" "ROT")
    (pad "1" smd rect (at 0 0 45) (size 1.0 0.5) (layers "F.Cu") (net 2 "GND")))
)''', encoding="utf-8")
        return p

    g_noslot = extract_pcb_geometry(_write_400v_slot_pcb("no_slot.kicad_pcb", False))
    g_slot = extract_pcb_geometry(_write_400v_slot_pcb("with_slot.kicad_pcb", True))
    assert len(g_noslot.cutouts_mm) == 0
    assert len(g_slot.cutouts_mm) == 1
    # KC-02: Missing pad angle defaults to 0.0 (not frot=90.0); explicit pad angle=45.0 is preserved
    assert g_noslot.find_pad("J1", "1")[0].angle_deg == pytest.approx(0.0)
    assert g_noslot.find_pad("J_ROT", "1")[0].angle_deg == pytest.approx(45.0)

    # 3.0 mm gap at 400 V: passes IPC2221B at 2000 m (req=2.50), fails at 5000 m (req=2.50*1.48=3.70)
    hv_2k = audit_hv_clearance_creepage(g_noslot, {"HV_400V": 400.0, "GND": 0.0}, standard="IPC2221B", altitude_m=2000.0)
    hv_5k = audit_hv_clearance_creepage(g_noslot, {"HV_400V": 400.0, "GND": 0.0}, standard="IPC2221B", altitude_m=5000.0)
    assert hv_2k.passed is True
    assert hv_5k.passed is False and hv_5k.min_margin_mm == pytest.approx(-0.70, abs=0.05)

    # IEC 62368 creepage (req=4.00 mm): 3.0 mm straight path FAILS without slot, PASSES with milled 6 mm slot detour
    hv_iec_no = audit_hv_clearance_creepage(g_noslot, {"HV_400V": 400.0, "GND": 0.0}, standard="IEC62368")
    hv_iec_sl = audit_hv_clearance_creepage(g_slot, {"HV_400V": 400.0, "GND": 0.0}, standard="IEC62368")
    assert hv_iec_no.passed is False and hv_iec_no.violations[0].violation_type == "creepage"
    assert hv_iec_sl.passed is True

    # HP-02: Vertical inter-layer dielectric breakdown check (0.025 mm prepreg @ 400 V -> 16 kV/mm > 15 kV/mm)
    thin_su = StackupSpec(
        name="THIN_DIEL", description="Thin prepreg test", board_thickness_nominal_mm=1.6,
        layers=(
            StackupLayer("F.Cu", "copper", 0.035, role="signal"),
            StackupLayer("d1", "prepreg", 0.025, er=4.2),
            StackupLayer("In1.Cu", "copper", 0.035, role="plane"),
            StackupLayer("d2", "core", 1.470, er=4.5),
            StackupLayer("B.Cu", "copper", 0.035, role="signal"),
        ),
    )
    p_vert = tmp_path / "vert_diel.kicad_pcb"
    p_vert.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{chr(10).join(thin_su.to_kicad_sexpr_lines())}\n  ) (net 0 "") (net 1 "HV_400V") (net 2 "GND")
  (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts") (width 0.1))
  (zone (net 1) (net_name "HV_400V") (layer "F.Cu") (polygon (pts (xy 5 5) (xy 25 5) (xy 25 25) (xy 5 25)))
    (filled_polygon (layer "F.Cu") (pts (xy 5 5) (xy 25 5) (xy 25 25) (xy 5 25))))
  (zone (net 2) (net_name "GND") (layer "In1.Cu") (polygon (pts (xy 5 5) (xy 25 5) (xy 25 25) (xy 5 25)))
    (filled_polygon (layer "In1.Cu") (pts (xy 5 5) (xy 25 5) (xy 25 25) (xy 5 25))))
)''', encoding="utf-8")
    hv_vert = audit_hv_clearance_creepage(extract_pcb_geometry(p_vert), {"HV_400V": 400.0, "GND": 0.0})
    assert hv_vert.passed is False
    assert any(v.violation_type == "vertical_dielectric" for v in hv_vert.violations)
    assert hv_vert.vertical_checks and hv_vert.vertical_checks[0]["field_kv_mm"] > 15.0

    # HP-03 / KC-02: Empty net_voltages & unfilled zones fail closed
    hv_empty = audit_hv_clearance_creepage(g_noslot, {})
    assert hv_empty.passed is False and hv_empty.violations[0].violation_type == "invalid_input"

    p_unfill = tmp_path / "unfilled.kicad_pcb"
    p_unfill.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su2}\n  ) (net 0 "") (net 1 "HV_100V") (net 2 "GND")
  (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts") (width 0.1))
  (zone (net 1) (net_name "HV_100V") (layer "F.Cu") (polygon (pts (xy 2 2) (xy 28 2) (xy 28 28) (xy 2 28))))
)''', encoding="utf-8")
    g_unfill = extract_pcb_geometry(p_unfill)
    assert g_unfill.zones_filled is False
    hv_unfill = audit_hv_clearance_creepage(g_unfill, {"HV_100V": 100.0, "GND": 0.0})
    assert hv_unfill.passed is False and hv_unfill.violations[0].violation_type == "invalid_input"


def test_critic_r1_hp04_hp05_hp06_hp07_ir_gnd_3d_thermal_vias_and_loop_l(tmp_path: Path):
    """Verify HP-04 (thin 45-deg trace), HP-05 (GND negative sink), HP-06 (3D thermal vias), HP-07 (routed loop L & plane)."""
    su2 = "\n".join(STACKUP_PRESETS["JLC_2L_1OZ"].to_kicad_sexpr_lines())
    p_thin = tmp_path / "hp04_05.kicad_pcb"
    p_thin.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su2}\n  ) (net 0 "") (net 1 "SIG") (net 2 "GND")
  (gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts") (width 0.1))
  (footprint "T:P" (layer "F.Cu") (at 10 10) (property "Reference" "J1") (property "Value" "S")
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG"))
    (pad "2" smd rect (at 0 5) (size 2.0 2.0) (layers "F.Cu") (net 2 "GND")))
  (footprint "T:P" (layer "F.Cu") (at 30 30) (property "Reference" "J2") (property "Value" "L")
    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "SIG"))
    (pad "2" smd rect (at 0 5) (size 2.0 2.0) (layers "F.Cu") (net 2 "GND")))
  (segment (start 10 10) (end 30 30) (width 0.15) (layer "F.Cu") (net 1))
  (segment (start 10 15) (end 30 35) (width 3.0) (layer "F.Cu") (net 2))
)''', encoding="utf-8")
    g_thin = extract_pcb_geometry(p_thin)

    # HP-04: Thin 0.15 mm 45-degree trace stays conductive on default coarse grid (no open-circuit!)
    ir_thin = solve_dc_ir_drop(g_thin, "SIG", source_pads=["J1.1"], sinks={"J2.1": 0.5}, v_nom_v=5.0)
    assert ir_thin.disconnected_sinks == 0
    assert math.isfinite(ir_thin.v_drop_mv) and 30.0 < ir_thin.v_drop_mv < 100.0

    # HP-05: GND return net with v_nom_v=0.0 and negative sink current reports positive voltage rise v_drop_mv
    ir_gnd = solve_dc_ir_drop(g_thin, "GND", source_pads=["J1.2"], sinks={"J2.2": -20.0}, v_nom_v=0.0)
    assert ir_gnd.disconnected_sinks == 0
    assert ir_gnd.v_drop_mv > 50.0 and ir_gnd.v_max_v > 0.05

    # HP-06: 10 W F.Cu FET with 0 thermal vias vs 16 thermal vias in 3D N-layer thermal PDE
    su4 = "\n".join(STACKUP_PRESETS["JLC_4L_7628_1OZ"].to_kicad_sexpr_lines())
    def _write_fet_board(fname: str, with_vias: bool) -> Any:
        v_txt = ""
        if with_vias:
            v_txt = "\n".join(
                f'  (via (at {27.0 + ix * 2.0:.1f} {17.0 + iy * 2.0:.1f}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))'
                for ix in range(4) for iy in range(4)
            )
        p = tmp_path / fname
        p.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su4}\n  ) (net 0 "") (net 1 "GND")
  (gr_rect (start 0 0) (end 60 40) (layer "Edge.Cuts") (width 0.1))
  (footprint "Package_TO_SOT_SMD:TO-263-2" (layer "F.Cu") (at 30 20) (property "Reference" "Q1") (property "Value" "FET")
    (pad "1" smd rect (at 0 0) (size 8.0 8.0) (layers "F.Cu") (net 1 "GND")))
  (zone (net 1) (net_name "GND") (layer "In1.Cu") (polygon (pts (xy 2 2) (xy 58 2) (xy 58 38) (xy 2 38)))
    (filled_polygon (layer "In1.Cu") (pts (xy 2 2) (xy 58 2) (xy 58 38) (xy 2 38))))
  (zone (net 1) (net_name "GND") (layer "B.Cu") (polygon (pts (xy 2 2) (xy 58 2) (xy 58 38) (xy 2 38)))
    (filled_polygon (layer "B.Cu") (pts (xy 2 2) (xy 58 2) (xy 58 38) (xy 2 38))))
{v_txt}
)''', encoding="utf-8")
        return solve_pcb_thermal(extract_pcb_geometry(p), component_power_w={"Q1": 10.0}, t_amb_c=25.0)

    th_novia = _write_fet_board("fet_novia.kicad_pcb", False)
    th_via = _write_fet_board("fet_via.kicad_pcb", True)
    assert th_novia.t_max_c - th_via.t_max_c > 50.0
    assert float(np.nanmax(th_novia.t_maps_by_layer["F.Cu"])) > float(np.nanmax(th_novia.t_maps_by_layer["B.Cu"])) + 50.0

    # HP-07: extract_loop_inductance reflects routed U-detour length and missing plane penalty
    def _write_loop(fname: str, *, detour: bool, solid_plane: bool) -> Dict[str, Any]:
        plane = (
            '  (zone (net 2) (net_name "GND") (layer "In1.Cu") (polygon (pts (xy 1 1) (xy 59 1) (xy 59 39) (xy 1 39))) '
            '(filled_polygon (layer "In1.Cu") (pts (xy 1 1) (xy 59 1) (xy 59 39) (xy 1 39))))'
            if solid_plane else ""
        )
        sw = (
            '  (segment (start 15 15) (end 15 5) (width 1.0) (layer "F.Cu") (net 1))\n'
            '  (segment (start 15 5) (end 45 5) (width 1.0) (layer "F.Cu") (net 1))\n'
            '  (segment (start 45 5) (end 45 15) (width 1.0) (layer "F.Cu") (net 1))\n'
            '  (segment (start 45 15) (end 25 15) (width 1.0) (layer "F.Cu") (net 1))'
            if detour else '  (segment (start 15 15) (end 25 15) (width 1.0) (layer "F.Cu") (net 1))'
        )
        p = tmp_path / fname
        p.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.6)) (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su4}\n  ) (net 0 "") (net 1 "SW") (net 2 "GND")
  (gr_rect (start 0 0) (end 60 40) (layer "Edge.Cuts") (width 0.1))
  (footprint "T:C" (layer "F.Cu") (at 15 17.5) (property "Reference" "C1") (property "Value" "10uF")
    (pad "1" smd rect (at 0 -2.5) (size 1.2 1.2) (layers "F.Cu") (net 1 "SW"))
    (pad "2" smd rect (at 0 2.5) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND")))
  (footprint "T:Q" (layer "F.Cu") (at 25 17.5) (property "Reference" "Q1") (property "Value" "FET")
    (pad "1" smd rect (at 0 -2.5) (size 1.2 1.2) (layers "F.Cu") (net 1 "SW"))
    (pad "2" smd rect (at 0 2.5) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND")))
{plane}
{sw}
  (segment (start 25 20) (end 15 20) (width 1.0) (layer "F.Cu") (net 2))
)''', encoding="utf-8")
        return extract_loop_inductance(extract_pcb_geometry(p), ["C1.1", "Q1.1", "Q1.2", "C1.2"])

    l_short = _write_loop("loop_short.kicad_pcb", detour=False, solid_plane=True)
    l_detour = _write_loop("loop_detour.kicad_pcb", detour=True, solid_plane=True)
    l_noplane = _write_loop("loop_noplane.kicad_pcb", detour=False, solid_plane=False)
    assert l_short["has_solid_plane"] is True and l_short["l_plane_detour_nh"] == 0.0
    assert l_detour["routed_length_mm"] > l_short["routed_length_mm"] * 2.5
    assert l_detour["l_loop_nh"] > l_short["l_loop_nh"] * 2.0
    assert l_noplane["has_solid_plane"] is False and l_noplane["l_plane_detour_nh"] > 5.0
    assert l_noplane["l_loop_nh"] > l_short["l_loop_nh"] * 2.0


def test_critic_r1_hs01_to_hs06_causal_em_rpd_crosstalk_and_pdn(tmp_path: Path):
    """Verify HS-01..HS-06 causal dispersion, stub notch, monotonic skew, strict RPD/signal-role, broadside 24V xtalk, and PDN."""
    if find_ngspice_dll() is None:
        pytest.skip("KiCad ngspice.dll not installed")
    # HS-01: Kramers-Kronig causal Djordjevic-Sarkar complex eps(w)
    eps = _djordjevic_sarkar_eps(np.array([1e6, 1e9, 10e9]), er_ref=4.2, tan_d_ref=0.02)
    assert np.all(np.imag(eps) < 0.0)
    assert float(np.real(eps[1])) == pytest.approx(4.2, rel=1e-3)
    assert float(-np.imag(eps[1]) / np.real(eps[1])) == pytest.approx(0.02, rel=1e-3)
    assert float(np.real(eps[0])) > float(np.real(eps[1])) > float(np.real(eps[2]))

    # HS-02: Open 2.5 mm via stub produces quarter-wave S21 notch near c / (4 * sqrt(er) * L)
    em = solve_2d_cross_section_em(
        "diff_microstrip", w_mm=0.13, s_mm=0.20, h1_mm=0.0994, er=4.05, t_mm=0.035, tan_d=0.014, include_solder_mask=True
    )
    sim_clean = simulate_channel_si_eye_tdr(em, length_mm=40.0, bitrate_gbps=10.0, rise_time_ps=25.0, via_stubs_mm=[])
    sim_stub = simulate_channel_si_eye_tdr(em, length_mm=40.0, bitrate_gbps=10.0, rise_time_ps=25.0, via_stubs_mm=[2.5])
    f_qw_ghz = 299792458.0 / (4.0 * 0.0025 * math.sqrt(em.er)) * 1e-9
    idx_notch = int(np.argmin(sim_stub["s21_db"]))
    f_notch_ghz = float(sim_stub["freqs_hz"][idx_notch] * 1e-9)
    assert abs(f_notch_ghz - f_qw_ghz) / f_qw_ghz < 0.10
    assert float(sim_stub["s21_db"][idx_notch]) < float(sim_clean["s21_db"][idx_notch]) - 15.0

    # HS-03: Skewed differential pair degrades monotonically without cos(pi*f*skew) rebound
    eyes = [
        simulate_channel_si_eye_tdr(em, length_mm=40.0, bitrate_gbps=10.0, rise_time_ps=35.0, skew_ps=sk)["eye_height_mv"]
        for sk in (0.0, 20.0, 40.0, 60.0, 80.0, 100.0)
    ]
    assert all(a > b for a, b in zip(eyes[:-1], eyes[1:])), f"Non-monotonic skew eye heights: {eyes}"

    # HS-04 & HS-05: 6L dual-stripline (signal layer NOT treated as GND plane, non-GND RPD, missing return via, broadside 24V xtalk)
    su_6ds = StackupSpec(
        name="DS_6L", description="6L dual stripline", board_thickness_nominal_mm=1.6,
        layers=(
            StackupLayer("F.Cu", "copper", 0.035, role="signal"),
            StackupLayer("d1", "prepreg", 0.12, er=4.0),
            StackupLayer("In1.Cu", "copper", 0.0175, role="plane"),
            StackupLayer("d2", "core", 0.18, er=4.2),
            StackupLayer("In2.Cu", "copper", 0.0175, role="signal"),
            StackupLayer("d3", "prepreg", 0.16, er=4.0),
            StackupLayer("In3.Cu", "copper", 0.0175, role="signal"),
            StackupLayer("d4", "core", 0.18, er=4.2),
            StackupLayer("In4.Cu", "copper", 0.0175, role="plane"),
            StackupLayer("d5", "prepreg", 0.12, er=4.0),
            StackupLayer("B.Cu", "copper", 0.035, role="signal"),
        ),
    )
    su6_txt = "\n".join(su_6ds.to_kicad_sexpr_lines())

    # HS-04a: In1.Cu=PWR_3V3 (non-GND), In3.Cu=GND (role=signal -> skipped!), In4.Cu=empty -> F.Cu trace fails RPD
    p_rpd = tmp_path / "hs04_nongnd.kicad_pcb"
    p_rpd.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.0))
  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" signal) (6 "In3.Cu" signal) (8 "In4.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su6_txt}\n  ) (net 0 "") (net 1 "GND") (net 2 "PWR_3V3") (net 3 "HS_SE")
  (gr_rect (start 0 0) (end 80 50) (layer "Edge.Cuts") (width 0.1))
  (zone (net 2) (net_name "PWR_3V3") (layer "In1.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In1.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (zone (net 1) (net_name "GND") (layer "In3.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In3.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (segment (start 15 25) (end 55 25) (width 0.20) (layer "F.Cu") (net 3))
)''', encoding="utf-8")
    g_rpd = extract_pcb_geometry(p_rpd)
    assert _find_reference_planes_for_layer(g_rpd, "F.Cu", "GND") == (None, None)
    hr_rpd = audit_pcb_high_speed(g_rpd, [{"name": "RPD_NG", "nets": ["HS_SE"], "z_target_ohm": 50.0, "bitrate_gbps": 2.0, "ref_net": "GND"}])[0]
    assert hr_rpd["passed"] is False and hr_rpd["rpd_count"] >= 1

    # HS-04b: F.Cu -> B.Cu transition via with NO nearby GND return stitching via (> 3.5 mm) fails at >= 1 Gbps
    su_6hs = "\n".join(STACKUP_PRESETS["JLC_6L_3313_HS"].to_kicad_sexpr_lines())
    p_novia = tmp_path / "hs04_noret.kicad_pcb"
    p_novia.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.55))
  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" signal) (6 "In3.Cu" power) (8 "In4.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su_6hs}\n  ) (net 0 "") (net 1 "GND") (net 2 "HS_P") (net 3 "HS_N")
  (gr_rect (start 0 0) (end 80 50) (layer "Edge.Cuts") (width 0.1))
  (zone (net 1) (net_name "GND") (layer "In1.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In1.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (zone (net 1) (net_name "GND") (layer "In4.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In4.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (segment (start 15 24.835) (end 45 24.835) (width 0.13) (layer "F.Cu") (net 2))
  (segment (start 15 25.165) (end 45 25.165) (width 0.13) (layer "F.Cu") (net 3))
  (via (at 45 24.835) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 2))
  (via (at 45 25.165) (size 0.45) (drill 0.20) (layers "F.Cu" "B.Cu") (net 3))
  (segment (start 45 24.835) (end 60 24.835) (width 0.13) (layer "B.Cu") (net 2))
  (segment (start 45 25.165) (end 60 25.165) (width 0.13) (layer "B.Cu") (net 3))
)''', encoding="utf-8")
    hr_novia = audit_pcb_high_speed(
        extract_pcb_geometry(p_novia),
        [{"name": "NO_RET", "nets": ["HS_P", "HS_N"], "z_target_ohm": 100.0, "bitrate_gbps": 5.0}],
    )[0]
    assert hr_novia["passed"] is False and hr_novia["return_via_gap_mm"] > 3.5
    assert any("return stitching via" in f for f in hr_novia["failures"])

    # HS-05: Unshielded broadside adjacent-layer MOTOR_24V aggressor (In2.Cu <-> In3.Cu)
    p_bs = tmp_path / "hs05_broadside.kicad_pcb"
    p_bs.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.0))
  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" signal) (6 "In3.Cu" signal) (8 "In4.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su6_txt}\n  ) (net 0 "") (net 1 "GND") (net 2 "HS_SE") (net 3 "MOTOR_24V")
  (gr_rect (start 0 0) (end 80 50) (layer "Edge.Cuts") (width 0.1))
  (zone (net 1) (net_name "GND") (layer "In1.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In1.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (zone (net 1) (net_name "GND") (layer "In4.Cu") (polygon (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49)))
    (filled_polygon (layer "In4.Cu") (pts (xy 1 1) (xy 79 1) (xy 79 49) (xy 1 49))))
  (segment (start 15 25) (end 55 25) (width 0.16) (layer "In2.Cu") (net 2))
  (segment (start 15 25) (end 55 25) (width 0.25) (layer "In3.Cu") (net 3))
)''', encoding="utf-8")
    hr_bs = audit_pcb_high_speed(extract_pcb_geometry(p_bs), [{"name": "BS_24V", "nets": ["HS_SE"], "z_target_ohm": 50.0, "bitrate_gbps": 2.0, "rise_time_ps": 150.0}])[0]
    assert hr_bs["passed"] is False
    assert hr_bs["crosstalk"] and hr_bs["crosstalk"][0]["coupling_mode"] == "broadside"
    assert hr_bs["crosstalk"][0]["agg_swing_mv"] == pytest.approx(24000.0)
    assert hr_bs["crosstalk"][0]["victim_swing_pct"] > 5.0

    # HS-06: European cap notation, overlapping plane capacitance, and both v_pwr + v_gnd via distance in ESL
    assert _parse_cap_farads("4u7") == pytest.approx(4.7e-6)
    assert _parse_cap_farads("2n2") == pytest.approx(2.2e-9)
    assert _parse_cap_farads("0u1") == pytest.approx(0.1e-6)

    def _run_pdn(far_pwr_via: bool) -> Dict[str, Any]:
        vp_x = 65.0 if far_pwr_via else 15.2
        p = tmp_path / f"hs06_pdn_{far_pwr_via}.kicad_pcb"
        p.write_text(f'''(kicad_pcb (version 20260101) (generator "test")
  (general (thickness 1.55))
  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" signal) (6 "In3.Cu" power) (8 "In4.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup\n{su_6hs}\n  ) (net 0 "") (net 1 "GND") (net 2 "VDD_1V0")
  (gr_rect (start 0 0) (end 80 50) (layer "Edge.Cuts") (width 0.1))
  (zone (net 2) (net_name "VDD_1V0") (layer "In3.Cu") (polygon (pts (xy 5 5) (xy 75 5) (xy 75 45) (xy 5 45)))
    (filled_polygon (layer "In3.Cu") (pts (xy 5 5) (xy 75 5) (xy 75 45) (xy 5 45))))
  (zone (net 1) (net_name "GND") (layer "In4.Cu") (polygon (pts (xy 5 5) (xy 75 5) (xy 75 45) (xy 5 45)))
    (filled_polygon (layer "In4.Cu") (pts (xy 5 5) (xy 75 5) (xy 75 45) (xy 5 45))))
  (footprint "Capacitor_SMD:C_0603_1608Metric" (layer "F.Cu") (at 16.0 20.0)
    (property "Reference" "C1") (property "Value" "4u7")
    (pad "1" smd rect (at -0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 2 "VDD_1V0"))
    (pad "2" smd rect (at 0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 1 "GND")))
  (footprint "Capacitor_SMD:C_0402_1005Metric" (layer "F.Cu") (at 20.0 20.0)
    (property "Reference" "C2") (property "Value" "2n2")
    (pad "1" smd rect (at -0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 2 "VDD_1V0"))
    (pad "2" smd rect (at 0.4 0) (size 0.4 0.4) (layers "F.Cu") (net 1 "GND")))
  (via (at 16.8 20.0) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))
  (via (at {vp_x:.1f} 20.0) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 2))
)''', encoding="utf-8")
        return audit_pdn_impedance(
            extract_pcb_geometry(p),
            [{"net": "VDD_1V0", "gnd_net": "GND", "v_nom_v": 1.0, "ripple_pct": 5.0, "i_transient_a": 1.0}],
        )[0]

    pdn_near = _run_pdn(False)
    pdn_far = _run_pdn(True)
    assert pdn_near["cap_count"] == 2
    assert pdn_near["c_plane_pf"] > 150.0  # Real overlapping In3.Cu/In4.Cu parallel plate cap (~213 pF)
    assert pdn_far["caps"][0]["d_pwr_mm"] > pdn_near["caps"][0]["d_pwr_mm"] + 40.0
    assert pdn_far["caps"][0]["esl_h"] > pdn_near["caps"][0]["esl_h"] + 5e-9
    assert pdn_far["z_peak_ohm"] > pdn_near["z_peak_ohm"] * 5.0


def test_critic_r1_kc01_kc04_kc05_poly_winding_large_sch_cache_and_diff_pair(tmp_path: Path):
    """Verify KC-01 (winding-independent poly margin), KC-04 (>20KB sch parser), KC-05 (boards cache & diff-pair collision)."""
    # KC-01: CW and CCW polygons (convex & L-concave) produce identical results for +, 0, - margins
    l_ccw = [(0.0, 0.0), (10.0, 0.0), (10.0, 4.0), (4.0, 4.0), (4.0, 10.0), (0.0, 10.0)]
    l_cw = list(reversed(l_ccw))
    for margin in (-0.5, 0.0, +0.5):
        for x in (-1.0, 0.2, 2.0, 3.8, 4.2, 7.0, 10.3):
            for y in (-1.0, 0.2, 2.0, 4.2, 7.0, 10.3):
                assert point_in_poly_with_margin(x, y, l_ccw, margin) == point_in_poly_with_margin(x, y, l_cw, margin)
    assert point_in_poly_with_margin(2.0, 2.0, l_cw, -0.5) is True
    assert point_in_poly_with_margin(7.0, 7.0, l_cw, +0.5) is False

    # KC-04: parse_kicad_placed_symbols handles >20 KB symbol/lib blocks without truncation
    big_lib_pad = "\n".join(f'\t\t(property "Extra_{k}" "val_(\\"{k}\\")")' for k in range(600))
    assert len(big_lib_pad) > 22000
    sch_p = tmp_path / "large_sym.kicad_sch"
    sch_p.write_text(f'''(kicad_sch
  (version 20260101)
  (lib_symbols
    (symbol "Custom:BigIC"
{big_lib_pad}
    )
  )
  (symbol (lib_id "Custom:BigIC") (at 100 100 0) (unit 1)
    (property "Reference" "U1")
    (property "Value" "STM32H723")
    (property "Footprint" "Package_QFP:LQFP-100")
{big_lib_pad}
  )
  (symbol (lib_id "power:GND") (at 100 120 0) (unit 1)
    (property "Reference" "#PWR001")
    (property "Value" "GND")
    (property "Footprint" "")
  )
  (symbol (lib_id "Device:R") (at 140 100 0) (unit 1)
    (property "Reference" "R42")
    (property "Value" "10k")
    (property "Footprint" "Resistor_SMD:R_0603")
  )
)''', encoding="utf-8")
    placed = parse_kicad_placed_symbols(sch_p)
    refs = {c["ref"]: c for c in placed}
    assert set(refs.keys()) == {"U1", "R42"}
    assert refs["U1"]["value"] == "STM32H723"
    assert refs["R42"]["footprint"] == "Resistor_SMD:R_0603"

    # KC-05a: REGISTRY cache auto-invalidates when secondary board in `electronics.boards` is edited
    b1 = _write_heavy_cu_power_pcb(tmp_path / "b1.kicad_pcb", hv_gap_mm=2.5)
    b2 = _write_heavy_cu_power_pcb(tmp_path / "b2.kicad_pcb", hv_gap_mm=2.5)
    rail_cfg = {
        "rails": [{"net": "HV_100V", "source_pads": ["J1.1"], "sinks": {"J2.1": 80.0}, "v_nom_v": 100.0, "max_vdrop_mv": 200.0}],
        "net_voltages": {"HV_100V": 100.0, "GND": 0.0},
    }
    manifest = tmp_path / "system.yaml"
    manifest.write_text("project:\n  id: cache_test\n  name: CacheTest\n  domain: general\n", encoding="utf-8")
    d_multi = DesignIR(
        project_id="cache_test", name="CacheTest", domain="general", version="1.0",
        manifest_path=manifest, project_root=tmp_path,
        electronics={
            "boards": [
                {"pcb_name": "Board1", "kicad_pcb": str(b1), "pcb_physics": rail_cfg},
                {"pcb_name": "Board2", "kicad_pcb": str(b2), "pcb_physics": rail_cfg},
            ]
        },
    )
    out_cache = tmp_path / "cache_out"
    c1 = REGISTRY.run_all(d_multi, out_cache, only_solvers=["pcb_power_thermal"], use_cache=True)
    assert len(c1) == 1 and c1[0].cached is False and c1[0].status == Status.PASS
    c2 = REGISTRY.run_all(d_multi, out_cache, only_solvers=["pcb_power_thermal"], use_cache=True)
    assert len(c2) == 1 and c2[0].cached is True and c2[0].status == Status.PASS

    # Edit Board2 only (0.15 mm HV clearance violation) without touching system.yaml or Board1
    _write_heavy_cu_power_pcb(b2, hv_gap_mm=0.15)
    c3 = REGISTRY.run_all(d_multi, out_cache, only_solvers=["pcb_power_thermal"], use_cache=True)
    assert len(c3) == 1 and c3[0].cached is False and c3[0].status == Status.FAIL

    # KC-05b: MultiLayerRouter.add_differential_pair rejects colliding obstacles on occ grid
    rtr = MultiLayerRouter(40.0, 30.0, ["F.Cu", "B.Cu"])
    rtr.add_track_and_mark("BLOCKER", 99, 0, 20.0, 10.0, 20.0, 20.0, 0.5)
    with pytest.raises(ValueError, match="collides"):
        rtr.add_differential_pair(
            "DP_P", 1, "DP_N", 2, "F.Cu",
            [(10.0, 15.0), (30.0, 15.0)],
            (9.0, 14.8), (9.0, 15.2), (31.0, 14.8), (31.0, 15.2),
        )


def test_stackup_layers_sync_and_pth_antipad_rpd(tmp_path: Path):
    """Verify PCBBuilder preserves plane roles across KiCad --save-board and RPD ignores only own-net PTH antipads."""
    sch = SchematicBuilder("rpd_sync", title="RPD Sync Test", rev="1.0")
    sch.add_netclass(NetClassSpec("SIG", clearance=0.20, track_width=0.30, patterns=["SIG_*"], priority=1))
    sch.place("Connector_Generic:Conn_01x02", "J1", "Conn_In", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", 100.0, 100.0, mpn="TEST-MPN-01", lcsc="C12345")
    sch.place("Connector_Generic:Conn_01x02", "J2", "Conn_Out", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", 150.0, 100.0)
    sch.place("Mechanical:MountingHole", "H1", "M2.5_Hole", "MountingHole:MountingHole_2.7mm_M2.5", 60.0, 100.0)
    sch.auto_stub_label("J1", "1", "SIG_P", 5.08)
    sch.auto_stub_label("J1", "2", "GND", 5.08)
    sch.auto_stub_label("J2", "1", "SIG_P", 5.08)
    sch.auto_stub_label("J2", "2", "GND", 5.08)

    pcb = PCBBuilder("rpd_sync", 40.0, 30.0, stackup="JLC_4L_7628_2OZ", routable_layers=["F.Cu", "B.Cu"])
    pcb.place("H1", 4.0, 4.0, 0.0)
    pcb.place("J1", 10.0, 15.0, 0.0)
    pcb.place("J2", 30.0, 15.0, 0.0)
    pcb.add_zone(ZoneSpec("In1.Cu", "GND", [(1.5, 1.5), (38.5, 1.5), (38.5, 28.5), (1.5, 28.5)], clearance_mm=0.45, thermal_relief=False))
    res = pcb.build(tmp_path / "rpd_board", sch, export_manufacturing=False, export_renders=False, fail_on_erc_drc=True)
    assert res["erc_errors"] == 0 and res["drc_errors"] == 0 and res["unconnected_items"] == 0
    drc_parity = json.loads(Path(res["drc_report"]).read_text(encoding="utf-8")).get("schematic_parity", [])
    assert drc_parity == [], f"Expected 0 schematic_parity warnings/errors, got: {drc_parity}"

    raw_pcb = Path(res["pcb_path"]).read_text(encoding="utf-8")
    assert '"In1.Cu" power' in raw_pcb
    assert '"In2.Cu" power' in raw_pcb
    geom = extract_pcb_geometry(res["pcb_path"])
    p_up, p_dn = _find_reference_planes_for_layer(geom, "F.Cu", "GND")
    assert p_dn is not None and p_dn["layer"] == "In1.Cu"

    hs_ok = audit_pcb_high_speed(geom, [{
        "name": "SIG_P_Link", "nets": ["SIG_P"], "z_target_ohm": 52.0, "z_tol_pct": 25.0,
        "bitrate_gbps": 0.1, "rise_time_ps": 1500.0, "swing_mv": 3300.0, "ref_net": "GND", "use_ngspice": False,
    }])
    assert hs_ok[0]["rpd_count"] == 0, f"Own-net PTH antipads must not trigger RPD: {hs_ok[0]['rpd_events']}"

    # Inject a foreign-net PTH antipad crossing track along X=10.0 across J1.1 (10.0, 15.0)
    end_idx = raw_pcb.rfind(")")
    assert end_idx > 0
    raw_pcb_bad = (
        raw_pcb[:end_idx]
        + '  (net 99 "OTHER_PTH")\n'
        + '  (segment (start 10.0 10.0) (end 10.0 20.0) (width 0.30) (layer "F.Cu") (net 99))\n'
        + raw_pcb[end_idx:]
    )
    bad_pcb = tmp_path / "rpd_foreign_antipad.kicad_pcb"
    bad_pcb.write_text(raw_pcb_bad, encoding="utf-8")
    geom_bad = extract_pcb_geometry(bad_pcb)
    hs_bad = audit_pcb_high_speed(geom_bad, [{
        "name": "Foreign_Antipad_Cross", "nets": ["OTHER_PTH"], "z_target_ohm": 52.0, "z_tol_pct": 25.0,
        "bitrate_gbps": 0.1, "rise_time_ps": 1500.0, "swing_mv": 3300.0, "ref_net": "GND", "use_ngspice": False,
    }])
    assert hs_bad[0]["length_mm"] >= 9.9
    assert hs_bad[0]["rpd_count"] >= 1, "Crossing another net's PTH antipad void MUST still report RPD"


@pytest.mark.skipif(not kicad_can_build(), reason="compares with KiCad 10, which isn't installed")
def test_bcu_flip_matches_kicad_pcbnew(tmp_path: Path):
    """Prove `libraries._fp_local_to_board` + `transformed_pads` match live KiCad 10 `pcbnew.Flip` across all orientations."""
    from cad_adapters.kicad.libraries import FootprintLibraryCache, find_footprint_dir, find_kicad_python
    kpy = find_kicad_python()
    assert kpy is not None
    fp_dir = find_footprint_dir() / "Package_TO_SOT_SMD.pretty"
    out_json = tmp_path / "flip_probe.json"
    probe_pcb = tmp_path / "probe.kicad_pcb"
    code = f"""
import pcbnew, json
out = []
for rot in [0, 90, 180, 270]:
    b = pcbnew.NewBoard(r"{str(probe_pcb)}")
    fp = pcbnew.FootprintLoad(r"{str(fp_dir)}", "SOT-23")
    fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(50.0), pcbnew.FromMM(60.0)))
    fp.SetOrientationDegrees(rot)
    b.Add(fp)
    fp.Flip(fp.GetPosition(), False)
    pads = sorted(
        (p.GetNumber(), round(pcbnew.ToMM(p.GetPosition().x), 3), round(pcbnew.ToMM(p.GetPosition().y), 3), round(p.GetOrientationDegrees() % 360.0, 1))
        for p in fp.Pads()
    )
    out.append((rot, pads))
open(r"{str(out_json)}", "w").write(json.dumps(out))
"""
    r = subprocess.run([str(kpy), "-c", code], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    _ = r
    data = json.loads(out_json.read_text(encoding="utf-8"))
    fd = FootprintLibraryCache().load("Package_TO_SOT_SMD:SOT-23")
    for rot, kpads in data:
        lpads = sorted(
            [p.number, round(p.x, 3), round(p.y, 3), round(p.angle % 360.0, 1)]
            for p in fd.transformed_pads(50.0, 60.0, rot, "B")
        )
        assert lpads == kpads, f"B.Cu Flip mismatch at rot={rot}: expected {kpads}, got {lpads}"


def test_harness_power_flow_fail_closed_and_single_wire(tmp_path: Path):
    """Verify `harness_power` rejects empty branches cleanly and computes real physics for `awg` + `length_one_way_m`."""
    from solvers.harness_power import run_harness_power

    d_bad = DesignIR(
        project_id="h_bad", name="Bad Harness", domain="general", version="1.0",
        manifest_path=tmp_path / "sys.yaml", project_root=tmp_path,
        harness={"branches": [{"name": "Empty", "nominal_v": 24.0, "min_load_v": 22.0, "cruise_a": 5.0, "peak_a": 8.0}]},
    )
    c_bad = run_harness_power(d_bad, tmp_path / "out_bad")
    assert c_bad[0].status == Status.FAIL

    d_ok = DesignIR(
        project_id="h_ok", name="SingleWire Harness", domain="general", version="1.0",
        manifest_path=tmp_path / "sys2.yaml", project_root=tmp_path,
        harness={
            "copper_temp_c": 60.0,
            "branches": [{
                "name": "Heater_UMB",
                "nominal_v": 24.0,
                "min_load_v": 22.0,
                "cruise_a": 3.5,
                "peak_a": 5.3,
                "awg": 18,
                "length_one_way_m": 1.5,
                "connector_mohm_total": 8.0,
                "insulated_bundle": True,
            }],
        },
    )
    c_ok = run_harness_power(d_ok, tmp_path / "out_ok")
    assert c_ok[0].status == Status.PASS
    br = c_ok[0].raw["branches"][0]
    assert br["length_mm"] == 3000.0
    assert br["dv_peak_v"] > 0.25 and br["p_loss_peak_w"] > 1.0
    assert br["ampacity_cont_a"] < 15.0


def test_hv_audit_keeps_gnd_iec62368_1_and_min_dv(tmp_path: Path):
    """Verify GND is retained when extra_check_nets is given, IEC62368-1 reinforced creepage works, and min_delta_v forwards."""
    from solvers.pcb_physics import run_pcb_power_thermal
    pcb = tmp_path / "hv_iec.kicad_pcb"
    # Two adjacent 48V vs GND tracks spaced 0.35 mm edge-to-edge on outer coated F.Cu (0.35 mm passes basic B4=0.10/B2=0.60? Wait: fails IEC62368-1 reinforced creepage ~1.12 mm!)
    pcb.write_text(
        '(kicad_pcb (version 20260101)\n'
        '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))\n'
        '  (net 0 "") (net 1 "+48V") (net 2 "GND") (net 3 "SIG_AUX")\n'
        '  (segment (start 5.0 10.0) (end 25.0 10.0) (width 0.40) (layer "F.Cu") (net 1))\n'
        '  (segment (start 5.0 10.75) (end 25.0 10.75) (width 0.40) (layer "F.Cu") (net 2))\n'
        '  (segment (start 5.0 20.0) (end 25.0 20.0) (width 0.40) (layer "F.Cu") (net 3))\n'
        ')\n',
        encoding="utf-8",
    )
    geom = extract_pcb_geometry(pcb)
    hv = audit_hv_clearance_creepage(
        geom, {"+48V": 48.0, "GND": 0.0, "SIG_AUX": 3.3},
        extra_check_nets=["SIG_AUX"], standard="IEC62368-1", min_delta_v=20.0, reinforced=True,
    )
    assert hv.pairs_checked >= 2
    assert any({v.net_a, v.net_b} == {"+48V", "GND"} and v.violation_type == "creepage" for v in hv.violations)


def test_rpd_stitched_short_segments_and_near_via_all_pts(tmp_path: Path):
    """Verify chained <0.20mm micro-segments over a plane split still fail RPD, and near_own_via requires all points inside antipad."""
    from solvers.pcb_em_si import _check_rpd_along_tracks
    from solvers.pcb_extractor import TrackSeg, ViaGeom

    # 5 consecutive 0.14 mm segments crossing X=[10.0..10.7] split (no In1.Cu zone in X=[9.8..11.2])
    pcb_p = tmp_path / "split_short_segs.kicad_pcb"
    # Zone covers [0..9.8]x[0..20] and [11.2..20]x[0..20] on In1.Cu
    seg_lines = "\n".join(
        f'  (segment (start {9.9 + i * 0.14:.3f} 10.0) (end {9.9 + (i + 1) * 0.14:.3f} 10.0) (width 0.25) (layer "F.Cu") (net 1))'
        for i in range(6)
    )
    pcb_p.write_text(
        '(kicad_pcb (version 20260101)\n'
        '  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (31 "B.Cu" signal))\n'
        '  (net 0 "") (net 1 "SIG") (net 2 "GND")\n'
        + seg_lines + '\n'
        '  (via (at 9.9 10.0) (size 0.55) (drill 0.25) (layers "F.Cu" "B.Cu") (net 1))\n'
        '  (zone (net 2) (net_name "GND") (layer "In1.Cu") (connect_pads (clearance 0.30))\n'
        '    (filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 9.8 0) (xy 9.8 20) (xy 0 20)))\n'
        '    (filled_polygon (layer "In1.Cu") (pts (xy 11.2 0) (xy 20 0) (xy 20 20) (xy 11.2 20)))\n'
        '  )\n'
        ')\n',
        encoding="utf-8",
    )
    geom = extract_pcb_geometry(pcb_p)
    evs, max_gap = _check_rpd_along_tracks(geom, geom.tracks_for_net("SIG"), "GND", channel_vias=geom.vias_for_net("SIG"))
    assert len(evs) >= 1 and max_gap >= 0.70, f"Chained micro-segments across split evaded RPD! evs={evs}"


def test_pil_zone_rasterization_speed_and_accuracy(tmp_path: Path):
    """Verify PIL scanline zone rasterization runs rapidly (<1s) and yields near-unity solid plane area."""
    from solvers.pcb_physics import _rasterize_copper_layer
    pcb_p = tmp_path / "zone_speed.kicad_pcb"
    pcb_p.write_text(
        '(kicad_pcb (version 20260101)\n'
        '  (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (31 "B.Cu" signal))\n'
        '  (net 0 "") (net 1 "GND")\n'
        '  (gr_rect (start 0 0) (end 85 145) (layer "Edge.Cuts"))\n'
        '  (zone (net 1) (net_name "GND") (layer "In1.Cu") (connect_pads (clearance 0.30))\n'
        '    (filled_polygon (layer "In1.Cu") (pts (xy 2 2) (xy 83 2) (xy 83 143) (xy 2 143)))\n'
        '  )\n'
        ')\n',
        encoding="utf-8",
    )
    geom = extract_pcb_geometry(pcb_p)
    xs = np.arange(0.0, 85.0 + 0.25, 0.5)
    ys = np.arange(0.0, 145.0 + 0.25, 0.5)
    t0 = time.perf_counter()
    cov = _rasterize_copper_layer(geom, xs, ys, "In1.Cu", net_filter="GND", fill_fraction_subsamples=3)
    dt = time.perf_counter() - t0
    assert dt < 1.0, f"Zone rasterization too slow: {dt:.3f}s"
    assert float(cov[len(ys) // 2, len(xs) // 2]) == pytest.approx(1.0)
    assert float(cov[0, 0]) == 0.0


def test_ignored_erc_drc_checks_gate(tmp_path: Path):
    """Verify `integrity_audit` and `eda_kicad` FAIL if critical ERC/DRC checks are suppressed via ignored_checks."""
    from solvers.eda_kicad import _check_ignored_kicad_rules
    assert "single_global_label" in _check_ignored_kicad_rules({"ignored_checks": [{"key": "single_global_label"}]}, "ERC")
    assert "clearance" in _check_ignored_kicad_rules({"ignored_checks": [{"key": "clearance"}]}, "DRC")
    assert _check_ignored_kicad_rules({"ignored_checks": [{"key": "track_not_centered_on_via"}]}, "DRC") == []


def test_crosstalk_only_2l_analog_mode_pass_and_fail(tmp_path: Path):
    """Verify `crosstalk_only=True` skips planar/RF gates on 2L boards while failing real HV aggressor crosstalk."""
    def _make_2l(path: Path, y_agg: float) -> Path:
        path.write_text(
            '(kicad_pcb (version 20260101)\n'
            '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))\n'
            '  (net 0 "") (net 1 "NTC_SIG") (net 2 "NTC_GND") (net 3 "HEATER_24V")\n'
            '  (segment (start 5.0 10.0) (end 30.0 10.0) (width 0.25) (layer "F.Cu") (net 1))\n'
            '  (segment (start 5.0 9.40) (end 30.0 9.40) (width 0.30) (layer "F.Cu") (net 2))\n'
            f'  (segment (start 5.0 {y_agg:.3f}) (end 30.0 {y_agg:.3f}) (width 0.25) (layer "F.Cu") (net 3))\n'
            ')\n',
            encoding="utf-8",
        )
        return path

    ch_cfg = {
        "name": "NTC_Crosstalk",
        "nets": ["NTC_SIG"],
        "crosstalk_only": True,
        "swing_mv": 3300.0,
        "max_crosstalk_pct": 1.5,
        "agg_swing_mv": 24000.0,
        "net_swings_mv": {"HEATER_24V": 24000.0},
        "ref_net": "NTC_GND",
    }

    # Positive control: well-separated slow 24V trace passes crosstalk_only on 2L board (zero RPD/Z0 false fails)
    res_pass = audit_pcb_high_speed(
        extract_pcb_geometry(_make_2l(tmp_path / "2l_pass.kicad_pcb", y_agg=15.0)),
        [{**ch_cfg, "rise_time_ps": 50000.0}],
    )
    assert res_pass[0]["mode"] == "crosstalk_only"
    assert res_pass[0]["passed"] is True, f"Quiet 2L analog trace failed unexpectedly: {res_pass[0]['failures']}"
    from solvers.pcb_em_si import plot_pcb_em_si_dashboard
    dash = plot_pcb_em_si_dashboard(res_pass, [], tmp_path / "xt_dash.png")
    assert dash.exists() and dash.stat().st_size > 1000

    # Negative control: tight 0.20 mm parallel fast 24V aggressor must FAIL crosstalk limit
    res_fail = audit_pcb_high_speed(
        extract_pcb_geometry(_make_2l(tmp_path / "2l_fail.kicad_pcb", y_agg=10.45)),
        [{**ch_cfg, "rise_time_ps": 1000.0}],
    )
    assert res_fail[0]["passed"] is False, "Closely coupled fast 24V aggressor should fail crosstalk_only!"
    assert any("Crosstalk" in msg for msg in res_fail[0]["failures"])


def test_r3_veriment_parity_via_barrel_and_multiboard_omission(tmp_path: Path):
    """Verify R3 Veriment fixes: pi*(d+t) via barrel ampacity, warning-only parity, and multi-board omission warnings."""
    import json
    from env_core.schema import DesignIR, Status
    from solvers.integrity_audit import run_artifact_provenance_audit
    from solvers.pcb_em_si import run_pcb_em_si
    from solvers.pcb_physics import (
        _load_ipc2152_universal_params,
        ipc2152_trace_current_a,
        run_pcb_power_thermal,
        via_barrel_ampacity_a,
    )

    # 1. Via barrel ampacity uses mean annular circumference pi*(drill + plating) with embedded barrel derating
    d_mm, t_mm = 0.30, 0.025
    _, _, _, int_mult, plane_mult, via_mult = _load_ipc2152_universal_params()
    barrel_mult = min(0.55, int_mult * via_mult)
    exp_amp = barrel_mult * ipc2152_trace_current_a(math.pi * (d_mm + t_mm), t_mm, dT_c=30.0, internal=False)
    got_amp = via_barrel_ampacity_a(d_mm, t_mm, dT_c=30.0)
    assert got_amp == pytest.approx(exp_amp, rel=1e-9)
    assert got_amp == pytest.approx(1.815, abs=0.01)
    assert via_barrel_ampacity_a(d_mm, t_mm, dT_c=30.0, with_plane=True) == pytest.approx(exp_amp * plane_mult, rel=1e-9)

    # 2. integrity_audit emits WARN (not FAIL) on warning-only schematic_parity, FAIL on error parity
    b_dir = tmp_path / "board_a"
    b_dir.mkdir()
    pcb_a = b_dir / "a.kicad_pcb"
    pcb_a.write_text(
        '(kicad_pcb (version 20260101)\n'
        '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))\n'
        '  (net 0 "") (net 1 "SIG")\n'
        '  (segment (start 5.0 10.0) (end 15.0 10.0) (width 0.25) (layer "F.Cu") (net 1))\n'
        ')\n',
        encoding="utf-8",
    )
    drc_p = b_dir / "drc_report.json"
    drc_p.write_text(
        json.dumps({
            "violations": [],
            "unconnected_items": [],
            "schematic_parity": [{"severity": "warning", "type": "footprint_filters_mismatch", "description": "filter mismatch"}],
        }),
        encoding="utf-8",
    )
    design_warn = DesignIR(
        project_id="r3_test",
        name="R3 Test",
        domain="general",
        version="0.1",
        project_root=tmp_path,
        manifest_path=tmp_path / "system.yaml",
        electronics={
            "boards": [
                {"pcb_name": "Board_A", "kicad_pcb": "board_a/a.kicad_pcb", "drc_report": "board_a/drc_report.json",
                 "em_si": {"channels": [{"name": "SIG_XT", "nets": ["SIG"], "crosstalk_only": True}]},
                 "pcb_physics": {"net_voltages": {"SIG": 3.3}}},
                {"pcb_name": "Board_B", "kicad_pcb": "board_a/a.kicad_pcb"},  # omits em_si & pcb_physics!
            ]
        },
    )
    cards_aud = run_artifact_provenance_audit(design_warn, tmp_path / "out_aud")
    assert cards_aud[0].status == Status.PASS or all(c.severity != Status.FAIL or "ParityDRC" not in c.entity for c in cards_aud[0].culprits)
    assert any(c.entity.startswith("ParityDRC_Warn") and c.severity == Status.WARN for c in cards_aud[0].culprits)

    # Now flip to severity=error parity -> must FAIL
    drc_p.write_text(
        json.dumps({
            "violations": [],
            "unconnected_items": [],
            "schematic_parity": [{"severity": "error", "type": "missing_footprint", "description": "missing U1"}],
        }),
        encoding="utf-8",
    )
    cards_err = run_artifact_provenance_audit(design_warn, tmp_path / "out_err")
    assert cards_err[0].status == Status.FAIL
    assert any(c.entity.startswith("ParityDRC") and c.severity == Status.FAIL for c in cards_err[0].culprits)

    # 3. Multi-board omission warnings in run_pcb_em_si & run_pcb_power_thermal
    em_cards = run_pcb_em_si(design_warn, tmp_path / "out_em")
    assert any("EM_SI_Omitted" in c.entity and c.severity == Status.WARN for c in em_cards[0].culprits)
    ph_cards = run_pcb_power_thermal(design_warn, tmp_path / "out_ph")
    assert any("Physics_Omitted" in c.entity and c.severity == Status.WARN for c in ph_cards[0].culprits)



