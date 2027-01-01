---
name: build-guide-and-review-ui
description: >-
  MANDATORY whenever authoring assembly manuals, build guides, design-review
  feedback check-ins, solver verification plots, simulators, or hardware
  dashboards in Veriment. Enforces native B-Rep unshaded-with-edges
  (`unlit_visible`) renders with exploded screws (`manual_renderer.py`),
  mobile-first Voron + Flipper single-step web docs (`build_guide.template.html`),
  compact inline `<agent-embed>` design-review widgets (`env_core.review_widget`)
  with inline WebP data URIs and `setPointerCapture` drag sliders, single-chart
  proficiency-adaptive Matplotlib/MATLAB plots (`env_core.plot_style`), real
  satellite imagery for maps, and docked dark desktop tool layouts.
---

# Veriment Build Guides, Visuals & Design-Review Feedback UI Standard

> **Core Ethos:** *"Do what's needed with the least."* Read `VeriMent/docs/UI_STYLE_GUIDE.md` for full design tokens.

---

## 0. The Build tab: write `assembly.yaml`

The Build tab plays the assembly in 3D from `assembly.yaml` (format at the top of `env_core/assembly.py`). Run `env-build draft` for a first one, then give steps plain titles, stages, benches, harness work and notes. Run `env-build check` until what is left is real, and tell the user about it. A written guide (below) is for longer text and pictures.

---

## 1. Build Guides & Assembly Manuals (B-Rep `unlit_visible` + Voron Mobile Docs)

NEVER generate dark 4-up collage plates or post-process shaded meshes when native B-Rep CAD (`.sc` / `.step`) exists.

### Step 1 — Render True B-Rep Unshaded-with-Edges Views (`manual_renderer.py`)
Use `cad_adapters.solidcraft.engine.manual_renderer.render_brep_step` (SolidCraft `0.68.0+`, read-only in-memory execution—never modifies the source `.sc`!):

```python
from cad_adapters.solidcraft.engine.manual_renderer import (
    render_brep_step,
    VORON_BASE_LIGHT,
    VORON_ACTIVE_PRIMARY,
    VORON_ACTIVE_SECONDARY,
    VORON_FASTENER_STEEL,
)

render_brep_step(
    "cad/asm_toolhead_detail.sc",
    "docs/renders/step_12_fan.png",
    view={"direction": [-0.82, -0.42, -0.38], "up": [0.0, 0.0, 1.0]},  # z < 0 looks DOWN from above!
    scale="2.5:1",
    hide_bodies=["CHC_PTFE_Tube"],  # removed in-memory cleanly even inside child components
    explode_moves=[
        (["Fan_Housing", "Fan_Rotor"], [10, 10, -8]),
        (["Bolt_Fan2510_0", "Bolt_Fan2510_1", "Bolt_Fan2510_2", "Bolt_Fan2510_3"], [26, 26, -20]),
    ],
    color_groups=[
        (base_bodies, VORON_BASE_LIGHT),          # #F0F2F5
        (["TH_FanShroud"], VORON_ACTIVE_PRIMARY), # #7BA5DC
        (["Fan_Housing", "Fan_Rotor"], VORON_ACTIVE_SECONDARY),
        (fan_bolts, VORON_FASTENER_STEEL),        # #8C98A8 so black B-Rep hex-socket edges pop!
    ],
)
```

- **Camera Convention:** In SolidCraft `drawing.view.base`, `direction` is the camera look vector (`z < 0` looks downward from above; `z > 0` looks upward from below). Always visually verify the unobstructed render via `read_file` BEFORE placing SVG callout leaders.
- **Clear Screws & Part Labels:** Always explode installed fasteners cleanly along their true bolt axis, color them medium steel (`#8C98A8`, never pure black), connect screw heads to target holes with subtle dashed blue insertion lines, label key parts with crisp white bordered tags, and place fasteners in Voron steel-blue pills (`4× M2.5×14 SHCS` + screw icon).

### Step 2 — Package as Mobile-First Single-Step Web Docs (`build_guide.template.html`)
- Start from `VeriMent/templates/build_guide.template.html` (pure `#FFFFFF` paper, clean left step sidebar on desktop, sticky `Prev / Next` bar on `390px` mobile, one step per screen, concise 2-sentence bench instruction, zero duplicate hardware cards below the drawing).
- Inline every step image as a `data:image/webp;base64,...` URI so the manual works 100% offline and on mobile phones.
- **Verify Mobile (`390×844`) Properly on Windows:** Windows clamps headless Edge to ~500px minimum window width—capture mobile views inside a temporary `390×844` `<iframe>` opened at `--window-size=560,920` and crop `(0, 0, 390, 844)` with PIL, then inspect both desktop and mobile PNGs via `read_file`.

---

## 2. Unified 100dvh 4-Tab Workbench, MCP App & Mobile Briefings (`v0.12.0+`)

