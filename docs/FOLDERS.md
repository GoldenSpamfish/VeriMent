# Folders

Every project has the same five folders, in the order the work happens. They are on the workbench's top bar, and only the open one shows its tabs. People and agents use the same ones.

| Folder | What it's for | Done when |
|---|---|---|
| **Requirements** (violet) | What it has to do. | The person agreed to every one, no question is waiting, and the requirements are locked |
| **Blockout** (amber) | Rough options, side by side. | At least two options have a number for every requirement, and the person picked one |
| **Design** (blue) | The real thing: CAD, boards and wiring. | The main assembly opens in 3D and its parts have materials |
| **Analysis** (teal) | Does it work, and how do we know? | Every check has run, nothing failed, and every requirement is shown to be met |
| **Build** (green) | Making it, step by step. | There are assembly steps and shop files |

You can go back, and you can skip ahead. The marks only show what's left.

## Requirements

- **Goes in:** The goal in one sentence, the requirements, open questions, and what was learned from data sheets.
- **Doesn't:** How it works. A motor or a material is a design choice, unless the person insists on it.
- **Files:** `system.yaml`, `requirements/`
- **The person decides:** Every number is the person's to agree to, and only they lock them.
- **Agents:** Start here. Ask up to three questions at a time with env-goals ask, and say what each answer changes. Add each one with env-goals add, in words if it isn't a number, and name the check that will settle it. One the person didn't give is a guess and stays marked as one. Five to ten requirements are plenty to begin with.

## Blockout

- **Goes in:** Two to four different ways to do it, each with rough CAD and an estimate for every requirement.
- **Doesn't:** Fillets, screws, wiring or finished parts. Two sizes of the same idea are one option.
- **Files:** `blockouts/`
- **The person decides:** The person picks. An agent recommends one and says why.
- **Agents:** Start each with env-blockout new. Use boxes at the real outer size of the real parts, and say where each number comes from. Write unknown when you don't know. Keep dropped options, with the reason. If none meets a requirement, go back and say so. Don't bend the requirement.

## Design

- **Goes in:** The 3D model, circuit boards, wiring, fluid and signal diagrams, materials and firmware.
- **Doesn't:** Results. Anything that answers whether it works goes in Analysis.
- **Files:** `cad/`, `eda/`, `harness/`, `firmware/`, `parts.yaml`, `interfaces.yaml`
- **The person decides:** The person decides on anything that changes the picked layout, its cost or its looks.
- **Agents:** Build what was picked. Put the main assembly in system.yaml so it opens in 3D. Settle where parts meet before you detail them.

## Analysis

- **Goes in:** Checks, simulations, calculators, charts and test results.
- **Doesn't:** Inputs somebody edits by hand. Those belong with the design.
- **Files:** `sim/`, `fea/`, `cfd/`, `reports/`, `views/`
- **The person decides:** The person decides whether a result is good enough and what to test for real.
- **Agents:** Each view answers one question and leads with the answer. Say how it was solved and check it by hand. When something fails, fix the design. Don't touch the requirement.

## Build

- **Goes in:** Assembly steps, shop drawings, cut files, Gerbers and the shopping list.
- **Doesn't:** Design changes. Make those in Design, then write the files again.
- **Files:** `assembly.yaml`, `buying.yaml`, `make/`
- **The person decides:** Only the person orders parts or releases a drawing.
- **Agents:** Write the shop files from the CAD with env-make, never by hand. Open each buy link before you mark it checked.

## Where a new tab goes

Ask what question it answers.

1. What should it do? **Requirements**
2. Which way should we do it? **Blockout**
3. What is it? **Design**
4. Does it work? **Analysis**
5. How do we make it? **Build**

## Your own folders

Add one when a part of the project has several tabs that people open together, such as a gripper. One or two tabs don't need a folder. Seven folders is about the most that stays easy to read.

- **In the workbench:** press the open folder's name. There you can rename it, change its color, move it, and move its tabs. Dragging a tab onto a folder works too.
- **Agents:** `env-folders new`, `move`, `rename`, `color` and `shift`.

Both change the same file, `folders.yaml` in the project.

Color says which folder something is in and nothing else. Red and yellow still mean failed and warning.

<!-- Written by `env-folders guide`. Change env_core/folders.py, then write it again. -->
