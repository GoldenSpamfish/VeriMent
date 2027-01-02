/* Cables, hoses and ribbons that bend while a run plays (`soft` in a run, made by env_core/cable_view.py). Colored by how tight they bend against what they may. */
(function () {
  'use strict';
  const TOP = 1.5; // where the scale ends: one and a half times as tight as allowed
  const STOPS = [[0, [0.35, 0.55, 0.75]], [0.5, [0.25, 0.68, 0.45]], [0.8, [0.93, 0.76, 0.2]], [1, [0.94, 0.45, 0.13]]];
  const OVER = [1, 0.1, 0.85];
  function color(u) {
    if (u > 1.002) return OVER;
    for (let i = 1; i < STOPS.length; i++) if (u <= STOPS[i][0] || i === STOPS.length - 1) { const a = STOPS[i - 1]; const b = STOPS[i]; const f = Math.max(0, Math.min(1, (u - a[0]) / (b[0] - a[0]))); return a[1].map((c, k) => c + (b[1][k] - c) * f); }
    return OVER;
  }
  const bytes = (b64) => { const s = atob(b64); const a = new Uint8Array(s.length); for (let i = 0; i < a.length; i++) a[i] = s.charCodeAt(i); return a; };
  const CSS = `.sfKey{position:absolute;left:14px;top:14px;z-index:21;background:var(--glass);border:1px solid var(--line);border-radius:12px;padding:10px 12px;color:var(--ink);font-size:12px;width:210px;pointer-events:none}.sfKey b{display:block;font-weight:600;margin-bottom:6px}.sfKey i{display:block;height:10px;border-radius:5px;position:relative}.sfKey i:after{content:"";position:absolute;left:66.67%;top:-3px;height:16px;width:2px;background:var(--ink)}.sfKey p{display:flex;justify-content:space-between;margin:5px 0 0;color:var(--ink2);font-variant-numeric:tabular-nums}.sfKey p span:nth-child(3){color:var(--ink);font-weight:600}@media(max-width:860px){.sfKey{top:auto;bottom:calc(var(--sheet,0px) + 66px);left:12px;right:auto;width:180px}}`;

  /** Points at time t, straight between two frames. */
  function between(s, t) {
    const T = s.t; let i = 0; while (i + 2 < T.length && T[i + 1] <= t) i++;
    const j = Math.min(i + 1, T.length - 1); const u = j === i ? 0 : Math.max(0, Math.min(1, (t - T[i]) / (T[j] - T[i])));
    const n = s.n; const P = new Float32Array(n * 3); const C = new Float32Array(n);
    for (let k = 0; k < n; k++) { C[k] = s.use[i * n + k] + (s.use[j * n + k] - s.use[i * n + k]) * u; for (let q = 0; q < 3; q++) { const a = s.pts[(i * n + k) * 3 + q]; P[k * 3 + q] = a + (s.pts[(j * n + k) * 3 + q] - a) * u; } }
    return { P, C };
  }
  function read(d) {
    const q = new Uint16Array(bytes(d.points_q16_b64).buffer); const pts = new Float32Array(q.length);
    for (let i = 0; i < q.length; i++) pts[i] = d.min[i % 3] + q[i] / 65535 * d.span[i % 3];
    return { ...d, pts, use: Float32Array.from(bytes(d.use_b64), (x) => x / 255 * TOP) };
  }
  /** A tube round the points, without twisting on the way. */
  function tube(P, C, r, m, pos, nor, col) {
    const n = C.length; let ux = 0; let uy = 0; let uz = 0;
    for (let i = 0; i < n; i++) {
      const a = Math.max(0, i - 1) * 3; const b = Math.min(n - 1, i + 1) * 3; let tx = P[b] - P[a]; let ty = P[b + 1] - P[a + 1]; let tz = P[b + 2] - P[a + 2]; const l = Math.hypot(tx, ty, tz) || 1; tx /= l; ty /= l; tz /= l;
      if (!i) { if (Math.abs(tx) < 0.8) ux = 1; else uy = 1; }
      let d = ux * tx + uy * ty + uz * tz; ux -= d * tx; uy -= d * ty; uz -= d * tz; d = Math.hypot(ux, uy, uz) || 1; ux /= d; uy /= d; uz /= d;
      const vx = ty * uz - tz * uy; const vy = tz * ux - tx * uz; const vz = tx * uy - ty * ux; const c = color(C[i]);
      for (let k = 0; k < m; k++) { const w = k / m * 2 * Math.PI; const e = Math.cos(w); const f = Math.sin(w); const o = (i * m + k) * 3; const x = ux * e + vx * f; const y = uy * e + vy * f; const z = uz * e + vz * f;
        pos[o] = P[i * 3] + x * r; pos[o + 1] = P[i * 3 + 1] + y * r; pos[o + 2] = P[i * 3 + 2] + z * r; nor[o] = x; nor[o + 1] = y; nor[o + 2] = z; col[o] = c[0]; col[o + 1] = c[1]; col[o + 2] = c[2]; }
    }
  }
  function attach(vp, list, host) {
    const T = window.__VERIMENT_3D__.THREE; const M = 10;
    if (!document.getElementById('sfCss')) { const s = document.createElement('style'); s.id = 'sfCss'; s.textContent = CSS; document.head.append(s); }
    const group = new T.Group(); const S = list.map(read);
    for (const s of S) {
      const g = new T.BufferGeometry(); const at = (k) => { const a = new T.Float32BufferAttribute(new Float32Array(s.n * M * 3), 3); g.setAttribute(k, a); return a; };
      s.pos = at('position'); s.nor = at('normal'); s.col = at('color'); const ix = [];
      for (let i = 0; i + 1 < s.n; i++) for (let k = 0; k < M; k++) { const a = i * M + k; const b = i * M + (k + 1) % M; ix.push(a, b, a + M, b, b + M, a + M); }
      g.setIndex(ix); s.mesh = new T.Mesh(g, new T.MeshPhongMaterial({ vertexColors: true, shininess: 20, clippingPlanes: vp._activeClipPlanes || null, side: T.DoubleSide })); s.mesh.frustumCulled = false; s.mesh.name = s.name; s.mesh.raycast = () => {}; group.add(s.mesh);
    }
    vp.scene.add(group);
    const key = document.createElement('div'); key.className = 'sfKey'; const b = document.createElement('b'); const bar = document.createElement('i'); const nums = document.createElement('p'); key.append(b, bar, nums);
    bar.style.background = `linear-gradient(90deg,${STOPS.map(([u, c]) => `rgb(${c.map((x) => Math.round(x * 255)).join(',')}) ${u / TOP * 100}%`).join(',')},rgb(255,26,217) 66.7%,rgb(255,26,217))`; host.append(key);
    let now = null;
    return {
      seek(t) {
        for (const s of S) {
          const on = t >= s.from - 1e-6 && t < s.to; if (on && now !== s) { now = s; b.textContent = `Tightest bend allowed: ${s.limit} mm`; nums.replaceChildren(...['straight', `${s.limit * 2}`, `${s.limit} mm`, 'too tight'].map((x) => { const e = document.createElement('span'); e.textContent = x; return e; })); }
          const at = Math.max(s.t[0], Math.min(s.t[s.t.length - 1], t)); s.mesh.visible = on || !s.only; if (s.last === at || !s.mesh.visible) continue; s.last = at;
          const { P, C } = between(s, at); tube(P, C, s.radius, M, s.pos.array, s.nor.array, s.col.array); s.pos.needsUpdate = s.nor.needsUpdate = s.col.needsUpdate = true;
        }
      },
      remove() { vp.scene.remove(group); key.remove(); for (const s of S) { s.mesh.geometry.dispose(); s.mesh.material.dispose(); } },
    };
  }
  window.__VERIMENT_SOFT__ = { attach, between, color, read, tube };
})();
