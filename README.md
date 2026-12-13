# VeriMent — Domain-Agnostic Hardware Engineering & Verification Suite

**One self-contained repository** for AI-assisted mechanical, electrical, thermal, fluid, and embedded firmware engineering (designed for **Antigravity** and **Claude Code**).

> **New to VeriMent?** Start with **[How VeriMent Works (Visual Human Guide)](docs/HOW_IT_WORKS.md)** — a 3-minute conceptual overview with real before/after DFM, tolerance, FEA, CFD, EMI, and SITL examples.

VeriMent combines:
- **Pluggable CAD Platform Adapters (`cad_adapters/`):** Ships with a bundled first-class **SolidCraft (`.sc`)** B-Rep verification & modeling suite (`cad_adapters/solidcraft/` + `agcad-*` CLIs + skills) **and** a universal **STEP / STL** adapter (`cad_adapters/step_stl.py`) compatible with Fusion 360, FreeCAD, Onshape, SolidWorks, and build123d — structured cleanly so contributors can add new CAD platforms ([cad_adapters/CONTRIBUTING.md](cad_adapters/CONTRIBUTING.md)).
- **Domain-Agnostic Multi-Physics Verification (`solvers/`):** 3D ray-cast thin-wall & knife-edge audit, CAD seam-protrusion & 6-tile macro contact-sheet audit, 6-DOF retention & B-Rep declared-joint anti-gamification gate (incl. captive shear/drive pins), OCCT 6-axis CNC machinability, Monte Carlo tolerance stackup (+ MuJoCo bind check), KiCad 10 live ERC/DRC + live `ngspice.dll` EMI/SI, power harness brownout/fusing, shrouded/conduction-bridged thermal soak, pressure-vessel buckling, software/sensor observability, CalculiX continuum/modal FEA, OpenFOAM RANS drag, and ducted/open propeller/rotor BEMT + modal lab (`env-prop`).
- **Generic Firmware & MCU Emulation Scaffolding (`emulation/`):** Reusable **ArduPilot SITL** (UDP JSON lockstep for Copter/Plane/Rover/Sub + MAVLink v2 + DataFlash `.BIN`), **PX4 SITL** (`HIL_SENSOR`/`HIL_ACTUATOR_CONTROLS`), and **Virtual-MCU / Arduino / 3D-Printer** (`VirtualMCUBus` ready for SimulAVR, Renode, QEMU, or Klipper `linux_mcu`). Domain-specific vehicle plants & mission stacks stay inside individual project repos via `project.domain_blueprint` + `project.solver_plugins`.
- **Anti-Reward-Hacking & Interactive Requirements Studio (`env-reqs` / `env-grade`):** Cryptographic `requirements.lock.json`, hard physics safety floors, staleness & phantom-IC detection, adversarial off-nominal stress holdouts, and a minimal dark-orange web studio for hard specs, optimization targets, and declared-joint human sign-off.
- **Battle-Tested Agent Playbooks (`docs/DESIGN_PLAYBOOK.md`, `AGENTS.md`, `CLAUDE.md`, `plugin/`, `.claude/skills/`):** Ready-to-use engineering priority ladder and hard-won failure-mode checklists for both **Antigravity** and **Claude Code**.

---

## Architecture

```mermaid
flowchart TB
    subgraph Agents["AI Coding Agents (Ready Out of the Box)"]
        AG["Antigravity<br/>plugin/ + AGENTS.md"]
        CC["Claude Code<br/>CLAUDE.md + .claude/skills/"]
    end

    subgraph Core["VeriMent Core (Domain-Agnostic)"]
        IR["DesignIR (system.yaml)<br/>+ env-reqs Studio + requirements.lock.json"]
        SOL["Multi-Physics Solvers<br/>Thin-Wall · Retention · Tolerance · KiCad/EMI · Thermal · FEA · CFD · Stress"]
        CAD["CAD Platform Adapters (cad_adapters/)<br/>solidcraft (bundled) | step_stl (universal) | + custom"]
        EMU["Emulation Scaffolding (emulation/)<br/>ArduPilot UDP · PX4 MAVLink · Virtual-MCU (Arduino/Klipper/Renode)"]
        DOS["Go/No-Go HTML Readiness Dossier (env-grade)"]
    end

    subgraph Proj["Your Project Repo (Separate Folder)"]
        PS["system.yaml + PROJECT_STATE.md<br/>cad/ · eda/ · firmware/ · domains/ · sim/"]
    end

    Agents --> Core
    Proj --> IR
    IR --> SOL & CAD & EMU
    SOL & CAD & EMU --> DOS
```

---

## 2-Minute Collaborator Quickstart

### Windows (PowerShell)
```powershell
git clone https://github.com/GoldenSpamfish/VeriMent.git
cd VeriMent
.\scripts\setup.ps1 -InstallPlugin -WithDev   # Add -WithPhysics for MuJoCo stroke checks
```

### macOS / Linux / WSL2
```bash
git clone https://github.com/GoldenSpamfish/VeriMent.git
cd VeriMent
./scripts/setup.sh --install-plugin
source .venv/bin/activate
```

