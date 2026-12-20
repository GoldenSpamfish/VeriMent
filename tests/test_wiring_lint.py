"""Unit tests for VeriMent's browser-exact SVG wiring obstruction linter (`wiring_lint`)."""

from __future__ import annotations

from cad_adapters.solidcraft.engine.wiring_lint import audit_sheet_data


def test_clean_sheet_passes_zero_errors():
    data = {
        "cad_imgs": [{"idx": 0, "bbox": [10.0, 10.0, 120.0, 100.0]}],
        "trunks": [
            {"idx": 1, "hid": "H-A", "w": 7.0, "d": "M 140 40 L 220 40 L 220 140"},
            {"idx": 2, "hid": "H-B", "w": 7.0, "d": "M 140 80 L 180 80 L 180 180"},
        ],
        "wires": [
            {"idx": 1, "hid": "H-A", "parentTrunk": 1, "kind": "fanout", "w": 2.0, "d": "M 120 40 L 140 40"},
            {"idx": 2, "hid": "H-B", "parentTrunk": 2, "kind": "fanout", "w": 2.0, "d": "M 120 80 L 140 80"},
        ],
        "boots": [
            {"idx": 1, "hid": "H-A", "cx": 140.0, "cy": 40.0, "r": 4.0, "bbox": [136.0, 36.0, 144.0, 44.0]},
            {"idx": 2, "hid": "H-B", "cx": 140.0, "cy": 80.0, "r": 4.0, "bbox": [136.0, 76.0, 144.0, 84.0]},
        ],
        "labels": [
            {"kind": "conntag", "hid": "", "text": "+24V", "bbox": [90.0, 34.0, 112.0, 44.0]},
            {"kind": "tag", "hid": "H-A", "text": "H-A:2W 16G", "bbox": [232.0, 70.0, 320.0, 100.0]},
            {"kind": "note", "hid": "", "text": "PSU 24V", "bbox": [20.0, 106.0, 95.0, 122.0]},
        ],
        "unclickable": [],
    }
    res = audit_sheet_data(data, "#s0")
    assert res["error_count"] == 0


def test_detects_curved_elbow_overlap_double_crossing_and_fanout_through_boot():
    data = {
        "cad_imgs": [{"idx": 0, "bbox": [0.0, 0.0, 100.0, 100.0]}],
        "trunks": [
            # Curved Q elbow collision (like M1/M2 flat ribbons)
            {"idx": 1, "hid": "H-M1", "w": 6.8, "d": "M 100 100 L 100 112 Q 100 120 108 120 L 212 120 Q 220 120 220 128 L 220 140"},
            {"idx": 2, "hid": "H-M2", "w": 6.8, "d": "M 205 100 L 205 112 Q 205 120 213 120 L 300 120"},
            # Avoidable double crossing (like DC48 vs DC24)
            {"idx": 3, "hid": "H-DC48", "w": 7.0, "d": "M 400 100 L 440 100 L 440 240 L 480 240"},
            {"idx": 4, "hid": "H-DC24", "w": 7.0, "d": "M 400 160 L 460 160 L 460 300 L 480 300"},
        ],
        "wires": [
            # Fanout of trunk #3 passing dead through boot of trunk #4
            {"idx": 1, "hid": "H-DC48", "parentTrunk": 3, "kind": "fanout", "w": 2.0, "d": "M 360 160 L 420 160"},
            # Unbundled wire hugging trunk #4
            {"idx": 2, "hid": "H-USB", "parentTrunk": 0, "kind": "wire", "w": 2.8, "d": "M 462 170 L 462 290"},
        ],
        "boots": [
            {"idx": 4, "hid": "H-DC24", "cx": 400.0, "cy": 160.0, "r": 4.2, "bbox": [395.8, 155.8, 404.2, 164.2]},
        ],
        "labels": [
            {"kind": "note", "hid": "", "text": "Bad CAD clip", "bbox": [40.0, 92.0, 120.0, 108.0]},
            {"kind": "note", "hid": "", "text": "Covers DC24", "bbox": [445.0, 210.0, 510.0, 226.0]},
        ],
        "unclickable": [{"sw": 4.5, "d": "M 10 10 L 50 50"}],
    }
    res = audit_sheet_data(data, "#s0")
    assert len(res["trunk_overlaps"]) >= 1
    assert len(res["double_crossings"]) == 1
    assert len(res["fanout_boots"]) == 1
    assert len(res["wire_overlaps"]) >= 1
    assert len(res["label_cad"]) == 1
    assert len(res["label_on_trunk"]) >= 1
    assert len(res["unclickable"]) == 1
