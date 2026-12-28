/* Where the words go on a drawing: after everything else is drawn, each label takes the best spot that covers nothing. */
(() => {
  'use strict';
  const WIRE = 14; const TEXT = 420; const PART = 320;
  const norm = (b) => (b[0] <= b[2] && b[1] <= b[3] ? b : [Math.min(b[0], b[2]), Math.min(b[1], b[3]), Math.max(b[0], b[2]), Math.max(b[1], b[3])]);
  const hit = (a, b) => Math.min(a[2], b[2]) - Math.max(a[0], b[0]) > 0.5 && Math.min(a[3], b[3]) - Math.max(a[1], b[1]) > 0.5;
  /**
   * wires: [[x, y, tail]] points along every line. `tail` names the loose end a point belongs to, with its distance from the tip as a 4th value.
   * parts: [{ id, box }]. items: [{ id, optional, spots: [{ box, also: [box], cost, inside, cut: [tail, length], ... }] }].
   * Gives each item { spot, clean }. An optional item without a clean spot gets none.
   */
  function place(wires, parts, items) {
    const CELL = 60; const grid = new Map(); const key = (x, y) => `${Math.floor(x / CELL)},${Math.floor(y / CELL)}`;
    for (const p of wires) { const k = key(p[0], p[1]); if (!grid.has(k)) grid.set(k, []); grid.get(k).push(p); }
    const normParts = parts.map((p) => ({ id: p.id, box: norm(p.box) }));
    const under = (b, cut) => {
      if (!wires.length) return 0;
      const nb = norm(b);
      const i0 = Math.floor(nb[0] / CELL); const i1 = Math.floor(nb[2] / CELL);
      const j0 = Math.floor(nb[1] / CELL); const j1 = Math.floor(nb[3] / CELL);
      const span = (i1 - i0 + 1) * (j1 - j0 + 1);
      let n = 0;
      if (span > grid.size) {
        for (const p of wires) if (p[0] > nb[0] && p[0] < nb[2] && p[1] > nb[1] && p[1] < nb[3] && !(cut && p[2] === cut[0] && p[3] <= cut[1])) n++;
        return n;
      }
      for (let i = i0; i <= i1; i++) for (let j = j0; j <= j1; j++) for (const p of grid.get(`${i},${j}`) || []) if (p[0] > nb[0] && p[0] < nb[2] && p[1] > nb[1] && p[1] < nb[3] && !(cut && p[2] === cut[0] && p[3] <= cut[1])) n++;
      return n;
    };
    // What a spot covers never changes, except for the other labels (keep caller spot objects unmutated)
    const meta = new Map();
    for (const it of items) {
      for (const s of it.spots) {
        const all = [norm(s.box), ...(s.also || []).map(norm)];
        let hard = 0;
        for (const b of all) {
          hard += WIRE * under(b, s.cut);
          for (const p of normParts) if (p.id !== s.inside && hit(b, p.box)) hard += PART;
        }
        meta.set(s, { all, hard });
      }
    }
    const now = new Map();
    const clash = (m, me) => {
      let n = 0;
      for (const [id, o] of now) {
        if (id === me || !o) continue;
        const om = meta.get(o);
        if (om && m.all.some((a) => om.all.some((b) => hit(a, b)))) n += TEXT;
      }
      return n;
    };
    const choose = (it) => {
      let best = null; let low = Infinity;
      for (const s of it.spots) {
        const m = meta.get(s);
        if (it.optional && m.hard > 0) continue;
        if (m.hard + s.cost >= low) continue;
        const h = m.hard + clash(m, it.id);
        if (it.optional && h > 0) continue;
        if (h + s.cost < low) { low = h + s.cost; best = s; }
      }
      const was = now.get(it.id);
      now.set(it.id, best);
      return was !== best;
    };
    const free = (it) => it.spots.filter((s) => !meta.get(s).hard).length;
    const order = items.filter((i) => !i.optional).sort((a, b) => free(a) - free(b));
    const late = items.filter((i) => i.optional);
    for (const it of order) choose(it);
    for (let pass = 0; pass < 5; pass++) { let moved = false; for (const it of order) moved = choose(it) || moved; if (!moved) break; }
    for (const it of late) choose(it);
    return new Map(items.map((it) => { const s = now.get(it.id); const m = s && meta.get(s); return [it.id, { spot: s, clean: !!s && m.hard + clash(m, it.id) === 0 }]; }));
  }
  /** Two lines of about the same length, or one if there is no good break. */
  function wrap(text) {
    const raw = String(text == null ? '' : text).trim();
    if (!raw) return [''];
    const w = raw.split(/\s+/);
    let best = null;
    for (let i = 1; i < w.length; i++) {
      const a = w.slice(0, i).join(' ');
      const b = w.slice(i).join(' ');
      const n = Math.max(a.length, b.length);
      if (i === 1 && /^To$/i.test(a)) continue;
      if (!best || n < best[0]) best = [n, [a, b]];
    }
    if (best && best[0] < raw.length * 0.8) return best[1];
    if (w.length === 1 && raw.length >= 16) {
      const parts = raw.split(/(?<=[_\-/])/);
      if (parts.length > 1) {
        let sb = null;
        for (let i = 1; i < parts.length; i++) {
          const a = parts.slice(0, i).join('');
          const b = parts.slice(i).join('');
          const n = Math.max(a.length, b.length);
          if (!sb || n < sb[0]) sb = [n, [a, b]];
        }
        if (sb && sb[0] < raw.length * 0.8) return sb[1];
      }
    }
    return [raw];
  }
  window.VMLabels = { place, wrap };
})();
