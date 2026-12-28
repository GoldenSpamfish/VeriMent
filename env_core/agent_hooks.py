"""Universal Cross-Host Agent Lifecycle Hook Engine & Installer (`env_core.agent_hooks`).

Works identically across **Antigravity**, **Claude Code**, and **OpenAI Codex** with:
  - ZERO API keys and ZERO LLM token overhead on hot paths
  - Stdlib-only top-level imports for sub-25 ms critical-path execution
  - Strict host-specific output schemas:
      * Antigravity: strict protojson camelCase (`injectSteps`, `decision: "continue"`)
      * Claude Code: `hookSpecificOutput` (`hookEventName`, `additionalContext`) / `decision: "block"`
      * OpenAI Codex: same as Claude Code
  - Shared atomic live directory (`<git-common-dir>/veriment_live/`, fallback `<project>/.veriment/live/`)
    for multi-chat presence (`chats/*.json`), single-consume mid-turn user steering (`steer/*.json`),
    and clean session handoffs (`handoff.json`).

CLI:
    env-hooks install [--global | --project [DIR]] [--hosts antigravity claude codex] [--dry-run]
    env-hooks run <session-start|pre-invocation|user-prompt|post-tool|stop> --host <antigravity|claude|codex>
    env-hooks status [--cwd DIR]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


SUPPORTED_HOSTS: Tuple[str, ...] = ("antigravity", "claude", "codex")
ANTIGRAVITY_HOOK_NAME = "veriment-lifecycle"
VERIMENT_HOOK_MARKER = "env_core.agent_hooks"
VERIMENT_CLI_MARKER = "env-hooks"
RECENT_VERIFY_WINDOW_S = 600.0  # 10 minutes
ACTIVE_CHAT_WINDOW_S = 7200.0   # 2 hours
STOP_LATCH_WINDOW_S = 120.0     # 2 minutes anti-loop latch without newer hw edits

# Generic UI tab / panel targets treated as broadcast (picked up by any active conv_id UUID)
_HOST_LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
MAX_INJECT_CHARS = 8000  # Codex keeps about 2,500 tokens of a hook message, Claude Code 10,000 characters

_BROADCAST_TARGETS = {"", "all", "default", "3d", "2d", "build", "decisions"}

_EVENT_ALIASES: Dict[str, str] = {
    "session-start": "session-start",
    "sessionstart": "session-start",
    "session_start": "session-start",
    "pre-invocation": "pre-invocation",
    "preinvocation": "pre-invocation",
    "pre_invocation": "pre-invocation",
    "post-tool": "post-tool",
    "posttooluse": "post-tool",
    "post_tool": "post-tool",
    "post_tool_use": "post-tool",
    "user-prompt": "user-prompt",
    "userpromptsubmit": "user-prompt",
    "stop": "stop",
}

_HARDWARE_FILE_EXTS = {
    ".sc",
    ".kicad_pcb",
    ".kicad_sch",
    ".kicad_pro",
    ".step",
    ".stp",
}

_HARDWARE_FILENAMES = {
    "system.yaml",
    "parts.yaml",
    "assembly.yaml",
    "interfaces.yaml",
}

_READ_ONLY_TOOLS = {
    "read_file",
    "read",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "grep",
    "grep_search",
    "ripgrep",
    "glob",
    "find_by_name",
    "list_dir",
    "ls",
    "search_web",
    "websearch",
    "webfetch",
    "list_resources",
    "read_resource",
    "list_plugin_accounts",
    "update_focus",
    "manage_task",
}

_EXEC_TOOL_NAMES = {
    "run_command",
    "bash",
    "shell",
    "exec",
    "terminal",
    "execute_command",
    "powershell",
    "cmd",
    "command_status",
}

_VERIFY_MCP_TOOLS = {
    "open_review_summary",
    "open_review_pane",
    "publish_scene3d",
}

_VERIFY_TOOL_HINTS = (
    "env-grade",
    "env-tolerance",
    "env-fea",
    "env-cfd",
    "env-cad-gate",
    "env-visual-qa",
    "env-build",
    "env-pcb-check",
    "env-pcb-export",
    "env-reqs",
    "env-view",
    "env-make",
    "env-emissions",
    "env-sitl",
    "env-snapshot",
    "env-validate",
    "multi_agent_icd",
    "agcad-verify",
    "agcad-dfm",
    "agcad-fea",
    "agcad-retention",
    "agcad-sketch-audit",
    "agcad-wiring-lint",
    "open_review_summary",
    "open_review_pane",
    "pytest",
    "build_cad_scene",
    "publish_scene3d",
)

_HOOK_ERROR_LOG_MAX_BYTES = 262_144  # 256 KiB cap for hook_errors.log

_NON_NORMAL_STOP_REASONS = {
    "USER_CANCELED",
    "ERROR",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
    "TERMINAL_CUSTOM_HOOK",
    "INJECTED_RESPONSE",
}


# ---------------------------------------------------------------------------
# Lightweight Stdlib Helpers (Zero Circular Imports, Sub-ms Fast Paths)
# ---------------------------------------------------------------------------

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_id(raw: str, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._")
    return cleaned[:64] or fallback


def _get_veriment_home(home_override: Optional[str | Path] = None) -> Path:
    """Resolve `<veriment_home>` respecting `VERIMENT_HOME` unless `home_override` is given."""
    if home_override is not None:
        return (Path(home_override).expanduser().resolve() / ".veriment")
    override = os.environ.get("VERIMENT_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".veriment").resolve()


def _atomic_write_json(path: Path, data: Any, *, indent: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
    text = json.dumps(data, ensure_ascii=False, indent=indent)
    if indent is not None:
        text += "\n"
    try:
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt >= 5:
                    raise
                time.sleep(0.005 * (attempt + 1))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json_safe(path: Path, default: Any = None) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _resolve_git_common_dir(start_dir: Path) -> Optional[Path]:
    """Resolve `<git-common-dir>` quickly without circular imports.

    Uses a pure-Python `.git` / worktree `commondir` fast path (<0.3 ms) and falls back
    to `git rev-parse --git-common-dir` if the git layout is non-standard.
    """
    cur = start_dir.resolve()
    if cur.is_file():
        cur = cur.parent

    found_dotgit: Optional[Path] = None
    for candidate in (cur, *cur.parents):
        dg = candidate / ".git"
        if dg.is_dir():
            return dg.resolve()
        if dg.is_file():
            found_dotgit = dg
            try:
                raw = dg.read_text(encoding="utf-8", errors="ignore").strip()
                m = re.match(r"^gitdir:\s*(.+)$", raw, flags=re.IGNORECASE)
                if m:
                    gitdir = Path(m.group(1).strip())
                    if not gitdir.is_absolute():
                        gitdir = (dg.parent / gitdir).resolve()
                    else:
                        gitdir = gitdir.resolve()
                    cd_file = gitdir / "commondir"
                    if cd_file.is_file():
                        rel = cd_file.read_text(encoding="utf-8", errors="ignore").strip()
                        if rel:
                            common = Path(rel)
                            if not common.is_absolute():
                                common = (gitdir / common).resolve()
                            if common.is_dir():
                                return common
                    if gitdir.is_dir():
                        return gitdir
            except Exception:
                break
            break

    if found_dotgit is not None and shutil.which("git"):
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=str(cur),
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if proc.returncode == 0:
                out = proc.stdout.strip()
                if out:
                    p = Path(out)
                    if not p.is_absolute():
                        p = (cur / p).resolve()
                    return p
        except Exception:
            pass
    return None


def _resolve_git_toplevel(start_dir: Path) -> Optional[Path]:
    cur = start_dir.resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def resolve_project_live_dir(project_root: str | Path) -> Path:
    """Resolve `<git-common-dir>/veriment_live/` (fallback `<project>/.veriment/live/`)."""
    root = Path(project_root).expanduser().resolve()
    if root.is_file():
        root = root.parent
    common_dir = _resolve_git_common_dir(root)
    if common_dir is not None:
        return (common_dir / "veriment_live").resolve()
    return (root / ".veriment" / "live").resolve()


def detect_hardware_workspace(cwd: str | Path) -> Optional[Dict[str, Any]]:
    """Detect whether `cwd` (or its git repo root) is a Veriment hardware workspace.

    Checks shallowly (<1 ms) for `system.yaml`, `PROJECT_STATE.md`, `.sc`, or `.kicad_pcb`.
    Returns a metadata dict if detected, otherwise `None`.
    """
    start = Path(cwd).expanduser().resolve()
    if start.is_file():
        start = start.parent
    if not start.exists():
        return None

    git_root = _resolve_git_toplevel(start)
    candidates: List[Path] = [start]
    if git_root is not None and git_root != start:
        candidates.append(git_root)

    for root in candidates:
        markers: List[str] = []
        sys_yaml = root / "system.yaml"
        ps_md = root / "PROJECT_STATE.md"
        if sys_yaml.is_file():
            markers.append("system.yaml")
        if ps_md.is_file():
            markers.append("PROJECT_STATE.md")

        # Shallow scan of root + conventional hardware folders for .sc / .kicad_pcb
        scan_dirs = [root]
        for sub in ("cad", "eda", "pcb", "hardware", "mechanical", "electronics"):
            sp = root / sub
            if sp.is_dir():
                scan_dirs.append(sp)

        has_sc = False
        has_kicad = False
        for d in scan_dirs:
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        if not entry.is_file():
                            continue
                        lname = entry.name.lower()
                        if lname.endswith(".sc"):
                            has_sc = True
                        elif lname.endswith(".kicad_pcb") or lname.endswith(".kicad_pro"):
                            has_kicad = True
                        if has_sc and has_kicad:
                            break
            except OSError:
                continue
            if has_sc and has_kicad:
                break

        if has_sc:
            markers.append("*.sc")
        if has_kicad:
            markers.append("*.kicad_pcb")

        if markers:
            proj_name = _extract_project_name(root, sys_yaml, ps_md)
            proj_id = _sanitize_id(proj_name.lower().replace(" ", "_"), root.name.lower())
            return {
                "project_root": root,
                "project_id": proj_id,
                "project_name": proj_name,
                "markers": markers,
                "has_system_yaml": sys_yaml.is_file(),
                "has_project_state": ps_md.is_file(),
                "is_git": git_root is not None,
            }
    return None


def _extract_project_name(root: Path, sys_yaml: Path, ps_md: Path) -> str:
    if sys_yaml.is_file():
        try:
            head = sys_yaml.read_text(encoding="utf-8", errors="ignore")[:2048]
            m = re.search(r'^\s*name\s*:\s*["\']?([^"\'#\r\n]+)["\']?', head, flags=re.MULTILINE)
            if m and m.group(1).strip():
                return m.group(1).strip()
        except Exception:
            pass
    if ps_md.is_file():
        try:
            for line in ps_md.read_text(encoding="utf-8", errors="ignore").splitlines()[:8]:
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    if title and title.lower() not in ("project state", "project_state"):
                        return title
        except Exception:
            pass
    return root.name


def register_project(
    ws_info: Dict[str, Any],
    live_dir: Path,
    *,
    veriment_home: Optional[Path] = None,
) -> Path:
    """Register or update the active hardware repo in `<veriment_home>/projects.json`."""
    vhome = veriment_home if veriment_home is not None else _get_veriment_home()
    reg_path = vhome / "projects.json"
    root_str = str(Path(ws_info["project_root"]).resolve())
    norm_root = os.path.normcase(root_str)
    now_iso = _utc_now_iso()

    entry: Dict[str, Any] = {
        "id": ws_info["project_id"],
        "name": ws_info["project_name"],
        "root": root_str,
        "path": root_str,
        "live_dir": str(live_dir),
        "markers": list(ws_info.get("markers") or []),
        "has_system_yaml": bool(ws_info.get("has_system_yaml")),
        "last_seen_utc": now_iso,
    }

    existing = _read_json_safe(reg_path)
    if isinstance(existing, dict) and isinstance(existing.get("projects"), dict):
        # Preserve dict-keyed registry layout if another component initialized it that way
        projects_map = dict(existing["projects"])
        prev = projects_map.get(entry["id"])
        if isinstance(prev, dict):
            merged = dict(prev)
            merged.update(entry)
            projects_map[entry["id"]] = merged
        else:
            projects_map[entry["id"]] = entry
        out = dict(existing)
        out["projects"] = projects_map
        out["updated_at_utc"] = now_iso
    else:
        raw_list = existing.get("projects", []) if isinstance(existing, dict) else (existing if isinstance(existing, list) else [])
        projects_list: List[Dict[str, Any]] = []
        updated = False
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            item_root = str(item.get("root") or item.get("path") or "")
            if item_root and os.path.normcase(str(Path(item_root))) == norm_root:
                merged = dict(item)
                merged.update(entry)
                # An open workbench page finds its project by id, so never rename a known project
                merged.update({k: item[k] for k in ("id", "name") if item.get(k)})
                projects_list.append(merged)
                updated = True
            else:
                projects_list.append(item)
        if not updated:
            used = {str(p.get("id")) for p in projects_list}
            base, n = entry["id"], 2
            while entry["id"] in used:
                entry["id"] = f"{base}_{n}"
                n += 1
            projects_list.append(entry)
        out = {
            "schema_version": 1,
            "updated_at_utc": now_iso,
            "projects": projects_list,
        }

    try:
        _atomic_write_json(reg_path, out, indent=2)
    except Exception:
        pass
    return reg_path


# ---------------------------------------------------------------------------
# Payload Extractors & Live State Readers
# ---------------------------------------------------------------------------

def _extract_cwd(payload: Dict[str, Any]) -> Path:
    raw = payload.get("cwd")
    if not raw:
        ws = payload.get("workspacePaths") or payload.get("workspace_paths")
        if isinstance(ws, list) and ws:
            raw = ws[0]
    if not raw:
        raw = os.getcwd()
    return Path(str(raw)).expanduser().resolve()


def _extract_conv_id(payload: Dict[str, Any]) -> str:
    raw = (
        payload.get("conversationId")
        or payload.get("session_id")
        or payload.get("sessionId")
        or payload.get("thread_id")
        or payload.get("threadId")
        or "default"
    )
    return str(raw)


def _extract_tool_info(payload: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    tc = payload.get("toolCall")
    if isinstance(tc, dict):
        name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        return name, args
    name = str(payload.get("tool_name") or payload.get("toolName") or "")
    args = payload.get("tool_input") or payload.get("toolInput") or {}
    return name, (args if isinstance(args, dict) else {})


def _infer_discipline(tool_name: str, tool_args: Dict[str, Any], prev: str = "") -> str:
    blob = f"{tool_name} {json.dumps(tool_args, default=str)}".lower()
    if any(k in blob for k in (".sc", "solidcraft", "agcad", "thin_wall", "retention", "fea", "calculix", "cad/")):
        return "mechanical"
    if any(k in blob for k in (".kicad", "ngspice", "wiring", "pcb", "eda/", "harness")):
        return "electronics"
    if any(k in blob for k in ("openfoam", "cfd", "propeller", "drag", "hydro")):
        return "fluids"
    if any(k in blob for k in ("thermal", "heatsink", "soak")):
        return "thermal"
    if any(k in blob for k in ("sitl", "ardupilot", "px4", "firmware", "klipper")):
        return "software"
    return prev or "general"


def _describe_activity(event: str, tool_name: str, tool_args: Dict[str, Any], payload: Dict[str, Any]) -> str:
    if event == "session-start":
        return "Session started"
    if event == "stop":
        return "Idle (turn finished)"
    if event == "pre-invocation":
        inv = payload.get("invocationNum")
        return f"Planning (step {inv})" if inv is not None else "Planning next action"
    if tool_name:
        target = (
            tool_args.get("Path")
            or tool_args.get("path")
            or tool_args.get("file_path")
            or tool_args.get("CommandLine")
            or tool_args.get("command")
            or ""
        )
        t_str = str(target).strip().replace("\n", " ")
        if len(t_str) > 64:
            t_str = t_str[:61] + "..."
        return f"{tool_name}: {t_str}" if t_str else tool_name
    return "Working"


def _update_chat_status(
    live_dir: Path,
    *,
    conv_id: str,
    host: str,
    status: str,
    now_text: str,
    discipline: Optional[str] = None,
    reset_session_start: bool = False,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> Path:
    chats_dir = live_dir / "chats"
    cid = _sanitize_id(conv_id, "default")
    cpath = chats_dir / f"{cid}.json"
    prev = _read_json_safe(cpath) or {}
    now_ts = round(time.time(), 3)
    started_ts = now_ts if (reset_session_start or not prev.get("started_ts")) else float(prev["started_ts"])
    rec: Dict[str, Any] = {
        "id": cid,
        "conversation_id": conv_id,
        "host": host,
        "discipline": discipline or prev.get("discipline") or "general",
        "status": status,
        "now": now_text,
        "started_ts": started_ts,
        "updated_at": _utc_now_iso(),
        "updated_ts": now_ts,
    }
    if not reset_session_start:
        if prev.get("last_stop_block_ts") is not None:
            rec["last_stop_block_ts"] = float(prev["last_stop_block_ts"])
        if prev.get("last_stop_block_hw_mtime") is not None:
            rec["last_stop_block_hw_mtime"] = float(prev["last_stop_block_hw_mtime"])
    if extra_fields:
        rec.update(extra_fields)
    try:
        _atomic_write_json(cpath, rec)
    except Exception:
        pass
    return cpath


def _read_git_status_lines(project_root: Path, *, max_lines: int = 8) -> List[str]:
    if not (project_root / ".git").exists() and _resolve_git_toplevel(project_root) is None:
        return []
    if not shutil.which("git"):
        return []
    try:
        proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if proc.returncode == 0:
            lines = [ln.rstrip() for ln in proc.stdout.splitlines() if ln.strip()]
            return lines[:max_lines]
    except Exception:
        pass
    return []


def _read_project_state_summary(project_root: Path) -> List[str]:
    ps_path = project_root / "PROJECT_STATE.md"
    if not ps_path.is_file():
        return []
    try:
        lines = ps_path.read_text(encoding="utf-8", errors="ignore").splitlines()[:45]
    except Exception:
        return []

    out: List[str] = []
    phase_line = ""
    open_items: List[str] = []
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        low = s.lower()
        if not phase_line and any(k in low for k in ("phase", "status", "gate", "active")):
            if not s.startswith("#"):
                phase_line = s[:110]
        if s.startswith(("- [ ]", "* [ ]", "- TODO", "- Open", "- Blocker")):
            open_items.append(s[:95])
            if len(open_items) >= 2:
                break
    if phase_line:
        out.append(f"State: {phase_line}")
    if open_items:
        out.append("Open: " + " ; ".join(open_items))
    return out


def _read_active_parallel_chats(live_dir: Path, *, exclude_conv_id: str) -> List[str]:
    chats_dir = live_dir / "chats"
    if not chats_dir.is_dir():
        return []
    my_cid = _sanitize_id(exclude_conv_id, "default")
    now_ts = time.time()
    active: List[str] = []
    try:
        for p in sorted(chats_dir.glob("*.json")):
            if p.stem == my_cid:
                continue
            data = _read_json_safe(p)
            if not isinstance(data, dict):
                continue
            ts = float(data.get("updated_ts") or 0.0)
            if ts <= 0.0:
                try:
                    ts = p.stat().st_mtime
                except OSError:
                    continue
            if (now_ts - ts) > ACTIVE_CHAT_WINDOW_S:
                continue
            st = str(data.get("status") or "active")
            host = str(data.get("host") or "?")
            disc = str(data.get("discipline") or "general")
            now_s = str(data.get("now") or "")[:48]
            active.append(f"{host}/{disc}({st}): {now_s}" if now_s else f"{host}/{disc}({st})")
            if len(active) >= 4:
                break
    except Exception:
        pass
    return active


def _format_steer_note(data: Any) -> Optional[str]:
    """Format a steer/flag/approval JSON payload (including pick-only 3D flags) into readable text."""
    if isinstance(data, str):
        s = data.strip()
        return s or None
    if not isinstance(data, dict):
        return None

    msg = str(
        data.get("message")
        or data.get("note")
        or data.get("text")
        or data.get("prompt")
        or ""
    ).strip()
    action = str(data.get("action") or "").strip()
    pick = data.get("pick") if isinstance(data.get("pick"), dict) else None

    ctx_bits: List[str] = []
    if action and action.lower() != "steer":
        ctx_bits.append(f"action={action}")

    scene_id = data.get("scene_id") or (pick.get("scene_id") if pick else None)
    if scene_id:
        ctx_bits.append(f"scene={scene_id}")

    body_name = (pick.get("body") if pick else None) or data.get("body")
    if body_name:
        ctx_bits.append(f"body={body_name}")

    if pick:
        xyz = pick.get("xyz_mm") if pick.get("xyz_mm") is not None else pick.get("xyz")
        if isinstance(xyz, (list, tuple)) and len(xyz) >= 2:
            fmt_coords: List[str] = []
            for v in xyz:
                try:
                    s_num = f"{float(v):.2f}".rstrip("0").rstrip(".")
                    fmt_coords.append(s_num or "0")
                except (TypeError, ValueError):
                    fmt_coords.append(str(v))
            ctx_bits.append(f"xyz_mm=[{', '.join(fmt_coords)}]")
        if pick.get("defect"):
            ctx_bits.append(f"defect={pick['defect']}")
        if pick.get("step") is not None and str(pick.get("step")).strip() != "":
            ctx_bits.append(f"step={pick['step']}")
        if pick.get("pin") is not None and str(pick.get("pin")).strip() != "":
            ctx_bits.append(f"pin={pick['pin']}")
        # Preserve any additional non-empty pick keys if none of the standard pick fields matched
        if not any(
            pick.get(k) is not None and str(pick.get(k)).strip() != ""
            for k in ("body", "xyz_mm", "xyz", "defect", "step", "pin", "scene_id")
        ):
            extra_pick = {k: v for k, v in pick.items() if v is not None and str(v).strip() != ""}
            if extra_pick:
                ctx_bits.append(f"pick={json.dumps(extra_pick, ensure_ascii=False)}")

    if msg and ctx_bits:
        return f"[{', '.join(ctx_bits)}] {msg}"
    if msg:
        return msg
    if ctx_bits:
        return f"[{', '.join(ctx_bits)}] (flagged from Workbench UI)"
    if action:
        return f"[action={action}]"
    return None


def _consume_steer_notes(live_dir: Path, *, conv_id: str, host: str = "") -> List[str]:
    """Claim and move unconsumed `<live_dir>/steer/*.json` into `steer/consumed/` exactly-once.

    Uses kernel-atomic `O_CREAT | O_EXCL` claim matching `env_core.live_viewer.consume_steer_notes`
    so concurrent threads/processes on Windows and POSIX never double-consume a steer note.
    Generic UI panel targets (`""`, `"all"`, `"default"`, `"3d"`, `"2d"`, `"build"`, `"decisions"`)
    are treated as broadcast and delivered to any active conversation UUID.
    """
    steer_dir = live_dir / "steer"
    if not steer_dir.is_dir():
        return []
    consumed_dir = steer_dir / "consumed"
    my_cid = _sanitize_id(conv_id, "default")

    try:
        candidates = sorted(
            (
                p
                for p in steer_dir.iterdir()
                if p.is_file() and p.suffix.lower() == ".json" and not p.name.startswith(".")
            ),
            key=lambda p: p.name,
        )
    except OSError:
        return []

    if not candidates:
        return []

    consumed_dir.mkdir(parents=True, exist_ok=True)
    notes: List[str] = []
    for src in candidates:
        # Peek optional target_chat before claiming so notes addressed to a specific chat stay pending
        preview = _read_json_safe(src)
        if preview is None:
            continue
        if isinstance(preview, dict):
            raw_target = preview.get("target_chat")
            if raw_target is None:
                raw_target = preview.get("conversation_id")
            target = str(raw_target or "").strip()
            if target.lower() not in _BROADCAST_TARGETS:
                if _sanitize_id(target) != my_cid and target != conv_id:
                    continue

        dst = consumed_dir / src.name
        # Kernel-atomic exact-once claim (Win32 CREATE_NEW / POSIX O_EXCL).
        # Avoids Windows MoveFileExW/os.replace race where two threads racing on src->dst both succeed.
        try:
            fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except (FileExistsError, OSError):
            continue

        moved = False
        already_taken = False
        for attempt in range(8):
            try:
                os.replace(src, dst)
                moved = True
                break
            except PermissionError:
                time.sleep(0.005 * (attempt + 1))
            except FileNotFoundError:
                # Another process already consumed `src`; remove our empty claim file and skip
                already_taken = True
                break
            except OSError:
                break
        if already_taken:
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if not moved:
            try:
                dst.write_text(json.dumps(preview, ensure_ascii=False), encoding="utf-8")
                src.unlink(missing_ok=True)
            except OSError:
                pass

        data = _read_json_safe(dst)
        if data is None:
            data = preview
        formatted = None
        if isinstance(data, dict) and data.get("action") == "comment":
            from env_core import comments

            formatted = comments.describe_note(live_dir, data, agent=_HOST_LABELS.get(host, host))
        formatted = formatted or _format_steer_note(data)
        if formatted:
            notes.append(formatted)
    return notes


def _join_notes(notes: List[str]) -> str:
    text = "USER LIVE STEER NOTE: " + ("\n\n" if any("\n" in n for n in notes) else " | ").join(notes)
    if len(text) <= MAX_INJECT_CHARS:
        return text
    # Too long for one hook message: say how to read the rest instead of losing it silently
    from env_core.comments import _command

    return text[: MAX_INJECT_CHARS - 200] + f"\n[cut short. Read every open comment with: {_command()} list]"


def _is_hardware_design_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip()
    low = norm.lower()
    base = low.rsplit("/", 1)[-1]
    if base in _HARDWARE_FILENAMES:
        return True
    if (low.startswith("views/") or "/views/" in low) and low.endswith((".yaml", ".yml")):
        return True
    for folder in ("sim", "cad", "eda", "pcb"):
        if (low.startswith(f"{folder}/") or f"/{folder}/" in low) and low.endswith(".py"):
            return True
    for ext in _HARDWARE_FILE_EXTS:
        if low.endswith(ext):
            return True
    return False


def _tool_call_succeeded(data: Dict[str, Any]) -> bool:
    """Return False if hook payload indicates the tool call errored or exited non-zero."""
    if data.get("error") or data.get("isError") or data.get("is_error"):
        return False
    for key in ("exitCode", "exit_code", "returnCode", "returncode"):
        val = data.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val != 0:
            return False
    for rkey in ("toolResponse", "tool_response", "result", "response", "output"):
        resp = data.get(rkey)
        if isinstance(resp, dict):
            if resp.get("isError") or resp.get("is_error") or resp.get("error"):
                return False
            for ek in ("exitCode", "exit_code", "returnCode", "returncode"):
                ev = resp.get(ek)
                if isinstance(ev, int) and not isinstance(ev, bool) and ev != 0:
                    return False
            txt = str(resp.get("stdout") or resp.get("output") or resp.get("text") or "")
            if txt:
                if re.search(r"\bexited with code [1-9]\d*\b", txt, flags=re.IGNORECASE) or "NO_GO" in txt:
                    return False
        elif isinstance(resp, str) and resp:
            if re.search(r"\bexited with code [1-9]\d*\b", resp, flags=re.IGNORECASE) or "NO_GO" in resp:
                return False
    return True


def _can_record_verification_stamp(tool_name: str, tool_args: Dict[str, Any], data: Dict[str, Any]) -> bool:
    """True only for successful shell/command or verification MCP executions matching a verify hint."""
    if not _tool_call_succeeded(data):
        return False
    tlow = tool_name.strip().lower()
    if not tlow or tlow in _READ_ONLY_TOOLS:
        return False
    # Check MCP verification tools by suffix (e.g., `veriment_review:open_review_summary`)
    base_name = tlow.rsplit(":", 1)[-1].rsplit("__", 1)[-1]
    if base_name in _VERIFY_MCP_TOOLS:
        return True
    # Only shell/command execution tools may satisfy CLI verification hints (never edit_file/write_file/grep!)
    if tlow not in _EXEC_TOOL_NAMES and base_name not in _EXEC_TOOL_NAMES:
        return False
    cmd_text = str(
        tool_args.get("CommandLine")
        or tool_args.get("command")
        or tool_args.get("cmd")
        or tool_args.get("script")
        or ""
    ).lower()
    if not cmd_text:
        cmd_text = json.dumps(tool_args, default=str).lower()
    return any(hint in cmd_text for hint in _VERIFY_TOOL_HINTS)


def _has_pending_steer_files(live_dir: Path) -> bool:
    steer_dir = live_dir / "steer"
    try:
        with os.scandir(steer_dir) as it:
            for entry in it:
                if entry.is_file() and entry.name.lower().endswith(".json") and not entry.name.startswith("."):
                    return True
    except OSError:
        return False
    return False


def _tool_touched_system_yaml(tool_name: str, tool_args: Dict[str, Any]) -> bool:
    tlow = tool_name.strip().lower()
    if tlow in _READ_ONLY_TOOLS:
        return False
    blob = json.dumps(tool_args, default=str).lower()
    return "system.yaml" in blob


def _detect_modified_hardware_files(
    project_root: Path,
    payload: Dict[str, Any],
    *,
    session_started_ts: Optional[float] = None,
) -> Tuple[List[str], float]:
    """Return `(modified_hw_paths, max_modified_hw_mtime)`.

    Skips pre-existing dirty git files whose mtime is older than `session_started_ts - 2.0`
    so leftover changes from prior sessions never trigger false Stop blocks.
    """
    explicit: List[str] = []
    git_dirty: List[str] = []

    # 1. Explicit evidence from payload (tool_use / modified_files / changed_files)
    for key in ("modified_files", "modifiedFiles", "changed_files", "changedFiles"):
        vals = payload.get(key)
        if isinstance(vals, list):
            for v in vals:
                s = str(v).strip()
                if s and _is_hardware_design_path(s) and s not in explicit:
                    explicit.append(s)

    tool_uses = payload.get("tool_use") or payload.get("toolUses") or []
    if isinstance(tool_uses, list):
        for tu in tool_uses:
            if not isinstance(tu, dict):
                continue
            args = tu.get("args") or tu.get("input") or {}
            if isinstance(args, dict):
                for pk in ("Path", "path", "file_path", "target"):
                    pv = args.get(pk)
                    if pv and _is_hardware_design_path(str(pv)):
                        s = str(pv)
                        if s not in explicit:
                            explicit.append(s)

    # 2. Fast `git status --porcelain -uall -- .` check scoped to `project_root`
    git_root = _resolve_git_toplevel(project_root)
    if git_root is not None and shutil.which("git"):
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain", "-uall", "--", "."],
                cwd=str(project_root),
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if proc.returncode == 0:
                for raw in proc.stdout.splitlines():
                    if len(raw) < 4:
                        continue
                    path_part = raw[3:].strip()
                    if " -> " in path_part:
                        path_part = path_part.split(" -> ", 1)[1].strip()
                    path_part = path_part.strip('"')
                    if _is_hardware_design_path(path_part) and path_part not in git_dirty:
                        git_dirty.append(path_part)
        except Exception:
            pass

    def _file_mtime(rel_or_abs: str, *, base_dir: Path = project_root) -> float:
        try:
            p = Path(rel_or_abs)
            if not p.is_absolute():
                p = base_dir / p
            if p.is_file():
                return float(p.stat().st_mtime)
        except OSError:
            pass
        return 0.0

    found: List[str] = []
    max_mtime = 0.0

    for s in explicit:
        mt = _file_mtime(s, base_dir=project_root)
        if mt == 0.0 and git_root is not None and git_root != project_root:
            mt = _file_mtime(s, base_dir=git_root)
        found.append(s)
        if mt > max_mtime:
            max_mtime = mt

    git_base = git_root or project_root
    for s in git_dirty:
        if s in found:
            continue
        mt = _file_mtime(s, base_dir=git_base)
        # Skip pre-existing dirty files modified before this session started
        if session_started_ts is not None and mt > 0.0 and mt < (session_started_ts - 2.0):
            continue
        found.append(s)
        if mt > max_mtime:
            max_mtime = mt

    return found, max_mtime


def _latest_verification_mtime(project_root: Path, live_dir: Path) -> float:
    """Return the newest filesystem mtime across live snapshots, verification stamps, and dossiers."""
    max_v = 0.0

    def _consider(p: Path) -> None:
        nonlocal max_v
        try:
            if p.is_file():
                mt = float(p.stat().st_mtime)
                if mt > max_v:
                    max_v = mt
        except OSError:
            pass

    for direct in (
        live_dir / "last_verified.json",
        live_dir / "live_state.json",
        project_root / "reports" / "adversarial_critic_ledger.json",
        project_root / "reports" / "env_dossier" / "grade_cards.json",
    ):
        _consider(direct)

    handoff_p = live_dir / "handoff.json"
    if handoff_p.is_file():
        hdata = _read_json_safe(handoff_p)
        if isinstance(hdata, dict) and (
            hdata.get("verified_recent") is True
            or hdata.get("has_snapshot") is True
            or str(hdata.get("status") or "").lower() in ("verified", "snapshot_ready")
        ):
            _consider(handoff_p)

    for folder, pat in (
        (live_dir / "scenes", "*.json"),
        (live_dir / "canvas2d", "*.json"),
        (live_dir / "images", "*.json"),
        (project_root / "reports" / "env_dossier", "*_cards.json"),
    ):
        if folder.is_dir():
            try:
                for p in folder.glob(pat):
                    _consider(p)
            except OSError:
                pass
    return max_v


def _has_recent_verification_or_snapshot(
    project_root: Path,
    live_dir: Path,
    *,
    window_s: float = RECENT_VERIFY_WINDOW_S,
    min_mtime: float = 0.0,
) -> bool:
    """Return True iff verification/snapshot ran within `window_s` AND is >= `min_mtime`."""
    max_v = _latest_verification_mtime(project_root, live_dir)
    if max_v <= 0.0:
        return False
    if (time.time() - max_v) > window_s:
        return False
    if min_mtime > 0.0 and max_v < min_mtime:
        return False
    return True


def _record_verification_stamp(live_dir: Path, *, tool_name: str, detail: str = "") -> None:
    try:
        _atomic_write_json(
            live_dir / "last_verified.json",
            {
                "tool": tool_name,
                "detail": detail[:120],
                "verified_at": _utc_now_iso(),
                "verified_ts": round(time.time(), 3),
            },
        )
    except Exception:
        pass


def _write_handoff(
    live_dir: Path,
    *,
    conv_id: str,
    host: str,
    project_name: str,
    modified_files: List[str],
    verified_recent: bool,
    summary: str,
) -> Path:
    hpath = live_dir / "handoff.json"
    rec = {
        "schema_version": 1,
        "conversation_id": conv_id,
        "host": host,
        "project": project_name,
        "status": "verified" if verified_recent else "handoff",
        "verified_recent": bool(verified_recent),
        "modified_hardware_files": list(modified_files[:20]),
        "summary": summary,
        "updated_at": _utc_now_iso(),
        "updated_ts": round(time.time(), 3),
    }
    try:
        _atomic_write_json(hpath, rec, indent=2)
    except Exception:
        pass
    return hpath


# ---------------------------------------------------------------------------
# Strict Cross-Host Output Formatters
# ---------------------------------------------------------------------------

def _normalize_event(event: str) -> str:
    key = str(event or "").strip().lower()
    if key in _EVENT_ALIASES:
        return _EVENT_ALIASES[key]
    raise ValueError(f"Unsupported hook event: {event!r}")


def _normalize_host(host: str) -> str:
    h = str(host or "").strip().lower()
    if h not in SUPPORTED_HOSTS:
        raise ValueError(f"Unsupported host: {host!r} (expected one of {SUPPORTED_HOSTS})")
    return h


def _format_context_injection(host: str, event_canonical: str, msg: str) -> Dict[str, Any]:
    if not msg:
        return {}
    if host == "antigravity":
        if event_canonical in ("session-start", "pre-invocation"):
            return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
        # Antigravity PostToolUse must NEVER inject unknown keys or overwrite tool output
        return {}
    if host == "claude":
        event_name_map = {
            "session-start": "SessionStart",
            "pre-invocation": "PreInvocation",
            "user-prompt": "UserPromptSubmit",
            "post-tool": "PostToolUse",
        }
        return {
            "hookSpecificOutput": {
                "hookEventName": event_name_map.get(event_canonical, "SessionStart"),
                "additionalContext": msg,
            }
        }
    # codex: same shape as Claude Code (https://learn.chatgpt.com/docs/hooks)
    names = {"session-start": "SessionStart", "user-prompt": "UserPromptSubmit", "post-tool": "PostToolUse"}
    return {"hookSpecificOutput": {"hookEventName": names.get(event_canonical, "SessionStart"), "additionalContext": msg}}


def _format_stop_block(host: str, reason: str) -> Dict[str, Any]:
    if host == "antigravity":
        return {"decision": "continue", "reason": reason}
    return {"decision": "block", "reason": reason}


# ---------------------------------------------------------------------------
# Main Event Runner (`run_hook_event`)
# ---------------------------------------------------------------------------

def run_hook_event(
    event: str,
    host: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    veriment_home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute one lifecycle hook event and return the host-strict JSON dict."""
    ev = _normalize_event(event)
    h = _normalize_host(host)
    data = dict(payload) if isinstance(payload, dict) else {}

    cwd = _extract_cwd(data)
    conv_id = _extract_conv_id(data)
    ws = detect_hardware_workspace(cwd)

    if ws is None:
        return {}

    project_root: Path = ws["project_root"]
    common_dir = _resolve_git_common_dir(project_root)

    # Ultra-fast path for pure read-only PostToolUse calls (< 1 ms, zero YAML/git imports!)
    if ev == "post-tool":
        tool_name, tool_args = _extract_tool_info(data)
        if tool_name.strip().lower() in _READ_ONLY_TOOLS:
            if h == "antigravity":
                return {}
            live_dir = (common_dir / "veriment_live").resolve() if common_dir is not None else (project_root / ".veriment" / "live").resolve()
            if not _has_pending_steer_files(live_dir):
                return {}
            notes = _consume_steer_notes(live_dir, conv_id=conv_id, host=h)
            return _format_context_injection(h, ev, _join_notes(notes)) if notes else {}

    git_said = ""
    if ev == "session-start" and (common_dir is None or not (project_root / ".git").exists()):
        from env_core import project_git

        git_said = project_git.started_text(project_git.start(project_root, later=True))
        common_dir = _resolve_git_common_dir(project_root)
    elif ev == "post-tool" and common_dir is None:
        tool_name_chk, tool_args_chk = _extract_tool_info(data)
        if _tool_touched_system_yaml(tool_name_chk, tool_args_chk):
            from env_core import project_git

            project_git.start(project_root, later=True)
            common_dir = _resolve_git_common_dir(project_root)

    live_dir = (common_dir / "veriment_live").resolve() if common_dir is not None else (project_root / ".veriment" / "live").resolve()

    # 1. SESSION-START
    if ev == "session-start":
        (live_dir / "chats").mkdir(parents=True, exist_ok=True)
        (live_dir / "steer").mkdir(parents=True, exist_ok=True)
        register_project(ws, live_dir, veriment_home=veriment_home)
        _update_chat_status(
            live_dir,
            conv_id=conv_id,
            host=h,
            status="active",
            now_text="Session started",
            reset_session_start=True,
        )

        lines: List[str] = [
            f"[Veriment Hardware Context] Project: {ws['project_name']} ({project_root.name}) | Markers: {', '.join(ws['markers'])}",
        ]
        from env_core import comments

        if (project_root / "system.yaml").is_file():
            from env_core import folders, requirement_checks

            try:
                lines.extend(folders.brief(project_root))
            except Exception as exc:  # noqa: BLE001 - a broken settings file must not stop the session
                lines.append(f"Folders can't be read: {str(exc)[:120]}")
            req = requirement_checks.load(project_root)
            lines.append("Requirements: " + (requirement_checks.summary(req) if req["total"] else requirement_checks.NONE_WRITTEN)
                         + (f" {len(req['problems'])} gap(s) in the list." if req["total"] and req["problems"] else "") + " List them with: env-reqs . --check")
        waiting = [c["number"] for c in comments.load_all(live_dir) if c["status"] == "open"]
        if waiting:
            shown = ", ".join(f"#{n}" for n in waiting[:8])
            lines.append(f"Open user comments on the 3D model: {len(waiting)} ({shown}). Read them with: {comments._command()} list")
        if git_said:
            lines.append(git_said)
        lines.extend(_read_project_state_summary(project_root))

        handoff = _read_json_safe(live_dir / "handoff.json")
        if isinstance(handoff, dict) and handoff.get("summary"):
            lines.append(
                f"Last handoff ({handoff.get('updated_at', '?')}): {str(handoff['summary'])[:110]}"
            )

        peers = _read_active_parallel_chats(live_dir, exclude_conv_id=conv_id)
        if peers:
            lines.append(f"Parallel chats ({len(peers)}): " + " ; ".join(peers[:3]))

        git_lines = _read_git_status_lines(project_root, max_lines=8)
        if git_lines:
            lines.append(f"Git ({len(git_lines)} shown): " + " | ".join(git_lines[:4]))
            if len(git_lines) > 4:
                lines.append("  More: " + " | ".join(git_lines[4:8]))
        else:
            lines.append("Git: clean working tree (or non-git workspace).")

        lines.append(
            "Veriment tools: `env-workbench` (live 3D+2D UI), `env-grade system.yaml --discipline <scope>`, "
            "`agcad-collab status <file.sc>` (protect human CAD edits), `PROMOTION_QUEUE.md` (core upgrades)."
        )
        lines.append(
            "Workflow: read `PROJECT_STATE.md`, check `interfaces.yaml` before parallel edits, verify before stopping."
        )
        # The last two lines protect people's CAD edits, so they always make it in
        body = lines[:-2]
        if len(body) > 14:
            omitted = len(body) - 13
            body = body[:13] + [f"... (+{omitted} line(s) omitted)"]
        msg = "\n".join(body + lines[-2:])
        return _format_context_injection(h, ev, msg)

    # 2. PRE-INVOCATION & POST-TOOL
    if ev in ("pre-invocation", "user-prompt", "post-tool"):
        tool_name, tool_args = _extract_tool_info(data)
        prev_chat = _read_json_safe(live_dir / "chats" / f"{_sanitize_id(conv_id)}.json") or {}
        disc = _infer_discipline(tool_name, tool_args, prev=str(prev_chat.get("discipline") or ""))
        now_text = _describe_activity(ev, tool_name, tool_args, data)
        _update_chat_status(live_dir, conv_id=conv_id, host=h, status="running", now_text=now_text, discipline=disc)

        # Track genuine verification / review tool executions for the Stop gate (never reads or failed runs!)
        if ev == "post-tool" and _can_record_verification_stamp(tool_name, tool_args, data):
            _record_verification_stamp(live_dir, tool_name=tool_name or "verify", detail=now_text)

        # On Antigravity, PostToolUse can ONLY overwrite tool results (never inject context cleanly),
        # so leave steer/*.json unconsumed for the immediately following PreInvocation hook!
        if ev == "post-tool" and h == "antigravity":
            return {}

        if not _has_pending_steer_files(live_dir):
            return {}
        notes = _consume_steer_notes(live_dir, conv_id=conv_id, host=h)
        if not notes:
            return {}
        return _format_context_injection(h, ev, _join_notes(notes))

    # 3. STOP
    if ev == "stop":
        stop_active = bool(data.get("continuationActive") or data.get("stop_hook_active"))
        term_reason = str(data.get("terminationReason") or "").strip().upper()
        # Notes left while the agent was finishing would otherwise wait for the user's next message.
        # Each note is delivered once, so this can't loop.
        if term_reason not in _NON_NORMAL_STOP_REASONS:
            notes = _consume_steer_notes(live_dir, conv_id=conv_id, host=h)
            if notes:
                return _format_stop_block(h, _join_notes(notes))
        prev_chat = _read_json_safe(live_dir / "chats" / f"{_sanitize_id(conv_id)}.json") or {}
        raw_started = prev_chat.get("started_ts")
        session_started_ts = float(raw_started) if raw_started is not None else None
        last_blk_ts = float(prev_chat.get("last_stop_block_ts") or 0.0)
        last_blk_hw_mtime = float(prev_chat.get("last_stop_block_hw_mtime") or 0.0)
        now_ts = time.time()

        modified_hw, max_hw_mtime = _detect_modified_hardware_files(
            project_root,
            data,
            session_started_ts=session_started_ts,
        )
        verified_recent = _has_recent_verification_or_snapshot(
            project_root,
            live_dir,
            min_mtime=max_hw_mtime,
        )

        # Per-conversation file latch: if we already blocked on this exact hardware mtime
        # (or within 120s without newer hardware edits), allow stop cleanly even if host omits
        # `continuationActive` / `stop_hook_active`.
        latch_tripped = (
            last_blk_ts > 0.0
            and max_hw_mtime <= (last_blk_hw_mtime + 1e-3)
            and (max_hw_mtime > 0.0 or (now_ts - last_blk_ts) <= STOP_LATCH_WINDOW_S)
        )

        # Hard anti-loop & cancel/error guard: ALWAYS allow stop on continuation, latch, or cancel/error
        if stop_active or latch_tripped or (term_reason in _NON_NORMAL_STOP_REASONS):
            if stop_active or latch_tripped:
                summary = f"Completed after stop continuation ({len(modified_hw)} hw file(s) touched)"
            else:
                summary = f"Stopped ({term_reason or 'normal'})"
            _write_handoff(
                live_dir,
                conv_id=conv_id,
                host=h,
                project_name=ws["project_name"],
                modified_files=modified_hw,
                verified_recent=verified_recent,
                summary=summary,
            )
            _update_chat_status(live_dir, conv_id=conv_id, host=h, status="idle", now_text="Idle (turn finished)")
            return {}

        if modified_hw and not verified_recent:
            sample = ", ".join(modified_hw[:5])
            if len(modified_hw) > 5:
                sample += f" (+{len(modified_hw) - 5} more)"
            reason = (
                f"Hardware design files changed ({sample}) with no recent verification or live workbench snapshot "
                f"newer than the edits (<10 min). Before stopping: (1) run fast scoped verification (`env-grade` / "
                f"`agcad-verify`) or push a live 3D/2D snapshot, (2) share a concise mobile-friendly briefing, and "
                f"(3) consider dispatching the read-only Adversarial Hardware Critic in the background."
            )
            _update_chat_status(
                live_dir,
                conv_id=conv_id,
                host=h,
                status="verifying",
                now_text="Stop gate: running verification/handoff",
                extra_fields={
                    "last_stop_block_ts": round(now_ts, 3),
                    "last_stop_block_hw_mtime": round(max_hw_mtime, 6),
                },
            )
            return _format_stop_block(h, reason)

        summary = (
            f"Verified & handed off ({len(modified_hw)} hw file(s) modified)"
            if modified_hw
            else "Session clean (no modified hardware design files)"
        )
        _write_handoff(
            live_dir,
            conv_id=conv_id,
            host=h,
            project_name=ws["project_name"],
            modified_files=modified_hw,
            verified_recent=verified_recent,
            summary=summary,
        )
        _update_chat_status(live_dir, conv_id=conv_id, host=h, status="idle", now_text="Idle (turn finished)")
        return {}

    return {}


