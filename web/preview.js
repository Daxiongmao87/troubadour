/* Troubadour SPA - Workspace artifact path detection, expandable thumbnails,
   and unified in-app file previewer (images, sandboxed HTML/SVG, PDF, audio,
   video, rendered Markdown, CSV/TSV tables, pretty JSON, code/text).
   Classic script in index.html; shares global scope with core.js & markdown.js. */
'use strict';

const PREVIEW_TEXT_CAP = 262144;
const PREVIEW_CSV_MAX_ROWS = 500;

const KIND_META = {
  image:    { badge: 'IMG',   label: 'Image',    glyph: '🖼' },
  html:     { badge: 'HTML',  label: 'HTML',     glyph: '🌐' },
  svg:      { badge: 'SVG',   label: 'SVG',      glyph: '◈' },
  pdf:      { badge: 'PDF',   label: 'PDF',      glyph: '📄' },
  audio:    { badge: 'AUDIO', label: 'Audio',    glyph: '♪' },
  video:    { badge: 'VIDEO', label: 'Video',    glyph: '▶' },
  markdown: { badge: 'MD',    label: 'Markdown', glyph: '¶' },
  table:    { badge: 'CSV',   label: 'Table',    glyph: '▦' },
  json:     { badge: 'JSON',  label: 'JSON',     glyph: '{}' },
  text:     { badge: 'TEXT',  label: 'Text',     glyph: '≡' },
  file:     { badge: 'FILE',  label: 'File',     glyph: '📦' },
};

/* gh #47: the http(s) links the chat renders, found the way markdown.js
   finds them: a Markdown link destination (to its first ")"), or a bare URL
   up to the next space, quote, angle bracket or table pipe. Mirrors
   _URL_SPAN_RE in server/file_preview.py. */
const URL_SPAN_RE = /\[[^\]\n]+\]\((https?:\/\/[^\s)]+)\)|https?:\/\/[^\s<>"'`|]+/gi;

/* Blank the URL itself (same length, so match offsets keep their order)
   before looking for workspace paths in what is left. A Markdown link keeps
   its label (minus any URL in it); a bare URL keeps the trailing punctuation
   and unbalanced brackets that splitUrlTail (markdown.js) also leaves
   outside the link. */
function maskUrlSpans(s) {
  return s.replace(URL_SPAN_RE, (m, dest) => {
    if (dest !== undefined) {
      const at = m.length - 1 - dest.length;
      return maskUrlSpans(m.slice(0, at)) + ' '.repeat(dest.length) + ')';
    }
    const { url, tail } = splitUrlTail(m);
    return ' '.repeat(url.length) + tail;
  });
}

/* Extract candidate sandbox workspace paths from assistant prose or card specs.
   Only paths inside the sandbox workspace prefixes are probed; the server
   verifies existence and owner jailing before anything is rendered. A path
   that sits inside an http(s) URL (bare or a Markdown link destination) is
   part of that link and is never probed. */
function extractWorkspacePaths(text) {
  const s = maskUrlSpans(String(text || ''));
  if (!s.trim()) return [];
  const hits = [];
  const collect = (raw, idx) => {
    const p = String(raw || '').trim().replace(/[.,;:!?)'"`>\]]+$/g, '');
    if (!p || p.endsWith('/') || p.includes('..')) return;
    hits.push({ idx, p });
  };
  const absRe = /(?:\/home\/guest\/workspace\/|\/config\/workspace\/|\/workspace\/)[^\s"'`<>()[\]{}|;,]+/g;
  let m;
  while ((m = absRe.exec(s))) collect(m[0], m.index);
  const relRe = /(?:^|[\s(`"'\[])(?:\.\/)?((?:workspace|artifacts)\/[^\s"'`<>()[\]{}|;,]+)/g;
  while ((m = relRe.exec(s))) collect(m[1], m.index);
  hits.sort((a, b) => a.idx - b.idx);
  const found = [];
  const seen = new Set();
  for (const h of hits) {
    if (!seen.has(h.p)) {
      seen.add(h.p);
      found.push(h.p);
    }
  }
  return found.slice(0, 24);
}

/* Walk any nested strings in a card spec + meta so workspace paths cited in
   cards also get verified expandable thumbnails. */
function extractCardStrings(spec, meta) {
  const chunks = [];
  const walk = (v) => {
    if (typeof v === 'string') chunks.push(v);
    else if (Array.isArray(v)) v.forEach(walk);
    else if (v && typeof v === 'object') Object.values(v).forEach(walk);
  };
  walk(spec);
  walk(meta);
  return chunks.join('\n');
}

function previewKindFrom(name, mime) {
  const m = String(mime || '').toLowerCase();
  const ext = (String(name || '').split('.').pop() || '').toLowerCase();
  if (m === 'image/svg+xml' || ext === 'svg') return 'svg';
  if (m.startsWith('image/')) return 'image';
  if (m.startsWith('text/html') || ext === 'html' || ext === 'htm') return 'html';
  if (m === 'application/pdf' || ext === 'pdf') return 'pdf';
  if (m.startsWith('audio/')) return 'audio';
  if (m.startsWith('video/')) return 'video';
  if (m.startsWith('text/markdown') || ext === 'md' || ext === 'markdown') return 'markdown';
  if (m.startsWith('text/csv') || m.startsWith('text/tab-separated-values')
      || ext === 'csv' || ext === 'tsv') return 'table';
  if (m.startsWith('application/json') || ext === 'json' || ext === 'jsonl') return 'json';
  if (m.startsWith('text/')) return 'text';
  return 'file';
}

/* RFC 4180-compatible CSV/TSV parser (dependency-free, bounded rows). */
function parseDelimited(text, delim) {
  const rows = [];
  let row = [];
  let cell = '';
  let inQ = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inQ) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i += 1; }
      else if (ch === '"') inQ = false;
      else cell += ch;
    } else if (ch === '"') {
      inQ = true;
    } else if (ch === delim) {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i += 1;
      row.push(cell);
      if (row.some((c) => c.length > 0)) rows.push(row);
      row = [];
      cell = '';
      if (rows.length > PREVIEW_CSV_MAX_ROWS + 1) break;
    } else {
      cell += ch;
    }
  }
  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    if (row.some((c) => c.length > 0)) rows.push(row);
  }
  return rows;
}

