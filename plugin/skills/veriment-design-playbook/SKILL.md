---
name: veriment-design-playbook
description: >-
  Comprehensive hardware engineering design philosophy, priority ladder, architectural
  decision guide, and hard-won failure-mode playbook for going from concept to build-ready
  verified hardware using Veriment. Load this skill whenever starting a new hardware project,
  planning mechanical/electrical/firmware architecture, making design trade-offs, or reviewing
  a design before Gate-1 CDR / hardware spend.
---

# Veriment Hardware Engineering Design Playbook

Use this playbook to think like a seasoned multidisciplinary hardware lead from **Turn 1** — avoiding the multi-iteration traps that slow down mechanical, electrical, thermal, and firmware projects.

---

## 1. The 5-Step Priority Ladder (Never Skip Ahead!)

Always lock **global constraints and interfaces** before detailing local geometry or code:

1. **Datasheet Grounding & `Ref_*` Envelopes First:**
   - Research real part datasheets before drawing CAD or schematics: outer envelope + tolerance, mass, mounting bolt pattern & thread depth, wire exit direction + bend radius, `VIN_MIN`/`VIN_MAX`, continuous/peak current, thermal throttling limit, and I2C/SPI/UART/CAN addresses.
   - Model exact `Ref_*` reference solids first and record frozen specs in `PROJECT_STATE.md`.
2. **Spec Capture & Lock (`env-reqs`):**
   - Start with `domain: general` (`env-init <dir>`) so verification modules activate organically (`mechanical`, `electronics`, `thermal`, `software`, `emulation`, or a custom `project.domain_blueprint`).
   - Put **every** requirement in `system.yaml` before any CAD, including the ones in words, each with the check that will settle it. A separate requirements document is a copy: `env-reqs . --import FILE`.
   - Record each result with `env-reqs . --record ID ...` when you get it, `--final` only if the named check was really done. Run `env-reqs . --check` before you show the project.
   - Tag user-stated goals `user_primary` and agent defaults `ai_inferred`. Separate **hard requirements** (must pass) from **Optimization Targets** (push as far as possible with optional reference baselines).
   - Use `env-goals add` and `env-goals ask`. The person answers, agrees and locks in the workbench's Requirements tab (`requirements.lock.json`).
3. **Architecture Before Cosmetics (The 6 Core Decisions):**
   - **Ground Datum & Positive 6-DOF Capture:** Pick one structural backbone; trace every heavy part (`> 50 g`) and actuator reaction load back to ground through positive bolts/captures (never single-bolt pivots, blind caps, or friction-only slip fits).
   - **Assembly Sequence & Tool Access:** Guarantee `>= 40 mm` straight driver/wrench access to every fastener and < 2-minute access to batteries, fuses, USB/SD ports, and wear parts.
   - **Wire & Hose Corridors:** Reserve explicit 3D routing chases and realistic cable bend radii (`30–50 mm` for 8–12 AWG power wire) BEFORE closing enclosures.
   - **Cables over moving joints:** list every cable, hose and ribbon that crosses something that moves in `cables.yaml` and draw its room as a stand-in body from the first blockout on. No joint's CAD is done before `env-cables check` is (`docs/CABLES.md`). What nobody wrote down is a finding, never a pass.
   - **CG, Mass & Inertia Budget:** Place heavy items (batteries, PSUs, motors, ballast) deliberately for stability or low moving gantry mass.
   - **Thermal Conduction Path:** Don't trust stagnant internal air in sealed enclosures — plan metallic conduction paths for hot compute/ESCs/regulators early, keeping internal air `>= 15 °C` below plastic HDT.
   - **Zero-Machining COTS Leverage:** Mount custom printed/laser-cut adapters onto existing factory holes/threads on COTS tubes, extrusions, and bulkheads instead of adding secondary machining.
4. **Fast Visual Blockouts & Human Vision Gate:**
   - Make two to four options that work differently with `env-blockout`, each with simple shapes and a number for every requirement, BEFORE fillets, fasteners, or PCB routing. The person compares them in the Blockout tab and picks. See `docs/FOLDERS.md`.
