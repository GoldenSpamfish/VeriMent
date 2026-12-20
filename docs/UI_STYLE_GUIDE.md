# VeriMent UI & Visual Design Standard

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
- **Plots (`env_core.plot_style`):**
  - **Strictly one plot per image** (`4:3` or `1:1` aspect) so it stays readable in narrow side panes and on phones—ban `2×2` / `3×2` subplots in user-facing reviews.
  - **Themes:** Authentic unadorned **Matplotlib light** (default) or **MATLAB R2025a dark** (`#141414` figure, `#1E1E1E` axes). Zero decorative callout boxes or neon card wrappers.
  - **Proficiency-Adaptive Detail:** Map user skill levels (`env_core.user_profile.SKILL_CATALOG`) to plot density:
    - `unset` / `none` / `learning` → clean comparison bar/limit visual + one plain-English trust sentence (*"Noise stays 25 dB below the limit, so the video tether stays stable under load."*).
    - `comfortable` / `expert` → full single-chart engineering plot with axes, limit curve, and operating margin.
- **GIFs:** Zero UI chrome, headers, or text banners unless explicitly requested. Prefer high-res (`>= 960×640`) unobstructed motion replays.

---

## 3. Design-Review Feedback Loop Briefs (Inline Widgets vs. `.md`)

For day-to-day CAD/PCB/simulation feedback loops when pausing for user input:
- **Prefer Inline HTML Review Widgets (`env_core.review_widget`) over `.md` text walls:**
  - Keep chat prose to **3 lines**: 1-sentence delta + **the 1–2 explicit decisions needed**.
  - Render one compact self-contained HTML widget (`<= 420px` tall) via `<agent-embed>` in Antigravity (or via a VeriMent MCP App `ui://` resource in Claude/VS Code/Cursor/ChatGPT):
    - **100% inline WebP data URIs** (`data:image/webp;base64,...`) — NEVER relative `src="..."` paths, which break in mobile and sandboxed artifact viewers.
    - **Tap/click-to-zoom (`1× / 2.2× / 3.8×`) + pointer drag-to-pan** using native `setPointerCapture`.
    - **Before/After slider** using direct `setPointerCapture` pointer-dragging with a visible `◂▸` handle (NEVER invisible `<input type="range">` overlays, which fail drag inside iframes).
    - **Pre-zoomed `1:1` detail crops** of changed seams/bosses/pins alongside the overview so mobile reviewers don't have to hunt.
    - Use host theme tokens (`var(--foreground)`, `var(--card)`, `var(--card-border)`, `var(--primary)`) with `bg-transparent` flush layout.
- **Keep `.md` files for Git-tracked records & CLI fallback only:** `PROJECT_STATE.md`, milestone CDR dossiers, repo docs, and terminal-only CLI agents (Claude Code / Codex) that cannot render inline HTML.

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
