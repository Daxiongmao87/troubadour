/* Troubadour SPA - The chat view: composer, history fetch/render, scroll pinning, the live stream and the send queue.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* ---------------- chat ---------------- */

/* Per-chat composer draft persistence (#243): keeps unsent text and staged
   attachment chips across tab switches, chat switches, and web reloads for
   the signed-in user only. Local un-uploaded media files stay in memory only;
   uploaded attachment metadata rides in sessionStorage too. */
const CHAT_DRAFTS_KEY = 'tb-chat-drafts';
const chatDrafts = new Map();

function draftOwner() {
  return (state.user && state.user.email) ? String(state.user.email) : '';
}

function readStoredDrafts(who) {
  try {
    const raw = sessionStorage.getItem(CHAT_DRAFTS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.who !== who || typeof parsed.drafts !== 'object') return {};
    return parsed.drafts || {};
  } catch (e) { return {}; }
}

function writeStoredDrafts(who, drafts) {
  try {
    const keys = Object.keys(drafts);
    if (!who || !keys.length) sessionStorage.removeItem(CHAT_DRAFTS_KEY);
    else sessionStorage.setItem(CHAT_DRAFTS_KEY, JSON.stringify({ who, drafts }));
  } catch (e) { /* private mode or storage full: in-memory map stands */ }
}

function saveChatDraft(chatId, text, atts) {
  const who = draftOwner();
  if (!who || !chatId) return;
  const key = `${who}:${chatId}`;
  const cleanText = typeof text === 'string' ? text : '';
  const memAtts = Array.isArray(atts) ? atts.map((a) => ({ ...a })) : [];
  const storedAtts = memAtts
    .filter((a) => !a.local && a.id != null)
    .map((a) => ({ id: a.id, name: a.name, mime: a.mime || '', size: a.size | 0 }));
  if (!cleanText && !memAtts.length) chatDrafts.delete(key);
  else chatDrafts.set(key, { text: cleanText, attachments: memAtts });
  const stored = readStoredDrafts(who);
  if (!cleanText && !storedAtts.length) delete stored[String(chatId)];
  else stored[String(chatId)] = { text: cleanText, attachments: storedAtts };
  writeStoredDrafts(who, stored);
}

function loadChatDraft(chatId) {
  const who = draftOwner();
  if (!who || !chatId) return null;
  const mem = chatDrafts.get(`${who}:${chatId}`);
  if (mem) return mem;
  const stored = readStoredDrafts(who)[String(chatId)];
  if (!stored) return null;
  return {
    text: typeof stored.text === 'string' ? stored.text : '',
    attachments: Array.isArray(stored.attachments) ? stored.attachments : [],
  };
}

function clearChatDraft(chatId) {
  saveChatDraft(chatId, '', []);
}

function clearAllChatDrafts() {
  chatDrafts.clear();
  try { sessionStorage.removeItem(CHAT_DRAFTS_KEY); } catch (e) { /* private mode */ }
}

/* Single-flight stop guard (#244): prevents duplicate /stop requests and
   drives the immediate disabled/aria-busy state on the Stop button until
   the turn settles or /stop fails. */
let stoppingChatId = null;

window.addEventListener('keydown', (e) => {
  if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.repeat) return;
  if (state.view !== 'chat' || !state.chatId || !state.busy[state.chatId]) return;
  const isEsc = e.key === 'Escape' && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey;
  const isCtrlDot = e.key === '.' && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey;
  if (!isEsc && !isCtrlDot) return;
  if (isEsc && (document.querySelector('.overlay')
      || document.querySelector('.sidebar.open')
      || document.querySelector('.menu'))) return;
  if (isEsc && e.target && e.target.tagName === 'SELECT') return;
  e.preventDefault();
  if (typeof state.triggerStop === 'function') state.triggerStop();
});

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

/* The app header already sits outside .content. Account for the sticky
   composer inside it, including drafts or attachments that change its height. */
