/* Troubadour SPA - Transcript rows: attachments, copy controls, activity groups, the chat bar, renderEvent and the approval card.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* gh #45 + #52: one row of the attachment preview matrix.
   Non-svg images inline lazily, open a lightbox, and carry a
   download anchor (the lightbox too); audio/video get native
   controls plus download; text-ish rows <= 64 KiB expand to a
   fetch-once preview whose summary also carries download; larger
   text, json and pdf keep the icon + name + size + download anchor
   and gain a Preview anchor (browser-tab viewer, inline route);
   svg and other binaries stay download-only - svg preview stays
   refused, same-origin inline svg scripts are XSS against the
   session cookie. Rows ride user_message and assistant_message
   alike. */
function attachRow(strip, a) {
  const mime = a.mime || '';
  const raw = `/api/attachments/${a.id}/raw`;
  if (mime.startsWith('image/') && mime !== 'image/svg+xml') {
    const img = document.createElement('img');
    img.src = `${raw}?inline=1`;
    img.alt = a.name;
    img.loading = 'lazy';
    img.onclick = () => openLightbox(`${raw}?inline=1`, a.name, raw);
    strip.appendChild(img);
    strip.appendChild(dlBtn(a.name, raw));
  } else if (mime.startsWith('audio/')) {
    const au = document.createElement('audio');
    au.controls = true;
    au.src = `${raw}?inline=1`;
    strip.appendChild(au);
    strip.appendChild(dlBtn(a.name, raw));
  } else if (mime.startsWith('video/')) {
    const vi = document.createElement('video');
    vi.controls = true;
    vi.preload = 'metadata';
    vi.src = `${raw}?inline=1`;
    strip.appendChild(vi);
    strip.appendChild(dlBtn(a.name, raw));
  } else if ((mime.startsWith('text/') || mime === 'application/json')
             && (a.size | 0) <= 65536) {
    const det = el('details', 'b__attach__text');
    const sum = el('summary');
    sum.appendChild(document.createTextNode(a.name));
    const b = dlBtn(a.name, raw);
    // The summary's native activation toggles the disclosure; a
    // download click must never be one (issue #52 pin).
    b.onclick = (e) => e.stopPropagation();
    sum.appendChild(b);
    det.appendChild(sum);
    det.ontoggle = () => {
      if (!det.open || det.querySelector('pre')) return;
      fetch(raw).then((r) => r.ok ? r.text() : '')
        .then((txt) => det.appendChild(
          el('pre', null, txt.slice(0, 65536))));
    };
    strip.appendChild(det);
  } else {
    if (mime.startsWith('text/') || mime === 'application/json'
        || mime === 'application/pdf') {
      strip.appendChild(openBtn(a.name, raw));
    }
    const row = el('a', 'b__attach__file');
    row.href = raw;
    row.setAttribute('download', a.name);
    row.appendChild(el('span', 'b__attach__icon',
      mime.startsWith('image/') ? '🖼' : '📄'));
    row.appendChild(document.createTextNode(a.name));
    row.appendChild(el('span', 'b__attach__size', fmtSize(a.size | 0)));
    row.appendChild(el('span', 'b__attach__dl', '⬇'));
    strip.appendChild(row);
  }
}

/* gh #45: full-size image overlay; background click dismisses.
   gh #52: the overlay carries its own download anchor whose click
   must not dismiss the lightbox (stopPropagation). */
function openLightbox(src, name, raw) {
  const box = el('div', 'lightbox');
  const img = document.createElement('img');
  img.src = src;
  img.alt = name;
  box.appendChild(img);
  const b = dlBtn(name, raw);
  b.onclick = (e) => e.stopPropagation();
  box.appendChild(b);
  box.onclick = () => box.remove();
  /* Esc closes it and focus returns to the thumbnail (audit U-2) */
  mountModal(box, box, name || 'Image', b);
}