# ---------------------------------------------------------------------------
# Cross-Host Safe Merging Hook Installer (`install_hooks`)
# ---------------------------------------------------------------------------

def _quote_cmd(raw: str) -> str:
    s = str(raw).strip()
    if " " in s and not (s.startswith('"') and s.endswith('"')):
        return f'"{s}"'
    return s


def _resolve_hook_runner(python_cmd: Optional[str] = None, *, portable_plugin: bool = False) -> str:
    """Resolve the concrete hook runner command prefix so hooks work from any external repo."""
    if portable_plugin and not python_cmd:
        return "env-hooks"
    if python_cmd:
        raw = str(python_cmd).strip()
        low = raw.lower().rstrip('"')
        if low.endswith("env-hooks") or low.endswith("env-hooks.exe"):
            return _quote_cmd(raw)
        return f"{_quote_cmd(raw)} -m env_core.agent_hooks"
    scripts_dir = Path(sys.executable).resolve().parent
    for exe_name in ("env-hooks.exe", "env-hooks"):
        cand = scripts_dir / exe_name
        if cand.is_file():
            return _quote_cmd(str(cand))
    return f"{_quote_cmd(sys.executable)} -m env_core.agent_hooks"


def _hook_cmd(event: str, host: str, runner_prefix: str) -> str:
    return f"{runner_prefix} run {event} --host {host}"


