/* Draw on a picture of the 3D view and send it as a comment. Every mark also says which parts it touches, and where. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const COLORS = [['red', '#ff3b30'], ['orange', '#ff9500'], ['yellow', '#ffd60a'], ['green', '#34c759'], ['blue', '#2f8bff'], ['purple', '#c65cff'], ['white', '#ffffff'], ['black', '#111111']];
  const HEX = Object.fromEntries(COLORS);
  const svg = (d) => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
  const PEN = 'M4 20l1-4.5L16.5 4a2.1 2.1 0 0 1 3 0l.5.5a2.1 2.1 0 0 1 0 3L8.5 19z M14.5 6l3.5 3.5';
  const TOOLS = [['pen', 'Pen', PEN], ['polyline', 'Line, corner to corner', 'M4 18l5-9 6 5 5-9M4 18h.01M9 9h.01M15 14h.01M20 5h.01'], ['arrow', 'Arrow', 'M5 19L19 5M10 5h9v9'], ['rectangle', 'Rectangle', 'M4 6h16v12H4z'], ['circle', 'Circle', 'M12 4.5c5 0 8.5 3.2 8.5 7.5s-3.5 7.5-8.5 7.5S3.5 16.3 3.5 12 7 4.5 12 4.5z'], ['triangle', 'Triangle', 'M12 5l8.5 14h-17z'], ['text', 'Text', 'M5 7V5h14v2M12 5v14M9 19h6']];
  const CSS = `
#dw{position:absolute;inset:0;z-index:40;display:flex;align-items:center;justify-content:center;background:var(--view);overflow:hidden}
#dw canvas{width:auto;height:auto;max-width:100%;max-height:100%;touch-action:none;cursor:crosshair;display:block}#dw[data-tool=text] canvas{cursor:text}
.dwBar{position:absolute;left:50%;transform:translateX(-50%);z-index:2;display:flex;align-items:center;gap:4px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:5px;box-shadow:0 8px 28px rgba(0,0,0,.2);max-width:calc(100% - 16px);transition:opacity .12s}
#dw.busy .dwBar{opacity:.18;pointer-events:none}
#dwTop{top:12px;flex-wrap:wrap;justify-content:center;width:max-content}#dwEnd{bottom:14px;width:min(600px,calc(100% - 16px));flex-wrap:wrap;padding:8px;gap:8px}
#dwTop button{min-width:32px;height:32px;padding:0 6px;border:0;border-radius:7px;background:none;display:inline-flex;align-items:center;justify-content:center;color:inherit}
#dwTop button:hover{background:var(--raise)}#dwTop button[aria-pressed=true]{background:var(--pick)}#dwTop button:disabled{opacity:.35;cursor:default}
#dwTop .dwDone{background:var(--accent);color:#fff;padding:0 10px}#dwTop .dwDone[hidden]{display:none}#dwTop .dwC i{width:18px;height:18px;border-radius:50%;box-shadow:0 0 0 1px rgba(128,128,128,.6)}#dwTop .dwC[aria-pressed=true]{background:none}#dwTop .dwC[aria-pressed=true] i{box-shadow:0 0 0 2px var(--panel),0 0 0 4px var(--ink)}#dwTop .dwC{min-width:28px;padding:0}
.dwGap{width:1px;height:20px;background:var(--line);margin:0 4px}.dwG{display:flex;align-items:center;gap:2px}
#dwEnd textarea{flex:1 1 220px;min-width:0;height:40px;resize:none;background:var(--sunk);border:1px solid var(--line);border-radius:8px;padding:9px 10px;font:inherit;line-height:20px;color:inherit}
#dwEnd textarea:focus{outline:1px solid var(--accent)}#dwEnd .bt{height:40px;padding:0 16px}#dwEnd .psNote{flex-basis:100%;margin:0}#dwEnd a{color:var(--link)}
#dwType{position:absolute;z-index:3;min-width:120px;width:200px;padding:2px 6px;border:1px dashed var(--ink);border-radius:4px;background:var(--panel);color:var(--ink);font-weight:600}
.drawing .ftr,.drawing .ftl,.drawing #mdPill,.drawing #mdTree,.drawing #mdSide,.drawing #cmPanel,.drawing #cmPins,.drawing #hoverChip,.drawing #mdSel,.drawing #mdBar,.drawing #mdInfoV,.drawing .inBar,.drawing #inMs,.drawing .inTag,.drawing #b3,.drawing #b3say,.drawing #peekWrap,.drawing #measPill,.drawing #mdCmp,.drawing #mdNext{display:none!important}
#dwBtn{--i:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.7' stroke-linejoin='round'%3E%3Cpath d='${PEN}'/%3E%3C/svg%3E")}
@media(max-width:640px){#dwTop{top:8px;padding:4px}#dwTop button{min-width:31px;height:36px;padding:0 5px}#dwTop .dwC{min-width:32px}#dwTop .dwGap{display:none}#dwLast{margin-left:auto}#dwTop .dwDone:not([hidden])~[aria-label='Clear all']{display:none}#dwTop>.dwG:not(#dwLast)+.dwGap+.dwG:not(#dwLast){order:3}#dwEnd{bottom:8px}}`;

  /** The corners of a shape with straight sides, from the mark. */
  const corners = (m) => { const [a, b] = [m.pts[0], m.pts[m.pts.length - 1]]; if (m.tool === 'rectangle') return [a, [b[0], a[1]], b, [a[0], b[1]]]; if (m.tool === 'triangle') return [[(a[0] + b[0]) / 2, a[1]], b, [a[0], b[1]]]; return m.pts; };
  const SIDES = ['polyline', 'polygon', 'rectangle', 'triangle'];

  /** Marks are kept in parts of the picture's width and height, so they fit any size of it. */
  function paint(g, m, W, H) {
    const w = Math.max(3, Math.min(W, H) / 170); const P = m.pts.map(([x, y]) => [x * W, y * H]); const a = P[0]; const b = P[P.length - 1];
    g.lineCap = 'round'; g.lineJoin = 'round';
    const edge = m.color === 'black' ? 'rgba(255,255,255,.75)' : 'rgba(0,0,0,.6)'; // seen on any background
    if (m.tool === 'text') {
      const s = Math.max(16, Math.min(W, H) / 30); g.font = `600 ${s}px Inter,Segoe UI,system-ui,sans-serif`; g.textBaseline = 'middle';
      g.lineWidth = s / 5; g.strokeStyle = edge; g.fillStyle = HEX[m.color];
      const pad = 8; const maxW = Math.max(60, W - pad * 2); const words = String(m.text || '').split(/\s+/); const lines = []; let cur = '';
      for (const word of words) {
        const next = cur ? `${cur} ${word}` : word;
        if (cur && g.measureText(next).width > maxW) { lines.push(cur); cur = word; } else cur = next;
      }
      if (cur) lines.push(cur);
      const widest = Math.min(maxW, Math.max(...lines.map((l) => g.measureText(l).width), 0));
      const tx = Math.max(pad, Math.min(W - pad - widest, a[0]));
      const lh = s * 1.25; const totalH = lh * lines.length;
      const ty0 = Math.max(pad + s * 0.5, Math.min(H - pad - totalH + s * 0.5, a[1]));
      lines.forEach((l, idx) => { const y = ty0 + idx * lh; g.strokeText(l, tx, y, maxW); g.fillText(l, tx, y, maxW); });
      return;
    }
    for (const [c, k] of [[edge, w + Math.max(2, w * 0.6)], [HEX[m.color], w]]) {
      g.strokeStyle = c; g.lineWidth = k; g.beginPath();
      if (m.tool === 'circle') g.ellipse((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, Math.abs(a[0] - b[0]) / 2, Math.abs(a[1] - b[1]) / 2, 0, 0, 7);
      else if (SIDES.includes(m.tool)) { corners(m).forEach(([x, y], i) => (i ? g.lineTo(x * W, y * H) : g.moveTo(x * W, y * H))); if (m.tool !== 'polyline') g.closePath(); }
      else if (m.tool === 'arrow') {
        const t = Math.atan2(b[1] - a[1], b[0] - a[0]); const h = Math.min(w * 6, Math.hypot(b[0] - a[0], b[1] - a[1]) * 0.6);
        g.moveTo(...a); g.lineTo(...b); for (const q of [2.6, -2.6]) { g.moveTo(...b); g.lineTo(b[0] + h * Math.cos(t + q), b[1] + h * Math.sin(t + q)); }
      } else { g.moveTo(...a); if (P.length === 1) g.lineTo(a[0] + 0.1, a[1]); for (let i = 1; i < P.length - 1; i++) g.quadraticCurveTo(...P[i], (P[i][0] + P[i + 1][0]) / 2, (P[i][1] + P[i + 1][1]) / 2); g.lineTo(...b); }
      g.stroke();
    }
  }

  /** Where to look for parts under a mark: `at` is what it means most, `more` is what else it covers. */
  function probes(m, aspect) {
    const P = m.pts; const a = P[0]; const b = P[P.length - 1]; const some = (n) => Array.from({ length: Math.min(n, P.length) }, (_, i, all) => P[Math.round((i * (P.length - 1)) / Math.max(1, Math.min(n, P.length) - 1))]);
    const inside = (x0, y0, x1, y1) => { const out = []; for (const u of [0, -0.55, 0.55]) for (const v of [0, -0.55, 0.55]) out.push([(x0 + x1) / 2 + (u * (x1 - x0)) / 2, (y0 + y1) / 2 + (v * (y1 - y0)) / 2]); return out; };
    if (m.tool === 'arrow') return { at: [b], from: a, more: [] };
    if (m.tool === 'polyline') return { at: [P[0]], more: P.slice(1), path: true };
    if (m.tool === 'polygon' || m.tool === 'rectangle' || m.tool === 'triangle') { // look only inside the outline
      const C = corners(m); const xs = C.map((p) => p[0]); const ys = C.map((p) => p[1]); const has = ([x, y]) => { let ok = false; C.forEach((p, i) => { const r = C[(i + 1) % C.length]; if ((p[1] > y) !== (r[1] > y) && x < ((r[0] - p[0]) * (y - p[1])) / (r[1] - p[1]) + p[0]) ok = !ok; }); return ok; };
      const mid = [xs.reduce((s, v) => s + v, 0) / C.length, ys.reduce((s, v) => s + v, 0) / C.length]; const q = [mid, ...inside(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys))].filter(has);
      return { at: [q[0] || C[0]], more: q.slice(1), corners: C };
    }
    if (m.tool === 'circle') { const q = inside(a[0], a[1], b[0], b[1]); return { at: [q[0]], more: q.slice(1) }; }
    if (m.tool === 'text') return { at: [a], more: [] };
    const d = (p, q) => Math.hypot((p[0] - q[0]) * aspect, p[1] - q[1]); let long = 0; for (let i = 1; i < P.length; i++) long += d(P[i - 1], P[i]);
    let area = 0; P.forEach((p, i) => { const q = P[(i + 1) % P.length]; area += ((p[0] * q[1] - q[0] * p[1]) * aspect) / 2; });
    if (long > 0.06 && d(a, b) < long * 0.2 && Math.abs(area) > long * long * 0.04) { // a hand-drawn arrow also ends near its start, but goes around very little
      const xs = P.map((p) => p[0]); const ys = P.map((p) => p[1]); const q = inside(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)); return { at: [q[0]], more: q.slice(1), loop: true }; }
    return { at: [P[P.length >> 1]], more: some(8), path: true };
  }

  /**
   * bridge: the one comments.js gets. `t`: { anchor() the view now, home(body, xyz) a point where its part really sits, send(words, marks, canvas, anchor, ui) }
   */
  function init(bridge, t) {
    document.head.append(el('style', '', CSS));
    const open = el('button', 'fl mdIc', 'Draw'); open.id = 'dwBtn'; open.type = 'button'; open.title = 'Draw on this view'; open.setAttribute('aria-label', 'Draw on this view'); open.setAttribute('aria-pressed', 'false');
    const ms = document.getElementById('msB'); if (ms && ms.parentNode === bridge.bar) ms.after(open); else bridge.bar.append(open);
    let now = null; // the drawing that is open
    let starting = false;
    let color = 'red'; let tool = 'pen';
    const listeners = new Set();
    const notify = (busy) => { for (const fn of listeners) { try { fn(busy); } catch (_) { /* listener error */ } } };
    const onChange = (fn) => { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => listeners.delete(fn); };

    /** The first part under a spot on the picture. The camera is the one from when the picture was taken. */
    function under(vp, camera, [x, y]) {
      if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1) || !vp._raycaster) return null;
      vp._raycaster.setFromCamera({ x: x * 2 - 1, y: 1 - y * 2 }, camera);
      for (const h of vp._raycaster.intersectObjects(vp._pickables || [], false)) {
        const r = (h.object.userData || {}).record;
        if (!h.object.visible || (r && (!r.wrapper.visible || r.userHidden || r.isPrevGhost))) continue;
        if ((vp._activeClipPlanes || []).length && vp._clipPlane.distanceToPoint(h.point) < -1e-4) continue;
        const body = h.object.userData.bodyName; if (!body) continue;
        return { body, xyz_mm: t.home(body, h.point.toArray()).map((v) => +v.toFixed(2)) };
      }
      return null;
    }
    function touched(m) {
      const { vp, camera, W, H } = now; const p = probes(m, W / H); const out = { tool: p.loop ? 'loop' : m.tool, color: m.color }; if (m.text) out.text = m.text;
      const hit = (q) => under(vp, camera, q); const main = hit(p.at[0]); const rest = p.more.map(hit).filter(Boolean); const from = p.from && hit(p.from);
      const n = new Map(); for (const h of [main, ...rest].filter(Boolean)) n.set(h.body, (n.get(h.body) || 0) + 1);
      out.parts = [...n].sort((a, b) => b[1] - a[1]).map(([b]) => b).slice(0, 5);
      const at = main || rest.find((h) => h.body === out.parts[0]); if (at) Object.assign(out, { body: at.body, xyz_mm: at.xyz_mm });
      if (!at) { // beside the model: say what it is next to
        const all = p.corners || m.pts; const pts = [p.at[0], all[0], all[all.length - 1], all[all.length >> 1]];
        const beside = () => { for (const r of [0.015, 0.035, 0.06, 0.09]) for (const q of pts) for (let k = 0; k < 8; k++) { const h = hit([q[0] + (r * Math.cos((k * Math.PI) / 4) * H) / W, q[1] + r * Math.sin((k * Math.PI) / 4)]); if (h) return h; } return null; };
        const h = beside(); if (h) Object.assign(out, { near: h.body, body: h.body, xyz_mm: h.xyz_mm });
      }
      if (from) out.from = from; if (p.path) out.path_mm = (m.tool === 'polyline' ? [main, ...rest] : rest).filter(Boolean).map((h) => h.xyz_mm);
      if (p.corners) { const c = p.corners.map(hit); if (c.every(Boolean)) out.path_mm = c.map((h) => h.xyz_mm); } // only when every corner is on the model
      return out;
    }

    function redraw() {
      const { g, base, W, H, marks, live, undo, redo, clear, hist, future } = now; g.drawImage(base, 0, 0);
      for (const m of live ? [...marks, live] : marks) paint(g, m, W, H);
      undo.disabled = !marks.length && !live && !hist.length;
      redo.disabled = !future.length;
      clear.disabled = !marks.length && !live;
      const poly = live && live.tool === 'polyline' && live.set ? live.set.length : 0; now.done.hidden = poly < 2; if (poly > 2) { g.beginPath(); g.arc(live.set[0][0] * W, live.set[0][1] * H, 7 * now.k(), 0, 7); g.lineWidth = 2 * now.k(); g.strokeStyle = '#fff'; g.stroke(); }
    }
    function snapshotMarks() { now.hist.push(now.marks.slice()); if (now.hist.length > 50) now.hist.shift(); now.future.length = 0; }
    function add(m) { snapshotMarks(); try { m.on = touched(m); } catch (_) { m.on = { tool: m.tool, color: m.color, text: m.text, parts: [] }; } now.marks.push(m); redraw(); }
    /** Ends the line being drawn. Its last point follows the mouse, so only the ones that were clicked count. */
    function finish(closed) { const L = now && now.live; if (!L || !L.set) return; now.live = null; if (L.set.length > 1) add({ tool: closed ? 'polygon' : 'polyline', color: L.color, pts: L.set }); else redraw(); }
    function shut(quiet) {
      if (!now) {
        bridge.shell.classList.remove('drawing');
        open.classList.remove('on');
        open.setAttribute('aria-pressed', 'false');
        bridge.host.querySelectorAll('#dw').forEach((n) => n.remove());
        return;
      }
      const vp = now.vp;
      now.box.remove();
      if (vp) {
        vp._mdBusy = Math.max(0, (vp._mdBusy || 1) - 1);
        if (vp.requestRender) vp.requestRender();
      }
      now = null;
      bridge.shell.classList.remove('drawing');
      open.classList.remove('on');
      open.setAttribute('aria-pressed', 'false');
      notify(false);
      if (t && t.onClose) t.onClose();
      if (!quiet && open.isConnected && open.offsetParent) open.focus();
    }
    /** A drawing takes a while to make, so one stray tap doesn't throw it away. */
    function leave() {
      if (!now || now.sending) return; if (now.live && now.live.set) return finish(); const { marks, note, x } = now;
      if (!(marks.length || note.value.trim()) || x.dataset.sure) return shut();
      x.dataset.sure = '1'; x.textContent = 'Discard?'; setTimeout(() => { if (x.isConnected) { delete x.dataset.sure; x.textContent = '×'; } }, 3500);
    }

    function type(p) {
      const { box, canvas, topBar, endBar } = now; const r = canvas.getBoundingClientRect(); const b = box.getBoundingClientRect(); const x = el('input'); x.id = 'dwType'; x.maxLength = 120; x.setAttribute('aria-label', 'Text on the drawing');
      const minY = (topBar ? topBar.offsetHeight : 44) + 18;
      const maxY = Math.max(minY, b.height - (endBar ? endBar.offsetHeight : 56) - 42);
      x.style.left = `${Math.max(4, Math.min(b.width - 208, r.left - b.left + p[0] * r.width - 6))}px`;
      x.style.top = `${Math.max(minY, Math.min(maxY, r.top - b.top + p[1] * r.height - 14))}px`;
      let over = false;
      const keep = (ok) => { if (over) return; over = true; const w = x.value.trim(); x.remove(); if (ok && w && now) add({ tool: 'text', color, text: w, pts: [p] }); };
      x.onblur = () => keep(true); x.onkeydown = (e) => { if (e.key === 'Enter') keep(true); if (e.key === 'Escape') { e.stopPropagation(); keep(false); } }; box.append(x); setTimeout(() => x.focus());
    }

    async function start() {
      if (now) return leave();
      if (starting) return;
      starting = true;
      let vp = null;
      let lockedBusy = false;
      try {
        const pid = bridge.pid();
        await bridge.drawn();
        if (pid !== bridge.pid()) return;
        vp = bridge.vp();
        if (!vp || !vp.renderer || !vp.renderer.domElement.clientWidth) return bridge.toast('Open the 3D view first');
        if (t && t.onOpen) t.onOpen();
        bridge.host.querySelectorAll('#dw').forEach((n) => n.remove());
        vp._mdBusy = (vp._mdBusy || 0) + 1; lockedBusy = true; // the 3D view rests while its picture is up
        const src = vp.renderer.domElement; vp.renderer.render(vp.scene, vp.camera);
        const k = Math.min(1, 1800 / Math.max(src.width, src.height)); const W = Math.round(src.width * k); const H = Math.round(src.height * k);
        const base = el('canvas'); base.width = W; base.height = H; base.getContext('2d').drawImage(src, 0, 0, W, H);
        const canvas = el('canvas'); canvas.width = W; canvas.height = H; canvas.style.aspectRatio = `${W} / ${H}`; canvas.setAttribute('role', 'img'); canvas.setAttribute('aria-label', 'A picture of the 3D view to draw on');
        vp.camera.updateMatrixWorld(); const camera = vp.camera.clone(); camera.updateMatrixWorld(true);
        const box = el('div'); box.id = 'dw'; box.dataset.tool = tool;
        const top = el('div', 'dwBar'); top.id = 'dwTop'; top.setAttribute('role', 'toolbar'); top.setAttribute('aria-label', 'Drawing tools');
        const b1 = (label, html, run) => { const b = el('button'); b.type = 'button'; b.title = label; b.setAttribute('aria-label', label); b.innerHTML = html; b.onclick = run; return b; };
        const press = (all, on) => all.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.k === on)));
        const group = (list, val, set) => { const d = el('div', 'dwG'); const all = list.map(([key, label, html]) => { const b = b1(label, html, () => { set(key); press(all, key); }); b.dataset.k = key; return b; }); press(all, val); d.append(...all); d._all = all; d._set = (key) => { set(key); press(all, key); }; return d; };
        const tools = group(TOOLS.map(([key, l, d]) => [key, l, svg(d)]), tool, (v) => { finish(); tool = v; box.dataset.tool = v; });
        const colors = group(COLORS.map(([n, h]) => [n, n[0].toUpperCase() + n.slice(1), `<i style="background:${h}"></i>`]), color, (v) => { color = v; }); for (const b of colors.children) b.className = 'dwC';
        const doUndo = () => {
          const L = now.live;
          if (L && L.set) { L.set.pop(); if (L.set.length) L.pts = [...L.set]; else now.live = null; redraw(); return; }
          if (now.hist.length) { now.future.push(now.marks.slice()); now.marks = now.hist.pop(); redraw(); }
          else if (now.marks.length) { now.future.push(now.marks.slice()); now.marks.pop(); redraw(); }
        };
        const doRedo = () => {
          if (!now.future.length) return;
          now.live = null; now.hist.push(now.marks.slice()); now.marks = now.future.pop(); redraw();
        };
        const undo = b1('Undo (Ctrl+Z)', svg('M9 7L4.5 11.5 9 16M5 11.5h9a5 5 0 0 1 0 10h-2'), doUndo);
        const redo = b1('Redo (Ctrl+Y)', svg('M15 7l4.5 4.5L15 16M19 11.5h-9a5 5 0 0 0 0 10h2'), doRedo);
        const clear = b1('Clear all', 'Clear', () => { if (!now.marks.length && !now.live) return; if (now.marks.length) snapshotMarks(); now.live = null; now.marks = []; redraw(); });
        const x = b1('Close', '×', leave); const done = b1('Finish this line', 'Done', () => finish()); done.hidden = true; done.className = 'dwDone'; const gap = () => el('span', 'dwGap');
        const last = el('div', 'dwG'); last.id = 'dwLast'; last.append(done, undo, redo, clear, x); top.append(tools, gap(), colors, gap(), last);
        const end = el('div', 'dwBar'); end.id = 'dwEnd'; const note = el('textarea'); note.placeholder = 'What should change?'; note.setAttribute('aria-label', 'What should change?'); note.maxLength = 4000;
        const send = el('button', 'bt pri', 'Send'); end.append(note, send);
        box.append(canvas, top, end); bridge.host.append(box);
        now = { pid, vp, camera, W, H, base, canvas, g: canvas.getContext('2d'), marks: [], hist: [], future: [], live: null, box, topBar: top, endBar: end, tools, note, x, undo, redo, clear, done, k: () => W / (canvas.clientWidth || W), anchor: t.anchor() };
        lockedBusy = false;
        bridge.shell.classList.add('drawing'); open.classList.add('on'); open.setAttribute('aria-pressed', 'true'); redraw(); notify(true);

        const at = (e) => { const r = canvas.getBoundingClientRect(); const c = (v) => Math.max(0, Math.min(1, v)); return [c((e.clientX - r.left) / (r.width || 1)), c((e.clientY - r.top) / (r.height || 1))]; };
        let finger = null; let from = null; const px = (p, q) => Math.hypot((p[0] - q[0]) * W, (p[1] - q[1]) * H) / now.k();
        /** Shift: squares, true circles, and lines at even angles. */
        const neat = (p, a, e, kind) => { if (!e.shiftKey) return p; const dx = (p[0] - a[0]) * W; const dy = (p[1] - a[1]) * H; if (kind === 'line') { const r = Math.hypot(dx, dy); const s = Math.PI / 12; const q = Math.round(Math.atan2(dy, dx) / s) * s; return [a[0] + (r * Math.cos(q)) / W, a[1] + (r * Math.sin(q)) / H]; } const m = Math.max(Math.abs(dx), Math.abs(dy)); return [a[0] + (Math.sign(dx) * m) / W, a[1] + (Math.sign(dy) * m) / H]; };
        /** A corner of a polyline. The first one again closes it, the last one again ends it. */
        const corner = (p, e) => { const L = now.live; if (!L || !L.set) { now.live = { tool: 'polyline', color, set: [p], pts: [p] }; return redraw(); } const S = L.set; if (S.length > 2 && px(p, S[0]) < 14) return finish(true); if (px(p, S[S.length - 1]) < 8) return S.length > 1 ? finish() : undefined; if (S.length > 23) return finish(); const q = neat(p, S[S.length - 1], e, 'line'); S.push(q); L.pts = [...S]; redraw(); };
        canvas.onpointerdown = (e) => {
          if (e.button || finger != null || now.sending) return; if (box.querySelector('#dwType')) return; e.preventDefault(); if (document.activeElement) document.activeElement.blur();
          if (tool === 'text') return type(at(e));
          finger = e.pointerId; try { canvas.setPointerCapture(finger); } catch (_) { /* capture unavailable */ } box.classList.add('busy');
          if (tool === 'polyline') { from = at(e); corner(from, e); return; }
          now.live = { tool, color, pts: [at(e)] }; redraw();
        };
        canvas.onpointermove = (e) => {
          if (!now || !now.live) return; const L = now.live;
          if (L.set) { if (finger == null || px(at(e), from) > 8) L.pts = [...L.set, neat(at(e), L.set[L.set.length - 1], e, 'line')]; } else if (e.pointerId !== finger) return;
          else if (L.tool === 'pen') { for (const q of e.getCoalescedEvents && e.getCoalescedEvents().length ? e.getCoalescedEvents() : [e]) { const p = at(q); const o = L.pts[L.pts.length - 1]; if (Math.hypot((p[0] - o[0]) * W, (p[1] - o[1]) * H) > 2) L.pts.push(p); } } else L.pts[1] = neat(at(e), L.pts[0], e, L.tool === 'arrow' ? 'line' : 'box');
          if (!now.due) { now.due = true; requestAnimationFrame(() => { if (now) { now.due = false; redraw(); } }); }
        };
        const lift = (e) => {
          if (e.pointerId !== finger) return; finger = null; box.classList.remove('busy'); if (!now) return; const L = now.live; if (!L) return;
          if (L.set) { if (px(at(e), from) > 14) corner(at(e), e); return; } // dragging makes a side too, which is easier with a finger
          now.live = null;
          const [a, b] = [L.pts[0], L.pts[L.pts.length - 1]]; if (L.tool !== 'pen' && Math.hypot((a[0] - b[0]) * W, (a[1] - b[1]) * H) < 8) return redraw(); // a tap, not a shape
          add(L);
        };
        canvas.onpointerup = lift; canvas.onpointercancel = (e) => { if (e.pointerId === finger) { finger = null; box.classList.remove('busy'); if (now && !(now.live && now.live.set)) { now.live = null; redraw(); } } };
        box.addEventListener('contextmenu', (e) => e.preventDefault());

        const go = async () => {
          if (!now || now.sending) return; const typing = box.querySelector('#dwType'); if (typing) typing.blur(); finish();
          if (bridge.pid() !== now.pid) { shut(true); bridge.toast('Project changed — drawing cancelled'); return; }
          if (!now.marks.length) { bridge.toast('Draw on the picture first'); return; }
          now.sending = true; const me = now;
          try { const r = await t.send(note.value.trim() || 'Make the change I drew.', me.marks.map((m) => m.on), canvas, me.anchor, { send, box: end, pid: me.pid }); if (r && now === me) { me.sending = false; shut(); } }
          catch (_) { bridge.toast('Not sent. Is the workbench still running?'); } finally { me.sending = false; }
        };
        send.onclick = go;
        const HOTKEYS = { p: 'pen', l: 'polyline', a: 'arrow', r: 'rectangle', c: 'circle', t: 'text', '1': 'pen', '2': 'polyline', '3': 'arrow', '4': 'rectangle', '5': 'circle', '6': 'triangle', '7': 'text' };
        // The 3D view has one-key shortcuts that must not fire here
        box.addEventListener('keydown', (e) => {
          e.stopPropagation(); if (e.target === note && e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); return go(); }
          if (e.target !== note && !/INPUT|TEXTAREA/.test(e.target.tagName || '')) {
            const lk = e.key.toLowerCase();
            if ((e.ctrlKey || e.metaKey) && lk === 'z') { e.preventDefault(); if (e.shiftKey) redo.click(); else undo.click(); }
            else if ((e.ctrlKey || e.metaKey) && lk === 'y') { e.preventDefault(); redo.click(); }
            else if (!e.ctrlKey && !e.metaKey && !e.altKey && HOTKEYS[lk]) { e.preventDefault(); tools._set(HOTKEYS[lk]); }
          }
        });
      } catch (err) {
        if (lockedBusy && vp) vp._mdBusy = Math.max(0, (vp._mdBusy || 1) - 1);
        if (!now) {
          bridge.shell.classList.remove('drawing');
          open.classList.remove('on');
          open.setAttribute('aria-pressed', 'false');
          bridge.host.querySelectorAll('#dw').forEach((n) => n.remove());
        }
        throw err;
      } finally {
        starting = false;
      }
    }
    const GLOBAL_HOTKEYS = { p: 'pen', l: 'polyline', a: 'arrow', r: 'rectangle', c: 'circle', t: 'text', '1': 'pen', '2': 'polyline', '3': 'arrow', '4': 'rectangle', '5': 'circle', '6': 'triangle', '7': 'text' };
    addEventListener('keydown', (e) => {
      if (!now) return; const free = !/INPUT|TEXTAREA/.test(e.target.tagName || '');
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); if (e.target.id === 'dwType') { e.target.value = ''; e.target.blur(); } else leave(); }
      else if (free && e.key === 'Enter' && now.live && now.live.set) { e.preventDefault(); e.stopPropagation(); finish(); }
      else if (free && !now.box.contains(e.target)) {
        const lk = e.key.toLowerCase();
        if ((e.ctrlKey || e.metaKey) && lk === 'z') { e.preventDefault(); if (e.shiftKey) now.redo.click(); else now.undo.click(); }
        else if ((e.ctrlKey || e.metaKey) && lk === 'y') { e.preventDefault(); now.redo.click(); }
        else if (!e.ctrlKey && !e.metaKey && !e.altKey && GLOBAL_HOTKEYS[lk]) { e.preventDefault(); now.tools._set(GLOBAL_HOTKEYS[lk]); }
        e.stopPropagation();
      }
    }, true);
    open.onclick = start;
    return { close: shut, busy: () => !!now, onChange };
  }

  /** The marks in words, for a chat that gets text. */
  const words = (marks) => marks.map((m, i) => {
    const p = (m.parts || []).join(', '); const xyz = (v) => `(${v.join(', ')}) mm`;
    return `${i + 1}. ${m.color} ${m.tool}${m.text ? ` "${m.text}"` : ''}${p ? (m.tool === 'arrow' ? ' pointing at ' : ' on ') + p : m.near ? ` next to ${m.near}` : ' on empty space'}${m.xyz_mm ? ` at ${xyz(m.xyz_mm)}` : ''}${m.from ? `, starting on ${m.from.body} at ${xyz(m.from.xyz_mm)}` : ''}`;
  }).join('\n');
  window.__VERIMENT_DRAW__ = { init, words };
})();
