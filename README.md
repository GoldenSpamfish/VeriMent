# VeriMent — Hardware Verification Environment

A unified, multi-fidelity, multi-domain hardware verification, anti-reward-hacking, tolerance simulation, multiphysics CFD/FEA, and SITL/HITL platform designed for agentic mechanical, electrical, thermal, fluid, and firmware engineering (Antigravity / Claude Code).

See **[WORKFLOW.md](WORKFLOW.md)** for the 1-page 4-phase project workflow (brief & datasheet research → `env-reqs` spec lock → rapid visual blockouts → subsystem-scoped iteration loops).

Runs **natively on Windows** for Tiers 0–1 and core Tier-2 checks (SolidCraft/B-Rep DFM & thin-wall audit, KiCad 10 CLI ERC/DRC + `ngspice.dll`, Harness Power Flow, Thermal Soak, Pressure Hull Buckling, Software/Observability Compatibility Gate, Monte Carlo Tolerance-Perturbed Assembly + MuJoCo motion, 6-DOF ROV Hydrodynamics/Missions, and Live 3D PC Piloting), and dispatches heavy **Tier-2 Linux solvers via WSL2 + native Docker CE + NVIDIA GPU passthrough** (`OpenFOAM v2606`, `CalculiX 2.21` + `Gmsh 4.12`, and compiled `ArduSub SITL`).

---

## Quickstart (Windows)

```powershell
# 1. Create virtual environment & install editable package
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,physics]"

# 2. Inspect available Windows & WSL2/Docker Tier-2 backends
.\.venv\Scripts\env-backends.exe

# 3. View/edit hard requirements, follow-on nesting, control modes & optimization targets (and lock requirements.lock.json)
.\.venv\Scripts\env-reqs.exe <path\to\system.yaml>
#    (or lock from CLI directly: .\.venv\Scripts\env-lock.exe <path\to\system.yaml>)

# 4. Run a fast subsystem-scoped loop (ideal for parallel Mechanical / Electrical / Software chats)
.\.venv\Scripts\env-grade.exe <path\to\system.yaml> --discipline electronics thermal --force

# 5. Grade full project manifest and open its Go/No-Go Readiness Dossier
.\.venv\Scripts\env-grade.exe <path\to\system.yaml> --force --open

# 6. Run Monte Carlo Tolerance-Perturbed Assembly check standalone
.\.venv\Scripts\env-tolerance.exe <path\to\system.yaml> --samples 128

# 7. Run Tier-2 OpenFOAM RANS External Drag & Wake Diagnostics (WSL2/Docker)
.\.venv\Scripts\env-cfd.exe <path\to\system.yaml> --speed 3.5 --mesh standard --procs 24

# 8. Run Tier-2 CalculiX Continuum Static & Modal Eigenfrequency FEA (WSL2/Docker)
.\.venv\Scripts\env-fea.exe <path\to\system.yaml> --modes 6

# 9. Run Tier-2 Compiled ArduSub Firmware-in-the-Loop (SITL) Lockstep Verification (WSL2/Docker)
.\.venv\Scripts\env-sitl.exe <path\to\system.yaml>

# 10. Launch the Live Interactive 3D PC Pilot Cockpit (+ optional ArduPilot UDP JSON SITL/HITL)
.\.venv\Scripts\env-pilot.exe <path\to\system.yaml> [--ardupilot-udp 9002]
```

Run the self-contained project-agnostic test suite (`examples/generic_rov.yaml` + `examples/general_starter.yaml` + anti-reward-hacking suite):
```powershell
.\.venv\Scripts\pytest.exe -v tests/test_environment_suite.py tests/test_anti_reward_hacking.py tests/test_thin_wall_audit.py
```

---

## Repository Structure

* `domains/` — Composable base blueprint (`general.yaml`, organically activating mechanical/electronics/thermal/software/subsea modules) plus domain checklists (`rov`, `multi_axis_printer`, `pressure_fed_rocket`). Missing checks appear as explicit **`UNVERIFIED`** blind spots in the Dossier.
* `env_core/` — `DesignIR` schema, `GradeCard` contract, content-hash cache registry, anti-tamper `requirements_lock.py`, interactive `reqs_studio.py` + `reqs_ui.html`, and HTML Readiness Dossier generator (`dossier.py`).
* `solvers/` — Standardized solver plugins emitting `GradeCard` JSON + plots + GIFs (Windows-native + WSL2/Docker Tier-2).
* `library/` — Published vendor tolerance cards (**Bambu Lab ASA/PETG/PLA-CF**, **SendCutSend laser/bend ±1°**, **ISO 2768-m CNC**), calibrated materials, components, and controller↔firmware↔sensor compatibility matrices.
* `templates/` & `examples/` — `PROJECT_STATE.md` multi-chat interface ledger, `general_starter.yaml`, and `generic_rov.yaml`.
* `plugin/` — Companion Antigravity plugin (`plugin.json`, `rules/AGENTS.md`, `skills/hardware-verification-loop/SKILL.md`) codifying the 4-phase workflow, minimal dark-orange UI style guide, and skim-first communication standard.
* `calibration/` — Post-build `predicted vs. measured` residuals that sharpen solver error bars over time.

---

## Building / Rebuilding Tier-2 Linux Containers (WSL2 Docker CE)

```bash
# Inside WSL2 Ubuntu-24.04
docker build -f solvers/wsl_templates/Dockerfile.tier2 -t ag-env-tier2:latest .
docker build -f solvers/wsl_templates/Dockerfile.ardusub -t ag-env-ardusub:latest .
```
