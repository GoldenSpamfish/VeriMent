---
name: wiring-diagram-workbench
description: >-
  MANDATORY whenever creating, updating, or reviewing a system wiring diagram,
  electrical interconnection diagram, or harness build guide in any VeriMent
  hardware project. Standard: HyDraw CAD 3-Pane Industrial Wiring Workbench —
  calm dark docked CAD shell (#232323 top bar, #1E1E1E left Harness Tree + Wire
  Key, #1E1E1E right Properties inspector with zoomed vector connector pinout
  diagrams, specs, physical CAD routing thumbnail & 3-line pre-power checks,
  28px bottom status strip) framing an airy, uncluttered pure white (#FFFFFF)
  CAD-backed schematic canvas with dashed subsystem enclosures, pin-exact real
  SolidCraft CAD cutouts (wiring_cutout.py), pure 90° orthogonal solid trunks
  (zero noisy zebra striping, zero banners pasted on PCBs, zero orange chrome),
  active #3B82F6 CAD selection box, 100% inline WebP data URIs, mandatory
  0-error wiring_lint.py gate, and headless Edge visual QA.
---

# VeriMent Industrial Wire Harness Workbench Standard

## Start here: the workbench draws the diagram

**For the Wiring tab, write data, not a page.** Create `views/wiring.yaml` with `tab: wiring` (the format is at the top of `env_core/views.py`), then run `env-view check`. The workbench draws it in its own style, and clicking a harness lights its wires in 3D.

- **Use `kind: harness` for wiring.** It is a real harness drawing: board pictures, wires landing on pins, and bundles by type. The person switches between Detailed (pictures and every wire) and Simple (outlines and one line per harness), so draw it once. `kind: diagram` is only for a rough plan before the boards are chosen.
- Get board pictures and pin positions with `wiring_cutout` (Rule 3 below). Save the pictures as `.webp` in `views/img/`, and give pins as fractions of the picture. Never guess a pin position.
- Give every harness its bundle `type`, wire `colors`, `length` and `pins`. Leave out what no source gives.
- Describe every device's `ports` (connector type and the signal on each pin) and give every wire both ends as `device.PORT.pin`. The format is at the top of `env_core/connectors.py`. The workbench then checks the harness and draws both plugs. Leave unknown pins out, and mark a pin that needs a look at the real board with `confirm`.
- For two-row plugs set `latch: top` or `latch: bottom` only from a drawing or the part in hand. Families differ in which row holds pin 1.
- Split a large machine into `sheets`: one for the whole machine, then one for each area.
- An end that leaves the sheet gets an arrow and a name by itself, found on the other sheets. If `env-view` can't know it, add `leads: what is there` to that run or wire.
- Leave out banners, badges and notes drawn on the sheet. Facts about a harness go in its fields and show when it is clicked.
- Use the same harness IDs as the order sheet, so lengths and pinouts come from there and are never typed twice.
- Put the wire bodies' CAD names in `parts`.
- Draw repeated hardware once, with `count: "×4"`.
- Say which connections you read from a source and which you worked out yourself.

**The rest of this skill is only for a standalone bench document**, when someone asks for one to print or send. Don't make one for the Wiring tab.

Use this skill whenever designing, documenting, or updating system or subsystem electrical wiring diagrams in any VeriMent hardware project.

> **Reference Aesthetic:** **HyDraw CAD 2026 / EPLAN / Altium Harness** — calm docked dark CAD chrome framing an airy, surgical pure-white schematic canvas. **Do what's needed with the least.** Zero bright-orange cartoon headers, zero noisy black/white zebra-striped bundles, zero colored banner boxes stamped on top of PCBs, zero status dots (`●`), and zero AI prose essays.

---

## 1. Non-Negotiable Architecture & Visual Rules

### Rule 1 — HyDraw CAD 3-Pane Docked Shell + Airy Pure-White Schematic Canvas
- **Outer Docked CAD Shell (`100vw × 100vh`, `0px` panel corners, `1px solid #2F2F2F` splitters):**
  - **Top bar (`36px`, `#232323`):** Plain project title (`Quadrinator Harness`), clean sheet tabs (`Overview`, subsystem sheets, `Wire Schedule`), and restrained right controls (`+`/`−`/`Fit`, `SVG`, `Print` or build-phase switch). **NO bright orange chrome bar, NO KPI stat pills, NO monospace headers.**
  - **Left Docked Pane (`225px`, `#1E1E1E`):** Hierarchical **`HARNESS TREE`** (`Controllers`, `Harnesses`, `Loads & Sensors`) synced bidirectionally with the schematic (`#2A3441` selected row + `#3B82F6` `2px` left bar), plus a compact **`WIRE KEY`** docked at the bottom (`#1B1B1B`).
  - **Center Schematic Viewport (Pure `#FFFFFF` paper, faint `20px` dot grid):** Generous whitespace! Group hardware inside clean dashed subsystem enclosures (`class="subsys-box"`, `#CBD5E1`, `stroke-dasharray="6 4"`) with quiet uppercase titles above the box. Highlight the active harness/node with a crisp `#3B82F6` CAD selection frame (`class="cad-sel"`) + 4 square grip handles, and place one compact hairline `class="title-block"` in the bottom-right corner.
  - **Right Docked Pane (`285px`, `#1E1E1E`):** **`PROPERTIES`** inspector for the selected harness — holds the high-effort bench depth so the white schematic never gets crowded:
    1. **Selected route header** (`W06 · Toolhead umbilical` / `U1 SKR 3 EZ → U2 Toolhead Breakout`).
    2. **Zoomed Vector Connector Mating-Face Pinout (`renderConnectorSvg`):** Numbered housing cavities (`1..N`, latch orientation, `×` on intentionally empty pins like endstop Pin 1) + crisp pin-by-pin table (`Pin | Color Swatch | Signal | AWG`).
    3. **Specifications:** Compact key-value rows (`Cut length`, `Jacket`, `Contacts / P/N`, `Voltage drop`, `Bend radius`).
    4. **Physical Routing (CAD ref):** Clean real 3D CAD photo/cutout showing WHERE the harness physically enters the machine (`data:image/webp;base64,...`).
    5. **Pre-Power Checks:** 3–4 crisp one-line bench safety checks (`01 X/Y jumpers = 48 V · Z/E = 24 V`, `02 X/Y-Stop Pin 1 (+5 V) unpopulated`, `03 CAN 120 Ω removed on Q1–Q3`).
  - **Bottom Status Strip (`28px`, `#1E1E1E`):** Plain muted engineering totals (`12 harnesses | 48 V / 24 V | Peak drop 0.28 V | 0 continuity errors | Sheet 4/5`).

### Rule 2 — Clean 4-Color Engineering Wire Key + Sleek Solid Trunks (No Zebra Clutter!)
- Use pure `90°` orthogonal routing and a disciplined 4-color engineering palette on `#FFFFFF`:
  - **Power / Heater (`48 V / 24 V / Mains`):** Crimson-rust `#B91C1C` (or `#C2410C` secondary high-V rail)
  - **Signal / Stepper / CAN:** Slate-blue `#2563EB`
  - **Ground / Return (`0 V`):** Dark charcoal `#334155`
  - **Sense / Switch (`NTC / NC / Pilot`):** Dashed muted slate `#64748B` (`stroke-dasharray="4 3"`)
  - *(Two-pass contrast whenever white/yellow/PE physical jacket colors appear inside pinout tables or single leads: `#475569` outer stroke on white, `#B45309` on yellow, green+yellow stripes on PE earth.)*
- **Sleek Conduit Trunks:** Draw multi-wire bundles as clean `3.4–3.8 px` solid trunks (`class="trunk-casing"`) with subtle cable-tie collar marks and concise plain inline tags (`W06 · 1,500 mm · PTFE`) — **NO loud checkerboard/zebra stripes, NO bulky colored pill badges, NO colored text banners stamped over PCB silhouettes!** Put jacket/sleeving specs cleanly in `PROPERTIES` and the `Wire Schedule` tab.

### Rule 3 — CAD-Backed Pin-Exact Landings (Real Cutouts + Sub-Pixel Pin Detection)
- **Whenever CAD exists (Default):** Extract real transparent cutouts via `cad_adapters.solidcraft.engine.wiring_cutout`:
  - `render_transparent_cutout(...)` (SolidCraft `0.68.0+` native `--transparent`, with studio gradient-strip fallback) OR `render_unlit_cad_cutout(...)` (native B-Rep `unlit_visible` flat technical cutout when cleaner on white).
  - **NEVER eyeball multi-pin connector coordinates:** Run `detect_dark_pin_centroids`, `detect_2d_pin_grid`, or `detect_bright_pin_centroids` and inspect `render_pin_verification_grid(...)` via `read_file` before placing wire endpoints.
  - Drop each individual conductor straight off its physical metal pin (`10–18 px` orthogonal stub) into its trunk boot (`r = 3.6 px`). For dual-row locking headers (`2×3` Mini-Fit / `3×2` Micro-Fit), offset back-row pins orthogonally by `5.5–6.5 px` so zero wires stack over front-row pins.
  - **NEVER** terminate a wire against a blank box edge or blank PCB margin. Use compact dark micro-tags (`class="conn-tag"`, `13–14 px` tall) beside PCB sockets (`USB`, `CAN`, `J1 6P`, `HB`, `STOP1`) and clickable dual-end board-stack links (`40P STACK · 0 mm`) when boards mate directly.
- **Fallback (Pre-CAD Blockout):** Clone `VeriMent/templates/wiring_workbench.template.html` (already implements the full HyDraw 3-pane shell, vector connector pinout generator, pan/zoom, schedule, and `0`-error lint compliance!).

### Rule 4 — Pragmatic Fusing & Datasheet-Verified Pinouts
- Research real COTS datasheets before assigning a single pin number, barrier terminal order, coil pair, or jumper setting.
- **Pragmatic Fusing (No Fuse Spam):** Only fuse (1) one main fuse/breaker on high-energy batteries, (2) a single mains AC inlet fuse/breaker (prefer fused IEC C14 inlets), or (3) a branch fuse *only* when tapping thin wire (`ampacity < upstream trip`) off a high-current (`>= 15–20 A`) bus. Keep crimp-only thermal cutoffs on AC heated beds. Do NOT spam inline fuses on `<= 5–10 A` OCP-protected SMPS rails.

### Rule 5 — 100% Self-Contained Offline & Mobile Delivery
- **Inline EVERY image as `data:image/webp;base64,...`** via `to_webp_data_uri(...)` (NEVER relative `src="assets/..."` paths, which break in mobile and sandboxed HTML artifact viewers!).
- Scope all custom CSS properties onto `.app` (`--vm-*`, zero `:root` overrides) and include zero external CDN scripts so the workbench works 100% offline at the bench.
- Save both:
  1. Permanent project file: `<project>/docs/<project>_wiring_allcad.html`
  2. Registered standalone HTML artifact via `write_file` (`ArtifactMetadata: { UserFacing: true, RequestFeedback: false }`), plus for quick mobile chat review emit a compact inline `<agent-embed>` preview (`env_core.review_widget`) of the key sheet + zoomed pinout.

### Rule 6 — Mandatory Two-Stage Verification Gate (`wiring_lint.py` = `0` Errors + Visual QA)
1. **Browser-Exact Automated Linter (`0` Errors Required):**
   ```powershell
   python -m cad_adapters.solidcraft.engine.wiring_lint path/to/project_wiring_allcad.html --sheets #s0
   ```
   Enforces `0` errors across all 10 defect classes (`TRUNK_OVERLAP`, `DOUBLE_CROSSING`, `FANOUT_THROUGH_BOOT`, `WIRE_OVERLAP`, `BOOT_OVERLAP`, `LABEL_OVERLAP`, `LABEL_ON_CAD`, `LABEL_OBSTRUCTS_TRUNK`, `LABEL_OBSTRUCTS_WIRE`, `UNCLICKABLE_PATH`). Structural elements (`class="subsys-box"`, `class="cad-sel"`, `class="title-block"`, `class="hw-symbol"`) are cleanly excluded from `UNCLICKABLE_PATH`.
2. **Headless Edge Visual QA (`read_file`):**
   Capture every sheet at `1440×900` (and `#zoompins` for dense headers) via headless Edge (`--headless=new --disable-gpu --window-size=1440,900`) and inspect **every PNG** with `read_file` to verify airy spacing, crisp pin landings, zero clipping, and zero leftover AI clutter.
