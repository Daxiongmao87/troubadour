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
      strip.appendChild(openBtn(a.name, raw, mime, a.size));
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

/* Exchange-scoped machinery grouping: within one assistant exchange (between
   user_message rows), all machinery (tool_call/tool_result, thinking,
   status kind="activity", attachment kind="frame") collects into ONE sleek
   collapsed disclosure pinned to the TOP of the exchange, strictly ABOVE
   all user-facing outputs (cards, attachments, streamed/final replies).
   - Any tool_call/tool_result (even a single one) always folds into the
     exchange's top activity group so raw tool rows never clutter the chat.
   - A lone thinking row or lone activity-status row stays a single quiet
     disclosure/line unless paired with other machinery in the exchange.
   - Compaction notices (status without kind="activity") remain visible at
     top level, never folded. */
const ACT_CAP = 25;
let exGroup = null;       // active exchange's top activity group
let exSoloEv = null;      // single non-tool machinery event (thinking/chatter)
let exSoloNode = null;    // its rendered DOM node (promoted if more arrive)
let exFirstOutput = null; // first user-visible output node in this exchange
let revealAll = false;

function isNoisyRun(ev) {
  /* a desktop frame is working material, like the tool call that took it */
  if (ev.type === 'attachment') return (ev.payload || {}).kind === 'frame';
  if (ev.type === 'status') return (ev.payload || {}).kind === 'activity';
  return ev.type === 'tool_call' || ev.type === 'tool_result'
    || ev.type === 'thinking';
}

