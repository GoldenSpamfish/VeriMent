/* Where the words go on a drawing: after everything else is drawn, each label takes the best spot that covers nothing. */
(() => {
  'use strict';
  const WIRE = 14; const TEXT = 420; const PART = 320;
  const hit = (a, b) => Math.min(a[2], b[2]) - Math.max(a[0], b[0]) > 0.5 && Math.min(a[3], b[3]) - Math.max(a[1], b[1]) > 0.5;
  /**
   * wires: [[x, y, tail]] points along every line. `tail` names the loose end a point belongs to, with its distance from the tip as a 4th value.
   * parts: [{ id, box }]. items: [{ id, optional, spots: [{ box, also: [box], cost, inside, cut: [tail, length], ... }] }].
   * Gives each item { spot, clean }. An optional item without a clean spot gets none.
   */
  function place(wires, parts, items) {
    const CELL = 60; const grid = new Map(); const key = (x, y) => `${Math.floor(x / CELL)},${Math.floor(y / CELL)}`;
    for (const p of wires) { const k = key(p[0], p[1]); if (!grid.has(k)) grid.set(k, []); grid.get(k).push(p); }
    const under = (b, cut) => { let n = 0; for (let i = Math.floor(b[0] / CELL); i <= Math.floor(b[2] / CELL); i++) for (let j = Math.floor(b[1] / CELL); j <= Math.floor(b[3] / CELL); j++) for (const p of grid.get(`${i},${j}`) || []) if (p[0] > b[0] && p[0] < b[2] && p[1] > b[1] && p[1] < b[3] && !(cut && p[2] === cut[0] && p[3] <= cut[1])) n++; return n; };
    // What a spot covers never changes, except for the other labels
    for (const it of items) for (const s of it.spots) { s.all = [s.box, ...(s.also || [])]; s.hard = 0; for (const b of s.all) { s.hard += WIRE * under(b, s.cut); for (const p of parts) if (p.id !== s.inside && hit(b, p.box)) s.hard += PART; } }
    const now = new Map(); const clash = (s, me) => { let n = 0; for (const [id, o] of now) if (id !== me && o && s.all.some((a) => o.all.some((b) => hit(a, b)))) n += TEXT; return n; };
    const choose = (it) => { let best = null; let low = Infinity; for (const s of it.spots) { if (s.hard + s.cost >= low) continue; const h = s.hard + clash(s, it.id); if (h + s.cost < low) { low = h + s.cost; best = s; best.left = h; } } if (it.optional && (!best || best.left)) best = null; const was = now.get(it.id); now.set(it.id, best); return was !== best; };
    const free = (it) => it.spots.filter((s) => !s.hard).length; const order = items.filter((i) => !i.optional).sort((a, b) => free(a) - free(b)); const late = items.filter((i) => i.optional);
    for (const it of order) choose(it);
    for (let pass = 0; pass < 5; pass++) { let moved = false; for (const it of order) moved = choose(it) || moved; if (!moved) break; }
    for (const it of late) choose(it);
    return new Map(items.map((it) => { const s = now.get(it.id); return [it.id, { spot: s, clean: !!s && s.hard + clash(s, it.id) === 0 }]; }));
  }
  /** Two lines of about the same length, or one if there is no good break. */
  function wrap(text) { const w = text.split(' '); let best = null; for (let i = 1; i < w.length; i++) { const a = w.slice(0, i).join(' '); const b = w.slice(i).join(' '); const n = Math.max(a.length, b.length); if (i === 1 && /^To$/i.test(a)) continue; if (!best || n < best[0]) best = [n, [a, b]]; } return best && best[0] < text.length * 0.8 ? best[1] : [text]; }
  window.VMLabels = { place, wrap };
})();