5. **Escalate Verification Cheap-to-Expensive:**
   - **Tier 0 (< 1s):** First-principles sizing, thermal soak, pressure vessels, software/sensor observability.
   - **Tier 1 (seconds):** CAD DFM, 3D ray-cast thin-wall/knife-edge audit, 6-DOF retention + B-Rep declared-joint proof, KiCad live ERC/DRC, `ngspice` EMI, harness power flow.
   - **Tier 2 (minutes):** Monte Carlo tolerance stackup (`env-tolerance`), CalculiX static/modal FEA (`env-fea`), OpenFOAM RANS CFD (`env-cfd`), Firmware / Virtual-MCU emulation (`env-sitl`), and adversarial off-nominal stress holdout (`sys.adversarial_stress_suite`).
   - **3-Gate Spend De-Risking:** Gate 1 Digital CDR ($0) → Gate 2 Bench Avionics/PCB HITL (10–20% spend) → Gate 3 Full Build & Sim2Real Calibration (`templates/bench_coupon_record.yaml`).

---

## 2. Critical Failure Modes to Design Out Proactively

### Mechanical & Manufacturing
- **Tube/Collar Clamps:** An unbroken `360°` rigid cylinder cannot clamp, and a 2-piece clamshell whose halves touch at `0.00 mm` bottoms out before compressing! Always model either a `0.5–0.8 mm` (`>= 0.20 mm` min) open preload seam across the entire split plane (+ explicit `clamp_fasteners` and optional EPDM liner `μ ≈ 0.45`) OR a 1-piece collar with a full radial relief slit kerf.
- **No Unbacked `declared_joints`:** Smooth slip-fit rings, blind nose/aft caps, and `> 50 g` adhesive mounts fail Veriment's 6-direction B-Rep escape & mass-cap proofs. Design positive shoulders, captive nuts, or bolts from day 1.
- **Kinematic Alignment:** Never mate two tight round dowel holes across printed/sheet-metal parts — use **1 round datum bore + 1 perpendicular slot** (`slot_half_xy_mm`) so manufacturing tolerances never jam assembly.
- **FDM Printability & Strength:** Flat bed datum (`<= 45°` on precision functional mating surfaces), walls `>= 1.5–2.0 mm`, avoid `< 38°` knife-edges, **NEVER put fillets on buildplate-touching edges (ALWAYS use a crisp `0.4–0.6 mm` 45° chamfer!)**, respect Z-layer interlayer peel weakness (`~50–70%` of XY strength), and respect real HDT (`PLA-CF <= 60°C`, `PETG <= 69°C`, `ASA <= 95°C`). **Skeletonization Exception (`Onshape Lighten` Style):** On dual-nozzle/supported printers (e.g. Bambu H2D), ignore the overhang checker for weight-reduction skeletonization pockets — offset the real outer face edge inward (`>= 4–6 mm`), divide with an isogrid or full-chord Warren-truss bars (`>= 3–4 mm` ribs, low triangle density), cut-extrude the pocket spaces between the bars inside the offset edge, then fillet all sharp pocket corners (`R2.5–4.5 mm`), fillet blind pocket inner floors (`R1.5 mm`), and chamfer outer pocket rims (`0.5 mm`).
- **1:1 Vendor-Datasheet BOM-to-CAD Reference Parity & Supplier Consolidation (MANDATORY Before Hardware Spend):** Consolidate COTS carts to minimal suppliers (ideally **McMaster-Carr + Amazon + 1 consolidated specialty vendor**) and programmatically cross-check EVERY purchased SKU's real manufacturer datasheet against `cad/parts/00_ref_*.sc` & mating parts BEFORE ordering! Explicitly verify: exact PSU case dimensions & max bottom screw penetration (e.g. Mean Well Case 292 vs 207A, max `3.0 mm`), POM nut bolt circles (`Ø16 mm` vs `Ø18 mm`), shaft collar widths (`16×8 mm`), standard off-the-shelf dowel pin lengths (`Ø5×6 mm`), small fan screw diameters (`2510 = Ø2.8 mm / M2.5`, NOT M3!), exact SSR mounting pitch (prefer genuine UL/CE Omron SSRs bolted directly to aluminum decks over fictional custom heatsinks), and exact fastener/insert totals counted directly from CAD.
- **3D Camera Line-of-Sight & FOV Verification (`env-camera-fov`):** Static `0`-hit collision checks do NOT prove a mounted camera can see its target! Raycast every fixed camera/sensor against the full assembly mesh (`env-camera-fov`) to confirm unobstructed target coverage (`>= 85%`) and zero gantry/arm/hose occlusion.
- **SendCutSend Sheet Metal:** `±1°` bend error shifts hole positions by `L · sin(1°)` — slot perpendicular holes on bent flanges and keep holes `>= Die_Width / 2` from bend tangents.
- **CNC Pockets:** Round internal vertical corners (`>= R_endmill + 0.5 mm`) and minimize `±X/±Y/±Z` setup flips.

