# CLAUDE.md — Veriment Hardware Engineering Suite

@./AGENTS.md

## Mandatory Skills (`.claude/skills/`)
1. **Session start / user profile & shop stock:** Run `env-profile --agent-brief`; read `.claude/skills/user-profile-and-onboarding/SKILL.md` (and `inventory-intake-and-locator/SKILL.md` for workshop parts/photos).
2. **Project navigation:** Run `env-folders` (`docs/FOLDERS.md`). For new projects or major redesigns read `docs/DESIGN_PLAYBOOK.md` and `.claude/skills/veriment-design-playbook/SKILL.md`.
3. **Schemas & AI-first CLIs:** Read `docs/SYSTEM_YAML_SCHEMA.md` before authoring `system.yaml`, `parts.yaml`, `views/*.yaml`, or `assembly.yaml`.
4. **CAD authoring:** Read `.claude/skills/solidcraft-cad-engineering/SKILL.md` and `solidcraft-bottom-up/SKILL.md` (run `agcad-collab status <file.sc>` before editing human-touched `.sc` files).
5. **PCBs & Wiring:** Read `.claude/skills/pcb-harness-design/SKILL.md` and `.claude/skills/wiring-diagram-workbench/SKILL.md`.
6. **Build Guides, Plots & Design Reviews:** Read `.claude/skills/build-guide-and-review-ui/SKILL.md` and `docs/UI_STYLE_GUIDE.md`.
7. **Verification & Adversarial Critic:** Read `.claude/skills/hardware-verification-loop/SKILL.md` and dispatch a fresh read-only `.claude/skills/adversarial-hardware-critic/SKILL.md` subagent proactively and before hardware spend.

## In a Claude Cloud Session
- Missing Veriment tools? Run `bash scripts/setup_cloud.sh` (`--cfd` adds OpenFOAM). It runs headless and reports what is ready.
- The user cannot reach a cloud localhost server: export the Workbench via `env-snapshot PROJECT --few-files --out DIR` and publish that folder as a private page (refresh after edits). Combine related projects with `env-snapshot ProjA ProjB --few-files --out DIR`.
- To receive Workbench comments back in this chat, declare `comments: {}` (`declare_capabilities`) after publishing and watch it.
- Cloud storage is ephemeral: commit every verified milestone locally and tell the user when a project has no remote yet (`docs/WITH_FRIENDS.md`).

## Quick CLI Commands (Veriment `.venv`)
```bash
# Workbench, hooks, hygiene & benchmarks
env-workbench [--remote]                            # 5-folder live Workbench at 127.0.0.1:8765
env-hooks install --global                          # Install Antigravity + Claude Code + Codex hooks
env-bench                                           # Core speed/size/hook regression suite
env-hygiene                                         # Leak, bloat, version & skill/rule parity audit

# Project lifecycle (Requirements > Blockout > Design > Analysis > Build)
env-init <dir> --name "My Machine"                  # Bootstrap system.yaml + Git
env-folders --project <dir>                         # Current folder, remaining work & next turn
env-goals --project <dir> add "Travel" ">=" 600 mm  # Add requirement (--said if user-specified)
env-blockout --project <dir> new opt_a --title "..."# Compare rough options before detailing
env-reqs PROJECT --import FILE                      # Import requirements table into system.yaml
env-reqs PROJECT --record ID --how ... --file ...   # Record requirement proof in evidence.yaml
env-reqs PROJECT --check                            # Requirements vs evidence.yaml status

# Veriment bug workflow (`docs/FIXING_BUGS.md`)
env-bug new "what broke" | env-bug start N | env-bug use N

# CAD-Git, PCBs, Build & Verification
env-cad status | find | used | move | combine       # CAD-aware Git links, search, revisions, merges
env-pcb-check <board.kicad_pcb>                     # Standalone DRC/ERC (zero KiCad required)
env-pcb-export <board.kicad_pcb> --view <dir>       # Gerbers, CPL, renders + Workbench board view
env-pcb-cad <board.kicad_pcb> --rooms --sc          # Named-part STEP/SC with plug/wire keepouts
env-build check --project <dir>                     # Assembleability: tool room, order, harnesses
env-grade <dir>/system.yaml --discipline mechanical --force
env-grade <dir>/system.yaml --force --live-cad --open
env-tolerance | env-fea | env-cfd | env-sitl | env-emissions | env-make
```

## Architecture Map (Keep Core Domain-Agnostic!)
- `env_core/` — `DesignIR` (`system.yaml`), `GradeCard`, unified Workbench (`workbench.html`, `workbench_server.py`, `viewer_3d_src.js`), `agent_hooks.py`, `review_mcp_server.py`, `cad_repo.py`, `cad_context.py`, `cad_diff.py`, `cad_merge.py`, `part_edit.py`, `assembly.py`, `connectors.py`, `views.py`, `multi_agent_icd.py`, `perf.py`, `hygiene.py`.
- `cad_adapters/` — Pluggable CAD/EDA layer: `solidcraft/` (B-Rep suite), `kicad/` (`catalog.py`, `schematic.py`, `pcb_builder.py`, `board_check.py`, `fab.py`, `board_step.py`, `board_model.py`), and `step_stl.py`.
- `solvers/` — Domain-agnostic physics & anti-gamification solvers (`thin_wall_audit`, `retention_joint_proof`, `tolerance_sim`, `eda_kicad`, `harness_power`, `thermal_enclosure`, `emissions`, `integrity_audit`, `stress_holdout`, `calculix_fea`, `openfoam_drag`).
- `emulation/` — Virtual MCU bus & autopilot bridges (`ardupilot_lockstep`, `px4_bridge`, `mcu_harness`).

## Testing Changes Inside Veriment
```bash
pytest -v tests/test_environment_suite.py tests/test_anti_reward_hacking.py tests/test_hooks_perf_hygiene.py tests/test_part_edit.py tests/test_cad_repo.py tests/test_sync.py
```