function isUserOutput(ev) {
  if (ev.type === 'attachment') return (ev.payload || {}).kind !== 'frame';
  return ev.type === 'card' || ev.type === 'assistant_message'
    || ev.type === 'assistant_partial';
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

function exReset() {
  if (exGroup) { actStopClock(exGroup); if (!exGroup.list.childNodes.length) exGroup.det.remove(); }
  exGroup = null; exSoloEv = null; exSoloNode = null; exFirstOutput = null;
}

function groupReset() { exReset(); seenAtt = new Set(); }

/* Insert a machinery node at the TOP of the current exchange (before any
   user-visible output or live text stream bubble in this exchange). */
function exInsertMachinery(node, ins) {
  if (exFirstOutput && exFirstOutput.isConnected && exFirstOutput.parentNode) {
    exFirstOutput.parentNode.insertBefore(node, exFirstOutput);
    return;
  }
  const inner = $('.chat__inner');
  const liveText = inner && inner.querySelector('.bubble--stream:not(.bubble--think)');
  if (liveText && liveText.parentNode) {
    liveText.parentNode.insertBefore(node, liveText);
    return;
  }
  ins(node);
}

function actStopClock(g) {
  if (g && g.clock) {
    clearInterval(g.clock);
    g.clock = null;
  }
}

function actSyncClock(g) {
  if (!g) return;
  if (g.status === 'running' && g.det.isConnected) {
    if (!g.clock) {
      g.clock = setInterval(() => {
        if (!g.det.isConnected || g.status !== 'running') { actStopClock(g); return; }
        actHead(g);
      }, 500);
    }
  } else {
    actStopClock(g);
  }
}

function exSettle(terminal = 'done') {
  /* #37: freeze runtime and set terminal indicator (done | error | cancelled)
     on the active activity group once the exchange ends. */
  if (exGroup && exGroup.det.isConnected) {
    actStopClock(exGroup);
    if (exGroup.status === 'running' && exGroup.startedAtMs && exGroup.frozenMs == null) {
      const wall = Math.max(0, Date.now() - exGroup.startedAtMs);
      exGroup.frozenMs = Math.max(exGroup.ms, wall);
    }
    if (exGroup.status !== terminal) {
      exGroup.status = terminal;
      actHead(exGroup);
    }
  }
  /* Issue #30: while streaming, every machinery step stays inside .actgroup so
     nothing pops out or changes parent mid-turn. Once the exchange closes
     (assistant_message / error / interrupted), if there was ONLY a single
     non-tool row (e.g. a lone thinking or status row), unwrap it cleanly so
     the settled DOM matches settled reload parity. */
  if (exGroup && exGroup.det.isConnected && exGroup.n === 1
      && !exGroup.toolCalls
      && (!exGroup.liveBlocks || !exGroup.liveBlocks.size)
      && exGroup.list.childNodes.length === 1) {
    const only = exGroup.list.firstChild;
    if (only && (only.classList?.contains('think') || only.classList?.contains('bubble--system'))) {
      actStopClock(exGroup);
      exGroup.det.parentNode.insertBefore(only, exGroup.det);
      exGroup.det.remove();
      exGroup = null;
    }
  }
}

function recordExchangeRow(ev, node) {
  if (ev.type === 'assistant_message' || ev.type === 'error' || ev.type === 'interrupted') {
    const term = ev.type === 'error' ? 'error'
      : (ev.type === 'interrupted' ? 'cancelled' : 'done');
    if (exGroup && ev.created_at && exGroup.firstEvTs) {
      const span = Math.max(0, Math.round((ev.created_at - exGroup.firstEvTs) * 1000));
      exGroup.frozenMs = Math.max(exGroup.ms, span);
    }
    exSettle(term);
    exReset();
    return;
  }
  if (ev.type === 'user_message') {
    exSettle('done');
    exReset();
    return;
  }
  if (node && isUserOutput(ev) && (!exFirstOutput || !exFirstOutput.isConnected)) {
    exFirstOutput = node;
  }
}

/* A background turn ends with "[notify: none|feed|urgent]" (the agent telling
   the engine whether to tell a person); it is machine talk, not part of what
   is read. Same pattern as server/notify_verdict.py. */
function stripNotify(text) {
  return String(text || '').replace(/[ \t]*\[notify:[ \t]*(none|feed|urgent)[ \t]*\][ \t]*$/gim, '').trim();
}

function actHead(target) {
  const g = target || exGroup;
  if (!g) return;
  const { totalWords, elapsedMs } = actLiveStats(g);
  const toolsN = g.toolCalls || 0;
  const errN = g.errors || 0;
  const count = g.visual.size;
  if (count) {
    if (!g.mVision) {
      [g.mVision, g.mVisionVal] = actMetric('vision', 'eye', '');
      g.mTools.after(g.mVision);
    }
    g.mVisionVal.textContent = String(count);
    g.mVision.title = `${count} visual input action${count === 1 ? '' : 's'}`;
    g.mVision.setAttribute('aria-label', g.mVision.title);
  }
  g.mToolsVal.textContent = String(toolsN);
  g.mTools.title = `${toolsN} tool call${toolsN === 1 ? '' : 's'}`;
  g.mTools.setAttribute('aria-label', g.mTools.title);

  g.mErrVal.textContent = String(errN);
  g.mErr.classList.toggle('actgroup__metric--error', errN > 0);
  g.mErr.title = `${errN} error${errN === 1 ? '' : 's'}`;
  g.mErr.setAttribute('aria-label', g.mErr.title);

  g.mThinkVal.textContent = fmtActWords(totalWords);
  g.mThink.title = `${totalWords} thinking word${totalWords === 1 ? '' : 's'}`;
  g.mThink.setAttribute('aria-label', g.mThink.title);

  const timeTxt = fmtActElapsed(elapsedMs);
  g.mTimeVal.textContent = timeTxt;
  g.mTime.title = `Elapsed runtime: ${timeTxt}`;
  g.mTime.setAttribute('aria-label', g.mTime.title);

  /* Terminal vs active status glyph */
  const st = g.status || 'done';
  g.det.dataset.actState = st;
  if (g.mState.dataset.painted !== st) {
    g.mState.dataset.painted = st;
    g.mState.textContent = '';
    g.mState.className = `actgroup__state actgroup__state--${st}`;
    if (st === 'running') {
      g.mState.appendChild(icon('loader', { size: 13 }));
      g.mState.title = 'Activity running';
    } else if (st === 'error') {
      g.mState.appendChild(icon('alert', { size: 13 }));
      g.mState.title = 'Activity ended with an error';
    } else if (st === 'cancelled') {
      g.mState.appendChild(icon('x', { size: 13 }));
      g.mState.title = 'Activity cancelled';
    } else {
      g.mState.appendChild(icon('check', { size: 13 }));
      g.mState.title = 'Activity completed';
    }
    g.mState.setAttribute('aria-label', g.mState.title);
  }

  const stepTxt = typeof actSyncStep === 'function' ? actSyncStep(g) : '';
  g.sum.setAttribute('aria-label',
    `Agent activity: ${toolsN} tool calls, ${count ? g.mVision.title + ', ' : ''}${errN} errors, ${totalWords} thinking words, ${timeTxt}, ${stepTxt ? stepTxt + ', ' : ''}${st}. Activate to expand details.`);
  g.more.hidden = g.n <= ACT_CAP
    || g.det.classList.contains('actgroup--all');
  if (!g.more.hidden) g.more.textContent = `+${g.n - ACT_CAP} more`;
}

function actAddStep(ev) {
  const g = exGroup;
  const action = ev.type === 'status' && ev.payload?.kind === 'activity' && ev.payload.visual_action;
  if (action) {
    if (g.visual.has(action)) return;
    g.visual.add(action);
  }
  g.texts.push(actText(ev));
  const p = ev.payload || {};
  if (ev.created_at) {
    if (!g.firstEvTs) g.firstEvTs = ev.created_at;
    g.lastEvTs = ev.created_at;
    g.spanMs = Math.max(g.spanMs || 0, Math.round((g.lastEvTs - g.firstEvTs) * 1000));
  }
  if (ev.type === 'tool_call') {
    const k = p.name || 'tool';
    g.counts[k] = (g.counts[k] || 0) + 1;
    g.toolCalls += 1;
    g.lastTool = k;
    g.activeStep = `Running ${k}…`;
  } else if (ev.type === 'tool_result') {
    const doneTool = p.name || g.lastTool;
    g.activeStep = doneTool ? `Ran ${doneTool}…` : 'Thinking…';
  } else if (ev.type === 'thinking' && state.showReason !== 'off') {
    g.thinks += 1;
    g.ms += p.ms || 0;
    const rawWords = typeof p.words === 'number' ? p.words
      : (String(p.text || '').trim() ? String(p.text || '').trim().split(/\s+/).length : 0);
    g.thinkWords += rawWords;
    if (!g.activeStep) g.activeStep = 'Thinking…';
  } else if (ev.type === 'status') {
    g.chatter += 1;
  }
  if (ev.type === 'tool_result' && !p.ok) {
    g.errors += 1;
    g.det.classList.add('actgroup--has-fail');
    g.fail.appendChild(el('div', null, '⚠ failed: ' + (p.name || 'step')
      + ' → "' + String(p.output || '').slice(0, 90) + '"'));
  }
  const node = renderEvent(ev);
  if (node) {
    node.dataset.eventSeq = ev.seq;
    const liveSibling = g.list.querySelector('.think--stream, .tool--stream');
    if (liveSibling && liveSibling.parentNode === g.list) {
      g.list.insertBefore(node, liveSibling);
    } else {
      g.list.appendChild(node);
    }
  }
  g.n += 1;
  g.det.dataset.eventSeq = ev.seq;
  actHead(g);
}

function actFlush() {
  if (exGroup && !exGroup.list.childNodes.length && !exGroup.liveBlocks?.size) {
    actStopClock(exGroup);
    exGroup.det.remove();
    exGroup = null;
  }
}

function actMetric(name, iconName, initVal) {
  const m = el('span', 'actgroup__metric');
  m.dataset.metric = name;
  const val = el('span', 'actgroup__val', initVal);
  m.append(icon(iconName, { size: 13 }), val);
  return [m, val];
}

function ensureExchangeGroup(ins, opts = {}) {
  if (exGroup && exGroup.det.isConnected) return exGroup;
  if (typeof clearWorkingIndicator === 'function') clearWorkingIndicator();
  const det = el('details', 'actgroup');
  if (revealAll || state.showReason === 'expanded') det.open = true;
  const [mTools, mToolsVal] = actMetric('tools', 'hammer', '0');
  const [mErr, mErrVal] = actMetric('errors', 'alert', '0');
  const [mThink, mThinkVal] = actMetric('thinking', 'brain', '0w');
  const [mTime, mTimeVal] = actMetric('elapsed', 'clock', '0s');
  const mStep = el('span', 'actgroup__step');
  mStep.dataset.metric = 'step';
  mStep.hidden = true;
  const mState = el('span', 'actgroup__state');
  mState.dataset.metric = 'state';

  const g = {
    det, sum: null, cnt: el('span', 'actgroup__count'),
    mTools, mToolsVal, mErr, mErrVal, mThink, mThinkVal, mTime, mTimeVal, mStep, mState,
    activeStep: '', lastTool: '', fail: el('div', 'actgroup__fail'), list: null, more: null,
    texts: [], n: 0, ms: 0, spanMs: 0, frozenMs: null,
    firstEvTs: 0, lastEvTs: 0, startedAtMs: opts.live ? Date.now() : 0,
    status: opts.live ? 'running' : 'done', clock: null,
    thinks: 0, thinkWords: 0, chatter: 0, toolCalls: 0, errors: 0,
    visual: new Set(), counts: {}, liveBlocks: new Map(),
  };
  const sum = el('summary', 'actgroup__sum');
  g.sum = sum;
  g.cnt.append(mTools, mErr, mThink, mTime);
  sum.append(g.cnt, mStep, mState);

  const drawer = el('div', 'actgroup__drawer');
  const bar = el('div', 'actgroup__bar');
  bar.appendChild(el('span', 'actgroup__bar-label', 'Activity details'));
  bar.appendChild(copyBtn('activity', () => g.texts.join('\n\n')));
  g.list = el('div', 'actgroup__list');
  g.more = el('button', 'btn btn--sm btn--ghost actgroup__more', '');
  g.more.type = 'button';
  g.more.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    det.classList.add('actgroup--all');
    g.more.hidden = true;
  });
  drawer.append(bar, g.fail, g.list, g.more);
  det.append(sum, drawer);
  if (exSoloNode && exSoloNode.isConnected && exSoloNode.parentNode) {
    exSoloNode.parentNode.insertBefore(det, exSoloNode);
    exSoloNode.remove();
  } else {
    exInsertMachinery(det, ins);
  }
  exGroup = g;
  if (exSoloEv) {
    const prev = exSoloEv;
    exSoloEv = null;
    exSoloNode = null;
    actAddStep(prev);
  }
  actHead(g);
  actSyncClock(g);
  return exGroup;
}

