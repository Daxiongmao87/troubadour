/* Minimal safe markdown: text -> DOM fragment. Builds only createElement/
   textContent nodes; never innerHTML, so raw HTML renders as literal text.
   Supports fenced code blocks, inline code, bold, italic, http(s) links,
   - and 1. lists, #..### headings. Plain text passes through unchanged. */

function mdInline(text, out) {
  const re = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.appendChild(document.createTextNode(text.slice(last, m.index)));
    if (m[1] !== undefined) {
      const n = document.createElement('code'); n.textContent = m[1]; out.appendChild(n);
    } else if (m[2] !== undefined) {
      const n = document.createElement('strong'); n.textContent = m[2]; out.appendChild(n);
    } else if (m[3] !== undefined) {
      const n = document.createElement('em'); n.textContent = m[3]; out.appendChild(n);
    } else {
      const n = document.createElement('a');
      n.href = m[5]; n.rel = 'noopener noreferrer'; n.textContent = m[4];
      out.appendChild(n);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.appendChild(document.createTextNode(text.slice(last)));
  return out;
}

function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  const s = String(text || '');
  if (!s) return frag;
  const lines = s.split('\n');
  let i = 0;
  let para = [];
  const flush = () => {
    if (!para.length) return;
    const p = document.createElement('p');
    p.className = 'md__p';
    mdInline(para.join('\n'), p);
    frag.appendChild(p);
    para = [];
  };
  while (i < lines.length) {
    const line = lines[i];
    if (line.trimStart().startsWith('```')) {
      flush();
      i++;
      const code = [];
      while (i < lines.length && !lines[i].trimStart().startsWith('```')) {
        code.push(lines[i]); i++;
      }
      i++;
      const pre = document.createElement('pre');
      pre.className = 'codeblock';
      const c = document.createElement('code');
      c.textContent = code.join('\n');
      pre.appendChild(c);
      frag.appendChild(pre);
      continue;
    }
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h) {
      flush();
      const n = document.createElement('h' + (h[1].length + 2));
      n.className = 'md__h';
      mdInline(h[2], n);
      frag.appendChild(n);
      i++;
      continue;
    }
    if (line.match(/^\s*(?:[-*]|\d+\.)\s+/)) {
      flush();
      const ordered = /^\s*\d+\./.test(line);
      const list = document.createElement(ordered ? 'ol' : 'ul');
      list.className = 'md__list';
      while (i < lines.length) {
        const m2 = lines[i].match(/^\s*(?:[-*]|\d+\.)\s+(.*)$/);
        if (!m2 || (/^\s*\d+\./.test(lines[i]) !== ordered)) break;
        const item = document.createElement('li');
        mdInline(m2[1], item);
        list.appendChild(item);
        i++;
      }
      frag.appendChild(list);
      continue;
    }
    if (!line.trim()) { flush(); i++; continue; }
    para.push(line.trim());
    i++;
  }
  flush();
  if (!frag.childNodes.length) frag.appendChild(document.createTextNode(s));
  return frag;
}
