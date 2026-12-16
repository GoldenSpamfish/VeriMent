"""Antigravity `run_workflow` Dynamic Script — Autonomous Unsupervised CAD QA + Vision-Critic + Two-Speed Check-In Loop.

Launch via Antigravity's `run_workflow` tool on ANY SolidCraft/VeriMent hardware project:
    run_workflow(
        ScriptPath="C:/Engineering/VeriMent/workflows/unsupervised_cad_loop.py",
        Description="Autonomous CAD QA, Vision Critic & Bounded Self-Healing Loop",
        Args={
            "project": "<path-to-hardware-project>",
            "out_dir": "<project>/reports/unsupervised_qa",
            "parts": "",                    # Optional comma-separated stems; empty = auto-discover all 01_,02_
            "max_rounds": 3,                # Max self-healing build->QA->Vision->patch rounds
            "start_round": 1,               # Starting round index (used when parent orchestrates round-by-round check-ins)
            "single_round_mode": False,     # True = run 1 round + publish live_checkpoint.md (0s wait if confident, 60s if open decision!)
            "artifact_dir": "",             # Optional artifact dir where checkpoints/round_N + live_checkpoint.md are staged
            "grace_seconds": 60,            # Max wait (s) ONLY when open engineering decisions exist (0s for confident progress updates!)
            "hero_images": "",              # Optional comma-separated assembly/hero PNGs to include in checkpoint gallery
            "waive_flat_ceilings": False,   # True for dual-extruder soluble-support printers (e.g., Bambu H2D)
            "aesthetic_sheet": True,        # Render 2x2 ortho silhouette plates alongside 6-panel pathology macros
            "run_final_critic": True,       # Run fresh read-only Independent Adversarial Hardware Critic at end
        },
    )

Honors `<out_dir>/steering_overrides.json` (`freeze_parts`, `taste_notes`, `decisions`) on EVERY round!
"""

import json
import os
import shutil
import sys
from pathlib import Path

VERIMENT_ROOT = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path(os.environ.get("VERIMENT_ROOT", r"C:\Engineering\VeriMent"))
PROJECT = args.get("project", str(Path.cwd()))
OUT_DIR = args.get("out_dir", str(Path(PROJECT) / "reports" / "unsupervised_qa"))
PARTS_ARG = args.get("parts", "")
MAX_ROUNDS = int(args.get("max_rounds", 3))
START_ROUND = int(args.get("start_round", 1))
SINGLE_ROUND_MODE = bool(args.get("single_round_mode", False))
ARTIFACT_DIR = args.get("artifact_dir", "") or OUT_DIR
GRACE_SECONDS = int(args.get("grace_seconds", 60))
HERO_IMAGES = args.get("hero_images", "")
WAIVE_FLAT = bool(args.get("waive_flat_ceilings", False))
AESTHETIC = bool(args.get("aesthetic_sheet", True))
RUN_FINAL_CRITIC = bool(args.get("run_final_critic", True))
GATE_SCRIPT = args.get("gate_script", str(VERIMENT_ROOT / "solvers" / "unsupervised_cad_gate.py"))
PY_EXE = args.get("python_exe", str(VERIMENT_ROOT / ".venv" / "Scripts" / "python.exe"))
SC_EXE = args.get(
    "solidcraft_exe",
    os.environ.get("SOLIDCRAFT_EXE")
    or shutil.which("solidcraft-cli")
    or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "SolidCraft" / "solidcraft-cli.exe"),
)

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "exit_code": {"type": "integer"},
        "approved": {"type": "integer"},
        "vision_queue": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "part": {"type": "string"},
                    "contact_sheet_png": {"type": "string"},
                    "aesthetic_sheet_png": {"type": "string"},
                },
                "required": ["part", "contact_sheet_png"],
            },
        },
        "retry_queue": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "part": {"type": "string"},
                    "sc_file": {"type": "string"},
                    "contact_sheet_png": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["part", "summary"],
            },
        },
        "escalations": {"type": "array", "items": {"type": "string"}},
        "steering_summary": {"type": "string"},
    },
    "required": ["exit_code", "approved", "vision_queue", "retry_queue", "escalations", "steering_summary"],
}

