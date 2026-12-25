/* Troubadour SPA - The chat view: composer, history fetch/render, scroll pinning, the live stream and the send queue.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* ---------------- chat ---------------- */

/* Narrow phones cannot fit the full composer hint beside the three
   action buttons: a short hint keeps the placeholder on one line. */
const compactComposer = matchMedia('(max-width: 374px)');
const composerHint = () => compactComposer.matches ? 'Message…' : 'Message your agent…';
function paintComposerPlaceholder() {
  const ta = document.querySelector('.composer__ta');
  if (ta) ta.placeholder = composerHint();
}
compactComposer.addEventListener('change', paintComposerPlaceholder);

/* A fresh account has an anchor chat but no model, so the "No model
   configured" empty state (which needs NO chat) could never show: the
   first thing a new user met was an empty composer that answered with an
   error. This banner sits above the chat until an endpoint is saved. */
function setupBanner() {
  const b = el('div', 'setup-banner');
  b.setAttribute('role', 'status');
  b.appendChild(icon('info', { size: 18 }));
  b.appendChild(el('span', null, 'Connect a model to start. Troubadour works with any OpenAI-compatible endpoint.'));
  const go = el('button', 'btn btn--sm btn--primary', 'Open Settings');
  go.onclick = () => nav('settings');
  b.appendChild(go);
  return b;
}

