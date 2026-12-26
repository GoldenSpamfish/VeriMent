"""Tests for Veriment Personal Workspace, Progressive Profile, Feature Tour Studio & Pure-Python QR."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.request

import cv2
import numpy as np
import yaml

from env_core.backends import probe_backends
from env_core.local_server import bind_local_server
from env_core.project_git import bootstrap_new_project
from env_core.qr_svg import encode_qr_matrix, render_qr_svg
from env_core.schema import DesignIR
from env_core.setup_studio import create_setup_handler
from env_core.user_profile import (
    build_tool_support_actions,
    default_profile,
    init_personal_workspace,
    install_personal_stack,
    load_profile,
    render_agent_brief,
    set_profile_field,
)
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode
from inventory_core.store import InventoryStore, init_inventory_repo
from solvers.software_stack_audit import load_compatibility_db


def test_default_solvers_and_single_step_agent_brief() -> None:
    dprof = default_profile()
    assert set(dprof["software"]["analysis_tools"]) >= {"calculix", "openfoam", "python_scipy"}
    assert dprof["collaboration"]["overall_mode"] == "decide_per_project"
    assert len(dprof["collaboration"]["area_autonomy"]) == 7
    assert all(v == "unset" for v in dprof["collaboration"]["area_autonomy"].values())

    brief_all = render_agent_brief(dprof, include_inventory=False)
    for needle in (
        "scripts\\setup.ps1",
        "scripts/setup.sh",
        "env-backends",
        "calculix-ccx",
        "Dockerfile.tier2",
        "openfoam-default",
        "simpleFoam",
        "project.domain_blueprint",
        "GoldenSpamfish/VeriMent",
        "Kickoff & First Project Conversation",
        "ask the user what they want to build",
        "aligning on core architecture",
        "autonomy and division of work",
        "Autonomy & Ownership:",
    ):
        assert needle in brief_all

    prof_ccx_only = default_profile()
    prof_ccx_only["software"]["analysis_tools"] = ["calculix", "python_scipy"]
    brief_ccx = render_agent_brief(prof_ccx_only, include_inventory=False)
    assert "calculix-ccx" in brief_ccx
    assert "Dockerfile.tier2" in brief_ccx
    assert "openfoam-default" not in brief_ccx
    assert "simpleFoam" not in brief_ccx

    prof_none = default_profile()
    prof_none["software"]["analysis_tools"] = ["python_scipy"]
    brief_none = render_agent_brief(prof_none, include_inventory=False)
    assert "scripts\\setup.ps1" in brief_none
    assert "Dockerfile.tier2" not in brief_none
    assert "calculix-ccx" not in brief_none
    assert "openfoam-default" not in brief_none
    assert "simpleFoam" not in brief_none


def test_personal_workspace_isolation_provenance_and_stacks(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))

    ws_dir = tmp_path / "my_personal_ws"
    res = init_personal_workspace(ws_dir, init_git=True, link_as_active=True)
    assert Path(res["profile_path"]).exists()
    assert (ws_dir / "software_stacks").is_dir()

    # User explicitly sets units -> agent_inferred MUST NOT clobber it unless force=True
    r1 = set_profile_field("conventions.units", "imperial", source="user_set")
    assert r1["updated"] is True
    r2 = set_profile_field("conventions.units", "metric", source="agent_inferred")
    assert r2["updated"] is False
    assert r2["reason"] == "locked_by_user_set"
    assert load_profile()["conventions"]["units"] == "imperial"

    # Unset field CAN be filled lazily by agent_inferred
    r3 = set_profile_field("vendors.preferred", ["mcmaster", "digikey"], source="agent_inferred")
    assert r3["updated"] is True
    assert load_profile()["vendors"]["preferred"] == ["mcmaster", "digikey"]

    # Default backends include Bambu Studio and hide ArduPilot SITL until personal stack added
    b_default = probe_backends()
    assert "bambu_studio" in b_default
    assert "ardupilot_sitl" not in b_default

    # Installing personal stack writes into personal workspace & loads cleanly in compatibility DB
    st_res = install_personal_stack("ardupilot")
    assert Path(st_res["installed_path"]).exists()
    b_with_ap = probe_backends()
    assert "ardupilot_sitl" in b_with_ap

    # Drop a custom personal controller YAML in personal software_stacks/ -> merges automatically
    custom_stack = ws_dir / "software_stacks" / "custom_bench.yaml"
    custom_stack.write_text(
        yaml.safe_dump({"controllers": {"custom_lab_board": {"name": "Custom Lab Controller"}}}),
        encoding="utf-8",
    )
    merged_db = load_compatibility_db()
    assert "custom_lab_board" in merged_db["controllers"]


def test_tool_support_actions_agent_brief_and_project_seeding(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))
    init_personal_workspace(tmp_path / "ws", init_git=False)
    set_profile_field("software.cad_primary", "solidcraft", source="user_set")
    set_profile_field("conventions.units", "metric", source="user_set")
    set_profile_field("identity.backgrounds", ["scientist", "maker"], source="user_set")

    # Link a standalone inventory repo with a Level 1 fastener
    inv_dir = tmp_path / "shop_inv"
    init_inventory_repo(inv_dir, init_git=False)
    store = InventoryStore(inv_dir)
    store.locations["drawer_1"] = LocationNode(id="drawer_1", name="Drawer 1", kind="drawer")
    store.items["m3_10"] = InventoryItem(
        id="m3_10",
        name="M3x10 SHCS Black Oxide",
        category="fastener",
        location_id="drawer_1",
        design_policy=DesignPolicy.DESIGN_DEFAULT.value,
        system_of_units="metric",
    )
    store.items["jst_crimper"] = InventoryItem(
        id="jst_crimper",
        name="Engineer PA-09 JST Crimper",
        category="tool",
        location_id="drawer_1",
        design_policy=DesignPolicy.KNOWN_COTS.value,
    )
    store.save()
    set_profile_field("inventory", {"enabled": True, "path": str(inv_dir), "adapter": "native_git"}, source="user_set")

    summary = store.summarize_design_safe_inventory()
    assert summary["tool_count"] == 1
    assert "Engineer PA-09 JST Crimper" in summary["tool_highlights"]

    brief = render_agent_brief(load_profile(), include_inventory=True)
    assert "M3x10 SHCS Black Oxide" in brief
    assert "Prototype-Only" in brief
    assert "Logged Shop Tools & Dies" in brief
    assert "Engineer PA-09 JST Crimper" in brief

    actions = build_tool_support_actions("onshape")
    assert "github.com/GoldenSpamfish/VeriMent/issues/new" in actions["github_issue_url"]
    assert "cad_adapters/CONTRIBUTING.md" in actions["agent_pr_prompt"]

    # env-init seeds gentle comment hints without breaking DesignIR
    proj_dir = tmp_path / "demo_proj"
    boot = bootstrap_new_project(proj_dir, name="Demo Rig", init_git=False)
    txt = Path(boot["manifest_path"]).read_text(encoding="utf-8")
    assert "Preferred units: metric" in txt
    design = DesignIR.load(boot["manifest_path"])
    assert design.project_id == "demo_rig"


def test_pure_python_qr_code_decodes_cleanly() -> None:
    detector = cv2.QRCodeDetector()
    for url in (
        "http://127.0.0.1:8780/mobile",
        "http://192.168.1.42:8780/mobile",
        "http://192.168.50.108:8780/mobile?followup=elev_stepper_01",
    ):
        svg = render_qr_svg(url)
        assert "<svg" in svg and "<rect" in svg
        mat = np.where(np.array(encode_qr_matrix(url)), 0, 255).astype(np.uint8)
        img = np.pad(np.repeat(np.repeat(mat, 8, axis=0), 8, axis=1), 32, constant_values=255)
        decoded, _, _ = detector.detectAndDecode(img)
        assert decoded == url


def test_setup_studio_http_api(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))
    init_personal_workspace(tmp_path / "ws", init_git=False)

    httpd, port, _ = bind_local_server("127.0.0.1", 0, create_setup_handler(), auto_port=False)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        for ep in (
            "/",
            "/theme.css",
            "/docs_assets/render_quadrinator_hero.png",
            "/docs_assets/render_autoscope_hero.png",
            "/docs_assets/render_squid_hero.png",
            "/docs_assets/render_squid_pdu_pcb.png",
            "/docs_assets/render_sim_frame_fea.png",
            "/docs_assets/render_sim_root_fea.png",
            "/docs_assets/render_sim_duct_cfd.png",
            "/docs_assets/render_sim_prop_cfd.png",
            "/docs_assets/render_sim_hull_cfd.png",
            "/docs_assets/showcase_pcb_routing.png",
            "/docs_assets/showcase_wiring_workbench.png",
            "/docs_assets/showcase_manual_plate.png",
            "/api/state",
        ):
            with urllib.request.urlopen(base + ep) as resp:
                assert resp.status == 200
                body = resp.read()
                assert len(body) > 100
                if ep == "/":
                    html_txt = body.decode("utf-8")
                    assert "themeToggle" not in html_txt
                    assert "toggleTheme" not in html_txt
                    assert "RELEASE 0.10 //" not in html_txt
                    assert "FINISH_PRESETS" not in html_txt
                    assert "hero-subj-btn" not in html_txt
                    assert "EX_VIEW_IDX" not in html_txt
                    assert "showcase-spec-row" not in html_txt
                    assert "How It Works" in html_txt
                    assert "Open-source hardware workflows for coding agents." in html_txt
                    assert "field-tested guardrails" in html_txt
                    assert "early alpha" in html_txt.lower()
                    assert 'class="hero-eyebrow' not in html_txt
                    assert 'class="alpha-kicker' not in html_txt
                    assert 'class="vm-kicker' not in html_txt
                    assert "openContributing" in html_txt
                    assert "openBuilds" in html_txt
                    assert "Built Hardware" in html_txt
                    assert "Configure Setup" in html_txt
                    assert "Learn more" in html_txt
                    assert "corp-menu-btn" in html_txt
                    assert "corp-mobile-drawer" in html_txt
                    assert "toggleMobileMenu" in html_txt
                if ep.endswith(".png"):
                    assert body[:8] == b"\x89PNG\r\n\x1a\n"
                    if ep in ("/docs_assets/render_sim_prop_cfd.png", "/docs_assets/render_sim_hull_cfd.png"):
                        from io import BytesIO
                        from PIL import Image
                        alpha = np.array(Image.open(BytesIO(body)).convert("RGBA"))[..., 3]
                        assert int(alpha.min()) == 0 and int(alpha.max()) == 255

        for sid in ("klipper", "grbl_linuxcnc"):
            req = urllib.request.Request(
                base + "/api/add_stack",
                data=json.dumps({"stack_id": sid}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                assert sid in payload["state"]["installed_personal_stacks"]
        merged_db = load_compatibility_db()
        assert "grbl_linuxcnc" in merged_db["firmwares"]

        st = json.loads(urllib.request.urlopen(base + "/api/state").read().decode("utf-8"))
        assert "version" in st

        # Catalog hygiene: zero overlap/duplication, categorized suppliers/outsourcing/software, 10 stacks
        cats = st["catalogs"]
        v_list = [v["id"] for v in cats["vendors"]]
        o_list = [o["id"] for o in cats["outsourcing_services"]]
        assert v_list and o_list
        assert len(v_list) == len(set(v_list))
        assert len(o_list) == len(set(o_list))
        assert not (set(v_list) & set(o_list))
        assert len(cats["software_categories"]) == 5
        assert len(cats["vendor_categories"]) == 4
        assert len(cats["outsourcing_categories"]) == 4
        assert len(cats["equipment_categories"]) >= 7
        assert len(cats["personal_stacks"]) == 10
        ide_ids = {s["id"] for s in cats["software"] if s.get("category") == "ide"}
        assert {"arduino_ide", "platformio", "vscode"}.issubset(ide_ids)

        asset_urls = set()
        forbidden_codenames = ("project squid", "quadrinator", "autoscope", "carrier pdu")
        forbidden_mpl = (
            "showcase_squid_blade_fea.png",
            "showcase_quadrinator_frame_fea.png",
            "showcase_quadrinator_cfd.png",
            "showcase_autoscope_fea.png",
            "showcase_pdu_emi.png",
            "showcase_pcb_em_si.png",
        )

        def _check_clean_copy(obj: dict) -> None:
            for k in ("kicker", "title", "category_label", "subtitle", "label", "caption", "hero_caption", "alt_caption", "headline"):
                txt = str(obj.get(k) or "").lower()
                for bad in forbidden_codenames:
                    assert bad not in txt, f"Project codename '{bad}' leaked in field {k}: {txt}"
            for sp in obj.get("specs") or []:
                txt = f"{sp.get('label', '')} {sp.get('value', '')}".lower()
                for bad in forbidden_codenames:
                    assert bad not in txt, f"Project codename '{bad}' leaked in spec: {txt}"

        for hs in st.get("hero_showcase") or []:
            _check_clean_copy(hs)
            asset_urls.add(hs["image"])

        ex_by_id = {e["id"]: e for e in st["tour_examples"]}
        for eid in ("squid", "quadrinator", "autoscope", "spine_pcb"):
            ex = ex_by_id[eid]
            _check_clean_copy(ex)
            assert ex.get("hero_image", "").startswith("/docs_assets/render_")
            assert ex.get("alt_image", "").startswith("/docs_assets/")
            assert ex.get("kicker") and "//" not in ex["kicker"]
            assert len(ex.get("specs") or []) >= 2
            assert len(ex.get("views") or []) >= 2
            asset_urls.add(ex["hero_image"])
            asset_urls.add(ex["alt_image"])
            for vw in ex["views"]:
                _check_clean_copy(vw)
                asset_urls.add(vw["image"])

        assert len(st.get("simulation_gallery") or []) >= 4
        for sg in st["simulation_gallery"]:
            _check_clean_copy(sg)
            asset_urls.add(sg["image"])
        cap = st.get("capability_tour") or {}
        for ch_key in ("multiphysics", "electronics", "documentation"):
            assert len(cap.get(ch_key) or []) >= 2
            for item in cap[ch_key]:
                _check_clean_copy(item)
                asset_urls.add(item["image"])

        assert len(st.get("landing_bands") or []) == 7
        for lb in st["landing_bands"]:
            _check_clean_copy(lb)
            assert "summary" in lb and lb["summary"]
            asset_urls.add(lb["image"])
            if lb.get("secondary_image"):
                asset_urls.add(lb["secondary_image"])

        fp_list = st.get("feature_pages") or []
        fp_ids = [p["id"] for p in fp_list]
        assert fp_ids == ["cad", "fea", "cfd", "electronics", "wiring", "manuals"]
        for page in fp_list:
            _check_clean_copy(page)
            assert len(page.get("sections") or []) >= 2
            for sec in page["sections"]:
                _check_clean_copy(sec)
                assert sec.get("title") and sec.get("summary")
                asset_urls.add(sec["image"])

        hiw_list = st.get("how_it_works") or []
        hiw_ids = [ch["id"] for ch in hiw_list]
        assert hiw_ids == ["cad_sim_loop", "electronics_e2e", "sourcing_inventory", "open_agent_ecosystem"]
        for ch in hiw_list:
            _check_clean_copy(ch)
            assert len(ch.get("steps") or []) == 3
            for st_step in ch["steps"]:
                _check_clean_copy(st_step)
                assert st_step.get("title") and st_step.get("body")
            for img in ch.get("images") or []:
                asset_urls.add(img)

        cg = st.get("contributing_guide") or {}
        _check_clean_copy(cg)
        assert len(cg.get("testing_tracks") or []) == 4
        assert len(cg.get("maturity_rows") or []) == 3
        assert len(cg.get("field_report_steps") or []) == 3
        assert "templates/field_report.md" in str(cg.get("field_report_prompt") or "")
        for tr in cg["testing_tracks"]:
            assert tr.get("title") and tr.get("body")
            _check_clean_copy({"title": tr["title"], "caption": tr["body"]})
        for mr in cg["maturity_rows"]:
            assert mr.get("tier") and mr.get("scope")
            _check_clean_copy({"title": mr["tier"], "caption": mr["scope"]})
        for fs in cg["field_report_steps"]:
            assert fs.get("title") and fs.get("body")
            _check_clean_copy({"title": fs["title"], "caption": fs["body"]})

        root_dir = Path(__file__).resolve().parents[1]
        assert (root_dir / "CONTRIBUTING.md").is_file()
        assert (root_dir / "templates" / "field_report.md").is_file()
        assert (root_dir / "community" / "field_reports" / "README.md").is_file()

        bh_list = st.get("built_hardware") or []
        assert len(bh_list) >= 1 and bh_list[0]["id"] == "autoscope"
        for bh in bh_list:
            for k in ("name", "tagline", "status", "summary", "hero_image"):
                assert bh.get(k), f"Missing {k} in built_hardware"
            assert len(bh.get("highlights") or []) >= 2
            assert len(bh.get("media") or []) >= 2
            bl = bh.get("build_log") or {}
            assert bl.get("title")
            assert len(bl.get("sections") or []) >= 3
            assert len(bl.get("veriment_upgrades") or []) >= 3
            bh_imgs = [bh["hero_image"], *[m["image"] for m in bh["media"]]]
            bh_imgs.extend(s["image"] for s in bl["sections"] if s.get("image"))
            for img_u in bh_imgs:
                assert img_u.startswith("/docs_assets/") and img_u.endswith((".png", ".jpg"))
                with urllib.request.urlopen(base + img_u) as resp:
                    assert resp.status == 200
                    hdr = resp.read(8)
                    if img_u.endswith(".png"):
                        assert hdr == b"\x89PNG\r\n\x1a\n"
                    else:
                        assert hdr[:3] == b"\xff\xd8\xff"

        for u in sorted(asset_urls):
            assert u.startswith("/docs_assets/") and u.endswith(".png")
            assert not any(mpl in u for mpl in forbidden_mpl), f"Matplotlib asset '{u}' found in showcase"
            assert "showcase_squid_cfd.png" not in u and "showcase_squid_prop_cfd.png" not in u, (
                f"Flat #121212 CFD asset '{u}' should use backgroundless render_sim_*_cfd.png"
            )
            with urllib.request.urlopen(base + u) as resp:
                assert resp.status == 200
                assert resp.read()[:8] == b"\x89PNG\r\n\x1a\n"

        # Every referenced brand logo across ecosystem & catalogs must serve 200 cleanly
        brand_urls = set()
        for item in st.get("ecosystem_logos") or []:
            if item.get("logo"):
                brand_urls.add(item["logo"])
        for ch in hiw_list:
            for item in ch.get("logos") or []:
                assert item.get("logo"), f"Missing logo in how_it_works {ch['id']}"
                brand_urls.add(item["logo"])
        for s in cats["software"]:
            assert s.get("logo"), f"Missing logo on software {s['id']}"
            brand_urls.add(s["logo"])
        for s in cats["personal_stacks"]:
            assert s.get("logo"), f"Missing logo on stack {s['id']}"
            brand_urls.add(s["logo"])
        for w in cats["workspace_integrations"]:
            assert w.get("logo"), f"Missing logo on doc hook {w['id']}"
            brand_urls.add(w["logo"])
        for vc in cats["vendor_categories"]:
            for v in vc["items"]:
                assert v.get("logo"), f"Missing logo on vendor {v['id']}"
                brand_urls.add(v["logo"])
        for oc in cats["outsourcing_categories"]:
            for o in oc["items"]:
                assert o.get("logo"), f"Missing logo on fabricator {o['id']}"
                brand_urls.add(o["logo"])
        for ec in cats["equipment_categories"]:
            for m in ec["machines"]:
                assert m.get("logo"), f"Missing logo on machine {m['id']}"
                brand_urls.add(m["logo"])

        for bu in sorted(brand_urls):
            assert bu.startswith("/docs_assets/brands/")
            with urllib.request.urlopen(base + bu) as resp:
                assert resp.status == 200
                raw = resp.read()
                if bu.endswith(".svg"):
                    assert "<svg" in raw.decode("utf-8", errors="ignore")
                else:
                    assert raw[:8] == b"\x89PNG\r\n\x1a\n"

        prof = st["profile"]
        prof["identity"]["display_name"] = "Test Engineer"
        prof["identity"]["bio"] = "Mechatronics engineer building submersibles and CNC automation rigs"
        prof["conventions"]["fastener_preferences"] = {
            "preferred_standards": ["M3 normal-profile SHCS (DIN 912, 2.5 mm hex)", "M4 low-profile SHCS (2.5 mm hex)"],
            "single_driver_bit_mm": 2.5,
            "preferred_finishes": ["stainless_304"],
            "avoid_finishes": ["black_oxide"],
            "notes": "Single 2.5 mm bit across M3/M4",
        }
        prof["conventions"]["engineering_preferences"] = {
            "mechanical": "Heat-set inserts on polymer seams",
            "electronics": "JST-GH and XT60 only",
            "manufacturing": "",
            "general": "Prefer COTS bearings",
        }
        prof["software"]["ide_primary"] = "platformio"
        prof["software"]["custom_by_category"] = {"ide": ["Keil Studio"], "cad": ["Plasticity"]}
        prof["vendors"]["custom_by_category"] = {"electronics_suppliers": ["TME Electronics"]}
        prof["manufacturing"]["outsourcing"] = {
            "preferred": ["sendcutsend", "jlcpcb"],
            "custom": ["Local Waterjet"],
            "custom_by_category": {"cnc_machining": ["Precision Swiss Shop"]},
            "bias": "lowest_cost",
        }
        prof["collaboration"] = {
            "overall_mode": "verify_only",
            "area_autonomy": {"mechanical_cad": "human_led", "simulation_dfm": "agent_led"},
            "notes": "Author primary CAD in Fusion; automate DFM and FEA checks",
        }
        save_req = urllib.request.Request(
            base + "/api/save",
            data=json.dumps({"profile": prof}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(save_req) as resp:
            saved = json.loads(resp.read().decode("utf-8"))
            saved_prof = saved["state"]["profile"]
            assert saved_prof["identity"]["display_name"] == "Test Engineer"
            assert "submersibles" in saved_prof["identity"]["bio"]
            assert saved_prof["onboarding_completed"] is True
            saved_fp = saved_prof["conventions"]["fastener_preferences"]
            assert saved_fp["single_driver_bit_mm"] == 2.5
            assert "black_oxide" in saved_fp["avoid_finishes"]
            assert saved_prof["conventions"]["engineering_preferences"]["mechanical"] == "Heat-set inserts on polymer seams"
            assert saved_prof["software"]["ide_primary"] == "platformio"
            assert saved_prof["software"]["custom_by_category"]["cad"] == ["Plasticity"]
            assert saved_prof["vendors"]["custom_by_category"]["electronics_suppliers"] == ["TME Electronics"]
            assert saved_prof["manufacturing"]["outsourcing"]["preferred"] == ["sendcutsend", "jlcpcb"]
            assert saved_prof["manufacturing"]["outsourcing"]["custom_by_category"]["cnc_machining"] == ["Precision Swiss Shop"]
            assert saved_prof["collaboration"]["overall_mode"] == "verify_only"
            assert saved_prof["collaboration"]["area_autonomy"]["mechanical_cad"] == "human_led"
            brief_txt = saved["state"]["agent_brief_preview"]
            assert "Background Bio:" in brief_txt and "CNC automation rigs" in brief_txt
            assert "Plasticity" in brief_txt and "TME Electronics" in brief_txt
            assert "Precision Swiss Shop" in brief_txt
            assert "Heat-set inserts on polymer seams" in brief_txt
            assert "IDE=platformio" in brief_txt
            assert "Local Waterjet" in brief_txt
            assert "Mechanical 3D CAD authoring" in brief_txt and "DFM audits, FEA & CFD" in brief_txt
            assert "Author primary CAD in Fusion" in brief_txt

        # Dynamic POST /api/export_brief evaluates un-saved profile edits without writing disk
        custom_prof = default_profile()
        custom_prof["software"]["analysis_tools"] = ["python_scipy"]
        custom_prof["conventions"]["units"] = "imperial"
        custom_prof["collaboration"] = {
            "overall_mode": "autonomous_drafts",
            "area_autonomy": {"wiring_harnesses": "agent_led"},
            "notes": "Draft harnesses first",
        }
        brief_req = urllib.request.Request(
            base + "/api/export_brief",
            data=json.dumps({"profile": custom_prof}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(brief_req) as resp:
            dyn = json.loads(resp.read().decode("utf-8"))
            assert "Units=imperial" in dyn["brief"]
            assert "Agent-led drafts between check-ins" in dyn["brief"]
            assert "Draft harnesses first" in dyn["brief"]
            assert "scripts\\setup.ps1" in dyn["brief"]
            assert "Dockerfile.tier2" not in dyn["brief"]
            assert "calculix-ccx" not in dyn["brief"]
            assert "openfoam-default" not in dyn["brief"]
        # Disk profile must remain unchanged
        assert load_profile()["conventions"]["units"] == "metric"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_static_site_github_pages_build(tmp_path: Path, monkeypatch) -> None:
    import importlib.util
    import re

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "build_site.py"
    spec = importlib.util.spec_from_file_location("veriment_build_site", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    build_static_site = mod.build_static_site

    # Populate a fake dirty local VERIMENT_HOME to ensure static export never leaks personal state
    dirty_home = tmp_path / "dirty_home"
    monkeypatch.setenv("VERIMENT_HOME", str(dirty_home))
    init_personal_workspace(dirty_home / "ws", init_git=False)
    set_profile_field("identity.display_name", "SECRET_LOCAL_ENGINEER", source="user_set")
    set_profile_field("identity.bio", "SECRET_BIO_LEAK_CHECK", source="user_set")

    out_dir = tmp_path / "_site"
    summary = build_static_site(out_dir)
    assert summary["asset_count"] > 10

    for rel in ("index.html", "tour.html", "demo/index.html", "theme.css", "state.json", ".nojekyll", "docs_assets/veriment_logo.svg"):
        assert (out_dir / rel).is_file(), f"Missing static build output: {rel}"

    state_txt = (out_dir / "state.json").read_text(encoding="utf-8")
    index_txt = (out_dir / "tour.html").read_text(encoding="utf-8")
    state_obj = json.loads(state_txt)

    assert state_obj["static_mode"] is True
    assert state_obj["backends"] == {}
    assert state_obj["workspace_initialized"] is False
    assert state_obj["active_inventory_dir"] == ""
    assert state_obj["agent_brief_preview"] == render_agent_brief(default_profile(), include_inventory=False)

    for forbidden in (
        "SECRET_LOCAL_ENGINEER",
        "SECRET_BIO_LEAK_CHECK",
        "C:\\Users\\",
        "C:/Users/",
        "C:\\Engineering\\",
        "C:/Engineering/",
        "ShopInventory",
        '"/docs_assets/',
        "'/docs_assets/",
        'href="/theme.css"',
    ):
        assert forbidden not in state_txt
        assert forbidden not in index_txt

    assert "window.VERIMENT_STATIC_MODE = true;" in index_txt
    assert "renderStaticAgentBrief" in index_txt

    referenced = set(re.findall(r"\./docs_assets/([A-Za-z0-9_./-]+)", state_txt + "\n" + index_txt))
    assert len(referenced) == summary["asset_count"]
    home = (out_dir / "index.html").read_text(encoding="utf-8")
    for rel in re.findall(r'(?:src|href)="((?:docs_assets|demo|tour)[^"#]*)"', home):
        assert (out_dir / rel).is_file(), rel
    for rel_asset in referenced:
        assert (out_dir / "docs_assets" / rel_asset).is_file(), f"Broken static asset ref: {rel_asset}"

