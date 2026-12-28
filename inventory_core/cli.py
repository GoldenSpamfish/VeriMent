"""Command-Line Interface for Standalone Photo-First Parts Inventory (`env-inventory`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Optional

from env_core.user_profile import load_home_config, load_profile, resolve_active_inventory_dir, save_home_config, save_profile
from inventory_core.elevation import approve_item_elevation, request_item_elevation
from inventory_core.housekeeping import apply_cleanup_decision, build_cleanup_queue
from inventory_core.ingest import apply_classification_proposal, ingest_photos, list_pending_work
from inventory_core.overlay import render_locator_breadcrumb
from inventory_core.part_numbers import assign_part_number, backfill_part_numbers
from inventory_core.store import InventoryStore, init_inventory_repo


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(errors="replace")
            except Exception:
                pass


def _resolve_repo(repo_arg: Optional[str]) -> Path:
    if repo_arg:
        return Path(repo_arg).expanduser().resolve()
    active = resolve_active_inventory_dir()
    if active:
        return active
    cfg = load_home_config()
    return Path(cfg["workspace_dir"]) / "inventory"


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(
        prog="env-inventory",
        description="Veriment Standalone Photo-First Parts Inventory & Visual Locator",
    )
    ap.add_argument("--repo", help="Path to standalone inventory Git repository")
    ap.add_argument("--port", type=int, default=8780, help="Local Inventory Studio port (default: 8780)")
    ap.add_argument("--lan", action="store_true", help="Bind 0.0.0.0 and show QR code for phone uploads over Wi-Fi")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open desktop browser")
    ap.add_argument("--strict-port", action="store_true", help="Fail immediately if --port is occupied")

    sub = ap.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", help="Initialize a standalone Git-managed inventory repo")
    p_init.add_argument("directory", help="Target directory outside Veriment")
    p_init.add_argument("--name", default="Shop Parts Inventory")
    p_init.add_argument("--git-lfs", action="store_true", help="Track photos/originals/ with Git LFS instead of ignoring")
    p_init.add_argument("--pn-scheme", default="none", choices=["none", "smart_structured", "sequential_plm", "custom_template"])
    p_init.add_argument("--no-git", action="store_true")

    p_ing = sub.add_parser("ingest", help="Ingest new phone photos or walkthrough videos (from paths or inbox/)")
    p_ing.add_argument("paths", nargs="*", help="Photo/video files or folders (omit to consume inbox/)")
    p_ing.add_argument("--followup", default=None, help="Attach ingested photo to follow-up/elevation ID")
    p_ing.add_argument("--location", default=None, help="Parent container location ID hint")
    p_ing.add_argument("--fps", type=float, default=1.0, help="Video sampling FPS (default: 1.0)")
    p_ing.add_argument("--max-keyframes", type=int, default=36, help="Max keyframes extracted per video (default: 36)")
    p_ing.add_argument("--json", action="store_true")

    p_pend = sub.add_parser("pending", help="List unclassified photo runs, follow-ups & submitted elevation photos")
    p_pend.add_argument("--json", action="store_true")

    p_prop = sub.add_parser("apply-proposal", help="Apply an agent JSON classification/elevation proposal")
    p_prop.add_argument("proposal_json", help="Path to proposal JSON file")
    p_prop.add_argument("--commit", action="store_true", help="Also create a local git commit")

    p_search = sub.add_parser("search", help="Search inventory items")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--policy", default=None)
    p_search.add_argument("--category", default=None)
    p_search.add_argument("--location", default=None)
    p_search.add_argument("--json", action="store_true")

    p_loc = sub.add_parser("locate", help="Render multi-step highlighted locator breadcrumb PNG for an item")
    p_loc.add_argument("item_or_query", help="Item ID or search query")
    p_loc.add_argument("--out-png", default=None)

    p_req_el = sub.add_parser("request-elevation", help="Request close-up SN/nameplate photo to elevate prototype_only -> known_cots")
    p_req_el.add_argument("item_id")
    p_req_el.add_argument("--prompt", default=None)
    p_req_el.add_argument("--out-png", default=None)

    p_prom = sub.add_parser("promote", help="Promote an item to verified known_cots")
    p_prom.add_argument("item_id")
    p_prom.add_argument("--mpn", required=True)
    p_prom.add_argument("--manufacturer", default="")
    p_prom.add_argument("--datasheet", default="")

    p_clean = sub.add_parser("cleanup", help="Run or act on data-driven shop housekeeping queue")
    p_clean.add_argument("--location", default=None)
    p_clean.add_argument("--decision", nargs=2, metavar=("ITEM_ID", "ACTION"), help="keep | donate_scrap | toss_recycle | elevate")
    p_clean.add_argument("--json", action="store_true")

    p_pn = sub.add_parser("number-parts", help="Backfill optional part numbers per inventory_manifest.yaml")
    p_pn.add_argument("--overwrite", action="store_true")

    sub.add_parser("brief", help="Print compact design-safe inventory summary")

    p_sync = sub.add_parser("sync", help="Import/export with external inventory adapters (csv_sheets, inventree, homebox)")
    p_sync.add_argument("direction", choices=["import", "export"])
    p_sync.add_argument("--adapter", required=True, help="csv_sheets | inventree | homebox")
    p_sync.add_argument("--path", required=True, help="CSV, XLSX, or JSON file path")
    p_sync.add_argument("--map", default=None, help="Optional JSON column-map preset or mapping dict")

    args = ap.parse_args(argv)

    if args.cmd == "init":
        res = init_inventory_repo(
            args.directory,
            name=args.name,
            use_git_lfs=args.git_lfs,
            part_number_scheme=args.pn_scheme,
            init_git=not args.no_git,
        )
        cfg = load_home_config()
        save_home_config(cfg["workspace_dir"], inventory_dir=res["repo_root"])
        prof = load_profile()
        prof["inventory"] = {"enabled": True, "path": res["repo_root"], "adapter": "native_git"}
        save_profile(prof)
        print(f"Initialized standalone inventory repo -> {res['repo_root']} (git={res['has_git']})")
        return 0

    if args.cmd is None:
        from inventory_core.studio import launch_inventory_studio

        repo_dir = _resolve_repo(args.repo)
        if not (repo_dir / "inventory_manifest.yaml").exists():
            init_inventory_repo(repo_dir, init_git=True)
        launch_inventory_studio(
            repo_dir,
            port=args.port,
            lan=args.lan,
            open_browser=not args.no_browser,
            auto_port=not args.strict_port,
        )
        return 0

    store = InventoryStore(_resolve_repo(args.repo))

    if args.cmd == "ingest":
        from inventory_core.ingest import VIDEO_EXTS, ingest_video

        paths = args.paths or []
        if len(paths) == 1 and Path(paths[0]).suffix.lower() in VIDEO_EXTS:
            res = ingest_video(
                store,
                paths[0],
                sample_fps=args.fps,
                max_keyframes=args.max_keyframes,
                attach_followup_id=args.followup,
                parent_location_id=args.location,
            )
        else:
            res = ingest_photos(
                store,
                paths or None,
                attach_followup_id=args.followup,
                parent_location_id=args.location,
            )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Ingested {res['ingested_count']} frame(s)/photo(s) -> run={res['run_id']} (skipped dupes: {len(res.get('skipped_duplicates') or [])})")
            if res.get("narration_audio"):
                print(f"  Narration audio: {store.root / res['narration_audio']}")
            for cs in res.get("contact_sheets") or []:
                print(f"  Contact sheet: {store.root / cs}")
        return 0

    if args.cmd == "pending":
        pend = list_pending_work(store)
        if args.json:
            print(json.dumps(pend, indent=2))
        else:
            print(f"Pending intake runs: {len(pend['pending_runs'])} | Open follow-ups: {len(pend['open_followups'])} | Submitted elevations: {len(pend['submitted_elevations'])}")
        return 0

    if args.cmd == "apply-proposal":
        res = apply_classification_proposal(store, args.proposal_json)
        if args.commit:
            store.optional_git_commit("Apply inventory classification proposal")
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "search":
        hits = store.search_items(args.query, policy=args.policy, category=args.category, location_id=args.location)
        if args.json:
            print(json.dumps([h.to_dict() for h in hits], indent=2))
        else:
            for h in hits:
                pn = f"[{h.part_number}] " if h.part_number else ""
                print(f"  {pn}{h.id}: {h.name} ({h.design_policy}) @ {store.format_location_path(h.location_id)}")
        return 0

    if args.cmd == "locate":
        target = store.items.get(args.item_or_query)
        if target is None:
            hits = store.search_items(args.item_or_query)
            if not hits:
                print(f"No item matching '{args.item_or_query}'.", file=sys.stderr)
                return 1
            target = hits[0]
        out_p = render_locator_breadcrumb(store, target.id, out_path=args.out_png)
        print(f"Locator PNG -> {out_p}")
        return 0

    if args.cmd == "request-elevation":
        res = request_item_elevation(store, args.item_id, custom_prompt=args.prompt, out_png=args.out_png)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "promote":
        item = approve_item_elevation(
            store,
            args.item_id,
            mpn=args.mpn,
            manufacturer=args.manufacturer,
            datasheet_url=args.datasheet,
        )
        print(f"Promoted {item.id} ({item.name}) -> {item.design_policy} [{item.mpn}]")
        return 0

    if args.cmd == "cleanup":
        if args.decision:
            iid, dec = args.decision
            res = apply_cleanup_decision(store, iid, dec)
            print(json.dumps(res, indent=2))
            return 0
        q = build_cleanup_queue(store, location_id=args.location)
        if args.json:
            print(json.dumps(q, indent=2))
        else:
            print(f"Housekeeping queue: {q['total_candidates']} candidate(s)")
            for c in q["candidates"][:15]:
                print(f"  [{c['score']:3d}] {c['item_id']}: {c['name']} ({c['suggested_action']}) — {c['rationale']}")
        return 0

    if args.cmd == "number-parts":
        updated = backfill_part_numbers(store, overwrite=args.overwrite)
        print(f"Assigned part numbers to {len(updated)} item(s).")
        return 0

    if args.cmd == "brief":
        s = store.summarize_design_safe_inventory()
        print(json.dumps(s, indent=2))
        return 0

    if args.cmd == "sync":
        from inventory_adapters import get_inventory_adapter

        ad = get_inventory_adapter(args.adapter)
        opts = json.loads(args.map) if (args.map and args.map.strip().startswith("{")) else ({"preset": args.map} if args.map else {})
        if args.direction == "import":
            imported = ad.import_items(args.path, opts)
            for loc in imported.get("locations", []):
                store.locations[loc.id] = loc
            for it in imported.get("items", []):
                assign_part_number(store, it, overwrite=False)
                store.items[it.id] = it
            store.save()
            print(f"Imported {len(imported.get('items', []))} item(s) via '{args.adapter}'.")
        else:
            res = ad.export_items(list(store.items.values()), list(store.locations.values()), args.path, opts)
            print(f"Exported via '{args.adapter}' -> {res['output_path']} ({res['count']} items)")
        return 0

    return 0
