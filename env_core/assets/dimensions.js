/* Change a part's dimensions from the 3D view: preview, apply, undo. Shown inside the comments panel. */
(function () {
  'use strict';
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
.dmBox summary{cursor:pointer;font-weight:600;padding:2px 0}
.dmBox label{display:grid;grid-template-columns:1fr 104px;gap:8px;align-items:center;margin-top:6px;overflow-wrap:anywhere}
.dmBox h4{margin:10px 0 0;font-size:13px;font-weight:600;color:var(--ink2);overflow-wrap:anywhere}
.dmBox input.changed{border-color:var(--accent)}
.dmBox table{width:100%;border-collapse:collapse;margin-top:8px;font-size:13px}.dmBox td{padding:3px 6px 3px 0;vertical-align:top}
.dmWarn{color:var(--warn);margin-top:6px;font-size:13px}.dmBad{color:var(--bad);margin-top:6px;font-size:13px}`;
  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

  /** bridge: as in comments.js, plus swap(modelId, bodies|null) and reload() */
  function init(bridge) {
    document.head.appendChild(el('style', '', CSS));
    let slot = null;
    let part = null; // the lookup result being shown
    let preview = null;
    let working = false;
    let opId = 0;
    let lastPid = bridge.pid();

    /** Equal dimensions of one sketch and kind are usually one real size (the two ends of a rectangle), so edit them as one. */
    function groups(f) {
      const out = new Map();
      for (const d of f.dimensions || []) {
        if (!d.param) continue;
        const k = `${d.label}|${d.value}`;
        if (!out.has(k)) out.set(k, { label: d.label, value: d.value, params: [] });
        out.get(k).params.push(d.param);
      }
      return [...out.values()];
    }

    async function run(path, body) {
      const pid = bridge.pid();
      const { job } = await bridge.api(path, body || {});
      for (let i = 0; i < 360; i++) {
        await new Promise((ok) => setTimeout(ok, 500));
        if (bridge.pid() !== pid) throw new Error('The project was switched');
        const j = await bridge.api(`/edit/${job}`);
        if (j.state === 'done') return { ...j.result, job };
        if (j.state === 'error') throw new Error(j.error);
        if (j.state !== 'pending' && j.state !== 'running' && j.state !== 'queued' && j.state !== 'working') {
          throw new Error(j.error || `Edit stopped (${j.state || 'unknown state'})`);
        }
      }
      throw new Error('SolidCraft took too long to respond.');
    }

    async function drop() {
      if (preview) { preview = null; await bridge.swap(null); }
    }

    async function busy(note, text, fn) {
      if (working) return;
      const pid = bridge.pid();
      const myOp = ++opId;
      working = true;
      note.className = 'cmNote'; note.textContent = text; if (text && window.VMWait) note.replaceChildren(window.VMWait.bar('job:*', text.replace(/…$/, '')));
      if (slot) slot.querySelectorAll('button,input').forEach((n) => { n.disabled = true; });
      try { await fn(); } catch (e) {
        if (bridge.pid() === pid && myOp === opId && note.isConnected) {
          note.className = 'dmBad'; note.textContent = e.message || 'That did not work.';
        }
      } finally {
        if (myOp === opId) {
          working = false;
          if (bridge.pid() === pid && slot) slot.querySelectorAll('button,input').forEach((n) => { n.disabled = false; });
        }
      }
    }

    function draw(openIt) {
      slot.replaceChildren();
      if (!part) return;
      const target = part;
      const box = el('details', 'dmBox'); box.open = !!openIt;
      const inputs = [];
      const fields = el('div');
      const addFeature = (f, into) => {
        const gs = groups(f);
        if (gs.length) into.append(el('h4', '', f.name));
        for (const g of gs) {
          const [, num, unit] = g.value.match(/^(-?(?:\d+\.?\d*|\.\d+))\s*(.*)$/) || [null, g.value, ''];
          const row = el('label');
          const name = g.label.includes(' ') ? g.label.slice(g.label.indexOf(' ') + 1) : g.label;
          const title = el('span', '', `${name}${unit ? `, ${unit}` : ''}${g.params.length > 1 ? ` (${g.params.length} places)` : ''}`);
          title.title = `${g.label}: ${g.params.join(', ')}`;
          const inp = el('input', 'in tn'); inp.value = num; inp.inputMode = 'decimal';
          inp.oninput = () => inp.classList.toggle('changed', inp.value.trim() !== num);
          inp.onkeydown = (e) => { if (e.key === 'Enter') see.click(); };
          row.append(title, inp); into.append(row);
          inputs.push({ inp, num, unit, params: g.params });
        }
      };
      const allFeatures = target.features || [];
      for (const f of allFeatures.slice(0, 4)) addFeature(f, fields);
      if (allFeatures.length > 4) {
        const extra = el('details');
        extra.style.marginTop = '8px';
        const rest = el('div');
        for (const f of allFeatures.slice(4)) addFeature(f, rest);
        if (rest.childElementCount) {
          extra.append(el('summary', 'cmNote', `+${allFeatures.length - 4} more features`), rest);
          fields.append(extra);
        }
      }
      if (!inputs.length) return;
      box.append(el('summary', '', 'Change dimensions'), fields);
      const note = el('div', 'cmNote');
      const result = el('div');
      const row = el('div', 'cmRow');
      const see = el('button', 'bt', 'Preview');
      row.append(see);
      box.append(row, note, result);
      slot.append(box);

      see.onclick = () => {
        const changes = {};
        for (const i of inputs) {
          const v = i.inp.value.trim();
          if (v && v !== i.num) {
            const norm = v.replace(',', '.');
            const isNum = /^-?(?:\d+\.?\d*|\.\d+)$/.test(norm) && Number.isFinite(Number(norm));
            for (const p of i.params) changes[p] = isNum && i.unit ? `${norm} ${i.unit}` : v;
          }
        }
        if (!Object.keys(changes).length) { note.className = 'cmNote'; note.textContent = 'Change a number first.'; return; }
        busy(note, 'Rebuilding a copy in SolidCraft…', async () => {
          result.replaceChildren();
          await drop();
          const r = await run('/edit', { part_file: target.part_file, changes });
          if (part !== target) return;
          preview = r;
          const scene = (r.scenes || []).find((s) => s.model === (bridge.scene() || {}).scene_id);
          if (scene) await bridge.swap(scene.bodies);
          note.textContent = scene ? 'Preview only. Nothing is saved. The old shape is shown see-through.' : 'Preview only. Nothing is saved.';
          const t = el('table');
          const changed = Object.entries(r.after || {}).filter(([n, a]) => r.before && r.before[n] && JSON.stringify(a) !== JSON.stringify(r.before[n]));
          for (const [n, a] of changed) {
            const b = r.before[n];
            if (changed.length > 1) {
              const hr = el('tr'); const hd = el('td'); hd.colSpan = 2; hd.append(el('b', '', n)); hr.append(hd); t.append(hr);
            }
            for (const [k, x, y] of [['Size, mm', b.size_mm.join(' × '), a.size_mm.join(' × ')], ['Volume, mm³', b.volume_mm3.toLocaleString(), a.volume_mm3.toLocaleString()]]) {
              if (x === y) continue;
              const tr = el('tr'); tr.append(el('td', 'cmNote', k), el('td', '', `${x} → ${y}`)); t.append(tr);
            }
          }
          result.append(t, ...r.blockers.map((w) => el('div', 'dmBad', w)), ...r.warnings.map((w) => el('div', 'dmWarn', w)));
          const go = el('div', 'cmRow');
          const cancel = el('button', 'bt', 'Cancel');
          cancel.onclick = () => busy(note, '', async () => { await drop(); draw(true); });
          if (!r.blockers.length) {
            const files = 1 + r.assemblies.length;
            result.append(el('div', 'cmNote', `Applying changes ${plural(files, 'file')}, after backing ${files === 1 ? 'it' : 'them'} up. Close ${files === 1 ? 'it' : 'them'} in SolidCraft first.`));
            const ok = el('button', 'bt pri', 'Apply');
            ok.onclick = () => busy(note, 'Changing the part and its assembly…', async () => {
              await run(`/edit/${r.job}/apply`);
              preview = null;
              part = null;
              await bridge.reload();
              bridge.toast('Dimension changed');
              const again = bridge.outdated();
              slot.replaceChildren(el('div', 'cmNote', again ? `Saved. ${plural(again, 'check result')} may be out of date. See Checks.` : 'Saved.'));
              await recent();
            });
            go.append(ok);
          }
          go.append(cancel);
          result.append(go);
        });
      };
    }

    /** The latest change, with a way back. */
    async function recent() {
      if (!slot) return;
      const pid = bridge.pid();
      let list;
      try { list = (await bridge.api('/edits')).edits; } catch (_) { return; }
      const e = list.find((x) => !x.undone);
      if (pid !== bridge.pid() || !slot) return;
      const old = slot.querySelector('.dmLast'); if (old) old.remove();
      if (!e || !Array.isArray(e.changes) || !e.changes.length) return;
      const box = el('div', 'dmLast cmRow');
      const c = e.changes[0];
      const text = el('div', 'cmNote', `Last change: ${e.part_file.split('/').pop()}, ${c.param} ${c.old} → ${c.new}${e.changes.length > 1 ? ` and ${e.changes.length - 1} more` : ''}`);
      text.style.flex = '1';
      const back = el('button', 'bt', 'Undo');
      back.onclick = () => busy(text, 'Putting the old files back…', async () => {
        await run(`/edits/${e.id}/undo`);
        await drop();
        await bridge.reload();
        bridge.toast('Change undone');
        part = null; draw();
        await recent();
      });
      box.append(text, back);
      slot.append(box);
    }

    return {
      /** Show the dimensions behind a click. `r` is the lookup result, or null when nothing is picked. */
      show(host, r) {
        const pid = bridge.pid();
        if (pid !== lastPid) { lastPid = pid; opId++; working = false; preview = null; part = null; }
        if (working) return;
        slot = host;
        drop().catch(() => {});
        part = r && r.state === 'located' && r.part_file ? r : null;
        draw(); recent();
      },
    };
  }

  window.__VERIMENT_DIMENSIONS__ = { init };
})();
