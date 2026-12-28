/* Move an axis in the 3D view. After SolidCraft has checked its travel, the slider stops where parts meet. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
.moAxis{margin-top:10px}.moAxis:first-of-type{margin-top:4px}
.moHead{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.moAxis input[type=range]{width:100%;margin:6px 0 0;min-height:24px}
.moEnds{display:flex;justify-content:space-between;font-size:13px;color:var(--ink2)}
.moAxis .mdNote,.moAxis+.mdNote{margin-top:6px}`;
  const I = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0];

  /** Convert a row-major 3x4 rigid transform's 3x3 rotation block to a unit quaternion [x, y, z, w]. */
  function matToQuat(m) {
    const m00 = m[0], m01 = m[1], m02 = m[2];
    const m10 = m[4], m11 = m[5], m12 = m[6];
    const m20 = m[8], m21 = m[9], m22 = m[10];
    const tr = m00 + m11 + m22;
    let x, y, z, w;
    if (tr > 0) {
      const s = Math.sqrt(tr + 1.0) * 2;
      w = 0.25 * s; x = (m21 - m12) / s; y = (m02 - m20) / s; z = (m10 - m01) / s;
    } else if (m00 > m11 && m00 > m22) {
      const s = Math.sqrt(1.0 + m00 - m11 - m22) * 2;
      w = (m21 - m12) / s; x = 0.25 * s; y = (m01 + m10) / s; z = (m02 + m20) / s;
    } else if (m11 > m22) {
      const s = Math.sqrt(1.0 + m11 - m00 - m22) * 2;
      w = (m02 - m20) / s; x = (m01 + m10) / s; y = 0.25 * s; z = (m12 + m21) / s;
    } else {
      const s = Math.sqrt(1.0 + m22 - m00 - m11) * 2;
      w = (m10 - m01) / s; x = (m02 + m20) / s; y = (m12 + m21) / s; z = 0.25 * s;
    }
    const l = Math.hypot(x, y, z, w) || 1;
    return [x / l, y / l, z / l, w / l];
  }

  function slerpQuat(a, b, t) {
    let dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
    const s = dot < 0 ? -1 : 1;
    dot = Math.min(1, Math.abs(dot));
    const th = Math.acos(dot);
    const sn = Math.sin(th);
    const p = sn < 1e-5 ? 1 - t : Math.sin((1 - t) * th) / sn;
    const q = (sn < 1e-5 ? t : Math.sin(t * th) / sn) * s;
    const x = a[0] * p + b[0] * q;
    const y = a[1] * p + b[1] * q;
    const z = a[2] * p + b[2] * q;
    const w = a[3] * p + b[3] * q;
    const l = Math.hypot(x, y, z, w) || 1;
    return [x / l, y / l, z / l, w / l];
  }

  function quatPosToMat(q, tx, ty, tz) {
    const [x, y, z, w] = q;
    const xx = x * x, yy = y * y, zz = z * z;
    const xy = x * y, xz = x * z, yz = y * z;
    const wx = w * x, wy = w * y, wz = w * z;
    return [
      1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy), tx,
      2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx), ty,
      2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy), tz,
    ];
  }

  /** 3x4 rows for sliding or turning by `v` from the drawn pose. */
  function given(a, v) {
    const [x, y, z] = a.direction;
    if (a.type !== 'turn') return [1, 0, 0, x * v, 0, 1, 0, y * v, 0, 0, 1, z * v];
    const t = v * Math.PI / 180;
    const c = Math.cos(t), s = Math.sin(t), k = 1 - c;
    const r = [[c + x * x * k, x * y * k - z * s, x * z * k + y * s], [y * x * k + z * s, c + y * y * k, y * z * k - x * s], [z * x * k - y * s, z * y * k + x * s, c + z * z * k]];
    return r.flatMap((q, i) => [...q, a.point[i] - q[0] * a.point[0] - q[1] * a.point[1] - q[2] * a.point[2]]);
  }

  /** Where each body is when the axis is at `v`: Map of body to orthonormal 3x4 rows via quaternion SLERP + translation LERP. */
  function poses(a, v) {
    const list = a.result && a.result.poses;
    if (!list) return new Map(a.bodies.map((b) => [b, given(a, v)]));
    let i = list.findIndex((p) => p.value >= v);
    if (i < 0) i = list.length - 1;
    const q = list[i], p = list[Math.max(0, i - 1)];
    const f = q.value > p.value ? Math.min(1, Math.max(0, (v - p.value) / (q.value - p.value))) : 1;
    const out = new Map();
    for (const b of new Set([...Object.keys(p.moves), ...Object.keys(q.moves)])) {
      const m = p.moves[b] || I, n = q.moves[b] || I;
      if (f <= 0) { out.set(b, m.slice()); continue; }
      if (f >= 1) { out.set(b, n.slice()); continue; }
      const qInterp = slerpQuat(matToQuat(m), matToQuat(n), f);
      out.set(b, quatPosToMat(qInterp, m[3] + (n[3] - m[3]) * f, m[7] + (n[7] - m[7]) * f, m[11] + (n[11] - m[11]) * f));
    }
    return out;
  }

  /** What one checked direction allows: where the slider ends, and how to say it. */
  function limit(w, unit) {
    const u = (v) => `${Math.abs(v).toFixed(1)}${unit === 'deg' ? '°' : ' mm'}`;
    const meets = w.hits.length ? `${w.hits[0][0]} meets ${w.hits[0][1]}` : w.loop ? 'the linkage can’t close any further' : 'two parts meet';
    if (w.stop != null && Math.abs(w.stop) < Math.abs(w.want) - 0.05) return { end: w.stop, bad: true, text: `Stops at ${u(w.stop)} of ${u(w.want)}: ${meets}.` };
    const room = w.stop != null ? `${u(w.stop - w.want)} to spare before ${meets}` : Math.abs(w.looked_to) > Math.abs(w.want) ? `at least ${u(w.looked_to - w.want)} to spare` : '';
    return { end: w.want, bad: false, text: `Clear for ${u(w.want)}${room ? `, ${room}` : ''}.` };
  }

  /** bridge as in modes.js. ui: show(bodies, color), point(xyz), wait(job), model() */
  function init(bridge, ui) {
    document.head.appendChild(el('style', '', CSS));
    const box = el('div');
    let list = [];
    let at = { id: '', v: 0 };
    let red = false;
    let working = '';
    let failed = {};
    let moved = false;

    let unsubExplode = null;
    let hookedVp = null;
    function detachExplode() {
      if (unsubExplode) { unsubExplode(); unsubExplode = null; }
      if (hookedVp && hookedVp._moOnExplode) { hookedVp._moOnExplode = null; }
      hookedVp = null;
    }
    function onVpExplode() {
      if (moved) {
        moved = false; at = { id: '', v: 0 };
        const vp = bridge.vp();
        if (vp) for (const r of vp._bodyRecords || []) r.wrapper.quaternion.set(0, 0, 0, 1);
        draw();
      }
    }

    function place() {
      const vp = bridge.vp();
      if (!vp) return;
      if (vp !== hookedVp) {
        detachExplode();
        hookedVp = vp;
        if (typeof vp.addExplodeListener === 'function') {
          unsubExplode = vp.addExplodeListener(onVpExplode);
        } else {
          if (!vp._moHooked) {
            const plain = vp.setExplode;
            vp.setExplode = function (t) { if (this._moOnExplode) this._moOnExplode(); return plain.call(this, t); };
            vp._moHooked = true;
          }
          vp._moOnExplode = onVpExplode;
        }
      }
      const a = list.find((x) => x.id === at.id);
      const on = a && at.v ? poses(a, at.v) : new Map();
      if (!on.size && !moved) return;
      if (vp.explodeFrac) { vp.setExplode(0); const e = document.getElementById('eSl'); if (e) { e.value = 0; e.dispatchEvent(new Event('input', { bubbles: true })); } }
      for (const r of vp._bodyRecords || []) {
        const m = on.get(r.isPrevGhost ? r.ghostOf : r.name) || I;
        r.wrapper.quaternion.setFromRotationMatrix({ elements: [m[0], m[4], m[8], 0, m[1], m[5], m[9], 0, m[2], m[6], m[10], 0, 0, 0, 0, 1] });
        r.wrapper.position.set(m[3], m[7], m[11]);
      }
      if (vp._selectedMarker) vp._selectedMarker.visible = false;
      if (vp._activeClipPlanes && vp._activeClipPlanes.length) vp._syncSectionCapAndStencils();
      if (vp.requestRender) vp.requestRender();
      moved = on.size > 0;
      if (bridge.synced) bridge.synced();
    }

    function home() {
      at = { id: '', v: 0 };
      place();
      if (red) { red = false; ui.show(null); }
    }

    function draw() {
      box.replaceChildren();
      if (!list.length) return;
      const out = el('div', 'mdBox');
      out.append(el('h2', '', 'Motion'));
      for (const a of list) out.append(one(a));
      out.append(el('div', 'mdNote', 'Other axes stay where they are drawn.'));
      box.append(out);
    }

    function one(a) {
      const unit = a.unit === 'deg' ? '°' : ' mm';
      const w = el('div', 'moAxis');
      const head = el('div', 'moHead');
      const now = el('span', 'tn');
      head.append(el('b', '', a.name), now);
      w.append(head);
      if (a.problem) { w.append(el('div', 'dmWarn', `Can’t use this axis from system.yaml: ${a.problem}.`)); return w; }
      const r = a.old ? null : a.result;
      const ways = r ? r.ways.map((x) => ({ ...x, ...limit(x, a.unit) })) : [];
      const travel = (r && r.travel) || a.travel;
      if (travel) {
        const span = Math.max(0, travel[1] - travel[0]);
        const s = el('input'); s.type = 'range'; s.min = travel[0]; s.max = travel[1]; s.step = span > 0 ? span / 1000 : 1; s.disabled = span <= 0;
        s.setAttribute('aria-label', `Move ${a.name}`);
        s.value = at.id === a.id ? at.v : 0;
        const tell = () => {
          const v = at.id === a.id ? at.v : 0;
          now.textContent = `${v > 0 ? '+' : ''}${v.toFixed(1)}${unit}`;
          s.setAttribute('aria-valuetext', now.textContent);
          const e = ways.find((x) => x.bad && at.id === a.id && Math.abs(v) > 1e-9 && Math.abs(v - x.end) < 1e-9);
          return e;
        };
        s.oninput = () => {
          let v = +s.value;
          if (Math.abs(v) < (travel[1] - travel[0]) / 200) v = 0; // the drawn pose is easy to find again
          for (const x of ways) if (Math.sign(x.want) === Math.sign(v) && Math.abs(v) > Math.abs(x.end)) v = x.end;
          s.value = v;
          const other = at.id && at.id !== a.id;
          at = { id: a.id, v };
          if (other) { const n = box.querySelectorAll('input[type=range]'); for (const i of n) if (i !== s) { i.value = 0; i.oninputReset(); } }
          place();
          const e = tell();
          if (e && e.hits.length) { if (!red) { red = true; ui.show(e.hits.slice(0, 1).flat(), 'fail'); } } else if (red) { red = false; ui.show(null); }
        };
        s.oninputReset = tell;
        const ends = el('div', 'moEnds'); ends.append(el('span', '', `${+travel[0].toFixed(1)}${unit}`), el('span', '', `${+travel[1].toFixed(1)}${unit}`));
        w.append(s, ends);
        tell();
      }
      for (const x of ways) w.append(el('div', x.bad ? 'dmBad' : 'mdNote', x.text));
      if (!r) w.append(el('div', a.old ? 'dmWarn' : 'mdNote', a.old ? 'The CAD or this axis changed since the last check.' : travel ? 'Not checked yet, so the slider won’t stop at a collision.' : 'Check it once to move it here.'));
      if (r && r.unseen && r.unseen.length) w.append(el('div', 'dmWarn', `Not included in the check: ${r.unseen.slice(0, 6).join(', ')}${r.unseen.length > 6 ? ` and ${r.unseen.length - 6} more` : ''}.`));
      if (a.flexible.length) { const n = el('div', 'mdNote', `${a.flexible.length} flexible ${a.flexible.length === 1 ? 'part stays' : 'parts stay'} where drawn and ${a.flexible.length === 1 ? 'isn’t' : 'aren’t'} checked.`); n.title = a.flexible.join(', '); w.append(n); }
      const b = el('button', 'bt', working === a.id ? 'Checking in SolidCraft…' : r ? 'Check again' : 'Check travel');
      b.disabled = !!working;
      b.onclick = () => check(a);
      const row = el('div', 'mdBtns');
      row.append(b);
      if (ways.some((x) => x.hits.length)) row.append(...ways.filter((x) => x.hits.length).map((x) => {
        const g = el('button', 'bt', ways.length > 1 ? `Go to ${x.stop > 0 ? '+' : ''}${x.stop.toFixed(1)}${unit}` : 'Go to the contact');
        g.onclick = () => { at = { id: a.id, v: x.stop }; place(); draw(); red = true; ui.show(x.hits[0], 'fail'); if (x.at) ui.point(x.at); };
        return g;
      }));
      w.append(row);
      if (failed[a.id]) w.append(el('div', 'dmBad', failed[a.id]));
      return w;
    }

    async function check(a) {
      if (working) return;
      const pid = bridge.pid();
      working = a.id; delete failed[a.id]; home(); draw();
      try { await ui.wait((await bridge.api('/motion', { model: ui.model(), axis: a.id })).job); } catch (e) { if (pid === bridge.pid()) failed[a.id] = e.message || 'That did not work.'; }
      if (pid !== bridge.pid()) return;
      working = '';
      await load();
    }

    async function load() {
      const pid = bridge.pid();
      const model = ui.model();
      let got = [];
      if (pid && model) try { got = (await bridge.api(`/motion?model=${encodeURIComponent(model)}`)).axes; } catch (_) { return; }
      if (pid !== bridge.pid() || model !== ui.model() || (JSON.stringify(got) === JSON.stringify(list) && box.childNodes.length && !working && !Object.keys(failed).length && !dirty)) return;
      dirty = false;
      home();
      list = got;
      draw();
    }
    let dirty = false;

    return {
      box, load, home: () => { const was = moved || at.id; home(); if (was) draw(); },
      /** A new scene was drawn, so every part is back home. */
      drawn: () => { detachExplode(); moved = false; at = { id: '', v: 0 }; red = false; dirty = true; load(); },
      project: () => { detachExplode(); list = []; failed = {}; working = ''; moved = false; at = { id: '', v: 0 }; draw(); },
    };
  }

  window.__VERIMENT_MOTION__ = { init, given, poses, limit };
})();
