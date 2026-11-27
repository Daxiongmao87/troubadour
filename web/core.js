/* Troubadour SPA — vanilla JS, no build step, no CDN deps.
   Talks to the REST + WS contract (see SPEC.md). Data is rendered with
   textContent only; never innerHTML with server data. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const state = {
  user: null, chats: [], chatId: null, ws: null, view: 'chat', busy: {},
  events: [], theme: localStorage.getItem('tb-theme') || 'light',
  paneOpen: localStorage.getItem('tb-pane') === '1',
  takeover: false, sandboxStatus: '', memName: 'MEMORY', memBase: null,
  sbPaused: false, sbFailed: null, sbEnsuring: false,
  chatScroll: {}, tabScroll: {}, streamNode: null, streamThink: null,
  showReason: 'collapsed', errors: [], llmSet: true, agentOpen: false,
  queued: [],
  /* gh #64: this flag governs the agent's own transcripts. The storage
     key predates the rename and stays put so a saved preference
     survives the upgrade. */
  showAgent: localStorage.getItem('tb-showside') === '1',
};

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

/* Toast stack (gh #12): errors get role=alert, a red style, a longer
   window, click-to-dismiss, a persistent error log, and an optional
   action button (used by delete-undo). Max 3 on screen. */
function toast(msg, opts = {}) {
  const box = $('#toasts');
  const t = el('div', 'toast' + (opts.error ? ' toast--error' : ''));
  t.appendChild(document.createTextNode(msg));
  if (opts.error) {
    t.setAttribute('role', 'alert');
    state.errors.push({ at: Date.now(), msg });
    if (state.errors.length > 30) state.errors.shift();
  }
  let dead = false;
  const kill = () => { if (!dead) { dead = true; t.remove(); } };
  if (opts.action) {
    const b = el('button', 'toast__action', opts.action.label);
    b.onclick = (e) => { e.stopPropagation(); opts.action.fn(); kill(); };
    t.appendChild(b);
  } else {
    t.onclick = kill;
  }
  box.appendChild(t);
  while (box.children.length > 3) box.firstChild.remove();
  setTimeout(kill, opts.ms || (opts.error ? 9000 : 3500));
}

/* A failed request's message, always one string (audit R-1): the
   server sends {"detail": "..."}; a list of validation errors is
   flattened instead of reaching a toast as "[object Object]". */
function errorDetail(body) {
  const d = body && body.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) {
    return d.map((x) => (x && x.msg) || String(x)).join('; ');
  }
  return '';
}

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, {
      method: opts.method || (opts.body ? 'POST' : 'GET'),
      credentials: 'same-origin',
      headers: opts.body ? { 'Content-Type': 'application/json' } : {},
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
  } catch (e) {
    /* fetch rejects only when no response arrived at all */
    throw new Error("can't reach the server - check your connection");
  }
  if (!res.ok) {
    let d = '';
    try { d = errorDetail(await res.json()); } catch (e) { /* keep */ }
    if (res.status === 401) { state.user = null; renderAuth(); throw new Error(d || 'not signed in'); }
    throw new Error(d || res.statusText || String(res.status));
  }
  return res.status === 204 ? null : res.json();
}

/* Small custom modal replacing window.prompt (gh #10). */
function promptModal(title, value, onok) {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, title));
  const i = el('input'); i.value = value || '';
  card.appendChild(i);
  const row = el('div', 'modal__row');
  const no = el('button', 'btn btn--ghost btn--sm', 'Cancel');
  const ok = el('button', 'btn btn--primary btn--sm', 'Save');
  no.onclick = () => ov.remove();
  ok.onclick = () => { ov.remove(); onok(i.value); };
  i.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); ok.onclick(); } };
  row.append(no, ok);
  card.appendChild(row);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
  i.focus();
}

/* gh #26: unsaved memory text is silently destroyed by any re-render
   of the Settings view — tab clicks, sidebar actions, and the pane
   toggle all rebuild the textarea. memGuard gates every such redraw
   behind a confirm; beforeunload covers closing the tab. The modal
   mirrors promptModal (gh #10 replaced native dialogs). */
