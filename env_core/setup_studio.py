"""Local First-Launch Preference Configurator & Interactive Feature Tour (`env_core.setup_studio`).

Serves a calm monochrome web UI (`http://127.0.0.1:8778/`) with zero external API calls.
Saves optional user preferences into the user's standalone personal workspace repo
(`~/.veriment/config.yaml` -> `<workspace>/profile.yaml`).
"""

from __future__ import annotations

from datetime import datetime, timezone
import http.server
import json
import mimetypes
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse
import webbrowser

from env_core.local_server import bind_local_server
from env_core.user_profile import (
    ENV_ROOT,
    build_setup_state,
    init_personal_workspace,
    install_personal_stack,
    load_profile,
    render_agent_brief,
    save_home_config,
    save_profile,
)

UI_THEME_CSS = Path(__file__).resolve().parent / "ui_theme.css"
SETUP_UI_HTML = Path(__file__).resolve().parent / "setup_ui.html"
DOCS_ASSETS_DIR = ENV_ROOT / "docs" / "assets"
BRANDS_ASSETS_DIR = DOCS_ASSETS_DIR / "brands"


def create_setup_handler():
    backend_cache: Dict[str, Any] = {}

    def _get_backends(refresh: bool = False) -> Dict[str, Any]:
        if refresh or not backend_cache:
            from env_core.backends import probe_backends

            backend_cache.clear()
            backend_cache.update({k: v.to_dict() for k, v in probe_backends().items()})
        return backend_cache

    class _SetupHandler(http.server.BaseHTTPRequestHandler):
        def _send_bytes(self, code: int, data: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self._send_bytes(code, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._send_bytes(200, SETUP_UI_HTML.read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/theme.css":
                self._send_bytes(200, UI_THEME_CSS.read_bytes(), "text/css; charset=utf-8")
                return
            if path.startswith("/docs_assets/brands/"):
                rel = path[len("/docs_assets/brands/") :].lstrip("/")
                if "/" in rel or "\\" in rel or ".." in rel:
                    self._send_json(403, {"error": "Invalid brand asset path"})
                    return
                fpath = (BRANDS_ASSETS_DIR / rel).resolve()
                if fpath.parent != BRANDS_ASSETS_DIR.resolve() or not fpath.is_file():
                    self._send_json(404, {"error": "Brand asset not found"})
                    return
                ext = fpath.suffix.lower()
                if ext == ".svg":
                    ctype = "image/svg+xml; charset=utf-8"
                elif ext == ".png":
                    ctype = "image/png"
                else:
                    ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                self._send_bytes(200, fpath.read_bytes(), ctype)
                return
            if path.startswith("/docs_assets/"):
                rel = path[len("/docs_assets/") :].lstrip("/")
                if "/" in rel or "\\" in rel or ".." in rel:
                    self._send_json(403, {"error": "Invalid asset path"})
                    return
                fpath = (DOCS_ASSETS_DIR / rel).resolve()
                if fpath.parent != DOCS_ASSETS_DIR.resolve() or not fpath.is_file():
                    self._send_json(404, {"error": "Asset not found"})
                    return
                ext = fpath.suffix.lower()
                if ext == ".svg":
                    ctype = "image/svg+xml; charset=utf-8"
                elif ext == ".png":
                    ctype = "image/png"
                else:
                    ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                self._send_bytes(200, fpath.read_bytes(), ctype)
                return
            if path == "/api/state":
                try:
                    self._send_json(200, build_setup_state(backends_cache=_get_backends()))
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return
            if path == "/api/export_brief":
                try:
                    brief = render_agent_brief(load_profile(), include_inventory=True)
                    self._send_json(200, {"brief": brief})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header"})
                return
            if length < 0 or length > 5 * 1024 * 1024:
                self._send_json(413, {"error": "Request body too large"})
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            if path == "/api/save":
                try:
                    prof = body.get("profile")
                    if not isinstance(prof, dict):
                        self._send_json(400, {"error": "Expected `profile` object"})
                        return
                    prev_prof = load_profile()
                    ws_dir = body.get("workspace_dir")
                    if ws_dir:
                        init_personal_workspace(ws_dir, init_git=True, link_as_active=True)
                    inv_dir = (prof.get("inventory") or {}).get("path") or None
                    if inv_dir:
                        save_home_config(
                            ws_dir or build_setup_state(backends_cache=_get_backends())["workspace_dir"],
                            inventory_dir=inv_dir,
                        )
                    now_iso = datetime.now(timezone.utc).isoformat()
                    prof["onboarding_completed"] = True
                    prof["updated_at"] = now_iso
                    prov = prof.setdefault("field_provenance", {})
                    if not isinstance(prov, dict):
                        prov = {}
                        prof["field_provenance"] = prov
                    for key in ("identity", "skills", "conventions", "collaboration", "software", "workspace_integrations", "vendors", "manufacturing", "inventory"):
                        if key in prof and prof.get(key) != prev_prof.get(key):
                            prov[key] = {"source": "user_set", "updated_at": now_iso}
                    saved_path = save_profile(prof, ensure_workspace=True)
                    self._send_json(200, {"saved_path": str(saved_path), "state": build_setup_state(backends_cache=_get_backends())})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if path == "/api/init_workspace":
                try:
                    ws_dir = body.get("workspace_dir") or None
                    res = init_personal_workspace(ws_dir, init_git=bool(body.get("init_git", True)), link_as_active=True)
                    self._send_json(200, {"workspace": res, "state": build_setup_state(backends_cache=_get_backends())})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if path == "/api/add_stack":
                try:
                    sid = str(body.get("stack_id") or "").strip()
                    res = install_personal_stack(sid)
                    self._send_json(200, {"stack": res, "state": build_setup_state(backends_cache=_get_backends(refresh=True))})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/init_inventory":
                try:
                    from inventory_core.store import init_inventory_repo

                    inv_path_raw = str(body.get("inventory_dir") or "").strip()
                    if not inv_path_raw:
                        inv_path = Path(build_setup_state(backends_cache=_get_backends())["workspace_dir"]) / "inventory"
                    else:
                        inv_path = Path(inv_path_raw).expanduser().resolve()
                    res = init_inventory_repo(
                        inv_path,
                        name=str(body.get("name") or "Shop Inventory"),
                        use_git_lfs=bool(body.get("use_git_lfs", False)),
                        part_number_scheme=str(body.get("part_number_scheme") or "none"),
                        init_git=True,
                    )
                    prof = load_profile()
                    prof["inventory"] = {
                        "enabled": True,
                        "path": str(inv_path),
                        "adapter": str(body.get("adapter") or "native_git"),
                    }
                    save_profile(prof)
                    save_home_config(build_setup_state(backends_cache=_get_backends())["workspace_dir"], inventory_dir=inv_path)
                    self._send_json(200, {"inventory": res, "state": build_setup_state(backends_cache=_get_backends())})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if path == "/api/export_brief":
                try:
                    prof = body.get("profile")
                    target_prof = prof if isinstance(prof, dict) else load_profile()
                    brief = render_agent_brief(target_prof, include_inventory=True)
                    self._send_json(200, {"brief": brief})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    return _SetupHandler


def launch_setup_studio(
    *,
    port: int = 8778,
    open_browser: bool = True,
    auto_port: bool = True,
    initial_tab: Optional[str] = None,
) -> None:
    """Launch the local Veriment Setup & Feature Tour web app."""
    handler_cls = create_setup_handler()
    httpd, bound_port, occupied_port = bind_local_server(
        "127.0.0.1",
        port,
        handler_cls,
        auto_port=auto_port,
        label="Veriment Setup Studio",
    )
    suffix = f"?tab={initial_tab}" if initial_tab else ""
    url = f"http://127.0.0.1:{bound_port}/{suffix}"
    print("\n=== Veriment Workspace Setup & Feature Tour ===")
    if occupied_port is not None:
        print(f"  [PORT GUARD] Port {occupied_port} was busy; using {bound_port}.")
    print(f"  Studio : {url}")
    print("  Notes  : Zero external API calls. Preferences save outside the Veriment repo.")
    print("  Press Ctrl+C to stop.\n")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Veriment Setup Studio.")
    finally:
        httpd.server_close()
