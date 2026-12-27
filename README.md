# <img src="docs/assets/veriment_logo.svg" alt="Veriment" width="38" align="absmiddle" /> Veriment — Domain-Agnostic Hardware Engineering, Inventory & Verification Suite

**One self-contained repository** for AI-assisted mechanical, electrical, thermal, fluid, fabrication, and shop-inventory engineering (agent-agnostic — ready out of the box for **Antigravity**, **Claude Code**, and CLI agents).

> **Early Alpha · Seeking Testers & Contributors:** Veriment has one sole author so far and one physical build taken end-to-end to real hardware. Help harden **PCB testing**, **multiphysics FEA/CFD correlation**, **CNC / sheet metal / injection molding DFM**, and **new project domains** — see **[CONTRIBUTING.md](CONTRIBUTING.md)** or have your agent distill session findings into a sanitized **[Field Report PR](templates/field_report.md)**.

> **New to Veriment?**
> - **[Use it with Claude in your browser](docs/WITH_FRIENDS.md)**: nothing to install, about three minutes.
> - **[Getting Started & "What Can I Ask?" Quick Guide](docs/GETTING_STARTED.md)** — 2-minute tour, starter prompts, and real examples (**Quadrinator**, **AutoScope**, **Project Squid**).
> - **[How Veriment Works (Visual Technical Guide)](docs/HOW_IT_WORKS.md)** — deep look at DFM, tolerance stackup, FEA, CFD, and EMI checks.
> - Launch the local interactive tour & preference configurator anytime with **`env-setup`** (or **`env-tour`**).

Veriment combines:
- **Core CAD & EDA Ready Out of the Box (`cad_adapters/`):** Ships with first-class **SolidCraft (`.sc`)** modeling/DFM/Bambu print integration (`cad_adapters/solidcraft/` + `agcad-*`), **KiCad 8–10** live ERC/DRC + `ngspice` EMI/SI, **and** a universal **STEP / STL** bridge (`cad_adapters/step_stl.py`) for Fusion 360, FreeCAD, Onshape, SolidWorks, and build123d ([cad_adapters/CONTRIBUTING.md](cad_adapters/CONTRIBUTING.md)).
- **Domain-Agnostic Multi-Physics Verification (`solvers/`):** 3D ray-cast thin-wall & knife-edge audit, CAD seam-protrusion & 6-tile macro contact-sheet audit, 6-DOF retention & B-Rep declared-joint anti-gamification gate, OCCT 6-axis CNC machinability, Monte Carlo tolerance stackup (+ MuJoCo bind check), KiCad ERC/DRC + live `ngspice.dll` EMI/SI, power harness brownout/fusing, thermal soak, pressure-vessel buckling, CalculiX continuum/modal FEA, OpenFOAM RANS drag, and propeller BEMT lab (`env-prop`).
- **Photo-First Shop Inventory & Visual Locator (`env-inventory`):** Standalone Git-managed workshop inventory outside Veriment (`inventory_core/`, `inventory_adapters/`). Walk around with your phone (QR LAN upload), let your agent organize shelves/chests/drawers top-down, enforce conservative Level 1–4 reuse tiers (safely informing fasteners without blindly designing around mystery scrap motors), cooperatively elevate `prototype_only` hardware to `known_cots` via highlighted photo overlays, clear clutter with data-driven housekeeping, or sync with CSV / Excel `.xlsx` / Google Sheets / InvenTree / Homebox.
- **First-Launch Configurator & Personal Workspace (`env-setup`, `env-profile`):** Optional progressive engineer profile (`~/.veriment/workspace/profile.yaml`), skill matrix, vendor/equipment defaults, workspace integration hooks (Google Drive, MS Office, Confluence, Notion), and personal-repo firmware/robotics stacks (`ArduPilot`, `PX4`, `Klipper`, `ROS 2`).
- **Anti-Reward-Hacking & Illustrated Build Manuals (`env-reqs`, `env-grade`, `agcad-plan`):** Cryptographic `requirements.lock.json`, Go/No-Go Readiness Dossiers, pin-mapped All-CAD wiring workbenches, and exploded GIF/storyboard assembly instructions.

---

## Architecture

```mermaid
flowchart TB
    subgraph Agents["AI Coding Agents (Ready Out of the Box)"]
        AG["Antigravity<br/>plugin/ + AGENTS.md"]
        CC["Claude Code<br/>CLAUDE.md + .claude/skills/"]
    end

    subgraph Core["Veriment Core (Domain-Agnostic)"]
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
cd Veriment
.\scripts\setup.ps1 -InstallPlugin -WithDev   # Add -WithPhysics for MuJoCo stroke checks
```

### macOS / Linux / WSL2
```bash
git clone https://github.com/GoldenSpamfish/VeriMent.git
cd Veriment
./scripts/setup.sh --install-plugin
source .venv/bin/activate
```

### Agent Setup
- **Claude Code:** Zero extra setup — `CLAUDE.md` and `.claude/skills/` are auto-discovered inside the repo (or copy/symlink `.claude/skills/` into your project or `~/.claude/skills/`).
- **Antigravity:** Passing `-InstallPlugin` / `--install-plugin` installs the `veriment` plugin (rules + all 5 engineering/CAD skills) into `~/.gemini/config/plugins/veriment`.

---

## Start a New Hardware Project