### Electrical, Thermal & Firmware
- **20% SoC Aged-Battery Brownout:** Size wire gauge, connectors, and main protection for `1.4×` aged pack ESR, `80 °C` copper, and peak burst current.
- **Pragmatic Fusing (No Fuse Spam!):** Minimize inline fuse count so harnesses stay clean and fast to build. Always put **one** main fuse/breaker near high-energy batteries (LiPo/Li-Ion/Lead-Acid) and a single mains AC inlet fuse, and add a branch fuse *only* when thin wire (`ampacity < upstream trip`) taps a high-current (`>= 15–20 A`) bus. **Never spam per-branch inline fuses** on current-limited bench SMPS rails (`<= 5–10 A` with built-in OCP) or downstream of boards/modules with onboard fuses/PTCs — instead, bump branch wire up 1 gauge (`16–18 AWG`) so upstream OCP safely protects the wire!
- **Board `VIN_MAX` & Isolation:** Check every controller's absolute max input voltage — feed logic/FCs from regulated bucks, never raw high-cell-count traction packs.
- **EMI & Surge Clamping:** Include LC input filtering (check Middlebrook `Z_out << Z_in`), TVS surge clamps for hot-plug/regen spikes, twisted high-current pairs away from magnetometers, and zero I2C address collisions.
- **Build-Ready Wiring Workbenches:** Load `wiring-diagram-workbench` (`templates/wiring_workbench.template.html`) for all system/subsystem wiring diagrams — white `#ffffff` schematic canvas in dark-orange chrome, visible connectors + pin flags + crimp/solder callouts on every wire end, multi-sheet layering with `×N` module toggles, smooth rounded bundles, searchable Crimp & Cut Schedule, and headless PNG visual QA.
- **Strict Sensor Observability:** Never design a control mode whose feedback state isn't observed by a real BOM sensor (`sw.stack_compatibility_and_observability`).
- **Safety Watchdogs in Emulation:** Verify ESC boot-neutral arming gates, endstop homing, and thermistor-open/short heater cutoffs in `emulation/` before energizing Gate-2 hardware.

---

## 3. Anti-Reward-Hacking & Parallel Multi-Agent Workflow Rules
- **Never** loosen locked specs, tamper with `requirements.lock.json`, silence KiCad ERC/DRC waivers, or keep stale CAD/EDA reports.
- Read full deep-dive reference at `docs/DESIGN_PLAYBOOK.md` whenever tackling nuanced cross-domain trade-offs.
- In multi-chat projects, read/update `PROJECT_STATE.md` and run `env-grade system.yaml --discipline <scope> --force`.
- **Parallel Multi-Agent CAD & FEA Orchestration:**
  1. **Frozen Interface Control Document (`interfaces.yaml`):** Before spawning parallel CAD subagents, lock `interfaces.yaml` (`templates/interfaces.template.yaml`, validated via `env_core.multi_agent_icd.validate_icd`) specifying world datum, explicit per-agent file/body ownership (single fastener owner per bolted seam), bolt patterns, and `Ref_KeepOut_*.sc` boundary envelopes.
  2. **Boundary Isolation & ICR Escalation:** Sibling agents author concurrently in isolated owned files using only frozen `Ref_KeepOut_*.sc` links, verify seams via pairwise boundary smoke-tests (`env_core.multi_agent_icd.run_pairwise_boundary_suite`, <= 40 bodies/pair, `skip_within="occurrence"`), and **never** mutate another agent's file—boundary clashes trigger a structured Interface Change Request (`ICR` via `build_icr_message` + `send_message`) to the coordinator.
  3. **Continuum Solver Serialization:** Serialize heavy Docker continuum solvers (`calculix_fea`, `openfoam_drag`, `analysis_situs_cnc`) with bounded threads (`OMP_NUM_THREADS=4` default) and named-container cleanup rather than spawning competing high-thread FEA/CFD jobs in parallel.
- **Always deliver a Visual Review Walkthrough `.md` artifact** after every CAD/hardware iteration or verification/simulation run: embed rendered views & hatched cross-sections, explain what changed and why in plain 3D language, and include simulation/verification plots & metric tables when applicable.
- Always keep direct chat replies **skim-first**: 1-line verdict + link to walkthrough/visual → 3–5 bullet deltas → compact table → 1–2 crisp decisions.
