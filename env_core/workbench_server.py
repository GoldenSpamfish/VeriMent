"""Stateless Multi-Project Workbench HTTP Daemon & REST API (`env_core.workbench_server`).

Zero-RAM-geometry stdlib HTTP server built on `env_core.local_server.bind_local_server`:
  - Serves the Unified 100dvh 4-Tab Workbench SPA (`env_core/workbench.html`)
    plus strictly allowlisted local assets (`/assets/three_viewer.min.js`, `/assets/ext_apps_with_deps.js`).
  - Manages daemon lockfile `<veriment_home>/workbench.lock` with `ensure_workbench_running(...)`.
  - Default binds strictly to `127.0.0.1:8765`. With `--remote`, binds `0.0.0.0` (or explicit host),
    enforces a strong random bearer token (query `?token=...` setting an `HttpOnly` cookie,
    `Authorization: Bearer ...`, or cookie), and strictly allowlists project IDs from `projects.json`
    with zero path traversal.
  - Streams 3D scene JSONs straight from disk with `ETag` / `If-None-Match` `304` support.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import gzip
import hashlib
import hmac
import html
import http.cookies
import http.server
import importlib
import importlib.metadata
import json
import mimetypes
import os
from pathlib import Path
import contextlib
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlparse
import urllib.error
import urllib.request
import webbrowser
import yaml

from env_core import assembly, blockouts, bugs, buying, cad_context, cad_diff, cad_model, cad_repo, check_freshness, comments, compute, folders, goals, harnesses, machines, make, motion, part_edit, parts_info, sync, views, waits, workbench_modes
from env_core.live_viewer import (
    _atomic_write_json,
    _is_safe_project_id,
    _safe_read_json,
    _sanitize_id,
    get_project_entry,
    list_registered_projects,
    read_project_heartbeat,
    read_project_live_snapshot,
    register_project,
    resolve_project_live_dir,
    resolve_veriment_home,
    write_steer_note,
)
from env_core.local_server import bind_local_server, detect_lan_ip
from env_core.project_git import bootstrap_new_project
from env_core.reqs_studio import (
    build_requirements_state,
    remove_declared_joint,
    save_requirement_edits,
)
from env_core.requirements_lock import write_requirements_lock
from env_core.review_widget import build_review_app_html
from env_core.schema import DesignIR
from env_core.user_profile import (
    ENV_ROOT,
    _deep_merge,
    build_setup_state,
    init_personal_workspace,
    load_profile,
    resolve_active_inventory_dir,
    save_home_config,
    save_profile,
)


def _resolve_workbench_version() -> str:
    try:
        return importlib.metadata.version("veriment")
    except Exception:
        return "0.13.0"


WORKBENCH_VERSION = _resolve_workbench_version()
DEFAULT_WORKBENCH_PORT = 8765
TOKEN_COOKIE_NAME = "veriment_token"
LEGACY_TOKEN_COOKIE_NAME = "veriment_wb_token"
MAX_POST_BYTES = 32 * 1024 * 1024  # 32 MiB (covers mobile shop photo uploads)

_LOOPBACK_HOSTS: Set[str] = {"127.0.0.1", "localhost", "::1"}
_ALLOWED_INVENTORY_IMAGE_EXTS: Set[str] = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

ENV_CORE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = ENV_CORE_DIR / "assets"
DOCS_ASSETS_DIR = ENV_ROOT / "docs" / "assets"
BRANDS_ASSETS_DIR = DOCS_ASSETS_DIR / "brands"
WORKBENCH_HTML_PATH = ENV_CORE_DIR / "workbench.html"

ALLOWED_ASSETS: Dict[str, Tuple[Path, str]] = {
    "guide_markdown.js": (ASSETS_DIR / "guide_markdown.js", "application/javascript; charset=utf-8"),
    "draw.js": (ASSETS_DIR / "draw.js", "application/javascript; charset=utf-8"),
    "comments.js": (ASSETS_DIR / "comments.js", "application/javascript; charset=utf-8"),
    "views.js": (ASSETS_DIR / "views.js", "application/javascript; charset=utf-8"),
    "modes.js": (ASSETS_DIR / "modes.js", "application/javascript; charset=utf-8"),
    "plan.js": (ASSETS_DIR / "plan.js", "application/javascript; charset=utf-8"),
    "bugs.js": (ASSETS_DIR / "bugs.js", "application/javascript; charset=utf-8"),
    "art.js": (ASSETS_DIR / "art.js", "application/javascript; charset=utf-8"),
    "tools3d.js": (ASSETS_DIR / "tools3d.js", "application/javascript; charset=utf-8"),
    "inspect.js": (ASSETS_DIR / "inspect.js", "application/javascript; charset=utf-8"),
    "play.js": (ASSETS_DIR / "play.js", "application/javascript; charset=utf-8"),
    "build3d.js": (ASSETS_DIR / "build3d.js", "application/javascript; charset=utf-8"),
    "motion.js": (ASSETS_DIR / "motion.js", "application/javascript; charset=utf-8"),
    "dimensions.js": (ASSETS_DIR / "dimensions.js", "application/javascript; charset=utf-8"),
    "routes.js": (ASSETS_DIR / "routes.js", "application/javascript; charset=utf-8"),
    "diff3d.js": (ASSETS_DIR / "diff3d.js", "application/javascript; charset=utf-8"),
    "labels.js": (ASSETS_DIR / "labels.js", "application/javascript; charset=utf-8"),
    "board.js": (ASSETS_DIR / "board.js", "application/javascript; charset=utf-8"),
    "wait.js": (ASSETS_DIR / "wait.js", "application/javascript; charset=utf-8"),
    "method.js": (ASSETS_DIR / "method.js", "application/javascript; charset=utf-8"),
    "three_viewer.min.js": (ASSETS_DIR / "three_viewer.min.js", "application/javascript; charset=utf-8"),
    "ext_apps_with_deps.js": (ASSETS_DIR / "ext_apps_with_deps.js", "application/javascript; charset=utf-8"),
    "ui_theme.css": (ENV_CORE_DIR / "ui_theme.css", "text/css; charset=utf-8"),
    "three.LICENSE.txt": (ASSETS_DIR / "three.LICENSE.txt", "text/plain; charset=utf-8"),
    "ext_apps.LICENSE.txt": (ASSETS_DIR / "ext_apps.LICENSE.txt", "text/plain; charset=utf-8"),
}

_SKIP_SCAN_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".reqs_backups",
    "stl_cache",
    "scratch",
    "backups",
}

_ALLOWED_PROMOTION_TAGS = {
    "DRAFT / UNTESTED": "DRAFT / UNTESTED",
    "READY / TESTED": "READY / TESTED",
    "BLOCKED / AWAITING HARDWARE": "BLOCKED / AWAITING HARDWARE",
}

_PROMOTION_LOCK = threading.Lock()
BOARD_LOCK = threading.Lock()
MAKE_LOCK = threading.Lock()
_INVENTORY_LOCK = threading.Lock()
_PROJ_LOCKS_META = threading.Lock()
_BOARD_LOCKS: Dict[str, threading.Lock] = {}
_MAKE_LOCKS: Dict[str, threading.Lock] = {}
_DISCOVERY_CACHE_LOCK = threading.Lock()
_DISCOVERY_CACHE: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
_HTML_PIC_CACHE_LOCK = threading.Lock()
_HTML_PIC_CACHE: Dict[Tuple[str, int, int, str], Tuple[Optional[bytes], str]] = {}
_MAKE_JOBS_LOCK = threading.Lock()
_MAKE_JOBS: Dict[str, Dict[str, Any]] = {}


def _get_project_lock(table: Dict[str, threading.Lock], root: Path) -> threading.Lock:
    key = os.path.normcase(str(Path(root).resolve()))
    with _PROJ_LOCKS_META:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


def _format_host_port(host: str, port: int) -> str:
    h = str(host or "127.0.0.1").strip()
    if ":" in h and not (h.startswith("[") and h.endswith("]")):
        h = f"[{h}]"
    return f"{h}:{int(port)}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_within(target: Path, parent: Path) -> bool:
    try:
        target.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _has_traversal_tokens(raw_path: str) -> bool:
    decoded = unquote(raw_path)
    for sample in (raw_path, decoded):
        if "\x00" in sample or "\\" in sample:
            return True
        for seg in sample.split("/"):
            if seg == "..":
                return True
    return False


def _is_loopback_host(host: Optional[str]) -> bool:
    cleaned = str(host or "").strip().strip("[]").lower()
    return cleaned in _LOOPBACK_HOSTS


def _extract_host_without_port(raw_host: str) -> str:
    """Extract lowercase hostname/IP from HTTP Host header (supports IPv6 `[::1]:port`)."""
    h = str(raw_host or "").strip()
    if not h or any(ch in h for ch in (" ", "\t", "/", "\\", "@", "\r", "\n")):
        return ""
    if h.startswith("["):
        end = h.find("]")
        if end <= 1:
            return ""
        rest = h[end + 1 :]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return ""
        return h[1:end].lower()
    if h.count(":") == 1:
        name, port_s = h.split(":", 1)
        if not port_s.isdigit():
            return ""
        return name.lower()
    if ":" in h:
        # Unbracketed IPv6 literal without port
        return h.lower()
    return h.lower()


def _detect_local_interface_ips() -> Set[str]:
    ips: Set[str] = set()
    try:
        host_name = socket.gethostname()
        if host_name:
            ips.add(host_name.lower())
        for info in socket.getaddrinfo(host_name, None):
            addr = str(info[4][0]).split("%", 1)[0].strip().lower()
            if addr:
                ips.add(addr)
    except Exception:
        pass
    lan = detect_lan_ip()
    if lan:
        ips.add(lan.lower())
    ts = detect_tailscale_ip()
    if ts:
        ips.add(ts.lower())
    return ips


def _build_allowed_hosts(
    *,
    bind_host: str,
    display_host: str,
    is_remote: bool,
    explicit_allowed: Optional[Iterable[str]] = None,
) -> Set[str]:
    allowed: Set[str] = set(_LOOPBACK_HOSTS)
    for cand in (bind_host, display_host):
        c = _extract_host_without_port(cand or "")
        if c and c not in ("0.0.0.0", "::"):
            allowed.add(c)
    if is_remote:
        allowed.update(_detect_local_interface_ips())
    for raw_h in (explicit_allowed or []):
        c = _extract_host_without_port(str(raw_h))
        if c:
            allowed.add(c)
    env_hosts = os.environ.get("VERIMENT_ALLOWED_HOSTS", "").strip()
    if env_hosts:
        for item in env_hosts.split(","):
            c = _extract_host_without_port(item)
            if c:
                allowed.add(c)
    return allowed


def _render_token_prompt_html(preserve_params: List[Tuple[str, str]], invalid: bool = False) -> bytes:
    """Minimal dark HTML 401 token prompt page for browser visits to tokenized servers."""
    hidden_inputs = "".join(
        f'<input type="hidden" name="{_html_escape(k)}" value="{_html_escape(v)}" />'
        for k, v in preserve_params
        if k != "token"
    )
    err_html = '<p class="err">Invalid token. Please try again.</p>' if invalid else ""
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<meta name="referrer" content="no-referrer" />
<title>Veriment Workbench — Access Token</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#141414;color:#e5e7eb;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif}}
  .box{{width:100%;max-width:360px;background:#1e1e1e;border:1px solid #2f2f2f;padding:24px}}
  h1{{margin:0 0 6px;font-size:15px;font-weight:600;color:#f3f4f6}}
  p{{margin:0 0 16px;font-size:12px;color:#9ca3af}}
  .err{{color:#f87171;margin-bottom:12px}}
  input[type=password]{{width:100%;padding:9px 10px;background:#141414;border:1px solid #3f3f46;color:#f3f4f6;font-size:13px;outline:none;margin-bottom:12px}}
  input[type=password]:focus{{border-color:#3b82f6}}
  button{{width:100%;padding:9px 12px;background:#3b82f6;border:0;color:#fff;font-size:13px;font-weight:600;cursor:pointer}}
  button:hover{{background:#2563eb}}
</style>
</head>
<body>
  <form class="box" method="GET" action="/">
    <h1>Veriment Workbench</h1>
    <p>Enter the remote access token printed by the server.</p>
    {err_html}
    {hidden_inputs}
    <input type="password" name="token" placeholder="Access token" autocomplete="off" required autofocus />
    <button type="submit">Unlock Workbench</button>
  </form>
</body>
</html>
"""
    return page.encode("utf-8")


