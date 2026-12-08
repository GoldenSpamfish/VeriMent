# Project State & Interface Ledger — `<Project Name>`

> **Single-page handoff sheet** shared across Mechanical, Electrical, and Software chats.
> Keep it short and scannable. Update only when a cross-subsystem interface changes.

- **Rev / Phase:** `v0.1` · `Discovery | Blockout | Subsystem Loops | Gate-1 CDR | Gate-2 HITL`
- **Spec Manifest:** `system.yaml` (Lock: `requirements.lock.json` via `env-reqs`)
- **Latest Dossier:** `reports/env_dossier/readiness_dossier.html`

## 1. Researched Core Components (Verified Specs)
| Part | Qty | Envelope / Mounting | Mass | Electrical / Bus | Datasheet / Source |
|---|---:|---|---|---|---|
| _e.g. Controller / Motor / Battery_ | 1 | _mm, hole pattern_ | _g_ | _V, A, I2C/UART/PWM_ | _URL or local PDF_ |

## 2. Frozen Cross-Subsystem Interfaces
- **Mechanical Envelope & Keep-Outs:** _Outer dimensions, PCB outline & mounting holes, connector clearances._
- **Power Rails & Thermal Budget:** _Pack V / nominal / peak A / fuse ratings / steady-state heat loads (W)._
- **Bus, Pinout & Address Map:** _I2C addresses, UARTs, PWM/DShot channels, GPIO pins, wet penetrators._

## 3. Subsystem Ownership & Open Handoffs
| Subsystem | Scope / Files | Latest Status | Open Handoff / Decision Needed |
|---|---|---|---|
| Mechanical | `cad/`, `fea/` | — | _e.g. Confirm PCB outline 80×50 mm_ |
| Electrical | `eda/`, `harness/` | — | _e.g. Confirm wire lengths & peak current_ |
| Software | `firmware/`, `sim/` | — | _e.g. Confirm required control modes & sensors_ |
