"""Unified Wiring Harness Power-Flow, Voltage-Drop, Ampacity & Fuse-Coordination Solver.

Consumes CAD-extracted wire lengths combined with declarative
power-tree branches in `system.yaml` to compute:
  - Copper resistance at elevated enclosure temperature (default 60°C, alpha_Cu = 0.00393/K)
  - Connector contact resistance (XT90, XT30, Micro-Fit, JST-GH, GPIO pins)
  - Cruise & peak-burst voltage drops (V and %) and load-end minimum voltages
  - Bundled/enclosed silicone wire ampacity safety factor & I^2R thermal dissipation
  - Upstream fuse coordination (flags unprotected thin taps if fuse rating > wire ampacity!)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


# Copper resistance at 20°C (Ohm / m) and conservative enclosed/bundled silicone continuous ampacity (A)
AWG_TABLE: Dict[int, Tuple[float, float]] = {
    8:  (0.002061, 80.0),
    10: (0.003277, 55.0),
    12: (0.005211, 38.0),
    14: (0.008286, 26.0),
    16: (0.013170, 18.0),
    18: (0.020950, 12.0),
    20: (0.033310, 7.5),
    22: (0.052960, 5.0),
    24: (0.084220, 3.2),
    26: (0.133900, 2.0),
    28: (0.212900, 1.2),
}

CONNECTOR_MOHM: Dict[str, float] = {
    "xt90": 0.4,
    "xt90_s": 0.5,
    "xt60": 0.6,
    "xt30": 0.9,
    "midi_fuse": 0.8,
    "mini_blade": 3.0,
    "microfit": 10.0,
    "jst_gh": 20.0,
    "jst_xh": 12.0,
    "jst_sh": 25.0,
    "gpio_3par": 8.0,    # 3x parallel 2.54mm header pins
    "solder": 0.2,
    "penetrator_splice": 1.5,
}


def _parse_awg(awg_str: str | int) -> int:
    if isinstance(awg_str, int):
        return awg_str
    m = re.search(r"(\d+)\s*(?:AWG|G)", str(awg_str), re.IGNORECASE)
    if m:
        return int(m.group(1))
    return 18


@REGISTRY.register(
    solver_id="harness_power",
    check_ids=["elec.harness_power_flow"],
    tier=Tier.T1_LIVE_GEOM,
    description="Computes harness voltage drop, wire heating, ampacity margins, and fuse coordination from CAD wire lengths.",
)
def run_harness_power(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    hcfg = design.harness or {}
    branches = hcfg.get("branches", [])
    if not branches:
        return []
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    wire_lengths: Dict[str, Dict[str, Any]] = {}
    if "wire_lengths_json" in hcfg:
        wp = design.resolve_path(hcfg["wire_lengths_json"])
        if wp.exists():
            wire_lengths = json.loads(wp.read_text(encoding="utf-8"))

    cu_temp_c = float(hcfg.get("copper_temp_c", 60.0))
    temp_factor = 1.0 + 0.00393 * (cu_temp_c - 20.0)
    pack_esr_ohm = float(hcfg.get("pack_internal_resistance_ohm", 0.036))

    results: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    worst_v_margin = 10.0
    worst_amp_sf = 10.0
    tot_cruise_loss_w = 0.0
    tot_peak_loss_w = 0.0

    for br in branches:
        name = br["name"]
        v_nom = float(br["nominal_v"])
        v_min_req = float(br["min_load_v"])
        i_cruise = float(br["cruise_a"])
        i_peak = float(br["peak_a"])
        fuse_a = float(br.get("upstream_fuse_a", 0.0))
        fuse_note = br.get("fuse_note", "")
        include_pack_esr = bool(br.get("include_pack_esr", False))

        r_wire_total = 0.0
        min_awg_ampacity = 1e9
        min_awg_used = 8
        total_len_mm = 0.0
        bundle_factor = 0.85 if bool(br.get("insulated_bundle", False)) else 1.0

        segments = br.get("segments") or []
        if segments:
            for seg in segments:
                if isinstance(seg, str):
                    w = wire_lengths.get(seg, {})
                    length_mm = float(w.get("cad_length_mm", 0.0))
                    awg = _parse_awg(w.get("awg", "18AWG"))
                    mult = 1
                else:
                    w = wire_lengths.get(seg.get("wire_id", ""), {})
                    length_mm = float(seg.get("length_mm", w.get("cad_length_mm", 0.0)))
                    awg = _parse_awg(seg.get("awg", w.get("awg", "18AWG")))
                    mult = int(seg.get("parallel", 1))
                r_per_m, amp_base = AWG_TABLE.get(awg, (0.021, 12.0))
                r_seg = (r_per_m * temp_factor * (length_mm / 1000.0)) / max(mult, 1)
                r_wire_total += r_seg
                total_len_mm += length_mm
                eff_amp = amp_base * mult * bundle_factor
                if eff_amp < min_awg_ampacity:
                    min_awg_ampacity = eff_amp
                    min_awg_used = awg
            r_conn = sum(CONNECTOR_MOHM.get(c, 5.0) for c in br.get("connectors", [])) / 1000.0
        elif "awg" in br and ("length_one_way_m" in br or "length_mm" in br):
            awg = _parse_awg(br["awg"])
            mult = max(int(br.get("parallel", 1)), 1)
            # One-way DC trunk carrier + return conductor = 2x copper loop resistance
            if "length_mm" in br:
                length_mm = float(br["length_mm"])
            else:
                length_mm = 2.0 * float(br["length_one_way_m"]) * 1000.0
            r_per_m, amp_base = AWG_TABLE.get(awg, (0.021, 12.0))
            r_wire_total = (r_per_m * temp_factor * (length_mm / 1000.0)) / mult
            total_len_mm = length_mm
            min_awg_used = awg
            min_awg_ampacity = amp_base * mult * bundle_factor
            r_conn = (
                sum(CONNECTOR_MOHM.get(c, 5.0) for c in br.get("connectors", [])) / 1000.0
                if br.get("connectors")
                else float(br.get("connector_mohm_total", 0.0)) / 1000.0
            )
        else:
            r_conn = 0.0

        # Fail closed on missing/unparsed branch definitions (prevents 1e9 A / 0 W vacuous PASS)
        if total_len_mm <= 0.0 or min_awg_ampacity >= 1e8:
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Branch '{name}' has invalid/empty conductor geometry (length={total_len_mm:.1f} mm, ampacity={min_awg_ampacity:.1f} A)!",
                    severity=Status.FAIL,
                    suggested_fix="Provide non-empty `segments` or `awg` + `length_one_way_m` / `length_mm`.",
                )
            )
            results.append({
                "name": name, "v_nom": v_nom, "v_min_req": v_min_req, "v_load_peak": 0.0,
                "dv_cruise_v": 0.0, "dv_peak_v": 0.0, "dv_peak_pct": 100.0,
                "r_branch_mohm": 0.0, "r_eff_mohm": 0.0, "length_mm": 0.0,
                "min_awg": 0, "ampacity_cont_a": 0.0, "i_cruise_a": i_cruise, "i_peak_a": i_peak,
                "amp_sf": 0.0, "p_loss_cruise_w": 0.0, "p_loss_peak_w": 0.0, "status": Status.FAIL.value,
            })
            worst_amp_sf = 0.0
            worst_v_margin = min(worst_v_margin, -1.0)
            continue

        r_branch = r_wire_total + r_conn
        r_eff = r_branch + (pack_esr_ohm if include_pack_esr else 0.0)

        dv_cruise = i_cruise * r_eff
        dv_peak = i_peak * r_eff
        v_load_peak = v_nom - dv_peak
        p_loss_cruise = (i_cruise ** 2) * r_branch
        p_loss_peak = (i_peak ** 2) * r_branch
        tot_cruise_loss_w += p_loss_cruise
        tot_peak_loss_w += p_loss_peak

        # Ampacity check against cruise continuous current (peak burst allowed up to 2.0x continuous)
        amp_sf_cont = min_awg_ampacity / max(i_cruise, 1e-6)
        amp_sf_peak = (2.0 * min_awg_ampacity) / max(i_peak, 1e-6)
        amp_sf = min(amp_sf_cont, amp_sf_peak)
        v_margin_v = v_load_peak - v_min_req

        worst_amp_sf = min(worst_amp_sf, amp_sf)
        worst_v_margin = min(worst_v_margin, v_margin_v / max(v_nom - v_min_req, 0.1))

        br_status = Status.PASS
        if v_load_peak < v_min_req:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Peak load voltage drops to {v_load_peak:.2f} V (< {v_min_req:.2f} V minimum; dV={dv_peak:.2f} V across R={r_eff*1000:.1f} mOhm).",
                    severity=Status.FAIL,
                    suggested_fix=f"Upsize wire gauge (currently {min_awg_used} AWG) or shorten return path.",
                )
            )
        elif amp_sf < 1.1:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Wire ampacity exceeded: {min_awg_used} AWG rated {min_awg_ampacity:.1f} A cont, sees {i_cruise:.1f} A cruise / {i_peak:.1f} A peak (SF={amp_sf:.2f}).",
                    severity=Status.FAIL,
                    suggested_fix="Increase copper gauge by 2 AWG steps.",
                )
            )
        elif fuse_a > 0.0 and fuse_a > 2.5 * min_awg_ampacity:
            br_status = Status.WARN
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Fuse coordination warning: {min_awg_used} AWG tap (cont {min_awg_ampacity:.1f} A) sits downstream of {fuse_a:.0f} A upstream fuse before branch fuse. {fuse_note}",
                    severity=Status.WARN,
                    suggested_fix="Keep unprotected tap stub <80 mm double-insulated in dedicated conduit or move 5A inline fuse directly to MIDI takeoff lug.",
                )
            )

        # CAD 3D route length check (catches hand-estimated wire lengths shorter than real routed CAD paths)
        cad_min_len_m = float(br.get("cad_min_length_m", 0.0) or 0.0)
        decl_route_m = float(br["length_one_way_m"]) if "length_one_way_m" in br else (total_len_mm / 1000.0)
        if cad_min_len_m > 0.0 and decl_route_m < cad_min_len_m * 0.98:
            br_status = Status.FAIL
            culprits.append(
                Culprit(
                    entity=f"Harness_Shorter_Than_CAD_Route:{name}",
                    message=f"Branch '{name}' declared route ({decl_route_m:.2f} m) is shorter than CAD 3D path ({cad_min_len_m:.2f} m)!",
                    severity=Status.FAIL,
                    suggested_fix=f"Update branch length in system.yaml to >= {cad_min_len_m:.2f} m + service slack.",
                )
            )

        # Regulator OCP & multi-actuator hardware stall margin checks
        reg_ocp_a = float(br.get("regulator_ocp_a", 0.0) or 0.0)
        hw_stall_a = float(br.get("hardware_stall_a", 0.0) or 0.0)
        if hw_stall_a <= 0.0 and br.get("actuator_count") and br.get("unit_stall_a"):
            hw_stall_a = float(br["actuator_count"]) * float(br["unit_stall_a"])
        seq_homing = bool(br.get("sequential_homing_enforced", False))
        if reg_ocp_a > 0.0:
            if i_peak > reg_ocp_a * 1.001:
                br_status = Status.FAIL
                culprits.append(
                    Culprit(
                        entity=f"Peak_Exceeds_Regulator_OCP:{name}",
                        message=f"Branch '{name}' peak load {i_peak:.2f} A exceeds regulator OCP limit {reg_ocp_a:.2f} A!",
                        severity=Status.FAIL,
                        suggested_fix="Upsize regulator OCP/buck rating or reduce concurrent branch peak load.",
                    )
                )
            elif i_peak >= reg_ocp_a * 0.95 and br_status != Status.FAIL:
                br_status = Status.WARN
                culprits.append(
                    Culprit(
                        entity=f"Zero_Regulator_OCP_Margin:{name}",
                        message=f"Branch '{name}' peak load {i_peak:.2f} A leaves <5% margin below regulator OCP ({reg_ocp_a:.2f} A).",
                        severity=Status.WARN,
                        suggested_fix="Upsize regulator current capability or add sequential actuator throttling.",
                    )
                )
            if hw_stall_a > reg_ocp_a * 1.001 and not seq_homing:
                if br_status == Status.PASS:
                    br_status = Status.WARN
                culprits.append(
                    Culprit(
                        entity=f"Unthrottled_Stall_Exceeds_OCP:{name}",
                        message=(
                            f"Branch '{name}' hardware stall sum ({hw_stall_a:.2f} A) exceeds regulator OCP ({reg_ocp_a:.2f} A) "
                            "without `sequential_homing_enforced: true`."
                        ),
                        severity=Status.WARN,
                        suggested_fix="Enforce single-axis sequential homing + current caps in firmware or upsize the regulator.",
                    )
                )

        results.append({
            "name": name,
            "v_nom": v_nom,
            "v_min_req": v_min_req,
            "v_load_peak": round(v_load_peak, 3),
            "dv_cruise_v": round(dv_cruise, 3),
            "dv_peak_v": round(dv_peak, 3),
            "dv_peak_pct": round(100.0 * dv_peak / max(v_nom, 1e-6), 2),
            "r_branch_mohm": round(r_branch * 1000.0, 2),
            "r_eff_mohm": round(r_eff * 1000.0, 2),
            "length_mm": round(total_len_mm, 1),
            "min_awg": min_awg_used,
            "ampacity_cont_a": min_awg_ampacity,
            "i_cruise_a": i_cruise,
            "i_peak_a": i_peak,
            "amp_sf": round(amp_sf, 2),
            "p_loss_cruise_w": round(p_loss_cruise, 2),
            "p_loss_peak_w": round(p_loss_peak, 2),
            "status": br_status.value,
        })

    # Diagnostic 2-panel plot
    plot_path = out_dir / "harness_power_flow.png"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.4), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    names = [r["name"] for r in results]
    y_pos = np.arange(len(names))

    for ax in (ax1, ax2):
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color("#334155")

    dv_pcts = [r["dv_peak_pct"] for r in results]
    bar_colors = ["#ef4444" if r["status"] == "FAIL" else ("#f59e0b" if r["status"] == "WARN" else "#22c55e") for r in results]
    ax1.barh(y_pos, dv_pcts, color=bar_colors, alpha=0.9)
    ax1.axvline(5.0, color="#f59e0b", ls="--", lw=1.2, label="5% guideline")
    ax1.set_yticks(y_pos)
    ax1.set_yticklabels(names)
    ax1.invert_yaxis()
    ax1.set_xlabel("Peak Voltage Drop (%)", color="#e2e8f0")
    ax1.set_title("Harness Peak Voltage Drop (incl. Connectors & Temp)", color="#f8fafc", fontsize=10, fontweight="bold")
    ax1.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)
    for i, r in enumerate(results):
        ax1.text(dv_pcts[i] + 0.15, i, f"{r['dv_peak_v']:.2f}V ({r['v_load_peak']:.2f}V)", va="center", color="#f1f5f9", fontsize=8)

    amp_sfs = [min(r["amp_sf"], 6.0) for r in results]
    ax2.barh(y_pos, amp_sfs, color="#38bdf8", alpha=0.9)
    ax2.axvline(1.25, color="#ef4444", ls="--", lw=1.2, label="Min SF 1.25x")
    ax2.set_yticks(y_pos)
    ax2.set_yticklabels([f"{r['min_awg']} AWG" for r in results])
    ax2.invert_yaxis()
    ax2.set_xlabel("Ampacity Safety Factor (capped at 6x)", color="#e2e8f0")
    ax2.set_title("Conductor Ampacity Margin & Cruise/Peak I²R Loss", color="#f8fafc", fontsize=10, fontweight="bold")
    ax2.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)
    for i, r in enumerate(results):
        ax2.text(amp_sfs[i] + 0.08, i, f"{r['amp_sf']:.1f}x ({r['p_loss_peak_w']:.1f}W pk)", va="center", color="#f1f5f9", fontsize=8)

    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    overall = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    return [
        GradeCard(
            check_id="elec.harness_power_flow",
            title="Harness Power Flow, Voltage Drop & Fuse Coordination",
            discipline="power",
            tier=Tier.T1_LIVE_GEOM,
            status=overall,
            summary=(
                f"Audited {len(results)} CAD-measured power branches @ {cu_temp_c:.0f}°C Cu: "
                f"min ampacity SF={worst_amp_sf:.2f}x, total harness loss={tot_cruise_loss_w:.1f}W cruise / {tot_peak_loss_w:.1f}W peak, "
                f"{len(culprits)} finding(s)."
            ),
            solver="env.harness_power",
            margin=round(min(worst_amp_sf - 1.0, worst_v_margin), 2),
            confidence_note="Uses CAD-extracted lengths + 60°C copper resistivity + connector contact resistance.",
            metrics=[
                Metric("Branches Audited", len(results)),
                Metric("Min Ampacity SF", round(worst_amp_sf, 2), "x", ">= 1.25x", round(worst_amp_sf - 1.25, 2), Status.PASS if worst_amp_sf >= 1.25 else Status.FAIL),
                Metric("Cruise Harness Loss", round(tot_cruise_loss_w, 2), "W"),
                Metric("Peak Burst Harness Loss", round(tot_peak_loss_w, 2), "W"),
            ],
            culprits=culprits,
            artifacts=[ArtifactRef("Harness Voltage Drop & Ampacity Chart", str(plot_path), "image")],
            raw={"branches": results},
        )
    ]