/* Single owner for current-turn streaming machinery blocks (gh #30, #37):
   provisional thinking and tool blocks mount directly inside exGroup.list
   so no machinery row ever pops out above/outside .actgroup or changes parent
   when stored events land. */
function attachStreamMachinery(block, node, inner) {
  const g = ensureExchangeGroup((n) => insertAboveQueued(inner, n), { live: true });
  if (g.status !== 'running') {
    g.status = 'running';
    if (!g.startedAtMs) g.startedAtMs = Date.now();
    g.frozenMs = null;
    actSyncClock(g);
  }
  if (block.kind === 'thinking') {
    const toolNode = g.list.querySelector('.tool--stream');
    if (toolNode && toolNode.parentNode === g.list) g.list.insertBefore(node, toolNode);
    else g.list.appendChild(node);
  } else {
    g.list.appendChild(node);
  }
  updateStreamMachinery(block);
}

function updateStreamMachinery(block) {
  if (!exGroup || !exGroup.det.isConnected) return;
  if (exGroup.status !== 'running') {
    exGroup.status = 'running';
    if (!exGroup.startedAtMs) exGroup.startedAtMs = Date.now();
    exGroup.frozenMs = null;
    actSyncClock(exGroup);
  }
  if (block.kind === 'thinking') {
    const count = block.text && block.text.trim()
      ? block.text.trim().split(/\s+/).length : 0;
    const elapsed = block.ended
      ? (block.ms || 0) : Math.max(0, Date.now() - (block.started_at || 0) * 1000);
    exGroup.liveBlocks.set(block.block_id, {
      kind: 'thinking', words: block.words ?? count, ms: elapsed, ended: !!block.ended,
    });
    if (!block.ended) exGroup.activeStep = 'Thinking…';
  } else if (block.kind === 'tool') {
    exGroup.liveBlocks.set(block.block_id, {
      kind: 'tool', ended: !!block.ended,
    });
    if (block.name) exGroup.lastTool = block.name;
    if (!block.ended) exGroup.activeStep = `Preparing ${block.name || 'tool'}…`;
  }
  actHead(exGroup);
}

