/* Shows a project's Markdown build guide in the workbench. Everything is escaped first, so a guide can't run code. */
(function () {
  'use strict';
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  function inline(raw, imageUrl) {
    const code = [];
    const html = [];
    const stash = (h) => `\u0001${html.push(h) - 1}\u0001`;
    const fmt = (t) => t.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>');
    let s = esc(raw).replace(/`([^`]+)`/g, (_, c) => `\u0000${code.push(c) - 1}\u0000`);
    s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)[^)]*\)/g, (_, alt, src) => {
      const url = imageUrl(src.replace(/&amp;/g, '&'));
      return url && !/^\s*(?:javascript|vbscript|data:(?!image\/))/i.test(url) ? stash(`<img src="${esc(url)}" alt="${alt}" loading="lazy">`) : alt;
    });
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, (_, text, href) => stash(`<a href="${href}" target="_blank" rel="noopener noreferrer">${fmt(text)}</a>`));
    s = s.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
    s = fmt(s);
    s = s.replace(/\u0001(\d+)\u0001/g, (_, i) => html[+i]);
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${code[+i]}</code>`);
  }

  const cells = (line) => line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));

  /** `imageUrl(src)` returns where to load a picture from, or '' to show only its caption. */
  function render(text, imageUrl) {
    const lines = String(text || '').replace(/\r/g, '').split('\n');
    const out = [];
    const lists = []; // open lists: { indent, tag }
    let para = [];
    const t = (s) => inline(s, imageUrl);
    const flush = () => { if (para.length) out.push(`<p>${t(para.join(' '))}</p>`); para = []; };
    const closeLists = (indent = -1) => { while (lists.length && lists[lists.length - 1].indent > indent) out.push(`</li></${lists.pop().tag}>`); };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      let m;
      if (/^\s*```/.test(line)) {
        flush(); closeLists();
        const body = [];
        while (++i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i]);
        out.push(`<pre>${esc(body.join('\n'))}</pre>`);
      } else if ((m = line.match(/^(#{1,6})\s+(.*)/))) {
        flush(); closeLists();
        const h = Math.min(m[1].length, 4);
        out.push(`<h${h}>${t(m[2])}</h${h}>`);
      } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
        flush(); closeLists(); out.push('<hr>');
      } else if (/^\s*\|/.test(line) && /^\s*\|?[\s:|-]+$/.test(lines[i + 1] || '') && (lines[i + 1] || '').includes('-')) {
        flush(); closeLists();
        const head = cells(line).map((c) => `<th>${t(c)}</th>`).join('');
        const rows = [];
        for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(`<tr>${cells(lines[i]).map((c) => `<td>${t(c)}</td>`).join('')}</tr>`);
        i--;
        out.push(`<div class="tw0"><table><thead><tr>${head}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`);
      } else if ((m = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)/))) {
        flush();
        const indent = m[1].length;
        const tag = /\d/.test(m[2]) ? 'ol' : 'ul';
        closeLists(indent);
        const top = lists[lists.length - 1];
        if (top && top.indent === indent && top.tag === tag) out.push('</li><li>');
        else {
          if (top && top.indent === indent) out.push(`</li></${lists.pop().tag}>`);
          lists.push({ indent, tag });
          out.push(tag === 'ol' ? `<ol start="${parseInt(m[2], 10)}"><li>` : '<ul><li>');
        }
        const task = m[3].match(/^\[([ xX])\]\s+(.*)/);
        out.push(task ? `${task[1] === ' ' ? '☐' : '☑'} ${t(task[2])}` : t(m[3]));
      } else if (/^\s*>/.test(line)) {
        flush(); closeLists();
        const q = [];
        for (; i < lines.length && /^\s*>/.test(lines[i]); i++) q.push(lines[i].replace(/^\s*>\s?/, ''));
        i--;
        out.push(`<blockquote>${render(q.join('\n').replace(/^\[!(\w+)\]/, '**$1**'), imageUrl)}</blockquote>`);
      } else if (!line.trim()) {
        flush();
        if (!/^\s+\S/.test(lines[i + 1] || '') && !/^\s*([-*+]|\d+[.)])\s/.test(lines[i + 1] || '')) closeLists();
      } else if (lists.length && /^\s+/.test(line)) out.push(`<br>${t(line.trim())}`);
      else { closeLists(); para.push(line.trim()); }
    }
    flush(); closeLists();
    return out.join('');
  }

  window.__VERIMENT_GUIDE__ = { render };
})();
