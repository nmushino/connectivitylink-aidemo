/* Tiny, dependency-free Markdown -> HTML for chat answers.
 * Model output is UNTRUSTED: everything is HTML-escaped first, then a fixed set of tags is produced.
 * Supports: headings, bold/italic, inline code, fenced code, ul/ol, blockquote, hr, tables, http(s) links.
 */
(function (root) {
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  function inline(raw) {
    const codes = [];
    let s = esc(raw).replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return '\u0000' + (codes.length - 1) + '\u0000'; });
    s = s.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')
         .replace(/__([^_\n]+?)__/g, '<strong>$1</strong>')
         .replace(/(^|[^*\w])\*([^*\s][^*\n]*?)\*(?!\*)/g, '$1<em>$2</em>')
         .replace(/~~([^~\n]+?)~~/g, '<del>$1</del>')
         .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
                  '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => '<code>' + codes[+i] + '</code>');
  }

  const cells = line => line.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  const isSep = line => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes('-');

  function render(md) {
    const lines = String(md).replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];

      let m = line.match(/^\s*```(\w*)\s*$/);
      if (m) {
        const buf = [];
        i++;
        while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) buf.push(lines[i++]);
        i++; // closing fence (or EOF)
        out.push('<pre><code>' + esc(buf.join('\n')) + '</code></pre>');
        continue;
      }
      if (!line.trim()) { i++; continue; }

      if ((m = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/))) {
        const n = Math.min(m[1].length + 1, 6); // chat bubble: # -> h2 ...
        out.push(`<h${n}>${inline(m[2])}</h${n}>`); i++; continue;
      }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }

      if (line.includes('|') && i + 1 < lines.length && isSep(lines[i + 1])) {
        const head = cells(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
        out.push('<table><thead><tr>' + head.map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>' +
          rows.map(r => '<tr>' + r.map(c => `<td>${inline(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
        out.push('<blockquote>' + render(buf.join('\n')) + '</blockquote>');
        continue;
      }

      const li = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
      if ((m = line.match(li))) {
        const ordered = /\d/.test(m[2]);
        const items = [];
        while (i < lines.length) {
          const mm = lines[i].match(li);
          if (mm && /\d/.test(mm[2]) === ordered) {
            items.push([inline(mm[3])]); i++;
          } else if (items.length && lines[i].trim() && /^\s{2,}\S/.test(lines[i]) && !li.test(lines[i])) {
            items[items.length - 1].push(inline(lines[i].trim())); i++;   // continuation line
          } else if (items.length && lines[i].trim() && /^\s{2,}[-*+]\s/.test(lines[i])) {
            items[items.length - 1].push('• ' + inline(lines[i].trim().replace(/^[-*+]\s+/, ''))); i++; // nested bullet, flattened
          } else break;
        }
        const tag = ordered ? 'ol' : 'ul';
        out.push(`<${tag}>` + items.map(p => '<li>' + p.join('<br>') + '</li>').join('') + `</${tag}>`);
        continue;
      }

      const buf = [];
      while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,6}\s|>|([-*+]|\d+[.)])\s)/.test(lines[i]) &&
             !(lines[i].includes('|') && i + 1 < lines.length && isSep(lines[i + 1])) &&
             !/^\s*([-*_])(\s*\1){2,}\s*$/.test(lines[i])) buf.push(lines[i++]);
      if (!buf.length) { buf.push(lines[i++]); }
      out.push('<p>' + buf.map(inline).join('<br>') + '</p>');
    }
    return out.join('');
  }

  root.renderMd = render;
  if (typeof module !== 'undefined' && module.exports) module.exports = { renderMd: render };
})(typeof window !== 'undefined' ? window : globalThis);
