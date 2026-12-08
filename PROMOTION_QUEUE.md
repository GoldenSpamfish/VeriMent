# Environment Promotion Queue (Cross-Chat Handoff Ledger)

**Purpose:** Decouples base-project AI chats (`Squid/`, `AutoScope/`, future `Printer/`, `Rocket/`)
from `Environment/` maintenance chats without needing shared chat history.

## How It Works
- **When working inside a Base Project chat (`Squid/`, etc.):**
  - If you need a project-specific physics quirk right now (like a custom tether model or launch rail), put it in `<project>/sim/` and load it via `force_plugins` in `<project>/system.yaml`.
  - If you discover a **bug in `Environment/`**, a **missing reusable solver**, a **new failure mode**, or a **physical calibration insight**, do **NOT** hack `Environment/` ad-hoc mid-CAD-edit. Append a concise item under **Open Items** below.
- **When working inside an `Environment/` chat:**
  - Pull items from **Open Items**, implement them cleanly with unit tests (`pytest`), log the change in `CHANGELOG.md`, and move the item to **Promoted / Closed**.

---

## Open Items

- [ ] **[Squid / Multi-Domain]** Promote `Squid/electronics/carrier_pdu/sim/run_pdu_emi_sim.py` into a parameterized live `ngspice.dll` runner inside `Environment/solvers/eda_kicad.py` (currently ingests pre-run JSON).
- [ ] **[3D Printer / Next Build]** Add `solvers/analysis_situs_cnc.py` (OCCT B-Rep machinability & defeaturing) via WSL2/Docker Tier-2 backend (`calculix_fea.py` already promoted in v0.4.0!).
- [ ] **[Squid / Bench Coupon]** Record physical measurements for ASA orthotropic `E_z`, bolted-clamp friction `mu`, and sealed-tube thermal resistance in `calibration/records/`.
- [ ] **[Squid / ROV Sim & 3D Cockpit]** Promote the upgraded simulation physics, control scheme, and WebGL2 3D cockpit prototyped in `Squid/sim/` (`squid_plant.py`, `squid_controller.py`, `cockpit_3d.html`, `squid_pilot.py`) into `Environment/solvers/rov_control_sim.py` and `pilot_ui.html`:
  - Fix added-mass Coriolis in `rov_control_sim.py` to separate rigid-body vs. water-relative added mass (`C_RB(nu)*nu + C_A(nu_rel)*nu_rel`).
  - Add nonlinear quadratic ESC/propeller model + depth-dependent cavitation derating + noisy IMU/Bar30 observer + eRPM-based N-1 fault detection.
  - Upgrade default ROV autopilot to quaternion cascaded attitude/rate PID + BG feedforward + speed-scheduled gains + prioritized `Pitch/Yaw > Surge > Roll` allocator (with BG-safe N-1 surge cap) + reverse-safe depth hold + ILOS cross-current tracking.
  - Replace the 2D wireframe canvas in `pilot_ui.html` with the zero-dependency GPU WebGL2 shaded 3D underwater cockpit (caustic seabed, depth pylons, marine snow, spinning props, volumetric headlight, dynamic catenary tether, live sparkline scope, vectors, and scenario/gain controls).
- [ ] **[Squid / Compliant Pad Retention]** Add a `compliant_pad_preload` interface kind to `solvers/tolerance_sim.py` that performs dual-bound LHS Monte Carlo verification of compliant foam/elastomer pad retention (e.g., 3.0 mm soft EPDM drawer pads inside sealed WTE tubes): checks BOTH upper bound (compression `< 70%` / no bottom-out, total slide-in friction `< max_insert_force_n`) AND lower bound (p05 compression `>= 15%`, normal preload retains drawer/battery mass under `±2g` shock/inversion across full 3σ print/machining tolerances).
- [ ] **[Core / Autonomous Zero-Intervention SITL & Visual Cockpit Regression Loop]** Upgrade `solvers/ardusub_sitl.py` (`env-sitl`) and `env-pilot` so every future vehicle/firmware project is verified end-to-end with zero manual user intervention before handoff:
  - Always test real compiled firmware (`ag-env-ardusub:latest` or WSL2 binary) against the actual project Lua/mixer scripts (`software.lua_scripts`) + `.parm` deck + lockstep 6-DOF plant (with exact $+\omega \times v_{\text{body}}$ IMU specific-force kinematics and realistic ESC boot-neutral arming gate).
  - Run an automated multi-phase closed-loop pilot-input script (boot → EKF3 align → Arm → surge → pitch/yaw target slew & hold → level → depth hold → N-1 thruster failure → `.BIN` DataFlash log verification) asserting zero Lua/MAVLink errors, attitude tracking error `< 3°`, and real DataFlash `.BIN` output.
  - Standardize the minimal dark engineering (`#121212`/`#f26c1d`) 3D WebGL2 cockpit + MAVLink v2 RC/Arm/Param/STATUSTEXT bridge (`Squid/sim/mavlink_sitl_bridge.py`, `Squid/sim/squid_pilot.py`) into `Environment/` and pair `env-sitl` with automated visual cockpit capture + telemetry plots.
