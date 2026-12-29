/* Two tools on the 3D view: a cut you can drag, and measuring that knows points, edges, circles and faces. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
.inBar{position:absolute;left:50%;bottom:calc(var(--sheet,0px) + var(--inBase,0px) + 14px);transform:translateX(-50%);z-index:32;display:flex;flex-wrap:wrap;gap:4px;align-items:center;justify-content:center;background:var(--glass);border:1px solid var(--line);border-radius:11px;padding:6px 8px;font-size:13px;color:var(--ink);max-width:calc(100% - 24px)}.inBar[hidden]{display:none}
.inBar button{border:0;background:none;color:var(--ink);font:inherit;padding:5px 10px;border-radius:7px;min-height:30px;cursor:pointer}.inBar button:hover{background:var(--raise)}.inBar button.on{background:var(--pick);font-weight:600}.inBar input[type=range]{width:190px;accent-color:var(--accent)}.inBar input[type=number]{width:76px;font:inherit;background:var(--sunk);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:4px 6px}.inBar i{width:1px;height:18px;background:var(--line)}
#inMs{position:absolute;left:12px;bottom:calc(var(--sheet,0px) + var(--inBase,0px) + 14px);z-index:33;width:252px;background:var(--glass);border:1px solid var(--line);border-radius:12px;padding:12px 14px;font-size:13px;color:var(--ink)}#inMs[hidden]{display:none}#inMs.inAboveBar{bottom:calc(var(--sheet,0px) + var(--inBase,0px) + var(--inBarH,58px) + 22px)}#inMs h3{margin:0;font-size:13px;font-weight:600;color:var(--ink2)}#inMs .big{font-size:22px;font-weight:650;margin:4px 0 6px;font-variant-numeric:tabular-nums}#inMs dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0}#inMs dt{color:var(--ink3)}#inMs dd{margin:0;font-variant-numeric:tabular-nums}#inMs .row{display:flex;gap:4px;margin-top:9px;flex-wrap:wrap}#inMs .row button{border:1px solid var(--line);background:none;color:var(--ink);font:inherit;padding:4px 9px;border-radius:7px;cursor:pointer}#inMs .row button.on{background:var(--pick);border-color:transparent}#inMs p{margin:0;color:var(--ink3)}
.inTag{position:absolute;left:0;top:0;z-index:21;pointer-events:none;background:var(--accent);color:#fff;border-radius:6px;padding:2px 7px;font-size:12.5px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;will-change:transform}
@media (max-width:860px){.inBar{bottom:calc(var(--sheet,0px) + var(--inBase,0px) + 10px)}#inMs{bottom:calc(var(--sheet,0px) + var(--inBase,0px) + 10px)}#inMs.inAboveBar{bottom:calc(var(--sheet,0px) + var(--inBase,0px) + var(--inBarH,58px) + 18px)}}
@media (max-width:640px){.inBar input[type=range]{width:120px}#inMs{width:auto;right:12px}}`;
  const mm = (v) => `${(Math.abs(v) < 1e-3 ? 0 : v).toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) < 100 ? 2 : 1 })} mm`;
  const deg = (v) => `${v.toFixed(1)}°`;

  /** bridge: vp(), host. Returns {cut, measure, close, onChange} */
  function init(bridge, changed) {
    document.head.appendChild(el('style', '', CSS));
    const T = (window.__VERIMENT_3D__ || {}).THREE; if (!T) return null;
    const v3 = (a) => new T.Vector3(a[0], a[1], a[2]);
    const host = bridge.host;
    let vp = null; let group = null; let tags = []; let tagRev = 0;
    const listeners = new Set();
    if (typeof changed === 'function') listeners.add(changed);
    const notify = () => {
      for (const fn of listeners) {
        try { fn({ cutting: C.on, measuring: on }); } catch (_) { /* listener error */ }
      }
    };
    const onChange = (fn) => {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => listeners.delete(fn);
    };
    const canvas = () => vp.renderer.domElement;
    const colorOf = (name, back) => { const c = getComputedStyle(document.documentElement).getPropertyValue(name).trim(); const m = c.match(/^light-dark\(([^,]+),([^)]+)\)$/); const t = document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light'); return m ? (t === 'dark' ? m[2] : m[1]).trim() : c || back; };
    function ready() {
      const now = bridge.vp(); if (!now || !now.scene) return null;
      if (now !== vp) { drop(cutG); drop(drawnG); drop(hoverG); cutG = null; drawnG = null; hoverG = null; vp = now; group = new T.Group(); group.renderOrder = 990; }
      if (!group.parent) vp.scene.add(group);
      return vp;
    }

    /** A ray from the pointer. */
    const caster = new T.Raycaster();
    function aim(e) { const r = canvas().getBoundingClientRect(); caster.setFromCamera(new T.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1), vp.camera); return r; }
    function hits() {
      const list = [];
      for (const rec of vp._bodyRecords) { if (rec.isPrevGhost || rec.userHidden || !rec.wrapper.visible) continue; const m = rec.resultMesh && rec.resultMesh.visible ? rec.resultMesh : rec.cadMesh; if (m && m.visible) { m.userData.body = rec.name; list.push(m); } }
      return caster.intersectObjects(list, false).find((h) => !(vp._activeClipPlanes.length && vp._clipPlane.distanceToPoint(h.point) < -1e-4)) || null;
    }

    // --- Cut -------------------------------------------------------------------

    const bar = el('div', 'inBar'); bar.hidden = true; host.append(bar);
    const C = { on: false, n: null, d: 0, axis: 'x', side: 1, lo: 0, hi: 1 };
    let cutG = null; let facing = false;
    const slide = el('input'); Object.assign(slide, { type: 'range', step: 'any' }); slide.setAttribute('aria-label', 'Move the cut');
    const box = el('input'); Object.assign(box, { type: 'number', step: '0.5' }); box.setAttribute('aria-label', 'Cut position in mm');
    const btn = (t, title, run) => { const b = el('button', '', t); b.type = 'button'; b.title = title; b.onclick = run; return b; };
    const axes = ['x', 'y', 'z'].map((a) => { const b = btn(a.toUpperCase(), `Cut across ${a.toUpperCase()}`, () => setAxis(a)); b.dataset.a = a; return b; });
    const faceB = btn('Match a face', 'Click a flat face to cut parallel to it', () => { facing = !facing; faceB.classList.toggle('on', facing); canvas().style.cursor = facing ? 'crosshair' : ''; });
    bar.append(...axes, faceB, el('i'), slide, box, el('span', '', 'mm'), el('i'), btn('Flip', 'Show the other side', () => { C.side *= -1; place(); }), btn('Close', 'Stop cutting', () => cut(false)));
    slide.oninput = () => { C.d = +slide.value; place(); };
    box.onchange = () => { C.d = Math.max(C.lo, Math.min(C.hi, +box.value || 0)); place(); };

    function span() {
      const b = vp._bounds; let lo = Infinity; let hi = -Infinity;
      for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) { const d = C.n.x * x + C.n.y * y + C.n.z * z; lo = Math.min(lo, d); hi = Math.max(hi, d); }
      C.lo = lo; C.hi = hi; slide.min = lo; slide.max = hi;
    }
    function setAxis(a, keep) { C.axis = a; C.n = new T.Vector3(a === 'x' ? 1 : 0, a === 'y' ? 1 : 0, a === 'z' ? 1 : 0); C.side = 1; span(); if (!keep) C.d = (C.lo + C.hi) / 2; place(); }
    /** The arrow pair sits in the middle of the cut, so it can be grabbed and pulled. */
    function handle() {
      cutG = new T.Group(); const R = vp._radius || 100; const c = new T.Color(colorOf('--accent', '#1f66d6'));
      const mat = new T.MeshBasicMaterial({ color: c, depthTest: false, transparent: true, opacity: 0.95 });
      for (const s of [1, -1]) { const k = new T.Mesh(new T.ConeGeometry(R * 0.045, R * 0.11, 20), mat); k.position.y = s * R * 0.12; if (s < 0) k.rotation.x = Math.PI; cutG.add(k); }
      cutG.add(new T.Mesh(new T.CylinderGeometry(R * 0.012, R * 0.012, R * 0.14, 12), mat));
      const grab = new T.Mesh(new T.CylinderGeometry(R * 0.09, R * 0.09, R * 0.38, 8), new T.MeshBasicMaterial({ visible: false })); grab.userData.grab = true; cutG.add(grab); cutG.userData.grab = grab;
      cutG.traverse((o) => { o.renderOrder = 995; }); group.add(cutG);
    }
    function place() {
      if (!ready()) return;
      const n = C.n.clone().multiplyScalar(-C.side); vp.sectionAxis = 'free'; vp.cutToScrewActive = false;
      vp._clipPlane.set(n, C.d * C.side);
      if (!vp._activeClipPlanes.length) vp._activeClipPlanes.push(vp._clipPlane);
      vp._syncSectionCapAndStencils();
      if (!cutG) handle();
      const p = new T.Vector3(); vp._bounds.getCenter(p); p.addScaledVector(C.n, C.d - p.dot(C.n)); cutG.position.copy(p); cutG.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), C.n);
      slide.value = C.d; if (document.activeElement !== box) box.value = C.d.toFixed(1);
      for (const b of axes) b.classList.toggle('on', C.axis === b.dataset.a);
      if (vp.requestRender) vp.requestRender();
    }
    function syncLayout() {
      let base = 0;
      const peek = host.querySelector('#peekWrap:not(.hi)');
      if (peek && peek.offsetHeight) base = Math.max(base, peek.offsetHeight + 10);
      const mdBar = host.querySelector('#mdBar:not([hidden])');
      if (mdBar && mdBar.offsetHeight) base = Math.max(base, mdBar.offsetHeight + 10);
      const basePx = `${base}px`;
      bar.style.setProperty('--inBase', basePx);
      ms.style.setProperty('--inBase', basePx);
      if (!on || ms.hidden) { ms.classList.remove('inAboveBar'); return; }
      if (C.on && !bar.hidden) {
        const h = bar.offsetHeight || 52;
        ms.style.setProperty('--inBarH', `${h}px`);
        const br = bar.getBoundingClientRect();
        const mr = ms.getBoundingClientRect();
        ms.classList.toggle('inAboveBar', !br.width || !mr.width || mr.right + 8 > br.left);
      } else {
        ms.classList.remove('inAboveBar');
      }
    }
    function cut(want) {
      const next = Boolean(want);
      if (!next) {
        const was = C.on;
        C.on = false; bar.hidden = true; facing = false; faceB.classList.remove('on');
        releasePull(); down = null;
        const v = vp || bridge.vp();
        if (v) {
          v.sectionAxis = 'off';
          if (v._activeClipPlanes) v._activeClipPlanes.length = 0;
          if (v._syncSectionCapAndStencils) v._syncSectionCapAndStencils();
          if (v.renderer && v.renderer.domElement) v.renderer.domElement.style.cursor = on ? 'crosshair' : '';
          if (v.requestRender) v.requestRender();
        }
        if (cutG) { drop(cutG); cutG = null; }
        syncLayout();
        if (was) notify();
        return;
      }
      if (!ready()) return;
      C.on = true; bar.hidden = false; facing = false; faceB.classList.remove('on');
      canvas().style.cursor = on ? 'crosshair' : '';
      if (!C.n) setAxis('x'); else { span(); place(); }
      notify();
      requestAnimationFrame(syncLayout);
    }

    // --- What was pointed at ---------------------------------------------------

    /** Corner points joined up, sharp edges, and which triangles touch. Worked out once per body. */
    function topo(mesh) {
      const g = mesh.geometry; if (g.userData.topo) return g.userData.topo;
      const p = g.getAttribute('position').array; const ix = g.index ? g.index.array : null; const nt = (ix ? ix.length : p.length / 3) / 3;
      const map = new Map(); const pts = []; const tri = new Int32Array(nt * 3);
      for (let i = 0; i < nt * 3; i++) { const a = (ix ? ix[i] : i) * 3; const k = `${Math.round(p[a] * 100)},${Math.round(p[a + 1] * 100)},${Math.round(p[a + 2] * 100)}`; let j = map.get(k); if (j == null) { j = pts.length; pts.push([p[a], p[a + 1], p[a + 2]]); map.set(k, j); } tri[i] = j; }
      const nrm = new Float32Array(nt * 3); const area = new Float32Array(nt); const edges = new Map();
      for (let t = 0; t < nt; t++) {
        const [a, b, c] = [pts[tri[t * 3]], pts[tri[t * 3 + 1]], pts[tri[t * 3 + 2]]];
        const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]]; const w = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
        const n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]; const l = Math.hypot(...n) || 1e-12; area[t] = l / 2; nrm.set([n[0] / l, n[1] / l, n[2] / l], t * 3);
        for (let e = 0; e < 3; e++) { const i = tri[t * 3 + e]; const j = tri[t * 3 + ((e + 1) % 3)]; if (i === j) continue; const k = i < j ? i * 4294967 + j : j * 4294967 + i; const q = edges.get(k); if (q) q.t.push(t); else edges.set(k, { a: i, b: j, t: [t] }); }
      }
      const near = Array.from({ length: nt }, () => []); const sharp = []; const at = new Map();
      for (const e of edges.values()) {
        const [s, t] = e.t; const d = t == null ? -1 : nrm[s * 3] * nrm[t * 3] + nrm[s * 3 + 1] * nrm[t * 3 + 1] + nrm[s * 3 + 2] * nrm[t * 3 + 2];
        if (t != null) { near[s].push([t, d]); near[t].push([s, d]); }
        if (d < 0.79) { sharp.push(e); for (const v of [e.a, e.b]) { if (!at.has(v)) at.set(v, []); at.get(v).push(e); } }
      }
      return (g.userData.topo = { pts, tri, nrm, area, near, sharp, at });
    }
    const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; const len = (a) => Math.hypot(a[0], a[1], a[2]); const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; const unit = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };

    /** The circle through points that lie on one, or null. */
    function circle(P) {
      if (P.length < 5) return null;
      const c0 = [0, 1, 2].map((i) => P.reduce((t, q) => t + q[i], 0) / P.length); let n = [0, 0, 0];
      for (let i = 0; i < P.length; i++) { const x = cross(sub(P[i], c0), sub(P[(i + 1 + Math.floor(P.length / 4)) % P.length], c0)); if (dot(x, n) < 0) n = sub(n, x); else n = [n[0] + x[0], n[1] + x[1], n[2] + x[2]]; }
      if (len(n) < 1e-9) return null; n = unit(n); const u = unit(cross(Math.abs(n[0]) < 0.8 ? [1, 0, 0] : [0, 1, 0], n)); const w = cross(n, u);
      let sx = 0; let sy = 0; let sxx = 0; let syy = 0; let sxy = 0; let sxz = 0; let syz = 0; let sz = 0; const N = P.length;
      for (const q of P) { const d = sub(q, c0); if (Math.abs(dot(d, n)) > 0.05) return null; const x = dot(d, u); const y = dot(d, w); const z = x * x + y * y; sx += x; sy += y; sxx += x * x; syy += y * y; sxy += x * y; sxz += x * z; syz += y * z; sz += z; }
      const M = [[sxx, sxy, sx, sxz], [sxy, syy, sy, syz], [sx, sy, N, sz]];
      for (let i = 0; i < 3; i++) { let k = i; for (let j = i + 1; j < 3; j++) if (Math.abs(M[j][i]) > Math.abs(M[k][i])) k = j; [M[i], M[k]] = [M[k], M[i]]; if (Math.abs(M[i][i]) < 1e-9) return null; for (let j = 0; j < 3; j++) if (j !== i) { const f = M[j][i] / M[i][i]; for (let c = i; c < 4; c++) M[j][c] -= f * M[i][c]; } }
      const a = M[0][3] / M[0][0] / 2; const b = M[1][3] / M[1][1] / 2; const r = Math.sqrt(M[2][3] / M[2][2] + a * a + b * b);
      const c = [0, 1, 2].map((i) => c0[i] + a * u[i] + b * w[i]);
      return P.every((q) => Math.abs(len(sub(q, c)) - r) < Math.max(0.03, r * 0.012)) ? { c, r, n } : null;
    }
    /** Follow a sharp edge both ways while it stays smooth. */
    function chain(t, e0) {
      const used = new Set([e0]); const line = [e0.a, e0.b]; let closed = false;
      for (const end of [1, 0]) {
        for (let k = 0; k < 4000 && !closed; k++) {
          const v = end ? line[line.length - 1] : line[0]; const w = end ? line[line.length - 2] : line[1]; const dir = unit(sub(t.pts[v], t.pts[w])); const l0 = len(sub(t.pts[v], t.pts[w]));
          let best = null; for (const e of t.at.get(v) || []) { if (used.has(e)) continue; const o = e.a === v ? e.b : e.a; const s = sub(t.pts[o], t.pts[v]); const c = dot(unit(s), dir); if (c > (best ? best.c : 0.7)) best = { e, o, c, l: len(s) }; }
          if (!best || (best.c < 0.9995 && Math.max(best.l, l0) > (best.c < 0.86 ? 1.3 : 6) * Math.min(best.l, l0))) break;
          used.add(best.e); if (best.o === (end ? line[0] : line[line.length - 1])) { closed = true; break; } if (end) line.push(best.o); else line.unshift(best.o);
        }
      }
      return { P: line.map((i) => t.pts[i]), closed };
    }
    function edgeAt(mesh, h, r, e) {
      const t = topo(mesh); const m = mesh.matrixWorld; const L = mesh.worldToLocal(h.point.clone()); const px = new T.Vector3(); let best = null;
      const scr = (q) => { px.set(q[0], q[1], q[2]).applyMatrix4(m).project(vp.camera); return [(px.x * 0.5 + 0.5) * r.width, (-px.y * 0.5 + 0.5) * r.height]; };
      const reach = h.distance * 0.035; const x = e.clientX - r.left; const y = e.clientY - r.top;
      for (const g of t.sharp) {
        const a = t.pts[g.a]; const b = t.pts[g.b]; const d = sub(b, a); const s = Math.max(0, Math.min(1, dot(sub([L.x, L.y, L.z], a), d) / (dot(d, d) || 1))); const q = [a[0] + d[0] * s - L.x, a[1] + d[1] * s - L.y, a[2] + d[2] * s - L.z]; if (len(q) > reach) continue;
        const A = scr(a); const B = scr(b); const u = [B[0] - A[0], B[1] - A[1]]; const k = Math.max(0, Math.min(1, ((x - A[0]) * u[0] + (y - A[1]) * u[1]) / (u[0] ** 2 + u[1] ** 2 || 1))); const far = Math.hypot(A[0] + u[0] * k - x, A[1] + u[1] * k - y); if (far < (best ? best.far : 8)) best = { g, far, A, B };
      }
      if (!best) return null;
      const corner = [[best.g.a, best.A], [best.g.b, best.B]].find(([v, q]) => Math.hypot(q[0] - x, q[1] - y) < 9 && (t.at.get(v) || []).length > 2);
      if (corner) return { kind: 'point', P: [t.pts[corner[0]]] };
      const c = chain(t, best.g); const f = c.P.length > 2 ? circle(c.P) : null;
      if (f) { const L1 = c.P.reduce((s, q, i) => s + (i ? len(sub(q, c.P[i - 1])) : 0), 0) + (c.closed ? len(sub(c.P[0], c.P[c.P.length - 1])) : 0); return { kind: 'circle', P: c.P, closed: c.closed, ...f, length: c.closed ? 2 * Math.PI * f.r : L1 }; }
      const a = c.P[0]; const b = c.P[c.P.length - 1]; const straight = !c.closed && c.P.every((q) => { const d = unit(sub(b, a)); const s = sub(q, a); return len(sub(s, d.map((v) => v * dot(s, d)))) < 0.05; });
      return { kind: straight ? 'line' : 'curve', P: straight ? [a, b] : c.P, closed: c.closed, d: straight ? unit(sub(b, a)) : null, length: c.P.reduce((s, q, i) => s + (i ? len(sub(q, c.P[i - 1])) : 0), 0) };
    }
    function faceAt(mesh, h) {
      const t = topo(mesh); const n0 = [...t.nrm.slice(h.faceIndex * 3, h.faceIndex * 3 + 3)];
      const grow = (ok) => { const seen = new Set([h.faceIndex]); const q = [h.faceIndex]; while (q.length && seen.size < 60000) { const f = q.pop(); for (const [o, d] of t.near[f]) if (!seen.has(o) && ok(o, d)) { seen.add(o); q.push(o); } } return [...seen]; };
      const flat = grow((o) => dot(n0, [t.nrm[o * 3], t.nrm[o * 3 + 1], t.nrm[o * 3 + 2]]) > 0.9999); const A = flat.reduce((s, f) => s + t.area[f], 0);
      const round = grow((o, d) => d > 0.79); const R = round.reduce((s, f) => s + t.area[f], 0);
      const points = (list) => [...new Set(list.flatMap((f) => [t.tri[f * 3], t.tri[f * 3 + 1], t.tri[f * 3 + 2]]))].map((i) => t.pts[i]);
      if (R > A * 1.2) { // is it a cylinder? its faces all point square to one axis
        const N = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]; for (const f of round) for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) N[i][j] += t.area[f] * t.nrm[f * 3 + i] * t.nrm[f * 3 + j];
        let ax = null; for (const s of [[1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1]]) { let v = unit(s); const k = N[0][0] + N[1][1] + N[2][2]; for (let i = 0; i < 80; i++) v = unit([0, 1, 2].map((r) => k * v[r] - dot(N[r], v))); const w = dot(v, [0, 1, 2].map((r) => dot(N[r], v))); if (!ax || w < ax.w) ax = { v, w }; }
        if (ax.w < 0.004 * R) {
          const P = points(round); const u = unit(cross(Math.abs(ax.v[0]) < 0.8 ? [1, 0, 0] : [0, 1, 0], ax.v)); const w = cross(ax.v, u); const flat2 = P.map((q) => { const x = dot(q, u); const y = dot(q, w); return [u[0] * x + w[0] * y, u[1] * x + w[1] * y, u[2] * x + w[2] * y]; });
          const c = circle(flat2.length > 400 ? flat2.filter((_, i) => i % Math.ceil(flat2.length / 400) === 0) : flat2);
          if (c) { const hs = P.map((q) => dot(q, ax.v)); const lo = Math.min(...hs); const hi = Math.max(...hs); const mid = c.c.map((v, i) => v + ax.v[i] * ((lo + hi) / 2 - dot(c.c, ax.v))); const out = dot(n0, sub(t.pts[t.tri[h.faceIndex * 3]], mid)) > 0; return { kind: 'cylinder', P, tris: round, r: c.r, c: mid, n: ax.v, height: hi - lo, inside: !out, area: R }; }
        }
        if (R > A * 4) return { kind: 'surface', P: points(round), tris: round, area: R };
      }
      const P = points(flat); return { kind: 'face', P, tris: flat, n: n0, c: [0, 1, 2].map((i) => flat.reduce((s, f) => s + t.area[f] * (t.pts[t.tri[f * 3]][i] + t.pts[t.tri[f * 3 + 1]][i] + t.pts[t.tri[f * 3 + 2]][i]) / 3, 0) / A), area: A };
    }
    /** Into world coordinates, so parts that were moved (explode, a build step) measure where they are drawn. */
    function world(x, mesh) {
      mesh.updateMatrixWorld(true); const m = mesh.matrixWorld; const w = (q) => { const k = v3(q).applyMatrix4(m); return [k.x, k.y, k.z]; }; const dir = (q) => { const k = v3(q).transformDirection(m); return [k.x, k.y, k.z]; };
      x.mesh = mesh; x.body = mesh.userData.body; x.P = x.P.map(w); if (x.c) x.c = w(x.c); if (x.n) x.n = dir(x.n); if (x.d) x.d = dir(x.d); return x;
    }
    function entity(e) {
      const r = aim(e); const h = hits(); if (!h) return null;
      if (whole) { const t = topo(h.object); return world({ kind: 'part', P: t.pts, tris: 'all' }, h.object); }
      return world(edgeAt(h.object, h, r, e) || faceAt(h.object, h), h.object);
    }

    // --- Measuring -------------------------------------------------------------

    const ms = el('div'); ms.id = 'inMs'; ms.hidden = true; ms.setAttribute('role', 'status'); host.append(ms);
    let on = false; let whole = false; let how = 'closest'; let A = null; let B = null; let hover = null; let drawnG = null; let hoverG = null;
    const NAME = { point: 'Point', line: 'Straight edge', circle: 'Round edge', curve: 'Curved edge', face: 'Flat face', cylinder: 'Round face', surface: 'Curved face', part: 'Whole part' };
    function dense(x) { // enough points on it to compare with another one
      if (x.dense) return x.dense; let P = x.P.slice();
      if (/line|curve|circle/.test(x.kind)) { const out = []; const L = x.closed ? [...x.P, x.P[0]] : x.P; for (let i = 1; i < L.length; i++) { const n = Math.min(60, Math.ceil(len(sub(L[i], L[i - 1])) / 0.5)); for (let k = 0; k <= n; k++) out.push(L[i - 1].map((v, j) => v + ((L[i][j] - v) * k) / n)); } P = out; }
      return (x.dense = P);
    }
    const thin = (P, n) => (P.length > n ? P.filter((_, i) => i % Math.ceil(P.length / n) === 0) : P);
    /** Closest point of a triangle to p. */
    function onTri(p, a, b, c) {
      const ab = sub(b, a); const ac = sub(c, a); const ap = sub(p, a); const d1 = dot(ab, ap); const d2 = dot(ac, ap); if (d1 <= 0 && d2 <= 0) return a;
      const bp = sub(p, b); const d3 = dot(ab, bp); const d4 = dot(ac, bp); if (d3 >= 0 && d4 <= d3) return b; const vc = d1 * d4 - d3 * d2; const mix = (q, d, s) => [q[0] + d[0] * s, q[1] + d[1] * s, q[2] + d[2] * s]; if (vc <= 0 && d1 >= 0 && d3 <= 0) return mix(a, ab, d1 / (d1 - d3));
      const cp = sub(p, c); const d5 = dot(ab, cp); const d6 = dot(ac, cp); if (d6 >= 0 && d5 <= d6) return c; const vb = d5 * d2 - d1 * d6; if (vb <= 0 && d2 >= 0 && d6 <= 0) return mix(a, ac, d2 / (d2 - d6)); const va = d3 * d6 - d5 * d4; if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) return mix(b, sub(c, b), (d4 - d3) / (d4 - d3 + d5 - d6));
      const k = 1 / (va + vb + vc); return [0, 1, 2].map((i) => a[i] + ab[i] * vb * k + ac[i] * vc * k);
    }
    function tris(x) {
      if (!x.tris) return null; if (x.T) return x.T; const t = topo(x.mesh); const m = x.mesh.matrixWorld; const W = t.pts.map((q) => { const k = v3(q).applyMatrix4(m); return [k.x, k.y, k.z]; }); const list = x.tris === 'all' ? Array.from({ length: t.tri.length / 3 }, (_, i) => i) : x.tris;
      return (x.T = list.map((f) => [W[t.tri[f * 3]], W[t.tri[f * 3 + 1]], W[t.tri[f * 3 + 2]]]));
    }
    function closest(a, b) {
      let best = { d: Infinity }; const put = (p, q, turn) => { const d = len(sub(p, q)); if (d < best.d) best = turn ? { d, p: q, q: p } : { d, p, q }; };
      for (const [x, y, turn] of [[a, b, false], [b, a, true]]) { // points of one against the surface of the other, nearest boxes first
        const Tq = tris(y); const P = dense(x);
        if (!Tq) { for (const p of thin(P, 1500)) for (const q of thin(dense(y), 1500)) put(p, q, turn); continue; }
        const boxes = Tq.map((t) => { const c = [0, 1, 2].map((i) => (t[0][i] + t[1][i] + t[2][i]) / 3); return { t, c, r: Math.max(len(sub(t[0], c)), len(sub(t[1], c)), len(sub(t[2], c))) }; });
        const far = thin(P, 300).map((p) => { let m = Infinity; for (const o of boxes) m = Math.min(m, len(sub(p, o.c)) - o.r); return [m, p]; }).sort((u, v) => u[0] - v[0]);
        for (const [m, p] of far.slice(0, 40)) { if (m > best.d) break; for (const o of boxes) if (len(sub(p, o.c)) - o.r < best.d) put(p, onTri(p, ...o.t), turn); }
        if (best.p) { const s = turn ? best.q : best.p; const local = P.filter((p) => len(sub(p, s)) < 25 + best.d * 0.2); for (const p of thin(local, 900)) for (const o of boxes) if (len(sub(p, o.c)) - o.r < best.d) put(p, onTri(p, ...o.t), turn); }
      }
      return best;
    }
    function farthest(a, b) { let best = { d: -1 }; for (const p of thin(dense(a), 1800)) for (const q of thin(dense(b), 1800)) { const d = len(sub(p, q)); if (d > best.d) best = { d, p, q }; } return best; }
    const middle = (x) => x.c || (x.kind === 'line' ? x.P[0].map((v, i) => (v + x.P[1][i]) / 2) : [0, 1, 2].map((i) => { const l = x.P.map((q) => q[i]); return (Math.min(...l) + Math.max(...l)) / 2; }));
    const way = (x) => (x.kind === 'line' ? x.d : x.n || null);

    function facts(x) {
      if (x.kind === 'point') return ['', [['X', mm(x.P[0][0])], ['Y', mm(x.P[0][1])], ['Z', mm(x.P[0][2])]]];
      if (x.kind === 'line') return [mm(x.length), [['Length', mm(x.length)], ['Along X, Y, Z', sub(x.P[1], x.P[0]).map((v) => Math.abs(v).toFixed(2)).join(', ')]]];
      if (x.kind === 'circle') return [`Ø ${mm(2 * x.r)}`, [['Radius', mm(x.r)], ['Center', x.c.map((v) => v.toFixed(2)).join(', ')], [x.closed ? 'All round' : 'Arc length', mm(x.length)], ...(x.closed ? [] : [['Arc', deg((x.length / x.r) * 180 / Math.PI)]])]];
      if (x.kind === 'curve') return [mm(x.length), [['Length', mm(x.length)]]];
      if (x.kind === 'cylinder') return [`Ø ${mm(2 * x.r)}`, [['Radius', mm(x.r)], [x.inside ? 'Depth' : 'Length', mm(x.height)], ['Kind', x.inside ? 'Hole' : 'Shaft']]];
      if (x.kind === 'part') { const s = [0, 1, 2].map((i) => { let lo = Infinity; let hi = -Infinity; for (const q of x.P) { lo = Math.min(lo, q[i]); hi = Math.max(hi, q[i]); } return hi - lo; }); return [s.map((v) => v.toFixed(1)).join(' × '), [['Size', 'X × Y × Z in mm']]]; }
      return [`${x.area.toLocaleString(undefined, { maximumFractionDigits: 1 })} mm²`, [['Area', `${x.area.toLocaleString(undefined, { maximumFractionDigits: 1 })} mm²`]]];
    }
    function between(a, b) {
      const rows = []; const da = way(a); const db = way(b); let line = null; let ang = null;
      if (da && db) { ang = Math.acos(Math.min(1, Math.abs(dot(da, db)))) * 180 / Math.PI; const mix = (a.kind === 'line') !== (b.kind === 'line') && (a.kind === 'face' || b.kind === 'face'); if (mix) ang = 90 - ang; }
      const near = closest(a, b); const far = how === 'farthest' ? farthest(a, b) : null; const ca = middle(a); const cb = middle(b); const cc = { d: len(sub(ca, cb)), p: ca, q: cb };
      const axis = da && db && /circle|cylinder|line/.test(a.kind) && /circle|cylinder|line/.test(b.kind) && Math.abs(dot(da, db)) > 0.9998 ? (() => { const s = sub(cb, ca); const k = dot(s, da); const q = cb.map((v, i) => v - da[i] * k); return { d: len(sub(q, ca)), p: ca, q }; })() : null;
      const gap = a.kind === 'face' && b.kind === 'face' && Math.abs(dot(a.n, b.n)) > 0.9998 ? Math.abs(dot(sub(b.c, a.c), a.n)) : null;
      line = how === 'farthest' ? far : how === 'centers' ? axis || cc : near;
      if (gap != null) rows.push(['Between the faces', mm(gap)]);
      rows.push(['Closest', mm(near.d)]); if (far) rows.push(['Farthest', mm(far.d)]); if (axis) rows.push(['Axis to axis', mm(axis.d)]); if (how === 'centers' || !axis) rows.push(['Center to center', mm(cc.d)]);
      if (ang != null) rows.push(['Angle', ang < 0.05 ? 'Parallel' : deg(ang)]);
      const s = sub(line.q, line.p).map(Math.abs); rows.push(['X, Y, Z', s.map((v) => v.toFixed(2)).join(', ')]);
      return { big: line.d, rows, line };
    }
    function mark(x, soft) {
      const g = new T.Group(); const c = new T.Color(colorOf(soft ? '--ink3' : '--accent', '#1f66d6')); const mat = new T.LineBasicMaterial({ color: c, depthTest: false, transparent: true, opacity: soft ? 0.9 : 1 });
      const R = vp.camera.position.distanceTo(v3(middle(x))) * 0.006;
      const ball = (p) => { const m = new T.Mesh(new T.SphereGeometry(R, 14, 10), new T.MeshBasicMaterial({ color: c, depthTest: false, transparent: true })); m.position.set(...p); m.renderOrder = 998; g.add(m); };
      if (x.kind === 'point') ball(x.P[0]);
      else if (/line|circle|curve/.test(x.kind)) { const P = x.closed ? [...x.P, x.P[0]] : x.P; for (const o of [0, 1, -1]) { const k = R * 0.12 * o; const l = new T.Line(new T.BufferGeometry().setFromPoints(P.map((q) => new T.Vector3(q[0] + k, q[1] + k, q[2] + k))), mat); l.renderOrder = 997; g.add(l); } if (x.kind === 'circle' && !soft) ball(x.c); }
      else { const F = tris(x); const a = new Float32Array(F.length * 9); F.forEach((t, i) => t.forEach((q, j) => a.set(q, i * 9 + j * 3))); const b = new T.BufferGeometry(); b.setAttribute('position', new T.Float32BufferAttribute(a, 3)); const m = new T.Mesh(b, new T.MeshBasicMaterial({ color: c, transparent: true, opacity: soft ? 0.22 : 0.42, side: T.DoubleSide, depthTest: x.kind !== 'part', polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 })); m.renderOrder = 60; g.add(m); }
      return g;
    }
    function drop(g) {
      if (!g) return;
      if (g.parent) g.parent.remove(g);
      const mats = new Set();
      g.traverse((o) => {
        if (o.geometry) o.geometry.dispose();
        if (o.material) {
          if (Array.isArray(o.material)) o.material.forEach((m) => { if (m && m.dispose) mats.add(m); });
          else if (o.material.dispose) mats.add(o.material);
        }
      });
      mats.forEach((m) => m.dispose());
    }
    function tag(text, at) { const n = el('div', 'inTag', text); host.append(n); tags.push([n, v3(at)]); tagRev++; }
    const copyVal = async (text, b) => {
      try { await navigator.clipboard.writeText(text); } catch (_) {
        const x = el('textarea'); x.value = text; x.style.cssText = 'position:fixed;opacity:0'; document.body.append(x); x.select();
        try { document.execCommand('copy'); } catch (_e) { /* unavailable */ } x.remove();
      }
      if (b) { const w = b.textContent; b.textContent = 'Copied'; setTimeout(() => { if (b.isConnected) b.textContent = w; }, 1200); }
    };
    function draw() {
      drop(drawnG); drawnG = new T.Group(); group.add(drawnG); tags.forEach(([n]) => n.remove()); tags = []; tagRev++; ms.replaceChildren();
      for (const x of [A, B]) if (x) drawnG.add(mark(x));
      const head = el('h3', '', B ? `${NAME[A.kind]} to ${NAME[B.kind].toLowerCase()}` : A ? NAME[A.kind] : 'Measure'); ms.append(head);
      const row = el('div', 'row'); const list = el('dl'); let copyText = '';
      if (B) {
        const r = between(A, B); copyText = mm(r.big); ms.append(el('div', 'big', copyText)); for (const [k, v] of r.rows) list.append(el('dt', '', k), el('dd', '', v)); ms.append(list);
        const l = new T.Line(new T.BufferGeometry().setFromPoints([v3(r.line.p), v3(r.line.q)]), new T.LineBasicMaterial({ color: new T.Color(colorOf('--accent', '#1f66d6')), depthTest: false, transparent: true })); l.renderOrder = 999; drawnG.add(l, mark({ kind: 'point', P: [r.line.p] }), mark({ kind: 'point', P: [r.line.q] })); tag(copyText, r.line.p.map((v, i) => (v + r.line.q[i]) / 2));
        for (const [k, t] of [['closest', 'Closest'], ['farthest', 'Farthest'], ['centers', 'Centers']]) { const b = btn(t, `Measure ${t.toLowerCase()}`, () => { how = k; draw(); }); b.classList.toggle('on', how === k); row.append(b); }
      } else if (A) { const [big, rows] = facts(A); copyText = big || rows.map(([k, v]) => `${k}: ${v}`).join(', '); if (big) { ms.append(el('div', 'big', big)); tag(big, A.kind === 'line' ? middle(A) : A.kind === 'circle' ? A.P[0] : middle(A)); } for (const [k, v] of rows) list.append(el('dt', '', k), el('dd', '', v)); ms.append(list, el('p', '', 'Click a second thing for the distance.')); ms.lastChild.style.marginTop = '8px'; } else ms.append(el('p', '', 'Click an edge, a hole, a face or a corner.'));
      const w = btn('Whole parts', 'Measure between whole parts, for clearance', () => { whole = !whole; A = B = null; draw(); }); w.classList.toggle('on', whole); row.append(w); if (copyText) { const cp = btn('Copy', `Copy ${copyText}`, () => copyVal(copyText, cp)); row.append(cp); } if (A) row.append(btn('Clear', 'Start again', () => { A = B = null; draw(); })); row.append(btn('Close', 'Stop measuring', () => measure(false))); ms.append(row);
    }
    function measure(want) {
      const next = Boolean(want);
      if (!next) {
        const was = on;
        on = false; ms.hidden = true; A = B = null; hover = null; down = null;
        drop(hoverG); hoverG = null; drop(drawnG); drawnG = null;
        tags.forEach(([n]) => n.remove()); tags = []; tagRev++;
        const v = vp || bridge.vp();
        if (v && v.renderer && v.renderer.domElement) v.renderer.domElement.style.cursor = facing ? 'crosshair' : '';
        if (v && v.requestRender) v.requestRender();
        syncLayout();
        if (was) notify();
        return;
      }
      if (!ready()) return;
      on = true; ms.hidden = false; A = B = null; hover = null; drop(hoverG); hoverG = null;
      draw();
      canvas().style.cursor = 'crosshair';
      if (vp.requestRender) vp.requestRender();
      notify();
      requestAnimationFrame(syncLayout);
    }
    function close() {
      if (on) measure(false); else ms.hidden = true;
      if (C.on) cut(false); else bar.hidden = true;
      syncLayout();
    }

    // --- Pointer. Taken before the view's own handlers when a tool is in use -----

    let pull = null; let down = null;
    const inside = (e) => vp && e.target === canvas();
    const releasePull = () => { if (pull) { pull = null; if (vp && vp.controls) vp.controls.enabled = true; } };
    host.addEventListener('pointerdown', (e) => {
      if (!inside(e) || !(C.on || on)) return; down = [e.clientX, e.clientY];
      if (C.on && cutG) { aim(e); if (caster.intersectObject(cutG.userData.grab, false).length) { const c = cutG.position.clone(); pull = { at: along(c), d: C.d, c }; if (vp.controls) vp.controls.enabled = false; e.stopPropagation(); e.preventDefault(); try { canvas().setPointerCapture(e.pointerId); } catch (_) { /* capture unavailable */ } } }
    }, true);
    /** Where the pointer's ray passes closest to the line through c along the cut's direction. */
    function along(c) { const o = caster.ray.origin; const d = caster.ray.direction; const w = o.clone().sub(c); const b = d.dot(C.n); const k = 1 - b * b; return Math.abs(k) < 1e-3 ? 0 : (w.dot(C.n) - b * d.dot(w)) / k; }
    let busy = false;
    host.addEventListener('pointermove', (e) => {
      if (!vp) return;
      if (pull) { aim(e); C.d = Math.max(C.lo, Math.min(C.hi, pull.d + along(pull.c) - pull.at)); place(); e.stopPropagation(); return; }
      if (C.on && cutG && inside(e) && !e.buttons && !on && !facing) { aim(e); canvas().style.cursor = caster.intersectObject(cutG.userData.grab, false).length ? 'grab' : ''; }
      if (!on || !inside(e) || e.buttons || busy) return; busy = true;
      requestAnimationFrame(() => { busy = false; if (!on) return; const x = entity(e); const key = x ? `${x.body}/${x.kind}/${x.P[0]}/${x.P.length}` : ''; if (key === hover) return; hover = key; drop(hoverG); hoverG = x ? mark(x, true) : null; if (hoverG) group.add(hoverG); });
    }, true);
    /** This click was for a tool, so the view doesn't also select the part. The event itself goes on: the camera has to hear that the button was let go. */
    const mine = () => { if (vp._ptrDown) vp._ptrDown.active = false; };
    const up = (e) => {
      if (pull) { releasePull(); e.stopPropagation(); return; }
      if (!down || !inside(e)) return; const still = Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 5; down = null; if (!still || e.button) return;
      if (facing) { aim(e); const h = hits(); if (h) { const f = world(faceAt(h.object, h), h.object); if (f.n) { C.axis = ''; C.n = v3(f.n).normalize(); C.side = 1; span(); C.d = Math.min(C.hi, dot(f.c, f.n) - 0.01); place(); } } facing = false; faceB.classList.remove('on'); canvas().style.cursor = ''; mine(); return; }
      if (on) { const x = entity(e); if (x) { if (!A || B) { A = x; B = null; } else B = x; draw(); } mine(); }
    };
    const cancel = () => { releasePull(); down = null; };
    host.addEventListener('pointerup', up, true);
    host.addEventListener('pointercancel', cancel, true);
    host.addEventListener('lostpointercapture', cancel, true);
    addEventListener('blur', cancel);
    addEventListener('resize', syncLayout);
    if (window.ResizeObserver) {
      const layoutRO = new ResizeObserver(() => { if (on || C.on) syncLayout(); });
      layoutRO.observe(host);
      layoutRO.observe(bar);
    }
    addEventListener('keydown', (e) => { if (!e.defaultPrevented && e.key === 'Escape' && (on || C.on) && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) { e.preventDefault(); if (on) measure(false); else cut(false); } });
    const scratch = new T.Vector3();
    let lastCamKey = '';
    (function follow() {
      requestAnimationFrame(follow);
      if (document.hidden || !vp || !vp.camera || !tags.length) return;
      const cw = host.clientWidth; const ch = host.clientHeight;
      if (!cw || !ch) return;
      const me = vp.camera.matrixWorldInverse.elements; const pe = vp.camera.projectionMatrix.elements;
      const key = `${tagRev}|${cw}|${ch}|${me[0].toFixed(4)},${me[5].toFixed(4)},${me[10].toFixed(4)},${me[12].toFixed(3)},${me[13].toFixed(3)},${me[14].toFixed(3)}|${pe[0].toFixed(4)},${pe[5].toFixed(4)},${pe[8].toFixed(4)},${pe[9].toFixed(4)}`;
      if (key === lastCamKey) return;
      lastCamKey = key;
      for (const [n, at] of tags) {
        scratch.copy(at).project(vp.camera);
        n.hidden = scratch.z > 1;
        if (!n.hidden) n.style.transform = `translate3d(${(scratch.x * 0.5 + 0.5) * cw}px,${(-scratch.y * 0.5 + 0.5) * ch}px,0) translate(-50%,-50%)`;
      }
    })();

    return {
      cut, measure, close, onChange, cutting: () => C.on, measuring: () => on,
      reset: () => {
        releasePull(); down = null; facing = false; faceB.classList.remove('on'); A = B = null; hover = null;
        if (vp && vp.renderer && vp.renderer.domElement) canvas().style.cursor = '';
        drop(cutG); cutG = null; drop(drawnG); drawnG = null; drop(hoverG); hoverG = null;
        const had = on || C.on;
        on = false; ms.hidden = true; C.on = false; bar.hidden = true;
        tags.forEach(([n]) => n.remove()); tags = []; tagRev++;
        if (group) while (group.children.length) drop(group.children[0]);
        const v = bridge.vp();
        if (v) {
          v.sectionAxis = 'off';
          if (v._activeClipPlanes && v._activeClipPlanes.length) {
            v._activeClipPlanes.length = 0;
            if (v._syncSectionCapAndStencils) v._syncSectionCapAndStencils();
          }
          if (v.requestRender) v.requestRender();
        }
        C.n = null; lastCamKey = '';
        syncLayout();
        if (had) notify();
      },
      _test: { entity, between: (a, b) => between(a, b), topo, faceAt, circle },
    };
  }
  window.__VERIMENT_INSPECT__ = { init };
})();
