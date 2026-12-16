# VeriMent — Agentic Hardware Engineering Standard

Applies whenever working in a mechanical, electrical, robotics, CAD, PCB, UAV/ROV, 3D printer, CNC, or embedded hardware project powered by **VeriMent** (any project containing `system.yaml`, or inside the `VeriMent` repo itself).

> **Deep Engineering Reference:** Read **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)** before starting a new hardware project or major redesign — it distills the exact engineering priority ladder and hard-won mechanical/electrical/thermal/firmware failure-mode checklists from real multi-domain builds.

---

## 1. Core CLI & Verification Platform (`VeriMent`)
All reusable multi-domain solvers, CAD platform adapters (`cad_adapters/`), generic firmware/MCU emulation scaffolding (`emulation/`), process tolerance models (Bambu Lab FDM, SendCutSend laser/bend, CNC ISO 2768-m), composable domain checklists (`domains/general.yaml` + modules), and interactive tools live in **one repo (`VeriMent`)**.

Run CLIs from VeriMent's virtual environment (or PATH once activated via `scripts/setup.ps1` / `scripts/setup.sh`):
- **Bootstrap New Project:** `env-init <project_dir> [--name "..."] [--domain general]`
- **Requirements & Declared-Joints Studio:** `env-reqs <path/to/system.yaml> [--cli]`
- **Lock Requirements Snapshot:** `env-lock <path/to/system.yaml> [--verify]`
- **Grade + Readiness Dossier:** `env-grade <path/to/system.yaml> [--discipline mechanical|electronics|thermal|software|fluids] [--check <id>] [--body <name>] [--force] [--live-cad] [--open]`
- **Monte Carlo Tolerance Stackup:** `env-tolerance <path/to/system.yaml> --samples 128`
- **Tier-2 CFD / FEA / Emulation:** `env-cfd`, `env-fea`, `env-sitl`, `env-pilot`, `env-backends`

---

## 2. Conversational 4-Phase Hardware Workflow (Priority Order!)
Keep the current phase obvious and minimize wait times during creative alignment:
1. **Phase 1 — Discovery & Datasheet-First Research:** Never guess dimensions, mounting patterns, masses, `VIN_MAX`, current draws, thermal caps, or bus pinouts. Research real datasheets first, model exact `Ref_*` reference envelopes, and record verified interfaces in `PROJECT_STATE.md` (template: `templates/PROJECT_STATE.md`).
2. **Phase 2 — Spec Capture & Human Sign-Off (`env-reqs`):** Start with `domain: general` (`examples/general_starter.yaml`) so verification modules activate organically as subsystems appear. Tag user-stated specs `user_primary` and agent-derived defaults `ai_inferred`, separate hard limits from open-ended **Optimization Targets**, and launch `env-reqs system.yaml` so the user edits and clicks **Save & Lock** (`requirements.lock.json`).
3. **Phase 3 — Architecture, Load Paths & Fast Visual Blockouts (Low Wait):** Settle structural ground datum, positive 6-DOF capture, serviceability/tool access (`>= 40 mm`), wire corridors, CG placement, and thermal conduction paths *before* detailing fillets or PCB routing. Show quick visual blockouts (hero + ortho + centerline cutaways) early and often so the user steers the vision.
4. **Phase 4 — "Send It Off" to Scoped Verification Loops + Independent Adversarial Critic Gate:** Once a subsystem direction is approved, run cheap fast gates first (`env-grade --discipline <scope> --force`), then Tier-2 (`env-tolerance`, `env-fea`, `env-cfd`, `env-prop`, `env-sitl`). Before Gate-2 bench spend (10–20% avionics/PCB HITL) or Gate-3 full build, ALWAYS run a fresh, read-only **Independent Adversarial Hardware Critic** subagent (load `adversarial-hardware-critic` skill -> `reports/adversarial_critic_ledger.json`) and verify **zero Gate-1 `FAIL` blockers, zero open `CRITICAL` critic findings**, and reviewed **Declared Joints** sign-off.

---

## 3. Clean Separation: Core Repo vs. Project Repos
- **Project Repos (`<MyProject>/`):**
  - Own design files (`cad/`, `eda/`, `firmware/`, `sim/`), `system.yaml`, `requirements.lock.json`, `PROJECT_STATE.md`, generated dossiers (`reports/env_dossier/`), and bench logs.
  - Plug in domain-specific physics, vehicle dynamics, custom domain checklists, or custom SITL/cockpits via `project.domain_blueprint` and `project.solver_plugins` in `system.yaml` — keep `VeriMent` domain-agnostic!
  - **Parallel Subsystem Chats (Mechanical / Electrical / Software):** Read `PROJECT_STATE.md` at session start, update it on interface changes, and run `env-grade system.yaml --discipline <scope>` so parallel chats write scoped `subsystem_<scope>.html` reports without clobbering `readiness_dossier.html`.
  - **Do NOT hack `VeriMent` solvers ad-hoc from inside a project chat.** Append reusable solver needs or newly discovered failure modes to `PROMOTION_QUEUE.md` tagged `[DRAFT / UNTESTED]` (or `[BLOCKED / AWAITING HARDWARE]`); once verified in the project or on hardware, upgrade the entry to `[READY / TESTED]` with **Source** and **Test Evidence** so the automated promotion evaluator can review and implement it.
