---
name: hardware-verification-loop
description: >-
  Runs and maintains the VeriMent multi-domain hardware verification suite for CAD DFM,
  3D thin-wall & knife-edge audit, 6-DOF retention & B-Rep declared-joint proofs, Monte Carlo
  tolerance-perturbed assembly, CalculiX FEA, OpenFOAM CFD, KiCad/ngspice EMI, harness power
  flow, thermal soak, software/sensor observability, generic ArduPilot/PX4/MCU emulation, and
  Go/No-Go Readiness Dossiers. Use whenever grading a hardware design, fixing Readiness
  Dossier FAIL/MARGINAL items, clearing Declared Joints quarantine, adding solvers/adapters,
  or recording bench calibration data.
---

# VeriMent Hardware Verification Loop

## CLI Reference (Cross-Platform from VeriMent `.venv`)

```bash
# Bootstrap a new project (system.yaml, PROJECT_STATE.md, Git + hardware .gitignore/.gitattributes)
env-init <project_dir> [--name "My Project"] [--domain general]

# Open interactive Requirements, Optimization Targets & Declared-Joints Quarantine UI
env-reqs system.yaml [--cli]

# Pin human-approved requirements & declared joints (`requirements.lock.json`)
env-lock system.yaml [--verify]

# Fast subsystem-scoped or targeted single-check/single-body loop (writes subsystem_<scope>.html)
env-grade system.yaml --discipline mechanical --force
env-grade system.yaml --discipline electronics thermal --force
env-grade system.yaml --discipline software --force
env-grade system.yaml --check mech.thin_wall_sharp_edges --body Bracket_A --force

# Full multi-domain grade + anti-reward-hacking audit + Go/No-Go HTML Readiness Dossier
env-grade system.yaml --force --open
env-grade system.yaml --force --live-cad --open      # Re-runs live CAD B-Rep checks

# Standalone multi-physics, visual QA & emulation solvers
env-transitions <part.stl> [--sheet macro.png] [--strict] # Blind 4-class geometry-transition & seam audit
env-visual-qa --project . --out-dir reports/visual_qa --aesthetic-sheet # Unified 8-detector visual pathology + studio-clay sheets
env-cad-gate check|checkpoint|steer|decisions|record-vision --out-dir reports/qa # Stateful regression-guarded commit gate & 0s/60s check-in loop
env-camera-fov --mesh asm.stl --origin x,y,z --aim-dir dx,dy,dz --target-z Z --target-bounds x0,x1,y0,y1 # 3D camera line-of-sight & occlusion raycast
agcad-wiring-lint docs/wiring_allcad.html --out-dir reports/wiring_qa # Browser-exact SVG getBBox() wiring obstruction & clickability gate
env-tolerance system.yaml --samples 128              # Monte Carlo + MuJoCo bind check
env-fea system.yaml --modes 6                        # Tier-2 CalculiX static & modal FEA (Docker)
env-cfd system.yaml --speed 2.5 --mesh standard      # Tier-2 OpenFOAM RANS external drag (Docker)
env-sitl system.yaml                                 # Tier-2 ArduPilot/PX4/Virtual-MCU emulation
env-pilot system.yaml [--sitl] [--ardupilot-udp 9002] # Project-local interactive cockpit plugin
env-backends                                         # Probe local backends & registered CAD adapters
```

## Pluggable Architecture
- **CAD Platform Adapters (`cad_adapters/`):** Uses `solidcraft` (bundled `.sc` B-Rep suite + `agcad-*` CLIs) or `step_stl` (universal `.stl`/`.step`/`.3mf`/`.obj` for Fusion 360, FreeCAD, Onshape, SolidWorks, build123d). Override via `mechanical.cad_adapter` in `system.yaml`, or add new platforms per `cad_adapters/CONTRIBUTING.md`.
- **Generic Emulation Scaffolding (`emulation/`):** Configure `software.emulation.target: mcu_sim | klipper_sim | arduino_sim | ardupilot | px4` with optional `plant_plugin: "sim/my_plant.py"` (subclassing `emulation.PlantModel`).
- **Project-Local Domain Packs & Solvers:** Projects with specialized vehicle/machine dynamics keep their custom checklist and solvers in their own repo via `project.domain_blueprint: "domains/my_domain.yaml"` and `project.solver_plugins: ["sim/my_solver.py"]` — keeping VeriMent core 100% domain-agnostic!

## Every simulation says how, and has a check by hand

A person can't trust a picture they can't trace. Whenever you make or change a simulation view:

- Pass `method` to `views.write_values` (or a scene builder): solver, analysis, mesh (count, element, size, where it is finer), loads, held, assumes, accuracy. One short line each, in plain words. A page places the panel with `<div data-method></div>`.
- Pass `hand`: one to four numbers worked out with a formula a person could redo, beside the solved ones. `env_core.method.cantilever` does a bar with its real cross-section. Compare the same thing in both, not two numbers that happen to be close.
- When they disagree by more than about 1.5 times, find out why before showing either, and put the reason in `note`. If no formula fits, leave `hand` out. Never make one up.
- A hand calculation backs the solver. It doesn't replace it.
- `env-view check` names views that show solved numbers without a method.

## Fixing Readiness Dossier Blockers
1. Inspect `<project>/reports/env_dossier/grade_cards.json` (or `subsystem_<scope>_cards.json`).
2. Fix the real CAD, KiCad, harness, thermal, or firmware root cause — **never loosen locked requirements or add unbacked `declared_joints` strings.**
3. For non-bolted joints (`retention_config.json`), use the **Declared Joints** tab in `env-reqs system.yaml` → click **Run 3D B-Rep Check** → **✓ Approve Passing** → **Lock Approved**, and fix or remove any `B-Rep FAIL` entries in CAD.
4. Re-run `env-grade system.yaml --force` and verify zero Gate-1 `FAIL` blockers remain before Gate-2 bench spend.

## Cross-Chat Compounding Protocol (`PROMOTION_QUEUE.md`)
- **Inside a Project chat:** Never edit VeriMent solvers ad-hoc; keep project-specific physics in `<project>/sim/*.py` and append reusable solver needs or newly discovered failure modes to VeriMent's `PROMOTION_QUEUE.md`.
- **Inside a VeriMent maintenance chat:** Pull items from `PROMOTION_QUEUE.md`, implement with `pytest` coverage, log in `CHANGELOG.md`, and keep VeriMent 100% free of project-specific files.

## 3-Gate De-Risking Spend Workflow
- **Gate 1 — Digital CDR ($0):** Zero Gate-1 `FAIL`s, reviewed blind spots & Declared Joints in `readiness_dossier.html`, passing tolerance & stress holdouts.
- **Gate 2 — Bench Electronics & Control HITL (10–20% Spend):** Wire real MCU/FC, PCB, sensors, and comms on the bench before ordering expensive mechanical/propulsion/machined hardware.
- **Gate 3 — Full Build & Calibration:** Assemble, run coupon/bench tests (`templates/bench_coupon_record.yaml`), and commit measured residuals to `calibration/`.