See **[WORKFLOW.md](WORKFLOW.md)** for how a project goes from requirements to build, **[docs/FOLDERS.md](docs/FOLDERS.md)** for what goes in each folder, and **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)** for the complete engineering priority ladder.

```bash
# 1. Optional one-time personal setup, feature tour & standalone workshop inventory
env-setup                                    # Interactive tour, profile, vendors & tool hooks
env-inventory init ../MyShopInventory        # Standalone Git-managed photo parts repo
env-inventory --lan                          # Desktop review + QR phone camera upload

# 2. Bootstrap a clean project folder (system.yaml, PROJECT_STATE.md, Git hygiene)
env-init ../MyMachine --name "My Hardware Project"

# 3. Edit requirements, optimization targets & declared-joint approvals in the browser UI
env-reqs ../MyMachine/system.yaml

# 4. Fast subsystem-scoped checks during parallel Mechanical / Electrical / Software chats
env-grade ../MyMachine/system.yaml --discipline mechanical --force
env-grade ../MyMachine/system.yaml --discipline electronics thermal --force

# 5. Full Gate-1 Go/No-Go Readiness Dossier
env-grade ../MyMachine/system.yaml --force --live-cad --open

# 6. Standalone multi-physics & optional personal-stack emulation runs
env-tolerance ../MyMachine/system.yaml --samples 128
env-fea ../MyMachine/system.yaml --modes 6
env-cfd ../MyMachine/system.yaml --mesh standard
env-prop ../MyMachine/system.yaml               # Or standalone: env-prop --medium air --diameter-mm 220 --blades 3 --rpm 6500
env-sitl ../MyMachine/system.yaml
env-results ../MyMachine/out -o results.html   # One web page with every solved 3D result
agcad-parametrize flex part.sc                 # Nudge each named parameter and report what breaks
```

---

## Repository Structure

| Path | Purpose |
| :--- | :--- |
| `env_core/` | `DesignIR` (`system.yaml`), `GradeCard` contract, `user_profile.py` + `setup_studio.py` (`env-setup`, `env-profile`, `env-tour`), `local_server.py`, `qr_svg.py`, `ui_theme.css`, `reqs_studio.py`, `dossier.py`, `stl_cache.py`. |
| `inventory_core/` & `inventory_adapters/` | Standalone Git-managed photo parts inventory (`env-inventory`), top-down classifier ingest, cooperative COTS elevation, housekeeping declutter engine, visual overlay breadcrumbs, LAN phone upload, and adapters (`native_git`, `csv_sheets`, `inventree`, `homebox`). |
| `cad_adapters/` | Pluggable CAD interface (`base.py`), universal `step_stl.py`, bundled `solidcraft/` B-Rep engine + Bambu printing + assembly manuals (`agcad-plan`, `agcad-bambu`), and [CONTRIBUTING.md](cad_adapters/CONTRIBUTING.md). |
| `emulation/` | Optional generic firmware & MCU emulation scaffolding (`ardupilot_lockstep.py`, `px4_bridge.py`, `mavlink_bridge.py`, `dataflash_log.py`, `mcu_harness.py`, `sitl_solver.py`, [README.md](emulation/README.md)); autopilot/printer stacks install per-user via `env-profile add-stack`. |
| `solvers/` | Domain-agnostic physics, DFM, CNC, retention-proof, tolerance, EDA/EMI, thermal, pressure-vessel, observability, FEA, CFD, and adversarial stress solvers. |
| `domains/` | Composable `general.yaml` base + `common_mechanical.yaml`, `common_electronics.yaml`, and example domain packs (`multi_axis_printer.yaml`, `pressure_fed_rocket.yaml`). |
| `library/` | Vendor manufacturing tolerance cards (**Bambu Lab ASA/PETG/PLA-CF**, **SendCutSend laser/bend ±1°**, **CNC ISO 2768-m**), materials, components, and controller↔firmware↔sensor compatibility DB (extensible from `~/.veriment/workspace/software_stacks/`). |
| `docs/` | Quickstart (**[GETTING_STARTED.md](docs/GETTING_STARTED.md)**), visual conceptual guide (**[HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md)**), deep playbook (**[DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)**), and agent handoff (**[HANDOFF.md](docs/HANDOFF.md)**). |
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

### Run them on another computer

Any machine you can reach over SSH with a key, and that has Docker, can run these solvers. Veriment isn't needed there.

See **[Running bigger simulations](docs/COMPUTE.md)** for when you need this and the steps.

```bash
env-machines add lab --ssh me@lab      # Windows with WSL: add --shell "wsl -d Ubuntu-24.04 -- bash -s"
env-machines copy-image lab            # send this computer's solvers
env-machines compare lab               # the same FEA on both, side by side
env-fea system.yaml --on lab           # one run there
env-machines use lab                   # every run there, until `env-machines use here`
```

## Running the Self-Contained Test Suite

```bash
pytest -v tests/test_environment_suite.py tests/test_anti_reward_hacking.py tests/test_thin_wall_audit.py tests/test_emi_and_cnc.py tests/test_retention_joint_proof.py tests/test_emulation_and_cad_adapters.py
```

---

## License

[MIT](LICENSE). Bundled code from others keeps its own license, next to it in `env_core/assets/`. The solvers and CAD programs Veriment calls (CalculiX, OpenFOAM, ngspice, KiCad, SolidCraft) are separate programs with their own licenses.