/* gh #76: a picture the model can no longer see says so in the
   transcript. The server writes its own copy of the turn with
   `attachments: <name> (image not sent this turn)`
   (agentcore/fold.py:_img_window); nothing told the human, so the
   preview looked identical whether or not the pixels were on the
   wire. The client mirrors that rule over what it renders: of the
   human turns carrying a picture, the newest `state.imageTurns`
   ride. Engine rows (gh #42) are not human turns and never carry
   pictures; the svg exclusion is the server's own predicate
   (`_is_image`). The marking is a DOM pass, not a row verdict: a
   live send appends ONE node, and the row that falls out of the
   window is an already-rendered row -- deciding freshness inside
   renderEvent would freeze it at its own append time. */
function stalePictureMap() {
  const out = new Map();                  /* event seq -> turns ago */
  const n = state.imageTurns;
  if (!Number.isFinite(n) || n < 1) return out;
  const pic = (e) => ((e.payload || {}).attachments || []).some((a) =>
    (a.mime || '').startsWith('image/') && a.mime !== 'image/svg+xml');
  const evs = (state.events || []).filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
  const turns = evs.filter((e) => e.type === 'user_message'
    && ((e.payload || {}).source !== 'engine'));
  const pics = turns.filter(pic);
  pics.forEach((e, rank) => {
    if (pics.length - 1 - rank >= n) out.set(e.seq,
      turns.length - 1 - turns.indexOf(e));
  });
  return out;
}

/* gh #76: paint the map onto the rendered strips. Idempotent in both
   directions: a strip that rides again loses class and note, so a
   redraw can never stack notes. */
function markStalePictures() {
  const map = stalePictureMap();
  document.querySelectorAll('.bubble--user').forEach((b) => {
    const strip = b.querySelector('.b__attach');
    if (!strip) return;
    const ago = map.get(Number(b.dataset.eventSeq));
    const note = strip.querySelector('.b__attach__note');
    if (ago === undefined) {
      strip.classList.remove('b__attach--stale');
      if (note) note.remove();
      return;
    }
    strip.classList.add('b__attach--stale');
    const text = `sent ${ago} turn${ago === 1 ? '' : 's'} ago · image`
      + ' not in this request';
    if (note) note.textContent = text;
    else strip.appendChild(el('div', 'b__attach__note', text));
  });
}

/* gh #70: one copy control for every transcript row. The string handed
   in is always the row's SOURCE (raw markdown, 2-space pretty-printed
   args), never rendered DOM text. copyBlock in markdown.js stays the
   single clipboard writer: it keeps the execCommand fallback, which is
   the primary path on the plain-http LAN deployment where
   navigator.clipboard does not exist. */
function copyBtn(what, text) {
  const b = el('button', 'btn btn--sm btn--ghost copybtn', 'Copy');
  b.type = 'button';
  b.setAttribute('aria-label', 'Copy ' + what);
  b.addEventListener('click', (e) => {
    e.preventDefault();   // hosted inside a <summary>: never toggle it
    e.stopPropagation();
    copyBlock(typeof text === 'function' ? text() : text, b);
  });
  return b;
}

/* gh #70 req 5: a click on a tool payload selects all of it, so Ctrl+C
   works without dragging through a nested scroll region. */
function selectAllIn(e) {
  const r = document.createRange();
  r.selectNodeContents(e.currentTarget);
  const sel = getSelection();
  sel.removeAllRanges();
  sel.addRange(r);
}

/* gh #73: display-only clustering. A run of consecutive machinery rows
   (tool_call/tool_result, thinking, and the chat-read chatter the
   server tags kind:"activity") collapses into one activity group: a
   count line, a failure line that never hides, and an expander that
   reuses the per-row renderers untouched. A run of one is not worth a
   wrapper and renders exactly as before. Compaction notices carry no
   kind and default to visible top-level rows - they are the user's
   only signal that history was folded. Nothing here touches what is
   sent to the model: _project never sees status rows at all. */