function detachStreamMachinery(blockId, opts = {}) {
  if (!exGroup) return;
  if (exGroup.liveBlocks) exGroup.liveBlocks.delete(blockId);
  /* Only prune an empty group on explicit discard / reasoning-off (prune=true).
     During normal live -> stored reconciliation, keep exGroup mounted so the
     user's open/closed toggle survives seamlessly without snapping shut. */
  if (opts.prune && !exGroup.list.childNodes.length
      && (!exGroup.liveBlocks || !exGroup.liveBlocks.size)) {
    actStopClock(exGroup);
    exGroup.det.remove();
    exGroup = null;
    return;
  }
  actHead(exGroup);
}

/* One ingest path for both passes (replay fill and live append), so a
   reload lands on exactly the closed state live rendering built.
   Returns true when the grouping layer consumed the event. */
function ingestRun(ev, ins, opts = {}) {
  if (ev.type === 'assistant_progress') return commitProgress(ev);
  if (ev.type === 'user_message') { exSettle('done'); exReset(); return false; }
  if (!isNoisyRun(ev)) return false;
  if (ev.type === 'thinking' && state.showReason === 'off') return true;
  if (exGroup && exGroup.det.isConnected) {
    actAddStep(ev);
    return true;
  }
  const forceGroup = opts.live || ev.type === 'tool_call' || ev.type === 'tool_result'
    || ev.type === 'attachment';
  if (!exSoloEv && !forceGroup) {
    exSoloEv = ev;
    const node = renderEvent(ev);
    if (node) {
      node.dataset.eventSeq = ev.seq;
      exInsertMachinery(node, ins);
      exSoloNode = node;
    }
    return true;
  }
  ensureExchangeGroup(ins, opts);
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
  fillReasoningOptions(sel, state.showReason);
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
  /* A description list keeps each key with its description (.shortcuts). */
  const list = el('dl', 'shortcuts');
  [['Esc / Ctrl+.', 'Stop a running agent turn'],
    ['Alt+A', 'Open or close every activity group'],
    ['Ctrl/Cmd+Z', 'Undo a deleted chat while its Undo toast is showing'],
    ['Up arrow', 'In an empty message box: edit and resend your last message'],
    ['Esc', 'Cancel an edit and put your draft back']].forEach(([key, what]) => {
    list.appendChild(el('dt')).appendChild(el('kbd', null, key));
    list.appendChild(el('dd', null, what));
  });
  card.appendChild(list);
  const close = el('button', 'btn btn--sm btn--ghost', 'Close');
  close.type = 'button'; close.onclick = () => ov.remove();
  const rowB = el('div', 'modal__row');
  rowB.appendChild(close); card.appendChild(rowB);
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
  // Legacy attachment notices carry no action ID. Suppress only those
  // old status templates, never infer an action count from their text.
  if (ev.type === 'status' && !ev.payload?.kind &&
      /^(?:desktop frame|image) attached to this request \(.*\)$/.test(ev.payload?.text)) return null;
  if (ev.type === 'assistant_progress') return progressRow(ev);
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
    if (t === 'user_message' || t === 'assistant_message')
      b.appendChild(el('h2', 'sr-only', t === 'user_message' ? 'Your message' : 'Assistant reply'));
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
    if (t === 'error' && p.action === 'settings') {
      /* Only an explicit server action can attach a Settings control. */
      const go = el('button', 'btn btn--sm btn--ghost bubble__fix',
        'Open Settings →');
      go.onclick = () => nav('settings');
      b.appendChild(go);
    }
    if (t === 'assistant_message' || t === 'user_message') {
      const meta = el('div', 'b__meta');
      meta.appendChild(el('span', null, new Date(ev.created_at * 1000)
        .toLocaleTimeString()));
      meta.appendChild(copyBtn('message', t === 'assistant_message' ? () => turnSource(ev) : p.text || ''));
      b.appendChild(meta);
    } else if (t === 'error' || t === 'system') {
      const meta = el('div', 'b__meta');
      meta.appendChild(copyBtn('message', p.text || ''));
      b.appendChild(meta);
    }
    if (t === 'assistant_message' && typeof hydrateFilePreviews === 'function') {
      const attNames = Array.isArray(p.attachments)
        ? p.attachments.map((a) => a && a.name) : [];
      hydrateFilePreviews(b, p.text || '', attNames);
    }
    return b;
  }
  if (t === 'card') {
    const card = renderCard(p.spec, p, ev.seq);
    if (typeof hydrateFilePreviews === 'function' && typeof extractCardStrings === 'function') {
      hydrateFilePreviews(card, extractCardStrings(p.spec, p), []);
    }
    return card;
  }
  if (t === 'card_action') {
    if (typeof settleCardAction === 'function') settleCardAction(p);
    return null;
  }
  if (t === 'thinking') return thinkingRow(p);
  if (t === 'assistant_partial') {
    const row = el('div', 'bubble bubble--agent');
    const body = el('div', 'b__body');
    body.appendChild(renderMarkdown(p.text || ''));
    row.append(el('h2', 'sr-only', 'Partial assistant reply'), body, el('div', 'b__meta', 'Partial reply'));
    if (typeof hydrateFilePreviews === 'function') {
      hydrateFilePreviews(row, p.text || '', []);
    }
    return row;
  }
  if (t === 'attachment') {
    /* a file the agent showed mid-task (message.attach, or an explicit
       desktop screenshot): its own row, drawn as soon as it exists */
    const fresh = (p.attachments || []).filter(freshAtt);
    if (!fresh.length) return null;
    const b = el('div', 'bubble bubble--agent bubble--attach');
    if (p.caption) {
      const cap = el('div', 'b__body');
      linkifyText(p.caption, cap);
      b.appendChild(cap);
    }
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
    row.setAttribute('role', 'note');
    row.appendChild(el('div', 'notice__title', p.title || 'Update'));
    if (p.text) {
      const nt = el('div', 'notice__text');
      linkifyText(p.text, nt);
      row.appendChild(nt);
    }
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
  return unsupportedEventRow(ev);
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

/* Focus the next pending Approvals row after a decision removes its buttons. */
function focusAfterApproval(item) {
  const rows = [...document.querySelectorAll('.list-item')];
  const pending = rows.filter((li) => li !== item && li.querySelector('.approval__actions'));
  const next = pending.find((li) => rows.indexOf(li) > rows.indexOf(item)) || pending[pending.length - 1] || item;
  const btn = next.querySelector('.approval__actions button'), target = btn || next;
  if (!btn) next.tabIndex = -1;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'nearest', inline: 'nearest' });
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
    const prev = Array.from(actions.childNodes), origin = card.contains(document.activeElement) ? document.activeElement : null;
    const paint = (on) => {
      actions.textContent = '';
      if (on) actions.appendChild(decisionChip(decision));
      else prev.forEach((n) => actions.appendChild(n));
    };
    optimistic(() => { paint(true); refreshApprovalBadge(); if (origin) { card.tabIndex = -1; focusAndReveal(card); } },
      async () => {
        const result = await api(`/api/approvals/${p.approval_id}`, { body });
        if (secret) secret.value = '';
        return result;
      },
      () => { const restore = origin && document.activeElement === card; paint(false); refreshApprovalBadge(); if (restore) focusAndReveal(origin, 'center'); });
  };
  const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
  deny.onclick = () => resolve('deny');
  const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
  allow.onclick = () => resolve('allow_once');
  actions.append(deny, allow);
  if (p.class !== 'sensitive-write' || p.allow_always === true) {
    const always = el('button', 'btn btn--sm btn--ghost', 'Allow always');
    always.onclick = () => resolve('always');
    actions.appendChild(always);
  }
  card.appendChild(actions);
  return card;
}
