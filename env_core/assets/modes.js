/* The workbench layout: one product tree, one 3D view, one selection, and five modes that change what sits beside them. */
(function () {
  'use strict';
  const MODES = [['design', 'Design'], ['wiring', 'Wiring'], ['checks', 'Checks'], ['build', 'Build'], ['changes', 'Changes']];
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, fn, cls) => { const b = el('button', cls || 'bt', text); b.onclick = fn; return b; };
  const plural = (n, w, many = `${w}s`) => `${n} ${n === 1 ? w : many}`;
  const mm = (v) => `${Math.round(v).toLocaleString()} mm`;
  const file = (p) => String(p || '').split('/').pop();
  const PICKED = 0x1d4f91;
  const COLORS = { fail: 0x7a1f1f, warn: 0x6b4a10, show: 0x14506b };
  const CSS = `
.modes #mdTree,.modes #mdSide{position:absolute;top:0;bottom:0;background:#1b1b1b;z-index:30;display:flex;flex-direction:column;min-height:0}
.modes #mdTree{left:0;width:240px;border-right:1px solid #2f2f2f}.modes #mdSide{right:0;width:360px;border-left:1px solid #2f2f2f}
.modes #pane3d{left:240px;right:360px;width:auto}
.modes.page #mdTree,.modes.page #mdSide{display:none}
.modes.noTree #mdTree{display:none}.modes.noTree #pane3d{left:0}
.modes #ptB,.modes #partsDrawer{display:none}
.modes #peekWrap{width:calc(100% - 20px)}
.modes #cmPanel{position:static;width:auto;border:0;border-radius:0;background:none;flex:1;min-height:0}.modes #cmHead{display:none}.modes #cmNew{max-height:none;overflow:visible}.modes #cmPanel,.modes #cmList{overflow:visible}
#mdFind{margin:8px;width:auto}
#mdParts,#mdBody{overflow-y:auto;flex:1;min-height:0}
#mdBody{overflow-wrap:anywhere;overflow-x:hidden}.modes #cmNew>.b:first-child,.modes.inDesign #cmBtn{display:none}
.mdRow{display:flex;align-items:center;gap:4px;padding:0 6px 0 4px;min-height:26px}
.mdRow:hover{background:#262626}.mdRow.on{background:#2a3441}.mdRow.off .mdName{color:#777;text-decoration:line-through}
.mdRow.kid{padding-left:22px}
.mdFold{width:18px;padding:0;border:0;background:none;color:#9a9a9a;flex-shrink:0}
.mdName{flex:1;min-width:0;border:0;background:none;text-align:left;padding:4px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;color:#d0d0d0}
.mdDot{width:8px;height:8px;border-radius:50%;flex-shrink:0}.mdDot.fail{background:#e06c65}.mdDot.warn{background:#d4a14a}
.mdEye{border:0;background:none;padding:2px 4px;font-size:11px;color:#8a8a8a;visibility:hidden}.mdRow:hover .mdEye,.mdRow.off .mdEye,.mdEye:focus{visibility:visible}
.mdBox{padding:12px;border-bottom:1px solid #2c2c2c}
.mdBox h2{font-size:14px;margin:0 0 6px}.mdBox h3{font-size:12px;margin:12px 0 4px;color:#bdbdbd}
.mdNote{color:#9a9a9a;font-size:12px}
.mdBtns{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.mdFacts{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:12px;margin:6px 0 0}.mdFacts dt{color:#9a9a9a}.mdFacts dd{margin:0}
.mdItem{display:block;width:100%;text-align:left;background:none;border:0;border-bottom:1px solid #2c2c2c;padding:9px 12px}
.mdItem:hover{background:#232323}.mdItem.on{background:#262b33}
.mdHead{display:flex;gap:10px;align-items:baseline}.mdHead b{flex:1;min-width:0}
.mdSt{font-size:12px;white-space:nowrap;color:#9a9a9a}.mdSt.bad{color:#f07a7a}.mdSt.warn{color:#e2b04a}.mdSt.ok{color:#5fd08a}
.mdMore{padding:2px 12px 12px;border-bottom:1px solid #2c2c2c;background:#1f1f1f}
.mdFind{display:block;width:100%;text-align:left;border:1px solid #333;border-radius:4px;background:#181818;padding:7px 8px;margin-top:6px;font-size:12px}
button.mdFind:hover{border-color:#666}.mdFind.on{border-color:#4c8dff}
.mdNav{display:flex;gap:6px;align-items:center}.mdNav select{flex:1;min-width:0}
.mdBar{height:4px;background:#333;border-radius:2px;margin:8px 0 4px;overflow:hidden}.mdBar i{display:block;height:100%;background:#5fd08a}
.mdGuide{padding:4px 14px 90px;font-size:14px;line-height:1.55}
.mdGuide h3,.mdGuide h4{font-size:15px;margin:14px 0 6px}.mdGuide p{margin:8px 0}
.mdGuide img{max-width:100%;height:auto;display:block;margin:10px 0;border-radius:4px;background:#fff;cursor:zoom-in}
.mdGuide ol,.mdGuide ul{margin:6px 0;padding-left:20px}.mdGuide ol.mdSteps{list-style:none;padding:0}
.mdGuide li{margin:4px 0}.mdStep{border:1px solid #303030;border-radius:6px;padding:10px;margin:10px 0!important}.mdStep.done{opacity:.6}.mdStep.on{border-color:#4c8dff}
.mdStepTop{display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:12px}.mdStepTop label{display:flex;gap:8px;align-items:center;flex:1;font-weight:600;min-height:28px;cursor:pointer}.mdStepTop input{width:20px;height:20px;accent-color:#3b82f6}
.mdGuide code{background:#2a2a2a;padding:1px 4px;border-radius:3px;font-size:12px}.mdGuide pre{overflow-x:auto;background:#141414;padding:8px}
.mdGuide table{font-size:12px}.mdGuide .tw0{overflow-x:auto}.mdGuide th,.mdGuide td{padding:5px 8px;overflow-wrap:normal}.mdGuide blockquote{margin:10px 0;padding:6px 12px;background:#242424;border-radius:4px}.mdGuide a{color:#7ab0ff}
.mdLock{font-size:10px;padding:1px 5px;border-radius:3px;background:#3a3222;color:#e2b04a;max-width:70px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex-shrink:0}.mdLock.me{background:#1f3527;color:#5fd08a}
.mdBox input.in{width:100%;margin-top:6px}.mdCount{color:#7ab0ff;font-size:11px;font-weight:700;margin-left:4px}
.modes #mdTb .mb{white-space:nowrap}
#mdTreeB{display:none}
@media(min-width:861px) and (max-width:1180px){.modes #mdTree{width:190px}.modes #mdSide{width:310px}.modes #pane3d{left:190px;right:310px}}
@media(max-width:860px){
#shell.modes #topbar{height:auto;flex-wrap:wrap;padding-bottom:0}#shell.modes #mTb{order:3;width:100%;overflow-x:auto;scrollbar-width:none}#shell.modes #mTb .mb{flex:1;justify-content:center;height:40px}
.modes #pane3d{left:0;right:0;height:42%;bottom:auto}.modes #mdSide{left:0;right:0;width:auto;top:42%;border-left:0;border-top:1px solid #2f2f2f}
.modes.tall #pane3d{height:0;visibility:hidden}.modes.tall #mdSide{top:0}
.modes #mdTree{display:none;width:min(300px,85%);z-index:45}.modes.treeOpen #mdTree{display:flex}
.modes #mdTreeB{display:inline-flex}.modes #peekWrap{display:none}.modes #hoverChip{display:none}
.mdName{padding:9px 0;font-size:13px}.mdEye{visibility:visible;padding:8px}.modes .bt{min-height:32px}
}`;

  function hash(s) {
    let h = 5381;
    for (let i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
    return h.toString(36);
  }

  /** Split a Markdown guide at its headings, down to the third level, so each page is one piece of work. */
  function pages(md) {
    const out = [];
    let cur = null;
    let fence = false;
    let above = '';
    for (const line of String(md || '').replace(/\r/g, '').split('\n')) {
      if (/^\s*```/.test(line)) fence = !fence;
      const m = !fence && line.match(/^(#{1,3})\s+(.*)/);
      if (m) {
        const title = m[2].replace(/[`*]/g, '').trim();
        if (m[1].length < 3) above = title;
        cur = { title, above: m[1].length === 3 ? above : '', lines: [] };
        out.push(cur);
      } else {
        if (!cur) { cur = { title: 'Introduction', above: '', lines: [] }; out.push(cur); }
        cur.lines.push(line);
      }
    }
    return out.map((p) => ({ title: p.title, above: p.above, text: p.lines.join('\n').replace(/\n\s*---+\s*$/, '').trim() })).filter((p) => p.text);
  }

  /**
   * bridge: see the bottom of workbench.html. Used here: pid, vp, api, toast, scene, project(), tab(), page(tab, sub), show3d(),
   * canvases(), openCanvas(i), build(), replay(), step(i), markdown(), select(pick), reload(), swap(bodies), main, shell, nav, mount3d
   */
  function init(bridge) {
    document.head.appendChild(el('style', '', CSS));
    const shell = bridge.shell;
    const tree = el('aside'); tree.id = 'mdTree'; tree.setAttribute('aria-label', 'Product tree');
    const find = el('input', 'in'); find.id = 'mdFind'; find.placeholder = 'Find a part'; find.setAttribute('aria-label', 'Find a part');
    const partsBox = el('div'); partsBox.id = 'mdParts';
    tree.append(find, partsBox);
    const side = el('aside'); side.id = 'mdSide'; side.setAttribute('aria-label', 'Details');
    const body = el('div'); body.id = 'mdBody';
    side.append(body);
    bridge.main.append(tree, side);
    const dock = el('div'); // the comments panel lives here
    let nav = null;

    const S = {
      mode: '', parts: [], sizes: {}, picked: '', open: new Set(), filter: '',
      checks: null, wiring: null, changes: null, progress: {}, openItem: '', guide: 0, page: 0, from: 'design',
      sync: null, notes: {}, sure: '', working: '', failed: null,
    };
    let marks = new Map(); // body name -> color
    let only = null; // when set, every other body is faded
    let spot = false; // pointing at a place that may be inside the part
    let home = null; // the view before we moved the camera
    let turn = 0; // stops a slow answer from overwriting a newer view

    // --- 3D view ---------------------------------------------------------------

    /** Our colors go on after the viewer has set a body's own look, so hiding, hovering and x-ray keep working. */
    function hook() {
      const vp = bridge.vp();
      if (!vp || vp._mdHooked || !vp._applyBodyVisualState) return vp;
      const plain = vp._applyBodyVisualState;
      vp._applyBodyVisualState = function (rec) {
        plain.call(this, rec);
        if (!rec || rec.isPrevGhost) return;
        const faded = !!only && !only.has(rec.name);
        if (faded !== !!rec._mdFaded) {
          rec._mdFaded = faded;
          for (const m of [rec.cadMesh, rec.resultMesh]) if (m) { if (faded) m.raycast = () => {}; else delete m.raycast; } // clicks go through faded parts
        }
        if (rec.userHidden) return;
        const c = marks.has(rec.name) ? marks.get(rec.name) : rec.name === S.picked ? PICKED : null;
        if (c != null && !rec.isHovered && rec.cadMat.emissive) rec.cadMat.emissive.setHex(c);
        if (faded) {
          Object.assign(rec.cadMat, { opacity: 0.06, transparent: true, depthWrite: false });
          if (rec.edgeLines) rec.edgeLines.visible = false;
          if (rec.resultMesh) rec.resultMesh.visible = false;
        } else if (spot && only) Object.assign(rec.cadMat, { opacity: 0.4, transparent: true, depthWrite: false });
      };
      vp._mdHooked = true;
      return vp;
    }

    function repaint() {
      const vp = hook();
      if (vp) for (const r of vp._bodyRecords || []) if (!r.isPrevGhost) vp._applyBodyVisualState(r);
    }

    /** Color some bodies and fade the rest. `show(null)` puts the whole model back. */
    function show(bodies, color, look) {
      const known = new Set(((bridge.vp() || {})._bodyRecords || []).map((r) => r.name));
      const list = (bodies || []).filter((b) => known.has(b));
      marks = new Map(list.map((b) => [b, COLORS[color] || COLORS.show]));
      const was = only;
      only = list.length ? new Set(list) : null;
      spot = false;
      const vp = bridge.vp();
      if (only && !was) home = null;
      if (!only && home && vp) { vp._camAnim = { fromPos: vp.camera.position.clone(), toPos: home[0], fromTgt: vp.controls.target.clone(), toTgt: home[1], startMs: performance.now(), durMs: 420 }; home = null; }
      if (vp && vp._selectedMarker) { vp._selectedMarker.visible = false; Object.assign(vp._selectedMarker.material, { depthTest: true, transparent: false }); }
      repaint();
      if (list.length && look !== false) frame(list);
      return list.length;
    }

    function fly(target, dist) {
      const vp = bridge.vp();
      if (!vp || !vp.camera) return;
      if (only && !home) home = [vp.camera.position.clone(), vp.controls.target.clone()];
      const at = vp.controls.target.clone().fromArray(target);
      const dir = vp.camera.position.clone().sub(vp.controls.target);
      if (dir.lengthSq() < 1e-6) dir.set(1, -1, 0.7);
      vp._camAnim = {
        fromPos: vp.camera.position.clone(), toPos: at.clone().addScaledVector(dir.normalize(), dist),
        fromTgt: vp.controls.target.clone(), toTgt: at, startMs: performance.now(), durMs: 420,
      };
    }

    /** Zoom to some bodies. */
    function frame(bodies) {
      const vp = bridge.vp();
      const lo = [Infinity, Infinity, Infinity];
      const hi = [-Infinity, -Infinity, -Infinity];
      for (const b of bodies) {
        const m = S.sizes[b];
        const r = ((vp || {})._bodyRecords || []).find((x) => x.name === b);
        if (!m || !r) continue;
        const o = r.wrapper.position.toArray();
        for (let i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], m.center_mm[i] - m.size_mm[i] / 2 + o[i]); hi[i] = Math.max(hi[i], m.center_mm[i] + m.size_mm[i] / 2 + o[i]); }
      }
      if (!Number.isFinite(lo[0])) return;
      fly(lo.map((v, i) => (v + hi[i]) / 2), Math.max(60, Math.hypot(...hi.map((v, i) => v - lo[i])) * 1.6));
    }

    function point(xyz) {
      const vp = bridge.vp();
      if (!vp || !xyz) return;
      const m = vp._selectedMarker;
      if (m) { m.scale.setScalar(3); m.position.fromArray(xyz); m.visible = true; Object.assign(m.material, { depthTest: false, transparent: true }); m.renderOrder = 999; }
      spot = true;
      repaint();
      fly(xyz, 170);
    }

    // --- Tree ------------------------------------------------------------------

    const partOf = (b) => S.parts.find((p) => p.bodies.includes(b));

    /** Worst finding on each body, for the dots in the tree. */
    function worst() {
      const w = new Map();
      for (const c of (S.checks || {}).checks || []) for (const f of c.findings) for (const b of f.bodies) {
        const bad = /FAIL|CRIT|ERROR/i.test(f.severity);
        if (bad || !w.has(b)) w.set(b, bad ? 'fail' : 'warn');
      }
      return w;
    }

    function drawTree() {
      const vp = bridge.vp();
      const hidden = new Set((vp && vp._userHiddenSet) || []);
      const drawn = new Set(((vp && vp._bodyRecords) || []).filter((r) => !r.isPrevGhost).map((r) => r.name));
      let parts = S.parts.filter((p) => p.bodies.some((b) => drawn.has(b)));
      if (!parts.length) parts = [...drawn].map((b) => ({ name: b, bodies: [b], part_file: '' })); // a scene that isn't the CAD assembly
      const q = S.filter.toLowerCase();
      const w = worst();
      const rows = [];
      const row = (label, bodies, kid, fold) => {
        const off = bodies.every((b) => hidden.has(b));
        const r = el('div', `mdRow${kid ? ' kid' : ''}${off ? ' off' : ''}${S.picked && (kid || bodies.length === 1 ? bodies[0] === S.picked : bodies.includes(S.picked)) ? ' on' : ''}`);
        if (!kid) {
          const f = el('button', 'mdFold', fold == null ? '' : fold ? '▾' : '▸');
          if (fold == null) f.tabIndex = -1; else { f.setAttribute('aria-label', `${fold ? 'Close' : 'Open'} ${label}`); f.onclick = () => { S.open[fold ? 'delete' : 'add'](label); drawTree(); }; }
          r.append(f);
        }
        const n = el('button', 'mdName', label + (!kid && bodies.length > 1 ? ` (${bodies.length})` : ''));
        n.title = label;
        n.onclick = () => { pick({ body: bodies[0] }, true); };
        n.ondblclick = () => frame(bodies);
        const eye = el('button', 'mdEye', off ? 'Show' : 'Hide');
        eye.setAttribute('aria-label', `${off ? 'Show' : 'Hide'} ${label}`);
        eye.onclick = () => { for (const b of bodies) bridge.vp().setBodyVisible(b, off); };
        const s = bodies.some((b) => w.get(b) === 'fail') ? 'fail' : bodies.some((b) => w.has(b)) ? 'warn' : '';
        r.append(n, eye);
        const held = !kid && lockOn((partOf(bodies[0]) || {}).part_file);
        if (held) { const k = el('span', `mdLock${held.mine ? ' me' : ''}`, held.mine ? 'You' : held.who); k.title = `Checked out by ${held.mine ? 'you' : `${held.who} on ${held.computer}`}`; r.append(k); }
        if (s) { const d = el('span', `mdDot ${s}`); d.title = s === 'fail' ? 'Has a failed check' : 'Has a warning'; r.append(d); }
        rows.push(r);
      };
      for (const p of parts) {
        const kids = p.bodies.filter((b) => drawn.has(b));
        const own = !q || p.name.toLowerCase().includes(q);
        const hit = own ? kids : kids.filter((b) => b.toLowerCase().includes(q));
        if (!hit.length) continue;
        const opened = S.open.has(p.name) || (!own && !!q);
        row(p.name, kids, false, kids.length > 1 ? opened : null);
        if (kids.length > 1 && opened) for (const b of hit) row(b, [b], true);
      }
      if (hidden.size) { const r = el('div', 'mdRow'); r.append(btn(`Show ${hidden.size} hidden`, () => bridge.vp().showAllBodies())); partsBox.replaceChildren(r, ...rows); } else partsBox.replaceChildren(...rows);
      if (!rows.length) partsBox.append(el('div', 'mdNote mdBox', S.parts.length || drawn.size ? 'No part has that name.' : 'No parts to show.'));
      const on = [...partsBox.querySelectorAll('.on')].pop();
      if (on && S.scroll) on.scrollIntoView({ block: 'nearest' });
      S.scroll = false;
    }

    /** One selection for the tree, the 3D view and the panel. */
    function pick(p, fromTree) {
      S.picked = (p && p.body) || '';
      S.at = p && p.xyz_mm;
      const owner = partOf(S.picked);
      if (owner && owner.bodies.length > 1 && !fromTree) S.open.add(owner.name);
      if (fromTree) { shell.classList.remove('treeOpen'); const vp = bridge.vp(); if (vp && vp._selectedMarker) vp._selectedMarker.visible = false; bridge.select(p); }
      S.scroll = !fromTree;
      if (S.mode === 'wiring' && S.wiring && !fromTree) {
        const h = S.wiring.harnesses.find((x) => x.routes.some((r) => r.bodies.includes(S.picked)));
        if (h && S.openItem !== h.id) { S.openItem = h.id; drawWiring(); }
      }
      repaint(); drawTree();
      if (S.mode === 'design') card();
    }

    // --- Design ----------------------------------------------------------------

    const cardBox = el('div', 'mdBox');
    const drawings = el('div');
    const motion = window.__VERIMENT_MOTION__ ? window.__VERIMENT_MOTION__.init(bridge, {
      show: (b, c) => { show(b, c, false); }, point, wait: (j) => waitJob(j), model: () => (bridge.scene() || {}).scene_id || '',
    }) : null;

    function facts(pairs) {
      const d = el('dl', 'mdFacts');
      for (const [k, v] of pairs) if (v) d.append(el('dt', '', k), el('dd', '', v));
      return d;
    }

    function card() {
      about();
      const f = (partOf(S.picked) || {}).part_file;
      if (f && S.sync && S.sync.shared) cardBox.append(checkOut(f));
    }

    function about() {
      const b = S.picked;
      if (!b) {
        cardBox.replaceChildren(el('h2', '', bridge.project()), el('div', 'mdNote', 'Click a part in the 3D view or the tree. You can comment on it, or change its dimensions.'));
        return;
      }
      const p = partOf(b);
      const m = S.sizes[b];
      const own = [];
      for (const c of (S.checks || {}).checks || []) { const n = c.findings.filter((f) => f.bodies.includes(b)).length; if (n) own.push([c, n]); }
      cardBox.replaceChildren(el('h2', '', b), facts([
        ['Part', p && p.name !== b ? p.name : ''], ['File', p ? file(p.part_file) : ''],
        ['Size', m ? `${m.size_mm.map((v) => +v.toFixed(1)).join(' × ')} mm` : ''], ['Volume', m ? `${(m.volume_mm3 / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 })} cm³` : ''],
        ['Point', S.at ? S.at.join(', ') : ''],
      ]));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Zoom to it', () => frame([b])), btn(only ? 'Show everything' : 'Show only this', () => { if (only) show(null); else show([b], 'show'); card(); }));
      cardBox.append(acts);
      if (own.length) cardBox.append(el('h3', '', 'Checks'), ...own.map(([c, n]) => {
        const f = btn(`${c.title}: ${plural(n, 'finding')}`, () => { S.openItem = c.check_id; go('checks'); }, 'mdFind');
        return f;
      }));
    }

    function drawDrawings() {
      const list = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind !== 'wiring' && c.kind !== 'build');
      drawings.replaceChildren();
      if (!list.length) return;
      const box = el('div', 'mdBox');
      box.append(el('h2', '', 'Drawings and reports'), ...list.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), 'mdFind')));
      drawings.append(box);
    }

    // --- Wiring ----------------------------------------------------------------

    function lengthText(h) {
      const r = h.routes.filter((x) => x.routed_mm);
      if (!h.cut_mm) return ['No cut length', 'warn'];
      if (!r.length) return [mm(h.cut_mm), ''];
      const spare = h.cut_mm - Math.max(...r.map((x) => x.routed_mm));
      if (h.state === 'short') return [`Short by ${mm(-spare)}`, 'bad'];
      if (h.state === 'close') return ['Too close to call', 'warn'];
      return [`${mm(spare)} spare`, h.state === 'ok' ? 'ok' : ''];
    }

    function drawWiring() {
      const w = S.wiring;
      body.replaceChildren();
      if (!w) return void body.append(el('div', 'mdBox mdNote', 'Reading the harness list…'));
      const top = el('div', 'mdBox');
      top.append(el('h2', '', 'Harnesses'));
      if (w.harnesses.length) {
        const checked = w.harnesses.filter((h) => h.routes.some((r) => r.routed_mm)).length;
        const short = w.harnesses.filter((h) => h.state === 'short').length;
        top.append(el('div', 'mdNote', `${checked} of ${w.harnesses.length} have their length checked against the CAD route.${short ? ` ${short} too short.` : ''}`));
        if (checked < w.harnesses.length) {
          const ask = btn('Ask the AI to link the rest', async () => {
            const ids = w.harnesses.filter((h) => !h.routes.some((r) => r.given)).map((h) => h.id).join(', ');
            await bridge.api('/comments', { text: `Link these harnesses to their wires in CAD: ${ids}. Add harness.routes to system.yaml (the format is at the top of env_core/harnesses.py). Wire bodies in the CAD: ${w.wires.map((x) => x.body).join(', ')}. Leave out any harness that isn't routed in this assembly, and tell me which.`, anchor: {}, picture: '' });
            bridge.toast('Sent as a comment');
          });
          const b = el('div', 'mdBtns'); b.append(ask); top.append(b);
        }
      } else {
        top.append(el('div', 'mdNote', w.missing_table ? `The harness list ${w.missing_table} is missing.` : 'This project has no harness list. Add a CSV with a harness ID column and a length column in mm.'));
      }
      body.append(top);
      for (const h of w.harnesses) {
        const [t, tone] = lengthText(h);
        const it = el('button', `mdItem${S.openItem === h.id ? ' on' : ''}`);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', h.id), el('span', `mdSt ${tone}`, t));
        it.append(hd);
        it.onclick = () => { S.openItem = S.openItem === h.id ? '' : h.id; drawWiring(); show(S.openItem ? h.routes.flatMap((r) => r.bodies) : null, h.state === 'short' ? 'fail' : 'show'); };
        body.append(it);
        if (S.openItem === h.id) {
          const more = el('div', 'mdMore');
          more.append(facts([['Cut length', h.cut_mm ? mm(h.cut_mm) : ''], ['Quantity', h.qty], ['From', h.source]]));
          for (const c of h.conflicts) more.append(el('div', 'dmBad', `${c.source} says ${c.cut_mm ? mm(c.cut_mm) : 'no length'}. Pick one and correct the other.`));
          for (const r of h.routes) {
            const f = btn('', () => { show(r.bodies, r.state === 'short' ? 'fail' : 'show'); }, 'mdFind');
            f.append(el('b', '', `${r.name ? `${r.name}: ` : ''}${r.routed_mm ? `about ${mm(r.routed_mm)} in CAD` : 'Length not checked'}`), el('div', 'mdNote', r.bodies.join(' + ')));
            if (r.missing.length) f.append(el('div', 'dmBad', `Not in the CAD: ${r.missing.join(', ')}`));
            if (!r.given) f.append(el('div', 'mdNote', 'Matched by name only.'));
            more.append(f);
          }
          if (!h.routes.length) more.append(el('div', 'mdNote', 'Not linked to any wire in this assembly.'));
          more.append(facts(h.details.map((d) => [d.label, d.value])));
          body.append(more);
        }
      }
      const loose = w.wires.filter((x) => !x.used);
      if (loose.length) {
        const box = el('div', 'mdBox');
        box.append(el('h2', '', 'Wires in CAD with no harness'), ...loose.map((x) => {
          const f = btn('', () => show([x.body], 'show'), 'mdFind');
          f.append(el('span', '', x.body), el('span', 'mdNote', x.length_mm ? `  about ${mm(x.length_mm)}` : ''));
          return f;
        }));
        body.append(box);
      }
      const sheets = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind === 'wiring');
      if (sheets.length) {
        const box = el('div', 'mdBox');
        box.append(el('h2', '', 'Wiring drawings'), ...sheets.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), 'mdFind')));
        body.append(box);
      }
    }

    // --- Checks ----------------------------------------------------------------

    const TONE = { FAIL: 'bad', ERROR: 'bad', WARN: 'warn', MARGINAL: 'warn', PASS: 'ok' };
    const WORD = { FAIL: 'Failed', ERROR: 'Did not run', WARN: 'Warning', MARGINAL: 'Marginal', PASS: 'Passed' };

    function drawChecks() {
      const c = S.checks;
      body.replaceChildren();
      if (!c) return void body.append(el('div', 'mdBox mdNote', 'Reading results…'));
      const n = (t) => c.checks.filter((x) => TONE[x.status] === t).length;
      const old = c.checks.filter((x) => x.outdated).length;
      const top = el('div', 'mdBox');
      top.append(el('h2', '', 'Checks'), el('div', '', `${n('bad')} failed, ${plural(n('warn'), 'warning')}, ${n('ok')} passed, ${c.never.length} never run`));
      if (old) top.append(el('div', 'dmWarn', `${plural(old, 'result')} may be from older CAD.`));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Full report', () => bridge.page('specs', 'overview')), btn('Requirements', () => bridge.page('specs', 'reqs')), btn('Critic', () => bridge.page('specs', 'critic')));
      top.append(acts);
      body.append(top);
      const order = { bad: 0, warn: 1, undefined: 2, ok: 3 };
      for (const k of [...c.checks].sort((a, b) => order[TONE[a.status]] - order[TONE[b.status]])) {
        const it = el('button', `mdItem${S.openItem === k.check_id ? ' on' : ''}`);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', k.title), el('span', `mdSt ${TONE[k.status] || ''}`, WORD[k.status] || k.status));
        it.append(hd);
        if (k.outdated) it.append(el('div', 'mdNote', k.outdated.sure ? 'The CAD has changed since. Run it again.' : 'CAD files are newer than this result.'));
        it.onclick = () => { S.openItem = S.openItem === k.check_id ? '' : k.check_id; drawChecks(); showCheck(); };
        body.append(it);
        if (S.openItem === k.check_id) body.append(checkDetail(k));
      }
      if (c.never.length) {
        const box = el('div', 'mdBox');
        box.append(el('h2', '', 'Never run'), el('div', 'mdNote', 'Nobody has checked these, so they count neither for nor against the design.'), ...c.never.map((k) => {
          const f = el('div', 'mdFind'); f.append(el('b', '', k.title), el('div', 'mdNote', k.why)); return f;
        }));
        body.append(box);
      }
    }

    function showCheck() {
      const k = ((S.checks || {}).checks || []).find((x) => x.check_id === S.openItem);
      const bad = new Set();
      const all = [];
      for (const f of k ? k.findings : []) for (const b of f.bodies) { all.push(b); if (/FAIL|CRIT|ERROR/i.test(f.severity)) bad.add(b); }
      show(all, 'warn');
      for (const b of bad) if (marks.has(b)) marks.set(b, COLORS.fail);
      repaint();
    }

    function checkDetail(k) {
      const more = el('div', 'mdMore');
      more.append(el('div', '', k.summary));
      if (k.metrics.length) {
        const d = el('dl', 'mdFacts');
        for (const m of k.metrics) d.append(el('dt', '', m.name), el('dd', m.status === 'FAIL' ? 'mdSt bad' : m.status === 'WARN' ? 'mdSt warn' : '', `${m.value} ${m.unit || ''}${m.limit != null && m.limit !== '' ? ` (limit ${m.limit})` : ''}`));
        more.append(d);
      }
      for (const f of k.findings) {
        const n = el(f.bodies.length ? 'button' : 'div', 'mdFind');
        n.append(el('b', '', f.entity), el('div', '', f.message));
        if (f.fix) n.append(el('div', 'mdNote', `Fix: ${f.fix}`));
        if (f.bodies.length) n.onclick = () => {
          for (const o of more.querySelectorAll('.mdFind.on')) o.classList.remove('on');
          n.classList.add('on');
          show(f.bodies, /FAIL|CRIT|ERROR/i.test(f.severity) ? 'fail' : 'warn', !f.xyz_mm);
          if (f.xyz_mm) point(f.xyz_mm);
        };
        more.append(n);
      }
      if (k.when) more.append(el('div', 'mdNote', `Checked ${new Date(k.when).toLocaleString()}${k.ran_on ? ` on ${k.ran_on}` : ''}`));
      return more;
    }

    // --- Build -----------------------------------------------------------------

    let names = null; // text a guide may use -> bodies

    function nameIndex() {
      names = new Map();
      for (const p of S.parts) {
        for (const b of p.bodies) names.set(b, [b]);
        names.set(p.name, p.bodies);
        if (p.part_file) { const k = file(p.part_file).replace(/\.sc$/i, ''); names.set(k, [...(names.get(k) || []), ...p.bodies]); }
      }
      for (const h of (S.wiring || {}).harnesses || []) { const b = h.routes.flatMap((r) => r.bodies); if (b.length) names.set(h.id, b); }
    }

    function mentioned(text) {
      const out = new Set();
      for (const [k, bs] of names) {
        if (whole(text, k)) bs.forEach((b) => out.add(b));
      }
      return [...out];
    }

    const whole = (text, k) => { for (let i = text.indexOf(k); i >= 0; i = text.indexOf(k, i + 1)) if (!/[\w-]/.test(text[i - 1] || '') && !/[\w-]/.test(text[i + k.length] || '')) return true; return false; };

    /** What you need in hand for each harness a step uses: its length, both ends, and whether it reaches. */
    function harnessCards(text) {
      return ((S.wiring || {}).harnesses || []).filter((h) => whole(text, h.id)).map((h) => {
        const bodies = h.routes.flatMap((r) => r.bodies);
        const n = el(bodies.length ? 'button' : 'div', 'mdFind');
        const [t, tone] = lengthText(h);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', h.id), el('span', `mdSt ${tone}`, h.cut_mm && t !== mm(h.cut_mm) ? `${mm(h.cut_mm)}, ${t}` : t));
        n.append(hd);
        for (const d of h.details) if (/(^|\W)(end|connector|from|to)(\W|$)/i.test(d.label)) n.append(el('div', '', `${d.label}: ${d.value}`));
        if (bodies.length) { n.title = 'Show the route'; n.onclick = () => { shell.classList.remove('tall'); show(bodies, h.state === 'short' ? 'fail' : 'show'); }; }
        return n;
      });
    }

    async function drawBuild() {
      const mine = ++turn;
      const guides = bridge.markdown();
      const steps = bridge.replay();
      body.replaceChildren();
      const top = el('div', 'mdBox');
      body.append(top);
      const full = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind === 'build');
      const extra = el('div', 'mdBtns');
      extra.append(...full.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i))));
      const tall = btn('', () => { shell.classList.toggle('tall'); label(); }, 'bt mdTallB');
      const label = () => { tall.textContent = shell.classList.contains('tall') ? 'Show 3D' : 'Hide 3D'; };
      label();
      if (matchMedia('(max-width:860px)').matches) extra.append(tall);
      if (!guides.length) {
        top.append(el('h2', '', 'Build'), extra);
        if (!steps.length) return void top.append(el('div', 'mdNote', 'No build guide yet. Ask the AI to write one as a Markdown file in docs, with "build_guide" in its name.'));
        for (const [i, s] of steps.entries()) {
          const it = el('button', 'mdItem');
          it.append(el('b', '', `${i + 1}. ${s.title}`), el('div', 'mdNote', [s.instruction, s.tool && `Tool: ${s.tool}`].filter(Boolean).join(' ')));
          it.onclick = () => bridge.step(s.step_index != null ? s.step_index : i);
          body.append(it);
        }
        return;
      }
      const MD = await bridge.markdownLib();
      if (mine !== turn || !MD) return;
      nameIndex();
      const g = guides[S.guide] || guides[0];
      const list = pages(g.content);
      S.page = Math.max(0, Math.min(S.page, list.length - 1));
      const p = list[S.page];
      const done = S.progress[g.rel_path] || {};

      if (guides.length > 1) {
        const pickG = el('select', 'in'); pickG.setAttribute('aria-label', 'Guide');
        guides.forEach((x, i) => pickG.append(new Option(x.label, i, false, i === S.guide)));
        pickG.onchange = () => { S.guide = +pickG.value; S.page = 0; show(null); drawBuild(); };
        pickG.style.marginBottom = '6px';
        top.append(pickG);
      }
      const nav = el('div', 'mdNav');
      const to = (i) => { S.page = i; show(null); drawBuild().then(() => { body.scrollTop = 0; }); };
      const back = btn('‹', () => to(S.page - 1)); back.disabled = !S.page; back.setAttribute('aria-label', 'Previous page');
      const next = btn('›', () => to(S.page + 1)); next.disabled = S.page >= list.length - 1; next.setAttribute('aria-label', 'Next page');
      const sel = el('select', 'in'); sel.setAttribute('aria-label', 'Section');
      list.forEach((x, i) => sel.append(new Option(x.title, i, false, i === S.page)));
      sel.onchange = () => to(+sel.value);
      nav.append(back, sel, next);
      top.append(nav);

      const page = el('div', 'mdGuide');
      page.innerHTML = MD.render(p.text, (s) => bridge.guideImage(g, s)); // the renderer escapes the guide's own text
      for (const im of page.querySelectorAll('img')) im.onclick = () => window.open(im.src, '_blank', 'noopener');
      const seen = {};
      const items = [...page.children].filter((n) => n.tagName === 'OL').flatMap((ol) => { ol.classList.add('mdSteps'); return [...ol.children].map((li, i) => [li, (ol.start || 1) + i]); });
      const bar = el('div', 'mdBar'); const fill = el('i'); bar.append(fill);
      const count = el('div', 'mdNote');
      const ids = [];
      const tally = () => { const k = ids.filter((x) => (S.progress[g.rel_path] || {})[x]).length; count.textContent = `${k} of ${plural(ids.length, 'step')} done in this section`; fill.style.width = `${ids.length ? (100 * k) / ids.length : 0}%`; };
      for (const [li, num] of items) {
        const text = li.textContent;
        let id = `s${hash(`${p.title}|${text}`)}`; // edited steps need doing again, moved ones don't
        seen[id] = (seen[id] || 0) + 1;
        if (seen[id] > 1) id += `-${seen[id]}`;
        ids.push(id);
        const bodies = mentioned(text);
        li.classList.add('mdStep');
        li.classList.toggle('done', !!done[id]);
        const head = el('div', 'mdStepTop');
        const lab = el('label');
        const box = el('input'); box.type = 'checkbox'; box.checked = !!done[id];
        lab.append(box, `Step ${num}`);
        box.onchange = async () => {
          ticks++;
          try { S.progress = (await bridge.api('/progress', { guide: g.rel_path, step: id, done: box.checked })).progress; } catch (_) { box.checked = !box.checked; bridge.toast('That was not saved. Is the workbench still running?'); }
          li.classList.toggle('done', box.checked); tally();
        };
        head.append(lab);
        if (bodies.length) head.append(btn(`Show ${plural(bodies.length, 'part')}`, () => {
          const was = li.classList.contains('on');
          for (const o of page.querySelectorAll('.mdStep.on')) o.classList.remove('on');
          if (was) return void show(null);
          li.classList.add('on'); shell.classList.remove('tall'); label();
          show(bodies, 'show');
        }));
        li.prepend(head);
        const cards = harnessCards(text);
        if (cards.length) li.append(el('h4', '', cards.length === 1 ? 'Harness for this step' : 'Harnesses for this step'), ...cards);
      }
      if (ids.length) { top.append(bar, count); tally(); }
      top.append(extra);
      const hs = (S.wiring || {}).harnesses || [];
      const loose = hs.filter((h) => !whole(g.content, h.id));
      if (loose.length) {
        const d = el('details', 'mdNote');
        d.append(el('summary', '', loose.length === hs.length ? 'No step names a harness by its ID' : `${plural(loose.length, 'harness', 'harnesses')} not named in this guide`),
          el('div', '', `${loose.map((h) => h.id).join(', ')}. A step that names a harness by its ID shows its length, both ends and its route.`));
        top.append(d);
      }
      if (p.above) page.prepend(el('div', 'mdNote', p.above));
      if (S.page < list.length - 1) { const n = el('div', 'mdBtns'); n.append(btn(`Next: ${list[S.page + 1].title}`, () => to(S.page + 1), 'bt pri')); page.append(n); }
      body.append(page);
    }

    // --- Sharing between computers ---------------------------------------------

    const lockOn = (path) => (path && S.sync && S.sync.shared && S.sync.locks.find((k) => k.path.toLowerCase() === path.toLowerCase())) || null;
    const redraw = () => { drawTree(); if (S.mode === 'changes') drawChanges(); else if (S.mode === 'design') card(); };

    function count() {
      const n = S.sync && S.sync.shared ? S.sync.update.files.length : 0;
      const b = nav.querySelector('[data-mode="changes"]');
      let c = b && b.querySelector('.mdCount');
      if (!b) return;
      if (!c) { c = el('span', 'mdCount'); b.append(c); }
      c.textContent = n || '';
      b.title = n ? `An update with ${plural(n, 'file')} is ready` : '';
    }

    /** Ask the server who has what. It asks the shared copy by itself about once a minute. */
    async function sync() {
      const pid = bridge.pid();
      if (!pid) return;
      let s;
      try { s = await bridge.api('/sync'); } catch (_) { return; }
      if (pid !== bridge.pid()) return;
      const plain = (x) => JSON.stringify(x && { ...x, checked: 0 });
      const same = plain(s) === plain(S.sync);
      const had = S.sync && S.sync.shared ? S.sync.update.files.length : 0;
      S.sync = s;
      count();
      if (s.shared && !had && s.update.files.length) bridge.toast('An update is ready. See Changes.');
      if (!same && !side.contains(document.activeElement)) redraw();
    }

    /** One action at a time. `key` says which row shows the progress. */
    async function share(what, paths, key, text) {
      if (S.working) return;
      const pid = bridge.pid();
      Object.assign(S, { working: key, workText: text, failed: null, sure: '' });
      redraw();
      try {
        const r = await waitJob((await bridge.api('/sync', { what, paths, note: S.notes[key] || '' })).job);
        delete S.notes[key];
        S.failed = r && r.warnings.length ? { key: 'all', text: r.warnings.join('. ') } : null;
        bridge.toast({ check_out: 'Checked out', take_over: 'Checked out', release: 'No longer checked out', check_in: 'Checked in', update: 'Updated', refresh_links: 'Assembly refreshed' }[what]);
      } catch (e) { if (pid === bridge.pid()) S.failed = { key, text: e.message }; }
      const fresh = S.mode === 'changes' && pid === bridge.pid() ? await bridge.api('/changes').catch(() => null) : null; // or the old list would flash up again
      S.working = '';
      if (pid !== bridge.pid()) return;
      if (fresh) S.changes = fresh;
      await sync();
      redraw();
      if (S.mode === 'changes') load(true);
      if (!S.failed || S.failed.key === 'all') if (/update|check_in|refresh_links/.test(what)) bridge.reload().then(() => load(true)); // drawing the model can take a minute, so nothing waits for it
    }

    function say(box, key) {
      if (S.working === key) box.append(el('div', 'mdNote', S.workText));
      else if (S.failed && S.failed.key === key) box.append(el('div', 'dmBad', S.failed.text));
      if (S.working) box.querySelectorAll('button,input').forEach((n) => { n.disabled = true; });
      return box;
    }

    /** Who has this file, and what you can do about it. */
    function checkOut(path) {
      const k = lockOn(path);
      const box = el('div');
      const row = el('div', 'mdBtns');
      if (!k) {
        box.append(el('div', 'mdNote', S.sync.loose.includes(path) ? 'Changed on this computer, but not checked out.' : 'Nobody has this part checked out.'));
        row.append(btn('Check out', () => share('check_out', [path], path, 'Checking out…')));
      } else if (k.mine) {
        box.append(el('div', 'mdNote', `You have it checked out${k.changed ? '' : '. Nothing has changed yet'}.`));
        if (k.changed) {
          const n = el('input', 'in'); n.placeholder = 'What changed (optional)'; n.value = S.notes[path] || ''; n.oninput = () => { S.notes[path] = n.value; };
          n.setAttribute('aria-label', 'What changed');
          if (k.together.length) box.append(el('div', 'mdNote', `Goes together with ${k.together.map(file).join(', ')}, because they share an assembly.`));
          box.append(n);
          row.append(btn('Check in', () => share('check_in', [path], path, 'Sending to the shared copy…'), 'bt pri'));
        }
        row.append(btn('Undo check-out', () => share('release', [path], path, 'Giving it up…')));
        if (k.changed) box.append(el('div', 'mdNote', `Check in commits and pushes to ${S.sync.branch}. Undo check-out keeps your change on this computer only.`));
      } else {
        box.append(el('div', 'mdNote', `${k.who} has it checked out on ${k.computer} since ${new Date(k.since).toLocaleString()}${k.note ? `: ${k.note}` : ''}.`));
        if (S.sure === path) {
          box.append(el('div', 'dmWarn', `${k.who} won't be able to send their changes to this file. Ask them first.`));
          row.append(btn('Take it over', () => share('take_over', [path], path, 'Taking it over…')), btn('Cancel', () => { S.sure = ''; redraw(); }));
        } else row.append(btn('Take over…', () => { S.sure = path; redraw(); }));
      }
      box.append(row);
      return say(box, path);
    }

    function sharing(line) {
      const s = S.sync;
      if (!s) return [];
      if (!s.shared) { const b = el('div', 'mdBox'); b.append(el('h2', '', 'Not shared'), el('div', 'mdNote', s.why)); return [b]; }
      const out = [];
      const u = s.update;
      if (u.files.length || u.why) {
        const b = el('div', 'mdBox');
        const who = [...new Set(u.commits.map((c) => c.who))];
        b.append(el('h2', '', u.files.length ? `Update from ${who.slice(0, 3).join(', ') || 'the shared copy'}` : 'Update'));
        for (const c of u.commits.slice(0, 5)) b.append(el('div', '', c.title));
        b.append(...u.files.slice(0, 12).map((f) => line(f, u.blocked.includes(f) ? 'Changed here too' : '')));
        if (u.files.length > 12) b.append(el('div', 'mdNote', `and ${u.files.length - 12} more`));
        if (u.why) b.append(el('div', 'dmBad', u.why));
        else if (u.blocked.length) b.append(el('div', 'dmWarn', `${u.blocked.map(file).join(', ')} changed both here and there. CAD files can’t be merged, so decide which version to keep. The connected AI can help.`));
        else { const g = el('div', 'mdBtns'); g.append(btn('Get update', () => share('update', [], 'update', 'Getting the files…'), 'bt pri')); b.append(g); }
        out.push(say(b, 'update'));
      }
      const b = el('div', 'mdBox');
      b.append(el('h2', '', 'Checked out'));
      const all = [...s.locks].sort((x, y) => y.mine - x.mine);
      for (const path of [...all.map((k) => k.path), ...s.loose]) { const n = el('div', 'mdFind'); n.append(el('b', '', file(path)), checkOut(path)); b.append(n); }
      if (!all.length && !s.loose.length) b.append(el('div', 'mdNote', 'Nobody has anything checked out. Click a part in Design to check it out.'));
      b.append(el('div', s.error ? 'dmWarn' : 'mdNote', s.error || (s.checked ? `Checked ${new Date(s.checked * 1000).toLocaleTimeString()}` : 'Asking the shared copy…')));
      out.push(say(b, 'all'));
      return out;
    }

    function oldLinks(list) {
      return (list || []).filter((a) => a.parts.length || a.state === 'error').map((a) => {
        const b = el('div', 'mdBox');
        b.append(el('h2', '', a.state === 'error' ? `Could not check ${file(a.path)}` : `${file(a.path)} holds older parts`));
        if (a.state === 'error') { b.append(el('div', 'mdNote', a.error)); return b; }
        b.append(el('div', 'mdNote', `${plural(a.parts.length, 'part file')} changed after the assembly last took ${a.parts.length === 1 ? 'it' : 'them'} in, so the 3D view shows the older shape:`));
        b.append(...a.parts.map((p) => { const bs = S.parts.filter((x) => x.part_file === p).flatMap((x) => x.bodies); const n = el(bs.length ? 'button' : 'div', 'mdFind', file(p)); if (bs.length) n.onclick = () => show(bs, 'show'); return n; }));
        const g = el('div', 'mdBtns');
        g.append(btn('Refresh the assembly', () => share('refresh_links', [a.path], a.path, 'Putting the current parts in. This can take a minute…')));
        b.append(g, el('div', 'mdNote', 'A backup of the assembly is kept. Close it in SolidCraft first.'));
        return say(b, a.path);
      });
    }

    // --- Changes ---------------------------------------------------------------

    async function waitJob(job) {
      const pid = bridge.pid();
      for (;;) {
        await new Promise((ok) => setTimeout(ok, 500));
        if (bridge.pid() !== pid) throw new Error('The project was switched');
        const j = await bridge.api(`/edit/${job}`);
        if (j.state === 'done') return j.result;
        if (j.state === 'error') throw new Error(j.error);
      }
    }

    function drawChanges() {
      const c = S.changes;
      body.replaceChildren();
      if (!c) return void body.append(el('div', 'mdBox mdNote', 'Looking for changes…'));
      const bodiesOf = (path) => S.parts.filter((p) => p.part_file && p.part_file === path).flatMap((p) => p.bodies);
      const line = (path, note) => {
        const bs = bodiesOf(path);
        const n = el(bs.length ? 'button' : 'div', 'mdFind');
        n.append(el('b', '', file(path)), el('div', 'mdNote', [note, path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''].filter(Boolean).join(', in ')));
        if (bs.length) n.onclick = () => show(bs, 'show');
        return n;
      };
      body.append(...sharing(line), ...oldLinks(c.links));
      if (c.outdated.length) {
        const box = el('div', 'mdBox');
        const sure = c.outdated.filter((o) => o.sure).length;
        box.append(el('h2', '', 'Checks to run again'), el('div', 'mdNote', sure === c.outdated.length ? 'The CAD changed after these ran.' : 'The CAD files are newer than these results, so they may not match.'));
        box.append(...c.outdated.map((o) => btn(o.title, () => { S.openItem = o.check_id; go('checks'); }, 'mdFind')));
        body.append(box);
      }
      const ed = c.edits.filter((e) => !e.undone);
      if (ed.length) {
        const box = el('div', 'mdBox');
        box.append(el('h2', '', 'Dimensions changed here'));
        for (const [i, e] of ed.entries()) {
          const n = line(e.part_file, new Date(e.at_utc).toLocaleString());
          for (const x of e.changes) n.append(el('div', '', `${x.param}: ${x.old} → ${x.new}`));
          box.append(n);
          if (i === 0) {
            const note = el('div', 'mdNote');
            const u = btn('Undo this change', async () => {
              u.disabled = true; note.textContent = 'Putting the old files back…';
              try { await waitJob((await bridge.api(`/edits/${e.id}/undo`, {})).job); await bridge.reload(); await load(true); bridge.toast('Change undone'); } catch (x) { note.className = 'dmBad'; note.textContent = x.message; u.disabled = false; }
            });
            const b = el('div', 'mdBtns'); b.append(u); box.append(b, note);
          }
        }
        body.append(box);
      }
      const g = c.git;
      if (!g.found) return void body.append(el('div', 'mdBox mdNote', 'This project has no Git history, so earlier versions can’t be shown.'));
      const box = el('div', 'mdBox');
      box.append(el('h2', '', g.file_count ? `${plural(g.file_count, 'file')} not committed yet` : 'Everything is committed'));
      box.append(el('div', 'mdNote', [`Branch ${g.branch || '(none)'}`, g.to_send ? `${plural(g.to_send, 'commit')} not pushed` : '', g.to_get && !(S.sync && S.sync.shared) ? `${plural(g.to_get, 'commit')} to pull, as of the last fetch` : ''].filter(Boolean).join(' · ')));
      const cad = g.files.filter((f) => /\.sc$/i.test(f.path));
      const rest = g.files.filter((f) => !/\.sc$/i.test(f.path));
      const cap = (s) => s[0].toUpperCase() + s.slice(1);
      box.append(...cad.slice(0, 40).map((f) => line(f.path, cap(f.kind))), ...rest.slice(0, 12).map((f) => line(f.path, cap(f.kind))));
      const left = g.file_count - Math.min(cad.length, 40) - Math.min(rest.length, 12);
      if (left > 0) box.append(el('div', 'mdNote', `and ${left} more`));
      body.append(box);
      if (g.commits.length) {
        const h = el('div', 'mdBox'); h.append(el('h2', '', 'History')); body.append(h);
        for (const k of g.commits) {
          const it = el('button', `mdItem${S.openItem === k.id ? ' on' : ''}`);
          it.append(el('b', '', k.title), el('div', 'mdNote', `${k.author}, ${new Date(k.when).toLocaleDateString()}, ${plural(k.file_count, 'file')}`));
          const bs = [...new Set(k.files.flatMap(bodiesOf))];
          it.onclick = () => { S.openItem = S.openItem === k.id ? '' : k.id; drawChanges(); show(S.openItem ? bs : null, 'show'); };
          body.append(it);
          if (S.openItem === k.id) {
            const more = el('div', 'mdMore');
            const parts = k.files.filter((f) => bodiesOf(f).length);
            more.append(el('div', 'mdNote', parts.length ? `${plural(parts.length, 'part')} in this model changed:` : 'No part in this model changed.'), ...parts.map((f) => line(f)));
            body.append(more);
          }
        }
      }
    }

    // --- Switching -------------------------------------------------------------

    const DRAW = {
      design: () => { body.replaceChildren(cardBox, ...(motion ? [motion.box] : []), dock, drawings); card(); drawDrawings(); },
      wiring: drawWiring, checks: drawChecks, build: drawBuild, changes: drawChanges,
    };

    nav = bridge.nav;
    const badge = nav.querySelector('#sfC');
    nav.replaceChildren(...MODES.map(([k, l]) => {
      const b = btn(l, () => go(k), 'mb'); b.dataset.mode = k;
      if (k === 'checks' && badge) b.append(badge);
      return b;
    }));
    nav.id = 'mTb';
    const treeB = btn('Parts', () => shell.classList.toggle('treeOpen'), 'fl'); treeB.id = 'mdTreeB';
    bridge.bar.prepend(treeB);
    shell.classList.add('modes');

    function top() {
      const page = bridge.tab() !== '3d';
      shell.classList.toggle('page', page);
      shell.classList.toggle('inDesign', S.mode === 'design');
      for (const b of nav.children) b.classList.toggle('on', b.dataset.mode === S.mode && !/^(inventory|profile)$/.test(bridge.tab()));
    }

    function go(mode, stay) {
      const same = mode === S.mode;
      const page = bridge.tab() !== '3d';
      S.mode = mode;
      if (!same) {
        turn++;
        if (motion) motion.home(); // checks, wires and steps are about the drawn pose
        show(null);
        shell.classList.remove('tall');
        body.scrollTop = 0;
      }
      if (page && !stay) bridge.show3d();
      top();
      if (!same || page) { DRAW[mode](); if (mode === 'checks' && S.openItem) showCheck(); }
      bridge.docked(mode === 'design');
      if (!same && mode === 'changes') { S.changes = null; drawChanges(); }
      if (!same) load(mode === 'changes' || mode === 'checks');
      requestAnimationFrame(() => { const vp = bridge.vp(); if (vp) vp.resize(); });
    }

    let loading = 0;
    let inFlight = 0;
    let treeDue = false;
    let ticks = 0;
    let first = true;
    /** Fetch what the current mode shows. The tree, checks and wiring are shared by all of them. */
    async function load(fresh) {
      const pid = bridge.pid();
      if (!pid) return;
      const mine = ++loading;
      const model = encodeURIComponent((bridge.scene() || {}).scene_id || '');
      const get = async (p, fallback) => { try { return await bridge.api(p); } catch (_) { return fallback; } };
      const jobs = [];
      if (fresh || !S.parts.length) jobs.push(get(`/tree?model=${model}`, { parts: [], measures: {} }).then((r) => () => { S.parts = r.parts; S.sizes = r.measures; }));
      if (fresh || !S.checks) jobs.push(get(`/checks?model=${model}`, { checks: [], never: [] }).then((r) => () => { S.checks = r; }));
      if (fresh || !S.wiring) jobs.push(get(`/wiring?model=${model}`, { harnesses: [], wires: [], tables: [] }).then((r) => () => { S.wiring = r; }));
      const t0 = ticks;
      jobs.push(get('/progress', { progress: S.progress }).then((r) => () => { if (t0 === ticks) S.progress = r.progress; })); // a step ticked meanwhile is newer
      if (S.mode === 'changes') jobs.push(get('/changes', { edits: [], outdated: [], git: { found: false } }).then((r) => () => { S.changes = r; }));
      inFlight++;
      const set = await Promise.all(jobs).finally(() => { inFlight--; });
      if (mine !== loading || pid !== bridge.pid()) return;
      const state = () => JSON.stringify([S.mode, S.parts, S.sizes, S.checks, S.wiring, S.progress, S.changes]);
      const was = state();
      set.forEach((f) => f());
      if (state() === was && !first) return; // redrawing would undo what the user has just opened
      first = false;
      drawTree();
      const at = body.scrollTop;
      await DRAW[S.mode]();
      body.scrollTop = at;
      if (S.mode === 'checks' && S.openItem) showCheck();
    }

    setInterval(() => { if (!document.hidden && !S.working) sync(); }, 15000);
    setInterval(() => { if (!document.hidden && !S.working && !inFlight && S.mode === 'changes' && S.changes && (S.changes.links || []).some((a) => a.state === 'checking')) load(); }, 3000);

    find.oninput = () => { S.filter = find.value.trim(); drawTree(); };

    return {
      dock, top, go,
      mode: () => S.mode,
      picked: (p) => pick(p),
      /** The 3D view finished drawing a scene. */
      drawn: () => { hook(); repaint(); load(true); if (motion) motion.drawn(); },
      repaint,
      hiddenChanged: () => { if (S.mode && !treeDue) { treeDue = true; requestAnimationFrame(() => { treeDue = false; drawTree(); }); } }, // hiding a part reports once per body
      project: () => { Object.assign(S, { parts: [], sizes: {}, picked: '', checks: null, wiring: null, changes: null, progress: {}, openItem: '', guide: 0, page: 0, sync: null, notes: {}, sure: '', failed: null }); if (motion) motion.project(); count(); sync(); S.open.clear(); marks = new Map(); only = null; if (S.mode) { DRAW[S.mode](); first = true; load(true); } },
    };
  }

  window.__VERIMENT_MODES__ = { init, pages };
})();