const ACT_CAP = 25;
let runBuf = [];      // the held noise run; length 1 until it groups
let runGroup = null;  // the open group: {det, list, cnt, fail, more,...}
let revealAll = false;

function isNoisyRun(ev) {
  /* a desktop frame is working material, like the tool call that took it */
  if (ev.type === 'attachment') return (ev.payload || {}).kind === 'frame';
  if (ev.type === 'status') return (ev.payload || {}).kind === 'activity';
  return ev.type === 'tool_call' || ev.type === 'tool_result'
    || ev.type === 'thinking';
}

/* An attachment can arrive twice: as its own `attachment` event the moment
   the agent shows it, and again on the turn's final message (that contract
   stays). Each attachment row is drawn once per transcript. */
let seenAtt = new Set();
function freshAtt(a) {
  if (!a || seenAtt.has(a.id)) return false;
  seenAtt.add(a.id);
  return true;
}
/* Render a different transcript (a modal) without disturbing the open chat's
   set, and with a clean one of its own. */
function withFreshAttachments(fn) {
  const saved = seenAtt;
  seenAtt = new Set();
  try { return fn(); } finally { seenAtt = saved; }
}

function groupReset() { runBuf = []; runGroup = null; seenAtt = new Set(); }

/* A background turn ends with "[notify: none|feed|urgent]" (the agent telling
   the engine whether to tell a person); it is machine talk, not part of what
   is read. Same pattern as server/notify_verdict.py. */
function stripNotify(text) {
  return String(text || '').replace(/[ \t]*\[notify:[ \t]*(none|feed|urgent)[ \t]*\][ \t]*$/gim, '').trim();
}

function actText(ev) {
  const p = ev.payload || {};
  if (ev.type === 'tool_call') {
    return JSON.stringify(p.args === undefined ? null : p.args, null, 2);
  }
  if (ev.type === 'tool_result') return String(p.output || '');
  if (ev.type === 'attachment') {
    return (p.attachments || []).map((a) => a.name).join(', ');
  }
  return String(p.text || '');
}

function actHead() {
  const g = runGroup;
  if (!g) return;
  const parts = Object.keys(g.counts)
    .map((name) => `${name} ×${g.counts[name]}`);
  if (g.thinks) {
    parts.push(g.ms >= 1000
      ? `thought ${Math.max(1, Math.round(g.ms / 1000))}s` : 'thought');
  }
  if (g.chatter) parts.push(`read ×${g.chatter}`);
  g.cnt.textContent = '⚙ ' + (parts.join(' · ') || `${g.n} steps`);
  g.more.hidden = g.n <= ACT_CAP
    || g.det.classList.contains('actgroup--all');
  if (!g.more.hidden) g.more.textContent = `+${g.n - ACT_CAP} more`;
}

function actAddStep(ev) {
  const g = runGroup;
  runBuf.push(ev);
  g.texts.push(actText(ev));
  const p = ev.payload || {};
  if (ev.type === 'tool_call') {
    const k = p.name || 'tool';
    g.counts[k] = (g.counts[k] || 0) + 0 + 1;
  } else if (ev.type === 'thinking' && state.showReason !== 'off') {
    g.thinks += 1;
    g.ms += p.ms || 0;
  } else if (ev.type === 'status') g.chatter += 1;
  if (ev.type === 'tool_result' && !p.ok) {
    g.fail.appendChild(el('div', null, '⚠ failed: ' + (p.name || 'step')
      + ' → "' + String(p.output || '').slice(0, 90) + '"'));
  }
  const node = renderEvent(ev);
  if (node) {
    node.dataset.eventSeq = ev.seq;
    g.list.appendChild(node);
  }
  g.n += 1;
  g.det.dataset.eventSeq = ev.seq;
  actHead();
}

