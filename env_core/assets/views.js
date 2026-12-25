/* Views a project adds (env_core/views.py): diagrams drawn from data, and pages an agent wrote. */
(() => {
  'use strict';
  const INK = { RED: '#d62f2f', ORG: '#ee7d18', YLW: '#e8c400', GRN: '#2f9e4f', BLU: '#2c6fd6', VIO: '#8447c9', BRN: '#855230', BLK: '#1b1b1b', WHT: '#fafafa', GRY: '#8f9499', PNK: '#ee8fb4', PE: '#7cb518' };
  const CSS = `
#mdView{position:absolute;left:0;top:0;right:0;bottom:0;background:var(--view);z-index:4;overflow:hidden;touch-action:none}#mdView[hidden]{display:none}#mdView iframe{width:100%;height:100%;border:0;display:block}
#mdView svg.vw{width:100%;height:100%;display:block;cursor:grab;user-select:none;-webkit-user-select:none}#mdView svg.vw.drag{cursor:grabbing}
.vwBar{position:absolute;top:12px;left:12px;z-index:2;display:flex;gap:2px;align-items:center;background:var(--glass);border:1px solid var(--line);border-radius:9px;padding:3px}.vwBar .fl{position:static;border:0;background:none;border-radius:6px;height:30px;padding:0 10px;color:var(--ink);font-size:13px}.vwBar .fl:hover{background:var(--raise)}
.vwN{cursor:pointer}.vwN rect{fill:var(--panel);stroke:var(--line);stroke-width:1.2}.vwN:hover rect,.vwN.on rect{stroke:var(--accent);stroke-width:2}.vwN.bad rect{stroke:var(--bad);stroke-width:2}.vwN .t{fill:var(--ink);font-size:16px;font-weight:600}.vwN .s{fill:var(--ink2);font-size:14px}.vwN .g{stroke:var(--ink2);fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}.vwN .v{fill:var(--ink);font-size:15px;font-weight:600}.vwN .v.bad{fill:var(--bad)}.vwN .v.warn{fill:var(--warn)}
.vwL{cursor:pointer}.vwL .hit{stroke:transparent;stroke-width:16;fill:none}.vwL .edge{stroke:light-dark(rgba(0,0,0,.28),rgba(255,255,255,.62));fill:none}.vwL .ln{fill:none}.vwL text{font-size:14px;fill:var(--ink2);paint-order:stroke;stroke:var(--view);stroke-width:4px;stroke-linejoin:round}.vwL:hover text,.vwL.on text{fill:var(--ink);font-weight:600}.vwL .nm{opacity:0}.vwL:hover .nm,.vwL.on .nm,.vwL:focus-visible .nm{opacity:1}.vwL .bad{fill:var(--bad)}.vwL .warn{fill:var(--warn)}.vwL .glow{stroke:var(--accent);opacity:0;fill:none}.vwL:hover .glow{opacity:.25}.vwL.on .glow{opacity:.5}
.vwL,.vwN{transition:opacity .15s}svg.vw.pick .vwL:not(.on){opacity:.12}svg.vw.pick .vwN:not(.on){opacity:.35}.vwL:focus-visible,.vwN:focus-visible{outline:none}.vwL:focus-visible .glow{opacity:.5}.vwN:focus-visible rect{stroke:var(--accent);stroke-width:3}
.modes.hasView:not(.swap) #mdTree{display:none}
.modes.hasView:not(.swap) #pane3d{top:auto;right:auto;left:12px;bottom:12px;width:min(300px,34%);height:min(230px,36%);z-index:6;border:1px solid var(--line);border-radius:10px;overflow:hidden;box-shadow:0 6px 24px rgba(0,0,0,.22)}
.modes.hasView:not(.swap) #pane3d .ftr>*:not(#vwSwap){display:none!important}.modes.hasView:not(.swap) #pane3d .ftr{top:6px;right:6px}.modes.hasView:not(.swap) #pane3d #scB{display:none}
.modes.hasView.swap #mdView{display:none}.modes.no3d #pane3d{display:none}#pane3d .ftr #vwSwap.fl{display:none}.modes.hasView #pane3d .ftr #vwSwap.fl{display:inline-flex}
@media(max-width:860px){.modes.hasView:not(.swap) #pane3d{left:auto;right:8px;top:58px;bottom:auto;width:118px;height:104px}.modes.hasView:not(.swap) #pane3d .ftr{display:none}}
@media(prefers-reduced-motion:reduce){.vwL,.vwN{transition:none}}
`;
  /** Small symbols, 24 by 24. Fluid ones follow the usual P&ID shapes. */
  const GLYPH = {
    board: 'M4 5h16v14H4zM8 9h5v5H8zM16 9h1M16 12h1M16 15h1', supply: 'M4 6h16v12H4zM8 10h3M8 14h3M9.5 8.5v3M14 10h3', motor: 'M12 4a8 8 0 1 0 .01 0M9 15V9l3 4 3-4v6', sensor: 'M12 4a8 8 0 1 0 .01 0M12 12l4-4M12 12h.01',
    switch: 'M3 15h5l8-7M16 15h5M8 15h.01M16 15h.01', heater: 'M4 18h16M7 14c-2-3 2-4 0-8M12 14c-2-3 2-4 0-8M17 14c-2-3 2-4 0-8', fan: 'M12 12c-5-1-5-7 0-8 2 3 1 6 0 8c5-1 8 4 5 8-3-1-5-4-5-8c-3 4-9 2-9-2 3-2 6-1 9 2', camera: 'M4 7h12v10H4zM16 11l5-3v8l-5-3',
    tank: 'M7 7c0-4 10-4 10 0v10c0 4-10 4-10 0zM7 12h10', valve: 'M4 7v10l16-10v10z', regulator: 'M4 11v9l16-9v9zM12 15V9M7 9c0-6 10-6 10 0z', relief: 'M12 13l-5 8h10zM12 13l8-5v10zM12 13V4M9 6l6-1M9 9l6-1', check: 'M4 7v10l16-10v10M4 7l16 10', filter: 'M12 3l9 9-9 9-9-9zM12 3v18', pump: 'M12 4a8 8 0 1 0 .01 0M8 7l12 5-12 5', nozzle: 'M4 7h6l3 3 7-5v14l-7-5-3 3H4z', connector: 'M4 8h9v8H4zM13 10h7M13 14h7',
  };
  const NS = 'http://www.w3.org/2000/svg';
  const s = (tag, attrs, ...kids) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); n.append(...kids); return n; };
  const W = 196; const GAP = 72; const PORT = 22; const HEAD = 46;
  const cut = (t, n) => (t.length > n ? `${t.slice(0, n - 1).trimEnd()}…` : t);

  /** Columns, order and port positions. Long links pass through free slots, so they go round boxes and not under them. */
  function layout(view) {
    const N = new Map(view.nodes.map((n) => [n.id, { ...n, ins: [], outs: [] }]));
    // Where the author gave no column, a box goes one to the right of whatever feeds it
    const col = new Map(view.nodes.map((n) => [n.id, n.col || 1]));
    for (let i = 0; i < view.nodes.length; i++) {
      let moved = false;
      for (const l of view.links) if (l.from !== l.to && !N.get(l.to).col && col.get(l.to) <= col.get(l.from) && col.get(l.from) < 12) { col.set(l.to, col.get(l.from) + 1); moved = true; }
      if (!moved) break;
    }
    const used = [...new Set(col.values())].sort((a, b) => a - b);
    const cols = used.map(() => []);
    for (const n of N.values()) { n.c = used.indexOf(col.get(n.id)); cols[n.c].push(n); }
    const links = view.links.map((l) => {
      let a = N.get(l.from); let b = N.get(l.to); const back = a.c > b.c; if (back) [a, b] = [b, a];
      const path = [a];
      for (let c = a.c + 1; c < b.c; c++) { const d = { dummy: true, c, ins: [], outs: [] }; cols[c].push(d); path.push(d); }
      path.push(b);
      return { ...l, path, back, loop: a.c === b.c };
    });
    for (const l of links) {
      if (l.loop) { l.path[0].outs.push([l, 0]); l.path[1].outs.push([l, 1]); } else for (let i = 0; i < l.path.length - 1; i++) { l.path[i].outs.push([l, i]); l.path[i + 1].ins.push([l, i + 1]); }
    }
    const tall = (n) => (n.dummy ? 26 : HEAD + (n.note ? 17 : 0) + Math.max(1, n.ins.length, n.outs.length) * PORT + 8);
    for (const c of cols) c.forEach((n, i) => { n.h = tall(n); n.o = i; });
    const near = (n, side) => { const v = side.map(([l, i]) => { const o = l.loop ? l.path[1 - i] : l.path[i + (side === n.ins ? -1 : 1)]; return o.y + o.h / 2; }); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
    const stack = () => { for (const c of cols) { let y = 0; for (const n of c) { n.y = y; y += n.h + (n.dummy ? 8 : 26); } const off = -y / 2; for (const n of c) n.y += off; } };
    stack();
    const cross = () => { let t = 0; for (const c of cols) for (let i = 0; i < c.length; i++) for (let j = i + 1; j < c.length; j++) for (const [l, a] of c[i].outs) for (const [m, b] of c[j].outs) if (!l.loop && !m.loop && l.path[a + 1].y > m.path[b + 1].y) t++; return t; };
    let best = [Infinity, null];
    for (let k = 0; k < 14; k++) {
      const order = k % 2 ? [...cols].reverse() : cols;
      for (const c of order) { const key = new Map(c.map((n) => { const v = near(n, k % 2 ? n.outs : n.ins); return [n, v == null ? n.y + n.h / 2 : v]; })); c.sort((a, b) => key.get(a) - key.get(b)); stack(); }
      const x = cross(); if (x < best[0]) best = [x, cols.map((c) => [...c])];
    }
    if (best[1]) best[1].forEach((c, i) => { cols[i].splice(0, cols[i].length, ...c); });
    stack();
    // Slide each box towards what it connects to, keeping the order
    for (let k = 0; k < 8; k++) for (const c of k % 2 ? [...cols].reverse() : cols) {
      const want = c.map((n) => { const v = [near(n, n.ins), near(n, n.outs)].filter((x) => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length - n.h / 2 : n.y; });
      let floor = -Infinity;
      c.forEach((n, i) => { n.y = Math.max(want[i], floor); floor = n.y + n.h + (n.dummy ? 8 : 26); });
      let roof = Infinity; const shift = c.reduce((t, n, i) => t + n.y - want[i], 0) / (c.length || 1);
      for (let i = c.length - 1; i >= 0; i--) { c[i].y = Math.min(c[i].y - shift, roof - c[i].h - (c[i].dummy ? 8 : 26)); roof = c[i].y; }
    }
    cols.forEach((c, i) => { for (const n of c) n.x = i * (W + GAP); });
    const port = new Map();
    for (const c of cols) for (const n of c) for (const side of ['ins', 'outs']) {
      n[side].sort((p, q) => { const o = ([l, i]) => { const t = l.loop ? l.path[1 - i] : l.path[i + (side === 'ins' ? -1 : 1)]; return t.y + t.h / 2; }; return o(p) - o(q); });
      n[side].forEach(([l, i], k) => port.set(`${l.id}|${i}|${side}`, [n.x + (side === 'ins' ? 0 : W), n.dummy ? n.y + n.h / 2 : n.y + HEAD + (n.note ? 17 : 0) + k * PORT + PORT / 2]));
    }
    for (const l of links) {
      if (l.loop) { l.pts = [port.get(`${l.id}|0|outs`), port.get(`${l.id}|1|outs`)]; continue; }
      l.pts = [];
      l.path.forEach((n, i) => { if (i) l.pts.push(port.get(`${l.id}|${i}|ins`)); if (i < l.path.length - 1) l.pts.push(port.get(`${l.id}|${i}|outs`)); });
    }
    return { nodes: [...N.values()], links };
  }

  function curve(l) {
    if (l.loop) { const [[x, a], [, b]] = l.pts; return `M${x} ${a}C${x + 90} ${a} ${x + 90} ${b} ${x} ${b}`; }
    let d = `M${l.pts[0]}`;
    for (let i = 0; i < l.pts.length - 1; i += 2) { const [[x0, y0], [x1, y1]] = [l.pts[i], l.pts[i + 1]]; const m = (x0 + x1) / 2; d += `C${m} ${y0} ${m} ${y1} ${x1} ${y1}`; if (l.pts[i + 2]) d += `L${l.pts[i + 2]}`; }
    return d;
  }

  /** Draw a diagram into `host`. `onPick(kind, item)` gets what was clicked, or nulls for the background. */
  function diagram(host, view, onPick) {
    const g = layout(view);
    const vals = (view.values && view.values.items) || {};
    const root = s('g', {});
    const svg = s('svg', { class: 'vw', role: 'group', 'aria-label': view.title }, root);
    const under = s('g', {}); const over = s('g', {}); root.append(under, over);
    const L = new Map(); const N = new Map();
    const act = (n, label, run) => { n.setAttribute('tabindex', '0'); n.setAttribute('role', 'button'); n.setAttribute('aria-label', label); n.addEventListener('click', (e) => { e.stopPropagation(); if (!moved) run(); }); n.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(); } }); };
    let moved = false;
    for (const l of g.links) {
      const d = curve(l); const n = s('g', { class: 'vwL' });
      const colors = l.colors.length ? l.colors : ['GRY']; const w = colors.length > 1 ? 2.6 : 3.4; const all = colors.length * w;
      n.append(s('path', { class: 'hit', d }), s('path', { class: 'glow', d, 'stroke-width': all + 9 }), s('path', { class: 'edge', d, 'stroke-width': all + 1.8 }));
      colors.forEach((c, i) => n.append(s('path', { class: 'ln', d, stroke: INK[c], 'stroke-width': w, transform: `translate(0 ${(i - (colors.length - 1) / 2) * w})` })));
      const v = vals[l.id]; const [x, y] = l.back && !l.loop ? l.pts[l.pts.length - 1] : l.pts[0];
      const t = s('text', { x: x + (l.back && !l.loop ? -8 : 8), y: y - all / 2 - 4, 'text-anchor': l.back && !l.loop ? 'end' : 'start', class: 'nm' }, cut(l.label || l.id, 21) + (l.count ? ` ${l.count}` : ''));
      n.append(t);
      if (v && v.text) { const [vx, vy] = l.back && !l.loop ? l.pts[0] : l.pts[l.pts.length - 1]; n.append(s('text', { x: vx - 8, y: vy - all / 2 - 4, 'text-anchor': 'end', class: v.state === 'bad' || v.state === 'warn' ? v.state : '' }, cut(String(v.text), 12))); }
      act(n, `${l.label || l.id}, from ${view.nodes.find((q) => q.id === l.from).label} to ${view.nodes.find((q) => q.id === l.to).label}`, () => pick('link', l.id, true));
      under.append(n); L.set(l.id, [n, l]);
    }
    for (const b of g.nodes) {
      const v = vals[b.id];
      const n = s('g', { class: `vwN${v && v.state === 'bad' ? ' bad' : ''}`, transform: `translate(${b.x} ${b.y})` });
      n.append(s('rect', { width: W, height: b.h, rx: 9 }));
      if (GLYPH[b.symbol]) n.append(s('path', { class: 'g', d: GLYPH[b.symbol], transform: 'translate(12 11)' }));
      const tx = GLYPH[b.symbol] ? 44 : 14;
      n.append(s('title', {}, [b.label, b.note].filter(Boolean).join('. ')), s('text', { class: 't', x: tx, y: 28 }, cut(b.label, (GLYPH[b.symbol] ? 17 : 21) - (b.count ? b.count.length + 1 : 0)) + (b.count ? ` ${b.count}` : '')));
      if (b.note) n.append(s('text', { class: 's', x: 14, y: 50 }, cut(b.note, 25)));
      if (v && v.text) n.append(s('text', { class: `v ${v.state || ''}`, x: W / 2, y: b.h - 13, 'text-anchor': 'middle' }, cut(String(v.text), 24)));
      act(n, b.label, () => pick('node', b.id, true));
      over.append(n); N.set(b.id, [n, b]);
    }
    let on = '';
    function pick(kind, id, tell) {
      if (tell && on === `${kind}:${id}`) { kind = null; id = null; }
      on = kind ? `${kind}:${id}` : '';
      for (const [n] of [...L.values(), ...N.values()]) n.classList.remove('on');
      const hit = kind === 'link' ? L.get(id) : kind === 'node' ? N.get(id) : null;
      svg.classList.toggle('pick', !!hit);
      if (hit) {
        hit[0].classList.add('on');
        for (const [k, [n, l]] of L) if (kind === 'node' ? l.from === id || l.to === id : k === id) { n.classList.add('on'); N.get(l.from)[0].classList.add('on'); N.get(l.to)[0].classList.add('on'); }
      }
      if (tell) onPick(hit ? kind : null, hit ? id : null);
    }
    let k = 1; let px = 0; let py = 0;
    const put = () => root.setAttribute('transform', `translate(${px} ${py}) scale(${k})`);
    function fit() {
      const r = host.getBoundingClientRect(); if (!r.width || !g.nodes.length) return;
      const x1 = Math.max(...g.nodes.map((n) => n.x)) + W; const y0 = Math.min(...g.nodes.map((n) => n.y), ...g.links.flatMap((l) => l.pts.map((p) => p[1] - 20))); const y1 = Math.max(...g.nodes.map((n) => n.y + n.h));
      const card = document.querySelector('#mdSide'); const cr = card && r.width > 860 ? card.getBoundingClientRect() : null; const w = r.width - (cr && cr.width ? cr.width + 12 : 0); // leave room for the floating card
      k = Math.min(1.15, (w - 40) / x1, (r.height - 84) / (y1 - y0)); px = (w - x1 * k) / 2; py = 58 + (r.height - 76 - (y1 - y0) * k) / 2 - y0 * k; put();
    }
    function zoom(f, x, y) { const r = host.getBoundingClientRect(); const cx = x == null ? r.width / 2 : x - r.left; const cy = y == null ? r.height / 2 : y - r.top; const n = Math.min(3, Math.max(0.15, k * f)); px = cx - ((cx - px) * n) / k; py = cy - ((cy - py) * n) / k; k = n; put(); }
    svg.addEventListener('wheel', (e) => { e.preventDefault(); zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016)), e.clientX, e.clientY); }, { passive: false });
    const fingers = new Map(); let far = 0;
    svg.addEventListener('pointerdown', (e) => { fingers.set(e.pointerId, [e.clientX, e.clientY]); if (fingers.size === 1) { moved = false; far = 0; } });
    svg.addEventListener('pointermove', (e) => {
      const was = fingers.get(e.pointerId); if (!was) return;
      const now = [e.clientX, e.clientY]; far += Math.hypot(now[0] - was[0], now[1] - was[1]);
      if (far > 5 && !moved) { moved = true; svg.classList.add('drag'); try { svg.setPointerCapture(e.pointerId); } catch (_) { /* already gone */ } }
      if (fingers.size === 1) { if (moved) { px += now[0] - was[0]; py += now[1] - was[1]; put(); } } else {
        const o = [...fingers].find(([id]) => id !== e.pointerId)[1]; const a = Math.hypot(was[0] - o[0], was[1] - o[1]); const b = Math.hypot(now[0] - o[0], now[1] - o[1]); if (a > 0) zoom(b / a, (now[0] + o[0]) / 2, (now[1] + o[1]) / 2);
      }
      fingers.set(e.pointerId, now);
    });
    const up = (e) => { fingers.delete(e.pointerId); svg.classList.remove('drag'); };
    svg.addEventListener('pointerup', up); svg.addEventListener('pointercancel', up); svg.addEventListener('lostpointercapture', up);
    svg.addEventListener('click', () => { if (!moved && on) pick(null, null, true); });
    const bar = document.createElement('div'); bar.className = 'vwBar';
    for (const [t, label, run] of [['Fit', 'See the whole diagram', fit], ['−', 'Zoom out', () => zoom(0.8)], ['+', 'Zoom in', () => zoom(1.25)]]) { const b = document.createElement('button'); b.className = 'fl'; b.textContent = t; b.title = label; b.setAttribute('aria-label', label); b.onclick = run; bar.append(b); }
    host.replaceChildren(svg, bar);
    fit();
    /** Slide the diagram so what was picked isn't under the details card. */
    function reveal() {
      const card = document.querySelector('#mdSide'); const c = card && card.getBoundingClientRect(); const r = host.getBoundingClientRect();
      const l = [...svg.querySelectorAll('.on')].map((n) => n.getBoundingClientRect()); if (!c || !c.width || !l.length || r.width <= 860) return;
      const right = Math.max(...l.map((q) => q.right)); const left = Math.min(...l.map((q) => q.left)); const over = right - (c.left - 24);
      if (over > 0) { px -= Math.min(over, Math.max(0, left - r.left - 12)); put(); }
    }
    return { fit, reveal, pick: (kind, id) => pick(kind, id, false) };
  }

  window.__VERIMENT_VIEWS__ = { CSS, INK, diagram, layout, SYMBOLS: Object.keys(GLYPH) };
})();
