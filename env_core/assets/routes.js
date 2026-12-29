/* Square-cornered wire routing: every net takes the shortest clear way with the fewest bends and crossings. */
(() => {
  'use strict';
  const V = { L: [-1, 0], R: [1, 0], U: [0, -1], D: [0, 1] };
  const STEP = 12; const LANE = 10; const BEND = 46; const CROSS = 34; const CROWD = 14; const PAD = 9;
  /** Snap to the nearest grid line in sorted array `l`. */
  const at = (l, v) => {
    let a = 0; let b = l.length - 1;
    while (a < b) { const m = (a + b) >> 1; if (l[m] < v) a = m + 1; else b = m; }
    if (a > 0 && Math.abs(l[a - 1] - v) <= Math.abs(l[a] - v)) return a - 1;
    return a;
  };
  /** Grid lines through every required coordinate, then evenly spaced ones in between. */
  const lines = (must, lo, hi, step) => {
    const out = [...must].filter(Number.isFinite).sort((a, b) => a - b).filter((v, i, l) => !i || v - l[i - 1] > 0.05);
    const all = [lo, ...out.filter((v) => v > lo + 0.05 && v < hi - 0.05), hi];
    const more = [];
    for (let i = 1; i < all.length; i++) {
      const n = Math.floor((all[i] - all[i - 1]) / step);
      for (let k = 1; k < n; k++) more.push(all[i - 1] + ((all[i] - all[i - 1]) * k) / n);
    }
    return [...all, ...more].sort((a, b) => a - b).filter((v, i, l) => !i || v - l[i - 1] > 1e-4);
  };
  /**
   * nets: [{ id, ends: [{ at: [x, y], dir }] }], blocks: [[x0, y0, x1, y1]], soft: [[x0, y0, x1, y1]].
   * Gives each net a list of paths. The first joins its two farthest ends; each further end joins the path where it is nearest.
   */
  function route(nets, blocks, soft) {
    const validNets = (nets || []).filter((n) => n && Array.isArray(n.ends) && n.ends.length >= 2);
    const P = validNets.flatMap((n) => n.ends.map((e) => e.at));
    if (!P.length) return new Map();
    const blk = blocks || [];
    const sft = soft || [];
    const B = blk.concat(P.map((p) => [p[0], p[1], p[0], p[1]]));
    const m = 90;
    const minX = Math.min(...B.map((b) => b[0])) - m;
    const maxX = Math.max(...B.map((b) => b[2])) + m;
    const minY = Math.min(...B.map((b) => b[1])) - m;
    const maxY = Math.max(...B.map((b) => b[3])) + m;
    const step = Math.max(STEP, Math.max(maxX - minX, maxY - minY) / 140);
    // Include pin coords AND block boundary channels offset by PAD + 1 so corridors between boxes always have clear lanes
    const mustX = P.map((p) => p[0]);
    const mustY = P.map((p) => p[1]);
    for (const [a, b, c, d] of blk) {
      mustX.push(a - (PAD + 1), c + (PAD + 1));
      mustY.push(b - (PAD + 1), d + (PAD + 1));
    }
    const xs = lines(mustX, minX, maxX, step);
    const ys = lines(mustY, minY, maxY, step);
    const nx = xs.length; const ny = ys.length; const N = nx * ny;
    const wall = new Uint8Array(N);
    const hard = new Uint8Array(N);
    const dear = new Uint8Array(N);
    const fill = (list, pad, to) => {
      for (const [a, b, c, d] of list) {
        let j0 = at(ys, b - pad); while (j0 > 0 && ys[j0] > b - pad) j0--;
        let i0 = at(xs, a - pad); while (i0 > 0 && xs[i0] > a - pad) i0--;
        for (let j = j0; j < ny && ys[j] <= d + pad; j++) {
          if (ys[j] < b - pad) continue;
          for (let i = i0; i < nx && xs[i] <= c + pad; i++) {
            if (xs[i] >= a - pad) to[j * nx + i] = 1;
          }
        }
      }
    };
    fill(blk, PAD, wall);
    fill(blk, -0.5, hard);
    fill(sft, 2, dear);
    // Clear each pin cell and a short escape ray along its exit direction out of wall padding (never inside actual boxes)
    const D = [V.R, V.L, V.D, V.U]; const key = { R: 0, L: 1, D: 2, U: 3 };
    for (const net of validNets) {
      for (const e of net.ends) {
        const ix = at(xs, e.at[0]); const iy = at(ys, e.at[1]);
        wall[iy * nx + ix] = 0; hard[iy * nx + ix] = 0;
        const dv = V[e.dir];
        if (dv) {
          let cx = ix; let cy = iy;
          for (let s = 0; s < 16; s++) {
            cx += dv[0]; cy += dv[1];
            if (cx < 0 || cy < 0 || cx >= nx || cy >= ny) break;
            const q = cy * nx + cx;
            if (hard[q]) break;
            if (!wall[q]) break;
            const dist = Math.abs(xs[cx] - xs[ix]) + Math.abs(ys[cy] - ys[iy]);
            if (dist > PAD + 8) break;
            wall[q] = 0;
          }
        }
      }
    }
    // How many other nets lie along (flat, tall) each grid point, or close beside it
    const flat = new Int16Array(N); const tall = new Int16Array(N); const nearF = new Int16Array(N); const nearT = new Int16Array(N);
    const mark = (path, by) => {
      for (let k = 1; k < path.length; k++) {
        const [a, b] = [path[k - 1], path[k]]; const h = Math.abs(a[1] - b[1]) < 0.01;
        const i0 = at(xs, Math.min(a[0], b[0])); const i1 = at(xs, Math.max(a[0], b[0]));
        const j0 = at(ys, Math.min(a[1], b[1])); const j1 = at(ys, Math.max(a[1], b[1]));
        if (h) {
          let ja = at(ys, a[1] - LANE); while (ja > 0 && ys[ja] > a[1] - LANE) ja--;
          for (let i = i0; i <= i1; i++) {
            flat[j0 * nx + i] += by;
            for (let j = ja; j < ny && ys[j] <= a[1] + LANE; j++) if (ys[j] >= a[1] - LANE) nearF[j * nx + i] += by;
          }
        } else {
          let ia = at(xs, a[0] - LANE); while (ia > 0 && xs[ia] > a[0] - LANE) ia--;
          for (let j = j0; j <= j1; j++) {
            tall[j * nx + i0] += by;
            for (let i = ia; i < nx && xs[i] <= a[0] + LANE; i++) if (xs[i] >= a[0] - LANE) nearT[j * nx + i] += by;
          }
        }
      }
    };
    // Stamped generation array avoids clearing 1.6+ MB Float64Array on every wire search
    const cost = new Float64Array(N * 4); const from = new Int32Array(N * 4); const seen = new Int32Array(N * 4);
    let gen = 0;
    /** Shortest way from one end to any of the goal points. A goal is { node, dir } or a point on a path that is already there. */
    const find = (start, goals, softWall = false) => {
      if (!goals.size) return null;
      gen++;
      if (gen >= 0x7fffffff) { seen.fill(0); gen = 1; }
      const getCost = (k) => (seen[k] === gen ? cost[k] : Infinity);
      const setCost = (k, v, prev) => { seen[k] = gen; cost[k] = v; from[k] = prev; };
      const s = at(ys, start.at[1]) * nx + at(xs, start.at[0]);
      let x0 = 1e9; let x1 = -1e9; let y0 = 1e9; let y1 = -1e9;
      for (const g of goals.keys()) { const x = xs[g % nx]; const y = ys[(g / nx) | 0]; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
      const guess = (n) => { const x = xs[n % nx]; const y = ys[(n / nx) | 0]; return Math.max(x0 - x, 0, x - x1) + Math.max(y0 - y, 0, y - y1); };
      const heap = [];
      const push = (f, k) => { let i = heap.length; heap.push([f, k]); while (i) { const p = (i - 1) >> 1; if (heap[p][0] <= f) break; heap[i] = heap[p]; i = p; } heap[i] = [f, k]; };
      const pop = () => { const top = heap[0]; const last = heap.pop(); if (heap.length) { let i = 0; for (;;) { let c = 2 * i + 1; if (c >= heap.length) break; if (c + 1 < heap.length && heap[c + 1][0] < heap[c][0]) c++; if (heap[c][0] >= last[0]) break; heap[i] = heap[c]; i = c; } heap[i] = last; } return top; };
      const startDirs = key[start.dir] !== undefined ? [key[start.dir]] : [0, 1, 2, 3];
      const startKeys = new Set();
      for (const sd of startDirs) {
        const k0 = s * 4 + sd; startKeys.add(k0); setCost(k0, 0, -1); push(guess(s), k0);
      }
      while (heap.length) {
        const [f, k] = pop(); const n = k >> 2; const d = k & 3; const gCur = getCost(k);
        if (f > gCur + guess(n) + 0.001) continue;
        if (goals.has(n) && !startKeys.has(k)) {
          const want = goals.get(n);
          if (want < 0 || want === d) {
            const out = [];
            for (let q = k; q >= 0; q = from[q]) out.push([xs[(q >> 2) % nx], ys[((q >> 2) / nx) | 0]]);
            return out.reverse();
          }
          if ((want ^ 1) !== d) {
            const z = n * 4 + want;
            if (gCur + BEND < getCost(z)) { setCost(z, gCur + BEND, k); push(gCur + BEND + guess(n), z); }
          }
          continue;
        }
        const i = n % nx; const j = (n / nx) | 0;
        for (let e = 0; e < 4; e++) {
          if ((e ^ 1) === d) continue;
          const a = i + D[e][0]; const b = j + D[e][1];
          if (a < 0 || b < 0 || a >= nx || b >= ny) continue;
          const q = b * nx + a;
          const blocked = wall[q] && !goals.has(q);
          if (blocked && !softWall) continue;
          const len = Math.abs(xs[a] - xs[i]) + Math.abs(ys[b] - ys[j]);
          const side = e < 2;
          const beside = Math.max((side ? nearF : nearT)[q], (side ? nearF : nearT)[n]);
          const colQ = (side ? flat : tall)[q]; const colN = (side ? flat : tall)[n];
          const collinear = colQ > 0 && colN > 0 ? 500 * len : colQ > 0 ? 120 * len : 0;
          let c = gCur + len * (1 + (dear[q] ? 3 : 0)) + beside * len * CROWD + collinear + ((side ? tall : flat)[q] ? CROSS : 0);
          if (blocked) c += (hard[q] ? 10000 : 1500) * Math.max(1, len);
          if (e !== d) c += BEND + ((flat[n] || tall[n]) ? 200 : 0);
          const z = q * 4 + e;
          if (c < getCost(z) - 0.001) { setCost(z, c, k); push(c + guess(q), z); }
        }
      }
      return null;
    };
    const tidy = (l) => { const p = l.filter((q, i) => !i || q[0] !== l[i - 1][0] || q[1] !== l[i - 1][1]); return p.filter((q, i) => !i || i === p.length - 1 || !((Math.abs(q[0] - p[i - 1][0]) < 0.01 && Math.abs(q[0] - p[i + 1][0]) < 0.01) || (Math.abs(q[1] - p[i - 1][1]) < 0.01 && Math.abs(q[1] - p[i + 1][1]) < 0.01))); };
    const node = (p) => at(ys, p[1]) * nx + at(xs, p[0]);
    const far = (a, b) => Math.abs(a.at[0] - b.at[0]) + Math.abs(a.at[1] - b.at[1]);
    /** Add all grid nodes along a routed path into `goals` so 2-point segments also accept T-junctions. */
    const addPathGoals = (path, goals) => {
      for (let k = 1; k < path.length; k++) {
        const [a, b] = [path[k - 1], path[k]];
        const i0 = at(xs, Math.min(a[0], b[0])); const i1 = at(xs, Math.max(a[0], b[0]));
        const j0 = at(ys, Math.min(a[1], b[1])); const j1 = at(ys, Math.max(a[1], b[1]));
        if (j0 === j1) { for (let i = i0; i <= i1; i++) goals.set(j0 * nx + i, -1); }
        else { for (let j = j0; j <= j1; j++) goals.set(j * nx + i0, -1); }
      }
    };
    const one = (net) => {
      const E = net.ends; if (!E || E.length < 2) return [];
      let [a, b] = [E[0], E[1]];
      for (const p of E) for (const q of E) if (far(p, q) > far(a, b)) [a, b] = [p, q];
      const paths = [];
      const put = (s, goals) => { const p = find(s, goals, false) || find(s, goals, true); if (p) paths.push(p); return p; };
      const goalDir = key[b.dir] !== undefined ? key[b.dir] ^ 1 : -1;
      if (!put(a, new Map([[node(b.at), goalDir]]))) paths.push([a.at, [b.at[0], a.at[1]], b.at]);
      const rest = E.filter((e) => e !== a && e !== b).sort((p, q) => far(p, b) + far(p, a) - far(q, b) - far(q, a));
      for (const e of rest) {
        const goals = new Map();
        for (const p of paths) addPathGoals(p, goals);
        if (goals.size > 2) { goals.delete(node(a.at)); goals.delete(node(b.at)); }
        if (!goals.size || !put(e, goals)) paths.push([e.at, [b.at[0], e.at[1]], b.at]);
      }
      return paths;
    };
    const out = new Map();
    const order = [...validNets].sort((p, q) => far(p.ends[0], p.ends[p.ends.length - 1]) - far(q.ends[0], q.ends[q.ends.length - 1]));
    // Twice more after the first time, now that each net knows where the others went
    for (let pass = 0; pass < 3; pass++) for (const n of order) {
      if (out.has(n.id)) for (const p of out.get(n.id)) mark(p, -1);
      const p = one(n); out.set(n.id, p);
      for (const q of p) mark(q, 1);
    }
    for (const [k, l] of out) out.set(k, l.map(tidy));
    return out;
  }
  window.VMRoutes = { route };
})();
