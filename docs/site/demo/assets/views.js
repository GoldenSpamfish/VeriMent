/* Views a project adds (env_core/views.py): diagrams drawn from data, and pages an agent wrote. */
(() => {
  'use strict';
  const INK = { RED: '#d62f2f', ORG: '#ee7d18', YLW: '#e8c400', GRN: '#2f9e4f', BLU: '#2c6fd6', VIO: '#8447c9', BRN: '#855230', BLK: '#1b1b1b', WHT: '#fafafa', GRY: '#8f9499', PNK: '#ee8fb4', PE: '#7cb518' };
  const CSS = `
#mdView{position:absolute;left:0;top:0;right:0;bottom:0;background:var(--view);z-index:4;overflow:hidden;touch-action:none}#mdView[hidden]{display:none}#mdView iframe{width:100%;height:100%;border:0;display:block;transition:width .16s ease,height .16s ease}
@media(min-width:861px){.modes.hasView.info:not(.page) #mdView iframe{width:calc(100% - 368px)}}
@media(max-width:860px){.modes.hasView.info:not(.page) #mdView iframe{height:60%}}
#mdView svg.vw{width:100%;height:100%;display:block;cursor:grab;user-select:none;-webkit-user-select:none}#mdView svg.vw.drag{cursor:grabbing}
.vwBar{position:absolute;top:12px;left:12px;z-index:2;display:flex;gap:2px;align-items:center;max-width:calc(100% - 24px);background:var(--glass);border:1px solid var(--line);border-radius:9px;padding:3px}.vwBar .fl{position:static;border:0;background:none;border-radius:6px;height:30px;padding:0 10px;color:var(--ink);font-size:13px;white-space:nowrap;flex-shrink:0}.vwBar .fl:hover{background:var(--raise)}
.vwN{cursor:pointer}.vwN rect{fill:var(--panel);stroke:var(--line);stroke-width:1.2}.vwN:hover rect,.vwN.on rect{stroke:var(--accent);stroke-width:2}.vwN.bad rect{stroke:var(--bad);stroke-width:2}.vwN .t{fill:var(--ink);font-size:16px;font-weight:600}.vwN .s{fill:var(--ink2);font-size:14px}.vwN .g{stroke:var(--ink2);fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}.vwN .v{fill:var(--ink);font-size:15px;font-weight:600}.vwN .v.bad{fill:var(--bad)}.vwN .v.warn{fill:var(--warn)}
.vwL{cursor:pointer}.vwL .hit{stroke:transparent;stroke-width:16;fill:none}.vwL .edge{stroke:light-dark(rgba(0,0,0,.28),rgba(255,255,255,.62));fill:none}.vwL .ln{fill:none}.vwL text{font-size:14px;fill:var(--ink2);paint-order:stroke;stroke:var(--view);stroke-width:4px;stroke-linejoin:round}.vwL:hover text,.vwL.on text{fill:var(--ink);font-weight:600}.vwL .nm{opacity:0}.vwL:hover .nm,.vwL.on .nm,.vwL:focus-visible .nm{opacity:1}.vwL .bad{fill:var(--bad)}.vwL .warn{fill:var(--warn)}.vwL .glow{stroke:var(--accent);opacity:0;fill:none}.vwL:hover .glow{opacity:.25}.vwL.on .glow{opacity:.5}
.vwL,.vwN{transition:opacity .15s}svg.vw.pick .vwL:not(.on){opacity:.12}svg.vw.pick .vwN:not(.on){opacity:.35}.vwL:focus-visible,.vwN:focus-visible{outline:none}.vwL:focus-visible .glow{opacity:.5}.vwN:focus-visible rect{stroke:var(--accent);stroke-width:3}
.vwBar select{height:30px;line-height:30px;max-width:190px;min-width:0;flex:0 1 auto;border:0;border-radius:6px;background:none;color:var(--ink);font-size:13px;padding:0 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.vwBar select:hover{background:var(--raise)}@media (max-width:640px){.vwBar{top:10px;left:8px;max-width:calc(100% - 86px);gap:1px;padding:2px;flex-wrap:wrap}.vwBar .fl{height:28px;padding:0 6px;font-size:12px}.vwBar select{height:28px;line-height:28px;max-width:108px;font-size:12px;padding:0 4px}}.vwBar .fl.on{background:var(--pick)}
svg.hn text{font-size:calc(var(--fs,14)*1px);paint-order:stroke;stroke:var(--view);stroke-width:calc(var(--fs,14)*.28px);stroke-linejoin:round}svg.hn .vwN .t{font-size:calc(var(--fs,14)*1px);font-weight:600}svg.hn .vwN .s{font-size:calc(var(--fs,14)*.92px);fill:var(--ink3)}svg.hn.far .vwN .s,svg.hn .vwN .s[hidden]{display:none}
.wmap{width:100%;height:auto;display:block;margin:10px 0 4px}.wmap text,.pface text{font:11.5px system-ui,sans-serif;fill:var(--ink)}.wmap .h{font-weight:650}.wmap .q{fill:var(--ink3);font-size:10.5px}.wmap .m{fill:var(--bad)}.wmap .c,.pface .c{fill:var(--raise);stroke:var(--line)}.wmap .p{stroke:var(--ink3);stroke-width:.7}.wmap .p.e,.pface .v.e{fill:none;stroke:var(--ink3);stroke-dasharray:2 2}.wmap .n,.pface .n{font-size:10px;font-weight:650}.wmap .w{fill:none;stroke-width:3}.wmap .o{fill:none;stroke:var(--ink3);stroke-width:4.4}.pface .v{stroke:var(--ink3);stroke-width:.7}.pface .k{fill:var(--ink)}
svg.hn .plate{fill:light-dark(#fff,#a3aab4);stroke:light-dark(#d5d9df,#c5cad2);stroke-width:.8}svg.hn .cn .fit{transform:scale(min(1,calc(15 / (var(--s) * var(--k,1)))))}svg.hn .cn.port .fit{transform:scale(min(1,calc(17 / (var(--s) * var(--k,1)))))}svg.hn .cn{display:none;pointer-events:none}svg.hn .cn.see{display:inline}svg.hn .cn text{paint-order:normal;stroke:none;font-size:inherit;fill:var(--ink)}svg.hn .cn rect{fill:var(--panel);stroke:var(--line);stroke-width:.4;opacity:.95}svg.hn .cn.port text{font-weight:700}svg.hn .cn.port rect{fill:var(--ink);stroke:none}svg.hn .cn.port text{fill:var(--view)}svg.hn.pick .cn:not(.on){display:none}svg.hn image{filter:saturate(.5) brightness(var(--dim,1));transition:filter .15s}svg.hn .vwN:hover image{filter:saturate(.75) brightness(var(--dim,1))}svg.hn .aim{fill:transparent;stroke:transparent}svg.hn .vwN .body{fill:var(--panel);stroke:var(--ink3);stroke-width:1.2}svg.hn .plug{fill:var(--raise);stroke:var(--ink3);stroke-width:.8}
svg.hn.simple .vwN text{stroke:var(--panel)}svg.hn .pin{stroke:var(--view);stroke-width:.8;pointer-events:none}svg.hn .dot{stroke:var(--panel);stroke-width:1.4}svg.hn .boot{fill:#1d1f22;stroke:light-dark(rgba(0,0,0,.4),rgba(255,255,255,.6));stroke-width:.8}
svg.hn .ln,svg.hn .edge,svg.hn .glow{stroke-linejoin:round;fill:none}svg.hn .to{font-weight:600;fill:var(--ink);font-size:calc(var(--fs,14)*.95px)}svg.hn .nm{font-weight:600;opacity:0;pointer-events:none}svg.hn .nm rect.pill{fill:var(--panel);fill-opacity:.94;stroke:var(--line);stroke-width:.9}svg.hn .vwL:hover .nm rect.pill,svg.hn .vwL.on .nm rect.pill{stroke:var(--accent);fill-opacity:.99}svg.hn .nm text{fill:var(--ink);paint-order:normal;stroke:none;font-weight:600}svg.hn .vwN.words rect.pill{fill:var(--view);fill-opacity:.88;stroke:none}svg.hn .nm.room{opacity:.96}.vwN.words{pointer-events:none}svg.hn .vwL:hover .nm,svg.hn .vwL.on .nm{opacity:1}svg.hn.pick .pin{opacity:.25}svg.hn.pick .vwL:not(.on) .nm.room{opacity:0}
svg.hn .vwN .cardHead{fill:var(--raise);stroke:none}svg.hn .vwN .cardDiv{stroke:var(--line);stroke-width:.8}svg.hn .vwN .cardTitle{fill:var(--ink);font-weight:650;paint-order:normal;stroke:none}svg.hn .vwN .cardSub{fill:var(--ink2);font-weight:400;paint-order:normal;stroke:none}svg.hn .vwN .portBg{fill:var(--sunk);stroke:var(--line);stroke-width:.75}svg.hn .vwN .portName{fill:var(--ink);font-weight:650;paint-order:normal;stroke:none}svg.hn .vwN .portType{fill:var(--ink3);font-weight:500;paint-order:normal;stroke:none}svg.hn .vwN .pinNum{font-weight:700;paint-order:normal;stroke:none;text-anchor:middle}svg.hn .vwN .pinSig{fill:var(--ink2);font-weight:500;paint-order:normal;stroke:none}svg.hn.simple .vwN .blkTitle{fill:var(--ink);font-weight:650;paint-order:normal;stroke:none}svg.hn.simple .vwN .blkSub{fill:var(--ink2);font-weight:400;paint-order:normal;stroke:none}
.modes.page #mdView,.modes.page #mdInfoV,.modes.hasView.quiet:not(.swap) #pane3d{display:none!important}
.modes.hasView:not(.swap) #mdTree{display:none}
.modes.hasView:not(.swap) #pane3d{top:auto;right:auto;left:12px;bottom:12px;width:min(300px,34%);height:min(230px,36%);z-index:6;border:1px solid var(--line);border-radius:10px;overflow:hidden;box-shadow:0 6px 24px rgba(0,0,0,.22)}
.modes.hasView:not(.swap) #pane3d .ftr>*:not(#vwSwap){display:none!important}.modes.hasView:not(.swap) #pane3d .ftr{top:6px;right:6px}.modes.hasView:not(.swap) #pane3d #scB{display:none}
.modes.hasView.swap #mdView{display:none}.modes.no3d #pane3d{display:none}#pane3d .ftr #vwSwap.fl{display:none}.modes.hasView #pane3d .ftr #vwSwap.fl{display:inline-flex}
@media(max-width:860px){.modes.hasView:not(.swap) #pane3d{left:auto;right:8px;top:58px;bottom:auto;width:118px;height:104px}.modes.hasView:not(.swap) #pane3d .ftr{display:none}}
@media(prefers-reduced-motion:reduce){.vwL,.vwN,#mdView iframe{transition:none}}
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
    const rawNodes = Array.isArray(view && view.nodes) ? view.nodes : [];
    const N = new Map(rawNodes.map((n) => [n.id, { ...n, ins: [], outs: [] }]));
    const rawLinks = (Array.isArray(view && view.links) ? view.links : []).filter((l) => l && N.has(l.from) && N.has(l.to));
    // Where the author gave no column, a box goes one to the right of whatever feeds it
    const col = new Map(rawNodes.map((n) => [n.id, n.col || 1]));
    for (let i = 0; i < rawNodes.length; i++) {
      let moved = false;
      for (const l of rawLinks) {
        const toNode = N.get(l.to);
        if (l.from !== l.to && toNode && !toNode.col && col.get(l.to) <= col.get(l.from) && col.get(l.from) < 12) { col.set(l.to, col.get(l.from) + 1); moved = true; }
      }
      if (!moved) break;
    }
    const used = [...new Set(col.values())].sort((a, b) => a - b);
    const cols = used.map(() => []);
    for (const n of N.values()) { n.c = used.indexOf(col.get(n.id)); cols[n.c].push(n); }
    const links = rawLinks.map((l) => {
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

  /** Drag to move, wheel or pinch to zoom, for anything drawn in `root`. `bounds()` gives [x0, y0, x1, y1]. */
  function panzoom(host, svg, root, bounds, most, closest, onZoom) {
    let k = 1; let px = 0; let py = 0; let moved = false;
    let lastW = 0; let lastH = 0; let onResize = null;
    const put = () => { root.setAttribute('transform', `translate(${px} ${py}) scale(${k})`); if (onZoom) onZoom(k); };
    function fit() {
      const r = host.getBoundingClientRect(); if (!r.width || !r.height) return;
      lastW = r.width; lastH = r.height;
      const [x0, y0, x1, y1] = bounds(); if (!Number.isFinite(x0 + y0 + x1 + y1)) return;
      const card = document.querySelector('#mdSide'); const cr = card && r.width > 860 ? card.getBoundingClientRect() : null; const w = r.width - (cr && cr.width ? cr.width + 12 : 0); // leave room for the floating card
      if (w <= 40 || r.height <= 84) return;
      const spanX = Math.max(1, x1 - x0); const spanY = Math.max(1, y1 - y0);
      const padX = r.width <= 480 ? 16 : 40;
      k = Math.max(0.05, Math.min(most, (w - padX) / spanX, (r.height - 84) / spanY));
      px = (w - spanX * k) / 2 - x0 * k; py = 58 + (r.height - 76 - spanY * k) / 2 - y0 * k; put();
    }
    if (host._vwRO) { host._vwRO.disconnect(); host._vwRO = null; }
    if (host._vwResize) { removeEventListener('resize', host._vwResize); host._vwResize = null; }
    const maybeRefit = () => {
      if (!svg.isConnected || host.hidden) return;
      const r = host.getBoundingClientRect();
      if (!r.width || !r.height) return;
      if (Math.abs(r.width - lastW) <= 2 && Math.abs(r.height - lastH) <= 2) return;
      lastW = r.width; lastH = r.height;
      (onResize || fit)();
    };
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(maybeRefit);
      ro.observe(host);
      host._vwRO = ro;
    }
    host._vwResize = maybeRefit;
    addEventListener('resize', host._vwResize);
    function zoom(f, x, y) { const r = host.getBoundingClientRect(); const cx = x == null ? r.width / 2 : x - r.left; const cy = y == null ? r.height / 2 : y - r.top; const n = Math.min(closest || 5, Math.max(0.1, k * f)); px = cx - ((cx - px) * n) / k; py = cy - ((cy - py) * n) / k; k = n; put(); }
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
    /** Slide the picture so what was picked isn't under the details card. */
    function reveal() {
      const card = document.querySelector('#mdSide'); const c = card && card.getBoundingClientRect(); const r = host.getBoundingClientRect();
      const now = () => [...svg.querySelectorAll('.vwL.on,.vwN.on')].map((n) => n.getBoundingClientRect()).filter((q) => q.width); if (!c || !c.width || r.width <= 860) return;
      let l = now(); if (!l.length) return; const room = c.left - r.left - 36; const span = () => [Math.min(...l.map((q) => q.left)), Math.max(...l.map((q) => q.right))];
      let [left, right] = span(); if (right <= c.left - 24 && left >= r.left) return; if (right - left > room) { zoom(room / (right - left)); l = now(); [left, right] = span(); }
      px -= right > c.left - 24 ? Math.min(right - (c.left - 24), Math.max(0, left - r.left - 12)) : left - r.left - 12; put();
    }
    if (host._vwKey) removeEventListener('keydown', host._vwKey);
    host._vwKey = (e) => {
      if (!svg.isConnected || host.hidden || e.ctrlKey || e.metaKey || e.altKey) return;
      if (/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) return;
      if (e.key === '+' || e.key === '=') { e.preventDefault(); zoom(1.25); }
      else if (e.key === '-' || e.key === '_') { e.preventDefault(); zoom(0.8); }
      else if (e.key === '0') { e.preventDefault(); fit(); }
    };
    addEventListener('keydown', host._vwKey);
    const button = (text, label, run) => { const b = document.createElement('button'); b.className = 'fl'; b.textContent = text; b.title = label; b.setAttribute('aria-label', label); if (text === '−' || text === '+') b.setAttribute('data-zoom', ''); b.onclick = run; return b; };
    return { fit, zoom, reveal, button, setOnResize: (fn) => { onResize = fn; }, moved: () => moved, buttons: () => [button('Fit', 'See the whole drawing', fit), button('−', 'Zoom out', () => zoom(0.8)), button('+', 'Zoom in', () => zoom(1.25))] };
  }

  const DIR = { L: [-1, 0], R: [1, 0], U: [0, -1], D: [0, 1] };
  const OPP = { L: 'R', R: 'L', U: 'D', D: 'U' };
  const BODY_HEX = { yellow: '#e2b71f', orange: '#ea6a1f', red: '#c93b3b', blue: '#3b74c9', green: '#4c8f63', white: '#e8e5dc', black: '#2f343c', gray: '#8a929d', metal: '#b4bcc6', brass: '#d2a84e', clear: '#9aa4b0' };
  const connColor = (type) => { const art = window.__VERIMENT_ART__; const fam = art && art.family ? art.family(type) : null; return (fam && BODY_HEX[fam.body]) || '#8a929d'; };
  const lightPin = (c) => /^(WHT|YLW|PE)$/.test(c || '');
  /** Straight runs with rounded corners. */
  function bends(pts, rad) {
    let d = `M${pts[0]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [a, b, c] = [pts[i - 1], pts[i], pts[i + 1]]; const p = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; const q = Math.hypot(c[0] - b[0], c[1] - b[1]) || 1; const r = Math.min(rad, p / 2, q / 2);
      d += `L${b[0] + ((a[0] - b[0]) * r) / p} ${b[1] + ((a[1] - b[1]) * r) / p}Q${b} ${b[0] + ((c[0] - b[0]) * r) / q} ${b[1] + ((c[1] - b[1]) * r) / q}`;
    }
    return `${d}L${pts[pts.length - 1]}`;
  }
  /** How each kind of bundle is drawn: jacket color, width, then what makes it recognizable. */
  const JACKET = {
    braid: ['Braided sleeve', '#3b3e44', 8, [['#8b9098', 5, '2 2.6']]], twisted: ['Twisted wires', '#33475f', 7, [['#93aac4', 2.6, '7 5']]], shielded: ['Factory cable', '#6f6c67', 6, [['#a9a59f', 1.4, '']]],
    mains: ['Mains wiring', '#26342c', 8, [['#dfe5e1', 8, '2 30']]], heatshrink: ['Heat-shrink trunk', '#241f1d', 10, [['#6b5f59', 2, '']]], flex: ['Flexible jacket', '#54402f', 8, [['#a97f5b', 2, '']]],
    hose: ['Air hose', '#5f9fc4', 13, [['#c4e2f2', 6, '']]], ribbon: ['Flat ribbon', '', 0, []], plain: ['Loose wires', '#5b6068', 6, []],
  };
  const lead = (h) => (h.type === 'hose' ? '#5f9fc4' : h.type === 'mains' ? '#7c828b' : INK[(h.type === 'ribbon' ? [] : h.colors).find((c) => !/^(BLK|WHT|GRY)$/.test(c))] || INK.GRY);

  /**
   * A wiring drawing. `simple` shows boards as plain outlines and each harness as one line.
   * Detailed shows the board pictures, every wire to its pin, and what each bundle is made of. Both share one layout.
   */
  function harness(host, view, opts, onPick) {
    const sheet = (view.sheets || [])[opts.sheet] || (view.sheets || [])[0];
    if (!sheet) return { fit: () => {}, reveal: () => {}, has: () => false, pick: () => {} };
    const defs = s('defs', {}); const root = s('g', {}); const svg = s('svg', { class: `vw hn ${opts.simple ? 'simple' : 'full'}`, role: 'group', 'aria-label': `${view.title}, ${sheet.title}` }, defs, root);
    /** Loose ends can be drawn a little shorter or longer, so their label has room. `opts.ends` says by how much. */
    const ends = opts.ends || new Map(); const endKey = (r, side, p) => `${r.harness}|${side}|${p}`;
    const pulled = (path, moves) => { const out = path.slice(); for (const [side, by] of moves) { if (!by) continue; const i = side ? out.length - 1 : 0; const q = out[side ? i - 1 : 1]; const v = DIR[heading(q, out[i])]; out[i] = [out[i][0] + v[0] * by, out[i][1] + v[1] * by]; } return out; };
    const trunkOf = (r) => pulled(r.trunk, [[0, r.a ? 0 : ends.get(endKey(r, 0, r.trunk[0]))], [1, r.b ? 0 : ends.get(endKey(r, 1, r.trunk[r.trunk.length - 1]))]]);
    const pathOf = (w) => pulled(w.path, [0, 1].map((k) => [k, ends.get(endKey(w, k, w.path[k ? w.path.length - 1 : 0]))]));
    const low = s('g', {}); const mid = s('g', {}); const top = s('g', {}); const words = s('g', {}); root.append(low, mid, top);
    const B = new Map((sheet.boxes || []).map((b) => [b.id, b])); const H = new Map((view.links || []).map((h) => [h.id, h]));
    const L = new Map(); const N = new Map(); const joins = new Map(); // harness id -> boxes it lands on
    const where = (to) => {
      if (Array.isArray(to)) return to;
      if (typeof to !== 'string') return null;
      const [id, ...p] = to.split('.');
      const b = B.get(id);
      const im = b && view.images && view.images[b.image];
      const uv = im && im.pins && im.pins[p.join('.')];
      if (!b || !uv) return null;
      return [b.at[0] + uv[0] * b.at[2], b.at[1] + uv[1] * b.at[3]];
    };
    const lands = (id, p) => { if (!p) return; for (const b of sheet.boxes) if (p[0] >= b.at[0] - 3 && p[0] <= b.at[0] + b.at[2] + 3 && p[1] >= b.at[1] - 3 && p[1] <= b.at[1] + b.at[3] + 3) { if (!joins.has(id)) joins.set(id, new Set()); joins.get(id).add(b.id); } };
    const act = (n, label, run) => { n.setAttribute('tabindex', '0'); n.setAttribute('role', 'button'); n.setAttribute('aria-label', label); n.addEventListener('click', (e) => { e.stopPropagation(); if (!pz.moved()) run(); }); n.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(); } }); };
    const group = (id) => {
      if (L.has(id)) return L.get(id);
      const h = H.get(id) || { id, label: '', type: 'plain', colors: [] }; const n = s('g', { class: 'vwL' }); const o = { n, h, under: s('g', {}), over: s('g', {}), long: 0, at: null, segs: [] };
      n.append(o.under, o.over); act(n, `${id}${h.label ? `, ${h.label}` : ''}`, () => pick('link', id, true)); L.set(id, o); low.append(n); return o;
    };
    const line = (o, d, stroke, w, dash, cls) => o.push(s('path', { d, stroke, 'stroke-width': w, class: cls || 'ln', ...(dash ? { 'stroke-dasharray': dash } : {}) }));
    const run = (g, d, w) => { g.under.append(s('path', { class: 'hit', d }), s('path', { class: 'glow', d, 'stroke-width': w + 9 }), s('path', { class: 'edge', d, 'stroke-width': w + 1.8 })); };
    const label = (g, pts) => {
      for (let i = 1; i < pts.length; i++) {
        const dx = pts[i][0] - pts[i - 1][0]; const dy = pts[i][1] - pts[i - 1][1];
        const len = Math.hypot(dx, dy);
        if (len < 12) continue;
        const up = Math.abs(dx) < Math.abs(dy);
        const mx = (pts[i][0] + pts[i - 1][0]) / 2; const my = (pts[i][1] + pts[i - 1][1]) / 2;
        if (Math.abs(dx) < 1 || Math.abs(dy) < 1) g.segs.push({ len, x: mx, y: my, up });
        if (len > g.long) { g.long = len; g.at = [mx, my, up]; }
      }
    };
    /** Simple: one line per harness that leaves each connector square, and splits into its wires at the end. */
    /** Ends that leave this sheet: where, which way, and what is on the far side. */
    const portOf = (sh, p) => { let best = null; for (const b of sh.boxes) { const im = view.images[b.image]; if (p[0] < b.at[0] - 3 || p[0] > b.at[0] + b.at[2] + 3 || p[1] < b.at[1] - 3 || p[1] > b.at[1] + b.at[3] + 3) continue; let port = ''; let d = 30; for (const [k, uv] of Object.entries((im && im.pins) || {})) { const q = Math.hypot(b.at[0] + uv[0] * b.at[2] - p[0], b.at[1] + uv[1] * b.at[3] - p[1]); if (q < d) { d = q; port = k.replace(/_[^_]*$/, ''); } } best = `${b.id}.${port}`; } return best; };
    const touches = (sh, r) => (r.trunk ? [r.a, r.b].map((e) => (e ? [...new Set(e.wires.map((w) => (Array.isArray(w.to) ? portOf(sh, w.to) : w.to.replace(/_[^_]*$/, ''))).filter(Boolean))] : [])) : [[portOf(sh, r.path[0])].filter(Boolean), [portOf(sh, r.path[r.path.length - 1])].filter(Boolean)]);
    const whither = (r, side) => {
      if (r.leads) return r.leads; const here = new Set(sheet.boxes.map((b) => b.id)); const mine = touches(sheet, r)[side ? 0 : 1]; const all = []; const sure = [];
      for (const sh of view.sheets) for (const q of [...sh.runs, ...sh.wires]) if (q.harness === r.harness) { const t = touches(sh, q); t.forEach((l, i) => { for (const k of l) { const b = sh.boxes.find((x) => x.id === k.split('.')[0]); if (!b || here.has(b.id)) continue; all.push([b, k]); if (t[1 - i].some((m) => mine.includes(m))) sure.push([b, k]); } }); }
      const l = sure.length ? sure : all; const names = [...new Set(l.map(([b]) => b.label))]; const ports = [...new Set(l.map(([, k]) => k.split('.').slice(1).join('.')))].filter(Boolean);
      return names.length === 1 ? names[0] + (ports.length === 1 && ports[0].length < 12 ? `, ${ports[0].replace(/_/g, ' ')}` : '') : names.length ? names.slice(0, 2).join(' and ') + (names.length > 2 ? ` and ${names.length - 2} more` : '') : '';
    };
    const leaving = () => {
      const out = []; const add = (r, side, path) => { const p = side ? path[path.length - 1] : path[0]; const q = side ? path[path.length - 2] : path[1]; out.push({ r, p, away: heading(q, p), text: whither(r, side), key: endKey(r, side, p), room: Math.abs(p[0] - q[0]) + Math.abs(p[1] - q[1]) }); };
      for (const r of sheet.runs) { if (!r.a) add(r, 0, r.trunk); if (!r.b) add(r, 1, r.trunk); }
      for (const w of sheet.wires) for (const side of [0, 1]) { const p = side ? w.path[w.path.length - 1] : w.path[0]; if (!inBox(p) && !sheet.runs.some((r) => r.harness === w.harness && along(p, r.trunk))) add(w, side, w.path); }
      return out;
    };
    const loose = []; // what leaves this sheet: its arrow, its label, and where the tip is
    const drawLeaving = () => {
      for (const { r, p: tip, away, text, key, room } of leaving()) {
        const v = DIR[away]; const by = ends.get(key) || 0; const p = [tip[0] + v[0] * by, tip[1] + v[1] * by];
        const g = group(r.harness); const [x, y] = p; const hose = g.h.type === 'hose'; const c = opts.simple || hose ? lead(g.h) : r.path ? INK[r.color] || INK.GRY : g.h.type === 'ribbon' ? lead(g.h) : (JACKET[g.h.type] || JACKET.plain)[1]; const k = hose ? 1.5 : 1.1; const L1 = 15 * k; const W1 = 7.5 * k;
        g.over.append(s('path', { class: 'edge head', d: `M${x + v[0] * L1} ${y + v[1] * L1}L${x + v[1] * W1} ${y + v[0] * W1}L${x - v[1] * W1} ${y - v[0] * W1}Z`, 'stroke-width': 2, style: `fill:${c}`, 'stroke-linejoin': 'round' }));
        const t = s('text', { class: 'to' }); g.n.append(t); loose.push({ r, p, v, away, key, room: room + by, L1, W1, t, g: g.n, text: text ? `To ${text}` : r.harness });
      }
    };
    const along = (p, l) => l.some((b, i) => { if (!i) return false; const a = l[i - 1]; const n = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; const u = Math.max(0, Math.min(1, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / n / n)); return Math.hypot(a[0] + u * (b[0] - a[0]) - p[0], a[1] + u * (b[1] - a[1]) - p[1]) < 8; });
    const FAN = 20; const reach = (p, d, box) => { const [x, y, w, h] = box.at; return d === 'L' ? [x, p[1]] : d === 'R' ? [x + w, p[1]] : d === 'U' ? [p[0], y] : [p[0], y + h]; };
    const inBox = (p) => sheet.boxes.find((b) => p[0] >= b.at[0] - 3 && p[0] <= b.at[0] + b.at[2] + 3 && p[1] >= b.at[1] - 3 && p[1] <= b.at[1] + b.at[3] + 3);
    const heading = (a, b) => (Math.abs(b[0] - a[0]) > Math.abs(b[1] - a[1]) ? (b[0] > a[0] ? 'R' : 'L') : b[1] > a[1] ? 'D' : 'U');
    const plain = () => {
      const nets = []; const extra = new Map(); const spots = new Map();
      /** Where the line stops short of the pins: clear of the board when it can be, so the split is easy to see. */
      const mouth = (pins, dir) => {
        const v = DIR[dir]; const c = [0, 1].map((n) => (Math.min(...pins.map((q) => q.p[n])) + Math.max(...pins.map((q) => q.p[n]))) / 2); const b = inBox(c); const edge = b ? reach(c, dir, b) : c; const depth = Math.abs(edge[0] - c[0]) + Math.abs(edge[1] - c[1]);
        const out = Math.max(FAN, depth + 12); return [c[0] + v[0] * out, c[1] + v[1] * out].map(Math.round);
      };
      /** The way out of a board: the nearest edge that the pins face, not along a row of pins. */
      const wayOut = (pins, given) => {
        const b = inBox(pins[0].p); if (!b) return given; const span = [0, 1].map((n) => Math.max(...pins.map((q) => q.p[n])) - Math.min(...pins.map((q) => q.p[n]))); const c = pins[0].p;
        const far = (d) => { const e = reach(c, d, b); return Math.abs(e[0] - c[0]) + Math.abs(e[1] - c[1]) + 2 * span[DIR[d][0] ? 0 : 1] + (d === given ? 0 : 14); }; return ['L', 'R', 'U', 'D'].sort((p, q) => far(p) - far(q))[0];
      };
      const end = (id, pins, dir) => { const m = mouth(pins, dir); extra.get(id).push({ pins, dir, m }); return { at: m, dir }; };
      const net = (id, key, ends) => { if (ends.length > 1) nets.push({ id: key, ends }); spots.set(key, id); };
      sheet.runs.forEach((r, i) => {
        const key = `r${i}`; extra.set(key, []); const ends = [];
        const Z = (p) => [Math.round(p[0]), Math.round(p[1])];
        for (const [idx, e] of [[0, r.a], [1, r.b]]) {
          if (!e) continue; const by = new Map();
          for (const q of e.wires || []) { const p = where(q.to); if (!p) continue; lands(r.harness, p); const k = Array.isArray(q.to) ? `${Math.round(p[0] / 40)},${Math.round(p[1] / 40)}` : `${q.to.replace(/_[^_]*$/, '')}|${q.dir}`; if (!by.has(k)) by.set(k, []); by.get(k).push({ p, color: q.color, dir: q.dir, via: q.via }); }
          if (by.size) {
            for (const pins of by.values()) ends.push(end(key, pins, wayOut(pins, DIR[pins[0].dir] ? pins[0].dir : e.at[2])));
          } else if (e.at && e.at.length >= 2) {
            lands(r.harness, e.at);
            const pt = Z(e.at);
            const outDir = r.trunk && r.trunk.length >= 2
              ? heading(idx === 0 ? r.trunk[0] : r.trunk[r.trunk.length - 1], idx === 0 ? r.trunk[1] : r.trunk[r.trunk.length - 2])
              : (OPP[e.at[2]] || 'R');
            extra.get(key).push({ anchor: pt });
            ends.push({ at: pt, dir: outDir });
          }
        }
        if (!r.a) ends.push({ at: Z(r.trunk[0]), dir: heading(r.trunk[0], r.trunk[1]) }); if (!r.b) ends.push({ at: Z(r.trunk[r.trunk.length - 1]), dir: heading(r.trunk[r.trunk.length - 1], r.trunk[r.trunk.length - 2]) });
        net(r.harness, key, ends);
      });
      // A wire that starts on a bundle, not on a connector, is one more end of that bundle
      sheet.wires.forEach((w, i) => { const key = `w${i}`; extra.set(key, []); const z = w.path.length - 1; const tee = [[0, z], [z, 0]].map(([s1, e1]) => (inBox(w.path[s1]) ? null : [sheet.runs.findIndex((r) => r.harness === w.harness && along(w.path[s1], r.trunk)), e1])).find((q) => q && q[0] >= 0);
        if (tee) { const n = nets.find((q) => q.id === `r${tee[0]}`); const e = tee[1]; const p = w.path[e]; if (n) { const pins = [{ p, color: w.color }]; n.ends.push(end(n.id, pins, wayOut(pins, heading(p, w.path[e ? e - 1 : 1])))); lands(w.harness, p); return; } }
        net(w.harness, key, [[w.path[0], w.path[1]], [w.path[z], w.path[z - 1]]].map(([p, q]) => (inBox(p) ? end(key, [{ p, color: w.color }], H.get(w.harness).type === 'hose' ? heading(p, q) : wayOut([{ p }], heading(p, q))) : { at: p.map(Math.round), dir: heading(p, q) }))); lands(w.harness, w.path[0]); lands(w.harness, w.path[z]); });
      const words2 = sheet.boxes.filter((b) => b.text).map((b) => { const w = b.label.length * 11; const x = b.text[0] - (b.text[2] === 'middle' ? w / 2 : b.text[2] === 'end' ? w : 0); return [x, b.text[1] - 18, x + w, b.text[1] + 6]; });
      for (const { p, away, text, r } of leaving()) { const w = ((text || r.harness).length + 3) * 9.5; words2.push(away === 'R' ? [p[0] + 22, p[1] - 10, p[0] + 26 + w, p[1] + 10] : away === 'L' ? [p[0] - 26 - w, p[1] - 10, p[0] - 22, p[1] + 10] : [p[0] - w / 2, p[1] + (away === 'D' ? 20 : -40), p[0] + w / 2, p[1] + (away === 'D' ? 40 : -20)]); }
      const got = window.VMRoutes.route(nets, sheet.boxes.map((b) => [b.at[0], b.at[1], b.at[0] + b.at[2], b.at[1] + b.at[3]]), words2);
      return { got, extra, spots };
    };
    const drawPlain = () => {
      const plan = view.plain || (view.plain = new Map()); const at = sheet.title; const { got, extra, spots } = plan.get(at) || plain(); if (!plan.has(at)) plan.set(at, { got, extra, spots }); else for (const [k, id] of spots) for (const e of extra.get(k)) { if (e.anchor) lands(id, e.anchor); else for (const q of e.pins || []) lands(id, q.p); }
      const moved = leaving().filter((e) => ends.get(e.key)).map((e) => [e, e.p.map(Math.round)]);
      for (const [key, paths0] of got) {
        const paths = paths0.map((l) => pulled(l, [0, 1].map((n) => { const z = l[n ? l.length - 1 : 0]; const m = moved.find(([e, q]) => e.r.harness === spots.get(key) && q[0] === z[0] && q[1] === z[1]); return [n, m ? ends.get(m[0].key) : 0]; })));
        const g = group(spots.get(key)); const c = lead(g.h); const k = g.h.type === 'hose' ? 7 : 3.4; const ds = paths.map((p) => bends(p, 9));
        for (const p of paths) label(g, p); for (const d of ds) run(g, d, k); for (const d of ds) g.over.append(s('path', { class: 'ln', d, stroke: c, 'stroke-width': k }));
        for (const p of paths.slice(1)) g.over.append(s('circle', { cx: p[p.length - 1][0], cy: p[p.length - 1][1], r: 4, fill: c }));
        for (const item of extra.get(key)) {
          if (item.anchor) { top.append(s('circle', { class: 'dot', cx: item.anchor[0], cy: item.anchor[1], r: 3.6, fill: c })); continue; }
          const { pins, dir, m } = item;
          const v = DIR[dir]; if (g.h.type === 'hose') { const d = `M${m}L${pins[0].p}`; run(g, d, k); g.over.append(s('path', { class: 'ln', d, stroke: c, 'stroke-width': k })); continue; }
          for (const q of pins) { const run1 = Math.abs((m[0] - q.p[0]) * v[0] + (m[1] - q.p[1]) * v[1]); const f = Math.min(FAN, run1) * 0.6; const side = v[0] ? m[1] - q.p[1] : m[0] - q.p[0]; const st = Math.max(0, run1 - Math.max(FAN, Math.abs(side) * 1.3)); const a = [q.p[0] + v[0] * st, q.p[1] + v[1] * st]; const ink = INK[q.color] || INK.GRY; const d = `M${q.p}L${a}C${a[0] + v[0] * f} ${a[1] + v[1] * f} ${m[0] - v[0] * f} ${m[1] - v[1] * f} ${m}`;
            g.over.append(s('path', { class: 'edge', d, 'stroke-width': 2.8 }), s('path', { class: 'ln', d, stroke: ink, 'stroke-width': 1.9 })); top.append(s('circle', { class: 'pin', cx: q.p[0], cy: q.p[1], r: 2.4, fill: ink })); }
          if (pins.length > 1) g.over.append(s('circle', { cx: m[0], cy: m[1], r: 3.2, fill: c }));
        }
      }
    };
    /** Wire colors connecting two device boxes (for anchor-only runs without explicit per-pin wires). */
    const runColors = (h, aAt, bAt) => {
      const b1 = aAt ? inBox(aAt) : null; const b2 = bAt ? inBox(bAt) : null;
      const d1 = b1 && b1.device; const d2 = b2 && b2.device;
      const devOf = (ref) => String(ref || '').split('.')[0];
      const pins = h.pins || [];
      let picked = [];
      if (d1 && d2) picked = pins.filter((wp) => (devOf(wp.a) === d1 && devOf(wp.b) === d2) || (devOf(wp.a) === d2 && devOf(wp.b) === d1)).map((wp) => wp.color).filter(Boolean);
      if (!picked.length && d1) picked = pins.filter((wp) => devOf(wp.a) === d1 || devOf(wp.b) === d1).map((wp) => wp.color).filter(Boolean);
      if (!picked.length) picked = (h.colors || []).slice();
      return (picked.length ? picked : ['GRY']).slice(0, 6);
    };
    /** One end of a bundle: every wire curves from where the bundle opens to its own pin. */
    const open = (g, e, w, otherEnd) => {
      if (!e) return;
      const [x, y, side] = e.at; const v = DIR[side] || [0, 0]; const valid = (e.wires || []).map((q) => [q, where(q.to)]).filter(([, p]) => !!p);
      if (!valid.length) {
        lands(g.h.id, e.at);
        if (opts.simple) { top.append(s('circle', { class: 'dot', cx: x, cy: y, r: 3.6, fill: lead(g.h) })); return; }
        const cols = runColors(g.h, e.at, otherEnd && otherEnd.at);
        const horiz = v[0] !== 0; const bx = x - v[0] * 11; const by = y - v[1] * 11;
        const step = cols.length > 4 ? 3.8 : 4.8;
        cols.forEach((col, i) => {
          const off = (i - (cols.length - 1) / 2) * step;
          const boff = (i - (cols.length - 1) / 2) * Math.min(1.6, (w || 6) / Math.max(1, cols.length));
          const sx = horiz ? bx : bx + boff; const sy = horiz ? by + boff : by;
          const tx = horiz ? x : x + off; const ty = horiz ? y + off : y;
          const mx = (sx + tx) / 2; const my = (sy + ty) / 2;
          const d = `M${sx} ${sy}C${horiz ? mx : sx} ${horiz ? sy : my} ${horiz ? mx : tx} ${horiz ? ty : my} ${tx} ${ty}`;
          const c = INK[col] || INK.GRY;
          g.over.append(s('path', { class: 'edge', d, 'stroke-width': 3 }), s('path', { class: 'ln', d, stroke: c, 'stroke-width': 2 }));
          if (col === 'PE') g.over.append(s('path', { class: 'ln', d, stroke: '#f2d21b', 'stroke-width': 1, 'stroke-dasharray': '4 4' }));
          top.append(s('circle', { class: 'pin', cx: tx, cy: ty, r: 2.5, fill: c }));
        });
        if (g.h.type !== 'ribbon' && w) {
          const long = 7;
          g.cap.push(s('rect', { class: 'boot', x: bx - (horiz ? long / 2 : w / 2 + 1), y: by - (horiz ? w / 2 + 1 : long / 2), width: horiz ? long : w + 2, height: horiz ? w + 2 : long, rx: 1.6 }));
        }
        return;
      }
      const pts = valid.map(([, p]) => p); pts.forEach((p) => lands(g.h.id, p));
      if (opts.simple) {
        const by = new Map(); valid.forEach(([q], k) => { const key = typeof q.to === 'string' ? q.to.replace(/_[^_]*$/, '') : `${Math.round(pts[k][0] / 60)},${Math.round(pts[k][1] / 60)}`; if (!by.has(key)) by.set(key, []); by.get(key).push(k); });
        for (const l of by.values()) {
          const c = [0, 1].map((n) => l.reduce((a, k) => a + pts[k][n], 0) / l.length); const pd = DIR[valid[l[0]][0].dir] || [0, 0]; const q = [c[0] + pd[0] * 10, c[1] + pd[1] * 10]; const m = Math.max(12, Math.hypot(q[0] - x, q[1] - y) * 0.45);
          const via = valid[l[0]][0].via || []; // a wire drawn around a board stays around it here too
          const d = via.length ? `${bends([c, ...via], 6)}L${x} ${y}` : `M${x} ${y}C${x + v[0] * m} ${y + v[1] * m} ${q[0] + pd[0] * m} ${q[1] + pd[1] * m} ${q}L${c}`; run(g, d, 3.4); g.over.append(s('path', { class: 'ln', d, stroke: lead(g.h), 'stroke-width': 3.4 }), s('circle', { class: 'dot', cx: c[0], cy: c[1], r: 4.5, fill: lead(g.h) }));
        }
        return;
      }
      valid.forEach(([q, p], i) => {
        const pd = DIR[q.dir] || [0, 0]; const off = (i - (valid.length - 1) / 2) * Math.min(1.7, w / Math.max(1, valid.length)); const end = v[0] ? [x, y + off] : [x + off, y];
        let from = p; let head = '';
        if (q.via && q.via.length) { head = bends([p, ...q.via], 5); from = q.via[q.via.length - 1]; } else { from = [p[0] + pd[0] * 9, p[1] + pd[1] * 9]; head = `M${p}L${from}`; }
        const m = Math.max(9, Math.min(46, Math.hypot(end[0] - from[0], end[1] - from[1]) * 0.5));
        const d = `${head}C${from[0] + pd[0] * m} ${from[1] + pd[1] * m} ${end[0] + v[0] * m} ${end[1] + v[1] * m} ${end}`;
        const c = INK[q.color] || INK.GRY;
        g.over.append(s('path', { class: 'edge', d, 'stroke-width': 3.2 }), s('path', { class: 'ln', d, stroke: c, 'stroke-width': 2.2 })); if (q.color === 'PE') g.over.append(s('path', { class: 'ln', d, stroke: '#f2d21b', 'stroke-width': 1, 'stroke-dasharray': '4 4' }));
        top.append(s('circle', { class: 'pin', cx: p[0], cy: p[1], r: 2.6, fill: c }));
      });
      if (g.h.type !== 'ribbon' && w) { const long = 7; g.cap.push(s('rect', { class: 'boot', x: x - (v[0] ? long / 2 : w / 2 + 1), y: y - (v[0] ? w / 2 + 1 : long / 2), width: v[0] ? long : w + 2, height: v[0] ? w + 2 : long, rx: 1.6 })); }
    };
    const routed = opts.simple && window.VMRoutes; if (routed) drawPlain();
    for (const r of routed ? [] : sheet.runs) {
      const g = group(r.harness); g.cap = []; const h = g.h; const trunk = trunkOf(r); const d = bends(trunk, 10); label(g, trunk);
      const [, jacket, wide, marks] = JACKET[h.type] || JACKET.plain;
      if (opts.simple) { run(g, d, 3.4); g.over.append(s('path', { class: 'ln', d, stroke: lead(h), 'stroke-width': 3.4 })); } else if (h.type === 'ribbon') {
        const c = h.colors.length ? h.colors : ['GRY']; const all = c.length * 2.1; run(g, d, all);
        // Offsetting the points keeps the wires side by side round corners
        c.forEach((q, i) => { const o = (i - (c.length - 1) / 2) * 2.1; g.over.append(s('path', { class: 'ln', d: bends(beside(trunk, o), 10), stroke: INK[q] || INK.GRY, 'stroke-width': 2.2 })); });
      } else { run(g, d, wide); const all = []; line(all, d, jacket, wide); for (const [c, w, dash] of marks) line(all, d, c, w, dash); g.over.append(...all); }
      const w = opts.simple ? 0 : wide || h.colors.length * 2.1; open(g, r.a, w, r.b); open(g, r.b, w, r.a); g.over.append(...g.cap);
      if (!r.a) lands(h.id, r.trunk[0]); if (!r.b) lands(h.id, r.trunk[r.trunk.length - 1]);
    }
    for (const w of routed ? [] : sheet.wires) {
      const g = group(w.harness); const h = g.h; const d = bends(pathOf(w), 8); label(g, w.path); lands(h.id, w.path[0]); lands(h.id, w.path[w.path.length - 1]);
      const [, jacket, wide, marks] = h.type === 'hose' ? JACKET.hose : ['', INK[w.color] || INK.GRY, 2.6, []]; const c = opts.simple ? lead(h) : jacket; const k = opts.simple ? (h.type === 'hose' ? 7 : 2.4) : wide;
      run(g, d, k); g.over.append(s('path', { class: 'ln', d, stroke: c, 'stroke-width': k })); if (!opts.simple) { for (const [q, z, dash] of marks) g.over.append(s('path', { class: 'ln', d, stroke: q, 'stroke-width': z, ...(dash ? { 'stroke-dasharray': dash } : {}) })); if (w.color === 'PE') g.over.append(s('path', { class: 'ln', d, stroke: '#f2d21b', 'stroke-width': 1.2, 'stroke-dasharray': '5 5' })); }
      if (h.type !== 'hose') for (const p of [w.path[0], w.path[w.path.length - 1]]) if (inBox(p) || sheet.runs.some((r) => r.harness === w.harness && along(p, r.trunk))) top.append(s('circle', { class: 'pin', cx: p[0], cy: p[1], r: 2.6, fill: c }));
    }
    drawLeaving();
    const names = [];
    const plugBoxes = [];
    const pinColors = new Map();
    for (const h of view.links || []) for (const wp of h.pins || []) if (wp.color) { if (wp.a) pinColors.set(String(wp.a), wp.color); if (wp.b) pinColors.set(String(wp.b), wp.color); }
    sheet.boxes.forEach((b, bi) => {
      const [x, y, w, h] = b.at; const im = view.images[b.image]; const n = s('g', { class: 'vwN' });
      const dev = (view.devices || {})[b.device] || null;
      n.append(s('title', {}, [b.label, b.note].filter(Boolean).join('. ')));
      let selfLabeled = false;
      if (!opts.simple && im && im.url) {
        n.append(s('rect', { class: 'aim', x: x - 4, y: y - 4, width: w + 8, height: h + 8, rx: 6 }), s('rect', { class: 'plate', x: x - 5, y: y - 5, width: w + 10, height: h + 10, rx: 7 }), s('image', { href: im.url, x, y, width: w, height: h, preserveAspectRatio: 'none' }));
      } else if (!opts.simple) {
        // Detailed device card when no board photo is supplied: header, note, connector strips, and wired pins
        selfLabeled = true;
        const clipId = `hnc_${bi}_${Math.round(x)}_${Math.round(y)}`;
        defs.append(s('clipPath', { id: clipId }, s('rect', { x: x + 0.8, y: y + 0.8, width: Math.max(1, w - 1.6), height: Math.max(1, h - 1.6), rx: 5.5 })));
        n.append(s('rect', { class: 'body', x, y, width: w, height: h, rx: 6 }));
        const card = s('g', { 'clip-path': `url(#${clipId})` });
        const hdrH = b.note ? (h <= 64 ? 25 : 28) : (h <= 64 ? 17 : 20);
        card.append(
          s('rect', { class: 'cardHead', x, y, width: w, height: hdrH }),
          s('line', { class: 'cardDiv', x1: x, y1: y + hdrH, x2: x + w, y2: y + hdrH }),
        );
        const titleFs = Math.min(11, Math.max(8.5, (w - 14) / Math.max(8, b.label.length * 0.56)));
        card.append(s('text', { class: 'cardTitle', x: x + 7, y: y + (b.note ? 12 : hdrH / 2 + 3.5), style: `font-size:${titleFs.toFixed(1)}px` }, cut(b.label, Math.max(12, Math.floor((w - 14) / (titleFs * 0.56))))));
        if (b.note) {
          const subFs = Math.min(8.4, Math.max(7.2, titleFs * 0.78));
          card.append(s('text', { class: 'cardSub', x: x + 7, y: y + hdrH - 4.5, style: `font-size:${subFs.toFixed(1)}px` }, cut(b.note, Math.max(14, Math.floor((w - 14) / (subFs * 0.54))))));
        }
        const portEntries = Object.entries((dev && dev.ports) || {});
        const bodyY = y + hdrH + 4; const bodyH = h - hdrH - 7;
        if (portEntries.length && bodyH >= 14) {
          const cols2 = portEntries.length === 2 && bodyH < 36 && w >= 110;
          const rows = cols2 ? 1 : portEntries.length;
          const gapY = rows > 1 ? 3 : 0;
          const rowH = Math.min(24, Math.max(13, (bodyH - gapY * (rows - 1)) / rows));
          const startY = bodyY + Math.max(0, (bodyH - (rowH * rows + gapY * (rows - 1))) / 2);
          portEntries.forEach(([portName, P], pi) => {
            const px = cols2 ? x + 5 + pi * ((w - 14) / 2 + 4) : x + 5;
            const pw = cols2 ? (w - 14) / 2 : w - 10;
            const py = cols2 ? startY : startY + pi * (rowH + gapY);
            const ph = rowH;
            const cy = py + ph / 2;
            const pg = s('g', {});
            const pinKeys = Object.keys((P && P.pins) || {});
            const pinList = pinKeys.length ? pinKeys : Array.from({ length: Math.min(8, (P && P.count) || 2) }, (_, k) => String(k + 1));
            const pinTip = pinList.map((pn) => `${pn}:${(P && P.pins && P.pins[pn]) || ''}`).join(', ');
            pg.append(
              s('title', {}, `${portName}${P && P.label ? ` (${P.label})` : ''}${pinTip ? ` — ${pinTip}` : ''}`),
              s('rect', { class: 'portBg', x: px, y: py, width: pw, height: ph, rx: 3 }),
              s('rect', { x: px, y: py, width: 3.5, height: ph, rx: 1.5, fill: connColor(P && P.type) }),
            );
            const nameFs = Math.min(8.2, Math.max(6.8, ph * 0.45));
            const pLabel = cut(portName, cols2 ? 5 : 8);
            pg.append(s('text', { class: 'portName', x: px + 6.5, y: cy + nameFs * 0.35, style: `font-size:${nameFs.toFixed(1)}px` }, pLabel));
            const pinsX0 = px + 6.5 + pLabel.length * nameFs * 0.62 + 5;
            const availW = px + pw - 4 - pinsX0;
            if (availW >= 12) {
              const show = pinList.slice(0, Math.min(6, Math.max(1, Math.floor(availW / 12))));
              const r = Math.min(4.8, Math.max(3.2, ph * 0.32));
              const slotW = availW / show.length;
              const showSig = slotW >= 42 && !cols2;
              show.forEach((pn, ki) => {
                const cx = pinsX0 + ki * slotW + r + 1;
                const wc = pinColors.get(`${b.device}.${portName}.${pn}`) || '';
                const fill = wc ? (INK[wc] || INK.GRY) : 'var(--panel)';
                const stroke = wc ? 'light-dark(rgba(0,0,0,.35),rgba(255,255,255,.55))' : 'var(--ink3)';
                pg.append(s('circle', { cx, cy, r, fill, stroke, 'stroke-width': wc ? 0.7 : 0.8, ...(wc ? {} : { 'stroke-dasharray': '2 1.5' }) }));
                const nf = Math.min(7.2, r * 1.45);
                pg.append(s('text', { class: 'pinNum', x: cx, y: cy + nf * 0.36, style: `font-size:${nf.toFixed(1)}px;fill:${wc ? (lightPin(wc) ? '#111' : '#fff') : 'var(--ink3)'}` }, cut(pn, 2)));
                if (showSig) {
                  const sig = ((P && P.pins && P.pins[pn]) || '').split(/[,(]/)[0].trim();
                  if (sig) {
                    const sf = Math.min(7.4, Math.max(6.4, ph * 0.38));
                    const maxC = Math.max(3, Math.floor((slotW - r * 2 - 4) / (sf * 0.56)));
                    pg.append(s('text', { class: 'pinSig', x: cx + r + 2.5, y: cy + sf * 0.35, style: `font-size:${sf.toFixed(1)}px` }, cut(sig, maxC)));
                  }
                }
              });
            }
            card.append(pg);
          });
        }
        n.append(card);
      } else {
        n.append(s('rect', { class: 'body', x, y, width: w, height: h, rx: 6 }));
        const by = new Map(); for (const [p, uv] of Object.entries((im && im.pins) || {})) { const key = p.replace(/_[^_]*$/, '') || p; if (!by.has(key)) by.set(key, []); by.get(key).push(uv); }
        for (const [key, l] of by) { const X = l.map((q) => x + q[0] * w); const Y = l.map((q) => y + q[1] * h); const x0 = Math.min(...X) - 5; const y0 = Math.min(...Y) - 5; const pw = Math.max(...X) - x0 + 5; const ph = Math.max(...Y) - y0 + 5; n.append(s('rect', { class: 'plug', x: x0, y: y0, width: pw, height: ph, rx: 2 }, s('title', {}, key.replace(/_/g, ' ')))); plugBoxes.push([x0 - 2, y0 - 2, x0 + pw + 2, y0 + ph + 2]); }
        if (!by.size && w >= 64 && h >= 36) {
          // Uniform schematic block label cleanly centered inside the box in Simple mode
          selfLabeled = true;
          const clipId = `hns_${bi}_${Math.round(x)}_${Math.round(y)}`;
          defs.append(s('clipPath', { id: clipId }, s('rect', { x: x + 3, y: y + 2, width: Math.max(1, w - 6), height: Math.max(1, h - 4), rx: 4 })));
          const wrapped = window.VMLabels ? window.VMLabels.wrap(b.label) : [b.label];
          const oneLen = b.label.length;
          const useLines = oneLen * 7.2 > w - 16 && wrapped.length > 1 ? wrapped : [b.label];
          const longest = Math.max(...useLines.map((ln) => ln.length));
          const titleFs = Math.min(12, Math.max(8.8, (w - 16) / Math.max(7, longest * 0.6)));
          const subFs = Math.min(9.2, Math.max(7.4, titleFs * 0.78));
          const showSub = !!b.note && h >= useLines.length * titleFs * 1.25 + subFs * 1.6 + 10;
          const totalH = useLines.length * titleFs * 1.22 + (showSub ? subFs * 1.45 : 0);
          let cy = y + (h - totalH) / 2 + titleFs * 0.88;
          const bg = s('g', { 'clip-path': `url(#${clipId})` });
          for (const ln of useLines) {
            bg.append(s('text', { class: 'blkTitle', x: x + w / 2, y: cy, 'text-anchor': 'middle', style: `font-size:${titleFs.toFixed(1)}px` }, cut(ln, Math.max(10, Math.floor((w - 12) / (titleFs * 0.56))))));
            cy += titleFs * 1.22;
          }
          if (showSub) {
            bg.append(s('text', { class: 'blkSub', x: x + w / 2, y: cy + subFs * 0.2, 'text-anchor': 'middle', style: `font-size:${subFs.toFixed(1)}px` }, cut(b.note, Math.max(12, Math.floor((w - 12) / (subFs * 0.54))))));
          }
          n.append(bg);
        }
      }
      let w1 = null;
      if (!selfLabeled) {
        const inside = opts.simple && h > 40 && w > b.label.length * 12.5; let [tx, ty, al] = !inside && b.text ? b.text : [x + w / 2, inside ? y + h / 2 : y - 8, 'middle'];
        if (!inside && b.note && ty < y && ty > y - 30) ty = y - 30; // the note goes under the name, not onto the picture
        const pill = s('rect', { class: 'pill', rx: 4, width: 0, height: 0 });
        w1 = s('g', { class: 'vwN words' }, pill, s('text', { class: 't', x: tx, y: ty, 'text-anchor': al }, b.label)); if (b.note) w1.append(s('text', { class: 's', x: tx, y: ty, dy: '1.25em', 'text-anchor': al }, b.note)); names.push({ b, w1, pill, inside, first: [tx, ty, al] });
        words.append(w1);
      }
      act(n, b.label, () => pick('node', b.id, true)); mid.append(n);
      N.set(b.id, { classList: { add: (c) => { n.classList.add(c); if (w1) w1.classList.add(c); } } });
    });
    // Wires are drawn over the boards, because that is where they end
    root.append(mid, low, top, words);
    const fontFamily = getComputedStyle(host).fontFamily || 'system-ui,sans-serif';
    const ruler = document.createElement('canvas').getContext('2d');
    const wide = (t, fs, bold) => { ruler.font = `${bold ? 600 : 400} 20px ${fontFamily}`; return (ruler.measureText(t).width / 20) * fs; };
    for (const g of L.values()) if (g.at) {
      const [x, y, up] = g.at;
      const txt = `${g.h.id}${g.h.length ? `  ${g.h.length}` : ''}`;
      const pill = s('rect', { class: 'pill', rx: 3.5, width: 0, height: 0 });
      const lbl = s('text', { x: 0, y: 0, dy: '.35em', 'text-anchor': 'middle' }, txt);
      g.name = s('g', { class: 'nm', transform: `translate(${x} ${y})${up ? ' rotate(-90)' : ''}` }, pill, lbl);
      g.namePill = pill; g.nameText = lbl; g.labelStr = txt;
      g.n.append(g.name);
    }
    // Connector names, then pin numbers and signals, built before plan() so device/harness labels avoid port badges (e.g. LEADS)
    const tags = []; const portBoxes = []; const tagBox = s('g', {}); root.append(tagBox);
    const facing = new Map(); for (const q of sheet.runs) for (const e of [q.a, q.b]) for (const w of (e && e.wires) || []) if (typeof w.to === 'string' && w.dir) facing.set(w.to.replace(/_[^_]*$/, ''), w.dir);
    const users = new Map(); for (const q of sheet.runs) for (const e of [q.a, q.b]) for (const w of (e && e.wires) || []) if (typeof w.to === 'string') { const k = w.to.replace(/_[^_]*$/, ''); if (!users.has(k)) users.set(k, new Set()); users.get(k).add(q.harness); }
    const chip = (x, y, text, size, turn, side, cls) => { const w = text.length * size * 0.56 + size * 0.7; const h = size * 1.35; const x0 = side < 0 ? -w : side > 0 ? 0 : -w / 2; const g = s('g', { transform: `translate(${x} ${y})${turn ? ' rotate(-90)' : ''}`, 'font-size': size, class: cls || '' }, s('g', { class: 'fit', style: `--s:${size}` }, s('rect', { x: x0, y: -h / 2, width: w, height: h, rx: size * 0.25 }), s('text', { x: x0 + w / 2, y: size * 0.35, 'text-anchor': 'middle', style: `font-size:${size}px` }, text))); g._box = [x + x0, y - h / 2, x + x0 + w, y + h / 2]; return g; };
    for (const b of sheet.boxes) {
      const im = view.images[b.image]; if (!im || !Object.keys(im.pins || {}).length) continue;
      const dev = (view.devices || {})[b.device] || { ports: {} }; const by = new Map();
      for (const [name, uv] of Object.entries(im.pins)) { const i = name.lastIndexOf('_'); const port = i > 0 ? name.slice(0, i) : name; if (!by.has(port)) by.set(port, []); by.get(port).push([i > 0 ? name.slice(i + 1) : '', b.at[0] + uv[0] * b.at[2], b.at[1] + uv[1] * b.at[3]]); }
      for (const [port, pins] of by) {
        const P = dev.ports[port]; const X = pins.map((q) => q[1]); const Y = pins.map((q) => q[2]); const x0 = Math.min(...X); const x1 = Math.max(...X); const y0 = Math.min(...Y); const y1 = Math.max(...Y); const cx = (x0 + x1) / 2; const cy = (y0 + y1) / 2; const [bx, by1, bw, bh] = b.at;
        const sides = [['L', cx - bx], ['R', bx + bw - cx], ['U', cy - by1], ['D', by1 + bh - cy]].sort((p, q) => p[1] - q[1]); let d = facing.get(`${b.id}.${port}`) || sides[0][0];
        if (pins.length > 1 && (x1 - x0 < 0.8 || y1 - y0 < 0.8) && (x1 - x0 > y1 - y0) !== 'UD'.includes(d)) d = sides.find((q) => 'UD'.includes(q[0]) !== 'UD'.includes(d))[0]; // pins in a line are labeled across the line, whichever way the wires leave
        const v = DIR[d]; const wide1 = d === 'U' || d === 'D';
        let gap = 14; for (let i = 0; i < pins.length; i++) for (let j = 0; j < i; j++) { const a = Math.abs(pins[i][1] - pins[j][1]); const c = Math.abs(pins[i][2] - pins[j][2]); const k = wide1 ? a : c; if (k > 0.8) gap = Math.min(gap, k); }
        const size = Math.max(1.6, Math.min(8, gap * 0.68)); const two = pins.some((p) => pins.some((q) => p !== q && Math.abs(wide1 ? p[1] - q[1] : p[2] - q[2]) < 0.8));
        const who = users.get(`${b.id}.${port}`) || new Set(); const g = s('g', { class: 'cn' }); let longest = 0;
        for (const [n, x, y] of pins) { const sig = P && P.pins[n]; const text = `${n}${sig ? ` ${sig.split(/[,(]/)[0].trim()}` : ''}`; let deep = 0; if (two) { const same = pins.filter((q) => Math.abs(wide1 ? q[1] - x : q[2] - y) < 0.8).sort((p, q) => (q[1] - p[1]) * v[0] + (q[2] - p[2]) * v[1]); deep = same.findIndex((q) => q[1] === x && q[2] === y); } // two rows: the back row's label goes the other way
          const out = two && deep === 0 ? 1 : -1; const off = 3.4 + (two ? 1 : 0); longest = Math.max(longest, out < 0 ? text.length * size * 0.56 : 0); g.append(chip(x + v[0] * off * out, y + v[1] * off * out, text, size, wide1, wide1 ? (v[1] * out > 0 ? -1 : 1) : v[0] * out > 0 ? 1 : -1)); }
        const fs = Math.min(9, Math.max(5, gap * 0.9)); const mates = [...by.values()].filter((q) => q !== pins).map((q) => { const a = q.reduce((n, z) => n + z[1], 0) / q.length; const c = q.reduce((n, z) => n + z[2], 0) / q.length; return Math.abs(c - cy) < 26 ? Math.abs(a - cx) : 999; }); const free = Math.min(999, ...mates);
        const kind = `  ${P && P.type ? `${P.label.replace(/^(JST|Molex) /, '').replace(', one row', '')} ${P.count}` : ''}`; const name = `${port.replace(/_/g, ' ')}${(port.length + kind.length) * fs * 0.6 < free && P && P.type && !/^(lead|solder|plug|screw|stud|lever|spade)/.test(P.type) ? kind : ''}`;
        const p = s('g', { class: 'cn port' });
        const pc = wide1 ? chip(cx, v[1] < 0 ? y1 + 9 + longest : y0 - 9 - longest, name, fs, false, 0) : chip(v[0] < 0 ? x0 - 4 : x1 + 4, y0 - fs * 1.15 - 2, name, fs, false, v[0] < 0 ? 1 : -1);
        p.append(pc);
        if (pc._box) portBoxes.push([pc._box[0] - 4, pc._box[1] - 4, pc._box[2] + 4, pc._box[3] + 4]);
        tagBox.append(g, p); tags.push([g, size, who, 7.4, b.id], [p, fs, who, 7.6, b.id]);
      }
    }
    const legend = s('g', { class: 'vwN words' }); words.append(legend); let samples = null; let extent = [];
    /** Lines of text hung on a point: `above` ends there, `below` starts there, `mid` is centered on it, `on` has its first line there. */
    const first = (v, n) => (v === 'above' ? -0.24 - (n - 1) * 1.2 : v === 'below' ? 0.82 : v === 'mid' ? 0.3 - (n - 1) * 0.6 : 0);
    const block = (x, y, al, v, w, n, fs) => { const top1 = y + (first(v, n) - 0.82) * fs; const x0 = al === 'middle' ? x - w / 2 : al === 'end' ? x - w : x; return [x0 - 6, top1 - fs * 0.22, x0 + w + 6, top1 + (1.24 + (n - 1) * 1.2) * fs]; };
    const write = (t, lines, q) => { t.setAttribute('x', q.x); t.setAttribute('y', q.y); t.setAttribute('text-anchor', q.al); t.replaceChildren(...lines.map((l, i) => s('tspan', { x: q.x, dy: `${i ? 1.2 : first(q.v, lines.length)}em` }, l))); };
    /** Every point of every wire, and which loose end it belongs to. */
    const sample = () => { const out = []; for (const g of L.values()) for (const e of g.n.querySelectorAll('path.edge:not(.head)')) { const n = e.getTotalLength(); const mine = loose.filter((q) => q.g === g.n); for (let l = 0; l <= n; l += 4) { const q = e.getPointAtLength(l); let tail; let back; for (const z of mine) { const u = (z.p[0] - q.x) * z.v[0] + (z.p[1] - q.y) * z.v[1]; const o = Math.abs((z.p[0] - q.x) * z.v[1]) + Math.abs((z.p[1] - q.y) * z.v[0]); if (o < 7 && u > -3 && u < z.room) { tail = z.key; back = u; } } out.push([q.x, q.y, tail, back]); } } return out; };
    /** Ends of one kind that lie together share one label. */
    const bunches = () => { const out = []; for (const e of loose) { const b = out.find((q) => q[0].text === e.text && q[0].away === e.away && q.some((z) => Math.abs((z.p[0] - e.p[0]) * e.v[1]) + Math.abs((z.p[1] - e.p[1]) * e.v[0]) < 46 && Math.abs((z.p[0] - e.p[0]) * e.v[0]) + Math.abs((z.p[1] - e.p[1]) * e.v[1]) < 30)); if (b) b.push(e); else out.push([e]); } return out; };
    const endSpots = (l, fs, shifts) => {
      const e = l[0]; const v = e.v; const flat = v[0] !== 0; const text = e.text; const two = window.VMLabels.wrap(text); const out = []; const across = l.map((q) => (flat ? q.p[1] : q.p[0])); const lo = Math.min(...across); const hi = Math.max(...across); const along = Math.max(...l.map((q) => q.p[0] * v[0] + q.p[1] * v[1])); const sum = v[0] + v[1];
      for (const by of shifts) {
        const tip = (along + by) * sum; const nose = tip + e.L1 * sum; const mid1 = (lo + hi) / 2; const also = l.map((q) => { const a = flat ? q.p[0] : q.p[1]; const from = by > 0 ? a + 8 * sum : a + by * sum; const to = a + (by + q.L1) * sum; const c = flat ? q.p[1] : q.p[0]; const [m, n] = [Math.min(from, to), Math.max(from, to)]; return flat ? [m, c - q.W1, n, c + q.W1] : [c - q.W1, m, c + q.W1, n]; });
        const cut = [e.key, Math.max(0, -by) + e.L1]; const cost0 = Math.abs(by) * (by > 0 ? 0.16 : 0.12);
        for (const lines of two.length > 1 ? [[text], two] : [[text]]) {
          const w = Math.max(...lines.map((t) => wide(t, fs * 0.95, true))); const n = lines.length; const more = n > 1 ? 7 : 0; const F = fs * 0.95;
          const add = (x, y, al, vv, cost) => out.push({ x, y, al, v: vv, lines, by, also, cut, cost: cost + cost0 + more, box: block(x, y, al, vv, w, n, F) });
          if (flat) { const al = v[0] > 0 ? 'start' : 'end'; const back = v[0] > 0 ? 'end' : 'start'; add(nose + 7 * v[0], mid1, al, 'mid', 0); add(nose, hi + e.W1 + 4, back, 'below', 12); add(nose, lo - e.W1 - 4, back, 'above', 13); add(tip - 6 * v[0], hi + e.W1 + 4, al, 'below', 18); add(tip - 6 * v[0], lo - e.W1 - 4, al, 'above', 19); } else { const vv = v[1] > 0 ? 'below' : 'above'; add(mid1, nose + 5 * v[1], 'middle', vv, 0); add(hi + e.W1 + 5, tip + (e.L1 / 2) * v[1], 'start', 'mid', 9); add(lo - e.W1 - 5, tip + (e.L1 / 2) * v[1], 'end', 'mid', 10); add(lo - e.W1, nose + 5 * v[1], 'start', vv, 12); add(hi + e.W1, nose + 5 * v[1], 'end', vv, 13); }
        }
        const d = fs * 0.85; const c = [flat ? nose + (d + 5) * v[0] : mid1, flat ? mid1 : nose + (d + 5) * v[1]]; out.push({ tag: c, by, also, cut, cost: 75 + cost0, box: [c[0] - d, c[1] - d, c[0] + d, c[1] + d] });
      }
      return out;
    };
    /** A part's name goes on its outline, over or under it, or beside it. On two lines, or without its note, only when that helps. */
    const nameSpots = ({ b, inside, first: [tx, ty, al] }, fs, far) => {
      const [x, y, w, h] = b.at; const out = []; const two = window.VMLabels.wrap(b.label); const noted = !!b.note && !far;
      for (const [lines, note, more] of [[[b.label], noted, 0], ...(noted ? [[[b.label], false, 24]] : []), ...(two.length > 1 ? [[two, noted, 9], ...(noted ? [[two, false, 32]] : [])] : [])]) {
        const n = lines.length + (note ? 1 : 0); const W = Math.max(...lines.map((t) => wide(t, fs, true)), note ? wide(b.note, fs * 0.92) : 0);
        const add = (x1, y1, a, v, cost, own) => out.push({ x: x1, y: y1, al: a, v, n, lines, note, cost: cost + more, inside: own ? b.id : undefined, box: block(x1, y1, a, v, W, n, fs) });
        const fits = opts.simple && w > W + 12 && h > n * fs * 1.25 + 8; const c0 = inside ? 0 : 14; if (fits) for (const [u, c] of [[0.5, 0], [0.35, 6], [0.65, 6], [0.22, 12], [0.8, 12]]) for (const [q, c2] of [[0.5, 0], [0.38, 5], [0.62, 5], [0.28, 11], [0.72, 11]]) if (Math.min(q, 1 - q) * w > W / 2 + 5 && Math.min(u, 1 - u) * h > n * fs * 0.62 + 3) add(x + q * w, y + u * h, 'middle', 'mid', c0 + c + c2, true);
        if (!inside && lines.length === 1) add(tx, ty, al, 'on', 0);
        const c1 = inside && fits ? 28 : 0; const up = y - 10; const dn = y + h + 10;
        for (const gap of [0, fs * 1.3, fs * 2.8]) { const c = c1 + gap * 0.9; for (const [px, a, k] of [[x + w / 2, 'middle', 0], [x, 'start', 4], [x + w, 'end', 5], [x + w * 0.3, 'middle', 6], [x + w * 0.7, 'middle', 6], [x, 'middle', 9], [x + w, 'middle', 9]]) { add(px, up - gap, a, 'above', 8 + c + k); add(px, dn + gap, a, 'below', 11 + c + k); } }
        for (const gap of [10, 10 + fs * 1.4]) for (const [u, vv, c] of [[y, 'below', 17], [y + h * 0.25, 'mid', 17], [y + h / 2, 'mid', 15], [y + h * 0.75, 'mid', 17], [y + h, 'above', 18]]) { add(x + w + gap, u, 'start', vv, c + c1 + gap - 10); add(x - gap, u, 'end', vv, c + c1 + gap - 9); }
        add(x - 10, up + 2, 'end', 'mid', 26 + c1); add(x + w + 10, up + 2, 'start', 'mid', 26 + c1);
      }
      return out;
    };
    /** Choose a spot for every label, now that the wires are where they are. Returns the loose ends that should be longer or shorter. */
    const plan = (fs, far, mayMove) => {
      if (!window.VMLabels) return new Map(); samples = samples || sample(); const items = []; const l2 = bunches();
      const parts = [
        ...sheet.boxes.map((b) => ({ id: b.id, box: [b.at[0] - 5, b.at[1] - 5, b.at[0] + b.at[2] + 5, b.at[1] + b.at[3] + 5] })),
        ...portBoxes.map((pb) => ({ id: '', box: pb })),
        ...(opts.simple ? plugBoxes.map((pb) => ({ id: '', box: pb })) : []),
      ];
      names.forEach((q, i) => items.push({ id: `n${i}`, spots: nameSpots(q, fs, far) }));
      l2.forEach((l, i) => { const room = Math.min(...l.map((q) => q.room)) - 40; const back = room > 0 ? [0.25, 0.5, 0.75, 1].map((u) => -Math.min(room, 260) * u) : []; items.push({ id: `e${i}`, spots: endSpots(l, fs, mayMove ? [0, ...back, 18, 36, 60, 90, 130] : [0]) }); });
      const hfs = Math.min(10.5, Math.max(8, fs * 0.68));
      const hCands = new Map();
      const rawBoxRects = sheet.boxes.map((b) => [b.at[0] - 1, b.at[1] - 1, b.at[0] + b.at[2] + 1, b.at[1] + b.at[3] + 1]);
      {
        let hIdx = 0;
        for (const [id, g] of L) {
          if (!g.at) continue;
          const variants = g.h.length
            ? [[g.labelStr, hfs, 0], [g.h.id, hfs, 6], [g.h.id, Math.max(7.4, hfs * 0.84), 12]]
            : [[g.h.id, hfs, 0], [g.h.id, Math.max(7.4, hfs * 0.84), 10]];
          const candSegs = (g.segs && g.segs.length ? [...g.segs].sort((a, b) => b.len - a.len).slice(0, 5) : [{ len: g.long, x: g.at[0], y: g.at[1], up: g.at[2] }]);
          const spots = [];
          const phase = [0, -0.2, 0.2][hIdx++ % 3];
          for (const [txt, tfs, vCost] of variants) {
            const w = wide(txt, tfs, true); const pillH = tfs * 1.42; const padX = Math.max(4, tfs * 0.38); const pillW = w + padX * 2;
            for (const seg of candSegs) {
              if (seg.len < 24) continue;
              const span = Math.max(0, seg.len - pillW - 4);
              const shifts = span > 8 ? [phase, 0, -0.25, 0.25] : [0];
              const off = pillH * 0.5 + 7.5;
              for (const u of shifts) {
                if (!seg.up) {
                  const cx = seg.x + u * span;
                  for (const [side, sc] of [[-1, 0], [1, 3], [0, 14]]) {
                    const cy = seg.y + side * off;
                    spots.push({ x: cx, y: cy, up: false, txt, tfs, pillW, pillH, cost: vCost + Math.abs(u) * 10 + sc, box: [cx - pillW / 2 - 1.5, cy - pillH / 2 - 1.5, cx + pillW / 2 + 1.5, cy + pillH / 2 + 1.5] });
                  }
                  if (seg.len < pillW + 6) {
                    const farOff = Math.max(off + pillH + 14, 34);
                    for (const [side, sc] of [[-1, 16], [1, 18]]) {
                      const cy = seg.y + side * farOff;
                      spots.push({ x: cx, y: cy, up: false, txt, tfs, pillW, pillH, cost: vCost + sc, box: [cx - pillW / 2 - 1.5, cy - pillH / 2 - 1.5, cx + pillW / 2 + 1.5, cy + pillH / 2 + 1.5] });
                    }
                    spots.push({ x: cx, y: seg.y, up: true, txt, tfs, pillW, pillH, cost: vCost + 22, box: [cx - pillH / 2 - 1.5, seg.y - pillW / 2 - 1.5, cx + pillH / 2 + 1.5, seg.y + pillW / 2 + 1.5] });
                  }
                } else {
                  const cy = seg.y + u * span;
                  // Horizontal pill beside a vertical run reads cleanly first
                  const hxOff = pillW * 0.5 + 8;
                  for (const [side, sc] of [[1, 1], [-1, 3]]) {
                    const cx = seg.x + side * hxOff;
                    spots.push({ x: cx, y: cy, up: false, txt, tfs, pillW, pillH, cost: vCost + Math.abs(u) * 10 + sc, box: [cx - pillW / 2 - 1.5, cy - pillH / 2 - 1.5, cx + pillW / 2 + 1.5, cy + pillH / 2 + 1.5] });
                  }
                  if (seg.len >= pillW * 0.7) {
                    for (const [side, sc] of [[-1, 8], [1, 10], [0, 18]]) {
                      const cx = seg.x + side * off;
                      spots.push({ x: cx, y: cy, up: true, txt, tfs, pillW, pillH, cost: vCost + Math.abs(u) * 10 + sc, box: [cx - pillH / 2 - 1.5, cy - pillW / 2 - 1.5, cx + pillH / 2 + 1.5, cy + pillW / 2 + 1.5] });
                    }
                  }
                }
              }
            }
          }
          if (spots.length) {
            spots.sort((a, b) => a.cost - b.cost);
            hCands.set(id, spots);
            items.push({ id: `h${id}`, optional: true, spots });
          }
        }
      }
      const got = window.VMLabels.place(samples, parts, items); const move = new Map(); l2.forEach((l, i) => { const { spot } = got.get(`e${i}`); if (spot.by) for (const e of l) move.set(e.key, spot.by); }); if (move.size) return move;
      extent = [];
      names.forEach((q, i) => {
        const { spot } = got.get(`n${i}`); extent.push(spot.box);
        const [, t, note] = q.w1.children;
        const d = spot.v === 'on' ? 0 : first(spot.v, spot.n);
        for (const z of [t, note]) if (z) { z.setAttribute('x', spot.x); z.setAttribute('y', spot.y); z.setAttribute('text-anchor', spot.al); }
        t.removeAttribute('dy'); t.replaceChildren(...spot.lines.map((l, k) => s('tspan', { x: spot.x, dy: `${k ? 1.2 : d}em` }, l)));
        if (note) { note.setAttribute('dy', `${(d + spot.lines.length * 1.2) / 0.92}em`); note.toggleAttribute('hidden', !spot.note); }
        if (q.pill) {
          if (spot.inside) { q.pill.setAttribute('width', 0); q.pill.setAttribute('height', 0); }
          else { q.pill.setAttribute('x', spot.box[0] + 2); q.pill.setAttribute('y', spot.box[1] + 1); q.pill.setAttribute('width', Math.max(0, spot.box[2] - spot.box[0] - 4)); q.pill.setAttribute('height', Math.max(0, spot.box[3] - spot.box[1] - 2)); }
        }
      });
      const tags2 = []; l2.forEach((l, i) => { const { spot } = got.get(`e${i}`); extent.push(spot.box); l.forEach((e) => { e.t.replaceChildren(); if (e.tag) e.tag.remove(); }); if (!spot.tag) { write(l[0].t, spot.lines, spot); return; } let k = tags2.indexOf(l[0].text); if (k < 0) k = tags2.push(l[0].text) - 1; const e = l[0]; e.tag = s('g', { class: 'tag' }, s('circle', { cx: spot.tag[0], cy: spot.tag[1], r: fs * 0.78 }), s('text', { class: 'to', x: spot.tag[0], y: spot.tag[1], dy: '.35em', 'text-anchor': 'middle' }, String(k + 1))); e.g.append(e.tag); });
      const all = [...parts.map((p) => p.box), ...extent, ...samples.map((q) => [q[0], q[1], q[0], q[1]])]; const x0 = all.reduce((m, q) => Math.min(m, q[0]), 1e9); const y1 = all.reduce((m, q) => Math.max(m, q[3]), -1e9); legend.replaceChildren(...tags2.map((t, i) => s('text', { class: 't', x: x0, y: y1 + fs * (1.9 + i * 1.35) }, `${i + 1}   ${t}`))); tags2.forEach((t, i) => extent.push([x0, y1, x0 + wide(t, fs, true) + 3 * fs, y1 + fs * (2.2 + i * 1.35)]));
      const hitBox = (a, b) => Math.min(a[2], b[2]) - Math.max(a[0], b[0]) > 0.5 && Math.min(a[3], b[3]) - Math.max(a[1], b[1]) > 0.5;
      const usedPillBoxes = [...extent];
      for (const [id, g] of L) if (g.name) {
        const o = got.get(`h${id}`); let q = o && o.spot;
        if (!q && hCands.has(id)) {
          // Fallback for narrow wire corridors: allow pill over its own wire if clear of every box and other label
          q = hCands.get(id).find((cand) => !rawBoxRects.some((rb) => hitBox(cand.box, rb)) && !usedPillBoxes.some((ub) => hitBox(cand.box, ub))) || null;
        }
        g.name.classList.toggle('room', !!q);
        const showTxt = (q && q.txt) || g.labelStr;
        const showFs = (q && q.tfs) || hfs;
        g.nameText.textContent = showTxt;
        g.nameText.style.fontSize = `${showFs.toFixed(1)}px`;
        const w = q ? q.pillW : wide(showTxt, showFs, true) + Math.max(4, showFs * 0.38) * 2;
        const h = q ? q.pillH : showFs * 1.42;
        g.namePill.setAttribute('x', -w / 2); g.namePill.setAttribute('y', -h / 2);
        g.namePill.setAttribute('width', w); g.namePill.setAttribute('height', h);
        if (q) {
          extent.push(q.box); usedPillBoxes.push(q.box);
          g.name.setAttribute('transform', `translate(${q.x} ${q.y})${q.up ? ' rotate(-90)' : ''}`);
        }
      }
      return move;
    };
    const level = (k) => { for (const [g, size, , min] of tags) g.classList.toggle('see', size * k >= (svg.classList.contains('pick') ? 5.4 : min) * (opts.simple ? 1.7 : 1)); };
    let zoomed = 1;

    let on = '';
    function pick(kind, id, tell) {
      if (tell && on === `${kind}:${id}`) { kind = null; id = null; }
      on = kind ? `${kind}:${id}` : '';
      for (const [g, , who, , box1] of tags) g.classList.toggle('on', kind === 'link' ? who.has(id) : kind === 'node' && box1 === id);
      for (const n of svg.querySelectorAll('.vwL.on,.vwN.on')) n.classList.remove('on');
      const hit = kind === 'link' ? L.get(id) : kind === 'node' ? N.get(id) : null; svg.classList.toggle('pick', !!hit);
      if (hit) for (const [h, g] of L) { const at = joins.get(h) || new Set(); if (kind === 'link' ? h === id : at.has(id)) { g.n.classList.add('on'); low.append(g.n); if (kind === 'link') for (const b of at) { const nb = N.get(b); if (nb) nb.classList.add('on'); } } }
      if (hit && kind === 'node') hit.classList.add('on');
      level(zoomed); if (tell) onPick(hit ? kind : null, hit ? id : null);
    }
    const box = () => { const X = []; const Y = []; for (const b of sheet.boxes) { X.push(b.at[0], b.at[0] + b.at[2]); Y.push(b.at[1] - 10, b.at[1] + b.at[3] + 10); } for (const r of [...sheet.runs.map(trunkOf), ...sheet.wires.map(pathOf)]) for (const p of r) { X.push(p[0]); Y.push(p[1]); } for (const q of extent) { X.push(q[0], q[2]); Y.push(q[1], q[3]); } if (!extent.length) { X.push(Math.min(...X) - 90, Math.max(...X) + 90); Y.push(Math.min(...Y) - 30, Math.max(...Y) + 30); } return [Math.min(...X), Math.min(...Y), Math.max(...X), Math.max(...Y)]; };
    const pz = panzoom(host, svg, root, box, 1.4, 14, (k) => { svg.style.setProperty('--k', k); svg.style.setProperty('--fs', Math.min(26, Math.max(6, 12.5 / k))); svg.classList.toggle('far', k < 0.72); zoomed = k; level(k); });
    svg.addEventListener('click', () => { if (!pz.moved() && on) pick(null, null, true); });
    const bar = document.createElement('div'); bar.className = 'vwBar';
    for (const [text, simple, tip] of [['Simple', true, 'Plain outlines, one line per harness'], ['Detailed', false, 'Board pictures, every wire and pin']]) { const b = pz.button(text, tip, () => opts.change({ simple })); b.setAttribute('aria-pressed', String(!!opts.simple === simple)); if (!!opts.simple === simple) b.classList.add('on'); bar.append(b); }
    if (view.sheets.length > 1) { const q = document.createElement('select'); q.setAttribute('aria-label', 'Sheet'); view.sheets.forEach((x, i) => q.append(new Option(x.title, i, false, x === sheet))); q.onchange = () => opts.change({ sheet: +q.value }); bar.append(q); }
    bar.append(...pz.buttons()); const q3 = pz.button('3D', 'Show or hide the small 3D view', () => opts.corner()); q3.setAttribute('data-corner', ''); bar.append(q3); host.replaceChildren(svg, bar);
    let placed = 0;
    /** See all of it, with the labels set for that size. Their size and the zoom depend on each other, so it settles in a few rounds. */
    const fit = () => {
      pz.fit(); if (!host.getBoundingClientRect().width) return null;
      for (let i = 0; i < 3; i++) { const fs = Math.min(26, Math.max(6, 12.5 / zoomed)); if (Math.abs(fs / placed - 1) < 0.04) break; const move = plan(fs, zoomed < 0.72, !opts.ends); if (move.size) return move; placed = fs; pz.fit(); }
      return null;
    };
    pz.setOnResize(() => fit());
    const move = fit(); if (move) return harness(host, view, { ...opts, ends: move }, onPick);
    return { fit, reveal: pz.reveal, has: (id) => L.has(id), pick: (kind, id) => pick(kind, id, false) };
  }
  /** The same path, moved sideways by `o`. */
  function beside(pts, o) {
    const dir = (a, b) => { const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return [-(b[1] - a[1]) / l, (b[0] - a[0]) / l]; };
    return pts.map((p, i) => { const a = i ? dir(pts[i - 1], p) : null; const b = i < pts.length - 1 ? dir(p, pts[i + 1]) : null; if (!a || !b) { const n = a || b; return [p[0] + n[0] * o, p[1] + n[1] * o]; } const k = 1 + a[0] * b[0] + a[1] * b[1]; return k < 0.2 ? [p[0] + a[0] * o, p[1] + a[1] * o] : [p[0] + ((a[0] + b[0]) * o) / k, p[1] + ((a[1] + b[1]) * o) / k]; });
  }

  const clip = (x, n) => (x.length > n ? `${x.slice(0, n - 1)}…` : x);
  const shade = (c) => (c === 'PE' ? '#2f9e4f' : INK[c] || INK.GRY);
  /** Every wire of a harness from pin to pin, with both plugs as they are numbered. */
  function wiremap(h) {
    const W1 = 360; const BW = 136; const row = 19; const left = h.plugs.filter((p) => p.end === 'a'); const right = h.plugs.filter((p) => p.end === 'b'); const at = new Map(); const g = s('g', {});
    const col = (list, side) => {
      let y = 0; const x = side ? W1 - BW : 0;
      for (const p of list) {
        const hdr = `${p.on}: ${p.name}`; const sub = p.part ? `${p.label}, ${p.part}` : p.label;
        g.append(
          s('text', { x: side ? W1 : 0, y: y + 12, class: 'h', 'text-anchor': side ? 'end' : 'start' }, clip(hdr, 22), s('title', {}, hdr)),
          s('text', { x: side ? W1 : 0, y: y + 26, class: 'q', 'text-anchor': side ? 'end' : 'start' }, clip(sub, 25), s('title', {}, sub)),
        ); y += 33;
        const used = new Map(p.pins.map((q) => [q.n, q])); const all = p.bare || p.count > 14 ? p.pins.map((q) => q.n) : Array.from({ length: p.count }, (_, i) => String(i + 1)); for (const q of p.pins) if (!all.includes(q.n)) all.push(q.n);
        g.append(s('rect', { x, y, width: BW, height: all.length * row + 6, rx: 6, class: 'c' }));
        for (const n of all) {
          const q = used.get(n); const cy = y + 3 + row / 2; const px = side ? x + 11 : x + BW - 11; const must = p.leave.includes(n);
          const sigFull = q ? q.signal || p.signals[n] || '' : must ? `leave empty${p.signals[n] ? `, ${p.signals[n]}` : ''}` : 'empty';
          g.append(
            s('circle', { cx: px, cy, r: 7.2, class: `p${q ? '' : ' e'}`, ...(q ? { style: `fill:${shade(q.color)}` } : {}) }),
            s('text', { x: px, y: cy + 3.6, class: 'n', 'text-anchor': 'middle', ...(q ? { style: `fill:${/^(WHT|YLW)$/.test(q.color) ? '#111' : '#fff'}` } : {}) }, clip(n, 3)),
            s('text', { x: side ? x + 24 : x + BW - 24, y: cy + 4, class: q ? 't' : must ? 'm' : 'q', 'text-anchor': side ? 'start' : 'end' }, clip(sigFull, 14), s('title', {}, sigFull)),
          );
          at.set(`${p.end}/${p.device}/${p.ports.join('|')}/${n}`, [side ? x + 3 : x + BW - 3, cy]); y += row;
        }
        y += 16;
      }
      return y;
    };
    const H1 = Math.max(col(left, 0), col(right, 1), 40); const key = (e, v) => { const q = String(v || '').split('.'); return `${e}/${q[0]}/${q[1]}/${q[2]}`; };
    for (const w of h.pins) { const a = at.get(key('a', w.a)); const b = at.get(key('b', w.b)); if (!a || !b) continue; const d = `M${a}C${a[0] + 34} ${a[1]} ${b[0] - 34} ${b[1]} ${b}`; g.prepend(s('path', { d, class: 'o' }), s('path', { d, style: `stroke:${shade(w.color)}`, class: 'w' }), ...(w.color === 'PE' ? [s('path', { d, style: 'stroke:#f2d21b;stroke-dasharray:5 5', class: 'w' })] : [])); }
    // the outlines were put first, so keep every color above them
    const o = [...g.querySelectorAll('.o')]; g.prepend(...o);
    return s('svg', { class: 'wmap', viewBox: `0 0 ${W1} ${H1}`, role: 'img', 'aria-label': `${h.id}, pin to pin` }, g);
  }
  /** A plug seen from the side the wires go in, so it matches what you hold while crimping. */
  function face(p) {
    if (p.bare || p.count < 2 || p.count > 24) return null; const c = 24; const per = p.rows === 2 ? Math.ceil(p.count / 2) : p.count; const w = per * c + 12; const h = (p.rows === 2 ? 2 : 1) * c + 12; const g = s('g', {}); const used = new Map(p.pins.map((q) => [q.n, q]));
    const top = p.latch === 'top' ? 9 : 0; g.append(s('rect', { x: 1, y: top + 1, width: w - 2, height: h - 2, rx: 4, class: 'c' })); if (p.latch) g.append(s('rect', { x: w / 2 - 14, y: p.latch === 'top' ? 1 : top + h - 1, width: 28, height: 8, rx: 2, class: 'c' }));
    for (let i = 0; i < p.count; i++) { const n = String(i + 1); const r = p.rows === 2 ? Math.floor(i / per) : 0; const k = p.rows === 2 ? i % per : i; const x = 6 + k * c; const y = top + 6 + r * c; const q = used.get(n); g.append(s('rect', { x: x + 2, y: y + 2, width: c - 4, height: c - 4, rx: 3, class: `v${q ? '' : ' e'}`, ...(q ? { style: `fill:${shade(q.color)}` } : {}) }), s('text', { x: x + c / 2, y: y + c / 2 + 4, 'text-anchor': 'middle', class: 'n', ...(q ? { style: `fill:${/^(WHT|YLW)$/.test(q.color) ? '#111' : '#fff'}` } : {}) }, n)); }
    if (p.rows === 1) g.append(s('path', { d: `M12 ${top + h + 9}l6 -7l6 7z`, class: 'k' }));
    const hh = h + (p.latch ? 9 : 0) + (p.rows === 1 ? 11 : 1); return s('svg', { class: 'pface', viewBox: `0 0 ${w} ${hh}`, width: w, height: hh, role: 'img', 'aria-label': `${p.label} with ${p.count} pins, seen from the wire side` }, g);
  }

  /** Draw a diagram into `host`. `onPick(kind, item)` gets what was clicked, or nulls for the background. */
  function diagram(host, view, onPick) {
    const g = layout(view);
    const vals = (view.values && view.values.items) || {};
    const root = s('g', {});
    const defs = s('defs', {});
    const svg = s('svg', { class: 'vw', role: 'group', 'aria-label': view.title }, defs, root);
    const under = s('g', {}); const over = s('g', {}); root.append(under, over);
    const L = new Map(); const N = new Map();
    const act = (n, label, run) => { n.setAttribute('tabindex', '0'); n.setAttribute('role', 'button'); n.setAttribute('aria-label', label); n.addEventListener('click', (e) => { e.stopPropagation(); if (!view1.moved()) run(); }); n.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(); } }); };
    for (const l of g.links) {
      const d = curve(l); const n = s('g', { class: 'vwL' });
      const colors = l.colors.length ? l.colors : ['GRY']; const w = colors.length > 1 ? 2.6 : 3.4; const all = colors.length * w;
      n.append(s('path', { class: 'hit', d }), s('path', { class: 'glow', d, 'stroke-width': all + 9 }), s('path', { class: 'edge', d, 'stroke-width': all + 1.8 }));
      colors.forEach((c, i) => n.append(s('path', { class: 'ln', d, stroke: INK[c] || INK.GRY, 'stroke-width': w, transform: `translate(0 ${(i - (colors.length - 1) / 2) * w})` })));
      const v = vals[l.id]; const [x, y] = l.back && !l.loop ? l.pts[l.pts.length - 1] : l.pts[0];
      const t = s('text', { x: x + (l.back && !l.loop ? -8 : 8), y: y - all / 2 - 4, 'text-anchor': l.back && !l.loop ? 'end' : 'start', class: 'nm' }, cut(l.label || l.id, 21) + (l.count ? ` ${l.count}` : ''));
      n.append(t);
      if (v && v.text) { const [vx, vy] = l.back && !l.loop ? l.pts[0] : l.pts[l.pts.length - 1]; n.append(s('text', { x: vx - 8, y: vy - all / 2 - 4, 'text-anchor': 'end', class: v.state === 'bad' || v.state === 'warn' ? v.state : '' }, cut(String(v.text), 12))); }
      const fn = (view.nodes || []).find((q) => q.id === l.from);
      const tn = (view.nodes || []).find((q) => q.id === l.to);
      act(n, `${l.label || l.id}, from ${(fn && fn.label) || l.from} to ${(tn && tn.label) || l.to}`, () => pick('link', l.id, true));
      under.append(n); L.set(l.id, [n, l]);
    }
    g.nodes.forEach((b, ni) => {
      const v = vals[b.id];
      const clipId = `vwc_${ni}_${Math.round(b.h)}`;
      defs.append(s('clipPath', { id: clipId }, s('rect', { x: 4, y: 0, width: W - 8, height: b.h, rx: 6 })));
      const n = s('g', { class: `vwN${v && v.state === 'bad' ? ' bad' : ''}`, transform: `translate(${b.x} ${b.y})` });
      n.append(s('rect', { width: W, height: b.h, rx: 9 }));
      if (GLYPH[b.symbol]) n.append(s('path', { class: 'g', d: GLYPH[b.symbol], transform: 'translate(12 11)' }));
      const tx = GLYPH[b.symbol] ? 44 : 14;
      const bodyG = s('g', { 'clip-path': `url(#${clipId})` });
      bodyG.append(s('text', { class: 't', x: tx, y: 28 }, cut(b.label, (GLYPH[b.symbol] ? 17 : 21) - (b.count ? b.count.length + 1 : 0)) + (b.count ? ` ${b.count}` : '')));
      if (b.note) bodyG.append(s('text', { class: 's', x: 14, y: 50 }, cut(b.note, 25)));
      if (v && v.text) bodyG.append(s('text', { class: `v ${v.state || ''}`, x: W / 2, y: b.h - 13, 'text-anchor': 'middle' }, cut(String(v.text), 24)));
      n.append(s('title', {}, [b.label, b.note].filter(Boolean).join('. ')), bodyG);
      act(n, b.label, () => pick('node', b.id, true));
      over.append(n); N.set(b.id, [n, b]);
    });
    let on = '';
    function pick(kind, id, tell) {
      if (tell && on === `${kind}:${id}`) { kind = null; id = null; }
      on = kind ? `${kind}:${id}` : '';
      for (const [n] of [...L.values(), ...N.values()]) n.classList.remove('on');
      const hit = kind === 'link' ? L.get(id) : kind === 'node' ? N.get(id) : null;
      svg.classList.toggle('pick', !!hit);
      if (hit) {
        hit[0].classList.add('on');
        for (const [k, [n, l]] of L) if (kind === 'node' ? l.from === id || l.to === id : k === id) { n.classList.add('on'); const nf = N.get(l.from); const nt = N.get(l.to); if (nf) nf[0].classList.add('on'); if (nt) nt[0].classList.add('on'); }
      }
      if (tell) onPick(hit ? kind : null, hit ? id : null);
    }
    const view1 = panzoom(host, svg, root, () => { if (!g.nodes.length) return [0, 0, W, 100]; const x1 = Math.max(...g.nodes.map((n) => n.x)) + W; const y0 = Math.min(...g.nodes.map((n) => n.y), ...g.links.flatMap((l) => l.pts.map((p) => p[1] - 20))); return [0, y0, x1, Math.max(...g.nodes.map((n) => n.y + n.h))]; }, 1.15);
    svg.addEventListener('click', () => { if (!view1.moved() && on) pick(null, null, true); });
    const bar = document.createElement('div'); bar.className = 'vwBar'; bar.append(...view1.buttons());
    host.replaceChildren(svg, bar);
    view1.fit();
    return { fit: view1.fit, reveal: view1.reveal, pick: (kind, id) => pick(kind, id, false) };
  }

  window.__VERIMENT_VIEWS__ = { wiremap, face, CSS, INK, JACKET, diagram, harness, layout, SYMBOLS: Object.keys(GLYPH) };
})();