function actFlush(ins) {
  if (runBuf.length === 1) {
    const ev = runBuf[0];
    const node = renderEvent(ev);
    if (node) {
      node.dataset.eventSeq = ev.seq;
      ins(node);
    }
  }
  runBuf = [];
  if (runGroup) {
    if (!runGroup.list.childNodes.length) runGroup.det.remove();
    runGroup = null;
  }
}

/* One ingest path for both passes (replay fill and live append), so a
   reload lands on exactly the closed state live rendering built
   (gh #73 acceptance 4). Returns true when the grouping layer consumed
   the event; the caller renders normally otherwise. */
function ingestRun(ev, ins) {
  if (!isNoisyRun(ev)) {
    actFlush(ins);
    return false;
  }
  if (runGroup) {
    actAddStep(ev);
    return true;
  }
  if (!runBuf.length) {
    runBuf.push(ev);
    return true;
  }
  const first = runBuf.shift();
  const det = el('details', 'actgroup');
  if (revealAll || state.showReason === 'expanded') det.open = true;
  const g = { det, cnt: el('span', 'actgroup__count'),
              fail: el('div', 'actgroup__fail'), list: null, more: null,
              texts: [], n: 0, ms: 0, thinks: 0, chatter: 0,
              counts: {} };
  const sum = el('summary', 'actgroup__sum');
  sum.appendChild(g.cnt);
  sum.appendChild(g.fail);
  sum.appendChild(copyBtn('activity', () => g.texts.join('\n\n')));
  g.list = el('div', 'actgroup__list');
  g.more = el('button', 'btn btn--sm btn--ghost actgroup__more', '');
  g.more.type = 'button';
  g.more.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    det.classList.add('actgroup--all');
    g.more.hidden = true;
  });
  det.append(sum, g.list, g.more);
  ins(det);
  runGroup = g;
  actAddStep(first);
  actAddStep(ev);
  return true;
}

/* gh #73: the verbosity dial inside the chat surface, on the existing
   show_reasoning enum. The server PUT is partial, so this sends only
   its own field, and the chat repaints in place - no reload, neither
   here nor from the Settings page (whose save now writes state too). */
function chatbar() {
  const bar = el('div', 'chatbar');
  const lab = el('label', 'chatbar__lab', 'Reasoning');
  lab.htmlFor = 'chat-reason';
  bar.appendChild(lab);
  const sel = el('select', 'chatbar__sel');
  sel.id = 'chat-reason';
  ['off', 'collapsed', 'expanded'].forEach((v) => {
    const o = el('option', null, v);
    o.value = v;
    if ((state.showReason || 'collapsed') === v) o.selected = true;
    sel.appendChild(o);
  });
  sel.onchange = async () => {
    const v = sel.value;
    try {
      await api('/api/settings',
        { method: 'PUT', body: { show_reasoning: v } });
      state.showReason = v;
      renderChat();
      toast('saved');
    } catch (e) {
      sel.value = state.showReason;
      toast(String(e.message || e), { error: true });
    }
  };
  bar.appendChild(sel);
  const help = el('button', 'btn btn--sm btn--ghost chatbar__help', '?');
  help.type = 'button';
  help.setAttribute('aria-label', 'Keyboard shortcuts');
  help.onclick = shortcutsOverlay;
  bar.appendChild(help);
  return bar;
}

/* gh #73: the first keyboard entry, documented where it is bound. */
window.addEventListener('keydown', (e) => {
  if (!e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key !== 'a' && e.key !== 'A') return;
  if (state.view !== 'chat') return;
  const t = e.target;
  if (t && t.closest && t.closest('textarea, input, select')) return;
  e.preventDefault();
  revealAll = !revealAll;
  document.querySelectorAll('.actgroup')
    .forEach((d) => { d.open = revealAll; });
});