VISION_SHARD_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "part": {"type": "string"},
            "verdict": {"type": "string", "enum": ["APPROVE", "REVISE_GEOMETRY", "REVISE_AESTHETICS"]},
            "summary": {"type": "string"},
            "defects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "severity": {"type": "string"},
                        "tile": {"type": "string"},
                        "issue": {"type": "string"},
                        "fix": {"type": "string"},
                    },
                    "required": ["severity", "tile", "issue", "fix"],
                },
            },
        },
        "required": ["part", "verdict", "summary", "defects"],
    },
}

FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "fixed_parts": {"type": "array", "items": {"type": "string"}},
        "changes_summary": {"type": "string"},
        "blocked": {"type": "boolean"},
    },
    "required": ["fixed_parts", "changes_summary", "blocked"],
}


def _chunk(seq, size):
    return [seq[i:i + size] for i in range(0, len(seq), size)]


all_clean = False
final_escalations = []
end_round = START_ROUND if SINGLE_ROUND_MODE else MAX_ROUNDS

for rnd in range(START_ROUND, end_round + 1):
    phase(f"Round {rnd}/{MAX_ROUNDS} — Deterministic Visual Geometry QA Gate")
    flags = [
        f'--project "{PROJECT}"',
        f'--out-dir "{OUT_DIR}"',
        f"--max-retries {MAX_ROUNDS}",
    ]
    if PARTS_ARG:
        flags.append(f'--parts "{PARTS_ARG}"')
    if WAIVE_FLAT:
        flags.append("--waive-flat-ceilings")
    if AESTHETIC:
        flags.append("--aesthetic-sheet")
    flag_str = " ".join(flags)

    chk = await agent(
        f"""Run the incremental CAD QA Gate for Round {rnd}:
1. Execute in PowerShell:
   $env:SOLIDCRAFT_EXE = "{SC_EXE}"
   & "{PY_EXE}" "{GATE_SCRIPT}" check {flag_str}
2. Read `{OUT_DIR}/action_queue.json` (and `{OUT_DIR}/steering_overrides.json` if present).
3. Return the structured JSON summary splitting `action_queue` into:
   - `vision_queue`: items where `gate_status == "DISPATCH_VISION_CRITIC"`
   - `retry_queue`: items where `gate_status == "RETRY_FIX"` (summarize top findings & regressions concisely)
   - `escalations`: part stems where `gate_status == "ESCALATE_TO_HUMAN"`
   - `steering_summary`: short plain-text summary of any `freeze_parts`, `taste_notes`, or resolved `decisions` in `steering_overrides.json` (or "None")
Do NOT edit any CAD files.""",
        schema=CHECK_SCHEMA,
        role=f"R{rnd} QA Runner",
    )
    log(
        f"Round {rnd} QA: approved={chk['approved']}, vision={len(chk['vision_queue'])}, "
        f"retry={len(chk['retry_queue'])}, escalations={len(chk['escalations'])}"
    )
    final_escalations = chk["escalations"]
    steer_txt = chk.get("steering_summary") or "None"

    # Step B: Parallel Read-Only Multimodal Vision Critics on every part awaiting visual/aesthetic sign-off
    vision_rejects = []
    if chk["vision_queue"]:
        phase(f"Round {rnd}/{MAX_ROUNDS} — Parallel Aesthetic & Geometry Vision Critics")
        shards = _chunk(chk["vision_queue"], 3)

        def _make_critic(shard_items):
            shard_idx = shards.index(shard_items) + 1
            part_lines = "\n".join(
                f"- `{it['part']}`: macro=`{it['contact_sheet_png']}`"
                + (f", ortho=`{it['aesthetic_sheet_png']}`" if it.get("aesthetic_sheet_png") else "")
                for it in shard_items
            )
            return agent(
                f"""You are a ruthless, strictly READ-ONLY Principal Industrial & Mechanical Design Vision Critic (zero authoring bias).
Inspect EVERY image listed below using `read_file` (do NOT modify any files):
{part_lines}

Human Steering Overrides & Taste Directives (HONOR STRICTLY — never reject what the user explicitly requested):
{steer_txt}

Apply BOTH rubrics strictly:
A. Hard Mechanical/Printability Defects (`REVISE_GEOMETRY`):
   - Heat-set/fastener bore blowthroughs into fillets or pockets
   - Fillets on FDM buildplate-touching faces (MUST be crisp 0.5 mm 45-deg chamfers, NEVER fillets!)
   - Blade edges, severed barbs, floating/gapped ribs, useless cantilevered nubs, broken choppy loft transitions
B. Aesthetic & Craftsmanship Standards (`REVISE_AESTHETICS`):
   - "Silly cut-ins", boxy raw unfilleted 90-deg FDM edges, bulky separate flanges that should be carved monolithically
   - Clumsy/blunt nozzle tips instead of sleek tapered ends; cramped lightening pockets instead of expanded Warren trusses
Only output `APPROVE` if the part has ZERO hard defects AND looks clean, smooth, well-filleted, and build-ready.
Return the JSON array matching the schema.""",
                schema=VISION_SHARD_SCHEMA,
                role=f"R{rnd} Vision Critic #{shard_idx}",
            )

        shard_results = await parallel(shards, _make_critic)
        all_verdicts = [item for sub in shard_results for item in sub]
        verdicts_file = str(Path(OUT_DIR) / f"vision_verdicts_r{rnd}.json")

        # Persist & record hash-pinned Vision Critic verdicts back into qa_state.json
        await agent(
            f"""Write this exact JSON array to `{verdicts_file}` and run:
& "{PY_EXE}" "{GATE_SCRIPT}" record-vision --out-dir "{OUT_DIR}" --verdicts-json "{verdicts_file}" --max-retries {MAX_ROUNDS}

JSON:
{json.dumps(all_verdicts, indent=2)}""",
            schema={"type": "string"},
            role=f"R{rnd} Record Vision",
        )
        for v in all_verdicts:
            log(f"  Vision [{v['verdict']}] {v['part']}: {v['summary']}")
            if v["verdict"] != "APPROVE":
                vision_rejects.append(v)

    # Check convergence!
    needs_fix = list(chk["retry_queue"]) + [
        {
            "part": v["part"],
            "sc_file": str(Path(PROJECT) / "cad" / "parts" / f"{v['part']}.sc"),
            "contact_sheet_png": str(Path(OUT_DIR) / "sheets" / f"qa_{v['part']}.png"),
            "summary": f"[VISION {v['verdict']}] {v['summary']} | Defects: {json.dumps(v['defects'])}",
        }
        for v in vision_rejects
    ]

    if needs_fix and rnd < MAX_ROUNDS:
        # Step C: Targeted CAD Fixer Agent (sequential in inherited workspace so shared builders don't collide)
        phase(f"Round {rnd}/{MAX_ROUNDS} — Autonomous CAD Repair ({len(needs_fix)} part(s))")
        fix_brief = json.dumps(needs_fix, indent=2)
        fix_res = await agent(
            f"""You are the Senior CAD Fixer Agent for `{PROJECT}` (Round {rnd}/{MAX_ROUNDS}).
Fix ONLY the verified defects & Vision Critic rejections below by editing the parametric CAD builder scripts cleanly and rebuilding ONLY the affected `.sc` + `.stl` files:

{fix_brief}

Human Steering Overrides & Taste Directives (HONOR STRICTLY — NEVER touch frozen parts):
{steer_txt}

NON-BLOCKING ENGINEERING DECISIONS:
- If you encounter a genuine architectural trade-off (e.g., stiffness vs weight, aesthetic pocket style, mounting location) rather than a clear bug, DO NOT stall — register it via:
  & "{PY_EXE}" "{GATE_SCRIPT}" decisions --out-dir "{OUT_DIR}" --add --id DEC-XX --part <part> --question "<question>" --options "<optA,optB>" --auto-default "<safe_opt>" --rationale "<why>"
  and proceed cleanly using the safe `auto-default` so the user can override it at the next check-in if watching!

MANDATORY CAD RULES:
- Inspect each failing part's studio-clay contact sheet (`contact_sheet_png`) via `read_file` BEFORE editing!
- NEVER put fillets on FDM buildplate-touching edges — always use `0.50 mm` 45-deg chamfers (`tangent_chain=True`).
- Maintain `>= 1.60 mm` FDM walls and `>= 1.60 mm` radial wall around all heat-set/fastener bores.
- Preserve existing mating interfaces & bolt coordinates; DO NOT loosen locked specs or silence checks.
- After rebuilding the affected parts, verify `sc.eval_design()` reports 0 errors and return what you changed.""",
            schema=FIX_SCHEMA,
            role=f"R{rnd} CAD Fixer",
        )
        log(f"Round {rnd} Fixer updated {fix_res['fixed_parts']}: {fix_res['changes_summary']}")
        if fix_res["blocked"]:
            log("Fixer reported BLOCKED — stopping retry loop cleanly for human review.")
            break
    elif not needs_fix:
        all_clean = True
        log(f"CONVERGED in Round {rnd}! Zero math-QA blockers and all inspected parts Vision-Critic APPROVED.")

    # Step D: Always publish a non-blocking visual check-in checkpoint (`live_checkpoint.md` + staged PNGs)
    phase(f"Round {rnd}/{MAX_ROUNDS} — Publish Non-Blocking Visual Check-In")
    cp_flags = [
        f'--out-dir "{OUT_DIR}"',
        f'--artifact-dir "{ARTIFACT_DIR}"',
        f"--round {rnd}",
        f"--grace-seconds {GRACE_SECONDS}",
    ]
    if PARTS_ARG:
        cp_flags.append(f'--parts "{PARTS_ARG}"')
    if HERO_IMAGES:
        cp_flags.append(f'--hero-images "{HERO_IMAGES}"')
    await agent(
        f"""Publish the Round {rnd} non-blocking visual check-in artifact by running:
& "{PY_EXE}" "{GATE_SCRIPT}" checkpoint {" ".join(cp_flags)}
Return the single-line checkpoint summary printed by the command.""",
        schema={"type": "string"},
        role=f"R{rnd} Checkpoint Publisher",
    )

    if all_clean:
        break
    if SINGLE_ROUND_MODE:
        log(f"Single-round visual check-in complete (Round {rnd}) -> parent posts update immediately (0s wait if confident, or <= {GRACE_SECONDS}s if open decisions) before Round {rnd + 1}!")
        break
    if rnd == MAX_ROUNDS:
        log(f"Reached max_rounds={MAX_ROUNDS} with {len(needs_fix)} remaining part(s) -> escalating cleanly.")
        break

if RUN_FINAL_CRITIC and (all_clean or not SINGLE_ROUND_MODE):
    phase("Final Verification — Independent Read-Only Adversarial Critic")
    critic_summary = await agent(
        f"""Perform a concise, strictly READ-ONLY post-loop audit of `{PROJECT}` (do NOT edit any files):
1. Read `{OUT_DIR}/qa_loop_report.md` and `{OUT_DIR}/qa_state.json`.
2. Spot-check the clay sheets & rebuilt `.sc`/`.stl` metrics of any parts modified during this workflow.
3. Verify whether assembly interference / stroke checks need refreshing and report an honest GO / CONDITIONAL GO / NO_GO summary.""",
        schema={"type": "string"},
        role="Final Adversarial Auditor",
    )
    log(critic_summary)

log(f"Workflow finished | all_clean={all_clean} | escalations={final_escalations} | report={OUT_DIR}/qa_loop_report.md")
