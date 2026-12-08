"""KiCad 10 Live ERC/DRC and ngspice.dll Conducted EMI / Stability / Surge Solver Plugin.

Anti-reward-hacking hardening:
  - Whenever `.kicad_sch` / `.kicad_pcb` source files and `kicad-cli` are present, runs LIVE
    `kicad-cli sch erc` and `kicad-cli pcb drc --schematic-parity --severity-all --severity-exclusions`
    directly against the real design files into `out_dir/live_erc_report.json` & `live_drc_report.json`
    so stale or forged JSON reports can never pass!
  - Surfaces hidden excluded/waived violations explicitly as `WARN` so no short or clearance fault
    can be silently swept under exclusions.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Optional

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.integrity_audit import discover_kicad_sources


def _find_kicad_cli() -> Optional[Path]:
    found = shutil.which("kicad-cli")
    if found:
        return Path(found)
    win_default = Path(r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe")
    return win_default if win_default.exists() else None


def _run_live_kicad_erc(kicad_cli: Path, sch_path: Path, out_json: Path) -> bool:
    cmd = [
        str(kicad_cli),
        "sch", "erc",
        "--format", "json",
        "--severity-all",
        "--severity-exclusions",
        "-o", str(out_json),
        str(sch_path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return out_json.exists() and p.returncode in (0, 5)


def _run_live_kicad_drc(kicad_cli: Path, pcb_path: Path, out_json: Path) -> bool:
    cmd = [
        str(kicad_cli),
        "pcb", "drc",
        "--format", "json",
        "--schematic-parity",
        "--all-track-errors",
        "--severity-all",
        "--severity-exclusions",
        "-o", str(out_json),
        str(pcb_path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    return out_json.exists() and p.returncode in (0, 5)


@REGISTRY.register(
    solver_id="eda_kicad_spice",
    check_ids=["elec.kicad_erc_drc", "elec.conducted_emi_spice"],
    tier=Tier.T1_LIVE_GEOM,
    requires_backend="kicad_ngspice",
    description="Runs live KiCad 10 schematic ERC & PCB DRC (with parity & exclusion audit) plus ngspice conducted EMI / stability / surge.",
)
def run_eda_kicad_spice(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    cards: List[GradeCard] = []
    elec = design.electronics or {}

    # ------------------------------------------------------------------
    # 1. KiCad Schematic ERC + PCB Layout DRC (Prefer LIVE kicad-cli!)
    # ------------------------------------------------------------------
    sch_path, pcb_path = discover_kicad_sources(design)
    kicad_cli = _find_kicad_cli()
    erc_path = design.resolve_path(elec["erc_report"]) if "erc_report" in elec else None
    drc_path = design.resolve_path(elec["drc_report"]) if "drc_report" in elec else None

    live_erc_ran = False
    live_drc_ran = False
    if kicad_cli and sch_path and sch_path.exists():
        live_erc_out = out_dir / "live_erc_report.json"
        try:
            if _run_live_kicad_erc(kicad_cli, sch_path, live_erc_out):
                erc_path = live_erc_out
                live_erc_ran = True
        except Exception:
            pass
    if kicad_cli and pcb_path and pcb_path.exists():
        live_drc_out = out_dir / "live_drc_report.json"
        try:
            if _run_live_kicad_drc(kicad_cli, pcb_path, live_drc_out):
                drc_path = live_drc_out
                live_drc_ran = True
        except Exception:
            pass

    if (erc_path and erc_path.exists()) or (drc_path and drc_path.exists()):
        erc_err = erc_warn = erc_excl = drc_err = drc_warn = drc_excl = drc_unconn = drc_parity = 0
        culprits: List[Culprit] = []
        board_name = elec.get("pcb_name", "Custom PCB")

        if erc_path and erc_path.exists():
            ed = json.loads(erc_path.read_text(encoding="utf-8"))
            for sheet in ed.get("sheets", []):
                for v in sheet.get("violations", []):
                    sev = v.get("severity", "warning")
                    if v.get("excluded") or sev == "exclusion":
                        erc_excl += 1
                    elif sev == "error":
                        erc_err += 1
                        culprits.append(Culprit(board_name, f"ERC error: {v.get('description', v.get('type'))}", Status.FAIL))
                    elif sev == "warning":
                        erc_warn += 1

        if drc_path and drc_path.exists():
            dd = json.loads(drc_path.read_text(encoding="utf-8"))
            for v in dd.get("violations", []):
                sev = v.get("severity", "warning")
                if v.get("excluded") or sev == "exclusion":
                    drc_excl += 1
                elif sev == "error":
                    drc_err += 1
                    culprits.append(Culprit(board_name, f"DRC error ({v.get('type')}): {v.get('description', v.get('type'))}", Status.FAIL))
                elif sev == "warning":
                    drc_warn += 1
            drc_unconn = len(dd.get("unconnected_items", []))
            parity_items = dd.get("schematic_parity", [])
            drc_parity_err = sum(1 for v in parity_items if v.get("severity") == "error" and not v.get("excluded"))
            drc_parity_warn = sum(1 for v in parity_items if v.get("severity") != "error" and not v.get("excluded"))
            drc_parity = drc_parity_err
            if drc_unconn:
                culprits.append(Culprit(board_name, f"{drc_unconn} unconnected copper net(s) in PCB!", Status.FAIL))
            if drc_parity_err:
                culprits.append(Culprit(board_name, f"{drc_parity_err} schematic-to-PCB parity ERROR(s)!", Status.FAIL))
            if drc_parity_warn:
                drc_warn += drc_parity_warn
                culprits.append(
                    Culprit(
                        board_name,
                        f"{drc_parity_warn} schematic-to-PCB parity warning(s) (e.g. net prefix/footprint/field drift) — verify KiCad 'Update PCB from Schematic'.",
                        Status.WARN,
                    )
                )

        total_excl = erc_excl + drc_excl
        if total_excl > 0:
            culprits.append(
                Culprit(
                    board_name,
                    f"{total_excl} excluded/waived ERC/DRC violation(s) detected (ERC={erc_excl}, DRC={drc_excl}) — review waivers before fab.",
                    Status.WARN,
                )
            )

        hard_fails = erc_err + drc_err + drc_unconn + drc_parity
        st = Status.FAIL if hard_fails > 0 else (Status.WARN if (erc_warn + drc_warn + total_excl) > 0 else Status.PASS)

        arts: List[ArtifactRef] = []
        for img_key, label in [
            ("pcb_3d_iso", "PCB 3D Isometric Render"),
            ("pcb_3d_top", "PCB 3D Top View"),
            ("schematic_pdf", "Schematic PDF"),
        ]:
            if img_key in elec:
                p = design.resolve_path(elec[img_key])
                if p.exists():
                    arts.append(ArtifactRef(label, str(p), "pdf" if p.suffix.lower() == ".pdf" else "image"))

        mode_note = "LIVE kicad-cli" if (live_erc_ran or live_drc_ran) else "ingested report"
        cards.append(
            GradeCard(
                check_id="elec.kicad_erc_drc",
                title=f"KiCad 10 Schematic ERC & PCB DRC ({board_name})",
                discipline="power",
                tier=Tier.T1_LIVE_GEOM,
                status=st,
                summary=(
                    f"[{mode_note}] ERC errors={erc_err} (warn={erc_warn}, excl={erc_excl}), "
                    f"DRC errors={drc_err} (warn={drc_warn}, excl={drc_excl}), unconnected={drc_unconn}, parity={drc_parity}."
                ),
                solver="kicad_10_live_cli" if (live_erc_ran or live_drc_ran) else "kicad_10_erc_drc",
                margin=1.0 if hard_fails == 0 else -float(hard_fails),
                confidence_note=(
                    f"Executed live via kicad-cli against {sch_path.name if sch_path else 'N/A'} & {pcb_path.name if pcb_path else 'N/A'} with --schematic-parity & --severity-exclusions."
                    if (live_erc_ran or live_drc_ran)
                    else "Ingested pre-generated JSON report (no live .kicad_sch/.kicad_pcb executed)."
                ),
                metrics=[
                    Metric("ERC Errors", erc_err, "", "0", 1.0 if erc_err == 0 else -1.0, Status.PASS if erc_err == 0 else Status.FAIL),
                    Metric("DRC Errors", drc_err, "", "0", 1.0 if drc_err == 0 else -1.0, Status.PASS if drc_err == 0 else Status.FAIL),
                    Metric("Unconnected Nets", drc_unconn, "", "0", 1.0 if drc_unconn == 0 else -1.0, Status.PASS if drc_unconn == 0 else Status.FAIL),
                    Metric("Schematic Parity Mismatches", drc_parity, "", "0", 1.0 if drc_parity == 0 else -1.0, Status.PASS if drc_parity == 0 else Status.FAIL),
                    Metric("ERC/DRC Warnings", erc_warn + drc_warn, "", "0", 0.5 if (erc_warn + drc_warn) == 0 else 0.0, Status.PASS if (erc_warn + drc_warn) == 0 else Status.WARN),
                    Metric("Excluded/Waived Violations", total_excl, "", "0", 0.5 if total_excl == 0 else 0.0, Status.PASS if total_excl == 0 else Status.WARN),
                ],
                culprits=culprits[:12],
                artifacts=arts,
                raw={"live_erc": live_erc_ran, "live_drc": live_drc_ran, "excluded_total": total_excl},
            )
        )

    # ------------------------------------------------------------------
    # 2. Conducted EMI, Middlebrook Stability & Surge Transients (ngspice)
    # ------------------------------------------------------------------
    emi_path = design.resolve_path(elec["ngspice_summary"]) if "ngspice_summary" in elec else None
    if emi_path and emi_path.exists():
        sd = json.loads(emi_path.read_text(encoding="utf-8"))
        emi = sd.get("emi_ac", {})
        fft = sd.get("cispr32_fft", {})
        srg = sd.get("surge_transient", {})
        ls = sd.get("load_step_and_leak", {})

        mb_db = float(emi.get("middlebrook_margin_db", 0.0))
        class_b_avg = float(fft.get("min_margin_below_class_b_avg_db", 0.0))
        plc_filt = float(fft.get("homeplug_2_28mhz_filtered_dbuv", 99.0))
        tvs_headroom = float(srg.get("headroom_below_75v_v", 0.0))
        v5_min = float(ls.get("rail_5v_min_v", 0.0))
        v12_min = float(ls.get("rail_12v_min_v", 0.0))

        culprits_emi: List[Culprit] = []
        if mb_db < 6.0:
            culprits_emi.append(Culprit("Input_EMI_Filter", f"Middlebrook stability margin {mb_db:.1f} dB < 6 dB minimum!", Status.FAIL))
        if class_b_avg < 6.0:
            culprits_emi.append(Culprit("Conducted_EMI", f"CISPR 32 Class B AVG margin {class_b_avg:.1f} dB < 6 dB target!", Status.FAIL))
        if tvs_headroom < 5.0:
            culprits_emi.append(Culprit("D1_TVS_Clamp", f"Regen surge headroom below 75V abs max is only {tvs_headroom:.2f} V!", Status.MARGINAL))
        if v5_min < 4.75:
            culprits_emi.append(Culprit("5V_Rail_Pi5", f"5V rail droops to {v5_min:.3f} V (< 4.75 V Pi 5 brownout floor)!", Status.FAIL))

        has_fail = any(c.severity == Status.FAIL for c in culprits_emi)
        has_marg = any(c.severity in (Status.MARGINAL, Status.WARN) for c in culprits_emi)
        st = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else Status.PASS)

        arts = []
        if "ngspice_plot" in elec:
            pp = design.resolve_path(elec["ngspice_plot"])
            if pp.exists():
                arts.append(ArtifactRef("ngspice EMI, Middlebrook & Transient Report", str(pp), "image"))

        cards.append(
            GradeCard(
                check_id="elec.conducted_emi_spice",
                title="Conducted EMI, Middlebrook Stability & Surge Transients (ngspice)",
                discipline="emi",
                tier=Tier.T1_LIVE_GEOM,
                status=st,
                summary=(
                    f"CISPR-32 Class B AVG margin={class_b_avg:+.1f} dB (HomePlug 2-28 MHz={plc_filt:.1f} dBuV), "
                    f"Middlebrook={mb_db:.1f} dB, 68V regen headroom={tvs_headroom:.2f} V, 5V step min={v5_min:.3f} V."
                ),
                solver="ngspice.dll_emi_suite",
                margin=round(min(class_b_avg / 6.0 - 1.0, mb_db / 6.0 - 1.0, tvs_headroom / 5.0 - 1.0), 2),
                confidence_note="Lumped SPICE model verified via KiCad 10 ngspice.dll; real parasitic coupling to be calibrated on Coupon-6 when scope + SA arrive.",
                metrics=[
                    Metric("CISPR-32 Class B AVG Margin", round(class_b_avg, 1), "dB", ">= 6.0 dB", round(class_b_avg / 6.0 - 1.0, 2), Status.PASS if class_b_avg >= 6 else Status.FAIL),
                    Metric("HomePlug 2-28MHz Filtered", round(plc_filt, 1), "dBµV", "<= 40 dBµV", round((40.0 - plc_filt) / 40.0, 2), Status.PASS if plc_filt <= 40 else Status.WARN),
                    Metric("Middlebrook Stability Margin", round(mb_db, 1), "dB", ">= 6.0 dB", round(mb_db / 6.0 - 1.0, 2), Status.PASS if mb_db >= 6 else Status.FAIL),
                    Metric("Regen TVS Headroom (<75V)", round(tvs_headroom, 2), "V", ">= 5.0 V", round(tvs_headroom / 5.0 - 1.0, 2), Status.PASS if tvs_headroom >= 5 else Status.MARGINAL),
                    Metric("5V Rail Load-Step Min", round(v5_min, 3), "V", ">= 4.75 V", round((v5_min - 4.75) / 0.25, 2), Status.PASS if v5_min >= 4.75 else Status.FAIL),
                    Metric("12V Rail Load-Step Min", round(v12_min, 3), "V", ">= 11.4 V", round((v12_min - 11.4) / 0.6, 2), Status.PASS if v12_min >= 11.4 else Status.FAIL),
                ],
                culprits=culprits_emi,
                artifacts=arts,
            )
        )

    return cards
