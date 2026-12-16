---
name: wiring-diagram-workbench
description: >-
  MANDATORY whenever creating, updating, or reviewing a system wiring diagram,
  electrical interconnection diagram, or harness build guide in any VeriMent
  hardware project. Supports two build-ready styles on a pure white schematic
  canvas (#ffffff) with VeriMent dark-orange outer chrome: (Mode A) Illustrated
  Block Workbench with multi-sheet layering, drawn physical connectors, Bezier
  sleeved bundles, and Master Crimp & Cut Schedule; and (Mode B — PREFERRED
  whenever CAD is available) Pin-Mapped All-CAD Real-Hardware Visual Style
  using actual SolidCraft CAD studio cutouts (gradient-stripped via
  wiring_cutout.py) and automated sub-pixel direct pin-to-pin landing onto
  individual metal socket pins, screw cavities, and fluidic barbs, with
  mandatory headless visual QA including 400% zoomed pin verification before
  delivery.
---

# VeriMent Build-Ready Wiring Workbench Standard

Use this skill whenever designing, documenting, or updating system or subsystem electrical wiring diagrams for any VeriMent hardware project.

**Starter Template (Clone & Populate!):**
`VeriMent/templates/wiring_workbench.template.html` ships the complete production CSS, realistic wire-insulation palette (`WCOL`), smooth routing engine (`roundedPath`, `bezierFan`, `wireStroke`, `smoothBundle`, `smoothSingle`), drawn physical connector primitives (`pinFlag`, `termTag`, `drawSpade`, `drawLug`, `drawJst`, `drawPhoenix`, `drawWago`, `drawBarrierStrip`), interactive Pin-to-Pin Crimp Inspector, searchable Master Crimp & Cut Schedule, SVG export, and print CSS.

---

## 1. Non-Negotiable Visual & Buildability Rules

Every VeriMent wiring workbench MUST satisfy all **7 rules** below:

### Rule 1 — Pure White Schematic Canvas + VeriMent Dark-Orange Chrome
- **Schematic Viewport:** Pure `#ffffff` background (with subtle `#f1f5f9` `20 px` engineering grid) so **true Black wires (`#18181b`)** and all physical wire insulation colors read crisply on screen AND print cleanly for the assembly bench.
- **Outer Workbench Chrome Only:** Compact top header bar in VeriMent neutral dark carbon (`#18181b`) with signal engineering orange accent (`#d95a11`), sharp `2 px` corners, `Segoe UI` + `Consolas` monospace.
- **Two-Pass Insulation Contrast:** Light or striped wire colors MUST render with outer casing strokes so they never wash out on white:
  - `WHT` (`#ffffff`): dark slate `#475569` outer stroke (`w + 1.6`).
  - `YLW` (`#facc15`): amber `#b45309` outer stroke (`w + 1.6`).
  - `PE` (Protective Earth): dark green `#14532d` outer stroke + `#16a34a` base + `#facc15` `6,6` dashed yellow stripes.

### Rule 2 — Right-Sized Sheet Layering + Recognizable Hardware Graphics (Never Cram or Over-Split!)
- **Compact Systems (`<= 8` major devices):** Fit the **entire schematic on one spacious single sheet** (`~1680 × 900` viewBox) plus a second tab for the searchable Master Harness & Power Schedule — do NOT artificially split small systems across 3–4 tabs!
- **Graphical Hardware Blocks:** Draw recognizable vector hardware illustrations beside or inside each block (silhouette, PCB layout, lenses, connectors, rollers, LEDs, diode bands) so a human builder instantly recognizes what physical part to look for on the bench.
- **Large / Repeated Multi-Subsystem Machines:** Split cleanly across spacious sheets (`~1620 × 940` viewBox each):
  - **Sheet 1:** Primary Power Input (Mains AC / Traction Battery), Protective Earth / Common Ground Star, E-Stop / Safety Chain, High-Power Loads.
  - **Sheet 2:** Regulated DC Power Distribution, Star Ground Stud Bar, Buck/LDO Logic Supplies (and Fuse / Breaker Blocks **ONLY** where justified by fault energy — see Pragmatic Fusing below!).
  - **Sheet 3:** Host Compute, Sensors, Analog Front-Ends (ADC/Load Cells/IMU), Comms Buses (USB/CAN/SPI/I2C), Shared Aux Subsystems (`×2` identical sets noted cleanly).
  - **Sheet 4 (Repeated Module Sheet — `×N` Copies):** Draw **one** spacious, full-detail corner/node/pod sheet with an interactive **Instance Delta Toggle** (`Q1 | Q2 | Q3 | Q4` or `Pod 1..N`) that dynamically updates only the per-instance auxiliary connections and bench notes.
- **Final Sheet:** Searchable, printable **Master Crimp & Cut Schedule** summarizing every harness (`Bundle ID`, `Qty`, `Wire Count & Swatches`, `AWG & Cut Length`, `End A Termination & Pins`, `End B Termination & Pins`, `Protection & Bench Test`) plus top-level rail power-budget cards.
- **Cross-Sheet Continuity (Multi-Sheet Only):** Use explicit `REF: <SUBSYSTEM> (SHEET X)` connector cards with clickable drill-down pills (`S2 →`, `S4 Q1 →`) so the builder can trace every wire seamlessly across sheets.

### Pragmatic Fusing Policy (No Fuse Spam!)
Do **NOT** add decorative inline fuses or per-branch ATO fuse blocks just because the starter template shows one — excessive inline fuses make real harnesses painful to build and debug!
- **DO fuse:** (1) **One** main fuse/breaker close to high-energy batteries (LiPo/Li-Ion/Lead-Acid), (2) a single mains AC inlet fuse/breaker, and (3) a branch fuse *only* when tapping thin wire (`ampacity < upstream trip`) off a high-current (`>= 15–20 A`) bus.
- **DO NOT fuse:** Low/medium-current bench SMPS rails (`<= 5–10 A` with built-in hiccup OCP) where `16–18 AWG` branch wire already exceeds the PSU's short-circuit current, or outputs downstream of boards/hubs/bucks that already have onboard fuses/PTCs/OCP. Prefer stepping branch wire up 1 gauge (`16–18 AWG`) over adding extra inline fuse holders.

### Rule 3 — Zero Blank Box-Side Terminations (Direct Connector-Pinout Style)
- **NEVER** draw a wire ending against the blank border of a rectangle.
- **EVERY** wire end MUST terminate at a **drawn physical connector** (or labeled reference connector) with **pin labels** AND an explicit **termination/crimp method callout**:
  - `6.3mm INSULATED SPADES` (IEC inlets, ATO fuse outputs, E-Stop switches)
  - `M4 / M5 FORK OR RING LUGS` (PSU barrier strips, fuse bus studs, PE/0V star bars, SSRs)
  - `WAGO 221 LEVER BLOCKS` (mains AC or branch splices — never electrical tape!)
  - `GREEN / BLUE / BLACK PHOENIX SCREW CLAMPS` + `BOOTLACE FERRULES` (explicitly prohibit solder-tinned stranded wire in screw terminals!)
  - `JST-XH / JST-PH / JST-VH / JST-GH` (cream/ivory polarized plug housings showing pin cavities)
  - `MOLEX MICRO-FIT / XT60 / XT30 / ANDERSON` (service-break quick disconnects)
  - `2.54mm KEYED DUPONT` (SBC GPIO / SPI / I2C headers)
  - `USB-C / USB-A / RJ45 / CAN` (data & host interfaces, noting right-angle clearance where required)
  - `SOLDER + 2:1 HEATSHRINK` or `HIGH-TEMP METAL CRIMP BARRELS (NO SOLDER!)` (microswitches, load-cell summing splices, thermal cutoffs)

### Rule 4 — Smooth Orthogonal Gutters + Compact Bezier Sleeved Bundles
- **Bundle Multi-Wire Harnesses:** You do NOT need to run 8 separate full-sheet lines when wires share a loom — fan colored individual wires smoothly into a dark braided sleeve (`[NW · AWG · Spec]` badge with color swatches) and fan them back out to their exact destination connector pins on the other side.
- **Zero Jagged Diagonals & Zero Crisscrossing Braided Grids:**
  - Route long runs through dedicated vertical/horizontal orthogonal gutters with `roundedPath(pts, 12..14)`.
  - Keep `bezierFan(...)` curves short and graceful (`pull <= 46 px`) directly adjacent to connector pins and sleeve boots — NEVER stretch one `bezierFan` diagonally `300 px` across the canvas!
  - **Conservation of Wires:** The exact wire count and color set entering a sleeve boot MUST match the count and colors exiting the opposite boot and listed in the Pin-to-Pin Crimp Table.

### Rule 5 — Datasheet-Verified Pinouts & Honest Open-BOM Callouts
- Research real COTS datasheets before assigning a single pin number, barrier order, coil pairing, voltage switch, or MOSFET ampacity (never guess!).
- Call out common real-world assembly traps directly on the sheet (e.g., PSU `115V/230V` switch check, stepper `JST-PH 6P` crossed middle coil pair vs `JST-XH 4P`, `3.3V`-strict GPIO pins, `0–5V` PWM vs `24V` MOSFET ports, `NO SOLDER` on thermal cutoffs, bootlace ferrules vs tinned wire, DMM continuity/isolation pre-power checks).
- If an exact COTS board SKU is not yet frozen, mark it visibly in the topbar (`BOM OPEN: ...`) and bench checklist instead of fabricating fake pin silkscreen names.

### Rule 6 — Interactive Workbench Features & Dual Deliverables
Every wiring HTML file MUST be self-contained (zero external CDN dependencies so it opens offline at the bench!) and include:
1. Clickable sleeves and single wires highlighting in orange (`#d95a11`) and populating the right-hand **Crimp & Pinout Inspector** (End A/B terminations, AWG, cut length, fuse/protection, bench check, and color-swatched Pin-to-Pin table).
2. Pan (drag) & zoom (scroll + `+`/`−`/`Fit`), URL hash sheet switching (`#s1`, `#s2`, ...), `Export SVG`, and `@media print` clean sheet printing.
3. Save **both**:
   - Permanent project copy: `<project>/docs/<project>_wiring_diagram.html`
   - Standalone user-facing HTML artifact in `<Artifact Directory Path>/` written directly via **`write_file` WITH `ArtifactMetadata: { UserFacing: true, RequestFeedback: false, Summary: "..." }`** (NEVER via shell `cp`/`Copy-Item`, which skips `ArtifactMetadata` and causes links to open as raw HTML text in the editor! Scope custom CSS variables onto `.app` with `--vm-*` names instead of `:root` so they never clash with injected host tokens, and link the registered artifact first in chat; do not embed via `<agent-embed>`).

### Rule 7 — Mandatory Headless Visual QA Gate (NEVER Ship Uninspected!)
Before handing any wiring diagram to the user, render **every sheet** to PNG via headless Edge/Chromium and inspect **every single PNG** with `read_file`:

```powershell
# Windows PowerShell 5.1 headless Edge QA loop
$edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$url  = 'file:///C:/path/to/wiring_diagram.html'
foreach ($t in @(@{h='';o='qa_s1.png'}, @{h='#dc';o='qa_s2.png'}, @{h='#host';o='qa_s3.png'}, @{h='#quad';o='qa_s4.png'}, @{h='#sched';o='qa_s5.png'})) {
  Start-Process -FilePath $edge -ArgumentList @('--headless','--disable-gpu','--window-size=1780,1020','--virtual-time-budget=2000',"--screenshot=$scr\$($t.o)","$url$($t.h)") -Wait -NoNewWindow
}
```

**Visual Audit Checklist (Fix & Re-Render Until 100% Clean):**
- [ ] Zero overlapping text, bundle tags, pin flags, or connector lugs.
- [ ] Zero wires terminating on blank box edges without a visible physical connector.
- [ ] Zero long diagonal wire slashes or wires cutting across unrelated boxes/cards.
- [ ] Wire counts & insulation colors entering every sleeve boot match both the exit fan-out and the Inspector Pin-to-Pin table.
- [ ] Schedule tab renders cleanly with working search filter and complete harness count.

---

## 2. Mode B — Pin-Mapped All-CAD Real-Hardware Visual Style

**When to Choose Mode B (Often the Best Route!):**
Whenever real SolidCraft CAD models exist (microscopes, benchtop instruments, robotics pods, fluidic rigs, 3D printers, desktop CNCs), a **Pin-Mapped All-CAD Visual Wiring Guide** lets a human builder recognize every real PCB, servo, relay, SMPS brick, and fluidic barb in `< 1 second` without translating abstract boxes! For large multi-subsystem machines, include a **Tab 0 Full-Machine Overview** showing the entire machine wired together on one zoomable white canvas, paired with dedicated close-up subsystem sheets and a searchable Master Schedule.

### Mandatory 7-Step Pin-Mapped All-CAD Protocol

1. **Reuse or Author Tier-0 SolidCraft COTS Reference CAD (`.sc`):**
   - Pull existing project CAD (boards, motors, manifolds, enclosures) and build lightweight Tier-0 reference `.sc` models (`cad/parts/00_<part>.sc`) for any missing COTS hardware (relays, power bricks, hubs) with true connector geometry (JST pin squares, green Phoenix wire-entry cavities, USB plugs, hose barbs). These double as mechanical fit-check references in CAD assemblies!
2. **Render Studio Views & Strip Vertical Backdrop Gradient (`wiring_cutout.py`):**
   - Render top/iso views via `SC.snapshot_cad(...)` (unhiding relevant translucent reference bodies like glass jars or covers if helpful).
   - **NEVER** use corner-only color keying — SolidCraft renders have a **vertical linear gray-white-gray studio gradient**. Always strip backgrounds using VeriMent's reusable helper:
     ```python
     from cad_adapters.solidcraft.engine.wiring_cutout import (
         strip_studio_gradient,
         detect_dark_pin_centroids,
         detect_2d_pin_grid,
         detect_bright_pin_centroids,
         render_pin_verification_grid,
         to_webp_data_uri,
     )
     w, h = strip_studio_gradient("raw_board.png", "clean_board.png", tol=16.0, rotate_ccw=0)
     ```
   - `strip_studio_gradient` uses a **row-wise perimeter-median BFS floodfill** so exterior studio gradients vanish completely while interior white JST housings, white relay bodies, and clear glass stay 100% opaque.
3. **NEVER Eyeball Multi-Pin Sockets — Run Sub-Pixel Pin Detection!**
   - Measure exact normalized `(u, v)` centroids of every physical metal pin square, multi-row grid, or barrier screw using:
     - `detect_dark_pin_centroids(...)` (CLI `pins`) for 1D single-row JST/XH/Phoenix/WAGO cavities,
     - `detect_2d_pin_grid(..., nx=2, ny=3)` (CLI `grid`) for dual-row locking connectors (`2×3` Molex Mini-Fit Jr., `2×2`/`3×2` Micro-Fit 3.0, `2×N` headers), and
     - `detect_bright_pin_centroids(...)` (CLI `bright`) for bright chrome screws/studs on dark barrier blocks (Mean Well LRS PSUs, PE M5 star bars, IEC C14 rear spades).
   - Generate a red-crosshair proof via `render_pin_verification_grid(...)` and visually inspect `verify_pins.png` via `read_file` BEFORE writing SVG coordinates. Every crosshair must sit dead-center on its physical metal pin, screw cavity, hose barb tip, or lid grommet bore!
4. **Direct Pin-to-Pin Landing, Dual-Row Separation & Monotonic Planar Bus Routing (Zero Artificial Crossings!):**
   - For single-row horizontal headers (e.g., 3-pin JST-EH or 4-pin JST-XH), drop each individual wire **vertically straight into its own physical pin square** with a crisp `pinDot` contact marker (`r = 2.2–3.0 px`).
   - For **dual-row `2×3` / `2×2` / `3×2` locking headers** (Molex Mini-Fit Jr., Micro-Fit 3.0), offset the back-row / left-column pins by `5.5–6.5 px` orthogonally right as they exit the cavity so **zero wires ever stack over front-row pins even at 400% zoom**.
   - **Monotonic Zero-Crossing Planar Bus Routing:** Whenever routing parallel multi-wire looms or arrayed headers (`Q1..Q4`, `CH1..CH4`), strictly preserve spatial order so bundles never invert through each other:
     - **Rising → turning right:** leftmost header/pin takes the topmost horizontal lane; rightmost takes the bottommost. Map physical left-to-right stem order 1:1 to top-to-bottom horizontal tracks (`0` crossings!).
     - **Exiting right → turning up/down:** going **UP**, the topmost connector/pin turns **leftmost** (closest to the board) and lower connectors step further right past the upper bundle's risers (`xExit_k > xExit_{k-1} + bundleWidth`); going **DOWN**, the bottommost pin turns **leftmost** (`0` internal or inter-bundle crossings!).
   - For vertical hose barbs / lid grommets / top-entry Phoenix blocks, exit/enter along the physical axis of the barb or bore (never plunge a fluidic/pneumatic hose straight through a solid body!).
   - Place callout pills in open white space beside the wires (using a short dashed leader if needed) and add a crisp white SVG text halo (`stroke="#ffffff" stroke-width="3.5" paint-order="stroke"`) on overview labels so dense layouts stay 100% legible.
5. **Unified Full-Machine Overview (`Tab 0`) for Large Multi-Subsystem Machines:**
   - When a machine exceeds ~10–12 hardware items or has repeated subsystems (`×N` quadrants/pods), provide **Tab 0 (`0. Full Machine Overview`)** on a spacious pan/zoomable white canvas (`~2380 × 1320` viewBox) wiring the entire machine continuously end-to-end (with one full-detail module + live replicated module nodes and an interactive `Full System | Phase-1 Pilot` toggle), paired with dedicated zoomed-in bench sheets (`Tabs 1..4`) and the searchable Master Schedule (`Tab 5`).
6. **Embed Offline WebP Cutouts (Cached for Fast QA Loops) + Register Live HTML Artifact:**
   - Package every transparent cutout via `to_webp_data_uri(png, target_width=360..720, quality=88..90)` (keep hero multi-pin boards at `720 px` so 400% zoom stays crisp; cache encoded WebP URIs to `webp_cache.json` so layout polish passes regenerate in `< 1 s`) so the entire interactive HTML workbench stays compact (`~200–450 KB`) and opens 100% offline.
   - Save as `<project>/docs/<project>_wiring_allcad.html` and register a user-facing HTML artifact in `<Artifact Directory Path>` via native `write_file` WITH `ArtifactMetadata: { UserFacing: true, RequestFeedback: false, Summary: "..." }` (scoping custom CSS tokens onto `.app` as `--vm-*`, never `:root`).
7. **Mandatory Headless Edge QA + 400% Zoomed Pin-Landing Proofs (`#zoompins`):**
   - Add `#zoompins` (plus board-specific zoom hashes like `#zoomth` / `#zoomhat` on multi-board builds) zooming `~400%` onto the densest multi-pin connector clusters.
   - Capture EVERY sheet (including Tab 0 Full-Machine Overview & pilot toggles) AND all 400% pin zooms via headless Edge, inspect **every PNG with `read_file`**, and verify:
     - [ ] Every wire lands dead-center on its exact metal pin square / terminal slot at 400% zoom with zero wire-on-wire stacking on dual-row connectors.
     - [ ] Parallel multi-wire buses preserve monotonic spatial order (zero artificial bus inversions or crossing knots between adjacent connectors/looms).
     - [ ] Every fluidic/pneumatic tube exits/enters straight along its barb or grommet axis with zero body pass-through.
     - [ ] Zero callout pills, titles, or leader lines obscure wires, pins, or CAD silhouettes.
     - [ ] Zero decorative fuse spam (follow Pragmatic Fusing Policy).
     - [ ] Embed Tab 0 Overview, close-up sheets, AND the `#zoompins` close-up proofs in the user-facing walkthrough `.md` artifact!
