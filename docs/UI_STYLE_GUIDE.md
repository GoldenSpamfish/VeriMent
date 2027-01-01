# Veriment UI & Visual Design Standard

> **Core Ethos:** *"Do what's needed with the least."* Every visual element, readout, and sentence must earn its pixels. Treat every tool, manual, plot, and schematic like real desktop/bench hardware engineering software—never like an AI-generated web SaaS dashboard.

---

## Official Logo & Brand Palette

<img src="assets/veriment_logo.svg" alt="Veriment Logo" width="72" />

- **Canonical Assets:** [`docs/assets/veriment_logo.svg`](assets/veriment_logo.svg) (primary icon & favicon) and [`docs/assets/brands/veriment.svg`](assets/brands/veriment.svg) (bundled brand catalog copy).
- **Color Palette:**
  - **Hero Veriment Orange V:** `#d95a11` / `#f97316` (highlight `#ffb26b`, deep shade `#8f2f06`)
  - **Mechanical Brushed Steel:** `#e2e8f0` → `#94a3b8` → `#475569`
  - **Open PCB Cyan:** `#0ea5e9`
  - **Simulation FEA Spectrum:** `#4338ca` → `#2563eb` → `#06b6d4` → `#10b981` → `#eab308` → `#f97316` → `#ef4444`
  - **Approved Surfaces:** `#ffffff` (Light canvas) and `#0b0e14` (Dark Obsidian)
- **Usage Rules:** Built with truly transparent SVG `<mask>` knockouts (`vm-logo-*`) so it renders directly on both light and dark surfaces without opaque background boxes. Scales cleanly down to `16px` favicons and pairs at `24–44px` height beside bold sans-serif `Veriment` wordmarks.

---

## 1. Universal Anti-AI-Slop Rules (Apply Everywhere)

1. **No static colored status dots (`● Pass`, `● Armed`, `● COM4`):** Communicate state through clean grouping (`Blocked`, `Warnings`, `Passed`), muted semantic text color on the numeric value only, or a native active selection highlight (`#2A3441`).
2. **No floating dark rounded SaaS card grids on tools/dashboards:** Desktop engineering apps use full-bleed edge-to-edge docked split panes with `1px` splitters and `0px` panel corners.
3. **No rainbow pill/badge soup:** Never stack rows of colored chips (`Q:91 | ★ Featured | RARE | 40x` or green/amber/blue button walls).
4. **No unsolicited spec dumps or decorative metadata:** Headers say the project name (`Squid`, `Quadrinator`, `MicroBuoy`), not 100-word descriptions or `REV 9.6 | DEPTH 40m | BUS 12S`. Never print unrequested solver parameters (`Cd 0.364`, overall dimensions) as viewport captions.
5. **No monospace sprayed on UI prose, headings, or labels:** Use crisp system humanist sans-serif (`"Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif`) with `font-variant-numeric: tabular-nums`. Reserve monospace strictly for literal terminal commands, file paths, or part numbers.
6. **No micro-instructions or `//` kickers:** Never write `"Click any item to inspect"`, `"Scroll to zoom"`, keybind cheat sheets, or uppercase `// 01` eyebrow headers. Use plain sentence-case labels (`Thrusters`, `Stage`, `Harness tree`).

---

## 2. Surface-by-Surface Standard

### A. Tools, Dashboards, Simulators & Verification Workspaces (Dark Mode Default)
Modeled on **SolidCraft**, **MATLAB R2025a Dark**, **PlotJuggler**, and **HyDraw CAD 2026**:
- **Full-bleed docked splitters (`100vw × 100vh`, `0px` panel corners):**
  - Top bar (`36px`): `#232323`, `1px solid #2F2F2F` bottom border.
  - Docked side panes (`225px–330px`): `#1E1E1E`, `1px solid #2F2F2F` splitters.
  - Main viewport: `#141414` (seamless with MATLAB-dark plots and CAD renders—no visible rectangular image borders).
  - Selected row / active toggle: `#2A3441` with `#3B82F6` `2px` accent bar.
  - Bottom status strip (`28px–32px`): `#1E1E1E`, plain muted text only.
  - Text palette: `#E6E6E6` primary, `#B8B8B8` secondary, `#848484` muted; `#E06C65` fail and `#D4A14A` warn reserved strictly for genuine blockers/anomalies.
