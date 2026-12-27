/** For env-snapshot --try: a copy where requirements, blockouts and folders can be changed. It all stays in this page and is gone on reload.
 *  A small stand-in for env_core/goals.py, blockouts.py and folders.py. Everything else in the copy stays read-only. */
(() => {
  let S = {}; const every = {}; const today = () => new Date().toISOString().slice(0, 10); const copy = (x) => JSON.parse(JSON.stringify(x));
  const SIGN = { '>=': 'at least', '<=': 'at most', '==': 'exactly' }; const plural = (n, a, b) => `${n} ${n === 1 ? a : b || `${a}s`}`;
  const bad = (t) => { throw new Error(t); }; const slug = (t, g) => String(t).toLowerCase().replace(/[^a-z0-9]+/g, g).replace(new RegExp(`^${g}|${g}$`, 'g'), '').slice(0, 40) || 'x';
  const meets = (op, v, x) => (op === '>=' ? v >= x : op === '<=' ? v <= x : Math.abs(v - x) < 1e-9); const show = (r) => (r.target ? r.target : `${SIGN[r.op]} ${r.value} ${r.unit}`.trim());
  const key = (r) => JSON.stringify([r.op, r.value, r.target]); 
  const keep = () => { S.was = Object.fromEntries(S.goals.rows.map((r) => [r.id, key(r)])); };
  function relock() { const L = S.goals.lock; if (!L.locked) return; const now = Object.fromEntries(S.goals.rows.map((r) => [r.id, key(r)])); L.changed = [...new Set([...Object.keys(S.was), ...Object.keys(now)])].filter((k) => S.was[k] !== now[k]); }
  function goals(b) {
    const g = S.goals; const r = [...g.rows, ...g.rules].find((x) => x.id === b.id);
    if (b.op === 'about') g.about = b.text;
    else if (b.op === 'add') { let id = slug(b.name, '_'); while (g.rows.some((x) => x.id === id)) id += '_2'; g.rows.push({ id, name: b.name, op: b.sign || '>=', value: b.target ? null : b.value, unit: b.unit || '', why: '', target: b.target || '', check: '', group: 'mission', open: false, agreed: true, built_in: false }); } else if (b.op === 'set') { if (!r) bad('It’s gone'); if (b.target) Object.assign(r, { target: b.target, value: null }); else r.value = b.value; r.agreed = true; r.open = false; } else if (b.op === 'agree') r.agreed = true;
    else if (b.op === 'remove') { g.rows = g.rows.filter((x) => x !== r); g.rules = g.rules.filter((x) => x !== r); } else if (b.op === 'answer') g.questions.find((q) => q.id === b.id).answer = b.text;
    else if (b.op === 'lock') { g.lock = { locked: true, changed: [], on: today() }; keep(); } else if (b.op === 'decide') {
      const c = g.changes.find((x) => x.id === b.id); const clean = g.lock.locked && !g.lock.changed.length; const q = [...g.rows, ...g.rules].find((x) => x.id === c.requirement);
      if (b.yes && q) { if (typeof c.to === 'number') q.value = c.to; else q.target = c.to; if (clean) keep(); } Object.assign(c, { state: b.yes ? 'changed' : 'kept', said: b.text || '', on: today() });
    }
    relock(); score(); return copy(g);
  }
  function score() { const b = S.blockouts; b.rows = S.goals.rows.filter((r) => r.value != null); for (const o of b.options) for (const r of b.rows) { const s = o.scores[r.id] || (o.scores[r.id] = { value: null, how: '', ok: null }); s.ok = s.value == null ? null : meets(r.op, s.value, r.value); } }
  function blockouts(b) {
    const all = S.blockouts.options; const o = all.find((x) => x.id === b.id); if (!o) bad('It’s gone'); if (b.op === 'picked') for (const x of all) if (x.state === 'picked') x.state = 'open';
    o.state = b.op; o.because = b.because || ''; const at = ['picked', 'open', 'dropped']; all.sort((x, y) => at.indexOf(x.state) - at.indexOf(y.state)); return {};
  }
  function folders(b) {
    const F = S.folders.folders; const i = F.findIndex((f) => f.id === b.id); const f = F[i]; const base = ['requirements', 'blockout', 'design', 'analysis', 'build'];
    if (b.op === 'new') { if (!String(b.name || '').trim()) bad('Give it a name'); let id = slug(b.name, '-'); while (F.some((x) => x.id === id)) id += '-2'; F.push({ id, name: b.name.trim().slice(0, 32), color: b.color || 'rose', symbol: 'folder', for: b.text || '', files: [], tabs: [], own: true, steps: [], done: false }); } else if (b.op === 'rename') { if (!b.name.trim()) bad('Give it a name'); f.name = b.name.trim().slice(0, 32); } else if (b.op === 'about') f.for = b.text; else if (b.op === 'color') f.color = b.color; else if (b.op === 'symbol') f.symbol = b.symbol;
    else if (b.op === 'move') { for (const x of F) x.tabs = x.tabs.filter((t) => t !== b.tab); f.tabs.splice(b.at == null ? f.tabs.length : b.at, 0, b.tab); } else if (b.op === 'shift') { const j = i + (b.way === 'left' ? -1 : 1); if (F[j]) [F[i], F[j]] = [F[j], F[i]]; } else if (b.op === 'remove') { if (base.includes(b.id)) bad('Every project has this folder'); if (f.tabs.length) bad('Move its tabs to another folder first'); F.splice(i, 1); }
    return look();
  }
  /** What is left and whose turn it is, as in folders.py. */
  function look() {
    const d = S.folders; const g = S.goals; const b = S.blockouts; const by = Object.fromEntries(d.folders.map((f) => [f.id, f])); const put = (id, i, ok, left) => { const s = by[id].steps[i]; s.ok = !!ok; s.left = ok ? '' : left; };
    const guess = g.rows.filter((r) => !r.agreed && !r.open).length; const open = g.rows.filter((r) => r.open).length; const wait = g.questions.filter((q) => !q.answer).length; const live = b.options.filter((o) => o.state !== 'dropped'); const gaps = live.reduce((n, o) => n + b.rows.filter((r) => o.scores[r.id].value == null).length, 0); const picked = live.some((o) => o.state === 'picked');
    put('requirements', 0, g.about, 'Say in a sentence what it does'); put('requirements', 1, g.rows.length, 'Add the first few'); put('requirements', 2, g.rows.length && !guess && !open, [guess && `${guess} still a guess`, open && `${open} not decided`].filter(Boolean).join('; ') || 'Nothing to agree to yet'); put('requirements', 3, !wait, `${plural(wait, 'question')} waiting for the person`); put('requirements', 4, g.lock.locked && !g.lock.changed.length, 'Lock them in the Requirements tab');
    put('blockout', 0, b.options.length >= 2, 'Make at least two that work differently'); put('blockout', 1, live.length && b.rows.length && !gaps, gaps ? `${plural(gaps, 'number')} missing` : 'Needs options and requirements'); put('blockout', 2, picked, 'Pick one in the Blockout tab');
    for (const f of d.folders) f.done = f.steps.length > 0 && f.steps.every((s) => s.ok);
    const order = d.folders.filter((f) => f.steps.length); let n = 0; order.forEach((f, i) => { if (f.steps.some((s) => s.ok)) n = i; }); if (order[n].done && order[n + 1]) n += 1; d.at = order[n].id;
    const ok = (id) => by[id].steps.map((s) => s.ok); const late = ['design', 'analysis', 'build'].includes(d.at); const turn = (who, text, go) => { d.next = { who, text, go, ask: text }; return copy(d); }; const ask = g.changes.filter((c) => c.state === 'waiting').length;
    if (ask) return turn('you', ask === 1 ? 'Your AI wants to change a requirement' : `Your AI wants to change ${ask} requirements`, 'goals'); if (wait) return turn('you', `Answer ${plural(wait, 'question')} from your AI`, 'goals'); if (!g.about && !late) return turn('you', 'Say what you’re making', 'goals'); if (!g.rows.length) return turn('ai', 'Talk the idea through and agree on what it has to do', 'goals');
    if (!ok('requirements').every(Boolean)) return turn('you', guess + open ? `Check ${plural(guess + open, 'requirement')} your AI suggested` : 'Lock the requirements when they’re right', 'goals');
    if (!late || b.options.length) { const s = ok('blockout'); if (!s[0] || !s[1]) return turn('ai', 'Rough out two to four options', 'blockouts'); if (!s[2]) return turn('you', 'Pick a blockout', 'blockouts'); }
    if (!ok('design')[0]) return turn('ai', 'Build the picked option in CAD', 'design'); if (!ok('analysis').every(Boolean) || !ok('design')[1]) return turn('ai', 'Improve the design until every requirement is met', 'checks'); if (!ok('build').every(Boolean)) return turn('ai', 'Write the assembly steps and shop files', 'build'); return turn('done', 'Finished. Every requirement is met', 'checks');
  }
  /** Answers a question or a change, or returns undefined to let the copy answer. `read` gives the saved file. */
  window.__VERIMENT_TRY__ = async (u, body, read) => {
    const what = u.split('?')[0].split('/').pop(); if (!['goals', 'blockouts', 'folders', 'bugs', 'comments'].includes(what)) return undefined;
    if (what === 'comments') return body && !body.picture && !Object.keys(body.anchor || {}).length ? { comment: { number: 1 } } : undefined;
    if (what === 'bugs') return body ? { number: 1, comment: 1, url: `https://github.com/GoldenSpamfish/VeriMent/issues/new?${new URLSearchParams({ template: 'problem.yml', title: body.what.slice(0, 80), what: body.what, right: body.should || '', details: `Tab: ${body.tab}` })}` } : undefined;
    const pid = u.split('/')[3]; S = every[pid] || (every[pid] = {}); if (!S.goals) { for (const k of ['goals', 'blockouts', 'folders']) { const d = await read(k); every[pid][k] = d; } S = every[pid]; keep(); }
    if (!body) return what === 'folders' ? look() : copy(S[what]);
    try { return { goals, blockouts, folders }[what](body); } catch (e) { return { error: e.message, status: 400 }; }
  };
})();
