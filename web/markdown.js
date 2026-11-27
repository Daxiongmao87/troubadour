/* Minimal safe markdown: text -> DOM fragment.
   Builds only createElement/textContent nodes; never innerHTML, so raw HTML
   renders as literal text (the sanitizer contract). Covers fenced code blocks
   with a copy button, inline code, bold, italic, bare and linked http(s) URLs,
   blockquotes, comparison tables, 1/2-level ordered+unordered lists (with
   nesting), #..### headings. Plain text passes through unchanged.

   Rendered structure (all under a .bubble .b_body by the caller):
     p.md__p        paragraph
     pre.codeblock  fenced code + button.codeblock__copy
     blockquote.md__bq  blockquote
     table.md__tbl  comparison table (thead/tbody)
     ul.md__list / ol.md__list  lists (nested lists are ul/ol inside li)
     h3..h4.md__h   headings */

function mdInline(text, out) {
  // Explicit [text](url) is preferred over a bare URL at the same position, so
  // the bare-URL branch (last alternation) only fires where no link exists.
  const re = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|https?:\/\/[^\s<)]+/g;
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
    } else if (m[4] !== undefined) {
      out.appendChild(anchors(m[5], m[4]));
    } else {
      // Bare URL (gh #28): autolink text that starts with http(s)://.
      // The alternation is uncaptured, so the URL is the whole match.
      out.appendChild(anchors(cleanUrl(m[0]), cleanUrl(m[0])));
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.appendChild(document.createTextNode(text.slice(last)));
  return out;
}

/* gh #28: build a link that opens in a new tab and never trusts the opener.
   Trailing sentence punctuation (.,) is stripped so "see https://x." does not
   become href="https://x.". */
function anchors(href, text) {
  const a = document.createElement('a');
  a.href = href;
  a.rel = 'noopener noreferrer';
  a.target = '_blank';
  a.textContent = text;
  return a;
}

/* Strip one trailing . or , so a URL at the end of a sentence keeps a good href. */
function cleanUrl(url) {
  return url.replace(/[.,]+$/, '');
}

/* Leading-whitespace-column count (space or tab = one column), the same
   run the renderMarkdown gate's `^\s*` matched before entering renderList.
   Both sides must measure identically: the gate proves a marker sits at
   the end of this run and renderList slices the line here, so any other
   measure lands past the marker and the list branch never advances. */
function indentOf(line) {
  return /^\s*/.exec(line)[0].length;
}

/* Does `line`, once its first `indent` columns are removed, start a list item? */
function isListItem(line, indent) {
  if (indentOf(line) < indent) return false;
  return /^(?:[-*]|\d+\.)\s/.test(line.slice(indent));
}

function splitRow(line) {
  let t = line.trim();
  if (t.startsWith('|')) t = t.slice(1);
  if (t.endsWith('|')) t = t.slice(0, -1);
  return t.split('|').map((c) => c.trim());
}

/* A separator row like `|---|---|` or `| :-- |--: |` (alignment optional). */
function isSepRow(line) {
  const parts = splitRow(line);
  if (!parts.length) return false;
  return parts.every((p) => /^:?-{3,}:?$/.test(p) && p.includes('-'));
}

