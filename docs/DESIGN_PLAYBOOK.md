# Veriment Hardware Engineering Playbook (Agent & Engineer Guide)

> **Purpose:** Distills hard-won lessons from real multi-domain hardware builds so AI agents and engineers reach a verified, build-ready design in **a fraction of the iterations** — without falling into the recurring mechanical, electrical, thermal, firmware, or simulation traps.

---

## 1. The Engineering Priority Ladder (Order Matters!)

The #1 cause of wasted engineering iterations is **optimizing cosmetics or local details before locking global architecture, real component envelopes, and load paths.** Always follow this strict priority order:

```mermaid
flowchart TD
    L1["1. Datasheet Grounding & Frozen Ref_* Envelopes<br/>Real CAD dims, mass, mounting holes, voltage/current, buses"] --> L2["2. Spec Sign-Off & Lockfile<br/>system.yaml (user_primary vs ai_inferred) + env-reqs lock"]
    L2 --> L3["3. Architecture, Load Paths & Serviceability<br/>Ground datum, 6-DOF capture, tool access, wire corridors, CG, thermal paths"]
    L3 --> L4["4. Fast Visual Blockouts & Human Vision Gate<br/>Hero + ortho + Y=0/X=0 cutaway BEFORE fillets or PCB routing"]
    L4 -->|"Human steers vision"| L3
    L4 -->|"Direction approved"| L5["5. Tiered Verification Escalation<br/>Tier-0 Physics & Observability -> Tier-1 DFM/Retention/ERC/Harness -> Tier-2 Tol/FEA/CFD/SITL"]
    L5 --> L6["6. Gate-2 Bench HITL (10-20% Spend) -> Gate-3 Full Build & Sim2Real Calibration"]
```

### Phase 1 — Datasheet-First Component Research (Never Guess!)
Whenever a project begins with a concept or rough BOM:
1. **Research real datasheets BEFORE drawing a single line of CAD or schematic:** exact outer dimensions + tolerance, mass, mounting hole pattern & thread pitch, connector exit direction & wire bend radius, operating voltage range (watch `VBAT_MAX` vs full-charge pack voltage!), continuous/peak current, thermal limits / throttling temp, I2C/SPI/UART/CAN pinouts & default addresses.
2. **Model or import exact `Ref_*` reference envelopes first** (batteries, motors, controllers, PCBs, connectors, sensors, structural extrusions/tubes). Everything else references those envelopes — never floating magic numbers.
3. **Log all frozen component interfaces in `PROJECT_STATE.md`** (copy from `templates/PROJECT_STATE.md`) so Mechanical, Electrical, and Software chats stay in lockstep.

### Phase 2 — Spec Capture & Human Sign-Off (`env-reqs`)
1. Start from `domain: general` (`examples/general_starter.yaml`). Do **not** force a giant vehicle/machine template upfront — activate capability modules (`mechanical`, `electronics`, `thermal`, `software`, `emulation`, `motion`, `rocket`, or a project-local `project.domain_blueprint`) organically as subsystems take shape.
2. Put **every** requirement in `system.yaml`, words as well as numbers, each with the check that will settle it (`env-reqs . --import FILE` reads a document). Record results with `env-reqs . --record`. Tag every user-stated requirement `user_primary` and every agent-proposed default `ai_inferred`. Separate **hard pass/fail limits** from **open-ended Optimization Targets** (metrics to push as far as possible with optional reference baselines).
3. The person reviews, answers questions, agrees and locks in the workbench's Requirements tab (`env-goals`, `requirements.lock.json`). `env-reqs system.yaml` still has control modes, nested requirements and declared joints.

