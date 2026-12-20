---
name: user-profile-and-onboarding
description: Reads the user's personal Veriment workspace profile (`env-profile --agent-brief`), adapts hardware recommendations to skills/equipment/vendors/integrations, progressively fills optional unset preferences, and installs personal-repo software stacks or adapter PRs.
---

# User Profile & Progressive Onboarding (`Veriment`)

1. **Session Start Context:** Run `env-profile --agent-brief` once when starting a new hardware project or onboarding a user.
   - Honor `conventions.units`, `conventions.mains_region`, preferred CAD/EDA tools (`SolidCraft` / `KiCad` / `STEP/STL`), and `vendors.preferred` (consolidate BOM orders rather than scattering suppliers).
   - Respect `skills` and `manufacturing.in_house_equipment` (e.g., avoid requiring fine-pitch SMD rework or 5-axis CNC if the user lacks those tools/skills unless outsourcing).
   - Respect `workspace_integrations` (format deliverables cleanly for Google Drive/Sheets, MS Office `.xlsx`/Word, or Confluence/Jira without demanding bespoke APIs).
2. **Low-Friction Progressive Filling (Zero Interrogation):**
   - If `Profile Status` is Default, optionally mention once that `env-setup` (or `env-tour`) opens a quick visual tour and configurator—never block the user's immediate work on filling forms.
   - Whenever the user naturally shares a preference in chat (e.g., *"I have a Bambu H2D"*, *"Prefer McMaster and Digikey"*, *"I'm comfortable soldering SMD"*), record it silently:
     ```bash
     env-profile set <dotted_path> <yaml_or_json_value> --source agent_inferred
     ```
   - Never pass `--force` on `agent_inferred` updates so explicit `user_set` choices are never overwritten.
3. **Personal Software Stacks vs. Core:**
   - Keep specialized autopilot/printer/robotics definitions (`ArduPilot`, `PX4`, `Klipper`, `ROS 2`) inside the user's personal workspace (`env-profile add-stack <stack_id>`) rather than hardcoding them in Veriment core.
4. **Unimplemented CAD/EDA Tools:**
   - When the user wants native support for an unimplemented tool (e.g. Onshape API, Fusion add-in, OrcaSlicer CLI), point them to `cad_adapters/CONTRIBUTING.md` or offer to scaffold the adapter + tests cleanly for a GitHub PR.
