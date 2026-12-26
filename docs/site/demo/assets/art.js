/* Pictures made from sizes: fasteners, tools and connectors. Nothing here decides anything. Sizes come from
   env_core/assembly.py (measured screws, checked tool shapes) and env_core/connectors.py (plugs). */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const s = (tag, at, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(at || {})) if (v != null) n.setAttribute(k, v); n.append(...kids.filter((k) => k != null)); return n; };
  const CSS = `
svg.art{display:block;overflow:visible}svg.art text{font:12px inherit;font-family:inherit;fill:var(--ink)}svg.art .q{fill:var(--ink3)}svg.art .b{font-weight:600}
svg.art .steel{fill:light-dark(#c6ccd4,#aab2bd);stroke:light-dark(#6d7682,#e1e5ea);stroke-width:1}svg.art .dark{fill:light-dark(#8b939e,#6f7884);stroke:none}svg.art .thr{stroke:light-dark(#6d7682,#4d5561);stroke-width:.9;fill:none}svg.art .dim{stroke:var(--ink3);stroke-width:1;fill:none}
svg.art .grip{fill:light-dark(#4a515c,#3b424d);stroke:light-dark(#2c3138,#8b94a1);stroke-width:1}svg.art .bit{fill:light-dark(#aeb6c0,#c3c9d1);stroke:light-dark(#6d7682,#e1e5ea);stroke-width:1}
svg.art .hs{stroke:light-dark(#4c5561,#cfd5dd);stroke-width:1.2}svg.art .hs.white{fill:light-dark(#f7f5ee,#e7e4da)}svg.art .hs.black{fill:light-dark(#3a3f47,#2b2f36)}svg.art .hs.yellow{fill:#e2b71f}svg.art .hs.green{fill:#4c8f63}svg.art .hs.gray{fill:light-dark(#c3c8cf,#8a929d)}svg.art .hs.metal{fill:light-dark(#d5dae0,#aeb6c0)}svg.art .hs.none{fill:none;stroke-dasharray:4 3}
svg.art .cv{fill:light-dark(#2b3038,#14171b);stroke:light-dark(#8b939e,#8b939e);stroke-width:.8}svg.art .cv.e{fill:light-dark(#d9d6cb,#575d66)}svg.art .cn1{font-size:10.5px;font-weight:700;text-anchor:middle;fill:#fff;pointer-events:none}svg.art .cn1.k{fill:#111}svg.art .cn1.e{fill:light-dark(#555,#d6dae0);font-weight:500}
svg.art .w{fill:none;stroke-width:4;stroke-linecap:round}svg.art .o{fill:none;stroke:light-dark(#59616d,#0c0e11);stroke-width:5.8;stroke-linecap:round}svg.art .mk{fill:var(--accent)}svg.art .h{font-weight:600}svg.art .m{fill:var(--warn)}`;
  const LENGTHS = [3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 70, 80, 90, 100];
  const HEADS = { cap: 'socket cap', button: 'button head', low: 'low head', short: 'button or low head', flat: 'countersunk' };

  /** Thread size and length the way it's written on a bag of screws. A length between two standard ones is shown as measured. */
  function named(q) {
    if (q.kind === 'nut') return `${q.size} nut`;
    if (q.kind === 'press') return `${(+q.head || +q.size.slice(1)).toFixed(1).replace(/\.0$/, '')} × ${q.length.toFixed(1).replace(/\.0$/, '')} mm pin or magnet`;
    if (q.kind === 'insert') return `${q.size} insert`;
    const l = q.style === 'flat' ? q.length : q.length - (q.tall || 0); const n = LENGTHS.find((v) => Math.abs(v - l) <= 0.35);
    return `${q.size} × ${n || `about ${l.toFixed(0)}`}${q.headless ? ' set screw' : HEADS[q.style] ? ` ${HEADS[q.style]}` : ''}`;
  }

  /** A fastener from the side, drawn to its measured size with the head on the left. */
  function fastener(q, W = 132) {
    const g = s('g', {}); const d = +q.size.slice(1) || 3; const tall = q.tall || 0; const L = Math.max(q.length, 1); const k = Math.min(8, (W - 8) / L, 34 / Math.max(q.head || d, d)); const H = Math.max(q.head || d, d) * k + 6; const y = H / 2; const r = (d * k) / 2; const R = ((q.head || d) * k) / 2; const x0 = 3; const xh = x0 + tall * k; const x1 = x0 + L * k;
    if (q.kind === 'nut') { const a = d * 0.92 * k; g.append(s('path', { class: 'steel', d: `M${x0 + a} ${y - a}L${x0 + 2 * a} ${y - a / 2}V${y + a / 2}L${x0 + a} ${y + a}L${x0} ${y + a / 2}V${y - a / 2}Z` }), s('circle', { class: 'cv', cx: x0 + a, cy: y, r: r })); return s('svg', { class: 'art', width: 2 * a + 6, height: H + 4, viewBox: `0 -2 ${2 * a + 6} ${H + 4}`, 'aria-hidden': 'true' }, g); }
    if (q.kind === 'press' || q.kind === 'insert') { g.append(s('rect', { class: 'steel', x: x0, y: y - R, width: L * k, height: 2 * R, rx: 1.5 })); if (q.kind === 'insert') for (let x = x0 + 3; x < x1; x += 4) g.append(s('path', { class: 'thr', d: `M${x} ${y - R}V${y + R}` })); } else {
      g.append(s('rect', { class: 'steel', x: xh, y: y - r, width: Math.max(1, x1 - xh), height: 2 * r, rx: 1 })); for (let x = xh + 2.5; x < x1 - 1; x += 3) g.append(s('path', { class: 'thr', d: `M${x} ${y - r}l1.6 ${2 * r}` }));
      if (!q.headless) {
        const p = q.style === 'flat' ? `M${x0} ${y - R}L${xh} ${y - r}V${y + r}L${x0} ${y + R}Z` : q.style === 'button' ? `M${xh} ${y - R}V${y + R}C${x0 + (xh - x0) * 0.2} ${y + R * 0.95} ${x0} ${y + R * 0.6} ${x0} ${y + R * 0.4}V${y - R * 0.4}C${x0} ${y - R * 0.6} ${x0 + (xh - x0) * 0.2} ${y - R * 0.95} ${xh} ${y - R}Z` : `M${x0 + 1.5} ${y - R}H${xh}V${y + R}H${x0 + 1.5}L${x0} ${y + R - 1.5}V${y - R + 1.5}Z`;
        g.append(s('path', { class: 'steel', d: p }), s('rect', { class: 'dark', x: x0 + 0.5, y: y - r * 0.5, width: Math.max(2, (xh - x0) * 0.6), height: r }));
      } else g.append(s('rect', { class: 'dark', x: x0 + 0.5, y: y - r * 0.5, width: r, height: r }));
    }
    return s('svg', { class: 'art', width: x1 + 4, height: H, viewBox: `0 0 ${x1 + 4} ${H}`, role: 'img', 'aria-label': named(q) }, g);
  }

  /** A tool from the side, from the same shape that is checked for room. The bit is on the left. */
  function tool(t, W = 92, H = 30) {
    const b = [Infinity, Infinity, -Infinity, -Infinity]; const rods = (t.shape || []).map((r) => { const d = r.dia || 8; const p = [[r.from[2], -r.from[0]], [r.to[2], -r.to[0]]]; for (const [x, y] of p) { b[0] = Math.min(b[0], x - (p[0][0] === p[1][0] ? d / 2 : 0)); b[2] = Math.max(b[2], x + (p[0][0] === p[1][0] ? d / 2 : 0)); b[1] = Math.min(b[1], y - (p[0][1] === p[1][1] ? d / 2 : 0)); b[3] = Math.max(b[3], y + (p[0][1] === p[1][1] ? d / 2 : 0)); } return { p, d }; });
    if (!rods.length) return s('svg', { class: 'art', width: W, height: H }); const k = Math.min((W - 4) / (b[2] - b[0]), (H - 4) / (b[3] - b[1])); const ox = 2 - b[0] * k; const oy = (H - (b[3] + b[1]) * k) / 2; const g = s('g', {});
    for (const { p, d } of rods) { const [a, c] = p; const l = Math.hypot(c[0] - a[0], c[1] - a[1]) * k; const an = (Math.atan2(c[1] - a[1], c[0] - a[0]) * 180) / Math.PI; const w = Math.max(1.8, d * k); g.append(s('rect', { class: d < 14 ? 'bit' : 'grip', x: 0, y: -w / 2, width: Math.max(1.5, l), height: w, rx: Math.min(3, w / 3), transform: `translate(${a[0] * k + ox} ${a[1] * k + oy}) rotate(${an})` })); }
    return s('svg', { class: 'art', width: W, height: H, viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true' }, g);
  }

  // --- Connectors, seen from the side the wires go in ---------------------------

  /* One entry for each family: the housing color, how one cavity looks, and the space around the cavities. Pins run down the
     page and a two-row plug has two columns. A side feature (latch or ribs) is drawn only where the project says which side it is on. */
  const KINDS = {
    'jst-xh': { body: 'white', step: 24, cav: [15, 15], pad: 6, ribs: true }, 'jst-ph': { body: 'white', step: 22, cav: [12, 13], pad: 5, ribs: true },
    'micro-fit': { body: 'black', step: 26, cav: [17, 17], pad: 6, latch: true }, 'micro-fit-row': { body: 'black', step: 26, cav: [17, 17], pad: 6, latch: true },
    'mini-fit': { body: 'white', step: 28, cav: [20, 20], pad: 6, latch: true, mix: true }, xt60: { body: 'yellow', step: 34, cav: [18, 18], pad: 9, round: true, snub: true },
    screw: { body: 'green', step: 26, cav: [16, 14], pad: 5, screws: true }, stud: { body: 'none', step: 30, cav: [15, 15], pad: 7, ring: true }, spade: { body: 'none', step: 28, cav: [20, 8], pad: 7 },
    lever: { body: 'gray', step: 26, cav: [14, 14], pad: 5, round: true, levers: true }, solder: { body: 'none', step: 24, cav: [16, 11], pad: 6, blob: true }, lead: { body: 'none', step: 22, cav: [11, 11], pad: 5, round: true },
    'usb-a': { body: 'metal', step: 30, cav: [14, 26], pad: 5, tongue: true }, 'usb-b': { body: 'metal', step: 34, cav: [20, 24], pad: 6, snub: true }, plug: { body: 'gray', step: 24, cav: [14, 14], pad: 6 },
  };
  const family = (t) => KINDS[t] || KINDS[String(t || '').replace(/-\d+$/, '')] || KINDS.plug;
  const FILLS = { body: 'hs gray', white: 'hs white', black: 'hs black', yellow: 'hs yellow', green: 'hs green', gray: 'hs gray', metal: 'hs metal', dark: 'dark' };

  /** Where every cavity goes, and the housing round them. x runs across, y down, from the top left. */
  function plug(p, only) {
    const g = s('g', {}); const at = new Map(); const used = new Map(p.pins.map((q) => [q.n, q])); const all = only || Array.from({ length: p.count }, (_, i) => String(i + 1));
    if (p.art) {
      const k = Math.min(96 / p.art.size[0], 150 / p.art.size[1], 9); const G = s('g', { transform: `scale(${k})` });
      for (const q of p.art.shapes) G.append(q.d ? s('path', { d: q.d, class: FILLS[q.fill], 'vector-effect': 'non-scaling-stroke' }) : q.r != null ? s('circle', { cx: q.at[0], cy: q.at[1], r: q.r, class: FILLS[q.fill], 'vector-effect': 'non-scaling-stroke' }) : s('rect', { x: q.at[0], y: q.at[1], width: q.size[0], height: q.size[1], rx: q.round || 0, class: FILLS[q.fill], 'vector-effect': 'non-scaling-stroke' }));
      g.append(G); for (const [n, v] of Object.entries(p.art.pins)) at.set(n, [v[0] * k, v[1] * k, Math.max(6, (p.art.pin * k) / 2)]); return { g, at, w: p.art.size[0] * k, h: p.art.size[1] * k, used, all: Object.keys(p.art.pins), free: true };
    }
    const F = family(p.type); const two = p.rows === 2 && all.length > 1; const per = two ? Math.ceil(all.length / 2) : all.length; const cw = F.cav[0]; const gap = cw + 6; const w = (two ? 2 : 1) * gap - 6 + F.pad * 2; const h = per * F.step - (F.step - F.cav[1]) + F.pad * 2;
    if (F.latch && p.latch) { const x = p.latch === 'top' ? -7 : w - 1; g.append(s('rect', { class: `hs ${F.body}`, x, y: h / 2 - Math.min(13, h * 0.32), width: 8, height: Math.min(26, h * 0.64), rx: 2 })); }
    if (F.ribs && p.latch) for (const f of [0.22, 0.78]) g.append(s('rect', { class: `hs ${F.body}`, x: p.latch === 'top' ? -4 : w - 1, y: h * f - 3, width: 5, height: 6 }));
    if (F.levers) for (let i = 0; i < per; i++) g.append(s('rect', { class: 'hs yellow', x: w - 3, y: F.pad + i * F.step - 1, width: 13, height: F.cav[1] + 2, rx: 2 }));
    g.append(F.snub ? s('path', { class: `hs ${F.body}`, d: `M7 0H${w - 7}L${w} 7V${h - 3}Q${w} ${h} ${w - 3} ${h}H3Q0 ${h} 0 ${h - 3}V7Z` }) : s('rect', { class: `hs ${F.body}`, width: w, height: h, rx: F.body === 'none' ? 7 : 3 }));
    all.forEach((n, i) => {
      const c = two ? Math.floor(i / per) : 0; const x = F.pad + c * gap + cw / 2; const y = F.pad + (two ? i % per : i) * F.step + F.cav[1] / 2; at.set(n, [x, y, Math.min(cw, F.cav[1]) / 2]); const e = used.has(n) ? '' : ' e';
      if (F.ring) g.append(s('circle', { class: 'hs metal', cx: x, cy: y, r: cw / 2 + 3.5 })); if (F.blob) g.append(s('ellipse', { class: 'hs metal', cx: x, cy: y, rx: cw / 2 + 3, ry: F.cav[1] / 2 + 3 }));
      g.append(F.round || F.ring || F.blob ? s('circle', { class: `cv${e}`, cx: x, cy: y, r: Math.min(cw, F.cav[1]) / 2 }) : F.mix && i % 2 ? s('path', { class: `cv${e}`, d: `M${x - cw / 2 + 4} ${y - cw / 2}h${cw - 8}l4 4v${cw - 4}h-${cw}v-${cw - 4}z` }) : s('rect', { class: `cv${e}`, x: x - cw / 2, y: y - F.cav[1] / 2, width: cw, height: F.cav[1], rx: 2 }));
      if (F.screws) g.append(s('circle', { class: 'hs metal', cx: w + 8, cy: y, r: 6 }), s('path', { class: 'thr', d: `M${w + 4} ${y}h8` })); if (F.tongue) g.append(s('rect', { class: 'hs white', x: x - 1, y: y - F.cav[1] / 2 + 2, width: 5, height: F.cav[1] - 4 }));
    });
    return { g, at, w, h, used, all, two, per, step: F.step };
  }

  const cut = (x, n) => (x.length > n ? `${x.slice(0, n - 1)}…` : x);
  /** Both ends of a harness with every wire from cavity to cavity. `ink(color)` gives a wire's color. */
  function harness(h, ink) {
    const W = 372; const g = s('g', {}); const wires = s('g', {}); const nums = s('g', {}); const pos = new Map(); const M = 76;
    const col = (list, right) => {
      let y = 0;
      for (const p of list) {
        const anchor = right ? 'end' : 'start'; const tx = right ? W : 0; g.append(s('text', { x: tx, y: y + 12, class: 'h', 'text-anchor': anchor }, cut(`${p.on}`, 25)), s('text', { x: tx, y: y + 27, class: 'q', 'text-anchor': anchor }, cut(p.name, 25)), s('text', { x: tx, y: y + 42, class: 'q', 'text-anchor': anchor }, cut(p.label + (p.part ? `, ${p.part}` : ''), 27))); y += 54;
        const q = plug(p, p.bare || p.count > 16 ? p.pins.map((z) => z.n) : null); for (const z of p.pins) if (!q.at.has(z.n)) q.at.set(z.n, [q.w / 2, q.h, 6]); const x = right ? W - M - q.w : M; q.g.setAttribute('transform', `translate(${x} ${y})`); g.append(q.g);
        if (!p.bare && p.rows === 1 && !q.free && q.at.has('1')) { const [, py] = q.at.get('1'); g.append(s('path', { class: 'mk', d: right ? `M${x + q.w + 9} ${y + py - 5}v10l-7 -5z` : `M${x - 9} ${y + py - 5}v10l7 -5z` })); }
        const side = new Map(); for (const n of q.all) { const v = q.at.get(n); const key = Math.round(v[1]); if (!side.has(key)) side.set(key, []); side.get(key).push(n); }
        for (const [cy, ns] of side) ns.forEach((n, i) => { const z = q.used.get(n); const must = p.leave.includes(n); const t = z ? z.signal || p.signals[n] || '' : must ? 'leave empty' : p.bare ? '' : 'empty'; g.append(s('text', { x: right ? W - M + (q.free ? 6 : 14) : M - (q.free ? 6 : 14), y: y + cy + 4 + (i - (ns.length - 1) / 2) * 13, class: z ? '' : must ? 'm' : 'q', 'text-anchor': right ? 'start' : 'end' }, cut(ns.length > 1 ? `${n} ${t}` : t, 10), s('title', {}, `${n} ${z ? z.signal || p.signals[n] || '' : must ? `leave empty${p.signals[n] ? `, ${p.signals[n]}` : ''}` : 'empty'}`))); });
        for (const n of q.all) { const v = q.at.get(n); if (!v) continue; const z = q.used.get(n); if (z) nums.append(s('circle', { cx: x + v[0], cy: y + v[1], r: Math.max(6.5, v[2] - 1), fill: ink(z.color), stroke: '#0008', 'stroke-width': 0.8 })); nums.append(s('text', { x: x + v[0], y: y + v[1] + 3.8, class: `cn1${z ? (/^(WHT|YLW)$/.test(z.color) ? ' k' : '') : ' e'}` }, cut(n, 3))); pos.set(`${p.end}/${p.device}/${p.ports.join('|')}/${n}`, [x + v[0], y + v[1]]); }
        y += q.h + 22;
      }
      return y;
    };
    const H = Math.max(col(h.plugs.filter((p) => p.end === 'a'), false), col(h.plugs.filter((p) => p.end === 'b'), true), 60); const key = (e, v) => { const q = String(v || '').split('.'); return `${e}/${q[0]}/${q[1]}/${q[2]}`; };
    for (const w of h.pins) { const a = pos.get(key('a', w.a)); const b = pos.get(key('b', w.b)); if (!a && !b) continue; const A = a || [W / 2, b[1]]; const B = b || [W / 2, a[1]]; const m = Math.max(30, (B[0] - A[0]) * 0.42); const d = `M${A}C${A[0] + m} ${A[1]} ${B[0] - m} ${B[1]} ${B}`; wires.append(s('path', { class: 'o', d }), s('path', { class: 'w', d, stroke: ink(w.color) }), ...(w.color === 'PE' ? [s('path', { class: 'w', d, stroke: '#f2d21b', 'stroke-dasharray': '6 6' })] : [])); }
    g.append(wires, nums); return s('svg', { class: 'art', viewBox: `0 -2 ${W} ${H}`, width: '100%', role: 'img', 'aria-label': `${h.id}: both connectors from the wire side, with every wire` }, g);
  }

  window.__VERIMENT_ART__ = { CSS, fastener, named, tool, plug, harness, KINDS };
})();