def _html_escape(val: str) -> str:
    return (
        str(val)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _merge_profile_equipment(
    existing_profile: Dict[str, Any],
    incoming_equipment: Any,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Map simple equipment string/list into `manufacturing.in_house_equipment` preserving existing rich dicts."""
    existing_list = list(((existing_profile.get("manufacturing") or {}).get("in_house_equipment")) or [])
    by_key: Dict[str, Dict[str, Any]] = {}
    for item in existing_list:
        if isinstance(item, dict):
            nm = str(item.get("name") or "").strip().lower()
            iid = str(item.get("id") or "").strip().lower()
            if nm:
                by_key[nm] = dict(item)
            if iid:
                by_key[iid] = dict(item)

    if isinstance(incoming_equipment, str):
        raw_items: List[Any] = [s.strip() for s in incoming_equipment.split(",") if s.strip()]
    elif isinstance(incoming_equipment, list):
        raw_items = list(incoming_equipment)
    else:
        raw_items = []

    out_dicts: List[Dict[str, Any]] = []
    out_names: List[str] = []
    seen_keys: Set[str] = set()
    for elem in raw_items:
        if isinstance(elem, dict):
            nm = str(elem.get("name") or elem.get("id") or "").strip()
            if not nm:
                continue
            k = nm.lower()
            if k in seen_keys:
                continue
            seen_keys.add(k)
            base = dict(by_key.get(k) or by_key.get(str(elem.get("id") or "").strip().lower()) or {})
            base.update(elem)
            base.setdefault("name", nm)
            base.setdefault("id", _sanitize_id(nm.lower(), "machine"))
            out_dicts.append(base)
            out_names.append(str(base.get("name") or nm))
        else:
            nm = str(elem or "").strip()
            if not nm:
                continue
            k = nm.lower()
            if k in seen_keys:
                continue
            seen_keys.add(k)
            if k in by_key:
                kept = dict(by_key[k])
                out_dicts.append(kept)
                out_names.append(str(kept.get("name") or nm))
            else:
                entry = {"id": _sanitize_id(k, "machine"), "name": nm, "kind": "custom"}
                out_dicts.append(entry)
                out_names.append(nm)
    return out_dicts, out_names


def _normalize_str_list(raw: Any) -> List[str]:
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(",") if s.strip()]
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return []


def detect_tailscale_ip() -> Optional[str]:
    """Best-effort pure-stdlib check for a Tailscale CGNAT IPv4 (100.64.0.0/10)."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in infos:
            ip = str(info[4][0])
            parts = ip.split(".")
            if len(parts) == 4 and parts[0] == "100":
                second = int(parts[1])
                if 64 <= second <= 127:
                    return ip
    except Exception:
        pass
    return None


# ==============================================================================
# 1. Daemon Lockfile & Lifecycle Helpers
# ==============================================================================

def get_workbench_lock_path() -> Path:
    return resolve_veriment_home() / "workbench.lock"


def read_workbench_lock() -> Optional[Dict[str, Any]]:
    return _safe_read_json(get_workbench_lock_path())


def _write_workbench_lock(lock_data: Dict[str, Any]) -> Path:
    lp = get_workbench_lock_path()
    _atomic_write_json(lp, lock_data)
    return lp


def _remove_workbench_lock_if_owned(pid: int, port: int) -> None:
    lp = get_workbench_lock_path()
    cur = _safe_read_json(lp)
    if cur and int(cur.get("pid", -1)) == int(pid) and int(cur.get("port", -1)) == int(port):
        try:
            lp.unlink()
        except OSError:
            pass


def probe_workbench_health(host: str, port: int, *, timeout: float = 0.6) -> Optional[Dict[str, Any]]:
    """Query `GET /api/health` on a candidate workbench server (bypasses system proxies)."""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    url = f"http://{_format_host_port(probe_host, int(port))}/api/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("ok") and data.get("service") == "veriment-workbench":
                return data
    except Exception:
        return None
    return None


# ==============================================================================
# 2. Read-Only Project Auto-Discovery & Promotion Queue Parser
# ==============================================================================

def _walk_limited(base: Path, *, max_depth: int = 2) -> List[Path]:
    """Bounded, read-only directory scan skipping venv/git/cache directories."""
    if not base.is_dir():
        return []
    found: List[Path] = []
    stack: List[Tuple[Path, int]] = [(base, 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            with os.scandir(cur) as it:
                for ent in it:
                    name = ent.name
                    if name.startswith(".") and name not in (".", ".."):
                        continue
                    if ent.is_dir(follow_symlinks=False):
                        if depth < max_depth and name not in _SKIP_SCAN_DIRS:
                            stack.append((Path(ent.path), depth + 1))
                    elif ent.is_file(follow_symlinks=False):
                        found.append(Path(ent.path))
        except OSError:
            continue
    return found


def _make_discovered_cid(prefix: str, rel_path: str, used: set) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", Path(rel_path).stem.lower()).strip("_")[:48] or "doc"
    cand = _sanitize_id(f"{prefix}_{slug}", prefix)
    if cand not in used:
        used.add(cand)
        return cand
    i = 2
    while f"{cand}_{i}" in used:
        i += 1
    final_id = f"{cand}_{i}"
    used.add(final_id)
    return final_id


def parse_promotion_queue_md(pq_path: Path) -> Dict[str, Any]:
    """Read-only parser for `PROMOTION_QUEUE.md` open items."""
    if not pq_path.is_file():
        return {"exists": False, "path": str(pq_path), "open_items": [], "counts": {}}
    try:
        text = pq_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"exists": False, "path": str(pq_path), "open_items": [], "counts": {}}

    open_items: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    lines = text.splitlines()
    has_open_heading = any(re.match(r"^##\s+Open Items\b", ln.strip(), re.IGNORECASE) for ln in lines)
    in_open = not has_open_heading
    for line in lines:
        s = line.strip()
        if re.match(r"^##\s+Open Items\b", s, re.IGNORECASE):
            in_open = True
            continue
        if has_open_heading and in_open and re.match(r"^##\s+", s):
            in_open = False
            continue
        if in_open and s.startswith("- [ ] "):
            body = s[6:].strip()
            tag = "OPEN"
            m_tag = re.search(r"\[(DRAFT / UNTESTED|READY / TESTED|BLOCKED / AWAITING HARDWARE|NEEDS REVIEW)\]", body)
            if m_tag:
                tag = m_tag.group(1)
            counts[tag] = counts.get(tag, 0) + 1
            clean_body = re.sub(r"^\*\*\[[^\]]+\]\s*", "", body)
            if "**:" in clean_body:
                t_part, d_part = clean_body.split("**:", 1)
                item_title = t_part.strip().strip("[]* ")
                item_desc = d_part.strip()
            else:
                item_title = clean_body[:96].strip("* ")
                item_desc = body
            open_items.append(
                {
                    "tag": tag,
                    "status": tag,
                    "title": item_title,
                    "description": item_desc,
                    "text": body,
                }
            )

    return {
        "exists": True,
        "path": str(pq_path),
        "open_count": len(open_items),
        "counts": counts,
        "open_items": open_items,
    }


def append_promotion_queue_item(
    pq_path: Path,
    *,
    tag: str,
    title: str,
    description: str,
    project_label: str = "",
    component: str = "",
    source: str = "",
    test_evidence: str = "",
) -> Dict[str, Any]:
    """Atomically append a structured entry under `## Open Items` in `PROMOTION_QUEUE.md`."""
    raw_tag = str(tag or "DRAFT / UNTESTED").strip().strip("[]").upper()
    norm_tag = _ALLOWED_PROMOTION_TAGS.get(raw_tag)
    if not norm_tag:
        raise ValueError(
            f"Invalid promotion tag '{tag}'. Allowed: {sorted(_ALLOWED_PROMOTION_TAGS.keys())}"
        )
    clean_title = " ".join(str(title or "").split())
    clean_desc = " ".join(str(description or "").split())
    if not clean_title and not clean_desc:
        raise ValueError("Promotion queue entry requires a non-empty title or description")

    scope_bits = [b for b in (" ".join(str(project_label).split()), " ".join(str(component).split())) if b]
    if clean_title:
        header_part = f"[{' / '.join(scope_bits)} — {clean_title}]" if scope_bits else f"[{clean_title}]"
    else:
        header_part = f"[{' / '.join(scope_bits)}]" if scope_bits else "[Core]"

    ev_bits: List[str] = []
    if str(source or "").strip():
        ev_bits.append(f"**Source:** {' '.join(str(source).split())}")
    if str(test_evidence or "").strip():
        ev_bits.append(f"**Test Evidence:** {' '.join(str(test_evidence).split())}")
    suffix = f" ({'; '.join(ev_bits)})" if ev_bits else ""
    body_text = f": {clean_desc}" if clean_desc else ""
    bullet = f"- [ ] **[{norm_tag}] {header_part}**{body_text}{suffix}"

    with _PROMOTION_LOCK:
        pq_path.parent.mkdir(parents=True, exist_ok=True)
        if pq_path.is_file():
            orig = pq_path.read_text(encoding="utf-8", errors="replace")
            lines = orig.splitlines()
        else:
            lines = [
                "# Veriment Promotion Queue",
                "",
                "## Open Items",
                "",
                "---",
                "",
                "## Promoted / Closed",
            ]

        open_idx: Optional[int] = None
        for idx, ln in enumerate(lines):
            if re.match(r"^##\s+Open Items\b", ln.strip(), re.IGNORECASE):
                open_idx = idx
                break

        if open_idx is None:
            lines.extend(["", "## Open Items", "", bullet])
        else:
            insert_at = len(lines)
            for idx in range(open_idx + 1, len(lines)):
                st = lines[idx].strip()
                if st == "---" or re.match(r"^##\s+", st):
                    insert_at = idx
                    break
            # Trim trailing blank lines right before separator, then re-pad cleanly
            while insert_at > open_idx + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            insertion = ["", bullet, ""] if insert_at < len(lines) else ["", bullet]
            lines = lines[:insert_at] + insertion + lines[insert_at:]

        new_text = "\n".join(lines).rstrip() + "\n"
        tmp = pq_path.parent / f".{pq_path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, pq_path)

    parsed = parse_promotion_queue_md(pq_path)
    return {
        "added": True,
        "path": str(pq_path),
        "tag": norm_tag,
        "entry": bullet,
        "open_count": parsed.get("open_count", 0),
        "open_items": parsed.get("open_items", []),
    }


_PICTURE_SRC = re.compile(r"""(<img\b[^>]*?\bsrc\s*=\s*)(["'])([^"'<>]+?\.(?:png|jpe?g|webp|gif))\2""", re.IGNORECASE)
_PICTURES_MAX_BYTES = 24 * 1024 * 1024


def _html_with_pictures(page: Path, root: Path) -> Optional[bytes]:
    """The page with its own pictures put inside it, or None if it has none to add.

    Reports name their pictures by relative path, but the workbench serves a page under an ID, where those paths lead nowhere.
    Only pictures inside the project are read.
    """
    try:
        text = page.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    left, added = _PICTURES_MAX_BYTES, 0

    def put(m: "re.Match[str]") -> str:
        nonlocal left, added
        src = unquote(html.unescape(m[3]))
        if re.match(r"[a-z][a-z0-9+.-]*:|[/\\\\]", src, re.IGNORECASE):
            return m[0]
        try:
            f = (page.parent / src).resolve()
            if not _is_within(f, root.resolve()) or not f.is_file() or f.stat().st_size > left:
                return m[0]
            data = f.read_bytes()
        except (OSError, ValueError):
            return m[0]
        left -= len(data)
        added += 1
        kind = mimetypes.guess_type(f.name)[0] or "image/png"
        return f"{m[1]}{m[2]}data:{kind};base64,{base64.b64encode(data).decode('ascii')}{m[2]}"

    out = _PICTURE_SRC.sub(put, text)
    return out.encode("utf-8") if added else None


def _parse_critic_ledger(project_root: Path) -> Dict[str, Any]:
    ledger_path = project_root / "reports" / "adversarial_critic_ledger.json"
    if not ledger_path.is_file():
        return {
            "exists": False,
            "rel_path": "reports/adversarial_critic_ledger.json",
            "verdict": None,
            "open_critical": 0,
            "open_major": 0,
            "open_minor": 0,
            "total_findings": 0,
            "findings": [],
        }
    data = _safe_read_json(ledger_path)
    if not data:
        return {"exists": True, "rel_path": "reports/adversarial_critic_ledger.json", "error": "Unreadable JSON", "open_critical": 0, "findings": []}

    from solvers.adversarial_critic_gate import classify_finding  # the gate owns the rules for what counts as open

    findings = [dict(f) for f in (data.get("findings") or []) if isinstance(f, dict)]
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}

    open_crit = 0
    open_maj = 0
    open_min = 0
    resolved_cnt = 0
    waived_cnt = 0
    for f in findings:
        sev, f["is_open"] = classify_finding(f)
        if not f["is_open"]:
            if str(f.get("status")).strip().upper() == "RESOLVED":
                resolved_cnt += 1
            else:
                waived_cnt += 1
            continue
        if sev == "CRITICAL":
            open_crit += 1
        elif sev == "MAJOR":
            open_maj += 1
        else:
            open_min += 1

    if not findings and isinstance(summary.get("open_or_partial_critical"), int):
        open_crit = int(summary["open_or_partial_critical"])

    return {
        "exists": True,
        "rel_path": "reports/adversarial_critic_ledger.json",
        "generated_utc": data.get("generated_utc") or data.get("reviewed_at_utc") or "",
        "revision": data.get("revision") or "",
        "verdict": "NO_GO" if open_crit > 0 else (summary.get("verdict") or data.get("verdict")),
        "summary": summary,
        "total_findings": len(findings) or int(summary.get("total_findings", 0)),
        "open_critical": open_crit,
        "open_major": open_maj,
        "open_minor": open_min,
        "resolved_count": resolved_cnt,
        "waived_count": waived_cnt,
        "findings": findings,
    }


def _parse_grade_cards(project_root: Path) -> Dict[str, Any]:
    dossier_dir = project_root / "reports" / "env_dossier"
    cards_path = dossier_dir / "grade_cards.json"
    cov_path = dossier_dir / "coverage_report.json"

    cov = _safe_read_json(cov_path) if cov_path.is_file() else None
    partial = not cards_path.is_file()
    # No full grading run: use the per-subsystem runs, newest result for each check
    sources = sorted(dossier_dir.glob("subsystem_*_cards.json")) if partial else [cards_path]
    if not sources:
        return {
            "exists": False,
            "rel_path": "reports/env_dossier/grade_cards.json",
            "verdict": (cov or {}).get("verdict"),
            "counts": {},
            "cards": [],
        }
    raw_cards: List[Any] = []
    for src in sources:
        try:
            got = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw_cards.extend(c for c in got if isinstance(c, dict)) if isinstance(got, list) else None
    if partial:
        cov = None
        # File dates reset when a project is cloned, so go by the time stored in each result
        raw_cards.sort(key=lambda c: str(c.get("timestamp_utc") or ""))
        raw_cards = list({str(c.get("check_id")): c for c in raw_cards}.values())

    counts: Dict[str, int] = {}
    compact: List[Dict[str, Any]] = []
    for c in raw_cards:
        if not isinstance(c, dict):
            continue
        st = str(c.get("status") or "UNVERIFIED").upper()
        counts[st] = counts.get(st, 0) + 1
        compact.append(
            {
                "check_id": c.get("check_id", ""),
                "title": c.get("title", ""),
                "discipline": c.get("discipline", ""),
                "tier": c.get("tier", 0),
                "status": st,
                "summary": c.get("summary", ""),
                "margin": c.get("margin"),
                "timestamp_utc": c.get("timestamp_utc", ""),
            }
        )

    verdict = (cov or {}).get("verdict")
    if not verdict:
        if counts.get("FAIL", 0) > 0 or counts.get("ERROR", 0) > 0:
            verdict = "NO_GO"
        elif counts.get("PASS", 0) > 0:
            # Without the coverage report, nobody knows which required checks are missing
            verdict = "CONDITIONAL_GO"

    try:
        mtime = max(p.stat().st_mtime for p in sources)
    except OSError:
        mtime = 0.0

    return {
        "exists": True,
        "partial": partial,
        "rel_path": sources[-1].relative_to(project_root).as_posix(),
        "mtime": mtime,
        "verdict": verdict,
        "coverage_pct": (cov or {}).get("coverage_pct"),
        "counts": counts,
        "total": len(compact),
        "cards": compact,
    }


def project_verdict(grade_cards: Dict[str, Any], critic: Dict[str, Any], missed: int = 0) -> str:
    """One verdict for the project. Only finished checks can give GO; the critic and a missed fixed requirement can only block."""
    if missed:
        return "NO_GO"
    declared = str(critic.get("verdict") or "").upper().replace("-", "_").replace(" ", "_")
    if int(critic.get("open_critical") or 0) > 0 or declared == "NO_GO":
        return "NO_GO"
    graded = str(grade_cards.get("verdict") or "NOT_CHECKED")
    if graded == "NO_GO":
        return graded
    counts = grade_cards.get("counts") or {}
    if not any(counts.get(k, 0) for k in ("PASS", "WARN", "MARGINAL", "FAIL", "ERROR")):
        return "NOT_CHECKED"
    return graded


def _discover_calibration_records(project_root: Path) -> List[Dict[str, Any]]:
    cal_dir = project_root / "calibration" / "records"
    if not cal_dir.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for p in sorted(cal_dir.glob("*.y*ml")):
        if not p.is_file():
            continue
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(doc, dict):
                out.append(
                    {
                        "filename": p.name,
                        "rel_path": p.relative_to(project_root).as_posix(),
                        "record_id": doc.get("record_id", p.stem),
                        "date": str(doc.get("date", "")),
                        "material_or_subsystem": doc.get("material_or_subsystem", ""),
                        "measurements": list(doc.get("measurements") or []),
                        "notes": doc.get("notes", ""),
                    }
                )
        except Exception:
            continue
    return out


def _discover_assembly_sequence(project_root: Path, live_dir: Path) -> Optional[Dict[str, Any]]:
    candidates = [
        project_root / "assembly_sequence.json",
        project_root / "cad" / "assembly_sequence.json",
        project_root / "docs" / "assembly_sequence.json",
        project_root / "reports" / "assembly_sequence.json",
        project_root / "reports" / "env_dossier" / "assembly_sequence.json",
        live_dir / "assembly_sequence.json",
    ]
    for c in candidates:
        if c.is_file():
            doc = _safe_read_json(c)
            if doc is not None:
                rel = c.relative_to(project_root).as_posix() if _is_within(c, project_root) else c.name
                steps = doc.get("steps") if isinstance(doc.get("steps"), list) else []
                return {"rel_path": rel, "steps": steps, "data": doc}
    return None


def _html_with_pictures_cached(page: Path, root: Path) -> Tuple[Optional[bytes], str]:
    """Stat-cached `_html_with_pictures` returning `(bytes_or_None, etag)`."""
    try:
        st = page.stat()
        key = (str(page.resolve()), int(st.st_mtime_ns), int(st.st_size), str(root.resolve()))
    except OSError:
        return None, ""
    with _HTML_PIC_CACHE_LOCK:
        hit = _HTML_PIC_CACHE.get(key)
        if hit is not None:
            return hit
    data = _html_with_pictures(page, root)
    if data is not None:
        etag = f'"{hashlib.sha256(data).hexdigest()[:16]}"'
    else:
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    with _HTML_PIC_CACHE_LOCK:
        if len(_HTML_PIC_CACHE) >= 64:
            _HTML_PIC_CACHE.clear()
        _HTML_PIC_CACHE[key] = (data, etag)
    return data, etag


def _discovery_stat_sig(root: Path) -> Tuple[Any, ...]:
    """Fast stat signature of key files & directories inspected by `discover_project_artifacts`."""
    probes = [
        root,
        root / "PROJECT_STATE.md",
        root / "system.yaml",
        root / "requirements.lock.json",
        root / "PROMOTION_QUEUE.md",
        root / "reports" / "adversarial_critic_ledger.json",
        root / "reports" / "env_dossier",
        root / "reports" / "env_dossier" / "grade_cards.json",
        root / "reports" / "env_dossier" / "coverage_report.json",
        root / "docs",
        root / "reports",
        root / "eda",
        root / "electronics",
        root / "calibration" / "records",
    ]
    sig: List[Any] = []
    for p in probes:
        try:
            st = p.stat()
            sig.append((int(st.st_mtime_ns), int(st.st_size)))
        except OSError:
            sig.append((-1, -1))
    # Also stat files inside scanned directories so in-place edits invalidate immediately
    sub_sig: List[Tuple[str, int, int]] = []
    for scan_dir, depth in (
        (root / "docs", 2),
        (root / "reports", 2),
        (root / "eda", 3),
        (root / "electronics", 3),
        (root / "calibration" / "records", 1),
    ):
        for fp in _walk_limited(scan_dir, max_depth=depth):
            try:
                st = fp.stat()
                sub_sig.append((str(fp), int(st.st_mtime_ns), int(st.st_size)))
            except OSError:
                continue
    sub_sig.sort()
    return (tuple(sig), tuple(sub_sig))


def discover_project_artifacts(project_root: Path) -> Dict[str, Any]:
    """Fast, strictly read-only auto-discovery of real project files on disk (stat-cached)."""
    root = project_root.resolve()
    cache_key = os.path.normcase(str(root))
    stat_sig = _discovery_stat_sig(root)
    with _DISCOVERY_CACHE_LOCK:
        hit = _DISCOVERY_CACHE.get(cache_key)
        if hit is not None and hit[0] == stat_sig:
            return copy.deepcopy(hit[1])
    res = _discover_project_artifacts_uncached(root)
    with _DISCOVERY_CACHE_LOCK:
        if len(_DISCOVERY_CACHE) >= 32:
            _DISCOVERY_CACHE.clear()
        _DISCOVERY_CACHE[cache_key] = (stat_sig, copy.deepcopy(res))
    return res


def _discover_project_artifacts_uncached(root: Path) -> Dict[str, Any]:
    """Uncached implementation of `discover_project_artifacts`."""
    used_cids: set = set()

    # 1. PROJECT_STATE.md
    ps_path = root / "PROJECT_STATE.md"
    if ps_path.is_file():
        try:
            ps_text = ps_path.read_text(encoding="utf-8", errors="replace")
            ps_stat = ps_path.stat()
            project_state: Dict[str, Any] = {
                "exists": True,
                "rel_path": "PROJECT_STATE.md",
                "mtime": ps_stat.st_mtime,
                "size_bytes": ps_stat.st_size,
                "preview": ps_text[:2400],
                "content": ps_text[:65536],
            }
        except OSError:
            project_state = {"exists": False, "rel_path": "PROJECT_STATE.md"}
    else:
        project_state = {"exists": False, "rel_path": "PROJECT_STATE.md"}

    # 2. system.yaml
    sys_path = root / "system.yaml"
    system_yaml: Dict[str, Any] = {"exists": False, "rel_path": "system.yaml"}
    if sys_path.is_file():
        try:
            raw_sys = yaml.safe_load(sys_path.read_text(encoding="utf-8")) or {}
            if isinstance(raw_sys, dict):
                proj_blk = raw_sys.get("project") if isinstance(raw_sys.get("project"), dict) else {}
                system_yaml = {
                    "exists": True,
                    "rel_path": "system.yaml",
                    "mtime": sys_path.stat().st_mtime,
                    "project_id": proj_blk.get("id", root.name),
                    "name": proj_blk.get("name", root.name),
                    "domain": proj_blk.get("domain", "general"),
                    "version": str(proj_blk.get("version", "")),
                    "description": proj_blk.get("description", ""),
                    "modules": list(proj_blk.get("modules") or raw_sys.get("modules") or []),
                    "bom_specs_count": len(raw_sys.get("bom_specs") or []),
                    "sections": [k for k in ("mechanical", "electronics", "thermal", "software", "fluids", "harness", "tolerance") if raw_sys.get(k)],
                }
        except Exception as exc:
            system_yaml = {"exists": True, "rel_path": "system.yaml", "error": str(exc)}

    # 3. requirements.lock.json
    lock_path = root / "requirements.lock.json"
    requirements_lock: Dict[str, Any] = {"exists": False, "rel_path": "requirements.lock.json"}
    if lock_path.is_file():
        ldoc = _safe_read_json(lock_path) or {}
        requirements_lock = {
            "exists": True,
            "rel_path": "requirements.lock.json",
            "locked_utc": ldoc.get("locked_utc") or "",
            "sha256": str(ldoc.get("snapshot_sha256") or ldoc.get("sha256") or "")[:16],
        }

    # 4. Critic ledger & Grade cards
    critic_ledger = _parse_critic_ledger(root)
    grade_cards = _parse_grade_cards(root)

    # 5. HTML & Markdown docs/reports discovery (wiring, build guides, dossiers, BOMs)
    wiring_htmls: List[Dict[str, Any]] = []
    build_guides_html: List[Dict[str, Any]] = []
    build_guides_md: List[Dict[str, Any]] = []
    reports_htmls: List[Dict[str, Any]] = []
    bom_files: List[Dict[str, Any]] = []
    html_id_map: Dict[str, Dict[str, Any]] = {}

    for scan_dir in (root / "docs", root / "reports"):
        for fp in sorted(_walk_limited(scan_dir, max_depth=2)):
            rel = fp.relative_to(root).as_posix()
            low = fp.name.lower()
            try:
                st = fp.stat()
                mtime = st.st_mtime
                size_bytes = st.st_size
            except OSError:
                mtime = 0.0
                size_bytes = 0

            if low.endswith(".html") or low.endswith(".htm"):
                if "wiring" in low or "harness" in low:
                    cid = _make_discovered_cid("wiring", rel, used_cids)
                    rec = {
                        "id": cid,
                        "label": fp.stem.replace("_", " ").title(),
                        "kind": "wiring",
                        "rel_path": rel,
                        "abs_path": str(fp.resolve()),
                        "mtime": mtime,
                        "size_bytes": size_bytes,
                    }
                    wiring_htmls.append(rec)
                    html_id_map[cid] = rec
                elif any(tok in low for tok in ("build_guide", "build-guide", "build_manual", "assembly_guide", "assembly_manual", "manual")):
                    cid = _make_discovered_cid("build", rel, used_cids)
                    rec = {
                        "id": cid,
                        "label": fp.stem.replace("_", " ").title(),
                        "kind": "build",
                        "rel_path": rel,
                        "abs_path": str(fp.resolve()),
                        "mtime": mtime,
                        "size_bytes": size_bytes,
                    }
                    build_guides_html.append(rec)
                    html_id_map[cid] = rec
                else:
                    cid = _make_discovered_cid("report", rel, used_cids)
                    rec = {
                        "id": cid,
                        "label": fp.stem.replace("_", " ").title(),
                        "kind": "report",
                        "rel_path": rel,
                        "abs_path": str(fp.resolve()),
                        "mtime": mtime,
                        "size_bytes": size_bytes,
                    }
                    reports_htmls.append(rec)
                    html_id_map[cid] = rec
            elif low.endswith(".md") and scan_dir.name == "docs":
                if any(tok in low for tok in ("build_guide", "build_manual", "assembly_guide", "integration_guide")):
                    build_guides_md.append(
                        {
                            "label": fp.stem.replace("_", " ").title(),
                            "rel_path": rel,
                            "mtime": mtime,
                            "size_bytes": size_bytes,
                        }
                    )
                elif "bom" in low:
                    bom_files.append({"label": fp.name, "rel_path": rel, "format": "md", "size_bytes": size_bytes})
            elif low.endswith(".csv") and "bom" in low:
                bom_files.append({"label": fp.name, "rel_path": rel, "format": "csv", "size_bytes": size_bytes})

    # Also check root-level BOM CSV/JSON files (e.g. Squid_V9_9_Master_BOM.csv)
    try:
        with os.scandir(root) as it:
            for ent in it:
                if ent.is_file() and "bom" in ent.name.lower() and ent.name.lower().endswith((".csv", ".json")):
                    bom_files.append(
                        {
                            "label": ent.name,
                            "rel_path": ent.name,
                            "format": Path(ent.name).suffix.lstrip(".").lower(),
                            "size_bytes": ent.stat().st_size,
                        }
                    )
    except OSError:
        pass

    # 6. KiCad PCBs in eda/ and electronics/
    kicad_pcbs: List[Dict[str, Any]] = []
    for eda_dir in (root / "eda", root / "electronics"):
        for fp in sorted(_walk_limited(eda_dir, max_depth=3)):
            if not fp.name.lower().endswith(".kicad_pcb") or fp.name.startswith("_autosave"):
                continue
            rel = fp.relative_to(root).as_posix()
            sch_sibling = fp.with_suffix(".kicad_sch")
            try:
                st = fp.stat()
                mtime = st.st_mtime
                size_bytes = st.st_size
            except OSError:
                mtime = 0.0
                size_bytes = 0
            kicad_pcbs.append(
                {
                    "name": fp.stem,
                    "rel_path": rel,
                    "has_schematic": sch_sibling.is_file(),
                    "mtime": mtime,
                    "size_bytes": size_bytes,
                }
            )

    # 7. PROMOTION_QUEUE.md & Bench Coupons
    promotion_queue = parse_promotion_queue_md(root / "PROMOTION_QUEUE.md")
    calibration_records = _discover_calibration_records(root)

    return {
        "project_state": project_state,
        "system_yaml": system_yaml,
        "requirements_lock": requirements_lock,
        "critic_ledger": critic_ledger,
        "grade_cards": grade_cards,
        "wiring_htmls": [{k: v for k, v in r.items() if k != "abs_path"} for r in wiring_htmls],
        "build_guides": {
            "html": [{k: v for k, v in r.items() if k != "abs_path"} for r in build_guides_html],
            "markdown": build_guides_md,
        },
        "reports_htmls": [{k: v for k, v in r.items() if k != "abs_path"} for r in reports_htmls],
        "kicad_pcbs": kicad_pcbs,
        "promotion_queue": promotion_queue,
        "bom_files": bom_files,
        "calibration_records": calibration_records,
        "_html_id_map": html_id_map,
    }


def _build_library_payload(kind: str = "all", query: str = "") -> Dict[str, Any]:
    """Lazily query connectors, wires, electronics components, PCB standards, materials, processes, and tools."""
    q = str(query or "").strip().lower()
    want = str(kind or "all").strip().lower()
    if want not in ("all", "connectors", "wires", "components", "pcb_standards", "materials", "processes", "tools"):
        want = "all"

    def _matches(obj: Any) -> bool:
        if not q:
            return True
        return q in json.dumps(obj, default=str).lower()

    out: Dict[str, Any] = {"kind": want, "query": q}
    elib: Any = None
    try:
        elib = importlib.import_module("env_core.electronics_lib")
    except Exception:
        elib = None

    if want in ("all", "connectors"):
        conn_items: List[Dict[str, Any]] = []
        seen_cids: Set[str] = set()
        if elib is not None:
            try:
                if hasattr(elib, "search_connectors") and callable(elib.search_connectors):
                    for item in elib.search_connectors(q) or []:
                        if isinstance(item, dict):
                            cid = str(item.get("id") or "")
                            if cid:
                                seen_cids.add(cid)
                            conn_items.append(item)
                elif hasattr(elib, "load_connectors") and callable(elib.load_connectors):
                    for cid, spec in (elib.load_connectors() or {}).items():
                        row = {"id": cid, **(spec if isinstance(spec, dict) else {"value": spec})}
                        if _matches(row):
                            seen_cids.add(cid)
                            conn_items.append(row)
            except Exception:
                pass
        try:
            from env_core import connectors as _conn

            for fid, spec in _conn.FAMILIES.items():
                if fid in seen_cids:
                    continue
                row = {k: v for k, v in spec.items() if not callable(v)}
                row["id"] = fid
                if callable(spec.get("size")):
                    try:
                        s2 = spec["size"](2)
                        row["sample_2pin_size_mm"] = [round(float(s2[0]), 2), round(float(s2[1]), 2)]
                    except Exception:
                        pass
                if _matches(row):
                    conn_items.append(row)
        except Exception:
            pass
        out["connectors"] = conn_items

    if want in ("all", "wires"):
        try:
            from env_core import connectors as _conn

            out["wires"] = [
                {"id": wid, "od_mm_by_awg": dict(tbl)}
                for wid, tbl in _conn.WIRES.items()
                if _matches({"id": wid, "od": tbl})
            ]
        except Exception:
            out["wires"] = []

    if want in ("all", "components"):
        comps: List[Any] = []
        if elib is not None:
            try:
                if hasattr(elib, "search_components") and callable(elib.search_components):
                    comps = list(elib.search_components(q) or [])
                elif hasattr(elib, "load_components") and callable(elib.load_components):
                    comps = [
                        {"id": k, **(v if isinstance(v, dict) else {"value": v})}
                        for k, v in (elib.load_components() or {}).items()
                        if _matches({k: v})
                    ]
            except Exception:
                pass
        out["components"] = comps

    if want in ("all", "pcb_standards"):
        pcb_stds: Any = {}
        if elib is not None:
            try:
                if hasattr(elib, "load_pcb_standards") and callable(elib.load_pcb_standards):
                    raw_p = elib.load_pcb_standards() or {}
                    pcb_stds = {k: v for k, v in raw_p.items() if _matches({k: v})} if (q and isinstance(raw_p, dict)) else raw_p
            except Exception:
                pass
        out["pcb_standards"] = pcb_stds

    if want in ("all", "materials"):
        mats: List[Dict[str, Any]] = []
        if elib is not None and hasattr(elib, "load_materials") and callable(elib.load_materials):
            try:
                for mk, mv in (elib.load_materials() or {}).items():
                    row = {"id": mk, **(mv if isinstance(mv, dict) else {"value": str(mv)})}
                    if _matches(row):
                        mats.append(row)
            except Exception:
                pass
        if not mats:
            for mod_name in ("solvers.materials", "env_core.materials", "env_core.material_db"):
                try:
                    mmod = importlib.import_module(mod_name)
                    db = getattr(mmod, "MATERIALS", None) or getattr(mmod, "MATERIAL_DB", None)
                    if isinstance(db, dict):
                        for mk, mv in db.items():
                            row = {"id": mk, **(mv if isinstance(mv, dict) else {"value": str(mv)})}
                            if _matches(row):
                                mats.append(row)
                        break
                except Exception:
                    continue
        out["materials"] = mats

    if want in ("all", "processes"):
        procs: List[Dict[str, Any]] = []
        if elib is not None and hasattr(elib, "load_processes") and callable(elib.load_processes):
            try:
                for pk, pv in (elib.load_processes() or {}).items():
                    row = {"id": pk, **(pv if isinstance(pv, dict) else {"value": str(pv)})}
                    if _matches(row):
                        procs.append(row)
            except Exception:
                pass
        out["processes"] = procs

    if want in ("all", "tools"):
        try:
            from env_core import tools as _tools

            t_list = [
                {"id": tid, **{k: v for k, v in spec.items() if k != "shape"}}
                for tid, spec in (_tools.DEFAULT_TOOLS if hasattr(_tools, "DEFAULT_TOOLS") else getattr(_tools, "TOOLS", {})).items()
                if _matches({"id": tid, **spec})
            ]
            out["tools"] = t_list
        except Exception:
            out["tools"] = []

    return out


# ==============================================================================
# 3. Stateless HTTP Handler Factory
# ==============================================================================

def create_workbench_handler(
    *,
    server_meta: Dict[str, Any],
    auth_token: Optional[str] = None,
    is_remote: bool = False,
    allowed_hosts: Optional[Iterable[str]] = None,
    verbose: bool = False,
):
    """Build a pure-stdlib, stateless HTTP request handler class for the Workbench."""
    norm_auth_token = str(auth_token or "").strip() or None
    token_required = bool(norm_auth_token)
    allowed_hostnames = _build_allowed_hosts(
        bind_host=str(server_meta.get("bind_host") or "127.0.0.1"),
        display_host=str(server_meta.get("host") or "127.0.0.1"),
        is_remote=bool(is_remote),
        explicit_allowed=allowed_hosts,
    )
    backend_cache: Dict[str, Any] = {}
    backend_meta: Dict[str, Any] = {"ready": False, "probing": False}
    backend_lock = threading.Lock()
    compute_cache: Dict[str, Any] = {}
    compute_meta: Dict[str, Any] = {"ready": False, "probing": False, "ts": 0.0}
    compute_lock = threading.Lock()

    def _probe_compute_parallel() -> Dict[str, Any]:
        out: Dict[str, Any] = {"use": machines.HERE, "machines": [], "error": ""}
        me = compute.here()
        try:
            cfg = machines.load()
            out["use"] = cfg["use"]
            ms = list(cfg["machines"].values())
            if ms:
                def _one(m: Dict[str, str]) -> Dict[str, Any]:
                    ok, why = machines.ready(m)
                    row: Dict[str, Any] = {"name": m["name"], "ready": ok, "why": "" if ok else why}
                    if ok:
                        try:
                            d = machines.describe(m, max_age_s=300)
                            row.update(
                                cores=d["cores"],
                                memory_gb=d["memory_gb"],
                                gpu=d["gpu"],
                                fits={k: compute.largest(k, d["memory_gb"]) for k in compute.MEMORY},
                            )
                        except machines.MachineError as exc:
                            row["ready"] = False
                            row["why"] = str(exc)
                    return row

                with ThreadPoolExecutor(max_workers=min(8, len(ms))) as ex:
                    out["machines"] = list(ex.map(_one, ms))
        except machines.MachineError as exc:
            out["error"] = str(exc)
        out["here"] = {
            **me,
            "fits": {k: compute.largest(k, me["memory_gb"]) for k in compute.MEMORY},
            "cloud": bool(os.environ.get("CLAUDE_CODE_REMOTE")),
        }
        with compute_lock:
            compute_cache.clear()
            compute_cache.update(out)
            compute_meta["ready"] = True
            compute_meta["probing"] = False
            compute_meta["ts"] = time.time()
        return copy.deepcopy(out)

    def _get_compute_state(*, refresh: bool = False, use_override: Optional[str] = None) -> Dict[str, Any]:
        # Fast path: if no remote machines configured, return immediately synchronously
        try:
            cfg = machines.load()
            has_remote = bool(cfg.get("machines"))
            cur_use = cfg.get("use", machines.HERE)
        except machines.MachineError:
            return _probe_compute_parallel()
        if not has_remote:
            return _probe_compute_parallel()
        now = time.time()
        should_spawn = False
        with compute_lock:
            stale = (not compute_meta["ready"]) or refresh or (now - compute_meta["ts"] > 45.0)
            if stale and not compute_meta["probing"]:
                compute_meta["probing"] = True
                should_spawn = True
            snap = copy.deepcopy(compute_cache) if compute_meta["ready"] else None
        if should_spawn:
            threading.Thread(target=_probe_compute_parallel, name="veriment-wb-compute", daemon=True).start()
        if snap is not None:
            snap["use"] = use_override if use_override is not None else cur_use
            return snap
        # First request before background probe finishes: return immediate non-blocking snapshot with probing=True
        me = compute.here()
        return {
            "use": use_override if use_override is not None else cur_use,
            "machines": [{"name": m["name"], "ready": False, "why": "Checking…", "probing": True} for m in cfg["machines"].values()],
            "error": "",
            "probing": True,
            "here": {
                **me,
                "fits": {k: compute.largest(k, me["memory_gb"]) for k in compute.MEMORY},
                "cloud": bool(os.environ.get("CLAUDE_CODE_REMOTE")),
            },
        }

    def _run_backend_probe() -> Dict[str, Any]:
        from env_core.backends import probe_backends

        try:
            probed = {k: v.to_dict() for k, v in probe_backends().items()}
        except Exception:
            probed = {}
        with backend_lock:
            backend_cache.clear()
            backend_cache.update(probed)
            backend_meta["ready"] = True
            backend_meta["probing"] = False
        return dict(probed)

    def _get_backends(*, refresh: bool = False, blocking: bool = False) -> Tuple[Dict[str, Any], bool]:
        if blocking:
            return _run_backend_probe(), True
        should_spawn = False
        with backend_lock:
            if (refresh or not backend_meta["ready"]) and not backend_meta["probing"]:
                backend_meta["probing"] = True
                should_spawn = True
            snap = dict(backend_cache)
            ready = bool(backend_meta["ready"])
        if should_spawn:
            t = threading.Thread(target=_run_backend_probe, name="veriment-wb-backends", daemon=True)
            t.start()
        return snap, ready

    def _resolve_project_strict(pid: str) -> Tuple[Optional[Dict[str, Any]], int, str]:
        if not _is_safe_project_id(pid):
            return None, 400, "Invalid project ID"
        entry = get_project_entry(pid)
        if entry is None:
            return None, 404, f"Unknown project '{pid}'"
        root = Path(entry["root"]).resolve()
        if not root.is_dir():
            return None, 404, f"Project directory missing on disk: {pid}"
        return entry, 200, ""

    def _build_specs_payload(entry: Dict[str, Any]) -> Dict[str, Any]:
        root = Path(entry["root"]).resolve()
        mp = root / "system.yaml"
        disc = discover_project_artifacts(root)
        disc_clean = {k: v for k, v in disc.items() if not k.startswith("_")}

        bom_specs: List[Any] = []
        bom_staging: Dict[str, Any] = {}
        reqs_state: Optional[Dict[str, Any]] = None
        if mp.is_file():
            reqs_state = build_requirements_state(mp)
            try:
                design = DesignIR.load(mp)
                bom_specs = list(design.bom_specs or [])
                bom_staging = dict(design.bom_staging or {})
            except Exception:
                pass

        dj_state = (reqs_state or {}).get("declared_joints")
        if isinstance(dj_state, dict) and isinstance(dj_state.get("items"), list):
            for ji in dj_state["items"]:
                if isinstance(ji, dict) and "status" not in ji:
                    ji["status"] = ji.get("brep_status") or ji.get("lock_status") or "REVIEW"

        pq_meta = disc_clean["promotion_queue"]
        return {
            "project_id": entry["id"],
            "has_system_yaml": mp.is_file(),
            "requirements": reqs_state,
            "fields": (reqs_state or {}).get("fields", []),
            "integrity": (reqs_state or {}).get("integrity"),
            "declared_joints": dj_state,
            "bom": {
                "bom_specs": bom_specs,
                "bom_staging": bom_staging,
                "bom_files": disc_clean["bom_files"],
            },
            "critic_ledger": disc_clean["critic_ledger"],
            "bench_coupons": disc_clean["calibration_records"],
            "promotion_queue": list(pq_meta.get("open_items") or []),
            "promotion_queue_meta": pq_meta,
        }

    class _WorkbenchHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        _response_started: bool = False

        def send_response(self, code: int, message: Optional[str] = None) -> None:
            self._response_started = True
            super().send_response(code, message)

        def _client_accepts_gzip(self) -> bool:
            ae = (self.headers.get("Accept-Encoding") or "").lower()
            return "gzip" in ae

        def _send_bytes(
            self,
            code: int,
            data: bytes,
            content_type: str,
            *,
            extra_headers: Optional[Dict[str, str]] = None,
            cache_control: str = "no-store",
            allow_gzip: bool = False,
        ) -> None:
            try:
                out_data = data
                hdrs = dict(extra_headers or {})
                if allow_gzip and len(data) >= 2048 and self._client_accepts_gzip() and not any(k.lower() == "content-encoding" for k in hdrs):
                    out_data = gzip.compress(data, compresslevel=5)
                    hdrs["Content-Encoding"] = "gzip"
                    hdrs.setdefault("Vary", "Accept-Encoding")
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(out_data)))
                for k, v in hdrs.items():
                    if k.lower() in ("x-content-type-options", "referrer-policy"):
                        continue
                    self.send_header(k, v)
                self.end_headers()
                if out_data:
                    self.wfile.write(out_data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

        def _send_bytes_with_etag(
            self,
            data: bytes,
            content_type: str,
            *,
            etag: Optional[str] = None,
            extra_headers: Optional[Dict[str, str]] = None,
            cache_control: str = "no-cache",
            allow_gzip: bool = True,
        ) -> None:
            tag = etag or f'W/"{hashlib.sha256(data).hexdigest()[:16]}"'
            norm_tag = tag.removeprefix("W/").strip()
            inm = (self.headers.get("If-None-Match") or "").strip()
            if inm:
                candidates = [c.strip().removeprefix("W/").strip() for c in inm.split(",")]
                if norm_tag in candidates or "*" in candidates:
                    try:
                        self.send_response(304)
                        self.send_header("ETag", tag)
                        self.send_header("Cache-Control", cache_control)
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Referrer-Policy", "no-referrer")
                        self.send_header("Content-Length", "0")
                        for k, v in (extra_headers or {}).items():
                            if k.lower() in ("x-content-type-options", "referrer-policy"):
                                continue
                            self.send_header(k, v)
                        self.end_headers()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        self.close_connection = True
                    return
            hdrs = dict(extra_headers or {})
            hdrs["ETag"] = tag
            self._send_bytes(200, data, content_type, extra_headers=hdrs, cache_control=cache_control, allow_gzip=allow_gzip)

        def _send_json_with_etag(
            self,
            payload: Dict[str, Any],
            *,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes_with_etag(body, "application/json; charset=utf-8", extra_headers=extra_headers, allow_gzip=True)

        def _send_redirect(
            self,
            location: str,
            *,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            try:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", "0")
                for k, v in (extra_headers or {}).items():
                    if k.lower() in ("x-content-type-options", "referrer-policy", "location"):
                        continue
                    self.send_header(k, v)
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _send_json(
            self,
            code: int,
            payload: Dict[str, Any],
            *,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, body, "application/json; charset=utf-8", extra_headers=extra_headers)

        def _validate_host_header(self) -> bool:
            raw_host = (self.headers.get("Host") or "").strip()
            hostname = _extract_host_without_port(raw_host)
            return bool(hostname) and (hostname in allowed_hostnames)

        def _validate_post_csrf(self) -> Tuple[int, Optional[str]]:
            # 1. Cross-site / cross-origin browser checks (CLI/curl without Origin/Sec-Fetch-Site passes cleanly)
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sfs and sfs not in ("same-origin", "none"):
                return 403, f"Forbidden: cross-site POST rejected (Sec-Fetch-Site={sfs})"

            origin = (self.headers.get("Origin") or "").strip()
            if origin:
                if origin.lower() == "null":
                    return 403, "Forbidden: opaque Origin rejected"
                op = urlparse(origin)
                req_host = (self.headers.get("Host") or "").strip().lower()
                orig_netloc = (op.netloc or "").strip().lower()
                if op.scheme not in ("http", "https") or not orig_netloc:
                    return 403, "Forbidden: malformed Origin header"
                if orig_netloc != req_host:
                    # Also handle implicit default ports (:80 / :443)
                    def _norm_hp(hp: str, scheme: str) -> str:
                        if hp.startswith("["):
                            end = hp.find("]")
                            if end > 0 and hp[end + 1 :] == "":
                                return f"{hp}:{80 if scheme == 'http' else 443}"
                            return hp
                        if ":" not in hp:
                            return f"{hp}:{80 if scheme == 'http' else 443}"
                        return hp

                    if _norm_hp(orig_netloc, op.scheme) != _norm_hp(req_host, op.scheme):
                        return 403, "Forbidden: cross-origin POST rejected"

            # 2. Strict JSON Content-Type gate (defeats HTML form / text/plain no-cors simple-request CSRF)
            raw_ct = (self.headers.get("Content-Type") or "").strip().lower()
            media_type = raw_ct.split(";", 1)[0].strip() if raw_ct else ""
            if media_type != "application/json":
                return 415, "Unsupported Media Type: Content-Type must be application/json"
            return 200, None

        def _stream_file_with_etag(
            self,
            file_path: Path,
            content_type: str,
            *,
            extra_headers: Optional[Dict[str, str]] = None,
            cache_control: str = "no-cache",
        ) -> None:
            if not file_path.is_file():
                self._send_json(404, {"error": "File not found"})
                return
            try:
                fh = file_path.open("rb")
            except OSError:
                self._send_json(404, {"error": "File unavailable"})
                return
            try:
                with fh:
                    st = os.fstat(fh.fileno())
                    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
                    inm = (self.headers.get("If-None-Match") or "").strip()
                    if inm:
                        candidates = [c.strip().removeprefix("W/").strip() for c in inm.split(",")]
                        if etag in candidates or "*" in candidates:
                            try:
                                self.send_response(304)
                                self.send_header("ETag", etag)
                                self.send_header("Cache-Control", cache_control)
                                self.send_header("X-Content-Type-Options", "nosniff")
                                self.send_header("Referrer-Policy", "no-referrer")
                                self.send_header("Content-Length", "0")
                                for k, v in (extra_headers or {}).items():
                                    if k.lower() in ("x-content-type-options", "referrer-policy"):
                                        continue
                                    self.send_header(k, v)
                                self.end_headers()
                            except (BrokenPipeError, ConnectionResetError, OSError):
                                self.close_connection = True
                            return
                    remaining = int(st.st_size)
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", cache_control)
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Content-Length", str(remaining))
                    for k, v in (extra_headers or {}).items():
                        if k.lower() in ("x-content-type-options", "referrer-policy"):
                            continue
                        self.send_header(k, v)
                    self.end_headers()
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            # File truncated while streaming: close keep-alive socket cleanly
                            self.close_connection = True
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

        def _check_auth(self, parsed_qs: Dict[str, List[str]]) -> Tuple[bool, Optional[Dict[str, str]], bool]:
            """Verify bearer token when required; returns `(ok, set_cookie_headers, via_query)`."""
            if not token_required or not norm_auth_token:
                return True, None, False

            # 1. Query param `?token=...` -> authorize and set HttpOnly SameSite=Strict cookie
            q_tokens = parsed_qs.get("token") or []
            if q_tokens and hmac.compare_digest(str(q_tokens[0]), norm_auth_token):
                cookie_hdr = f"{TOKEN_COOKIE_NAME}={norm_auth_token}; HttpOnly; SameSite=Strict; Path=/"
                return True, {"Set-Cookie": cookie_hdr}, True

            # 2. `Authorization: Bearer <token>`
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                cand = auth_hdr[7:].strip()
                if hmac.compare_digest(cand, norm_auth_token):
                    return True, None, False

            # 3. `Cookie: veriment_token=<token>` (with legacy fallback)
            raw_cookie = self.headers.get("Cookie") or ""
            if raw_cookie:
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                    for cname in (TOKEN_COOKIE_NAME, LEGACY_TOKEN_COOKIE_NAME):
                        morsel = jar.get(cname)
                        if morsel and hmac.compare_digest(morsel.value, norm_auth_token):
                            return True, None, False
                except Exception:
                    pass

            return False, None, False

        def _read_json_body(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None, "Invalid Content-Length"
            if length < 0 or length > MAX_POST_BYTES:
                return None, f"Payload too large (max {MAX_POST_BYTES} bytes)"
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    return None, "Expected JSON object body"
                return parsed, None
            except Exception as exc:
                return None, f"Invalid JSON: {exc}"

        def _resolve_raw_html_target(
            self,
            entry: Dict[str, Any],
            cid: str,
        ) -> Tuple[Optional[Path], int, str]:
            if not cid or _has_traversal_tokens(cid) or _sanitize_id(cid, "") != cid:
                return None, 400, "Invalid canvas/document ID"
            root = Path(entry["root"]).resolve()
            live_dir = Path(entry.get("live_dir") or resolve_project_live_dir(root, create=False)).resolve()

            # 1. Check live published canvas2d/<cid>.json
            c_json = live_dir / "canvas2d" / f"{cid}.json"
            if c_json.is_file():
                doc = _safe_read_json(c_json) or {}
                raw_target = doc.get("html_path") or doc.get("image_path")
                if raw_target:
                    tp = Path(str(raw_target)).expanduser().resolve()
                    if not (_is_within(tp, root) or _is_within(tp, live_dir)):
                        return None, 403, "Forbidden: path escapes project boundary"
                    if not tp.is_file():
                        return None, 404, "Target file not found"
                    return tp, 200, ""

            # 2. Check discovered project HTML documents
            disc = discover_project_artifacts(root)
            rec = (disc.get("_html_id_map") or {}).get(cid)
            if rec and rec.get("abs_path"):
                tp = Path(rec["abs_path"]).resolve()
                if not _is_within(tp, root):
                    return None, 403, "Forbidden: path escapes project boundary"
                if not tp.is_file():
                    return None, 404, "File not found"
                return tp, 200, ""

            return None, 404, f"Unknown canvas2d/document ID '{cid}'"

        def do_GET(self) -> None:
            self._response_started = False
            try:
                self._dispatch_GET()
            except Exception as exc:  # noqa: BLE001 - top-level boundary prevents raw socket drops
                if not self._response_started:
                    self._send_json(500, {"error": str(exc)[:300] or type(exc).__name__})
                else:
                    self.close_connection = True

        def _dispatch_GET(self) -> None:
            # 0. Defeat DNS rebinding on EVERY request
            if not self._validate_host_header():
                self._send_json(403, {"error": "Forbidden: invalid Host header"})
                return

            parsed = urlparse(self.path)
            raw_path = parsed.path
            qs = parse_qs(parsed.query)

            # Reject path traversal immediately (before any routing)
            if _has_traversal_tokens(raw_path):
                self._send_json(403, {"error": "Forbidden: path traversal rejected"})
                return

            path = unquote(raw_path)

            # Unauthenticated health endpoint for daemon discovery
            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "veriment-workbench",
                        "version": WORKBENCH_VERSION,
                        "pid": server_meta["pid"],
                        "host": server_meta["host"],
                        "bind_host": server_meta["bind_host"],
                        "port": server_meta["port"],
                        "token_required": token_required,
                        "started_at": server_meta["started_at"],
                    },
                )
                return

            auth_ok, cookie_hdrs, via_query = self._check_auth(qs)
            if not auth_ok:
                accept_hdr = (self.headers.get("Accept") or "").lower()
                if path in ("/", "/index.html") and "text/html" in accept_hdr:
                    q_pairs = parse_qsl(parsed.query, keep_blank_values=True)
                    prompt_bytes = _render_token_prompt_html(q_pairs, invalid=bool(qs.get("token")))
                    self._send_bytes(
                        401,
                        prompt_bytes,
                        "text/html; charset=utf-8",
                        extra_headers={
                            "WWW-Authenticate": 'Bearer realm="Veriment Workbench"',
                            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                        },
                    )
                    return
                self._send_json(
                    401,
                    {"error": "Unauthorized: valid bearer token required"},
                    extra_headers={"WWW-Authenticate": 'Bearer realm="Veriment Workbench"'},
                )
                return

            # 1. Root HTML SPA (strip `?token=` via 302 redirect so token never lingers in URL/history)
            if path in ("/", "/index.html"):
                if via_query:
                    kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "token"]
                    clean_loc = path + (f"?{urlencode(kept)}" if kept else "")
                    self._send_redirect(clean_loc, extra_headers=cookie_hdrs)
                    return
                if WORKBENCH_HTML_PATH.is_file():
                    self._stream_file_with_etag(
                        WORKBENCH_HTML_PATH,
                        "text/html; charset=utf-8",
                        extra_headers=cookie_hdrs,
                    )
                else:
                    fallback_html = build_review_app_html().encode("utf-8")
                    self._send_bytes_with_etag(
                        fallback_html,
                        "text/html; charset=utf-8",
                        extra_headers=cookie_hdrs,
                    )
                return

            # 2. Strictly allowlisted static assets
            if path.startswith("/assets/"):
                name = path[len("/assets/"):]
                if "/" in name or name not in ALLOWED_ASSETS:
                    self._send_json(404, {"error": f"Unknown asset '{name}'"})
                    return
                asset_path, ctype = ALLOWED_ASSETS[name]
                self._stream_file_with_etag(asset_path, ctype, extra_headers=cookie_hdrs)
                return

            # Brand/doc icons for Profile tab (same strict boundary as setup_studio)
            if path.startswith("/docs_assets/brands/"):
                rel = path[len("/docs_assets/brands/"):]
                if "/" in rel or not rel:
                    self._send_json(403, {"error": "Forbidden asset path"})
                    return
                fpath = (BRANDS_ASSETS_DIR / rel).resolve()
                if fpath.parent != BRANDS_ASSETS_DIR.resolve() or not fpath.is_file():
                    self._send_json(404, {"error": "Brand asset not found"})
                    return
                ctype = "image/svg+xml; charset=utf-8" if fpath.suffix.lower() == ".svg" else (mimetypes.guess_type(str(fpath))[0] or "application/octet-stream")
                self._stream_file_with_etag(fpath, ctype, extra_headers=cookie_hdrs)
                return

            if path.startswith("/docs_assets/"):
                rel = path[len("/docs_assets/"):]
                if "/" in rel or not rel:
                    self._send_json(403, {"error": "Forbidden asset path"})
                    return
                fpath = (DOCS_ASSETS_DIR / rel).resolve()
                if fpath.parent != DOCS_ASSETS_DIR.resolve() or not fpath.is_file():
                    self._send_json(404, {"error": "Asset not found"})
                    return
                ctype = "image/svg+xml; charset=utf-8" if fpath.suffix.lower() == ".svg" else (mimetypes.guess_type(str(fpath))[0] or "application/octet-stream")
                self._stream_file_with_etag(fpath, ctype, extra_headers=cookie_hdrs)
                return

            # 3. Projects list
            if path == "/api/projects":
                items = list_registered_projects(include_missing=True)
                enriched: List[Dict[str, Any]] = []
                for e in items:
                    row = dict(e)
                    if row.get("exists"):
                        ld = Path(row.get("live_dir") or resolve_project_live_dir(row["root"], create=False))
                        row["heartbeat"] = read_project_heartbeat(ld)
                    else:
                        row["heartbeat"] = None
                    enriched.append(row)
                self._send_json(
                    200,
                    {"projects": enriched, "veriment_home": str(resolve_veriment_home())},
                    extra_headers=cookie_hdrs,
                )
                return

            # 3b. Engineering library (connectors, wires, electronics components, PCB standards, materials, tools)
            if path == "/api/library":
                kind = (qs.get("kind") or ["all"])[0]
                q = (qs.get("q") or [""])[0]
                self._send_json_with_etag(_build_library_payload(kind=kind, query=q), extra_headers=cookie_hdrs)
                return

            # 4. Profile
            if path == "/api/profile":
                try:
                    refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                    blocking = (qs.get("probe") or ["0"])[0] in ("1", "true", "yes")
                    b_snap, b_ready = _get_backends(refresh=refresh, blocking=blocking)
                    payload = build_setup_state(backends_cache=b_snap)
                    pr_obj = payload.get("profile")
                    if isinstance(pr_obj, dict):
                        pr_obj.setdefault("experience_level", (pr_obj.get("identity") or {}).get("experience_level", ""))
                        pr_obj.setdefault("autonomy_mode", (pr_obj.get("collaboration") or {}).get("overall_mode", "decide_per_project"))
                        pr_obj.setdefault("notes", (pr_obj.get("collaboration") or {}).get("notes", ""))
                        mfg_eq = (pr_obj.get("manufacturing") or {}).get("in_house_equipment") or []
                        if "equipment" not in pr_obj:
                            pr_obj["equipment"] = [
                                (e.get("name") or e.get("id") or "") if isinstance(e, dict) else str(e)
                                for e in mfg_eq
                                if (isinstance(e, dict) and (e.get("name") or e.get("id"))) or (not isinstance(e, dict) and str(e).strip())
                            ]
                        ws_tools = (pr_obj.get("workshop") or {}).get("owned_tools")
                        if isinstance(ws_tools, list):
                            pr_obj.setdefault("owned_tools", list(ws_tools))
                        dom_sk = (pr_obj.get("skills") or {}).get("domains")
                        if isinstance(dom_sk, dict):
                            pr_obj.setdefault("proficiencies", dict(dom_sk))
                    payload["backends_ready"] = b_ready
                    self._send_json(
                        200,
                        payload,
                        extra_headers=cookie_hdrs,
                    )
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            # 5. Inventory
            if path == "/api/inventory":
                inv_dir = resolve_active_inventory_dir()
                if not inv_dir:
                    self._send_json(
                        200,
                        {
                            "configured": False,
                            "repo_root": None,
                            "summary": None,
                            "items": [],
                            "locations": [],
                            "followups": [],
                            "housekeeping": [],
                        },
                        extra_headers=cookie_hdrs,
                    )
                    return
                try:
                    from inventory_core.store import InventoryStore
                    from inventory_core.studio import build_inventory_state

                    with _INVENTORY_LOCK:
                        store = InventoryStore(inv_dir)
                        st = build_inventory_state(store)
                    for it in st.get("items") or []:
                        if isinstance(it, dict):
                            it.setdefault("qty", it.get("quantity") if it.get("quantity") is not None else 1)
                            it.setdefault("location_breadcrumb", it.get("location_path") or it.get("location_id") or "")
                    st["configured"] = True
                    self._send_json(200, st, extra_headers=cookie_hdrs)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if path.startswith("/api/inventory/file/"):
                inv_dir = resolve_active_inventory_dir()
                if not inv_dir:
                    self._send_json(404, {"error": "No inventory configured"})
                    return
                rel = path[len("/api/inventory/file/"):].lstrip("/")
                rel_segments = [seg for seg in rel.split("/") if seg]
                if not rel_segments or any(seg.startswith(".") for seg in rel_segments):
                    self._send_json(403, {"error": "Forbidden: hidden or dot-prefixed path rejected"})
                    return
                target = (inv_dir / rel).resolve()
                if not _is_within(target, inv_dir):
                    self._send_json(403, {"error": "Forbidden path"})
                    return
                if target.suffix.lower() not in _ALLOWED_INVENTORY_IMAGE_EXTS:
                    self._send_json(403, {"error": "Forbidden: only raster image extensions are served"})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                inv_hdrs = dict(cookie_hdrs or {})
                inv_hdrs["Content-Security-Policy"] = "default-src 'none'"
                self._stream_file_with_etag(target, ctype, extra_headers=inv_hdrs)
                return

            # 6. Project-scoped routes: /api/project/<id>/...
            if path.startswith("/api/project/"):
                rest = path[len("/api/project/"):]
                parts = [p for p in rest.split("/") if p]
                if len(parts) < 2:
                    self._send_json(404, {"error": "Incomplete project route"})
                    return
                pid = parts[0]
                sub = parts[1]

                entry, err_code, err_msg = _resolve_project_strict(pid)
                if entry is None:
                    self._send_json(err_code, {"error": err_msg})
                    return

                root = Path(entry["root"]).resolve()
                live_dir = Path(entry.get("live_dir") or resolve_project_live_dir(root, create=False)).resolve()

                if sub == "heartbeat" and len(parts) == 2:
                    hb = read_project_heartbeat(live_dir)
                    hb["project_id"] = pid
                    self._send_json(200, hb, extra_headers=cookie_hdrs)
                    return

                if sub == "events" and len(parts) == 2:
                    # Lightweight SSE push stream for sub-second heartbeat/domain updates (WB-38)
                    max_s = min(60.0, max(1.0, float((qs.get("timeout") or ["25"])[0] or 25)))
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Referrer-Policy", "no-referrer")
                        for k, v in (cookie_hdrs or {}).items():
                            if k.lower() not in ("x-content-type-options", "referrer-policy"):
                                self.send_header(k, v)
                        self.end_headers()
                        self.close_connection = True
                        last_dseq = None
                        deadline = time.monotonic() + max_s
                        while time.monotonic() < deadline:
                            hb = read_project_heartbeat(live_dir)
                            hb["project_id"] = pid
                            dseq = hb.get("domain_seq", hb.get("seq"))
                            if dseq != last_dseq:
                                last_dseq = dseq
                                msg = f"event: heartbeat\ndata: {json.dumps(hb, ensure_ascii=False)}\n\n".encode("utf-8")
                                self.wfile.write(msg)
                                self.wfile.flush()
                            time.sleep(0.5)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        self.close_connection = True
                    return

                if sub == "overview" and len(parts) == 2:
                    snap = read_project_live_snapshot(live_dir)
                    disc_raw = discover_project_artifacts(root)
                    disc = {k: v for k, v in disc_raw.items() if not k.startswith("_")}

                    # Merge live canvas2d + discovered project wiring/build/report HTMLs
                    merged_canvas: List[Dict[str, Any]] = []
                    for lc in snap.get("canvas2d") or []:
                        item = dict(lc)
                        item["source"] = "live"
                        item["canvas2d_url"] = f"/api/project/{pid}/canvas2d/{item['id']}"
                        if item.get("html_path") or item.get("image_path"):
                            item["raw_html_url"] = f"/api/project/{pid}/raw_html/{item['id']}"
                        merged_canvas.append(item)

                    for group in (
                        disc["wiring_htmls"],
                        disc["build_guides"]["html"],
                        disc["reports_htmls"],
                    ):
                        for doc in group:
                            merged_canvas.append(
                                {
                                    "id": doc["id"],
                                    "label": doc["label"],
                                    "kind": doc["kind"],
                                    "source": "discovered",
                                    "rel_path": doc["rel_path"],
                                    "canvas2d_url": f"/api/project/{pid}/canvas2d/{doc['id']}",
                                    "raw_html_url": f"/api/project/{pid}/raw_html/{doc['id']}",
                                    "updated_ts": doc.get("mtime", 0.0),
                                }
                            )

                    gc = disc["grade_cards"]
                    cl = disc["critic_ledger"]
                    gc_counts = gc.get("counts") or {}
                    open_fails = max(
                        int(snap.get("open_fails", 0)),
                        int(gc_counts.get("FAIL", 0)) + int(gc_counts.get("ERROR", 0)),
                    )
                    verdict = project_verdict(gc, cl, sum(1 for x in workbench_modes.requirements(root)["items"] if x["status"] == "fixed" and x["state"] in ("failed", "failed_paper")))
                    outdated = check_freshness.outdated(root, gc.get("cards") or [])
                    if outdated and verdict == "GO":
                        verdict = "CONDITIONAL_GO"  # passed, but on CAD that has changed since

                    self._send_json_with_etag(
                        {
                            "project": entry,
                            "live": snap,
                            "discovered": disc,
                            "canvas2d": merged_canvas,
                            "models": [{**cad_model.model_status(live_dir, m), "blockout": m.get("blockout", "")} for m in cad_model.find_models(root) + blockouts.models(root)],
                            "health_summary": {
                                "partial": bool(gc.get("partial")),
                                "verdict": verdict,
                                "outdated": outdated,
                                "open_fails": open_fails,
                                "open_critical_critic": int(cl.get("open_critical", 0)),
                                "grade_pass": int(gc_counts.get("PASS", 0)),
                                "grade_fail": int(gc_counts.get("FAIL", 0)),
                                "grade_warn": int(gc_counts.get("WARN", 0)) + int(gc_counts.get("MARGINAL", 0)),
                                "lock_exists": bool(disc["requirements_lock"].get("exists")),
                            },
                        },
                        extra_headers=cookie_hdrs,
                    )
                    return

                if sub == "scene" and len(parts) == 3:
                    raw_sid = parts[2]
                    if raw_sid == "latest":
                        hb = read_project_heartbeat(live_dir)
                        raw_sid = hb.get("latest_scene_id") or ""
                    if not raw_sid or _sanitize_id(raw_sid, "") != raw_sid:
                        self._send_json(400 if raw_sid else 404, {"error": "Invalid or missing scene_id"})
                        return
                    scenes_dir = (live_dir / "scenes").resolve()
                    scene_file = (scenes_dir / f"{raw_sid}.json").resolve()
                    if not _is_within(scene_file, scenes_dir):
                        self._send_json(403, {"error": "Forbidden scene path"})
                        return
                    self._stream_file_with_etag(
                        scene_file,
                        "application/json; charset=utf-8",
                        extra_headers=cookie_hdrs,
                    )
                    return

                if sub in ("folders", "goals", "blockouts") and len(parts) == 2:
                    d = {"folders": folders, "goals": goals, "blockouts": blockouts}[sub].load(root)
                    if sub == "blockouts":
                        ids = {m["blockout"]: m["id"] for m in blockouts.models(root)}
                        for b in d["options"]:
                            b["model_id"] = ids.get(b["id"], "")
                            b["picture_url"] = f"/api/project/{pid}/blockout_image/{b['id']}" if b["picture"] else ""
                    self._send_json(200, d, extra_headers=cookie_hdrs)
                    return

                if sub == "blockout_image" and len(parts) == 3:
                    bid = parts[2]
                    if not blockouts.ID.fullmatch(bid or ""):
                        self._send_json(400, {"error": "Invalid blockout id"})
                        return
                    b = next((b for b in blockouts.load(root)["options"] if b["id"] == bid), None)
                    if b is None or not b["picture"]:
                        self._send_json(404, {"error": "No picture"})
                        return
                    try:
                        p = (root / b["picture"]).resolve()
                    except OSError:
                        self._send_json(400, {"error": "Invalid picture path"})
                        return
                    if not _is_within(p, root):
                        self._send_json(403, {"error": "Forbidden picture path"})
                        return
                    if p.suffix.lower() not in (".webp", ".png", ".jpg", ".jpeg"):
                        self._send_json(403, {"error": "Forbidden picture type"})
                        return
                    if not p.is_file():
                        self._send_json(404, {"error": "No picture"})
                        return
                    ctype = {".webp": "image/webp", ".png": "image/png"}.get(p.suffix.lower(), "image/jpeg")
                    img_hdrs = {**(cookie_hdrs or {}), "Content-Security-Policy": "default-src 'none'"}
                    self._stream_file_with_etag(p, ctype, extra_headers=img_hdrs)
                    return

                if sub == "model" and len(parts) in (3, 4):
                    model = next((m for m in cad_model.find_models(root) + blockouts.models(root) if m["id"] == parts[2]), None)
                    if model is None:
                        self._send_json(404, {"error": f"Unknown model '{parts[2]}'"})
                    elif len(parts) == 3:
                        self._send_json(200, cad_model.model_status(live_dir, model), extra_headers=cookie_hdrs)
                    elif parts[3] == "scene" and cad_model.scene_path(live_dir, model["id"]):
                        self._stream_file_with_etag(
                            cad_model.scene_path(live_dir, model["id"]), "application/json; charset=utf-8", extra_headers=cookie_hdrs
                        )
                    else:
                        self._send_json(404, {"error": "This model has not been drawn yet"})
                    return

                if sub in ("tree", "checks", "wiring") and len(parts) == 2:
                    # What the page shows beside the 3D view, for the drawn model it names
                    models = cad_model.find_models(root) + blockouts.models(root)
                    want = (qs.get("model") or [""])[0]
                    mdl = next((m for m in models if m["id"] == want), models[0] if models else None)
                    try:
                        tree = workbench_modes.product_tree(root, mdl["path"]) if mdl else []
                        sizes = cad_model.measures(live_dir, mdl["id"]) if mdl else {}
                        if sub == "tree":
                            about = parts_info.describe(root, tree, cad_context._document(mdl["path"]).get("materials") or {}) if mdl else {"groups": [], "problems": []}
                            out = {"model": mdl["id"] if mdl else "", "parts": tree, "measures": sizes, **about}
                        elif sub == "checks":
                            out = workbench_modes.checks(root, tree)
                        else:
                            out = harnesses.load(root, sizes)
                        self._send_json(200, out, extra_headers=cookie_hdrs)
                    except Exception as exc:  # noqa: BLE001 - the page shows the reason
                        self._send_json(500, {"error": str(exc)[:300]})
                    return

                if sub == "views" and len(parts) == 2:
                    found = views.load(root)
                    for v in found:  # a page carries its own numbers, which can be megabytes
                        if v.get("kind") == "page" and isinstance(v.get("values"), dict):
                            v["values"] = {k: x for k, x in v["values"].items() if k != "items"}
                    for v in found:
                        if v.get("page"):
                            v["page_url"] = f"/api/project/{pid}/view_page/{v['id']}"
                        if v.get("kind") == "board" and v.get("board"):
                            v["board_url"] = f"/board/{v['id']}"
                        if v.get("play"):
                            v["play_url"] = f"/view_play/{v['id']}"
                        for im in (v.get("images") or {}).values():
                            im["url"] = f"/api/project/{pid}/view_image/{im['file']}" if im["file"] else ""
                    self._send_json_with_etag({"views": found}, extra_headers=cookie_hdrs)
                    return

                if sub in ("board", "board_step") and len(parts) == 3:
                    from cad_adapters.kicad import board_model

                    v = views.read_one(root, parts[2])
                    if v is None or v.get("kind") != "board" or not v.get("board"):
                        self._send_json(404, {"error": "No such board"})
                        return
                    try:
                        with _get_project_lock(_BOARD_LOCKS, root):  # per-project lock
                            if sub == "board":
                                pcb = board_model.find(root, v)
                                with waits.on(live_dir, "board", kind="board", size=pcb.stat().st_size, what=str(pcb)) if not board_model.ready(root, v) else contextlib.nullcontext():
                                    raw = board_model.load(root, v, step_url=f"/api/project/{pid}/board_step/{v['id']}")
                                self._send_bytes_with_etag(raw, "application/json; charset=utf-8", extra_headers=cookie_hdrs)
                            else:
                                f = board_model.step_file(root, v)
                                self._stream_file_with_etag(
                                    f,
                                    "application/step",
                                    extra_headers={**(cookie_hdrs or {}), "Content-Disposition": f'attachment; filename="{re.sub(r"[^A-Za-z0-9._-]", "_", Path(v["board"]).stem)}.step"'},
                                )
                    except Exception as exc:  # noqa: BLE001 - the page shows the reason
                        self._send_json(500, {"error": str(exc)[:300]})
                    return

                if sub == "view_image" and len(parts) >= 3:
                    pic = views.picture(root, "/".join(parts[2:]))
                    if pic is None:
                        self._send_json(404, {"error": "No such picture"})
                        return
                    self._stream_file_with_etag(pic, views.PICTURES[pic.suffix.lower()], extra_headers=cookie_hdrs)
                    return

                if sub == "view_play" and len(parts) == 3:
                    v = views.read_one(root, parts[2])
                    target = views._inside(root / views.DIR, v["play"]) if v and v.get("play") else None
                    if target is None:
                        self._send_json(404, {"error": "No such run"})
                    else:
                        self._stream_file_with_etag(target, "application/json; charset=utf-8", extra_headers=cookie_hdrs)
                    return

                if sub == "view_page" and len(parts) == 3:
                    got_page = views.page_html_with_etag(root, parts[2])
                    if got_page is None:
                        self._send_json(404, {"error": "No such page"})
                        return
                    page_str, page_etag = got_page
                    self._send_bytes_with_etag(
                        page_str.encode("utf-8"),
                        "text/html; charset=utf-8",
                        etag=page_etag,
                        extra_headers={**(cookie_hdrs or {}), "Content-Security-Policy": views.PAGE_CSP},
                    )
                    return

                if sub == "make_job" and len(parts) == 3:
                    with _MAKE_JOBS_LOCK:
                        mj = _MAKE_JOBS.get(parts[2])
                        snap_mj = copy.deepcopy(mj) if mj and mj.get("root") == str(root) else None
                    if snap_mj is None:
                        self._send_json(404, {"error": "No such make job"})
                    else:
                        snap_mj.pop("root", None)
                        self._send_json(200, snap_mj, extra_headers=cookie_hdrs)
                    return

                if sub in ("make", "make_zip", "make_file"):
                    if sub == "make" and len(parts) == 2:
                        self._send_json(200, make.ask(root), extra_headers=cookie_hdrs)
                        return
                    folder = (root / "make").resolve()
                    if sub == "make_zip":
                        if not folder.is_dir():
                            self._send_json(404, {"error": "No such file. Write the files first"})
                            return
                        with _get_project_lock(_MAKE_LOCKS, root):
                            f = make.pack(folder)
                    else:
                        f = (folder / "/".join(parts[2:])).resolve()
                    if not f.is_file() or not (f.is_relative_to(folder) or f == folder.with_suffix(".zip")):
                        self._send_json(404, {"error": "No such file. Write the files first"})
                        return
                    ext_low = f.suffix.lower()
                    kind = {".svg": "image/svg+xml", ".pdf": "application/pdf", ".zip": "application/zip"}.get(ext_low, "application/octet-stream")
                    # A drawing can hold a design's own text, so it opens with no way to run anything
                    mk_hdrs = {
                        **(cookie_hdrs or {}),
                        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                        **({} if ext_low in (".svg", ".pdf") else {"Content-Disposition": f'attachment; filename="{f.name}"'}),
                    }
                    self._stream_file_with_etag(f, kind, extra_headers=mk_hdrs)
                    return

                if sub == "assembly" and len(parts) == 2:
                    # The build plan checked against the model. The first time takes a while, so the page asks again
                    out = assembly.ask(root, live_dir, (qs.get("model") or [""])[0], (qs.get("style") or [""])[0], assembly.stamp(root, live_dir))
                    self._send_json(200, out, extra_headers=cookie_hdrs)
                    return

                if sub == "motion" and len(parts) == 2:
                    mdl = next((m for m in cad_model.find_models(root) if m["id"] == (qs.get("model") or [""])[0]), None)
                    try:
                        found = motion.state(root, live_dir, mdl, workbench_modes.product_tree(root, mdl["path"])) if mdl else []
                        self._send_json(200, {"axes": found}, extra_headers=cookie_hdrs)
                    except Exception as exc:  # noqa: BLE001 - the page shows the reason
                        self._send_json(500, {"error": str(exc)[:300]})
                    return

                if sub == "compute" and len(parts) == 2:
                    # Non-blocking parallel compute status with background refresh (WB-19)
                    refresh_c = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(200, _get_compute_state(refresh=refresh_c), extra_headers=cookie_hdrs)
                    return

                if sub == "waits" and len(parts) == 2:
                    self._send_json(200, {"now": waits.active(live_dir)}, extra_headers=cookie_hdrs)
                    return

                if sub in ("find", "used") and len(parts) == 2:
                    # Search CAD files of every project on this computer, or where one part is used
                    try:
                        others = [Path(p["root"]) for p in list_registered_projects(include_missing=False) if Path(p["root"]).is_dir() and Path(p["root"]).resolve() != Path(root).resolve()]
                        q = (qs.get("q") or [""])[0][:120]
                        rows = cad_repo.find([Path(root), *others], q) if sub == "find" else cad_repo.used(root, q, others)
                        self._send_json(200, {"rows": [{k: v for k, v in r.items() if k != "root"} for r in rows], "here": Path(root).name}, extra_headers=cookie_hdrs)
                    except (ValueError, OSError) as exc:
                        self._send_json(400, {"error": str(exc)[:300]})
                    return

                if sub == "cad_tree" and len(parts) == 2:
                    self._send_json(200, cad_diff.tree(root), extra_headers=cookie_hdrs)
                    return

                if sub == "cad_diff" and len(parts) == 2:
                    # Two saved versions laid over each other. Drawing an old one takes a minute, so the page asks again
                    mdl = cad_diff.one_file(root, qs["file"][0]) if qs.get("file") else next((m for m in cad_model.find_models(root) if m["id"] == (qs.get("model") or [""])[0]), None)
                    out = cad_diff.ask(root, live_dir, mdl, (qs.get("a") or [""])[0], (qs.get("b") or [""])[0], peek=bool(qs.get("peek"))) if mdl else {"error": "Open a 3D model first"}
                    self._send_json(200, out, extra_headers=cookie_hdrs)
                    return

                if sub == "changes" and len(parts) == 2:
                    self._send_json(200, workbench_modes.changes(root, live_dir), extra_headers=cookie_hdrs)
                    return

                if sub == "sync" and len(parts) == 2:
                    try:
                        self._send_json(200, sync.state(root, live_dir), extra_headers=cookie_hdrs)
                    except ValueError as exc:
                        self._send_json(200, {"shared": False, "why": str(exc)}, extra_headers=cookie_hdrs)
                    return

                if sub == "progress" and len(parts) == 2:
                    self._send_json(200, {"progress": workbench_modes.progress(live_dir)}, extra_headers=cookie_hdrs)
                    return

                if sub == "edits" and len(parts) == 2:
                    self._send_json(200, {"edits": part_edit.history(live_dir)}, extra_headers=cookie_hdrs)
                    return

                if sub == "edit" and len(parts) == 3:
                    j = part_edit.job(root, parts[2])
                    if j is None:
                        with _MAKE_JOBS_LOCK:
                            mj = _MAKE_JOBS.get(parts[2])
                            if mj and mj.get("root") == str(root):
                                j = {k: v for k, v in mj.items() if k != "root"}
                    self._send_json(200 if j else 404, j or {"error": "No such job"}, extra_headers=cookie_hdrs)
                    return

                if sub == "comments" and len(parts) == 2:
                    self._send_json_with_etag({"comments": comments.load_all(live_dir)}, extra_headers=cookie_hdrs)
                    return

                if sub == "comments" and len(parts) == 4 and parts[2].isdigit() and parts[3] == "picture":
                    pic = comments.picture_path(live_dir, int(parts[2]))
                    if pic is None:
                        self._send_json(404, {"error": "No picture"})
                    else:
                        self._stream_file_with_etag(pic, mimetypes.guess_type(pic.name)[0] or "image/jpeg", extra_headers=cookie_hdrs)
                    return

                if sub == "doc_image" and len(parts) >= 3:
                    # Pictures used by the project's own Markdown guides. Raster files under docs/ only.
                    docs = (root / "docs").resolve()
                    img = docs.joinpath(*parts[2:]).resolve()
                    if not _is_within(img, docs) or img.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                        self._send_json(403, {"error": "Forbidden image path"})
                    elif not img.is_file():
                        self._send_json(404, {"error": "No such image"})
                    else:
                        self._stream_file_with_etag(img, mimetypes.guess_type(img.name)[0] or "image/png", extra_headers=cookie_hdrs)
                    return

                if sub == "canvas2d" and len(parts) == 3:
                    cid = parts[2]
                    if _sanitize_id(cid, "") != cid:
                        self._send_json(400, {"error": "Invalid canvas2d id"})
                        return
                    # 1. Live canvas2d
                    live_c = (live_dir / "canvas2d" / f"{cid}.json").resolve()
                    if _is_within(live_c, live_dir) and live_c.is_file():
                        doc = _safe_read_json(live_c)
                        if doc:
                            out = dict(doc)
                            out["source"] = "live"
                            if out.get("html_path") or out.get("image_path"):
                                out["raw_html_url"] = f"/api/project/{pid}/raw_html/{cid}"
                            self._send_json(200, out, extra_headers=cookie_hdrs)
                            return
                    # 2. Live image2d (LiveSessionHub compatibility)
                    live_img = (live_dir / "images" / f"{cid}.json").resolve()
                    if _is_within(live_img, live_dir) and live_img.is_file():
                        doc = _safe_read_json(live_img)
                        if doc:
                            out = dict(doc)
                            out["source"] = "live_image"
                            self._send_json(200, out, extra_headers=cookie_hdrs)
                            return
                    # 3. Discovered project HTML doc
                    disc = discover_project_artifacts(root)
                    rec = (disc.get("_html_id_map") or {}).get(cid)
                    if rec:
                        self._send_json(
                            200,
                            {
                                "id": rec["id"],
                                "label": rec["label"],
                                "kind": rec["kind"],
                                "source": "discovered",
                                "rel_path": rec["rel_path"],
                                "raw_html_url": f"/api/project/{pid}/raw_html/{cid}",
                                "mtime": rec.get("mtime", 0.0),
                            },
                            extra_headers=cookie_hdrs,
                        )
                        return
                    self._send_json(404, {"error": f"Unknown canvas2d '{cid}'"})
                    return

                if sub == "raw_html" and len(parts) == 3:
                    cid = parts[2]
                    tp, code, msg = self._resolve_raw_html_target(entry, cid)
                    if tp is None:
                        self._send_json(code, {"error": msg})
                        return
                    ext = tp.suffix.lower()
                    if ext in (".html", ".htm"):
                        ctype = "text/html; charset=utf-8"
                    elif ext == ".svg":
                        ctype = "image/svg+xml; charset=utf-8"
                    else:
                        ctype = mimetypes.guess_type(str(tp))[0] or "application/octet-stream"
                    raw_hdrs = dict(cookie_hdrs or {})
                    raw_hdrs["Content-Security-Policy"] = "sandbox allow-scripts allow-downloads"
                    if ext in (".html", ".htm"):
                        page, page_etag = _html_with_pictures_cached(tp, Path(entry["root"]))
                        if page is not None:
                            self._send_bytes_with_etag(page, ctype, etag=page_etag, extra_headers=raw_hdrs)
                            return
                    self._stream_file_with_etag(tp, ctype, extra_headers=raw_hdrs)
                    return

                if sub == "specs" and len(parts) == 2:
                    try:
                        self._send_json_with_etag(_build_specs_payload(entry), extra_headers=cookie_hdrs)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if sub == "build" and len(parts) == 2:
                    disc = discover_project_artifacts(root)
                    snap = read_project_live_snapshot(live_dir)
                    html_guides = [
                        {
                            **g,
                            "raw_html_url": f"/api/project/{pid}/raw_html/{g['id']}",
                        }
                        for g in disc["build_guides"]["html"]
                    ]
                    md_guides: List[Dict[str, Any]] = []
                    for mg in disc["build_guides"]["markdown"]:
                        mp_md = (root / mg["rel_path"]).resolve()
                        preview = ""
                        if _is_within(mp_md, root) and mp_md.is_file():
                            try:
                                preview = mp_md.read_text(encoding="utf-8", errors="replace")[:1_000_000]
                            except OSError:
                                pass
                        md_guides.append({**mg, "content": preview})

                    asm_seq = _discover_assembly_sequence(root, live_dir)
                    replay_scenes = [
                        {
                            **s,
                            "scene_url": f"/api/project/{pid}/scene/{s['scene_id']}",
                        }
                        for s in (snap.get("scenes") or [])
                        if s.get("kind") in ("assembly_replay", "assembleability")
                    ]
                    primary_url = html_guides[0]["raw_html_url"] if html_guides else None
                    self._send_json(
                        200,
                        {
                            "project_id": pid,
                            "primary_guide_url": primary_url,
                            "html_guides": html_guides,
                            "markdown_guides": md_guides,
                            "assembly_sequence": asm_seq,
                            "steps": list((asm_seq or {}).get("steps") or []),
                            "replay_scenes": replay_scenes,
                        },
                        extra_headers=cookie_hdrs,
                    )
                    return

            self._send_json(404, {"error": f"Unknown route '{path}'"})

        def do_POST(self) -> None:
            self._response_started = False
            try:
                self._dispatch_POST()
            except Exception as exc:  # noqa: BLE001 - top-level boundary prevents raw socket drops
                if not self._response_started:
                    self._send_json(500, {"error": str(exc)[:300] or type(exc).__name__})
                else:
                    self.close_connection = True

        def _dispatch_POST(self) -> None:
            # 0. Defeat DNS rebinding on EVERY request
            if not self._validate_host_header():
                self._send_json(403, {"error": "Forbidden: invalid Host header"})
                return

            parsed = urlparse(self.path)
            raw_path = parsed.path
            qs = parse_qs(parsed.query)

            if _has_traversal_tokens(raw_path):
                self._send_json(403, {"error": "Forbidden: path traversal rejected"})
                return

            auth_ok, cookie_hdrs, _via_query = self._check_auth(qs)
            if not auth_ok:
                self._send_json(
                    401,
                    {"error": "Unauthorized: valid bearer token required"},
                    extra_headers={"WWW-Authenticate": 'Bearer realm="Veriment Workbench"'},
                )
                return

            csrf_code, csrf_err = self._validate_post_csrf()
            if csrf_err is not None:
                self._send_json(csrf_code, {"error": csrf_err})
                return

            body, parse_err = self._read_json_body()
            if parse_err or body is None:
                self._send_json(400, {"error": parse_err or "Invalid JSON"})
                return

            path = unquote(raw_path)

            # 1. Create / register project (strictly local-only!)
            if path in ("/api/projects/create", "/api/projects/register"):
                if is_remote:
                    self._send_json(403, {"error": "Project creation/registration is local-only"})
                    return
                raw_dir = str(body.get("path") or body.get("project_dir") or "").strip()
                if not raw_dir or "\x00" in raw_dir:
                    self._send_json(400, {"error": "Missing or invalid project `path`"})
                    return
                proj_dir = Path(raw_dir).expanduser().resolve()
                name = str(body.get("name") or proj_dir.name).strip()
                domain = str(body.get("domain") or "general").strip()
                init_git = bool(body.get("init_git", True))
                register_only = (path == "/api/projects/register") or bool(body.get("register_only", False))
                try:
                    boot_info: Optional[Dict[str, Any]] = None
                    if not register_only:
                        boot_info = bootstrap_new_project(
                            proj_dir,
                            name=name,
                            domain=domain,
                            init_git=init_git,
                        )
                    elif not proj_dir.is_dir():
                        self._send_json(404, {"error": f"Project directory does not exist: {proj_dir}"})
                        return
                    entry = register_project(
                        proj_dir,
                        project_id=body.get("id") or body.get("project_id"),
                        name=name if body.get("name") else None,
                        domain=domain if body.get("domain") else None,
                        tags=body.get("tags"),
                    )
                    self._send_json(
                        201 if not register_only else 200,
                        {"created": not register_only, "project": entry, "bootstrap": boot_info},
                        extra_headers=cookie_hdrs,
                    )
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            # 2. Save profile
            if path == "/api/profile":
                try:
                    prof = body.get("profile") if isinstance(body.get("profile"), dict) else body
                    if not isinstance(prof, dict):
                        self._send_json(400, {"error": "Expected profile JSON object"})
                        return
                    ws_dir = body.get("workspace_dir")
                    if ws_dir:
                        if is_remote:
                            self._send_json(403, {"error": "Setting workspace_dir is local-only"})
                            return
                        init_personal_workspace(ws_dir, init_git=True, link_as_active=True)
                    existing_prof = load_profile()
                    existing_inv_path = str(((existing_prof.get("inventory") or {}).get("path")) or "").strip()
                    req_inv_blk = prof.get("inventory") if isinstance(prof.get("inventory"), dict) else None
                    req_inv_dir = body.get("inventory_dir")
                    req_inv_path_raw = (
                        req_inv_dir
                        if req_inv_dir is not None
                        else (req_inv_blk.get("path") if req_inv_blk is not None and "path" in req_inv_blk else None)
                    )
                    if req_inv_path_raw is not None:
                        req_inv_path = str(req_inv_path_raw or "").strip()
                        if is_remote and req_inv_path != existing_inv_path:
                            self._send_json(403, {"error": "Setting inventory.path is local-only"})
                            return
                        if req_inv_path and req_inv_path != existing_inv_path:
                            cand_inv = Path(req_inv_path).expanduser().resolve()
                            if not cand_inv.is_dir():
                                self._send_json(400, {"error": f"inventory.path is not an existing directory: {req_inv_path}"})
                                return
                    patch_prof = {k: v for k, v in prof.items() if k not in ("workspace_dir", "inventory_dir")}
                    if is_remote and isinstance(patch_prof.get("inventory"), dict):
                        inv_copy = dict(patch_prof["inventory"])
                        inv_copy.pop("path", None)
                        patch_prof["inventory"] = inv_copy
                    if "experience_level" in patch_prof:
                        id_blk = dict(patch_prof.get("identity") or {}) if isinstance(patch_prof.get("identity"), dict) else {}
                        id_blk["experience_level"] = patch_prof["experience_level"]
                        patch_prof["identity"] = id_blk
                    if "autonomy_mode" in patch_prof:
                        col_blk = dict(patch_prof.get("collaboration") or {}) if isinstance(patch_prof.get("collaboration"), dict) else {}
                        col_blk["overall_mode"] = patch_prof["autonomy_mode"]
                        patch_prof["collaboration"] = col_blk
                    if "notes" in patch_prof:
                        col_blk = dict(patch_prof.get("collaboration") or {}) if isinstance(patch_prof.get("collaboration"), dict) else {}
                        col_blk["notes"] = str(patch_prof["notes"] or "")
                        patch_prof["collaboration"] = col_blk
                    if "equipment" in patch_prof:
                        eq_dicts, eq_names = _merge_profile_equipment(existing_prof, patch_prof["equipment"])
                        mfg_blk = dict(patch_prof.get("manufacturing") or {}) if isinstance(patch_prof.get("manufacturing"), dict) else {}
                        mfg_blk["in_house_equipment"] = eq_dicts
                        patch_prof["manufacturing"] = mfg_blk
                        patch_prof["equipment"] = eq_names
                    if "owned_tools" in patch_prof or "tools" in patch_prof:
                        raw_tools = patch_prof["owned_tools"] if "owned_tools" in patch_prof else patch_prof["tools"]
                        norm_tools = _normalize_str_list(raw_tools)
                        ws_blk = dict(patch_prof.get("workshop") or {}) if isinstance(patch_prof.get("workshop"), dict) else {}
                        ws_blk["owned_tools"] = norm_tools
                        patch_prof["workshop"] = ws_blk
                        patch_prof["owned_tools"] = norm_tools
                    if "proficiencies" in patch_prof and isinstance(patch_prof["proficiencies"], dict):
                        sk_blk = dict(patch_prof.get("skills") or {}) if isinstance(patch_prof.get("skills"), dict) else {}
                        sk_blk["domains"] = dict(patch_prof["proficiencies"])
                        patch_prof["skills"] = sk_blk
                        patch_prof["proficiencies"] = dict(patch_prof["proficiencies"])
                    merged_prof = _deep_merge(existing_prof, patch_prof)
                    merged_prof["onboarding_completed"] = True
                    inv_dir = (merged_prof.get("inventory") or {}).get("path") or None
                    b_snap, b_ready = _get_backends(refresh=False, blocking=False)
                    if inv_dir and not is_remote:
                        cand_inv = Path(str(inv_dir)).expanduser().resolve()
                        if cand_inv.is_dir():
                            save_home_config(
                                ws_dir or build_setup_state(backends_cache=b_snap)["workspace_dir"],
                                inventory_dir=str(cand_inv),
                            )
                    saved_path = save_profile(merged_prof, ensure_workspace=True)
                    st_out = build_setup_state(backends_cache=b_snap)
                    st_out["backends_ready"] = b_ready
                    self._send_json(
                        200,
                        {"saved_path": str(saved_path), "state": st_out},
                        extra_headers=cookie_hdrs,
                    )
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            # 3. Inventory upload & decisions
            if path == "/api/inventory/upload":
                inv_dir = resolve_active_inventory_dir()
                if not inv_dir:
                    self._send_json(400, {"error": "No shop inventory repository configured"})
                    return
                fname = str(body.get("filename") or "shop_photo.jpg")
                b64 = str(body.get("data_base64") or "")
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                if not b64:
                    self._send_json(400, {"error": "Missing data_base64"})
                    return
                try:
                    raw_img = base64.b64decode(b64)
                except Exception as exc:
                    self._send_json(400, {"error": f"Invalid base64 image: {exc}"})
                    return
                try:
                    from inventory_core.ingest import ingest_photos
                    from inventory_core.schema import slugify_id
                    from inventory_core.store import InventoryStore
                    from inventory_core.studio import build_inventory_state

                    ext = Path(fname).suffix.lower() or ".jpg"
                    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                        ext = ".jpg"
                    with _INVENTORY_LOCK:
                        store = InventoryStore(inv_dir)
                        inbox_file = store.root / "inbox" / f"{slugify_id(Path(fname).stem, 'upload')}{ext}"
                        inbox_file.parent.mkdir(parents=True, exist_ok=True)
                        inbox_file.write_bytes(raw_img)
                        res = ingest_photos(
                            store,
                            [inbox_file],
                            attach_followup_id=body.get("followup_id") or None,
                            parent_location_id=body.get("location_id") or None,
                        )
                        st = build_inventory_state(store)
                    st["configured"] = True
                    self._send_json(200, {"ingest": res, "state": st}, extra_headers=cookie_hdrs)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if path == "/api/inventory/decide":
                inv_dir = resolve_active_inventory_dir()
                if not inv_dir:
                    self._send_json(400, {"error": "No shop inventory repository configured"})
                    return
                action = str(body.get("action") or "housekeeping").strip().lower()
                iid = str(body.get("item_id") or body.get("id") or "").strip()
                if not iid:
                    self._send_json(400, {"error": "Missing item_id"})
                    return
                try:
                    from inventory_core.elevation import approve_item_elevation, request_item_elevation
                    from inventory_core.housekeeping import apply_cleanup_decision
                    from inventory_core.store import InventoryStore
                    from inventory_core.studio import build_inventory_state

                    with _INVENTORY_LOCK:
                        store = InventoryStore(inv_dir)
                        if action == "elevation_request":
                            res = request_item_elevation(store, iid, custom_prompt=body.get("prompt"))
                        elif action == "elevation_approve":
                            it = approve_item_elevation(
                                store,
                                iid,
                                mpn=str(body.get("mpn") or ""),
                                manufacturer=str(body.get("manufacturer") or ""),
                                datasheet_url=str(body.get("datasheet_url") or ""),
                                key_specs=body.get("key_specs") or None,
                                name=body.get("name") or None,
                            )
                            res = it.to_dict()
                        else:
                            dec = str(body.get("decision") or "").strip()
                            res = apply_cleanup_decision(store, iid, dec, note=str(body.get("note") or ""))
                        st = build_inventory_state(store)
                    st["configured"] = True
                    self._send_json(200, {"result": res, "state": st}, extra_headers=cookie_hdrs)
                except (KeyError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            # 4. Promotion queue append
            if path == "/api/promotion/add":
                pid = str(body.get("project_id") or "").strip()
                target = str(body.get("target") or ("project" if pid else "core")).strip().lower()
                project_label = str(body.get("project_label") or "").strip()
                if target == "project" and pid:
                    entry, err_code, err_msg = _resolve_project_strict(pid)
                    if entry is None:
                        self._send_json(err_code, {"error": err_msg})
                        return
                    pq_path = Path(entry["root"]).resolve() / "PROMOTION_QUEUE.md"
                    project_label = project_label or entry.get("name") or pid
                else:
                    pq_path = ENV_ROOT / "PROMOTION_QUEUE.md"
                    project_label = project_label or "Core"

                try:
                    res = append_promotion_queue_item(
                        pq_path,
                        tag=str(body.get("status") or body.get("tag") or "DRAFT / UNTESTED"),
                        title=str(body.get("title") or ""),
                        description=str(body.get("description") or body.get("summary") or ""),
                        project_label=project_label,
                        component=str(body.get("component") or ""),
                        source=str(body.get("source") or ""),
                        test_evidence=str(body.get("test_evidence") or ""),
                    )
                    self._send_json(200, res, extra_headers=cookie_hdrs)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            # 5. Project-scoped POST routes: /api/project/<id>/...
            if path.startswith("/api/project/"):
                rest = path[len("/api/project/"):]
                parts = [p for p in rest.split("/") if p]
                if len(parts) < 2:
                    self._send_json(404, {"error": "Incomplete project route"})
                    return
                pid = parts[0]
                entry, err_code, err_msg = _resolve_project_strict(pid)
                if entry is None:
                    self._send_json(err_code, {"error": err_msg})
                    return

                root = Path(entry["root"]).resolve()
                live_dir = Path(entry.get("live_dir") or resolve_project_live_dir(root)).resolve()

                # POST /api/project/<id>/steer
                if parts[1] == "steer" and len(parts) == 2:
                    msg = str(body.get("message") or "").strip()
                    pick = body.get("pick")
                    action = str(body.get("action") or "steer").strip()
                    if not msg and not pick and action == "steer":
                        self._send_json(400, {"error": "Steer note requires `message` or `pick`"})
                        return
                    note = write_steer_note(
                        live_dir,
                        message=msg,
                        target_chat=str(body.get("target_chat") or ""),
                        discipline=str(body.get("discipline") or ""),
                        pick=pick if isinstance(pick, dict) else None,
                        action=action,
                        project_id=pid,
                        author=str(body.get("author") or "user"),
                    )
                    self._send_json(200, {"ok": True, "note": note}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/progress: one build step done or not
                if parts[1] == "progress" and len(parts) == 2:
                    try:
                        d = workbench_modes.tick(live_dir, body.get("guide"), body.get("step"), bool(body.get("done")))
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, {"progress": d}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/locate: which CAD feature is under this point
                if parts[1] == "locate" and len(parts) == 2:
                    a = comments.clean_anchor(body)
                    if not a.get("body"):
                        self._send_json(400, {"error": "Needs `body`"})
                        return
                    self._send_json(200, cad_context.locate_soon(root, live_dir, a["body"], a.get("xyz_mm")), extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/compute: which computer heavy simulations run on, from the ones already set up
                if parts[1] == "compute" and len(parts) == 2:
                    name = str(body.get("use") or "")
                    try:
                        cfg = machines.load()
                        if name != machines.HERE:
                            machines.get(name)
                        machines.save({**cfg, "use": name})
                        self._send_json(200, _get_compute_state(use_override=name), extra_headers=cookie_hdrs)
                    except machines.MachineError as exc:
                        self._send_json(400, {"error": str(exc)})
                    return
                # POST /api/project/<id>/bugs: something in Veriment is wrong. It goes to the person's AI, or back as a link to GitHub's form
                if parts[1] == "bugs" and len(parts) == 2:
                    try:
                        errs = body.get("errors") if isinstance(body.get("errors"), list) else []
                        b = bugs.new(str(body.get("what") or ""), str(body.get("should") or ""), str(body.get("tab") or ""), str(body.get("browser") or ""), errs, [pid, root.name, str(entry.get("name") or "")])
                        out = {"number": b["number"], "url": bugs.url(b)}
                        if body.get("to") == "ai":
                            out["comment"] = comments.create(live_dir, text=bugs.ask(b))["number"]
                    except (ValueError, OSError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, out, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/sync: check out, check in, release, take over or update. Poll /edit/<job> for the result
                if parts[1] == "sync" and len(parts) == 2:
                    raw_paths = body.get("paths")
                    if raw_paths is not None and (not isinstance(raw_paths, list) or not all(isinstance(x, str) for x in raw_paths)):
                        self._send_json(400, {"error": "`paths` must be a list of file paths"})
                        return
                    jid = part_edit.start("sync", root, live_dir, what=str(body.get("what") or ""), paths=raw_paths, note=body.get("note"))
                    self._send_json(202, {"job": jid}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/folders, /goals or /blockouts: one change by the person. An answer, a lock or a pick also goes to the AI
                if parts[1] in ("folders", "goals", "blockouts") and len(parts) == 2:
                    op, say = str(body.get("op") or ""), ""
                    try:
                        if parts[1] == "folders":
                            d = folders.change(root, op, **{k: body[k] for k in ("id", "name", "color", "symbol", "text", "tab", "at", "way") if k in body})
                        elif parts[1] == "goals":
                            d = goals.change(root, op, said=True, relock=True, **{k: body[k] for k in ("id", "name", "sign", "value", "unit", "target", "why", "text", "yes") if k in body})
                            q = next((q for q in d["questions"] if q["id"] == str(body.get("id"))), None)
                            if op == "answer" and q and q["answer"]:
                                say = f"Answer to your question {q['id']}, \"{q['ask']}\": {q['answer']}. Turn it into a requirement if it sets one."
                            elif op == "decide":
                                c = next((c for c in d["changes"] if c["id"] == str(body.get("id"))), None)
                                if c is not None:
                                    say = (f"Yes, change {c['name']} from {c['was']} to {c['becomes']}." if c["state"] == "changed" else f"No, keep {c['name']} at {c['was']}. Find another way to meet it.") + (f" {c['said']}" if c["said"] else "")
                            elif op == "lock":
                                say = "I locked the requirements. The design is checked against them from here on."
                        else:
                            bid = str(body.get("id") or "").strip()
                            if not bid:
                                raise ValueError("Missing blockout `id`")
                            found = blockouts.decide(root, bid, op, str(body.get("because") or ""))
                            ids = {m["blockout"]: m["id"] for m in blockouts.models(root)}
                            for opt in found["options"]:
                                opt["model_id"] = ids.get(opt["id"], "")
                                opt["picture_url"] = f"/api/project/{pid}/blockout_image/{opt['id']}" if opt["picture"] else ""
                            b = next((x for x in found["options"] if x["id"] == bid), None)
                            d = found
                            if op != "open" and b is not None:
                                say = f"I {op} the blockout \"{b['title']}\" ({b['id']}).{' ' + b['because'] if b['because'] else ''}"
                        if say:
                            comments.create(live_dir, text=say)
                    except (ValueError, OSError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, d, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/make: preferences, prices, single-part export, or full shop-files build
                if parts[1] == "make" and len(parts) == 2:
                    # Fast operations do NOT wait on or block heavy per-project make builds (WB-21)
                    if "prefer" in body:
                        raw_pref = body.get("prefer")
                        if raw_pref is not None and not isinstance(raw_pref, list):
                            self._send_json(400, {"error": "`prefer` must be a list of shop ids"})
                            return
                        try:
                            buying.prefer([str(s) for s in (raw_pref or [])][:20])
                            self._send_json(200, make.ask(root), extra_headers=cookie_hdrs)
                        except Exception as exc:  # noqa: BLE001
                            self._send_json(400, {"error": str(exc)[:300]})
                        return
                    if "price" in body:
                        q = body.get("price")
                        if not isinstance(q, dict):
                            self._send_json(400, {"error": "`price` must be an object"})
                            return
                        try:
                            buying.set_price(root, str(q.get("key") or ""), q.get("each"), str(q.get("from") or ""))
                            self._send_json(200, make.ask(root), extra_headers=cookie_hdrs)
                        except Exception as exc:  # noqa: BLE001
                            self._send_json(400, {"error": str(exc)[:300]})
                        return

                    proj_make_lock = _get_project_lock(_MAKE_LOCKS, root)
                    if body.get("one") is not None:
                        q = body.get("one")
                        if not isinstance(q, dict) or not all(isinstance(q.get(k), str) and q.get(k) for k in ("file", "body", "format")):
                            self._send_json(400, {"error": "`one` must include file, body, and format"})
                            return
                        if not proj_make_lock.acquire(blocking=False):
                            self._send_json(409, {"error": "The files are being written already"})
                            return
                        try:
                            self._send_json(200, {"file": make.one(root, q["file"], q["body"], q["format"])}, extra_headers=cookie_hdrs)
                        except Exception as exc:  # noqa: BLE001
                            self._send_json(400, {"error": str(exc)[:300]})
                        finally:
                            proj_make_lock.release()
                        return

                    raw_fmts = body.get("formats")
                    if raw_fmts is None:
                        fmts_list = ["step"]
                    elif isinstance(raw_fmts, list) and all(isinstance(f, str) for f in raw_fmts):
                        fmts_list = [f.strip().lower() for f in raw_fmts if f.strip()] or ["step"]
                    else:
                        self._send_json(400, {"error": "`formats` must be a list of format names"})
                        return
                    try:
                        raw_sets = body.get("sets")
                        if isinstance(raw_sets, bool):
                            raise ValueError("`sets` must be an integer")
                        sets_val = max(1, min(999, int(raw_sets if raw_sets is not None else 1)))
                    except (TypeError, ValueError):
                        self._send_json(400, {"error": "`sets` must be an integer"})
                        return

                    if not proj_make_lock.acquire(blocking=False):
                        self._send_json(409, {"error": "The files are being written already"})
                        return

                    def _run_make_with_progress(job_rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
                        with waits.on(live_dir, "make", kind="make", size=1, what=str(root)) as w:
                            def _tell(msg: str) -> None:
                                m = re.match(r"^(\d+)\s+of\s+(\d+):\s*(.*)$", str(msg or ""))
                                if m:
                                    cur, tot, item = int(m.group(1)), int(m.group(2)), m.group(3)
                                    w.at(cur, tot, msg)
                                    if job_rec is not None:
                                        with _MAKE_JOBS_LOCK:
                                            job_rec.update(stage="parts", current=cur, total=tot, item=item, message=msg)
                                else:
                                    w.at(0, 0, str(msg or ""))
                                    if job_rec is not None:
                                        with _MAKE_JOBS_LOCK:
                                            job_rec.update(stage=str(msg or ""), message=str(msg or ""))

                            make.build(root, sets=sets_val, formats=fmts_list, tell=_tell)
                        return make.ask(root)

                    if body.get("async"):
                        jid = f"make_{secrets.token_hex(6)}"
                        rec: Dict[str, Any] = {
                            "job": jid,
                            "root": str(root),
                            "state": "working",
                            "stage": "starting",
                            "current": 0,
                            "total": 0,
                            "item": "",
                            "message": "Starting shop file export…",
                        }
                        with _MAKE_JOBS_LOCK:
                            if len(_MAKE_JOBS) > 64:
                                for old_id in [k for k, v in _MAKE_JOBS.items() if v.get("state") != "working"][:32]:
                                    _MAKE_JOBS.pop(old_id, None)
                            _MAKE_JOBS[jid] = rec

                        def _bg_make() -> None:
                            try:
                                res_make = _run_make_with_progress(rec)
                                with _MAKE_JOBS_LOCK:
                                    rec.update(state="done", result=res_make, message="Done")
                            except Exception as exc:  # noqa: BLE001
                                with _MAKE_JOBS_LOCK:
                                    rec.update(state="error", error=str(exc)[:300])
                            finally:
                                proj_make_lock.release()

                        threading.Thread(target=_bg_make, name=f"veriment-make-{jid}", daemon=True).start()
                        self._send_json(202, {"job": jid, "state": "working"}, extra_headers=cookie_hdrs)
                        return

                    try:
                        res_make = _run_make_with_progress()
                        self._send_json(200, res_make, extra_headers=cookie_hdrs)
                    except Exception as exc:  # noqa: BLE001 - the page shows the reason
                        self._send_json(400, {"error": str(exc)[:300]})
                    finally:
                        proj_make_lock.release()
                    return

                if parts[1] == "assembly" and len(parts) == 2:
                    try:
                        self._send_json(200, assembly.edit(root, live_dir, body), extra_headers=cookie_hdrs)
                    except (ValueError, LookupError) as exc:
                        self._send_json(409, {"error": str(exc)}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/motion: how far an axis gets before it hits something. Poll /edit/<job>
                if parts[1] == "motion" and len(parts) == 2:
                    jid = part_edit.start("motion", root, live_dir, model=str(body.get("model") or ""), axis=str(body.get("axis") or ""))
                    self._send_json(202, {"job": jid}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/edit (preview), /edit/<job>/apply and /edits/<edit>/undo
                if parts[1] in ("edit", "edits"):
                    if parts[1:] == ["edit"]:
                        jid = part_edit.start("preview", root, live_dir, part_file=body.get("part_file"), changes=body.get("changes"))
                    elif len(parts) == 4 and parts[1] == "edit" and parts[3] == "apply":
                        jid = part_edit.start("apply", root, live_dir, preview=parts[2])
                    elif len(parts) == 4 and parts[1] == "edits" and parts[3] == "undo":
                        jid = part_edit.start("undo", root, live_dir, edit_id=parts[2])
                    else:
                        self._send_json(404, {"error": "Unknown edit route"})
                        return
                    self._send_json(202, {"job": jid}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/comments and /comments/<number>/reply
                if parts[1] == "comments" and (len(parts) == 2 or (len(parts) == 4 and parts[2].isdigit() and parts[3] == "reply")):
                    context_state = "none"
                    try:
                        if len(parts) == 4:
                            c = comments.add_event(
                                live_dir, int(parts[2]), author="user", text=body.get("text") or "", status=str(body.get("status") or "")
                            )
                            context_state = str((c.get("context") or {}).get("state") or "none")
                        else:
                            c = comments.create(
                                live_dir,
                                text=body.get("text") or "",
                                anchor=body.get("anchor"),
                                picture=comments.decode_picture(body.get("picture")),
                                target_chat=str(body.get("target_chat") or ""),
                            )
                            a = c["anchor"]
                            if a.get("body"):
                                n = c["number"]
                                found = cad_context.locate_soon(
                                    root, live_dir, a["body"], a.get("xyz_mm"), lambda r: comments.set_context(live_dir, n, r)
                                )
                                context_state = str(found.get("state") or "pending")
                                if context_state != "pending":
                                    comments.set_context(live_dir, n, found)
                                c = comments.load(live_dir, n) or c
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, {"ok": True, "comment": c, "context_state": context_state}, extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/model/<model_id>/build
                if len(parts) == 4 and parts[1] == "model" and parts[3] == "build":
                    model = next((m for m in cad_model.find_models(root) + blockouts.models(root) if m["id"] == parts[2]), None)
                    if model is None:
                        self._send_json(404, {"error": f"Unknown model '{parts[2]}'"})
                        return
                    cad_model.start_build(live_dir, model)
                    self._send_json(202, cad_model.model_status(live_dir, model), extra_headers=cookie_hdrs)
                    return

                # POST /api/project/<id>/specs/save
                if len(parts) == 3 and parts[1] == "specs" and parts[2] == "save":
                    mp = root / "system.yaml"
                    if not mp.is_file():
                        self._send_json(400, {"error": "Project has no system.yaml to save"})
                        return
                    try:
                        if body.get("remove_declared_joint_key"):
                            res = remove_declared_joint(mp, str(body["remove_declared_joint_key"]).strip())
                            res["specs"] = _build_specs_payload(entry)
                            self._send_json(200, res, extra_headers=cookie_hdrs)
                            return

                        if body.get("lock_only"):
                            design = DesignIR.load(mp)
                            lp = write_requirements_lock(
                                design,
                                approved_joint_keys=body.get("approved_joint_keys"),
                            )
                            self._send_json(
                                200,
                                {"saved": True, "locked_path": str(lp), "specs": _build_specs_payload(entry)},
                                extra_headers=cookie_hdrs,
                            )
                            return

                        also_lock = bool(body.get("also_lock", body.get("lock", False)))
                        res = save_requirement_edits(
                            mp,
                            scalar_updates=dict(body.get("scalar_updates") or {}),
                            removed_scalar_paths=list(body.get("removed_scalar_paths") or []),
                            required_modes=body.get("required_modes"),
                            custom_modes=body.get("custom_modes"),
                            harness_updates=body.get("harness_updates"),
                            optimization_targets=body.get("optimization_targets"),
                            custom_requirements=body.get("custom_requirements"),
                            requirement_sources=body.get("requirement_sources"),
                            requirement_meta=body.get("requirement_meta"),
                            approved_joint_keys=body.get("approved_joint_keys"),
                            also_lock=also_lock,
                        )
                        res["specs"] = _build_specs_payload(entry)
                        self._send_json(200, res, extra_headers=cookie_hdrs)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

            self._send_json(404, {"error": f"Unknown POST route '{path}'"})

        def log_message(self, format: str, *args: Any) -> None:
            if verbose:
                super().log_message(format, *args)

    return _WorkbenchHandler


# ==============================================================================
# 4. Server Handle, `ensure_workbench_running`, and CLI Entrypoint
# ==============================================================================

class WorkbenchServerHandle:
    """Programmatic handle for an active Workbench HTTP server (supports context manager)."""

    def __init__(
        self,
        *,
        httpd: http.server.ThreadingHTTPServer,
        bind_host: str,
        display_host: str,
        port: int,
        token: Optional[str],
        started_at: str,
        write_lock: bool = True,
        thread: Optional[threading.Thread] = None,
    ) -> None:
        self.httpd = httpd
        self.bind_host = bind_host
        self.host = display_host
        self.port = int(port)
        self.token = token
        self.token_required = bool(token)
        self.started_at = started_at
        self.pid = os.getpid()
        self.write_lock = write_lock
        self.thread = thread
        self._stopped = False

    @property
    def base_url(self) -> str:
        return f"http://{_format_host_port(self.host, self.port)}/"

    @property
    def url(self) -> str:
        if self.token:
            return f"http://{_format_host_port(self.host, self.port)}/?token={self.token}"
        return self.base_url

    def to_info(self, *, reused: bool = False) -> Dict[str, Any]:
        return {
            "running": not self._stopped,
            "reused": reused,
            "pid": self.pid,
            "port": self.port,
            "host": self.host,
            "bind_host": self.bind_host,
            "version": WORKBENCH_VERSION,
            "token_required": self.token_required,
            "started_at": self.started_at,
            "url": self.url,
            "base_url": self.base_url,
        }

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=3.0)
        if self.write_lock:
            _remove_workbench_lock_if_owned(self.pid, self.port)

    def __enter__(self) -> "WorkbenchServerHandle":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def start_workbench_server(
    *,
    port: int = DEFAULT_WORKBENCH_PORT,
    remote: bool = False,
    host: Optional[str] = None,
    token: Optional[str] = None,
    allowed_hosts: Optional[Iterable[str]] = None,
    auto_port: bool = True,
    background: bool = True,
    write_lock: bool = True,
    verbose: bool = False,
) -> WorkbenchServerHandle:
    """Bind and start the stateless multi-project Workbench HTTP server."""
    norm_host = str(host or "").strip()
    norm_token = str(token or "").strip()
    env_token = os.environ.get("VERIMENT_WORKBENCH_TOKEN", "").strip()

    if remote:
        bind_host = norm_host or "0.0.0.0"
    else:
        bind_host = norm_host or "127.0.0.1"

    non_loopback_bind = not _is_loopback_host(bind_host)
    is_remote_mode = bool(remote or non_loopback_bind)

    if is_remote_mode:
        eff_token: Optional[str] = norm_token or env_token or secrets.token_urlsafe(32)
        if bind_host in ("0.0.0.0", "", "::"):
            display_host = detect_tailscale_ip() or detect_lan_ip()
        else:
            display_host = bind_host
    else:
        eff_token = norm_token or env_token or None
        display_host = bind_host

    started_at = _utc_now_iso()
    server_meta: Dict[str, Any] = {
        "pid": os.getpid(),
        "host": display_host,
        "bind_host": bind_host,
        "port": int(port),
        "started_at": started_at,
    }
    handler_cls = create_workbench_handler(
        server_meta=server_meta,
        auth_token=eff_token,
        is_remote=is_remote_mode,
        allowed_hosts=allowed_hosts,
        verbose=verbose,
    )
    httpd, bound_port, _occupied = bind_local_server(
        bind_host,
        int(port),
        handler_cls,
        auto_port=auto_port,
        label="Veriment Workbench",
    )
    server_meta["port"] = bound_port

    if write_lock:
        _write_workbench_lock(
            {
                "pid": os.getpid(),
                "port": bound_port,
                "host": display_host,
                "bind_host": bind_host,
                "version": WORKBENCH_VERSION,
                "token_required": bool(eff_token),
                "url": f"http://{_format_host_port(display_host, bound_port)}/",
                "started_at": started_at,
            }
        )

    thread: Optional[threading.Thread] = None
    if background:
        thread = threading.Thread(target=httpd.serve_forever, name=f"veriment-wb-{bound_port}", daemon=True)
        thread.start()

    return WorkbenchServerHandle(
        httpd=httpd,
        bind_host=bind_host,
        display_host=display_host,
        port=bound_port,
        token=eff_token,
        started_at=started_at,
        write_lock=write_lock,
        thread=thread,
    )


def ensure_workbench_running(
    *,
    port: int = DEFAULT_WORKBENCH_PORT,
    remote: bool = False,
    host: Optional[str] = None,
    token: Optional[str] = None,
    allowed_hosts: Optional[Iterable[str]] = None,
    auto_port: bool = True,
    in_thread: bool = False,
    open_browser: bool = False,
    startup_timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """Reuse an already-healthy workbench daemon via `workbench.lock` + `/api/health`, or start one cleanly."""
    norm_host = str(host or "").strip()
    norm_token = str(token or "").strip()
    env_token = os.environ.get("VERIMENT_WORKBENCH_TOKEN", "").strip()
    need_remote = bool(remote or (norm_host and not _is_loopback_host(norm_host)))

    lock = read_workbench_lock()
    if lock and lock.get("port"):
        l_bind = str(lock.get("bind_host") or lock.get("host") or "127.0.0.1")
        l_port = int(lock["port"])
        health = probe_workbench_health(l_bind, l_port, timeout=0.5)
        if health is not None:
            eff_bind = str(health.get("bind_host") or l_bind)
            is_healthy_tokenized = bool(health.get("token_required"))
            is_healthy_remote = (not _is_loopback_host(eff_bind)) and is_healthy_tokenized
            if need_remote:
                can_reuse = is_healthy_remote
            elif norm_token or env_token:
                can_reuse = is_healthy_tokenized
            else:
                can_reuse = not is_healthy_tokenized
            if can_reuse:
                url = str(lock.get("url") or f"http://{_format_host_port(str(health.get('host', '127.0.0.1')), l_port)}/")
                if open_browser:
                    webbrowser.open(url)
                return {
                    "running": True,
                    "reused": True,
                    "pid": int(health["pid"]),
                    "port": int(health["port"]),
                    "host": str(health["host"]),
                    "bind_host": eff_bind,
                    "version": str(health.get("version") or WORKBENCH_VERSION),
                    "token_required": bool(health.get("token_required", False)),
                    "started_at": str(health.get("started_at") or ""),
                    "url": url,
                }

    if in_thread:
        handle = start_workbench_server(
            port=port,
            remote=remote,
            host=norm_host or None,
            token=norm_token or None,
            allowed_hosts=allowed_hosts,
            auto_port=auto_port,
            background=True,
            write_lock=True,
        )
        info = handle.to_info(reused=False)
        info["handle"] = handle
        if open_browser:
            webbrowser.open(handle.url)
        return info

    # Detached daemon subprocess
    eff_token = (
        (norm_token or env_token or secrets.token_urlsafe(32))
        if need_remote
        else (norm_token or env_token or None)
    )
    cmd = [sys.executable, "-m", "env_core.workbench_server", "--port", str(int(port))]
    if remote:
        cmd.append("--remote")
    if norm_host:
        cmd.extend(["--host", norm_host])
    if not auto_port:
        cmd.append("--no-auto-port")

    env = os.environ.copy()
    if eff_token:
        env["VERIMENT_WORKBENCH_TOKEN"] = eff_token
    if allowed_hosts:
        env["VERIMENT_ALLOWED_HOSTS"] = ",".join(str(h).strip() for h in allowed_hosts if str(h).strip())

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )

    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=(os.name != "nt"),
    )

    deadline = time.monotonic() + float(startup_timeout_s)
    while time.monotonic() < deadline:
        lk = read_workbench_lock()
        if lk and int(lk.get("pid", -1)) == proc.pid:
            health = probe_workbench_health(
                str(lk.get("bind_host") or lk.get("host") or "127.0.0.1"),
                int(lk["port"]),
                timeout=0.4,
            )
            if health is not None:
                base_url = str(lk.get("url") or f"http://{_format_host_port(str(health['host']), int(health['port']))}/")
                full_url = f"{base_url}?token={eff_token}" if eff_token else base_url
                if open_browser:
                    webbrowser.open(full_url)
                return {
                    "running": True,
                    "reused": False,
                    "pid": int(health["pid"]),
                    "port": int(health["port"]),
                    "host": str(health["host"]),
                    "version": str(health.get("version") or WORKBENCH_VERSION),
                    "token_required": bool(health.get("token_required", False)),
                    "started_at": str(health.get("started_at") or ""),
                    "url": full_url,
                    "base_url": base_url,
                }
        if proc.poll() is not None:
            break
        time.sleep(0.08)

    raise RuntimeError(f"Workbench daemon failed to become healthy within {startup_timeout_s:.1f}s")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Veriment Stateless Multi-Project Workbench Server")
    parser.add_argument("project", nargs="?", help="Project folder to add to the list and open")
    parser.add_argument("--port", type=int, default=DEFAULT_WORKBENCH_PORT, help="Listen port (default: 8765)")
    parser.add_argument("--remote", action="store_true", help="Bind 0.0.0.0 / Tailscale with mandatory bearer token")
    parser.add_argument("--host", type=str, default=None, help="Explicit bind host override")
    parser.add_argument("--token", type=str, default=None, help="Explicit bearer token (or VERIMENT_WORKBENCH_TOKEN)")
    parser.add_argument("--no-auto-port", action="store_true", help="Fail instead of stepping to next free port")
    parser.add_argument("--open", action="store_true", help="Open browser on launch")
    parser.add_argument("--verbose", action="store_true", help="Log HTTP requests")
    args = parser.parse_args(argv)
    first_pid = ""
    if args.project:
        if not Path(args.project).is_dir():
            parser.error(f"{args.project} is not a folder")
        from env_core.live_viewer import register_project

        first_pid = str(register_project(args.project)["id"])

    handle = start_workbench_server(
        port=args.port,
        remote=args.remote,
        host=args.host,
        token=args.token,
        auto_port=not args.no_auto_port,
        background=False,
        write_lock=True,
        verbose=args.verbose,
    )
    open_url = handle.url
    if first_pid:
        sep = "&" if "?" in open_url else "?"
        open_url = f"{open_url}{sep}project={first_pid}"
    print(f"\n=== Veriment Multi-Project Workbench v{WORKBENCH_VERSION} ===")
    print(f"  Bind : {_format_host_port(handle.bind_host, handle.port)}")
    print(f"  URL  : {open_url}")
    if handle.token_required:
        print("  Auth : Bearer token required (cookie set automatically on first visit with ?token=...)")
    print("  Press Ctrl+C to stop.\n")
    if args.open:
        webbrowser.open(open_url)
    try:
        handle.httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Veriment Workbench.")
    finally:
        handle.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