function confirmModal(title, okLabel, onok, cancelLabel = 'Keep editing') {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, title));
  const row = el('div', 'modal__row');
  const no = el('button', 'btn btn--ghost btn--sm', cancelLabel);
  const ok = el('button', 'btn btn--danger-ghost btn--sm', okLabel);
  no.onclick = () => ov.remove();
  ok.onclick = () => { ov.remove(); onok(); };
  row.append(no, ok);
  card.appendChild(row);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
  no.focus();
}
function modalForm(title, fields, onSave) {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, title));
  const inputs = {};
  fields.forEach((f) => {
    if (f.type === 'note') {
      card.appendChild(el('div', 'field__note', f.text || f.label));
      return;
    }
    const wrap = el('div', 'field');
    const lab = el('label', null, f.label);
    let inp;
    if (f.type === 'select') {
      inp = el('select');
      (f.options || []).forEach((o) => {
        const opt = el('option', null, o.label || o.value || o);
        opt.value = (o.value !== undefined ? o.value : (o.label || o));
        if (f.value === opt.value) opt.selected = true;
        inp.appendChild(opt);
      });
    } else if (f.type === 'checkbox') {
      inp = el('input'); inp.type = 'checkbox'; inp.checked = !!f.value;
    } else if (f.type === 'textarea') {
      inp = el('textarea'); inp.value = f.value || '';
    } else {
      inp = el('input'); inp.type = f.type || 'text'; inp.value = f.value || '';
    }
    if (f.placeholder) inp.placeholder = f.placeholder;
    else inp.placeholder = f.label;
    if (f.id) inp.id = f.id;
    wrap.append(lab, inp);
    card.appendChild(wrap);
    inputs[f.key] = inp;
  });
  const err = el('div', 'field__hint', '');
  err.style.color = 'var(--danger)';
  card.appendChild(err);
  const row = el('div', 'modal__row');
  const cancel = el('button', 'btn btn--ghost btn--sm', 'Cancel');
  const save = el('button', 'btn btn--primary btn--sm', 'Save');
  cancel.onclick = () => ov.remove();
  save.onclick = async () => {
    const vals = {};
    Object.keys(inputs).forEach((k) => {
      const inp = inputs[k];
      vals[k] = (inp.type === 'checkbox') ? inp.checked : inp.value;
    });
    try {
      await onSave(vals, err);
      ov.remove();
    } catch (e) {
      err.textContent = String(e.message || e);
    }
  };
  row.append(cancel, save);
  card.appendChild(row);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
  const first = Object.values(inputs)[0];
  if (first && first.focus) first.focus();
  return ov;
}

function memDirty() {
  const ta = $('.memory__ta');
  return !!ta && typeof state.memBase === 'string'
    && ta.value !== state.memBase;
}
function memGuard(fn) {
  if (!memDirty()) { fn(); return; }
  confirmModal(`Discard changes to ${state.memName}?`, 'Discard', fn);
}
/* gh #26: one choke point for view changes — any redraw of Settings
   while dirty asks instead of discarding. */
function nav(view) {
  memGuard(() => { state.view = view; draw(); });
}
window.onbeforeunload = (e) => {
  if (memDirty()) { e.preventDefault(); e.returnValue = ''; }
};

/* ---------------- auth ---------------- */

function renderAuth() {
  disconnectWs();
  const app = $('#app');
  app.textContent = '';
  let mode = 'login';
  const draw = () => {
    app.textContent = '';
    const wrap = el('div', 'auth');
    const card = el('div', 'auth__card');
    const head = el('div', 'auth__head');
    head.appendChild(el('span', 'wordmark', 'T'));
    head.appendChild(el('h1', null, mode === 'login' ? 'Sign in' : 'Create account'));
    head.appendChild(el('p', 'auth__sub', 'Your personal agent sandbox'));
    card.appendChild(head);
    /* gh #5: a real <form> gives Enter-to-submit and required-field
       validation; toggle is a keyboard-reachable button; copy carries
       no raw status codes (api() strips them). */
    const form = el('form');
    const email = el('input');
    email.type = 'email'; email.placeholder = 'email';
    email.required = true; email.autocomplete = 'username';
    const pass = el('input');
    pass.type = 'password'; pass.placeholder = 'password';
    pass.required = true;
    pass.autocomplete = mode === 'login' ? 'current-password' : 'new-password';
    if (mode === 'register') pass.minLength = 6;
    const g1 = el('div', 'auth__group'); g1.appendChild(email); form.appendChild(g1);
    const g2 = el('div', 'auth__group');
    g2.appendChild(pass);
    if (mode === 'register') g2.appendChild(el('div', 'field__hint', '6+ characters'));
    form.appendChild(g2);
    const btn = el('button', 'btn btn--primary', mode === 'login' ? 'Sign in' : 'Sign up');
    btn.type = 'submit';
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (!email.value || !pass.value) {
        toast('enter your email and password', { error: true }); return;
      }
      btn.disabled = true;
      try {
        await api(`/api/${mode}`, { body: { email: email.value, password: pass.value } });
        state.user = await api('/api/me');
        if (mode === 'register') state.view = 'settings';
        renderShell();
      } catch (e2) { toast(String(e2.message || e2), { error: true }); }
      btn.disabled = false;
    };
    form.appendChild(btn);
    card.appendChild(form);
    const toggle = el('p', 'auth__toggle');
    toggle.appendChild(document.createTextNode(mode === 'login' ? 'No account? ' : 'Have one? '));
    const link = el('button', 'linkbtn', mode === 'login' ? 'Sign up' : 'Sign in');
    link.type = 'button';
    link.onclick = () => { mode = mode === 'login' ? 'register' : 'login'; draw(); };
    toggle.appendChild(link);
    card.appendChild(toggle);
    wrap.appendChild(card);
    app.appendChild(wrap);
  };
  draw();
}