- **Geographic Maps — Real Satellite Imagery Mandatory:**
  - Whenever a dashboard, GCS, or field viewer displays a map (buoys, drones, rovers), default to **real aerial/satellite orthophoto imagery** (e.g., Esri World Imagery tiles or local cached imagery) with a subtle `16–22%` dark scrim, under-cased crisp mission/drift vectors, haloed coordinate labels, scale bar, and north arrow. Never use generic fake dark contour blobs.

### B. Wire Harness & Fluid / P&ID Schematics (HyDraw CAD 3-Pane Standard)
Modeled on **HyDraw CAD 2026**, **EPLAN**, and **Altium Harness**:
- **Shell:** Same calm `#1E1E1E` / `#232323` docked desktop chrome as tools (`36px` top bar, `225px` left `HARNESS TREE` + compact `WIRE KEY`, `285px` right `PROPERTIES` inspector, `28px` status strip)—**no bright orange outer header bar, no cartoon chrome.**
- **Center Canvas:** Airy, uncluttered pure `#FFFFFF` drafting sheet with faint `20px` dot grid, crisp dashed subsystem enclosure frames (`#CBD5E1`), real SolidCraft CAD cutouts (never stamp loud colored banner boxes on top of PCBs), pure `90°` orthogonal routing, disciplined 4-color muted wire key (`#B91C1C` Power/Heater, `#2563EB` Signal/Stepper/CAN, `#334155` Ground/Return, `#64748B` dashed Sense/Switch), sleek solid conduit trunks (zero noisy black/white zebra striping), `#3B82F6` CAD selection frame on the active harness, and one clean bottom-right hairline title block.
- **High-Effort Depth in `PROPERTIES` (Right Pane):** Put zoomed vector connector mating-face pinouts (e.g., Molex Micro-Fit 6P, JST-XH empty-pin warnings), cut/crimp specifications, a real 3D CAD physical routing reference photo, and 3 one-line pre-power checks inside the docked right inspector so the schematic stays spacious while still giving builders complete pin-exact instructions.
- **Offline & Mobile Rule:** Inline all CAD cutouts and routing thumbnails as `data:image/webp;base64,...` data URIs. Zero relative paths or external CDNs.
- **Automated Gate:** Must pass `python -m cad_adapters.solidcraft.engine.wiring_lint <file.html>` with **`0` errors** plus headless Edge visual QA.

### C. Build Guides & Assembly Manuals (Light Mode, B-Rep Unshaded-with-Edges)
Modeled on **Voron V0.2r1 Assembly Manual** + **Flipper Zero / Altium Docs**:
- **B-Rep Geometry First (`cad_adapters.solidcraft.engine.manual_renderer`):** Do not post-process shaded meshes when native B-Rep (`.sc` / `.step`) is available. Render crisp vector/high-DPI **`visual_style="unlit_visible"`** views directly from SolidCraft (`0.68.0+`) with flat matte fills and exact mathematical black B-Rep edges:
  - Assembled base parts: `#F0F2F5` (metal parts `#E3E7ED`).
  - Active step parts: Voron steel-blue `#7BA5DC` (primary) and `#5582C0` (secondary).
  - **Screws & Fasteners:** Explode clearly along their real installation axis (`solid.move`) and color medium steel `#8C98A8` (never pure black) so every hex socket, cap head, chamfer, and shank edge reads sharply against `#FFFFFF`.
- **Callouts & Layout:** Draw subtle dashed insertion-axis lines from exploded screws to their holes, crisp white bordered part-label tags (`PPA-CF Fan Shroud`, `2510 Axial Fan`), and Voron steel-blue fastener pills (`4× M2.5×14 SHCS` with screw silhouette).
- **Mobile-First Single-Step Web Docs (`templates/build_guide.template.html`):** Pure `#FFFFFF` page, left phase/step sidebar on desktop, clean top bar + sticky `Prev / Next` footer on `390px` mobile. One step per view, concise 2-sentence bench instruction, zero 4-up dark plates, zero duplicate hardware boxes below the diagram.