function shortcutsOverlay() {
  document.querySelectorAll('.overlay').forEach((o) => o.remove());
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, 'Keyboard shortcuts'));
  const row = el('div', 'modal__row');
  row.appendChild(el('kbd', null, 'Alt+A'));
  row.appendChild(el('span', null, 'Open or close every activity group'));
  card.appendChild(row);
  const close = el('button', 'btn btn--sm btn--ghost', 'Close');
  close.type = 'button';
  close.onclick = () => ov.remove();
  const rowB = el('div', 'modal__row');
  rowB.appendChild(close);
  card.appendChild(rowB);
  ov.appendChild(card);
  ov.addEventListener('click', (e) => { if (e.target === ov) ov.remove(); });
  mountModal(ov, card, 'Keyboard shortcuts', close);
}

/** The same disclosure presents live and stored reasoning. */
function thinkingRow(p, live = false) {
  if (state.showReason === 'off') return null;
  const det = el('details', 'think');
  const label = p.ms > 0
    ? `Thought for ${Math.max(1, Math.round(p.ms / 1000))}s` : 'Thought';
  const sum = el('summary');
  sum.appendChild(el('span', null,
    `${label} · ${p.words || 0} words`));
  if (!live) sum.appendChild(copyBtn('thinking', p.text || ''));
  det.appendChild(sum);
  det.appendChild(el('pre', 'think__body', p.text || ''));
  if (state.showReason === 'expanded') det.open = true;
  return det;
}

