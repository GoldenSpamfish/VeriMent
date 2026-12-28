# Veriment Project YAML Schema Reference

Single-page machine-actionable cheat sheet for every YAML manifest in a Veriment project. Validate before running solvers (`env-validate`, `env-view check`, `env-reqs . --check`, `env-build check`).

---

## 1. `system.yaml` (Project Manifest & Requirements)

```yaml
project:
  id: my_machine                    # slug [a-z0-9_-]
  name: "My Machine"
  domain: general                   # composable base; never invent fake domain keys
  version: "0.1"
  modules: [mechanical, electronics, thermal, software]  # optional explicit modules
  domain_blueprint: domains/custom.yaml                  # optional project checklist
  solver_plugins: [sim/my_solver.py]                     # optional project physics

requirements:
  min_tolerance_yield_pct: 95.0
  sources:
    "requirements.min_tolerance_yield_pct": ai_inferred  # user_primary | ai_inferred
  custom_requirements:
    - {id: R1, name: "Total mass", operator: "<=", value: 900, unit: g, status: fixed, check: "Scale", group: Whole, source: user_primary}
    - {id: R2, name: "Frame plastic", target: "ASA", status: fixed, check: "Inspection", group: Frame, source: user_primary}
    - {id: R3, name: "Modal 1st freq", operator: ">=", value: 120, unit: Hz, status: flexible, check: "FEA", by_check: mech.fea_heavy_modal}
  optimization_targets:
    - {id: O1, name: "Moving mass", direction: minimize, unit: g, reference: 450}
  # status: fixed | flexible | open  ·  operator: <= | >= | ==  ·  target: words when non-numeric

mechanical:
  assembly_sc: cad/asm_main.sc      # or full_assembly_sc / shared_assembly_sc (.sc | .step)
  builder_map:                      # maps generated CAD -> script for staleness checks
    cad/parts/frame.sc: scripts/build_frame.py
  o_ring_glands:
    - {name: Cap_Seal, dash: "156", groove_id_mm: 106.8, groove_od_mm: 113.4, groove_depth_mm: 2.0}
  declared_joints: []               # audited by B-Rep 6-DOF proof; never add unbacked slip-fits

electronics:
  boards:
    - name: Main_Board
      kicad_pcb: eda/main/main.kicad_pcb
      pcb_physics:
        t_amb_c: 45
        max_board_temp_c: 105
        h_conv_top_w_m2k: 12
        h_conv_bot_w_m2k: 10
        component_power_w: {U1: 1.4, Q1: 0.8}
        net_voltages: {"+24V": 24, "+5V": 5}
        rails:
          - {net: "+24V", source: J1, sinks: {U1: 1.5, J2: 4.0}}

harness:
  table: docs/harness_bom.csv       # CSV with Harness ID + Cut Length (mm) columns
  routes:                           # CAD wire body names per harness (omit ribbon cables)
    H-MOTOR-Z: [Wire_MotZ]
    H-ENDSTOP: {X: [Wire_EndX, Wire_Trunk], Y: [Wire_EndY, Wire_Trunk]}
  branches:                         # power-flow / voltage-drop / OCP sizing
    - {name: Logic_5V, nominal_v: 5.0, min_load_v: 4.6, cruise_a: 1.0, peak_a: 3.5, awg: 18,
       length_one_way_m: 0.70, cad_min_length_m: 0.65, regulator_ocp_a: 5.0}

motion:
  flexible: ["Wire_*", "Belt_*"]    # excluded from rigid collision sweep
  axes:
    - name: Z
      type: slide                   # slide (mm) | turn (deg, requires `point: [x,y,z]`)
      direction: [0, 0, 1]
      travel: [0, 200]              # must straddle 0 (the drawn CAD pose)
      moves: ["Gantry_*", "Carriage_*"]
      stays: ["*_Leadscrew_*"]

bom_specs:                          # datasheet-verified COTS parts
  - {part: PSU_24V, qty: 1, sku: LRS-350-24, datasheet_url: "https://..."}
```

---

## 2. `evidence.yaml`, `parts.yaml` & `buying.yaml`

- **`evidence.yaml`** (written by `env-reqs . --record ID ...`; never edits locked `system.yaml`):
  ```yaml
  evidence:
    - {id: R1, how: calculation, result: 820, says: "CAD + COTS BOM", files: {cad/asm_main.sc: "a1b2c3d4e5f6"}, date: "2026-12-28", final: false}
  # how: calculation | cad | simulation | test | measurement | inspection | quote | user
  # Use `met: true|false` for word targets. `--final` ONLY when the named check was actually run.
  ```
- **`parts.yaml`** (subassembly groups, materials & shop processes; `*` glob, first match wins):
  ```yaml
  groups:
    - {name: Frame, parts: ["Frame_*", "Top_Arch"]}
  materials:
    - {material: ASA, process: "3D print", parts: ["Frame_*"]}
    - {material: "6061-T6", process: CNC, tolerance: "ISO 2768-m", finish: "Clear anodize", parts: ["Plate_*"]}
  ```
- **`buying.yaml`** (supplier links keyed by SKU; only add `checked: YYYY-MM-DD` after inspecting the live SKU page):
  ```yaml
  links:
    "91290A115":
      - {shop: McMaster-Carr, url: "https://www.mcmaster.com/91290A115/", title: "M3x10 SHCS", checked: "2026-12-28", price: 13.23, pack: 100}
  wrong:                            # optional: SKUs ruled out after inspection
    "91290A033": "M2.6 x 10, not M3 x 35"
  ```

---

