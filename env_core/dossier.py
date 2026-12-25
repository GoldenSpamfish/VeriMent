"""Self-Contained Interactive HTML Go / No-Go Design Readiness Dossier Generator.

Produces a clean, single-view engineering review dashboard (`readiness_dossier.html`) with:
  - Executive Go / Conditional-Go / No-Go Verdict Banner + Gate-1 Coverage Ring
  - Discipline Traffic-Light Breakdown (Structure, DFM, Assembly, Fluids, Dynamics, Power, EMI, Thermal, Software)
  - Explicit Blind-Spot / Unverified Risk Audit (Gate 1 CDR vs Gate 2 Bench HITL vs Gate 3 Build)
  - Expandable GradeCards with quantitative metrics, safety margins, culprits, and suggested AI fixes
  - Full-resolution interactive Lightbox (`<dialog>`) for FEA heatmaps, assembly GIFs, EMI plots, swim replays
  - Staged BOM Spend Plan (Spend $0 -> Gate 2 Bench HITL Electronics -> Gate 3 Full Build)
  - Execution Backend Readiness Panel (Native Windows vs optional WSL2/Docker Tier-2 solvers)
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
import json
from pathlib import Path
import shutil
from typing import Any, Dict, List, Optional

from env_core.backends import BackendProbe, probe_backends
from env_core.schema import CoverageReport, DesignIR, GradeCard, Status


STATUS_META = {
    "PASS":       ("#22c55e", "rgba(34,197,94,0.14)",   "PASS"),
    "MARGINAL":   ("#f59e0b", "rgba(245,158,11,0.16)",  "MARGINAL"),
    "WARN":       ("#eab308", "rgba(234,179,8,0.16)",   "WARN"),
    "FAIL":       ("#ef4444", "rgba(239,68,68,0.16)",   "FAIL"),
    "ERROR":      ("#ef4444", "rgba(239,68,68,0.16)",   "ERROR"),
    "UNVERIFIED": ("#94a3b8", "rgba(148,163,184,0.14)", "UNVERIFIED"),
    "SKIPPED":    ("#64748b", "rgba(100,116,139,0.14)", "SKIPPED"),
}

VERDICT_META = {
    "NOT_CHECKED":    ("#b8b8b8", "rgba(184,184,184,0.12)", "NOT CHECKED — NO REQUIRED CHECK HAS RUN"),
    "GO":             ("#22c55e", "rgba(34,197,94,0.15)",   "GO — READY FOR HARDWARE PROCUREMENT"),
    "CONDITIONAL_GO": ("#f59e0b", "rgba(245,158,11,0.15)",  "CONDITIONAL GO — REVIEW OPEN RISKS / SAFE FOR GATE-2 BENCH HITL"),
    "NO_GO":          ("#ef4444", "rgba(239,68,68,0.16)",   "NO-GO — RESOLVE GATE-1 BLOCKERS BEFORE ORDERING"),
}


def _stage_asset(src_path: str | Path, assets_dir: Path, prefix: str = "") -> Optional[str]:
    p = Path(src_path)
    if not p.exists() or not p.is_file():
        return None
    assets_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"{prefix}_{p.name}" if prefix else p.name
    dst = assets_dir / safe_name
    if not dst.exists() or dst.stat().st_mtime_ns != p.stat().st_mtime_ns:
        shutil.copy2(p, dst)
    return f"assets/{safe_name}"


def _esc(val: Any) -> str:
    return html.escape(str(val))


def generate_dossier(
    design: DesignIR,
    cards: List[GradeCard],
    coverage: CoverageReport,
    out_dir: Path,
    *,
    backends: Optional[Dict[str, BackendProbe]] = None,
    filename: str = "readiness_dossier.html",
    coverage_filename: str = "coverage_report.json",
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = out_dir / "assets"
    backends = backends or probe_backends()

    # Stage hero visuals from system.yaml
    staged_visuals: List[Dict[str, str]] = []
    for idx, vis in enumerate(design.visuals):
        vp = design.resolve_path(vis["path"])
        rel = _stage_asset(vp, assets_dir, prefix=f"vis{idx}")
        if rel:
            staged_visuals.append({
                "label": vis.get("label", vp.stem),
                "rel": rel,
                "kind": "gif" if vp.suffix.lower() == ".gif" else "image",
            })

    # Stage card artifacts
    card_artifacts: Dict[str, List[Dict[str, str]]] = {}
    for card in cards:
        lst: List[Dict[str, str]] = []
        for aidx, art in enumerate(card.artifacts):
            rel = _stage_asset(art.path, assets_dir, prefix=f"{card.check_id.replace('.', '_')}_{aidx}")
            if rel:
                lst.append({"label": art.label, "rel": rel, "kind": art.kind})
        card_artifacts[card.check_id] = lst

    # Group coverage by discipline for matrix
    disciplines: Dict[str, Dict[str, int]] = {}
    for item in coverage.items:
        d = disciplines.setdefault(item.discipline, {"PASS": 0, "WARN": 0, "FAIL": 0, "UNVERIFIED": 0, "total": 0})
        d["total"] += 1
        st = item.status.value
        if st == "PASS":
            d["PASS"] += 1
        elif st in ("MARGINAL", "WARN"):
            d["WARN"] += 1
        elif st in ("FAIL", "ERROR"):
            d["FAIL"] += 1
        else:
            d["UNVERIFIED"] += 1

    v_col, v_bg, v_banner = VERDICT_META.get(coverage.verdict, VERDICT_META["CONDITIONAL_GO"])
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # Build discipline chips HTML
    disc_cards_html = []
    for disc, cnt in sorted(disciplines.items()):
        if cnt["FAIL"] > 0:
            col = "#ef4444"
        elif cnt["WARN"] > 0:
            col = "#f59e0b"
        elif cnt["PASS"] > 0 and cnt["UNVERIFIED"] == 0:
            col = "#22c55e"
        elif cnt["PASS"] > 0:
            col = "#f26c1d"
        else:
            col = "#94a3b8"
        disc_cards_html.append(
            f"""<button class="disc-card" data-filter="{_esc(disc)}" style="--accent:{col}">
              <div class="disc-name">{_esc(disc.upper())}</div>
              <div class="disc-counts">
                <span class="c-pass">{cnt['PASS']}P</span>
                <span class="c-warn">{cnt['WARN']}W</span>
                <span class="c-fail">{cnt['FAIL']}F</span>
                <span class="c-unv">{cnt['UNVERIFIED']}U</span>
              </div>
            </button>"""
        )

    # Build Hero Visual Strip HTML
    hero_html = ""
    if staged_visuals:
        thumbs = []
        for v in staged_visuals:
            thumbs.append(
                f"""<figure class="hero-thumb" onclick="openLightbox('{_esc(v['rel'])}', '{_esc(v['label'])}')">
                  <img src="{_esc(v['rel'])}" alt="{_esc(v['label'])}" loading="lazy">
                  <figcaption>{_esc(v['label'])}</figcaption>
                </figure>"""
            )
        hero_html = f"""<section class="panel">
          <div class="panel-head"><h2>Design Visuals &amp; Assembly Evidence</h2><span class="hint">Click any image or animation to inspect full-size</span></div>
          <div class="hero-grid">{''.join(thumbs)}</div>
        </section>"""

    # Build Coverage & Check Cards grouped by Gate
    def _render_check_row(item) -> str:
        st_val = item.status.value
        col, bg, lbl = STATUS_META.get(st_val, STATUS_META["UNVERIFIED"])
        card: Optional[GradeCard] = item.card
        req_tag = '<span class="tag tag-req">REQ</span>' if item.required else '<span class="tag tag-opt">OPT</span>'
        tier_tag = f'<span class="tag tag-tier">T{item.tier}</span>'
        disc_tag = f'<span class="tag tag-disc">{_esc(item.discipline)}</span>'

        if card is None:
            hint = "Solver registered (enable tier/backend to run)" if item.solver_available else "Planned solver plugin — tracked as explicit blind spot"
            return f"""<details class="check-card" data-disc="{_esc(item.discipline)}" data-status="{_esc(st_val)}">
              <summary>
                <span class="badge" style="color:{col};background:{bg};border-color:{col}">{lbl}</span>
                <div class="check-main">
                  <div class="check-title">{_esc(item.title)} <span class="cid">{_esc(item.check_id)}</span></div>
                  <div class="check-sub">{_esc(item.rationale)}</div>
                </div>
                <div class="check-tags">{disc_tag}{tier_tag}{req_tag}</div>
              </summary>
              <div class="check-body">
                <p class="unv-note"><strong>Status:</strong> Not yet verified. {_esc(hint)}.</p>
              </div>
            </details>"""

        # Metrics table
        m_rows = []
        for m in card.metrics:
            mc, mbg, mlbl = STATUS_META.get(m.status.value, STATUS_META["PASS"])
            m_rows.append(
                f"""<tr>
                  <td>{_esc(m.name)}</td>
                  <td class="num"><strong>{_esc(m.value)}</strong> {_esc(m.unit)}</td>
                  <td class="num">{_esc(m.limit or '—')}</td>
                  <td><span class="mini-badge" style="color:{mc};background:{mbg}">{mlbl}</span></td>
                </tr>"""
            )
        metrics_html = (
            f"""<table class="metrics-tbl"><thead><tr><th>Metric</th><th>Measured / Sim</th><th>Limit</th><th>Status</th></tr></thead>
            <tbody>{''.join(m_rows)}</tbody></table>"""
            if m_rows else ""
        )

        # Culprits & Actionable Fixes
        culp_html = ""
        if card.culprits:
            c_items = []
            for c in card.culprits:
                cc, cbg, clbl = STATUS_META.get(c.severity.value, STATUS_META["WARN"])
                fix = f'<div class="culp-fix"><strong>Suggested Fix:</strong> {_esc(c.suggested_fix)}</div>' if c.suggested_fix else ""
                pct = f' <span class="tag tag-tier">{c.contribution_pct:.0f}% impact</span>' if c.contribution_pct is not None else ""
                c_items.append(
                    f"""<div class="culprit" style="border-left-color:{cc};background:{cbg}">
                      <div class="culp-head"><span class="mini-badge" style="color:{cc}">{clbl}</span> <strong>{_esc(c.entity)}</strong>{pct}</div>
                      <div class="culp-msg">{_esc(c.message)}</div>
                      {fix}
                    </div>"""
                )
            culp_html = f'<div class="culprits-wrap"><h4>Findings &amp; Actionable Fixes</h4>{"".join(c_items)}</div>'

        # Artifacts
        arts_html = ""
        arts = card_artifacts.get(card.check_id, [])
        if arts:
            a_cards = []
            for a in arts:
                if a["kind"] in ("image", "gif"):
                    a_cards.append(
                        f"""<figure class="art-thumb" onclick="openLightbox('{_esc(a['rel'])}', '{_esc(a['label'])}')">
                          <img src="{_esc(a['rel'])}" alt="{_esc(a['label'])}" loading="lazy">
                          <figcaption>{_esc(a['label'])}</figcaption>
                        </figure>"""
                    )
                else:
                    a_cards.append(
                        f'<a class="art-link" href="{_esc(a["rel"])}" target="_blank">Open {_esc(a["label"])} ({_esc(a["kind"])})</a>'
                    )
            arts_html = f'<div class="art-grid">{"".join(a_cards)}</div>'

        conf_html = f'<div class="conf-note"><strong>Solver &amp; Confidence:</strong> <code>{_esc(card.solver)}</code> ({card.elapsed_s:.2f}s) — {_esc(card.confidence_note)}</div>' if card.confidence_note else f'<div class="conf-note"><strong>Solver:</strong> <code>{_esc(card.solver)}</code> ({card.elapsed_s:.2f}s)</div>'
        open_attr = " open" if st_val in ("FAIL", "ERROR", "MARGINAL") else ""

        return f"""<details class="check-card" data-disc="{_esc(item.discipline)}" data-status="{_esc(st_val)}"{open_attr}>
          <summary>
            <span class="badge" style="color:{col};background:{bg};border-color:{col}">{lbl}</span>
            <div class="check-main">
              <div class="check-title">{_esc(card.title)} <span class="cid">{_esc(item.check_id)}</span></div>
              <div class="check-sub">{_esc(card.summary)}</div>
            </div>
            <div class="check-tags">{disc_tag}{tier_tag}{req_tag}</div>
          </summary>
          <div class="check-body">
            {culp_html}
            {metrics_html}
            {arts_html}
            {conf_html}
          </div>
        </details>"""

    gate1_items = [i for i in coverage.items if i.gate == "gate1_cdr"]
    gate2_items = [i for i in coverage.items if i.gate == "gate2_hitl"]
    gate3_items = [i for i in coverage.items if i.gate == "gate3_build"]

    # Non-Bolted Declared Joints Quarantine Table (Human Sign-Off Panel)
    declared_joints_html = ""
    dj_rows_data: List[Dict[str, Any]] = []
    ret_card = next((c for c in cards if c.check_id == "mech.retention_graph"), None)
    if ret_card and isinstance(ret_card.raw, dict) and isinstance(ret_card.raw.get("declared_joint_audit"), dict):
        dj_rows_data = list(ret_card.raw["declared_joint_audit"].get("joints") or [])
    elif (design.mechanical or {}).get("retention_config"):
        from solvers.retention_joint_proof import audit_project_declared_joints

        dj_fallback = audit_project_declared_joints(design, out_dir, load_meshes=False)
        if dj_fallback:
            dj_rows_data = list(dj_fallback.get("joints") or [])

    if dj_rows_data:
        dj_tr: List[str] = []
        n_dj_fail = sum(1 for r in dj_rows_data if r.get("status") == "FAIL")
        n_dj_unlocked = sum(1 for r in dj_rows_data if not r.get("locked"))
        for r in dj_rows_data:
            st_r = str(r.get("status", "PASS"))
            rc, rbg, rlbl = STATUS_META.get(st_r, STATUS_META["WARN"])
            lk = bool(r.get("locked", False))
            lk_badge = (
                "<span class='mini-badge' style='color:#4ec968;background:rgba(78,201,104,0.14);border:1px solid #2f6e3e'>LOCKED ✓</span>"
                if lk
                else "<span class='mini-badge' style='color:#f5d276;background:rgba(245,158,11,0.16);border:1px solid #8a6a1c'>UNAPPROVED</span>"
            )
            dj_tr.append(
                f"<tr>"
                f"<td><strong>{_esc(r.get('a', ''))}</strong> &harr; <strong>{_esc(r.get('b', ''))}</strong>"
                f"<div style='color:#9a9a9a;font-size:11px'>{_esc(str(r.get('note', ''))[:130])}</div></td>"
                f"<td><code>{_esc(r.get('mechanism', ''))}</code></td>"
                f"<td>{_esc(r.get('force_source', '—'))}</td>"
                f"<td style='font-family:Consolas,monospace;font-size:11.5px'>{_esc(r.get('proof_summary', '—'))}</td>"
                f"<td>{lk_badge}</td>"
                f"<td><span class='mini-badge' style='color:{rc};background:{rbg}'>{rlbl}</span></td>"
                f"</tr>"
            )
        hdr_note = (
            f"{len(dj_rows_data)} non-bolted joint(s) · {n_dj_fail} FAIL · {n_dj_unlocked} awaiting human lock via <code>env-lock.exe</code>"
        )
        declared_joints_html = f"""<section class="panel">
          <div class="panel-head"><h2>Non-Bolted Declared Joints — Human Sign-Off Quarantine</h2><span class="hint">{hdr_note}</span></div>
          <table class="metrics-tbl">
            <thead><tr><th>Parent &harr; Child</th><th>Mechanism</th><th>Verified Force Source</th><th>B-Rep &amp; Physics Proof</th><th>Lock Sign-Off</th><th>Status</th></tr></thead>
            <tbody>{''.join(dj_tr)}</tbody>
          </table>
        </section>"""

    # Optimization Targets & Custom Primary Requirements Scorecards
    opt_html = ""
    raw_opts = (design.requirements or {}).get("optimization_targets") or []
    raw_cust = (design.requirements or {}).get("custom_requirements") or []
    if raw_opts or raw_cust:
        from env_core.reqs_studio import _extract_numeric_telemetry

        cards_dict_map = {c.check_id: c.to_dict() for c in cards}
        tel_nums = _extract_numeric_telemetry(design, cards_dict_map)

        if raw_opts:
            opt_rows = []
            for t in raw_opts:
                if not isinstance(t, dict):
                    continue
                name = str(t.get("name", t.get("id", "Target")))
                direction = str(t.get("direction", "maximize")).lower()
                unit = str(t.get("unit", ""))
                prio = str(t.get("priority", "medium")).upper()
                src_t = str(t.get("source", "user_primary")).lower()
                src_badge = (
                    "<span class='mini-badge' style='color:#ffb880;border:1px solid #f26c1d;background:rgba(242,108,29,0.16)'>★ PRIMARY</span>"
                    if src_t == "user_primary"
                    else "<span class='mini-badge' style='color:#c8b282;border:1px dashed #8a7852;background:#242424'>AI-INFERRED</span>"
                )
                ref_v = float(t["reference"]) if t.get("reference") not in (None, "") else None
                mkey = str(t.get("metric_key", ""))
                cur_v = tel_nums.get(mkey) if mkey else None
                notes = str(t.get("notes", ""))

                arrow = "MAX ↑" if direction == "maximize" else "MIN ↓"
                ref_txt = f"{'>=' if direction=='maximize' else '<='} {ref_v:g} {unit}".strip() if ref_v is not None else "Open-ended (no fixed cap)"
                cur_txt = f"{cur_v:g} {unit}".strip() if cur_v is not None else "—"
                if cur_v is not None and ref_v is not None:
                    beats = (cur_v >= ref_v) if direction == "maximize" else (cur_v <= ref_v)
                    pct = 100.0 * (cur_v - ref_v) / max(abs(ref_v), 1e-6)
                    col_o = "#22c55e" if beats else "#f59e0b"
                    lbl_o = f"{'BEATING REF' if beats else 'PUSHING'} ({pct:+.1f}%)"
                elif cur_v is not None:
                    col_o = "#ffaa66"
                    lbl_o = "OPEN PUSH"
                else:
                    col_o = "#9a9a9a"
                    lbl_o = "TRACKING"
                opt_rows.append(
                    f"<tr><td>{src_badge}</td><td><strong>{_esc(name)}</strong><div style='color:#9a9a9a;font-size:11.5px'>{_esc(notes)}</div></td>"
                    f"<td><code>{arrow}</code></td><td><code>{_esc(prio)}</code></td>"
                    f"<td><strong>{_esc(cur_txt)}</strong></td><td>{_esc(ref_txt)}</td>"
                    f"<td><span class='mini-badge' style='color:{col_o}'>{_esc(lbl_o)}</span></td></tr>"
                )
            if opt_rows:
                opt_html += f"""<section class="panel">
                  <div class="panel-head"><h2>Optimization Targets (Push As Far As Possible)</h2><span class="hint">Edit via <code>env-reqs.exe system.yaml</code> — open-ended goals &amp; expected reference baselines</span></div>
                  <table class="metrics-tbl">
                    <thead><tr><th>Origin</th><th>Target &amp; Intent</th><th>Goal</th><th>Priority</th><th>Current</th><th>Expected Reference</th><th>Progress</th></tr></thead>
                    <tbody>{''.join(opt_rows)}</tbody>
                  </table>
                </section>"""

        if raw_cust:
            cust_rows = []
            for r in raw_cust:
                if not isinstance(r, dict):
                    continue
                rname = str(r.get("name", r.get("id", "Requirement")))
                op = str(r.get("operator", ">="))
                val_r = float(r.get("value", 0.0))
                unit_r = str(r.get("unit", ""))
                src_r = str(r.get("source", "user_primary")).lower()
                src_badge = (
                    "<span class='mini-badge' style='color:#ffb880;border:1px solid #f26c1d;background:rgba(242,108,29,0.16)'>★ PRIMARY</span>"
                    if src_r == "user_primary"
                    else "<span class='mini-badge' style='color:#c8b282;border:1px dashed #8a7852;background:#242424'>AI-INFERRED</span>"
                )
                mkey = str(r.get("metric_key", ""))
                cur_v = tel_nums.get(mkey) if mkey else None
                notes = str(r.get("notes", ""))
                cur_txt = f"{cur_v:g} {unit_r}".strip() if cur_v is not None else "Manual check"
                if cur_v is not None:
                    ok = (cur_v >= val_r) if op == ">=" else ((cur_v <= val_r) if op == "<=" else abs(cur_v - val_r) <= 1e-6)
                    st_col, st_lbl = ("#22c55e", "PASS") if ok else ("#ef4444", "FAIL")
                else:
                    st_col, st_lbl = ("#ffaa66", "TRACKED")
                cust_rows.append(
                    f"<tr><td>{src_badge}</td><td><strong>{_esc(rname)}</strong><div style='color:#9a9a9a;font-size:11.5px'>{_esc(notes)}</div></td>"
                    f"<td><code>{_esc(op)} {val_r:g} {_esc(unit_r)}</code></td>"
                    f"<td><strong>{_esc(cur_txt)}</strong></td>"
                    f"<td><span class='mini-badge' style='color:{st_col}'>{st_lbl}</span></td></tr>"
                )
            if cust_rows:
                opt_html += f"""<section class="panel">
                  <div class="panel-head"><h2>User-Defined Custom Hard Requirements</h2><span class="hint">Pinned in <code>requirements.lock.json</code> via <code>env-reqs.exe</code></span></div>
                  <table class="metrics-tbl">
                    <thead><tr><th>Origin</th><th>Requirement &amp; Rationale</th><th>Limit</th><th>Measured / Sim</th><th>Status</th></tr></thead>
                    <tbody>{''.join(cust_rows)}</tbody>
                  </table>
                </section>"""

    # Staged BOM Spend Plan
    bom_html = ""
    if design.bom_staging:
        stage_blocks = []
        total_est = 0.0
        for stage_key, stage_label in [
            ("gate1_digital", "Gate 1 — Digital CDR & Pilot Sim"),
            ("gate2_bench_hitl", "Gate 2 — Avionics & Control Bench HITL"),
            ("gate3_full_build", "Gate 3 — Full Propulsion & Mechanical Build"),
        ]:
            stg = design.bom_staging.get(stage_key)
            if not stg:
                continue
            cost = float(stg.get("estimated_cost_usd", 0.0))
            total_est += cost
            items_li = "".join(f"<li>{_esc(x)}</li>" for x in stg.get("items", []))
            stage_blocks.append(
                f"""<div class="bom-stage">
                  <div class="bom-stage-head">
                    <h3>{_esc(stage_label)}</h3>
                    <span class="bom-cost">${cost:,.0f}</span>
                  </div>
                  <p class="bom-goal">{_esc(stg.get('goal', ''))}</p>
                  <ul>{items_li}</ul>
                </div>"""
            )
        bom_html = f"""<section class="panel">
          <div class="panel-head"><h2>Staged Spend &amp; De-Risking Plan</h2><span class="hint">Total est. hardware: ${total_est:,.0f} — buy only after previous gate passes</span></div>
          <div class="bom-grid">{''.join(stage_blocks)}</div>
        </section>"""

    # Execution backends table
    backend_rows = []
    for k, b in backends.items():
        bc = "#22c55e" if b.available else "#94a3b8"
        bl = "READY" if b.available else "OPTIONAL / NOT INSTALLED"
        backend_rows.append(
            f"<tr><td><strong>{_esc(b.name)}</strong></td><td><span class='mini-badge' style='color:{bc}'>{bl}</span></td><td>{_esc(b.detail)}</td></tr>"
        )

    # Interactive Pilot & Requirements Launch Banner
    pilot_banner = f"""<div class="pilot-callout">
          <div>
            <strong>Workbench Tools Ready:</strong> Review/edit requirements, primary vs. AI-inferred tags &amp; optimization targets in <code>env-reqs</code>{f" or pilot <code>{_esc(design.name)}</code> live in 3D via <code>env-pilot</code>" if design.domain == "rov" else ""}.
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <code>env-reqs "{_esc(design.manifest_path)}"</code>
            {f'<code>env-pilot "{_esc(design.manifest_path)}"</code>' if design.domain == "rov" else ""}
          </div>
        </div>"""

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Readiness Dossier — {_esc(design.name)}</title>
  <style>
    :root {{
      --bg: #121212;
      --panel: #1e1e1e;
      --panel-2: #252525;
      --header: #262626;
      --border: #383838;
      --border-sub: #2a2a2a;
      --text: #e6e6e6;
      --muted: #9a9a9a;
      --accent: #d95a11;
      --accent-bright: #f26c1d;
      --accent-bar: #b84a0c;
      --accent-tint: rgba(242, 108, 29, 0.14);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      border-top: 2px solid var(--accent);
      font-size: 13px;
      line-height: 1.45;
    }}
    .wrap {{ max-width: 1360px; margin: 0 auto; padding: 18px 20px 48px; }}
    header.top {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 14px;
      background: #212121; border: 1px solid var(--border); padding: 12px 16px; margin-bottom: 14px;
    }}
    header.top h1 {{ margin: 0; font-size: 1.35rem; font-weight: 700; letter-spacing: -0.01em; }}
    .meta {{ color: var(--muted); font-size: 11.5px; font-family: Consolas, monospace; margin-top: 3px; }}
    .verdict-box {{
      display: grid; grid-template-columns: 1fr auto; gap: 16px; align-items: center;
      padding: 12px 16px; border: 1px solid {v_col}; border-left: 4px solid {v_col};
      background: {v_bg}; margin-bottom: 14px;
    }}
    .verdict-title {{ font-size: 1.05rem; font-weight: 800; color: {v_col}; letter-spacing: 0.03em; }}
    .verdict-reason {{ margin: 4px 0 0; color: var(--text); font-size: 12.5px; }}
    .kpi-strip {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .kpi {{
      background: #171717; border: 1px solid var(--border);
      padding: 7px 12px; min-width: 88px; text-align: center; font-variant-numeric: tabular-nums;
    }}
    .kpi .v {{ font-size: 1.2rem; font-weight: 700; font-family: Consolas, monospace; display: block; }}
    .kpi .k {{ font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; }}
    .pilot-callout {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      background: #1c1917; border: 1px solid var(--border); border-left: 3px solid var(--accent-bright);
      padding: 9px 14px; margin-bottom: 14px; font-size: 12px;
    }}
    .pilot-callout code {{
      background: #101010; border: 1px solid #404040; padding: 3px 8px; border-radius: 2px;
      color: #ffae70; font-family: Consolas, monospace; font-size: 11.5px;
    }}
    .panel {{
      background: var(--panel); border: 1px solid var(--border);
      padding: 0; margin-bottom: 14px;
    }}
    .panel-head {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      background: var(--header); border-bottom: 1px solid var(--border); padding: 7px 12px;
    }}
    .panel-head h2 {{ margin: 0; font-size: 12.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.03em; }}
    .panel > :not(.panel-head) {{ margin: 12px; }}
    .panel > table.metrics-tbl {{ margin: 0; width: 100%; }}
    .hint {{ color: var(--muted); font-size: 11.5px; }}
    .disc-grid {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .disc-card {{
      cursor: pointer; background: var(--panel-2); color: var(--text);
      border: 1px solid var(--border); border-top: 2px solid var(--accent);
      padding: 7px 11px; min-width: 116px; text-align: left;
    }}
    .disc-card:hover, .disc-card.active {{ background: #2d2d2d; border-color: var(--accent-bright); }}
    .disc-name {{ font-size: 10.5px; font-weight: 700; color: var(--muted); letter-spacing: 0.05em; }}
    .disc-counts {{ margin-top: 3px; font-size: 12px; font-weight: 700; font-family: Consolas, monospace; display: flex; gap: 7px; }}
    .c-pass {{ color: #4ec968; }} .c-warn {{ color: #e5b53a; }} .c-fail {{ color: #f15b5b; }} .c-unv {{ color: #8c8c8c; }}
    .hero-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }}
    .hero-thumb, .art-thumb {{
      margin: 0; cursor: zoom-in; background: #141414; border: 1px solid var(--border);
      overflow: hidden;
    }}
    .hero-thumb:hover, .art-thumb:hover {{ border-color: var(--accent-bright); }}
    .hero-thumb img, .art-thumb img {{ width: 100%; height: 155px; object-fit: cover; display: block; background: #0c0c0c; }}
    .hero-thumb figcaption, .art-thumb figcaption {{ padding: 5px 8px; font-size: 11px; color: var(--muted); background: #1b1b1b; border-top: 1px solid var(--border-sub); }}
    .filter-bar {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 12px !important; }}
    .fbtn {{
      cursor: pointer; background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
      border-radius: 2px; padding: 4px 10px; font-size: 11.5px; font-weight: 600;
    }}
    .fbtn:hover {{ background: #303030; }}
    .fbtn.active {{ background: var(--accent-tint); border-color: var(--accent-bright); color: #ffb380; }}
    details.check-card {{
      background: #171717; border: 1px solid var(--border);
      margin-bottom: 6px; overflow: hidden;
    }}
    details.check-card[open] > summary {{ background: #222222; border-bottom: 1px solid var(--border); }}
    details.check-card summary {{
      list-style: none; cursor: pointer; padding: 8px 12px;
      display: grid; grid-template-columns: 92px 1fr auto; gap: 12px; align-items: center;
    }}
    details.check-card summary:hover {{ background: #232323; }}
    details.check-card summary::-webkit-details-marker {{ display: none; }}
    .badge {{
      display: inline-block; text-align: center; font-size: 10.5px; font-weight: 700; font-family: Consolas, monospace;
      padding: 2px 6px; border-radius: 2px; border: 1px solid; letter-spacing: 0.04em;
    }}
    .mini-badge {{ font-size: 10.5px; font-weight: 700; font-family: Consolas, monospace; padding: 1px 6px; border-radius: 2px; }}
    .check-title {{ font-weight: 600; font-size: 12.5px; }}
    .cid {{ font-family: Consolas, monospace; font-size: 11px; color: var(--muted); font-weight: 400; margin-left: 6px; }}
    .check-sub {{ color: var(--muted); font-size: 11.5px; margin-top: 2px; }}
    .check-tags {{ display: flex; gap: 5px; flex-wrap: wrap; justify-content: flex-end; }}
    .tag {{ font-size: 10px; font-family: Consolas, monospace; padding: 1px 6px; border-radius: 2px; font-weight: 600; text-transform: uppercase; }}
    .tag-disc {{ background: var(--accent-tint); color: #ffaa66; border: 1px solid rgba(242,108,29,0.35); }}
    .tag-tier {{ background: #262626; color: #bdbdbd; border: 1px solid #3c3c3c; }}
    .tag-req {{ background: rgba(241,91,91,0.14); color: #f89696; border: 1px solid rgba(241,91,91,0.35); }}
    .tag-opt {{ background: #222222; color: #8c8c8c; border: 1px solid #353535; }}
    .check-body {{ padding: 8px 12px 12px; background: #141414; }}
    .metrics-tbl {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12px; font-variant-numeric: tabular-nums; }}
    .metrics-tbl th, .metrics-tbl td {{ padding: 5px 9px; border-bottom: 1px solid var(--border-sub); border-right: 1px solid #222222; text-align: left; }}
    .metrics-tbl th {{ background: #202020; color: var(--muted); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.04em; }}
    .metrics-tbl tr:nth-child(even) td {{ background: #161616; }}
    .metrics-tbl td.num {{ font-family: Consolas, monospace; }}
    .culprits-wrap h4 {{ margin: 8px 0 6px; font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; }}
    .culprit {{ padding: 7px 10px; border-left: 3px solid; margin-bottom: 6px; font-size: 12px; }}
    .culp-msg {{ margin-top: 3px; }}
    .culp-fix {{ margin-top: 4px; color: #ffbe85; font-size: 11.5px; }}
    .art-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; margin-top: 10px; }}
    .art-thumb img {{ height: 190px; object-fit: contain; background: #101010; }}
    .art-link {{ display: inline-block; padding: 5px 10px; background: var(--panel-2); border: 1px solid var(--border); color: #ffae70; text-decoration: none; font-size: 12px; font-family: Consolas, monospace; }}
    .conf-note {{ margin-top: 8px; font-size: 11px; color: var(--muted); font-family: Consolas, monospace; }}
    .unv-note {{ margin: 8px 0 0; color: var(--muted); font-size: 12px; }}
    .bom-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 10px; }}
    .bom-stage {{ background: #171717; border: 1px solid var(--border); border-top: 2px solid var(--accent); padding: 10px 12px; }}
    .bom-stage-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }}
    .bom-stage-head h3 {{ margin: 0; font-size: 12.5px; }}
    .bom-cost {{ font-size: 14px; font-weight: 800; font-family: Consolas, monospace; color: var(--accent-bright); }}
    .bom-goal {{ color: var(--muted); font-size: 11.5px; margin: 5px 0 8px; }}
    .bom-stage ul {{ margin: 0; padding-left: 16px; font-size: 12px; color: #cccccc; }}
    dialog#lightbox {{
      max-width: 94vw; max-height: 92vh; padding: 10px; background: #141414; color: var(--text);
      border: 1px solid var(--accent);
    }}
    dialog#lightbox::backdrop {{ background: rgba(0,0,0,0.82); }}
    dialog#lightbox img {{ max-width: 90vw; max-height: 80vh; display: block; margin: 0 auto; }}
    .lb-bar {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; gap: 12px; background: var(--accent-bar); padding: 5px 10px; color: #fff; }}
    .lb-close {{ cursor: pointer; background: #212121; color: #fff; border: 1px solid #444; padding: 3px 9px; font-size: 11.5px; }}
    @media (max-width: 780px) {{
      .verdict-box {{ grid-template-columns: 1fr; }}
      details.check-card summary {{ grid-template-columns: 88px 1fr; }}
      .check-tags {{ grid-column: 1 / -1; justify-content: flex-start; }}
    }}
  </style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>{_esc(design.name)} — Design Readiness Dossier</h1>
      <div class="meta">Project <code>{_esc(design.project_id)}</code> · Domain <code>{_esc(design.domain)}</code> · Rev <code>{_esc(design.version)}</code> · Generated {now_str}</div>
      <div class="meta">{_esc(design.description)}</div>
    </div>
  </header>

  <section class="verdict-box">
    <div>
      <div class="verdict-title">{v_banner}</div>
      <p class="verdict-reason">{_esc(coverage.verdict_reason)}</p>
    </div>
    <div class="kpi-strip">
      <div class="kpi"><span class="v" style="color:var(--accent-bright)">{coverage.coverage_pct:.0f}%</span><span class="k">CDR Coverage</span></div>
      <div class="kpi"><span class="v" style="color:#22c55e">{coverage.gate1_pass_count}</span><span class="k">Pass</span></div>
      <div class="kpi"><span class="v" style="color:#f59e0b">{coverage.gate1_marginal_count}</span><span class="k">Warn/Marg</span></div>
      <div class="kpi"><span class="v" style="color:#ef4444">{coverage.gate1_fail_count}</span><span class="k">Fail</span></div>
      <div class="kpi"><span class="v" style="color:#94a3b8">{coverage.gate1_unverified_count}</span><span class="k">Unverified</span></div>
    </div>
  </section>

  {pilot_banner}

  <section class="panel">
    <div class="panel-head"><h2>Discipline Matrix</h2><span class="hint">Click a discipline to filter checks below</span></div>
    <div class="disc-grid">
      <button class="disc-card active" data-filter="ALL" style="--accent:#38bdf8">
        <div class="disc-name">ALL CHECKS</div>
        <div class="disc-counts"><span>{len(coverage.items)} Total</span></div>
      </button>
      {''.join(disc_cards_html)}
    </div>
  </section>

  {hero_html}

  <section class="panel">
    <div class="panel-head"><h2>Gate 1 — Digital Critical Design Review (Spend $0)</h2><span class="hint">All mechanical, electrical, thermal, tolerance, and simulation proofs</span></div>
    <div class="filter-bar">
      <button class="fbtn active" data-sfilter="ALL">All Statuses</button>
      <button class="fbtn" data-sfilter="ISSUES">Fail / Marginal / Warn Only</button>
      <button class="fbtn" data-sfilter="UNVERIFIED">Unverified Blind Spots Only</button>
      <button class="fbtn" data-sfilter="PASS">Passing Only</button>
    </div>
    <div id="gate1-list">
      {''.join(_render_check_row(i) for i in gate1_items)}
    </div>
  </section>

  <section class="panel">
    <div class="panel-head"><h2>Gate 2 — Bench Avionics &amp; Control HITL (Pre-Full-Build)</h2><span class="hint">Verify real MCU, custom PCB, and tether wired into the live simulator before ordering full mechanical BOM</span></div>
    {''.join(_render_check_row(i) for i in gate2_items)}
  </section>

  <section class="panel">
    <div class="panel-head"><h2>Gate 3 — Physical Build &amp; Sim-to-Real Calibration</h2><span class="hint">Measure residuals on the built hardware and feed back into Environment/calibration/</span></div>
    {''.join(_render_check_row(i) for i in gate3_items)}
  </section>

  {declared_joints_html}

  {opt_html}

  {bom_html}

  <section class="panel">
    <div class="panel-head"><h2>Solver Backends &amp; Local Machine Readiness</h2><span class="hint">Native host handles Tiers 0-1 &amp; core Tier 2; WSL2/Docker unlocks OpenFOAM, CalculiX, ArduPilot/PX4 SITL &amp; openEMS</span></div>
    <table class="metrics-tbl">
      <thead><tr><th>Backend</th><th>State</th><th>Details</th></tr></thead>
      <tbody>{''.join(backend_rows)}</tbody>
    </table>
  </section>
</div>

<dialog id="lightbox">
  <div class="lb-bar"><strong id="lb-title"></strong><button class="lb-close" onclick="document.getElementById('lightbox').close()">Close (Esc)</button></div>
  <img id="lb-img" src="" alt="">
</dialog>

<script>
  let activeDisc = 'ALL';
  let activeStatus = 'ALL';

  function applyFilters() {{
    document.querySelectorAll('details.check-card').forEach(el => {{
      const d = el.dataset.disc;
      const s = el.dataset.status;
      const discOk = (activeDisc === 'ALL' || d === activeDisc);
      let statOk = true;
      if (activeStatus === 'ISSUES') statOk = ['FAIL','ERROR','MARGINAL','WARN'].includes(s);
      else if (activeStatus === 'UNVERIFIED') statOk = (s === 'UNVERIFIED' || s === 'SKIPPED');
      else if (activeStatus === 'PASS') statOk = (s === 'PASS');
      el.style.display = (discOk && statOk) ? '' : 'none';
    }});
  }}

  document.querySelectorAll('.disc-card').forEach(btn => {{
    btn.addEventListener('click', () => {{
      document.querySelectorAll('.disc-card').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      activeDisc = btn.dataset.filter;
      applyFilters();
    }});
  }});

  document.querySelectorAll('.fbtn').forEach(btn => {{
    btn.addEventListener('click', () => {{
      document.querySelectorAll('.fbtn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      activeStatus = btn.dataset.sfilter;
      applyFilters();
    }});
  }});

  const lb = document.getElementById('lightbox');
  function openLightbox(src, title) {{
    document.getElementById('lb-img').src = src;
    document.getElementById('lb-title').textContent = title;
    lb.showModal();
  }}
  lb.addEventListener('click', e => {{
    if (e.target === lb) lb.close();
  }});
</script>
</body>
</html>
"""
    out_html = out_dir / filename
    out_html.write_text(html_doc, encoding="utf-8")
    (out_dir / coverage_filename).write_text(json.dumps(coverage.to_dict(), indent=2), encoding="utf-8")
    return out_html