function renderTable(lines, i) {
  const header = splitRow(lines[i]);
  let j = i + 2; // skip header + separator
  const rows = [];
  while (j < lines.length && lines[j].trimStart().startsWith('|') && !isSepRow(lines[j])) {
    rows.push(splitRow(lines[j]));
    j++;
  }
  const table = document.createElement('table');
  table.className = 'md__tbl';
  const thead = document.createElement('thead');
  const htr = document.createElement('tr');
  header.forEach((c) => { const th = document.createElement('th'); th.textContent = c; htr.appendChild(th); });
  thead.appendChild(htr);
  table.appendChild(thead);
  const tbody = document.createElement('tbody');
  rows.forEach((r) => {
    const tr = document.createElement('tr');
    r.forEach((c) => { const td = document.createElement('td'); td.textContent = c; tr.appendChild(td); });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  return { list: table, i: j };
}

/* Render a list at `indent` columns. Recurses for nested lists, so two (or
   more) levels of nesting render as a list inside a list item. Returns the new
   line index so the caller continues after the whole list block. */
function renderList(lines, i, indent) {
  const ordered = /^\d+\./.test(lines[i].slice(indent).trimStart());
  const list = document.createElement(ordered ? 'ol' : 'ul');
  list.className = 'md__list';
  while (i < lines.length) {
    const ind = indentOf(lines[i]);
    if (ind < indent) break;          // dedented out of this list
    if (ind > indent) { i++; continue; } // stray deeper line
    const m = lines[i].slice(indent).match(/^(?:[-*]|\d+\.)\s+(.*)$/);
    if (!m || /^[-*]\./.test(lines[i].slice(indent).trimStart())) break; // not our marker
    const li = document.createElement('li');
    mdInline(m[1], li);
    i++;
    // Nested list: deeper lines that are list items belong inside this <li>.
    while (i < lines.length) {
      const ind2 = indentOf(lines[i]);
      if (!lines[i].trim()) { // blank: keep scanning for a further nested item
        let k = i + 1;
        while (k < lines.length && !lines[k].trim()) k++;
        if (k >= lines.length || !isListItem(lines[k], indentOf(lines[k])) || indentOf(lines[k]) <= indent) break;
        i = k;
        continue;
      }
      if (ind2 > indent && isListItem(lines[i], ind2)) {
        const nested = renderList(lines, i, ind2);
        li.append(nested.list);
        i = nested.i;
      } else break;
    }
    list.append(li);
  }
  return { list, i };
}

/* Copy a code block to the clipboard; falls back to execCommand on insecure
   contexts (e.g. plain http) where navigator.clipboard is unavailable. */
function copyBlock(text, btn) {
  const done = () => {
    btn.textContent = 'Copied';
    setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
  };
  const fail = () => { btn.textContent = 'Failed'; };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, fail);
  } else {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); } catch (e) { fail(); }
    document.body.removeChild(ta);
  }
}

function makeCodeBlock(code) {
  /* wrapper > pre.codeblock + button: the Copy button is positioned on
     the WRAPPER, so a long line scrolling inside the pre never carries it
     off-screen or lets it sit on top of the code. */
  const wrap = document.createElement('div');
  wrap.className = 'codeblock-wrap';
  const pre = document.createElement('pre');
  pre.className = 'codeblock';
  const c = document.createElement('code');
  c.textContent = code.join('\n');
  pre.appendChild(c);
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'codeblock__copy';
  btn.textContent = 'Copy';
  btn.addEventListener('click', () => copyBlock(c.textContent, btn));
  wrap.append(pre, btn);
  return wrap;
}

function renderBlockquote(lines, i) {
  const bq = document.createElement('blockquote');
  bq.className = 'md__bq';
  while (i < lines.length && lines[i].trimStart().startsWith('>')) {
    const p = document.createElement('p');
    p.className = 'md__p';
    p.textContent = lines[i].trimStart().slice(1).trimStart();
    bq.appendChild(p);
    i++;
  }
  return { list: bq, i };
}

function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  const s = String(text || '');
  if (!s) return frag;
  const lines = s.split('\n');
  const len = lines.length;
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
  const blank = () => { flush(); i++; };
  while (i < len) {
    const line = lines[i];
    if (line.trimStart().startsWith('```')) {
      flush();
      i++;
      const code = [];
      while (i < len && !lines[i].trimStart().startsWith('```')) {
        code.push(lines[i]); i++;
      }
      i++; // closing fence (may be missing; loop then stops at end)
      frag.appendChild(makeCodeBlock(code));
      continue;
    }
    // Table: a `|...|` row followed by a separator row.
    if (line.trimStart().startsWith('|') && i + 1 < len && isSepRow(lines[i + 1])) {
      flush();
      const res = renderTable(lines, i);
      frag.appendChild(res.list);
      i = res.i;
      continue;
    }
    if (line.trimStart().startsWith('>')) {
      flush();
      const res = renderBlockquote(lines, i);
      frag.appendChild(res.list);
      i = res.i;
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
      const res = renderList(lines, i, indentOf(line));
      frag.appendChild(res.list);
      i = res.i;
      continue;
    }
    if (!line.trim()) { blank(); continue; }
    para.push(line.trim());
    i++;
  }
  flush();
  if (!frag.childNodes.length) frag.appendChild(document.createTextNode(s));
  return frag;
}

if (typeof module !== 'undefined' && typeof module.exports !== 'undefined') module.exports = { renderMarkdown, mdInline, copyBlock };
