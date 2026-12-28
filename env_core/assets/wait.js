/* Loading bars that say how long is left. Data: env_core/waits.py, or the download itself in a copy without a server. */
(() => {
  'use strict';
  const CSS = `.vmW{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 14px;align-items:baseline;font-size:13px;color:var(--ink2);max-width:420px;margin:8px 0}.vmW b{font-weight:500;color:var(--ink);font-variant-numeric:tabular-nums;white-space:nowrap}.vmW i{grid-column:1/-1;height:4px;border-radius:2px;background:var(--line);overflow:hidden;margin-top:3px}.vmW u{display:block;height:100%;width:0;border-radius:2px;background:var(--accent);transition:width .5s linear}.vmW.idle u{width:30%;animation:vmWgo 1.5s ease-in-out infinite}@keyframes vmWgo{0%{transform:translateX(-110%)}100%{transform:translateX(340%)}}.vmW.big{width:min(320px,76vw);font-size:14px;text-align:left}.vmWc{position:absolute;left:50%;top:56px;bottom:auto;transform:translateX(-50%);z-index:38;width:min(320px,calc(100% - 32px));background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:4px 14px 8px;box-shadow:0 4px 16px light-dark(rgba(20,30,45,.14),rgba(0,0,0,.45))}.vmWc .vmW{max-width:none}@media(prefers-reduced-motion:reduce){.vmW.idle u{animation:none;width:100%;opacity:.4}}`;
  const el = (t, c, x) => { const n = document.createElement(t); if (c) n.className = c; if (x !== undefined) n.textContent = x; return n; };
  let api = null; let rows = []; let at = 0; let asking = false; let corner = null;
  /** 12 s, 3 min, 1.5 hours: as exact as an estimate deserves. */
  const words = (s) => (s < 50 ? `${Math.max(5, Math.round(s / 5) * 5)} s` : s < 3300 ? `${Math.max(1, Math.round(s / 60))} min` : `${Math.round(s / 1800) / 2} hours`.replace(/^1 hours/, '1 hour'));
  /** How full the bar is and what it says. Never full before the work is done, and never a promise it can't keep. */
  function look(r) {
    const { for_s: went, expect_s: all, share } = r; if (!all) return { full: share || null, text: went > 4 ? `${words(went)} so far` : '' };
    const p = share == null ? went / all : Math.max(share, went / all); const full = p < 0.85 ? p : 0.85 + 0.13 * (1 - Math.exp(-(p - 0.85) * 2.5)); const left = all - went;
    if (left <= 0) return { full, text: went > all * 1.25 + 3 ? `Longer than usual, ${words(went)} so far` : 'Almost done' };
    return { full, text: r.sure === false ? `Usually about ${words(all)}` : `About ${words(left)} left` };
  }
  /** A copy without a server only downloads. It counts the bytes. */
  function loads(key) { const L = window.__VERIMENT_LOADS__; const d = L && Object.values(L).find((x) => x.key === key && !x.done); if (!d) return null; const went = (performance.now() - d.t) / 1000; const share = d.size > 0 ? Math.min(1, Math.max(0, d.got / d.size)) : null; return { for_s: went, share, expect_s: share != null && share > 0.02 && went > 0.4 ? went / share : null, sure: true }; }
  const match = (key) => { const r = rows.find((x) => (key.endsWith('*') ? x.key.startsWith(key.slice(0, -1)) : x.key === key)); return r ? { ...r, for_s: r.for_s + (performance.now() - at) / 1000 } : loads(key); };
  const visible = (n) => {
    if (!n || !n.isConnected) return false;
    if (n.closest && n.closest('[hidden],.hi')) return false;
    if ('offsetParent' in n && n.offsetParent === null) {
      if (typeof getComputedStyle === 'function') {
        const st = getComputedStyle(n);
        if (!st || st.position !== 'fixed' || st.display === 'none' || st.visibility === 'hidden') return false;
      } else {
        return false;
      }
    }
    if (typeof getComputedStyle === 'function') {
      const st = getComputedStyle(n);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
    }
    return true;
  };
  function paint(n) {
    const r = match(n.dataset.key); const [, say, bar] = n.children;
    if (!r) {
      n.classList.add('idle');
      if (say.textContent) say.textContent = '';
      if (bar.firstChild.style.width) bar.firstChild.style.width = '';
      bar.removeAttribute('aria-valuenow');
      n.title = '';
      return false;
    }
    const q = look(r); n.classList.toggle('idle', q.full == null); if (say.textContent !== q.text) say.textContent = q.text;
    bar.firstChild.style.width = q.full == null ? '' : `${(q.full * 100).toFixed(1)}%`;
    if (q.full == null) bar.removeAttribute('aria-valuenow');
    else bar.setAttribute('aria-valuenow', String(Math.round(q.full * 100)));
    n.title = r.note || ''; return true;
  }
  async function tick() {
    if (document.hidden) return;
    const all = [...document.querySelectorAll('.vmW')].filter(visible);
    if (!all.length) return;
    if (api && !asking && performance.now() - at > 1100) { asking = true; try { const d = await api('/waits'); rows = (d && d.now) || []; } catch (_) { rows = []; } at = performance.now(); asking = false; }
    all.forEach((n) => { if (visible(n)) paint(n); });
    if (corner && !match(corner.firstChild.dataset.key) && performance.now() - corner.t > 2500) { corner.remove(); corner = null; }
  }
  function bar(key, text, cls) {
    if (!document.getElementById('vmWcss')) { const s = el('style'); s.id = 'vmWcss'; s.textContent = CSS; document.head.append(s); }
    const n = el('div', `vmW idle${cls ? ` ${cls}` : ''}`); n.dataset.key = key; const i = el('i'); i.setAttribute('role', 'progressbar'); i.setAttribute('aria-valuemin', '0'); i.setAttribute('aria-valuemax', '100'); i.setAttribute('aria-label', text); i.append(el('u')); n.append(el('span', '', text), el('b'), i); paint(n); return n;
  }
  /** Put a bar in a box once, however often this is called. */
  function into(box, key, text, cls) { if (!box) return; const f = box.firstElementChild; if (f && f.classList.contains('vmW') && f.dataset.key === key && box.childNodes.length === 1) return; box.replaceChildren(bar(key, text, cls)); }
  /** For work that goes on while the page can be used. */
  function float(host, key, text) { if (corner && corner.isConnected && corner.firstChild.dataset.key === key) return; if (corner) corner.remove(); corner = el('div', 'vmWc'); corner.append(bar(key, text)); corner.t = performance.now(); host.append(corner); }
  function dismiss(key) { if (corner && (!key || (corner.firstChild && corner.firstChild.dataset.key === key))) { corner.remove(); corner = null; } }
  setInterval(tick, 300);
  window.VMWait = { init: (f) => { api = f; }, bar, into, float, dismiss, look, words };
})();
