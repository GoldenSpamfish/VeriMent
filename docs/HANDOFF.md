# Machine Migration & New-Agent Handoff Guide

Use this guide when moving **VeriMent** to a new computer or handing maintenance off to a fresh AI agent session.

---

## 1. Current State Snapshot (`v0.8.0+`)

- **Repository:** `https://github.com/GoldenSpamfish/VeriMent` (`main` branch, 100% self-contained — **the legacy `Antigravity-CAD` repo is fully absorbed and retired**; you do *not* need to clone or copy `Antigravity-CAD` to the new machine).
- **Verified Baseline:** **50 / 50 tests passing** (`46` core multi-physics, anti-reward-hacking, emulation, CAD-adapter, and v0.8 promotion tests + `4` live SolidCraft CAD engine regression tests in `tests/test_solidcraft_cad.py`).
- **What Lives in This Repo vs. Separate Project Repos:**
  - **In `VeriMent` (Git-tracked):** Core orchestrator (`env_core/`), Requirements Studio (`env-reqs`), Readiness Dossier (`env-grade`), domain-agnostic physics/DFM/EMI/thermal/propeller/seam solvers (`solvers/`), pluggable CAD adapters (`cad_adapters/solidcraft/` + `cad_adapters/step_stl.py` + `antigravity_cad/` compatibility shim), generic firmware/MCU emulation scaffolding (`emulation/`), vendor tolerance/material/compatibility libraries (`library/`), agent rules & skills (`AGENTS.md`, `CLAUDE.md`, `plugin/`, `.claude/skills/`), and docs (`docs/HOW_IT_WORKS.md`, `docs/DESIGN_PLAYBOOK.md`).
  - **Outside `VeriMent` (move separately):** Individual hardware project repos (e.g., `Squid/`, `Quadrinator/`, etc.) containing their own `cad/`, `eda/`, `firmware/`, `domains/`, `sim/`, `system.yaml`, `requirements.lock.json`, and `PROJECT_STATE.md`.

---

## 2. New-Computer Setup Checklist

### Step A — Core Python Environment & Agent Plugin (~2 minutes)

**Windows (PowerShell):**
```powershell
git clone https://github.com/GoldenSpamfish/VeriMent.git
cd VeriMent
.\scripts\setup.ps1 -InstallPlugin -WithDev -WithPhysics
```

**macOS / Linux / WSL2:**
```bash
git clone https://github.com/GoldenSpamfish/VeriMent.git
cd VeriMent
./scripts/setup.sh --install-plugin
source .venv/bin/activate
```

What `-InstallPlugin` / `--install-plugin` does:
- Creates `.venv`, installs `veriment` in editable mode with all `env-*` and `agcad-*` CLIs (`env-init`, `env-reqs`, `env-lock`, `env-grade`, `env-tolerance`, `env-fea`, `env-cfd`, `env-prop`, `env-sitl`, `env-pilot`, `env-backends`, plus all 11 `agcad-*` SolidCraft tools).
- Copies `plugin/` -> `~/.gemini/config/plugins/veriment` (gives Antigravity `rules/AGENTS.md` + all 5 skills: `veriment-design-playbook`, `hardware-verification-loop`, `solidcraft-cad-engineering`, `solidcraft-bottom-up`, `scan-to-cad`). **Do not** also install the legacy `hardware-verification-env` plugin.
- **Claude Code:** No copy needed — `CLAUDE.md` and `.claude/skills/` are auto-discovered.

### Step B — Optional Native Tools (Install Only What Your Projects Use)

| Tool | Needed For | Default Detection / Env Override |
| :--- | :--- | :--- |
| **SolidCraft CLI** (`>= 0.49.1`) | Live `.sc` B-Rep audits, sketch hygiene, retention, thin-wall, collab/history | `solidcraft-cli` on PATH, `C:\Program Files\SolidCraft\solidcraft-cli.exe`, or `SOLIDCRAFT_EXE` |
| **KiCad 10** (`kicad-cli` + `ngspice.dll`) | Live schematic ERC, PCB DRC, live `ngspice` conducted EMI & transient sweeps | Standard KiCad 10 install path or `KICAD_CLI` |
| **MuJoCo** (`pip install -e ".[physics]"`) | Rigid-body tolerance-perturbed stroke/bind checks | Included by `-WithPhysics` above |
| **WSL2 Ubuntu 24.04 + Docker CE** | Tier-2 CalculiX `C3D10` FEA, OpenFOAM RANS CFD, OCCT CNC, ArduPilot SITL | See Step C below |

### Step C — Optional Tier-2 Linux Containers (Windows WSL2 + Native Docker CE)

