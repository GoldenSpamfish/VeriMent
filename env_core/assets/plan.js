/** The Requirements and Blockout tabs. Data and changes: env_core/goals.py and env_core/blockouts.py */
(() => {
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, fn, cls) => { const b = el('button', cls || 'bt', text); b.type = 'button'; b.onclick = fn; return b; };
  const num = (v) => (v == null ? '' : (+(+v).toPrecision(6)).toLocaleString('en-US', { maximumFractionDigits: 4 }));
  const SIGN = { '>=': 'at least', '<=': 'at most', '==': 'exactly' };
  const CSS = `
#plan{position:absolute;inset:0;z-index:24;overflow:auto;background:var(--view);color:var(--ink);font-size:14px;line-height:1.45}#plan[hidden]{display:none}
.plW{max-width:900px;width:100%;min-width:0;margin:0 auto;padding:26px 24px 64px;overflow-wrap:anywhere}#plan h1{font-size:20px;line-height:1.3;margin:0 0 4px;font-weight:600}#plan h2{font-size:15px;margin:28px 0 8px;font-weight:600}.plN{color:var(--ink3);font-size:13px}
#plan input,#plan select,#plan textarea{font:inherit;color:var(--ink);background:var(--panel);border:1px solid var(--line);border-radius:7px;min-height:34px;padding:6px 10px;min-width:0}#plan textarea{width:100%;resize:none;display:block;line-height:1.4}
.plGoal{font-size:20px!important;font-weight:600;border-color:transparent!important;background:none!important;padding:4px 8px!important;margin-left:-9px}.plGoal.long{font-size:16px!important;overflow:hidden!important;mask-image:linear-gradient(#000 60%,transparent)}.plGoal:hover{border-color:var(--line)!important}.plGoal:focus,.plGoal:placeholder-shown{border-color:var(--line)!important;background:var(--panel)!important}
.plBox{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}.plRow{display:grid;grid-template-columns:minmax(0,1fr) auto 122px 30px;gap:12px;align-items:center;padding:9px 8px 9px 14px;border-top:1px solid var(--line)}.plRow:first-child{border-top:0}.plRow>div:first-child{min-width:0;overflow-wrap:anywhere}
.plV{display:flex;align-items:center;gap:7px;color:var(--ink2);white-space:nowrap}.plV input{width:84px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}.plV span:last-child{min-width:34px}.plRow.guess{background:var(--warnbg)}
.plOk{color:var(--ink3);font-size:13px;display:flex;gap:6px;align-items:center;white-space:nowrap}.plOk svg{width:14px;height:14px;color:var(--ok)}.plX{border:0;background:none;color:var(--ink3);cursor:pointer;width:30px;height:30px;border-radius:6px;font-size:17px;line-height:1}.plX:hover{background:var(--raise);color:var(--ink)}
.plRow.words{grid-template-columns:minmax(140px,.9fr) minmax(0,1.4fr) auto 30px}.plRow.words .plV{white-space:normal;min-width:0;width:100%}.plRow.words .plV textarea{width:100%;min-width:0;text-align:left;font-weight:400;white-space:pre-wrap;overflow-wrap:anywhere;overflow:hidden}.plG{padding:14px 14px 6px;border-top:1px solid var(--line);font-weight:600;color:var(--ink2);font-size:13px}.plG:first-child{border-top:0}.plG+.plRow{border-top:0}.plAdd.words{grid-template-columns:minmax(0,1fr) auto minmax(0,1fr) auto!important}.plAdd input[hidden]{display:none}.plAdd{display:grid;grid-template-columns:minmax(0,1fr) auto 90px 80px auto;gap:8px;padding:10px 14px;border-top:1px solid var(--line)}.plBox>.plAdd:first-child{border-top:0}
.plQ{padding:14px;border-top:1px solid var(--line);overflow-wrap:anywhere}.plQ:first-child{border-top:0}.plQ b{font-weight:600}.plQ form,.plOpts{display:flex;flex-wrap:wrap;gap:8px;margin-top:9px}.plQ form input{flex:1;min-width:160px}
.plTo{display:flex;gap:10px;flex-wrap:wrap;align-items:baseline}.plTo s{color:var(--ink3)}.plFact{display:grid;grid-template-columns:78px minmax(0,1fr);gap:8px;margin-top:6px}.plFact span{color:var(--ink3)}.plLock{display:flex;align-items:center;gap:14px;margin-top:20px;flex-wrap:wrap}.plLock>div{flex:1;min-width:220px}#plan .bt.pri[disabled]{opacity:.45;cursor:default}#plan details{margin-top:22px}#plan summary{cursor:pointer;color:var(--ink2)}#plan details .plBox{margin-top:10px}.plErr{color:var(--bad);margin:8px 0}
#plan .plW::after{content:'';display:block;height:80px}#plan.split{left:auto;width:var(--planW,46%);border-left:1px solid var(--line);background:var(--panel)}#plan.split .plW{max-width:100%;padding:18px 18px 40px}.modes.planSplit #stage3dMount{right:var(--planW,46%)!important;width:calc(100% - var(--planW,46%))!important}.modes.planSplit #mdLoad{right:var(--planW,46%)}
#planGrip{position:absolute;z-index:32;display:none;touch-action:none;top:0;bottom:0;right:calc(var(--planW,46%) - 7px);width:14px;cursor:ew-resize}.modes.planSplit #planGrip{display:block}#planGrip::after{content:'';position:absolute;left:5px;top:calc(50% - 22px);width:4px;height:44px;border-radius:2px;background:var(--ink3);opacity:.7}#planGrip:hover::after,#planGrip:focus-visible::after,#planGrip.on::after{background:var(--accent);opacity:1}#planGrip:focus-visible{outline:none}
.plC{overflow-x:auto;margin:14px -18px 0;padding:0;-webkit-overflow-scrolling:touch}.plC table{border-collapse:separate;border-spacing:0;table-layout:fixed;width:100%}.plC col.plColL{width:132px}.plC th,.plC td{text-align:left;vertical-align:top;padding:9px 12px;border-top:1px solid var(--line);border-bottom:0;font-weight:400;white-space:normal;overflow-wrap:anywhere;word-break:normal;background:transparent;color:var(--ink)}.plC th[data-col],.plC td[data-col]{min-width:170px;max-width:240px}.plC tr>:first-child{position:sticky;left:0;z-index:2;width:132px;min-width:116px;padding-left:18px;background:var(--panel);color:var(--ink2);box-shadow:1px 0 0 var(--line)}.plC thead th{border-top:0;padding-top:12px}.plC thead th:first-child{z-index:3}
.plC [data-col]{cursor:pointer;transition:background .12s}.plC [data-col].hov{background:color-mix(in srgb,var(--pick) 45%,transparent)}.plC .sel,.plC .sel.hov{background:var(--pick)}.plC thead [data-col]{border-radius:10px 10px 0 0}.plC tbody tr:last-child [data-col]{border-radius:0 0 10px 10px}.plC thead .sel{border-radius:10px 10px 0 0}.plC tbody tr:last-child .sel{border-radius:0 0 10px 10px}.plC .off{opacity:.55}.plC thead button.plT{display:block;width:100%;max-width:100%;border:0;background:none;color:var(--ink);font:inherit;font-weight:600;font-size:15px;text-align:left;padding:0;cursor:pointer;line-height:1.3;white-space:normal;overflow-wrap:break-word;word-break:normal}
.plC .bad{color:var(--bad);font-weight:600}.plC .gap{color:var(--ink3)}.plC ul{margin:0;padding:0;list-style:none}.plC li+li{margin-top:3px}.plTag{display:inline-block;font-size:12px;font-weight:600;padding:1px 7px;border-radius:5px;background:var(--okbg);color:var(--ok);margin-top:5px}.plTag.dropped{background:var(--raise);color:var(--ink3)}.plC img{width:100%;border-radius:7px;margin-bottom:8px;display:block}.plBtns{display:flex;gap:6px;flex-wrap:wrap}
.plNone{max-width:52ch;padding:8vh 0 0}.plNone p{color:var(--ink2)}.plSay{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}.plSay input{flex:1;min-width:160px}#plan .plSay .bt{max-width:100%;height:auto;min-height:32px;padding:6px 12px;white-space:normal;text-align:left;line-height:1.3}
@media(max-width:860px){.plW,#plan.split .plW{padding:18px 14px 60px}.plC{margin:14px -14px 0}.plC tr>:first-child{padding-left:14px}.plRow,.plRow.words{grid-template-columns:minmax(0,1fr) 30px;gap:6px 8px}.plRow>.plV{grid-column:1/-1;grid-row:2}.plRow>:nth-child(3){grid-column:1/-1;grid-row:3}.plAdd{grid-template-columns:1fr 1fr}.plAdd input:first-child{grid-column:1/-1}#plan.split{left:0;width:auto;top:calc(100% - var(--planH,45%));border-left:0;border-top:1px solid var(--line)}.modes.planSplit #stage3dMount{right:0!important;width:100%!important;bottom:var(--planH,45%)!important;height:calc(100% - var(--planH,45%))!important}.modes.planSplit #mdLoad{right:0;bottom:var(--planH,45%)}.modes.planSplit #mdNext{max-width:300px;bottom:calc(var(--planH,45%) + 14px)}#planGrip{top:auto;left:0;right:0;width:auto;height:22px;bottom:calc(var(--planH,45%) - 11px);cursor:ns-resize}#planGrip::after{left:calc(50% - 24px);top:9px;width:48px;height:4px}}
@media(max-width:640px){.modes.planSplit #mdNext{display:none}.plC col.plColL,.plC tr>:first-child{width:108px;min-width:100px}}`;
  const TICK = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5l3.2 3L13 4.5"/></svg>';

  function init(bridge, on) {
    const css = el('style'); css.textContent = CSS; document.head.append(css);
    const pane = el('div'); pane.id = 'plan'; pane.hidden = true; const edge = el('div'); edge.id = 'planGrip'; bridge.host.parentElement.append(pane, edge); on.split(edge, pane);
    const fitWords = () => { for (const ta of pane.querySelectorAll('.plRow.words textarea')) { ta.style.height = 'auto'; ta.style.height = `${Math.max(34, ta.scrollHeight + 2)}px`; } };
    if (typeof ResizeObserver !== 'undefined') new ResizeObserver(fitWords).observe(pane);
    const shut = !!window.__VERIMENT_SNAPSHOT__ && !window.__VERIMENT_TRY__;
    let kind = ''; let goals = null; let block = null; let sel = ''; let error = ''; let asking = null; const drafts = {}; let projectGen = 0;
    const get = async (p) => { try { return await bridge.api(p); } catch (_) { return null; } };
    async function send(path, body, quiet) {
      if (shut) { bridge.toast('This is a copy to look at. Changes are made in the project.'); return false; }
      const pid = bridge.pid(); const gen = projectGen;
      error = '';
      try {
        const r = await bridge.api(path, body);
        if (pid !== bridge.pid() || gen !== projectGen) return false;
        if (path === '/goals') goals = r;
        else {
          const next = await get('/blockouts');
          if (pid !== bridge.pid() || gen !== projectGen) return false;
          block = next;
        }
        if (!quiet) { on.changed(); draw(); }
        return true;
      } catch (e) {
        if (pid !== bridge.pid() || gen !== projectGen) return false;
        error = String((e && e.message) || e).replace(/^Error:\s*/, '');
        draw();
        return false;
      }
    }
    const change = (op, a = {}, quiet = false) => send('/goals', { op, ...a }, quiet);

    function answerForm(q) {
      const f = el('form'); const i = el('input'); i.placeholder = 'Your answer'; i.setAttribute('aria-label', `Answer: ${q.ask}`); i.value = drafts[q.id] || ''; i.oninput = () => { drafts[q.id] = i.value; };
      const b = btn('Answer', null, 'bt pri'); b.type = 'submit'; f.append(i, b);
      f.onsubmit = (e) => { e.preventDefault(); if (i.value.trim()) { const t = i.value.trim(); delete drafts[q.id]; change('answer', { id: q.id, text: t }); } };
      return f;
    }
    function reqRow(r) {
      const words = r.value == null && !!r.target; const row = el('div', `plRow${r.agreed ? '' : ' guess'}${words ? ' words' : ''}`); const a = el('div'); a.append(el('div', '', r.name)); if (r.why) a.append(el('div', 'plN', r.why));
      const v = el('div', 'plV'); const i = el(words ? 'textarea' : 'input');
      const fit = () => { if (!words) return; i.style.height = 'auto'; i.style.height = `${Math.max(34, i.scrollHeight + 2)}px`; };
      if (words) { i.rows = 1; i.value = r.target; i.title = r.target; i.setAttribute('aria-label', r.name); i.oninput = fit; requestAnimationFrame(fit); }
      else { i.value = r.value == null ? '' : r.value; i.inputMode = 'decimal'; i.setAttribute('aria-label', `${r.name}, ${r.unit}`); }
      i.readOnly = shut;
      i.onchange = () => { if (words) { const s = i.value.replace(/\s+/g, ' ').trim(); if (!s || s === r.target) { i.value = r.target; fit(); } else change('set', { id: r.id, target: s }); return; } const n = Number(i.value.replace(',', '.')); if (!i.value.trim() || Number.isNaN(n)) { i.value = r.value == null ? '' : r.value; return; } if (n !== r.value) change('set', { id: r.id, value: n }); };
      i.onkeydown = (e) => { if (e.key === 'Enter' && (!words || !e.shiftKey)) { if (words) e.preventDefault(); i.blur(); } };
      if (words) v.append(i); else v.append(el('span', '', SIGN[r.op]), i, el('span', '', r.unit));
      const who = el('div'); if (r.agreed) { const o = el('div', 'plOk'); o.innerHTML = TICK; o.append('Agreed'); who.append(o); } else if (r.open) who.append(el('div', 'plN', 'Not decided')); else who.append(btn('Agree', () => change('agree', { id: r.id })));
      const x = btn('×', () => { if (confirm(`Take out "${r.name}"?`)) change('remove', { id: r.id }); }, 'plX'); x.title = 'Take out'; x.setAttribute('aria-label', `Take out ${r.name}`); x.hidden = shut;
      row.append(a, v, who, x); return row;
    }
    function drawGoals() {
      const w = el('div', 'plW'); const g = goals; if (!g) { w.append(el('div', 'plN', 'Loading')); return w; }
      if (!g.file) { const n = el('div', 'plNone'); n.append(el('h1', '', 'No requirements here yet'), el('p', '', 'This project has no system.yaml. Ask your AI to start one with env-init.')); w.append(n); return w; }
      const t = el('textarea', 'plGoal'); t.rows = 1; t.value = drafts.goal ?? g.about; t.placeholder = 'What are you making? Say it in a sentence.'; t.setAttribute('aria-label', 'What it is'); t.readOnly = shut;
      const grow = () => { t.style.height = 'auto'; const max = document.activeElement === t ? 1e9 : 108; t.style.height = `${Math.min(t.scrollHeight + 2, max)}px`; t.classList.toggle('long', t.scrollHeight + 2 > max); }; t.onfocus = () => grow(); t.oninput = () => { drafts.goal = t.value; grow(); }; requestAnimationFrame(grow);
      t.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); t.blur(); } }; t.onblur = () => { grow(); t.scrollTop = 0; const s = t.value.trim(); delete drafts.goal; if (s && s !== g.about) change('about', { text: s }); };
      w.append(t); if (!g.about && !g.rows.length) w.append(el('div', 'plN', 'Or describe it to your AI, and fill this in together.')); if (error) w.append(el('div', 'plErr', error));
      const open = g.questions.filter((q) => !q.answer); const did = g.questions.filter((q) => q.answer);
      if (open.length) {
        w.append(el('h2', '', open.length === 1 ? 'Your AI has a question' : `Your AI has ${open.length} questions`)); const box = el('div', 'plBox');
        for (const q of open) { const d = el('div', 'plQ'); d.append(el('b', '', q.ask)); if (q.why) d.append(el('div', 'plN', q.why)); if (q.options.length) { const o = el('div', 'plOpts'); for (const x of q.options) o.append(btn(x, () => change('answer', { id: q.id, text: x }))); d.append(o); } d.append(answerForm(q)); box.append(d); }
        w.append(box);
      }
      const wait = g.changes.filter((c) => c.state === 'waiting'); const was = g.changes.filter((c) => c.state !== 'waiting');
      if (wait.length) {
        w.append(el('h2', '', wait.length === 1 ? 'Your AI wants to change a requirement' : `Your AI wants to change ${wait.length} requirements`)); const box = el('div', 'plBox');
        for (const c of wait) {
          const q = el('div', 'plQ'); const h = el('div', 'plTo'); h.append(el('b', '', c.name), el('s', '', c.was), el('b', '', c.becomes)); q.append(h);
          const fact = (k, t) => { const d = el('div', 'plFact'); d.append(el('span', '', k), el('div', '', t)); return d; }; q.append(fact('Why', c.because), fact('To keep it', c.keep));
          const f = el('form'); const i = el('input'); i.placeholder = 'Add a note (optional)'; i.setAttribute('aria-label', `Note on ${c.name}`); i.value = drafts[c.id] || ''; i.oninput = () => { drafts[c.id] = i.value; };
          const say = (yes) => { const text = i.value.trim(); delete drafts[c.id]; change('decide', { id: c.id, yes, text }); }; f.onsubmit = (e) => e.preventDefault();
          f.append(i, btn('Keep it', () => say(false)), btn('Change it', () => say(true))); if (!shut) q.append(f); box.append(q);
        }
        w.append(box);
      }
      const guess = g.rows.filter((r) => !r.agreed && !r.open); w.append(el('h2', '', 'Requirements'));
      if (guess.length) {
        const n = el('div', 'plLock'); n.style.margin = '0 0 10px';
        n.append(el('div', 'plN', guess.length === 1 ? 'One is your AI’s guess. Change it or agree to it.' : `${guess.length} are your AI’s guesses. Change them or agree to them.`));
        if (guess.length > 1) {
          const allB = btn('Agree to all', async () => {
            allB.disabled = true; allB.textContent = 'Agreeing…';
            const pid = bridge.pid(); const gen = projectGen;
            let ok = true;
            for (const r of guess) { if (!(await change('agree', { id: r.id }, true))) { ok = false; break; } }
            if (pid === bridge.pid() && gen === projectGen) { on.changed(); draw(); if (!ok && allB.isConnected) { allB.disabled = false; allB.textContent = 'Agree to all'; } }
          });
          n.append(allB);
        }
        w.append(n);
      }
      const box = el('div', 'plBox'); const nice = (t) => (/^(mission)?$/i.test(t) ? 'General' : t[0].toUpperCase() + t.slice(1)); const groups = [...new Set(g.rows.map((r) => nice(r.group)))]; for (const x of groups) { if (groups.length > 1) box.append(el('div', 'plG', x)); for (const r of g.rows) if (nice(r.group) === x) box.append(reqRow(r)); }
      if (!shut) {
        const f = el('form', 'plAdd'); const d = drafts.add || (drafts.add = {}); const field = (k, p) => { const i = el('input'); i.placeholder = p; i.setAttribute('aria-label', p); i.value = d[k] || ''; i.oninput = () => { d[k] = i.value; }; return i; };
        const n = field('name', 'What it has to do, such as travel'); const s = el('select'); s.setAttribute('aria-label', 'At least or at most'); for (const [k, x] of Object.entries(SIGN)) s.append(new Option(x, k)); s.append(new Option('is', 'is')); s.value = d.sign || '>=';
        const v = field('value', 'Number'); v.inputMode = 'decimal'; const u = field('unit', 'Unit'); const b = btn('Add', null, 'bt'); b.type = 'submit'; f.append(n, s, v, u, b); const kindOf = () => { const w1 = s.value === 'is'; f.classList.toggle('words', w1); u.hidden = w1; v.placeholder = w1 ? 'In words, such as ASA' : 'Number'; v.setAttribute('aria-label', v.placeholder); v.inputMode = w1 ? 'text' : 'decimal'; }; s.onchange = () => { d.sign = s.value; kindOf(); }; kindOf();
        f.onsubmit = async (e) => { e.preventDefault(); const x = Number(v.value.replace(',', '.')); if (!n.value.trim()) { n.focus(); return; } const inWords = s.value === 'is'; if (!v.value.trim() || (!inWords && Number.isNaN(x))) { v.focus(); return; } const a = inWords ? { name: n.value.trim(), target: v.value.trim() } : { name: n.value.trim(), sign: s.value, value: x, unit: u.value.trim() }; drafts.add = {}; if (await change('add', a)) { const i = pane.querySelector('.plAdd input'); if (i) i.focus(); } else drafts.add = d; };
        box.append(f);
      }
      w.append(box);
      if (g.push.length) { w.append(el('h2', '', 'Push for')); const b2 = el('div', 'plBox'); for (const p of g.push) { const r = el('div', 'plQ'); r.append(el('b', '', p.name), el('div', 'plN', `The ${p.way} the better${p.value != null ? `. Compared with ${num(p.value)} ${p.unit}` : ''}`)); b2.append(r); } w.append(b2); }
      const k = g.lock; const bar = el('div', 'plLock'); const say = el('div'); const names = k.changed.map((c) => (g.rows.find((r) => r.id === c) || {}).name || c.replace(/_/g, ' '));
      say.append(el('b', '', !k.locked ? 'Not locked yet' : names.length ? 'Changed since you locked them' : `Locked on ${k.on}`), el('div', 'plN', !k.locked ? 'Once you lock them, a check fails if anyone loosens one.' : names.length ? names.join(', ') : 'A check fails if anyone loosens one.'));
      bar.append(say); if (!k.locked || names.length) { const b = btn(k.locked ? 'Lock them again' : 'Lock requirements', () => change('lock'), 'bt pri'); b.disabled = shut || !g.rows.length || guess.length > 0; if (guess.length) b.title = 'Agree to every one first'; bar.append(b); } if (g.rows.length) w.append(bar);
      if (did.length) { const d = el('details'); d.dataset.k = 'answered'; d.append(el('summary', '', `Answered questions (${did.length})`)); const b3 = el('div', 'plBox'); for (const q of did) { const r = el('div', 'plQ'); r.append(el('b', '', q.ask), el('div', '', q.answer)); b3.append(r); } d.append(b3); w.append(d); }
      if (was.length) { const d = el('details'); d.dataset.k = 'changes'; d.append(el('summary', '', `Proposed changes so far (${was.length})`)); const b5 = el('div', 'plBox'); for (const c of [...was].reverse()) { const r = el('div', 'plQ'); r.append(el('b', '', c.state === 'changed' ? `${c.name}: ${c.was}, now ${c.becomes}` : `${c.name}: kept at ${c.was}`), el('div', 'plN', [c.because, c.said, c.on && `Decided ${c.on}`].filter(Boolean).map((t) => t.replace(/\.?$/, '.')).join(' '))); b5.append(r); } d.append(b5); w.append(d); }
      if (g.rules.length) { const d = el('details'); d.dataset.k = 'rules'; d.append(el('summary', '', `Limits the built-in checks use (${g.rules.length})`)); const b4 = el('div', 'plBox'); for (const r of g.rules) b4.append(reqRow(r)); d.append(b4); w.append(d); }
      return w;
    }

    /** Draw the option's CAD in the 3D view beside the table. */
    function open3d(o) { const i = o && o.model_id ? bridge.scenes().findIndex((s) => s.scene_id === o.model_id) : -1; if (i >= 0 && (bridge.scene() || {}).scene_id !== o.model_id) { on.loading(); bridge.openScene(i); } else if (i < 0 && o && o.model_id) bridge.reload().then(() => { const j = bridge.scenes().findIndex((s) => s.scene_id === o.model_id); if (j >= 0) bridge.openScene(j); }); }
    async function decide(o, op, because = '') { asking = null; await send('/blockouts', { op, id: o.id, because }); }
    function drawBlock() {
      const w = el('div', 'plW'); const b = block; if (!b) { w.append(el('div', 'plN', 'Loading')); return w; }
      if (!b.options.length) {
        const n = el('div', 'plNone'); n.append(el('h1', '', 'No blockouts yet'), el('p', '', b.rows.length ? 'Rough options go here side by side, each scored against your requirements. Then you pick one.' : 'Write a few requirements first. Rough options are scored against them here, and then you pick one.'));
        const ask = btn(b.rows.length ? 'Ask for some' : 'Go to Requirements', async () => { if (!b.rows.length) { on.go('goals'); return; } if (shut) return; ask.disabled = true; try { await bridge.api('/comments', { text: 'Make two to four blockouts that work in different ways, with rough CAD and an estimate for every requirement. Use env-blockout. Then recommend one and say why.', anchor: {}, picture: '' }); bridge.toast('Sent. They appear here as they’re made.'); } catch (_) { ask.disabled = false; } }, 'bt pri'); ask.disabled = shut && b.rows.length > 0; n.append(ask); w.append(n); return w;
      }
      const O = b.options; if (!O.some((o) => o.id === sel)) sel = (O.find((o) => o.model_id) || O[0]).id;
      const picked = O.find((o) => o.state === 'picked'); w.append(el('h1', '', picked ? `You picked ${picked.title}` : `${O.filter((o) => o.state !== 'dropped').length} ways to do it`)); if (picked && picked.because) w.append(el('div', 'plN', picked.because)); if (error) w.append(el('div', 'plErr', error));
      const box = el('div', 'plC'); const t = el('table'); const cg = el('colgroup'); cg.append(el('col', 'plColL')); for (let k = 0; k < O.length; k++) cg.append(el('col', 'plColO')); t.append(cg); t.style.minWidth = `${132 + O.length * 190}px`; const head = el('tr'); head.append(el('th', '', '')); const cls = (o) => `${o.id === sel ? 'sel' : ''}${o.state === 'dropped' ? ' off' : ''}`;
      for (const o of O) { const c = el('th', cls(o)); c.scope = 'col'; if (o.picture_url) { const i = el('img'); i.src = o.picture_url; i.alt = ''; c.append(i); } c.dataset.col = o.id; const b1 = btn(o.title, () => choose(o), 'plT'); b1.setAttribute('aria-pressed', o.id === sel); c.append(b1); if (o.state !== 'open') c.append(el('span', `plTag ${o.state}`, o.state === 'picked' ? 'Picked' : 'Dropped')); head.append(c); }
      const choose = (o) => { if (sel !== o.id) { sel = o.id; draw(); } open3d(o); };
      /** The whole column is the button. Its own buttons and selected words keep working. */
      const colOf = (e) => { const c = e.target.closest('[data-col]'); return c && !(e.target.closest('button') && !e.target.closest('.plT')) ? c.dataset.col : ''; };
      t.onclick = (e) => { const id = colOf(e); if (!id || e.target.closest('button') || String(getSelection()).trim()) return; choose(O.find((o) => o.id === id)); };
      let over = ''; const light = (id) => { if (id === over) return; over = id; for (const c of t.querySelectorAll('[data-col]')) c.classList.toggle('hov', c.dataset.col === id); }; t.onpointermove = (e) => { if (e.pointerType === 'mouse') light(colOf(e)); }; t.onpointerleave = () => light('');
      const th = el('thead'); th.append(head); const tb = el('tbody'); const row = (label, note, cell) => { const r = el('tr'); const h = el('th', '', label); h.scope = 'row'; if (note) h.append(el('div', 'plN', note)); r.append(h); for (const o of O) { const c = el('td', cls(o)); c.dataset.col = o.id; cell(o, c); r.append(c); } tb.append(r); };
      row('How it works', '', (o, c) => c.append(o.idea || ''));
      const best = (id, way) => { const v = O.filter((o) => o.state !== 'dropped').map((o) => ((o.scores || {})[id] || {}).value).filter((x) => x != null); return v.length > 1 ? Math[way === 'lower' ? 'min' : 'max'](...v) : null; };
      const score = (r, o, c, top) => { const s = (o.scores || {})[r.id] || {}; if (s.value == null) { c.append(el('span', 'gap', 'Not known')); return; } c.append(el('span', s.ok === false ? 'bad' : '', `${num(s.value)} ${r.unit}`)); if (s.ok === false) c.append(el('div', 'bad', 'Misses it')); if (top != null && s.value === top) c.append(el('div', 'plN', 'Best')); if (s.how) c.append(el('div', 'plN', s.how)); };
      for (const r of b.rows) row(r.name, `${SIGN[r.op]} ${num(r.value)} ${r.unit}`, (o, c) => score(r, o, c));
      for (const p of b.push) { const top = best(p.id, p.way); row(p.name, `the ${p.way} the better`, (o, c) => score(p, o, c, top)); }
      const list = (k) => (o, c) => { const u = el('ul'); for (const x of o[k]) u.append(el('li', '', x)); c.append(u); }; if (O.some((o) => o.good.length)) row('Good', '', list('good')); if (O.some((o) => o.bad.length)) row('Bad', '', list('bad'));
      if (O.some((o) => o.problems.length)) row('To fix', '', (o, c) => { for (const x of o.problems) c.append(el('div', 'plN', x)); });
      if (!shut) row('', '', (o, c) => { const d = el('div', 'plBtns'); if (o.state !== 'picked') d.append(btn('Pick', () => { asking = { op: 'picked', id: o.id }; draw(); }, 'bt pri')); if (o.state === 'open') d.append(btn('Drop', () => { asking = { op: 'dropped', id: o.id }; draw(); })); if (o.state === 'dropped') d.append(btn('Bring back', () => decide(o, 'open'))); if (o.state === 'dropped' && o.because) c.append(el('div', 'plN', o.because)); c.append(d); });
      t.append(th, tb); box.append(t); w.append(box);
      if (asking) {
        const { op, id } = asking; const o = O.find((x) => x.id === id);
        if (o) { const f = el('form', 'plSay'); const i = el('input'); i.placeholder = op === 'picked' ? `Why ${o.title}? (optional)` : `Why drop ${o.title}? (optional)`; i.setAttribute('aria-label', i.placeholder); const y = btn(op === 'picked' ? `Pick ${o.title}` : `Drop ${o.title}`, null, 'bt pri'); y.type = 'submit'; f.append(i, y, btn('Cancel', () => { asking = null; draw(); })); f.onsubmit = (e) => { e.preventDefault(); if (op === 'picked' && sel !== o.id) { sel = o.id; open3d(o); } decide(o, op, i.value.trim()); }; w.append(f); requestAnimationFrame(() => { i.focus(); f.scrollIntoView({ block: 'center' }); }); }
      }
      return w;
    }
    function draw() {
      if (!kind) return;
      const split = kind === 'blockouts' && !!block && block.options.some((o) => o.model_id); const was = bridge.shell.classList.contains('planSplit');
      pane.classList.toggle('split', split); bridge.shell.classList.toggle('planSplit', split); if (split !== was) requestAnimationFrame(() => on.fit());
      const at = pane.scrollTop; const side = pane.querySelector('.plC'); const x = side ? side.scrollLeft : 0; const openKeys = new Set([...pane.querySelectorAll('details[open]')].map((d) => d.dataset.k).filter(Boolean));
      pane.replaceChildren(kind === 'goals' ? drawGoals() : drawBlock()); pane.scrollTop = at; const s2 = pane.querySelector('.plC'); if (s2) s2.scrollLeft = x;
      for (const d of pane.querySelectorAll('details')) d.open = !!d.dataset.k && openKeys.has(d.dataset.k);
      if (kind === 'goals') requestAnimationFrame(fitWords);
    }
    async function load(first) {
      const k = kind; const pid = bridge.pid(); const gen = projectGen;
      if (!k || !pid) return;
      const d = await get(k === 'goals' ? '/goals' : '/blockouts');
      if (!d || k !== kind || pid !== bridge.pid() || gen !== projectGen) return;
      const old = k === 'goals' ? goals : block; if (JSON.stringify(d) === JSON.stringify(old) && !first) return;
      const a = document.activeElement; if (!first && a && pane.contains(a) && /INPUT|TEXTAREA|SELECT/.test(a.tagName)) return; // someone is typing
      if (k === 'goals') goals = d; else block = d; draw(); if (k === 'blockouts' && first) open3d(d.options.find((o) => o.id === sel));
      if (!first) on.changed();
    }
    if (!shut) setInterval(() => { if (kind && !document.hidden && !asking) load(false); }, 4000);
    return {
      show(k) { if (k === kind) return; kind = k; error = ''; asking = null; pane.hidden = !k; pane.scrollTop = 0; if (!k) { bridge.shell.classList.remove('planSplit'); return; } draw(); load(true); },
      reset() { projectGen++; goals = null; block = null; sel = ''; error = ''; asking = null; for (const x of Object.keys(drafts)) delete drafts[x]; if (kind) { draw(); load(true); } },
    };
  }
  window.__VERIMENT_PLAN__ = { init };
})();
