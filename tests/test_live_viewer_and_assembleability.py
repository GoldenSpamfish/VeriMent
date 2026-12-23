"""Regression tests for VeriMent Live 3D+2D Workbench (`env_core.live_viewer`, `review_mcp_server`)
and Tool-Aware Assembleability / Wire-Routing / Torque Checker (`env_core.assembleability`).
"""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time

import numpy as np
from PIL import Image
import pytest
import trimesh

from env_core.assembleability import (
    audit_assembleability_fast,
    audit_bonding_and_pours,
    audit_fastener_assembleability,
    audit_heatset_and_press,
    audit_wire_routing,
    build_assembleability_scene,
    build_assembly_replay_scene,
    recommend_fastener_torque,
)
from env_core.live_viewer import (
    SCENE_SCHEMA,
    LiveSessionHub,
    build_cad_scene,
    build_cfd_scene,
    build_cnc_dfm_scene,
    build_fdm_dfm_scene,
    build_fea_scene,
)
from env_core.review_mcp_server import ReviewMCPServer, UI_RESOURCE_URI


def test_live_viewer_3d_scene_builders_and_hub_polling(tmp_path: Path) -> None:
    """Verify all 3D scene builders emit compact valid schemas and LiveSessionHub streams atomically."""
    # Cantilever L-part: foot on Z=0 + overhanging roof at Z=30 mm
    post = trimesh.creation.box(extents=[10.0, 10.0, 30.0])
    post.apply_translation([-15.0, 0.0, 15.0])
    roof = trimesh.creation.box(extents=[40.0, 24.0, 6.0])
    roof.apply_translation([0.0, 0.0, 33.0])
    part = trimesh.util.concatenate([post, roof])

    cad_sc = build_cad_scene({"Bracket": part}, bed_size_xy=(256.0, 256.0))
    assert cad_sc["schema"] == SCENE_SCHEMA
    assert cad_sc["bodies"][0]["positions_b64"]
    assert cad_sc["setup"]["bed_plate"]["size_x"] == 256.0

    # FEA scene with surface triangles, Von Mises stress, displacement, fixed BC, and force arrow
    coords = np.asarray(part.vertices, dtype=np.float32)
    tris = np.asarray(part.faces, dtype=np.int64)
    vm = np.linspace(1.0, 24.0, len(coords), dtype=np.float32)
    disp = np.zeros_like(coords)
    disp[:, 2] = -0.35 * (coords[:, 0] - coords[:, 0].min()) / 40.0
    fixed_idx = np.flatnonzero(coords[:, 2] < 1.0)
    fea_sc = build_fea_scene(
        scene_id="fea_bracket",
        title="Bracket FEA",
        coords=coords,
        surf_tris=tris,
        fixed_idx=fixed_idx,
        vm_mpa=vm,
        disp_mm=disp,
        load_arrows=[{"origin": [18.0, 0.0, 36.0], "dir": [0.0, 0.0, -1.0], "label": "80 N"}],
        hotspots=[{"xyz_mm": [-10.0, 0.0, 30.0], "vm_MPa": 24.0}],
        fdm_z_axis=True,
    )
    assert fea_sc["kind"] == "fea"
    assert fea_sc["bodies"][0]["result_field"]["name"] == "Von Mises Stress"
    assert fea_sc["bodies"][0]["disp_b64"]
    assert len(fea_sc["setup"]["arrows"]) == 1
    assert len(fea_sc["setup"]["markers"]) == 1
    assert "triad" in fea_sc["setup"]

    # FDM printability scene detects flat ceiling on the overhanging roof
    fdm_sc = build_fdm_dfm_scene(part, scene_id="fdm_bracket", part_name="Bracket")
    hl_ids = {h["id"] for h in fdm_sc["bodies"][0]["face_highlights"]}
    assert "flat_ceilings" in hl_ids
    assert fdm_sc["setup"]["bed_plate"]["size_x"] >= 256.0

    # CNC scene emits billet stock box + numbered setup tool arrows
    cnc_sc = build_cnc_dfm_scene(part, scene_id="cnc_bracket", part_name="Bracket", setups=["+Z", "-Z"])
    assert len(cnc_sc["setup"]["boxes"]) == 1
    assert len(cnc_sc["setup"]["arrows"]) == 2

    # CFD scene emits domain box + 3 inlet velocity arrows
    cfd_sc = build_cfd_scene(
        part,
        scene_id="cfd_bracket",
        domain_min=[-100, -80, -60],
        domain_max=[120, 80, 100],
        speed_mps=4.0,
    )
    assert len(cfd_sc["setup"]["arrows"]) == 3

    # LiveSessionHub streaming + seq dedup + Pause-at-Setup gate
    hub = LiveSessionHub(live_dir=tmp_path / "live")
    st0 = hub.start_session("Unit Live Test", project="TestProj")
    assert st0["seq"] == 1
    assert hub.read_state(since_seq=1)["changed"] is False

    st1 = hub.publish_scene3d("fea_bracket", "FEA · Bracket", fea_sc, badge="SF 2.8x")
    assert st1["seq"] == 2
    assert hub.read_state(since_seq=1)["changed"] is True
    assert hub.load_asset("fea_bracket")["title"] == "Bracket FEA"

    # 2D multi-layer live image streaming
    img_a = tmp_path / "f_cu.png"
    img_b = tmp_path / "b_cu.png"
    Image.new("RGB", (120, 80), (40, 80, 140)).save(img_a)
    Image.new("RGB", (120, 80), (140, 60, 40)).save(img_b)
    hub.publish_image2d(
        "pcb_ir",
        "PCB IR Drop",
        img_a,
        layers=[{"label": "F.Cu", "image_path": img_a}, {"label": "B.Cu", "image_path": img_b}],
    )
    pcb_loaded = hub.load_asset("pcb_ir")
    assert pcb_loaded is not None and len(pcb_loaded["layers"]) == 2

    # Pause-at-Setup control handshake
    hub.set_control(pause_at_setup=True)
    result_holder = {}

    def _worker() -> None:
        result_holder["act"] = hub.wait_if_setup_paused("fea_bracket", timeout_s=5.0, poll_s=0.05)

    t = threading.Thread(target=_worker)
    t.start()
    time.sleep(0.15)
    hub.set_control(setup_action="continue")
    t.join(timeout=3.0)
    assert result_holder.get("act") == "continue"


