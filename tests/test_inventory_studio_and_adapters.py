"""Tests for Inventory Studio HTTP API (Desktop + Mobile) and External Adapters (CSV/XLSX/InvenTree/Homebox)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import threading
import urllib.request

from PIL import Image

from env_core.local_server import bind_local_server
from inventory_adapters import get_inventory_adapter, list_inventory_adapters
from inventory_core.ingest import ingest_photos
from inventory_core.schema import BBox, DesignPolicy, InventoryItem, LocationNode
from inventory_core.store import InventoryStore, init_inventory_repo
from inventory_core.studio import create_inventory_handler


def test_inventory_studio_http_desktop_and_mobile_apis(tmp_path: Path) -> None:
    repo = tmp_path / "inv_ui"
    init_inventory_repo(repo, init_git=False)
    store = InventoryStore(repo)

    img_p = tmp_path / "bin.jpg"
    Image.new("RGB", (640, 480), (190, 194, 200)).save(img_p, format="JPEG")
    ing = ingest_photos(store, [img_p])
    wphoto = ing["photos"][0]["web_photo"]

    store.locations["shelf1"] = LocationNode(id="shelf1", name="Shelf 1", kind="shelf", overview_photo=wphoto)
    store.locations["bin1"] = LocationNode(
        id="bin1",
        name="Bin A",
        kind="bin_box",
        parent_id="shelf1",
        parent_photo=wphoto,
        parent_bbox=BBox(0.2, 0.2, 0.4, 0.4),
        overview_photo=wphoto,
    )
    store.items["motor_x"] = InventoryItem(
        id="motor_x",
        name="Spare BLDC Motor",
        category="motor",
        location_id="bin1",
        photo=wphoto,
        bbox=BBox(0.3, 0.3, 0.25, 0.25),
        design_policy=DesignPolicy.PROTOTYPE_ONLY.value,
    )
    store.items["scrap_1"] = InventoryItem(
        id="scrap_1",
        name="Broken Switch",
        category="misc",
        location_id="bin1",
        photo=wphoto,
        design_policy=DesignPolicy.REFERENCE_ONLY.value,
        estimated_replacement_usd=1.0,
    )
    store.save()

    handler = create_inventory_handler(store, mobile_url_fn=lambda: "http://192.168.1.50:8780/mobile")
    httpd, port, _ = bind_local_server("127.0.0.1", 0, handler, auto_port=False)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        for ep in ("/", "/mobile", "/theme.css", "/api/qr.svg", "/api/state", "/api/locate_png?item_id=motor_x", "/api/elevation_png?item_id=motor_x"):
            with urllib.request.urlopen(base + ep) as resp:
                assert resp.status == 200
                assert len(resp.read()) > 50

        # Request elevation -> upload mobile close-up -> approve promotion
        req1 = urllib.request.Request(
            base + "/api/elevation/request",
            data=json.dumps({"item_id": "motor_x"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        el_res = json.loads(urllib.request.urlopen(req1).read().decode("utf-8"))
        fu_id = el_res["elevation"]["followup_id"]

        b64 = base64.b64encode(img_p.read_bytes()).decode("ascii")
        req_up = urllib.request.Request(
            base + "/api/upload_photo",
            data=json.dumps({"filename": "sn.jpg", "data_base64": b64, "followup_id": fu_id}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        up_res = json.loads(urllib.request.urlopen(req_up).read().decode("utf-8"))
        assert up_res["ingest"]["ingested_count"] == 1

        req_ap = urllib.request.Request(
            base + "/api/elevation/approve",
            data=json.dumps({"item_id": "motor_x", "mpn": "EMAX-2205"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        ap_res = json.loads(urllib.request.urlopen(req_ap).read().decode("utf-8"))
        assert ap_res["item"]["design_policy"] == "known_cots"

        # Housekeeping action
        req_hk = urllib.request.Request(
            base + "/api/housekeeping/decide",
            data=json.dumps({"item_id": "scrap_1", "decision": "toss_recycle"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        hk_res = json.loads(urllib.request.urlopen(req_hk).read().decode("utf-8"))
        assert hk_res["result"]["decision"] == "toss_recycle"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_external_inventory_adapters_roundtrip(tmp_path: Path) -> None:
    registered = {a["adapter_id"] for a in list_inventory_adapters()}
    assert {"native_git", "csv_sheets", "inventree", "homebox"}.issubset(registered)

    locs = [LocationNode(id="shelf_a", name="Shelf A", kind="shelf")]
    items = [
        InventoryItem(
            id="it_1",
            part_number="FAST-M3",
            name="M3x10 SHCS",
            category="fastener",
            location_id="shelf_a",
            mpn="91290A115",
            manufacturer="McMaster-Carr",
            design_policy=DesignPolicy.DESIGN_DEFAULT.value,
            quantity=50.0,
        )
    ]

    # 1. CSV + XLSX (.xlsx openpyxl roundtrip for Excel / OneDrive)
    csv_ad = get_inventory_adapter("csv_sheets")
    csv_out = tmp_path / "inv.csv"
    csv_ad.export_items(items, locs, str(csv_out))
    imp_csv = csv_ad.import_items(str(csv_out))
    assert len(imp_csv["items"]) == 1 and imp_csv["items"][0].mpn == "91290A115"

    xlsx_out = tmp_path / "inv.xlsx"
    csv_ad.export_items(items, locs, str(xlsx_out))
    imp_xlsx = csv_ad.import_items(str(xlsx_out))
    assert len(imp_xlsx["items"]) == 1 and imp_xlsx["items"][0].name == "M3x10 SHCS"

    # 2. InvenTree JSON & CSV
    invt_ad = get_inventory_adapter("inventree")
    invt_json = tmp_path / "inventree.json"
    invt_ad.export_items(items, locs, str(invt_json))
    imp_invt = invt_ad.import_items(str(invt_json))
    assert len(imp_invt["items"]) == 1 and imp_invt["items"][0].part_number == "FAST-M3"

    # 3. Homebox JSON & CSV
    hb_ad = get_inventory_adapter("homebox")
    hb_json = tmp_path / "homebox.json"
    hb_ad.export_items(items, locs, str(hb_json))
    imp_hb = hb_ad.import_items(str(hb_json))
    assert len(imp_hb["items"]) == 1 and imp_hb["items"][0].mpn == "91290A115"
