---
name: wiring-diagram-workbench
description: >-
  MANDATORY whenever creating, updating, or reviewing a system wiring diagram,
  electrical interconnection diagram, or harness build guide in any VeriMent
  hardware project. DEFAULT STANDARD whenever CAD exists: Bundled Pin-Mapped
  All-CAD (Hybrid Mode B) on a pure white schematic canvas (#ffffff) with
  VeriMent dark-orange chrome — combining SolidCraft CAD studio cutouts
  (gradient-stripped via wiring_cutout.py), sub-pixel direct metal-pin landing
  verified at 400% (#zoompins), 7 distinct muted wire-bundling styles (PET
  braid, PTFE flex jacket, 4-wire flat ribbon, twisted signal, shielded PVC,
  AC mains PVC, silicone heat-shrink trunk), compact inline terminal pin labels
  (class="conn-tag") & PCB connector callouts, clickable board-to-board stack
  mates, a human-readable build guide (zero internal jargon), and a mandatory
  0-error automated browser-exact getBBox() obstruction/overlap/clickability
  gate (wiring_lint.py) plus headless Edge visual QA. Falls back to Mode A
  (Formal Illustrated Block Workbench) only before CAD exists or when pure
  vector printing is explicitly requested.
---

# VeriMent Build-Ready Wiring Workbench Standard

Use this skill whenever designing, documenting, or updating system or subsystem electrical wiring diagrams for any VeriMent hardware project.

## Which Mode to Use?
- **DEFAULT — Bundled Pin-Mapped All-CAD (Hybrid Mode B):** Use whenever SolidCraft CAD (or exported hardware renders) exist. It combines the best of both worlds: instant physical board/connector recognition at `400%` pin-landing precision **plus** clean, readable, physically distinct muted wire looms, inline terminal pin labels, and interactive build schedules.
- **Fallback — Formal Illustrated Block Workbench (Mode A):** Use `VeriMent/templates/wiring_workbench.template.html` only for early architecture blockouts before CAD exists or when the user specifically requests an abstract pure-vector laser-print schematic.

---

## 1. Non-Negotiable Visual & Buildability Rules (Apply to ALL Workbenches)

Every VeriMent wiring workbench MUST satisfy all **7 rules** below:

### Rule 1 — Pure White Schematic Canvas + VeriMent Dark-Orange Chrome
- **Schematic Viewport:** Pure `#ffffff` background (with subtle `#f1f5f9` `20 px` engineering grid) so **true Black wires (`#18181b`)** and all physical insulation colors read crisply on screen AND print cleanly for the assembly bench.
- **Outer Workbench Chrome Only:** Compact top header bar in VeriMent neutral dark carbon (`#18181b`) with signal engineering orange accent (`#d95a11`), sharp `2 px` corners, `Segoe UI` + `Consolas` monospace.
- **Two-Pass Insulation Contrast:** Light or striped wire colors MUST render with outer casing strokes so they never wash out on white:
  - `WHT` (`#ffffff`): dark slate `#475569` outer stroke (`w + 1.6`).
  - `YLW` (`#facc15`): amber `#b45309` outer stroke (`w + 1.6`).
  - `PE` (Protective Earth): dark green `#14532d` outer stroke + `#16a34a` base + `#facc15` `6,6` dashed yellow stripes.

### Rule 2 — Right-Sized Sheet Layering, Full-Machine Overview & Pragmatic Fusing
- **Compact Systems (`<= 8` major devices):** Fit the **entire schematic on one spacious single sheet** (`~1680 × 900` viewBox) plus a searchable Master Harness & Power Schedule tab.
- **Large / Repeated Multi-Subsystem Machines (`> 10` devices or `×N` repeated modules):**
  - **Tab 0 (`0. Full Machine Overview`):** Spacious pan/zoomable white canvas (`~2380 × 1320` viewBox) wiring the entire machine end-to-end (with one full-detail module + replicated module nodes and an interactive `Full System | Phase-1 Pilot` toggle when staged commissioning applies, e.g., `#s0pilot`).
  - **Dedicated Bench Drill-Down Sheets (`Tabs 1..4`):** `1680 × 940` viewBox per domain (1: Primary Power/Mains/PE/E-Stop, 2: Regulated DC Distribution, 3: Host Compute/Comms/Sensors/Aux, 4: Repeated `×N` Module Detail with instance selector `Q1..Q4`).
  - **Final Tab:** Searchable, printable **Master Crimp & Cut Schedule** including a dedicated **`Wire Type & Bundling`** column (`Bundle ID`, `Qty`, `Wire Count & Swatches`, `AWG & Cut Length`, `Wire Type & Bundling`, `End A / End B Terminations`, `Protection & Bench Test`).
- **Pragmatic Fusing Policy (No Fuse Spam!):**
  - **DO fuse:** (1) **One** main fuse/breaker close to high-energy batteries (LiPo/Li-Ion/Lead-Acid), (2) a single mains AC inlet fuse/breaker (prefer a built-in fused IEC C14 switch inlet over adding redundant inline AC fuse holders!), and (3) a branch fuse *only* when tapping thin wire (`ampacity < upstream trip`) off a high-current (`>= 15–20 A`) bus. Keep independent non-resettable **crimp-only thermal cutoffs** on AC heated beds (over-current fuses cannot catch a shorted-ON SSR).
  - **DO NOT fuse:** Low/medium-current bench SMPS rails (`<= 5–10 A` with built-in hiccup OCP) where `16–18 AWG` branch wire already exceeds PSU short-circuit current, or outputs downstream of boards/hubs/bucks that already have onboard fuses/PTCs/OCP. Prefer stepping branch wire up 1 gauge (`16–18 AWG`) over adding extra inline fuse holders.

### Rule 3 — Zero Blank Box-Side Terminations + Inline Terminal Pin Labels & Connector Callouts
- **NEVER** draw a wire ending against a blank box edge or blank PCB margin without a visible physical terminal/connector.
- **PCB Connector Callouts (`connTag`):** Place clean micro-badges (`class="conn-tag"`) beside key multi-pin sockets (`USB-B`, `CAN`, `6P MICRO-FIT`, `48V`, `24V`, `HB`, `TH0`, `FAN0`, `FAN1`, `40P GPIO`, `40P STACK`) so the builder reads port names directly off the board silhouette.
- **Inline Terminal Pin Labels (`pinLbl` w/ `class="conn-tag"`):** Wherever open face space allows without clutter, place tight color-coded inline pin badges (`height = fontSize + 2.4 px`) directly aligned to each wired screw/stud/tab:
  - **PSU Barrier Strips:** `+48V` / `+24V`, `0V`, `FG`, `N`, `L` (and `T1:+48V`, `T4:0V`, `T7:FG`, `T8:N`, `T9:L` on close-up sheets).
  - **SSRs, PE Bars, Switches & Polarity Terminals:** `1:AC` / `2:AC` / `3:+` / `4:-` on SSRs, `S1:IEC..S5:TRAY` on PE star bars, `L / PE / N` on IEC inlets, `+` / `-` beside XT60 & screw power blocks, and `COM` / `NC` on microswitches / E-Stop blocks.
  - Always attach `class="conn-tag"` to `connTag` and `pinLbl` groups so `wiring_lint.py` allows them over their parent hardware face while STILL catching any label-on-label overlap!
- **Clickable Board-to-Board Stack Indicators (`boardStackLink`):** When two boards plug directly together (e.g., Raspberry Pi `40P GPIO` ↔ HAT `40P STACK`, `0 mm` direct mate), anchor a clickable dual-end connector graphic directly onto the real header bars on BOTH cutouts with a `40P STACK · NO WIRE` badge and a full GPIO pinout card in the inspector — NEVER draw an unclickable dashed line from a blank PCB edge!

### Rule 4 — 7 Muted Wire-Bundling Styles + Human-Readable 2-Line Bundle Tags
Combine real metal-pin fan-outs with distinct, **muted** (non-neon) physical loom textures so the builder sees *how* each cable is built at a glance:

| Bundling Style | Visual Treatment (Muted Palette) | Typical Hardware Use |
| :--- | :--- | :--- |
| **`PET Braided Loom`** | Dark slate braided weave (`#2c3847` / `#7d90a8` cross-hatch) + circular boot | Soft silicone multi-wire DC power runs (`16G` / `20G`) |
| **`PTFE Flex Jacket`** | Warm espresso-taupe smooth jacket (`#4a3a30` / `#9c7b60` tie marks) | Dynamic toolhead umbilicals (smooth tight-weave nylon / thin-wall silicone over PTFE, `<= Ø5.8 mm`) |
| **`4-Wire Flat Ribbon`** | Bonded steel-grey parallel grooves (`#546273`) + dark zip-ties + **flat rectangular cuff boots** | Bonded `22G` stepper motor cables (`X`, `Y`, `Z`, `E0`) |
| **`Twisted Signal Loom`** | Muted graphite-indigo diagonal twist stripes (`#334155` / `#8294ad`) | Twisted CAN bus, PWM control, endstops & E-Stop pairs |
| **`Shielded PVC Jacket`** | Cool medium-grey smooth round jacket (`#525c68` / `#c3cbd5` sheen) | Factory load cells, USB cables, fan & bed NTC leads |
| **`AC Mains PVC Loom`** | Dark forest-slate smooth bundle (`#2a3e38`) + cable-tie ticks | Cable-tied `110V`/`230V` AC hookup runs (`14G` / `16G`) |
| **`Silicone Heat-Shrink Trunk`** | Dark charcoal-bronze smooth trunk (`#3d2e27`) + regular HS bands | Heavy `48V`/`24V` `XT60` main DC trunks (`10G` / `12G`) |

- **2-Line Bundle Tags:** Every major bundle tag displays **Line 1:** `Count · Gauge · Cut Length` (e.g., `6W · 18/24G · 1.50m`) and **Line 2:** `Wire Material · Bundling Style` (e.g., `PTFE · Flex Jacket`) plus exact conductor color swatches — matching the **2-row bottom HUD legend** (`Wires` row + `Looms` row).
- **Conservation of Wires & Clean Boots:** Wire count and insulation colors entering a boot MUST match the exit fan-out and Inspector Pin-to-Pin table. Never route an adjacent bundle's fanout wires across another bundle's boot (`FANOUT_THROUGH_BOOT` = hard error!).

### Rule 5 — Datasheet-Verified Pinouts & Human-Readable Default Sidebar (Zero Internal Jargon!)
- Research real COTS datasheets before assigning a single pin number, barrier order, coil pairing, voltage switch, or MOSFET ampacity (never guess!).
- **Human-Readable Default Inspector Sidebar:** When no wire is selected, display plain-English builder guidance ONLY:
  1. **`BEFORE YOU POWER ON`** — 3–5 concrete bench safety checks (voltage jumpers, empty `+5V` endstop pins, `60 Ω` unpowered CAN check, crimp-only thermal cutoff, PSU `115V/230V` switch).
  2. **`WIRE MATERIAL & BUNDLING KEY`** — Visual mini-swatches for every muted bundling style used on the machine.
- **STRICTLY PROHIBITED in User-Facing HTML:** Never leak internal file names (`v76_wiring_lengths.json`, `.sc` scripts), CAD revision diff logs, agent workflow notes, or irrelevant shorthand (`FPV`) into the visible UI, titles, tags, or sidebar.

### Rule 6 — Interactive Workbench Features & Dual Deliverables
Every wiring HTML file MUST be self-contained (zero external CDN dependencies so it opens 100% offline at the bench!) and include:
1. Clickable bundles, single wires, and board-to-board stack links highlighting in signal orange (`#d95a11`) and populating the right-hand **Harness Inspector** (Cut Length, Wire Gauge, Wire Type/Material, Bundling/Loom, End A/B connectors, Protection, Bench Note, and color-swatched Pin-to-Pin table). **Zero unclickable wire/bundle paths!**
2. Pan (drag) & zoom (scroll + `+`/`−`/`Fit`), URL hash sheet/mode switching (`#s0`, `#s0pilot`, `#s1`..`#s5`, `#zoompins`), `Export SVG`, and clean `@media print` CSS.
3. Save **both**:
   - Permanent project copy: `<project>/docs/<project>_wiring_allcad.html` (or `_wiring_diagram.html` for Mode A).
   - Standalone user-facing HTML artifact in `<Artifact Directory Path>/` written directly via **`write_file` WITH `ArtifactMetadata: { UserFacing: true, RequestFeedback: false, Summary: "..." }`** (NEVER via shell `cp`/`Copy-Item`, which skips `ArtifactMetadata`! Scope custom CSS variables onto `.app` with `--vm-*` names instead of `:root` so they never clash with host tokens, and link the registered artifact first in chat; do not embed via `<agent-embed>`).

### Rule 7 — Mandatory TWO-STAGE Verification Gate (Automated `wiring_lint.py` = `0` Errors + Visual QA!)

NEVER ship a wiring diagram before passing **BOTH** automated browser-exact linting AND visual inspection:

#### Stage A — Automated Browser-Exact `getBBox()` Obstruction, Overlap & Clickability Linter (`0` Errors Required!)
Run VeriMent's reusable cross-platform linter against the generated HTML file:

```powershell
# Run from VeriMent venv (or any project with VeriMent installed)
python -m cad_adapters.solidcraft.engine.wiring_lint path/to/project_wiring_allcad.html
```

It injects a live SVG `getBBox()` probe inside headless Edge/Chromium on **every sheet** (`#s0`..`#s4`), densely samples every straight & curved (`Q`/`C`) trunk and wire path at `2 px` steps, and enforces **`0` errors across all 10 defect classes**:
1. `TRUNK_OVERLAP` — Two bundle trunks overlapping along a straight run or curved `Q`/`C` elbow.
2. `DOUBLE_CROSSING` — Two trunks crossing each other `>= 2` times (indicates inverted lane order).
3. `FANOUT_THROUGH_BOOT` — Fanout wires cutting through a different harness's circular or rectangular boot.
4. `WIRE_OVERLAP` — Parallel individual wires colliding along `>= 28 px` (excluding shared harness fanouts).
5. `BOOT_OVERLAP` — Two bundle boots colliding with each other.
6. `LABEL_OVERLAP` — Any two rendered text/badge boxes (`getBBox()`) overlapping (including `conn-tag` vs `conn-tag`!).
7. `LABEL_ON_CAD` — Non-`conn-tag` labels (notes, subtitles, bundle tags, jump pills) intruding onto a hardware cutout silhouette.
8. `LABEL_OBSTRUCTS_TRUNK` — Non-`conn-tag` labels sitting on top of an unrelated bundle trunk.
9. `LABEL_OBSTRUCTS_WIRE` — Non-`conn-tag` labels obstructing an individual wire/fanout path.
10. `UNCLICKABLE_PATH` — Any drawn wire/bundle/stack `<path>` lacking a clickable `.wire-g[data-id]` wrapper.

Fix **every** reported defect until `wiring_lint.py` exits with code **`0`** (`TOTAL OBSTRUCTION, OVERLAP & CLICKABILITY ERRORS: 0`).

#### Stage B — Headless Edge Visual QA + `400%` Pin-Landing Proofs (`read_file`)
Render **every sheet** (including Tab 0 Full-Machine Overview, Pilot mode `#s0pilot`, Schedule, AND `400%` `#zoompins` close-ups) via headless Edge and inspect **every PNG** with `read_file`:

```powershell
# Windows PowerShell 5.1 headless Edge QA loop
$edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$url  = 'file:///C:/path/to/project_wiring_allcad.html'
foreach ($t in @(@{h='#s0';o='qa_s0.png'}, @{h='#s0pilot';o='qa_pilot.png'}, @{h='#s1';o='qa_s1.png'}, @{h='#s2';o='qa_s2.png'}, @{h='#s3';o='qa_s3.png'}, @{h='#s4';o='qa_s4.png'}, @{h='#zoompins';o='qa_zoom.png'}, @{h='#s5';o='qa_sched.png'})) {
  Start-Process -FilePath $edge -ArgumentList @('--headless','--disable-gpu','--window-size=1920,1080','--virtual-time-budget=2500',"--screenshot=$scr\$($t.o)","$url$($t.h)") -Wait -NoNewWindow
}
```

Embed Tab 0, subsystem sheets, inline pin close-ups, and `#zoompins` proofs into the mandatory user-facing `.md` visual review walkthrough!

---

## 2. Default Standard — 7-Step Bundled Pin-Mapped All-CAD Protocol

1. **Reuse or Author Tier-0 SolidCraft COTS Reference CAD (`.sc`):**
   - Pull existing project CAD (boards, motors, manifolds, enclosures) and build lightweight Tier-0 reference `.sc` models (`cad/parts/00_<part>.sc`) for any missing COTS hardware (relays, power bricks, hubs) with true connector geometry (JST pin squares, green Phoenix wire-entry cavities, USB plugs, hose barbs).
2. **Render Transparent CAD Cutouts (`wiring_cutout.py` — `0.68.0+` `--transparent` + Gradient-Strip Fallback):**
   - Extract tightly cropped transparent PNGs using VeriMent's unified helper (or `python -m cad_adapters.solidcraft.engine.wiring_cutout cutout part.sc clean.png`), which uses SolidCraft `0.68.0+` native `snapshot --transparent` automatically when available (zero backdrop halos around white JST housings!) and falls back to `strip_studio_gradient` (`row-wise perimeter-median BFS floodfill`, NEVER corner-only keying) on older builds or pre-rendered PNGs:
     ```python
     from cad_adapters.solidcraft.engine.wiring_cutout import (
         render_transparent_cutout,
         strip_studio_gradient,
         detect_dark_pin_centroids,
         detect_2d_pin_grid,
         detect_bright_pin_centroids,
         render_pin_verification_grid,
         to_webp_data_uri,
     )
     w, h = render_transparent_cutout("board.sc", "clean_board.png", view="top", width=1600, height=1200)
     ```
   - When stripping pre-rendered studio PNGs manually, `strip_studio_gradient` keeps interior white JST housings, white relay bodies, and clear glass 100% opaque.
3. **NEVER Eyeball Multi-Pin Sockets — Run Sub-Pixel Pin Detection!**
   - Measure exact normalized `(u, v)` centroids of every physical metal pin square, multi-row grid, or barrier screw using:
     - `detect_dark_pin_centroids(...)` (CLI `pins`) for 1D single-row JST/XH/Phoenix/WAGO cavities,
     - `detect_2d_pin_grid(..., nx=2, ny=3)` (CLI `grid`) for dual-row locking connectors (`2×3` Molex Mini-Fit Jr., `2×2`/`3×2` Micro-Fit 3.0, `2×N` headers), and
     - `detect_bright_pin_centroids(...)` (CLI `bright`) for bright chrome screws/studs on dark barrier blocks (Mean Well LRS PSUs, PE M5 star bars, IEC C14 rear spades).
   - Generate a red-crosshair proof via `render_pin_verification_grid(...)` and inspect `verify_pins.png` via `read_file` BEFORE writing SVG coordinates.
4. **Straight Pin Exits into Muted Loom Boots, Dual-Row Separation & Monotonic Planar Bus Routing:**
   - Drop each individual wire **straight out of its exact metal pin square** (`pinDot` `r = 2.0–2.8 px`, orthogonal stub `10–18 px`) before fanning gracefully into its muted bundle boot (`PET`, `PTFE`, `Ribbon`, `Twisted`, `Shielded`, `AC`, or `Silicone HS`).
   - For **dual-row `2×3` / `2×2` / `3×2` locking headers**, offset the back-row / left-column pins by `5.5–6.5 px` orthogonally right as they exit the cavity so **zero wires stack over front-row pins even at 400% zoom**.
   - **Monotonic Zero-Crossing Planar Bus Routing:** Strictly preserve spatial order on parallel looms (`Q1..Q4`, `M1..M5`, dual DC trunks) so bundles never cross twice (`DOUBLE_CROSSING = 0`):
     - **Rising → turning right:** leftmost pin/connector takes the topmost horizontal lane; rightmost takes the bottommost.
     - **Exiting right → turning up/down:** going **UP**, topmost connector turns **leftmost** (`xExit_k > xExit_{k-1} + bundleWidth`); going **DOWN**, bottommost turns **leftmost**.
   - Exit fluidic/pneumatic hoses straight along their physical barb or grommet axis (zero body pass-through).
   - Add crisp inline terminal pin badges (`pinLbl` w/ `class="conn-tag"`) on open chassis/terminal faces and `connTag` callouts on PCB sockets.
5. **Embed Offline WebP Cutouts (Cached for Fast Iteration) + Human-Readable Guide:**
   - Package every transparent cutout via `to_webp_data_uri(png, target_width=360..720, quality=88..90)` (keep hero multi-pin boards at `720 px` so 400% zoom stays crisp; cache encoded WebP URIs to `webp_cache.json` so layout passes rebuild in `< 1 s`) so the complete interactive HTML workbench stays compact (`~200–500 KB`) and opens 100% offline.
   - Include a 2-row bottom HUD legend (`Wires` + `Looms`), human-readable `Before You Power On` + `Wire Material & Bundling Key` default sidebar, and clickable `boardStackLink` mates for stacked boards.
6. **Run Mandatory `wiring_lint.py` Gate (`0` Errors Across All Sheets):**
   - Execute `python -m cad_adapters.solidcraft.engine.wiring_lint <file.html>` and fix every reported overlap, double crossing, fanout-through-boot hit, label-on-wire/CAD obstruction, and unclickable path until **total errors = `0`**.
7. **Run Headless Edge Visual QA (`1920×1080` + `400%` `#zoompins`) & Deliver Walkthrough:**
   - Inspect every rendered sheet, pilot toggle, inline pin close-up, and `400%` pin zoom via `read_file`.
   - Sync byte-for-byte between `<project>/docs/` and the `write_file`-registered HTML artifact (`ArtifactMetadata: UserFacing=true`), and embed visual proofs in the `.md` walkthrough artifact.

---

## 3. Fallback Style — Formal Illustrated Block Workbench (Mode A)

Use Mode A **only** when CAD models do not yet exist or when the user explicitly requests a pure-vector abstract schematic for laser printing:
- Clone `VeriMent/templates/wiring_workbench.template.html` (ships `WCOL`, `roundedPath`, `bezierFan`, `smoothBundle`, `drawSpade`, `drawLug`, `drawJst`, `drawPhoenix`, `drawWago`, `drawBarrierStrip`, interactive Inspector, Schedule, SVG export, and print CSS).
- Still enforce **ALL 7 Rules** in Section 1 (white canvas, pragmatic fusing, zero blank box-side terminations, human-readable sidebar, `wiring_lint.py` = `0` errors, and headless Edge visual QA via `read_file`).