def test_review_mcp_server_3d_scenes_and_live_tools(tmp_path: Path) -> None:
    """Verify ReviewMCPServer serves <1 MiB Three.js HTML, externalizes 3D review scenes, and polls live state."""
    box = trimesh.creation.box(extents=[30.0, 20.0, 10.0])
    sc_path = tmp_path / "part_scene.json"
    sc_path.write_text(json.dumps(build_cad_scene({"Box": box}, scene_id="box_cad")), encoding="utf-8")

    spec_path = tmp_path / "spec.json"
    html_out = tmp_path / "standalone_3d.html"
    spec_path.write_text(
        json.dumps(
            {
                "review_id": "rev_3d_test",
                "title": "3D Review Test",
                "slides": [{"label": "CAD 3D", "type": "scene3d", "scene_path": "part_scene.json"}],
                "decisions": [
                    {
                        "id": "d1",
                        "title": "Proceed?",
                        "options": [{"id": "yes", "label": "Yes", "recommended": True}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    live_dir = tmp_path / "live_dir"
    hub = LiveSessionHub(live_dir=live_dir)
    hub.publish_scene3d("live_box", "Live Box", build_cad_scene({"LiveBox": box}, scene_id="live_box"))

    srv = ReviewMCPServer(data_dir=tmp_path / "mcp_data", live_dir=live_dir)
    res_read = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}})
    app_html = res_read["result"]["contents"][0]["text"]
    assert len(app_html.encode("utf-8")) < 1_048_576
    assert "__VERIMENT_3D__" in app_html

    open_res = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "open_review_summary", "arguments": {"spec_path": str(spec_path), "html_out": str(html_out)}},
        }
    )
    assert len(json.dumps(open_res["result"]["structuredContent"]).encode("utf-8")) < 30_720
    assert html_out.is_file() and "positions_b64" in html_out.read_text(encoding="utf-8")

    # Payload externalized the heavy 3D scene; get_scene_data fetches it on demand
    pay = srv.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_review_payload", "arguments": {"review_id": "rev_3d_test"}}}
    )["result"]["structuredContent"]
    assert "scene" not in pay["slides"][0]
    sid = pay["slides"][0]["scene_id"]
    fetched = srv.handle_message(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_scene_data", "arguments": {"scene_id": sid, "source": "review"}}}
    )["result"]["structuredContent"]
    assert fetched["schema"] == SCENE_SCHEMA

    # Live poll + live asset fetch
    polled = srv.handle_message(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "poll_live_status", "arguments": {}}}
    )["result"]["structuredContent"]
    assert polled["changed"] is True
    assert polled["slides"][0]["id"] == "live_box"

    live_fetched = srv.handle_message(
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_scene_data", "arguments": {"scene_id": "live_box", "source": "live"}}}
    )["result"]["structuredContent"]
    assert live_fetched["bodies"][0]["name"] == "LiveBox"


