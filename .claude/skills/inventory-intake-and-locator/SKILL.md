---
name: inventory-intake-and-locator
description: Agent-agnostic photo-first workshop parts inventory workflow (`env-inventory`): top-down photo classification, follow-up shot requests, conservative 4-tier reuse guardrails, cooperative COTS elevation with highlighted overlays, data-driven housekeeping, and visual Shelf->Drawer->Bin locator breadcrumbs.
---

# Photo-First Parts Inventory & Visual Locator (`env-inventory`)

All inventory data lives in a **separate Git-managed repo outside Veriment**. Never copy user inventory files into `VeriMent`.

## 1. Top-Down Multimodal Photo & Video Walkthrough Classification (Zero External API Keys)
1. If the user recorded a narrated workshop video (`.mov`/`.mp4`), ingest it first with:
   ```bash
   env-inventory ingest <path/to/video.mov>
   ```
   This tone-maps HDR video to SDR, extracts sharp scene-changed keyframes, creates timestamped contact sheets (`P01 @ 00:04`), and extracts `narration.mp3`.
2. Check pending batches and open follow-ups:
   ```bash
   env-inventory pending --json
   ```
3. Listen to `runs/<run_id>/narration.mp3` (if present) and inspect `runs/<run_id>/contact_sheet_*.jpg` plus the linked `photos/web/*.jpg` frames directly using native multimodal reading.
3. Classify **top-down from the highest level of organization first**:
   - **Pass 1 (Macro Containers):** Identify the overarching storage archetype (`tool_chest`, `shelf`, `cabinet`, `pegboard`, `organizer`, `tote`) and emit top-level `locations` with normalized `[0..1]` `parent_bbox` `(x, y, w, h)` locating each container inside its room/wall/chest photo.
   - **Pass 2 (Drawers, Bins & Items):** Map closer shots (`burst_id` + visual match) to child `locations`, then create `items` with `location_id`, `photo`, `bbox`, `category`, `system_of_units`, `quantity_estimate`, and `design_policy`.
   - **Pass 3 (Follow-Up Requests):** Whenever drawers are closed, labels have glare, or a motor/bearing nameplate is illegible, emit `followups` (`container_closeup`, `elevation_sn`, `glare_occluded`, `closed_drawer`) with `source_photo` + `source_bbox` so the mobile/desktop UI highlights *exactly* what to re-shoot.
4. Write a proposal JSON (`locations`, `items`, `followups`, `elevations`, `run_id`) and apply it via:
   ```bash
   env-inventory apply-proposal proposal.json
   ```
   *(Note: `apply-proposal` automatically enforces safety guardrails and caps unmarked motors/bearings/electronics at `prototype_only`.)*

## 2. Careful 4-Tier Design-Use Policy (Do Not Blindly Design Around Scrap!)
| Tier | Policy | Allowed Agent Behavior |
| :--- | :--- | :--- |
| **`design_default`** (Level 1) | Fasteners, heat-set inserts, connectors, wire, O-rings, filament | Inform metric vs. imperial conventions and standard hardware selections safely. |
| **`known_cots`** (Level 2) | Verified named parts with MPN + datasheet | Propose **only** when technically optimal AND ask the user to confirm physical stock (especially if `>90` days stale). |
| **`prototype_only`** (Level 3) | Salvaged/unmarked motors, bearings, surplus modules | **NEVER** auto-insert into normal designs. Offer **Cooperative Elevation** (`request-elevation`) or flag clearly as non-reproducible prototype scrap if user asks for zero-spend. |
| **`reference_only`** (Level 4) | Broken, depleted, unidentifiable clutter | Never use in designs. Surface via `env-inventory cleanup` when tidying up. |

## 3. Cooperative COTS Elevation (Promoting `prototype_only` -> `known_cots`)
When a salvaged motor, bearing, or controller *could* be genuinely useful—or when inspecting `submitted_elevations`:
1. Request a close-up nameplate/SN photo with a highlighted drawer overlay:
   ```bash
   env-inventory request-elevation <item_id> --out-png elevate_<item_id>.png
   ```
2. Show the overlay PNG to the user so they know *which* item in the bin to pick up and photograph.
3. Once the close-up arrives, read the nameplate/caliper photo and promote via `env-inventory promote <item_id> --mpn ... --datasheet ...` (or `elevations` in `apply-proposal`).

## 4. Visual Locator Breadcrumbs & Housekeeping
- **Before builds or inside assembly manuals:** Render multi-step highlighted photo breadcrumbs (`Room/Shelf -> Drawer -> Bin`) with:
  ```bash
  env-inventory locate "<item_or_query>" --out-png locator_<slug>.png
  ```
- **When helping declutter:** Run `env-inventory cleanup --json` and walk the user through data-backed `keep` / `donate_scrap` / `toss_recycle` / `elevate` choices (`env-inventory cleanup --decision <id> <action>`).