### D. Public Websites & Project Introductions (Light Mode Editorial)
Modeled on **OpenFlexure**, **Flipper Docs**, **SolidWorks**, and **Ansys**:
- Pure `#FFFFFF` canvas, `1px solid #EAECEF` hairlines, generous whitespace, real transparent CAD renders and real field/lab photography floating directly on white paper.
- Optional single `#141414` dark solver-proof band on product homepages (real CFD, FEA, PCB evidence with 1-line captions). Zero purple/orange AI gradients, zero buzzword icon grids, zero dark-mode toggle switches.

### E. Verification Plots & Animated GIFs
- **3D simulations are shown in 3D** (`docs/DATAVIS.md`). The plot rules below are for what has one input, such as time or frequency.
- **Plots (`env_core.plot_style`):**
  - **Strictly one plot per image** (`4:3` or `1:1` aspect) so it stays readable in narrow side panes and on phones—ban `2×2` / `3×2` subplots in user-facing reviews.
  - **Themes:** Authentic unadorned **Matplotlib light** (default) or **MATLAB R2025a dark** (`#141414` figure, `#1E1E1E` axes). Zero decorative callout boxes or neon card wrappers.
  - **Proficiency-Adaptive Detail:** Map user skill levels (`env_core.user_profile.SKILL_CATALOG`) to plot density:
    - `unset` / `none` / `learning` → clean comparison bar/limit visual + one plain-English trust sentence (*"Noise stays 25 dB below the limit, so the video tether stays stable under load."*).
    - `comfortable` / `expert` → full single-chart engineering plot with axes, limit curve, and operating margin.
- **GIFs:** Zero UI chrome, headers, or text banners unless explicitly requested. Prefer high-res (`>= 960×640`) unobstructed motion replays.

---

## 2.5. The Workbench Look (`env_core/workbench.html`, `env_core/assets/*.js`)

This section wins over anything older in this guide when the two disagree about the workbench.

- **One set of colors.** Use the variables at the top of `workbench.html` (`--panel`, `--ink`, `--accent`, `--bad` and so on). Never write a color code in a panel. Each variable has a light and a dark value, and the page follows the device until the user picks one.
- **One accent.** Blue marks the selection and the main button. Orange belongs to the logo. Red, amber and green only ever mean failed, warning and passed.
- **The model fills the window.** Everything else floats over it as a card and stays hidden until needed. Design opens with only the model, the toolbar and one or two pills. The Details card opens when something is picked.
- **The model sits in the free space.** Opening a panel moves the model to the middle of what is left. Panels resize by dragging an edge.
- **Wiring is a harness drawing.** One layout, two looks: Detailed (board pictures, bundle types, wire colors) and Simple (outlines, one line per harness). Pictures are toned down so the wires stand out. Dark parts get a light backing. Connector names appear first as you zoom in, then pin names.
- **Tabs come from the project.** Built-in tabs without content don't show. A project's own views get tabs, and the “+” menu adds more. A tab says “New” until this person has opened it.
- **Lead with the answer.** Each mode opens with one plain sentence or number in large type ("3 checks failed"), then what to do about it. Passed and never-run checks start folded.
- **Plain names first.** Show `nice()` names and `PLAIN` check names. The CAD name and the formal title go in the tooltip and the details.
- **CAD looks like CAD.** Surfaces are smooth, drawn lines are the model's real edges (`env_core/cad_surface.py`), and light follows the camera. Never flat-shade a round part.
- **Selecting and clearing.** A selection always shows its name at the top of the 3D view. Esc, empty space and that label all clear it, in every tab. Never leave a part tinted for another reason without saying why.
- **Pictures made from sizes.** Screws, tools and plugs are drawn from the same numbers that are checked (`art.js`, `tools3d.js`), never bigger than the checked shape.
- **One thing at a time.** Build shows one step in full. The step plays in 3D with its real tool shape, and the player stays above the details card on a phone. Checks step from finding to finding. The camera goes there by itself.
- **Text is 13 px or larger**, apart from small counts.