def test_assembleability_tool_envelopes_trench_plastic_and_wire_routing() -> None:
    """Verify tool-envelope trench detection, direct-tap plastic power-tool warning, wire routing, and torque specs."""
    # 1. Right-angle trench ceiling sitting 48 mm above a fastener -> cordless drill (220 mm) & electric driver (175 mm)
    #    collide, while low-profile right-angle ratchet (23 mm) & short L-key (18 mm) clear cleanly!
    trench_roof = trimesh.creation.box(extents=[220.0, 220.0, 12.0])
    trench_roof.apply_translation([0.0, 0.0, 54.0])  # Bottom face at Z = 48 mm

    # 2. Deep narrow pocket bore (outer walls around X=120 leaving a 12mm wide channel of depth 75mm -> slim ext fits, fat drill blocked!)
    wall_l = trimesh.creation.box(extents=[30.0, 80.0, 75.0])
    wall_l.apply_translation([100.0, 0.0, 40.0])  # inner face at X=115
    wall_r = trimesh.creation.box(extents=[30.0, 80.0, 75.0])
    wall_r.apply_translation([140.0, 0.0, 40.0])  # inner face at X=125 -> 10 mm slot around X=120!

    obstacles = {"Trench_Roof": trench_roof, "Pocket_Wall_L": wall_l, "Pocket_Wall_R": wall_r}

    fasteners = [
        {
            "name": "Open_Top_M3",
            "origin_xyz": [200.0, 0.0, 0.0],
            "axis_dir": [0.0, 0.0, 1.0],
            "size": "M3",
            "thread_engagement": "machine_metal",
        },
        {
            "name": "Trench_DirectTap_M3",
            "origin_xyz": [0.0, 0.0, 0.0],
            "axis_dir": [0.0, 0.0, 1.0],
            "size": "M3",
            "qty": 6,
            "thread_engagement": "machine_direct_plastic",
        },
        {
            "name": "DeepPocket_M3",
            "origin_xyz": [120.0, 0.0, 0.0],
            "axis_dir": [0.0, 0.0, 1.0],
            "size": "M3",
            "thread_engagement": "heat_set_insert",
        },
    ]

    rep = audit_fastener_assembleability(fasteners, obstacles)
    by_name = {f["name"]: f for f in rep["fasteners"]}

    # Open screw -> slim electric screwdriver (score 100)
    assert by_name["Open_Top_M3"]["recommended_tool_id"] == "electric_screwdriver"
    assert by_name["Open_Top_M3"]["power_tool_possible"] is True
    assert by_name["Open_Top_M3"]["torque_spec"]["torque_nm"] == pytest.approx(1.2, abs=0.05)

    # Trench direct-tap into plastic -> cordless drill blocked by Trench_Roof at ~48mm;
    # right-angle ratchet fits (and flex extension may also fit depending on 48mm bend);
    # test with 38mm ceiling to guarantee NO power tool fits and verify POWER_TOOL_BLOCKED_ON_THREADFORMING!
    assert by_name["Trench_DirectTap_M3"]["drill_blocked_by"]["body"] == "Trench_Roof"

    low_roof = trimesh.creation.box(extents=[220.0, 220.0, 12.0])
    low_roof.apply_translation([0.0, 0.0, 38.0])  # Bottom face at Z = 32 mm (blocks drill AND flex shaft!)
    rep_low = audit_fastener_assembleability([fasteners[1]], {"Low_Trench_Roof": low_roof})
    f_low = rep_low["fasteners"][0]
    assert f_low["power_tool_possible"] is False
    assert f_low["recommended_tool_id"] == "right_angle_ratchet"
    assert any(i["code"] == "POWER_TOOL_BLOCKED_ON_THREADFORMING" for i in rep_low["issues"])

    # Deep 10mm narrow pocket -> standard drill & electric driver blocked by walls, slim/4mm extender fits!
    assert by_name["DeepPocket_M3"]["recommended_tool_id"] in ("micro_4mm_ext_125", "drill_ext_slim_100")
    assert by_name["DeepPocket_M3"]["power_tool_possible"] is True

    # Build 3D assembleability overlay scene
    asm_scene = build_assembleability_scene(obstacles, rep)
    assert asm_scene["kind"] == "assembleability"
    assert len(asm_scene["setup"]["arrows"]) == 3

    # Wire routing & post-feed crimp trade-off
    wire_rep = audit_wire_routing(
        [
            {"name": "Open_Spine", "min_aperture_w_mm": 22, "min_aperture_h_mm": 18, "open_drop_in_channel": True, "bundle_od_mm": 6.0, "connector": "xt60"},
            {"name": "Tweezer_PostCrimp", "min_aperture_w_mm": 9.0, "min_aperture_h_mm": 8.0, "reach_depth_mm": 45.0, "bundle_od_mm": 4.5, "connector": "jst_xh_4p"},
        ]
    )
    w_by_name = {r["name"]: r for r in wire_rep["routes"]}
    assert w_by_name["Open_Spine"]["handling_tool"] == "fingers"
    assert w_by_name["Open_Spine"]["crimp_sequence"] == "pre_crimped_pass"
    assert w_by_name["Tweezer_PostCrimp"]["handling_tool"] == "tweezers"
    assert w_by_name["Tweezer_PostCrimp"]["crimp_sequence"] == "post_feed_crimp"
    assert any(i["code"] == "POST_FEED_CRIMP_REQUIRED" for i in wire_rep["issues"])

    # Torque table sanity
    t_ins = recommend_fastener_torque("M3", "heat_set_insert")
    assert t_ins["torque_nm"] == pytest.approx(0.65, abs=0.05)
    assert "NONE" in t_ins["threadlocker"]