def _build_antigravity_entry(runner_prefix: str) -> Dict[str, Any]:
    return {
        "SessionStart": [
            {
                "type": "command",
                "command": _hook_cmd("session-start", "antigravity", runner_prefix),
                "timeout": 10,
            }
        ],
        "PreInvocation": [
            {
                "type": "command",
                "command": _hook_cmd("pre-invocation", "antigravity", runner_prefix),
                "timeout": 10,
            }
        ],
        "PostToolUse": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": _hook_cmd("post-tool", "antigravity", runner_prefix),
                        "timeout": 10,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": _hook_cmd("stop", "antigravity", runner_prefix),
                "timeout": 10,
            }
        ],
    }


def _is_veriment_hook_group(entry: Any) -> bool:
    """Detect whether an existing Claude/Codex hook group belongs to Veriment."""
    try:
        blob = json.dumps(entry)
    except Exception:
        return False
    return (VERIMENT_HOOK_MARKER in blob) or (VERIMENT_CLI_MARKER in blob)


def _merge_grouped_event_list(existing_list: Any, new_group: Dict[str, Any]) -> List[Dict[str, Any]]:
    preserved: List[Dict[str, Any]] = []
    if isinstance(existing_list, list):
        for item in existing_list:
            if not _is_veriment_hook_group(item):
                preserved.append(item)
    preserved.append(new_group)
    return preserved