function drawChat(root) {
  root.appendChild(el('h1', 'sr-only', 'Chat'));
  if (!state.chatId) {
    if (!state.llmSet) {
      /* gh #4: first-run dead end — offer the one action that works */
      const b = el('button', 'btn btn--primary', 'Configure model');
      b.onclick = () => nav('settings');
      root.appendChild(emptyState('settings', 'No model configured',
        'Point Troubadour at an OpenAI-compatible endpoint to start.', b));
      return;
    }
    root.appendChild(emptyState('chat', 'Start a chat',
      'New chat in the sidebar — your agent answers through it.'));
    return;
  }
  const chat = el('section', 'chat');
  if (!state.llmSet) chat.appendChild(setupBanner());
  chat.appendChild(chatbar());
  const scroll = el('div', 'chat__scroll');
  const inner = el('div', 'chat__inner');
  inner.dataset.chatId = state.chatId;
  scroll.appendChild(inner);
  /* gh #18: off-screen replies surface the pill. gh #41: the pill is
     the general jump-to-latest control - position-driven, not event-
     only (see pillSync); clicking pins and hides. */
  const pill = el('button', 'newmsg');
  pill.type = 'button';
  pill.append(icon('arrowDown', { size: 15 }), el('span', null, 'Jump to latest'));
  pill.hidden = true;
  pill.onclick = () => {
    const hadFocus = document.activeElement === pill || pill.contains(document.activeElement);
    const sc = $('.content');
    sc.scrollTop = sc.scrollHeight;
    /* gh #54: a stray wide element pans .chat__scroll sideways and
       nothing else ever brings it back — jump-to-latest owes the
       horizontal reset too. The chat-switch restore path needs no
       twin: drawChat rebuilds .chat__scroll, so it is born at 0. */
    scroll.scrollLeft = 0;
    pillNew = false;
    pill.hidden = true;
    if (hadFocus && ta.isConnected) ta.focus({ preventScroll: true });
  };
  const comp = el('div', 'composer');
  const cInner = el('div', 'composer__inner');
  const box = el('div', 'composer__box');
  const ta = el('textarea', 'composer__ta');
  ta.placeholder = composerHint();
  ta.setAttribute('aria-label', 'Message your agent');
  ta.rows = 1;
  const send = el('button', 'composer__send', '➤');
  /* gh #45: paperclip picks files. Non-audio files upload immediately to
     POST /api/uploads (extension allow-list + size cap are server-side)
     and waits as a removable chip until the send carries its id. */
  const clip = el('button', 'composer__clip');
  clip.appendChild(icon('paperclip', { size: 19 }));
  clip.title = 'Attach files';
  clip.setAttribute('aria-label', 'Attach files');
  const fileIn = el('input', 'composer__file');
  fileIn.type = 'file';
  fileIn.multiple = true;
  fileIn.hidden = true;
  const mediaExtensions = ['.wav', '.mp3', '.webm', '.mp4', '.ogg'];
  fileIn.accept = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg',
                   '.pdf', '.txt', '.md', '.csv', '.json', '.zip',
                   ...mediaExtensions].join(',');
  const tray = el('div', 'attach-tray');
  tray.hidden = true;
  const pending = [];
  const mic = el('button', 'composer__clip composer__mic');
  mic.title = 'Record audio';
  mic.setAttribute('aria-label', mic.title);
  mic.appendChild(icon('mic', { size: 19 }));
  const panel = el('div', 'recording');
  panel.hidden = true;
  const recording = recordingPanel(mic, panel, () => refreshSend());
  const chatId = state.chatId;
  let uploading = false;
  let picking = false;
  const here = () => box.isConnected && chatId === state.chatId;
  const upload = async file => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('chat_id', String(chatId));
    const response = await fetch('/api/uploads', { method: 'POST', body: fd });
    const result = await response.json();
    if (!response.ok || !result.id) throw new Error(result.detail || 'Upload failed');
    return result;
  };
  const renderTray = () => {
    tray.textContent = '';
    pending.forEach((a, i) => {
      const chip = el('span', 'attach-chip');
      chip.appendChild(el('span', 'attach-chip__name', a.name + (a.local ? ' · on device' : '')));
      const x = el('button', 'attach-chip__x', '✕');
      x.type = 'button';
      const label = `Remove ${a.name}`;
      x.title = label;
      x.setAttribute('aria-label', label);
      x.onclick = () => {
        const hadFocus = document.activeElement === x || x.contains(document.activeElement);
        pending.splice(i, 1);
        renderTray();
        if (!hadFocus) return;
        const buttons = tray.querySelectorAll('.attach-chip__x');
        const next = buttons.length
          ? buttons[Math.min(i, buttons.length - 1)]
          : (!clip.disabled && clip.offsetParent !== null ? clip : ta);
        if (next && next.isConnected) next.focus({ preventScroll: true });
      };
      chip.appendChild(x);
      tray.appendChild(chip);
    });
    tray.hidden = pending.length === 0;
    refreshSend();
  };
  clip.onclick = () => fileIn.click();
  fileIn.onchange = async () => {
    picking = true;
    refreshSend();
    try {
      for (const f of Array.from(fileIn.files)) {
        if (!here()) return;
        const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase();
        if (mediaExtensions.includes(ext)) {
          pending.push({ name: f.name, local: f });
        } else if (f.type.startsWith('audio/')) {
          toast('Unsupported audio file. Choose WAV, MP3, WebM, MP4 or Ogg.', { error: true });
        } else {
          try { pending.push(await upload(f)); }
          catch (error) { toast(error.message, { error: true }); }
        }
      }
    } finally {
      fileIn.value = '';
      picking = false;
      renderTray();
    }
  };
  /* gh #17: auto-grow with the text, cap 160px then scroll internally */
  const grow = () => {
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight, 160) + 'px';
  };
  const refreshSend = () => {
    /* gh #29: icon-only primary control - the name flips with the icon */
    const stopMode = !!state.busy[state.chatId] && !ta.value.trim()
      && !pending.length && !recording.file;
    send.disabled = uploading || picking || (recording.busy && !stopMode);
    send.textContent = stopMode ? '■' : '➤';
    send.classList.toggle('composer__stop', stopMode);
    const lbl = uploading ? 'Uploading audio' : stopMode ? 'Stop the running turn' : 'Send message';
    send.title = lbl;
    send.setAttribute('aria-label', lbl);
    rewindSync(chat);   /* #259: no Edit/Regenerate while a turn runs */
  };
  state.refreshSend = refreshSend;
  state.composer = { ta, pending, renderTray };   /* #259: chat-rewind.js */
  const submit = async () => {
    if (uploading || picking || recording.busy || !here()) return;
    const text = ta.value.trim();
    const file = recording.file;
    if (!text && !pending.length && !file) return;
    const attachments = pending.slice();
    if (file || pending.some(a => a.local)) {
      uploading = panel.inert = tray.inert = ta.readOnly = clip.disabled = true;
      mic.disabled = true;
      const progress = el('div', 'recording__status', 'Uploading audio…');
      progress.setAttribute('role', 'status');
      cInner.prepend(progress);
      refreshSend();
      try {
        for (const [i, a] of pending.entries()) {
          if (!a.local) continue;
          pending[i] = attachments[i] = await upload(a.local);
          if (!here()) return;
        }
        // Upload the recording last. No successful recording is cached on a draft.
        if (file) attachments.push(await upload(file));
        if (!here()) return;
      } catch (error) {
        if (here()) toast('Audio not sent. ' + error.message + ' Try Send again.', { error: true });
        return;
      } finally {
        progress.remove();
        uploading = panel.inert = tray.inert = ta.readOnly = clip.disabled = false;
        mic.disabled = !panel.hidden;
        renderTray();
      }
    }
    /* gh #74: never a silent no-op. With the socket down the message
       goes to the outbox: kept on this device, shown as waiting, and
       sent by itself, in order, when the connection returns. */
    if (rewindEditing()) {
      /* #259: an open edit sends through POST /rewind; a refusal keeps the text. */
      /* The answer clears the composer, so nothing may be attached or recorded meanwhile. */
      clip.disabled = mic.disabled = tray.inert = true;
      let sent = false;
      try { sent = await rewindSubmit(text, attachments); }
      finally { clip.disabled = tray.inert = false; mic.disabled = !panel.hidden; }
      if (!sent || !here()) return;
    } else if (!sendFrame(text, attachments)) {
      outboxAdd(chatId, text, attachments);
      reconnectNow();      /* the row says it is waiting; the line, the socket */
    }
    recording.discard();
    ta.value = '';
    pending.length = 0;
    renderTray();
    grow();
  };
  ta.onkeydown = (e) => {
    // Enter confirms an input-method candidate before it can send a message.
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); }
    /* #259: Esc leaves an edit; Up on an empty composer recalls the last message. */
    else if (e.key === 'Escape' && rewindCancel()) e.preventDefault();
    else if (e.key === 'ArrowUp' && !ta.value && !pending.length && !recording.file
             && rewindRecall()) e.preventDefault();
  };
  send.onclick = () => {
    if (send.classList.contains('composer__stop')) {
      /* gh #65: Stop answers for what it did. Discarding the response
         left the button lying about an inert press, which is the same
         defect as the stale flag that produced it. */
      memGuard(async () => {
        try {
          const r = await api('/api/chats/' + state.chatId + '/stop',
            { method: 'POST' });
          toast(r && r.stopped ? 'stopping the turn'
            : 'nothing was running');
          // Acknowledgement only signals cancellation. The live terminal
          // event ends the turn. A reconnect refreshes missed frames.
          if (!r?.stopped) await loadChats();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      });
    } else submit();
  };
  box.append(clip, mic, ta, send, fileIn);
  ta.oninput = () => { grow(); refreshSend(); };
  refreshSend();
  cInner.append(tray, panel, box, el('p', 'composer__hint', 'Enter to send · Shift+Enter newline'));
  comp.appendChild(cInner);
  const footer = el('div', 'composer__footer');
  footer.append(cInner.querySelector('.composer__hint'), extensionControl(false));
  cInner.appendChild(footer);
  chat.append(scroll, pill, comp);
  /* Keep the pill clear of the composer however tall it is (footer button,
     staged attachments, a multiline draft): the CSS bottom is only the
     fallback until the composer has been measured. */
  if (typeof ResizeObserver === 'function') {
    pillClearanceObserver.disconnect();
    pillClearanceObserver = new ResizeObserver(() => syncPillClearance());
    pillClearanceObserver.observe(comp);
  }
  root.textContent = '';
  root.append(el('h1', 'sr-only', 'Chat'), chat);
  /* gh #74: rows the server has never seen ride across redraws; the
     engine's queue is refetched below and owns the rest. */
  state.queued = state.queued.filter((e) => e.sending || e.failed || e.offline);
  const qcid = state.chatId;
  const reply = state.replyTarget;
  state.replyTarget = null;
  const evidenceSeq = state.evidenceSeq;
  state.evidenceSeq = null;
  // Retry only the history read. Remounting the composer would discard
  // typed text, attachments and any recording the user is reviewing.
  async function loadHistory() {
    let fetchInfo, q;
    try {
      [fetchInfo, q] = await Promise.all([fetchEvents(),
        api(`/api/chats/${qcid}/queued`).catch(() => [])]);
    } catch (error) {
      if (!here()) return;
      const retry = el('button', 'btn btn--primary', 'Try again');
      const notice = emptyState('alert', "Couldn’t load chat history",
        'Check your connection and try again. Your draft will stay in place.', retry);
      notice.setAttribute('role', 'alert');
      retry.onclick = () => {
        notice.remove();
        ta.focus({ preventScroll: true });
        loadHistory();
      };
      scroll.prepend(notice);
      return;
    }
    if (!here()) return;
    /* gh #24 reload parity: live engine queue paints the same rows;
       gh #74: unsent local rows are kept and paint on their chat. */
    state.queued = (Array.isArray(q) ? q : []).concat(state.queued);
    const jumpBottom = !!(fetchInfo && fetchInfo.hadNew) || !!state.chatForceBottom[qcid];
    delete state.chatForceBottom[qcid];
    if (jumpBottom) {
      delete state.chatScroll[qcid];
      try { sessionStorage.removeItem('tb-cs-' + qcid); } catch (e) { /* ignore */ }
    }
    renderChat(() => {
      if (state.llmSet && !inner.childElementCount && !state.busy[qcid]) {
        const intro = emptyState('chat', 'Start a conversation',
          'Ask a question or describe a task. Use the paperclip to add a file.');
        intro.classList.add('chat-start');
        scroll.appendChild(intro);
        if (document.activeElement === document.body) ta.focus({ preventScroll: true });
      }
      const replySeq = reply?.chatId === qcid && state.events.find(
        e => e.chat_id === qcid && e.id === reply.eventId && e.type === 'assistant_message')?.seq;
      const seq = replySeq || evidenceSeq;
      const target = seq && inner.querySelector(`[data-event-seq="${seq}"]`);
      if (target) {
        target.scrollIntoView({ block: 'center' });
        target.tabIndex = -1;
        target.focus({ preventScroll: true });
        pillSync();
        return;
      }
      const sc = $('.content');
      if (!sc) return;
      if (jumpBottom) {
        sc.scrollTop = sc.scrollHeight;
        pillSync();
        return;
      }
      let saved = state.chatScroll[state.chatId];
      const mem = sessionStorage.getItem('tb-cs-' + state.chatId);
      if (saved == null && mem != null) saved = Number(mem);
      sc.scrollTop = saved != null ? saved : sc.scrollHeight;
      pillSync();
    });
  }
  loadHistory();
}

