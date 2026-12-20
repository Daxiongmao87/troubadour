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

/* Typed clickable entity references (#Project_8, #Chat_405, #project:8, #chat:405).
   Built strictly with createElement/textContent (zero innerHTML), batch-resolved
   against the signed-in account via POST /api/refs/resolve, cached in state.refCache. */
let entityRefTimer = 0;

function makeEntityRefLink(kind, id, text, info) {
  const target = kind === 'project' ? `projects/${id}` : `chat/${id}`;
  const a = document.createElement('a');
  a.className = 'entity-ref entity-ref--resolved';
  a.href = `#${target}`;
  a.dataset.refKind = kind;
  a.dataset.refId = String(id);
  a.textContent = text;
  const label = info && info.title
    ? `Open ${kind}: ${info.title}` : `Open ${kind} ${id}`;
  a.title = label;
  a.setAttribute('aria-label', label);
  a.addEventListener('click', (e) => {
    e.preventDefault();
    if (typeof applyDeepLink === 'function') applyDeepLink(target);
  });
  return a;
}

function makeEntityRefNode(kind, id, rawText) {
  const key = `${kind}:${id}`;
  const cache = (typeof state === 'object' && state && state.refCache) ? state.refCache : null;
  if (cache && Object.prototype.hasOwnProperty.call(cache, key)) {
    const cached = cache[key];
    if (cached) return makeEntityRefLink(kind, id, rawText, cached);
    const miss = document.createElement('span');
    miss.className = 'entity-ref entity-ref--missing';
    miss.dataset.refKind = kind;
    miss.dataset.refId = String(id);
    miss.title = 'Unavailable or not found';
    miss.textContent = rawText;
    return miss;
  }
  const span = document.createElement('span');
  span.className = 'entity-ref entity-ref--pending';
  span.dataset.refKind = kind;
  span.dataset.refId = String(id);
  span.textContent = rawText;
  scheduleEntityRefHydration();
  return span;
}

function scheduleEntityRefHydration() {
  if (entityRefTimer || typeof requestAnimationFrame !== 'function') return;
  entityRefTimer = requestAnimationFrame(() => {
    entityRefTimer = 0;
    hydrateEntityRefs();
  });
}

function hydrateEntityRefs() {
  if (typeof document === 'undefined' || typeof api !== 'function') return;
  if (typeof state === 'object' && state && !state.user) return;
  const nodes = [...document.querySelectorAll('.entity-ref--pending')];
  if (!nodes.length) return;
  const cache = (typeof state === 'object' && state && state.refCache) ? state.refCache : {};
  const needed = new Map();
  const applyCached = (elNode) => {
    const kind = elNode.dataset.refKind;
    const id = Number(elNode.dataset.refId);
    const key = `${kind}:${id}`;
    if (!Object.prototype.hasOwnProperty.call(cache, key)) return false;
    const info = cache[key];
    if (info) {
      elNode.replaceWith(makeEntityRefLink(kind, id, elNode.textContent || '', info));
    } else {
      elNode.classList.remove('entity-ref--pending');
      elNode.classList.add('entity-ref--missing');
      elNode.title = 'Unavailable or not found';
    }
    return true;
  };
  const waiting = [];
  for (const node of nodes) {
    if (applyCached(node)) continue;
    const kind = node.dataset.refKind;
    const id = Number(node.dataset.refId);
    if (!kind || !Number.isSafeInteger(id) || id <= 0) continue;
    const key = `${kind}:${id}`;
    if (!needed.has(key)) needed.set(key, { kind, id });
    waiting.push(node);
  }
  if (!needed.size) return;
  const batch = [...needed.values()].slice(0, 48);
  api('/api/refs/resolve', { body: { refs: batch } }).then((res) => {
    const items = (res && res.items) || {};
    for (const ref of batch) {
      const key = `${ref.kind}:${ref.id}`;
      cache[key] = items[key] || null;
    }
    for (const node of waiting) {
      if (node.isConnected) applyCached(node);
    }
  }).catch(() => { /* offline or logged out: stay inert */ });
}

