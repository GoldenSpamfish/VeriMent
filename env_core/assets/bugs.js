/** "Something's wrong": a report about Veriment itself, for the person's own AI or for GitHub. The rest is in env_core/bugs.py */
(() => {
  const errors = []; const note = (t) => { const s = String(t || '').slice(0, 500); if (s && errors[errors.length - 1] !== s) errors.push(s); if (errors.length > 5) errors.shift(); };
  addEventListener('error', (e) => { if (e.message) note(`${e.message} (${String(e.filename || '').split('/').pop()}:${e.lineno})`); });
  addEventListener('unhandledrejection', (e) => note((e.reason && e.reason.message) || e.reason));
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
.bgPop,.mbPop.bgPop{position:fixed;z-index:80;max-width:calc(100vw - 16px);overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,.28);width:340px;padding:16px;font-size:14px;color:var(--ink)}.bgPop b{display:block;font-size:15px;font-weight:600;margin-bottom:10px}.bgPop textarea{width:100%;font:inherit;color:var(--ink);background:var(--sunk);border:1px solid var(--line);border-radius:8px;padding:8px 10px;resize:vertical;display:block;margin-bottom:8px;line-height:1.4}
.bgPop .bt{width:100%;justify-content:center;min-height:36px;margin-top:6px}.bgN{color:var(--ink3);font-size:13px;margin-top:10px}.bgPop details{margin-top:10px;font-size:13px;color:var(--ink2)}.bgPop summary{cursor:pointer}.bgPop pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;color:var(--ink3);margin:6px 0 0}.bgE{color:var(--bad);margin-top:8px}`;
  let cleanup = null;
  const safeHttps = (u) => (typeof u === 'string' && /^https:\/\//i.test(u) ? u : '');

  function init(bridge, tab) {
    if (window.__VERIMENT_SNAPSHOT__ && !window.__VERIMENT_TRY__) return null; // a copy has nobody to send it to
    if (cleanup) { cleanup(); cleanup = null; }
    if (!document.getElementById('bgCss')) { const css = el('style'); css.id = 'bgCss'; css.textContent = CSS; document.head.append(css); }
    const b = el('button', 'bt gh sq'); b.type = 'button'; b.id = 'bgB'; b.title = 'Something’s wrong with Veriment?'; b.setAttribute('aria-label', 'Report a problem with Veriment'); b.setAttribute('aria-expanded', 'false');
    b.innerHTML = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M2.5 3h11v8H8l-3 2.5V11H2.5z"/><path d="M8 5v2.6M8 9.2v.1"/></svg>';
    let pop = null; const kept = { what: '', should: '' };
    const shut = () => { if (pop) { pop.remove(); pop = null; b.setAttribute('aria-expanded', 'false'); } };
    const placePop = () => {
      if (!pop) return;
      const r = (document.getElementById('mdMoreB') || b).getBoundingClientRect();
      const top = Math.max(8, Math.min(r.bottom + 6, innerHeight - 180));
      pop.style.top = `${top}px`;
      pop.style.maxHeight = `calc(100dvh - ${Math.ceil(top + 10)}px)`;
      pop.style.left = `${Math.max(8, Math.min(r.right - pop.offsetWidth, innerWidth - pop.offsetWidth - 8))}px`;
    };
    const seen = () => [`Tab: ${tab()}`, ...errors.map((e) => `Error: ${e}`)].join('\n');
    async function send(to, btns, err) {
      if (!kept.what.trim()) { pop.querySelector('textarea').focus(); return; }
      const win = to === 'github' ? window.open('', '_blank') : null; if (win) win.opener = null; // opened now, or the browser blocks it
      for (const x of btns) x.disabled = true; err.textContent = '';
      try {
        const r = await bridge.api('/bugs', { ...kept, to, tab: tab(), browser: (navigator.userAgent.match(/(Firefox|Edg|OPR|Chrome|Version)\/[\d]+/g) || ['']).pop().replace('Version', 'Safari').replace('Edg/', 'Edge/').replace('/', ' '), errors });
        if (to === 'github') {
          const url = safeHttps(r && r.url);
          if (!url) throw new Error('Invalid report URL');
          if (win) win.location = url; else { const a = el('a', '', 'Open the form'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; err.replaceChildren('Your browser blocked the page. ', a); for (const x of btns) x.disabled = false; return; }
        }
        kept.what = ''; kept.should = ''; shut(); bridge.toast(to === 'github' ? 'Check the form, then send it' : `Sent to your AI as comment #${r.comment}. You’ll see the fix first.`);
      } catch (e) { if (win) win.close(); err.textContent = String((e && e.message) || e).replace(/^Error:\s*/, ''); for (const x of btns) x.disabled = false; }
    }
    function open() {
      pop = el('div', 'mbPop bgPop'); pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-modal', 'true'); pop.setAttribute('aria-label', 'Something’s wrong with Veriment');
      const box = (k, p, rows) => { const t = el('textarea'); t.rows = rows; t.placeholder = p; t.setAttribute('aria-label', p); t.value = kept[k]; t.oninput = () => { kept[k] = t.value; }; return t; };
      const err = el('div', 'bgE'); err.setAttribute('role', 'alert'); const mk = (t, to, c) => { const x = el('button', c, t); x.type = 'button'; x.onclick = () => send(to, btns, err); return x; }; const btns = [];
      btns.push(mk('Have my AI fix it', 'ai', 'bt pri'), mk('Report it on GitHub', 'github', 'bt'));
      const d = el('details'); d.append(el('summary', '', 'Also included'), el('pre', '', `${seen()}\nVeriment version, system and browser`));
      pop.append(el('b', '', 'Something’s wrong with Veriment?'), box('what', 'What happened?', 3), box('should', 'What should have happened? (optional)', 2), ...btns, err, d, el('div', 'bgN', 'GitHub is public. Nothing is sent there until you say so, and no project files are included.'));
      document.body.append(pop); placePop(); b.setAttribute('aria-expanded', 'true'); pop.querySelector('textarea').focus();
    }
    b.onclick = () => (pop ? shut() : open());
    const onPtr = (e) => { if (pop && !pop.contains(e.target) && !b.contains(e.target)) shut(); };
    const onKey = (e) => {
      if (!pop) return;
      if (e.key === 'Escape') { e.stopPropagation(); shut(); (document.getElementById('mdMoreB') || b).focus(); return; }
      if (e.key === 'Tab') {
        const f = [...pop.querySelectorAll('button:not([disabled]),textarea:not([disabled]),input:not([disabled]),summary,a[href],[tabindex]:not([tabindex="-1"])')].filter((x) => x.offsetParent !== null);
        if (!f.length) return;
        const first = f[0]; const last = f[f.length - 1];
        if (e.shiftKey && (document.activeElement === first || !pop.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && (document.activeElement === last || !pop.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
      }
    };
    const onRes = () => placePop();
    addEventListener('pointerdown', onPtr, true);
    addEventListener('keydown', onKey, true);
    addEventListener('resize', onRes);
    cleanup = () => { shut(); removeEventListener('pointerdown', onPtr, true); removeEventListener('keydown', onKey, true); removeEventListener('resize', onRes); };
    return b;
  }
  window.__VERIMENT_BUGS__ = { init };
})();
