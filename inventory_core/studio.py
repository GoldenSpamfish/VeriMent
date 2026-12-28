"""Local Inventory Review, Visual Locator, COTS Elevation & Housekeeping Web Studio (`inventory_core.studio`).

Provides:
  - Desktop Workbench (`/`) using Veriment's calm monochrome UI + focal orange photo boxes
  - Mobile Shop Photo & Follow-Up Camera Page (`/mobile`) reachable over LAN via QR code
  - Zero external API calls; purely local deterministic Python + browser FileReader upload
"""

from __future__ import annotations

import base64
from http.cookies import SimpleCookie
import http.server
import json
import mimetypes
from pathlib import Path
import secrets
import threading
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse
import webbrowser

from env_core.local_server import bind_local_server, detect_lan_ip
from env_core.qr_svg import render_qr_svg
from inventory_adapters import list_inventory_adapters
from inventory_core.elevation import approve_item_elevation, enforce_known_cots_guardrail, find_elevation_candidates, request_item_elevation
from inventory_core.housekeeping import apply_cleanup_decision, build_cleanup_queue
from inventory_core.ingest import ingest_photos, list_pending_work
from inventory_core.overlay import render_elevation_overlay, render_locator_breadcrumb
from inventory_core.part_numbers import assign_part_number, backfill_part_numbers
from inventory_core.schema import (
    BBox,
    DesignPolicy,
    ElevationStatus,
    InventoryItem,
    ItemLifecycle,
    LocationNode,
    VALID_CATEGORIES,
    VALID_LOCATION_KINDS,
    slugify_id,
    utc_now_iso,
)
from inventory_core.store import InventoryStore

UI_THEME_CSS = Path(__file__).resolve().parent.parent / "env_core" / "ui_theme.css"
STUDIO_HTML = Path(__file__).resolve().parent / "studio_ui.html"
MOBILE_HTML = Path(__file__).resolve().parent / "mobile_ui.html"

MAX_POST_BYTES = 25 * 1024 * 1024  # 25 MB upload cap
_VALID_POLICIES = {p.value for p in DesignPolicy}
_VALID_CATEGORIES = set(VALID_CATEGORIES)
_VALID_LOC_KINDS = set(VALID_LOCATION_KINDS)
_VALID_LOC_CONF = {"verified", "photo_inferred", "possibly_moved"}
_VALID_BULK = {"tiny", "small", "medium", "bulky"}
_VALID_LIFECYCLE = {lc.value for lc in ItemLifecycle}


def build_inventory_state(
    store: InventoryStore,
    *,
    mobile_url: str = "",
    reload: bool = True,
) -> Dict[str, Any]:
    if reload:
        store.reload()
    items_out = []
    for it in sorted(store.items.values(), key=lambda x: x.name.lower()):
        d = it.to_dict()
        d["location_path"] = store.format_location_path(it.location_id)
        d["staleness_warning"] = store.staleness_warning(it)
        d["staleness_days"] = store.staleness_days(it.last_verified_at)
        items_out.append(d)

    locs_out = [store.locations[k].to_dict() for k in sorted(store.locations)]
    pending = list_pending_work(store)
    elevation_candidates = find_elevation_candidates(store)
    cleanup = build_cleanup_queue(store)
    summary = store.summarize_design_safe_inventory()

    return {
        "repo_root": str(store.root),
        "manifest": store.manifest,
        "summary": summary,
        "locations": locs_out,
        "items": items_out,
        "followups": pending["open_followups"],
        "pending_runs": pending["pending_runs"],
        "submitted_elevations": pending["submitted_elevations"],
        "elevation_candidates": elevation_candidates,
        "housekeeping": cleanup,
        "adapters": list_inventory_adapters(),
        "mobile_url": mobile_url,
    }


