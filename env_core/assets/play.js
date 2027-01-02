/* Plays a recorded run on the 3D model (`kind: play` in a view). The run comes from env_core/play.py. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
.pyBar{position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:22;display:flex;gap:6px;align-items:center;background:var(--glass);border:1px solid var(--line);border-radius:12px;padding:6px 10px;color:var(--ink);font-size:13px;width:min(560px,calc(100% - 24px))}.pyBar[hidden]{display:none}
.pyBar button{border:0;background:none;color:var(--ink);font:inherit;min-width:32px;height:32px;border-radius:8px;cursor:pointer}.pyBar button:hover{background:var(--raise)}.pyBar .go,.pyBar .go:hover{background:var(--accent);color:#fff;font-size:14px}.pyBar input{flex:1;min-width:60px;accent-color:var(--accent)}.pyBar span{font-variant-numeric:tabular-nums;color:var(--ink2);white-space:nowrap}
.modes.playing #mdFind{display:none}
@media(max-width:860px){.modes.playing .pyBar{bottom:calc(var(--sheet,0px) + 10px)}}`;
  const RATES = [1, 5, 10, 20, 40];
  const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

  /** The last key at or before t. `from` is where the last look ended, since time mostly moves on a little. */
  function at(keys, t, from) {
    let i = from || 0;
    if (i >= keys.length || keys[i][0] > t) { let a = 0; let b = keys.length - 1; while (a < b) { const m = (a + b + 1) >> 1; if (keys[m][0] <= t) a = m; else b = m - 1; } i = a; }
    while (i + 1 < keys.length && keys[i + 1][0] <= t) i++;
    return i;
  }

  /** Where a group is at time t: [x, y, z, qx, qy, qz, qw]. Straight between keys, and the short way round. */
  function pose(keys, t, i) {
    const a = keys[i]; const b = keys[i + 1];
    if (!b || t <= a[0]) return a.slice(1);
    const u = (t - a[0]) / (b[0] - a[0]); const out = [1, 2, 3].map((k) => a[k] + (b[k] - a[k]) * u);
    let dot = 0; for (let k = 4; k < 8; k++) dot += a[k] * b[k];
    const s = dot < 0 ? -1 : 1; const w = Math.acos(Math.min(1, Math.abs(dot))); const d = Math.sin(w);
    const p = d < 1e-5 ? 1 - u : Math.sin((1 - u) * w) / d; const q = (d < 1e-5 ? u : Math.sin(u * w) / d) * s;
    for (let k = 4; k < 8; k++) out.push(a[k] * p + b[k] * q);
    const n = Math.hypot(out[3], out[4], out[5], out[6]);
    return out.map((x, k) => (k > 2 ? x / n : x));
  }

  /** bridge: vp(), host. on: {step(i), begin()} */
  function init(bridge, on) {
    document.head.appendChild(el('style', '', CSS));
    const bar = el('div', 'pyBar'); bar.hidden = true;
    const btn = (t, title, run, cls) => { const b = el('button', cls || '', t); b.type = 'button'; b.title = title; b.setAttribute('aria-label', title); b.onclick = run; return b; };
    const play = btn('▶', 'Play', () => (running ? stop() : start()), 'go');
    const seekR = el('input'); Object.assign(seekR, { type: 'range', min: 0, max: 1, step: 'any', value: 0 }); seekR.setAttribute('aria-label', 'Move through the run');
    seekR.oninput = () => { if (!D) return; stop(); seek(+seekR.value * D.seconds); };
    const time = el('span'); const fast = btn('', 'Speed', () => { rate = RATES[(RATES.indexOf(rate) + 1) % RATES.length]; tell(); });
    bar.append(btn('⏮', 'Step before', () => jump(step - (now > D.steps[step].t + rate ? 0 : 1))), play, btn('⏭', 'Next step', () => jump(step + 1)), seekR, time, fast);
    bridge.host.append(bar);
    let D = null; let vp = null; let tracks = []; let shown = []; let now = 0; let rate = 10; let running = false; let last = 0; let step = -1;
    let soft = null; // cables that bend with the run: soft.js
    const bendy = (v) => { const S = window.__VERIMENT_SOFT__; if (soft && soft.vp !== v) { soft.it.remove(); soft = null; } if (!soft && S && D.soft && D.soft.length) soft = { vp: v, it: S.attach(v, D.soft, bridge.host) }; };

    function tell() { fast.textContent = `${rate}×`; if (D) time.textContent = `${clock(now)} / ${clock(D.seconds)}`; }
    function find() {
      const v = bridge.vp(); if (!v || !v._bodyRecords || !v._bodyRecords.length) return false;
      if (v === vp && tracks.length && tracks[0].count === v._bodyRecords.length) return true;
      vp = v; const by = new Map(v._bodyRecords.filter((r) => !r.isPrevGhost).map((r) => [r.name, r])); const of = (x) => ({ count: v._bodyRecords.length, at: 0, keys: x.keys, recs: x.parts.map((p) => by.get(p)).filter(Boolean) });
      tracks = D.tracks.map(of); shown = D.shown.map(of); return true;
    }
    // The camera goes where a step says, until the person turns the model. A tap on a step hands it back.
    let mine = false; let seen = null;
    function look(s) {
      if (!s.look || mine || !vp || !vp.camera) return;
      if (seen !== vp.controls) { seen = vp.controls; seen.addEventListener('start', () => { mine = true; }); }
      const V = vp.camera.position; const to = (a) => V.clone().fromArray(a);
      const k = Math.max(1, 1.15 / (vp.camera.aspect || 1)); const t = to(s.look.at);
      vp._camAnim = { fromPos: V.clone(), toPos: to(s.look.from).sub(t).multiplyScalar(k).add(t), fromTgt: vp.controls.target.clone(), toTgt: t, startMs: performance.now(), durMs: 900 };
    }
    const see = (r, yes) => { if (r.replayVisible !== yes) { r.replayVisible = yes; vp._applyBodyVisualState(r); } };

    function seek(t) {
      if (!D || !find()) return;
      bendy(vp);
      now = Math.max(0, Math.min(D.seconds, t));
      for (const x of tracks) { x.at = at(x.keys, now, x.at); const m = pose(x.keys, now, x.at); for (const r of x.recs) { r.wrapper.position.set(m[0], m[1], m[2]); r.wrapper.quaternion.set(m[3], m[4], m[5], m[6]); } }
      for (const x of shown) { x.at = at(x.keys, now, x.at); const yes = now < x.keys[0][0] ? true : !!x.keys[x.at][1]; for (const r of x.recs) see(r, yes); }
      if (soft) soft.it.seek(now);
      if (vp._selectedMarker) vp._selectedMarker.visible = false;
      if (vp._activeClipPlanes && vp._activeClipPlanes.length) vp._syncSectionCapAndStencils();
      seekR.value = now / D.seconds; tell();
      let i = 0; while (i + 1 < D.steps.length && D.steps[i + 1].t <= now + 1e-6) i++;
      if (i !== step) { step = i; on.step(i); look(D.steps[i]); }
    }
    function jump(i) { if (!D) return; mine = false; step = -1; const s = D.steps[Math.max(0, Math.min(D.steps.length - 1, i))]; seek(s.t); }
    function stop() { running = false; play.textContent = '▶'; play.title = 'Play'; play.setAttribute('aria-label', 'Play'); }
    function start() { if (running || !D) return; if (now >= D.seconds) seek(0); running = true; last = performance.now(); play.textContent = '⏸'; play.title = 'Pause'; play.setAttribute('aria-label', 'Pause'); requestAnimationFrame(tick); }
    function tick(t) { if (!running) return; const d = Math.min(0.1, Math.max(0, (t - last) / 1000)); last = t; seek(now + d * rate); if (now >= D.seconds) stop(); else requestAnimationFrame(tick); }

    return {
      /** Open a run at its start. Again after the model is drawn anew, it goes on from the same moment. */
      open(d, speed) { const same = d === D; if (!same) { stop(); if (soft) { soft.it.remove(); soft = null; } D = d; now = 0; step = -1; mine = false; rate = RATES.includes(speed) ? speed : 10; } tracks = []; bar.hidden = false; seek(now); },
      close() {
        if (!D) return; stop(); bar.hidden = true; if (soft) { soft.it.remove(); soft = null; }
        if (vp && vp === bridge.vp()) { for (const x of tracks) for (const r of x.recs) { r.wrapper.position.set(0, 0, 0); r.wrapper.quaternion.set(0, 0, 0, 1); } for (const x of shown) for (const r of x.recs) see(r, true); }
        D = null; tracks = []; shown = []; step = -1;
      },
      jump, start, stop, seek, parts: () => (D ? D.tracks.flatMap((x) => x.parts) : []), get step() { return step; }, playing: () => running,
    };
  }
  window.__VERIMENT_PLAY__ = { init, at, pose, clock };
})();