async function fetchEvents(opts = {}) {
  const cid = state.chatId;
  const cached = !!state.chatLoaded[cid] && !opts.full;
  const beforeMax = maxSeq(cid);
  if (!cached) {
    state.events = state.events.filter((e) => e.chat_id !== cid);
    for (const k of handleEvent.seen) {
      if (k.startsWith(`${cid}:`)) handleEvent.seen.delete(k);
    }
  }
  /* gh #20: replay fills state.events only; renderChat paints once.
     gh #27: an already-loaded chat gap-fills with ?after=<lastSeq> instead
     of re-fetching the entire transcript with ?after=0 on every tap. */
  handleEvent.pause = true;
  let hadNew = false;
  try {
    if (!cached) {
      const evs = await api(`/api/chats/${cid}/events?after=0`);
      (Array.isArray(evs) ? evs : evs.events || [])
        .forEach((ev) => handleEvent(ev));
      state.chatLoaded[cid] = true;
    } else if (beforeMax > 0) {
      const evs = await api(`/api/chats/${cid}/events?after=${beforeMax}`);
      const list = Array.isArray(evs) ? evs : evs.events || [];
      list.forEach((ev) => handleEvent(ev));
      hadNew = maxSeq(cid) > beforeMax;
    }
  } finally {
    handleEvent.pause = false;
  }
  return {
    hadNew,
    events: state.events.filter((e) => e.chat_id === cid)
      .sort((a, b) => a.seq - b.seq),
  };
}
/* gh #18/#23: one owner for "pin to bottom only if already there, else
   pill" - renderChat, appendEvent and the token stream share it. */