## 3. Unified 100dvh 4-Tab Workbench & Design-Review Briefs (`v0.12.0+`)

**One Truth Source, Zero API Keys (`env_core/workbench.html` + `env-workbench`):**
- All desktop & mobile project inspection lives in ONE portable `100vw × 100dvh` full-bleed shell (`3D | 2D | Specs | Build` + top-left switcher for `Projects`, `Shop Inventory`, `Workshop Profile`, `+ New Project` + top-right `Live (N)` Multi-Chat Radar & `Steer`). Served by one stateless `env-workbench` daemon (`127.0.0.1:8765`, `--remote` tokenized `HttpOnly; SameSite=Strict` cookie mode) and reused verbatim in the `veriment_review` MCP App (`ui://veriment/review-summary.html`) and standalone HTML exports (`build_review_app_html()`).
- **CAD-Grade 3D Inspector:** True 3-pass WebGL Stencil Buffer solid section caps (diagonal-hatched `#60748e`, zero hollow B-Rep insides), Onshape/SolidWorks hover-hide (`Y`/`Tab` + `Shift`-held faint ghost hover-restore), searchable Part Tree (`Hide / X-Ray / Isolate`), vertex-snapped 3D measure (`M`), and collapsed 44px bottom peek bar (`<= 5` floating controls, zero word/button salad).
- **Lightweight Mobile Briefings (`env_core.briefing.build_static_briefing`):** On phone Remote Control (Antigravity, Claude Code GUI, Codex GUI), emit 1–4 dense lines + `<= 1000 px` cropped WebP images (`auto_crop=True` via `compute_row_gradient_crop()`) with numbered choices and the clickable Workbench/artifact link on the **very last line**.
- Reserve `write_inline_review_widget()` (`<agent-embed>`, `<= 420px`) for compact read-only visual strips, and keep `.md` files for Git-tracked records (`PROJECT_STATE.md`, repo READMEs) only.

---

## 3.5. Zero-Crater 3D CAD Viewer Rule (Hard Ban on Voxel/Grid Clustering)

Whenever rendering or packing 3D CAD geometry for WebGL / Three.js viewers (`env_core/live_viewer.py`, `viewer_3d_src.js`, or any future 3D feature):
- **HARD BAN:** NEVER decimate B-Rep CAD meshes with voxel/vertex-grid clustering, spatial coordinate averaging, or naive face dropping. Averaging vertices across flat planes and thin ribs punches lunar craters into machined faces and crumbles thin walls into staircases.
- **Required LOD & Compact Buffer Pipeline (in priority order):**
  1. Direct coarse B-Rep tessellation from `.sc`/STEP (`chord_tolerance = 0.25–0.40 mm`), OR
  2. Planar-preserving **Garland-Heckbert Quadric Error Metrics** via `env_core.live_viewer.decimate_cad_for_viewer()` (`fast-simplification`, `agg=5..6`, `< 0.01 mm` surface error — preserves mirror-flat planes and sharp edges), packed with 16-bit Quantized Structure-of-Arrays positions (`positions_q16_gz_b64`, `~0.002 mm` precision) + byte-shuffled `Uint16` indices (`indices_u16_shuf_gz_b64`), OR
  3. Exact lossless undecimated indexed geometry (`positions_gz_b64` + `indices_gz_b64`).
- **Three.js normal, stencil & edge hygiene:** Always call `baseGeo.setIndex(...)` **before** any `baseGeo.computeVertexNormals()` (skip `computeVertexNormals()` when `flatShading: true`), keep CAD feature crease edges (`EdgesGeometry`) enabled, clip 3D pins against active section planes, and never clobber `position: absolute` on `.stage3d-mount`.

---

## 4. Onboarding Preference Schema Handoff (`ui_preferences`)

Optional user-selectable keys for `profile.yaml` (can be surfaced via visual "This or That" cards during onboarding):

```yaml
ui_preferences:
  plot_theme: light          # light (Matplotlib default) | dark (MATLAB R2025a)
  tool_theme: dark           # dark (docked CAD default)  | light
  detail_override: auto      # auto (from skills) | concise | expert
  map_basemap: satellite     # satellite (default) | terrain
```
