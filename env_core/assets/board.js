/* A circuit board, three ways: its layers, its parts in 3D, and its schematic. What you pick in one is lit in all of them. */
(() => {
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, fn, cls) => { const b = el('button', cls || '', text); b.type = 'button'; b.onclick = fn; return b; };
  const CSS = `.vmB{position:absolute;inset:0;isolation:isolate;--k0:light-dark(#c2342f,#d8514b);--k1:light-dark(#5b8f22,#8cc152);--k2:light-dark(#b8741a,#e0983a);--k3:light-dark(#7d4fc0,#a77de6);--k4:light-dark(#0f8b8d,#38b6b8);--k9:light-dark(#2d62b8,#5b8fe0);--bd:light-dark(#dfe5df,#232a27);--bdl:light-dark(#8a938c,#5d6863);--silk:light-dark(#50565d,#cfd3d8);--padt:light-dark(#fff,#111);--wire:light-dark(#1d7540,#5fd08a);--sym:light-dark(#8f2b24,#e08a80);--symf:light-dark(#fdf6df,#2a2820);font-size:13px}
.vmB canvas,.vmB .v3{position:absolute;inset:0;width:100%;height:100%;touch-action:none;outline:0}.vmB canvas:focus-visible{box-shadow:inset 0 0 0 2px var(--accent)}.vmB .v3[hidden]{display:none}
.vmB .bar{position:absolute;left:12px;top:12px;display:flex;flex-wrap:wrap;gap:8px;max-width:calc(100% - 330px);z-index:6;pointer-events:none}.vmB .bar>*{pointer-events:auto}
.vmB .grp{display:flex;border:1px solid var(--line);border-radius:8px;background:var(--glass);overflow:hidden}.vmB .grp button,.vmB .one{border:0;background:none;color:var(--ink);padding:0 11px;min-height:34px;font:inherit;font-size:13px;white-space:nowrap}.vmB .one{border:1px solid var(--line);border-radius:8px;background:var(--glass)}.vmB .grp button+button{border-left:1px solid var(--line)}.vmB .bar button:hover{background:var(--raise)}.vmB .bar button.on{background:var(--pick);color:var(--link);font-weight:600}
.vmB input[type=search]{min-height:34px;width:150px;border:1px solid var(--line);border-radius:8px;background:var(--glass);color:var(--ink);padding:0 10px;font:inherit}
.vmB .lay{display:inline-flex;align-items:center;gap:8px;font-weight:600}.vmB .lay i{width:11px;height:11px;border-radius:3px}.vmB .pop{position:absolute;left:12px;top:58px;z-index:8;border:1px solid var(--line);border-radius:10px;background:var(--panel);padding:6px;min-width:220px;max-height:60%;overflow:auto;box-shadow:0 8px 24px rgba(0,0,0,.18)}.vmB .pop button{display:flex;align-items:center;gap:9px;width:100%;border:0;background:none;color:var(--ink);text-align:left;padding:8px 9px;border-radius:6px;font:inherit}.vmB .pop button:hover,.vmB .pop button.cur{background:var(--raise)}.vmB .pop button[aria-pressed=false]{color:var(--ink3)}.vmB .pop button[aria-pressed=false] i{opacity:.2}.vmB .pop i{width:12px;height:12px;border-radius:3px;flex-shrink:0}.vmB .pop small{margin-left:auto;color:var(--ink3);font-size:12px}
.vmB .tip{position:absolute;left:12px;bottom:12px;z-index:6;background:var(--glass);border:1px solid var(--line);border-radius:7px;padding:5px 10px;color:var(--ink2);pointer-events:none;max-width:calc(100% - 24px);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.vmB .tip:empty{display:none}
.vmB .leg{position:absolute;right:14px;bottom:14px;z-index:6;background:var(--glass);border:1px solid var(--line);border-radius:8px;padding:9px 12px;color:var(--ink2)}.vmB .leg .ramp{height:9px;border-radius:4px;width:170px;margin:6px 0 4px}.vmB .leg .r{display:flex;justify-content:space-between;font-variant-numeric:tabular-nums}.vmB .leg input[type=range]{width:180px;accent-color:var(--accent);display:block;margin:6px 0}
.vmB .wait{position:absolute;inset:0;display:grid;place-content:center;color:var(--ink2);text-align:center}
.bdT{width:100%;border-collapse:collapse;font-size:13px}.bdT td,.bdT th{padding:5px 6px 5px 0;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}.bdT th{color:var(--ink3);font-weight:600}.bdT td:first-child{font-variant-numeric:tabular-nums;color:var(--ink3)}.bdT button,.bdL button{border:0;background:none;color:var(--link);padding:0;font:inherit;text-align:left;cursor:pointer;overflow-wrap:anywhere}.bdL{display:flex;flex-wrap:wrap;gap:4px 12px}.bdF{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;margin:10px 0 0;font-size:13.5px}.bdF dt{color:var(--ink3)}.bdF dd{margin:0}
@media(max-width:700px){.vmB .bar{max-width:calc(100% - 104px);flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;pointer-events:auto;border-radius:8px}.vmB .bar>*{flex-shrink:0}.vmB input[type=search]{width:110px}.vmB .leg{bottom:62px}}`;
  const mm = (v, n = 1) => `${(+v).toFixed(n).replace(/\.0+$/, '')} mm`;
  const SOURCE = { kicad: "KiCad's 3D model", drawn: 'Simple shape, height from its data sheet', estimate: 'Simple shape with a typical height. Check it before you rely on it' };
  const SAY = { input: 'in', output: 'out', bidirectional: 'in and out', tri_state: 'three-state', passive: '', power_in: 'power in', power_out: 'power out', open_collector: 'open collector', open_emitter: 'open emitter', no_connect: 'not connected', free: '', unspecified: '' };

  /** Pan, zoom and touch for a canvas. World units are millimetres. */
  function board2d(canvas, draw, hooks) {
    const g = canvas.getContext('2d'); const v = { k: 4, x: 0, y: 0, flip: false }; let W = 0; let H = 0; let due = 0; const fingers = new Map(); let moved = 0; let pinch = null;
    const paint = () => { due = 0; const r = Math.min(window.devicePixelRatio || 1, 2); W = canvas.clientWidth; H = canvas.clientHeight; if (!W || !H) return; if (canvas.width !== Math.round(W * r) || canvas.height !== Math.round(H * r)) { canvas.width = Math.round(W * r); canvas.height = Math.round(H * r); } g.setTransform(r, 0, 0, r, 0, 0); g.clearRect(0, 0, W, H); draw(g, v, W, H, r); };
    const ask = () => { if (!due) due = requestAnimationFrame(paint); };
    const to = (px, py) => [(v.flip ? v.x - px : px - v.x) / v.k, (py - v.y) / v.k];
    const at = (x, y) => [v.flip ? v.x - x * v.k : v.x + x * v.k, v.y + y * v.k];
    const zoom = (f, px, py) => { const [x, y] = to(px, py); v.k = Math.min(400, Math.max(0.3, v.k * f)); v.x = v.flip ? px + x * v.k : px - x * v.k; v.y = py - y * v.k; ask(); };
    const fit = (b, pad = 40, most = 60) => { W = canvas.clientWidth; H = canvas.clientHeight; if (!W || !H) return; const top = 54; const side = hooks.inset(); const w = W - side; v.k = Math.min(most, (w - 2 * pad) / Math.max(1, b[2] - b[0]), (H - top - 1.4 * pad) / Math.max(1, b[3] - b[1])); const cx = (b[0] + b[2]) / 2; v.x = v.flip ? w / 2 + cx * v.k : w / 2 - cx * v.k; v.y = top + (H - top) / 2 - ((b[1] + b[3]) / 2) * v.k; ask(); };
    const spot = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    canvas.addEventListener('wheel', (e) => { e.preventDefault(); zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016)), ...spot(e)); }, { passive: false });
    canvas.addEventListener('pointerdown', (e) => { canvas.setPointerCapture(e.pointerId); fingers.set(e.pointerId, spot(e)); moved = fingers.size > 1 ? 99 : 0; pinch = null; });
    canvas.addEventListener('pointermove', (e) => {
      const p = spot(e); const was = fingers.get(e.pointerId);
      if (!was) { hooks.hover(...to(...p), v); return; }
      fingers.set(e.pointerId, p);
      if (fingers.size === 2) { const [a, b] = [...fingers.values()]; const d = Math.hypot(a[0] - b[0], a[1] - b[1]); const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]; if (pinch) { v.x += m[0] - pinch.m[0]; v.y += m[1] - pinch.m[1]; zoom(d / pinch.d, ...m); } pinch = { d, m }; return; }
      moved += Math.abs(p[0] - was[0]) + Math.abs(p[1] - was[1]);
      if (moved > 4) { v.x += p[0] - was[0]; v.y += p[1] - was[1]; ask(); }
    });
    const up = (e) => { if (fingers.delete(e.pointerId) && moved <= 4 && e.type === 'pointerup' && e.button === 0) hooks.click(...to(...spot(e)), v); };
    canvas.addEventListener('pointerup', up); canvas.addEventListener('pointercancel', up); canvas.addEventListener('pointerleave', () => hooks.hover(null));
    canvas.tabIndex = 0; canvas.addEventListener('keydown', (e) => { const s = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key]; if (s) { v.x += s[0]; v.y += s[1]; ask(); e.preventDefault(); } else if (e.key === '+' || e.key === '=') zoom(1.3, W / 2, H / 2); else if (e.key === '-') zoom(1 / 1.3, W / 2, H / 2); });
    const ro = new ResizeObserver(() => { hooks.size(); ask(); }); ro.observe(canvas);
    return { v, ask, fit, to, at, stop: () => ro.disconnect() };
  }

  const ring = (p, r) => { for (let i = 0; i < r.length; i += 2) if (i) p.lineTo(r[i], r[i + 1]); else p.moveTo(r[0], r[1]); p.closePath(); };
  const within = (r, x, y) => { let c = false; for (let i = 0, j = r.length - 2; i < r.length; j = i, i += 2) if ((r[i + 1] > y) !== (r[j + 1] > y) && x < ((r[j] - r[i]) * (y - r[i + 1])) / (r[j + 1] - r[i + 1]) + r[i]) c = !c; return c; };
  const inside = (rs, x, y) => rs.reduce((c, r) => c !== within(r, x, y), false);
  const near = (x, y, a, b, c, d) => { const l = (c - a) ** 2 + (d - b) ** 2; const t = l ? Math.max(0, Math.min(1, ((x - a) * (c - a) + (y - b) * (d - b)) / l)) : 0; return Math.hypot(x - a - t * (c - a), y - b - t * (d - b)); };

  function make(box, d, api) {
    const root = el('div', 'vmB'); root.append(el('style', '', CSS));
    const c2 = el('canvas'); c2.setAttribute('aria-label', `${d.name.replace(/_/g, ' ')}, circuit board`); const v3 = el('div', 'v3'); v3.hidden = true;
    const bar = el('div', 'bar'); const tip = el('div', 'tip'); const leg = el('div', 'leg'); leg.hidden = true; root.append(c2, v3, bar, tip, leg); box.append(root);
    const parts = new Map(d.parts.map((p) => [p.ref, p])); const nets = new Map(d.nets.map((n) => [n.name, n]));
    const first = d.layers[0]; const last = d.layers[d.layers.length - 1];
    const st = { mode: 'board', kind: '', id: '', pin: '', top: true, layer: first, on: new Set([...d.layers, 'print', 'parts', 'checks']), sheet: 0, tool: '', pts: [], show3: { rooms: false, heat: false, sink: false }, lid: 0, cut: 0 };
    const ink = {}; const colors = () => { const q = getComputedStyle(root); const probe = el('i'); root.append(probe); for (const k of ['k0', 'k1', 'k2', 'k3', 'k4', 'k9', 'bd', 'bdl', 'silk', 'padt', 'wire', 'sym', 'symf', 'ink', 'ink2', 'ink3', 'accent', 'view', 'panel', 'line', 'bad', 'warn']) { probe.style.color = `var(--${k})`; ink[k] = getComputedStyle(probe).color; } probe.remove(); ink.font = q.fontFamily; };
    const tone = (ly) => (ly === first ? ink.k0 : ly === last ? ink.k9 : ink[`k${1 + ((d.layers.indexOf(ly) - 1) % 4)}`]);

    // --- Paths, made once -------------------------------------------------------
    const shapes = {};
    for (const ly of d.layers) {
      const q = d.draw[ly]; const s = { zones: new Path2D(), pads: new Path2D(), tracks: new Map() };
      for (const [, rs] of q.zones) rs.forEach((r) => ring(s.zones, r));
      for (const [, , , , rs] of q.pads) rs.forEach((r) => ring(s.pads, r));
      for (const [, w, ...p] of q.tracks) { if (!s.tracks.has(w)) s.tracks.set(w, new Path2D()); const t = s.tracks.get(w); t.moveTo(p[0], p[1]); for (let i = 2; i < p.length; i += 2) t.lineTo(p[i], p[i + 1]); }
      shapes[ly] = s;
    }
    const flat = (rs) => { const p = new Path2D(); rs.forEach((r) => ring(p, r)); return p; };
    const edge = flat(d.outline); const silk = { F: flat(d.side.F.silk), B: flat(d.side.B.silk) };
    const viaP = new Path2D(); for (const [, x, y, s] of d.vias) { viaP.moveTo(x + s / 2, y); viaP.arc(x, y, s / 2, 0, 7); }
    const holeP = new Path2D(); for (const [w, a, b, c, e] of d.holes) if (Math.hypot(c - a, e - b) < 1e-3) { holeP.moveTo(a + w / 2, b); holeP.arc(a, b, w / 2, 0, 7); }
    const slots = d.holes.filter(([, a, b, c, e]) => Math.hypot(c - a, e - b) >= 1e-3);
    const lit = new Map();
    /** All the copper of one net, per layer. */
    function netPath(n) {
      if (lit.has(n)) return lit.get(n);
      const out = new Map();
      for (const ly of d.layers) { const q = d.draw[ly]; const fill = new Path2D(); const zone = new Path2D(); for (const z of q.zones) if (z[0] === n) z[1].forEach((r) => ring(zone, r)); for (const p of q.pads) if (p[0] === n) p[4].forEach((r) => ring(fill, r)); out.set(ly, { fill, zone, tracks: q.tracks.filter((t) => t[0] === n) }); }
      lit.set(n, out); if (lit.size > 12) lit.delete(lit.keys().next().value); return out;
    }
    const chosen = () => (st.kind === 'net' ? [st.id] : st.kind === 'pin' ? [st.net] : []);

    // --- The board --------------------------------------------------------------
    function line(g, t) { g.beginPath(); g.moveTo(t[2], t[3]); for (let i = 4; i < t.length; i += 2) g.lineTo(t[i], t[i + 1]); g.lineWidth = t[1]; g.stroke(); }
    function drawBoard(g, v, W, H, r) {
      const f = v.flip ? -1 : 1; const side = v.flip ? 'B' : 'F'; const sel = chosen(); const dim = sel.length || st.kind === 'part' ? 0.32 : 1;
      const world = () => g.setTransform(r * v.k * f, 0, 0, r * v.k, r * v.x, r * v.y); const page = () => g.setTransform(r, 0, 0, r, 0, 0);
      world(); g.fillStyle = ink.bd; g.fill(edge, 'evenodd'); g.lineCap = 'round'; g.lineJoin = 'round';
      const order = [...d.layers].sort((a, b) => (a === st.layer) - (b === st.layer) || (v.flip ? d.layers.indexOf(a) - d.layers.indexOf(b) : d.layers.indexOf(b) - d.layers.indexOf(a)));
      for (const ly of order) {
        if (!st.on.has(ly)) continue; const s = shapes[ly]; const front = ly === st.layer; const a = (front ? 1 : 0.3) * dim; const c = tone(ly);
        g.fillStyle = c; g.strokeStyle = c; g.globalAlpha = a * 0.34; g.fill(s.zones, 'evenodd'); g.globalAlpha = a * 0.88; for (const [w, p] of s.tracks) { g.lineWidth = w; g.stroke(p); } g.globalAlpha = a; g.fill(s.pads, 'evenodd');
      }
      for (const n of sel) for (const ly of order) {
        if (!st.on.has(ly)) continue; const s = netPath(n).get(ly); const c = tone(ly); g.globalAlpha = ly === st.layer ? 1 : 0.75; g.fillStyle = c; g.strokeStyle = c; g.globalAlpha *= 0.55; g.fill(s.zone, 'evenodd'); g.globalAlpha = 1; s.tracks.forEach((t) => line(g, t)); g.fill(s.fill, 'evenodd');
        g.strokeStyle = ink.ink; g.lineWidth = 1.2 / v.k; g.globalAlpha = 0.8; g.stroke(s.fill);
      }
      g.globalAlpha = dim; g.fillStyle = ink.bdl; g.fill(viaP);
      for (const n of sel) { g.globalAlpha = 1; g.fillStyle = ink.ink; for (const q of d.vias) if (q[0] === n) { g.beginPath(); g.arc(q[1], q[2], q[3] / 2, 0, 7); g.fill(); } }
      g.globalAlpha = 1; g.fillStyle = ink.view; g.fill(holeP); g.strokeStyle = ink.view; for (const [w, a, b, c, e] of slots) line(g, [0, w, a, b, c, e]);
      if (st.on.has('print')) { g.globalAlpha = (st.on.has('parts') && v.k > 5 ? 0.28 : 0.9) * Math.max(dim, 0.6); g.fillStyle = ink.silk; g.fill(silk[side], 'evenodd'); }
      g.globalAlpha = 1; g.strokeStyle = ink.bdl; g.lineWidth = 1.5 / v.k; g.stroke(edge);
      page();
      const lab = (t, x, y, px, c, w) => { g.font = `${w || 500} ${px}px ${ink.font}`; g.fillStyle = c; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(t, x, y); };
      const P = (x, y) => [v.flip ? v.x - x * v.k : v.x + x * v.k, v.y + y * v.k];
      const area = (p, fill, stroke, w) => { g.beginPath(); for (let i = 0; i < 8; i += 2) g[i ? 'lineTo' : 'moveTo'](...P(p.area[i], p.area[i + 1])); g.closePath(); if (fill) { g.fillStyle = fill; g.fill(); } if (stroke) { g.strokeStyle = stroke; g.lineWidth = w; g.stroke(); } };
      if (st.kind === 'part' && parts.has(st.id)) { const p = parts.get(st.id); g.globalAlpha = 0.16; area(p, ink.accent); g.globalAlpha = 1; area(p, null, ink.accent, 2); { const ly = p.side === 'top' ? first : last; world(); g.fillStyle = tone(ly); for (const q of d.draw[ly].pads) if (q[1].slice(0, q[1].lastIndexOf('.')) === p.ref) { const z = new Path2D(); q[4].forEach((e) => ring(z, e)); g.fill(z, 'evenodd'); } page(); } }
      // Names on the pads once there is room for them, as in a board editor
      if (v.k > 9 && st.on.has(st.layer)) for (const q of d.draw[st.layer].pads) {
        const [x, y] = P(q[2], q[3]); if (x < -60 || y < -60 || x > W + 60 || y > H + 60) continue;
        const r0 = q[4][0]; if (!r0) continue; let a = 1e9; let b = -1e9; let c = 1e9; let e = -1e9; for (let i = 0; i < r0.length; i += 2) { a = Math.min(a, r0[i]); b = Math.max(b, r0[i]); c = Math.min(c, r0[i + 1]); e = Math.max(e, r0[i + 1]); }
        const w = (b - a) * v.k; const h = (e - c) * v.k; const cx = P((a + b) / 2, (c + e) / 2); const num = q[1].slice(q[1].lastIndexOf('.') + 1); if (Math.min(w, h) < 12 || !num) continue; const two2 = (parts.get(q[1].slice(0, q[1].lastIndexOf('.'))) || { pins: [] }).pins.length < 3; if (two2 && Math.min(w, h) < 26) continue;
        const two = q[0] && h > 26 && w > 34; const px = Math.min(15, h * (two ? 0.34 : 0.62), (w * 1.5) / Math.max(1, num.length)); if (px < 8) continue; g.globalAlpha = sel.length && !sel.includes(q[0]) ? 0.4 : 1;
        lab(num, cx[0], cx[1] - (two ? px * 0.6 : 0), px, ink.padt, 700); if (two) { const s = Math.min(px, (w * 1.6) / q[0].length); if (s >= 7) lab(q[0], cx[0], cx[1] + px * 0.65, s, ink.padt); } g.globalAlpha = 1;
      }
      if (st.on.has('parts') && v.k > 5) for (const p of d.parts) {
        if ((p.side === 'bottom') !== v.flip || !p.pins.length) continue; const [x, y] = P((p.area[0] + p.area[4]) / 2, (p.area[1] + p.area[5]) / 2); if (x < 0 || y < 0 || x > W || y > H) continue;
        const w = Math.abs(p.area[4] - p.area[0]) * v.k; const h = Math.abs(p.area[5] - p.area[1]) * v.k; const px = Math.min(14, Math.max(w, h) / (p.ref.length * 0.62)); if (px < 8.5) continue;
        const [mx, my] = [(p.area[0] + p.area[4]) / 2, (p.area[1] + p.area[5]) / 2]; const over = p.pins.length > 2 && d.draw[p.side === 'top' ? first : last].pads.some((q) => Math.abs(q[2] - mx) < 12 && inside(q[4], mx, my)); g.save(); g.translate(x, over ? y - h / 2 - px * 0.8 : y); if (!over && h > w * 1.3) g.rotate(-Math.PI / 2); g.globalAlpha = sel.length ? 0.45 : 1; g.lineWidth = 3.5; g.strokeStyle = ink.bd; g.font = `650 ${px}px ${ink.font}`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.strokeText(p.ref, 0, 0); g.fillStyle = st.id === p.ref ? ink.accent : ink.ink; g.fillText(p.ref, 0, 0); g.restore();
      }
      if (st.on.has('checks')) for (const q of d.issues) if (q.at) { const [x, y] = P(...q.at); g.beginPath(); g.arc(x, y, 9, 0, 7); g.lineWidth = 2.5; g.strokeStyle = q.bad ? ink.bad : ink.warn; g.stroke(); }
      if (st.tool === 'measure') ruler(g, P);
    }
    function ruler(g, P) {
      const l = [...st.pts, ...(st.pts.length === 1 && st.hover ? [st.hover] : [])]; g.fillStyle = ink.accent; g.strokeStyle = ink.accent; g.lineWidth = 2;
      const q = l.map((p) => P(...p)); for (const [x, y] of q) { g.beginPath(); g.arc(x, y, 4, 0, 7); g.fill(); }
      if (q.length === 2) { g.beginPath(); g.moveTo(...q[0]); g.lineTo(...q[1]); g.stroke(); const [a, b] = l; const t = `${Math.hypot(b[0] - a[0], b[1] - a[1]).toFixed(2)} mm   (${Math.abs(b[0] - a[0]).toFixed(2)} × ${Math.abs(b[1] - a[1]).toFixed(2)})`; g.font = `650 13px ${ink.font}`; const w = g.measureText(t).width + 16; const x = (q[0][0] + q[1][0]) / 2; const y = (q[0][1] + q[1][1]) / 2 - 18; g.fillStyle = ink.panel; g.fillRect(x - w / 2, y - 12, w, 24); g.strokeStyle = ink.line; g.lineWidth = 1; g.strokeRect(x - w / 2, y - 12, w, 24); g.fillStyle = ink.ink; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(t, x, y); }
    }
    const partAt = (x, y, bottom) => d.parts.filter((p) => (p.side === 'bottom') === bottom && within(p.area, x, y)).sort((a, b) => Math.abs((a.area[4] - a.area[0]) * (a.area[5] - a.area[1])) - Math.abs((b.area[4] - b.area[0]) * (b.area[5] - b.area[1])));
    /** What is under the pointer, nearest first. */
    function underBoard(x, y, v) {
      const out = []; const slop = 3 / v.k; const order = [st.layer, ...d.layers.filter((l) => l !== st.layer)].filter((l) => st.on.has(l));
      for (const ly of order) for (const q of d.draw[ly].pads) if (Math.abs(q[2] - x) < 30 && inside(q[4], x, y)) out.push({ kind: 'pin', id: q[1], net: q[0] });
      for (const q of d.vias) if (Math.hypot(q[1] - x, q[2] - y) < q[3] / 2 + slop && q[0]) out.push({ kind: 'net', id: q[0], what: 'via' });
      const pp = partAt(x, y, v.flip); const small = pp[0] && !out.length;
      if (small) out.push({ kind: 'part', id: pp[0].ref });
      for (const ly of order) for (const t of d.draw[ly].tracks) if (t[0]) for (let i = 2; i + 3 < t.length; i += 2) if (near(x, y, t[i], t[i + 1], t[i + 2], t[i + 3]) < t[1] / 2 + slop) { out.push({ kind: 'net', id: t[0], what: `${t[1]} mm track on ${ly}` }); break; }
      if (!small) for (const p of pp) out.push({ kind: 'part', id: p.ref });
      for (const ly of order.slice(0, 1)) for (const z of d.draw[ly].zones) if (z[0] && inside(z[1], x, y)) out.push({ kind: 'net', id: z[0], what: `area on ${ly}` });
      return out.filter((o, i) => out.findIndex((q) => q.kind === o.kind && q.id === o.id) === i);
    }
    function snap(x, y, v) {
      let best = [9 / v.k, null]; const near1 = (a, b) => { const e = Math.hypot(a - x, b - y); if (e < best[0]) best = [e, [a, b]]; };
      for (const ly of [first, last]) for (const q of d.draw[ly].pads) near1(q[2], q[3]); for (const q of d.vias) near1(q[1], q[2]); for (const h of d.holes) near1((h[1] + h[3]) / 2, (h[2] + h[4]) / 2); for (const r of d.outline) for (let i = 0; i < r.length; i += 2) near1(r[i], r[i + 1]); for (const p of d.parts) for (let i = 0; i < 8; i += 2) near1(p.area[i], p.area[i + 1]);
      return best[1] || [x, y];
    }

    // --- The schematic ----------------------------------------------------------
    const sheets = (d.schematic && d.schematic.sheets) || [];
    for (const s of sheets) for (const q of s.items) if (q[0] === 'S' || q[0] === 'P') { let b = [1e9, 1e9, -1e9, -1e9]; const add = (x, y) => { b = [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)]; }; for (const m of q[2]) if (m[0] === 'p') for (let i = 0; i < m[3].length; i += 2) add(m[3][i], m[3][i + 1]); else if (m[0] === 'n') { add(m[4], m[5]); } q.box = b; }
    function drawSheet(g, v, W, H, r) {
      const s = sheets[st.sheet]; if (!s) return; const sel = chosen(); const quiet = sel.length || st.kind === 'part'; const f = (on) => { g.globalAlpha = quiet && !on ? 0.35 : 1; };
      g.setTransform(r * v.k, 0, 0, r * v.k, r * v.x, r * v.y); g.lineCap = 'round'; g.lineJoin = 'round';
      const say = (t, x, y, a, size, c, just, w) => { const px = size * v.k; if (px < 3.2 || !t) return; g.save(); g.translate(x, y); if (a % 180) g.rotate(-Math.PI / 2); g.scale(1 / v.k, 1 / v.k); g.font = `${w || 450} ${px * 1.12}px ${ink.font}`; g.fillStyle = c; g.textAlign = just === 'l' ? 'left' : just === 'r' ? 'right' : 'center'; g.textBaseline = 'middle'; String(t).split(/\\n|\n/).forEach((l, i, all) => g.fillText(l, 0, (i - (all.length - 1) / 2) * px * 1.5)); g.restore(); };
      const ln = (a, b, c, e) => { g.beginPath(); g.moveTo(a, b); g.lineTo(c, e); g.stroke(); };
      const body = (m, power) => { for (const q of m) if (q[0] === 'p') { const p = new Path2D(); for (let i = 0; i < q[3].length; i += 2) p[i ? 'lineTo' : 'moveTo'](q[3][i], q[3][i + 1]); if (q[2]) p.closePath(); if (q[1]) { g.fillStyle = q[1] === 2 ? ink.sym : ink.symf; g.fill(p); } g.lineWidth = 0.2; g.strokeStyle = power ? ink.ink2 : ink.sym; g.stroke(p); } };
      for (const q of s.items) if (q[0] === 'w' || q[0] === 'b') { const on = sel.includes(q[1]); f(on); g.strokeStyle = on ? ink.accent : ink.wire; g.lineWidth = on ? 0.55 : q[0] === 'b' ? 0.5 : 0.22; ln(q[2], q[3], q[4], q[5]); }
      for (const q of s.items) {
        if (q[0] === 'S') {
          const on = st.kind === 'part' && st.id === q[1]; f(on || q[2].some((m) => m[0] === 'n' && sel.includes(m[1])));
          if (on) { g.fillStyle = ink.accent; const a = g.globalAlpha; g.globalAlpha = 0.14; g.fillRect(q.box[0] - 1.5, q.box[1] - 1.5, q.box[2] - q.box[0] + 3, q.box[3] - q.box[1] + 3); g.globalAlpha = a; }
          body(q[2]);
          for (const m of q[2]) if (m[0] === 'n') { const hot = sel.includes(m[1]); g.strokeStyle = hot ? ink.accent : ink.sym; g.lineWidth = hot ? 0.45 : 0.2; ln(m[2], m[3], m[4], m[5]); const flatPin = Math.abs(m[2] - m[4]) > Math.abs(m[3] - m[5]); const right = flatPin ? m[8] > m[2] : m[9] < m[3]; say(m[6], m[10] + (flatPin ? 0 : -0.8), m[11] - (flatPin ? 0.8 : 0), flatPin ? 0 : 90, 1.05, ink.ink3, 'c'); say(m[7], m[8], m[9], flatPin ? 0 : 90, 1.2, ink.ink2, right ? 'l' : 'r'); } else if (m[0] === 't') say(m[4], m[1], m[2], m[3], m[6], ink.sym, 'c');
          for (const w of q[3]) say(w[4], w[1], w[2], w[3], w[6], w[0] === 'R' ? ink.ink : ink.ink2, w[5], w[0] === 'R' ? 650 : 450);
        } else if (q[0] === 'P') { const on = sel.includes(q[1]); f(on); body(q[2], true); for (const m of q[2]) if (m[0] === 'n') { g.strokeStyle = ink.ink2; g.lineWidth = 0.2; ln(m[2], m[3], m[4], m[5]); } for (const w of q[3]) say(w[4], w[1], w[2], w[3], w[6], on ? ink.accent : ink.ink2, 'c'); } else if (q[0] === 'j') { const on = sel.includes(q[1]); f(on); g.fillStyle = on ? ink.accent : ink.wire; g.beginPath(); g.arc(q[2], q[3], 0.45, 0, 7); g.fill(); } else if (q[0] === 'x') { f(false); g.strokeStyle = ink.ink3; g.lineWidth = 0.2; ln(q[2] - 0.6, q[3] - 0.6, q[2] + 0.6, q[3] + 0.6); ln(q[2] - 0.6, q[3] + 0.6, q[2] + 0.6, q[3] - 0.6); } else if ('lgh'.includes(q[0])) {
          const on = sel.includes(q[1]); f(on); const c = on ? ink.accent : q[0] === 'l' ? ink.ink : ink.k9; const z = q[7]; const dir = { 0: [1, 0], 90: [0, -1], 180: [-1, 0], 270: [0, 1] }[((q[4] % 360) + 360) % 360] || [1, 0]; const up = !!dir[1]; const back = dir[0] < 0 || dir[1] > 0; g.font = `450 100px ${ink.font}`; const len = (g.measureText(q[5]).width / 100) * z * 1.12;
          if (q[0] === 'l') say(q[5], q[2] + (up ? -z * 0.7 : 0), q[3] - (up ? 0 : z * 0.7), up ? 90 : 0, z, c, back ? 'r' : 'l'); else { const h = z * 0.95; const L = len + z * 1.9; g.save(); g.translate(q[2], q[3]); g.rotate(Math.atan2(dir[1], dir[0])); g.beginPath(); g.moveTo(0, 0); g.lineTo(h, -h); g.lineTo(L, -h); g.lineTo(L, h); g.lineTo(h, h); g.closePath(); g.fillStyle = ink.view; g.fill(); g.strokeStyle = c; g.lineWidth = 0.2; g.stroke(); g.restore(); say(q[5], q[2] + dir[0] * z * 1.35, q[3] + dir[1] * z * 1.35, up ? 90 : 0, z, c, back ? 'r' : 'l'); }
        } else if (q[0] === 't') { f(false); say(q[5], q[2], q[3], q[4], q[7], ink.ink2, 'l'); } else if (q[0] === 'B') { f(false); g.strokeStyle = ink.k9; g.lineWidth = 0.3; g.strokeRect(q[2], q[3], q[4], q[5]); say(q[1], q[2] + q[4] / 2, q[3] + q[5] / 2, 0, 2, ink.ink, 'c', 650); }
      }
      g.globalAlpha = 1;
    }
    function underSheet(x, y, v) {
      const s = sheets[st.sheet]; if (!s) return []; const slop = Math.max(0.5, 4 / v.k); const out = [];
      for (const q of s.items) if (q[0] === 'S') for (const m of q[2]) if (m[0] === 'n' && near(x, y, m[2], m[3], m[4], m[5]) < slop && m[1]) { const p = parts.get(q[1]); const pin = p && p.pins.find((k) => k.n === m[6]); out.push(pin ? { kind: 'pin', id: `${q[1]}.${m[6]}`, net: m[1] } : { kind: 'net', id: m[1] }); }
      for (const q of s.items) if (q[0] === 'w' && q[1] && near(x, y, q[2], q[3], q[4], q[5]) < slop) out.push({ kind: 'net', id: q[1] });
      for (const q of s.items) if ('lgh'.includes(q[0]) && q[1]) { const dir = { 0: [1, 0], 90: [0, -1], 180: [-1, 0], 270: [0, 1] }[((q[4] % 360) + 360) % 360] || [1, 0]; const L = (q[5].length + 2) * q[7] * 0.7; if (near(x, y, q[2], q[3], q[2] + dir[0] * L, q[3] + dir[1] * L) < q[7]) out.push({ kind: 'net', id: q[1] }); }
      for (const q of s.items) if (q[0] === 'S' && parts.has(q[1]) && x > q.box[0] - 0.5 && x < q.box[2] + 0.5 && y > q.box[1] - 0.5 && y < q.box[3] + 0.5) out.push({ kind: 'part', id: q[1] });
      for (const q of s.items) if (q[0] === 'P' && x > q.box[0] - 1 && x < q.box[2] + 1 && y > q.box[1] - 1 && y < q.box[3] + 1) out.push({ kind: 'net', id: q[1] });
      for (const q of s.items) if (q[0] === 'B' && x > q[2] && x < q[2] + q[4] && y > q[3] && y < q[3] + q[5]) out.push({ kind: 'sheet', id: q[1] });
      return out;
    }

    // --- Canvas, shared by the two flat views ------------------------------------
    const keep = {}; let first1 = true; let turn = 0; let lastSpot = '';
    const say = (o) => { if (!o) return ''; if (o.kind === 'part') { const p = parts.get(o.id); return `${p.ref}  ${p.value}  ${p.package}`; } if (o.kind === 'pin') { const [ref, n] = cutPin(o.id); const p = (parts.get(ref) || { pins: [] }).pins.find((q) => q.n === n) || {}; return `${ref} pin ${n}${p.name ? ` ${p.name}` : ''}${o.net ? `  ${o.net}` : ''}`; } return `${o.id}${o.what ? `  ${o.what}` : ''}`; };
    const cutPin = (id) => { const i = id.lastIndexOf('.'); return [id.slice(0, i), id.slice(i + 1)]; };
    const C = board2d(c2, (g, v, W, H, r) => (st.mode === 'schematic' ? drawSheet : drawBoard)(g, v, W, H, r), {
      inset: () => api.inset(),
      size: () => { if (first1 && c2.clientWidth) { first1 = false; fit(); } },
      hover: (x, y, v) => { if (x == null) { tip.textContent = ''; return; } if (st.tool === 'measure') { st.hover = snap(x, y, v); C.ask(); tip.textContent = `${st.hover[0].toFixed(2)}, ${st.hover[1].toFixed(2)} mm`; return; } const o = (st.mode === 'schematic' ? underSheet : underBoard)(x, y, v)[0]; tip.textContent = say(o) || (st.mode === 'board' ? `${x.toFixed(1)}, ${y.toFixed(1)} mm` : ''); c2.style.cursor = o ? 'pointer' : ''; },
      click: (x, y, v) => {
        shut();
        if (st.tool === 'measure') { if (st.pts.length > 1) st.pts = []; st.pts.push(snap(x, y, v)); C.ask(); return; }
        const l = (st.mode === 'schematic' ? underSheet : underBoard)(x, y, v); const key = l.map((o) => o.kind + o.id).join(); turn = key && key === lastSpot ? turn + 1 : 0; lastSpot = key; const o = l[turn % (l.length || 1)];
        if (o && o.kind === 'sheet') { const i = sheets.findIndex((s) => s.title === o.id); if (i >= 0) { st.sheet = i; tools(); fit(); } return; }
        pick(o ? o.kind : '', o ? o.id : '', o && o.net, true);
      },
    });
    function fit() { if (st.mode === '3d') { if (V) see('iso'); return; } if (st.mode === 'schematic') { if (sheets[st.sheet]) C.fit(sheets[st.sheet].box, 26); } else { C.v.flip = !st.top; C.fit([d.box[0], d.box[1], d.box[2], d.box[3]]); } }
    /** Bring what is picked into view. */
    function reveal() {
      if (st.mode === '3d') { if (st.kind === 'part') toward(); return; }
      let b = null; const add = (x, y) => { b = b ? [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)] : [x, y, x, y]; }; const n = chosen();
      if (st.mode === 'schematic') { const has = (s) => s.items.some((q) => (st.kind === 'part' ? q[0] === 'S' && q[1] === st.id : q[1] === n[0] && 'wlghP'.includes(q[0]))); if (!has(sheets[st.sheet])) { const i = sheets.findIndex(has); if (i >= 0) { st.sheet = i; tools(); } } for (const q of sheets[st.sheet].items) if (st.kind === 'part' && q[0] === 'S' && q[1] === st.id) { add(q.box[0], q.box[1]); add(q.box[2], q.box[3]); } else if (n.length && q[1] === n[0] && 'wlgh'.includes(q[0])) { add(q[2], q[3]); if (q[0] === 'w') add(q[4], q[5]); } } else if (st.mode === 'board') { if (st.kind === 'part') { const p = parts.get(st.id); for (let i = 0; i < 8; i += 2) add(p.area[i], p.area[i + 1]); } for (const ly of d.layers) for (const q of d.draw[ly].pads) if (n.includes(q[0])) add(q[2], q[3]); }
      if (!b) return; const pad = st.mode === 'schematic' ? 14 : 5; C.fit([b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad], 30, st.mode === 'schematic' ? 9 : 26);
    }

    // --- 3D ----------------------------------------------------------------------
    let V = null; let T = null; let litMesh = null; let loading = null;
    const body = (name) => V && V._bodyRecords.find((r) => r.name === name);
    const hexa = (c) => { const m = c.match(/[\d.]+/g); return m ? ((+m[0] << 16) | (+m[1] << 8) | +m[2]) : 0; };
    async function start3d() {
      if (loading) return loading;
      loading = (async () => {
        const L = window.__VERIMENT_3D__; T = L.THREE; V = new L.VeriMent3DViewport(v3, { onPick: (q) => { const n = q.body; pick(parts.has(n) ? 'part' : '', parts.has(n) ? n : '', '', true); }, onHover: null });
        theme3d(); V.onPickNone = () => pick('', '', '', true); V.onHoverChange = (n) => { tip.textContent = n && parts.has(n) ? `${say({ kind: 'part', id: n })}  ${mm(parts.get(n).height)} tall` : n && n.startsWith('Room ') ? `Room for the plug and wires of ${n.slice(5)}` : ''; };
        const sh = {}; const f32 = (u) => new Float32Array(u.buffer.slice(u.byteOffset, u.byteOffset + u.byteLength)); const u32 = (u) => new Uint32Array(u.buffer.slice(u.byteOffset, u.byteOffset + u.byteLength));
        await Promise.all(Object.values(d.scene.shapes).map(async (s) => { sh[s.id] = { pos: f32(await L.b64GzToBytes(s.pos)), tri: u32(await L.b64GzToBytes(s.tri)), tone: await L.b64GzToBytes(s.tone), palette: s.palette }; }));
        const bodies = [...d.scene.bodies];
        for (const [ref, id, m] of d.scene.parts) { const s = sh[id]; const p = new Float32Array(s.pos.length); for (let i = 0; i < p.length; i += 3) for (let k = 0; k < 3; k++) p[i + k] = m[k * 4] * s.pos[i] + m[k * 4 + 1] * s.pos[i + 1] + m[k * 4 + 2] * s.pos[i + 2] + m[k * 4 + 3]; bodies.push({ name: ref, positions: p, indices: s.tri, tones: s.tone, palette: s.palette, edge_angle_deg: 40 }); }
        const cube = (name, b, c, a) => { const g = new T.BoxGeometry(b[3] - b[0], b[4] - b[1], b[5] - b[2]); const p = g.getAttribute('position').array; const q = new Float32Array(p.length); for (let i = 0; i < p.length; i += 3) { q[i] = p[i] + (b[0] + b[3]) / 2; q[i + 1] = p[i + 1] + (b[1] + b[4]) / 2; q[i + 2] = p[i + 2] + (b[2] + b[5]) / 2; } bodies.push({ name, positions: q, indices: new Uint32Array(g.index.array), color_rgb: c, alpha: a }); };
        for (const p of d.parts) if (p.plug) { const r = [...p.plug.room]; const k = [0, 1, 2].reduce((a, i) => (Math.abs(p.plug.dir[i]) > Math.abs(p.plug.dir[a]) ? i : a), 0); const w = p.plug.wire; const plug = [...r]; const wire = [...r]; if (p.plug.dir[k] > 0) { plug[k + 3] = r[k + 3] - w; wire[k] = r[k + 3] - w; } else { plug[k] = r[k] + w; wire[k + 3] = r[k] + w; } const c = p.plug.hits.length ? [0.86, 0.25, 0.2] : [0.23, 0.51, 0.96]; if (plug[k + 3] - plug[k] > 0.05) cube(`Room ${p.ref}`, plug, c, 0.34); cube(`Room ${p.ref} wires`, wire, c, 0.14); }
        for (const p of d.parts) if (p.sink && p.sink.w && p.watts) { const s = p.sink; const up = p.side === 'top'; const z0 = up ? s.seat + 0.3 : -s.seat - 0.3; const n = Math.max(2, Math.min(9, Math.round(s.w / 3.2))); const tall = Math.min(12, Math.max(4, s.clear + 4)); const z = (a, b) => (up ? [z0 + a, z0 + b] : [z0 - b, z0 - a]); const [a0, a1] = z(0, 1.5); cube(`Heatsink ${p.ref}`, [s.at[0] - s.w / 2, s.at[1] - s.d / 2, a0, s.at[0] + s.w / 2, s.at[1] + s.d / 2, a1], [0.72, 0.75, 0.8], 0.55); for (let i = 0; i < n; i++) { const x = s.at[0] - s.w / 2 + (i * (s.w - 0.8)) / (n - 1); const [b0, b1] = z(1.5, tall); cube(`Heatsink ${p.ref} fin ${i + 1}`, [x, s.at[1] - s.d / 2, b0, x + 0.8, s.at[1] + s.d / 2, b1], [0.72, 0.75, 0.8], 0.55); } }
        const h = d.heat && !d.heat.error ? d.heat : null;
        if (h) for (const [k, z] of [['top', 0.09], ['bottom', -d.thick - 0.09]]) {
          const raw = atob(h[k]); const u = new Uint8Array(raw.length); for (let i = 0; i < raw.length; i++) u[i] = raw.charCodeAt(i); const t = new Float32Array(u.buffer); const [nx, ny] = h.grid; const at = (i, n, [a, b]) => a + (i * (b - a)) / (n - 1); const p = new Float32Array(nx * ny * 3); const ix = [];
          for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) { p.set([at(i, nx, h.x), -at(j, ny, h.y), z], (j * nx + i) * 3); if (i && j) { const q = [(j - 1) * nx + i - 1, (j - 1) * nx + i, j * nx + i - 1, j * nx + i]; if (q.every((e) => t[e] > 0)) ix.push(q[0], q[2], q[1], q[1], q[2], q[3]); } }
          const vals = Float32Array.from(t, (e) => e || h.air); const by = new Uint8Array(vals.buffer); let s = ''; for (let i = 0; i < by.length; i += 8192) s += String.fromCharCode(...by.subarray(i, i + 8192));
          bodies.push({ name: `Heat ${k}`, positions: p, indices: new Uint32Array(ix), show_edges: false, flat: true, result_field: { name: 'Temperature', unit: '°C', cmap: 'inferno', vmin: h.air, vmax: h.max, values_b64: btoa(s) } });
        }
        await V.loadScene({ title: d.name, kind: 'cad', up_axis: 'Z', bodies }); theme3d(); V._bounds.set(new T.Vector3(d.box[0], -d.box[3], -d.thick - (d.tall.bottom || 3)), new T.Vector3(d.box[2], -d.box[1], Math.max(d.tall.top, 2))); see('iso'); look();
      })();
      return loading;
    }
    function theme3d() { if (!V || !V.scene) return; const c = hexa(ink.view); V.scene.background.setHex(c); V.renderer.setClearColor(c, 1); }
    function see(how) { if (!V || !V.camera) return; if (how !== 'under') { V.setViewPreset(how); if (how === 'iso') { const t = V.controls.target; const e = V.camera.position; const dist = Math.max(d.size[0], d.size[1], 30) * (v3.clientWidth < v3.clientHeight ? 3.1 : 1.75); e.set(t.x + dist * 0.42, t.y - dist * 0.72, t.z + dist * 0.75); V.controls.update(); } return; } const t = V.controls.target; const s = Math.max(d.size[0], d.size[1], 30) * 1.75; V.camera.position.set(t.x + s * 0.42, t.y - s * 0.72, t.z - s * 0.75); V.controls.update(); }
    /** What is shown, tinted and lit in 3D. */
    function look() {
      if (!V || !V._bodyRecords.length) return; const h = st.show3; const net = chosen()[0]; const pins = net ? new Set((nets.get(net) || { pads: [] }).pads.map((p) => cutPin(p)[0])) : null;
      for (const r of V._bodyRecords) {
        const n = r.name; const room = n.startsWith('Room '); const sink = n.startsWith('Heatsink '); const heat = n.startsWith('Heat ');
        const mine = (k) => st.kind === 'part' && (n === `${k} ${st.id}` || n.startsWith(`${k} ${st.id} `));
        const hide = room ? !(h.rooms || mine('Room')) : sink ? !(h.sink || mine('Heatsink')) : heat ? !h.heat : false;
        r.userHidden = hide; r.replayBlockerState = 'normal';
        const p = parts.get(n); if (p && st.lid && (p.side === 'top' ? p.height : 0) > st.lid) r.replayBlockerState = 'blocker';
        V._applyBodyVisualState(r); r.wrapper.visible = !hide; const on = p && (st.id === n || (pins && pins.has(n)));
        if (r.cadMat && p) { if (on) { r.cadMat.emissive.setHex(st.id === n ? 0x1f56b8 : 0x123a7a); } r.cadMat.opacity = h.heat && !on ? 0.42 : 1; r.cadMat.transparent = h.heat && !on; r.cadMat.needsUpdate = true; }
      }
      if (litMesh) { V.rootGroup.remove(litMesh); litMesh.geometry.dispose(); litMesh.material.dispose(); litMesh = null; }
      if (net) {
        const pos = []; const quad = (t, z) => { for (let i = 2; i + 3 < t.length; i += 2) { const [a, b, c, e] = t.slice(i, i + 4); const l = Math.hypot(c - a, e - b) || 1; const x = (-(e - b) / l) * (t[1] / 2 + 0.14); const y = ((c - a) / l) * (t[1] / 2 + 0.14); pos.push(a + x, -(b + y), z, a - x, -(b - y), z, c + x, -(e + y), z, c + x, -(e + y), z, a - x, -(b - y), z, c - x, -(e - y), z); } };
        for (const [ly, z] of [[first, 0.07], [last, -d.thick - 0.07]]) for (const t of d.draw[ly].tracks) if (t[0] === net) quad(t, z);
        for (const [ly, z] of [[first, 0.08], [last, -d.thick - 0.08]]) for (const q of d.draw[ly].pads) if (q[0] === net) { const r0 = q[4][0] || []; for (let i = 2; i + 3 < r0.length; i += 2) pos.push(r0[0], -r0[1], z, r0[i], -r0[i + 1], z, r0[i + 2], -r0[i + 3], z); }
        if (pos.length) { const g = new T.BufferGeometry(); g.setAttribute('position', new T.Float32BufferAttribute(pos, 3)); litMesh = new T.Mesh(g, new T.MeshBasicMaterial({ color: hexa(ink.accent), side: T.DoubleSide, clippingPlanes: V._activeClipPlanes })); V.rootGroup.add(litMesh); }
      }
      if (V._selectedMarker) V._selectedMarker.visible = false; legend();
    }

    // --- Controls ----------------------------------------------------------------
    let pop = null; const shut = () => { if (pop) { pop.remove(); pop = null; } };
    const find = el('input'); find.type = 'search'; find.placeholder = 'Find a part or net'; find.setAttribute('aria-label', 'Find a part or net');
    const hunt = (q) => { q = q.trim().toLowerCase(); if (!q) return []; const s = (t) => { t = t.toLowerCase(); return t === q ? 0 : t.startsWith(q) ? 1 : t.includes(q) ? 2 : 9; }; return [...d.parts.map((p) => ({ kind: 'part', id: p.ref, r: Math.min(s(p.ref), s(p.value) + 1), note: p.value })), ...d.nets.map((n) => ({ kind: 'net', id: n.name, r: s(n.name), note: `${n.pads.length} pins` }))].filter((o) => o.r < 9).sort((a, b) => a.r - b.r || a.id.length - b.id.length).slice(0, 9); };
    find.oninput = () => { shut(); const l = hunt(find.value); if (!l.length) return; pop = el('div', 'pop'); for (const o of l) { const b = btn('', () => { shut(); find.value = ''; pick(o.kind, o.id, '', true); reveal(); }); b.append(el('span', '', o.id), el('small', '', o.note)); pop.append(b); } root.append(pop); };
    find.onkeydown = (e) => { if (e.key === 'Enter' && pop) pop.querySelector('button').click(); if (e.key === 'Escape') { shut(); find.value = ''; } };
    const called = (k) => (k === first ? 'Top' : k === last ? 'Bottom' : `Inside ${d.layers.indexOf(k)}`); const css = (k) => `var(--${k === first ? 'k0' : k === last ? 'k9' : `k${1 + ((d.layers.indexOf(k) - 1) % 4)}`})`;
    /** The button says which layer is in front, in that layer's color. */
    const pickLayer = () => { const b = btn('', layers, 'one lay'); const i = el('i'); i.style.background = css(st.layer); b.style.color = css(st.layer); b.append(i, el('span', '', `${called(st.layer)} layer ▾`)); b.title = 'Pick the layer in front, and what to show'; b.setAttribute('aria-label', `Layers. ${called(st.layer)} is in front`); return b; };
    function layers() {
      if (pop) { shut(); return; } pop = el('div', 'pop'); const row = (k, t, c, note) => { const b = btn('', () => { if (d.layers.includes(k) && st.layer !== k) { st.layer = k; st.on.add(k); if (k === first || k === last) { const top = k === first; if (st.top !== top) { st.top = top; fit(); } } } else if (st.on.has(k)) st.on.delete(k); else st.on.add(k); tools(); shut(); layers(); C.ask(); }); b.setAttribute('aria-pressed', st.on.has(k)); if (k === st.layer) b.classList.add('cur'); const i = el('i'); i.style.background = c; const w = el('span', '', t); if (d.layers.includes(k)) { i.style.background = css(k); w.style.color = css(k); w.style.fontWeight = k === st.layer ? 650 : 500; } b.append(i, w, el('small', '', note || '')); pop.append(b); };
      for (const k of d.layers) row(k, `${called(k)} (${k})`, tone(k), k === st.layer ? 'in front' : ''); row('print', 'Printed text', ink.silk); row('parts', 'Part names', ink.ink); if (d.issues.length) row('checks', 'Check marks', ink.warn, String(d.issues.length)); root.append(pop);
    }
    function legend() {
      leg.replaceChildren(); leg.hidden = true; if (st.mode !== '3d') return;
      if (st.tool === 'lid') { leg.hidden = false; const hit = d.parts.filter((p) => p.side === 'top' && p.height > st.lid); leg.append(el('b', '', `Lid ${mm(st.lid)} over the board`)); const r = el('input'); r.type = 'range'; r.min = 0.5; r.max = Math.ceil(d.tall.top + 3); r.step = 0.5; r.value = st.lid; r.setAttribute('aria-label', 'Height of the lid'); r.oninput = () => { st.lid = +r.value; const n = d.parts.filter((p) => p.side === 'top' && p.height > st.lid); leg.firstChild.textContent = `Lid ${mm(st.lid)} over the board`; leg.lastChild.textContent = lidSay(n); look2(); }; leg.append(r, el('div', '', lidSay(hit))); } else if (st.tool === 'cut') { leg.hidden = false; leg.append(el('b', '', 'Cut through the board')); for (const a of ['x', 'y']) { const r = el('input'); r.type = 'range'; r.min = 0.02; r.max = 0.98; r.step = 0.005; r.value = st.cutAxis === a ? st.cut : 0.5; r.setAttribute('aria-label', `Cut along ${a}`); r.oninput = () => { st.cutAxis = a; st.cut = +r.value; V.setSection(a, st.cut); }; leg.append(r); } } else if (st.show3.heat && d.heat && !d.heat.error) { leg.hidden = false; const p = el('div', 'ramp'); p.style.background = window.__VERIMENT_3D__.cssGradientForColormap('inferno'); const r = el('div', 'r'); r.append(el('span', '', `${d.heat.air} °C`), el('span', '', `${d.heat.max} °C`)); leg.append(el('b', '', 'Board temperature'), p, r); }
    }
    const lidSay = (l) => (l.length ? `${l.length} part${l.length > 1 ? 's' : ''} in the way: ${l.sort((a, b) => b.height - a.height).slice(0, 3).map((p) => p.ref).join(', ')}` : 'Everything fits under it'); const look2 = () => { const f = legend; for (const r of V._bodyRecords) { const p = parts.get(r.name); if (!p) continue; r.replayBlockerState = p.side === 'top' && p.height > st.lid ? 'blocker' : 'normal'; V._applyBodyVisualState(r); } return f; };
    const toggle = (t, on, fn, title) => { const b = btn(t, () => { fn(); tools(); }, `one${on ? ' on' : ''}`); b.setAttribute('aria-pressed', !!on); if (title) b.title = title; return b; };
    function tools() {
      const seg = el('div', 'grp'); for (const [k, t] of [['3d', '3D'], ['board', 'Board'], ...(sheets.length ? [['schematic', 'Schematic']] : [])]) { const b = btn(t, () => mode(k), st.mode === k ? 'on' : ''); b.dataset.go = k; b.setAttribute('aria-pressed', st.mode === k); seg.append(b); }
      const l = [seg];
      if (st.mode === 'board') { l.push(toggle('Turn over', !st.top, () => { st.top = !st.top; st.layer = st.top ? first : last; fit(); C.ask(); }), pickLayer(), toggle('Measure', st.tool === 'measure', () => { st.tool = st.tool === 'measure' ? '' : 'measure'; st.pts = []; st.hover = null; C.ask(); }, 'Click two points. It snaps to pads, holes and corners')); }
      if (st.mode === '3d') {
        const s = st.show3; if (d.parts.some((p) => p.plug)) l.push(toggle('Plug room', s.rooms, () => { s.rooms = !s.rooms; look(); }, 'The space each plug and its wires need')); if (d.heat && !d.heat.error) l.push(toggle('Heat', s.heat, () => { s.heat = !s.heat; look(); })); if (d.parts.some((p) => p.sink && p.sink.w && p.watts)) l.push(toggle('Heatsinks', s.sink, () => { s.sink = !s.sink; look(); }, 'The largest one that clears the parts around it'));
        const only = (k, on, off) => () => { const was = st.tool === k; if (st.tool === 'lid') { st.lid = 0; look(); } if (st.tool === 'cut') V.setSection('off'); if (st.tool === 'ruler') V.setMeasureMode(false); st.tool = was ? '' : k; if (!was) on(); else if (off) off(); legend(); };
        l.push(toggle('Lid', st.tool === 'lid', only('lid', () => { st.lid = Math.round(d.tall.top) || 5; look(); }), 'Which parts are in the way of a lid or a heatsink'), toggle('Cut', st.tool === 'cut', only('cut', () => { st.cutAxis = 'x'; st.cut = 0.5; V.setSection('x', 0.5); })), toggle('Measure', st.tool === 'ruler', only('ruler', () => V.setMeasureMode(true)), 'Click two points'), btn('From below', () => see('under'), 'one'));
      }
      if (st.mode === 'schematic' && sheets.length > 1) { const q = el('select', 'one'); q.setAttribute('aria-label', 'Sheet'); sheets.forEach((s, i) => q.append(new Option(s.title, i, false, i === st.sheet))); q.onchange = () => { st.sheet = +q.value; fit(); }; l.push(q); }
      l.push(btn('Fit', fit, 'one'), find); bar.replaceChildren(...l);
    }
    function mode(k) {
      if (k === st.mode) return; shut(); if (st.mode !== '3d') keep[st.mode] = { ...C.v }; if (st.tool === 'cut' && V) V.setSection('off'); if (st.tool === 'ruler' && V) V.setMeasureMode(false); st.tool = ''; st.lid = 0; st.mode = k; api.mode(k); const three = k === '3d'; c2.hidden = three; c2.style.display = three ? 'none' : ''; v3.hidden = !three; tip.textContent = ''; tools(); legend();
      if (three) { if (!loading) tip.textContent = 'Putting the parts on the board'; requestAnimationFrame(() => start3d().then(() => { tip.textContent = ''; V.resize(); look(); if (st.kind === 'part') toward(); }).catch((e) => { tip.textContent = `The 3D view couldn't start: ${e.message}`; })); } else { if (keep[k]) Object.assign(C.v, keep[k]); if (st.kind) reveal(); else if (!keep[k]) fit(); C.v.flip = k === 'board' && !st.top; C.ask(); }
    }
    /** Turn the 3D view towards a part without losing your place. */
    function toward() { const p = parts.get(st.id); if (!p || !p.box3 || !V) return; const b = p.box3; const t = V.controls.target; const c = new T.Vector3((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2); const off = V.camera.position.clone().sub(t); const size = Math.max(b[3] - b[0], b[4] - b[1], b[5] - b[2], 4); off.setLength(Math.min(off.length(), Math.max(60, size * 5.5))); if ((p.side === 'bottom') !== (off.z < 0)) off.z = -off.z; t.copy(c); V.camera.position.copy(c).add(off); V.controls.update(); }
    function pick(kind, id, net, mine) {
      if (kind === 'pin') { const [ref, n] = cutPin(id); st.net = net || ((parts.get(ref) || { pins: [] }).pins.find((q) => q.n === n) || {}).net || ''; if (!st.net) { kind = 'part'; id = ref; } }
      if (kind === 'net' && !nets.has(id)) kind = ''; if (kind === 'part' && !parts.has(id)) kind = '';
      st.kind = kind; st.id = kind ? id : ''; C.ask(); look(); if (mine) api.pick(st.kind, st.id);
    }

    // --- The panel beside it -------------------------------------------------------
    const goPart = (r) => btn(r, () => { pick('part', r, '', true); if (st.mode === '3d') toward(); else reveal(); }); const goNet = (n) => btn(n, () => { pick('net', n, '', true); reveal(); });
    const facts = (l) => { const q = el('dl', 'bdF'); for (const [k, v] of l) if (v != null && v !== '') { q.append(el('dt', '', k)); const e = el('dd'); e.append(v); q.append(e); } return q; };
    const fold = (t, n, make1) => { const q = el('details', 'mdFold2'); const s = el('summary', '', t); if (n != null) s.append(el('span', 'mdCount', String(n))); q.append(s); q.ontoggle = () => { if (q.open && q.childNodes.length === 1) { const b = el('div', 'mdBox'); b.append(...[make1()].flat()); q.append(b); } }; return q; };
    const table = (head, rows) => { const t = el('table', 'bdT'); const h = el('tr'); head.forEach((x) => h.append(el('th', '', x))); t.append(h); for (const r of rows) { const q = el('tr'); for (const c of r) { const e = el('td'); e.append(c == null ? '' : c); q.append(e); } t.append(q); } return t; };
    const list = (l, f) => { const q = el('div', 'bdL'); l.forEach((x) => q.append(f(x))); return q; };
    const KIND = { connector: 'Connector', ic: 'Chip', capacitor: 'Capacitor', resistor: 'Resistor', inductor: 'Inductor', diode: 'Diode', fuse: 'Fuse', hole: 'Hole', mark: 'Mark', other: 'Part' };
    function partPanel(p) {
      const b = el('div', 'mdBox'); b.append(el('h1', '', p.ref), el('div', 'mdNote', [KIND[p.kind], p.value].filter(Boolean).join(', ')));
      const hot = p.temp != null && d.limit_c != null && p.temp > d.limit_c;
      b.append(facts([['Package', p.package], ['Height', p.box3 ? `${mm(p.height, 2)} over the ${p.side}` : ''], ['Shape', p.box3 ? SOURCE[p.shape] || '' : ''], ['Heat', p.watts != null ? `${p.watts} W` : ''], [p.watts != null ? 'Board under it' : 'Board here', p.temp != null ? `${p.temp} °C${hot ? `, over the ${d.limit_c} °C limit` : ''}` : ''], ...Object.entries(p.fields || {}).slice(0, 5)]));
      const out = [b];
      if (p.sink && p.watts) { const s = p.sink; const q = el('div', 'mdBox'); q.append(el('h2', '', 'Heatsink'), el('div', '', s.w ? (s.open ? 'Nothing taller within 25 mm.' : `Up to ${s.w} × ${s.d} mm fits between its neighbors. Its base sits ${mm(s.seat, 2)} up.`) : 'No room: taller parts are right beside it.')); if (s.stops.length) { const w = el('div', 'mdNote', 'Stopped by '); s.stops.forEach((r, i) => w.append(i ? ', ' : '', goPart(r))); w.classList.add('bdL'); w.style.display = 'block'; q.append(w); } if (s.clear > 0.5 && s.w) q.append(el('div', 'mdNote', `To go wider, lift it ${mm(s.clear)} on a block.`)); if (s.need && s.need < 150) q.append(el('div', 'mdNote', `To stay under ${d.limit_c} °C in ${d.air_c} °C air with no help from the board, everything from chip to air has to total ${s.need} °C/W.`)); out.push(q); }
      if (p.plug) { const g = p.plug; const q = el('div', 'mdBox'); const [x, y, z] = g.dir; const way = z > 0.7 ? 'up' : z < -0.7 ? 'down' : x > 0.7 ? 'right' : x < -0.7 ? 'left' : y > 0.7 ? 'to the top edge' : 'to the bottom edge'; q.append(el('h2', '', 'Plug and wires'), el('div', '', `Comes out ${way}. Keep ${mm(g.plug + g.wire, 0)} clear: ${mm(g.plug, 0)} for the plug and ${mm(g.wire, 0)} before the wires bend.`)); if (g.past_edge) q.append(el('div', 'mdNote', `That reaches ${mm(g.past_edge, 0)} past the board.`)); if (g.hits.length) { const w = el('div', 'mdSt bad', 'In the way: '); g.hits.slice(0, 6).forEach((r, i) => w.append(i ? ', ' : '', goPart(r))); w.classList.add('bdL'); w.style.display = 'block'; q.append(w); } if (!g.given) q.append(el('div', 'mdNote', 'A rule of thumb for this family. Set your own under plugs in the view.')); out.push(q); }
      if (p.pins.length) { const q = el('div', 'mdBox'); q.append(table(['Pin', 'Name', 'Net'], p.pins.slice(0, 120).map((k) => { const n = el('span', '', k.name); const t = SAY[k.type]; if (t) n.title = t; return [k.n, n, k.net ? (/^unconnected-/.test(k.net) ? 'open' : goNet(k.net)) : 'open']; }))); out.push(q); }
      return out;
    }
    function netPanel(n) {
      const b = el('div', 'mdBox'); b.append(el('h1', '', n.name)); const t = n.thin; const over = n.amps != null && t && !n.zones.length && n.amps > t.amps;
      b.append(facts([['Class', n.class === 'Default' ? '' : n.class], ['Voltage', n.volts != null ? `${n.volts} V` : ''], ['Current', n.amps != null ? `${n.amps} A at most` : ''], ['Length', n.length ? mm(n.length) : ''], ['Layers', n.layers.join(', ')], ['Vias', n.vias || ''], ['Copper areas', n.zones.join(', ')], ['Thinnest track', t ? `${t.mm} mm on ${t.layer}. Warms 10 °C at ${t.amps} A` : '']]));
      if (over) b.append(el('div', 'mdSt bad', `Too thin for ${n.amps} A in places`)); else if (n.amps != null && t && n.zones.length && n.amps > t.amps) b.append(el('div', 'mdNote', 'Copper areas share the current, so the thinnest track alone doesn\'t decide. Heat shows the result.'));
      const q = el('div', 'mdBox'); q.append(el('h2', '', `${n.pads.length} pins`), table(['Pin', 'Name', ''], n.pads.slice(0, 200).map((id) => { const [r, k] = cutPin(id); const p = parts.get(r); const pin = p && p.pins.find((e) => e.n === k); return [goPart2(r, k), (pin && pin.name) || '', (pin && SAY[pin.type]) || '']; }))); return [b, q];
    }
    const goPart2 = (r, k) => { const b = goPart(r); b.textContent = `${r}.${k}`; return b; };
    function panel(title) {
      if (st.kind === 'part') return partPanel(parts.get(st.id)); if (chosen().length && nets.has(chosen()[0])) return netPanel(nets.get(chosen()[0]));
      const b = el('div', 'mdBox'); b.append(el('h1', '', title || d.name.replace(/_/g, ' '))); const bad = d.issues.filter((q) => q.bad).length; const real = d.parts.filter((p) => p.pins.length);
      b.append(el('div', `mdBig ${bad ? 'bad' : 'ok'}`, bad ? `${bad} errors in the board check` : 'No errors in the board check'));
      const h = d.heat; const guess = [...new Set(d.parts.filter((p) => p.shape === 'estimate').map((p) => p.package))];
      b.append(facts([['Size', `${mm(d.size[0], 2)} × ${mm(d.size[1], 2)}, ${mm(d.thick, 2)} thick`], ['Layers', String(d.layers.length)], ['Height', `${mm(d.tall.top)} above${d.tall.bottom ? `, ${mm(d.tall.bottom)} below` : d.tails ? `, about ${mm(-d.tails, 0)} of pin tails below` : ''}`], ['Hottest spot', h && !h.error ? `${h.max} °C in ${h.air} °C air, ${h.watts} W` : ''], ['Heat', h && h.error ? "Couldn't be worked out" : '']]));
      if (d.step_url) { const a = el('a', 'bt', 'Download for CAD (STEP)'); a.href = d.step_url; a.download = `${d.name}.step`; const w = el('div', 'mdBtns'); w.append(a); b.append(w); }
      const out = [b];
      if (d.issues.length) out.push(fold('Board check', d.issues.length, () => list(d.issues.slice(0, 100), (q) => btn(q.text, () => { if (st.mode !== 'board') mode('board'); if (q.at) C.fit([q.at[0] - 5, q.at[1] - 5, q.at[0] + 5, q.at[1] + 5]); }))));
      const con = d.parts.filter((p) => p.plug); if (con.length) out.push(fold('Connectors', con.length, () => table(['', 'For', 'Height'], con.map((p) => [goPart(p.ref), p.value.replace(/_/g, ' '), mm(p.height)]))));
      const warm = d.parts.filter((p) => p.watts).sort((a, c) => c.watts - a.watts); if (warm.length) out.push(fold('What gets warm', warm.length, () => table(['', 'Heat', 'Board', 'Heatsink that fits'], warm.map((p) => [goPart(p.ref), `${p.watts} W`, p.temp != null ? `${p.temp} °C` : '', p.sink ? (p.sink.open ? 'any' : p.sink.w ? `${p.sink.w} × ${p.sink.d} mm` : 'none') : '']))));
      const tall = [...real].sort((a, c) => c.height - a.height).slice(0, 12); out.push(fold('Tallest parts', null, () => table(['', 'Height', 'From'], tall.map((p) => [goPart(p.ref), mm(p.height, 2), { kicad: '3D model', drawn: 'data sheet', estimate: 'typical' }[p.shape] || '']))));
      out.push(fold('Parts', real.length, () => table(['', 'Value'], [...real].sort((a, c) => a.ref.localeCompare(c.ref, undefined, { numeric: true })).map((p) => [goPart(p.ref), p.value.replace(/_/g, ' ')]))));
      const named = d.nets.filter((n) => !/^unconnected-/.test(n.name)); out.push(fold('Nets', named.length, () => table(['', 'Pins', 'Thinnest'], named.map((n) => [goNet(n.name), String(n.pads.length), n.thin ? `${n.thin.mm} mm` : '']))));
      if (d.stack.length) out.push(fold('Board layers', null, () => table(['', 'Thickness'], d.stack.map((s) => [`${s.name}${s.material ? `, ${s.material}` : ''}`, `${+(s.mm * 1000).toFixed(0)} µm`]))));
      if (d.models_wanted) out.push(el('div', 'mdBox mdNote', `KiCad may have real 3D models for ${d.models_wanted} more packages. Ask your AI to fetch them (env-pcb-models).`));
      if (guess.length) { const q = el('div', 'mdBox mdNote', `Typical heights, not from a data sheet: ${guess.join(', ').replace(/_/g, ' ')}.`); out.push(q); }
      return out;
    }

    colors(); tools();
    return { panel, pick: (k, i) => { pick(k, i); reveal(); }, mode, fit, theme: () => { colors(); theme3d(); C.ask(); look(); }, resize: () => { C.ask(); if (V) V.resize(); }, stop: () => { C.stop(); if (V) V.dispose(); root.remove(); }, state: st };
  }
  window.VMBoard = { make };
})();
