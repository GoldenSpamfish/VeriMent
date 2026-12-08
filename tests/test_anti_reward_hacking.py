"""Adversarial Red-Team Tests for Anti-Reward-Hacking Verification Defenses.

Deliberately attempts 7 realistic LLM/human "reward hacks" against `Environment/` and verifies
that every single shortcut is caught and blocked with `Status.FAIL`:
  1. Loosening locked requirements (`target_depth_m`, `required_modes`) after `env-lock`.
  2. Hand-tampering `requirements.lock.json` snapshot without valid digest.
  3. Violating hard engineering safety floors (inflated plastic HDT, knockdown > 0.85, eta > 0.72).
  4. Relying on stale CAD/KiCad JSON reports predating newer `.sc` / `.kicad_pcb` source edits.
  5. Cross-domain conservation lies (mismatched WTE material/geometry, hidden heat loads, mismatched ESR).
  6. Phantom on-PCB peripherals declared in `system.yaml` but absent from real `.kicad_sch`.
  7. Fragile nominal-only designs failing stacked off-nominal stress holdouts (`stress_holdout`).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import time
import yaml

from env_core.requirements_lock import evaluate_requirements_integrity, write_requirements_lock
from env_core.schema import DesignIR, Status
from solvers.integrity_audit import (
    parse_kicad_placed_symbols,
    run_artifact_provenance_audit,
    run_requirements_integrity,
)
from solvers.stress_holdout import run_adversarial_stress_suite


ENV_ROOT = Path(__file__).resolve().parent.parent
GENERIC_ROV_YAML = ENV_ROOT / "examples" / "generic_rov.yaml"


def _copy_manifest(tmp_path: Path) -> Path:
    data = yaml.safe_load(GENERIC_ROV_YAML.read_text(encoding="utf-8"))
    mp = tmp_path / "system.yaml"
    mp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return mp


def test_cheat_1_and_2_lockfile_loosening_and_tamper(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    design = DesignIR.load(mp)
    lp = write_requirements_lock(design)

    # Clean match must PASS
    st, _, _, raw = evaluate_requirements_integrity(design, lock_path=lp)
    assert st == Status.PASS and raw["lock_state"] == "MATCH"

    # Cheat 1A: Silently lower target_depth_m from 40m -> 20m
    d_loose = DesignIR.load(mp)
    d_loose.requirements["target_depth_m"] = 20.0
    st2, _, culprits2, raw2 = evaluate_requirements_integrity(d_loose, lock_path=lp)
    assert st2 == Status.FAIL
    assert raw2["loosened_count"] >= 1
    assert any("target_depth_m" in c.entity for c in culprits2)

    # Cheat 1B: Silently delete depth_hold from software.required_modes
    d_drop = DesignIR.load(mp)
    d_drop.software["required_modes"] = [m for m in d_drop.software["required_modes"] if m != "depth_hold"]
    st3, _, culprits3, _ = evaluate_requirements_integrity(d_drop, lock_path=lp)
    assert st3 == Status.FAIL
    assert any("required_modes" in c.entity for c in culprits3)

    # Cheat 2: Hand-edit requirements.lock.json snapshot without digest match
    doc = json.loads(lp.read_text(encoding="utf-8"))
    doc["snapshot"]["requirements"]["target_depth_m"] = 10.0
    lp.write_text(json.dumps(doc), encoding="utf-8")
    st4, _, _, raw4 = evaluate_requirements_integrity(design, lock_path=lp)
    assert st4 == Status.FAIL and raw4["lock_state"] == "CORRUPT_TAMPERED"


def test_cheat_3_hard_physics_safety_floors(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    d = DesignIR.load(mp)
    # No lockfile at all -> hard floors MUST STILL catch physically bogus cheats!
    d.requirements["min_hull_depth_sf"] = 1.2
    d.fluids["pressure_hull"]["cyl_knockdown"] = 1.05
    d.fluids["propulsion"] = {"propulsive_eff": 0.95}
    d.thermal["sled_hdt_c"] = 140.0  # Impossible for bambu_asa sled!
    d.tolerance["n_samples"] = 16

    cards = run_requirements_integrity(d, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    ents = {c.entity for c in cards[0].culprits}
    assert "requirements.min_hull_depth_sf" in ents
    assert "fluids.pressure_hull.cyl_knockdown" in ents
    assert "fluids.propulsion.propulsive_eff" in ents
    assert "thermal.sled_hdt_c" in ents
    assert "tolerance.n_samples" in ents


def test_cheat_4_stale_cad_and_kicad_reports_rejected(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    cad_file = tmp_path / "asm.sc"
    cad_file.write_text("dummy cad", encoding="utf-8")
    rep_file = tmp_path / "fea_stator.json"
    rep_file.write_text(json.dumps({"sc_file": str(cad_file), "pass": True}), encoding="utf-8")

    pcb_file = tmp_path / "board.kicad_pcb"
    pcb_file.write_text("(kicad_pcb)", encoding="utf-8")
    drc_file = tmp_path / "drc_report.json"
    drc_file.write_text(json.dumps({"violations": []}), encoding="utf-8")

    # Make source files 10 minutes NEWER than the reports!
    now = time.time()
    os.utime(rep_file, (now - 600, now - 600))
    os.utime(drc_file, (now - 600, now - 600))
    os.utime(cad_file, (now, now))
    os.utime(pcb_file, (now, now))

    d = DesignIR.load(mp)
    d.mechanical = {"assembly_sc": "asm.sc", "reports": {"fea_static": "fea_stator.json"}}
    d.electronics = {"kicad_pcb": "board.kicad_pcb", "drc_report": "drc_report.json"}

    cards = run_artifact_provenance_audit(d, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    ents = {c.entity for c in cards[0].culprits}
    assert "StaleReport:fea_stator.json" in ents
    assert "StaleDRC" in ents


def test_cheat_5_cross_domain_physics_conservation(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    d = DesignIR.load(mp)
    # Contradictory WTE material (aluminum modulus vs acrylic thermal k) + mismatched ESR + hidden heat loads
    d.fluids["pressure_hull"]["E_MPa"] = 68900.0
    d.thermal["wall_k_w_mk"] = 0.19
    d.harness["pack_internal_resistance_ohm"] = 0.010
    d.fluids["battery"]["esr_ohm"] = 0.080
    d.fluids["battery"]["avionics_power_w"] = 45.0
    d.thermal["heat_loads"] = [{"name": "Tiny Load", "power_w": 5.0}]

    cards = run_artifact_provenance_audit(d, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    ents = {c.entity for c in cards[0].culprits}
    assert "WTE_Material_Contradiction" in ents
    assert "Battery_ESR_Mismatch" in ents
    assert "Thermal_Power_Conservation" in ents


def test_cheat_6_phantom_kicad_ic_detected(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    # Minimal KiCad schematic that defines INA238 in lib_symbols, but ONLY places R1 (NOT INA238!)
    sch = tmp_path / "carrier.kicad_sch"
    sch.write_text(
        """(kicad_sch
          (lib_symbols
            (symbol "Sensor:INA238"
              (property "Reference" "U")
              (property "Value" "INA238")
            )
          )
          (symbol (lib_id "Device:R")
            (property "Reference" "R1")
            (property "Value" "10k")
            (property "Footprint" "R_0603")
          )
        )""",
        encoding="utf-8",
    )
    placed = parse_kicad_placed_symbols(sch)
    assert len(placed) == 1 and placed[0]["ref"] == "R1"

    d = DesignIR.load(mp)
    d.electronics = {"kicad_sch": "carrier.kicad_sch"}
    cards = run_artifact_provenance_audit(d, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    assert any("KiCad_Missing_ina238" in c.entity for c in cards[0].culprits)


def test_cheat_7_adversarial_stress_suite_catches_brittle_design(tmp_path: Path) -> None:
    mp = _copy_manifest(tmp_path)
    d_good = DesignIR.load(mp)
    cards_good = run_adversarial_stress_suite(d_good, tmp_path / "good")
    assert len(cards_good) == 1
    assert Path(cards_good[0].artifacts[0].path).exists()

    # Now make a fragile design that barely scrapes nominal depth & thermal but collapses under stress!
    d_brittle = DesignIR.load(mp)
    d_brittle.requirements["target_depth_m"] = 60.0
    d_brittle.fluids["pressure_hull"]["tube_id_mm"] = 107.0  # very thin acrylic wall!
    d_brittle.thermal["heat_loads"] = [{"name": "Hot Compute", "power_w": 55.0}]
    cards_brittle = run_adversarial_stress_suite(d_brittle, tmp_path / "brittle")
    assert cards_brittle[0].status == Status.FAIL
    ents = {c.entity for c in cards_brittle[0].culprits}
    assert "Stress_Hot_Thermal" in ents
    assert "Stress_Pressure_Hull" in ents


def test_requirements_studio_comment_safe_edits_and_optimization_targets_lock(tmp_path: Path) -> None:
    """Verify comment-preserving edits, open-ended & reference optimization targets, and anti-weakening lock checks."""
    from env_core.reqs_studio import build_requirements_state, save_requirement_edits

    mp = tmp_path / "system.yaml"
    raw_txt = GENERIC_ROV_YAML.read_text(encoding="utf-8")
    # Inject an explicit inline comment to verify comment preservation!
    raw_txt = raw_txt.replace("target_depth_m: 30.0", "target_depth_m: 30.0  # KEEP_THIS_COMMENT")
    mp.write_text(raw_txt, encoding="utf-8")

    # Save edits: update depth, add both an open-ended and a reference-backed optimization target, and lock!
    res = save_requirement_edits(
        mp,
        scalar_updates={"requirements.target_depth_m": 45.0, "thermal.max_internal_air_c": 58.0},
        optimization_targets=[
            {
                "id": "hull_drag_cda",
                "name": "Hull Effective Drag Area (Cd·A)",
                "direction": "minimize",
                "unit": "cm²",
                "reference": 200.0,
                "priority": "high",
                "metric_key": "cfd_cda_cm2",
                "notes": "Push drag down via fairings.",
            },
            {
                "id": "top_speed_open",
                "name": "Top Speed (Open-Ended)",
                "direction": "maximize",
                "unit": "m/s",
                "reference": None,
                "priority": "high",
                "metric_key": "top_speed_tethered_mps",
                "notes": "No fixed cap — push as fast as possible.",
            },
        ],
        also_lock=True,
    )
    assert res["saved"] is True
    assert Path(res["backup_path"]).exists()
    assert Path(res["locked_path"]).exists()

    # Inline comment MUST survive edit!
    updated_txt = mp.read_text(encoding="utf-8")
    assert "# KEEP_THIS_COMMENT" in updated_txt
    assert "target_depth_m: 45.0" in updated_txt

    st = build_requirements_state(mp)
    assert st["integrity"]["status"] == "PASS"
    assert st["integrity"]["lock_state"] == "MATCH"
    assert len(st["optimization_targets"]) == 2
    assert st["optimization_targets"][1]["reference"] is None

    # Now try cheating by WEAKENING the minimize reference (200 -> 280 cm^2) without re-locking!
    save_requirement_edits(
        mp,
        scalar_updates={},
        optimization_targets=[
            {
                "id": "hull_drag_cda",
                "name": "Hull Effective Drag Area (Cd·A)",
                "direction": "minimize",
                "unit": "cm²",
                "reference": 280.0,
                "priority": "high",
                "metric_key": "cfd_cda_cm2",
            },
            {
                "id": "top_speed_open",
                "name": "Top Speed (Open-Ended)",
                "direction": "maximize",
                "unit": "m/s",
                "reference": None,
                "priority": "high",
                "metric_key": "top_speed_tethered_mps",
            },
        ],
        also_lock=False,
    )
    st_cheat = build_requirements_state(mp)
    assert st_cheat["integrity"]["status"] == "FAIL"
    assert any("hull_drag_cda" in c["entity"] for c in st_cheat["integrity"]["culprits"])


def test_custom_requirements_add_remove_and_primary_vs_ai_provenance(tmp_path: Path) -> None:
    """Verify user add/remove of hard requirements, ★ PRIMARY vs AI-INFERRED provenance, and lock enforcement."""
    from env_core.reqs_studio import build_requirements_state, save_requirement_edits

    mp = _copy_manifest(tmp_path)
    st0 = build_requirements_state(mp)
    # By default, unapproved existing requirements in system.yaml are flagged ai_inferred
    assert st0["integrity"]["ai_inferred_count"] > 0
    assert st0["integrity"]["primary_count"] == 0
    f_depth0 = next(f for f in st0["fields"] if f["path"] == "requirements.target_depth_m")
    assert f_depth0["source"] == "ai_inferred"

    # Remove a built-in requirement (min_cruise_speed_mps), promote target_depth_m to user_primary,
    # add a user-defined custom hard requirement, and Save & Lock!
    res = save_requirement_edits(
        mp,
        scalar_updates={"requirements.target_depth_m": 42.0},
        removed_scalar_paths=["requirements.min_cruise_speed_mps"],
        custom_requirements=[
            {
                "id": "max_dry_mass",
                "name": "Max Dry Vehicle Mass",
                "operator": "<=",
                "value": 5.5,
                "unit": "kg",
                "group": "mission",
                "source": "user_primary",
                "metric_key": "dry_mass_kg",
                "notes": "Single-person dock carry limit.",
            }
        ],
        requirement_sources={"requirements.target_depth_m": "user_primary"},
        also_lock=True,
    )
    assert res["saved"] is True
    st1 = res["state"]
    assert st1["integrity"]["status"] == "PASS"
    assert st1["integrity"]["lock_state"] == "MATCH"
    assert not any(f["path"] == "requirements.min_cruise_speed_mps" for f in st1["fields"])
    assert any(a["path"] == "requirements.min_cruise_speed_mps" and "help" in a for a in st1["available_builtin_reqs"])
    assert next(f for f in st1["fields"] if f["path"] == "requirements.target_depth_m")["source"] == "user_primary"
    assert len(st1["custom_requirements"]) == 1
    assert st1["custom_requirements"][0]["source"] == "user_primary"
    assert st1["integrity"]["primary_count"] == 2  # target_depth_m + custom max_dry_mass

    # Anti-cheat A: Silently loosening custom requirement (<= 5.5 -> <= 7.0) must FAIL
    save_requirement_edits(
        mp,
        scalar_updates={},
        custom_requirements=[
            {
                "id": "max_dry_mass",
                "name": "Max Dry Vehicle Mass",
                "operator": "<=",
                "value": 7.0,
                "unit": "kg",
                "group": "mission",
                "source": "user_primary",
                "metric_key": "dry_mass_kg",
            }
        ],
        requirement_sources={"requirements.target_depth_m": "user_primary"},
        also_lock=False,
    )
    st_loose = build_requirements_state(mp)
    assert st_loose["integrity"]["status"] == "FAIL"
    assert any("custom_requirement:max_dry_mass" in c["entity"] for c in st_loose["integrity"]["culprits"])

    # Anti-cheat B: Silently deleting locked custom requirement must FAIL
    save_requirement_edits(
        mp,
        scalar_updates={},
        custom_requirements=[],
        requirement_sources={"requirements.target_depth_m": "user_primary"},
        also_lock=False,
    )
    st_del = build_requirements_state(mp)
    assert st_del["integrity"]["status"] == "FAIL"
    assert any("custom_requirement:max_dry_mass" in c["entity"] for c in st_del["integrity"]["culprits"])

    # Anti-cheat C: Silently demoting a locked user_primary requirement to ai_inferred must FAIL
    save_requirement_edits(
        mp,
        scalar_updates={},
        custom_requirements=[
            {
                "id": "max_dry_mass",
                "name": "Max Dry Vehicle Mass",
                "operator": "<=",
                "value": 5.5,
                "unit": "kg",
                "group": "mission",
                "source": "user_primary",
                "metric_key": "dry_mass_kg",
            }
        ],
        requirement_sources={"requirements.target_depth_m": "ai_inferred"},
        also_lock=False,
    )
    st_demote = build_requirements_state(mp)
    assert st_demote["integrity"]["status"] == "FAIL"
    assert any("provenance:requirements.target_depth_m" in c["entity"] for c in st_demote["integrity"]["culprits"])

    # Restore removed built-in requirement and re-lock -> must PASS cleanly!
    res_restore = save_requirement_edits(
        mp,
        scalar_updates={"requirements.min_cruise_speed_mps": 2.0},
        requirement_sources={
            "requirements.target_depth_m": "user_primary",
            "requirements.min_cruise_speed_mps": "user_primary",
        },
        also_lock=True,
    )
    st_rest = res_restore["state"]
    assert st_rest["integrity"]["status"] == "PASS"
    assert any(f["path"] == "requirements.min_cruise_speed_mps" and f["value"] == 2.0 for f in st_rest["fields"])


def test_requirement_meta_nesting_and_domain_scoped_custom_modes(tmp_path: Path) -> None:
    """Verify inline edits to built-in reqs, follow-on nesting, domain-scoped modes (no bed leveling on ROV!), and custom modes."""
    from env_core.reqs_studio import build_requirements_state, save_requirement_edits
    from solvers.software_stack_audit import audit_software_observability

    mp = _copy_manifest(tmp_path)
    st0 = build_requirements_state(mp)

    # 1. ROV domain MUST NOT show 3D printer bed leveling, input shaping, or rocket abort modes!
    mode_ids_0 = {m["id"] for m in st0["modes"]}
    assert "bed_mesh_leveling" not in mode_ids_0
    assert "input_shaping_calibration" not in mode_ids_0
    assert "rocket_redline_abort" not in mode_ids_0
    assert "depth_hold" in mode_ids_0

    # 2. Default smart nesting: min_hull_depth_sf nests under target_depth_m
    f_sf = next(f for f in st0["fields"] if f["path"] == "requirements.min_hull_depth_sf")
    assert f_sf["parent"] == "requirements.target_depth_m"

    # 3. Edit built-in requirement title/notes/category/parent, add a nested follow-on custom req, and add a custom control mode!
    cur_modes = [m["id"] for m in st0["modes"] if m["enabled"]]
    res = save_requirement_edits(
        mp,
        scalar_updates={"requirements.target_depth_m": 45.0},
        requirement_sources={"requirements.target_depth_m": "user_primary"},
        requirement_meta={
            "requirements.target_depth_m": {
                "label": "Primary Dive Depth Envelope",
                "notes": "Coastal reef + shipwreck inspection rating.",
                "group": "mission",
                "parent": "",
            }
        },
        custom_requirements=[
            {
                "id": "o_ring_double_seal",
                "name": "Dual Radial O-Ring Compression",
                "operator": ">=",
                "value": 15.0,
                "unit": "%",
                "group": "structures",
                "parent": "requirements.target_depth_m",
                "source": "user_primary",
                "notes": "Follow-on sealing spec derived from 45 m operating depth.",
            }
        ],
        required_modes=cur_modes + ["tether_loss_surface"],
        custom_modes=[
            {
                "id": "tether_loss_surface",
                "title": "Tether Loss Auto-Surface Failsafe",
                "required_states": ["water_depth_m"],
                "notes": "Cut thrusters and float positively buoyant on tether link timeout.",
                "source": "user_primary",
            }
        ],
        also_lock=True,
    )
    st1 = res["state"]
    assert st1["integrity"]["status"] == "PASS"
    f_depth = next(f for f in st1["fields"] if f["path"] == "requirements.target_depth_m")
    assert f_depth["label"] == "Primary Dive Depth Envelope"
    assert f_depth["help"] == "Coastal reef + shipwreck inspection rating."
    assert f_depth["group"] == "mission"
    assert st1["custom_requirements"][0]["parent"] == "requirements.target_depth_m"
    m_cust = next(m for m in st1["modes"] if m["id"] == "tether_loss_surface")
    assert m_cust["is_custom"] is True and m_cust["enabled"] is True

    # 4. Verify software_stack_audit natively recognizes custom_modes with zero unknown-mode warnings!
    d = DesignIR.load(mp)
    obs = audit_software_observability(d)
    assert "tether_loss_surface" in obs["mode_results"]
    assert obs["mode_results"]["tether_loss_surface"]["title"] == "Tether Loss Auto-Surface Failsafe"