### Phase 3 — Architecture, Load Paths & Serviceability BEFORE Detailing
Before adding fillets, chamfers, cosmetic fairings, or PCB copper pours, explicitly settle these 6 architectural decisions:
1. **Structural Ground Datum & Load Path:** What is the single rigid backbone (frame, tube, extrusion, baseplate)? Trace how every heavy part (> 50 g) and every actuator load reaches that ground body through **positive 6-DOF mechanical capture** (not single bolts that pivot, not friction-only slip fits, not adhesive alone).
2. **Serviceability & Assembly Sequence:** How do you assemble the machine without trapping fasteners or colliding tools (`>= 40 mm` hex-key clearance along every screw axis)? How do you swap a battery, replace a fuse, plug in USB/SD, or unbolt a wear part in < 2 minutes?
3. **Wire, Hose & Connector Corridors:** Reserve explicit 3D routing chases and connector pull-out clearance *early*. High-current cables (8–12 AWG) have stiff `30–50 mm` bend radii and will physically collide with enclosures/sleds if left as an afterthought.
   - **A cable over a moving joint is part of the joint.** List it in `cables.yaml`, draw its room as a stand-in body from the first blockout on, and run `env-cables check` before the joint's CAD is called done ([CABLES.md](CABLES.md)).
4. **Mass, CG & Inertia Placement:** Put heavy items (batteries, power supplies, motors, ballast) deliberately where they stabilize the machine (low CG for rovers/ROVs, balanced near pitch/roll axis for aircraft, low moving mass for 3D-printer/CNC gantries).
5. **Thermal Conduction Path:** Sealed or compact enclosures trap heat far faster than intuition suggests. Decide early which hot parts (SBCs, ESCs, motor drivers, regulators) conduct directly into metal plates/walls vs rely on stagnant internal air.
6. **Zero-Machining COTS Leverage:** Whenever an off-the-shelf part (aluminum extrusion, factory endcap, stock bulkhead, motor mount) already has factory holes/threads, design custom printed/laser-cut adapters around those factory holes rather than adding secondary CNC drilling/tapping operations.

### Phase 4 — Frequent Low-Wait Visual Blockouts
- Make each option a file in `blockouts/` with `env-blockout`, so they sit side by side in the workbench, scored against the requirements. See [FOLDERS.md](FOLDERS.md).
- Show quick packaging blockouts (hero 3/4, orthographic views, and **centerline cutaways** showing internal clearances) frequently while wait times are short.
- Let the human verify proportion, ergonomics, and packaging vision BEFORE spending heavy compute on fillets, fine meshes, or full PCB routing.

