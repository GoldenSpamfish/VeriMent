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
  const LIGHT = { fail: 0x9c1d1d, warn: 0x7a5200, show: 0x0f5fa8 };
  const COLORS = { fail: 0x7a1f1f, warn: 0x6b4a10, show: 0x14506b };
  const CSS = `
.modes #mdTree,.modes #mdSide{position:absolute;top:0;bottom:0;background:var(--panel);z-index:30;display:flex;flex-direction:column;min-height:0}
.modes #mdTree{left:0;width:240px;border-right:1px solid var(--line)}.modes #mdSide{right:0;width:360px;border-left:1px solid var(--line)}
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
.mdRow:hover{background:var(--raise)}.mdRow.on{background:var(--pick)}.mdRow.off .mdName{color:var(--ink3);text-decoration:line-through}
.mdRow.kid{padding-left:22px}
.mdFold{width:18px;padding:0;border:0;background:none;color:var(--ink3);flex-shrink:0}
.mdName{flex:1;min-width:0;border:0;background:none;text-align:left;padding:4px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--ink2)}
.mdDot{width:8px;height:8px;border-radius:50%;flex-shrink:0}.mdDot.fail{background:var(--bad)}.mdDot.warn{background:var(--warn)}
.mdEye{border:0;background:none;padding:2px 4px;font-size:12.5px;color:var(--ink3);visibility:hidden}.mdRow:hover .mdEye,.mdRow.off .mdEye,.mdEye:focus{visibility:visible}
.mdBox{padding:12px;border-bottom:1px solid var(--line)}
.mdBox h2{font-size:15px;margin:0 0 6px}.mdBox h3{font-size:13px;margin:12px 0 4px;color:var(--ink2)}
.mdNote{color:var(--ink3);font-size:13px}
.mdBtns{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.mdFacts{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:13px;margin:6px 0 0}.mdFacts dt{color:var(--ink3)}.mdFacts dd{margin:0}
.mdItem{display:block;width:100%;text-align:left;background:none;border:0;border-bottom:1px solid var(--line);padding:9px 12px}
.mdItem:hover{background:var(--raise)}.mdItem.on{background:var(--pick)}
.mdHead{display:flex;gap:10px;align-items:baseline}.mdHead b{flex:1;min-width:0}
.mdSt{font-size:13px;white-space:nowrap;color:var(--ink3)}.mdSt.bad{color:var(--bad)}.mdSt.warn{color:var(--warn)}.mdSt.ok{color:var(--ok)}
.mdMore{padding:2px 12px 12px;border-bottom:1px solid var(--line);background:var(--panel)}
.mdFind{display:block;width:100%;text-align:left;border:1px solid var(--line);border-radius:4px;background:var(--panel);padding:7px 8px;margin-top:6px;font-size:13px}
button.mdFind:hover{border-color:var(--ink3)}.mdFind.on{border-color:var(--accent)}
.mdNav{display:flex;gap:6px;align-items:center}.mdNav select{flex:1;min-width:0}
.mdBar{height:4px;background:var(--line);border-radius:2px;margin:8px 0 4px;overflow:hidden}.mdBar i{display:block;height:100%;background:var(--ok)}
.mdGuide{padding:4px 14px 90px;font-size:15px;line-height:1.55}
.mdGuide h3,.mdGuide h4{font-size:15px;margin:14px 0 6px}.mdGuide p{margin:8px 0}
.mdGuide img{max-width:100%;height:auto;display:block;margin:10px 0;border-radius:4px;background:#fff;cursor:zoom-in}
.mdGuide ol,.mdGuide ul{margin:6px 0;padding-left:20px}.mdGuide ol.mdSteps{list-style:none;padding:0}
.mdGuide li{margin:4px 0}.mdStep{border:1px solid var(--line);border-radius:6px;padding:10px;margin:10px 0!important}.mdStep.done{opacity:.6}.mdStep.on{border-color:var(--accent)}
.mdStepTop{display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:13px}.mdStepTop label{display:flex;gap:8px;align-items:center;flex:1;font-weight:600;min-height:28px;cursor:pointer}.mdStepTop input{width:20px;height:20px;accent-color:var(--accent)}
.mdGuide code{background:var(--raise);padding:1px 4px;border-radius:3px;font-size:13px}.mdGuide pre{overflow-x:auto;background:var(--sunk);padding:8px}
.mdGuide table{font-size:13px}.mdGuide .tw0{overflow-x:auto}.mdGuide th,.mdGuide td{padding:5px 8px;overflow-wrap:normal}.mdGuide blockquote{margin:10px 0;padding:6px 12px;background:var(--raise);border-radius:4px}.mdGuide a{color:var(--link)}
.mdLock{font-size:11.5px;padding:1px 5px;border-radius:3px;background:var(--warnbg);color:var(--warn);max-width:70px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex-shrink:0}.mdLock.me{background:var(--okbg);color:var(--ok)}
.mdBox input.in{width:100%;margin-top:6px}.mdCount{color:var(--link);font-size:12.5px;font-weight:700;margin-left:4px}
.modes #mdTb .mb{white-space:nowrap}
#mdTreeB{display:none}
.modes #topbar{height:46px;padding:0 12px}.modes .mt,.modes .mb{height:46px}.modes .mb{padding:0 15px;font-weight:500;color:var(--ink2)}.modes .mb.on{color:var(--ink);font-weight:600}
.modes #mdTree{width:256px;background:var(--panel)}.modes #mdSide{width:384px;background:var(--panel)}.modes #pane3d{left:256px;right:384px;background:var(--view)}
.modes .bt{height:32px;padding:0 12px;border-radius:7px;background:var(--panel);color:var(--ink);font-size:13px}.modes .bt:hover{background:var(--raise)}.modes .bt.pri{background:var(--accent);color:#fff}.modes .bt.gh{background:none;border-color:transparent}.modes .in{height:34px;border-radius:7px}
.modes #pane3d .ftr{top:12px;right:12px;gap:2px;background:var(--glass);border:1px solid var(--line);border-radius:9px;padding:3px}.modes #pane3d .ftr .fl{border-color:transparent;background:none;border-radius:6px;height:30px;color:var(--ink)}.modes #pane3d .ftr .fl:hover{background:var(--raise)}.modes #pane3d .ftr .fl.on{background:var(--pick)}
#mdExp{display:flex;align-items:center;gap:8px;padding:0 9px;font-size:12.5px;color:var(--ink)}#mdExp input{width:96px;accent-color:var(--accent)}
.mdGroup{display:flex;align-items:center;gap:4px;padding:10px 10px 3px 6px;font-size:13px;font-weight:600}.mdGroup button.mdName{font-size:13px;font-weight:600;color:var(--ink)}.mdGroup .mdCnt{color:var(--ink3);font-weight:400;font-size:12.5px}
.mdRow{min-height:30px;padding:0 10px 0 6px;margin:0 6px;border-radius:6px}.mdRow.on .mdName{color:var(--ink);font-weight:600}.mdName{color:var(--ink2)}.mdRow .mdBad{font-size:12.5px;font-variant-numeric:tabular-nums;color:var(--warn)}.mdRow .mdBad.fail{color:var(--bad);font-weight:600}
.mdBox{padding:16px 18px}.mdBox h2{font-size:15px;margin:0 0 8px}.mdBox h1{font-size:20px;line-height:1.2;margin:0 0 3px;letter-spacing:-.01em}.mdBig{font-size:20px;line-height:1.25;font-weight:600;letter-spacing:-.01em;margin:0 0 4px}.mdBig.bad{color:var(--bad)}.mdBig.warn{color:var(--warn)}.mdBig.ok{color:var(--ok)}
.mdItem{padding:12px 18px}.mdMore{padding:4px 18px 16px;background:none}.mdSec{padding:16px 18px 6px;font-size:13px;color:var(--ink3);border:0}.mdItem.on{border-bottom-color:transparent}
.mdFind{border:0;border-radius:8px;background:var(--raise);padding:10px 12px}button.mdFind:hover{background:var(--pick)}.mdFind.on{box-shadow:inset 0 0 0 2px var(--accent)}
.mdLinks{display:flex;flex-direction:column;margin:0 -8px}.mdLinks button{border:0;background:none;text-align:left;padding:7px 8px;border-radius:6px;color:var(--ink);display:flex;justify-content:space-between;gap:10px}.mdLinks button:hover{background:var(--raise)}
.mdClamp{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
details.mdFold2>summary{padding:14px 18px;cursor:pointer;color:var(--ink2);border-bottom:1px solid var(--line)}details.mdFold2>summary:hover{color:var(--ink)}
.mdLen{height:4px;border-radius:2px;background:var(--line);margin-top:8px;overflow:hidden}.mdLen i{display:block;height:100%;background:var(--ink3)}.mdItem.on .mdLen i{background:var(--accent)}
.mdEnd{background:var(--raise);border-radius:8px;padding:9px 12px;font-size:13px}.mdEnd b{display:block;margin-bottom:2px}
.mdPins{display:grid;grid-template-columns:auto 58px 1fr;gap:0 10px;align-items:center;padding:4px 12px;font-size:13px;margin:0}.mdPins span{padding:4px 0}.mdPins .pn2{font-variant-numeric:tabular-nums;color:var(--ink2)}.mdPins i{display:block;height:4px;border-radius:2px;background:var(--line);box-shadow:0 0 0 1px rgba(128,128,128,.35)}
.modes.inDesign:not(.picked):not(.writing) #cmNew{display:none}.modes #cmPanel{color:inherit}.modes #cmNew{padding:16px 18px}
.mdStep{cursor:pointer;border-radius:9px;padding:12px 14px}.mdStep:not(.cur){max-height:5.4em;overflow:hidden;color:var(--ink3)}.mdStep:not(.cur) img,.mdStep:not(.cur) .mdFind,.mdStep:not(.cur) h4{display:none}.mdStep.cur{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);opacity:1!important;cursor:auto}
.mdRes label{display:block;margin-top:12px;font-size:13px;color:var(--ink2)}.mdRes label output{float:right;color:var(--ink);font-variant-numeric:tabular-nums}.mdRes input[type=range]{width:100%;accent-color:var(--accent);margin:6px 0 0}
#mdLoad{position:absolute;inset:0;z-index:12;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;background:var(--view);color:var(--ink2)}#mdLoad i{width:180px;height:3px;border-radius:2px;background:linear-gradient(90deg,transparent,var(--accent),transparent) 0/45% 100% no-repeat var(--line);animation:mdL 1.3s linear infinite}@keyframes mdL{from{background-position:-90% 0}to{background-position:190% 0}}#mdLoad[hidden]{display:none}
.modes .bt.sq,.modes #mdTheme{width:32px;padding:0;justify-content:center;flex-shrink:0}.modes #cmPanel>#cmList>.cmNote:only-child{display:none}.modes .cmItem{padding:12px 18px}.modes #cb3{display:none!important}.mdRamp{height:10px;border-radius:3px;margin:12px 0 4px}.mdEnds{display:flex;justify-content:space-between;font-size:13px;color:var(--ink2);font-variant-numeric:tabular-nums}
.modes #mdSide .bt{height:auto;min-height:32px;padding:6px 12px;white-space:normal;text-align:left;line-height:1.35}
.mdStep:not(.cur){-webkit-mask-image:linear-gradient(#000 62%,transparent);mask-image:linear-gradient(#000 62%,transparent)}
#mdBack{display:none}.modes.page #mdBack{display:inline-flex}
@media(prefers-reduced-motion:reduce){#mdLoad i{animation:none}}
@media(min-width:861px) and (max-width:1180px){.modes #mdTree{width:200px}.modes #mdSide{width:330px}.modes #pane3d{left:200px;right:330px}#mdExp span{display:none}}
@media(max-width:860px){
#shell.modes #topbar{height:auto;flex-wrap:wrap;padding-bottom:0}#shell.modes #mTb{order:3;width:100%;overflow-x:auto;scrollbar-width:none}#shell.modes #mTb .mb{flex:1;justify-content:center;height:40px}
.modes #pane3d{left:0;right:0;height:46%;bottom:auto}.modes #mdSide{left:0;right:0;width:auto;top:46%;border-left:0;border-top:1px solid var(--line)}
.modes.tall #pane3d{height:0;visibility:hidden}.modes.tall #mdSide{top:0}
.modes #mdTree{display:none;width:min(300px,85%);z-index:45}.modes.treeOpen #mdTree{display:flex}
.modes #mdTreeB{display:inline-flex}.modes #peekWrap{display:none}.modes #hoverChip{display:none}
.mdName{padding:9px 0;font-size:14px}.mdEye{visibility:visible;padding:8px}.modes .bt{min-height:40px}#mdExp span,.modes #msB{display:none!important}.modes #pane3d .ftr{top:8px;right:8px}#mdExp input{width:74px}.modes #topbar{padding:0 8px}
}`;

  /** What each check answers, in plain words. The formal title is still shown with the details. */
  const PLAIN = {
    'sys.requirements_integrity': 'Requirements locked', 'sys.independent_adversarial_critic': 'Independent review', 'sys.artifact_provenance_and_consistency': 'Reports match the design',
    'sys.adversarial_stress_suite': 'Worst-case combinations', 'mech.retention_graph': 'Parts held in place', 'mech.thin_wall_sharp_edges': 'Thin walls and sharp edges',
    'mech.sketch_hygiene': 'Sketches fully defined', 'mech.dfm_lint': 'Printable as drawn', 'mech.mate_continuity': 'Fasteners line up', 'mech.assembly_sequence': 'Can be put together',
    'mech.tolerance_stackup': 'Fits with real tolerances', 'mech.fea_static_contact': 'Strength under load', 'mech.fea_heavy_modal': 'Vibration', 'mech.parametric_adapt': 'Survives size changes',
    'mech.seam_protrusion_and_macro_audit': 'Seams and protrusions', 'elec.kicad_erc_drc': 'Schematic and board rules', 'elec.conducted_emi_spice': 'Power noise and surges',
    'elec.harness_power_flow': 'Harness current and fuses', 'elec.pcb_3d_em_si': 'Board signal quality', 'elec.pcb_power_thermal': 'Board heat and voltage drop', 'elec.pcb_mechanical_envelope': 'Boards fit the CAD',
    'elec.thermal_enclosure': 'Heat inside the enclosure', 'elec.bench_hitl': 'Bench test', 'sw.firmware_sitl': 'Firmware in simulation', 'sw.stack_compatibility_and_observability': 'Software versions work together',
  };
  const plainCheck = (k) => PLAIN[k.check_id] || k.title;

  /** A name people can read, from a CAD name such as Q1_Ref_MGN9C_LowerY. The CAD name stays in the tooltip and the details. */
  function nice(raw, prefix) {
    let t = String(raw || '');
    if (prefix && t.startsWith(prefix)) t = t.slice(prefix.length);
    t = t.replace(/^(Ref|SCS|Wire)_(?=.)/, '');
    const words = t.replace(/_+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/\b([A-Z])([A-Z][a-z])/g, '$1 $2').split(' ').filter(Boolean);
    const out = words.map((w) => ({ Brkt: 'bracket', Elec: 'electronics' }[w] || (/^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w))).join(' ');
    return out ? out[0].toUpperCase() + out.slice(1) : String(raw || '');
  }

  const GROUPS = ['Made parts', 'Sheet metal', 'Bought parts', 'Fasteners', 'Wiring'];
  function groupOf(p) {
    const t = `${p.name} ${file(p.part_file)}`;
    if (/(^|[_ ])(wir(e|es|ing)|harness)/i.test(t)) return 'Wiring';
    if (/(^|[_ ])ref_/i.test(t)) return 'Bought parts';
    if (/(hardware|bolts?|screws?|fasteners?|washers?)([_ .]|$)/i.test(t)) return 'Fasteners';
    if (/(^|[_ ])(scs|sheet_?metal)_/i.test(t)) return 'Sheet metal';
    return 'Made parts';
  }

  const INK = { RED: '#d62f2f', ORG: '#ee7d18', ORN: '#ee7d18', YLW: '#e8c400', YEL: '#e8c400', GRN: '#2f9e4f', BLU: '#2c6fd6', VIO: '#8447c9', PUR: '#8447c9', BRN: '#855230', BLK: '#1b1b1b', WHT: '#fafafa', GRY: '#8f9499', PNK: '#ee8fb4' };
  /** Pin rows from an order sheet's pinout text, or null when it isn't written pin by pin. */
  function pinRows(text) {
    const rows = String(text || '').split(/[;,]\s*(?=P\d)/).map((t) => t.trim().match(/^(P\d+(?:\s*\+\s*P?\d+)*)\s*(?:=|->|:)\s*(.+)$/));
    if (rows.length < 2 || rows.some((r) => !r)) return null;
    return rows.map((r) => { const c = r[2].match(/(?:^|[^A-Za-z]|\dx)(RED|ORG|ORN|YLW|YEL|GRN|BLU|VIO|PUR|BRN|BLK|WHT|GRY|PNK)(?![A-Za-z])/); return { pin: r[1], text: r[2], color: c ? INK[c[1]] : '' }; });
  }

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
      mode: '', parts: [], sizes: {}, picked: '', open: new Set(['group:Made parts']), filter: '',
      checks: null, wiring: null, changes: null, progress: {}, openItem: '', guide: 0, page: 0, from: 'design',
      sync: null, notes: {}, sure: '', working: '', failed: null, field: '', unfolded: new Set(),
    };
    let marks = new Map(); // body name -> color
    let only = null; // when set, every other body is faded
    let spot = false; // pointing at a place that may be inside the part
    let home = null; // the view before we moved the camera
    const isLight = () => { const m = getComputedStyle(bridge.host).backgroundColor.match(/\d+/g); return !!m && +m[0] > 128; };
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
      const tone = isLight() ? LIGHT : COLORS;
      marks = new Map(list.map((b) => [b, tone[color] || tone.show]));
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
    let prefix = '';
    /** Most projects start every CAD name the same way (Q1_). That start says nothing, so it isn't shown. */
    function learnPrefix() {
      const n = {};
      for (const p of S.parts) { const m = p.name.match(/^[A-Za-z0-9]{1,6}_/); if (m) n[m[0]] = (n[m[0]] || 0) + 1; }
      const [k, c] = Object.entries(n).sort((a, b) => b[1] - a[1])[0] || ['', 0];
      prefix = S.parts.length > 3 && c >= S.parts.length * 0.8 ? k : '';
    }
    const called = (b) => { const p = partOf(b); return nice(p && p.bodies.length === 1 ? p.name : b, prefix); };

    /** Worst finding on each body, for the dots in the tree. */
    function worst() {
      const w = new Map();
      const n = new Map();
      for (const c of (S.checks || {}).checks || []) for (const f of c.findings) for (const b of f.bodies) {
        const bad = /FAIL|CRIT|ERROR/i.test(f.severity);
        if (bad || !w.has(b)) w.set(b, bad ? 'fail' : 'warn');
        n.set(b, (n.get(b) || 0) + 1);
      }
      w.count = n;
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
      const eyeFor = (label, bodies) => {
        const off = bodies.every((b) => hidden.has(b));
        const eye = el('button', 'mdEye', off ? 'Show' : 'Hide');
        eye.setAttribute('aria-label', `${off ? 'Show' : 'Hide'} ${label}`);
        eye.onclick = () => { for (const b of bodies) bridge.vp().setBodyVisible(b, off); };
        return [eye, off];
      };
      const folder = (label, key, opened) => {
        const f = el('button', 'mdFold', opened == null ? '' : opened ? '▾' : '▸');
        if (opened == null) f.tabIndex = -1; else { f.setAttribute('aria-label', `${opened ? 'Close' : 'Open'} ${label}`); f.onclick = () => { S.open[opened ? 'delete' : 'add'](key); drawTree(); }; }
        return f;
      };
      const row = (raw, bodies, kid, opened) => {
        const label = nice(raw, prefix);
        const [eye, off] = eyeFor(label, bodies);
        const r = el('div', `mdRow${kid ? ' kid' : ''}${off ? ' off' : ''}${S.picked && (kid || bodies.length === 1 ? bodies[0] === S.picked : bodies.includes(S.picked)) ? ' on' : ''}`);
        if (!kid) r.append(folder(label, raw, opened));
        const n = el('button', 'mdName', label);
        n.title = raw;
        n.onclick = () => { pick({ body: bodies[0] }, true); };
        n.ondblclick = () => frame(bodies);
        r.append(n, eye);
        const held = !kid && lockOn((partOf(bodies[0]) || {}).part_file);
        if (held) { const k = el('span', `mdLock${held.mine ? ' me' : ''}`, held.mine ? 'You' : held.who); k.title = `Checked out by ${held.mine ? 'you' : `${held.who} on ${held.computer}`}`; r.append(k); }
        const found = bodies.reduce((t, b) => t + (w.count.get(b) || 0), 0);
        if (found) { const bad = bodies.some((b) => w.get(b) === 'fail'); const d = el('span', `mdBad${bad ? ' fail' : ''}`, found); d.title = `${plural(found, 'finding')} from the checks`; r.append(d); }
        rows.push(r);
      };
      const draw = (p) => {
        const kids = p.bodies.filter((b) => drawn.has(b));
        const own = !q || p.name.toLowerCase().includes(q) || nice(p.name, prefix).toLowerCase().includes(q);
        const hit = own ? kids : kids.filter((b) => b.toLowerCase().includes(q) || nice(b, prefix).toLowerCase().includes(q));
        if (!hit.length) return;
        const opened = S.open.has(p.name) || (!own && !!q);
        row(p.name, kids, false, kids.length > 1 ? opened : null);
        if (kids.length > 1 && opened) for (const b of hit) row(b, [b], true);
      };
      const sets = GROUPS.map((g) => [g, parts.filter((p) => groupOf(p) === g)]).filter(([, l]) => l.length);
      if (parts.length < 13 || sets.length < 2) parts.forEach(draw);
      else for (const [g, l] of sets) {
        const key = `group:${g}`;
        const opened = !!q || S.open.has(key) || l.some((p) => S.picked && p.bodies.includes(S.picked));
        const at = rows.length;
        if (opened) l.forEach(draw);
        if (q && rows.length === at) continue;
        const bodies = l.flatMap((p) => p.bodies).filter((b) => drawn.has(b));
        const h = el('div', 'mdGroup mdRow');
        const [eye, off] = eyeFor(g, bodies);
        h.classList.toggle('off', off);
        const n = el('button', 'mdName', g);
        n.onclick = () => { S.open[opened ? 'delete' : 'add'](key); drawTree(); };
        h.append(folder(g, key, opened), n, eye, el('span', 'mdCnt', l.length));
        rows.splice(at, 0, h);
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
      shell.classList.toggle('picked', !!S.picked);
      shell.classList.remove('writing');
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

    /** Nothing selected: where the project stands and what to look at first. */
    function overview() {
      const [head, ...rest] = bridge.project().split(/\s+[—–-]\s+/);
      cardBox.replaceChildren(el('h1', '', head));
      if (rest.length) cardBox.append(el('div', 'mdNote', rest.join(', ')));
      const c = S.checks;
      if (c && (c.checks.length || c.never.length)) {
        const bad = c.checks.filter((k) => TONE[k.status] === 'bad');
        const warn = c.checks.filter((k) => TONE[k.status] === 'warn');
        const v = el('div', `mdBig ${bad.length ? 'bad' : warn.length || c.never.length ? 'warn' : 'ok'}`, bad.length ? `${plural(bad.length, 'check')} failed` : c.never.length ? `${plural(c.never.length, 'check')} never run` : warn.length ? plural(warn.length, 'warning') : 'Every check passed');
        v.style.marginTop = '16px';
        const more = [warn.length && bad.length ? plural(warn.length, 'warning') : '', c.never.length && bad.length ? `${c.never.length} never run` : ''].filter(Boolean).join(', ');
        const links = el('div', 'mdLinks');
        for (const k of [...bad, ...warn].slice(0, 5)) {
          const b = btn('', () => { S.openItem = k.check_id; go('checks'); }, '');
          b.append(el('span', '', plainCheck(k)), el('span', `mdSt ${TONE[k.status]}`, k.findings.length ? plural(k.findings.length, 'finding') : WORD[k.status]));
          links.append(b);
        }
        cardBox.append(v, ...(more ? [el('div', 'mdNote', more)] : []), links);
      }
      const acts = el('div', 'mdBtns');
      acts.append(btn('Comment on this view', () => { shell.classList.toggle('writing'); const t = side.querySelector('#cmNew textarea'); if (t && shell.classList.contains('writing')) t.focus(); }));
      cardBox.append(acts);
    }

    function about() {
      const b = S.picked;
      if (!b) {
        overview();
        return;
      }
      const p = partOf(b);
      const m = S.sizes[b];
      const own = [];
      for (const c of (S.checks || {}).checks || []) { const n = c.findings.filter((f) => f.bodies.includes(b)).length; if (n) own.push([c, n]); }
      cardBox.replaceChildren(el('h1', '', called(b)), facts([
        ['CAD name', p && p.name !== b ? `${p.name}, ${b}` : b], ['File', p ? file(p.part_file) : ''],
        ['Size', m ? `${m.size_mm.map((v) => +v.toFixed(1)).join(' × ')} mm` : ''], ['Volume', m ? `${(m.volume_mm3 / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 })} cm³` : ''],
        ['Point', S.at ? S.at.join(', ') : ''],
      ]));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Zoom to it', () => frame([b])), btn('Clear', () => { show(null); bridge.select(null); pick(null); }), btn(only ? 'Show everything' : 'Show only this', () => { if (only) show(null); else show([b], 'show'); card(); }));
      cardBox.append(acts);
      if (own.length) cardBox.append(el('h3', '', 'Checks'), ...own.map(([c, n]) => {
        const f = btn(`${plainCheck(c)}: ${plural(n, 'finding')}`, () => { S.openItem = c.check_id; go('checks'); }, 'mdFind');
        return f;
      }));
    }

    function drawDrawings() {
      const list = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind !== 'wiring' && c.kind !== 'build');
      drawings.replaceChildren();
      if (!list.length) return;
      const box = el('div', 'mdBox');
      const links = el('div', 'mdLinks'); links.append(...list.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), '')));
      box.append(el('h2', '', 'Drawings and reports'), links);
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

    /** Both ends of a harness with every wire between them, in the wires' own colors. */
    function cable(h) {
      const get = (re) => (h.details.find((d) => re.test(d.label)) || {});
      const a = get(/^(end )?a\b|^from\b|end a/i);
      const b = get(/^(end )?b\b|^to\b|end b/i);
      const pins = get(/pin ?out/i);
      const rows = pinRows(pins.value);
      const box = el('div');
      box.style.margin = '12px 0';
      const end = (name, d) => { const n = el('div', 'mdEnd'); n.append(el('b', '', name), el('span', '', d.value)); return n; };
      if (a.value) box.append(end('End A', a));
      if (rows) {
        const g = el('div', 'mdPins');
        for (const r of rows) { const line = el('i'); if (r.color) line.style.background = r.color; g.append(el('span', 'pn2', r.pin.replace(/\s/g, '')), line, el('span', '', r.text)); }
        box.append(g);
      }
      if (b.value) box.append(end('End B', b));
      const used = [a, b, ...(rows ? [pins] : [])];
      box.append(facts([...h.details.filter((d) => !used.includes(d)).map((d) => [d.label, d.value]), ['From', h.source]]));
      return box;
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
      const longest = Math.max(1, ...w.harnesses.map((h) => h.cut_mm || 0));
      for (const h of w.harnesses) {
        const [t, tone] = lengthText(h);
        const it = el('button', `mdItem${S.openItem === h.id ? ' on' : ''}`);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', h.id), el('span', `mdSt ${tone}`, t));
        it.append(hd);
        if (h.cut_mm) { const l = el('div', 'mdLen'); const f = el('i'); f.style.width = `${(100 * h.cut_mm) / longest}%`; l.append(f); it.append(l); }
        it.onclick = () => { S.openItem = S.openItem === h.id ? '' : h.id; drawWiring(); show(S.openItem ? h.routes.flatMap((r) => r.bodies) : null, h.state === 'short' ? 'fail' : 'show'); };
        body.append(it);
        if (S.openItem === h.id) {
          const more = el('div', 'mdMore');
          more.append(facts([['Cut length', h.cut_mm ? mm(h.cut_mm) : ''], ['Quantity', h.qty]]));
          for (const c of h.conflicts) more.append(el('div', 'dmBad', `${c.source} says ${c.cut_mm ? mm(c.cut_mm) : 'no length'}. Pick one and correct the other.`));
          for (const r of h.routes) {
            const f = btn('', () => { show(r.bodies, r.state === 'short' ? 'fail' : 'show'); }, 'mdFind');
            f.append(el('b', '', `${r.name ? `${r.name}: ` : ''}${r.routed_mm ? `about ${mm(r.routed_mm)} in CAD` : 'Length not checked'}`), el('div', 'mdNote', r.bodies.join(' + ')));
            if (r.missing.length) f.append(el('div', 'dmBad', `Not in the CAD: ${r.missing.join(', ')}`));
            if (!r.given) f.append(el('div', 'mdNote', 'Matched by name only.'));
            more.append(f);
          }
          if (!h.routes.length) more.append(el('div', 'mdNote', 'Not linked to any wire in this assembly.'));
          more.append(cable(h));
          body.append(more);
        }
      }
      const loose = w.wires.filter((x) => !x.used);
      if (loose.length) {
        const box = el('div', 'mdBox');
        box.append(...loose.map((x) => {
          const f = btn('', () => show([x.body], 'show'), 'mdFind');
          f.title = x.body; f.append(el('span', '', nice(x.body, prefix)), el('span', 'mdNote', x.length_mm ? `  about ${mm(x.length_mm)}` : ''));
          return f;
        }));
        body.append(folded(`${plural(loose.length, 'wire')} in CAD with no harness`, box));
      }
      const sheets = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind === 'wiring');
      if (sheets.length) {
        const box = el('div', 'mdBox');
        const links = el('div', 'mdLinks'); links.append(...sheets.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), '')));
        box.append(el('h2', '', 'Wiring drawings'), links);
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
      const of = (...t) => c.checks.filter((x) => t.includes(TONE[x.status]));
      const bad = of('bad');
      const old = c.checks.filter((x) => x.outdated).length;
      const found = bad.reduce((t, k) => t + k.findings.length, 0);
      const top = el('div', 'mdBox');
      top.append(el('div', `mdBig ${bad.length ? 'bad' : c.never.length || of('warn').length ? 'warn' : c.checks.length ? 'ok' : ''}`,
        bad.length ? `${plural(bad.length, 'check')} failed` : !c.checks.length ? 'Not checked yet' : c.never.length ? `Nothing failed, but ${c.never.length} never ran` : of('warn').length ? 'Passed, with warnings' : 'Every check passed'));
      const line = [found ? `${plural(found, 'finding')} to look at` : '', old ? `${plural(old, 'result')} may be from older CAD` : ''].filter(Boolean).join('. ');
      if (line) top.append(el('div', 'mdNote', `${line}.`));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Full report', () => bridge.page('specs', 'overview')), btn('Requirements', () => bridge.page('specs', 'reqs')), btn('Review', () => bridge.page('specs', 'critic')));
      top.append(acts);
      body.append(top, ...results());
      const item = (k) => {
        const it = el('button', `mdItem${S.openItem === k.check_id ? ' on' : ''}`);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', plainCheck(k)), el('span', `mdSt ${TONE[k.status] || ''}`, k.findings.length ? plural(k.findings.length, 'finding') : WORD[k.status] || k.status));
        it.title = k.title;
        it.append(hd);
        if (k.outdated) it.append(el('div', 'mdNote', k.outdated.sure ? 'The CAD has changed since. Run it again.' : 'May be from older CAD'));
        it.onclick = () => { S.openItem = S.openItem === k.check_id ? '' : k.check_id; const at = body.scrollTop; drawChecks(); body.scrollTop = at; showCheck(); };
        return S.openItem === k.check_id ? [it, checkDetail(k)] : [it];
      };
      const section = (title, list) => { if (list.length) body.append(el('div', 'mdSec', title), ...list.flatMap(item)); };
      section('Failed', bad);
      section('Warnings', of('warn'));
      section('Other', c.checks.filter((x) => !TONE[x.status]));
      if (c.never.length) {
        const box = el('div', 'mdBox');
        box.append(el('div', 'mdNote', 'Nobody has checked these, so they count neither for nor against the design.'), ...c.never.map((k) => {
          const f = el('div', 'mdFind'); f.title = k.title || ''; f.append(el('b', '', plainCheck(k)), el('div', 'mdNote', k.why)); return f;
        }));
        body.append(folded(`${c.never.length} never run`, box));
      }
      const good = of('ok');
      if (good.length) { const box = el('div'); box.append(...good.flatMap(item)); body.append(folded(`${good.length} passed`, box, good.some((k) => k.check_id === S.openItem))); }
    }

    function folded(title, inside, open) {
      const d = el('details', 'mdFold2');
      d.open = !!open || S.unfolded.has(title);
      d.ontoggle = () => { S.unfolded[d.open ? 'add' : 'delete'](title); };
      d.append(el('summary', '', title), inside);
      return d;
    }

    /** Solved results (stress, flow, heat) with their controls, in the same 3D view as the model. */
    function results() {
      const all = bridge.scenes().map((x, i) => [x, i]);
      const solved = all.filter(([x]) => !isModel(x) && !/replay|assembleab/i.test(x.kind || ''));
      if (!solved.length) return [];
      const cur = (bridge.scene() || {}).scene_id;
      const box = el('div', 'mdBox mdRes');
      const links = el('div', 'mdLinks');
      box.append(el('h2', '', 'Solved results'), links);
      const model = all.find(([x]) => isModel(x));
      const name = (x) => x.label || x.scene_id;
      for (const [x, i] of [...solved, ...(model && !isModel(bridge.scene() || {}) ? [model] : [])]) {
        const b = btn(isModel(x) ? 'Back to the model' : name(x), () => { loadNote.hidden = false; bridge.openScene(i); }, '');
        if (x.scene_id === cur) { b.style.background = 'var(--pick)'; b.setAttribute('aria-current', 'true'); }
        links.append(b);
      }
      const vp = bridge.vp();
      if (!solved.some(([x]) => x.scene_id === cur) || !vp || !vp.getResultFields) return [box];
      const data = bridge.data() || {};
      const f = (v) => (typeof v !== 'number' ? String(v) : v === 0 ? '0' : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : String(+v.toPrecision(3)));
      const unit = (v, u) => f(v) + (u ? `${u === '%' || u === 'x' ? '' : ' '}${u}` : '');
      const over = (r) => r.ok === false || (r.limit != null && typeof r.value === 'number' && (r.sense === 'min' ? r.value < r.limit : r.value > r.limit));
      const [first, ...rest] = data.readout || [];
      if (first) {
        const big = el('div', `mdBig${over(first) ? ' bad' : ''}`, unit(first.value, first.unit)); big.style.marginTop = '14px';
        const dl = el('dl', 'mdFacts');
        for (const r of rest) dl.append(el('dt', '', r.label), el('dd', over(r) ? 'mdSt bad' : '', unit(r.value, r.unit) + (r.limit != null ? ` (${r.sense === 'min' ? 'needs' : 'limit'} ${unit(r.limit, r.unit)})` : '')));
        box.append(big, el('div', 'mdNote', first.label + (first.limit != null ? `, ${first.sense === 'min' ? 'needs at least' : 'limit'} ${unit(first.limit, first.unit)}` : '')), dl);
      }
      const fields = vp.getResultFields();
      const slider = (label, min, max, value, step, text, run) => {
        const l = el('label', '', label); const o = el('output', '', text(value)); const r = el('input'); Object.assign(r, { type: 'range', min, max, step, value });
        r.oninput = () => { o.textContent = text(+r.value); run(+r.value); };
        l.append(o, r); box.append(l); return r;
      };
      if (fields.length) {
        let F = fields.find((x) => x.name === S.field) || fields[0];
        const hi = Math.max(F.max, F.vmax);
        let top = F.vmax;
        let flag = F.limit != null;
        const ramp = el('div', 'mdRamp'); ramp.style.background = window.__VERIMENT_3D__.cssGradientForColormap(F.cmap);
        const ends = el('div', 'mdEnds'); const topText = el('span'); ends.append(el('span', '', unit(F.vmin, F.unit)), el('span', '', fields.length > 1 ? '' : F.name), topText);
        const paint = () => {
          vp.setResultField(F.name, F.vmin, top, flag ? F.limit : null);
          topText.textContent = unit(top, F.unit);
        };
        if (fields.length > 1) {
          const l = el('label', '', 'Show'); const pickF = el('select', 'in');
          for (const x of fields) pickF.append(new Option(x.name, x.name, false, x === F));
          pickF.onchange = () => { S.field = pickF.value; const at = body.scrollTop; drawChecks(); body.scrollTop = at; };
          l.append(pickF); box.append(l);
        }
        box.append(ramp, ends);
        if (hi > F.vmin) slider('Top of the color scale', F.vmin + (hi - F.vmin) * 0.02, hi, top, (hi - F.vmin) / 200, (v) => unit(v, F.unit), (v) => { top = v; paint(); });
        if (F.limit != null) {
          const l = el('label'); const c = el('input'); c.type = 'checkbox'; c.checked = true; c.onchange = () => { flag = c.checked; paint(); };
          l.append(c, ` Mark everything above ${unit(F.limit, F.unit)} in magenta`); box.append(l);
        }
        paint();
      }
      const bend = Math.max(0, ...(data.bodies || []).map((b) => b.default_disp_scale || 0));
      if (bend) slider('Exaggerated bending', 0, bend * 2, vp.dispScale != null ? vp.dispScale : bend, bend / 50, (v) => `${f(v)}×`, (v) => vp.setDispScale(v));
      return [box];
    }

    function showCheck() {
      const k = ((S.checks || {}).checks || []).find((x) => x.check_id === S.openItem);
      const bad = new Set();
      const all = [];
      for (const f of k ? k.findings : []) for (const b of f.bodies) { all.push(b); if (/FAIL|CRIT|ERROR/i.test(f.severity)) bad.add(b); }
      show(all, 'warn');
      for (const b of bad) if (marks.has(b)) marks.set(b, (isLight() ? LIGHT : COLORS).fail);
      repaint();
    }

    const isModel = (x) => /^cad_/i.test(x.scene_id || '') || x._src === 'mdl';

    function checkDetail(k) {
      const more = el('div', 'mdMore');
      const sum = el('div', 'mdNote mdClamp', k.summary); sum.onclick = () => sum.classList.toggle('mdClamp');
      more.append(el('div', '', k.title), sum);
      const spots = [];
      if (k.findings.filter((f) => f.bodies.length).length > 1) {
        const step = el('div', 'mdBtns'); let at = -1;
        const go2 = (d) => { at = (at + d + spots.length) % spots.length; spots[at].click(); spots[at].scrollIntoView({ block: 'nearest' }); };
        step.append(btn('Previous', () => go2(at < 0 ? 0 : -1)), btn('Next finding', () => go2(1), 'bt pri')); more.append(step);
      }
      if (k.metrics.length) {
        const d = el('dl', 'mdFacts');
        for (const m of k.metrics) d.append(el('dt', '', m.name), el('dd', m.status === 'FAIL' ? 'mdSt bad' : m.status === 'WARN' ? 'mdSt warn' : '', `${m.value} ${m.unit || ''}${m.limit != null && m.limit !== '' ? ` (limit ${m.limit})` : ''}`));
        more.append(d);
      }
      for (const f of k.findings) {
        const n = el(f.bodies.length ? 'button' : 'div', 'mdFind');
        const msg = el('div', 'mdClamp', f.message);
        n.append(el('b', '', f.bodies.length === 1 && whole(f.entity, f.bodies[0]) ? called(f.bodies[0]) : f.entity), msg);
        n.title = f.entity;
        if (f.bodies.length) spots.push(n); else { n.style.cursor = 'pointer'; n.onclick = () => msg.classList.toggle('mdClamp'); }
        if (f.fix) n.append(el('div', 'mdNote', `Fix: ${f.fix}`));
        if (f.bodies.length) n.onclick = () => {
          for (const o of more.querySelectorAll('.mdFind.on')) o.classList.remove('on');
          n.classList.add('on');
          msg.classList.remove('mdClamp');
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
      const marks2 = [];
      /** One step at a time: the rest shrink, and this step's parts light up. */
      const focus = (i, quiet) => {
        items.forEach(([n], k) => n.classList.toggle('cur', k === i));
        if (quiet || !items[i]) return;
        const bs = mentioned(marks2[i].text);
        show(bs.length ? bs : null, 'show');
        items[i][0].scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth' });
      };
      const tally = () => { const k = ids.filter((x) => (S.progress[g.rel_path] || {})[x]).length; count.textContent = `${k} of ${plural(ids.length, 'step')} done in this section`; fill.style.width = `${ids.length ? (100 * k) / ids.length : 0}%`; };
      for (const [n0, [li, num]] of items.entries()) {
        const text = li.textContent;
        marks2.push({ text });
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
        if (bodies.length) head.append(el('span', 'mdNote', plural(bodies.length, 'part')));
        li.onclick = (e) => { if (!li.classList.contains('cur') && !e.target.closest('input,a')) focus(n0); };
        li.prepend(head);
        const cards = harnessCards(text);
        if (cards.length) li.append(el('h4', '', cards.length === 1 ? 'Harness for this step' : 'Harnesses for this step'), ...cards);
        const end = el('div', 'mdBtns mdFind'); end.style.cssText = 'background:none;padding:0;margin-top:12px';
        const last = n0 === items.length - 1;
        end.append(btn(last ? 'Done' : 'Done, next step', async () => { if (!box.checked) { box.checked = true; await box.onchange(); } if (!last) focus(n0 + 1); }, 'bt pri'), ...(bodies.length ? [btn('Show the parts', () => { shell.classList.remove('tall'); label(); show(bodies, 'show'); })] : []));
        li.append(end);
      }
      if (ids.length) { top.append(bar, count); tally(); const next1 = ids.findIndex((x) => !done[x]); focus(next1 < 0 ? 0 : next1, true); }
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
        box.append(...c.outdated.map((o) => btn(plainCheck(o), () => { S.openItem = o.check_id; go('checks'); }, 'mdFind')));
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
    const fit = btn('Fit', () => { const vp = bridge.vp(); if (!vp) return; home = null; if (only) show(null); roomy(vp, true); }, 'fl');
    /** The usual view, a little further back when the 3D area is narrow, so nothing is cut off. */
    const roomy = (vp, reset) => { if (reset) vp.setViewPreset('iso'); if (!vp.camera) return; const k = Math.max(1, 1.1 / (vp.camera.aspect || 1)); if (k > 1.02) { const t = vp.controls.target; vp.camera.position.sub(t).multiplyScalar(k).add(t); vp.controls.update(); } };
    let seen = '';
    fit.title = 'See the whole model';
    const exp = el('label'); exp.id = 'mdExp';
    const expR = el('input'); Object.assign(expR, { type: 'range', min: 0, max: 100, value: 0 }); expR.setAttribute('aria-label', 'Explode');
    expR.oninput = () => { const vp = bridge.vp(); if (vp) vp.setExplode(+expR.value / 100); };
    exp.append(el('span', '', 'Explode'), expR);
    bridge.bar.prepend(treeB, fit, exp);
    const loadNote = el('div'); loadNote.id = 'mdLoad'; loadNote.setAttribute('role', 'status');
    loadNote.append(el('span', '', 'Loading the 3D model'), el('i'));
    bridge.host.append(loadNote);
    setInterval(() => { const e = document.getElementById('e3d'); if (!loadNote.hidden && e && !e.classList.contains('hi')) loadNote.hidden = true; }, 500); // it says why there is no model
    const back = btn('‹ Back to 3D', () => bridge.show3d()); back.id = 'mdBack';
    const themeB = btn('', () => { const r = document.documentElement; const dark = (r.dataset.theme || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light')) === 'dark'; r.dataset.theme = dark ? 'light' : 'dark'; try { localStorage.setItem('veriment_theme', r.dataset.theme); } catch (_) { /* private window */ } }, 'bt gh');
    themeB.title = 'Light or dark'; themeB.setAttribute('aria-label', 'Switch between light and dark'); themeB.id = 'mdTheme'; themeB.innerHTML = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M8 2a6 6 0 0 1 0 12z" fill="currentColor"/></svg>';
    nav.nextElementSibling.prepend(back, themeB);
    try { const t = localStorage.getItem('veriment_theme'); if (/^(light|dark)$/.test(t)) document.documentElement.dataset.theme = t; } catch (_) { /* private window */ }
    /** The 3D background and highlights follow the page's colors. */
    function tint() {
      const vp = bridge.vp();
      if (!vp || !vp.scene) return;
      const c = getComputedStyle(bridge.host).backgroundColor;
      if (vp._mdTint === c) return;
      vp._mdTint = c;
      if (vp.scene.background && vp.scene.background.set) vp.scene.background.set(c);
      vp.renderer.setClearColor(c, 1);
      repaint();
    }
    setInterval(tint, 400);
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
        expR.value = 0; { const vp = bridge.vp(); if (vp && vp.explodeFrac) vp.setExplode(0); }
        if (motion) motion.home(); // checks, wires and steps are about the drawn pose
        show(null);
        shell.classList.remove('tall');
        body.scrollTop = 0;
      }
      if (page && !stay) bridge.show3d();
      if (!same && mode !== 'checks') { const all = bridge.scenes(); const m = all.findIndex(isModel); if (m >= 0 && all.some((x) => x.scene_id === (bridge.scene() || {}).scene_id && !isModel(x) && !/replay|assembleab/i.test(x.kind || ''))) bridge.openScene(m); } // solved results belong to Checks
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
      if (fresh || !S.parts.length) jobs.push(get(`/tree?model=${model}`, { parts: [], measures: {} }).then((r) => () => { S.parts = r.parts; S.sizes = r.measures; learnPrefix(); }));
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
      drawn: () => { loadNote.hidden = true; expR.value = 0; hook(); tint(); { const id = `${bridge.pid()}/${(bridge.scene() || {}).scene_id}`; if (id !== seen && bridge.vp()) { seen = id; bridge.vp().resize(); roomy(bridge.vp(), true); } } repaint(); load(true); if (S.mode === 'checks') drawChecks(); if (motion) motion.drawn(); },
      repaint,
      hiddenChanged: () => { if (S.mode && !treeDue) { treeDue = true; requestAnimationFrame(() => { treeDue = false; drawTree(); }); } }, // hiding a part reports once per body
      project: () => { Object.assign(S, { parts: [], sizes: {}, picked: '', checks: null, wiring: null, changes: null, progress: {}, openItem: '', guide: 0, page: 0, sync: null, notes: {}, sure: '', failed: null }); if (motion) motion.project(); count(); sync(); S.open.clear(); S.open.add('group:Made parts'); loadNote.hidden = false; marks = new Map(); only = null; if (S.mode) { DRAW[S.mode](); first = true; load(true); } },
    };
  }

  window.__VERIMENT_MODES__ = { init, pages, nice, pinRows };
})();
