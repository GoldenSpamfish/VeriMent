"""Thorough unit tests for Cross-Host Hooks (`env_core.agent_hooks`), Perf Telemetry &
Regression Benchmarks (`env_core.perf`), and Codebase Hygiene Auditor (`env_core.hygiene`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import pytest

from env_core import agent_hooks, hygiene, perf


REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_hardware_project(tmp_path: Path, *, with_git: bool = False) -> Path:
    proj = tmp_path / "demo_rov"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "system.yaml").write_text(
        'project:\n  id: demo_rov\n  name: "Demo ROV Mk2"\ndomain: general\n',
        encoding="utf-8",
    )
    (proj / "PROJECT_STATE.md").write_text(
        "# Demo ROV Mk2\n"
        "Phase: Phase 3 — CAD Blockout & Verification\n"
        "- [ ] Check nose fairing bolt clearance\n"
        "- [ ] Run thermal soak on ESC deck\n",
        encoding="utf-8",
    )
    (proj / "cad").mkdir(exist_ok=True)
    (proj / "cad" / "frame.sc").write_text("dummy_sc_v1", encoding="utf-8")

    if with_git:
        subprocess.run(["git", "init", "-b", "main"], cwd=str(proj), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@veriment.local"], cwd=str(proj), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Veriment Test"], cwd=str(proj), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(proj), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=str(proj), check=True, capture_output=True)
    return proj


# ==============================================================================
# 1. Cross-Host Hook Engine & Installer Tests (`env_core.agent_hooks`)
# ==============================================================================

def test_plugin_hooks_json_matches_strict_antigravity_schema() -> None:
    hooks_p = REPO_ROOT / "plugin" / "hooks.json"
    assert hooks_p.is_file(), "plugin/hooks.json must exist in repo"
    cfg = json.loads(hooks_p.read_text(encoding="utf-8"))
    assert "veriment-lifecycle" in cfg
    vc = cfg["veriment-lifecycle"]

    # Flat handler lists: SessionStart, PreInvocation, Stop
    for flat_ev in ("SessionStart", "PreInvocation", "Stop"):
        assert flat_ev in vc and isinstance(vc[flat_ev], list) and len(vc[flat_ev]) >= 1
        handler = vc[flat_ev][0]
        assert handler["type"] == "command"
        assert handler["command"].startswith("env-hooks run ")
        assert "--host antigravity" in handler["command"]
        assert "C:\\Users\\" not in handler["command"]
        assert "matcher" not in handler and "hooks" not in handler

    # Grouped matcher wrapper: PostToolUse
    assert "PostToolUse" in vc and isinstance(vc["PostToolUse"], list) and len(vc["PostToolUse"]) >= 1
    grp = vc["PostToolUse"][0]
    assert grp["matcher"] == "*"
    assert isinstance(grp["hooks"], list) and grp["hooks"][0]["type"] == "command"
    assert grp["hooks"][0]["command"].startswith("env-hooks run post-tool")
    assert "--host antigravity" in grp["hooks"][0]["command"]


def test_install_hooks_merges_without_clobbering_all_three_hosts(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    # Pre-seed existing user configs across all 3 hosts
    ag_plugin_dir = fake_home / ".gemini" / "config" / "plugins" / "veriment"
    ag_plugin_dir.mkdir(parents=True)
    (ag_plugin_dir / "hooks.json").write_text(
        json.dumps({"my-custom-lint": {"Stop": [{"type": "command", "command": "echo keep"}]}}, indent=2),
        encoding="utf-8",
    )

    claude_dir = fake_home / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet",
                "permissions": {"allow": ["Bash(pytest:*)"]},
                "hooks": {
                    "PostToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo existing-user-hook"}]}
                    ]
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    codex_dir = fake_home / ".codex"
    codex_dir.mkdir(parents=True)
    (codex_dir / "hooks.json").write_text(
        json.dumps(
            {
                "Stop": [{"hooks": [{"type": "command", "command": "echo existing-codex-stop"}]}],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Dry-run should not mutate files
    dry = agent_hooks.install_hooks(scope="global", home_override=fake_home, dry_run=True, python_cmd="python")
    assert dry["dry_run"] is True
    assert all(t["action"] == "would_update" for t in dry["targets"])
    assert "veriment-lifecycle" not in json.loads((ag_plugin_dir / "hooks.json").read_text(encoding="utf-8"))

    # Real merge install + repeat install (idempotency check!)
    res1 = agent_hooks.install_hooks(scope="global", home_override=fake_home, dry_run=False, python_cmd="python")
    res2 = agent_hooks.install_hooks(scope="global", home_override=fake_home, dry_run=False, python_cmd="python")
    assert len(res1["targets"]) == 3
    assert len(res2["targets"]) == 3

    # 1. Antigravity preserved user hook & added veriment-lifecycle
    ag_cfg = json.loads((ag_plugin_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "my-custom-lint" in ag_cfg
    assert set(ag_cfg["veriment-lifecycle"].keys()) == {"SessionStart", "PreInvocation", "PostToolUse", "Stop"}

    # 2. Claude preserved top-level settings & existing PostToolUse hook, zero duplicates on reinstall
    cl_cfg = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
    assert cl_cfg["model"] == "claude-sonnet"
    assert cl_cfg["permissions"] == {"allow": ["Bash(pytest:*)"]}
    assert set(cl_cfg["hooks"].keys()) == {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}
    post_cmds = [g["hooks"][0]["command"] for g in cl_cfg["hooks"]["PostToolUse"]]
    assert "echo existing-user-hook" in post_cmds
    assert sum("env_core.agent_hooks" in c for c in post_cmds) == 1

    # 3. Codex reads events only under "hooks"; events an older version left at the top level are moved there
    cx_cfg = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    assert set(cx_cfg.keys()) == {"hooks"}
    cx_cfg = cx_cfg["hooks"]
    assert set(cx_cfg.keys()) == {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}
    stop_cmds = [g["hooks"][0]["command"] for g in cx_cfg["Stop"]]
    assert "echo existing-codex-stop" in stop_cmds
    assert sum("env_core.agent_hooks" in c for c in stop_cmds) == 1

    # Validate Codex & Claude PostToolUse matchers compile cleanly with re.compile()
    cx_matcher = cx_cfg["PostToolUse"][-1]["matcher"]
    assert cx_matcher == ".*"
    assert re.compile(cx_matcher).search("run_command") is not None
    cl_matcher = cl_cfg["hooks"]["PostToolUse"][-1]["matcher"]
    assert cl_matcher == ".*"
    assert re.compile(cl_matcher).search("Edit") is not None

    # Default install (no python_cmd override) resolves concrete env-hooks or sys.executable (never bare `python`)
    proj_dir = tmp_path / "proj_scope"
    proj_dir.mkdir()
    p_res = agent_hooks.install_hooks(scope="project", project_root=proj_dir)
    assert (proj_dir / ".agents" / "hooks.json").is_file()
    assert (proj_dir / ".claude" / "settings.json").is_file()
    assert (proj_dir / ".codex" / "hooks.json").is_file()
    assert len(p_res["targets"]) == 3
    proj_codex = json.loads((proj_dir / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    cmd_str = proj_codex["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert not cmd_str.startswith("python -m "), f"Project install must not emit bare `python`: {cmd_str}"
    assert (str(Path(sys.executable).parent) in cmd_str) or (str(Path(sys.executable).resolve().parent) in cmd_str) or ("env-hooks" in cmd_str)


def test_session_start_all_three_hosts_and_registry(tmp_path: Path) -> None:
    proj = _make_hardware_project(tmp_path, with_git=True)
    vhome = tmp_path / "veriment_home"
    live_dir = agent_hooks.resolve_project_live_dir(proj)
    assert live_dir == (proj / ".git" / "veriment_live").resolve()

    # Pre-seed a peer active chat and previous handoff
    (live_dir / "chats").mkdir(parents=True, exist_ok=True)
    (live_dir / "chats" / "peer_elec.json").write_text(
        json.dumps(
            {
                "id": "peer_elec",
                "host": "claude",
                "discipline": "electronics",
                "status": "running",
                "now": "Routing ESC power bus",
                "updated_ts": time.time(),
            }
        ),
        encoding="utf-8",
    )
    (live_dir / "handoff.json").write_text(
        json.dumps({"updated_at": "2026-12-23T04:00:00Z", "summary": "Frame blockout approved"}),
        encoding="utf-8",
    )

    # Antigravity strict protojson camelCase schema
    out_ag = agent_hooks.run_hook_event(
        "session-start",
        "antigravity",
        {"cwd": str(proj), "conversationId": "conv-ag-1"},
        veriment_home=vhome,
    )
    assert list(out_ag.keys()) == ["injectSteps"]
    assert len(out_ag["injectSteps"]) == 1
    assert list(out_ag["injectSteps"][0].keys()) == ["systemMessage"]
    msg_ag = out_ag["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Demo ROV Mk2" in msg_ag
    assert "env-workbench" in msg_ag and "env-grade" in msg_ag and "agcad-collab" in msg_ag and "PROMOTION_QUEUE.md" in msg_ag
    assert "Frame blockout approved" in msg_ag
    assert "claude/electronics" in msg_ag
    assert "You are at Requirements" in msg_ag and "env-folders guide" in msg_ag
    assert len(msg_ag.splitlines()) <= 16

    # Claude Code strict schema
    out_cl = agent_hooks.run_hook_event(
        "session-start",
        "claude",
        {"cwd": str(proj), "session_id": "sess-cl-1"},
        veriment_home=vhome,
    )
    assert list(out_cl.keys()) == ["hookSpecificOutput"]
    assert out_cl["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Demo ROV Mk2" in out_cl["hookSpecificOutput"]["additionalContext"]

    # Codex strict schema
    out_cx = agent_hooks.run_hook_event(
        "session-start",
        "codex",
        {"cwd": str(proj), "session_id": "sess-cx-1"},
        veriment_home=vhome,
    )
    assert out_cx["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Demo ROV Mk2" in out_cx["hookSpecificOutput"]["additionalContext"]

    # Project registered in <veriment_home>/projects.json
    reg = json.loads((vhome / "projects.json").read_text(encoding="utf-8"))
    assert any(p["id"] == "demo_rov_mk2" for p in reg["projects"])

    # Non-hardware workspace returns empty {}
    non_hw = tmp_path / "plain_notes"
    non_hw.mkdir()
    assert agent_hooks.run_hook_event("session-start", "antigravity", {"cwd": str(non_hw)}, veriment_home=vhome) == {}


def test_steer_single_consume_and_pre_invocation_post_tool_silence(tmp_path: Path) -> None:
    proj = _make_hardware_project(tmp_path, with_git=False)
    live_dir = agent_hooks.resolve_project_live_dir(proj)
    assert live_dir == (proj / ".veriment" / "live").resolve()

    # With NO steer notes, pre-invocation & post-tool stay silent ({}) and update chat presence!
    t0 = time.perf_counter()
    assert agent_hooks.run_hook_event("pre-invocation", "antigravity", {"cwd": str(proj), "conversationId": "c1", "invocationNum": 2}) == {}
    dt_ms = (time.perf_counter() - t0) * 1000.0
    assert dt_ms < 25.0, f"pre-invocation critical path too slow: {dt_ms:.2f} ms"

    chat_file = live_dir / "chats" / "c1.json"
    assert chat_file.is_file()
    chat_data = json.loads(chat_file.read_text(encoding="utf-8"))
    assert chat_data["host"] == "antigravity"
    assert chat_data["status"] == "running"
    assert "updated_at" in chat_data

    # Drop a live steer note!
    steer_dir = live_dir / "steer"
    steer_dir.mkdir(parents=True, exist_ok=True)
    steer_file = steer_dir / "001_user.json"
    steer_file.write_text(
        json.dumps({"message": "Increase bulkhead thickness to 4mm", "body": "Bulkhead_A"}),
        encoding="utf-8",
    )

    # On Antigravity, post-tool returns {} and leaves steer note for the immediately following pre-invocation!
    out_ag_post = agent_hooks.run_hook_event(
        "post-tool",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c1", "toolCall": {"name": "edit_file", "args": {"Path": "cad/frame.sc"}}},
    )
    assert out_ag_post == {}
    assert steer_file.is_file(), "Antigravity post-tool must not swallow steer note before pre-invocation"

    # Antigravity pre-invocation atomically moves steer -> steer/consumed/ and injects ONCE!
    out_ag_pre = agent_hooks.run_hook_event(
        "pre-invocation",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c1", "invocationNum": 3},
    )
    assert list(out_ag_pre.keys()) == ["injectSteps"]
    injected = out_ag_pre["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "USER LIVE STEER NOTE:" in injected
    assert "Increase bulkhead thickness to 4mm" in injected
    assert not steer_file.exists()
    assert (steer_dir / "consumed" / "001_user.json").is_file()

    # Second pre-invocation sees ZERO steer notes -> returns {} (never double-injects!)
    assert agent_hooks.run_hook_event("pre-invocation", "antigravity", {"cwd": str(proj), "conversationId": "c1", "invocationNum": 4}) == {}

    # On Claude & Codex, post-tool consumes steer notes and returns PostToolUse hookSpecificOutput!
    (steer_dir / "002_claude.json").write_text(json.dumps({"message": "Use M4 titanium bolts"}), encoding="utf-8")
    out_cl_post = agent_hooks.run_hook_event(
        "post-tool",
        "claude",
        {"cwd": str(proj), "session_id": "cl1", "tool_name": "Edit", "tool_input": {"file_path": "cad/frame.sc"}},
    )
    assert out_cl_post["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "USER LIVE STEER NOTE: Use M4 titanium bolts" in out_cl_post["hookSpecificOutput"]["additionalContext"]
    assert (steer_dir / "consumed" / "002_claude.json").is_file()

    (steer_dir / "003_codex.json").write_text(json.dumps({"message": "Check O-ring squeeze"}), encoding="utf-8")
    out_cx_post = agent_hooks.run_hook_event(
        "post-tool",
        "codex",
        {"cwd": str(proj), "session_id": "cx1", "tool_name": "shell", "tool_input": {"command": "ls"}},
    )
    assert out_cx_post["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "USER LIVE STEER NOTE: Check O-ring squeeze" in out_cx_post["hookSpecificOutput"]["additionalContext"]


def test_stop_gate_blocks_once_and_guards_continuation_loop(tmp_path: Path) -> None:
    proj = _make_hardware_project(tmp_path, with_git=True)
    live_dir = agent_hooks.resolve_project_live_dir(proj)

    # Clean repo -> Stop allows immediately and writes handoff.json
    assert agent_hooks.run_hook_event("stop", "antigravity", {"cwd": str(proj), "conversationId": "c-stop"}) == {}
    assert (live_dir / "handoff.json").is_file()

    # Modify a hardware CAD file with ZERO verification -> Stop blocks ONCE per host schema!
    (proj / "cad" / "frame.sc").write_text("dummy_sc_v2_modified", encoding="utf-8")

    blk_ag = agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c-stop-ag", "continuationActive": False, "terminationReason": "NO_TOOL_CALL"},
    )
    assert list(blk_ag.keys()) == ["decision", "reason"]
    assert blk_ag["decision"] == "continue"
    assert "frame.sc" in blk_ag["reason"]

    blk_cl = agent_hooks.run_hook_event(
        "stop",
        "claude",
        {"cwd": str(proj), "session_id": "c-stop-cl", "stop_hook_active": False},
    )
    assert blk_cl["decision"] == "block"

    blk_cx = agent_hooks.run_hook_event(
        "stop",
        "codex",
        {"cwd": str(proj), "session_id": "c-stop-cx", "stop_hook_active": False},
    )
    assert blk_cx["decision"] == "block"

    # Anti-loop guard: continuationActive=True / stop_hook_active=True MUST ALWAYS allow stop ({})!
    assert agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c-stop-fresh1", "continuationActive": True},
    ) == {}
    assert agent_hooks.run_hook_event(
        "stop",
        "claude",
        {"cwd": str(proj), "session_id": "c-stop-fresh2", "stop_hook_active": True},
    ) == {}

    # User cancellation on Antigravity must also never block
    assert agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c-stop-cancel", "terminationReason": "USER_CANCELED"},
    ) == {}

    # Once a verification tool runs AFTER the edit via post-tool, Stop allows cleanly!
    agent_hooks.run_hook_event(
        "post-tool",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c-stop-ver", "toolCall": {"name": "run_command", "args": {"CommandLine": "env-grade system.yaml"}}},
    )
    assert agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": "c-stop-ver", "continuationActive": False},
    ) == {}
    handoff = json.loads((live_dir / "handoff.json").read_text(encoding="utf-8"))
    assert handoff["verified_recent"] is True


def test_crit03_ui_steer_broadcast_targets_and_pick_only_flags(tmp_path: Path) -> None:
    """Broadcast UI targets ('', '3d', '2d', 'build', 'decisions', None) & pick-only 3D flags
    must be delivered to UUID conversations without dropping empty-message picks.
    """
    proj = _make_hardware_project(tmp_path, with_git=False)
    live_dir = agent_hooks.resolve_project_live_dir(proj)
    steer_dir = live_dir / "steer"
    steer_dir.mkdir(parents=True, exist_ok=True)
    uuid_conv = "ec33ebf9-0cba-4100-8142-c61503f6c587"

    # 1. Pick-only 3D flag with target_chat="3d" and EMPTY message -> must NOT be dropped!
    (steer_dir / "001_pick_only.json").write_text(
        json.dumps(
            {
                "action": "flag",
                "message": "",
                "target_chat": "3d",
                "pick": {
                    "body": "Q1_LGantry_Box",
                    "xyz_mm": [1, 2, 3],
                    "defect": "thin_wall",
                    "step": 4,
                    "pin": "J2.3",
                },
            }
        ),
        encoding="utf-8",
    )
    # 2. Broadcast empty target_chat="" with pick + message
    (steer_dir / "002_broadcast_empty.json").write_text(
        json.dumps(
            {
                "action": "steer",
                "message": "Chamfer bottom edge 0.5mm",
                "target_chat": "",
                "pick": {"body": "Q1_LGantry_Box", "xyz_mm": [1.5, 2.25, 3.0]},
            }
        ),
        encoding="utf-8",
    )
    # 3. Specific non-matching chat ID -> MUST remain pending for that chat!
    (steer_dir / "003_other_chat.json").write_text(
        json.dumps({"message": "Only for electronics chat", "target_chat": "other-chat-uuid-999"}),
        encoding="utf-8",
    )

    out = agent_hooks.run_hook_event(
        "pre-invocation",
        "antigravity",
        {"cwd": str(proj), "conversationId": uuid_conv, "invocationNum": 1},
    )
    assert "injectSteps" in out
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "USER LIVE STEER NOTE:" in msg
    assert "body=Q1_LGantry_Box" in msg
    assert "xyz_mm=[1, 2, 3]" in msg
    assert "defect=thin_wall" in msg
    assert "step=4" in msg
    assert "pin=J2.3" in msg
    assert "action=flag" in msg
    assert "Chamfer bottom edge 0.5mm" in msg
    assert "Only for electronics chat" not in msg

    assert (steer_dir / "consumed" / "001_pick_only.json").is_file()
    assert (steer_dir / "consumed" / "002_broadcast_empty.json").is_file()
    assert (steer_dir / "003_other_chat.json").is_file(), "Targeted note for another chat must stay pending"


def test_crit03_concurrent_multithread_steer_consume_exactly_once(tmp_path: Path) -> None:
    """Concurrent Windows threads racing to consume steer notes deliver each note EXACTLY ONCE."""
    proj = _make_hardware_project(tmp_path, with_git=False)
    live_dir = agent_hooks.resolve_project_live_dir(proj)
    steer_dir = live_dir / "steer"
    steer_dir.mkdir(parents=True, exist_ok=True)

    n_notes = 8
    for i in range(n_notes):
        (steer_dir / f"note_{i:03d}.json").write_text(
            json.dumps({"target_chat": "3d", "message": f"TOKEN_{i}", "pick": {"body": f"Body_{i}", "xyz_mm": [i, 0, 0]}}),
            encoding="utf-8",
        )

    n_threads = 12
    barrier = threading.Barrier(n_threads)
    results: list[list[str]] = [[] for _ in range(n_threads)]

    def _worker(tid: int) -> None:
        barrier.wait()
        results[tid] = agent_hooks._consume_steer_notes(live_dir, conv_id=f"uuid-thread-{tid}")

    threads = [threading.Thread(target=_worker, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    flat = [item for sub in results for item in sub]
    assert len(flat) == n_notes, f"Expected exact-once {n_notes} deliveries, got {len(flat)}: {flat}"
    tokens = {f"TOKEN_{i}" for i in range(n_notes)}
    delivered_tokens = {tok for tok in tokens if any(tok in s for s in flat)}
    assert delivered_tokens == tokens
    remaining = [p for p in steer_dir.iterdir() if p.is_file() and p.suffix == ".json"]
    assert remaining == []


def test_maj04_stop_gate_mtime_freshness_file_latch_and_preexisting_dirty(tmp_path: Path) -> None:
    """Verify MAJ-04 Stop-gate guarantees:
    (a) Blocks when .sc is edited AFTER a recent verification (even 10s ago).
    (b) Second consecutive Stop without host continuationActive is allowed via per-conv_id file latch.
    (c) Pre-existing dirty .sc older than session started_ts does NOT cause a false Stop block.
    """
    proj = _make_hardware_project(tmp_path, with_git=True)
    live_dir = agent_hooks.resolve_project_live_dir(proj)
    sc_file = proj / "cad" / "frame.sc"
    now = time.time()

    # (a) Verification ran 10s ago, then frame.sc was edited 2s ago -> MUST BLOCK!
    ver_file = live_dir / "last_verified.json"
    ver_file.parent.mkdir(parents=True, exist_ok=True)
    ver_file.write_text(json.dumps({"tool": "env-grade", "verified_ts": now - 10.0}), encoding="utf-8")
    os.utime(ver_file, (now - 10.0, now - 10.0))

    sc_file.write_text("dummy_sc_edited_after_verify", encoding="utf-8")
    os.utime(sc_file, (now - 2.0, now - 2.0))

    cid_a = "conv-latch-test"
    blk1 = agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": cid_a},
    )
    assert blk1.get("decision") == "continue", f"Expected Stop block after post-verify .sc edit, got {blk1}"

    # (b) Second consecutive Stop on SAME conv_id with NO host continuationActive flag -> ALLOWED via file latch!
    allow2 = agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": cid_a},
    )
    assert allow2 == {}, f"Expected per-conv_id file latch to allow second Stop without loop, got {allow2}"

    # Newer edit to frame.sc (higher mtime) re-arms the Stop gate for the same conv_id!
    sc_file.write_text("dummy_sc_edited_again", encoding="utf-8")
    os.utime(sc_file, (now + 5.0, now + 5.0))
    blk3 = agent_hooks.run_hook_event(
        "stop",
        "antigravity",
        {"cwd": str(proj), "conversationId": cid_a},
    )
    assert blk3.get("decision") == "continue", "Newer hardware edit should re-arm Stop gate"

    # (c) Pre-existing dirty .sc modified BEFORE SessionStart (older than started_ts - 2s) -> NO false block!
    os.utime(sc_file, (now - 300.0, now - 300.0))
    cid_c = "conv-preexisting-dirty"
    agent_hooks.run_hook_event(
        "session-start",
        "claude",
        {"cwd": str(proj), "session_id": cid_c},
        veriment_home=tmp_path / "vh_c",
    )
    allow_dirty = agent_hooks.run_hook_event(
        "stop",
        "claude",
        {"cwd": str(proj), "session_id": cid_c},
    )
    assert allow_dirty == {}, f"Pre-existing dirty file from prior session must not trigger false Stop block: {allow_dirty}"


def test_agent_hooks_cli_stdin_stdout_roundtrip(tmp_path: Path) -> None:
    proj = _make_hardware_project(tmp_path, with_git=False)
    payload = json.dumps({"cwd": str(proj), "conversationId": "cli-test-1"})
    proc = subprocess.run(
        [sys.executable, "-m", "env_core.agent_hooks", "run", "session-start", "--host", "antigravity"],
        input=payload,
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env={**os.environ, "VERIMENT_HOME": str(tmp_path / "vh")},
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout.strip())
    assert "injectSteps" in parsed


# ==============================================================================
# 2. Perf Telemetry & Regression Benchmarks Tests (`env_core.perf`)
# ==============================================================================

def test_perf_telemetry_overhead_disable_and_leaderboard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tel_p = tmp_path / "perf_telemetry.jsonl"
    monkeypatch.delenv("VERIMENT_PERF_DISABLE", raising=False)

    # Warm up open handle, then measure hot-path overhead (< 0.05 ms/call target; allow 0.15 ms CI headroom)
    assert perf.record_perf("warmup", 0.1, telemetry_path=tel_p) is True
    n_calls = 400
    t0 = time.perf_counter()
    for i in range(n_calls):
        perf.record_perf("cad.pack", 1.0 + (i % 10), telemetry_path=tel_p, step=i)
    avg_ms = (time.perf_counter() - t0) * 1000.0 / n_calls
    assert avg_ms < 0.15, f"record_perf overhead too high: {avg_ms:.4f} ms/call"

    with perf.timed_stage("fea.solve", telemetry_path=tel_p, mesh="coarse") as info:
        time.sleep(0.005)
    assert info["elapsed_ms"] >= 3.0

    # Leaderboard ranks stages by total_ms descending with p50/p95/max
    summary = perf.summarize_telemetry(tel_p, top_n=5)
    assert summary["total_records"] == n_calls + 2
    assert summary["leaderboard"][0]["stage"] == "cad.pack"
    assert summary["leaderboard"][0]["count"] == n_calls
    assert summary["leaderboard"][0]["p50_ms"] > 0
    assert summary["leaderboard"][0]["p95_ms"] >= summary["leaderboard"][0]["p50_ms"]
    assert summary["leaderboard"][0]["max_ms"] >= summary["leaderboard"][0]["p95_ms"]

    # VERIMENT_PERF_DISABLE=1 disables writes cleanly
    monkeypatch.setenv("VERIMENT_PERF_DISABLE", "1")
    assert perf.record_perf("disabled.stage", 99.0, telemetry_path=tel_p) is False
    summary2 = perf.summarize_telemetry(tel_p, top_n=10)
    assert summary2["total_records"] == n_calls + 2
    assert not any(r["stage"] == "disabled.stage" for r in summary2["leaderboard"])

    perf.close_telemetry(tel_p)


def test_run_benchmarks_passes_all_budgets_under_5s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIMENT_PERF_DISABLE", "1")
    rep = perf.run_benchmarks(enforce_budgets=True, print_report=False)
    assert rep["passed"] is True, f"Benchmark failed: {json.dumps(rep, indent=2)}"
    assert rep["total_elapsed_ms"] < 5000.0
    ids = {b["id"] for b in rep["benchmarks"]}
    assert {
        "tier_a_20body",
        "tier_b_cold",
        "tier_b_incremental",
        "qem_decimate",
        "scene_pack_cached_gzip",
        "review_app_html_size",
    }.issubset(ids)
    size_row = next(b for b in rep["benchmarks"] if b["id"] == "review_app_html_size")
    assert size_row["metric_value"] < 1_048_576


# ==============================================================================
# 3. Codebase Hygiene & Anti-Bloat Auditor Tests (`env_core.hygiene`)
# ==============================================================================

def test_hygiene_audit_catches_all_five_defect_classes_in_synthetic_repo(tmp_path: Path) -> None:
    repo = tmp_path / "fake_repo"
    (repo / "env_core" / "assets").mkdir(parents=True)
    (repo / "solvers").mkdir(parents=True)
    (repo / "plugin" / "skills" / "demo").mkdir(parents=True)
    (repo / ".claude" / "skills" / "demo").mkdir(parents=True)
    (repo / "templates").mkdir(parents=True)

    # 1. Leak: hardcoded C:\Users\Alice + private project names (docs/tests excluded!)
    (repo / "solvers" / "leaky.py").write_text(
        'PATH = r"C:\\Users\\Alice\\cad\\part.sc"\n'
        'PROJ_A = "Quadrinator"\n'
        'PROJ_B = "SquidROV"\n'
        'import numpy as np, tempfile\n'
        'def bad_loaders(p):\n'
        '    d = np.load(p)\n'
        '    fd, tmp = tempfile.mkstemp()\n'
        '    return d, tmp\n',
        encoding="utf-8",
    )
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text("C:\\Users\\Alice\\Quadrinator\\SquidROV", encoding="utf-8")

    # 2. Bundle bloat + external <script src=> in MCP App template
    (repo / "env_core" / "review_app.html").write_text(
        '<!doctype html><script src="https://cdn.example.com/app.js"></script>'
        '<!--__VERIMENT_3D_VIEWER__-->',
        encoding="utf-8",
    )
    (repo / "env_core" / "assets" / "three_viewer.min.js").write_bytes(b"x" * 1_100_000)

    # 3. Skill drift between plugin/skills and .claude/skills
    (repo / "plugin" / "skills" / "demo" / "SKILL.md").write_text("v2 skill", encoding="utf-8")
    (repo / ".claude" / "skills" / "demo" / "SKILL.md").write_text("v1 skill", encoding="utf-8")

    # 4. Orphaned HTML file
    (repo / "templates" / "orphan_unused.html").write_text("<html><body>orphan</body></html>\n", encoding="utf-8")

    # 5. Syntax error in env_core
    (repo / "env_core" / "broken_syntax.py").write_text("def oops(:\n    pass\n", encoding="utf-8")

    rep = hygiene.run_hygiene_audit(repo)
    assert rep["status"] == "FAIL"
    by_id = rep["checks_by_id"]

    # Check 1 caught all 3 leaks and ignored docs/
    leaks = by_id["personal_path_leaks"]
    assert leaks["status"] == "FAIL"
    leak_pats = {f["pattern"] for f in leaks["findings"]}
    assert leak_pats == {"windows_user_path", "private_project_quadrinator", "private_project_squidrov"}
    assert all(not f["file"].startswith("docs/") for f in leaks["findings"])

    # Check 2 caught size budget > 1 MiB and external script src
    bnd = by_id["bundled_html_js_budgets"]
    assert bnd["status"] == "FAIL"
    bnd_codes = {f["code"] for f in bnd["findings"]}
    assert {"BUNDLE_SIZE_EXCEEDED", "EXTERNAL_SCRIPT_SRC"}.issubset(bnd_codes)

    # Check 3 caught skill drift
    sk = by_id["skill_rule_parity"]
    assert sk["status"] == "FAIL"
    assert any("DRIFTED" in d for d in sk["diffs"])

    # Check 4 caught orphan HTML
    inv = by_id["html_template_inventory"]
    assert "templates/orphan_unused.html" in inv["orphans"]

    # Check 5 caught syntax error + unclosed np.load + leaking mkstemp
    ast_chk = by_id["python_syntax_and_leaks"]
    assert ast_chk["status"] == "FAIL"
    assert len(ast_chk["syntax_errors"]) == 1
    res_codes = {f["code"] for f in ast_chk["resource_findings"]}
    assert {"UNCLOSED_NP_LOAD", "TEMPFILE_LEAK_RISK"}.issubset(res_codes)


def test_hygiene_audit_clean_repo_passes_and_real_repo_checks(tmp_path: Path) -> None:
    # Clean synthetic repo passes 100%
    clean = tmp_path / "clean_repo"
    (clean / "env_core").mkdir(parents=True)
    (clean / "solvers").mkdir(parents=True)
    (clean / "plugin" / "skills" / "ok").mkdir(parents=True)
    (clean / ".claude" / "skills" / "ok").mkdir(parents=True)
    (clean / "plugin" / "skills" / "ok" / "SKILL.md").write_text("same", encoding="utf-8")
    (clean / ".claude" / "skills" / "ok" / "SKILL.md").write_text("same", encoding="utf-8")
    (clean / "env_core" / "review_app.html").write_text("<html><body>clean</body></html>\n", encoding="utf-8")
    (clean / "env_core" / "loader.py").write_text(
        'TPL = "review_app.html"\n'
        'import numpy as np\n'
        'def ok_load(p):\n'
        '    with np.load(p) as d:\n'
        '        return d["v"]\n',
        encoding="utf-8",
    )
    rep_clean = hygiene.run_hygiene_audit(clean)
    assert rep_clean["status"] == "PASS", json.dumps(rep_clean, indent=2)

    # Real Veriment repo: verify bundle size < 1 MiB, skill parity PASS, and 0 Python syntax errors
    rep_real = hygiene.run_hygiene_audit(REPO_ROOT)
    assert rep_real["checks_by_id"]["bundled_html_js_budgets"]["status"] == "PASS"
    assert rep_real["checks_by_id"]["skill_rule_parity"]["status"] == "PASS"
    assert len(rep_real["checks_by_id"]["python_syntax_and_leaks"]["syntax_errors"]) == 0
