# Getting Started with Veriment

**Veriment** is a zero-API, agent-agnostic hardware engineering companion that helps you take a physical build from rough idea to verified CAD, electronics, firmware, wiring diagrams, direct 3D printing, and illustrated assembly instructions—while keeping your personal shop inventory and tool preferences in a clean folder outside the Veriment repository.

---

## 1. Two-Minute Setup

No CAD software and no local install? [Use it with Claude in your browser](WITH_FRIENDS.md). To install it on your own computer:

```bash
# Install dependencies & optional Antigravity plugin (Claude Code auto-reads CLAUDE.md + .claude/skills/)
.\scripts\setup.ps1 -InstallPlugin -WithDev       # Windows PowerShell
./scripts/setup.sh --install-plugin               # macOS / Linux / WSL2
```

Then run either or both optional personal setup tools:
- **First-Launch Tour & Preferences:** `env-setup` (or `env-tour`) — opens a local monochrome web UI to set your optional background, shop skills, CAD/EDA familiarity, preferred vendors, in-house printers/tools, and document hooks.
- **Standalone Photo Parts Inventory:** `env-inventory init ../MyShopInventory` — creates a separate Git-managed repo for your workshop shelves, chests, bins, and phone photos, then launch `env-inventory` (add `--lan` to snap & upload straight from your phone).
- **New Hardware Project:** `env-init ../MyMachine --name "My Machine"` -> `env-reqs ../MyMachine/system.yaml` -> `env-grade ../MyMachine/system.yaml --force --open`.

---

## 2. What Can I Ask My Agent?

You can use **Antigravity**, **Claude Code**, **Codex**, or any coding agent. Just talk naturally:

| What You Want to Do | Plain-English Prompt to Try |
| :--- | :--- |
| **Start & spec a new machine** | *"Let's design a compact desktop peristaltic pump. Look up real stepper and tubing datasheets, create a project with `env-init`, and open `env-reqs` so I can lock the limits."* |
| **Design or reverse-engineer CAD** | *"Model the mounting bracket from these caliper measurements in SolidCraft (or verify my exported STEP/STL) and check 6-DOF bolt retention and tool clearance."* |
| **Catch hidden geometry & physics bugs** | *"Run mechanical, thermal, and tolerance checks on our assembly, plus CalculiX FEA / OpenFOAM CFD where needed, and show me cross-sections of any weak areas."* |
| **Design PCBs & build-ready wiring** | *"Check my KiCad schematic and ngspice conducted EMI, then generate a pin-mapped wiring workbench with wire cut lengths and crimp specs."* |
| **Slice, print & generate manuals** | *"Verify FDM printability, slice the ASA brackets for my Bambu printer, and build an illustrated step-by-step assembly storyboard."* |
| **Catalog shop bins from phone photos** | *"Inspect the new photos in my inventory inbox, map the shelf and drawers top-down, tag safe fasteners vs prototype-only scrap, and tell me which closer shots you need."* |
| **Find a part or tidy a drawer** | *"Where are my M3x10 screws? Render a photo breadcrumb—and pull up the housekeeping queue for Drawer 3 so I can clear clutter."* |
| **Pre-spend sanity check** | *"Run a fresh read-only independent adversarial review before I order parts."* |

---

## 3. Built Across Diverse Hardware

Veriment is designed to scale across maker machines, lab instrumentation, and autonomous vehicles:

| Maker-Style Machine Design (`Quadrinator`) | Fluid-Involved Lab Equipment (`AutoScope`) | ROV & UXV Systems (`Project Squid`) |
| :---: | :---: | :---: |
| ![Quadrinator 4-head CoreXY machine](assets/example_quadrinator_hero.png) | ![AutoScope motorized 4-axis microscope](assets/example_autoscope_hero.png) | ![Project Squid ROV hero](assets/example_squid_hero.png) |
| Multi-head CoreXY printer: 4-quadrant SolidCraft CAD, 25 3D harnesses, SendCutSend sheet metal, CNC root saddle & multi-head shaper crosstalk. | Motorized 4-axis microscope + leak-proof silicone-gasketed microfluidic pumped slides, exploded assembly instructions & direct Bambu P1S printing. | Pressure-hull buckling, OpenFOAM CFD, CalculiX modal FEA, KiCad + ngspice conducted EMI & 6-step storyboard build manuals. |

---

## 4. Clean Separation: Core Base vs. Your Personal Repo

- **Core out of the box:** **SolidCraft**, **KiCad + ngspice**, **universal STEP/STL** (`Fusion 360`, `SolidWorks`, `Onshape`, `FreeCAD`, `build123d`), and **Bambu Studio** printing work straight away with zero CAD/EDA experience required. (Need another CAD/EDA tool? `env-setup` lets you open a pre-filled GitHub feature request or copy a ready prompt so your agent can scaffold the adapter and open a PR.)
- **Your standalone personal workspace (`~/.veriment/workspace`):** Stores your optional `profile.yaml`, your **Photo Parts Inventory** (`inventory/`), and any specialized domain firmware/robotics stacks you choose to install (`ArduPilot`, `PX4`, `Klipper`, `ROS 2` inside `software_stacks/`)—keeping core Veriment clean and domain-agnostic.
- **Hooks into your existing team tools:** Rather than rebuilding Google Drive, Microsoft Office, or Confluence, Veriment emits clean Markdown artifacts, `.csv`/`.xlsx` BOMs and inventories, and copyable handoffs ready to drop into your existing docs and spreadsheets.