function atBottom(sc) {
  return !sc || sc.scrollHeight - sc.scrollTop - sc.clientHeight < 60;
}

let pillNew = false;
/* gh #41: one owner for pill visibility - visible while more than one
   viewport from the bottom (activity-independent jump-to-latest) or
   while events piled up off-screen (the #18 reactive case); a scroll
   back to the bottom clears both claims. */
let pillClearanceObserver = typeof ResizeObserver === 'function'
  ? new ResizeObserver(() => {}) : { disconnect() {} };
function syncPillClearance() {
  const pill = $('.newmsg');
  const comp = document.querySelector('.composer');
  if (!pill || !comp || comp.offsetParent === null) return;
  const r = comp.getBoundingClientRect();
  if (r.height > 0) pill.style.bottom = `${Math.ceil(window.innerHeight - r.top + 8)}px`;
}
window.addEventListener('resize', () => syncPillClearance());
function pillSync() {
  const pill = $('.newmsg');
  const sc = $('.content');
  if (!pill || !sc) return;
  syncPillClearance();
  const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
  if (dist < 60) pillNew = false;
  const hide = !(dist > sc.clientHeight || pillNew);
  const hadFocus = hide && (document.activeElement === pill || pill.contains(document.activeElement));
  pill.hidden = hide;
  if (hadFocus) {
    const ta = $('.composer__ta');
    if (ta) ta.focus({ preventScroll: true });
  }
}