function renderEvent(ev) {
  const p = ev.payload || {};
  const t = ev.type;
  if (t === 'user_message' || t === 'assistant_message' || t === 'system'
      || t === 'error' || t === 'status' || t === 'summary'
      /* gh #65: the closing row a boot heal writes for a turn whose
         process died mid-flight. It renders as a system line: the turn
         genuinely did not finish, and the human never wrote it. */
      || t === 'interrupted') {
    if (t === 'user_message' && p.source === 'engine') {
      /* gh #42: an engine-authored instruction (nightly/cron) renders
         as a slim muted row - the human never wrote it, so never a
         user bubble; its result is the agent's reply below it. */
      return el('div', 'bubble bubble--system',
        p.row || `${p.label || 'Background task'} ran`);
    }
    if (t === 'summary') {
      /* a compaction summary is a document, not a status line: one collapsed
         row the person can open, never a long text inside the quiet pill */
      const det = el('details', 'bubble bubble--summary');
      det.appendChild(el('summary', null, 'Earlier conversation summarized'));
      const sb = el('div', 'b__body');
      sb.appendChild(renderMarkdown(p.text || ''));
      det.appendChild(sb);
      return det;
    }
    const cls = t === 'user_message' ? 'bubble bubble--user'
      : t === 'assistant_message' ? 'bubble bubble--agent'
        : t === 'error' ? 'bubble bubble--error'
          : 'bubble bubble--system';
    const b = el('div', cls);
    const body = el('div', 'b__body');
    body.appendChild(renderMarkdown(t === 'assistant_message'
      ? stripNotify(p.text) : (p.text || '')));
    b.appendChild(body);
    /* gh #45: attachment rows ride both user_message and
       assistant_message; attachRow applies the preview matrix per
       row (issue #45). */
    if ((t === 'user_message' || t === 'assistant_message')
        && Array.isArray(p.attachments) && p.attachments.length) {
      const fresh = p.attachments.filter(freshAtt);
      if (fresh.length) {
        const strip = el('div', 'b__attach');
        for (const a of fresh) attachRow(strip, a);
        b.appendChild(strip);
      }
    }
    if (t === 'error' && /Settings/i.test(p.text || '')) {
      /* gh #4: the LLM-not-configured error carries its fix */
      const go = el('button', 'btn btn--sm btn--ghost bubble__fix',
        'Open Settings →');
      go.onclick = () => nav('settings');
      b.appendChild(go);
    }
    if (t === 'assistant_message' || t === 'user_message') {
      const meta = el('div', 'b__meta');
      meta.appendChild(el('span', null, new Date(ev.created_at * 1000)
        .toLocaleTimeString()));
      meta.appendChild(copyBtn('message', p.text || ''));
      b.appendChild(meta);
    } else if (t === 'error' || t === 'system') {
      const meta = el('div', 'b__meta');
      meta.appendChild(copyBtn('message', p.text || ''));
      b.appendChild(meta);
    }
    return b;
  }
  if (t === 'card') return renderCard(p.spec);
  if (t === 'thinking') return thinkingRow(p);
  if (t === 'assistant_partial') {
    const row = el('div', 'bubble bubble--agent');
    const body = el('div', 'b__body');
    body.appendChild(renderMarkdown(p.text || ''));
    row.append(body, el('div', 'b__meta', 'Partial reply'));
    return row;
  }
  if (t === 'attachment') {
    /* a file the agent showed mid-task (message.attach, or an explicit
       desktop screenshot): its own row, drawn as soon as it exists */
    const fresh = (p.attachments || []).filter(freshAtt);
    if (!fresh.length) return null;
    const b = el('div', 'bubble bubble--agent bubble--attach');
    if (p.caption) b.appendChild(el('div', 'b__body', p.caption));
    const strip = el('div', 'b__attach');
    for (const a of fresh) attachRow(strip, a);
    b.appendChild(strip);
    return b;
  }
  if (t === 'tool_call' || t === 'tool_result') {
    /* gh #31: never silently truncate — preview 600 chars, full text
       in a scrollable <details> (args pretty-printed when expanded),
       and the head always carries the payload size. */
    const full = t === 'tool_call'
      ? (p.invalid_arguments ?? JSON.stringify(p.args === undefined ? null : p.args))
      : String(p.output || '');
    /* gh #70: what the copy button writes matches the disclosure, not
       the size header: pretty-printed args, full output. */
    const copyText = t === 'tool_call'
      ? (p.invalid_arguments ?? JSON.stringify(p.args === undefined ? null : p.args, null, 2))
      : full;
    const card = el('div', 'tool');
    const head = el('div', 'tool__head');
    head.appendChild(el('span', null, (t === 'tool_call'
      ? `⚙ ${p.name}${p.invalid_arguments !== undefined ? ' · Invalid arguments' : ''}`
      : `↩ ${p.ok ? 'ok' : 'failed'}`)
      + ` · ${fmtSize(full.length)}`));
    head.appendChild(copyBtn(t === 'tool_call' ? 'arguments' : 'output',
      copyText));
    /* a subagent's result names its hidden transcript: open it */
    const sub = t === 'tool_result' && /\[agent chat (\d+)\]\s*$/.exec(full);
    if (sub) {
      const open = el('button', 'btn btn--sm btn--ghost', 'Open transcript');
      open.onclick = () => openChatTranscript(Number(sub[1]));
      head.appendChild(open);
    }
    card.appendChild(head);
    if (full.length > 600) {
      const body = el('div', 'tool__body', full.slice(0, 600));
      body.addEventListener('click', selectAllIn);
      card.appendChild(body);
      const det = el('details', 'tool__more');
      det.appendChild(el('summary', null, '… show more'));
      const pre = el('pre', null, t === 'tool_call'
        ? copyText : full);
      pre.addEventListener('click', selectAllIn);
      det.appendChild(pre);
      card.appendChild(det);
    } else {
      const body = el('div', 'tool__body', full);
      body.addEventListener('click', selectAllIn);
      card.appendChild(body);
    }
    return card;
  }
  if (t === 'notice') {
    /* a notification from background work (a project, the heartbeat): it
       lives in the chat it concerns, never in the Feed */
    const row = el('div', 'bubble bubble--notice' + (p.important ? ' bubble--notice-important' : ''));
    row.setAttribute('role', 'status');
    row.appendChild(el('div', 'notice__title', p.title || 'Update'));
    if (p.text) row.appendChild(el('div', 'notice__text', p.text));
    return row;
  }
  if (t === 'approval_request') return renderApproval(ev, p);
  if (t === 'approval_resolved') {
    /* the card it belongs to settles in place; only an orphan (its
       request row is not in this transcript) earns a row of its own */
    const card = document.querySelector(
      `.approval[data-approval-id="${p.approval_id}"]`);
    if (card) { settleApproval(card, p.decision); return null; }
    const row = el('div', 'bubble bubble--system');
    row.appendChild(decisionChip(p.decision));
    return row;
  }
  return el('div', 'bubble bubble--system', t);
}