- **CAD Platform Adapters (`cad_adapters/`):**
  - Default bundled platforms: `solidcraft` (`.sc` full B-Rep suite + skills) and `step_stl` (universal Fusion 360 / FreeCAD / Onshape / SolidWorks / build123d exports). See `cad_adapters/CONTRIBUTING.md` to add new CAD platforms.
  - When authoring SolidCraft `.sc` CAD, load the `solidcraft-cad-engineering` and `solidcraft-bottom-up` skills first (check `agcad-collab status` before editing human-touched `.sc` files!).
- **Firmware & Hardware Emulation (`emulation/`):**
  - Domain-agnostic scaffolding for **ArduPilot SITL** (`Copter`/`Plane`/`Rover`/`Sub` UDP JSON lockstep + MAVLink v2 + DataFlash `.BIN`), **PX4 SITL** (`HIL_SENSOR`/`HIL_ACTUATOR_CONTROLS`), and **Virtual MCU / Arduino / 3D Printer** (`VirtualMCUBus` ready for `SimulAVR`, `Renode`, `QEMU`, or `Klipper linux_mcu`).

---

## 4. Anti-Reward-Hacking Rules (Strict!)
- **Never** loosen locked requirements in `system.yaml` or tamper with `requirements.lock.json` to turn a failing check green — fix the real engineering root cause or ask the user.
- **Never** bypass 6-DOF retention with unbacked `declared_joints` strings (smooth slip-fits, blind caps, dead-flush `0 mm` clamshell seams, rigid unbroken `360°` cylinders, or `> 50 g` adhesive-only parts).
- **Never** silence KiCad ERC/DRC errors with unexplained waivers or keep stale CAD/EDA JSON reports after editing source files.

---

## 5. UI Visual Standard & Skim-First Communication
- **Minimal Dark Engineering UI:** Neutral carbon grays (`#121212` canvas, `#1a1a1a` flat sections, `#222222` headers, `#333333` crisp 1px borders), burnt/signal engineering orange accent (`#d95a11` / `#f26c1d`), sharp `2px` geometry, `Segoe UI` + `Consolas` monospace for metrics/units, zero decorative bloat.
- **Build-Ready Wiring Workbenches (White Canvas Exception — Modes A & B):** Load the `wiring-diagram-workbench` skill whenever creating or updating electrical wiring diagrams. Use a **pure white schematic canvas (`#ffffff`)** inside the dark-orange outer chrome (`#18181b` / `#d95a11`) so true Black wires and realistic insulation colors render and print cleanly. Choose **Mode B (Pin-Mapped All-CAD Real-Hardware Style — preferred for compact/medium systems and full-machine bench views)** using actual SolidCraft CAD cutouts (`cad_adapters.solidcraft.engine.wiring_cutout` row-wise gradient stripping + sub-pixel `detect_dark_pin_centroids` direct pin-to-pin landing verified at `400%` `#zoompins`) or **Mode A (Illustrated Block Workbench** from `templates/wiring_workbench.template.html`, single sheet for small systems or multi-sheet with `×N` instance delta toggles + Master Crimp & Cut Schedule for large machines). Always register the HTML artifact via native `write_file` (`ArtifactMetadata: UserFacing=true`, `--vm-*` tokens on `.app`) and run mandatory headless Edge visual QA across every sheet before delivery.
- **Pragmatic Fusing (No Fuse Spam):** Only add fuses where real fault energy justifies them — (1) **one** main fuse/breaker on high-energy batteries (LiPo/Li-Ion/Lead-Acid), (2) a single mains AC inlet fuse/breaker, or (3) a branch fuse *only* when tapping thin wire (`ampacity < PSU/upstream trip`) off a high-current (`>= 15–20 A`) bus. **Do NOT spam inline fuses** on low/medium-current bench SMPS rails (`<= 5–10 A` with built-in hiccup OCP) or downstream of boards/modules that already have onboard fuses/PTCs; when practical, simply step branch wire up 1 gauge (`16–18 AWG`) so the upstream PSU OCP or single main fuse protects the wire cleanly.
- **Mandatory Visual Review Walkthrough (`.md` Artifact):** After **every** CAD/hardware design iteration, blockout, major change, or verification/simulation run, ALWAYS generate (or update) a user-facing Markdown walkthrough artifact containing: (1) **embedded visual views** (hero 3/4, isolated part shots, and hatched cross-sections proving changed joints/clearances — copied into the artifact directory so images render inline), (2) a **clear plain-language description of changes** (what changed, why, and trade-offs/open decisions), and (3) **simulations & verification results when applicable** (embedded FEA/CFD/thermal/tolerance/kinematic plots, verification metric tables, and honest status of any stale or blocked runs). Keep the chat message concise and point the user to the `.md` artifact.
- **Skim-First Updates:** Lead with **1-line verdict + visual/blockout** → **3–5 short bullet deltas** → **compact metric/status table** → **1–2 crisp open decisions**. Offload raw logs and deep tables to dossiers/artifacts.