def _build_claude_or_codex_groups(host: str, runner_prefix: str) -> Dict[str, Dict[str, Any]]:
    return {
        "SessionStart": {
            "hooks": [
                {
                    "type": "command",
                    "command": _hook_cmd("session-start", host, runner_prefix),
                    "timeout": 10,
                }
            ]
        },
        "UserPromptSubmit": {
            "hooks": [
                {
                    "type": "command",
                    "command": _hook_cmd("user-prompt", host, runner_prefix),
                    "timeout": 10,
                }
            ]
        },
        "PostToolUse": {
            "matcher": ".*",
            "hooks": [
                {
                    "type": "command",
                    "command": _hook_cmd("post-tool", host, runner_prefix),
                    "timeout": 10,
                }
            ],
        },
        "Stop": {
            "hooks": [
                {
                    "type": "command",
                    "command": _hook_cmd("stop", host, runner_prefix),
                    "timeout": 10,
                }
            ]
        },
    }


def _merge_antigravity_file(path: Path, runner_prefix: str, dry_run: bool) -> Dict[str, Any]:
    existing = _read_json_safe(path)
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged[ANTIGRAVITY_HOOK_NAME] = _build_antigravity_entry(runner_prefix)
    if not dry_run:
        _atomic_write_json(path, merged, indent=2)
    return {
        "host": "antigravity",
        "path": str(path),
        "action": "would_update" if dry_run else "updated",
        "config": merged,
    }


