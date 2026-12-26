"""A small board from nothing: switch a 24 V fan from a 3.3 V signal.

    python examples/fan_switch_board.py [FOLDER]

Works with or without KiCad. The result is an ordinary KiCad project: schematic, board, rules, parts list, and the files to order it.
"""

from __future__ import annotations

from pathlib import Path
import sys

from cad_adapters.kicad.pcb_builder import PCBBuilder, RouteRule, ZoneSpec
from cad_adapters.kicad.schematic import NetClassSpec, SchematicBuilder

R, C2 = "Resistor_SMD:R_0603_1608Metric", "Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical"
W, H = 56.0, 30.0


def build(out: Path) -> dict:
    # What connects to what
    sch = SchematicBuilder("fan_switch", title="24 V fan switch")
    sch.add_netclass(NetClassSpec("Power", clearance=0.25, track_width=0.8, via_diameter=0.8, via_drill=0.4, patterns=["+24V", "FAN-"]))
    parts = [
        ("Connector_Generic:Conn_01x02", "J1", "24V_IN", C2, 60, 60, {"1": "+24V", "2": "GND"}),
        ("Connector_Generic:Conn_01x02", "J2", "FAN", C2, 200, 60, {"1": "+24V", "2": "FAN-"}),
        ("Connector_Generic:Conn_01x02", "J3", "SIGNAL", C2, 60, 110, {"1": "PWM", "2": "GND"}),
        ("Transistor_FET:AO3400A", "Q1", "AO3400A", "Package_TO_SOT_SMD:SOT-23", 160, 110, {"1": "GATE", "2": "GND", "3": "FAN-"}),
        ("Device:D_Schottky", "D1", "SS34", "Diode_SMD:D_SMA", 160, 60, {"1": "+24V", "2": "FAN-"}),
        ("Device:R", "R1", "100", R, 110, 110, {"1": "PWM", "2": "GATE"}),
        ("Device:R", "R2", "10k", R, 130, 130, {"1": "GATE", "2": "GND"}),
        ("Device:R", "R3", "10k", R, 100, 60, {"1": "+24V", "2": "LED_A"}),
        ("Device:LED", "D2", "GREEN", "LED_SMD:LED_0603_1608Metric", 120, 80, {"1": "GND", "2": "LED_A"}),
        ("Device:C", "C1", "10uF 50V", "Capacitor_SMD:C_1206_3216Metric", 85, 60, {"1": "+24V", "2": "GND"}),
    ]
    for sym, ref, value, fp, x, y, pins in parts:
        at = sch.place(sym, ref, value, fp, float(x), float(y))
        for pin, net in pins.items():
            reach = 20.32 if ref.startswith("J") and pin == "2" else 7.62  # a connector's pins are close together
            (sch.auto_stub_pwr if net in ("GND", "+24V") else sch.auto_stub_label)(ref, pin, net, reach)
        if ref == "J1":  # tells the check that power comes in here
            sch.add_pwr("PWR_FLAG", at["1"][0] - 7.62, at["1"][1])
            sch.add_pwr("PWR_FLAG", at["2"][0] - 12.7, at["2"][1], rot=180)
    for k in range(4):
        sch.place("Mechanical:MountingHole", f"H{k + 1}", "M3", "MountingHole:MountingHole_3.2mm_M3", 60.0 + 15 * k, 150.0, in_bom=False)

    # Where it sits
    pcb = PCBBuilder("fan_switch", W, H, stackup="JLC_2L_1OZ", routable_layers=["F.Cu", "B.Cu"])
    for ref, x, y, rot in [("J1", 12, 6, 0), ("J3", 12, 22, 0), ("J2", 41, 6, 0), ("C1", 21, 8, 90), ("D1", 34, 9, 90), ("Q1", 35, 19, 0), ("R1", 23, 21, 0), ("R2", 29, 22, 90), ("R3", 26, 9, 90), ("D2", 26, 14, 90)]:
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
