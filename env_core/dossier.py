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
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from env_core.backends import BackendProbe, probe_backends
from env_core.schema import CoverageReport, DesignIR, GradeCard, Status


STATUS_META = {
    "PASS":       ("#22c55e", "rgba(34,197,94,0.14)",   "PASS"),
    "MARGINAL":   ("#f59e0b", "rgba(245,158,11,0.16)",  "MARGINAL"),
    "WARN":       ("#eab308", "rgba(234,179,8,0.16)",   "WARN"),
    "FAIL":       ("#ef4444", "rgba(239,68,68,0.16)",   "FAIL"),
    "ERROR":      ("#ef4444", "rgba(239,68,68,0.16)",   "ERROR"),
    "UNVERIFIED": ("#cbd5e1", "rgba(148,163,184,0.14)", "UNVERIFIED"),
    "SKIPPED":    ("#94a3b8", "rgba(100,116,139,0.14)", "SKIPPED"),
}

VERDICT_META = {
    "NOT_CHECKED":    ("#b8b8b8", "rgba(184,184,184,0.12)", "NOT CHECKED — NO REQUIRED CHECK HAS RUN"),
    "GO":             ("#22c55e", "rgba(34,197,94,0.15)",   "GO — READY FOR HARDWARE PROCUREMENT"),
    "CONDITIONAL_GO": ("#f59e0b", "rgba(245,158,11,0.15)",  "CONDITIONAL GO — REVIEW OPEN RISKS / SAFE FOR GATE-2 BENCH HITL"),
    "NO_GO":          ("#ef4444", "rgba(239,68,68,0.16)",   "NO-GO — RESOLVE GATE-1 BLOCKERS BEFORE ORDERING"),
}


def _sanitize_asset_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "asset")).strip("._")
    return cleaned or "asset"


def _stage_asset(src_path: str | Path, assets_dir: Path, prefix: str = "") -> Optional[str]:
    p = Path(src_path)
    if not p.exists() or not p.is_file():
        return None
    assets_dir.mkdir(parents=True, exist_ok=True)
    raw_name = f"{prefix}_{p.name}" if prefix else p.name
    safe_name = _sanitize_asset_name(raw_name)
    dst = assets_dir / safe_name
    if not dst.exists() or dst.stat().st_mtime_ns != p.stat().st_mtime_ns:
        shutil.copy2(p, dst)
    return f"assets/{quote(safe_name, safe='._-')}"


_INLINE_CODE_RE = re.compile(r"`([^`\r\n]+)`")


def _esc(val: Any) -> str:
    return html.escape(str(val))


def _esc_md(val: Any) -> str:
    """HTML-escape text FIRST, then render inline markdown `code` spans as <code>...</code> safely."""
    escaped = html.escape(str(val))
    if "`" not in escaped:
        return escaped
    return _INLINE_CODE_RE.sub(r'<code class="inline-code">\1</code>', escaped)


_STAMP_CACHE_LOCK = threading.Lock()
_STAMP_CACHE: Dict[str, Tuple[int, int, str]] = {}
_MAX_STAMP_CACHE = 256


def _read_stamp_cached(stamp_file: Path) -> Optional[str]:
    key = str(stamp_file)
    try:
        st = os.stat(key)
    except OSError:
        return None
    mtime_ns, size = st.st_mtime_ns, st.st_size
    with _STAMP_CACHE_LOCK:
        hit = _STAMP_CACHE.get(key)
        if hit is not None and hit[0] == mtime_ns and hit[1] == size:
            return hit[2]
    try:
        val = stamp_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    with _STAMP_CACHE_LOCK:
        if len(_STAMP_CACHE) >= _MAX_STAMP_CACHE:
            _STAMP_CACHE.pop(next(iter(_STAMP_CACHE)))
        _STAMP_CACHE[key] = (mtime_ns, size, val)
    return val


def _write_stamp_cached(stamp_file: Path, stamp: str) -> None:
    try:
        stamp_file.parent.mkdir(parents=True, exist_ok=True)
        stamp_file.write_text(stamp, encoding="utf-8")
        key = str(stamp_file)
        st = os.stat(key)
        with _STAMP_CACHE_LOCK:
            if len(_STAMP_CACHE) >= _MAX_STAMP_CACHE:
                _STAMP_CACHE.pop(next(iter(_STAMP_CACHE)))
            _STAMP_CACHE[key] = (st.st_mtime_ns, st.st_size, stamp)
    except OSError:
        pass


def _file_sig(p: Path) -> Tuple[int, int]:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (-1, -1)