## 3. `views/wiring.yaml` (`kind: harness`), `views/board.yaml` & `views/*.yaml`

Valid view `kind` values: `diagram | harness | board | play | page`. Set `folder:` to `requirements | blockout | design | analysis | build`.

```yaml
title: System Wiring
area: Electronics
kind: harness
tab: wiring
folder: design
images:
  ctrl: {file: img/ctrl_board.webp, pins: {XM_1: [0.12, 0.85], XM_2: [0.14, 0.85]}}  # [u, v] fractions [0..1]
devices:
  ctrl:
    label: Main Controller
    ports:
      XM: {type: jst-xh-4, label: X Motor, pins: {1: 2B, 2: 2A, 3: 1A, 4: 1B}}
      XSTOP: {type: jst-xh-3, pins: {1: +5V, 2: GND, 3: SIG}, leave: [1], confirm: "Verify pin 1 on board"}
  motor_x:
    label: NEMA 17
    ports:
      M: {type: jst-ph-6, pins: {1: 2B, 3: 2A, 4: 1A, 6: 1B}}
connectors:                         # optional custom connector overrides / art
  my-plug-2: {label: Custom 2P, rows: 1, count: 2, gauge: [18, 24], amps: 6, size: [12, 8], latch: top}
harnesses:
  - id: H-STEP-X
    type: braid                     # braid | ribbon | twisted | shielded | mains | heatshrink | flex | hose | plain
    amps: 2.0
    wire: UL1332 FEP                # or explicit `od: 1.3` (mm)
    length: 650 mm
    colors: [BLK, GRN, RED, BLU]    # RED ORG YLW GRN BLU VIO BRN BLK WHT GRY PNK PE
    parts: [Wire_StepX]             # CAD body names lit on selection
    pins:
      - {color: BLK, a: ctrl.XM.1, b: motor_x.M.1}
      - {color: GRN, a: ctrl.XM.2, b: motor_x.M.3}
sheets:
  - title: Whole Machine
    boxes: [{id: u1, image: ctrl, at: [200, 120, 320, 240], label: Controller}]
    runs:
      - harness: H-STEP-X
        trunk: [[520, 240], [720, 240]]
        a: {at: [520, 240, L], wires: [{to: u1.XM_1, dir: R, color: BLK}]}
        b: {at: [720, 240, R]}
        leads: "X Motor"
```

- **`views/board.yaml` (`kind: board`):** `board: eda/main/main.kicad_pcb`, optional `power_w`, `volts`, `amps`, `air_c`, `limit_c`, `plugs: {J1: {plug: 14, wire: 30}}`.
- **`views/emissions.yaml` (`kind: page`):** `emissions: {board, cables, cable_m, supply, sources: [{id, name, net, volts, mhz, duty, rise_ns, amps, loop}], assumed, left_out}`.

---

## 4. `assembly.yaml` (`env-build`) & `interfaces.yaml` (`env_core.multi_agent_icd`)

```yaml
# assembly.yaml
model: cad/asm_main.sc              # omit if single assembly
style: power                        # power | hand | shop | robot
steps:
  - id: frame
    title: Bolt tower to base
    stage: Frame
    place: [Frame_Tower]            # CAD bodies/parts or parts.yaml group
    screws: [Bolt_BaseTower_*]
    thread: insert                  # metal | insert | plastic
    wires: [H-STEP-X]
    do: [{what: crimp, harness: H-STEP-X, end: b, note: "Crimp after pull-through"}]
```

```yaml
# interfaces.yaml (frozen multi-agent ICD)
version: "1.0"
world_datum: {origin_mm: [0.0, 0.0, 0.0]}
subsystems:
  frame: {owner: Frame_Lead, cad_files: [cad/frame.sc], keepout_envelopes: [cad/Ref_KeepOut_Frame.sc]}
  head:  {owner: Head_Lead,  cad_files: [cad/head.sc],  keepout_envelopes: [cad/Ref_KeepOut_Head.sc]}
shared_seams:
  - {id: frame_head, a: frame, b: head, fastener_owner: frame, clearance_mm: 0.5}
```

---

## 5. AI-First CLIs & Structured `--json` Mode

| Command | Purpose |
|---|---|
| `env-validate <project> [--json]` | Validate `system.yaml` schema, paths, domain & requirements (use `env-view check` for `views/*.yaml`, `env-build check` for `assembly.yaml`) |
| `env-lib <connectors\|components\|pcb\|materials\|processes\|recommend> --search <query> [--json]` | Query datasheet-grounded `library/*.yaml` catalogs via `env_core/electronics_lib.py` (`--current`, `--voltage`, `--pins`, `--awg`, `--waterproof`, `--locked`) |
| `env-folders --project <dir>` | Active folder, remaining items, next turn |
| `env-reqs <dir> --check` | Every requirement vs `evidence.yaml` status & gaps |
| `env-grade <dir>/system.yaml --discipline <scope> --force` | Scoped Gate-1 verification (`--json` where supported) |
| `env-cad --json status\|find\|used` | CAD-Git broken links, search & assembly usage |
| `env-pcb-check <board.kicad_pcb>` / `env-pcb-export ... --view <dir>` | Zero-KiCad DRC/ERC, Gerbers, CPL & Workbench board view |
| `env-build check --project <dir>` | Fast assembleability & tool-reach verification |
| `python -m env_core.multi_agent_icd validate interfaces.yaml --json` | Frozen ICD validation & pairwise boundary interference checks |
| `env-hooks status --json` / `env-bench --json` / `env-hygiene --json` | Hook health, speed regression gates & repo hygiene |
