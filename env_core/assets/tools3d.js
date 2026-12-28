/* 3D pictures of tools, made from the shape that env_core/tools.py gives and the checker tests for room.
   Nothing here is bigger than that shape, so a tool that looks clear is clear. */
(function () {
  'use strict';
  const STEEL = 0xb4bbc5; const DARK = 0x2a2e35; const RUBBER = 0x3a3f48; const BRASS = 0xc49a4a; const OXIDE = 0x585e68;
  const PAINT = { power: 0x2f8573, reach: 0x2f8573, angle: 0x3b6f9e, hand: 0xc9822f, bent: 0xc9822f, nut: 0xc9822f, heat: 0x3b6f9e, robot: 0xd8dce2 };
  const FACTORY = 0xd0a326;

  function init(T) {
    const V = (a) => new T.Vector3(a[0], a[1], a[2]);
    // Cross-sections: how far the outline is from the center at each angle, for size 1
    const round = () => 1; const box = (w, h) => (a) => (Math.abs(Math.cos(a) / w) ** 7 + Math.abs(Math.sin(a) / h) ** 7) ** (-1 / 7);
    const ribs = (n, deep) => (a) => 1 - deep * (0.5 + 0.5 * Math.cos(a * n)); const flutes = (n, deep) => (a) => 1 - deep * Math.max(0, Math.cos(a * n)) ** 2;
    const hex = (a) => { const s = Math.PI / 3; const q = ((a % s) + s) % s; return Math.cos(s / 2) / Math.cos(q - s / 2); };
    const look = new Map();
    const paint = (c) => { if (!look.has(c)) { const metal = c === STEEL || c === OXIDE || c === BRASS; look.set(c, new T.MeshPhongMaterial({ color: c, shininess: metal ? 70 : 18, specular: metal ? 0x6b7078 : 0x20242a })); } return look.get(c); };
    const ink = new T.LineBasicMaterial({ color: 0x0b0f16, transparent: true, opacity: 0.45 });
    /** A closed skin over rings of points, with its corner lines. */
    function skin(rings, color, line) {
      const n = rings[0].length; const pos = rings.flat(2); const ix = []; const end = (j, flip) => { const c = pos.length / 3; const m = [0, 1, 2].map((k) => rings[j].reduce((t, q) => t + q[k], 0) / n); pos.push(...m); for (let k = 0; k < n; k++) { const a = j * n + k; const b = j * n + ((k + 1) % n); ix.push(c, flip ? b : a, flip ? a : b); } };
      for (let j = 1; j < rings.length; j++) for (let k = 0; k < n; k++) { const k1 = (k + 1) % n; const a = (j - 1) * n; const b = j * n; ix.push(a + k, a + k1, b + k1, a + k, b + k1, b + k); }
      end(0, true); end(rings.length - 1, false);
      const g = new T.BufferGeometry(); g.setAttribute('position', new T.Float32BufferAttribute(pos, 3)); g.setIndex(ix);
      const m = new T.Mesh(T.creased(g, 34), paint(color)); if (line !== false) m.add(new T.LineSegments(new T.EdgesGeometry(g, 40), ink)); g.dispose(); return m;
    }
    /** A turned part from A to B. P is [radius, place along it] from 0 to 1, or in mm when `mm`. */
    function turned(A, B, P, color, { sect = round, n = 40, mm = false, line } = {}) {
      const a = V(A); const d = V(B).sub(a); const L = d.length(); const dir = L > 1e-6 ? d.clone().divideScalar(L) : new T.Vector3(0, 0, 1); const q = new T.Quaternion().setFromUnitVectors(new T.Vector3(0, 0, 1), dir);
      return skin(P.map(([r, z]) => Array.from({ length: n }, (_, k) => { const t = (2 * Math.PI * k) / n; const s = r * sect(t); return new T.Vector3(s * Math.cos(t), s * Math.sin(t), mm ? z : z * L).applyQuaternion(q).add(a).toArray(); })), color, line);
    }
    /** A bar bent along a path. */
    function bent(path, r, color, { sect = round, n = 24, wave } = {}) {
      let u = null; let prevD = new T.Vector3(0, 0, 1);
      const rings = path.map((p, i) => {
        const d = V(path[Math.min(path.length - 1, i + 1)]).sub(V(path[Math.max(0, i - 1)]));
        if (d.lengthSq() > 1e-10) { d.normalize(); prevD.copy(d); } else d.copy(prevD);
        if (!u) u = Math.abs(d.y) > 0.9 ? new T.Vector3(1, 0, 0) : new T.Vector3(0, 1, 0);
        u.addScaledVector(d, -u.dot(d));
        if (u.lengthSq() < 1e-10) u = Math.abs(d.x) > 0.9 ? new T.Vector3(0, 1, 0) : new T.Vector3(1, 0, 0);
        u.addScaledVector(d, -u.dot(d)).normalize();
        const w = new T.Vector3().crossVectors(d, u);
        const k1 = wave ? wave(i) : 1;
        return Array.from({ length: n }, (_, k) => { const t = (2 * Math.PI * k) / n; const s = r * k1 * sect(t); return V(p).addScaledVector(u, s * Math.cos(t)).addScaledVector(w, s * Math.sin(t)).toArray(); });
      });
      return skin(rings, color);
    }
    const block = (c, w, color) => { const m = new T.Mesh(new T.BoxGeometry(...w), paint(color)); m.position.set(...c); m.add(new T.LineSegments(new T.EdgesGeometry(m.geometry, 40), ink)); return m; };
    const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t); const far = (a, b) => Math.hypot(...a.map((v, i) => v - b[i])); const same = (a, b) => far(a, b) < 0.05;

    // --- The pieces ---------------------------------------------------------------

    /** Steel up front: a bit with its hex tip, extenders, collars. `next` is the radius of what it goes into. */
    function shank(g, s, head, first, next, kind) {
      const L = Math.max(1e-3, far(s.from, s.to)); const r = s.dia / 2; const lead = Math.min(4, L * 0.2, Math.max(0, next - r) * 1.2);
      if (first && kind === 'nut') { const R = s.dia ? r : head * 0.675; const h = head * 0.5; const cut = Math.min(20, L * 0.5); const top = L > 60 ? 7 / 2 : R * 0.8; g.add(turned(s.from, s.to, [[h, Math.min(6, L * 0.4)], [h, 0], [R * 0.95, 0], [R, Math.min(1, L * 0.1)], [R, cut], [top, Math.min(L, cut + 5)], [top, L]], STEEL, { mm: true })); return; }
      if (first && kind === 'heat') { const sp = Math.min(9, L * 0.65); const spFrac = Math.min(0.9, sp / L); g.add(turned(s.from, s.to, [[r * 0.35, 0], [r * 0.42, sp * 0.44], [r * 0.7, sp]], BRASS, { mm: true })); g.add(turned(mix(s.from, s.to, spFrac), s.to, [[r * 0.7, 0], [r, 0.12], [r, 0.8], [r * 0.85, 0.82], [r * 0.85, 1]], STEEL)); return; }
      if (first) {
        const af = Math.min(head, s.dia); const tip = Math.min(L * 0.35, 13); const c = af / 2 / Math.cos(Math.PI / 6); const neck = r > c * 1.02;
        g.add(turned(s.from, s.to, [[c * 0.86, 0], [c, Math.min(0.7, L * 0.15)], [c, neck ? tip : L]], OXIDE, { sect: hex, n: 6, mm: true }));
        if (neck) g.add(turned(mix(s.from, s.to, Math.min(0.9, tip / L)), s.to, [[c * 0.98, 0], [r, Math.min(3, L * 0.1)], [r, Math.max(0.1, L - tip - lead)], [Math.min(next, r + lead * 0.8), Math.max(0.2, L - tip)]], STEEL, { mm: true }));
        return;
      }
      if (s.dia > 13 && L < 40) { // a quick-release collar: pull it back to change the bit
        g.add(turned(s.from, s.to, [[r * 0.78, 0], [r * 0.94, 0.08], [r * 0.94, 0.26], [r * 0.82, 0.3]], STEEL)); g.add(turned(mix(s.from, s.to, 0.3), s.to, [[r * 0.95, 0], [r, 0.08], [r, 0.86], [r * 0.85, 1]], RUBBER, { sect: ribs(20, 0.06), n: 40 })); return;
      }
      g.add(turned(s.from, s.to, [[r * 0.85, 0], [r, Math.min(2, L * 0.1)], [r, L - lead], [Math.min(next, r + lead * 0.8), L]], STEEL, { mm: true }));
    }
    function screwdriver(g, a, b, d, c) { // electric, straight
      g.add(turned(a, b, [[0.2 * d, 0], [0.3 * d, 0.03], [0.32 * d, 0.09], [0.42 * d, 0.13]], DARK), turned(a, b, [[0.43 * d, 0.13], [0.5 * d, 0.2], [0.5 * d, 0.225]], c), turned(a, b, [[0.5 * d, 0.24], [0.5 * d, 0.44]], c), turned(a, b, [[0.47 * d, 0.44], [0.47 * d, 0.8]], RUBBER, { sect: ribs(24, 0.05), n: 48 }), turned(a, b, [[0.5 * d, 0.8], [0.5 * d, 0.92], [0.47 * d, 0.95]], c), turned(a, b, [[0.46 * d, 0.95], [0.42 * d, 0.985], [0.3 * d, 1]], DARK));
      g.add(turned(a, b, [[0.48 * d, 0.222], [0.48 * d, 0.243]], DARK, { line: false }), block(mix(a, b, 0.34).map((v, i) => v + (i ? 0 : 0.47 * d)), [d * 0.09, d * 0.26, far(a, b) * 0.1], DARK));
    }
    function handle(g, a, b, d, c) { // by hand
      g.add(turned(a, b, [[0.24 * d, 0], [0.32 * d, 0.02], [0.32 * d, 0.1]], DARK), turned(a, b, [[0.34 * d, 0.1], [0.44 * d, 0.2], [0.5 * d, 0.32], [0.48 * d, 0.5], [0.5 * d, 0.72], [0.48 * d, 0.88], [0.4 * d, 0.95]], c, { sect: flutes(3, 0.13), n: 42 }), turned(a, b, [[0.4 * d, 0.95], [0.36 * d, 0.985], [0.24 * d, 1]], DARK));
    }
    function drill(g, a, b, d, grip, cell, c) {
      g.add(turned(a, b, [[0.15 * d, 0], [0.24 * d, 0.03], [0.33 * d, 0.1], [0.33 * d, 0.2]], DARK, { sect: ribs(18, 0.05), n: 36 }), turned(a, b, [[0.3 * d, 0.2], [0.3 * d, 0.225]], STEEL), turned(a, b, [[0.42 * d, 0.225], [0.44 * d, 0.24], [0.44 * d, 0.32], [0.42 * d, 0.335]], RUBBER, { sect: ribs(24, 0.05), n: 48 }));
      g.add(turned(a, b, [[0.43 * d, 0.335], [0.47 * d, 0.38], [0.47 * d, 0.45]], c), turned(a, b, [[0.47 * d, 0.475], [0.47 * d, 0.55], [0.5 * d, 0.6], [0.5 * d, 0.9]], c), turned(a, b, [[0.47 * d, 0.9], [0.47 * d, 0.95], [0.4 * d, 0.985], [0.26 * d, 1]], DARK), turned(a, b, [[0.45 * d, 0.447], [0.45 * d, 0.478]], DARK, { line: false }));
      for (const side of [-1, 1]) for (let k = 0; k < 4; k++) { const m = mix(a, b, 0.68 + k * 0.045); g.add(block([m[0], m[1] + side * 0.485 * d, m[2]], [d * 0.34, d * 0.035, 2.6], DARK)); }
      const r = grip.dia / 2; const p = mix(grip.from, grip.to, (0.36 * d) / Math.max(1e-3, far(grip.from, grip.to))); const L = far(p, grip.to);
      g.add(turned(p, grip.to, [[1, 0], [0.94, 0.12], [0.84, 0.35], [0.86, 0.7], [1, 0.97], [1, 1]], RUBBER, { sect: box(r, r * 0.82), n: 40 }), block([p[0] + L * 0.2, 0, p[2] - r * 1.05], [L * 0.22, r * 0.5, r * 0.5], DARK));
      const m = mix(cell.from, cell.to, 0.5); const h = far(cell.from, cell.to); const w = cell.dia; g.add(block([m[0] - w * 0.36, 0, m[2]], [w * 0.28, w * 0.94, h * 0.94], c), block([m[0] + w * 0.14, 0, m[2]], [w * 0.72, w, h], DARK), block([m[0] + w * 0.14, 0, m[2]], [w * 0.2, w * 1.005, h * 0.7], RUBBER));
    }
    function sideways(g, s, d, c, kind) { // a right-angle body, from the head outward
      const L = Math.max(1e-3, far(s.from, s.to)); const r = s.dia / 2; const at = (x) => mix(s.from, s.to, Math.min(0.8, x / L));
      if (kind === 'ratchet') { g.add(turned(at(d * 0.3), s.to, [[0.8, 0], [0.72, 0.12], [0.72, 0.4]], STEEL, { sect: box(r * 0.62, r), n: 36 }), turned(at(d * 0.3), s.to, [[0.95, 0.4], [1, 0.45], [0.94, 0.7], [1, 0.95], [0.85, 1]], RUBBER, { sect: box(r * 0.72, r), n: 36 })); return; }
      g.add(turned(at(d * 0.36), s.to, [[0.7 * r, 0], [0.7 * r, 0.06], [0.88 * r, 0.09], [0.88 * r, 0.13]], STEEL), turned(at(d * 0.36), s.to, [[0.8 * r, 0.13], [0.92 * r, 0.2], [0.92 * r, 0.42]], c), turned(at(d * 0.36), s.to, [[0.95 * r, 0.42], [r, 0.45], [r, 0.82], [0.95 * r, 0.85]], RUBBER, { sect: ribs(22, 0.05), n: 44 }), turned(at(d * 0.36), s.to, [[0.95 * r, 0.85], [0.95 * r, 0.96], [0.7 * r, 1]], c));
    }
    function robot(g, l) {
      l.forEach((s, i) => {
        const r = s.dia / 2; const L = Math.max(1e-3, far(s.from, s.to)); const c = i % 2 ? RUBBER : PAINT.robot;
        g.add(turned(s.from, s.to, [[r * 0.7, 0], [r * 0.94, 0.05], [r * 0.94, 0.16]], DARK), turned(s.from, s.to, [[r * 0.9, 0.16], [r * 0.9, 0.84]], c), turned(s.from, s.to, [[r, 0.84], [r, 1]], STEEL));
        const u = V(s.to).sub(V(s.from)); if (u.lengthSq() > 1e-10) u.normalize(); else u.set(0, 0, 1);
        const ref = Math.abs(u.x) > 0.9 ? new T.Vector3(0, 1, 0) : new T.Vector3(1, 0, 0);
        const y = new T.Vector3().crossVectors(u, ref).normalize();
        const x = new T.Vector3().crossVectors(y, u).normalize();
        const f = mix(s.from, s.to, Math.max(0.05, 0.84 - 3 / Math.max(6, L)));
        for (let k = 0; k < 6; k++) { const a = (k * Math.PI) / 3; const p = V(f).addScaledVector(x, Math.cos(a) * r * 0.95).addScaledVector(y, Math.sin(a) * r * 0.95); g.add(turned(p.toArray(), p.clone().addScaledVector(u, 3).toArray(), [[2.4, 0], [2.4, 1]], DARK, { n: 12 })); }
      });
    }

    /** The whole tool. `t` is one entry of the plan's gear, `head` the size of the screw or nut. */
    function tool(t, id, head) {
      const g = new T.Group(); const S = t.shape.map((s) => ({ ...s, dia: s.dia || head * 1.35 })); const c = t.level === 'industrial' ? FACTORY : PAINT[t.kind] || PAINT.hand;
      if (S.length === 1) { // an open wrench: a flat bar with two prongs around the nut
        const s = S[0]; const z = s.from[2]; const h = s.dia; const w = head * 0.5 + 3.5; g.add(block([(s.to[0] + w + 3) / 2, 0, z], [s.to[0] - w - 3, 9, h * 0.8], STEEL), block([w + 1, 0, z], [6, w * 2, h], STEEL)); for (const y of [-1, 1]) g.add(block([0, y * (head / 2 + 1.8), z], [w * 2 - 4, 3.6, h], STEEL)); return g;
      }
      const last = S[S.length - 1]; const pistol = S.length > 3 && last.dia > 30 && S[S.length - 2].from[0] !== last.from[0] && Math.abs(last.from[0] - last.to[0]) < 0.1 && last.from[0] > 60;
      if (t.kind === 'robot') { shank(g, S[0], head, true, 12, 'robot'); robot(g, S.slice(1)); return g; }
      if (S.length === 2 && S.every((s) => s.dia < 9) && t.kind === 'bent' && Math.abs(S[1].from[2] - S[1].to[2]) < 0.1) { // an L-key: one hex bar with a round corner
        const r = Math.min(S[0].dia, S[1].dia) / 2; const h = S[1].from[2]; const R = Math.min(h * 0.45, r * 3); const P = [[0, 0, S[0].from[2]], [0, 0, h - R]]; for (let k = 1; k <= 8; k++) { const a = (k * Math.PI) / 16; P.push([R - R * Math.cos(a), 0, h - R + R * Math.sin(a)]); } P.push([S[1].to[0], 0, h]); g.add(bent(P, r * 1.06, OXIDE, { sect: hex, n: 6 })); return g;
      }
      const chain = S.length > 3 && S.slice(1, 4).every((s, i) => same(s.from, S[i].to) && s.dia < 13);
      if (chain) { // a bendy shaft
        shank(g, S[0], head, true, S[1].dia / 2, t.kind); const P = []; for (const s of S.slice(1, 4)) for (let k = 0; k < 14; k++) P.push(mix(s.from, s.to, k / 14)); P.push(S[3].to); for (let q = 0; q < 6; q++) for (let i = 1; i < P.length - 1; i++) P[i] = mix(P[i], mix(P[i - 1], P[i + 1], 0.5), 0.5);
        g.add(bent(P, S[1].dia / 2, RUBBER, { wave: (i) => (i % 2 ? 0.88 : 1) })); for (const s of S.slice(4)) g.add(turned(s.from, s.to, [[s.dia * 0.4, 0], [s.dia * 0.5, 0.08], [s.dia * 0.5, 0.35], [s.dia * 0.3, 0.38], [s.dia * 0.3, 1]], STEEL)); return g;
      }
      const main = pistol ? S.slice(0, -2) : S.filter((s, i) => !i || same(s.from, S[i - 1].to)); const off = pistol ? [] : S.filter((s) => !main.includes(s));
      main.forEach((s, i) => {
        const next = main[i + 1] ? main[i + 1].dia / 2 : s.dia / 2; const thick = s.dia >= 17;
        if (off.length && (thick || s.dia > 13)) { const r = s.dia / 2; if (i === 0) { const af = head / 2 / Math.cos(Math.PI / 6); const L = far(s.from, s.to); g.add(turned(s.from, s.to, [[af * 0.86, 0], [af, 0.7], [af, L * 0.3]], OXIDE, { sect: hex, n: 6, mm: true }), turned(mix(s.from, s.to, 0.25), s.to, [[0.8 * r, 0], [r, 0.12], [r, 0.88], [0.86 * r, 1]], STEEL)); } else g.add(turned(s.from, s.to, [[0.7 * r, 0], [0.94 * r, 0.1], [r, 0.2], [r, 0.86], [0.8 * r, 1]], STEEL)); g.add(turned(mix(s.from, s.to, 0.9), s.to, [[0.55 * r, 0], [0.55 * r, 1.02]], DARK)); }
        else if (!thick) shank(g, s, head, i === 0, next, t.kind);
        else if (pistol) drill(g, s.from, s.to, s.dia, S[S.length - 2], last, c);
        else if (t.kind === 'power' || t.kind === 'reach') screwdriver(g, s.from, s.to, s.dia, c);
        else handle(g, s.from, s.to, s.dia, c);
      });
      for (const s of off) { if (S.length === 2 && S.every((q) => q.dia < 9)) shank(g, s, s.dia, false, s.dia / 2, t.kind); else sideways(g, s, main[main.length - 1].dia, c, t.kind === 'bent' || t.kind === 'nut' ? 'ratchet' : 'body'); }
      return g;
    }
    tool.dispose = () => { for (const m of look.values()) m.dispose(); look.clear(); ink.dispose(); };
    return tool;
  }
  window.__VERIMENT_TOOLS3D__ = { init };
})();
