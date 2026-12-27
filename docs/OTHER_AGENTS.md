# GPT, Gemini and other agents

VeriMent is a set of commands and instructions, so any coding agent that can run a shell can use it. Claude has had the most use. The others are set up but barely tested. [Tell us how it goes](https://github.com/GoldenSpamfish/VeriMent/issues/new/choose).

| Agent | Reads | Set up |
| :--- | :--- | :--- |
| Claude Code | `CLAUDE.md` | [In your browser](WITH_FRIENDS.md) |
| GPT in Codex | `AGENTS.md` | In Codex cloud, set the environment's setup script to `bash scripts/setup_cloud.sh && env-pcb-libraries`. Codex is offline after setup unless you allow internet, so the board parts are fetched here |
| Gemini in Antigravity | `AGENTS.md` | On your own computer: `scripts/setup.ps1 -InstallPlugin` on Windows, `scripts/setup.sh` on Mac or Linux |
| Gemini CLI | `GEMINI.md`, which points to `AGENTS.md` | As above |

`env-hooks install --hosts antigravity claude codex` lets your comments in the workbench reach the agent.

## A 15-minute test

Ask each of these, and note anything that needed a second try:

1. "Run `python scripts/check_setup.py` and tell me what works."
2. "Start a project for a wall bracket that holds 5 kg. Two M5 screws. Check the stress and show your hand calculation."
3. "Make a 56 × 30 mm board that switches a 24 V fan from a 3.3 V signal, with four M3 holes."
4. "Write the files a shop needs for both."
