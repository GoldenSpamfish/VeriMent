/* Comments on parts in the 3D view. The page passes in a small bridge (see `init`); everything else is here. */
(function () {
  'use strict';
  /** Hands words to Claude from a copy of the workbench on claude.ai. Where no chat is listening, it keeps them as a comment, or copies them. */
  const PASS = (() => {
    let store = null; let files = null; let can = false; const told = []; const label = () => 'Send to Claude';
    const look = async () => { try { can = !!store && (await store.canSendToClaude()) === 'available'; } catch (_) { can = false; } return can; };
    if (window.__VERIMENT_SNAPSHOT__ && window.claude && window.claude.use) window.claude.use('comments').then((c) => { store = c; look(); }).catch(() => {});
    if (window.__VERIMENT_SNAPSHOT__ && window.claude && window.claude.use) window.claude.use('assets').then((a) => { files = a; }).catch(() => {});
    /** Comments hold 4 KiB and no control characters. */
    const fit = (t) => { let w = t.replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, ' '); while (new TextEncoder().encode(w).length > 3900) w = w.slice(0, -40); return w; };
    /** Browsers often refuse the clipboard inside a page like this one, so there is a second, older way. */
    const copy = async (t) => {
      try { await navigator.clipboard.writeText(t); return true; } catch (_) { /* the older way */ }
      const x = document.createElement('textarea'); x.value = t; x.style.cssText = 'position:fixed;left:0;top:0;opacity:0'; const was = document.activeElement; document.body.append(x); x.select();
      let ok = false; try { ok = document.execCommand('copy'); } catch (_) { /* neither works */ } x.remove(); if (was && was.focus) was.focus(); return ok;
    };
    const GONE = ['unavailable', 'forbidden', 'not_granted', 'capability_disabled', 'capability_removed'];
    return {
      /** Keeps a picture beside the page, where Claude can open it. Gives its id, or '' where this page can't. */
      async keep(canvas) { if (!files) return ''; try { const blob = await new Promise((ok) => canvas.toBlob(ok, 'image/jpeg', 0.9)); return (await files.upload(blob, { type: 'image/jpeg' })).id; } catch (_) { return ''; } },
      label, each: (f) => { told.push(f); f(label()); },
      /** `ok` means the words are somewhere safe. If not, `words` holds what to copy by hand. */
      async go(words, near) {
        const text = fit(words); let why = '';
        if (store) {
          await look();
          for (const way of can ? ['sendToClaude', 'create'] : ['create']) {
            try {
              await store[way]({ anchor: await store.anchorFor(near && near.isConnected ? near : document.body), text });
              return way === 'create' ? { ok: true, saved: true, say: 'Saved as a comment, because Claude isn’t listening right now. In the chat, say “read my comments”.' } : { ok: true, say: 'Sent to Claude. The answer comes under your comment.' };
            } catch (e) {
              const code = e && e.code;
              if (code === 'claude_unavailable') continue; // nothing was posted, so keep it as a plain comment
              if (code === 'consent_required') return { ok: false, words: text, say: 'Not sent. Allow this page to comment, then press Send again.' };
              if (code === 'rate_limited') return { ok: false, words: text, say: 'Not sent. Wait a minute, then press Send again.' };
              if (code === 'thread_limit') why = 'This page can’t hold more comments. ';
              else if (!GONE.includes(code)) return { ok: false, words: text, say: 'That may not have arrived. Look in the comments before you send it again.' };
              break;
            }
          }
        }
        if (await copy(words)) return { ok: true, copied: true, say: `${why}This page can’t reach Claude, so your request is copied. Paste it in the chat.` };
        return { ok: false, words, say: `${why}This page can’t reach Claude. Copy the text and paste it in the chat.` };
      },
      /** A button's whole trip: busy while it sends, then an answer that stays beside it until the reader is done. */
      async trip(words, near, send, box, done) {
        if (send.disabled) return; const was = send.textContent; let note = box.querySelector('.psNote'); if (!note) { note = document.createElement('div'); note.className = 'psNote mdNote'; note.setAttribute('role', 'status'); box.append(note); }
        const say = (t, w) => { note.textContent = t; if (w) { const x = document.createElement('textarea'); x.readOnly = true; x.value = w; x.setAttribute('aria-label', 'Your request, to copy'); x.onfocus = () => x.select(); note.append(x); } };
        send.disabled = true; send.textContent = 'Sending'; say('');
        const slow = setTimeout(() => say('Still sending. If you’re asked to let this page comment, allow it.'), 6000);
        let r; try { r = await this.go(words, near); } catch (_) { r = { ok: false, words, say: 'Not sent. Copy the text and paste it in the chat.' }; }
        clearTimeout(slow); send.disabled = false; send.textContent = was; say(r.say, r.ok ? '' : r.words); if (r.ok) { send.hidden = true; if (done) done(r); } return r;
      },
    };
  })();
  window.__VERIMENT_PASS__ = PASS;
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const CSS = `
#cmBtn b{font-weight:600}
#cmPins{position:absolute;inset:0;pointer-events:none;overflow:hidden;z-index:4}
.cmPin{position:absolute;left:0;top:0;min-width:22px;height:22px;padding:0 6px;border-radius:11px;border:1px solid #fff;background:var(--accent);color:#fff;font:600 12px/20px inherit;text-align:center;pointer-events:auto;cursor:pointer}
.cmPin.done{background:#2e7d4f;color:#fff}.cmPin.resolved{background:var(--line);color:var(--ink);opacity:.75}.cmPin.on{outline:2px solid #fff;outline-offset:1px}
#cmPanel{position:absolute;top:44px;right:8px;bottom:8px;width:min(340px,calc(100% - 16px));background:var(--panel);border:1px solid var(--line);border-radius:6px;z-index:36;display:flex;flex-direction:column}
#cmPanel[hidden]{display:none}
.modes #cmPanel.cmPop,#cmPanel.cmPop{position:absolute;top:56px;right:12px;bottom:12px;left:auto;width:min(340px,calc(100% - 24px));background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 8px 28px rgba(0,0,0,.22);z-index:36;display:flex;flex-direction:column;overflow:hidden}
.modes #cmPanel.cmPop[hidden],#cmPanel.cmPop[hidden]{display:none}
.modes #cmPanel.cmPop #cmHead,#cmPanel.cmPop #cmHead{display:flex}
.modes.inDesign #cmPanel.cmPop #cmNew,.modes #cmPanel.cmPop #cmNew,#cmPanel.cmPop #cmNew{display:flex;max-height:60%;overflow:auto;padding:10px}
.modes #cmPanel.cmPop #cmNew>.b:first-child,#cmPanel.cmPop #cmNew>.b:first-child{display:block}
.modes #cmPanel.cmPop #cmList,#cmPanel.cmPop #cmList{overflow:auto;flex:1;min-height:0}
.modes #cmPanel.cmPop>#cmList>.cmNote:only-child{display:block}
#cmHead{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:8px 10px;border-bottom:1px solid var(--line)}
#cmFilt{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:6px 10px;border-bottom:1px solid var(--line);font-size:13px;color:var(--ink3)}#cmFilt[hidden]{display:none}
#cmNew{padding:10px;border-bottom:1px solid var(--line);display:flex;flex-direction:column;gap:6px}
#cmNew .b{overflow-wrap:anywhere}
#cmPanel textarea{width:100%;min-height:64px;resize:vertical;background:var(--sunk);border:1px solid var(--line);border-radius:4px;padding:7px 8px;font:inherit;color:inherit}
#cmPanel textarea:focus,#cmPanel input:focus{outline:1px solid var(--accent)}
#cmNew{max-height:65%;overflow:auto}
#cmList{overflow:auto;flex:1;min-height:0}
.cmItem{padding:10px;border-bottom:1px solid var(--line)}
.cmItem.on{background:var(--pick)}
.cmTop{display:flex;gap:6px;align-items:baseline;cursor:pointer}
.cmTop b{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cmText{margin:4px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.cmNote{color:var(--ink3);font-size:13px;overflow-wrap:anywhere}
.cmReply{margin:6px 0;padding-left:8px;border-left:2px solid var(--line);white-space:pre-wrap;overflow-wrap:anywhere}
.cmReply.user{border-left-color:var(--accent)}
.cmRow{display:flex;gap:6px;align-items:center;margin-top:6px}
.cmRow input{flex:1;min-width:0}
.cmItem img{width:100%;border-radius:4px;margin-top:6px;display:block}
.psNote:empty{display:none}.psNote{margin-top:8px}.psNote textarea{display:block;width:100%;min-height:72px;margin-top:6px}
.cmSt{font-size:13px;color:var(--ink3);white-space:nowrap}.cmSt.done{color:var(--ok)}
@media(max-width:640px){#cmPanel,.modes #cmPanel.cmPop,#cmPanel.cmPop{top:auto;left:8px;right:8px;bottom:8px;width:auto;height:min(62%,calc(100% - 64px))}}`;

  /**
   * bridge: { pid(), vp(), pick(), scene(), measured(), step(), chats(), sceneIndex(id), openScene(i), synced(), drawn(), dims(host, located), api(path, body), toast(text), host, bar, dock?, reveal?() }
   */
  function init(bridge) {
    let list = [];
    let open = false;
    let docked = false;
    let active = null;
    let target = null; // what the new comment is about
    let loadedFor = null;
    let sending = false;
    let refreshing = false;
    let hideResolved = false;
    let drawCtl = null;
    let pinsRev = 0;
    const listeners = new Set();
    const notify = () => { for (const fn of listeners) { try { fn(open); } catch (_) { /* listener error */ } } };
    const onChange = (fn) => { if (typeof fn !== 'function') return () => {}; listeners.add(fn); return () => listeners.delete(fn); };

    document.head.appendChild(el('style', '', CSS));
    const button = el('button', 'fl');
    button.id = 'cmBtn';
    button.type = 'button';
    button.setAttribute('aria-expanded', 'false');
    bridge.bar.prepend(button);
    const pins = el('div'); pins.id = 'cmPins';
    const panel = el('aside'); panel.id = 'cmPanel'; panel.hidden = true;
    panel.setAttribute('aria-label', 'Comments');
    const head = el('div'); head.id = 'cmHead';
    const close = el('button', 'bt', '×'); close.type = 'button'; close.title = 'Close'; close.setAttribute('aria-label', 'Close comments');
    head.append(el('b', '', 'Comments'), close);
    const compose = el('div'); compose.id = 'cmNew';
    const about = el('div', 'b');
    const cad = el('div', 'cmNote');
    const text = el('textarea'); text.setAttribute('aria-label', 'New comment');
    const row = el('div', 'cmRow');
    const to = el('select', 'in f1'); to.setAttribute('aria-label', 'Send to');
    const snap = !!window.__VERIMENT_SNAPSHOT__; // a copy of the workbench on a web page. See PASS below
    const send = el('button', 'bt pri', snap ? PASS.label() : 'Send'); to.hidden = snap; if (snap) PASS.each((t) => { send.textContent = t; });
    row.append(to, send);
    const hint = el('div', 'cmNote');
    const dims = el('div');
    compose.append(about, cad, text, row, hint, dims);
    const filt = el('div'); filt.id = 'cmFilt'; filt.hidden = true;
    const filtText = el('span');
    const filtBtn = el('button', 'bt gh', 'Hide resolved');
    filtBtn.type = 'button';
    filtBtn.onclick = () => { hideResolved = !hideResolved; draw(true); };
    filt.append(filtText, filtBtn);
    const items = el('div'); items.id = 'cmList';
    panel.append(head, compose, filt, items);
    bridge.host.append(pins);
    (bridge.dock || bridge.host).append(panel);
    // The 3D view has one-key shortcuts (Y hides a part, M measures) that must not fire while typing
    for (const ev of ['keydown', 'keyup', 'keypress']) panel.addEventListener(ev, (e) => { if (e.key !== 'Escape') e.stopPropagation(); });

    const record = (name) => ((bridge.vp() || {})._bodyRecords || []).find((r) => r.name === name && !r.isPrevGhost);

    /** Exploded or mid-assembly parts are drawn away from home. This is the point where the part really sits. */
    const homeOf = (body, xyz) => { const r = record(body); return r ? r.wrapper.position.clone().fromArray(xyz).sub(r.wrapper.position).applyQuaternion(r.wrapper.quaternion.clone().invert()).toArray() : xyz; };

    /** Everything about the current view that helps someone find the spot again. */
    function anchorNow(pick) {
      const vp = bridge.vp();
      const sc = bridge.scene() || {};
      const a = { scene_id: sc.scene_id || '', scene_label: sc.label || '' };
      if (vp && vp.camera) {
        a.camera = { position: vp.camera.position.toArray(), target: vp.controls.target.toArray() };
        if (vp.sectionAxis && vp.sectionAxis !== 'off') a.section = { axis: vp.sectionAxis, frac: vp.sectionFrac, flipped: !!vp.sectionFlipped };
        a.explode = vp.explodeFrac || 0;
        a.hidden = [...(vp._userHiddenSet || [])];
      }
      a.measured_mm = bridge.measured();
      a.step = bridge.step();
      if (pick) {
        a.body = pick.body;
        a.defect = pick.defect;
        a.scene_kind = pick.scene_kind;
        if (Array.isArray(pick.xyz_mm)) a.xyz_mm = homeOf(pick.body, pick.xyz_mm);
        if (pick.scalar != null) a.result = { name: pick.scalar_name, value: pick.scalar, unit: pick.scalar_unit };
      }
      return a;
    }

    let scratchV = null;
    /** Where a stored point is on screen now, or null if its part isn't shown or it is behind the camera. */
    function onScreen(a, recMap, cw, ch) {
      const vp = bridge.vp();
      if (!vp || !vp.camera || !a || !a.xyz_mm) return null;
      const r = a.body ? (recMap ? recMap.get(a.body) : record(a.body)) : null;
      if (a.body ? !r || !r.wrapper.visible || r.userHidden : a.scene_id !== (bridge.scene() || {}).scene_id) return null;
      if (!scratchV) scratchV = vp.camera.position.clone();
      const p = scratchV.fromArray(a.xyz_mm);
      if (r) p.applyQuaternion(r.wrapper.quaternion).add(r.wrapper.position);
      p.project(vp.camera);
      if (p.z > 1 || Math.abs(p.x) > 1.02 || Math.abs(p.y) > 1.02) return null;
      const w = cw != null ? cw : vp.renderer.domElement.clientWidth;
      const h = ch != null ? ch : vp.renderer.domElement.clientHeight;
      if (!w || !h) return null;
      return [(p.x + 1) / 2 * w, (1 - p.y) / 2 * h];
    }

    function picture(a) {
      const vp = bridge.vp();
      if (!vp || !vp.renderer) return '';
      const src = vp.renderer.domElement;
      if (!src || !src.width || !src.height || !src.clientWidth || !src.clientHeight) return '';
      if (vp.scene && vp.camera) vp.renderer.render(vp.scene, vp.camera);
      const k = Math.min(1, 1600 / Math.max(src.width, src.height));
      const c = document.createElement('canvas');
      c.width = Math.round(src.width * k); c.height = Math.round(src.height * k);
      const g = c.getContext('2d');
      g.drawImage(src, 0, 0, c.width, c.height);
      const at = onScreen(a, null, src.clientWidth, src.clientHeight);
      if (at) {
        const s = c.width / src.clientWidth;
        const [x, y] = [at[0] * s, at[1] * s];
        for (const [color, w] of [['#000', 7], ['#ff3df2', 3.5]]) {
          g.strokeStyle = color; g.lineWidth = w * s; g.beginPath(); g.arc(x, y, 20 * s, 0, 7); g.stroke();
        }
      }
      return c.toDataURL('image/jpeg', 0.88);
    }

    function cadText(x) {
      if (!x || !x.state) return '';
      if (x.state === 'pending') return 'Finding the CAD feature…';
      if (x.state !== 'located') return x.reason || 'CAD feature not identified.';
      const f = (x.features || [])[0];
      return [f && f.name, x.surface, x.part_file].filter(Boolean).join(' · ');
    }

    async function setTarget(pick) {
      target = pick || null;
      about.textContent = pick ? pick.body : 'Whole view';
      text.placeholder = pick ? 'What should change here?' : 'Click a part first to comment on it, or comment on the whole view';
      cad.textContent = '';
      bridge.dims(dims, null);
      if (!pick || !pick.body) return;
      const pid = bridge.pid();
      const a = anchorNow(pick);
      // The first lookup on a part runs SolidCraft, so don't start one for every part clicked in passing
      await new Promise((ok) => setTimeout(ok, 400));
      for (let i = 0; i < 150 && open && target === pick && bridge.pid() === pid; i++) {
        let r;
        try { r = await bridge.api('/locate', { body: a.body, xyz_mm: a.xyz_mm }); } catch (_) { return; }
        if (target !== pick) return;
        cad.textContent = cadText(r);
        if (r.state !== 'pending') return bridge.dims(dims, r);
        await new Promise((ok) => setTimeout(ok, 2000));
      }
    }

    async function submit() {
      if (sending || !text.value.trim()) return text.focus();
      if (snap) {
        const a = anchorNow(target);
        const where = [a.body && `on ${a.body}`, a.xyz_mm && `at (${a.xyz_mm.join(', ')}) mm`].filter(Boolean).join(' ');
        sending = true; await PASS.trip(`Workbench comment${where ? ` ${where}` : ''}:\n${text.value.trim()}`, bridge.host, send, compose, () => { text.value = ''; send.hidden = false; }); sending = false;
        return;
      }
      sending = true; send.disabled = true;
      try {
        await bridge.drawn(); // a half-loaded model would make a misleading picture
        const a = anchorNow(target);
        const r = await bridge.api('/comments', { text: text.value, anchor: a, picture: picture(a), target_chat: to.value });
        text.value = '';
        active = r.comment.number;
        await refresh();
        bridge.toast(`Comment #${active} sent`);
      } catch (e) {
        bridge.toast('The comment was not sent. Is the workbench still running?');
      } finally { sending = false; send.disabled = false; }
    }

    /** A drawing on the view goes out as a comment on the first part it marks. */
    async function sendDrawing(words, marks, canvas, view, ui) {
      if (ui && ui.pid && ui.pid !== bridge.pid()) { bridge.toast('Project changed — drawing cancelled'); return false; }
      const pid = (ui && ui.pid) || bridge.pid();
      const first = marks.find((m) => m.body); const a = { ...view, drawing: marks }; if (first) Object.assign(a, { body: first.body, xyz_mm: first.xyz_mm });
      if (snap) {
        const list = window.__VERIMENT_DRAW__.words(marks); const pic = await PASS.keep(canvas);
        const r = await PASS.trip(`Workbench drawing: ${words}\n${pic ? `Picture: asset ${pic} of this artifact\n` : ''}View: ${a.scene_label || '3D'}\nMarks:\n${list}`, bridge.host, ui.send, ui.box);
        if (!r || !r.ok) return false;
        if (!pic) { const n = ui.box.querySelector('.psNote'); const l = el('a', '', 'Save the picture'); l.href = canvas.toDataURL('image/png'); l.download = 'veriment-drawing.png'; n.textContent = `${r.say} The picture doesn’t go with it. `; n.append(l); return false; }
        bridge.toast(r.say); return true;
      }
      ui.send.disabled = true; let r;
      try {
        if (bridge.pid() !== pid) return false;
        r = await bridge.api('/comments', { text: words, anchor: a, picture: canvas.toDataURL('image/jpeg', 0.9), target_chat: to.value });
      } finally { ui.send.disabled = false; }
      if (bridge.pid() !== pid) return false;
      active = r.comment.number; await refresh(true); bridge.toast(`Drawing sent as comment #${active}`); return true;
    }
    if (window.__VERIMENT_DRAW__) drawCtl = window.__VERIMENT_DRAW__.init(bridge, { anchor: () => anchorNow(null), home: homeOf, send: sendDrawing, onOpen: () => { if (open && !isDocked()) toggle(false); } });

    async function act(n, body, ctrls) {
      const nodes = ctrls || [];
      nodes.forEach((x) => { if (x) x.disabled = true; });
      try { await bridge.api(`/comments/${n}/reply`, body); await refresh(true); }
      catch (_) { bridge.toast('That was not saved. Is the workbench still running?'); }
      finally { nodes.forEach((x) => { if (x) x.disabled = false; }); }
    }

    function statusText(c) {
      if (c.status === 'resolved') return 'Resolved';
      if (c.status === 'done') return 'Done, please check';
      if (c.replies.some((r) => r.author !== 'user')) return 'Answered';
      return c.seen_by.length ? `Seen by ${c.seen_by[c.seen_by.length - 1]}` : 'Not picked up yet';
    }

    function show(c) {
      active = c.number;
      if (c.anchor && c.anchor.about && bridge.about) { bridge.about(c.anchor.about); return draw(true); }
      const vp = bridge.vp();
      const a = c.anchor || {};
      const go = () => {
        const v = bridge.vp();
        if (!v || !a.camera) return;
        v._camAnim = null;
        v.setSection(a.section ? a.section.axis : 'off', a.section ? a.section.frac : 0.5);
        if (a.section && typeof a.section.flipped === 'boolean' && Boolean(v.sectionFlipped) !== a.section.flipped && v.flipSection) v.flipSection();
        if (typeof a.explode === 'number' && v.setExplode) v.setExplode(a.explode);
        if (Array.isArray(a.hidden) && v.showAllBodies && v.setBodyVisible) {
          v.showAllBodies();
          for (const b of a.hidden) v.setBodyVisible(b, false);
        }
        v.camera.position.fromArray(a.camera.position);
        v.controls.target.fromArray(a.camera.target);
        v.controls.update();
        bridge.synced();
      };
      const i = a.scene_id && !(a.body && record(a.body)) ? bridge.sceneIndex(a.scene_id) : -1;
      if (vp && i >= 0 && (bridge.scene() || {}).scene_id !== a.scene_id) Promise.resolve(bridge.openScene(i)).then(go); else go();
      draw(true);
    }

    function draw(force) {
      const left = list.filter((c) => c.status !== 'resolved');
      const check = list.filter((c) => c.status === 'done').length;
      button.textContent = left.length ? `Comments (${left.length})` : 'Comments';
      button.title = check ? `${check} done and waiting for you to check` : 'Comment on a part';
      pins.replaceChildren(...left.filter((c) => c.anchor && c.anchor.xyz_mm).map((c) => {
        const p = el('button', `cmPin ${c.status}${c.number === active ? ' on' : ''}`, c.number);
        p.title = c.text.slice(0, 200);
        p.style.display = 'none';
        p._anchor = c.anchor;
        p.onclick = () => { active = c.number; toggle(true); draw(true); const it = items.querySelector('.on'); if (it) it.scrollIntoView({ block: 'nearest' }); };
        return p;
      }));
      pinsRev++;
      const resolvedCount = list.length - left.length;
      filt.hidden = !resolvedCount;
      if (resolvedCount) {
        filtText.textContent = hideResolved ? `${left.length} open (${resolvedCount} hidden)` : `${left.length} open · ${resolvedCount} resolved`;
        filtBtn.textContent = hideResolved ? 'Show resolved' : 'Hide resolved';
      }
      // Don't wipe a reply the user is typing
      if (!force && [...items.querySelectorAll('input')].some((i) => i.value || i === document.activeElement)) return;
      const order = { done: 0, open: 1, resolved: 2 };
      const shown = hideResolved ? left : list;
      items.replaceChildren(...[...shown].sort((x, y) => order[x.status] - order[y.status] || y.number - x.number).map((c) => {
        const it = el('div', `cmItem${c.number === active ? ' on' : ''}`);
        const top = el('div', 'cmTop');
        top.append(el('b', '', `#${c.number} ${(c.anchor && ((c.anchor.about || {}).title || c.anchor.body)) || 'Whole view'}`), el('span', `cmSt ${c.status}`, statusText(c)));
        top.title = 'Show this spot';
        top.onclick = () => show(c);
        it.append(top, el('div', 'cmText', c.text));
        for (const r of c.replies) {
          const q = el('div', `cmReply${r.author === 'user' ? ' user' : ''}`);
          q.append(el('div', 'cmNote', r.author === 'user' ? 'You' : r.author), el('div', '', r.text));
          it.append(q);
        }
        if (c.number === active) {
          const where = cadText(c.context) || (c.anchor && c.anchor.body ? 'Finding the CAD feature…' : '');
          if (where) it.append(el('div', 'cmNote', where));
          if (c.has_picture) { const im = el('img'); im.src = `/api/project/${encodeURIComponent(bridge.pid())}/comments/${c.number}/picture`; im.alt = c.anchor && c.anchor.drawing ? 'Your drawing' : 'The view when this was written'; const l = el('a'); l.href = im.src; l.target = '_blank'; l.rel = 'noopener noreferrer'; l.title = 'Open the picture'; l.append(im); it.append(l); }
          const rr = el('div', 'cmRow');
          const inp = el('input', 'in'); inp.placeholder = 'Reply'; inp.setAttribute('aria-label', `Reply to comment ${c.number}`);
          const b1 = el('button', 'bt', 'Reply');
          const b2 = el('button', 'bt', c.status === 'resolved' ? 'Reopen' : 'Resolve');
          const reply = () => { if (!b1.disabled && inp.value.trim()) act(c.number, { text: inp.value }, [inp, b1, b2]); };
          inp.onkeydown = (e) => { if (e.key === 'Enter') reply(); };
          b1.onclick = reply;
          b2.onclick = () => { if (!b2.disabled) act(c.number, { status: c.status === 'resolved' ? 'open' : 'resolved' }, [inp, b1, b2]); };
          rr.append(inp, b1, b2);
          it.append(rr);
        }
        return it;
      }));
      if (!shown.length) items.append(el('div', 'cmNote cmItem', list.length ? 'All comments are resolved.' : 'No comments yet.'));
    }

    function drawChats() {
      const chats = bridge.chats().filter((c) => c.status !== 'closed');
      const key = chats.map((c) => c.id).join();
      if (to._key !== key) {
        const keep = to.value;
        to._key = key;
        to.replaceChildren(new Option(chats.length ? 'Any connected AI' : 'Next AI to connect', ''), ...chats.map((c) => new Option(`${c.host || 'AI'}: ${c.now || c.title || c.id}`.slice(0, 60), c.id)));
        to.value = chats.some((c) => c.id === keep) ? keep : '';
      }
      hint.textContent = snap ? 'The part and the exact spot go along with your comment.' : chats.length ? '' : 'No AI is connected to this project right now. The comment waits until one is.';
    }

    async function refresh(force) {
      if (snap) return;
      const pid = bridge.pid();
      if (!pid || (refreshing && !force)) return;
      refreshing = true;
      let r;
      try { r = await bridge.api('/comments'); } catch (_) { return; } finally { refreshing = false; }
      if (pid !== bridge.pid()) return;
      const next = r.comments || [];
      const changed = loadedFor !== pid || JSON.stringify(next) !== JSON.stringify(list);
      if (loadedFor === pid) for (const c of next) {
        const was = list.find((o) => o.number === c.number);
        const last = c.replies[c.replies.length - 1];
        if (was && c.replies.length > was.replies.length && last.author !== 'user') bridge.toast(`${last.author} answered comment #${c.number}`);
      }
      loadedFor = pid;
      list = next;
      if (changed || force) { draw(force); if (bridge.talked) bridge.talked(); }
      drawChats();
    }

    const isDocked = () => !!(docked && bridge.dock && bridge.dock.isConnected);

    function toggle(on) {
      const next = Boolean(on);
      if (next) {
        if (drawCtl && drawCtl.busy()) drawCtl.close(true);
        if (isDocked()) {
          panel.classList.remove('cmPop');
          if (panel.parentNode !== bridge.dock) bridge.dock.append(panel);
          if (bridge.shell && bridge.shell.classList.contains('inDesign') && !bridge.shell.classList.contains('cmFloat') && !bridge.shell.classList.contains('info')) {
            const ib = document.getElementById('mdInfoB');
            if (ib) ib.click();
          }
        } else {
          if (panel.parentNode !== bridge.host) bridge.host.append(panel);
          if (bridge.dock) panel.classList.add('cmPop');
        }
      } else {
        panel.classList.remove('cmPop');
        if (isDocked() && panel.parentNode !== bridge.dock) bridge.dock.append(panel);
      }
      const changed = open !== next;
      open = next;
      panel.hidden = !next;
      button.classList.toggle('on', next);
      button.setAttribute('aria-expanded', String(next));
      if (changed) notify();
    }

    function openComposer() {
      toggle(true);
      if (isDocked() && bridge.shell && bridge.shell.classList.contains('inDesign')) bridge.shell.classList.add('writing');
      setTarget(bridge.pick());
      drawChats();
      text.focus();
    }

    button.onclick = () => (open && !isDocked() ? toggle(false) : openComposer());
    close.onclick = () => toggle(false);
    send.onclick = submit;
    text.onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) submit(); };
    addEventListener('keydown', (e) => {
      if (e.defaultPrevented || e.key !== 'Escape') return;
      if (drawCtl && drawCtl.busy()) return;
      if (open && !isDocked()) {
        e.preventDefault();
        toggle(false);
        if (button.isConnected && button.offsetParent) button.focus();
      }
    });

    let lastPinKey = '';
    (function frame() {
      requestAnimationFrame(frame);
      if (document.hidden || !pins.childElementCount || !pins.offsetParent) return;
      const vp = bridge.vp();
      if (!vp || !vp.camera || !vp.renderer) return;
      const dom = vp.renderer.domElement;
      const cw = dom.clientWidth; const ch = dom.clientHeight;
      if (!cw || !ch) return;
      const me = vp.camera.matrixWorldInverse.elements; const pe = vp.camera.projectionMatrix.elements;
      const hid = vp._userHiddenSet ? vp._userHiddenSet.size : 0;
      const anim = vp.replayPlaying || (vp.replaySteps && vp.replaySteps.length > 0) ? `${vp.replayStepIdx}:${(vp.replayProgress || 0).toFixed(3)}` : '';
      const key = `${pinsRev}|${cw}|${ch}|${vp.explodeFrac || 0}|${hid}|${anim}|${me[0].toFixed(4)},${me[5].toFixed(4)},${me[10].toFixed(4)},${me[12].toFixed(3)},${me[13].toFixed(3)},${me[14].toFixed(3)}|${pe[0].toFixed(4)},${pe[5].toFixed(4)},${pe[8].toFixed(4)},${pe[9].toFixed(4)}`;
      if (key === lastPinKey && !vp.replayPlaying) return;
      lastPinKey = key;
      const recMap = new Map();
      for (const r of vp._bodyRecords || []) if (!r.isPrevGhost) recMap.set(r.name, r);
      for (const p of pins.children) {
        const at = onScreen(p._anchor, recMap, cw, ch);
        p.style.display = at ? '' : 'none';
        if (at) p.style.transform = `translate3d(${at[0] - 11}px,${at[1] - 32}px,0)`;
      }
    })();
    if (!snap) setInterval(() => { if (!document.hidden) refresh(); }, 3000);
    draw();
    refresh();

    return {
      list: () => list,
      act,
      closeDraw: () => { if (drawCtl) drawCtl.close(true); },
      /** Send a comment about a finding somewhere else on the page. */
      say: async (words, about, body) => {
        await bridge.drawn();
        const a = anchorNow(body ? { body } : null);
        a.about = about;
        const r = await bridge.api('/comments', { text: words, anchor: a, picture: picture(a), target_chat: to.value });
        active = r.comment.number;
        await refresh(true);
        bridge.toast(`Sent to the AI as comment #${active}`);
      },
      open: openComposer,
      close: () => { if (!isDocked()) toggle(false); },
      isOpen: () => open,
      onChange,
      /** The page showed or hid the panel itself. */
      dock: (on) => {
        docked = Boolean(on);
        if (docked && bridge.dock) {
          panel.classList.remove('cmPop');
          if (panel.parentNode !== bridge.dock) bridge.dock.append(panel);
          const changed = !open;
          open = true;
          panel.hidden = false;
          button.classList.toggle('on', true);
          button.setAttribute('aria-expanded', 'true');
          setTarget(bridge.pick());
          drawChats();
          if (changed) notify();
        } else {
          const changed = open;
          open = false;
          panel.hidden = true;
          panel.classList.remove('cmPop');
          button.classList.toggle('on', false);
          button.setAttribute('aria-expanded', 'false');
          if (changed) notify();
        }
      },
      picked: (p) => { if (open) setTarget(p); },
      project: () => { if (drawCtl) drawCtl.close(true); if (!isDocked() && open) toggle(false); list = []; active = null; loadedFor = null; lastPinKey = ''; setTarget(null); draw(true); refresh(); },
      write: (t) => { openComposer(); if (t) text.value = t; },
    };
  }

  window.__VERIMENT_COMMENTS__ = { init };
})();