function buildFileCard(item) {
  const meta = KIND_META[item.kind] || KIND_META.file;
  const badgeText = (item.ext && item.ext.length <= 5)
    ? item.ext.toUpperCase() : meta.badge;
  const card = el('div', `file-card file-card--${item.kind}`);
  card.setAttribute('role', 'button');
  card.tabIndex = 0;
  card.title = item.rel_path || item.name;
  card.setAttribute('aria-label', `Preview ${item.name}`);

  const thumb = el('div', 'file-card__thumb');
  if (item.kind === 'image') {
    const img = document.createElement('img');
    img.src = item.preview_url;
    img.alt = item.name;
    img.loading = 'lazy';
    thumb.appendChild(img);
  } else {
    const tile = el('div', 'file-card__tile');
    tile.append(
      el('span', 'file-card__glyph', meta.glyph),
      el('span', 'file-card__badge', badgeText));
    thumb.appendChild(tile);
  }
  thumb.appendChild(el('span', 'file-card__pill',
    item.kind === 'file' ? 'Info' : 'Preview'));
  card.appendChild(thumb);

  const foot = el('div', 'file-card__foot');
  const info = el('div', 'file-card__info');
  info.append(
    el('div', 'file-card__name', item.name),
    el('div', 'file-card__sub', `${meta.label} · ${fmtSize(item.size | 0)}`));
  const dl = el('a', 'file-card__dl', '⬇');
  dl.href = item.download_url;
  dl.setAttribute('download', item.name);
  dl.title = `Download ${item.name}`;
  dl.setAttribute('aria-label', `Download ${item.name}`);
  dl.addEventListener('click', (e) => e.stopPropagation());
  foot.append(info, dl);
  card.appendChild(foot);

  const open = () => openFilePreview(item);
  card.addEventListener('click', open);
  card.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); }
  });
  return card;
}

/* Probe referenced workspace paths for one rendered bubble or card and attach
   a clean thumbnail strip only for files that actually exist on the server. */
function hydrateFilePreviews(container, text, existingNames) {
  if (!container || !state.user) return;
  const paths = extractWorkspacePaths(text);
  if (!paths.length) return;
  const skip = new Set((existingNames || []).map((n) => String(n || '').toLowerCase()));
  api('/api/files/resolve', { body: { paths } }).then((res) => {
    if (!container.isConnected) return;
    const items = (res && Array.isArray(res.items) ? res.items : [])
      .filter((it) => !skip.has(String(it.name || '').toLowerCase()));
    if (!items.length) return;
    if (container.querySelector('.file-strip')) return;
    const strip = el('div', 'file-strip');
    items.forEach((it) => strip.appendChild(buildFileCard(it)));
    const meta = container.querySelector(':scope > .b__meta, :scope > .card__meta');
    if (meta) container.insertBefore(strip, meta);
    else container.appendChild(strip);
  }).catch(() => { /* offline or logged out: stay quiet */ });
}