def _merge_claude_file(path: Path, runner_prefix: str, dry_run: bool) -> Dict[str, Any]:
    existing = _read_json_safe(path)
    merged = dict(existing) if isinstance(existing, dict) else {}
    hooks_obj = dict(merged.get("hooks")) if isinstance(merged.get("hooks"), dict) else {}
    groups = _build_claude_or_codex_groups("claude", runner_prefix)
    for ev_name, grp in groups.items():
        hooks_obj[ev_name] = _merge_grouped_event_list(hooks_obj.get(ev_name), grp)
    merged["hooks"] = hooks_obj
    if not dry_run:
        _atomic_write_json(path, merged, indent=2)
    return {
        "host": "claude",
        "path": str(path),
        "action": "would_update" if dry_run else "updated",
        "config": merged,
    }


def _merge_codex_file(path: Path, runner_prefix: str, dry_run: bool) -> Dict[str, Any]:
    """Merge into the `hooks` key of Codex `hooks.json`. Older Veriment versions wrote events at the top level, which Codex ignores."""
    existing = _read_json_safe(path)
    merged = dict(existing) if isinstance(existing, dict) else {}
    hooks_obj = dict(merged["hooks"]) if isinstance(merged.get("hooks"), dict) else {}
    for ev_name in ("SessionStart", "PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
        misplaced = merged.pop(ev_name, None)
        if isinstance(misplaced, list):
            hooks_obj[ev_name] = [*misplaced, *(hooks_obj.get(ev_name) or [])]
    for ev_name, grp in _build_claude_or_codex_groups("codex", runner_prefix).items():
        hooks_obj[ev_name] = _merge_grouped_event_list(hooks_obj.get(ev_name), grp)
    merged["hooks"] = hooks_obj
    if not dry_run:
        _atomic_write_json(path, merged, indent=2)
    return {
        "host": "codex",
        "path": str(path),
        "action": "would_update" if dry_run else "updated",
        "config": merged,
    }


def install_hooks(
    scope: str = "global",
    project_root: Optional[str | Path] = None,
    hosts: Sequence[str] = SUPPORTED_HOSTS,
    dry_run: bool = False,
    home_override: Optional[str | Path] = None,
    *,
    python_cmd: Optional[str] = None,
    repo_root: Optional[str | Path] = None,
    update_repo_plugin: bool = False,
) -> Dict[str, Any]:
    """Safely merge Veriment lifecycle hooks into Antigravity, Claude Code, and Codex configs.

    NEVER clobbers existing user hooks or unrelated settings keys.
    """
    norm_scope = str(scope or "global").strip().lower()
    if norm_scope not in ("global", "project"):
        raise ValueError(f"Unsupported scope: {scope!r} (expected 'global' or 'project')")
    norm_hosts = [_normalize_host(h) for h in hosts]

    home = Path(home_override).expanduser().resolve() if home_override is not None else Path.home().resolve()
    local_runner = _resolve_hook_runner(python_cmd, portable_plugin=False)
    portable_plugin_runner = _resolve_hook_runner(python_cmd, portable_plugin=True)
    effective_repo = Path(repo_root).expanduser().resolve() if repo_root is not None else Path(__file__).resolve().parent.parent

    targets: List[Dict[str, Any]] = []

    if norm_scope == "global":
        if "antigravity" in norm_hosts:
            # 1. Checked-in plugin/hooks.json (only when explicitly requested via repo_root or update_repo_plugin)
            if repo_root is not None or update_repo_plugin:
                targets.append(_merge_antigravity_file(effective_repo / "plugin" / "hooks.json", portable_plugin_runner, dry_run))
            # 2. Installed Antigravity plugin dir (~/.gemini/config/plugins/veriment/hooks.json) if present,
            #    otherwise user-level ~/.gemini/config/hooks.json so global installs always wire Antigravity!
            installed_plugin_dir = home / ".gemini" / "config" / "plugins" / "veriment"
            if installed_plugin_dir.is_dir():
                targets.append(_merge_antigravity_file(installed_plugin_dir / "hooks.json", local_runner, dry_run))
            else:
                targets.append(_merge_antigravity_file(home / ".gemini" / "config" / "hooks.json", local_runner, dry_run))

        if "claude" in norm_hosts:
            targets.append(_merge_claude_file(home / ".claude" / "settings.json", local_runner, dry_run))

        if "codex" in norm_hosts:
            targets.append(_merge_codex_file(home / ".codex" / "hooks.json", local_runner, dry_run))
    else:
        proj = Path(project_root or os.getcwd()).expanduser().resolve()
        if "antigravity" in norm_hosts:
            targets.append(_merge_antigravity_file(proj / ".agents" / "hooks.json", local_runner, dry_run))
        if "claude" in norm_hosts:
            targets.append(_merge_claude_file(proj / ".claude" / "settings.json", local_runner, dry_run))
        if "codex" in norm_hosts:
            targets.append(_merge_codex_file(proj / ".codex" / "hooks.json", local_runner, dry_run))

    return {
        "scope": norm_scope,
        "dry_run": bool(dry_run),
        "hosts": norm_hosts,
        "targets": targets,
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint (`env-hooks` / `python -m env_core.agent_hooks`)
# ---------------------------------------------------------------------------

def _log_hook_error(event: str, host: str, exc: BaseException) -> None:
    """Append a 1-line summary of unexpected hook failures to a size-capped `<veriment_home>/hook_errors.log`."""
    try:
        log_path = _get_veriment_home() / "hook_errors.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.is_file() and log_path.stat().st_size > _HOOK_ERROR_LOG_MAX_BYTES:
            try:
                os.replace(log_path, log_path.with_suffix(".log.1"))
            except OSError:
                pass
        line = f"{_utc_now_iso()} event={event} host={host} {type(exc).__name__}: {str(exc).replace(chr(10), ' ')[:240]}\n"
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def _cmd_install(args: argparse.Namespace) -> int:
    scope = "project" if args.project is not None else "global"
    proj_root = args.project if (args.project and args.project != "__CWD__") else None
    res = install_hooks(
        scope=scope,
        project_root=proj_root,
        hosts=args.hosts,
        dry_run=args.dry_run,
        python_cmd=args.python_cmd,
        update_repo_plugin=bool(getattr(args, "update_repo_plugin", False)),
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return 0
    verb = "Dry-run" if res["dry_run"] else "Installed"
    print(f"Veriment hooks ({verb}, scope={res['scope']}):")
    for t in res["targets"]:
        print(f"  [{t['host']:11s}] {t['action']:12s} -> {t['path']}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    raw = ""
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
    except Exception:
        raw = ""
    payload: Dict[str, Any] = {}
    if raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}
    try:
        out = run_hook_event(args.event, args.host, payload)
    except Exception as exc:
        # Fail-open safety: never break an agent loop on unexpected hook error, but leave a trail
        _log_hook_error(str(args.event), str(args.host), exc)
        out = {}
    sys.stdout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd or os.getcwd()).expanduser().resolve()
    ws = detect_hardware_workspace(cwd)
    home = Path.home().resolve()
    checks = [
        ("antigravity (plugin)", Path(__file__).resolve().parent.parent / "plugin" / "hooks.json"),
        ("antigravity (installed)", home / ".gemini" / "config" / "plugins" / "veriment" / "hooks.json"),
        ("antigravity (user)", home / ".gemini" / "config" / "hooks.json"),
        ("claude (global)", home / ".claude" / "settings.json"),
        ("codex (global)", home / ".codex" / "hooks.json"),
    ]
    rows: List[Dict[str, Any]] = []
    for label, p in checks:
        installed = False
        if p.is_file():
            txt = p.read_text(encoding="utf-8", errors="ignore")
            installed = (
                (VERIMENT_HOOK_MARKER in txt)
                or (VERIMENT_CLI_MARKER in txt)
                or (ANTIGRAVITY_HOOK_NAME in txt)
            )
        rows.append({"label": label, "path": str(p), "installed": installed})
    if getattr(args, "json", False):
        out: Dict[str, Any] = {
            "hooks": rows,
            "workspace": {
                "project_name": ws["project_name"],
                "project_root": str(ws["project_root"]),
                "live_dir": str(resolve_project_live_dir(ws["project_root"])),
                "markers": ws["markers"],
            } if ws else None,
        }
        print(json.dumps(out, indent=2))
        return 0
    print("=== Veriment Cross-Host Hooks Status ===")
    for r in rows:
        tag = "[OK]" if r["installed"] else "[--]"
        print(f"  {tag} {r['label']:24s} | {r['path']}")
    if ws:
        live = resolve_project_live_dir(ws["project_root"])
        print(f"\nWorkspace: {ws['project_name']} ({ws['project_root']})")
        print(f"Live dir : {live}")
    else:
        print(f"\nWorkspace: non-hardware directory ({cwd})")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="env-hooks",
        description="Universal cross-host agent lifecycle hooks for Veriment (Antigravity, Claude Code, Codex).",
    )
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p_inst = sub.add_parser("install", help="Merge Veriment lifecycle hooks into host configs.")
    grp = p_inst.add_mutually_exclusive_group()
    grp.add_argument("--global", dest="global_scope", action="store_true", help="Install into global user/plugin configs (default).")
    grp.add_argument(
        "--project",
        nargs="?",
        const="__CWD__",
        default=None,
        help="Install into project-local configs (.agents/, .claude/, .codex/).",
    )
    p_inst.add_argument("--hosts", nargs="+", choices=list(SUPPORTED_HOSTS), default=list(SUPPORTED_HOSTS))
    p_inst.add_argument("--dry-run", action="store_true", help="Preview merged configs without writing files.")
    p_inst.add_argument("--python-cmd", default=None, help="Override python executable used in hook commands.")
    p_inst.add_argument("--update-repo-plugin", action="store_true", help="Also rewrite tracked Veriment plugin/hooks.json.")
    p_inst.add_argument("--json", action="store_true", help="Print JSON summary.")
    p_inst.set_defaults(func=_cmd_install)

    p_run = sub.add_parser("run", help="Execute a single lifecycle hook event reading JSON from stdin.")
    p_run.add_argument("event", choices=["session-start", "pre-invocation", "user-prompt", "post-tool", "stop"])
    p_run.add_argument("--host", required=True, choices=list(SUPPORTED_HOSTS))
    p_run.set_defaults(func=_cmd_run)

    p_st = sub.add_parser("status", help="Inspect hook installation and live workspace state.")
    p_st.add_argument("--cwd", default=None, help="Workspace path to inspect.")
    p_st.add_argument("--json", action="store_true", help="Print JSON summary.")
    p_st.set_defaults(func=_cmd_status)

    args = ap.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