/* ---------------- websockets ---------------- */

/* Reconnect ladder (audit W-3). The socket used to retry every 2 s for
   ever, whatever the reason, so a tab with a dead session or a deleted
   chat hammered the server (about 2,900 rejected upgrades in two hours
   on the live host). The wait now doubles to a 30 s ceiling with jitter,
   and the server's close code says whether retrying can ever work. */
const WS_LADDER_MS = [1000, 2000, 4000, 8000, 15000, 30000];
const WS_SIGNED_OUT = 4401;   /* server/ws.py CLOSE_SIGNED_OUT */
const WS_NO_SUCH_CHAT = 4404; /* server/ws.py CLOSE_NO_SUCH_CHAT */

function disconnectWs() {
  clearTimeout(state.wsTimer);
  state.wsTimer = null;
  if (state.ws) { state.ws.onclose = null; state.ws.close(); state.ws = null; }
}

/* Newest stored seq this tab holds for a chat: a reconnect asks only
   for what came after it instead of replaying the whole transcript. */
function maxSeq(chatId) {
  let m = 0;
  for (const e of state.events) {
    if (e.chat_id === chatId && e.seq > m) m = e.seq;
  }
  return m;
}

/* The wait before reconnect attempt n (0-based), jittered +-20%. */
function wsDelay(n) {
  const base = WS_LADDER_MS[Math.min(n, WS_LADDER_MS.length - 1)];
  return Math.round(base * (0.8 + Math.random() * 0.4));
}

function scheduleReconnect(chatId) {
  const wait = wsDelay(state.wsTries++);
  setConn(state.wsTries > 2
    ? `reconnecting… retrying in ${Math.round(wait / 1000)}s`
    : 'reconnecting…');
  clearTimeout(state.wsTimer);
  state.wsTimer = setTimeout(() => {
    if (state.chatId === chatId) connectWs({ resume: true });
  }, wait);
}

/* A chat deleted elsewhere (or never ours): stop knocking, say so,
   and land on the anchor. */
async function chatGone(chatId) {
  setConn('');
  if (state.chatId !== chatId) return;
  toast('that chat no longer exists', { error: true });
  try { await loadChats(); } catch (e) { return; }
  const next = state.chats.find((c) => c.kind === 'assistant')
    || state.chats[0];
  if (next && next.id === chatId) {
    /* the list still has it but the socket refuses it: do not loop */
    setConn("can't open this chat right now");
    return;
  }
  state.chatId = next ? next.id : null;
  connectWs();
  draw();
}

function connectWs(opts = {}) {
  disconnectWs();
  if (!state.chatId) return;
  if (!opts.resume) state.wsTries = 0;
  const chatId = state.chatId;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const after = opts.resume ? maxSeq(chatId) : 0;
  const ws = new WebSocket(
    `${proto}://${location.host}/ws/chat/${chatId}?after=${after}`);
  state.ws = ws;
  ws.onmessage = (ev) => handleEvent(JSON.parse(ev.data));
  /* gh #65: a fresh socket is the moment the busy picture can have gone
     stale -- the server died mid-turn, or a turn finished while the tab
     had no connection. Re-take the authoritative flag and repaint the
     composer, so a stale Stop outlives the turn by a reconnect instead
     of by every reload after it. */
  ws.onopen = () => {
    state.wsTries = 0;
    setConn('');
    loadChats().then(() => state.refreshSend?.()).catch(() => {});
  };
  ws.onclose = (ev) => {
    if (state.ws !== ws || !state.chatId) return;
    if (ev.code === WS_SIGNED_OUT) {
      state.user = null;
      renderAuth();
      return;
    }
    if (ev.code === WS_NO_SUCH_CHAT) { chatGone(chatId); return; }
    scheduleReconnect(chatId);
  };
}

/* Coming back to the tab, or the network returning, is the moment a
   long backoff has stopped being right: reconnect now. */
function reconnectNow() {
  if (!state.user || !state.chatId) return;
  if (state.ws && state.ws.readyState <= 1) return;
  state.wsTries = 0;
  connectWs({ resume: true });
}
window.addEventListener('online', reconnectNow);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) reconnectNow();
});

/* gh #74: the app's one rollback idiom. Paint the user's intent now;
   revert with a visible toast only if the request refuses. The server
   still decides what is true — optimistic is a head start, not a lie. */
