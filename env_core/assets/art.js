/* Pictures made from sizes: fasteners, tools and connectors. Nothing here decides anything. Sizes come from
   env_core/assembly.py (measured screws, checked tool shapes) and env_core/connectors.py (plugs). */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const s = (tag, at, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(at || {})) if (v != null) n.setAttribute(k, v); n.append(...kids.filter((k) => k != null)); return n; };
  const CSS = `
svg.art{display:block;overflow:visible}svg.art text{font-size:12px;font-family:inherit;fill:var(--ink)}svg.art .q{fill:var(--ink3)}svg.art .b{font-weight:600}
svg.art .steel{fill:light-dark(#c6ccd4,#aab2bd);stroke:light-dark(#6d7682,#e1e5ea);stroke-width:1}svg.art .dark{fill:light-dark(#8b939e,#6f7884);stroke:none}svg.art .thr{stroke:light-dark(#6d7682,#4d5561);stroke-width:.9;fill:none}svg.art .dim{stroke:var(--ink3);stroke-width:1;fill:none}
svg.art .grip{fill:light-dark(#4a515c,#3b424d);stroke:light-dark(#2c3138,#8b94a1);stroke-width:1}svg.art .bit{fill:light-dark(#aeb6c0,#c3c9d1);stroke:light-dark(#6d7682,#e1e5ea);stroke-width:1}
svg.art .hs{stroke:light-dark(#4c5561,#cfd5dd);stroke-width:1.2}svg.art .hs.white{fill:light-dark(#f7f5ee,#e7e4da)}svg.art .hs.black{fill:light-dark(#3a3f47,#2b2f36)}svg.art .hs.yellow{fill:#e2b71f}svg.art .hs.orange{fill:#ea6a1f}svg.art .hs.red{fill:#c93b3b}svg.art .hs.blue{fill:#3b74c9}svg.art .hs.green{fill:#4c8f63}svg.art .hs.gray{fill:light-dark(#c3c8cf,#8a929d)}svg.art .hs.clear{fill:light-dark(#eef1f5,#49505a);fill-opacity:.82}svg.art .hs.metal{fill:light-dark(#d5dae0,#aeb6c0)}svg.art .hs.brass{fill:#d2a84e}svg.art .hs.none{fill:none;stroke-dasharray:4 3}
svg.art .cv{fill:light-dark(#2b3038,#14171b);stroke:light-dark(#8b939e,#8b939e);stroke-width:.8}svg.art .cv.e{fill:light-dark(#d9d6cb,#575d66)}svg.art .cn1{font-size:10.5px;font-weight:700;text-anchor:middle;fill:#fff;pointer-events:none}svg.art .cn1.k{fill:#111}svg.art .cn1.e{fill:light-dark(#555,#d6dae0);font-weight:500}
svg.art .pol{font-size:10px;font-weight:700;text-anchor:middle;fill:light-dark(#222,#111);pointer-events:none}svg.art .pol.inv{fill:#f8fafc}
svg.art .w{fill:none;stroke-width:3.8;stroke-linecap:round}svg.art .o{fill:none;stroke:light-dark(#59616d,#0c0e11);stroke-width:5.6;stroke-linecap:round}svg.art .mk{fill:var(--accent)}svg.art .h{font-weight:600}svg.art .m{fill:var(--warn)}svg.art .tick{stroke:var(--ink3);stroke-width:.8;fill:none;opacity:.65}`;
  const LENGTHS = [3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 70, 80, 90, 100];
  const HEADS = { cap: 'socket cap', button: 'button head', low: 'low head', short: 'button or low head', flat: 'countersunk' };

  /** Nominal diameter in mm for metric (M3, M2.5), imperial numbered (#6-32), fractional (1/4-20), or numeric strings. */
  function nomDia(size) {
    const str = String(size || '').trim();
    const mm = str.match(/^M(\d+(?:\.\d+)?)/i);
    if (mm) return parseFloat(mm[1]) || 3;
    const num = str.match(/^#(\d+)/);
    if (num) return (0.06 + parseInt(num[1], 10) * 0.013) * 25.4;
    const frac = str.match(/^(\d+)\s*\/\s*(\d+)/);
    if (frac && +frac[2] > 0) return (+frac[1] / +frac[2]) * 25.4;
    const plain = parseFloat(str);
    return Number.isFinite(plain) && plain > 0 ? plain : 3;
  }

  /** Relative luminance check so pin numbers inside wire-colored circles always stay high-contrast. */
  function isLightColor(col) {
    const str = String(col || '').trim();
    let r = 0, g = 0, b = 0;
    const hex6 = str.match(/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i);
    const hex3 = !hex6 && str.match(/^#([0-9a-f])([0-9a-f])([0-9a-f])$/i);
    const rgb = !hex6 && !hex3 && str.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i);
    if (hex6) { r = parseInt(hex6[1], 16); g = parseInt(hex6[2], 16); b = parseInt(hex6[3], 16); }
    else if (hex3) { r = parseInt(hex3[1] + hex3[1], 16); g = parseInt(hex3[2] + hex3[2], 16); b = parseInt(hex3[3] + hex3[3], 16); }
    else if (rgb) { r = +rgb[1]; g = +rgb[2]; b = +rgb[3]; }
    else return false;
    return 0.299 * r + 0.587 * g + 0.114 * b > 136;
  }

  /** Thread size and length the way it's written on a bag of screws. A length between two standard ones is shown as measured. */
  function named(q) {
    if (q.kind === 'nut') return `${q.size} nut`;
    if (q.kind === 'press') return `${(+q.head || nomDia(q.size)).toFixed(1).replace(/\.0$/, '')} × ${(q.length || 0).toFixed(1).replace(/\.0$/, '')} mm pin or magnet`;
    if (q.kind === 'insert') return `${q.size} insert`;
    const l = q.style === 'flat' ? q.length : q.length - (q.tall || 0); const n = LENGTHS.find((v) => Math.abs(v - l) <= 0.35);
    return `${q.size} × ${n || `about ${l.toFixed(0)}`}${q.headless ? ' set screw' : HEADS[q.style] ? ` ${HEADS[q.style]}` : ''}`;
  }

  /** A fastener from the side, drawn to its measured size with the head on the left. */
  function fastener(q, W = 132) {
    const g = s('g', {}); const d = nomDia(q.size); const tall = q.tall || 0; const L = Math.max(q.length || 1, 1); const k = Math.min(8, (W - 8) / L, 34 / Math.max(q.head || d, d)); const H = Math.max(q.head || d, d) * k + 6; const y = H / 2; const r = (d * k) / 2; const R = ((q.head || d) * k) / 2; const x0 = 3; const xh = x0 + tall * k; const x1 = x0 + L * k;
    if (q.kind === 'nut') { const a = d * 0.92 * k; g.append(s('path', { class: 'steel', d: `M${x0 + a} ${y - a}L${x0 + 2 * a} ${y - a / 2}V${y + a / 2}L${x0 + a} ${y + a}L${x0} ${y + a / 2}V${y - a / 2}Z` }), s('circle', { class: 'cv', cx: x0 + a, cy: y, r })); return s('svg', { class: 'art', width: 2 * a + 6, height: H + 4, viewBox: `0 -2 ${2 * a + 6} ${H + 4}`, 'aria-hidden': 'true' }, g); }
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
    const b = [Infinity, Infinity, -Infinity, -Infinity];
    const rods = (t.shape || []).map((r) => {
      const d = Math.max(0.5, r.dia || 8);
      const p = [[r.from[2], -r.from[0]], [r.to[2], -r.to[0]]];
      const half = d / 2;
      for (const [x, y] of p) {
        b[0] = Math.min(b[0], x - half);
        b[2] = Math.max(b[2], x + half);
        b[1] = Math.min(b[1], y - half);
        b[3] = Math.max(b[3], y + half);
      }
      return { p, d };
    });
    if (!rods.length) return s('svg', { class: 'art', width: W, height: H });
    const spanX = Math.max(1e-3, b[2] - b[0]);
    const spanY = Math.max(1e-3, b[3] - b[1]);
    const k = Math.min((W - 4) / spanX, (H - 4) / spanY);
    const ox = (W - (b[2] + b[0]) * k) / 2;
    const oy = (H - (b[3] + b[1]) * k) / 2;
    const g = s('g', {});
    for (const { p, d } of rods) {
      const [a, c] = p;
      const l = Math.hypot(c[0] - a[0], c[1] - a[1]) * k;
      const an = (Math.atan2(c[1] - a[1], c[0] - a[0]) * 180) / Math.PI;
      const w = Math.max(1.8, d * k);
      g.append(s('rect', { class: d < 14 ? 'bit' : 'grip', x: 0, y: -w / 2, width: Math.max(1.5, l), height: w, rx: Math.min(3, w / 3), transform: `translate(${a[0] * k + ox} ${a[1] * k + oy}) rotate(${an})` }));
    }
    return s('svg', { class: 'art', width: W, height: H, viewBox: `0 0 ${W} ${H}`, 'aria-hidden': 'true' }, g);
  }

  // --- Connectors, seen from the side the wires go in ---------------------------

  /* Datasheet-proportioned profiles for every common hardware/robotics/embedded connector family.
     Pins run top-to-bottom (or radially for circular shells). Side features respect `p.latch` when set. */
  const JST_SH = { body: 'white', step: 18, cav: [10, 10], pad: 4, ribs: true, ears: true };
  const JST_GH = { body: 'white', step: 20, cav: [11, 11], pad: 5, lockTab: true, ribs: true };
  const JST_ZH = { body: 'white', step: 20, cav: [11, 12], pad: 5, ribs: true };
  const JST_PH = { body: 'white', step: 22, cav: [12, 13], pad: 5, ribs: true };
  const JST_XH = { body: 'white', step: 24, cav: [15, 15], pad: 6, ribs: true, ears: true };
  const JST_EH = { body: 'white', step: 23, cav: [14, 14], pad: 5, ribs: true };
  const JST_VH = { body: 'white', step: 28, cav: [18, 18], pad: 7, lockTab: true, ribs: true };
  const JST_SM = { body: 'black', step: 24, cav: [14, 14], pad: 6, lockTab: true };
  const JST_PA = { body: 'white', step: 22, cav: [13, 13], pad: 5, lockTab: true };

  const MICRO_FIT = { body: 'black', step: 26, cav: [16, 16], pad: 6, latch: true, mix: true };
  const MICRO_FIT_ROW = { body: 'black', step: 26, cav: [16, 16], pad: 6, latch: true, mix: true };
  const MINI_FIT = { body: 'white', step: 28, cav: [18, 18], pad: 6, latch: true, mix: true };
  const NANO_FIT = { body: 'black', step: 22, cav: [14, 14], pad: 5, latch: true, mix: true };
  const PICOBLADE = { body: 'white', step: 19, cav: [11, 11], pad: 4, ears: true };
  const MOLEX_KK = { body: 'white', step: 24, cav: [14, 14], pad: 5, ramp: true };

  const XT30 = { profile: 'xt', body: 'yellow', step: 28, cav: [15, 15], pad: 7, cap: false };
  const XT60 = { profile: 'xt', body: 'yellow', step: 34, cav: [18, 18], pad: 9, cap: false };
  const XT90 = { profile: 'xt', body: 'yellow', step: 40, cav: [22, 22], pad: 10, cap: false };
  const XT90_S = { profile: 'xt', body: 'yellow', step: 40, cav: [22, 22], pad: 10, cap: true };
  const ANDERSON = { profile: 'anderson', body: 'red', step: 28, cav: [16, 16], pad: 6 };
  const DEANS = { profile: 'deans', body: 'red', step: 26, cav: [16, 14], pad: 7 };

  const DEUTSCH_DT = { profile: 'deutsch', body: 'gray', step: 26, cav: [15, 15], pad: 8, wedge: 'orange' };
  const DEUTSCH_DTM = { profile: 'deutsch', body: 'gray', step: 22, cav: [12, 12], pad: 7, wedge: 'orange' };
  const DEUTSCH_DTP = { profile: 'deutsch', body: 'gray', step: 32, cav: [19, 19], pad: 9, wedge: 'green' };

  const PHOENIX_381 = { body: 'green', step: 24, cav: [14, 13], pad: 5, screws: true };
  const PHOENIX_508 = { body: 'green', step: 28, cav: [17, 15], pad: 6, screws: true };
  const WAGO_221 = { body: 'clear', step: 26, cav: [14, 14], pad: 5, round: true, levers: true };

  const CIRC_M8 = { profile: 'circular', body: 'metal', radius: 22, cavR: 5.5, knurl: true };
  const CIRC_M12 = { profile: 'circular', body: 'metal', radius: 28, cavR: 6, knurl: true };
  const CIRC_GX12 = { profile: 'circular', body: 'metal', radius: 24, cavR: 5.5, knurl: true };
  const CIRC_GX16 = { profile: 'circular', body: 'metal', radius: 30, cavR: 6.5, knurl: true };
  const CIRC_WEIPU = { profile: 'circular', body: 'black', radius: 30, cavR: 6.5, knurl: true, collar: 'blue' };
  const CIRC_SUBCONN = { profile: 'circular', body: 'black', radius: 28, cavR: 6, knurl: false };

  const KINDS = {
    // JST families
    'jst-sh': JST_SH, 'jst-gh': JST_GH, 'jst-zh': JST_ZH, 'jst-ph': JST_PH,
    'jst-xh': JST_XH, 'jst-eh': JST_EH, 'jst-vh': JST_VH, 'jst-sm': JST_SM, 'jst-pa': JST_PA,
    // Molex families (both short and molex-* aliases)
    'micro-fit': MICRO_FIT, 'molex-micro-fit': MICRO_FIT,
    'micro-fit-row': MICRO_FIT_ROW, 'molex-micro-fit-row': MICRO_FIT_ROW,
    'mini-fit': MINI_FIT, 'molex-mini-fit': MINI_FIT,
    'nano-fit': NANO_FIT, 'molex-nano-fit': NANO_FIT,
    picoblade: PICOBLADE, 'molex-picoblade': PICOBLADE, 'molex-kk': MOLEX_KK,
    // High-current DC power
    xt30: XT30, xt60: XT60, xt90: XT90, 'xt90-s': XT90_S, 'xt90s': XT90_S,
    'anderson-pp': ANDERSON, powerpole: ANDERSON, deans: DEANS, 't-plug': DEANS,
    // Sealed automotive (Deutsch)
    'deutsch-dt': DEUTSCH_DT, 'deutsch-dtm': DEUTSCH_DTM, 'deutsch-dtp': DEUTSCH_DTP,
    // Terminal blocks & WAGO
    'phoenix-381': PHOENIX_381, 'phoenix-508': PHOENIX_508, kf301: PHOENIX_508, screw: PHOENIX_508,
    'wago-221': WAGO_221, lever: WAGO_221,
    // Circular industrial / aviation / subsea
    'binder-m8': CIRC_M8, m8: CIRC_M8, 'binder-m12': CIRC_M12, m12: CIRC_M12,
    gx12: CIRC_GX12, gx16: CIRC_GX16, weipu: CIRC_WEIPU, subconn: CIRC_SUBCONN,
    // USB
    'usb-c': { profile: 'usbc', body: 'metal' },
    'usb-a': { profile: 'usba', body: 'metal' },
    'usb-b': { profile: 'usbb', body: 'metal' },
    // Data, headers & D-Sub
    rj45: { profile: 'rj45', body: 'clear' },
    'pin-header': { body: 'black', step: 22, cav: [12, 12], pad: 5 },
    'pin-header-254': { body: 'black', step: 22, cav: [12, 12], pad: 5 },
    'pin-header-200': { body: 'black', step: 20, cav: [11, 11], pad: 4 },
    'pin-header-127': { body: 'black', step: 18, cav: [10, 10], pad: 4 },
    dupont: { body: 'black', step: 22, cav: [12, 12], pad: 5 },
    idc: { body: 'black', step: 22, cav: [12, 12], pad: 7, shroud: true },
    'swd-10': { body: 'black', step: 20, cav: [11, 11], pad: 7, shroud: true },
    'd-sub': { profile: 'dsub', body: 'metal' }, 'de-9': { profile: 'dsub', body: 'metal' },
    'db-15': { profile: 'dsub', body: 'metal' }, 'db-25': { profile: 'dsub', body: 'metal' },
    // Fuses
    'midi-fuse': { profile: 'fuse', body: 'black', fuseKind: 'midi' },
    'mini-blade': { profile: 'fuse', body: 'orange', fuseKind: 'blade', bladeScale: 0.85 },
    'ato-blade': { profile: 'fuse', body: 'blue', fuseKind: 'blade', bladeScale: 1.0 },
    fuse: { profile: 'fuse', body: 'blue', fuseKind: 'blade', bladeScale: 1.0 },
    // RF, AC & bare terminations
    sma: { profile: 'coax', body: 'brass', hex: true }, bnc: { profile: 'coax', body: 'metal', hex: false },
    barrel: { profile: 'circular', body: 'black', radius: 18, cavR: 5.5, knurl: false },
    'iec-c13': { profile: 'iec', body: 'black' }, 'iec-c14': { profile: 'iec', body: 'black' },
    stud: { body: 'none', step: 30, cav: [15, 15], pad: 7, ring: true },
    spade: { body: 'none', step: 28, cav: [20, 8], pad: 7 },
    solder: { body: 'none', step: 24, cav: [16, 11], pad: 6, blob: true },
    lead: { body: 'none', step: 22, cav: [11, 11], pad: 5, round: true },
    plug: { body: 'gray', step: 24, cav: [14, 14], pad: 6 },
  };
  const family = (t) => {
    const raw = String(t || '').toLowerCase();
    if (KINDS[raw]) return KINDS[raw];
    const stripped = raw.replace(/-\d+(?:x\d+)?p?$/, '');
    if (KINDS[stripped]) return KINDS[stripped];
    const stripped2 = stripped.replace(/-\d+(?:x\d+)?p?$/, '');
    return KINDS[stripped2] || KINDS.plug;
  };
  const FILLS = { body: 'hs gray', white: 'hs white', black: 'hs black', yellow: 'hs yellow', orange: 'hs orange', red: 'hs red', blue: 'hs blue', green: 'hs green', gray: 'hs gray', clear: 'hs clear', metal: 'hs metal', brass: 'hs brass', dark: 'dark' };

  /** Draw one keyed D-shaped (chamfered top corners) or square cavity centered at (x, y). */
  const cavKeyed = (x, y, cw, ch, keyed, cls) => keyed
    ? s('path', { class: cls, d: `M${x - cw / 2 + 4} ${y - ch / 2}h${cw - 8}l4 4v${ch - 4}h-${cw}v-${ch - 4}z` })
    : s('rect', { class: cls, x: x - cw / 2, y: y - ch / 2, width: cw, height: ch, rx: 2 });

  /** Where every cavity goes, and the housing round them. x runs across, y down, from the top left. */
  function plug(p, only) {
    const g = s('g', {}); const at = new Map(); const used = new Map((p.pins || []).map((q) => [q.n, q]));
    const all = only || Array.from({ length: Math.max(1, p.count || 1) }, (_, i) => String(i + 1));
    if (p.art) {
      const k = Math.min(96 / p.art.size[0], 150 / p.art.size[1], 9); const G = s('g', { transform: `scale(${k})` });
      for (const q of p.art.shapes) G.append(q.d ? s('path', { d: q.d, class: FILLS[q.fill] || 'hs gray', 'vector-effect': 'non-scaling-stroke' }) : q.r != null ? s('circle', { cx: q.at[0], cy: q.at[1], r: q.r, class: FILLS[q.fill] || 'hs gray', 'vector-effect': 'non-scaling-stroke' }) : s('rect', { x: q.at[0], y: q.at[1], width: q.size[0], height: q.size[1], rx: q.round || 0, class: FILLS[q.fill] || 'hs gray', 'vector-effect': 'non-scaling-stroke' }));
      g.append(G); for (const [n, v] of Object.entries(p.art.pins)) at.set(n, [v[0] * k, v[1] * k, Math.max(6, (p.art.pin * k) / 2)]);
      return { g, at, w: p.art.size[0] * k, h: p.art.size[1] * k, used, all: Object.keys(p.art.pins), free: true, padL: 4, padR: 4 };
    }
    const F = family(p.type);

    // --- Specialized profiles (USB-C, USB-A, USB-B, XT, Anderson, Deans, Deutsch, Circular, RJ45, D-Sub, Fuse, Coax, IEC) ---
    if (F.profile === 'usbc') {
      const w = 26; const h = Math.max(62, all.length * 14 + 14);
      g.append(
        s('rect', { class: 'hs metal', x: 0, y: 0, width: w, height: h, rx: w / 2 }),
        s('rect', { class: 'cv', x: 3.5, y: 3.5, width: w - 7, height: h - 7, rx: (w - 7) / 2 }),
        s('rect', { class: 'hs black', x: w / 2 - 2.4, y: 9, width: 4.8, height: h - 18, rx: 1.5 }),
      );
      all.forEach((n, i) => {
        const y = 13 + ((h - 26) * (all.length === 1 ? 0.5 : i / (all.length - 1)));
        at.set(n, [w / 2, y, 5.5]);
        g.append(s('rect', { class: 'hs brass', x: w / 2 - 4.2, y: y - 1.6, width: 8.4, height: 3.2, rx: 0.8 }));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'usba') {
      const w = 26; const h = Math.max(64, all.length * 14 + 12);
      g.append(
        s('rect', { class: 'hs metal', x: 0, y: 0, width: w, height: h, rx: 2 }),
        s('rect', { class: 'cv', x: 3, y: 3, width: w - 6, height: h - 6, rx: 1 }),
        s('rect', { class: 'hs white', x: 5, y: 6, width: 7.5, height: h - 12, rx: 1 }),
      );
      all.forEach((n, i) => {
        const y = 12 + ((h - 24) * (all.length === 1 ? 0.5 : i / (all.length - 1)));
        at.set(n, [w / 2 + 2, y, 5.5]);
        g.append(s('rect', { class: 'hs brass', x: 12.2, y: y - 2, width: 3.2, height: 4, rx: 0.5 }));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'usbb') {
      const w = 36; const h = 42;
      g.append(
        s('path', { class: 'hs metal', d: `M8 0H${w - 8}L${w} 8V${h - 2}Q${w} ${h} ${w - 2} ${h}H2Q0 ${h} 0 ${h - 2}V8Z` }),
        s('path', { class: 'cv', d: `M9.5 3.5H${w - 9.5}L${w - 3.5} 9.5V${h - 3.5}H3.5V9.5Z` }),
        s('rect', { class: 'hs white', x: 11, y: 12, width: w - 22, height: h - 22, rx: 1.5 }),
      );
      const pts = [[12, 13], [w - 12, 13], [w - 12, h - 11], [12, h - 11]];
      all.forEach((n, i) => { const [px, py] = pts[i % pts.length]; at.set(n, [px, py, 5.5]); });
      return { g, at, w, h, used, all, two: all.length > 2, per: Math.ceil(all.length / 2), padL: 6, padR: 6 };
    }
    if (F.profile === 'xt') {
      const cw = F.cav[0]; const w = cw + F.pad * 2 + 4; const h = all.length * F.step - (F.step - cw) + F.pad * 2 + 6;
      const ch = Math.min(11, w * 0.32);
      // Authentic single-end D-shaped chamfer at the bottom (negative) end, square top (+) end
      g.append(s('path', { class: `hs ${F.body}`, d: `M3 0H${w - 3}Q${w} 0 ${w} 3V${h - ch}L${w - ch} ${h}H${ch}L0 ${h - ch}V3Q0 0 3 0Z` }));
      if (F.cap) g.append(s('rect', { class: 'hs black', x: 1.5, y: 1.5, width: w - 3, height: 6, rx: 1.5 }));
      all.forEach((n, i) => {
        const x = w / 2; const y = F.pad + 3 + i * F.step + cw / 2;
        at.set(n, [x, y, cw / 2]);
        const e = used.has(n) ? '' : ' e';
        g.append(s('circle', { class: 'hs brass', cx: x, cy: y, r: cw / 2 + 2.4 }), s('circle', { class: `cv${e}`, cx: x, cy: y, r: cw / 2 - 0.5 }));
        if (all.length === 2) g.append(s('text', { x, y: i === 0 ? y - cw / 2 - 4 : y + cw / 2 + 9.5, class: 'pol' }, i === 0 ? '+' : '−'));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'anderson') {
      const cw = F.cav[0]; const w = cw + F.pad * 2 + 8; const rowH = F.step; const h = all.length * rowH + 6;
      all.forEach((n, i) => {
        const y0 = 3 + i * rowH; const col = i % 2 === 0 ? 'red' : 'black';
        g.append(
          s('rect', { class: `hs ${col}`, x: 3, y: y0, width: w - 6, height: rowH - 2, rx: 2 }),
          // Dovetail interlocking tabs on sides
          s('path', { class: `hs ${col}`, d: `M3 ${y0 + 5}L0 ${y0 + 7}V${y0 + rowH - 9}L3 ${y0 + rowH - 7}Z` }),
          s('path', { class: `hs ${col}`, d: `M${w - 3} ${y0 + 5}L${w} ${y0 + 7}V${y0 + rowH - 9}L${w - 3} ${y0 + rowH - 7}Z` }),
        );
        const x = w / 2; const y = y0 + (rowH - 2) / 2;
        at.set(n, [x, y, cw / 2]);
        const e = used.has(n) ? '' : ' e';
        g.append(s('rect', { class: `cv${e}`, x: x - cw / 2, y: y - cw / 2 + 1, width: cw, height: cw - 2, rx: 1.5 }));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'deans') {
      const w = 34; const h = Math.max(46, all.length * 24 + 8);
      g.append(s('rect', { class: 'hs red', x: 0, y: 0, width: w, height: h, rx: 4 }));
      all.forEach((n, i) => {
        const x = w / 2; const y = 15 + i * 22;
        at.set(n, [x, y, 6.5]);
        const e = used.has(n) ? '' : ' e';
        if (i % 2 === 0) g.append(s('rect', { class: `cv${e}`, x: x - 9, y: y - 3.2, width: 18, height: 6.4, rx: 1 }));
        else g.append(s('rect', { class: `cv${e}`, x: x - 3.2, y: y - 9, width: 6.4, height: 18, rx: 1 }));
        if (all.length === 2) g.append(s('text', { x: x + (i === 0 ? 12 : 10), y: y + 3, class: 'pol inv' }, i === 0 ? '+' : '−'));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'deutsch') {
      const two = (p.rows === 2 || all.length >= 4) && all.length > 1;
      const per = two ? Math.ceil(all.length / 2) : all.length;
      const cw = F.cav[0]; const gap = cw + 10; const w = (two ? 2 : 1) * gap - 10 + F.pad * 2 + (two ? 8 : 0);
      const h = per * F.step - (F.step - cw) + F.pad * 2;
      // Top clip + sealed rounded-chamfer Deutsch gray housing + center orange/green wedge-lock bar
      g.append(
        s('rect', { class: 'hs gray', x: w / 2 - 7, y: -5, width: 14, height: 6, rx: 2 }),
        s('path', { class: 'hs gray', d: `M6 0H${w - 6}L${w} 6V${h - 6}L${w - 6} ${h}H6L0 ${h - 6}V6Z` }),
      );
      if (two) g.append(s('rect', { class: `hs ${F.wedge}`, x: w / 2 - 3, y: 6, width: 6, height: h - 12, rx: 1.5 }));
      all.forEach((n, i) => {
        const c = two ? Math.floor(i / per) : 0; const r = two ? i % per : i;
        const x = two ? (c === 0 ? F.pad + cw / 2 : w - F.pad - cw / 2) : w / 2;
        const y = F.pad + r * F.step + cw / 2;
        at.set(n, [x, y, cw / 2]);
        const e = used.has(n) ? '' : ' e';
        g.append(s('circle', { class: `cv${e}`, cx: x, cy: y, r: cw / 2 }));
      });
      return { g, at, w, h, used, all, two, per, padL: 6, padR: 6 };
    }
    if (F.profile === 'circular') {
      const R = F.radius + (all.length > 6 ? 6 : 0); const w = R * 2 + 4; const h = R * 2 + 4; const cx = w / 2; const cy = h / 2;
      if (F.knurl) g.append(s('circle', { class: `hs ${F.collar || F.body}`, cx, cy, r: R + 2, 'stroke-dasharray': '4 2.2' }));
      g.append(
        s('circle', { class: `hs ${F.body}`, cx, cy, r: R - 1 }),
        s('circle', { class: 'hs black', cx, cy, r: R - 5.5 }),
        // Keyway notch at 12 o'clock
        s('rect', { class: `hs ${F.body}`, x: cx - 3, y: cy - R + 1, width: 6, height: 5.5, rx: 1 }),
      );
      const count = all.length;
      const hasCenter = count === 1 || count === 5 || count >= 7;
      const ringCount = hasCenter ? count - 1 : count;
      const ringR = ringCount > 0 ? R * 0.52 : 0;
      const cr = Math.min(F.cavR, ringCount > 6 ? 4.8 : F.cavR);
      all.forEach((n, i) => {
        let px = cx; let py = cy;
        if (hasCenter && i === count - 1) { px = cx; py = cy; }
        else {
          const ang = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, ringCount) + (ringCount === 2 ? Math.PI / 2 : 0);
          px = cx + Math.cos(ang) * ringR; py = cy + Math.sin(ang) * ringR;
        }
        at.set(n, [px, py, Math.max(5.5, cr)]);
        const e = used.has(n) ? '' : ' e';
        g.append(s('circle', { class: `cv${e}`, cx: px, cy: py, r: cr }));
      });
      return { g, at, w, h, used, all, two: count > 2, per: count, circular: true, padL: 6, padR: 6 };
    }
    if (F.profile === 'rj45') {
      const w = 36; const h = Math.max(76, all.length * 10 + 18);
      // 8P8C stepped housing with locking-tab shoulder on left
      g.append(
        s('path', { class: 'hs clear', d: `M6 0H${w - 2}Q${w} 0 ${w} 2V${h - 2}Q${w} ${h} ${w - 2} ${h}H6V${h - 14}H0V14H6Z` }),
        s('rect', { class: 'hs black', x: 10, y: 7, width: w - 16, height: h - 14, rx: 1.5 }),
      );
      all.forEach((n, i) => {
        const y = 12 + ((h - 24) * (all.length === 1 ? 0.5 : i / (all.length - 1)));
        at.set(n, [w - 10, y, 5.2]);
        g.append(s('rect', { class: 'hs brass', x: w - 15, y: y - 1.8, width: 10, height: 3.6, rx: 0.6 }));
      });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'dsub') {
      const col0 = Math.ceil(all.length / 2); const col1 = all.length - col0;
      const step = 15; const innerH = Math.max(36, col0 * step + 12); const ear = 12; const w = 38; const h = innerH + ear * 2;
      // Mounting flange ears + trapezoidal D-shell
      g.append(
        s('rect', { class: 'hs metal', x: 8, y: 0, width: w - 16, height: h, rx: 4 }),
        s('circle', { class: 'cv', cx: w / 2, cy: ear / 2, r: 3.2 }),
        s('circle', { class: 'cv', cx: w / 2, cy: h - ear / 2, r: 3.2 }),
        s('path', { class: 'hs black', d: `M5 ${ear + 4}L${w - 4} ${ear}V${h - ear}L5 ${h - ear - 4}Z` }),
      );
      all.forEach((n, i) => {
        const isCol1 = i >= col0;
        const r = isCol1 ? i - col0 : i;
        const px = isCol1 ? w * 0.34 : w * 0.66;
        const py = ear + 8 + (isCol1 ? (r + 0.5) * step : r * step);
        at.set(n, [px, py, 5.2]);
        const e = used.has(n) ? '' : ' e';
        g.append(s('circle', { class: `cv${e}`, cx: px, cy: py, r: 4.5 }));
      });
      return { g, at, w, h, used, all, two: col1 > 0, per: col0, padL: 6, padR: 6 };
    }
    if (F.profile === 'fuse') {
      if (F.fuseKind === 'midi') {
        const w = 28; const h = 72;
        g.append(
          s('rect', { class: 'hs metal', x: 6, y: 0, width: w - 12, height: h, rx: 6 }),
          s('rect', { class: 'hs black', x: 1, y: 17, width: w - 2, height: h - 34, rx: 3 }),
          s('rect', { class: 'hs clear', x: 7, y: 27, width: w - 14, height: 18, rx: 2 }),
          s('path', { class: 'thr', d: `M${w / 2} 29v14` }),
        );
        const pts = [[w / 2, 9], [w / 2, h - 9]];
        all.forEach((n, i) => { const [px, py] = pts[i % 2]; at.set(n, [px, py, 6]); g.append(s('circle', { class: 'cv', cx: px, cy: py, r: 4.5 })); });
        return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
      }
      const sc = F.bladeScale || 1; const w = Math.round(28 * sc); const h = Math.round(52 * sc);
      g.append(
        s('rect', { class: `hs ${F.body}`, x: 2, y: 0, width: w - 4, height: h, rx: 3 }),
        s('rect', { class: 'hs metal', x: w - 4, y: 6, width: 6, height: 11, rx: 1 }),
        s('rect', { class: 'hs metal', x: w - 4, y: h - 17, width: 6, height: 11, rx: 1 }),
        s('path', { class: 'thr', d: `M${w / 2} 11Q${w / 2 - 5} ${h / 2} ${w / 2} ${h - 11}` }),
      );
      const pts = [[w / 2, 12], [w / 2, h - 12]];
      all.forEach((n, i) => { const [px, py] = pts[i % 2]; at.set(n, [px, py, 6]); });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 8 };
    }
    if (F.profile === 'coax') {
      const R = 17; const w = R * 2 + 4; const h = R * 2 + 4; const cx = w / 2; const cy = h / 2;
      if (F.hex) {
        const pts = Array.from({ length: 6 }, (_, k) => { const a = (k * Math.PI) / 3; return `${(cx + R * Math.cos(a)).toFixed(1)} ${(cy + R * Math.sin(a)).toFixed(1)}`; }).join('L');
        g.append(s('path', { class: `hs ${F.body}`, d: `M${pts}Z` }));
      } else g.append(s('circle', { class: `hs ${F.body}`, cx, cy, r: R }));
      g.append(s('circle', { class: 'hs white', cx, cy, r: R * 0.58 }), s('circle', { class: 'hs brass', cx, cy, r: 4 }));
      all.forEach((n, i) => at.set(n, i === 0 ? [cx, cy, 5.5] : [cx, cy + R * 0.72, 5.5]));
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }
    if (F.profile === 'iec') {
      const w = 36; const h = 50;
      g.append(s('path', { class: 'hs black', d: `M8 0H${w - 8}L${w} 9V${h - 3}Q${w} ${h} ${w - 3} ${h}H3Q0 ${h} 0 ${h - 3}V9Z` }));
      const pts = [[11, 35], [w / 2, 16], [w - 11, 35]];
      all.forEach((n, i) => { const [px, py] = pts[i % 3]; at.set(n, [px, py, 5.5]); g.append(s('rect', { class: 'hs metal', x: px - 2, y: py - 5, width: 4, height: 10, rx: 0.8 })); });
      return { g, at, w, h, used, all, two: false, per: all.length, padL: 6, padR: 6 };
    }

    // --- Standard 1-row and 2-row rectangular housings (JST, Molex, Phoenix, WAGO, Headers, Bare) ---
    const two = p.rows === 2 && all.length > 1;
    const per = two ? Math.ceil(all.length / 2) : all.length;
    const cw = F.cav[0]; const ch = F.cav[1];
    const step = two ? Math.max(F.step, 26) : F.step;
    const gap = cw + 6;
    const w = (two ? 2 : 1) * gap - 6 + F.pad * 2;
    const h = per * step - (step - ch) + F.pad * 2;
    let padL = 6; let padR = 6;
    if (F.latch && p.latch) {
      const x = p.latch === 'top' ? -7 : w - 1;
      g.append(s('rect', { class: `hs ${F.body}`, x, y: h / 2 - Math.min(13, h * 0.32), width: 8, height: Math.min(26, h * 0.64), rx: 2 }));
      if (p.latch === 'top') padL = Math.max(padL, 9); else padR = Math.max(padR, 9);
    }
    if (F.lockTab) {
      const x = p.latch === 'bottom' ? w - 1 : -5;
      g.append(s('rect', { class: `hs ${F.body}`, x, y: h / 2 - Math.min(10, h * 0.25), width: 6, height: Math.min(20, h * 0.5), rx: 1.5 }));
      if (p.latch === 'bottom') padR = Math.max(padR, 7); else padL = Math.max(padL, 7);
    }
    if (F.ribs && p.latch) {
      for (const f of [0.22, 0.78]) g.append(s('rect', { class: `hs ${F.body}`, x: p.latch === 'top' ? -4 : w - 1, y: h * f - 3, width: 5, height: 6 }));
      if (p.latch === 'top') padL = Math.max(padL, 6); else padR = Math.max(padR, 6);
    }
    if (F.ears) {
      g.append(s('rect', { class: `hs ${F.body}`, x: 2, y: -3, width: w - 4, height: 4, rx: 1 }), s('rect', { class: `hs ${F.body}`, x: 2, y: h - 1, width: w - 4, height: 4, rx: 1 }));
    }
    if (F.ramp) {
      g.append(s('rect', { class: `hs ${F.body}`, x: -3.5, y: 2, width: 4, height: h - 4, rx: 1 }));
      padL = Math.max(padL, 6);
    }
    if (F.levers) {
      for (let i = 0; i < per; i++) g.append(s('rect', { class: 'hs orange', x: w - 2, y: F.pad + i * step - 1, width: 12, height: ch + 2, rx: 2 }));
      padR = Math.max(padR, 14);
    }
    g.append(s('rect', { class: `hs ${F.body}`, width: w, height: h, rx: F.body === 'none' ? 7 : 3 }));
    if (F.shroud) {
      // Shrouded box header inner recess + center polarizing keyway notch
      g.append(
        s('rect', { class: 'cv', x: 3, y: 3, width: w - 6, height: h - 6, rx: 1.5 }),
        s('rect', { class: `hs ${F.body}`, x: -1, y: h / 2 - 5, width: 5, height: 10, rx: 1 }),
      );
    }
    if (F.screws) padR = Math.max(padR, 17);
    all.forEach((n, i) => {
      const c = two ? Math.floor(i / per) : 0;
      const r = two ? i % per : i;
      const x = F.pad + c * gap + cw / 2;
      const y = F.pad + r * step + ch / 2;
      at.set(n, [x, y, Math.min(cw, ch) / 2, c]);
      const e = used.has(n) ? '' : ' e';
      if (F.ring) g.append(s('circle', { class: 'hs metal', cx: x, cy: y, r: cw / 2 + 3.5 }));
      if (F.blob) g.append(s('ellipse', { class: 'hs metal', cx: x, cy: y, rx: cw / 2 + 3, ry: ch / 2 + 3 }));
      if (F.round || F.ring || F.blob) g.append(s('circle', { class: `cv${e}`, cx: x, cy: y, r: Math.min(cw, ch) / 2 }));
      else if (F.mix) g.append(cavKeyed(x, y, cw, ch, ((r + c) % 2) === 1, `cv${e}`));
      else g.append(s('rect', { class: `cv${e}`, x: x - cw / 2, y: y - ch / 2, width: cw, height: ch, rx: 2 }));
      if (F.screws) g.append(s('circle', { class: 'hs metal', cx: w + 8, cy: y, r: 6 }), s('path', { class: 'thr', d: `M${w + 4} ${y}h8` }));
    });
    return { g, at, w, h, used, all, two, per, step, padL, padR };
  }

  const cut = (x, n) => (String(x || '').length > n ? `${String(x).slice(0, n - 1)}…` : String(x || ''));

  /** Spread label Y positions vertically so adjacent labels never collide. */
  function spreadY(rows, minGap) {
    rows.sort((a, b) => a.y - b.y);
    for (let i = 1; i < rows.length; i++) {
      if (rows[i].y - rows[i - 1].y < minGap) rows[i].y = rows[i - 1].y + minGap;
    }
    return rows;
  }

  /** Both ends of a harness with every wire from cavity to cavity. `ink(color)` gives a wire's color. */
  function harness(h, ink) {
    const W = 440; const M = 104;
    const g = s('g', {}); const wires = s('g', {}); const nums = s('g', {}); const pos = new Map();
    const col = (list, right) => {
      let y = 0;
      for (const p of list) {
        const anchor = right ? 'end' : 'start'; const tx = right ? W - 2 : 2;
        g.append(
          s('text', { x: tx, y: y + 12, class: 'h', 'text-anchor': anchor }, cut(`${p.on}`, 22)),
          s('text', { x: tx, y: y + 27, class: 'q', 'text-anchor': anchor }, cut(p.name, 22)),
          s('text', { x: tx, y: y + 42, class: 'q', 'text-anchor': anchor }, cut(p.label + (p.part ? `, ${p.part}` : ''), 24)),
        );
        y += 54;
        const q = plug(p, p.bare || p.count > 16 ? p.pins.map((z) => z.n) : null);
        for (const z of p.pins) if (!q.at.has(z.n)) q.at.set(z.n, [q.w / 2, q.h, 6, 0]);
        const x = right ? W - M - q.w : M;
        q.g.setAttribute('transform', `translate(${x} ${y})`);
        g.append(q.g);
        // Pin-1 orientation triangle on ALL non-bare plugs (both 1-row and 2-row!)
        const padSide = right ? (q.padR || 6) : (q.padL || 6);
        let mkExtra = 0;
        if (!p.bare && !q.free && q.at.has('1')) {
          const [, py] = q.at.get('1');
          const mx = right ? x + q.w + Math.max(9, padSide + 3) : x - Math.max(9, padSide + 3);
          g.append(s('path', { class: 'mk', d: right ? `M${mx} ${y + py - 4.5}v9l-6 -4.5z` : `M${mx} ${y + py - 4.5}v9l6 -4.5z` }));
          mkExtra = 9;
        }
        // Build side labels outside all hardware features (screws, levers, latches, pin-1 arrow) with de-overlap
        const labelRows = [];
        for (const n of q.all) {
          const v = q.at.get(n); if (!v) continue;
          const z = q.used.get(n); const must = (p.leave || []).includes(n);
          const sig = z ? z.signal || (p.signals && p.signals[n]) || '' : must ? 'leave empty' : p.bare ? '' : 'empty';
          labelRows.push({
            n,
            y0: y + v[1],
            y: y + v[1],
            cls: z ? '' : must ? 'm' : 'q',
            text: q.two || q.circular || q.free ? `${n} ${sig}`.trim() : sig,
            title: `${n} ${z ? z.signal || (p.signals && p.signals[n]) || '' : must ? `leave empty${p.signals && p.signals[n] ? `, ${p.signals[n]}` : ''}` : 'empty'}`,
          });
        }
        spreadY(labelRows, 13);
        const lx = right
          ? Math.min(W - 44, x + q.w + Math.max(14, padSide + mkExtra + 5))
          : Math.max(44, x - Math.max(14, padSide + mkExtra + 5));
        const maxChars = Math.max(7, Math.floor((right ? W - lx - 2 : lx - 2) / 6.5));
        for (const r of labelRows) {
          if (Math.abs(r.y - r.y0) > 4) {
            const xEdge = right ? x + q.w + padSide + 1 : x - padSide - 1;
            const xTip = right ? lx - 3 : lx + 3;
            g.append(s('path', { class: 'tick', d: `M${xEdge} ${r.y0}L${xTip} ${r.y}` }));
          }
          g.append(s('text', { x: lx, y: r.y + 3.8, class: r.cls, 'text-anchor': right ? 'start' : 'end' }, cut(r.text, maxChars), s('title', {}, r.title)));
        }
        for (const n of q.all) {
          const v = q.at.get(n); if (!v) continue;
          const z = q.used.get(n);
          const colInk = z ? ink(z.color) : '';
          if (z) nums.append(s('circle', { cx: x + v[0], cy: y + v[1], r: Math.max(6.2, Math.min(8.5, v[2] - 0.8)), fill: colInk, stroke: '#0008', 'stroke-width': 0.8 }));
          const light = z && (isLightColor(colInk) || /^(WHT|YLW|PE)$/.test(z.color));
          nums.append(s('text', { x: x + v[0], y: y + v[1] + 3.6, class: `cn1${z ? (light ? ' k' : '') : ' e'}` }, cut(n, 3)));
          const info = {
            pt: [x + v[0], y + v[1]],
            right,
            outer: q.two ? (right ? v[3] === 1 : v[3] === 0) : false,
            exitX: right ? x - 4 : x + q.w + 4,
          };
          const ports = p.ports || [];
          pos.set(`${p.end}/${p.device}/${ports.join('|')}/${n}`, info);
          for (const pt of ports) pos.set(`${p.end}/${p.device}/${pt}/${n}`, info);
          pos.set(`${p.end}/${p.device}/*/${n}`, info);
        }
        const bottomLabelY = labelRows.length ? labelRows[labelRows.length - 1].y + 10 : y + q.h;
        y = Math.max(y + q.h, bottomLabelY) + 22;
      }
      return y;
    };
    const H = Math.max(col(h.plugs.filter((p) => p.end === 'a'), false), col(h.plugs.filter((p) => p.end === 'b'), true), 60);
    const lookup = (e, v) => {
      const parts = String(v || '').split('.');
      if (parts.length < 3) return null;
      const [dev, portStr, pin] = parts;
      const direct = pos.get(`${e}/${dev}/${portStr}/${pin}`);
      if (direct) return direct;
      for (const pt of portStr.split('|')) {
        const hit = pos.get(`${e}/${dev}/${pt}/${pin}`);
        if (hit) return hit;
      }
      return pos.get(`${e}/${dev}/*/${pin}`) || null;
    };
    let wireIdx = 0;
    for (const w of h.pins) {
      const a = lookup('a', w.a); const b = lookup('b', w.b);
      if (!a && !b) continue;
      const A = a ? a.pt : [W / 2, b.pt[1]];
      const B = b ? b.pt : [W / 2, a.pt[1]];
      let d;
      if (a && b && a.right === b.right) {
        // Same-side loopback: arc outward into the center gap rather than crossing through the housing
        const dir = a.right ? -1 : 1;
        const bow = 36 + (wireIdx % 4) * 10;
        const cx = (a.right ? Math.min(a.exitX, b.exitX) : Math.max(a.exitX, b.exitX)) + dir * bow;
        d = `M${A[0]} ${A[1]}C${cx} ${A[1]} ${cx} ${B[1]} ${B[0]} ${B[1]}`;
      } else {
        const span = Math.abs(B[0] - A[0]);
        const m = Math.max(32, span * 0.42);
        const dirA = a && a.right ? -1 : 1;
        const dirB = b && !b.right ? 1 : -1;
        // On 2-row outer columns, lift slightly as wire leaves the cavity so it doesn't slash directly over inner-column pins
        const liftA = a && a.outer ? (wireIdx % 2 ? -9 : 9) : 0;
        const liftB = b && b.outer ? (wireIdx % 2 ? -9 : 9) : 0;
        d = `M${A[0]} ${A[1]}C${A[0] + dirA * m} ${A[1] + liftA} ${B[0] + dirB * m} ${B[1] + liftB} ${B[0]} ${B[1]}`;
      }
      wireIdx++;
      wires.append(
        s('path', { class: 'o', d }),
        s('path', { class: 'w', d, stroke: ink(w.color) }),
        ...(w.color === 'PE' ? [s('path', { class: 'w', d, stroke: '#f2d21b', 'stroke-dasharray': '6 6' })] : []),
      );
    }
    g.append(wires, nums);
    return s('svg', { class: 'art', viewBox: `0 -4 ${W} ${H + 6}`, width: '100%', role: 'img', 'aria-label': `${h.id}: both connectors from the wire side, with every wire` }, g);
  }

  window.__VERIMENT_ART__ = { CSS, fastener, named, tool, plug, harness, family, KINDS };
})();
