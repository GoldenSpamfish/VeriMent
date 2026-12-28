---
name: pcb-harness-design
description: >-
  MANDATORY whenever authoring, reviewing, checking, or exporting PCBs,
  schematics, connectors, or electrical harnesses in Veriment. Covers
  SchematicBuilder, PCBBuilder, the 65+ curated zero-KiCad PCB part catalog
  (cad_adapters/kicad/catalog.py), 75+ connector family catalog
  (env_core/connectors.py), env-lib, env-pcb-check, env-pcb-export,
  env-pcb-models, env-pcb-cad, env-emissions, IPC-2221B/2152 trace and
  clearance rules, and views/wiring.yaml (kind: harness).
---

# Veriment PCB & Harness Engineering Standard

Author production-ready KiCad 7/8/9/10 projects and verified wire harnesses **with or without KiCad installed**, then expose live layers, 3D board geometry, thermal hotspots, and plug pinouts directly in the Veriment Workbench.

---

## 1. Zero-KiCad Component & Connector Catalogs (Search First!)

Never guess footprints, pin numbers, connector pitches, or current ratings from memory:

1. **PCB Components (`cad_adapters/kicad/catalog.py` / `env-lib`):**
   - Ships **65+ datasheet-accurate offline parts** (`CATALOG`: passives, MOSFETs, LDOs, bucks, MCUs, USB-C, JST/Molex/DF13/XT30/XT60/WAGO/Phoenix/header connectors, mounting holes) with KiCad `.kicad_sym`/`.kicad_mod` generators, pin-by-name maps, and JLCPCB/PCBWay CPL rotation offsets.
   - Python API:
     ```python
     from cad_adapters.kicad.catalog import (
         lookup_part, list_parts, pin_names_for_part,
         connector_family_for_footprint, jlcpcb_rotation_offset,
     )
     part = lookup_part("jst-xh-4")           # -> CatalogPart(symbol_id, footprint_id, pin_names, rated_amps, ...)
     pins = pin_names_for_part("AO3400A")     # -> {"1": "G", "2": "S", "3": "D"}
     rot  = jlcpcb_rotation_offset("SOT-23")  # -> 180.0 deg JLCPCB CPL correction
     ```
   - When full KiCad libraries are desired, `env-pcb-libraries` (or the first board build) caches the official ~10 MB KiCad symbol/footprint pack automatically.
2. **Harness Connectors, Wire ODs & IPC Calculators (`env_core/connectors.py`, `env_core/electronics_lib.py`):**
   - `env_core.electronics_lib` provides parametric search, recommendation, and IPC calculators backed by `library/connectors/` and `library/pcb/`:
     ```python
     from env_core.electronics_lib import (
         search_connectors, recommend_connectors, search_components,
         ipc2221_clearance_mm, ipc2152_trace_width_mm, ipc2152_via_ampacity_a, load_fab_profile,
     )
     ```
   - `env_core/connectors.py` maps canonical connector family IDs (`jst-xh-N`, `jst-ph-N`, `micro-fit-N`, `mini-fit-N`, `xt60`, `screw`, `stud`, `spade`, `lever`, etc.) to wire gauge limits, max insulation OD (`UL3135`, `UL1332`, `UL1007`), ampacity, housing dimensions, and mating-face drawings.
   - `connector_family_for_footprint(fp_id)` links every PCB connector footprint back to its harness family so `views/wiring.yaml` and PCB pinouts stay 1:1 synchronized.

---

## 2. Authoring PCBs as Code (`SchematicBuilder` + `PCBBuilder`)

Start from `examples/fan_switch_board.py`:

```python
from pathlib import Path
from cad_adapters.kicad.schematic import SchematicBuilder, NetClassSpec, CustomDRCRule
from cad_adapters.kicad.pcb_builder import PCBBuilder, RouteRule, ZoneSpec

# 1. Schematic, NetClasses & DRC rules
sch = SchematicBuilder("power_ctrl", title="24 V Power Controller")
sch.add_netclass(NetClassSpec(
    "Power_24V", clearance=0.30, track_width=1.2, via_diameter=0.8, via_drill=0.4,
    patterns=["+24V", "MOTOR_*"],
))
at = sch.place("Connector_Generic:Conn_01x02", "J1", "24V_IN",
               "Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical", 60.0, 60.0)
sch.auto_stub_pwr("J1", "1", "+24V", 7.62)
sch.auto_stub_pwr("J1", "2", "GND", 20.32)
sch.add_pwr("PWR_FLAG", at["1"][0] - 7.62, at["1"][1])   # Declare power entry for ERC!

# 2. Board outline, placement, routing rules & copper pours
pcb = PCBBuilder("power_ctrl", 60.0, 40.0, stackup="JLC_4L_7628_1OZ", routable_layers=["F.Cu", "B.Cu"])
pcb.place("J1", 10.0, 10.0, rot_deg=0.0)
pcb.add_route_rule(RouteRule("+24V", width_mm=1.2, clearance_mm=0.30, via_dia_mm=0.8, via_drill_mm=0.4))
pcb.add_zone(ZoneSpec("In1.Cu", "GND", pcb.inset_board_polygon(0.5), clearance_mm=0.20))
result = pcb.build(Path("eda/power_ctrl"), sch, export_manufacturing=True)
```