async function optimistic(apply, request, revert) {
  apply();
  try { await request(); return true; }
  catch (e) {
    if (revert) revert();
    toast(String(e.message || e), { error: true });
    return false;
  }
}

/* gh #74: the connection line. The socket reconnected silently before;
   the user learned it was down only when nothing they typed appeared. */
let connEl = null;
function setConn(text) {
  if (!connEl) {
    connEl = el('div', 'conn');
    connEl.id = 'conn-banner';
    connEl.setAttribute('role', 'status');
    document.body.appendChild(connEl);
  }
  connEl.textContent = text || '';
  connEl.hidden = !text;
}

function handleEvent(ev) {
  /* gh #23/#24: transient frames bypass dedupe/history (seq null, never
     stored): deltas paint the stream bubble, queue frames own the rows. */
  if (ev.type === 'assistant_delta') { streamAppend(ev); return; }
  if (ev.type === 'queued') { queueSet(ev); return; }
  if (ev.type === 'unqueued') { queueDel(ev.payload.qid); return; }
  const key = `${ev.chat_id}:${ev.seq}`;
  if (handleEvent.seen.has(key)) return;
  handleEvent.seen.add(key);
  state.events.push(ev);
  if (ev.chat_id === state.chatId) streamClear();
  /* gh #65: busy has exactly two owners -- the server's flag from
     loadChats, and the LIVE frames on this socket. Replaying history
     through handleEvent must not touch it: the last row of a turn that
     died mid-flight is not terminal, so the replay alone decided a dead
     chat was still running, and the Stop button survived every reload
     and every restart because the lie was rebuilt from the database at
     each boot. fetchEvents sets .pause around exactly that loop. */
  if (!handleEvent.pause && ev.type === 'user_message')
    state.busy[ev.chat_id] = true;
  /* gh #24: the drain echoes the queued text with its qid; the real
     user bubble replaces the pending row. */
  if (ev.type === 'user_message' && ev.payload && ev.payload.qid != null)
    queueDel(ev.payload.qid);
  if (!handleEvent.pause && (ev.type === 'assistant_message'
      || ev.type === 'error' || ev.type === 'interrupted'))
    state.busy[ev.chat_id] = false;
  if (ev.type === 'approval_request' || ev.type === 'approval_resolved')
    refreshApprovalBadge();
  state.refreshSend?.();
  if (!handleEvent.pause && ev.chat_id === state.chatId
      && state.view === 'chat') appendEvent(ev);
  if (ev.type === 'user_message' && ev.chat_id === state.chatId) {
    const c = state.chats.find((x) => x.id === state.chatId);
    if (c && c.title === 'New chat') loadChats();
  }
  if (ev.type === 'status' || ev.type === 'error' || ev.type === 'interrupted')
    setStatus(ev.type, ev.payload?.text || '');
}
handleEvent.seen = new Set();

function setStatus(kind, text) {
  const s = $('.avatar__status');
  if (!s) return;
  const txt = text || (kind === 'status' ? 'working…' : 'error');
  s.textContent = txt;
  s.title = txt;              /* gh #15: full text on hover */
  s.setAttribute('aria-label', txt);
}

/* gh #32: pending approvals must be visible from any view: a badge on
   the Approvals tab and the count in the document title. The socket
   only covers the active chat, so a poll keeps other chats' counts
   honest; ws events refresh it instantly for the chat we are on. */
const TITLE_BASE = document.title;
const APPROVAL_POLL_MS = 8000;
function setApprovalBadge(n) {
  const tab = document.querySelector('[data-tab="approvals"]');
  if (tab) {
    let b = tab.querySelector('.tab__badge');
    if (!b) { b = el('span', 'tab__badge'); tab.appendChild(b); }
    b.textContent = String(n);
    b.hidden = n <= 0;
  }
  document.title = n > 0 ? `(${n}) ${TITLE_BASE}` : TITLE_BASE;
}
async function refreshApprovalBadge() {
  if (!state.user) return;
  let n = 0;
  try {
    const rows = await api('/api/approvals');
    n = (rows || []).filter((a) => a.status === 'pending').length;
  } catch (e) { return; }
  setApprovalBadge(n);
}

function setFeedBadge(n) {
  const tab = document.querySelector('[data-tab="feed"]');
  if (tab) {
    let b = tab.querySelector('.tab__badge');
    if (!b) { b = el('span', 'tab__badge'); tab.appendChild(b); }
    b.textContent = String(n);
    b.hidden = n <= 0;
  }
}
async function refreshFeedBadge() {
  if (!state.user) return;
  try {
    const d = await api('/api/feed');
    setFeedBadge((d && d.unseen) || 0);
  } catch (e) { /* keep */ }
}
