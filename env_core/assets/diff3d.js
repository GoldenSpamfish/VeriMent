/* Two versions of the CAD laid over each other. Data: env_core/cad_diff.py. Removed is red, added is green, the rest is gray. */
(() => {
  'use strict';
  const RED = 0xe0463a; const GREEN = 0x27a567; const GRAY = 0x98a1ad;
  function init(bridge) {
    const T = (window.__VERIMENT_3D__ || {}).THREE; if (!T) return null; const Attr = Object.getPrototypeOf(T.Float32BufferAttribute);
    let G = null; let R = null; let mix = 0.5; let rest = 0.22; let pick = ''; let mats = {}; let turns = 0; const keep = new Set();
    /** Undo what _pack in cad_diff.py did: unzip, put the bytes back together, add up the steps. */
    async function values(s, size) {
      const b = atob(s); const z = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) z[i] = b.charCodeAt(i);
      const u = new Uint8Array(await new Response(new Blob([z]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer()); const n = u.length / size; const out = new (size === 4 ? Uint32Array : Uint16Array)(n); let v = 0;
      for (let i = 0; i < n; i++) { let d = 0; for (let k = 0; k < size; k++) d += u[k * n + i] * 2 ** (8 * k); v += d; out[i] = v; v = out[i]; } return out;
    }
    async function shape(d) {
      const [q, x] = await Promise.all([values(d.p, 2), values(d.i, d.wide ? 4 : 2)]); const [n, m] = d.n; const p = new Float32Array(n * 3); const f = new x.constructor(m * 3);
      for (let c = 0; c < 3; c++) { for (let i = 0; i < n; i++) p[i * 3 + c] = q[c * n + i] * d.step + d.at[c]; for (let i = 0; i < m; i++) f[i * 3 + c] = x[c * m + i]; }
      const g = new T.BufferGeometry(); g.setAttribute('position', new Attr(p, 3)); g.setIndex(new Attr(f, 1));
      if (T.creased) { const out = T.creased(g, 34); g.dispose(); return out; }
      g.computeVertexNormals(); return g;
    }
    const paint = (color, over, clip) => new T.MeshPhongMaterial({ color, side: T.DoubleSide, shininess: 12, specular: 0x1a1d22, clippingPlanes: clip || [], polygonOffset: over, polygonOffsetFactor: over ? -1 : 0, polygonOffsetUnits: over ? -1 : 0 });
    const see = (m, o) => { m.opacity = o; m.transparent = o < 0.995; m.depthWrite = o > 0.6; m.visible = o > 0.015; m.needsUpdate = true; };
    /** mix 0 is the old version alone, 1 the new one, and in the middle both show. */
    function look() {
      if (!G) return; const old = Math.min(1, 1.3 * (1 - mix)); const now = Math.min(1, 1.7 * mix);
      for (const k in mats) { const m = mats[k]; const dim = pick && k.split('/')[1] !== pick ? 0.1 : 1; const kind = k.split('/')[0]; see(m, kind === 'gone' ? old * dim : kind === 'new' ? now * dim : kind === 'same' ? (rest < 0.02 ? 0 : Math.max(rest, 0.35)) * dim : rest * dim); }
      const v = bridge.vp(); if (v) { for (const r of v._bodyRecords) v._applyBodyVisualState(r); if (v.requestRender) v.requestRender(); }
    }
    function clear() {
      if (G) {
        const done = new Set();
        G.traverse((o) => { if (o.geometry && !done.has(o.geometry)) { done.add(o.geometry); o.geometry.dispose(); } });
        if (G.parent) G.parent.remove(G);
      }
      for (const k in mats) mats[k].dispose();
      mats = {}; G = null;
    }
    return {
      /** What the 3D view should do with one of its own bodies while a comparison is on: hide it, or draw it this faint. */
      own: (name) => (!R ? null : keep.has(name) ? rest * (pick ? 0.5 : 1) : 0),
      async open(d) {
        const v = bridge.vp(); if (!v || !v.scene) return false; const turn = ++turns;
        const made = await Promise.all(d.rows.flatMap((r) => [r.same, r.gone, r.new]).concat([d.rest]).map((q) => (q ? shape(q) : null)));
        if (turn !== turns) { for (const g of made) if (g) g.dispose(); return false; }
        let at = 0; const next = () => made[at++];
        clear(); R = d; pick = ''; keep.clear(); d.keep.forEach((n) => keep.add(n)); G = new T.Group(); (v.rootGroup || v.scene).add(G);
        const clip = v._activeClipPlanes || [];
        const add = (kind, id, g, color, shift) => { if (!g) return; const key = `${kind}/${id}`; mats[key] = paint(color, kind === 'gone' || kind === 'new', clip); const m = new T.Mesh(g, mats[key]); if (shift) m.position.set(...shift); m.renderOrder = kind === 'gone' ? 3 : kind === 'new' ? 2 : 1; G.add(m); };
        d.rows.forEach((r, i) => {
          add('same', i, next(), GRAY);
          const old = next(); const now = next();
          if (r.shift && old && old !== now) old.dispose();
          add('gone', i, r.shift ? now : old, RED, r.shift);
          add('new', i, now, GREEN);
        });
        add('rest', 'all', next(), GRAY); look(); return true;
      },
      /** Light one changed part, or none. */
      one(i) {
        pick = i == null ? '' : String(i); look();
        if (i == null || !G) return;
        const v = bridge.vp();
        const lo = new T.Vector3(1e9, 1e9, 1e9); const hi = new T.Vector3(-1e9, -1e9, -1e9);
        G.children.forEach((m) => { if (mats[`gone/${i}`] !== m.material && mats[`new/${i}`] !== m.material) return; m.geometry.computeBoundingBox(); const b = m.geometry.boundingBox; lo.min(b.min.clone().add(m.position)); hi.max(b.max.clone().add(m.position)); });
        if (lo.x > hi.x || !v) return;
        v._camAnim = null;
        const c = lo.clone().add(hi).multiplyScalar(0.5);
        const r = Math.max(4, hi.distanceTo(lo) / 2);
        const dir = v.camera.position.clone().sub(v.controls.target);
        if (dir.lengthSq() < 1e-6) dir.set(0.68, -0.68, 0.52);
        dir.normalize();
        const vFov = ((v.camera.fov || 36) * Math.PI) / 180;
        const dist = (r / Math.max(0.1, Math.sin(vFov * 0.5) * Math.min(1, v.camera.aspect || 1))) * 1.25;
        v.controls.target.copy(c); v.camera.position.copy(c).addScaledVector(dir, dist); v.controls.update();
        if (v.requestRender) v.requestRender();
      },
      close() { turns++; if (!R) return; clear(); R = null; keep.clear(); const v = bridge.vp(); if (v) { for (const r of v._bodyRecords) v._applyBodyVisualState(r); if (v.requestRender) v.requestRender(); } },
      get mix() { return mix; }, set mix(x) { mix = x; look(); }, get rest() { return rest; }, set rest(x) { rest = x; look(); }, get data() { return R; }, get picked() { return pick; }, RED, GREEN,
    };
  }
  window.__VERIMENT_DIFF3D__ = { init };
})();