function pinOrPill(sc, wasBottom) {
  if (wasBottom) {
    if (sc) sc.scrollTop = sc.scrollHeight;
    pillNew = false;
  } else {
    pillNew = true;
  }
  pillSync();
}

/* gh #18: the scroller is .content, not .chat__scroll (which never
   overflows). Pin to bottom only when the user was already there;
   otherwise surface the new-messages pill. */
/* Boot-rendering a 1000+-event chat as one task blocked the main thread
   for seconds (receipt 2026-11-14: 1.11 s sync trigger for 1200
   chat-13-shaped rows). The fill is chunked across rAF tasks: append
   rows up to RENDER_CHUNK_MS per frame, continue on the next frame.
   fillGen cancels a stale fill when a newer render takes over;
   appendEvent sees `filling` and restarts rendering. Provisional blocks
   wait for the finish of the fill before restoring their live position.
   renderQueued defers to fill
   end; done (boot scroll restore) fires after the last row. A row whose
   render throws becomes a visible placeholder - one bad event cannot
   stop the fill or wedge the filling guard. */
const RENDER_CHUNK_MS = 12;
let fillGen = 0;
let filling = false;
function renderChat(done) {
  const inner = $('.chat__inner');
  if (!inner) return;
  const sc = $('.content');
  const wasBottom = atBottom(sc);
  streamClear();
  inner.textContent = '';
  const gen = ++fillGen;
  groupReset();
  filling = true;
  /* gh #114: a send during a slow history load keeps its pending row
     painted; fill events insert above it and settle it at fill end. */
  renderQueued();
  const evs = state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
  const rw = rewindPlan(evs);   /* #259: withdrawn rows go behind a stub */
  const ins = (node) => insertAboveQueued(inner, node);
  let i = 0;
  const step = () => {
    if (gen !== fillGen) return;
    const t0 = performance.now();
    while (i < evs.length) {
      try {
        if (!rw.take(evs[i], ins) && !ingestRun(evs[i], ins)) {
          const node = renderEvent(evs[i]);
          if (node) {
            node.dataset.eventSeq = evs[i].seq;
            insertAboveQueued(inner, node);
            recordExchangeRow(evs[i], node);
            rewindDecorate(evs[i], node);
          }
        }
      } catch (e) {
        /* One bad row must not wedge the chat: skip it visibly, keep
           filling, leave the console receipt (seq + error). */
        console.error('renderEvent failed at seq', evs[i].seq, e);
        inner.appendChild(el('div', 'bubble bubble--system',
          'This message could not be rendered.'));
      }
      i += 1;
      if (performance.now() - t0 > RENDER_CHUNK_MS && i < evs.length) {
        requestAnimationFrame(step);
        return;
      }
    }
    actFlush((node) => inner.appendChild(node));
    if (wasBottom) pinOrPill(sc, true);
    filling = false;
    renderStreamBlocks();
    queueSettled();
    renderQueued();
    pinOrPill(sc, wasBottom);
    markStalePictures();
    if (done) done();
    markChatRead(state.chatId);
  };
  step();
}
/* gh #20: one appended node per live event; a full renderChat() on every
   WS event re-rendered every bubble (markdown included) per token. */
function appendEvent(ev) {
  const inner = $('.chat__inner');
  const sc = $('.content');
  if (!inner) return;
  /* #259: a rewind changes rows already painted; the fill owns that. */
  if (filling || ev.type === 'rewind') { renderChat(); return; }
  const wasBottom = atBottom(sc);
  const ins = (node) => insertAboveQueued(inner, node);
  if (!ingestRun(ev, ins, { live: true })) {
    const node = renderEvent(ev);
    if (node) {
      /* gh #76: the seq is what the stale-picture pass reads back to
         find this row's event; skipping it left live-appended rows
         invisible to the pass, which is the bug the chip-state first
         shipped with. */
      node.dataset.eventSeq = ev.seq;
      insertAboveQueued(inner, node);
      recordExchangeRow(ev, node);
      rewindDecorate(ev, node);
    }
  }
  markStalePictures();
  pinOrPill(sc, wasBottom);
}

