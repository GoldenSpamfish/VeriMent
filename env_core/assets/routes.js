/* Square-cornered wire routing: every net takes the shortest clear way with the fewest bends and crossings. */
(() => {
  'use strict';
  const V = { L: [-1, 0], R: [1, 0], U: [0, -1], D: [0, 1] };
  const STEP = 12; const LANE = 10; const BEND = 46; const CROSS = 34; const CROWD = 14;
  const at = (l, v) => { let a = 0; let b = l.length - 1; while (a < b) { const m = (a + b) >> 1; if (l[m] < v - 0.01) a = m + 1; else b = m; } return a; };
  /** Grid lines through every start point, then evenly spaced ones in between. */
  const lines = (must, lo, hi) => {
    const out = [...new Set(must.map((v) => Math.round(v * 10) / 10))].sort((a, b) => a - b).filter((v, i, l) => !i || v - l[i - 1] > 0.05); const all = [lo, ...out, hi]; const more = [];
    for (let i = 1; i < all.length; i++) { const n = Math.floor((all[i] - all[i - 1]) / STEP); for (let k = 1; k < n; k++) more.push(all[i - 1] + ((all[i] - all[i - 1]) * k) / n); }
    return [...new Set([...all, ...more])].sort((a, b) => a - b);
  };
  /**
   * nets: [{ id, ends: [{ at: [x, y], dir }] }], blocks: [[x0, y0, x1, y1]], soft: [[x0, y0, x1, y1]].
   * Gives each net a list of paths. The first joins its two farthest ends; each further end joins the path where it is nearest.
   */
  function route(nets, blocks, soft) {
    const P = nets.flatMap((n) => n.ends.map((e) => e.at)); if (!P.length) return new Map();
    const B = blocks.concat(P.map((p) => [p[0], p[1], p[0], p[1]])); const m = 90;
    const xs = lines(P.map((p) => p[0]), Math.min(...B.map((b) => b[0])) - m, Math.max(...B.map((b) => b[2])) + m); const ys = lines(P.map((p) => p[1]), Math.min(...B.map((b) => b[1])) - m, Math.max(...B.map((b) => b[3])) + m);
    const nx = xs.length; const ny = ys.length; const N = nx * ny; const wall = new Uint8Array(N); const dear = new Uint8Array(N);
    const fill = (list, pad, to) => { for (const [a, b, c, d] of list) for (let j = at(ys, b - pad); j < ny && ys[j] <= d + pad; j++) for (let i = at(xs, a - pad); i < nx && xs[i] <= c + pad; i++) if (xs[i] >= a - pad && ys[j] >= b - pad) to[j * nx + i] = 1; };
    fill(blocks, 9, wall); fill(soft, 2, dear); for (const p of P) wall[at(ys, p[1]) * nx + at(xs, p[0])] = 0;
    // How many other nets lie along (flat, tall) each grid point, or close beside it
    const flat = new Int16Array(N); const tall = new Int16Array(N); const nearF = new Int16Array(N); const nearT = new Int16Array(N);
    const mark = (path, by) => {
      for (let k = 1; k < path.length; k++) {
        const [a, b] = [path[k - 1], path[k]]; const h = Math.abs(a[1] - b[1]) < 0.01; const i0 = at(xs, Math.min(a[0], b[0])); const i1 = at(xs, Math.max(a[0], b[0])); const j0 = at(ys, Math.min(a[1], b[1])); const j1 = at(ys, Math.max(a[1], b[1]));
        if (h) { for (let i = i0; i <= i1; i++) { flat[j0 * nx + i] += by; for (let j = at(ys, a[1] - LANE); j < ny && ys[j] <= a[1] + LANE; j++) nearF[j * nx + i] += by; } } else for (let j = j0; j <= j1; j++) { tall[j * nx + i0] += by; for (let i = at(xs, a[0] - LANE); i < nx && xs[i] <= a[0] + LANE; i++) nearT[j * nx + i] += by; }
      }
    };
    const cost = new Float64Array(N * 4); const from = new Int32Array(N * 4); const D = [V.R, V.L, V.D, V.U]; const key = { R: 0, L: 1, D: 2, U: 3 };
    /** Shortest way from one end to any of the goal points. A goal is { node, dir } or a point on a path that is already there. */
    const find = (start, goals) => {
      cost.fill(Infinity); const s = at(ys, start.at[1]) * nx + at(xs, start.at[0]); const gx = [...goals.keys()]; let x0 = 1e9; let x1 = -1e9; let y0 = 1e9; let y1 = -1e9; for (const g of gx) { const x = xs[g % nx]; const y = ys[(g / nx) | 0]; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
      const guess = (n) => { const x = xs[n % nx]; const y = ys[(n / nx) | 0]; return Math.max(x0 - x, 0, x - x1) + Math.max(y0 - y, 0, y - y1); };
      const heap = []; const push = (f, k) => { let i = heap.length; heap.push([f, k]); while (i) { const p = (i - 1) >> 1; if (heap[p][0] <= f) break; heap[i] = heap[p]; i = p; } heap[i] = [f, k]; };
      const pop = () => { const top = heap[0]; const last = heap.pop(); if (heap.length) { let i = 0; for (;;) { let c = 2 * i + 1; if (c >= heap.length) break; if (c + 1 < heap.length && heap[c + 1][0] < heap[c][0]) c++; if (heap[c][0] >= last[0]) break; heap[i] = heap[c]; i = c; } heap[i] = last; } return top; };
      const k0 = s * 4 + key[start.dir]; cost[k0] = 0; from[k0] = -1; push(guess(s), k0);
      while (heap.length) {
        const [f, k] = pop(); const n = k >> 2; const d = k & 3; if (f > cost[k] + guess(n) + 0.001) continue;
        if (goals.has(n) && k !== k0) { const want = goals.get(n); if (want < 0 || want === d) { const out = []; for (let q = k; q >= 0; q = from[q]) out.push([xs[(q >> 2) % nx], ys[((q >> 2) / nx) | 0]]); return out.reverse(); } }
        if (goals.has(n) && k !== k0) { const w = goals.get(n); if ((w ^ 1) !== d) { const z = n * 4 + w; if (cost[k] + BEND < cost[z]) { cost[z] = cost[k] + BEND; from[z] = k; push(cost[z] + guess(n), z); } } continue; }
        const i = n % nx; const j = (n / nx) | 0;
        for (let e = 0; e < 4; e++) {
          if ((e ^ 1) === d) continue; const a = i + D[e][0]; const b = j + D[e][1]; if (a < 0 || b < 0 || a >= nx || b >= ny) continue; const q = b * nx + a; if (wall[q] && !goals.has(q)) continue;
          const len = Math.abs(xs[a] - xs[i]) + Math.abs(ys[b] - ys[j]); const side = e < 2; const beside = Math.min((side ? nearF : nearT)[q], (side ? nearF : nearT)[n]);
          let c = cost[k] + len * (1 + (dear[q] ? 3 : 0)) + beside * len * CROWD + ((side ? tall : flat)[q] ? CROSS : 0);
          if (e !== d) c += BEND + ((flat[n] || tall[n]) ? 200 : 0);
          const z = q * 4 + e; if (c < cost[z] - 0.001) { cost[z] = c; from[z] = k; push(c + guess(q), z); }
        }
      }
      return null;
    };
    const tidy = (l) => { const p = l.filter((q, i) => !i || q[0] !== l[i - 1][0] || q[1] !== l[i - 1][1]); return p.filter((q, i) => !i || i === p.length - 1 || !((Math.abs(q[0] - p[i - 1][0]) < 0.01 && Math.abs(q[0] - p[i + 1][0]) < 0.01) || (Math.abs(q[1] - p[i - 1][1]) < 0.01 && Math.abs(q[1] - p[i + 1][1]) < 0.01))); };
    const node = (p) => at(ys, p[1]) * nx + at(xs, p[0]); const far = (a, b) => Math.abs(a.at[0] - b.at[0]) + Math.abs(a.at[1] - b.at[1]);
    const one = (net) => {
      const E = net.ends; let [a, b] = [E[0], E[1]]; for (const p of E) for (const q of E) if (far(p, q) > far(a, b)) [a, b] = [p, q];
      const paths = []; const put = (s, goals) => { const p = find(s, goals); if (p) paths.push(p); return p; };
      if (!put(a, new Map([[node(b.at), key[b.dir] ^ 1]]))) paths.push([a.at, [b.at[0], a.at[1]], b.at]);
      const rest = E.filter((e) => e !== a && e !== b).sort((p, q) => far(p, b) + far(p, a) - far(q, b) - far(q, a));
      for (const e of rest) { const goals = new Map(); for (const p of paths) p.forEach((q, i) => { if (i && i < p.length - 1) goals.set(node(q), -1); }); if (!goals.size || !put(e, goals)) paths.push([e.at, [b.at[0], e.at[1]], b.at]); }
      return paths;
    };
    const out = new Map(); const order = [...nets].sort((p, q) => far(p.ends[0], p.ends[p.ends.length - 1]) - far(q.ends[0], q.ends[q.ends.length - 1]));
    // Twice more after the first time, now that each net knows where the others went
    for (let pass = 0; pass < 3; pass++) for (const n of order) { if (out.has(n.id)) for (const p of out.get(n.id)) mark(p, -1); const p = one(n); out.set(n.id, p); for (const q of p) mark(q, 1); }
    for (const [k, l] of out) out.set(k, l.map(tidy)); return out;
  }
  window.VMRoutes = { route };
})();