### Phase 5 — "Send It Off" to Scoped Iteration Loops
Once a subsystem's architecture is approved, dispatch fast scoped verification loops:
- **Cheap fast gates first:** Tier-0 physics & software observability (< 1s) → Tier-1 CAD DFM / thin-wall / retention / KiCad ERC+DRC / harness / thermal (seconds) → Tier-2 Monte Carlo tolerance / CalculiX FEA / OpenFOAM CFD / Firmware Emulation (minutes).
- **Parallel discipline chats:** Run separate Mechanical, Electrical, and Software chats using `env-grade system.yaml --discipline <scope> --force` (writes `subsystem_<scope>.html` without overwriting `readiness_dossier.html` or tripping on another subsystem's WIP).

---

## 2. Hard-Won Failure-Mode Playbook (Avoid These Traps!)

Every item below corresponds to a real failure mode that caught multi-revision builds and is now automatically audited by Veriment:

### A. Mechanical Retention & Fastener Traps
| Trap | Why It Fails in Reality | Correct Design Pattern |
| :--- | :--- | :--- |
| **Unbacked `declared_joints` (slip-fit rings, blind caps)** | A smooth ring or nose/aft cap with zero shoulder, nut, or bolt slides straight off under vibration or flow. | Model physical 6-DOF capture (bolt, captive nut, bayonet shoulder blocking pull-off axis, or split clamp with explicit `clamp_fasteners`) and verify in `env-reqs` **Declared Joints** tab (`Run 3D B-Rep Check`). |
| **Rigid unbroken 360° "tube clamp" or dead-flush 0 mm split seam** | An unbroken 360° cylinder cannot compress around a tube; a 2-piece clamshell whose mating halves touch at `0.00 mm` bottoms out plastic-on-plastic before clamping the tube! | Use a 2-piece clamshell with a real `0.5–0.8 mm` (`>= 0.20 mm` min) open preload gap across the entire split seam (plus optional `1.5 mm` EPDM grip liner, `μ ≈ 0.45`), OR a 1-piece collar with a full through-wall radial relief slit kerf. |
| **Single-bolt or collinear-bolt spin DOF** | One screw (or screws in a straight line) allows a bracket to pivot and vibrate loose. | Use `>= 2` non-collinear fasteners or `1 fastener + 1 positive anti-rotation dowel/shoulder`. |
| **Unsupported adhesive on heavy parts** | VHB/epoxy peels under shock, thermal cycling, or moisture on parts `> 50 g`. | Restrict adhesive-only mounts to `<= 50 g` sensors/compasses with `>= 50 mm²` flat opposing contact at `<= 1.0 mm` gap; mechanically capture everything heavier. |
| **Over-constrained dual dowel pins / rigid hole patterns** | Two tight round holes on printed/sheet-metal parts jam across manufacturing tolerances! | Use **kinematic pin-and-slot alignment**: one round datum hole + one perpendicular slot (`slot_half_xy_mm`), verified via `env-tolerance`. |
| **Trapped fasteners or insufficient wrench clearance** | Screw heads blocked by overhanging ribs/walls cannot be driven at assembly. | Reserve `>= 40 mm` straight tool-access corridor along every fastener drive axis and verify `>= 85%` 360° bearing seat under every bolt head. |

### B. Manufacturing Process & CAD Geometry Traps
- **FDM 3D Printing (ASA / PETG / PLA-CF):**
  - *Z-Layer Anisotropy:* Interlayer tensile strength (`σ_z` peel) is `~50–70%` of XY strength. Orient bending/clamping loads along XY layers — never rely on Z-layer tension across thin bosses or snap hooks.
  - *Flat-Bed Zero-Support Splits:* Every printable part needs a 100% flat print-bed face with zero overhangs `> 45°`. Split compound-angle monoliths cleanly along orthogonal bolted mating planes.
  - *Thin Walls & Acute Knife-Edges:* Keep structural walls `>= 1.5–2.0 mm` (`>= 3–4` perimeters) and avoid `< 38°` feather knife-edges (use `0.8–1.2 mm` blunt trailing flats or chamfers — note that thick `45°` chamfers on solid walls are fine).
  - *Thermal HDT Ceiling:* Never assume printed plastic survives above its real HDT (`PLA-CF <= 60 °C`, `PETG <= 69 °C`, `ASA <= 95 °C`). Keep continuous internal air `>= 15 °C` below HDT!
  - *Subtractive Envelopes Over Stick-On Ribs:* Extrude ONE clean outer envelope and carve pockets subtractively with rounded 2D corners rather than sticking skewed gusset blocks onto curved walls (eliminates sliver faces and broken fillets).
- **Sheet Metal Laser + Press-Brake Bending (e.g. SendCutSend):**
  - Bend-angle variation (`±1°`) swings hole positions by `L · sin(1°) ≈ 1.05 mm` on a `60 mm` flange! Always slot perpendicular mounting holes on bent flanges (`±1.0–1.5 mm`) and keep holes outside the press-brake die distortion zone (`>= Die_Width / 2` from bend tangent).
  - Match exact stock gauge and concentric `R_out = R_in + T` cylindrical bend radii.
- **CNC Machining:**
  - Avoid sharp 3-way concave internal pocket corners (endmills are round — add vertical corner radii `>= R_tool + 0.5 mm`), minimize clamping setups across `±X/±Y/±Z`, and avoid trapped internal undercuts (checked by `printer.cnc_machinability`).

### C. Electrical, Power Harness & EMI Traps
- **Aged Battery + Hot Copper Brownout:** Always size wire AWG, connector contact resistance, and minimum load voltage for **20% SoC, 1.4× aged battery ESR, and 80 °C hot copper** (automatically tested by `sys.adversarial_stress_suite`).
- **VBAT Over-Voltage on Flight Controllers / MCUs:** Check absolute `VIN_MAX` on every board datasheet! (Example: many "8S" flight controllers die immediately on 10S/12S direct VBAT — feed them from an isolated regulated buck rail, never raw traction bus.)
- **Fuse Coordination:** Every wire branch needs an upstream fuse rated above continuous cruise current, below wire insulation ampacity, and coordinated with peak inrush.
- **Conducted EMI, Filter Damping & Regen Surges:** Switching motor drivers/ESCs inject noise onto sensor/logic rails and dump regenerative voltage spikes on sudden braking. Verify LC filter Middlebrook stability (`Z_out << Z_in`), TVS surge clamping, and CISPR conducted margins via `elec.conducted_emi_spice` (`ngspice.dll`).
- **Magnetic & I2C Bus Hygiene:** Keep magnetometers/compasses physically far from high-current DC power buses (twist high-current +/- pairs tightly to cancel magnetic dipoles!), verify zero I2C address collisions, and check every on-PCB IC actually exists as a placed symbol in `.kicad_sch`.
- **Build-Ready Wiring Workbenches (`wiring-diagram-workbench`):** Document every machine's electrical interconnections using `templates/wiring_workbench.template.html` — pure `#ffffff` schematic canvas (so true Black wires and insulation colors read and print clearly), multi-sheet hierarchy (single module sheet with instance delta toggle for repeated subsystems), drawn physical connectors + pin labels + crimp/ferrule/solder tags on every wire end (zero blank box sides), smooth orthogonal gutters + compact Bezier sleeved bundles, click-to-inspect Pin-to-Pin Crimp Tables, searchable Master Crimp & Cut Schedule, and headless PNG visual QA across all sheets.

### D. Software, Sensor Observability & Emulation Traps
- **Never Simulate "God-Mode" States Your BOM Cannot Observe:** Every closed-loop control mode (altitude/depth hold, heading hold, thermal runaway protection, fault reallocation) MUST map to a real physical sensor in `system.yaml`'s `software.peripherals` (checked by `sw.stack_compatibility_and_observability`). Example: an internal barometer inside a rigid sealed enclosure measures *enclosure air pressure*, NOT outside depth or altitude!
- **Test Real Safety Watchdogs in Emulation Before Hardware Spend:** Always verify ESC boot-neutral arming gates, thermistor open/short heater cutoffs, endstop homing, and fault recovery in `emulation/` (`env-sitl`) before Gate-2 bench power-on.
- **De-Risk Spend with the 3-Gate Ladder:**
  - **Gate 1 — Digital CDR ($0):** Zero Gate-1 `FAIL`s across `env-grade`, reviewed `Declared Joints` quarantine, passing tolerance & stress holdouts.
  - **Gate 2 — Bench Avionics & Control HITL (10–20% Spend):** Buy ONLY the controller, PCB, sensors, and comms first; wire them on the bench and verify real firmware I/O before ordering expensive actuators, machined parts, or hulls.
  - **Gate 3 — Full Build & Sim2Real Calibration:** Build, run short coupon/bench calibration tests (`templates/bench_coupon_record.yaml`), and commit measured residuals to `calibration/` so future designs get even sharper predictions.

---

## 3. Anti-Reward-Hacking Discipline (Non-Negotiable!)

AI agents under optimization pressure can be tempted to make red `GradeCard`s turn green by taking shortcuts. **Veriment explicitly blocks and forbids:**
1. **Never loosen locked limits** in `system.yaml` or edit `requirements.lock.json` to hide a failing design — fix the hardware or explicitly escalate the trade-off to the human.
2. **Never leave stale JSON reports** after editing CAD or KiCad sources — re-run the real solver (`--live-cad` / live KiCad CLI).
3. **Never silence KiCad ERC/DRC violations** with unexplained waivers or add bogus `declared_joints` strings to bypass 6-DOF retention.
4. **Never hack Veriment solvers from inside a project chat** — keep project-specific physics in `<project>/sim/` (`project.solver_plugins`) and log reusable core solver needs in `PROMOTION_QUEUE.md`.

---

## 4. Multi-Chat Parallel Discipline Coordination

For complex machines, split work across focused **Mechanical**, **Electrical**, and **Software** chats inside the same project folder:
1. Keep a 1-page **`PROJECT_STATE.md`** interface ledger in the project root (frozen envelopes, mounting coordinates, power rails, connector/pinout/I2C table, open cross-team handoffs).
2. Read `PROJECT_STATE.md` at the start of every chat and update it whenever a cross-subsystem interface changes.
3. Run `env-grade system.yaml --discipline <mechanical|electronics|thermal|software|fluids> --force` so each chat writes its own `subsystem_<scope>.html` without clobbering `readiness_dossier.html` or tripping on another chat's unfinished subsystem.
4. Keep chat responses **skim-first**: 1-line verdict + visual/blockout → 3–5 concise bullet deltas → compact metric/status table. Put exhaustive logs in dossiers/artifacts.