def _dossier_stamp(
    design: DesignIR,
    cards: List[GradeCard],
    coverage: CoverageReport,
    backends: Dict[str, BackendProbe],
) -> str:
    h = hashlib.sha256()
    h.update(repr(_file_sig(Path(__file__))).encode("utf-8"))
    h.update(
        json.dumps(
            {
                "name": design.name,
                "domain": design.domain,
                "manifest": str(design.manifest_path),
                "raw": design.raw,
                "visuals": design.visuals,
                "coverage": coverage.to_dict(),
                "cards": [
                    {
                        "check_id": c.check_id,
                        "title": c.title,
                        "discipline": c.discipline,
                        "tier": int(c.tier),
                        "status": c.status.value,
                        "summary": c.summary,
                        "solver": c.solver,
                        "elapsed_s": round(c.elapsed_s, 3),
                        "confidence_note": c.confidence_note,
                        "cache_key": c.cache_key,
                        "timestamp_utc": c.timestamp_utc,
                        "metrics": [m.to_dict() for m in c.metrics],
                        "culprits": [x.to_dict() for x in c.culprits],
                        "artifacts": [a.to_dict() for a in c.artifacts],
                        "declared_joint_audit": (
                            c.raw.get("declared_joint_audit")
                            if isinstance(c.raw, dict) and "declared_joint_audit" in c.raw
                            else None
                        ),
                    }
                    for c in cards
                ],
                "backends": {
                    k: (b.name, bool(b.available), b.detail)
                    for k, b in sorted(backends.items())
                },
            },
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    extra_paths: List[Path] = [design.project_root / "evidence.yaml"]
    ret_cfg = (design.mechanical or {}).get("retention_config")
    if ret_cfg:
        extra_paths.append(design.resolve_path(ret_cfg))
    for vis in design.visuals:
        if isinstance(vis, dict) and vis.get("path"):
            extra_paths.append(design.resolve_path(vis["path"]))
    for card in cards:
        for art in card.artifacts:
            if art.path:
                extra_paths.append(Path(art.path))
    for ep in extra_paths:
        h.update(f"{ep}:{_file_sig(ep)}".encode("utf-8"))
    return h.hexdigest()


def generate_dossier(
    design: DesignIR,
    cards: List[GradeCard],
    coverage: CoverageReport,
    out_dir: Path,
    *,
    backends: Optional[Dict[str, BackendProbe]] = None,
    filename: str = "readiness_dossier.html",
    coverage_filename: str = "coverage_report.json",
    force: bool = False,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = out_dir / "assets"
    backends = backends or probe_backends()

    out_html = out_dir / filename
    out_cov = out_dir / coverage_filename
    stamp_dir = out_dir / ".cache"
    stamp_file = stamp_dir / f".dossier_{_sanitize_asset_name(filename)}.stamp"
    stamp = _dossier_stamp(design, cards, coverage, backends)
    if not force and out_html.is_file() and out_cov.is_file():
        if _read_stamp_cached(stamp_file) == stamp:
            return out_html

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
            col = "#3b82f6"
        else:
            col = "#94a3b8"
        disc_cards_html.append(
            f"""<button type="button" class="disc-card" data-filter="{_esc(disc)}" style="--dcol:{col}">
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
                f"""<figure class="hero-thumb lb-trigger" role="button" tabindex="0" data-lb-src="{_esc(v['rel'])}" data-lb-label="{_esc(v['label'])}">
                  <img src="{_esc(v['rel'])}" alt="{_esc(v['label'])}" loading="lazy">
                  <figcaption>{_esc(v['label'])}</figcaption>
                </figure>"""
            )
        hero_html = f"""<section class="panel">
          <div class="panel-head"><h2>Design Visuals &amp; Assembly Evidence</h2><span class="hint">{len(staged_visuals)} item{'' if len(staged_visuals) == 1 else 's'}</span></div>
          <div class="hero-grid">{''.join(thumbs)}</div>
        </section>"""

    # Build Coverage & Check Cards grouped by Gate
    def _render_check_row(item) -> str:
        st_val = item.status.value
        col, bg, lbl = STATUS_META.get(st_val, STATUS_META["UNVERIFIED"])
        card: Optional[GradeCard] = item.card
        meta_txt = f"{item.discipline} · T{item.tier} · {'Required' if item.required else 'Optional'}"
        tags_html = f'<span class="tag">{_esc(meta_txt)}</span>'

        if card is None:
            hint = "Solver registered (enable tier/backend to run)" if item.solver_available else "Planned solver plugin — tracked as explicit blind spot"
            return f"""<details class="check-card" data-disc="{_esc(item.discipline)}" data-status="{_esc(st_val)}" data-cid="{_esc(item.check_id)}" data-title="{_esc(item.title)}">
              <summary>
                <span class="badge" style="color:{col};background:{bg};border-color:{col}">{_esc(lbl)}</span>
                <div class="check-main">
                  <div class="check-title">{_esc(item.title)} <span class="cid">{_esc(item.check_id)}</span></div>
                  <div class="check-sub">{_esc_md(item.rationale)}</div>
                </div>
                <div class="check-tags">{tags_html}</div>
              </summary>
              <div class="check-body">
                <p class="unv-note"><strong>Status:</strong> Not yet verified. {_esc_md(hint)}.</p>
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
                  <td><span class="mini-badge" style="color:{mc};background:{mbg};border-color:{mc}">{_esc(mlbl)}</span></td>
                </tr>"""
            )
        metrics_html = (
            f"""<div class="table-wrap"><table class="metrics-tbl"><thead><tr><th>Metric</th><th>Measured / Sim</th><th>Limit</th><th>Status</th></tr></thead>
            <tbody>{''.join(m_rows)}</tbody></table></div>"""
            if m_rows else ""
        )

        # Culprits & Actionable Fixes
        culp_html = ""
        if card.culprits:
            c_items = []
            for c in card.culprits:
                cc, cbg, clbl = STATUS_META.get(c.severity.value, STATUS_META["WARN"])
                fix = f'<div class="culp-fix"><strong>Suggested Fix:</strong> {_esc_md(c.suggested_fix)}</div>' if c.suggested_fix else ""
                pct = f' <span class="tag">{c.contribution_pct:.0f}% impact</span>' if c.contribution_pct is not None else ""
                c_items.append(
                    f"""<div class="culprit" style="border-left-color:{cc};background:{cbg}" data-entity="{_esc(c.entity)}" data-sev="{_esc(clbl)}" data-msg="{_esc(c.message)}" data-fix="{_esc(c.suggested_fix or '')}">
                      <div class="culp-head"><span class="mini-badge" style="color:{cc};border-color:{cc}">{_esc(clbl)}</span> <strong>{_esc(c.entity)}</strong>{pct}</div>
                      <div class="culp-msg">{_esc_md(c.message)}</div>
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
                        f"""<figure class="art-thumb lb-trigger" role="button" tabindex="0" data-lb-src="{_esc(a['rel'])}" data-lb-label="{_esc(a['label'])}">
                          <img src="{_esc(a['rel'])}" alt="{_esc(a['label'])}" loading="lazy">
                          <figcaption>{_esc(a['label'])}</figcaption>
                        </figure>"""
                    )
                else:
                    a_cards.append(
                        f'<a class="art-link" href="{_esc(a["rel"])}" target="_blank" rel="noopener">Open {_esc(a["label"])} ({_esc(a["kind"])})</a>'
                    )
            arts_html = f'<div class="art-grid">{"".join(a_cards)}</div>'

        conf_html = f'<div class="conf-note"><strong>Solver &amp; Confidence:</strong> <code>{_esc(card.solver)}</code> ({card.elapsed_s:.2f}s) — {_esc_md(card.confidence_note)}</div>' if card.confidence_note else f'<div class="conf-note"><strong>Solver:</strong> <code>{_esc(card.solver)}</code> ({card.elapsed_s:.2f}s)</div>'
        open_attr = " open" if st_val in ("FAIL", "ERROR", "MARGINAL") else ""

        return f"""<details class="check-card" data-disc="{_esc(item.discipline)}" data-status="{_esc(st_val)}" data-cid="{_esc(item.check_id)}" data-title="{_esc(card.title)}" data-summary="{_esc(card.summary)}"{open_attr}>
          <summary>
            <span class="badge" style="color:{col};background:{bg};border-color:{col}">{_esc(lbl)}</span>
            <div class="check-main">
              <div class="check-title">{_esc(card.title)} <span class="cid">{_esc(item.check_id)}</span></div>
              <div class="check-sub">{_esc_md(card.summary)}</div>
            </div>
            <div class="check-tags">{tags_html}</div>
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
                "<span class='mini-badge' style='color:#4ec968;background:rgba(78,201,104,0.14);border-color:#2f6e3e'>LOCKED</span>"
                if lk
                else "<span class='mini-badge' style='color:#f5d276;background:rgba(245,158,11,0.16);border-color:#8a6a1c'>UNAPPROVED</span>"
            )
            dj_tr.append(
                f"<tr>"
                f"<td><strong>{_esc(r.get('a', ''))}</strong> &harr; <strong>{_esc(r.get('b', ''))}</strong>"
                f"<div style='color:#9a9a9a;font-size:11.5px'>{_esc_md(str(r.get('note', ''))[:130])}</div></td>"
                f"<td><code>{_esc(r.get('mechanism', ''))}</code></td>"
                f"<td>{_esc(r.get('force_source', '—'))}</td>"
                f"<td class='num'>{_esc_md(r.get('proof_summary', '—'))}</td>"
                f"<td>{lk_badge}</td>"
                f"<td><span class='mini-badge' style='color:{rc};background:{rbg};border-color:{rc}'>{_esc(rlbl)}</span></td>"
                f"</tr>"
            )
        hdr_note = (
            f"{len(dj_rows_data)} non-bolted joint(s) · {n_dj_fail} FAIL · {n_dj_unlocked} awaiting human lock via <code>env-lock</code>"
        )
        declared_joints_html = f"""<section class="panel">
          <div class="panel-head"><h2>Non-Bolted Declared Joints — Human Sign-Off Quarantine</h2><span class="hint">{hdr_note}</span></div>
          <div class="table-wrap"><table class="metrics-tbl">
            <thead><tr><th>Parent &harr; Child</th><th>Mechanism</th><th>Verified Force Source</th><th>B-Rep &amp; Physics Proof</th><th>Lock Sign-Off</th><th>Status</th></tr></thead>
            <tbody>{''.join(dj_tr)}</tbody>
          </table></div>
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
                    "<span class='mini-badge' style='color:#93c5fd;border-color:#3b82f6;background:rgba(59,130,246,0.14)'>PRIMARY</span>"
                    if src_t == "user_primary"
                    else "<span class='mini-badge' style='color:#cbd5e1;border-color:#475569;background:rgba(148,163,184,0.12)'>AI-INFERRED</span>"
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
                    bg_o = "rgba(34,197,94,0.14)" if beats else "rgba(245,158,11,0.16)"
                    lbl_o = f"{'BEATING REF' if beats else 'PUSHING'} ({pct:+.1f}%)"
                elif cur_v is not None:
                    col_o = "#93c5fd"
                    bg_o = "rgba(59,130,246,0.14)"
                    lbl_o = "OPEN PUSH"
                else:
                    col_o = "#cbd5e1"
                    bg_o = "rgba(148,163,184,0.14)"
                    lbl_o = "TRACKING"
                opt_rows.append(
                    f"<tr><td>{src_badge}</td><td><strong>{_esc(name)}</strong><div style='color:#9a9a9a;font-size:11.5px'>{_esc_md(notes)}</div></td>"
                    f"<td><code>{arrow}</code></td><td><code>{_esc(prio)}</code></td>"
                    f"<td class='num'><strong>{_esc(cur_txt)}</strong></td><td>{_esc(ref_txt)}</td>"
                    f"<td><span class='mini-badge' style='color:{col_o};background:{bg_o};border-color:{col_o}'>{_esc(lbl_o)}</span></td></tr>"
                )
            if opt_rows:
                opt_html += f"""<section class="panel">
                  <div class="panel-head"><h2>Optimization Targets (Push As Far As Possible)</h2><span class="hint">Edit via <code>env-reqs system.yaml</code></span></div>
                  <div class="table-wrap"><table class="metrics-tbl">
                    <thead><tr><th>Origin</th><th>Target &amp; Intent</th><th>Goal</th><th>Priority</th><th>Current</th><th>Expected Reference</th><th>Progress</th></tr></thead>
                    <tbody>{''.join(opt_rows)}</tbody>
                  </table></div>
                </section>"""

        if raw_cust:
            from env_core.workbench_modes import requirements as _requirements

            standing = {x["id"]: x for x in _requirements(design.project_root)["items"]}
            cust_rows = []
            for r in raw_cust:
                if not isinstance(r, dict):
                    continue
                rname = str(r.get("name", r.get("id", "Requirement")))
                x = standing.get(str(r.get("id") or r.get("name")), {})
                src_r = str(r.get("source", "user_primary")).lower()
                src_badge = (
                    "<span class='mini-badge' style='color:#93c5fd;border-color:#3b82f6;background:rgba(59,130,246,0.14)'>PRIMARY</span>"
                    if src_r == "user_primary"
                    else "<span class='mini-badge' style='color:#cbd5e1;border-color:#475569;background:rgba(148,163,184,0.12)'>AI-INFERRED</span>"
                )
                notes = " ".join(s for s in (str(r.get("notes", "")), x.get("says", "")) if s)
                st_lbl = str(x.get("word", "Not checked"))
                st_state = x.get("state", "")
                st_col = {"met": "#22c55e", "failed": "#ef4444", "failed_paper": "#ef4444", "open": "#f59e0b"}.get(st_state, "#cbd5e1")
                st_bg = {"met": "rgba(34,197,94,0.14)", "failed": "rgba(239,68,68,0.16)", "failed_paper": "rgba(239,68,68,0.16)", "open": "rgba(245,158,11,0.16)"}.get(st_state, "rgba(148,163,184,0.14)")
                cust_rows.append(
                    f"<tr><td>{src_badge}</td><td><strong>{_esc(rname)}</strong><div style='color:#9a9a9a;font-size:11.5px'>{_esc_md(notes)}</div></td>"
                    f"<td>{_esc(x.get('target', ''))}</td>"
                    f"<td><strong>{_esc(x.get('result') or '')}</strong> {_esc_md(x.get('check', ''))}</td>"
                    f"<td><span class='mini-badge' style='color:{st_col};background:{st_bg};border-color:{st_col}'>{_esc(st_lbl)}</span></td></tr>"
                )
            if cust_rows:
                opt_html += f"""<section class="panel">
                  <div class="panel-head"><h2>Requirements</h2><span class="hint">From <code>system.yaml</code> &amp; <code>evidence.yaml</code></span></div>
                  <div class="table-wrap"><table class="metrics-tbl">
                    <thead><tr><th>Origin</th><th>Requirement &amp; Rationale</th><th>Target</th><th>Result and check</th><th>Status</th></tr></thead>
                    <tbody>{''.join(cust_rows)}</tbody>
                  </table></div>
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
            items_li = "".join(f"<li>{_esc_md(x)}</li>" for x in stg.get("items", []))
            stage_blocks.append(
                f"""<div class="bom-stage">
                  <div class="bom-stage-head">
                    <h3>{_esc(stage_label)}</h3>
                    <span class="bom-cost">${cost:,.0f}</span>
                  </div>
                  <p class="bom-goal">{_esc_md(stg.get('goal', ''))}</p>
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
        bc = "#22c55e" if b.available else "#cbd5e1"
        bbg = "rgba(34,197,94,0.14)" if b.available else "rgba(148,163,184,0.14)"
        bl = "READY" if b.available else "OPTIONAL / NOT INSTALLED"
        backend_rows.append(
            f"<tr><td><strong>{_esc(b.name)}</strong></td><td><span class='mini-badge' style='color:{bc};background:{bbg};border-color:{bc}'>{bl}</span></td><td>{_esc_md(b.detail)}</td></tr>"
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
      --bg: #141414;
      --panel: #1e1e1e;
      --panel-2: #252525;
      --header: #232323;
      --border: #2f2f2f;
      --border-sub: #262626;
      --text: #e6e6e6;
      --muted: #9a9a9a;
      --accent: #3b82f6;
      --accent-bright: #60a5fa;
      --sel: #2a3441;
      --accent-tint: rgba(59, 130, 246, 0.16);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
      font-variant-numeric: tabular-nums;
      background: var(--bg);
      color: var(--text);
      font-size: 13px;
      line-height: 1.45;
    }}
    button:focus-visible, input:focus-visible, a:focus-visible, summary:focus-visible, .lb-trigger:focus-visible {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}
    .wrap {{ max-width: 1360px; margin: 0 auto; padding: 18px 20px 48px; }}
    header.top {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 10px 16px;
      background: var(--header); border: 1px solid var(--border); padding: 12px 16px; margin-bottom: 14px;
    }}
    header.top h1 {{ margin: 0; font-size: 1.3rem; font-weight: 700; letter-spacing: -0.01em; }}
    .meta {{ color: var(--muted); font-size: 12px; margin-top: 3px; }}
    .verdict-box {{
      display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 16px; align-items: center;
      padding: 12px 16px; border: 1px solid {v_col}; border-left: 4px solid {v_col};
      background: {v_bg}; margin-bottom: 14px;
    }}
    .verdict-title {{ font-size: 1.05rem; font-weight: 800; color: {v_col}; letter-spacing: 0.02em; }}
    .verdict-reason {{ margin: 4px 0 0; color: var(--text); font-size: 13px; }}
    .kpi-strip {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .kpi {{
      background: #171717; border: 1px solid var(--border);
      padding: 7px 12px; min-width: 88px; text-align: center; font-variant-numeric: tabular-nums;
    }}
    .kpi .v {{ font-size: 1.2rem; font-weight: 700; display: block; }}
    .kpi .k {{ font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .pilot-callout {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      background: #1b1f26; border: 1px solid var(--border); border-left: 3px solid var(--accent);
      padding: 9px 14px; margin-bottom: 14px; font-size: 12.5px;
    }}
    .pilot-callout code {{
      background: #101010; border: 1px solid #3c3c3c; padding: 3px 8px; border-radius: 2px;
      color: #93c5fd; font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px;
      overflow-wrap: break-word; word-break: normal; max-width: 100%; display: inline-block;
    }}
    code.inline-code {{
      background: #141820; border: 1px solid #30363d; padding: 1px 5px; border-radius: 3px;
      color: #93c5fd; font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 0.92em;
      overflow-wrap: break-word; word-break: normal;
    }}
    .panel {{
      background: var(--panel); border: 1px solid var(--border);
      padding: 0; margin-bottom: 14px;
    }}
    .panel-head {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      background: var(--header); border-bottom: 1px solid var(--border); padding: 8px 12px;
    }}
    .panel-head h2 {{ margin: 0; font-size: 13px; font-weight: 700; letter-spacing: 0.01em; }}
    .panel > :not(.panel-head):not(.table-wrap) {{ margin: 12px; }}
    .table-wrap {{ overflow-x: auto; max-width: 100%; }}
    .panel > .table-wrap {{ margin: 0; }}
    .panel > .table-wrap > table.metrics-tbl {{ margin: 0; width: 100%; }}
    .hint {{ color: var(--muted); font-size: 12px; }}
    .disc-grid {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .disc-card {{
      cursor: pointer; background: var(--panel-2); color: var(--text);
      border: 1px solid var(--border); border-top: 2px solid var(--dcol, var(--accent));
      padding: 7px 11px; min-width: 116px; text-align: left; font-family: inherit;
    }}
    .disc-card:hover {{ background: #2c2f36; border-color: var(--accent); }}
    .disc-card.active {{ background: var(--sel); border-color: var(--accent); }}
    .disc-name {{ font-size: 11px; font-weight: 700; color: var(--muted); letter-spacing: 0.04em; }}
    .disc-counts {{ margin-top: 3px; font-size: 12.5px; font-weight: 700; font-variant-numeric: tabular-nums; display: flex; gap: 7px; }}
    .c-pass {{ color: #4ec968; }} .c-warn {{ color: #e5b53a; }} .c-fail {{ color: #f15b5b; }} .c-unv {{ color: #94a3b8; }}
    .hero-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }}
    .hero-thumb, .art-thumb {{
      margin: 0; cursor: zoom-in; background: #141414; border: 1px solid var(--border);
      overflow: hidden;
    }}
    .hero-thumb:hover, .art-thumb:hover {{ border-color: var(--accent); }}
    .hero-thumb img, .art-thumb img {{ width: 100%; height: 155px; object-fit: cover; display: block; background: #0c0c0c; }}
    .hero-thumb figcaption, .art-thumb figcaption {{ padding: 6px 8px; font-size: 12px; color: var(--muted); background: #1b1b1b; border-top: 1px solid var(--border-sub); }}
    .triage-bar {{
      display: flex; flex-wrap: nowrap; align-items: center; justify-content: space-between; gap: 8px 10px;
      background: var(--panel); border: 1px solid var(--border); padding: 9px 12px; margin-bottom: 14px;
    }}
    .triage-left {{ display: flex; flex-wrap: nowrap; align-items: center; gap: 6px; min-width: 0; flex: 1 1 auto; }}
    .triage-right {{ display: flex; flex-wrap: nowrap; align-items: center; gap: 6px; flex-shrink: 0; }}
    .triage-search {{
      background: #141414; color: var(--text); border: 1px solid var(--border); border-radius: 3px;
      padding: 5px 9px; font: inherit; font-size: 13px; min-width: 160px; flex: 1 1 180px; max-width: 260px;
    }}
    #triage-count {{ white-space: nowrap; }}
    .triage-search:focus {{ border-color: var(--accent); }}
    .fbtn {{
      cursor: pointer; background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
      border-radius: 3px; padding: 5px 10px; font: inherit; font-size: 12.5px; font-weight: 600; white-space: nowrap; flex-shrink: 0;
    }}
    @media (max-width: 1020px) {{
      .triage-bar {{ flex-wrap: wrap; }}
      .triage-left, .triage-right {{ flex-wrap: wrap; }}
    }}
    .fbtn:hover {{ background: #30343c; border-color: #4b5563; }}
    .fbtn.active {{ background: var(--sel); border-color: var(--accent); color: #dbeafe; }}
    .fbtn.pri {{ background: var(--accent); border-color: var(--accent); color: #ffffff; }}
    .fbtn.pri:hover {{ background: #2563eb; }}
    .gate-empty {{ color: var(--muted); font-size: 13px; padding: 12px 4px; display: none; }}
    details.check-card {{
      background: #171717; border: 1px solid var(--border);
      margin-bottom: 6px; overflow: hidden;
    }}
    details.check-card[open] > summary {{ background: #222222; border-bottom: 1px solid var(--border); }}
    details.check-card summary {{
      list-style: none; cursor: pointer; padding: 8px 12px;
      display: grid; grid-template-columns: 92px minmax(0, 1fr) auto; gap: 12px; align-items: center;
    }}
    details.check-card summary:hover {{ background: #232323; }}
    details.check-card summary::-webkit-details-marker {{ display: none; }}
    .check-main {{ min-width: 0; overflow-wrap: break-word; word-break: normal; }}
    .badge {{
      display: inline-block; text-align: center; font-size: 11px; font-weight: 700;
      padding: 2px 6px; border-radius: 2px; border: 1px solid; letter-spacing: 0.03em; white-space: nowrap;
    }}
    .mini-badge {{
      display: inline-block; font-size: 11px; font-weight: 700; padding: 1px 6px;
      border-radius: 2px; border: 1px solid transparent; white-space: nowrap;
    }}
    .check-title {{ font-weight: 600; font-size: 13px; overflow-wrap: break-word; word-break: normal; }}
    .cid {{ font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 11.5px; color: var(--muted); font-weight: 400; margin-left: 6px; }}
    .check-sub {{ color: var(--muted); font-size: 12px; margin-top: 2px; overflow-wrap: break-word; word-break: normal; }}
    .check-tags {{ display: flex; gap: 5px; flex-wrap: wrap; justify-content: flex-end; }}
    .tag {{
      font-size: 11px; padding: 2px 7px; border-radius: 2px; font-weight: 500;
      background: #232323; color: var(--muted); border: 1px solid #333333; white-space: nowrap;
    }}
    .check-body {{ padding: 8px 12px 12px; background: #141414; }}
    .metrics-tbl {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12.5px; font-variant-numeric: tabular-nums; }}
    .metrics-tbl th, .metrics-tbl td {{ padding: 6px 9px; border-bottom: 1px solid var(--border-sub); border-right: 1px solid #222222; text-align: left; }}
    .metrics-tbl th {{ background: #202020; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; white-space: nowrap; }}
    .metrics-tbl tr:nth-child(even) td {{ background: #161616; }}
    .metrics-tbl td.num {{ font-variant-numeric: tabular-nums; }}
    .culprits-wrap h4 {{ margin: 8px 0 6px; font-size: 11.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .culprit {{ padding: 7px 10px; border-left: 3px solid; margin-bottom: 6px; font-size: 12.5px; overflow-wrap: break-word; word-break: normal; }}
    .culp-msg {{ margin-top: 3px; }}
    .culp-fix {{ margin-top: 4px; color: #93c5fd; font-size: 12px; }}
    .art-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; margin-top: 10px; }}
    .art-thumb img {{ height: 190px; object-fit: contain; background: #101010; }}
    .art-link {{ display: inline-block; padding: 5px 10px; background: var(--panel-2); border: 1px solid var(--border); color: #93c5fd; text-decoration: none; font-size: 12.5px; }}
    .conf-note {{ margin-top: 8px; font-size: 12px; color: var(--muted); overflow-wrap: break-word; word-break: normal; }}
    .conf-note code {{ font-family: ui-monospace, Menlo, Consolas, monospace; }}
    .unv-note {{ margin: 8px 0 0; color: var(--muted); font-size: 12.5px; }}
    .bom-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; }}
    .bom-stage {{ background: #171717; border: 1px solid var(--border); border-top: 2px solid var(--accent); padding: 10px 12px; }}
    .bom-stage-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }}
    .bom-stage-head h3 {{ margin: 0; font-size: 13px; }}
    .bom-cost {{ font-size: 14px; font-weight: 700; color: var(--accent-bright); }}
    .bom-goal {{ color: var(--muted); font-size: 12px; margin: 5px 0 8px; }}
    .bom-stage ul {{ margin: 0; padding-left: 16px; font-size: 12.5px; color: #cccccc; }}
    dialog#lightbox {{
      max-width: 94vw; max-height: 92vh; padding: 10px; background: #141414; color: var(--text);
      border: 1px solid var(--accent);
    }}
    dialog#lightbox::backdrop {{ background: rgba(0,0,0,0.82); }}
    .lb-stage {{ overflow: auto; max-width: 90vw; max-height: 80vh; text-align: center; }}
    dialog#lightbox img {{ max-width: 90vw; max-height: 78vh; display: block; margin: 0 auto; cursor: zoom-in; transition: max-width 0.12s; }}
    dialog#lightbox img.zoomed {{ max-width: none; max-height: none; width: 185%; cursor: zoom-out; }}
    .lb-bar {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; margin-bottom: 8px; gap: 10px; background: var(--sel); border: 1px solid var(--accent); padding: 6px 10px; color: #fff; }}
    .lb-ctrls {{ display: flex; align-items: center; gap: 6px; }}
    .lb-btn {{ cursor: pointer; background: #1e1e1e; color: #fff; border: 1px solid #444; padding: 3px 9px; font: inherit; font-size: 12px; border-radius: 2px; }}
    .lb-btn:hover {{ background: #2d333b; border-color: var(--accent); }}
    @media (max-width: 780px) {{
      .wrap {{ padding: 12px 12px 36px; }}
      .verdict-box {{ grid-template-columns: 1fr; }}
      details.check-card summary {{ grid-template-columns: 88px minmax(0, 1fr); }}
      .check-tags {{ grid-column: 1 / -1; justify-content: flex-start; }}
      .triage-search {{ max-width: none; width: 100%; }}
    }}
  </style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>{_esc(design.name)} — Design Readiness Dossier</h1>
      <div class="meta">Generated {now_str}</div>
    </div>
  </header>

  <section class="verdict-box">
    <div>
      <div class="verdict-title">{v_banner}</div>
      <p class="verdict-reason">{_esc_md(coverage.verdict_reason)}</p>
    </div>
    <div class="kpi-strip">
      <div class="kpi"><span class="v" style="color:var(--accent-bright)">{coverage.coverage_pct:.0f}%</span><span class="k">CDR Coverage</span></div>
      <div class="kpi"><span class="v" style="color:#22c55e">{coverage.gate1_pass_count}</span><span class="k">Pass</span></div>
      <div class="kpi"><span class="v" style="color:#f59e0b">{coverage.gate1_marginal_count}</span><span class="k">Warn/Marg</span></div>
      <div class="kpi"><span class="v" style="color:#ef4444">{coverage.gate1_fail_count}</span><span class="k">Fail</span></div>
      <div class="kpi"><span class="v" style="color:#cbd5e1">{coverage.gate1_unverified_count}</span><span class="k">Unverified</span></div>
    </div>
  </section>

  {pilot_banner}

  <section class="panel">
    <div class="panel-head"><h2>Discipline Matrix</h2><span class="hint">{len(disciplines)} disciplines</span></div>
    <div class="disc-grid">
      <button type="button" class="disc-card active" data-filter="ALL" style="--dcol:#3b82f6">
        <div class="disc-name">ALL CHECKS</div>
        <div class="disc-counts"><span>{len(coverage.items)} Total</span></div>
      </button>
      {''.join(disc_cards_html)}
    </div>
  </section>

  {hero_html}

  <div class="triage-bar" role="region" aria-label="Check triage">
    <div class="triage-left">
      <input id="triage-search" class="triage-search" type="search" placeholder="Search checks, IDs, or culprits..." aria-label="Search checks" />
      <button type="button" class="fbtn active" data-sfilter="ALL">All</button>
      <button type="button" class="fbtn" data-sfilter="ISSUES">Issues</button>
      <button type="button" class="fbtn" data-sfilter="UNVERIFIED">Unverified</button>
      <button type="button" class="fbtn" data-sfilter="PASS">Passed</button>
    </div>
    <div class="triage-right">
      <span id="triage-count" class="hint"></span>
      <button type="button" class="fbtn" id="btn-expand-all">Expand All</button>
      <button type="button" class="fbtn" id="btn-collapse-all">Collapse All</button>
      <button type="button" class="fbtn pri" id="btn-copy-culprits">Copy Open Culprits for AI</button>
    </div>
  </div>

  <section class="panel gate-panel">
    <div class="panel-head"><h2>Gate 1 — Digital Critical Design Review (Spend $0)</h2><span class="hint">All mechanical, electrical, thermal, tolerance, and simulation proofs</span></div>
    <div id="gate1-list">
      {''.join(_render_check_row(i) for i in gate1_items)}
      <div class="gate-empty">No checks in Gate 1 match the current filter.</div>
    </div>
  </section>

  <section class="panel gate-panel">
    <div class="panel-head"><h2>Gate 2 — Bench Avionics &amp; Control HITL (Pre-Full-Build)</h2><span class="hint">Verify real MCU, custom PCB, and tether wired into the live simulator before ordering full mechanical BOM</span></div>
    <div>
      {''.join(_render_check_row(i) for i in gate2_items)}
      <div class="gate-empty">No checks in Gate 2 match the current filter.</div>
    </div>
  </section>

  <section class="panel gate-panel">
    <div class="panel-head"><h2>Gate 3 — Physical Build &amp; Sim-to-Real Calibration</h2><span class="hint">Measure residuals on the built hardware and feed back into calibration/</span></div>
    <div>
      {''.join(_render_check_row(i) for i in gate3_items)}
      <div class="gate-empty">No checks in Gate 3 match the current filter.</div>
    </div>
  </section>

  {declared_joints_html}

  {opt_html}

  {bom_html}

  <section class="panel">
    <div class="panel-head"><h2>Solver Backends &amp; Local Machine Readiness</h2><span class="hint">Native host handles Tiers 0-1 &amp; core Tier 2; WSL2/Docker unlocks OpenFOAM, CalculiX, ArduPilot/PX4 SITL &amp; openEMS</span></div>
    <div class="table-wrap"><table class="metrics-tbl">
      <thead><tr><th>Backend</th><th>State</th><th>Details</th></tr></thead>
      <tbody>{''.join(backend_rows)}</tbody>
    </table></div>
  </section>
</div>

<dialog id="lightbox" aria-label="Visual inspection">
  <div class="lb-bar">
    <strong id="lb-title"></strong>
    <div class="lb-ctrls">
      <span id="lb-pos" class="hint" style="color:#dbeafe;margin-right:4px;"></span>
      <button type="button" class="lb-btn" id="lb-prev" aria-label="Previous visual">‹ Prev</button>
      <button type="button" class="lb-btn" id="lb-next" aria-label="Next visual">Next ›</button>
      <button type="button" class="lb-btn" id="lb-zoom">Zoom 2×</button>
      <button type="button" class="lb-btn" id="lb-close">Close</button>
    </div>
  </div>
  <div class="lb-stage"><img id="lb-img" src="" alt=""></div>
</dialog>

<script>
  let activeDisc = 'ALL';
  let activeStatus = 'ALL';
  let searchQuery = '';

  function applyFilters() {{
    const q = searchQuery.trim().toLowerCase();
    const cards = [...document.querySelectorAll('details.check-card')];
    let shown = 0;
    cards.forEach(el => {{
      const d = el.dataset.disc;
      const s = el.dataset.status;
      const discOk = (activeDisc === 'ALL' || d === activeDisc);
      let statOk = true;
      if (activeStatus === 'ISSUES') statOk = ['FAIL','ERROR','MARGINAL','WARN'].includes(s);
      else if (activeStatus === 'UNVERIFIED') statOk = (s === 'UNVERIFIED' || s === 'SKIPPED');
      else if (activeStatus === 'PASS') statOk = (s === 'PASS');
      const textOk = !q || (el.textContent || '').toLowerCase().includes(q);
      const vis = discOk && statOk && textOk;
      el.style.display = vis ? '' : 'none';
      if (vis) shown += 1;
    }});
    const cntEl = document.getElementById('triage-count');
    if (cntEl) cntEl.textContent = `Showing ${{shown}} of ${{cards.length}}`;
    document.querySelectorAll('.gate-panel').forEach(panel => {{
      const gCards = [...panel.querySelectorAll('details.check-card')];
      const visInGate = gCards.filter(c => c.style.display !== 'none').length;
      const emp = panel.querySelector('.gate-empty');
      if (emp) emp.style.display = (gCards.length > 0 && visInGate === 0) ? 'block' : 'none';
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

  document.querySelectorAll('.fbtn[data-sfilter]').forEach(btn => {{
    btn.addEventListener('click', () => {{
      document.querySelectorAll('.fbtn[data-sfilter]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      activeStatus = btn.dataset.sfilter;
      applyFilters();
    }});
  }});

  const searchInp = document.getElementById('triage-search');
  if (searchInp) {{
    searchInp.addEventListener('input', () => {{
      searchQuery = searchInp.value || '';
      applyFilters();
    }});
  }}

  document.getElementById('btn-expand-all')?.addEventListener('click', () => {{
    document.querySelectorAll('details.check-card').forEach(el => {{
      if (el.style.display !== 'none') el.open = true;
    }});
  }});
  document.getElementById('btn-collapse-all')?.addEventListener('click', () => {{
    document.querySelectorAll('details.check-card').forEach(el => {{
      if (el.style.display !== 'none') el.open = false;
    }});
  }});

  async function copyTextFallback(text) {{
    try {{
      if (navigator.clipboard && window.isSecureContext) {{
        await navigator.clipboard.writeText(text);
        return true;
      }}
    }} catch (_) {{}}
    try {{
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;top:-9999px;opacity:0;';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    }} catch (_) {{ return false; }}
  }}

  document.getElementById('btn-copy-culprits')?.addEventListener('click', async (e) => {{
    const btn = e.currentTarget;
    const lines = [{json.dumps(f"# Open Verification Culprits ({design.name})").replace("</", "<\\/")}, ''];
    const issueCards = [...document.querySelectorAll('details.check-card')].filter(el =>
      ['FAIL', 'ERROR', 'MARGINAL', 'WARN'].includes(el.dataset.status)
    );
    if (!issueCards.length) {{
      lines.push('No open FAIL / MARGINAL / WARN checks.');
    }} else {{
      issueCards.forEach(el => {{
        lines.push(`## [${{el.dataset.status}}] ${{el.dataset.title || el.dataset.cid}} (\\`${{el.dataset.cid}}\\`)`);
        if (el.dataset.summary) lines.push(el.dataset.summary);
        const culps = [...el.querySelectorAll('.culprit')];
        culps.forEach(c => {{
          lines.push(`- **${{c.dataset.sev}}** \\`${{c.dataset.entity}}\\`: ${{c.dataset.msg}}`);
          if (c.dataset.fix) lines.push(`  - Suggested fix: ${{c.dataset.fix}}`);
        }});
        lines.push('');
      }});
    }}
    const ok = await copyTextFallback(lines.join('\\n'));
    const orig = btn.textContent;
    btn.textContent = ok ? 'Copied Markdown' : 'Copy Failed';
    setTimeout(() => {{ btn.textContent = orig; }}, 1800);
  }});

  // Delegated keyboard-accessible Lightbox with Prev/Next & Zoom
  const lb = document.getElementById('lightbox');
  const lbImg = document.getElementById('lb-img');
  const lbTitle = document.getElementById('lb-title');
  const lbPos = document.getElementById('lb-pos');
  const lbZoomBtn = document.getElementById('lb-zoom');
  let lbItems = [];
  let lbIdx = 0;

  function setLbZoom(zoomed) {{
    lbImg.classList.toggle('zoomed', zoomed);
    lbZoomBtn.textContent = zoomed ? 'Fit 1×' : 'Zoom 2×';
  }}

  function showLbIndex(i) {{
    if (!lbItems.length) return;
    lbIdx = (i + lbItems.length) % lbItems.length;
    const item = lbItems[lbIdx];
    lbImg.src = item.src;
    lbImg.alt = item.label;
    lbTitle.textContent = item.label;
    lbPos.textContent = lbItems.length > 1 ? `${{lbIdx + 1}} / ${{lbItems.length}}` : '';
    setLbZoom(false);
    const multi = lbItems.length > 1;
    document.getElementById('lb-prev').style.display = multi ? '' : 'none';
    document.getElementById('lb-next').style.display = multi ? '' : 'none';
  }}

  function openLightboxFromEl(trigger) {{
    lbItems = [...document.querySelectorAll('.lb-trigger')].map(el => ({{
      src: el.dataset.lbSrc || '',
      label: el.dataset.lbLabel || '',
      el,
    }}));
    const idx = lbItems.findIndex(x => x.el === trigger);
    showLbIndex(idx >= 0 ? idx : 0);
    if (!lb.open) lb.showModal();
  }}

  document.addEventListener('click', (e) => {{
    const trig = e.target.closest('.lb-trigger');
    if (trig) openLightboxFromEl(trig);
  }});
  document.addEventListener('keydown', (e) => {{
    if (lb.open) {{
      if (e.key === 'ArrowLeft') {{ e.preventDefault(); showLbIndex(lbIdx - 1); }}
      else if (e.key === 'ArrowRight') {{ e.preventDefault(); showLbIndex(lbIdx + 1); }}
      else if (e.key === 'z' || e.key === 'Z' || e.key === '+' || e.key === '=') {{
        e.preventDefault();
        setLbZoom(!lbImg.classList.contains('zoomed'));
      }}
      return;
    }}
    const trig = e.target && e.target.closest ? e.target.closest('.lb-trigger') : null;
    if (trig && (e.key === 'Enter' || e.key === ' ')) {{
      e.preventDefault();
      openLightboxFromEl(trig);
    }}
  }});

  document.getElementById('lb-prev').addEventListener('click', () => showLbIndex(lbIdx - 1));
  document.getElementById('lb-next').addEventListener('click', () => showLbIndex(lbIdx + 1));
  lbZoomBtn.addEventListener('click', () => setLbZoom(!lbImg.classList.contains('zoomed')));
  lbImg.addEventListener('click', () => setLbZoom(!lbImg.classList.contains('zoomed')));
  document.getElementById('lb-close').addEventListener('click', () => lb.close());
  lb.addEventListener('click', e => {{
    if (e.target === lb) lb.close();
  }});

  applyFilters();
</script>
</body>
</html>
"""
    out_html.write_text(html_doc, encoding="utf-8")
    out_cov.write_text(json.dumps(coverage.to_dict(), indent=2), encoding="utf-8")
    _write_stamp_cached(stamp_file, stamp)
    return out_html