function mdInline(text, out) {
  // Explicit [text](url) is preferred over a bare URL at the same position, so
  // the bare-URL branch only fires where no link exists; typed entity refs
  // (#Project_N, #Chat_N, #project:N, #chat:N) never match inside code/URLs.
  const re = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|https?:\/\/[^\s<>]+|(?:^|([^\w/#]))(#(project|chat)[_:]([1-9]\d*))\b/gi;
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.appendChild(document.createTextNode(text.slice(last, m.index)));
    if (m[1] !== undefined) {
      const n = document.createElement('code'); n.textContent = m[1]; out.appendChild(n);
    } else if (m[2] !== undefined) {
      const n = document.createElement('strong');
      mdInline(m[2], n);
      out.appendChild(n);
    } else if (m[3] !== undefined) {
      const n = document.createElement('em');
      mdInline(m[3], n);
      out.appendChild(n);
    } else if (m[4] !== undefined) {
      out.appendChild(anchors(m[5], m[4]));
    } else if (m[7] !== undefined) {
      if (m[6]) out.appendChild(document.createTextNode(m[6]));
      out.appendChild(makeEntityRefNode(m[8].toLowerCase(), Number(m[9]), m[7]));
    } else {
      // Bare URL (gh #28): autolink text that starts with http(s)://,
      // keeping stripped trailing sentence punctuation as plain text.
      const { url, tail } = splitUrlTail(m[0]);
      if (url && /^https?:\/\/.+/.test(url)) out.appendChild(anchors(url, url));
      else out.appendChild(document.createTextNode(url));
      if (tail) out.appendChild(document.createTextNode(tail));
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.appendChild(document.createTextNode(text.slice(last)));
  return out;
}

/* Linkify [label](https://...), bare http(s):// URLs, and typed entity refs
   inside structured text (cards, notices, captions) without markdown emphasis. */
function linkifyText(text, out) {
  const target = out || document.createDocumentFragment();
  const s = String(text ?? '');
  const re = /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|https?:\/\/[^\s<>]+|(?:^|([^\w/#]))(#(project|chat)[_:]([1-9]\d*))\b/gi;
  let last = 0;
  let m;
  while ((m = re.exec(s))) {
    if (m.index > last) target.appendChild(document.createTextNode(s.slice(last, m.index)));
    if (m[1] !== undefined) {
      target.appendChild(anchors(m[2], m[1]));
    } else if (m[4] !== undefined) {
      if (m[3]) target.appendChild(document.createTextNode(m[3]));
      target.appendChild(makeEntityRefNode(m[5].toLowerCase(), Number(m[6]), m[4]));
    } else {
      const { url, tail } = splitUrlTail(m[0]);
      if (url && /^https?:\/\/.+/.test(url)) target.appendChild(anchors(url, url));
      else target.appendChild(document.createTextNode(url));
      if (tail) target.appendChild(document.createTextNode(tail));
    }
    last = m.index + m[0].length;
  }
  if (last < s.length) target.appendChild(document.createTextNode(s.slice(last)));
  return target;
}

/* gh #28: build a link that opens in a new tab and never trusts the opener. */
function anchors(href, text) {
  const a = document.createElement('a');
  a.href = href;
  a.rel = 'noopener noreferrer';
  a.target = '_blank';
  a.textContent = text;
  return a;
}

/* Split trailing sentence punctuation and unbalanced closing brackets off a
   bare URL so "(https://example.com/a_(b))." keeps "https://example.com/a_(b)"
   as the href and preserves ")." as text after the link. */
function splitUrlTail(raw) {
  let url = String(raw || '');
  let tail = '';
  while (url.length) {
    const ch = url[url.length - 1];
    if (/[.,;:!?'"<>]/.test(ch)) {
      tail = ch + tail;
      url = url.slice(0, -1);
      continue;
    }
    const open = ch === ')' ? '(' : ch === ']' ? '[' : ch === '}' ? '{' : '';
    if (open) {
      let depth = 0;
      for (let i = 0; i < url.length; i += 1) {
        if (url[i] === open) depth += 1;
        else if (url[i] === ch) depth -= 1;
      }
      if (depth < 0) {
        tail = ch + tail;
        url = url.slice(0, -1);
        continue;
      }
    }
    break;
  }
  return { url, tail };
}

function cleanUrl(url) {
  return splitUrlTail(url).url;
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
  header.forEach((c) => { const th = document.createElement('th'); mdInline(c, th); htr.appendChild(th); });
  thead.appendChild(htr);
  table.appendChild(thead);
  const tbody = document.createElement('tbody');
  rows.forEach((r) => {
    const tr = document.createElement('tr');
    r.forEach((c) => { const td = document.createElement('td'); mdInline(c, td); tr.appendChild(td); });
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
const copyFeedback = new WeakMap();

function copyBlock(text, btn) {
  const setFeedback = (label) => {
    clearTimeout(copyFeedback.get(btn));
    btn.textContent = label;
    copyFeedback.delete(btn);
    if (label === 'Copied') {
      copyFeedback.set(btn, setTimeout(() => {
        btn.textContent = 'Copy';
        copyFeedback.delete(btn);
      }, 1000));
    }
  };
  const done = () => setFeedback('Copied');
  const fail = () => setFeedback('Failed');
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
    try { document.execCommand('copy') ? done() : fail(); }
    catch (e) { fail(); }
    finally { ta.remove(); }
  }
}

function makeCodeBlock(code) {
  /* The copy action stays outside the scrollable code. */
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
  wrap.append(btn, pre);
  return wrap;
}

function renderBlockquote(lines, i) {
  const bq = document.createElement('blockquote');
  bq.className = 'md__bq';
  while (i < lines.length && lines[i].trimStart().startsWith('>')) {
    const p = document.createElement('p');
    p.className = 'md__p';
    mdInline(lines[i].trimStart().slice(1).trimStart(), p);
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

if (typeof module !== 'undefined' && typeof module.exports !== 'undefined') module.exports = { renderMarkdown, mdInline, linkifyText, cleanUrl, copyBlock };
