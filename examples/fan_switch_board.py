"""A small board from nothing: switch a 24 V fan from a 3.3 V signal.

    python examples/fan_switch_board.py [FOLDER]

Works with or without KiCad (and 100% offline via `cad_adapters.kicad.catalog`). Uses distinct keyed
connectors per voltage domain (Phoenix 5.08mm for 24V power input, JST-XH 2.50mm for 24V fan output,
JST-PH 2.00mm for 3.3V PWM logic) with real MPN/LCSC BOM part numbers and pin-by-name wiring.
"""

from __future__ import annotations

from pathlib import Path
import sys

from cad_adapters.kicad.pcb_builder import PCBBuilder, RouteRule, ZoneSpec
from cad_adapters.kicad.schematic import NetClassSpec, SchematicBuilder

R0603 = "Resistor_SMD:R_0603_1608Metric"
FP_PWR_IN = "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal"
FP_FAN_OUT = "Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical"
FP_PWM_SIG = "Connector_JST:JST_PH_B2B-PH-K_1x02_P2.00mm_Vertical"
W, H = 58.0, 32.0


def build(out: Path) -> dict:
    # What connects to what (distinct keyed connectors across 24V power vs 3.3V logic + full BOM MPN/LCSC)
    sch = SchematicBuilder("fan_switch", title="24 V fan switch")
    sch.add_netclass(NetClassSpec("Power", clearance=0.25, track_width=0.8, via_diameter=0.8, via_drill=0.4, patterns=["+24V", "FAN-"]))
    parts = [
        ("Connector_Generic:Conn_01x02", "J1", "24V_IN", FP_PWR_IN, 60, 60, {"1": "+24V", "2": "GND"}, "MKDS 1,5/2-5,08", "C395890"),
        ("Connector_Generic:Conn_01x02", "J2", "FAN", FP_FAN_OUT, 200, 60, {"1": "+24V", "2": "FAN-"}, "B2B-XH-A", "C157993"),
        ("Connector_Generic:Conn_01x02", "J3", "SIGNAL", FP_PWM_SIG, 60, 110, {"1": "PWM", "2": "GND"}, "B2B-PH-K-S", "C131337"),
        ("Transistor_FET:AO3400A", "Q1", "AO3400A", "Package_TO_SOT_SMD:SOT-23", 160, 110, {"G": "GATE", "S": "GND", "D": "FAN-"}, "AO3400A", "C20917"),
        ("Device:D_Schottky", "D1", "SS34", "Diode_SMD:D_SMA", 160, 60, {"K": "+24V", "A": "FAN-"}, "SS34", "C8678"),
        ("Device:R", "R1", "100", R0603, 110, 110, {"1": "PWM", "2": "GATE"}, "RC0603FR-07100RL", "C22775"),
        ("Device:R", "R2", "10k", R0603, 130, 130, {"1": "GATE", "2": "GND"}, "RC0603FR-0710KL", "C25804"),
        ("Device:R", "R3", "10k", R0603, 100, 60, {"1": "+24V", "2": "LED_A"}, "RC0603FR-0710KL", "C25804"),
        ("Device:LED", "D2", "GREEN", "LED_SMD:LED_0603_1608Metric", 120, 80, {"K": "GND", "A": "LED_A"}, "19-217/GHC-YR1S2/3T", "C72043"),
        ("Device:C", "C1", "10uF 50V", "Capacitor_SMD:C_1206_3216Metric", 85, 60, {"1": "+24V", "2": "GND"}, "CL31B106KBHNNNE", "C13585"),
    ]
    for sym, ref, value, fp, x, y, pins, mpn, lcsc in parts:
        at = sch.place(sym, ref, value, fp, float(x), float(y), mpn=mpn, lcsc=lcsc)
        for pin, net in pins.items():
            reach = 20.32 if ref.startswith("J") and pin == "2" else 7.62
            (sch.auto_stub_pwr if net in ("GND", "+24V") else sch.auto_stub_label)(ref, pin, net, reach)
        if ref == "J1":  # tells the check that power comes in here
            sch.add_pwr("PWR_FLAG", at["1"][0] - 7.62, at["1"][1])
            sch.add_pwr("PWR_FLAG", at["2"][0] - 12.7, at["2"][1], rot=180)
    for k in range(4):
        sch.place("Mechanical:MountingHole", f"H{k + 1}", "M3", "MountingHole:MountingHole_3.2mm_M3", 60.0 + 15 * k, 150.0, in_bom=False)

    # Where it sits
    pcb = PCBBuilder("fan_switch", W, H, stackup="JLC_2L_1OZ", routable_layers=["F.Cu", "B.Cu"])
    for ref, x, y, rot in [
        ("J1", 12, 8, 0),
        ("J3", 12, 24, 0),
        ("J2", 43, 7, 0),
        ("C1", 23, 8, 90),
        ("D1", 35, 10, 90),
        ("Q1", 36, 21, 0),
        ("R1", 24, 22, 0),
        ("R2", 30, 24, 90),
        ("R3", 28, 10, 90),
        ("D2", 28, 15, 90),
    ]:
        pcb.place(ref, float(x), float(y), rot_deg=float(rot))
    for k, (x, y) in enumerate([(4, 4), (W - 4, 4), (4, H - 4), (W - 4, H - 4)]):
        pcb.place(f"H{k + 1}", x, y)
    for net in ("+24V", "FAN-"):
        pcb.add_route_rule(RouteRule(net, width_mm=0.8, clearance_mm=0.25, via_dia_mm=0.8, via_drill_mm=0.4))
    pcb.add_zone(ZoneSpec("B.Cu", "GND", pcb.inset_board_polygon(0.5), clearance_mm=0.25))
    return pcb.build(out, sch, export_manufacturing=True)


if __name__ == "__main__":
    got = build(Path(sys.argv[1] if len(sys.argv) > 1 else "fan_switch"))
    print(f"{got['component_count']} parts, {got['track_count']} tracks, {got['via_count']} vias. Schematic errors {got['erc_errors']}, board errors {got['drc_errors']}, open connections {got['unconnected_items']}. Made with {got['made_with']}.")
    print("To order:", got["exports"]["gerbers_zip"])
