---
name: hardware-verification-loop
description: >-
  Runs and maintains the unified multi-domain hardware verification suite
  (`C:\Users\RYAN-PERSONAL\Engineering\Environment`) for CAD DFM, Monte Carlo
  tolerance-perturbed assembly, FEA, KiCad/ngspice EMI, harness power flow,
  thermal soak, pressure hulls, 6-DOF ROV missions, live 3D PC piloting, and
  Go/No-Go Readiness Dossiers. Use whenever grading a hardware design, fixing
  Readiness Dossier FAIL/MARGINAL items, adding new verification checks, or
  recording bench calibration data.
---

# Hardware Verification Loop (`Environment/`)

## CLI Reference (Native Windows)

```powershell
# Bootstrap a project Git repo (main + hardware .gitignore/.gitattributes)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-init.exe <project_dir>

# Visually view/edit hard requirements, nesting, control modes, optimization targets & lockfile
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-reqs.exe system.yaml [--cli]

# Pin human-approved requirements (`requirements.lock.json`) directly from CLI
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-lock.exe system.yaml

# Fast subsystem-scoped or targeted single-check/single-body loop (writes subsystem_<scope>.html)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-grade.exe system.yaml --discipline electronics thermal --force
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-grade.exe system.yaml --check mech.thin_wall_sharp_edges --body Nose_Cone --force

# Full multi-domain grade + anti-reward-hacking audit + Go/No-Go HTML Readiness Dossier
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-grade.exe system.yaml --force --open

# Also re-run live SolidCraft B-Rep sketch & retention audits
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-grade.exe system.yaml --force --live-cad

# Standalone Monte Carlo tolerance-perturbed assembly check
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-tolerance.exe system.yaml --samples 128

# Tier-2 OpenFOAM RANS External Drag, Pressure/Viscous Split & Wake Diagnostics (WSL2/Docker)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-cfd.exe system.yaml --speed 3.5 --mesh standard --procs 24

# Tier-2 CalculiX Continuum Static & Modal Eigenfrequency FEA (WSL2/Docker)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-fea.exe system.yaml --modes 6

# Tier-2 Autonomous Multi-Phase ArduSub SITL Lockstep + DataFlash .BIN Verification (WSL2/Docker)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-sitl.exe system.yaml

# Live GPU WebGL2 3D ROV Pilot Cockpit (+ optional ArduSub Lockstep SITL & MAVLink v2 bridge)
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-pilot.exe system.yaml [--sitl] [--ardupilot-udp 9002] [--mavlink udp:0.0.0.0:14550]

# Check local Windows & WSL2/Docker Tier-2 backends (all 8 should report [READY])
C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-backends.exe
```

## Starting & Iterating on a New Project (`WORKFLOW.md`)

1. **Brief & Component Research:** Research real datasheets for user-provided BOM/core components first and log verified specs in `<project>\PROJECT_STATE.md` (template: `Environment\templates\PROJECT_STATE.md`).
2. **Composable Spec Sign-Off:** Start with `domain: general` (`Environment\examples\general_starter.yaml`) so verification modules activate organically as sections are added. Tag user specs `user_primary` vs derived `ai_inferred`, and launch `env-reqs.exe system.yaml` for user edits & lock.
3. **Rapid Blockouts → Scoped Loops:** Show fast packaging CAD/blockout visuals often so the user steers the vision with minimal wait. Once a subsystem direction is approved, "send it off" via `env-grade.exe system.yaml --discipline <mechanical|electronics|thermal|software|fluids> --force` or Tier-2 solvers.
4. **Fixing Blockers:** Inspect `<project>\reports\env_dossier\grade_cards.json` (or `subsystem_<scope>_cards.json`), make the real CAD/KiCad/firmware fix — **never loosen pass/fail limits** — update `system.yaml` / `PROJECT_STATE.md`, and re-run `env-grade.exe`. Keep chat updates skim-first (verdict + visual + 3–5 bullets + compact table).

## Cross-Chat Context & Compounding Protocol (`PROMOTION_QUEUE.md`)

- **From inside a Base Project chat (`Squid/`, `Printer/`, `Rocket/`)**: Do **not** hack `Environment/` solvers ad-hoc. Keep project-specific physics in `<project>\sim\*.py` (loaded via `force_plugins` in `system.yaml`), and append any bug, missing reusable solver, or new failure mode to `C:\Users\RYAN-PERSONAL\Engineering\Environment\PROMOTION_QUEUE.md`.
- **From inside an `Environment/` chat**: Pull open items from `PROMOTION_QUEUE.md`, implement reusable solvers in `solvers/`, add failure modes to `domains\<domain>.yaml`, update `library/` or `calibration\records\`, verify with `pytest`, and update `CHANGELOG.md`.

## 3-Gate De-Risking Spend Workflow

- **Gate 1 — Digital CDR (Spend $0)**: Zero Gate-1 `FAIL`s, blind spots explicitly reviewed in `readiness_dossier.html`, and live handling verified in `env-pilot`.
- **Gate 2 — Bench Avionics & Control HITL (10–20% Spend)**: Wire real MCU/FC, custom PCB, and comms on the bench connected to the live simulator (`--ardupilot-udp 9002`) before buying propulsion/hull/machined hardware.
- **Gate 3 — Full Build & Calibration**: Assemble, run short calibration tests, and commit measured residuals to `Environment\calibration\`.
