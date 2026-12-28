/* "How this was solved", drawn the same way in every simulation view. Data: env_core/method.py. */
(() => {
  'use strict';
  const NAMES = { solver: 'Solver', analysis: 'Analysis', mesh: 'Mesh', loads: 'Loads', held: 'Held by', assumes: 'Assumes', checked: 'Checked', accuracy: 'Accuracy' };
  const CSS = `.vmM{border-top:1px solid var(--line);margin-top:18px;padding-top:12px}.vmM summary{cursor:pointer;font-weight:600;font-size:15px;color:var(--ink)}.vmM .one{color:var(--ink2);margin:4px 0 0;overflow-wrap:anywhere}.vmM dl{display:grid;grid-template-columns:minmax(76px,auto) minmax(0,1fr);gap:6px 12px;margin:10px 0 0}.vmM dt{color:var(--ink3)}.vmM dd{margin:0;color:var(--ink2);overflow-wrap:anywhere}.vmM h3{font-size:14px;font-weight:600;margin:16px 0 4px}.vmM .row{padding:8px 0;border-bottom:1px solid var(--line)}.vmM .row:last-child{border:0}.vmM .top{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 12px;font-variant-numeric:tabular-nums}.vmM .top span:first-child{min-width:0;overflow-wrap:anywhere}.vmM .top span:last-child{white-space:nowrap}.vmM .top i{font-style:normal;color:var(--ink3)}.vmM .how{color:var(--ink3);margin-top:2px;overflow-wrap:anywhere}`;
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const num = (v) => { if (v === null || v === undefined || v === '') return ''; const n = Number(v); if (!Number.isFinite(n)) return String(v); return Math.abs(n) >= 1000 ? Math.round(n).toLocaleString('en-US') : String(+n.toPrecision(3)); };
  /** 'Within 8%', or how many times apart when that says more. */
  const apart = (a, b) => { const na = Number(a); const nb = Number(b); if (!Number.isFinite(na) || !Number.isFinite(nb) || !na || !nb) return ''; if (na * nb < 0) return 'Opposite sign'; const r = Math.max(na / nb, nb / na); return r < 1.5 ? `Within ${Math.max(1, Math.round((r - 1) * 100))}%` : `${+r.toFixed(1)} times apart`; };
  function make(d) {
    const m = (d && d.method) || {}; const hand = (d && d.hand) || []; if (!Object.keys(m).length && !hand.length) return null;
    if (!document.getElementById('vmMcss')) { const s = el('style'); s.id = 'vmMcss'; s.textContent = CSS; document.head.append(s); }
    const box = el('section', 'vmM');
    if (Object.keys(m).length) {
      const more = el('details'); more.append(el('summary', '', 'How this was solved')); box.append(more, el('p', 'one', [m.solver, m.analysis, m.mesh].filter(Boolean).join(' · ')));
      const dl = el('dl'); for (const k in NAMES) if (m[k]) dl.append(el('dt', '', NAMES[k]), el('dd', '', m[k])); more.append(dl); const one = box.lastChild; more.ontoggle = () => { one.hidden = more.open; };
    }
    if (hand.length) {
      box.append(el('h3', '', 'Checked by hand'));
      for (const r of hand) {
        const row = el('div', 'row'); const top = el('div', 'top'); const v = el('span'); const u = r.unit ? ` ${r.unit}` : ''; v.append(el('b', '', num(r.by_hand)), el('i', '', r.solved == null ? u : ` vs ${num(r.solved)}${u}`)); top.append(el('span', '', r.what), v); row.append(top);
        const gap = r.solved == null ? '' : apart(r.by_hand, r.solved); if (gap || r.note) row.append(el('div', 'how', [gap, r.note].filter(Boolean).join('. '))); if (r.how) row.append(el('div', 'how', r.how)); box.append(row);
      }
    }
    return box;
  }
  window.VMMethod = { make, apart };
})();