If running Tier-2 OpenFOAM / CalculiX / Gmsh / ArduPilot SITL locally on Windows:
1. Ensure BIOS virtualization (SVM / VT-x) is enabled.
2. Install WSL2 + Ubuntu 24.04 (`wsl --install -d Ubuntu-24.04`) and provision native Docker CE inside WSL2 using `solvers/wsl_templates/provision_wsl_docker.sh` (or use Docker Desktop with WSL2 backend).
3. Build the local Docker images from the `VeriMent` repo root:
   ```bash
   # Tier-2 Multiphysics: OpenFOAM + CalculiX 2.21 + Gmsh + CoolProp (~3.5 GB)
   docker build -f solvers/wsl_templates/Dockerfile.tier2 -t ag-env-tier2:latest .

   # Generic ArduPilot SITL (VEHICLE = Copter | Plane | Rover | Sub | Heli)
   docker build -f solvers/wsl_templates/Dockerfile.ardupilot --build-arg VEHICLE=Sub -t ag-env-ardusub:latest .
   ```
4. Confirm everything is green:
   ```powershell
   .\.venv\Scripts\env-backends.exe
   .\.venv\Scripts\pytest.exe -v tests/
   ```

### Step D — Re-linking Separate Hardware Project Virtualenvs (If Applicable)

If a migrated project repo (e.g., `../Squid`) has its own `.venv` and imports `antigravity_cad` or `veriment`, point it cleanly at this repo (never the retired `Antigravity-CAD` folder):
```powershell
uv pip install --python ..\MyProject\.venv\Scripts\python.exe -e .
```

---

## 3. Immediate Backlog for the Next Agent (`PROMOTION_QUEUE.md`)

Check **[PROMOTION_QUEUE.md](../PROMOTION_QUEUE.md)** first — it is the authoritative cross-chat handoff ledger. As of this handoff, **4 open items** are queued:

1. **`env-reqs` Windows Port Collision Guard** *(quick win)*: Prevent a second `env-reqs` instance on Windows from binding an occupied port (`8775`) while browser requests route to an older instance; fail-fast or auto-select the next free port (`8776+`) with a clear banner.
2. **`library/software_stacks/compatibility_db.yaml` Klipper & Multi-MCU Additions** *(quick win)*: Add `btt_skr_pico`, add `adc` bus to existing Klipper MCUs (`btt_octopus_pro_h723`), add `ads1220_load_cell`, and mark `usb_camera_uvc` as `klipper: supported`.
3. **Core WebGL B-Rep CAD Mesh Pipeline (`env_core/stl_cache.py`)**: Add shared `export_webgl_cad_bundle()` using native SolidCraft B-Rep chordal export (`chord = 0.04–0.12 mm`, verified watertight/manifold, zero voxel decimation) + area-weighted `38°` crease-angle normals + opaque back-face-culled WebGL rendering.
4. **Bench Coupon Calibration Records** *(hardware-blocked)*: Record measured ASA `E_z`, bolted-clamp friction `mu`, and sealed-tube thermal resistance in `calibration/records/` once physical coupons are tested.

---

## 4. Hard-Won Rules & Operational Gotchas (Read Before Editing)

- **Keep `VeriMent` 100% Domain-Agnostic & Personal-Path-Free:** Never hardcode project names, custom vehicle dynamics, or `C:\Users\<name>` paths into `solvers/`, `env_core/`, `library/`, `cad_adapters/`, or `emulation/`. Project-specific checklists and physics belong inside `<project>/domains/` and `<project>/sim/` loaded via `project.domain_blueprint` + `project.solver_plugins`.
- **Windows Editable Reinstall Lock:** Before running `uv pip install -e .` (or `pip install -e .`) on Windows, stop any running `env-reqs.exe` background daemon first or Windows raises `os error 32` on `.venv/Scripts/env-reqs.exe`.
- **Zero Optional C-Extension Geometry Dependencies:** Do not depend on `rtree`, `pyembree`, or `shapely` — keep all 3D mesh checks pure `numpy` + `scipy` (`cKDTree`) + `trimesh`.
- **Minimal Dark Engineering UI Standard:** All HTML tools and Matplotlib plots must use neutral carbon grays (`#121212` canvas, `#1a1a1a` surfaces, `#222222` headers, `#333333`–`#363636` borders, `#b8b8b8`+ readable muted text) with burnt/signal engineering orange (`#d95a11` / `#f26c1d`) accent — never blue-tinted Tailwind slate or fake IDE chrome.
- **Anti-Reward-Hacking Invariants:** Never loosen locked limits in `system.yaml` / `requirements.lock.json`, never add unbacked `declared_joints` strings to dodge 6-DOF retention, and never silence KiCad ERC/DRC failures.
- **Git TLS Tip (Windows):** If `git push` hits a Schannel/TLS error on Windows, use `git -c http.sslBackend=openssl push origin main`.

---

## 5. Starter Prompt for the New Agent

Copy-paste this to bootstrap a fresh agent session on the new computer:

> Read `AGENTS.md`, `docs/HANDOFF.md`, and `PROMOTION_QUEUE.md` first. Run `env-backends` and `pytest tests/` to verify this new machine's setup, report any missing native tools or Docker images, and then let's start clearing the open items in `PROMOTION_QUEUE.md`.
