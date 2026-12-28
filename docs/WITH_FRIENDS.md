# Use Veriment with Claude, in your browser

No CAD software, no installs on your computer.

## What you need

- A GitHub account.
- A Claude plan with cloud sessions: Pro, Max, Ultra or Team, or an Enterprise seat that includes Claude Code.

## Set it up

1. Go to [claude.ai/code](https://claude.ai/code), connect GitHub, and pick `GoldenSpamfish/VeriMent`. Make an empty GitHub repository for your own project and add it to the same session. Without one, your work is gone when the session's files are.
2. Send: **"Run bash scripts/setup_cloud.sh and tell me what works."** It takes about three minutes. It makes a part, bends it, runs a circuit and opens the workbench, so you see each tool work.
3. Say what you want to build, or attach STEP files.

A private project repository also needs the Claude GitHub App installed on it.

## See your project

Ask: **"Show me the workbench as a page."** Claude runs `env-snapshot` and gives you a page you can turn, measure, step through and comment on. The page is a copy, so ask again after a change. A big project is slow the first time: 382 bodies took about 5 minutes.

## What works where

| In the browser | Better on your own computer |
| :--- | :--- |
| Making and changing CAD | Drawing by hand in SolidCraft beside the AI |
| Stress on a part, circuit simulation | Reviewing a board by hand, and its check before you order (KiCad) |
| Circuit boards: [from an idea to the files you order](#make-a-circuit-board) | Large stress and airflow runs: [how to use a bigger computer](COMPUTE.md) |
| Small airflow runs (`setup_cloud.sh --cfd`) | Anything that wants a graphics card |
| Wiring, build plans, comparing versions | Sending prints to your printer |

For your own computer, see [Getting started](GETTING_STARTED.md).

## How a project goes

1. **Talk.** Describe your idea, however rough. Expect questions before any CAD.
2. **Agree.** Change or accept the requirements your AI suggests, then lock them.
3. **Compare.** Pick one of a few rough options, or say none is right.
4. **Improve.** Your AI builds it, checks it and fixes it, round after round. Look often and say what you'd change.
5. **Revise.** If a requirement can't be met, your AI proposes a change and says what keeping it would take. You decide.
6. **Finish.** It's done when every folder on the top bar is ticked.

To point at something, press the pencil in the 3D toolbar. Draw on the view in any color, say what should change, and press Send.

The box at the bottom left of the workbench shows the next step and whose turn it is. More: [Folders](FOLDERS.md).

## Make a circuit board

You don't need KiCad or any board experience. Say what the board does, what plugs into it, its size and its screw holes. For example: **"Make a 56 × 30 mm board that switches a 24 V fan from a 3.3 V signal, with four M3 holes."**

You get a schematic, a routed and checked board, a parts list, a picture of each side, and a zip to upload to a board house. It is an ordinary KiCad project, so anyone can open and edit it in KiCad 7 or newer, and Claude can carry on from their version.

In the workbench, the **Boards** tab shows the same board to everyone:

- **Electronics:** layers, nets, pins, track widths and the schematic. Click something in one and it lights up in the others.
- **Mechanical:** parts in 3D with their heights, how hot the board gets, the largest heatsink that fits on a chip, and the room each plug and its wires need. Download it as a STEP file for your CAD program.

Before you pay for boards:

1. Have someone open it in KiCad once and run its check.
2. Compare each connector's and chip's pins with its data sheet. No program can check that for you.

## Work on one project together

- Put the project in its own GitHub repository, not inside Veriment.
- Give each change its own branch and pull request. Ask: **"Open a pull request for this."**
- The Changes tab shows what a version did to the CAD, red for removed and green for added.
- Check a part out before you change it, so nobody else takes it. Ask: **"Check out the frame tower."**
- If two of you changed one part anyway, Veriment can combine the changes when they touch different dimensions or features. If not, it says what clashes.
- When a part is ready to make, release it: **"Release the frame tower as Rev A."** It's then locked until somebody starts Rev B.

### Once per project

Nothing to do for a new project: Veriment starts Git with this in place. For an older one, run `env-cad setup` and commit what it changes. SolidCraft files carry a drawn copy of the shape that is about four fifths of their size. This keeps it out of Git, so the project stays small and quick to clone.

## Tell us what broke

Veriment is an alpha, and anything odd is worth reporting.

- **In the workbench:** press ⋯ at the top right, choose **Something's wrong?** and say what happened. Choose **Have my AI fix it** or **Report it on GitHub**.
- **In the chat:** say **"That looks like a Veriment bug, fix it."**

Your AI makes the bug happen again with a made-up example, fixes it in a separate copy, and shows you. After you say yes it works for you right away. It then asks whether to offer the fix to everybody as a pull request. The rules are in [Fixing bugs](FIXING_BUGS.md). In the cloud, Claude needs your own fork of Veriment to do this. Without one, send the report.

## Good to know

- Push your work before you leave. A cloud session's files don't last forever.
- Every simulation says how it was run and, where one applies, shows a hand calculation. Read both before you trust a number.
- Results are estimates until something is measured.