/* gh #23: live token paint. assistant_delta frames are transient (the
   engine publishes but never stores them); they accumulate in one
   provisional bubble that the first persisted event of the turn replaces.
   Reload replays persisted rows only - live view and history match.
   gh #38: channel:"reasoning" frames paint a separate dim bubble; the
   stored thinking row replaces it exactly like content rows replace
   theirs (one provisional bubble per channel, transient never stored). */
function streamAppend(ev) {
  if (!state.chatId || ev.chat_id !== state.chatId || state.view !== 'chat')
    return;
  if (state.showReason === 'off') return;
  const inner = $('.chat__inner');
  if (!inner) return;
  const sc = $('.content');
  const wasBottom = atBottom(sc);
  const think = !!(ev.payload && ev.payload.channel === 'reasoning');
  const key = think ? 'streamThink' : 'streamNode';
  if (!state[key]) {
    state[key] = el('div', thinkCls(think));
    state[key].appendChild(el('div', 'b__body'));
    if (think && state.streamNode) inner.insertBefore(state[key], state.streamNode);
    else insertAboveQueued(inner, state[key]);
  }
  state[key].firstChild.textContent += (ev.payload && ev.payload.text) || '';
  pinOrPill(sc, wasBottom);
}

function thinkCls(think) {
  return think ? 'bubble bubble--think bubble--stream'
    : 'bubble bubble--agent bubble--stream';
}

function streamClear() {
  if (state.streamNode) state.streamNode.remove();
  state.streamNode = null;
  if (state.streamThink) state.streamThink.remove();
  state.streamThink = null;
}

/* gh #24: bubbles and the live stream insert above the pending rows,
   so rows hold the bottom of the column without per-token re-append
   churn (the churn made rows flicker out from under real clicks). */
function insertAboveQueued(inner, node) {
  const first = inner.querySelector('.queued-row');
  if (first) inner.insertBefore(node, first);
  else inner.appendChild(node);
}

/* gh #24: messages sent while a turn runs wait as pending rows below
   the live output. Rows mirror engine state: a queued frame adds one;
   cancel (unqueued) or the drain echo (user_message carrying qid)
   removes it; drawChat refetches the snapshot so a reload matches. */
function queueSet(ev) {
  if (!state.chatId || ev.chat_id !== state.chatId) return;
  const p = ev.payload || {};
  state.queued = state.queued.filter((i) => i.qid !== p.qid);
  state.queued.push({ qid: p.qid, text: p.text,
                      attachments: p.attachments || [],
                      chat: ev.chat_id });
  renderQueued();
}

function queueDel(qid) {
  const n = state.queued.length;
  state.queued = state.queued.filter((i) => i.qid !== qid);
  if (state.queued.length !== n) renderQueued();
}

/* gh #114: while history is loading (fetch paused) or filling, the echo
   must not retire the local row — the bubble is not painted yet. The
   history paint owns the transition and queueSettled retires the row in
   the same frame its bubble lands. */
function queueEcho(qid) {
  if (handleEvent.pause || filling) return;
  queueDel(qid);
}

/* gh #114: a persisted user_message carrying the client qid is now on
   screen; drop its pending row so the message is painted once. */
function queueSettled() {
  if (!state.queued.length) return;
  const ids = new Set();
  for (const ev of state.events) {
    if (ev.chat_id === state.chatId && ev.type === 'user_message'
        && ev.payload && ev.payload.qid != null) ids.add(ev.payload.qid);
  }
  if (!ids.size) return;
  state.queued = state.queued.filter((i) => !ids.has(i.qid));
}

/* gh #74: the local pending row. The frame carries a client qid so the
   echo — the direct user_message or the busy queued frame — retires
   this exact row; if neither lands inside the window, the row says
   failed and offers Retry instead of letting the message evaporate. */
const SEND_TIMEOUT_MS = 8000;
function sendFrame(text, atts) {
  if (!state.ws || state.ws.readyState !== 1) return false;
  const qid = Date.now() * 100 + Math.floor(Math.random() * 100);
  const frame = { type: 'user_message', text, qid };
  if (atts.length) frame.attachments = atts.map((a) => a.id);
  state.ws.send(JSON.stringify(frame));
  state.queued.push({ qid, text, attachments: atts.slice(),
                      sending: true, chat: state.chatId });
  renderQueued();
  setTimeout(() => {
    const it = state.queued.find((x) => x.qid === qid);
    if (it && it.sending) {
      it.sending = false;
      it.failed = true;
      renderQueued();
    }
  }, SEND_TIMEOUT_MS);
  return true;
}

