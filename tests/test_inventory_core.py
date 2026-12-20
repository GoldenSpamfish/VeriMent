"""Tests for Standalone Photo-First Parts Inventory, COTS Elevation, Housekeeping, Part Numbers & Overlays."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from PIL import Image, ImageDraw

from inventory_core.elevation import approve_item_elevation, find_elevation_candidates, request_item_elevation
from inventory_core.housekeeping import apply_cleanup_decision, build_cleanup_queue, score_cleanup_candidate
from inventory_core.ingest import apply_classification_proposal, ingest_photos, list_pending_work
from inventory_core.overlay import render_locator_breadcrumb
from inventory_core.part_numbers import assign_part_number, backfill_part_numbers
from inventory_core.schema import BBox, DesignPolicy, ElevationStatus, InventoryItem, ItemLifecycle, LocationNode
from inventory_core.store import InventoryStore, init_inventory_repo


def _make_photo(path: Path, color: tuple[int, int, int], *, size: tuple[int, int] = (900, 650), exif_orient: int | None = None) -> Path:
    im = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(im)
    draw.rectangle([120, 120, 420, 380], fill=(230, 230, 235), outline=(40, 40, 45), width=4)
    draw.ellipse([500, 220, 740, 440], fill=(70, 75, 85), outline=(240, 240, 240), width=4)
    if exif_orient is not None:
        exif = im.getexif()
        exif[0x0112] = exif_orient
        im.save(path, format="JPEG", exif=exif)
    else:
        im.save(path, format="JPEG")
    return path


def test_repo_init_and_lfs_hygiene(tmp_path: Path) -> None:
    r_std = tmp_path / "inv_std"
    init_inventory_repo(r_std, use_git_lfs=False, init_git=True)
    gi_std = (r_std / ".gitignore").read_text(encoding="utf-8")
    assert "photos/originals/" in gi_std
    assert (r_std / "locations.yaml").exists()

    r_lfs = tmp_path / "inv_lfs"
    init_inventory_repo(r_lfs, use_git_lfs=True, init_git=False)
    ga_lfs = (r_lfs / ".gitattributes").read_text(encoding="utf-8")
    assert "filter=lfs" in ga_lfs


def test_photo_ingest_top_down_guardrail_and_locator_png(tmp_path: Path) -> None:
    repo = tmp_path / "inv"
    init_inventory_repo(repo, init_git=False)
    store = InventoryStore(repo)

    raw_dir = tmp_path / "phone_shots"
    raw_dir.mkdir()
    p_wall = _make_photo(raw_dir / "IMG_01_wall.jpg", (210, 212, 216), size=(2400, 1600), exif_orient=6)
    p_drawer = _make_photo(raw_dir / "IMG_02_drawer.jpg", (180, 185, 192), size=(1000, 750))
    p_dup = _make_photo(raw_dir / "IMG_02_drawer_copy.jpg", (180, 185, 192), size=(1000, 750))

    res = ingest_photos(store, [p_wall, p_drawer, p_dup])
    assert res["ingested_count"] == 2
    assert len(res["skipped_duplicates"]) == 1
    assert len(res["contact_sheets"]) == 1
    assert (repo / res["contact_sheets"][0]).exists()

    # Check web preview resized <= 1600px
    with Image.open(repo / res["photos"][0]["web_photo"]) as wim:
        assert max(wim.size) <= 1600

    pend = list_pending_work(store)
    assert len(pend["pending_runs"]) == 1

    wall_photo = res["photos"][0]["web_photo"]
    drawer_photo = res["photos"][1]["web_photo"]

    # Agent tries to classify an unmarked salvaged motor as known_cots WITHOUT MPN -> must auto-downgrade!
    proposal = {
        "run_id": res["run_id"],
        "locations": [
            {"id": "shop_wall", "name": "East Shop Wall", "kind": "wall", "overview_photo": wall_photo},
            {
                "id": "chest_drawer_2",
                "name": "Tool Chest Drawer 2",
                "kind": "drawer",
                "parent_id": "shop_wall",
                "parent_photo": wall_photo,
                "parent_bbox": {"x": 0.12, "y": 0.18, "w": 0.35, "h": 0.38},
                "overview_photo": drawer_photo,
            },
        ],
        "items": [
            {
                "id": "fast_m3_10",
                "name": "M3x10 SHCS",
                "category": "fastener",
                "location_id": "chest_drawer_2",
                "photo": drawer_photo,
                "bbox": {"x": 0.15, "y": 0.20, "w": 0.28, "h": 0.30},
                "design_policy": "design_default",
                "quantity_estimate": "plenty",
            },
            {
                "id": "salvaged_nema17",
                "name": "Mystery Stepper Motor",
                "category": "motor",
                "location_id": "chest_drawer_2",
                "photo": drawer_photo,
                "bbox": {"x": 0.52, "y": 0.30, "w": 0.26, "h": 0.35},
                "design_policy": "known_cots",
                "mpn": "",
            },
        ],
    }
    applied = apply_classification_proposal(store, proposal)
    assert "salvaged_nema17" in applied["safety_downgrades_to_prototype_only"]
    assert store.items["salvaged_nema17"].design_policy == DesignPolicy.PROTOTYPE_ONLY.value
    assert store.items["salvaged_nema17"].elevation_status == ElevationStatus.CANDIDATE.value
    assert list_pending_work(store)["pending_runs"] == []

    # Visual multi-step locator breadcrumb PNG
    loc_png = render_locator_breadcrumb(store, "fast_m3_10")
    assert loc_png.exists()
    with Image.open(loc_png) as lim:
        assert lim.width >= 600 and lim.height >= 300


def test_cooperative_cots_elevation_and_housekeeping(tmp_path: Path) -> None:
    repo = tmp_path / "inv"
    init_inventory_repo(repo, init_git=False)
    store = InventoryStore(repo)

    p_drawer = _make_photo(tmp_path / "drawer.jpg", (195, 198, 204))
    ing = ingest_photos(store, [p_drawer])
    d_photo = ing["photos"][0]["web_photo"]

    old_ts = (datetime.now(timezone.utc) - timedelta(days=240)).isoformat(timespec="seconds")
    store.locations["drawer_a"] = LocationNode(id="drawer_a", name="Drawer A", kind="drawer", overview_photo=d_photo)
    store.items["motor_1"] = InventoryItem(
        id="motor_1",
        name="Unlabeled NEMA17 Stepper",
        category="motor",
        location_id="drawer_a",
        photo=d_photo,
        bbox=BBox(0.15, 0.20, 0.30, 0.30),
        design_policy=DesignPolicy.PROTOTYPE_ONLY.value,
        estimated_replacement_usd=18.0,
    )
    store.items["junk_1"] = InventoryItem(
        id="junk_1",
        name="Mystery Bent Aluminum Bracket",
        category="misc",
        location_id="drawer_a",
        photo=d_photo,
        bbox=BBox(0.55, 0.30, 0.25, 0.25),
        design_policy=DesignPolicy.REFERENCE_ONLY.value,
        estimated_replacement_usd=3.0,
        bulk_level="bulky",
        times_used_in_projects=0,
        last_verified_at=old_ts,
    )
    store.items["safe_m3"] = InventoryItem(
        id="safe_m3",
        name="M3x12 SHCS",
        category="fastener",
        location_id="drawer_a",
        design_policy=DesignPolicy.DESIGN_DEFAULT.value,
        quantity=100,
    )
    store.save()

    # 1. Cooperative COTS elevation request -> overlay PNG -> photo attach -> promote
    cands = find_elevation_candidates(store)
    assert [c["item_id"] for c in cands] == ["motor_1"]

    req = request_item_elevation(store, "motor_1")
    assert Path(req["overlay_png"]).exists()
    assert store.items["motor_1"].elevation_status == ElevationStatus.REQUESTED.value

    sn_photo = _make_photo(tmp_path / "motor_sn.jpg", (220, 220, 220))
    ingest_photos(store, [sn_photo], attach_followup_id=req["followup_id"])
    assert store.items["motor_1"].elevation_status == ElevationStatus.PHOTO_SUBMITTED.value
    assert len(store.items["motor_1"].verification_photos) == 1

    promoted = approve_item_elevation(
        store,
        "motor_1",
        mpn="17HS4401S",
        manufacturer="StepperOnline",
        datasheet_url="https://example.org/17hs4401s.pdf",
    )
    assert promoted.design_policy == DesignPolicy.KNOWN_COTS.value
    assert promoted.elevation_status == ElevationStatus.PROMOTED.value
    assert store.followups[req["followup_id"]].status == "resolved"

    # 2. Housekeeping protects safe_m3 + promoted motor_1, flags junk_1 strongly
    assert score_cleanup_candidate(store.items["safe_m3"], store)["score"] == 0
    assert score_cleanup_candidate(store.items["motor_1"], store)["score"] == 0
    hk = build_cleanup_queue(store)
    assert hk["total_candidates"] == 1
    assert hk["candidates"][0]["item_id"] == "junk_1"
    assert hk["candidates"][0]["score"] >= 70
    assert "Reference" in hk["candidates"][0]["rationale"] or "reference-only" in hk["candidates"][0]["rationale"].lower()

    dec = apply_cleanup_decision(store, "junk_1", "toss_recycle", note="Bent beyond reuse")
    assert dec["decision"] == "toss_recycle"
    assert store.items["junk_1"].lifecycle == ItemLifecycle.DISPOSED.value
    assert build_cleanup_queue(store)["total_candidates"] == 0


def test_part_numbering_schemes(tmp_path: Path) -> None:
    repo = tmp_path / "inv_pn"
    init_inventory_repo(repo, part_number_scheme="smart_structured", init_git=False)
    store = InventoryStore(repo)
    store.items["a"] = InventoryItem(id="a", name="608-2RS Bearing", category="bearing", mpn="608-2RS")
    store.items["b"] = InventoryItem(id="b", name="M3x8 SHCS", category="fastener")
    backfill_part_numbers(store)
    assert store.items["a"].part_number == "BRG-608-2RS"
    assert store.items["b"].part_number.startswith("FAST-")

    # Sequential PLM scheme
    store.manifest["part_numbering"]["scheme"] = "sequential_plm"
    store.manifest["part_numbering"]["prefix"] = "VM"
    store.manifest["part_numbering"]["next_sequence"] = 100
    c = InventoryItem(id="c", name="JST XH 4P", category="connector")
    pn_c = assign_part_number(store, c)
    assert pn_c == "VM-000100"


def test_video_walkthrough_ingest_and_fastener_brief(tmp_path: Path, monkeypatch) -> None:
    import cv2
    import numpy as np
    from env_core.user_profile import init_personal_workspace, load_profile, render_agent_brief, set_profile_field

    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / ".veriment"))
    init_personal_workspace(tmp_path / "ws", init_git=False)
    set_profile_field(
        "conventions.fastener_preferences",
        {
            "preferred_standards": ["M3 SHCS (2.5 mm hex)", "M4 low-profile SHCS (2.5 mm hex)"],
            "single_driver_bit_mm": 2.5,
            "preferred_finishes": ["stainless_304"],
            "avoid_finishes": ["black_oxide"],
            "notes": "No black oxide screws (corrosion).",
        },
        source="user_set",
    )
    brief = render_agent_brief(load_profile(), include_inventory=False)
    assert "Fastener Rules" in brief
    assert "2.5 mm hex" in brief
    assert "black_oxide" in brief

    # Synthesize a 3-second MP4 with 3 visually distinct sharp scenes
    vid = tmp_path / "shop_tour.mp4"
    writer = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (480, 360))
    colors = [(220, 220, 225), (45, 50, 58), (160, 110, 75)]
    for s_idx, col in enumerate(colors):
        frame = np.full((360, 480, 3), col, dtype=np.uint8)
        cv2.rectangle(frame, (60 + s_idx * 40, 60), (260 + s_idx * 40, 280), (20, 20, 25), 5)
        cv2.putText(frame, f"SCENE {s_idx + 1}", (80, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
        for _ in range(10):
            writer.write(frame)
    writer.release()

    repo = tmp_path / "vid_inv"
    init_inventory_repo(repo, init_git=False)
    store = InventoryStore(repo)
    res = ingest_photos(store, [vid])
    assert res["kind"] == "video_walkthrough"
    assert res["ingested_count"] >= 2
    assert len(res["contact_sheets"]) == 1
    assert (repo / res["contact_sheets"][0]).exists()
    assert res["photos"][0]["timestamp_label"] == "00:00"