function trackChatComposer(scroller, composer) {
  const measure = () => {
    scroller.style.setProperty('--chat-composer-height', composer.offsetHeight + 'px');
  };
  measure();
  const observer = new ResizeObserver(measure);
  observer.observe(composer);
  window.addEventListener('resize', measure);
  return () => {
    observer.disconnect();
    window.removeEventListener('resize', measure);
    scroller.style.removeProperty('--chat-composer-height');
    draw._releaseChatComposer = null;
  };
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
  scroll.id = 'chat-conversation';
  scroll.tabIndex = -1;
  scroll.setAttribute('role', 'region');
  scroll.setAttribute('aria-label', 'Conversation');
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
  ta.id = 'chat-composer';
  ta.placeholder = composerHint();
  ta.setAttribute('aria-label', 'Message your agent');
  ta.rows = 1;
  const send = el('button', 'composer__send', '➤');
  const stopBtn = el('button', 'composer__stop composer__stop-extra', '■');
  stopBtn.type = 'button';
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
  let restoringDraft = false;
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
    if (!restoringDraft) saveChatDraft(chatId, ta.value, pending);
    refreshSend();
  };
  clip.onclick = () => fileIn.click();
  /* gh #249: the paperclip, a paste and a drop stage files the same way.
     Not while an audio upload holds the composer (clip disabled). */
  const stage = async (files) => {
    if (clip.disabled || !files.length) return;
    picking = true;
    refreshSend();
    try {
      for (const f of files) {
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
      picking = false;
      renderTray();
    }
  };
  fileIn.onchange = () => stage(Array.from(fileIn.files)).finally(() => { fileIn.value = ''; });
  // a pasted screenshot can arrive nameless; name it by its type
  const named = (f) => (f.name ? f : new File([f], `pasted.${(f.type.split('/')[1] || 'png')}`, { type: f.type }));
  ta.addEventListener('paste', (e) => {
    const files = Array.from(e.clipboardData?.files || []);
    if (!files.length) return; // plain text pastes as usual
    e.preventDefault();
    stage(files.map(named));
  });
  /* Drop target: the whole chat column. Enter/leave fire for every child,
     so a depth count decides when the highlight goes. */
  let dragDepth = 0;
  const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes('Files');
  const dropOff = () => { dragDepth = 0; chat.classList.remove('chat--drop'); };
  chat.addEventListener('dragenter', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth += 1;
    chat.classList.add('chat--drop');
  });
  chat.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = clip.disabled ? 'none' : 'copy';
  });
  chat.addEventListener('dragleave', (e) => {
    if (hasFiles(e) && --dragDepth <= 0) dropOff();
  });
  chat.addEventListener('drop', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dropOff();
    stage(Array.from(e.dataTransfer.files).map(named));
  });
  /* gh #17: auto-grow with the text, cap 160px then scroll internally */
  const grow = () => {
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight, 160) + 'px';
  };
  const refreshSend = () => {
    /* gh #29 / #244: keep Stop reachable even when drafting or staging files.
       When busy with an empty composer, send itself acts as the single Stop
       control; when busy with draft text or attachments, mount stopBtn beside
       send so both steering/queueing and stopping stay one click away. */
    const busy = !!state.busy[state.chatId];
    if (!busy && stoppingChatId === state.chatId) stoppingChatId = null;
    const stopping = busy && stoppingChatId === state.chatId;
    const hasDraft = !!(ta.value.trim() || pending.length || recording.file);
    const stopMode = busy && !hasDraft;
    const showExtraStop = busy && hasDraft;
    const stopLbl = stopping ? 'Stopping the running turn…' : 'Stop the running turn';
    send.disabled = uploading || picking || (recording.busy && !stopMode);
    send.textContent = stopMode ? '■' : '➤';
    send.classList.toggle('composer__stop', stopMode);
    send.classList.toggle('composer__stop--pending', stopMode && stopping);
    if (stopMode && stopping) {
      send.setAttribute('aria-disabled', 'true');
      send.setAttribute('aria-busy', 'true');
    } else {
      send.removeAttribute('aria-disabled');
      send.removeAttribute('aria-busy');
    }
    const lbl = uploading ? 'Uploading audio' : stopMode ? stopLbl : 'Send message';
    send.title = lbl;
    send.setAttribute('aria-label', lbl);
    if (showExtraStop) {
      stopBtn.classList.toggle('composer__stop--pending', stopping);
      if (stopping) {
        stopBtn.setAttribute('aria-disabled', 'true');
        stopBtn.setAttribute('aria-busy', 'true');
      } else {
        stopBtn.removeAttribute('aria-disabled');
        stopBtn.removeAttribute('aria-busy');
      }
      stopBtn.title = stopLbl;
      stopBtn.setAttribute('aria-label', stopLbl);
      if (stopBtn.parentNode !== box) box.insertBefore(stopBtn, send);
    } else if (stopBtn.parentNode === box) {
      const hadFocus = document.activeElement === stopBtn || stopBtn.contains(document.activeElement);
      stopBtn.remove();
      if (hadFocus && ta.isConnected) ta.focus({ preventScroll: true });
    }
    rewindSync(chat);   /* #259: no Edit/Regenerate while a turn runs */
  };
  state.refreshSend = refreshSend;
  state.composer = { ta, pending, renderTray };   /* #259: chat-rewind.js */
  const triggerStop = () => {
    const cid = state.chatId;
    if (!cid || !state.busy[cid] || stoppingChatId === cid) return;
    /* gh #65 / #244: Stop answers for what it did and disables immediately
       while in flight so duplicate /stop requests cannot stack. */
    memGuard(async () => {
      if (!state.busy[cid] || stoppingChatId === cid) return;
      stoppingChatId = cid;
      refreshSend();
      if (typeof setStatus === 'function') setStatus('status', 'stopping…');
      try {
        const r = await api('/api/chats/' + cid + '/stop', { method: 'POST' });
        if (!r?.stopped) toast('nothing was running');
        else if (state.busy[cid]) toast('stopping the turn');
        if (!r?.stopped) {
          if (stoppingChatId === cid) stoppingChatId = null;
          await loadChats();
          refreshSend();
        }
      } catch (e) {
        if (stoppingChatId === cid) stoppingChatId = null;
        refreshSend();
        toast(String(e.message || e), { error: true });
      }
    });
  };
  state.triggerStop = triggerStop;
  stopBtn.onclick = () => triggerStop();
  state.recallToComposer = (text, atts) => {
    if (!here()) return;
    const cur = ta.value;
    ta.value = cur.trim() ? (text ? `${text}\n${cur}` : cur) : (text || '');
    if (Array.isArray(atts) && atts.length) {
      for (const a of atts) {
        if (a && a.id && !pending.some((p) => p.id === a.id)) {
          pending.push({ id: a.id, name: a.name || 'file' });
        }
      }
      renderTray();
    }
    grow();
    saveChatDraft(chatId, ta.value, pending);
    refreshSend();
    ta.focus({ preventScroll: true });
    ta.setSelectionRange(ta.value.length, ta.value.length);
  };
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
    clearChatDraft(chatId);
    renderTray();
    grow();
  };
  ta.onkeydown = (e) => {
    // Enter confirms an input-method candidate before it can send a message.
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); return; }
    /* #259: Esc leaves an edit; Up on an empty composer recalls the last message.
       A message still queued is recalled first (#246). */
    if (e.key === 'Escape' && rewindCancel()) { e.preventDefault(); return; }
    if (e.key === 'ArrowUp' && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey
        && !ta.value && !pending.length && !recording.file) {
      const mine = state.queued.filter((x) => (!x.chat || x.chat === state.chatId) && !x.sending);
      const last = mine[mine.length - 1];
      if (last) { e.preventDefault(); recallQueuedItem(last); }
      else if (rewindRecall()) e.preventDefault();
    }
  };
  send.onclick = () => {
    if (send.classList.contains('composer__stop')) triggerStop();
    else submit();
  };
  restoringDraft = true;
  const savedDraft = loadChatDraft(chatId);
  if (savedDraft) {
    if (savedDraft.text) ta.value = savedDraft.text;
    if (savedDraft.attachments && savedDraft.attachments.length) {
      pending.push(...savedDraft.attachments.map((a) => ({ ...a })));
    }
  }
  box.append(clip, mic, ta, send, fileIn);
  ta.oninput = () => { grow(); saveChatDraft(chatId, ta.value, pending); refreshSend(); };
  renderTray();
  restoringDraft = false;
  cInner.append(tray, panel, box, el('p', 'composer__hint', 'Enter to send · Shift+Enter newline'),
    extensionChatStatus());
  comp.appendChild(cInner);
  // Keep the live region mounted outside the history and token renderers.
  const announcer = el('div', 'chat__announcer sr-only');
  announcer.setAttribute('aria-live', 'polite');
  announcer.setAttribute('aria-atomic', 'true');
  chat.append(scroll, pill, comp, announcer);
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
  draw._releaseChatComposer = trackChatComposer(root.closest('.content'), comp);
  if (ta.value) grow();
  /* gh #74: rows the server has never seen ride across redraws; the
     engine's queue is refetched below and owns the rest. */
  state.queued = state.queued.filter((e) => e.sending || e.failed || e.offline);
  const qcid = state.chatId;
  const reply = state.replyTarget;
  state.replyTarget = null;
  const evidenceSeq = state.evidenceSeq;
  state.evidenceSeq = null;
  /* Paint state.events for qcid and restore the reader's place: the
     reply/evidence target, the bottom when jumpBottom, else the saved
     offset. */
  function paint(jumpBottom) {
    if (jumpBottom) {
      delete state.chatScroll[qcid];
      try { sessionStorage.removeItem('tb-cs-' + qcid); } catch (e) { /* ignore */ }
    }
    scroll.querySelector('.chat-start')?.remove();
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
  // Retry only the history read. Remounting the composer would discard
  // typed text, attachments and any recording the user is reviewing.
  async function loadHistory() {
    /* gh #247: a chat already loaded in this page has its events in
       state.events. Paint them now and gap-fill behind the paint, instead
       of showing nothing until /events and /queued answer. */
    const cached = !!state.chatLoaded[qcid];
    if (cached) {
      const force = !!state.chatForceBottom[qcid];
      delete state.chatForceBottom[qcid];
      paint(force);
    }
    let fetchInfo, q;
    try {
      [fetchInfo, q] = await Promise.all([fetchEvents(),
        api(`/api/chats/${qcid}/queued`).catch(() => [])]);
    } catch (error) {
      if (!here()) return;
      // the painted transcript stands; the socket's resume gap-fills later
      if (cached) return;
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
    if (cached) {
      // events that arrived while away (or during the fetch) jump to the
      // bottom as before; otherwise only the engine's queue is new
      if (fetchInfo && fetchInfo.hadNew) paint(true);
      else renderQueued();
      return;
    }
    const jumpBottom = !!(fetchInfo && fetchInfo.hadNew) || !!state.chatForceBottom[qcid];
    delete state.chatForceBottom[qcid];
    paint(jumpBottom);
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
    if (typeof syncWorkingIndicator === 'function') syncWorkingIndicator();
    queueSettled();
    renderQueued();
    pinOrPill(sc, wasBottom);
    markStalePictures();
    if (done) done();
    markChatRead(state.chatId);
  };
  step();
}
// One diagnostic per unknown type in this page, including transcript replay.
const warnedEventTypes = new Set();

function unsupportedEventRow(ev) {
  const kind = String(ev.type);
  if (!warnedEventTypes.has(kind)) {
    warnedEventTypes.add(kind);
    // The counter is local. Event text stays out of diagnostic output.
    console.warn('Unsupported chat event:', warnedEventTypes.size);
  }
  const row = el('div', 'bubble bubble--system bubble--unsupported');
  row.title = kind;
  row.tabIndex = 0; // The row is reachable without a pointer.
  row.appendChild(el('div', 'b__body', 'Unsupported event'));
  const date = new Date(ev.created_at * 1000);
  if (Number.isFinite(ev.created_at) && Number.isFinite(date.getTime())) {
    const meta = el('div', 'b__meta b__meta--on-demand');
    const time = el('time', null, date.toLocaleTimeString());
    time.dateTime = date.toISOString();
    meta.appendChild(time);
    row.appendChild(meta);
  }
  return row;
}

function announceChatEvent(ev) {
  const live = $('.chat__announcer');
  if (!live) return;
  const p = ev.payload || {};
  const text = ev.type === 'assistant_message' ? 'Assistant reply ready.'
    : ev.type === 'notice' ? [p.title || 'Update', p.text].filter(Boolean).join('. ') : '';
  // Use a fresh addition even if consecutive replies have the same status.
  if (text) {
    live.textContent = '';
    live.appendChild(el('span', null, text));
  }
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
  if (typeof clearWorkingIndicator === 'function') clearWorkingIndicator();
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
  if (typeof clearWorkingIndicator === 'function') clearWorkingIndicator();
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