/* gh #74: the bounded form of the old 6×300 ms blind retry — the send
   fires the moment the fresh socket actually opens. */
function waitSocket(ms) {
  return new Promise((res) => {
    const t0 = Date.now();
    const iv = setInterval(() => {
      if (state.ws && state.ws.readyState === 1) {
        clearInterval(iv); res(true);
      } else if (Date.now() - t0 > ms) {
        clearInterval(iv); res(false);
      }
    }, 100);
  });
}

function renderQueued() {
  const inner = $('.chat__inner');
  if (!inner) return;
  inner.querySelectorAll('.queued-row').forEach((n) => n.remove());
  /* gh #74: a row that lands below the fold is a message the user
     cannot see they sent. Chase the bottom only when the view was
     already pinned there; a scrolled-up reader keeps their place. */
  const sc = $('.content');
  const pinned = !!sc
    && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 80;
  const act = (path, method) => api(path, { method }).catch((e) => {
    if (!/not queued/.test(e.message)) toast(e.message, { error: true });
  });
  for (const item of state.queued) {
    /* gh #74: unsent local rows ride across chat switches inside the
       module-level list; only the owning chat paints them. */
    if (item.chat && item.chat !== state.chatId) continue;
    const cls = 'queued-row'
      + (item.offline ? ' queued-row--offline' : '')
      + (item.sending ? ' queued-row--sending' : '')
      + (item.failed ? ' queued-row--failed' : '');
    const row = el('div', cls);
    row.append(el('div', 'queued-row__text', item.text));
    /* gh #45: the queued frame carries attachment rows; the pending
       row names them so a mid-turn send shows what rides with it. */
    if (item.attachments && item.attachments.length) {
      row.append(el('div', 'queued-row__atts',
        item.attachments.map((a) => a.name).join(', ')));
    }
    const acts = el('div', 'queued-row__acts');
    if (item.offline) {
      acts.append(el('span', 'queued-row__meta', 'waiting for a connection'));
      const drop = el('button', 'queued-row__btn', '✕');
      drop.title = 'Do not send this message';
      drop.onclick = () => outboxDrop(item.qid);
      acts.append(drop);
    } else if (item.sending) {
      acts.append(el('span', 'queued-row__meta', 'sending…'));
    } else if (item.failed) {
      acts.append(el('span', 'queued-row__meta', 'not delivered'));
      const retry = el('button', 'queued-row__btn', 'Retry');
      retry.title = 'Send this message again';
      retry.onclick = () => {
        state.queued = state.queued.filter((x) => x !== item);
        if (!sendFrame(item.text, item.attachments || [])) {
          state.queued.push(item);
          setConn('reconnecting…');
          toast('still offline — the message waits here',
            { error: true });
          renderQueued();
        }
      };
      const drop = el('button', 'queued-row__btn', '✕');
      drop.title = 'Drop this undelivered message';
      drop.onclick = () => {
        state.queued = state.queued.filter((x) => x !== item);
        renderQueued();
      };
      acts.append(retry, drop);
    } else {
      const send = el('button', 'queued-row__btn', 'Send now');
      send.title = 'Stop this turn and send it next';
      send.onclick = () => act(
        `/api/chats/${state.chatId}/queue/${item.qid}/force`, 'POST');
      const kill = el('button', 'queued-row__btn', '✕');
      kill.title = 'Cancel this queued message';
      kill.onclick = () => act(
        `/api/chats/${state.chatId}/queue/${item.qid}`, 'DELETE');
      acts.append(send, kill);
    }
    row.append(acts);
    inner.appendChild(row);
  }
  if (pinned && sc) sc.scrollTop = sc.scrollHeight;
}

/* The outbox: messages written with no connection. They live in
   localStorage (so a reload or a closed app keeps them), belong to the
   account that wrote them (by email: /api/me carries no id), show as "waiting for a connection" rows, and
   are sent in order the moment a socket opens -- the open chat's over its
   own socket, any other chat's over a short side socket. An item leaves
   storage before it is sent and returns if the send cannot happen, so a
   crash mid-flush can lose the send attempt, never duplicate it. */
function outboxRead() {
  try { return JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]'); }
  catch (e) { return []; }
}