- [ ] **[Core / Tier-2 Cached Report Ingestion Bug]** Fix cached Tier-2 report reloading in `solvers/openfoam_drag.py`, `solvers/calculix_fea.py`, and `solvers/ardusub_sitl.py`: currently `report_path.write_text(json.dumps(summary))` executes *before* `summary["report_path"] = str(report_path)`, so reloading `openfoam_drag_report.json` / `ardusub_sitl_report.json` during `env-grade` throws `KeyError: 'report_path'` (silently caught by `except Exception: pass`), leaving already-verified Tier-2 cards as `[UNVERIFIED]`; also ensure `calculix_fea.py` passes the single expected argument to `build_calculix_grade_card(summary)` on cached load.

---

## Promoted / Closed

- [x] **2026-12-07 — [Core / 3D Thin-Wall, Acute Knife-Edge & Sharp-Corner CAD Audit (v0.5.3)]** Promoted vectorized Möller-Trumbore ray-cast thin-wall thickness, acute dihedral knife-edge (`< 55°` wedge), and exposed unfilleted sharp-corner auditing into required Gate-1 check `mech.thin_wall_sharp_edges` (`solvers/thin_wall_audit.py`, `domains/common_mechanical.yaml`, `solvers/integrity_audit.py`, `tests/test_thin_wall_audit.py`).
- [x] **2026-12-07 — [Core / WSL2 + Tier-2 Linux Multiphysics & Firmware SITL]** Provisioned WSL2 Ubuntu 24.04 + native Docker CE + NVIDIA GPU passthrough (`ag-env-tier2:latest`, `ag-env-ardusub:latest`) and built all 3 Tier-2 Docker solvers with CLI entrypoints and full `pytest` validation: `solvers/openfoam_drag.py` (`env-cfd`), `solvers/calculix_fea.py` (`env-fea`), and `solvers/ardusub_sitl.py` (`env-sitl`).
- [x] **2026-12-06 — [Core / Software & Controls CDR]** Added Tier-0 Gate-1 check `sw.stack_compatibility_and_observability` (`solvers/software_stack_audit.py`, `library/software_stacks/compatibility_db.yaml`, `DesignIR.software`) auditing board↔firmware targets, VIN/bus/I2C/penetrator budgets, peripheral drivers, sensor observability, firmware dev-burden (`STOCK_CONFIG` → `CUSTOM_FLIGHT_MODE` / `UNSUPPORTED_PORT`), AND wired strict anti-cheat sensor observability directly into `solvers/rov_control_sim.py`.
- [x] **2026-12-06 — [Squid / Pressure Hull]** Added optional `dome_E_MPa` and `dome_nu` support to `solvers/pressure_hull.py` for hybrid 6061-T6 aluminum tubes + cast-acrylic domes.

- [x] **2026-12-06 — [Squid]** Upgraded `rov_hydrodynamics.py` & `rov_control_sim.py` with advance-ratio forward-speed thrust roll-off $T(v)$, electrical bus current cap (`bus_current_limit_a`), propeller tip-speed cavitation number ($\sigma$) audit, and dynamic project-local `force_plugins` (moved Squid tether drag cleanly into `Squid/sim/tether_model.py`).
- [x] **2026-12-06 — [Core]** Built Tier 0–2 orchestrator, Go/No-Go HTML Readiness Dossier, Monte Carlo feature-correlated tolerance simulator (Bambu/SendCutSend/CNC + MuJoCo stroke check), and live 3D PC Pilot Cockpit + ArduPilot UDP SITL/HITL bridge.
