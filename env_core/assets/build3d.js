/* Plays an assembly step in the 3D view: parts slide in, screws turn, the tool follows, wires are pulled through.
   It only draws. What goes where, and which tool fits, comes from env_core/assembly.py. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
#b3{position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:22;display:flex;gap:6px;align-items:center;background:var(--glass);border:1px solid var(--line);border-radius:12px;padding:6px 10px;color:var(--ink);font-size:13px;width:min(560px,calc(100% - 24px))}#b3[hidden]{display:none}
#b3 button{border:0;background:none;color:var(--ink);font:inherit;min-width:32px;height:32px;border-radius:8px;cursor:pointer}#b3 button:hover{background:var(--raise)}#b3 button:disabled{opacity:.35}#b3 .go{background:var(--accent);color:#fff;font-size:14px}#b3 .go:hover{filter:brightness(1.08);background:var(--accent)}#b3 input{flex:1;min-width:60px;accent-color:var(--accent)}#b3 span{font-variant-numeric:tabular-nums;color:var(--ink2);white-space:nowrap}
#b3say{position:absolute;left:50%;bottom:74px;transform:translateX(-50%);z-index:21;pointer-events:none;background:var(--glass);border:1px solid var(--line);border-radius:9px;padding:6px 12px;font-size:13.5px;color:var(--ink);text-align:center;max-width:calc(100% - 40px)}#b3say:empty{display:none}#b3say b{font-weight:600}`;
  const ease = (t) => (t < 0 ? 0 : t > 1 ? 1 : t * t * (3 - 2 * t));

  /** bridge: vp(), host, spot(bodies|null) lights parts. on: {step(i), end()} */
  function init(bridge, on) {
    document.head.appendChild(el('style', '', CSS));
    const T = (window.__VERIMENT_3D__ || {}).THREE; if (!T) return null; const V = (a) => new T.Vector3(a[0], a[1], a[2]);
    const bar = el('div'); bar.id = 'b3'; bar.hidden = true; const say = el('div'); say.id = 'b3say'; bridge.host.append(bar, say);
    const btn = (t, title, run, cls) => { const b = el('button', cls || '', t); b.type = 'button'; b.title = title; b.setAttribute('aria-label', title); b.onclick = run; return b; };
    const prev = btn('⏮', 'Step before', () => on.step(at - 1)); const play = btn('▶', 'Play', () => { if (running) stop(); else { if (now >= total) seek(0); start(); } }, 'go'); const next = btn('⏭', 'Next step', () => on.step(at + 1));
    const seekR = el('input'); Object.assign(seekR, { type: 'range', min: 0, max: 1, step: 'any', value: 0 }); seekR.setAttribute('aria-label', 'Move through the step'); seekR.oninput = () => { stop(); seek(+seekR.value * total); };
    const count = el('span'); const fast = btn('1×', 'Speed', () => { rate = rate === 1 ? 2 : rate === 2 ? 0.5 : 1; fast.textContent = `${rate === 0.5 ? '½' : rate}×`; }); const eye = btn('◎', 'Camera follows each step', () => { follow = !follow; eye.style.opacity = follow ? 1 : 0.4; });
    bar.append(prev, play, next, seekR, count, fast, eye);
    let R = null; let at = -1; let segs = []; let total = 0; let now = 0; let running = false; let rate = 1; let follow = true; let G = null; let vp = null; let recs = new Map(); let tools = {}; let last = 0; let auto = false; let draw = null; let around = true; const ghosts = new Set();
    const gone = new Set(); // bodies that aren't there yet
    const base = new Map();

    function ready() {
      const v = bridge.vp(); if (!v || !v.scene) return false;
      if (v !== vp || recs.size !== v._bodyRecords.length) { vp = v; recs = new Map(v._bodyRecords.map((r) => [r.name, r])); base.clear(); G = null; }
      if (!G || !G.parent) { G = new T.Group(); vp.scene.add(G); }
      return true;
    }
    function put(name, offset, spin) { // move one body: an offset, and a turn about its own screw axis
      const r = recs.get(name); if (!r) return; if (!base.has(name)) base.set(name, r.wrapper.position.clone());
      const p = base.get(name).clone(); if (offset) p.add(offset);
      if (spin) { const q = new T.Quaternion().setFromAxisAngle(spin.z, spin.a); const c = spin.c.clone(); r.wrapper.quaternion.copy(q); p.add(c).sub(c.applyQuaternion(q)); } else r.wrapper.quaternion.identity();
      r.wrapper.position.copy(p);
    }
    function shown(name, yes) { const was = !gone.has(name); if (was === yes) return; if (yes) gone.delete(name); else gone.add(name); const r = recs.get(name); if (r) vp._applyBodyVisualState(r); }

    // --- The tool, drawn by tools3d.js from the shape that was checked ------------------------

    function rod(a, b, d, color, flat) {
      const A = V(a); const B = V(b); const L = A.distanceTo(B); const g = new T.CylinderGeometry(d / 2, d / 2, L, flat ? 6 : 24); const m = new T.Mesh(g, new T.MeshPhongMaterial({ color, shininess: 40, specular: 0x333333 }));
      m.position.copy(A).add(B).multiplyScalar(0.5); m.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), B.sub(A).normalize()); return m;
    }
    function toolOf(id, head) {
      const key = `${id}/${head}`; if (tools[key]) return tools[key]; const t = R.gear[id]; if (!t) return null; draw = draw || window.__VERIMENT_TOOLS3D__.init(T); return (tools[key] = draw(t, id, head));
    }
    /** A tool backs off along its own shaft, as far as the checker tests (OUT in env_core/reach.py). */
    const shaftOf = (meta) => { const r = meta.shape[0]; const d = r.to.map((v, i) => v - r.from[i]); return d[2] > 0 ? d : [0, 0, 1]; };
    /** The same frame the checker uses: z out of the screw head, x where the handle points for turn k. */
    function pose(g, s, k, turns, lift, off, shaft) {
      const z = V(s.axis).normalize(); const x0 = new T.Vector3().crossVectors(Math.abs(z.x) < 0.8 ? new T.Vector3(1, 0, 0) : new T.Vector3(0, 1, 0), z).normalize(); const y0 = new T.Vector3().crossVectors(z, x0); const a = (2 * Math.PI * k) / turns;
      const x = x0.multiplyScalar(Math.cos(a)).addScaledVector(y0, Math.sin(a)); const y = new T.Vector3().crossVectors(z, x); const m = new T.Matrix4().makeBasis(x, y, z); g.quaternion.setFromRotationMatrix(m); g.position.copy(V(s.at)).addScaledVector(z, Math.min(lift, s.length)); if (off) g.position.addScaledVector(V(shaft).applyQuaternion(g.quaternion).normalize(), off);
    }

    // --- Wires -----------------------------------------------------------------

    function tube(P, r, color) {
      const n = 14; const pos = []; const nor = []; const ix = []; let u = null;
      P.forEach((p, i) => { const d = V(P[Math.min(P.length - 1, i + 1)]).sub(V(P[Math.max(0, i - 1)])).normalize(); if (!u) u = new T.Vector3().crossVectors(Math.abs(d.x) < 0.8 ? new T.Vector3(1, 0, 0) : new T.Vector3(0, 1, 0), d); u.addScaledVector(d, -u.dot(d)).normalize(); const w = new T.Vector3().crossVectors(d, u); for (let k = 0; k < n; k++) { const a = (2 * Math.PI * k) / n; const q = u.clone().multiplyScalar(Math.cos(a)).addScaledVector(w, Math.sin(a)); nor.push(q.x, q.y, q.z); pos.push(p[0] + q.x * r, p[1] + q.y * r, p[2] + q.z * r); if (i) { const b = i * n + k; const c = i * n + ((k + 1) % n); ix.push(b - n, b, c - n, c - n, b, c); } } });
      const g = new T.BufferGeometry(); g.setAttribute('position', new T.Float32BufferAttribute(pos, 3)); g.setAttribute('normal', new T.Float32BufferAttribute(nor, 3)); g.setIndex(ix); const m = new T.Mesh(g, new T.MeshPhongMaterial({ color })); m.userData.rings = P.length - 1; m.userData.per = n * 6; return m;
    }
    /** One line through all the drawn pieces of a harness, end to end. */
    function join(paths) { const L = paths.filter((p) => p.length > 1).map((p) => p.slice()); if (!L.length) return []; const d = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); let out = L.shift(); while (L.length) { let b = null; L.forEach((p, i) => { for (const [far, front, rev] of [[d(out[out.length - 1], p[0]), 0, 0], [d(out[out.length - 1], p[p.length - 1]), 0, 1], [d(out[0], p[p.length - 1]), 1, 0], [d(out[0], p[0]), 1, 1]]) if (!b || far < b.far) b = { far, i, front, rev }; }); if (b.far > 90) break; const p = L.splice(b.i, 1)[0]; if (b.rev) p.reverse(); out = b.front ? [...p, ...out] : [...out, ...p]; } return smooth(out); }
    /** The measured middle of a wire wobbles a little. Even points and a light blend make it look like wire. */
    function smooth(P) { if (P.length < 4) return P; const far = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); const L = [0]; for (let i = 1; i < P.length; i++) L.push(L[i - 1] + far(P[i], P[i - 1])); const n = Math.min(400, Math.max(8, Math.round(L[L.length - 1] / 3))); let j = 1; let Q = Array.from({ length: n + 1 }, (_, k) => { const t = (L[L.length - 1] * k) / n; while (j < L.length - 1 && L[j] < t) j++; const u = (t - L[j - 1]) / (L[j] - L[j - 1] || 1); return P[j - 1].map((v, i) => v + (P[j][i] - v) * u); }); for (let q = 0; q < 10; q++) Q = Q.map((c, i) => (i && i < n ? c.map((v, k) => v * 0.5 + (Q[i - 1][k] + Q[i + 1][k]) * 0.25) : c)); return Q; }

    // --- A step as a timeline --------------------------------------------------

    const boxOf = (names) => { const lo = [Infinity, Infinity, Infinity]; const hi = [-Infinity, -Infinity, -Infinity]; for (const n of names) { const r = recs.get(n); if (!r) continue; const g = r.cadMesh.geometry; if (!g.boundingBox) g.computeBoundingBox(); const b = g.boundingBox; [b.min.x, b.min.y, b.min.z].forEach((v, i) => { lo[i] = Math.min(lo[i], v); }); [b.max.x, b.max.y, b.max.z].forEach((v, i) => { hi[i] = Math.max(hi[i], v); }); } return Number.isFinite(lo[0]) ? { lo, hi, c: lo.map((v, i) => (v + hi[i]) / 2), r: Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2 } : null; };
    const label = (t) => (R.gear[t] || {}).label || t;
    function build(i) {
      const s = R.steps[i]; segs = []; let t = 0.25; const add = (d, f, text) => { segs.push({ t0: t, t1: t + d, f, text }); t += d; };
      const soft = new Set(s.bodies.filter((b) => !((s.each || []).some((e) => e.bodies.includes(b)))));
      const lots = s.each && s.each.length ? s.each.map((e) => ({ names: e.bodies, from: e.from, path: e.path, title: e.unit })) : [{ names: s.bodies, from: s.from_, path: s.path || [], title: '' }];
      if (s.each && s.each.length && soft.size) lots.push({ names: [...soft], from: [0, 0, 1], path: [], title: '' });
      const first = i === 0 || !R.steps.slice(0, i).some((q) => q.bench === s.bench);
      lots.forEach((l, k) => {
        if (!l.names.length) return; const b = boxOf(l.names); const far = b ? Math.min(320, Math.max(70, b.r * 1.5)) : 80; const legs = l.path && l.path.length ? l.path.map((p, j) => (j === l.path.length - 1 ? V(p).normalize().multiplyScalar(far) : V(p))) : [V(l.from).normalize().multiplyScalar(far)]; const still = first && k === 0 && lots.length === 1 && !s.joins.length;
        add(still ? 0.3 : 0.7 + 0.35 * legs.length, (u) => { const w = 1 - ease(u); const o = new T.Vector3(); const n = legs.length; legs.forEach((g, j) => { const part = Math.max(0, Math.min(1, w * n - j)); o.addScaledVector(g, part); }); for (const q of l.names) { shown(q, u > 0); put(q, still ? null : o); } }, l.title ? '' : '');
      });
      for (const w of s.wires || []) {
        const P = join(w.path); const names = w.bodies; const r = 2.4;
        if (P.length > 1) {
          let m = null; let plug = null; const lead = (w.order.find((q) => /first/.test(q)) || '').includes(((w.plugs || {}).b || {}).label || '#') ? 'b' : 'a'; const size = ((w.plugs || {})[lead] || {}).size;
          add(2.6, (u) => { if (!m) { m = tube(P, r, 0x3f8fd0); G.add(m); if (size && !w.bare) { plug = new T.Group(); const c = rod([0, 0, 0], [0, 0, 12], Math.hypot(size[0], size[0]), 0xe8e6df, false); c.geometry = new T.CylinderGeometry(size[0] * 0.7071, size[0] * 0.7071, 12, 4); c.geometry.rotateY(Math.PI / 4); c.geometry.scale(1, 1, size[1] / size[0]); plug.add(c); G.add(plug); } } const on1 = u > 0 && u < 1; const n = Math.max(1, Math.floor(ease(u) * m.userData.rings)); m.visible = on1; m.geometry.setDrawRange(0, n * m.userData.per); if (plug) { plug.visible = on1; const a = V(P[n]); const b = V(P[Math.max(0, n - 1)]); plug.position.copy(a); plug.quaternion.setFromUnitVectors(new T.Vector3(0, 0, 1), a.clone().sub(b).normalize()); } names.forEach((q) => shown(q, u >= 1)); }, `<b>${w.id}</b> ${w.gates.length ? `through a ${Math.min(...w.gates.map((g) => g.wide))} mm opening` : 'laid along its route'}`);
        } else if (names.length) add(0.6, (u) => names.forEach((q) => shown(q, u > 0)), `<b>${w.id}</b>`); else add(1.1, () => {}, `<b>${w.id}</b> isn't drawn in the model yet`);
        for (const o of w.order.slice(w.gates.length ? 2 : 2)) if (/crimp/i.test(o)) add(1.2, () => {}, o);
      }
      const list = []; const left = s.screws.slice(); let p = null; // screws of one tool together, then the nearest one next
      while (left.length) { let b = 0; let bd = Infinity; left.forEach((q, j) => { const d = (p && q.tool === p.tool ? 0 : 1e6) + (p ? Math.hypot(...q.at.map((v, k) => v - p.at[k])) : 0); if (d < bd) { bd = d; b = j; } }); p = left.splice(b, 1)[0]; list.push(p); }
      const each = Math.max(0.42, Math.min(1.15, 9 / Math.max(1, list.length)));
      list.forEach((q, k) => {
        const z = V(q.axis).normalize(); const up = q.length + 14; const tool = q.tool ? toolOf(q.tool, q.head) : null; const meta = q.tool ? R.gear[q.tool] : null; const pitch = 5; const press = q.kind === 'press' || q.kind === 'insert';
        const words = press ? `Push in ${q.kind === 'press' ? 'the pin or magnet' : 'the insert'}` : q.held ? 'The nut sits in its pocket' : q.tool ? `${q.late ? 'Start it by hand, then ' : ''}<b>${label(q.tool)}</b>${q.bit ? `, ${q.bit}` : ''}${q.torque ? `, ${q.torque} N·m` : ''}${(q.move || []).length ? '. Slide the carriage clear first' : ''}` : '<b>No tool reaches this one</b>';
        add(each, (u) => {
          shown(q.body, u > 0); const a = ease(Math.min(1, u / 0.35)); const d = ease(Math.max(0, Math.min(1, (u - 0.35) / 0.5))); const h = u >= 1 ? 0 : (1 - a) * 26 + (1 - d) * up; const ang = press || u >= 1 ? 0 : -(1 - d) * q.length * pitch;
          put(q.body, z.clone().multiplyScalar(h), press ? null : { z, a: ang, c: V(q.at) });
          const with1 = !q.late || d > 0.92; for (const b of q.move || []) { const off = u > 0 && u < 1 && with1; if (off && !gone.has(b)) { slid.add(b); shown(b, false); } else if (!off && slid.delete(b)) shown(b, true); }
          if (tool) { const vis = u > 0 && u < 1 && with1; if (vis) { if (tool.parent !== G) G.add(tool); tool.visible = true; tool.userData.by = q.body; const back = Math.max(Math.max(0, (u - 0.85) / 0.15), 1 - a) * 8; const sweep = meta.swing ? Math.sin(d * Math.PI * 6) * Math.min(meta.swing, 60) * 0.5 * (meta.turns / 360) : 0; pose(tool, q, (q.turn || 0) + sweep, meta.turns, q.late ? 0 : h, back, shaftOf(meta)); } else if (tool.userData.by === q.body) tool.visible = false; }
        }, `${words}<br><span style="color:var(--ink3)">${k + 1} of ${list.length}</span>`);
      });
      for (const d of s.do || []) add(1.6, () => {}, `<b>${{ crimp: 'Crimp', solder: 'Solder', plug: 'Plug in', glue: 'Glue', insert: 'Press the inserts in', tap: 'Tap the holes', test: 'Test', note: 'Note' }[d.what]}</b>${d.harness ? ` ${d.harness}` : ''}`);
      total = t + 0.15;
    }

    const slid = new Set(); // carriages put aside for a moment, so a tool gets past
    function clear() { slid.clear(); if (G) while (G.children.length) G.remove(G.children[0]); say.textContent = ''; }
    /** Everything in place up to step i, on the same bench. Other benches are put away. */
    function setup(i) {
      const s = R.steps[i]; const there = new Set(); const home = new Map();
      for (let k = 0; k < i; k++) { const q = R.steps[k]; for (const b of [...q.bodies, ...q.screws.map((x) => x.body), ...(q.wires || []).flatMap((w) => w.bodies)]) home.set(b, q.bench); for (const j of q.joins) for (const [b, h] of home) if (h === j) home.set(b, q.bench); }
      for (const [b, h] of home) if (h === s.bench) there.add(b);
      if (s.joins.length) for (const [b, h] of home) if (s.joins.includes(h) && !s.bodies.includes(b)) s.bodies.push(b);
      ghosts.clear(); if (around) for (const w of s.wires || []) for (const q of w.round || []) if (!there.has(q) && !s.bodies.includes(q)) ghosts.add(q);
      for (const n of recs.keys()) { put(n); shown(n, there.has(n) || ghosts.has(n)); vp._applyBodyVisualState(recs.get(n)); }
      return there;
    }
    function look(there) {
      const s = R.steps[at]; const names = [...s.bodies, ...s.screws.map((q) => q.body), ...(s.wires || []).flatMap((w) => w.bodies)]; const b = boxOf(names) || boxOf([...there]); if (!b || !follow) return;
      const dir = new T.Vector3(-0.62, -0.68, 0.42); const v = new T.Vector3(); for (const q of s.screws) v.add(V(q.axis)); if (s.screws.length && v.length() > 0.3) { v.normalize(); dir.multiplyScalar(0.75).add(v); } else if (s.bodies.length) dir.addScaledVector(V(s.from_).normalize(), 0.5); if (dir.length() < 0.2) dir.set(-0.6, -0.7, 0.5); dir.normalize(); if (Math.abs(dir.z) > 0.93) dir.set(-0.3, -0.3, Math.sign(dir.z) * 0.9).normalize();
      const r = Math.max(60, b.r * 1.15 + (s.screws.length ? 70 : 18)); const f = (vp.camera.fov * Math.PI) / 360; const far = (r / Math.sin(f)) * Math.max(1, 1 / vp.camera.aspect) * 0.92; const c = V(b.c); const p0 = vp.camera.position.clone(); const t0 = vp.controls.target.clone(); const p1 = c.clone().addScaledVector(dir, far); const st = performance.now(); const mine = ++flight;
      const quick = matchMedia('(prefers-reduced-motion:reduce)').matches;
      (function go() { if (mine !== flight) return; const u = quick ? 1 : ease((performance.now() - st) / 650); vp.controls.target.lerpVectors(t0, c, u); const o = p0.clone().sub(t0).lerp(p1.clone().sub(c), u); const L = p0.distanceTo(t0) * (1 - u) + p1.distanceTo(c) * u; vp.camera.position.copy(vp.controls.target).add(o.normalize().multiplyScalar(L)); vp.controls.update(); if (u < 1) requestAnimationFrame(go); })();
    }
    let flight = 0;
    bridge.host.addEventListener('pointerdown', () => { flight++; }, true);

    function seek(t) {
      now = Math.max(0, Math.min(total, t)); let text = '';
      for (const s of segs) { const u = (now - s.t0) / (s.t1 - s.t0); s.f(Math.max(0, Math.min(1, u))); if (now >= s.t0 && now <= s.t1 && s.text) text = s.text; }
      if (say.innerHTML !== text) say.innerHTML = text; seekR.value = total ? now / total : 0; if (vp._activeClipPlanes.length) vp._syncSectionCapAndStencils();
    }
    function stop() { running = false; play.textContent = '▶'; play.title = 'Play'; if (on.moving) on.moving(false); }
    function start() { if (running) return; running = true; last = performance.now(); play.textContent = '⏸'; play.title = 'Pause'; if (on.moving) on.moving(true); requestAnimationFrame(tick); }
    function tick(t) { if (!running) return; const d = Math.min(0.12, (t - last) / 1000); last = t; seek(now + d * rate); if (now >= total) { stop(); if (auto && at < R.steps.length - 1) on.step(at + 1); return; } requestAnimationFrame(tick); }

    return {
      gone, ghosts, get around() { return around; }, set around(v) { around = v; },
      load(r) { R = r; tools = {}; at = -1; },
      /** Show a step. `go` starts it, otherwise it stands finished. */
      step(i, go) {
        if (!R || !R.steps[i] || !ready()) return false; stop(); at = i; clear(); const there = setup(i); build(i); bar.hidden = false; count.textContent = `${i + 1} of ${R.steps.length}`; prev.disabled = i === 0; next.disabled = i === R.steps.length - 1; look(there); seek(go ? 0 : total); if (go) start(); return true;
      },
      again() { if (at >= 0) { const t = now; clear(); build(at); seek(Math.min(t, total)); } },
      all() { stop(); clear(); ghosts.clear(); at = -1; bar.hidden = true; if (!ready()) return; for (const n of recs.keys()) { put(n); shown(n, true); } },
      close() { stop(); clear(); ghosts.clear(); at = -1; bar.hidden = true; if (vp) { for (const n of [...gone]) shown(n, true); for (const n of base.keys()) put(n); } gone.clear(); },
      auto(v) { auto = v; }, get at() { return at; }, playing: () => running, _seek: seek, _total: () => total,
    };
  }
  window.__VERIMENT_BUILD3D__ = { init };
})();
