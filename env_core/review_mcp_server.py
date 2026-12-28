"""Veriment Review Summary MCP App Server (pure-stdlib JSON-RPC over stdio).

Serves:
  - Interactive MCP App UI resource (`ui://veriment/review-summary.html`, `text/html;profile=mcp-app`)
    using the vendored `@modelcontextprotocol/ext-apps` bundle (zero external CDN scripts).
  - Model + App tool `open_review_summary` (with Antigravity `aux_pane` entrypoint and concise
    plain-text fallback for terminal agents like Claude Code).
  - App-only state tools (`get_review_payload`, `save_review_draft`, `record_review_submission`)
    so user decisions persist across reloads and submit cleanly into chat via `app.sendMessage()`.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
from importlib import metadata as _il_meta
import io
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from env_core import comments
from env_core.agent_hooks import _get_veriment_home, detect_hardware_workspace, resolve_project_live_dir
from env_core.live_viewer import LiveSessionHub
from env_core.review_widget import build_review_app_html, prepare_review_payload


UI_RESOURCE_URI = "ui://veriment/review-summary.html"
UI_MIME_TYPE = "text/html;profile=mcp-app"
SERVER_NAME = "veriment-review"
try:
    SERVER_VERSION = _il_meta.version("veriment")
except Exception:
    SERVER_VERSION = "0.13.0"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
_COMMENT_IMG_MAX_WIDTH = 1000


def _atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically via unique temp file + Windows PermissionError retries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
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
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, data: Any, *, indent: Optional[int] = 2) -> None:
    _atomic_write_text(path, json.dumps(data, indent=indent, ensure_ascii=False))


def _image_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    return "application/octet-stream"


def _encode_comment_picture(pic: Path, max_width: int = _COMMENT_IMG_MAX_WIDTH) -> Tuple[str, str]:
    """Return `(base64_data, mime_type)` resizing oversized images to `<= max_width` px."""
    raw = pic.read_bytes()
    mime = _image_mime(pic)
    if len(raw) > 2048:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                if im.width > max_width:
                    new_h = max(1, int(round(im.height * (max_width / float(im.width)))))
                    resized = im.convert("RGB").resize((max_width, new_h), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    try:
                        resized.save(buf, format="WEBP", quality=82, method=4)
                        return base64.b64encode(buf.getvalue()).decode("ascii"), "image/webp"
                    except Exception:
                        buf = io.BytesIO()
                        resized.save(buf, format="JPEG", quality=82)
                        return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg"
        except Exception:
            pass
    return base64.b64encode(raw).decode("ascii"), mime


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_review_id(raw_id: Optional[str], fallback_title: str = "review") -> str:
    candidate = (raw_id or "").strip()
    if not candidate:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", fallback_title.lower()).strip("_")[:32] or "review"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        candidate = f"{slug}_{stamp}"
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", candidate).strip("._")
    return cleaned or "review"


def _format_cli_text_summary(payload: Dict[str, Any], html_out: Optional[str] = None) -> str:
    if payload.get("empty"):
        return str(payload.get("message") or "No Veriment review loaded yet.")
    lines: List[str] = [f"{payload.get('title', 'Veriment Design Review')}"]
    if payload.get("subtitle"):
        lines.append(f"  {payload['subtitle']}")
    kpis = payload.get("kpis") or []
    if kpis:
        lines.append("KPIs: " + " | ".join(f"{k.get('label')}: {k.get('value')}" for k in kpis))
    decs = payload.get("decisions") or []
    if decs:
        lines.append(f"Decisions ({len(decs)}):")
        for d in decs:
            opts = ", ".join(
                f"{o.get('label')}{' [Recommended]' if o.get('recommended') else ''}"
                for o in (d.get("options") or [])
            )
            lines.append(f"  - {d.get('title')}: {opts}")
    lines.append(f"Review ID: {payload.get('review_id')}")
    if html_out:
        lines.append(f"Standalone HTML fallback: {html_out}")
    return "\n".join(lines)


class ReviewMCPServer:
    """Testable in-memory + persistent JSON-RPC 2.0 MCP server for Veriment Review Apps."""

    def __init__(self, data_dir: str | Path, *, live_dir: Optional[str | Path] = None) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.reviews_dir = self.data_dir / "reviews"
        self.review_scenes_dir = self.reviews_dir / "scenes"
        self.reviews_dir.mkdir(parents=True, exist_ok=True)
        self.review_scenes_dir.mkdir(parents=True, exist_ok=True)
        self.latest_file = self.reviews_dir / "latest_id.txt"
        self.live_hub = LiveSessionHub(live_dir=live_dir)

    def _review_path(self, review_id: str) -> Path:
        return self.reviews_dir / f"{_sanitize_review_id(review_id)}.json"

    def _draft_path(self, review_id: str) -> Path:
        return self.reviews_dir / f"{_sanitize_review_id(review_id)}.draft.json"

    def _sub_path(self, review_id: str) -> Path:
        return self.reviews_dir / f"{_sanitize_review_id(review_id)}.submitted.json"

    def _get_latest_id(self) -> Optional[str]:
        if not self.latest_file.exists():
            return None
        rid = self.latest_file.read_text(encoding="utf-8").strip()
        return _sanitize_review_id(rid) if rid else None

    def _load_saved_review(self, review_id: Optional[str]) -> Optional[Dict[str, Any]]:
        rid = self._get_latest_id() if (not review_id or review_id == "latest") else _sanitize_review_id(review_id)
        if not rid:
            return None
        rp = self._review_path(rid)
        if not rp.exists():
            return None
        data = json.loads(rp.read_text(encoding="utf-8"))
        dp = self._draft_path(rid)
        if dp.exists():
            data["saved_draft"] = json.loads(dp.read_text(encoding="utf-8"))
        sp = self._sub_path(rid)
        if sp.exists():
            data["saved_submission"] = json.loads(sp.read_text(encoding="utf-8"))
        return data

    # ------------------------------------------------------------------
    # Tool Implementations
    # ------------------------------------------------------------------

    def tool_open_review_summary(self, args: Dict[str, Any]) -> Dict[str, Any]:
        spec_path_raw = args.get("spec_path")
        payload_arg = args.get("payload")
        review_id_arg = args.get("review_id")
        html_out_raw = args.get("html_out")

        prepared: Optional[Dict[str, Any]] = None
        if spec_path_raw:
            sp = Path(str(spec_path_raw)).expanduser().resolve()
            if not sp.is_file():
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": f"spec_path not found: {sp}"}],
                }
            raw_spec = json.loads(sp.read_text(encoding="utf-8"))
            prepared = prepare_review_payload(raw_spec, base_dir=sp.parent)
            if not prepared.get("review_id"):
                prepared["review_id"] = _sanitize_review_id(sp.stem, prepared.get("title", "review"))
            else:
                prepared["review_id"] = _sanitize_review_id(str(prepared["review_id"]))
        elif isinstance(payload_arg, dict) and payload_arg:
            base_dir = Path(str(payload_arg["base_dir"])) if payload_arg.get("base_dir") else None
            prepared = prepare_review_payload(payload_arg, base_dir=base_dir)
            prepared["review_id"] = _sanitize_review_id(
                prepared.get("review_id"), str(prepared.get("title", "review"))
            )
        else:
            existing = self._load_saved_review(str(review_id_arg) if review_id_arg else "latest")
            if existing is None:
                empty_sc = {
                    "empty": True,
                    "review_id": None,
                    "message": "No Veriment review loaded yet. Ask your agent to open a design review or postmortem.",
                }
                return {
                    "content": [{"type": "text", "text": empty_sc["message"]}],
                    "structuredContent": empty_sc,
                }
            prepared = existing

        rid = str(prepared["review_id"])
        want_html_out = bool(html_out_raw or prepared.get("html_out"))
        # Only deep-clone heavy inline 3D scene payloads when standalone offline HTML output is requested
        full_inline = json.loads(json.dumps(prepared, ensure_ascii=False)) if want_html_out else None
        for s_idx, sl in enumerate(prepared.get("slides") or []):
            if isinstance(sl, dict) and sl.get("type") == "scene3d" and isinstance(sl.get("scene"), dict):
                scene_key = _sanitize_review_id(f"{rid}__{s_idx}_{sl.get('scene_id') or 'scene'}")
                _atomic_write_json(self.review_scenes_dir / f"{scene_key}.json", sl["scene"], indent=None)
                sl["scene_id"] = scene_key
                sl["scene_source"] = "review"
                sl.pop("scene", None)

        rp = self._review_path(rid)
        _atomic_write_json(rp, prepared)
        _atomic_write_text(self.latest_file, rid)

        html_out_path: Optional[str] = None
        if want_html_out and full_inline is not None:
            target_html = Path(str(html_out_raw or prepared.get("html_out"))).expanduser().resolve()
            saved_meta = self._load_saved_review(rid) or {}
            if saved_meta.get("saved_draft"):
                full_inline["saved_draft"] = saved_meta["saved_draft"]
            if saved_meta.get("saved_submission"):
                full_inline["saved_submission"] = saved_meta["saved_submission"]
            _atomic_write_text(target_html, build_review_app_html(standalone_payload=full_inline))
            html_out_path = str(target_html)

        # Keep open_review_summary structuredContent strictly compact (< 30 KB; well under 1 MiB trajectory cap).
        compact_sc: Dict[str, Any] = {
            "review_id": rid,
            "title": prepared.get("title", "Veriment Review"),
            "subtitle": prepared.get("subtitle", ""),
            "kpis": (prepared.get("kpis") or [])[:8],
            "slide_count": len(prepared.get("slides") or []),
            "decision_count": len(prepared.get("decisions") or []),
            "has_saved_draft": self._draft_path(rid).exists(),
            "has_saved_submission": self._sub_path(rid).exists(),
        }
        if html_out_path:
            compact_sc["html_out"] = html_out_path

        return {
            "content": [{"type": "text", "text": _format_cli_text_summary(prepared, html_out=html_out_path)}],
            "structuredContent": compact_sc,
        }

    def tool_get_review_payload(self, args: Dict[str, Any]) -> Dict[str, Any]:
        rid = str(args.get("review_id") or "latest")
        data = self._load_saved_review(rid)
        if data is None:
            empty_payload = {
                "empty": True,
                "review_id": None,
                "message": "No Veriment review loaded yet. Ask your agent to open a design review or postmortem.",
            }
            return {
                "content": [{"type": "text", "text": empty_payload["message"]}],
                "structuredContent": empty_payload,
            }
        return {
            "content": [{"type": "text", "text": f"Loaded review {data.get('review_id')}"}],
            "structuredContent": data,
        }

    def tool_save_review_draft(self, args: Dict[str, Any]) -> Dict[str, Any]:
        rid = _sanitize_review_id(str(args.get("review_id") or self._get_latest_id() or ""))
        if not rid or not self._review_path(rid).exists():
            return {"isError": True, "content": [{"type": "text", "text": f"Unknown review_id: {rid}"}]}
        draft = {
            "review_id": rid,
            "updated_at_utc": _utc_now_iso(),
            "selections": args.get("selections") or {},
            "other_text": args.get("other_text") or {},
            "notes": str(args.get("notes") or ""),
        }
        _atomic_write_json(self._draft_path(rid), draft)
        return {
            "content": [{"type": "text", "text": f"Saved draft for {rid}"}],
            "structuredContent": draft,
        }

    def tool_record_review_submission(self, args: Dict[str, Any]) -> Dict[str, Any]:
        rid = _sanitize_review_id(str(args.get("review_id") or self._get_latest_id() or ""))
        if not rid or not self._review_path(rid).exists():
            return {"isError": True, "content": [{"type": "text", "text": f"Unknown review_id: {rid}"}]}
        review_data = json.loads(self._review_path(rid).read_text(encoding="utf-8"))
        sub = {
            "review_id": rid,
            "submitted_at_utc": _utc_now_iso(),
            "selections": args.get("selections") or {},
            "other_text": args.get("other_text") or {},
            "notes": str(args.get("notes") or ""),
            "formatted_message": str(args.get("formatted_message") or ""),
        }
        _atomic_write_json(self._sub_path(rid), sub)
        # Also mirror into project-specified decisions_out_path if present in review spec.
        ext_out = review_data.get("decisions_out_path")
        if ext_out:
            ep = Path(str(ext_out)).expanduser().resolve()
            _atomic_write_json(ep, sub)
        return {
            "content": [{"type": "text", "text": f"Recorded submission for {rid}"}],
            "structuredContent": sub,
        }

    def tool_poll_live_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        since_seq = args.get("since_seq")
        state = self.live_hub.read_state(since_seq=int(since_seq) if since_seq is not None else None)
        return {
            "content": [{"type": "text", "text": f"live seq={state.get('seq', 0)} changed={state.get('changed')}"}],
            "structuredContent": state,
        }

    def tool_get_scene_data(self, args: Dict[str, Any]) -> Dict[str, Any]:
        scene_id = _sanitize_review_id(str(args.get("scene_id") or ""))
        source = str(args.get("source") or "auto").lower()
        data: Optional[Dict[str, Any]] = None

        if source in ("review", "auto"):
            rp = self.review_scenes_dir / f"{scene_id}.json"
            if rp.is_file():
                data = json.loads(rp.read_text(encoding="utf-8"))
        if data is None and source in ("live", "auto"):
            data = self.live_hub.load_asset(scene_id)

        if data is None:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Scene asset not found: {scene_id}"}],
            }
        return {
            "content": [{"type": "text", "text": f"Loaded scene {scene_id}"}],
            "structuredContent": data,
        }

    def tool_set_live_control(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ctrl = self.live_hub.set_control(
            pause_at_setup=args.get("pause_at_setup") if "pause_at_setup" in args else None,
            setup_action=args.get("setup_action") if "setup_action" in args else None,
            setup_scene_id=args.get("setup_scene_id") if "setup_scene_id" in args else None,
        )
        return {
            "content": [{"type": "text", "text": f"Updated live control: pause_at_setup={ctrl.get('pause_at_setup')}"}],
            "structuredContent": ctrl,
        }

    def _resolve_project_root(self, args: Dict[str, Any]) -> Path:
        raw_proj = args.get("project")
        if raw_proj:
            ws = detect_hardware_workspace(Path(str(raw_proj)).expanduser())
            if ws is None:
                raise ValueError(f"Not a Veriment project: {raw_proj}")
            return Path(ws["project_root"]).resolve()
        ws = detect_hardware_workspace(Path.cwd())
        if ws is not None:
            return Path(ws["project_root"]).resolve()
        # Fall back to the most recently active project registered in `<veriment_home>/projects.json`
        reg_path = _get_veriment_home() / "projects.json"
        if reg_path.is_file():
            try:
                reg = json.loads(reg_path.read_text(encoding="utf-8"))
                raw_items = reg.get("projects") if isinstance(reg, dict) else (reg if isinstance(reg, list) else [])
                entries = list(raw_items.values()) if isinstance(raw_items, dict) else (raw_items if isinstance(raw_items, list) else [])
                valid = [
                    e for e in entries
                    if isinstance(e, dict) and (e.get("root") or e.get("path")) and Path(str(e.get("root") or e.get("path"))).is_dir()
                ]
                valid.sort(key=lambda e: str(e.get("last_seen_utc") or ""), reverse=True)
                for cand in valid:
                    cand_ws = detect_hardware_workspace(Path(str(cand.get("root") or cand.get("path"))))
                    if cand_ws is not None:
                        return Path(cand_ws["project_root"]).resolve()
            except Exception:
                pass
        raise ValueError("That is not a Veriment project. Pass `project`, the project folder")

    def _comments_dir(self, args: Dict[str, Any]) -> Path:
        return resolve_project_live_dir(self._resolve_project_root(args))

    def tool_list_comments(self, args: Dict[str, Any]) -> Dict[str, Any]:
        live = self._comments_dir(args)
        number = args.get("number")
        status_filter = str(args.get("status") or "open").strip().lower()
        include_images = bool(args.get("include_images", True))
        if number is not None:
            one = comments.load(live, int(number))
            found = [one] if one else []
        else:
            all_c = comments.load_all(live)
            found = all_c if status_filter == "all" else [c for c in all_c if str(c.get("status") or "").lower() == status_filter]
        content: List[Dict[str, Any]] = [{"type": "text", "text": "\n\n".join(comments.describe(c, live) for c in found) or "No open comments."}]
        if include_images:
            for c in found[-4:]:
                pic = comments.picture_path(live, c["number"])
                if pic:
                    content.append({"type": "text", "text": f"Picture for comment #{c['number']}:"})
                    b64, mime = _encode_comment_picture(pic)
                    content.append({"type": "image", "data": b64, "mimeType": mime})
        compact = [
            {
                "number": c["number"],
                "status": c.get("status"),
                "text": c.get("text"),
                "anchor": c.get("anchor"),
                "has_picture": bool(c.get("has_picture")),
                "replies": len(c.get("replies") or []),
            }
            for c in found
        ]
        return {"content": content, "structuredContent": {"count": len(compact), "status_filter": status_filter, "comments": compact}}

    def tool_reply_to_comment(self, args: Dict[str, Any]) -> Dict[str, Any]:
        agent = str(args.get("agent") or "AI")
        c = comments.add_event(
            self._comments_dir(args), int(args["number"]), author="AI" if agent.lower() == "user" else agent,
            text=str(args["text"]), status="done" if args.get("done") else "",
        )
        return {"content": [{"type": "text", "text": f"Replied to #{c['number']} ({c['status']})."}]}

    def tool_get_project_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Fast in-process read-only summary: folder phase, requirement check summary, open comments, CAD links."""
        from env_core import cad_repo, folders, requirement_checks

        root = self._resolve_project_root(args)
        live = resolve_project_live_dir(root)
        open_comments = [c["number"] for c in comments.load_all(live) if c.get("status") == "open"]
        req = requirement_checks.load(root) if (root / "system.yaml").is_file() else {"total": 0, "problems": []}
        try:
            folder_lines = folders.brief(root) if (root / "system.yaml").is_file() else []
        except Exception as exc:
            folder_lines = [f"Folders error: {exc}"]
        broken_links = cad_repo.broken(root)
        sc = {
            "project_root": str(root),
            "folders_brief": folder_lines,
            "requirements_total": req.get("total", 0),
            "requirements_summary": requirement_checks.summary(req) if req.get("total") else requirement_checks.NONE_WRITTEN,
            "requirements_problems": req.get("problems", [])[:10],
            "open_comments": open_comments,
            "broken_cad_links": len(broken_links),
        }
        lines = [f"Project: {root.name}", *folder_lines[:3], f"Requirements: {sc['requirements_summary']}", f"Open comments: {len(open_comments)} | Broken CAD links: {len(broken_links)}"]
        return {"content": [{"type": "text", "text": "\n".join(lines)}], "structuredContent": sc}

    def tool_get_grade_summary(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Fast in-process read-only summary of latest Gate-1 grade_cards.json & coverage_report.json."""
        root = self._resolve_project_root(args)
        dossier = root / "reports" / "env_dossier"
        cards_p = dossier / "grade_cards.json"
        cov_p = dossier / "coverage_report.json"
        cards = json.loads(cards_p.read_text(encoding="utf-8")) if cards_p.is_file() else []
        cov = json.loads(cov_p.read_text(encoding="utf-8")) if cov_p.is_file() else {}
        counts: Dict[str, int] = {}
        failing: List[Dict[str, Any]] = []
        for c in cards if isinstance(cards, list) else []:
            st = str(c.get("status") or "UNKNOWN")
            counts[st] = counts.get(st, 0) + 1
            if st in ("FAIL", "ERROR", "WARN", "MARGINAL"):
                failing.append({
                    "check_id": c.get("check_id"),
                    "status": st,
                    "summary": c.get("summary"),
                    "culprits": (c.get("culprits") or [])[:4],
                })
        sc = {
            "project_root": str(root),
            "verdict": cov.get("verdict", "UNGRADED" if not cards else "UNKNOWN"),
            "total_checks": len(cards) if isinstance(cards, list) else 0,
            "status_counts": counts,
            "failing_or_warn": failing[:20],
        }
        txt = f"Verdict: {sc['verdict']} ({sc['total_checks']} checks: {counts})"
        return {"content": [{"type": "text", "text": txt}], "structuredContent": sc}

    def tool_cad_find(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from env_core import cad_repo

        root = self._resolve_project_root(args)
        query = str(args.get("query") or "").strip()
        extra = [Path(p) for p in (args.get("extra_roots") or [])]
        limit = int(args.get("limit") or 40)
        hits = cad_repo.find([root, *extra], query, limit=limit)
        txt = "\n".join(f"{h['project']}/{h['path']} [{h['revision']}] ({h['kind']}: {h['match']})" for h in hits) or "No matching CAD parts."
        return {"content": [{"type": "text", "text": txt}], "structuredContent": {"query": query, "count": len(hits), "hits": hits}}

    def tool_cad_used(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from env_core import cad_repo

        root = self._resolve_project_root(args)
        part = str(args.get("part") or "").strip()
        extra = [Path(p) for p in (args.get("extra_roots") or [])]
        rows = cad_repo.used(root, part, extra)
        txt = "\n".join(f"{r['project']}/{r['path']} (x{r['times']})" for r in rows) or "Not used in any assembly."
        return {"content": [{"type": "text", "text": txt}], "structuredContent": {"part": part, "count": len(rows), "used": rows}}

    def tool_cad_locate_face(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from env_core import cad_context, cad_model

        root = self._resolve_project_root(args)
        live = resolve_project_live_dir(root)
        body = str(args.get("body") or "").strip()
        xyz = args.get("xyz_mm")
        build = bool(args.get("build", True))
        sc_files = [m["path"] for m in cad_model.find_models(root)]
        res = cad_context.locate(root, live / "face_index", sc_files, body, xyz, build=build)
        return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "structuredContent": res}

    # ------------------------------------------------------------------
    # JSON-RPC Dispatch
    # ------------------------------------------------------------------

    def _tools_list(self) -> List[Dict[str, Any]]:
        project = {"type": "string", "description": "Project folder. Default: the current folder."}
        return [
            {
                "name": "list_comments",
                "title": "User Comments on the 3D Model",
                "description": (
                    "Comments the user left on parts in the 3D view: what they want, a picture of what they saw, and the CAD file, "
                    "feature and dimensions they clicked. Returns every open comment, or one by number."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "number": {"type": "integer"},
                        "status": {"type": "string", "enum": ["open", "done", "resolved", "all"], "description": "Filter by comment status (default: open)."},
                        "include_images": {"type": "boolean", "description": "Attach resized preview images (default: true)."},
                        "project": project,
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_project_status",
                "title": "Project Folder, Requirements & CAD Status",
                "description": "Fast in-process summary of the project's active folder, requirements status, open comments, and broken CAD links.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"project": project},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_grade_summary",
                "title": "Latest Gate-1 Grade Summary",
                "description": "Fast in-process summary of latest grade_cards.json and coverage_report.json verdict + failing culprits.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"project": project},
                    "additionalProperties": False,
                },
            },
            {
                "name": "cad_find",
                "title": "Find CAD Parts",
                "description": "Search CAD file names, body names, materials, and parts.yaml notes in-process without spawning CLI subprocesses.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "extra_roots": {"type": "array", "items": {"type": "string"}},
                        "limit": {"type": "integer"},
                        "project": project,
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "cad_used",
                "title": "Where CAD Part Is Used",
                "description": "List every assembly using a CAD part (directly or transitively) and instance counts.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "part": {"type": "string"},
                        "extra_roots": {"type": "array", "items": {"type": "string"}},
                        "project": project,
                    },
                    "required": ["part"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "cad_locate_face",
                "title": "Locate CAD Feature from 3D Point",
                "description": "Map a 3D body name and optional [x, y, z] mm coordinate to its source .sc part file, face, feature, and editable dimensions.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "body": {"type": "string"},
                        "xyz_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                        "build": {"type": "boolean"},
                        "project": project,
                    },
                    "required": ["body"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "reply_to_comment",
                "title": "Reply to a User Comment",
                "description": "Answer a comment in the 3D view. Set done when the work is finished; the user then checks and resolves it.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "number": {"type": "integer"},
                        "text": {"type": "string"},
                        "done": {"type": "boolean"},
                        "agent": {"type": "string", "description": "Your name, shown to the user."},
                        "project": project,
                    },
                    "required": ["number", "text"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "open_review_summary",
                "title": "Veriment Review",
                "description": (
                    "Render an interactive Veriment design review or Gate-1 critic postmortem inline "
                    "with zoomable CAD/FEA visuals, failure breakdown cards, and in-page decision submission. "
                    "All inputs are optional; empty `{}` opens the most recent review."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spec_path": {"type": "string", "description": "Path to a Veriment review JSON spec file."},
                        "payload": {"type": "object", "description": "Inline Veriment review payload dictionary."},
                        "review_id": {"type": "string", "description": "Existing saved review_id (or 'latest')."},
                        "html_out": {"type": "string", "description": "Optional path to also write a standalone offline HTML copy."},
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {
                        "resourceUri": UI_RESOURCE_URI,
                        "visibility": ["model", "app"],
                    },
                },
            },
            {
                "name": "open_review_pane",
                "title": "Veriment Review",
                "description": (
                    "Open the interactive Veriment design review or Gate-1 critic postmortem in the side pane. "
                    "All inputs are optional; empty `{}` opens the most recent review."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spec_path": {"type": "string", "description": "Path to a Veriment review JSON spec file."},
                        "payload": {"type": "object", "description": "Inline Veriment review payload dictionary."},
                        "review_id": {"type": "string", "description": "Existing saved review_id (or 'latest')."},
                        "html_out": {"type": "string", "description": "Optional path to also write a standalone offline HTML copy."},
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {
                        "resourceUri": UI_RESOURCE_URI,
                        "visibility": ["model", "app"],
                    },
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {
                                "type": "aux_pane",
                                "title": "Veriment Review",
                                "hideFloatingComposer": True,
                            }
                        ]
                    },
                },
            },
            {
                "name": "get_review_payload",
                "title": "Get Review Payload",
                "description": "App-only tool that returns the full Veriment review payload and saved draft/submission state.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "review_id": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "save_review_draft",
                "title": "Save Review Draft",
                "description": "App-only tool that persists in-progress user selections and notes eagerly.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "review_id": {"type": "string"},
                        "selections": {"type": "object"},
                        "other_text": {"type": "object"},
                        "notes": {"type": "string"},
                    },
                    "required": ["review_id"],
                    "additionalProperties": True,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "record_review_submission",
                "title": "Record Review Submission",
                "description": "App-only tool that persists finalized user decisions before posting back to chat.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "review_id": {"type": "string"},
                        "selections": {"type": "object"},
                        "other_text": {"type": "object"},
                        "notes": {"type": "string"},
                        "formatted_message": {"type": "string"},
                    },
                    "required": ["review_id"],
                    "additionalProperties": True,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "poll_live_status",
                "title": "Poll Live Workbench Status",
                "description": "App-only low-overhead poll returning live solver phase log, active 3D/2D slides, and setup gate state.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "since_seq": {"type": "integer"},
                    },
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "get_scene_data",
                "title": "Get 3D/2D Scene Asset",
                "description": "App-only on-demand loader for compact binary 3D mesh scenes or live 2D images.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scene_id": {"type": "string"},
                        "source": {"type": "string", "enum": ["auto", "live", "review"]},
                    },
                    "required": ["scene_id"],
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
            {
                "name": "set_live_control",
                "title": "Set Live Setup Gate Control",
                "description": "App-only control to toggle Pause-at-Setup or approve/abort a paused simulation setup.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "pause_at_setup": {"type": "boolean"},
                        "setup_action": {"type": "string"},
                        "setup_scene_id": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                "_meta": {"ui": {"visibility": ["app"]}},
            },
        ]

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        is_notification = req_id is None

        if method == "notifications/initialized" or method == "notifications/cancelled":
            return None

        def _ok(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def _err(code: int, message: str) -> Optional[Dict[str, Any]]:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

        if method == "initialize":
            req_proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
            return _ok(
                {
                    "protocolVersion": req_proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                }
            )

        if method == "ping":
            return _ok({})

        if method == "tools/list":
            return _ok({"tools": self._tools_list()})

        if method == "tools/call":
            name = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            if not isinstance(targs, dict):
                return _err(-32602, "Tool arguments must be an object")
            try:
                if name in ("open_review_summary", "open_review_pane"):
                    return _ok(self.tool_open_review_summary(targs))
                if name == "list_comments":
                    return _ok(self.tool_list_comments(targs))
                if name == "reply_to_comment":
                    return _ok(self.tool_reply_to_comment(targs))
                if name == "get_project_status":
                    return _ok(self.tool_get_project_status(targs))
                if name == "get_grade_summary":
                    return _ok(self.tool_get_grade_summary(targs))
                if name == "cad_find":
                    return _ok(self.tool_cad_find(targs))
                if name == "cad_used":
                    return _ok(self.tool_cad_used(targs))
                if name == "cad_locate_face":
                    return _ok(self.tool_cad_locate_face(targs))
                if name == "get_review_payload":
                    return _ok(self.tool_get_review_payload(targs))
                if name == "save_review_draft":
                    return _ok(self.tool_save_review_draft(targs))
                if name == "record_review_submission":
                    return _ok(self.tool_record_review_submission(targs))
                if name == "poll_live_status":
                    return _ok(self.tool_poll_live_status(targs))
                if name == "get_scene_data":
                    return _ok(self.tool_get_scene_data(targs))
                if name == "set_live_control":
                    return _ok(self.tool_set_live_control(targs))
                return _err(-32601, f"Unknown tool: {name}")
            except Exception as exc:
                return _ok(
                    {
                        "isError": True,
                        "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    }
                )

        if method == "resources/list":
            return _ok(
                {
                    "resources": [
                        {
                            "uri": UI_RESOURCE_URI,
                            "name": "Veriment Review Summary",
                            "description": "Self-contained interactive Veriment hardware design review & decision submission UI.",
                            "mimeType": UI_MIME_TYPE,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                }
            )

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri != UI_RESOURCE_URI:
                return _err(-32602, f"Unknown resource URI: {uri}")
            html_txt = build_review_app_html(standalone_payload=None)
            return _ok(
                {
                    "contents": [
                        {
                            "uri": UI_RESOURCE_URI,
                            "mimeType": UI_MIME_TYPE,
                            "text": html_txt,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                }
            )

        return _err(-32601, f"Method not found: {method}")


def run_stdio_server(data_dir: str | Path, *, live_dir: Optional[str | Path] = None) -> int:
    """Run line-delimited JSON-RPC 2.0 MCP loop cleanly on binary stdin/stdout."""
    server = ReviewMCPServer(data_dir=data_dir, live_dir=live_dir)
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    try:
        while True:
            raw_line = stdin_buf.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                stdout_buf.write((json.dumps(err_resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout_buf.flush()
                continue

            resp = server.handle_message(msg)
            if resp is not None:
                stdout_buf.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout_buf.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        return 0
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Veriment Review Summary MCP App server (stdio).")
    ap.add_argument(
        "--data-dir",
        default=str(Path.home() / ".veriment" / "review_mcp_data"),
        help="Persistent directory for review payloads, drafts, and submitted decisions.",
    )
    ap.add_argument(
        "--live-dir",
        default=None,
        help="Optional override directory for live solver scene streaming (defaults to VERIMENT_LIVE_DIR or ~/.veriment/live).",
    )
    args = ap.parse_args(argv)
    return run_stdio_server(args.data_dir, live_dir=args.live_dir)


if __name__ == "__main__":
    raise SystemExit(main())