/* Unified in-app preview modal across chat thumbnails, attachments, and Library. */
function openFilePreview(item) {
  document.querySelectorAll('.overlay.fprev-ov').forEach((o) => o.remove());
  const kind = item.kind || previewKindFrom(item.name, item.mime);
  const meta = KIND_META[kind] || KIND_META.file;
  const badgeText = (item.ext && item.ext.length <= 5)
    ? item.ext.toUpperCase() : meta.badge;

  const ov = el('div', 'overlay fprev-ov');
  const modal = el('div', `modal__card fprev fprev--${kind}`);
  modal.setAttribute('role', 'dialog');

  const head = el('div', 'fprev__head');
  const titleWrap = el('div', 'fprev__titlewrap');
  const badge = el('span', `fprev__badge fprev__badge--${kind}`, badgeText);
  const titles = el('div', 'fprev__titles');
  titles.appendChild(el('h3', 'fprev__title', item.name || 'Preview'));
  const subParts = [meta.label];
  if (Number.isFinite(item.size)) subParts.push(fmtSize(item.size | 0));
  if (item.rel_path) subParts.push(item.rel_path);
  titles.appendChild(el('div', 'fprev__sub', subParts.join(' · ')));
  titleWrap.append(badge, titles);

  const acts = el('div', 'fprev__acts');
  const close = el('button', 'btn btn--sm btn--ghost fprev__close', '✕');
  close.type = 'button';
  close.setAttribute('aria-label', 'Close preview');
  close.onclick = () => ov.remove();

  const dl = el('a', 'btn btn--sm btn--primary fprev__dl', 'Download');
  dl.href = item.download_url || item.preview_url;
  dl.setAttribute('download', item.name || 'file');

  const stage = el('div', 'fprev__stage');

  const fetchText = async () => {
    const res = await fetch(item.download_url || item.preview_url, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const raw = await res.text();
    return {
      text: raw.slice(0, PREVIEW_TEXT_CAP),
      truncated: raw.length > PREVIEW_TEXT_CAP,
      totalChars: raw.length,
    };
  };

  if (kind === 'image') {
    const img = document.createElement('img');
    img.className = 'fprev__img';
    img.src = item.preview_url;
    img.alt = item.name || 'Image';
    stage.appendChild(img);
  } else if (kind === 'html' || kind === 'svg') {
    let mode = 'preview';
    let cachedSrc = null;
    const toggle = el('button', 'btn btn--sm btn--ghost', 'Source');
    toggle.type = 'button';
    const renderMode = async () => {
      stage.textContent = '';
      if (mode === 'preview') {
        toggle.textContent = 'Source';
        const note = el('div', 'fprev__note',
          'Sandboxed preview · scripts disabled');
        const frame = document.createElement('iframe');
        frame.className = `fprev__frame fprev__frame--${kind}`;
        frame.setAttribute('sandbox', '');
        frame.setAttribute('referrerpolicy', 'no-referrer');
        frame.title = item.name || 'Sandboxed preview';
        frame.src = item.preview_url;
        stage.append(note, frame);
      } else {
        toggle.textContent = 'Preview';
        if (cachedSrc === null) {
          stage.appendChild(el('div', 'fprev__loading', 'Loading source…'));
          try { cachedSrc = await fetchText(); }
          catch (err) {
            stage.textContent = '';
            stage.appendChild(el('div', 'fprev__err', `Could not load source: ${err.message}`));
            return;
          }
          stage.textContent = '';
        }
        stage.appendChild(el('pre', 'fprev__code', cachedSrc.text));
      }
    };
    toggle.onclick = () => { mode = mode === 'preview' ? 'source' : 'preview'; renderMode(); };
    acts.appendChild(toggle);
    renderMode();
  } else if (kind === 'pdf') {
    const extOpen = el('a', 'btn btn--sm btn--ghost', 'Open ↗');
    extOpen.href = item.preview_url;
    extOpen.target = '_blank';
    extOpen.rel = 'noopener';
    acts.appendChild(extOpen);
    stage.appendChild(el('div', 'fprev__note',
      'Embedded PDF viewer · use Open ↗ or Download if your browser does not display PDFs inline'));
    const frame = document.createElement('iframe');
    frame.className = 'fprev__frame fprev__frame--pdf';
    frame.title = item.name || 'PDF preview';
    frame.src = item.preview_url;
    stage.appendChild(frame);
  } else if (kind === 'audio') {
    const wrap = el('div', 'fprev__media');
    wrap.append(
      el('div', 'fprev__media-glyph', '♪'),
      el('div', 'fprev__media-name', item.name || 'Audio'));
    const au = document.createElement('audio');
    au.className = 'fprev__audio';
    au.controls = true;
    au.preload = 'metadata';
    au.src = item.preview_url;
    wrap.appendChild(au);
    stage.appendChild(wrap);
  } else if (kind === 'video') {
    const vi = document.createElement('video');
    vi.className = 'fprev__video';
    vi.controls = true;
    vi.preload = 'metadata';
    vi.src = item.preview_url;
    stage.appendChild(vi);
  } else if (kind === 'markdown' || kind === 'table' || kind === 'json' || kind === 'text') {
    stage.appendChild(el('div', 'fprev__loading', 'Loading preview…'));
    fetchText().then(({ text, truncated, totalChars }) => {
      if (!stage.isConnected) return;
      stage.textContent = '';
      const copy = copyBtn('file contents', text);
      acts.insertBefore(copy, dl);
      if (kind === 'markdown') {
        let mode = 'rendered';
        const toggle = el('button', 'btn btn--sm btn--ghost', 'Raw');
        toggle.type = 'button';
        const drawMd = () => {
          stage.textContent = '';
          if (mode === 'rendered') {
            toggle.textContent = 'Raw';
            const doc = el('div', 'fprev__md b__body');
            doc.appendChild(renderMarkdown(text));
            stage.appendChild(doc);
          } else {
            toggle.textContent = 'Rendered';
            stage.appendChild(el('pre', 'fprev__code', text));
          }
          if (truncated) stage.appendChild(el('div', 'fprev__note',
            `Showing first ${fmtSize(PREVIEW_TEXT_CAP)} of ${fmtSize(totalChars)}. Download for the full file.`));
        };
        toggle.onclick = () => { mode = mode === 'rendered' ? 'raw' : 'rendered'; drawMd(); };
        acts.insertBefore(toggle, copy);
        drawMd();
      } else if (kind === 'table') {
        const delim = item.ext === 'tsv' ? '\t' : ',';
        const rows = parseDelimited(text, delim);
        let mode = rows.length ? 'table' : 'raw';
        const toggle = el('button', 'btn btn--sm btn--ghost', 'Raw');
        toggle.type = 'button';
        const drawTbl = () => {
          stage.textContent = '';
          if (mode === 'table' && rows.length) {
            toggle.textContent = 'Raw';
            const wrap = el('div', 'fprev__table');
            const tbl = el('table', 'md__tbl');
            const thead = el('thead');
            const htr = el('tr');
            rows[0].forEach((c) => htr.appendChild(el('th', null, c)));
            thead.appendChild(htr);
            const tbody = el('tbody');
            const bodyRows = rows.slice(1, PREVIEW_CSV_MAX_ROWS + 1);
            bodyRows.forEach((r) => {
              const tr = el('tr');
              rows[0].forEach((_, idx) => {
                const td = el('td');
                linkifyText(r[idx] || '', td);
                tr.appendChild(td);
              });
              tbody.appendChild(tr);
            });
            tbl.append(thead, tbody);
            wrap.appendChild(tbl);
            stage.appendChild(wrap);
            if (rows.length > PREVIEW_CSV_MAX_ROWS + 1 || truncated) {
              stage.appendChild(el('div', 'fprev__note',
                `Showing first ${PREVIEW_CSV_MAX_ROWS} rows. Download for the full file.`));
            }
          } else {
            toggle.textContent = 'Table';
            stage.appendChild(el('pre', 'fprev__code', text));
          }
        };
        if (rows.length) {
          toggle.onclick = () => { mode = mode === 'table' ? 'raw' : 'table'; drawTbl(); };
          acts.insertBefore(toggle, copy);
        }
        drawTbl();
      } else if (kind === 'json') {
        let formatted = text;
        try { formatted = JSON.stringify(JSON.parse(text), null, 2); }
        catch (_e) { /* JSONL or partial JSON: keep raw text */ }
        stage.appendChild(el('pre', 'fprev__code', formatted));
        if (truncated) stage.appendChild(el('div', 'fprev__note',
          `Showing first ${fmtSize(PREVIEW_TEXT_CAP)} of ${fmtSize(totalChars)}. Download for the full file.`));
      } else {
        stage.appendChild(el('pre', 'fprev__code', text));
        if (truncated) stage.appendChild(el('div', 'fprev__note',
          `Showing first ${fmtSize(PREVIEW_TEXT_CAP)} of ${fmtSize(totalChars)}. Download for the full file.`));
      }
    }).catch((err) => {
      if (!stage.isConnected) return;
      stage.textContent = '';
      stage.appendChild(el('div', 'fprev__err', `Could not load preview: ${err.message}`));
    });
  } else {
    const empty = el('div', 'fprev__media');
    empty.append(
      el('div', 'fprev__media-glyph', meta.glyph),
      el('div', 'fprev__media-name', item.name || 'File'),
      el('div', 'fprev__media-sub',
        `${item.mime || 'application/octet-stream'} · ${fmtSize(item.size | 0)} · Use Download to open locally.`));
    stage.appendChild(empty);
  }

  acts.append(dl, close);
  head.append(titleWrap, acts);
  modal.append(head, stage);
  ov.appendChild(modal);
  ov.addEventListener('click', (e) => { if (e.target === ov) ov.remove(); });
  mountModal(ov, modal, item.name || 'File preview', close);
}