- **Human edits protection:** Rerunning a builder script overwrites the `.kicad_pcb` / `.kicad_sch`. Always ask before overwriting a board a human edited in KiCad!
- **Datasheet pin/footprint parity (CRITICAL):** Automated DRC/ERC cannot catch a swapped gate/drain/source or mirrored connector pinout. Verify **every** IC, MOSFET, regulator, and connector symbol pin against its real manufacturer datasheet before routing.

---

## 3. IPC-2221B Clearance & IPC-2152 Trace Width Rules

- **IPC-2221B Minimum Conductor Spacing (external uncoated / coated B2/B4):**
  - `<= 15 V`: `0.15 mm` min (`0.20 mm` recommended for JLCPCB/PCBWay yield)
  - `16–30 V`: `0.20 mm` min (`0.25 mm` recommended)
  - `31–50 V`: `0.25 mm` min (`0.35 mm` recommended; `0.50 mm` around 48 V power buses)
  - `51–100 V`: `0.60 mm` coated / `1.0 mm` uncoated (`>= 1.5 mm` preferred)
  - `Mains AC (120/240 VAC)`: `>= 2.5–3.2 mm` basic / `>= 5.0–6.4 mm` reinforced creepage & clearance (add milled slots where needed).
- **IPC-2152 Copper Trace Width (1 oz = `35 µm`, `ΔT = 10 °C` conservative external):**
  - `1 A`: `>= 0.35 mm` (`0.50 mm` preferred)
  - `2 A`: `>= 0.85 mm` (`1.0 mm` preferred)
  - `3 A`: `>= 1.5 mm`
  - `5 A`: `>= 3.0 mm` (or `2 oz` copper / copper polygon pour + stitched via farm)
  - `>= 8 A`: Use copper pours on multiple layers with `>= 4` stitching vias (`0.3–0.4 mm` drill, `~1.0–1.5 A/via`).
- **Thermal & EMI basics:** Place bulk + `100 nF` ceramic decoupling caps within `2 mm` of IC supply pins, keep switching buck hot loops (`C_IN -> SW -> D1 -> GND`) tiny over an unbroken ground plane, keep THT pins out of underside keepout zones (`ZoneSpec(..., no_tht_protrusion=True)`), and add `>= 0.5 mm` copper-to-edge pullback.
- **Pragmatic Fusing (No Fuse Spam):** Fuse (1) high-energy battery packs (1 main fuse/breaker), (2) mains AC inlets (1 inlet fuse), and (3) thin branch taps off high-current (`>= 15–20 A`) buses. Do NOT add redundant inline fuses on `<= 5–10 A` OCP-protected SMPS rails.

---

## 4. Verification, Manufacturing Export & 3D CAD Integration

Run the full verification loop after every board change:

```bash
# 1. Standalone DRC + ERC (works without KiCad installed; reports `not_checked` honestly)
env-pcb-check eda/main/main.kicad_pcb

# 2. Gerbers (X2), drills, JLCPCB/PCBWay CPL, board renders + Workbench `views/board.yaml`
env-pcb-export eda/main/main.kicad_pcb --view .

# 3. Fetch real 3D component models & inspect board renders before calling it done
env-pcb-models eda/main/main.kicad_pcb

# 4. Export named-part STEP / SolidCraft CAD with connector plug + wire-bend keepout rooms
env-pcb-cad eda/main/main.kicad_pcb --rooms --sc

# 5. Radiated emissions upper-bound check against FCC Part 15 / CISPR 32 Class B
env-emissions . emissions
```

- Annotate `views/board.yaml` with `power_w`, `volts`, `amps`, `air_c`, `limit_c`, and `plugs: {J1: {plug: 14, wire: 30}}` (`cad_adapters/kicad/board_model.py`). Typical part heights are estimates — verify critical clearance heights against datasheets!
- **Final sign-off:** `env-pcb-check` does not replace KiCad's native DRC/ERC before spending money. Always ask the user to open the final `.kicad_pcb` once in KiCad and run native DRC before ordering.

---

## 5. System Wiring & Harnesses (`views/wiring.yaml`)

- Author system wiring as data in `views/wiring.yaml` (`kind: harness`, `tab: wiring`, `folder: design`) — see `docs/SYSTEM_YAML_SCHEMA.md` and the `wiring-diagram-workbench` skill.
- Declare every device's `ports` with canonical connector types (`jst-xh-4`, `micro-fit-6`, etc.) and signal pinouts; wire ends use `device.PORT.pin`. Leave unknown pins blank and flag unverified headers with `confirm: "..."`.
- Specify `wire:` (e.g. `UL1332 FEP`) or `od:` so `env_core/connectors.py` checks insulation OD against crimp contact limits, and set `harness.routes` in `system.yaml` so the Workbench verifies CAD wire lengths against cut lengths.
- Run `env-view check` to catch pin collisions, rail mismatches, undersized contacts, or missing connector definitions.