def test_fast_inner_loop_heatset_bonding_pours_and_replay() -> None:
    """Verify <100ms fast tier, heat-set iron keep-out, glues/tapes/foams/pours, and playable 3D replay schema."""
    low_roof = trimesh.creation.box(extents=[220.0, 220.0, 12.0])
    low_roof.apply_translation([0.0, 0.0, 38.0])  # bottom @ Z=32 mm
    side_wall = trimesh.creation.box(extents=[20.0, 80.0, 120.0])
    side_wall.apply_translation([14.0, 0.0, 60.0])  # inner face X=4 mm -> melts Ø14 mm iron barrel at X=0!

    fast_rep = audit_assembleability_fast(
        fasteners=[
            {"name": "Open_M3", "origin_xyz": [180.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"},
            {"name": "Trench_Plastic", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "qty": 6, "thread_engagement": "machine_direct_plastic"},
        ],
        obstacles={"Low_Roof": low_roof},
        inserts_and_press=[
            {"name": "Cramped_Insert", "kind": "heat_set_insert", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1]},
            {"name": "Cantilever_Bearing", "kind": "press_fit", "origin_xyz": [180.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "has_parallel_backing_face": False},
        ],
        bonding_and_pours=[
            {"name": "Loctite_Plastic", "category": "glue", "material": "loctite_243", "substrates": ["petg"]},
            {"name": "CA_Near_Dome", "category": "glue", "material": "ca_superglue", "substrates": ["asa"], "near_optics": True},
            {"name": "VHB_Raw_FDM", "category": "tape", "material": "vhb_foam", "land_width_mm": 4.5, "raw_fdm_surface": True},
            {"name": "Hull_Pour_Foam", "category": "foam", "material": "pu_2part_pour_foam", "pour_port_dia_mm": 12.0, "vent_port_dia_mm": 0.0, "vent_at_gravity_highpoint": False, "enclosing_wall_mm": 2.0},
            {"name": "ESC_Epoxy_Pot", "category": "pour", "material": "epoxy_potting", "substrates": ["petg"], "pour_volume_ml": 95.0, "bottom_seams_dammed": False, "encapsulates_serviceable_electronics": True},
        ],
    )
    assert fast_rep["tier"] == "fast"
    assert fast_rep["elapsed_ms"] < 250.0  # fast inner-loop check (typically ~5-25 ms)
    codes = {i["code"] for i in fast_rep["issues"]}
    assert "POWER_TOOL_BLOCKED_ON_THREADFORMING" in codes
    assert "HEATSET_IRON_MELT_COLLISION" in codes
    assert "PRESS_FIT_NO_BACKING_FACE" in codes
    assert "SOLVENT_CRAZE_PLASTIC" in codes
    assert "CA_OPTICS_BLOOM_FOG" in codes
    assert "TAPE_LAND_TOO_NARROW" in codes
    assert "VHB_ON_RAW_FDM" in codes
    assert "FOAM_NO_HIGHPOINT_VENT" in codes
    assert "FOAM_EXPANSION_BLOWOUT_RISK" in codes
    assert "POUR_UNSEALED_BOTTOM_SEAM" in codes
    assert "EXOTHERM_FDM_WARP_RISK" in codes
    assert "IRREVERSIBLE_POTTING_HITL_GATE" in codes

    # Verify heat-set iron hot-barrel collision directly against tight side wall
    hs_rep = audit_heatset_and_press(
        [{"name": "Wall_Clash", "kind": "heat_set_insert", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1]}],
        {"Side_Wall": side_wall},
    )
    assert hs_rep["status"] == "FAIL"

    # Verify playable 3D assembly replay schema
    replay = build_assembly_replay_scene(
        {"Low_Roof": low_roof},
        steps=[
            {
                "phase": "On-Host",
                "title": "Fasten Trench",
                "active_bodies": ["Low_Roof"],
                "path_offsets": [[0, 0, 40], [0, 0, 0]],
                "tool_id": "right_angle_ratchet",
                "blocked_tool_id": "cordless_drill",
                "tool_origin": [0, 0, 0],
                "tool_axis": [0, 0, 1],
                "blocker_body": "Low_Roof",
                "callout": "6× M3 · Right-Angle Ratchet · 0.45 N·m",
                "tradeoff": "Drill blocked @ 32 mm",
            }
        ],
    )
    assert replay["kind"] == "assembly_replay"
    st0 = replay["assembly_timeline"]["steps"][0]
    assert st0["tool"]["motion"] == "swing_arc"
    assert st0["blocked_tool"]["tool_id"] == "cordless_drill"


def test_torque_caps_keying_angle_inventory_and_fallback_ladder() -> None:
    """Verify 4mm extender torque limits, right-angle maker/industrial tiers, hex keying arc, buy-vs-redesign, and zero-crater QEM LOD."""
    import trimesh

    from env_core.assembleability import audit_fastener_assembleability, build_assembly_replay_scene
    from env_core.live_viewer import decimate_cad_for_viewer

    # 1. Narrow 8.5 mm slot -> 4mm extender (Ø6.2mm collar) clears M3 (1.2 N·m), rejected on M5 (5.5 N·m > 1.8 N·m)!
    w_l = trimesh.creation.box(extents=[20.0, 80.0, 90.0])
    w_l.apply_translation([-14.25, 0.0, 45.0])
    w_r = trimesh.creation.box(extents=[20.0, 80.0, 90.0])
    w_r.apply_translation([14.25, 0.0, 45.0])
    slot_obs = {"Slot_L": w_l, "Slot_R": w_r}

    rep_m3 = audit_fastener_assembleability(
        [{"name": "Narrow_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"}],
        slot_obs,
        shop_tier="maker",
    )
    assert rep_m3["fasteners"][0]["recommended_tool_id"] == "micro_4mm_ext_125"
    assert "drill_ext_quarter_150" not in rep_m3["fasteners"][0]["fitting_tools"]

    rep_m5 = audit_fastener_assembleability(
        [{"name": "Narrow_M5", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M5", "thread_engagement": "machine_metal"}],
        slot_obs,
        shop_tier="maker",
    )
    assert "micro_4mm_ext_125" not in rep_m5["fasteners"][0]["fitting_tools"]
    assert "electric_screwdriver" not in rep_m5["fasteners"][0]["fitting_tools"]

    # 2. Right-angle power tools: 52mm ceiling fits maker 90° drill adapter + drill (47mm); 38mm fits industrial nutrunner (36mm) only!
    roof_52 = trimesh.creation.box(extents=[220.0, 220.0, 10.0])
    roof_52.apply_translation([0.0, 0.0, 57.0])  # bottom @ Z=52mm
    rep_ra = audit_fastener_assembleability(
        [{"name": "Trench52_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"}],
        {"Roof52": roof_52},
        shop_tier="maker",
    )
    assert rep_ra["fasteners"][0]["recommended_tool_id"] == "right_angle_drill_attachment"
    assert any(t["tool_id"] == "right_angle_drill_attachment" for t in rep_ra["tool_manifest"]["required_specialty_tools"])

    roof_38 = trimesh.creation.box(extents=[220.0, 220.0, 10.0])
    roof_38.apply_translation([0.0, 0.0, 43.0])  # bottom @ Z=38mm
    rep_ind = audit_fastener_assembleability(
        [{"name": "Trench38_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"}],
        {"Roof38": roof_38},
        shop_tier="industrial",
    )
    assert rep_ind["fasteners"][0]["recommended_tool_id"] == "industrial_angle_nutrunner"

    # 3. Hex L-key keying angle: narrow ~75° wedge -> only ~15° usable turn per 60° hex re-index -> TIGHT_KEYING_ARC!
    roof_21 = trimesh.creation.box(extents=[200.0, 200.0, 10.0])
    roof_21.apply_translation([0.0, 0.0, 26.0])
    # Block everything except ~75 deg wedge around +X (inner faces at Y = +-43 mm -> clear at -30..-15..0..+15..+30 = 75 deg!)
    blk_back = trimesh.creation.box(extents=[80.0, 200.0, 40.0])
    blk_back.apply_translation([-46.0, 0.0, 10.0])
    blk_top = trimesh.creation.box(extents=[120.0, 80.0, 40.0])
    blk_top.apply_translation([35.0, 83.0, 10.0])
    blk_bot = trimesh.creation.box(extents=[120.0, 80.0, 40.0])
    blk_bot.apply_translation([35.0, -83.0, 10.0])
    rep_key = audit_fastener_assembleability(
        [{"name": "TightKey_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"}],
        {"Roof21": roof_21, "Back": blk_back, "Top": blk_top, "Bot": blk_bot},
        available_tools=["hex_l_key_short"],
    )
    assert any(i["code"] == "TIGHT_KEYING_ARC" for i in rep_key["issues"])

    # 4. Owned shop inventory -> surfaces "Buy Tool vs. Redesign" recommendation!
    rep_inv = audit_fastener_assembleability(
        [{"name": "Trench52_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_direct_plastic", "qty": 6}],
        {"Roof52": roof_52},
        shop_tier="maker",
        owned_tools=["cordless_drill", "hex_l_key_short"],
    )
    assert len(rep_inv["tool_purchase_recommendations"]) >= 1
    assert rep_inv["tool_purchase_recommendations"][0]["tool_id"] == "right_angle_drill_attachment"

    # 5. Replay scene builds ranked alt_tools fallback ladder + QEM preserves exact flat plane bounds (<0.02 mm)!
    dense_box = trimesh.creation.box(extents=[100.0, 60.0, 20.0]).subdivide().subdivide().subdivide()
    qem_box = decimate_cad_for_viewer(dense_box, max_faces=200)
    assert len(qem_box.faces) <= 220
    assert float(abs(qem_box.bounds - dense_box.bounds).max()) < 0.02

    r_scene = build_assembly_replay_scene(
        {"Roof52": roof_52},
        [{
            "title": "Auto-Fallback Test",
            "active_bodies": ["Roof52"],
            "tool_id": rep_ra["fasteners"][0]["recommended_tool_id"],
            "fallback_tool_ids": rep_ra["fasteners"][0]["fitting_tools"],
            "blocked_tool_id": "cordless_drill",
            "tool_origin": [0.0, 0.0, 0.0],
            "tool_axis": [0.0, 0.0, 1.0],
        }],
    )
    assert len(r_scene["assembly_timeline"]["steps"][0]["alt_tools"]) >= 3


def test_dense_3mm_sheetmetal_no_tunneling_and_honest_fail_msg() -> None:
    """Prevent CRIT-01 (3mm thin-wall tunneling on radial tools) and CRIT-05 (wrong torque_limit FAIL blame)."""
    # 1. Surround fastener at radius 110 mm with 3 mm thick square sheet-metal walls at Z=28 mm (right-angle body height!)
    walls = {
        "Wall_PX": trimesh.creation.box(extents=[3.0, 260.0, 80.0]).apply_translation([110.0, 0.0, 28.0]),
        "Wall_NX": trimesh.creation.box(extents=[3.0, 260.0, 80.0]).apply_translation([-110.0, 0.0, 28.0]),
        "Wall_PY": trimesh.creation.box(extents=[260.0, 3.0, 80.0]).apply_translation([0.0, 110.0, 28.0]),
        "Wall_NY": trimesh.creation.box(extents=[260.0, 3.0, 80.0]).apply_translation([0.0, -110.0, 28.0]),
        "Roof_52": trimesh.creation.box(extents=[260.0, 260.0, 10.0]).apply_translation([0.0, 0.0, 57.0]),
    }
    rep_thin = audit_fastener_assembleability(
        [{"name": "Boxed3mm_M3", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "thread_engagement": "machine_metal"}],
        walls,
        available_tools=["right_angle_drill_attachment"],
    )
    assert rep_thin["fasteners"][0]["status"] == "FAIL"
    assert rep_thin["fasteners"][0]["recommended_tool_id"] is None

    # 2. Hard-FAIL M5 (5.5 N·m) completely enclosed by solid block -> FAIL message must cite geometric blocker, NOT electric_screwdriver's 2.2 N·m torque limit!
    solid_cap = trimesh.creation.box(extents=[60.0, 60.0, 60.0]).apply_translation([0.0, 0.0, 32.0])
    rep_m5_fail = audit_fastener_assembleability(
        [{"name": "Enclosed_M5", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0.0, 0.0, 1.0], "size": "M5", "thread_engagement": "machine_metal"}],
        {"Solid_Cap": solid_cap},
    )
    fr_m5 = rep_m5_fail["fasteners"][0]
    assert fr_m5["status"] == "FAIL"
    assert "Solid_Cap" in fr_m5["notes"][0]
    assert "torque_limit" not in fr_m5["notes"][0]


def test_incremental_session_iteration_diff_and_lod_cache(tmp_path: Path) -> None:
    """Verify dirty-body incremental re-audit, Rev-A->Rev-B diffing, QEM disk cache, and Prev Rev ghost scene."""
    from env_core.assembleability import IncrementalAssembleabilitySession, build_assembly_replay_scene
    from env_core.live_viewer import cache_viewer_lod_meshes

    # Rev A: Roof blocks Bolt_A (FAIL), Bolt_B is wide open (PASS)
    solid_cap = trimesh.creation.box(extents=[60.0, 60.0, 60.0]).apply_translation([0.0, 0.0, 32.0])
    far_plate = trimesh.creation.box(extents=[40.0, 40.0, 10.0]).apply_translation([300.0, 0.0, -20.0])
    fasteners = [
        {"step": 1, "name": "Bolt_A", "origin_xyz": [0.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M5", "thread_engagement": "machine_metal"},
        {"step": 2, "name": "Bolt_B", "origin_xyz": [300.0, 0.0, 0.0], "axis_dir": [0, 0, 1], "size": "M3", "thread_engagement": "machine_metal"},
    ]
    step_bodies = {1: ["Cap_A"], 2: ["Plate_B"]}

    sess = IncrementalAssembleabilitySession(shop_tier="maker")
    r1 = sess.audit_iteration(fasteners, {"Cap_A": solid_cap, "Plate_B": far_plate}, step_bodies=step_bodies, label="Rev A")
    assert r1["fasteners_by_name"]["Bolt_A"]["status"] == "FAIL"
    assert r1["fasteners_by_name"]["Bolt_B"]["status"] == "PASS"
    assert r1["iteration_diff"] is None

    # Rev B: Only Cap_A changes (moved clear out of the way -> Bolt_A FIXED!); Plate_B is untouched!
    relieved_cap = trimesh.creation.box(extents=[60.0, 60.0, 10.0]).apply_translation([0.0, 120.0, 32.0])
    r2 = sess.audit_iteration(fasteners, {"Cap_A": relieved_cap, "Plate_B": far_plate}, step_bodies=step_bodies, label="Rev B")
    assert r2["changed_bodies"] == ["Cap_A"]
    assert "Bolt_A" in r2["recomputed_fasteners"]
    assert r2["fasteners_by_name"]["Bolt_A"]["status"] == "PASS"
    diff = r2["iteration_diff"]
    assert diff is not None
    assert diff["fixed"] == ["Bolt_A"]
    assert diff["regressed"] == []
    assert diff["mean_score_delta"] > 0

    # Disk QEM cache: cold rebuilds 2, warm reuses both (0 rebuilt!)
    cache_p = tmp_path / "lod_cache.npz"
    _, st_cold = cache_viewer_lod_meshes({"Cap_A": relieved_cap, "Plate_B": far_plate}, cache_p, max_faces=200)
    assert st_cold["rebuilt_bodies"] == 2
    _, st_warm = cache_viewer_lod_meshes({"Cap_A": relieved_cap, "Plate_B": far_plate}, cache_p, max_faces=200)
    assert st_warm["rebuilt_bodies"] == 0
    assert st_warm["cached_bodies"] == 2

    # Replay scene with iteration_diff + prev_ghost_meshes + body_pack_cache
    scene = build_assembly_replay_scene(
        {"Cap_A": relieved_cap, "Plate_B": far_plate},
        [
            {"title": "Step 1", "active_bodies": ["Cap_A"], "spotlight_name": "Bolt_A", "tool_id": "cordless_drill", "tool_origin": [0, 0, 0], "tool_axis": [0, 0, 1]},
            {"title": "Step 2", "active_bodies": ["Plate_B"], "spotlight_name": "Bolt_B", "tool_id": "electric_screwdriver", "tool_origin": [300, 0, 0], "tool_axis": [0, 0, 1]},
        ],
        iteration_diff=diff,
        prev_ghost_meshes={"Cap_A": solid_cap},
        body_pack_cache=sess.body_pack_cache,
    )
    assert scene["assembly_timeline"]["initial_step"] == 0
    assert scene["assembly_timeline"]["steps"][0]["delta_kind"] == "fixed"
    assert scene["assembly_timeline"]["has_prev_ghost"] is True
    assert any(b.get("is_prev_ghost") for b in scene["bodies"])