def create_inventory_handler(
    store: InventoryStore,
    *,
    mobile_url_fn=lambda: "",
    lan_token: Optional[str] = None,
):
    lock = threading.Lock()

    class _InventoryHandler(http.server.BaseHTTPRequestHandler):
        def _send_bytes(
            self,
            code: int,
            data: bytes,
            ctype: str,
            *,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            self._send_bytes(code, json.dumps(payload, indent=2).encode("utf-8"), "application/json; charset=utf-8")

        def _is_loopback_client(self) -> bool:
            addr = (self.client_address[0] if self.client_address else "") or ""
            return addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _extract_request_token(self, qs: Dict[str, list[str]]) -> str:
            tok = (qs.get("token") or [""])[0].strip()
            if tok:
                return tok
            hdr = str(self.headers.get("X-Veriment-Token") or "").strip()
            if hdr:
                return hdr
            auth = str(self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            cookie_raw = self.headers.get("Cookie")
            if cookie_raw:
                c = SimpleCookie()
                try:
                    c.load(cookie_raw)
                    if "veriment_inv_token" in c:
                        return c["veriment_inv_token"].value.strip()
                except Exception:
                    pass
            return ""

        def _check_lan_auth(self, qs: Dict[str, list[str]]) -> bool:
            if not lan_token:
                return True
            if self._is_loopback_client():
                return True
            provided = self._extract_request_token(qs)
            return bool(provided) and secrets.compare_digest(provided, lan_token)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                hdrs: Dict[str, str] = {}
                if lan_token and (self._is_loopback_client() or secrets.compare_digest((qs.get("token") or [""])[0], lan_token)):
                    hdrs["Set-Cookie"] = f"veriment_inv_token={lan_token}; Path=/; HttpOnly; SameSite=Strict"
                self._send_bytes(200, STUDIO_HTML.read_bytes(), "text/html; charset=utf-8", extra_headers=hdrs)
                return
            if path == "/mobile":
                hdrs = {}
                q_tok = (qs.get("token") or [""])[0].strip()
                if lan_token and (self._is_loopback_client() or (q_tok and secrets.compare_digest(q_tok, lan_token))):
                    hdrs["Set-Cookie"] = f"veriment_inv_token={lan_token}; Path=/; HttpOnly; SameSite=Strict"
                self._send_bytes(200, MOBILE_HTML.read_bytes(), "text/html; charset=utf-8", extra_headers=hdrs)
                return
            if path == "/theme.css":
                self._send_bytes(200, UI_THEME_CSS.read_bytes(), "text/css; charset=utf-8")
                return
            if path == "/api/qr.svg":
                murl = mobile_url_fn()
                svg = render_qr_svg(murl or "http://127.0.0.1:8780/mobile")
                self._send_bytes(200, svg.encode("utf-8"), "image/svg+xml; charset=utf-8")
                return
            if path == "/api/state":
                with lock:
                    self._send_json(200, build_inventory_state(store, mobile_url=mobile_url_fn()))
                return
            if path == "/api/locate_png":
                iid = (qs.get("item_id") or [""])[0]
                with lock:
                    store.reload()
                    if not iid or iid not in store.items:
                        self._send_json(404, {"error": f"Unknown item_id '{iid}'"})
                        return
                    out_p = render_locator_breadcrumb(store, iid)
                    png_bytes = out_p.read_bytes()
                self._send_bytes(200, png_bytes, "image/png")
                return
            if path == "/api/elevation_png":
                iid = (qs.get("item_id") or [""])[0]
                with lock:
                    store.reload()
                    if not iid or iid not in store.items:
                        self._send_json(404, {"error": f"Unknown item_id '{iid}'"})
                        return
                    it = store.items[iid]
                    prompt = it.elevation_prompt or f"Hold up {it.name} and photograph nameplate / SN."
                    out_p = render_elevation_overlay(store, iid, prompt)
                    png_bytes = out_p.read_bytes()
                self._send_bytes(200, png_bytes, "image/png")
                return
            if path.startswith("/repo_file/"):
                rel = unquote(path[len("/repo_file/") :]).lstrip("/")
                target = (store.root / rel).resolve()
                try:
                    target.relative_to(store.root.resolve())
                except ValueError:
                    self._send_json(403, {"error": "Forbidden path"})
                    return
                if not target.is_file():
                    self._send_json(404, {"error": "File not found"})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                self._send_bytes(200, target.read_bytes(), ctype)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if not self._check_lan_auth(qs):
                self._send_json(401, {"error": "Unauthorized: LAN session token required (open via QR URL or pass X-Veriment-Token)."})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header"})
                return
            if length < 0:
                self._send_json(400, {"error": "Negative Content-Length header"})
                return
            if length > MAX_POST_BYTES:
                self._send_json(413, {"error": f"Request body exceeds {MAX_POST_BYTES // (1024 * 1024)} MB limit"})
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            with lock:
                store.reload()

                if path == "/api/item/create":
                    name = str(body.get("name") or "").strip()
                    if not name:
                        self._send_json(400, {"error": "Field 'name' is required."})
                        return
                    cat = str(body.get("category") or "misc").strip().lower()
                    if cat not in _VALID_CATEGORIES:
                        self._send_json(400, {"error": f"Invalid category {cat!r}. Valid: {sorted(_VALID_CATEGORIES)}"})
                        return
                    pol = str(body.get("design_policy") or DesignPolicy.PROTOTYPE_ONLY.value).strip().lower()
                    if pol not in _VALID_POLICIES:
                        self._send_json(400, {"error": f"Invalid design_policy {pol!r}. Valid: {sorted(_VALID_POLICIES)}"})
                        return
                    try:
                        qty_val = float(body["quantity"]) if body.get("quantity") not in (None, "") else None
                        usd_val = float(body["estimated_replacement_usd"]) if body.get("estimated_replacement_usd") not in (None, "") else None
                    except (ValueError, TypeError) as exc:
                        self._send_json(400, {"error": f"Invalid numeric field: {exc}"})
                        return
                    raw_id = str(body.get("id") or "").strip()
                    iid = slugify_id(raw_id or name, "item")
                    if iid in store.items:
                        idx = 2
                        while f"{iid}_{idx}" in store.items:
                            idx += 1
                        iid = f"{iid}_{idx}"
                    it = InventoryItem(
                        id=iid,
                        name=name,
                        category=cat,
                        location_id=body.get("location_id") or None,
                        part_number=str(body.get("part_number") or ""),
                        system_of_units=str(body.get("system_of_units") or "metric"),
                        mpn=str(body.get("mpn") or ""),
                        manufacturer=str(body.get("manufacturer") or ""),
                        datasheet_url=str(body.get("datasheet_url") or ""),
                        design_policy=pol,
                        quantity=qty_val,
                        quantity_estimate=str(body.get("quantity_estimate") or ("exact" if qty_val is not None else "unknown")),
                        estimated_replacement_usd=usd_val,
                        notes=str(body.get("notes") or ""),
                    )
                    enforce_known_cots_guardrail(it)
                    assign_part_number(store, it, overwrite=False)
                    store.items[it.id] = it
                    store.save()
                    self._send_json(200, {"item": it.to_dict(), "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/item/delete":
                    iid = str(body.get("id") or "")
                    if iid not in store.items:
                        self._send_json(404, {"error": f"Unknown item '{iid}'"})
                        return
                    del store.items[iid]
                    store.save()
                    self._send_json(200, {"deleted": iid, "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/item/update":
                    iid = str(body.get("id") or "")
                    it = store.items.get(iid)
                    if it is None:
                        self._send_json(404, {"error": f"Unknown item '{iid}'"})
                        return
                    if "category" in body and str(body["category"]).strip().lower() not in _VALID_CATEGORIES:
                        self._send_json(400, {"error": f"Invalid category {body['category']!r}"})
                        return
                    if "design_policy" in body and str(body["design_policy"]).strip().lower() not in _VALID_POLICIES:
                        self._send_json(400, {"error": f"Invalid design_policy {body['design_policy']!r}"})
                        return
                    if "location_confidence" in body and str(body["location_confidence"]).strip().lower() not in _VALID_LOC_CONF:
                        self._send_json(400, {"error": f"Invalid location_confidence {body['location_confidence']!r}"})
                        return
                    if "bulk_level" in body and str(body["bulk_level"]).strip().lower() not in _VALID_BULK:
                        self._send_json(400, {"error": f"Invalid bulk_level {body['bulk_level']!r}"})
                        return
                    if "lifecycle" in body and str(body["lifecycle"]).strip().lower() not in _VALID_LIFECYCLE:
                        self._send_json(400, {"error": f"Invalid lifecycle {body['lifecycle']!r}"})
                        return
                    try:
                        qty_val = float(body["quantity"]) if "quantity" in body and body["quantity"] not in (None, "") else None
                        usd_val = (
                            float(body["estimated_replacement_usd"])
                            if "estimated_replacement_usd" in body and body["estimated_replacement_usd"] not in (None, "")
                            else None
                        )
                    except (ValueError, TypeError) as exc:
                        self._send_json(400, {"error": f"Invalid numeric field: {exc}"})
                        return
                    for fld in ("name", "category", "location_id", "part_number", "system_of_units", "mpn", "manufacturer", "datasheet_url", "design_policy", "quantity_estimate", "location_confidence", "bulk_level", "lifecycle", "notes"):
                        if fld in body:
                            setattr(it, fld, body[fld])
                    if "quantity" in body:
                        it.quantity = qty_val
                    if "estimated_replacement_usd" in body:
                        it.estimated_replacement_usd = usd_val
                    if "bbox" in body:
                        try:
                            it.bbox = BBox.from_any(body["bbox"])
                        except (ValueError, TypeError) as exc:
                            self._send_json(400, {"error": f"Invalid bbox: {exc}"})
                            return
                    if "tags" in body and isinstance(body["tags"], list):
                        it.tags = [str(t) for t in body["tags"]]
                    if body.get("mark_verified"):
                        it.location_confidence = "verified"
                        it.last_verified_at = utc_now_iso()
                    assign_part_number(store, it, overwrite=False)
                    store.save()
                    self._send_json(200, {"item": it.to_dict(), "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/location/create":
                    name = str(body.get("name") or "").strip()
                    if not name:
                        self._send_json(400, {"error": "Field 'name' is required."})
                        return
                    kind = str(body.get("kind") or "bin_box").strip().lower()
                    if kind not in _VALID_LOC_KINDS:
                        self._send_json(400, {"error": f"Invalid location kind {kind!r}. Valid: {sorted(_VALID_LOC_KINDS)}"})
                        return
                    raw_id = str(body.get("id") or "").strip()
                    lid = slugify_id(raw_id or name, "loc")
                    if lid in store.locations:
                        idx = 2
                        while f"{lid}_{idx}" in store.locations:
                            idx += 1
                        lid = f"{lid}_{idx}"
                    loc = LocationNode(
                        id=lid,
                        name=name,
                        kind=kind,
                        parent_id=body.get("parent_id") or None,
                        notes=str(body.get("notes") or ""),
                    )
                    store.locations[loc.id] = loc
                    store.save()
                    self._send_json(200, {"location": loc.to_dict(), "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/location/update":
                    lid = str(body.get("id") or "")
                    loc = store.locations.get(lid)
                    if loc is None:
                        self._send_json(404, {"error": f"Unknown location '{lid}'"})
                        return
                    if "kind" in body and str(body["kind"]).strip().lower() not in _VALID_LOC_KINDS:
                        self._send_json(400, {"error": f"Invalid location kind {body['kind']!r}"})
                        return
                    for fld in ("name", "kind", "parent_id", "notes"):
                        if fld in body:
                            setattr(loc, fld, body[fld])
                    if "parent_bbox" in body:
                        try:
                            loc.parent_bbox = BBox.from_any(body["parent_bbox"])
                        except (ValueError, TypeError) as exc:
                            self._send_json(400, {"error": f"Invalid parent_bbox: {exc}"})
                            return
                    loc.last_verified_at = utc_now_iso()
                    store.save()
                    self._send_json(200, {"location": loc.to_dict(), "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/elevation/request":
                    iid = str(body.get("item_id") or "")
                    try:
                        res = request_item_elevation(store, iid, custom_prompt=body.get("prompt"))
                    except KeyError as exc:
                        self._send_json(404, {"error": str(exc)})
                        return
                    self._send_json(200, {"elevation": res, "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/elevation/approve":
                    iid = str(body.get("item_id") or "")
                    try:
                        it = approve_item_elevation(
                            store,
                            iid,
                            mpn=str(body.get("mpn") or ""),
                            manufacturer=str(body.get("manufacturer") or ""),
                            datasheet_url=str(body.get("datasheet_url") or ""),
                            key_specs=body.get("key_specs") or None,
                            name=body.get("name") or None,
                        )
                    except (KeyError, ValueError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, {"item": it.to_dict(), "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/housekeeping/decide":
                    iid = str(body.get("item_id") or "")
                    dec = str(body.get("decision") or "")
                    try:
                        res = apply_cleanup_decision(store, iid, dec, note=str(body.get("note") or ""))
                    except (KeyError, ValueError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, {"result": res, "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/upload_photo":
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
                    ext = Path(fname).suffix.lower() or ".jpg"
                    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"):
                        ext = ".jpg"
                    inbox_file = store.root / "inbox" / f"{slugify_id(Path(fname).stem, 'upload')}{ext}"
                    inbox_file.parent.mkdir(parents=True, exist_ok=True)
                    inbox_file.write_bytes(raw_img)
                    res = ingest_photos(
                        store,
                        [inbox_file],
                        attach_followup_id=body.get("followup_id") or None,
                        parent_location_id=body.get("location_id") or None,
                    )
                    self._send_json(200, {"ingest": res, "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/settings/part_numbering":
                    scheme = str(body.get("scheme") or "none")
                    prefix = str(body.get("prefix") or "PN")
                    store.manifest.setdefault("part_numbering", {})["scheme"] = scheme
                    store.manifest["part_numbering"]["prefix"] = prefix
                    store.save()
                    if body.get("backfill"):
                        backfill_part_numbers(store, overwrite=bool(body.get("overwrite", False)))
                    self._send_json(200, {"state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

                if path == "/api/git_commit":
                    msg = str(body.get("message") or "Update shop parts inventory")
                    res = store.optional_git_commit(msg)
                    self._send_json(200, {"git": res, "state": build_inventory_state(store, mobile_url=mobile_url_fn(), reload=False)})
                    return

            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    return _InventoryHandler


def launch_inventory_studio(
    repo_dir: Path,
    *,
    port: int = 8780,
    lan: bool = False,
    open_browser: bool = True,
    auto_port: bool = True,
) -> None:
    """Start the local Inventory Studio (+ optional LAN mobile photo upload URL)."""
    store = InventoryStore(repo_dir)
    bind_host = "0.0.0.0" if lan else "127.0.0.1"
    lan_ip = detect_lan_ip() if lan else "127.0.0.1"
    lan_token = secrets.token_urlsafe(18) if lan else None
    bound_holder = {"port": port}

    def _mobile_url() -> str:
        base = f"http://{lan_ip}:{bound_holder['port']}/mobile"
        return f"{base}?token={lan_token}" if lan_token else base

    handler_cls = create_inventory_handler(store, mobile_url_fn=_mobile_url, lan_token=lan_token)
    httpd, bound_port, occupied = bind_local_server(
        bind_host,
        port,
        handler_cls,
        auto_port=auto_port,
        label="Veriment Inventory Studio",
    )
    bound_holder["port"] = bound_port
    local_url = f"http://127.0.0.1:{bound_port}/"
    print("\n=== Veriment Shop Parts Inventory Studio ===")
    if occupied is not None:
        print(f"  [PORT GUARD] Port {occupied} was busy; using {bound_port}.")
    print(f"  Inventory Repo : {store.root}")
    print(f"  Desktop Studio : {local_url}")
    if lan:
        print(f"  Phone Camera   : {_mobile_url()}  (open or scan QR inside Intake & Sync tab)")
    else:
        print("  Tip            : Re-run with `--lan` to snap & upload photos straight from your phone.")
    print("  Press Ctrl+C to stop.\n")

    if open_browser:
        webbrowser.open(local_url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Inventory Studio.")
    finally:
        httpd.server_close()