**One Truth Source, Zero API Keys (`env_core/workbench.html` + `env-workbench`):**
- All desktop/mobile CAD inspection, 2D wiring/PCB sign-offs, Requirements + SHA-256 Lock + Adversarial Critic Ledgers, Pre-Order Draft Build Sequences, Shop Inventory, and Workshop Profile live in ONE portable `100vw × 100dvh` 4-Tab Workbench (`3D | 2D | Specs | Build`) served by `env-workbench` (`127.0.0.1:8765`, `--remote` tokenized `HttpOnly; SameSite=Strict` cookie mode) AND embedded verbatim inside the `veriment_review` MCP App (`ui://veriment/review-summary.html`) and offline HTML artifacts (`build_review_app_html()`).
- **Solver results:** a 3D simulation is shown in 3D, never as pictures. Use the methods in `docs/DATAVIS.md`.
- **CAD-Grade 3D Inspector (`env_core/viewer_3d_src.js` -> `three_viewer.min.js`):**
  - **True Solid Section Cut Caps:** 3-pass WebGL Stencil Buffer Caps draw diagonal-hatched solid `#60748e` cross-section faces on `Cut to Screw`, `X`, `Y`, `Z`, and `Flip` — ZERO hollow B-Rep insides! Screw pins clip cleanly against the section plane.
  - **Onshape / SolidWorks Onion-Peel Hide:** Hover any CAD body + `Y`/`Tab` hides it; `Shift+Y`/`Shift+Tab` restores (holding `Shift` previews hidden parts as faint hoverable ghosts); `Shift+H` shows all; searchable `Parts` drawer provides `Hide / X-Ray / Isolate`.
  - **Vertex-Snapped 3D Measure (`M`):** 14 px screen-space vertex snap with cyan 3D line + `dist_mm` and `ΔX/ΔY/ΔZ` readout.
  - **Zero-Crater Compact WebGL Buffers:** Strictly use Garland-Heckbert QEM (`decimate_cad_for_viewer`, NEVER voxel clustering!), 16-bit Quantized SoA positions (`positions_q16_gz_b64`, `~0.002 mm` error), and byte-shuffled `Uint16` indices (`indices_u16_shuf_gz_b64`) with `setIndex()` before any `computeVertexNormals()`.
- **Chat Message + Static Mobile Briefings (`env_core.briefing.build_static_briefing`):**
  - Keep chat updates to **1–4 dense lines** (for phone Remote Control across Antigravity, Claude Code GUI, and Codex GUI, generate a cropped `<=1000 px` WebP + 4-line decision brief via `build_static_briefing()`), then open `veriment_review:open_review_summary` (or live `env-workbench` URL) with the clickable link on the **very last line**.
  - `write_review_summary_spec(..., html_out=...)` automatically renders inside the unified `100dvh` Workbench shell (omitting the unused 278 KB MCP iframe SDK on offline standalone HTML files). Reserve `write_inline_review_widget()` (`<agent-embed>`, `<= 420px`) for compact read-only visual strips.

```python
from env_core.review_widget import write_review_summary_spec

write_review_summary_spec(
    "scratch/rev_spec.json",
    {
        "title": "Design Review Summary",
        "subtitle": "Gate-1 Postmortem",
        "decisions_out_path": "reports/decisions.json",
        "slides": [
            {"label": "Overview", "caption": "Updated shroud", "image_path": "hero.png", "auto_crop": True},
            {"label": "Before / After", "caption": "Wall fix", "before_path": "old.png", "after_path": "new.png"},
        ],
        "sections": [{"id": "findings", "title": "Findings", "layout": "list", "items": []}],
        "decisions": [{"id": "opt_a", "title": "Approve Fix", "options": [{"id": "yes", "label": "Yes"}]}],
    },
    html_out="reports/review_summary.html",
)
```

- **When to still write `.md`:** Only for Git-tracked milestone docs (`PROJECT_STATE.md`, repo READMEs) or when explicitly requested.

---

## 3. Plots, GIFs, Tools & Maps Checklist

- **Verification Plots (`env_core.plot_style`):**
  - Strictly **1 plot per image** (`4:3` or `1:1`). Ban multi-panel `2×2`/`3×2` grids in reviews.
  - Check user profile skills (`env-profile --agent-brief`): use `render_trust_bar_chart` (comparison + *"this shows X, therefore Y"*) when proficiency is `unset`/`none`/`learning`, and `apply_veriment_plot_style(theme="light"|"dark")` for `comfortable`/`expert`.
- **Animated GIFs:** Zero UI chrome, headers, or text overlays unless explicitly requested (`>= 960×640`).
- **Dark Desktop Tools, Simulators & Dashboards:** Full-bleed `100vw × 100vh` edge-to-edge docked splitters (`#141414` viewport, `#1E1E1E` side panes, `#232323` `36px` top bar, `1px solid #2F2F2F`, `0px` panel corners, `#2A3441` selected row). Zero floating SaaS cards, zero static colored status dots (`●`), zero rainbow pills, zero monospace on UI prose/labels.
- **Geographic Maps:** Always use **real satellite/aerial orthophoto imagery** (Esri World Imagery / cached tiles) with crisp under-cased vector mission tracks and haloed labels—never abstract fake contour blobs.