/* The words a decision wears. The wire value ("allow_once") is a token,
   not something a person should read. */
const DECISION_LABEL = { allow_once: 'allowed', always: 'always allowed',
  deny: 'denied', expired: 'expired' };
function decisionChip(decision) {
  const kind = decision === 'deny' ? 'deny' : decision === 'always' ? 'always'
    : decision === 'expired' ? 'expired' : 'allow';
  return el('span', `chip chip--${kind}`, DECISION_LABEL[decision] || decision);
}

/* Settle an approval card in place: the buttons go, the decision stays.
   One owner for the three ways a card gets decided - its own buttons, the
   Approvals tab, or a restart - and for history replay, where the stored
   approval_resolved row used to render as a SECOND row under a card that
   still showed live Allow/Deny buttons. */
function settleApproval(card, decision) {
  card.classList.add('approval--resolved');
  const actions = card.querySelector('.approval__actions');
  if (actions) {
    actions.textContent = '';
    actions.appendChild(decisionChip(decision));
  }
}

/** An owner enters endpoint credentials directly on the approval surface. */
function approvalSecret(tool, args) {
  if (tool !== 'settings.set' || !['main', 'subagent'].includes(args?.capture_key)) return null;
  const input = el('input', 'approval__secret');
  input.type = 'password';
  input.autocomplete = 'new-password';
  input.placeholder = `${args.capture_key === 'main' ? 'Main' : 'Subagent'} endpoint API key`;
  input.setAttribute('aria-label', input.placeholder);
  input.maxLength = 2000;
  return input;
}

/** Build a one-time approval request without logging the credential. */
function approvalDecision(decision, input) {
  if (decision !== 'allow_once' || !input) return { decision };
  if (input.value.trim()) return { decision, secret: input.value };
  toast('Enter the API key to approve.', { error: true });
  input.focus();
  return null;
}

function renderApproval(ev, p) {
  const card = el('div', 'approval');
  card.dataset.approvalId = String(p.approval_id);
  card.appendChild(el('div', 'approval__tool', `Approve ${p.tool}?`));
  card.appendChild(el('div', 'approval__purpose', p.purpose || JSON.stringify(p.args).slice(0, 200)));
  const actions = el('div', 'approval__actions');
  const secret = approvalSecret(p.tool, p.args);
  if (secret) actions.appendChild(secret);
  const resolve = (decision) => {
    const body = approvalDecision(decision, secret);
    if (!body) return;
    /* gh #74: the chip lands on click; a refused request puts the
       buttons back with a toast (the shared rollback idiom). */
    const prev = Array.from(actions.childNodes);
    const paint = (on) => {
      actions.textContent = '';
      if (on) actions.appendChild(decisionChip(decision));
      else prev.forEach((n) => actions.appendChild(n));
    };
    optimistic(() => { paint(true); refreshApprovalBadge(); },
      async () => {
        const result = await api(`/api/approvals/${p.approval_id}`, { body });
        if (secret) secret.value = '';
        return result;
      },
      () => { paint(false); refreshApprovalBadge(); });
  };
  const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
  deny.onclick = () => resolve('deny');
  const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
  allow.onclick = () => resolve('allow_once');
  actions.append(deny, allow);
  if (p.class !== 'sensitive-write') {
    const always = el('button', 'btn btn--sm btn--ghost', 'Allow always');
    always.onclick = () => resolve('always');
    actions.appendChild(always);
  }
  card.appendChild(actions);
  return card;
}
