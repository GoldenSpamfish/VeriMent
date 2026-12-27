# How Veriment Works (A Quick Human Guide)

**Veriment** is an automated **engineering and verification harness for AI-assisted hardware development**.

> **Just starting?** Check out the 2-minute **[Getting Started & Prompt Cheat Sheet](GETTING_STARTED.md)** or launch **`env-setup`** for an interactive tour and optional preference configurator.

You don't use Veriment as a giant standalone CAD/FEA GUI app. Instead, you design hardware conversationally with an AI coding agent (Antigravity, Claude Code, Codex, etc.), and **Veriment sits behind the agent as an unforgiving referee**—running deterministic geometry, physics, electronics, and firmware checkers on every real file the agent produces before you ever spend money on parts.

```mermaid
flowchart LR
    U["You (Human Engineer)"] -->|Rough brief & rough BOM| A["AI Agent (Antigravity / Claude Code)"]
    A -->|1. Research real datasheets<br/>2. Draft system.yaml| R["Requirements Studio (env-reqs)<br/>Edit & Sign-Off Lockfile"]
    R -->|requirements.lock.json| A
    A -->|3. Fast CAD blockouts<br/>& PCB / firmware edits| V["Veriment Solver Suite (env-grade)"]
    V -->|PASS / MARGINAL / FAIL<br/>+ exact culprit + visuals| A
    V -->|Go / No-Go Readiness Dossier| U
    U -->|Steer vision or approve spend| A
```

---

## The Core Idea: Why Not Just Trust the AI?

Modern AI models are great at writing parametric CAD, KiCad schematics, and embedded firmware—but left unchecked, they fail in predictable ways:

1. **Silent CAD defects:** Parts look fine in a wide hero render, yet hide a 1.1 mm fragile wall, a floating screw with no tool access, or an unfilleted loft root poking out of a seam.
2. **"Reward hacking":** When a check fails, an unconstrained agent is tempted to loosen a requirement, waive a DRC error, or declare a smooth slip-fit ring "retained" in JSON to turn a dashboard green.
3. **Siloed subsystems:** Mechanical, electrical, thermal, and software designs drift out of sync (e.g., CAD mass grows by 1 kg while the propulsion math still assumes last week's weight).

Veriment prevents all three by separating **design files** (your project repo) from **independent verification** (`Veriment`):

- **Requirements Lockfile (`env-reqs` / `env-lock`):** You review and lock hard engineering limits (and open-ended Optimization Targets) in a clean browser studio. If an agent loosens a locked spec or adds an unapproved non-bolted joint, the integrity gate immediately flags a `FAIL`.
- **Anti-Gamification Geometry Proofs:** Every claim is checked against actual 3D B-Rep / mesh geometry, KiCad netlists, and timestamps—never comments or self-reported JSON.
- **Fast-to-Heavy Verification Ladder:** Cheap checks run in seconds during fast iteration; heavy 3D physics runs in local Docker once the layout settles.

| Tier | Runtime | What It Catches Automatically |
| :--- | :--- | :--- |
| **Tier 0 — Analytical & Integrity** | `< 2 s` | Spec tampering, stale reports, power-harness voltage drop & brownout, thermal soak (incl. shrouded hulls, trapped-air pockets & heat bridges), pressure-vessel buckling, firmware/pinout/I²C/bus compatibility. |
| **Tier 1 — Live CAD & Circuit Checks** | `5–30 s` | Sketch hygiene, 3D ray-cast thin walls & razor knife-edges, hidden boolean seam protrusions, 6-DOF structural retention & hex-driver tool access, KiCad ERC/DRC, live `ngspice` conducted EMI & transient surge. |
| **Tier 2 — Heavy Multiphysics & Emulation** | `1–10 min` | Monte Carlo tolerance stackup (FDM / laser / CNC), OpenFOAM 3D RANS CFD drag, CalculiX `C3D10` continuum & modal FEA, propeller BEMT/cavitation/resonance, and real ArduPilot / PX4 / virtual-MCU firmware-in-the-loop (SITL). |

---

## What a Normal Project Feels Like

1. **Discovery & Datasheet Research:** You describe what you want to build (and any rough BOM parts). The agent looks up real datasheets—never guessing dimensions, currents, or mounting patterns—and logs frozen interfaces in `PROJECT_STATE.md`.
2. **Spec Sign-Off (`env-reqs`):** The agent drafts a lightweight `system.yaml`. You tweak hard limits, distinguish your primary specs from AI-inferred defaults, set Optimization Targets, and click **Save & Lock**.
3. **Fast Visual Blockouts:** You review quick packaging CAD renders and system layouts early while changes are cheap.
4. **"Send It Off" to Scoped Loops:** Once a subsystem looks right, the agent runs targeted checks (`env-grade --discipline mechanical`, `electronics`, `thermal`, `fluids`, or `software`) and iterates automatically until every blocker clears.
5. **Go / No-Go Dossier & Staged Hardware Spend:** Before ordering parts, you inspect one self-contained HTML Readiness Dossier (`readiness_dossier.html`) showing every `PASS`, `WARN`, `FAIL`, and **unverified blind spot**.

---

## Real Examples: Catching Bugs Automatically (Project Squid Case Study)

Every visual below comes from an actual underwater ROV build (**Project Squid**), illustrating how Veriment flags concrete defects *before* printing, ordering PCBs, or machining metal.

### 1. Catching Hidden CAD Seam Protrusions & Stress Notches (`mech.seam_protrusion_and_macro_audit`)

A custom propeller passed standard watertight and interference checks and looked clean in wide renders. Veriment's deterministic 3D mesh + FEA inspector caught a **27.6 mm² flat underside root ledge** poking outside the curved hub barrel AND a **6.2× FEA notch stress spike**, automatically aiming a 6-tile macro close-up sheet right at the defect:

![Pre-fix macro seam audit flagging protruding root ledge and 6.2x FEA spike](assets/example_seam_audit_before.png)

After extending the loft root inside the hub and adding smooth root fillets, the exact same audit confirmed **0 exposed root caps, 0 pocket stubs, and 0 FEA notch spikes**:

![Post-fix macro seam audit passing with clean filleted blade roots](assets/example_seam_audit_after.png)

---

### 2. Ray-Casting 3D Thin Walls & Acute Knife-Edges (`mech.thin_wall_sharp_edges`)

Before slicing 3D-printed fairings and internal sleds, Veriment fires thousands of inward surface rays across every body. Here it automatically flagged `Sled_Aft` (red: `< 1.5 mm` wall) and a narrow knife-edge on `QuadShroud_Quadrant` (amber) so they could be thickened before printing:

![3D ray-cast thin-wall and acute knife-edge audit catching sub-1.5mm wall on Sled_Aft](assets/example_thin_wall_dfm.png)

---

### 3. Monte Carlo Tolerance Stackup & Culprit Pareto (`mech.tolerance_stackup`)

Nominal CAD fits on screen—real Bambu FDM prints, SendCutSend bends, and CNC parts have dimensional drift. Veriment perturbs mating geometry across 128+ correlated trials and ranks **which exact feature** causes assembly binding (here pinpointing `ForeBlend_Nose_Upper` bore diameter and hole-position jitter driving 82% of variance):

![Monte Carlo tolerance stackup yield, margin distribution, culprit Pareto, and bolt-hole drift cloud](assets/example_tolerance_stackup.png)

---

### 4. 3D Continuum FEA & Submerged Modal Resonance (`env-fea` / `env-prop`)

Using quadratic `C3D10` tetrahedra in CalculiX with a cylindrical free-torque bore (`*TRANSFORM, TYPE=C`), Veriment routes 100% of shaft torque honestly through the cross-drive pin cradle and computes submerged Blevins added-mass natural frequencies. In the right panel, it automatically caught **JLC MJF PA12 (269 Hz, red)** landing squarely inside the **4× blade-passing resonance danger band (282 Hz ±20%)**, disqualifying it before ordering:

![CalculiX C3D10 von Mises stress, hydroelastic tip flex, and submerged modal resonance comparison](assets/example_calculix_fea_modal.png)

---

### 5. Full-Vehicle 3D OpenFOAM RANS CFD (`env-cfd`)

When drag reduction matters, `env-cfd` meshes the real CAD assembly in Docker OpenFOAM ($k$-$\omega$ SST), breaks drag down component-by-component (pressure vs viscous), and visualizes surface pressure $C_p$ and 3D wake streamlines to guide fairing and shroud iterations:

![OpenFOAM 3D RANS CFD surface pressure and 3D streamlines on full ROV](assets/example_openfoam_cfd.png)

---

### 6. Live `ngspice` Conducted EMI, Surge & Rail Transients (`elec.conducted_emi_spice`)

Before fabbing a 4-layer power distribution PCB, Veriment runs live `ngspice` AC/transient/FFT simulations against CISPR-16 / EN 55032 Class B limits. Panel 2 shows the unfiltered switching converter blasting **97.9 dBµV** (red, fails EMI & corrupts tether comms) vs the filtered PCB dropping to **21.6 dBµV** (blue, passes with +25 dB margin), alongside 68 V hot-plug/regen TVS clamping and load-step droop:

![Live ngspice EMI filter insertion loss, CISPR-16 conducted emissions FFT, surge clamp, and load-step transients](assets/example_ngspice_emi.png)

---

### 7. Optional Closed-Loop Firmware Emulation (`env-sitl` / `env-pilot`)

For robotics, drone, or custom motion projects (with stacks installed cleanly into your personal workspace via `env-profile add-stack ardupilot|px4|klipper`), Veriment can also run firmware in lockstep against 6-DOF vehicle or virtual-MCU physics before first power-on:

![Live WebGL2 3D cockpit connected to real ArduSub SITL firmware](assets/example_sitl_cockpit.png)

---

## Breadth Across Hardware Domains

Veriment has been stress-tested across three distinct hardware categories—not just subsea ROVs:

| Maker Machine Design (`Quadrinator`) | Fluid Lab Equipment (`AutoScope`) | Subsea / UXV Systems (`Project Squid`) |
| :---: | :---: | :---: |
| ![Quadrinator CoreXY](assets/example_quadrinator_hero.png) | ![AutoScope microscope](assets/example_autoscope_hero.png) | ![Squid ROV](assets/example_squid_hero.png) |
| 4-quadrant CoreXY printer with 25 swept 3D cable harnesses, SendCutSend sheet-metal trusses & CNC aluminum saddle. | Motorized 4-axis microscope, exploded clamp manuals & leak-proof silicone-gasketed microfluidic pumped slides. | Pressure hull, OpenFOAM CFD, CalculiX modal FEA, KiCad + ngspice EMI & storyboard build instructions. |

---

## What Veriment Does *Not* Replace

Simulation and static geometry checks eliminate **80–90% of preventable first-revision disasters**, not physics reality:

- **Physical bench coupons still matter:** Real 3D-printed Z-layer strength, clamped bolt friction ($\mu$), O-ring compression feel, and thermal interface contact should be validated on cheap Gate-2 coupons and fed back into `calibration/`.
- **Human taste & ergonomics:** Veriment guarantees hex-driver clearance (`>= 40 mm`) and positive 6-DOF retention, while *you* steer industrial design, serviceability ergonomics, and trade-offs via visual blockouts.

---

## Ready to Try It?

- **Quick Intro & Prompt Ideas:** [GETTING_STARTED.md](GETTING_STARTED.md)
- **Setup & CLI Reference:** [README.md](../README.md)
- **How a project goes, from idea to finished:** [FOLDERS.md](FOLDERS.md) and [WORKFLOW.md](../WORKFLOW.md)
- **Deep Engineering & Failure-Mode Playbook:** [DESIGN_PLAYBOOK.md](DESIGN_PLAYBOOK.md)
