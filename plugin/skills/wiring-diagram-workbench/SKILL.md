---
name: wiring-diagram-workbench
description: >-
  MANDATORY whenever creating, updating, or reviewing a system wiring diagram,
  electrical interconnection diagram, or harness build guide in any VeriMent
  hardware project. Enforces the VeriMent Build-Ready Wiring Workbench standard:
  pure white schematic canvas (#ffffff) with VeriMent dark-orange outer chrome
  so true black wires and physical insulation colors display and print cleanly;
  multi-sheet layered hierarchy (zero cramming, single module sheet with instance
  delta toggle for repeated subsystems); visible drawn physical connectors
  (spades, M4/M5 lugs, WAGO 221, barrier strips, flush Phoenix screw clamps,
  polarized JST-XH/PH/VH, Molex Micro-Fit, Dupont, USB-C) with color-coded pin
  flags and crimp/solder callouts on EVERY wire end (never blank box sides);
  smooth rounded orthogonal routing + compact cubic Bezier color fan-in/fan-out
  into sleeved bundles; click-to-inspect Pin-to-Pin Crimp Tables; searchable
  Master Crimp & Cut Schedule; and mandatory headless-browser visual QA across
  every sheet before delivery.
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

### Rule 2 — Multi-Sheet Layered Hierarchy (Never Cram or Copy-Paste Repeated Subsystems!)
Split any multi-subsystem machine cleanly across spacious sheets (`~1620 × 940` viewBox each):
- **Sheet 1:** Primary Power Input (Mains AC / Traction Battery), Protective Earth / Common Ground Star, E-Stop / Safety Chain, High-Power Loads (SSR/Bed/ESC Bus).
- **Sheet 2:** Regulated DC Power Distribution, Fuse / Breaker Blocks (every blade individually drawn), Star Ground Stud Bar, Buck/LDO Logic Supplies.
- **Sheet 3:** Host Compute, Sensors, Analog Front-Ends (ADC/Load Cells/IMU), Comms Buses (USB/CAN/SPI/I2C), Shared Aux Subsystems (`×2` identical sets noted cleanly).
- **Sheet 4 (Repeated Module Sheet — `×N` Copies):** Draw **one** spacious, full-detail corner/node/pod sheet with an interactive **Instance Delta Toggle** (`Q1 | Q2 | Q3 | Q4` or `Pod 1..N`) that dynamically updates only the per-instance auxiliary connections and bench notes.
- **Final Sheet:** Searchable, printable **Master Crimp & Cut Schedule** summarizing every harness (`Bundle ID`, `Qty`, `Wire Count & Swatches`, `AWG & Cut Length`, `End A Termination & Pins`, `End B Termination & Pins`, `Protection & Bench Test`) plus top-level rail power-budget cards.
- **Cross-Sheet Continuity:** Use explicit `REF: <SUBSYSTEM> (SHEET X)` connector cards with clickable drill-down pills (`S2 →`, `S4 Q1 →`) so the builder can trace every wire seamlessly across sheets.

### Rule 3 — Zero Blank Box-Side Terminations (FPV / Connector-Pinout Style)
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
   - Standalone user-facing HTML artifact (when in an interactive session — do not embed via `<agent-embed>`, link cleanly).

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