function outboxWrite(list) {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(list)); }
  catch (e) { /* storage full or private mode: the rows stay in memory */ }
}

function outboxAdd(chat, text, atts) {
  outboxWrite([...outboxRead(), {
    oid: Date.now() * 100 + Math.floor(Math.random() * 100), chat, text,
    attachments: (atts || []).map((a) => ({ id: a.id, name: a.name })),
    who: state.user && state.user.email }]);
  outboxPaint();
}

function outboxDrop(oid) {
  outboxWrite(outboxRead().filter((o) => o.oid !== oid));
  outboxPaint();
}

function outboxPaint() {
  state.queued = state.queued.filter((x) => !x.offline);
  const who = state.user && state.user.email;
  for (const o of outboxRead()) {
    if (!who || o.who !== who) continue;
    state.queued.push({ qid: o.oid, text: o.text, chat: o.chat,
      attachments: o.attachments || [], offline: true });
  }
  renderQueued();
}

function outboxFrame(o) {
  const f = { type: 'user_message', text: o.text };
  if (o.attachments && o.attachments.length) {
    f.attachments = o.attachments.map((a) => a.id);
  }
  return f;
}

/* Send one other chat's waiting messages over a socket of its own; after=
   the far future, so the server replays nothing back. */
function outboxSide(chat, items) {
  return new Promise((resolve) => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    let ws;
    try {
      ws = new WebSocket(`${proto}://${location.host}/ws/chat/${chat}`
        + `?after=${Number.MAX_SAFE_INTEGER}`);
    } catch (e) { resolve(false); return; }
    let settled = false;
    const end = (ok) => { if (!settled) { settled = true; resolve(ok); } };
    const timer = setTimeout(() => { end(false); try { ws.close(); } catch (e) { /* gone */ } }, 8000);
    ws.onopen = () => {
      clearTimeout(timer);
      items.forEach((o) => ws.send(JSON.stringify(outboxFrame(o))));
      end(true);
      setTimeout(() => ws.close(), 1500);
    };
    ws.onerror = () => { clearTimeout(timer); end(false); };
  });
}

let outboxBusy = false;
async function outboxFlush() {
  if (outboxBusy || !state.user) return;
  const all = outboxRead();
  const mine = all.filter((o) => o.who === state.user.email);
  if (!mine.length) return;
  outboxBusy = true;
  outboxWrite(all.filter((o) => o.who !== state.user.email));
  const back = [];
  try {
    const chats = [...new Set(mine.map((o) => o.chat))];
    for (const chat of chats) {
      const items = mine.filter((o) => o.chat === chat);
      if (chat === state.chatId && state.ws && state.ws.readyState === 1) {
        for (const o of items) {
          if (!sendFrame(o.text, o.attachments || [])) back.push(o);
        }
      } else if (!(await outboxSide(chat, items))) {
        back.push(...items);
      }
    }
  } finally {
    if (back.length) outboxWrite([...outboxRead(), ...back]);
    outboxBusy = false;
    outboxPaint();
  }
}

/* gh #20: placeholder rows painted synchronously; draw() removes them
   when the async view resolves, so tab switches never flash blank. */
function drawSkeleton() {
  const wrap = el('div', 'skeleton');
  wrap.append(el('div', 'skeleton__row'), el('div', 'skeleton__row'),
    el('div', 'skeleton__row'));
  return wrap;
}

function fmtSize(n) {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

/* gh #52: the two row affordances. Download always (raw route, the
   server sets attachment disposition with the original filename);
   Preview only for inline-safe unpreviewable kinds, opened in a
   browser tab so no attached content ever runs in this origin's
   chrome. */
function dlBtn(name, raw) {
  const a = el('a', 'b__attach__dlbtn', '⬇');
  a.href = raw;
  a.setAttribute('download', name);
  a.title = `Download ${name}`;
  return a;
}

function openBtn(name, raw, mime, size) {
  const a = el('a', 'b__attach__open', 'Preview ↗');
  a.href = `${raw}?inline=1`;
  a.target = '_blank';
  a.rel = 'noopener';
  a.title = `Preview ${name}`;
  a.addEventListener('click', (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    if (typeof openFilePreview === 'function') {
      e.preventDefault();
      openFilePreview({
        name,
        mime: mime || '',
        size: size | 0,
        preview_url: `${raw}?inline=1`,
        download_url: raw,
      });
    }
  });
  return a;
}