### Agent Setup
- **Claude Code:** Zero extra setup — `CLAUDE.md` and `.claude/skills/` are auto-discovered inside the repo (or copy/symlink `.claude/skills/` into your project or `~/.claude/skills/`).
- **Antigravity:** Passing `-InstallPlugin` / `--install-plugin` installs the `veriment` plugin (rules + all 5 engineering/CAD skills) into `~/.gemini/config/plugins/veriment`.

---

## Start a New Hardware Project

See **[WORKFLOW.md](WORKFLOW.md)** for the 4-phase conversational loop and **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)** for the complete engineering priority ladder.

```bash
# 1. Bootstrap a clean project folder (system.yaml, PROJECT_STATE.md, Git hygiene)
env-init ../MyMachine --name "My Hardware Project"

# 2. Edit requirements, optimization targets & declared-joint approvals in the browser UI
env-reqs ../MyMachine/system.yaml

# 3. Fast subsystem-scoped checks during parallel Mechanical / Electrical / Software chats
env-grade ../MyMachine/system.yaml --discipline mechanical --force
env-grade ../MyMachine/system.yaml --discipline electronics thermal --force

# 4. Full Gate-1 Go/No-Go Readiness Dossier
env-grade ../MyMachine/system.yaml --force --live-cad --open

# 5. Standalone multi-physics & emulation runs
env-tolerance ../MyMachine/system.yaml --samples 128
env-fea ../MyMachine/system.yaml --modes 6
env-cfd ../MyMachine/system.yaml --mesh standard
env-prop ../MyMachine/system.yaml               # Or standalone: env-prop --medium air --diameter-mm 220 --blades 3 --rpm 6500
env-sitl ../MyMachine/system.yaml
```

---

## Repository Structure

| Path | Purpose |
| :--- | :--- |
| `env_core/` | `DesignIR` (`system.yaml`), `GradeCard` contract, composable `coverage.py`, `registry.py` (with `project.solver_plugins` loader), `requirements_lock.py`, `reqs_studio.py` + `reqs_ui.html`, `dossier.py`, `stl_cache.py`. |
| `cad_adapters/` | Pluggable CAD interface (`base.py`), universal `step_stl.py`, bundled `solidcraft/` B-Rep engine + adapter, and [CONTRIBUTING.md](cad_adapters/CONTRIBUTING.md). |
| `emulation/` | Reusable firmware & hardware emulation scaffolding (`ardupilot_lockstep.py`, `px4_bridge.py`, `mavlink_bridge.py`, `dataflash_log.py`, `mcu_harness.py`, `sitl_solver.py`, [README.md](emulation/README.md)). |
| `solvers/` | Domain-agnostic physics, DFM, CNC, retention-proof, tolerance, EDA/EMI, thermal, pressure-vessel, observability, FEA, CFD, and adversarial stress solvers. |
| `domains/` | Composable `general.yaml` base + `common_mechanical.yaml`, `common_electronics.yaml`, and example domain packs (`multi_axis_printer.yaml`, `pressure_fed_rocket.yaml`). |
| `library/` | Vendor manufacturing tolerance cards (**Bambu Lab ASA/PETG/PLA-CF**, **SendCutSend laser/bend ±1°**, **CNC ISO 2768-m**), materials, components, and controller↔firmware↔sensor compatibility DB. |
| `docs/` | Visual conceptual guide (**[HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md)**), deep engineering playbook (**[DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)**), and machine/agent handoff (**[HANDOFF.md](docs/HANDOFF.md)**). |
| `plugin/` & `.claude/` | First-class agent rules & skills for **Antigravity** (`plugin/`) and **Claude Code** (`CLAUDE.md` + `.claude/skills/`). |
| `examples/` & `templates/` | `general_starter.yaml`, `reference_mechatronic_system.yaml`, `autonomous_drone.yaml`, `PROJECT_STATE.md`, `bench_coupon_record.yaml`, `fea_loadcase.template.json`, `verify_manifest.template.json`. |
| `scripts/` | One-command setup (`setup.ps1`, `setup.sh`) and live SolidCraft save-watcher (`watch_cad.ps1`). |
| `calibration/` | Post-build sim-to-real residual logs sharpening solver error bars over time. |

---

## Optional Tier-2 Linux Containers (OpenFOAM, CalculiX, Multi-Vehicle ArduPilot SITL)

```bash
# Continuum FEA (CalculiX + Gmsh) & External CFD (OpenFOAM)
docker build -f solvers/wsl_templates/Dockerfile.tier2 -t ag-env-tier2:latest .

# Multi-vehicle ArduPilot SITL (VEHICLE = Copter | Plane | Rover | Sub | Heli)
docker build -f solvers/wsl_templates/Dockerfile.ardupilot --build-arg VEHICLE=Copter -t ag-env-ardupilot:copter .
```

## Running the Self-Contained Test Suite

```bash
pytest -v tests/test_environment_suite.py tests/test_anti_reward_hacking.py tests/test_thin_wall_audit.py tests/test_emi_and_cnc.py tests/test_retention_joint_proof.py tests/test_emulation_and_cad_adapters.py
```
