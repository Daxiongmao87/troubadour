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

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || (opts.body ? 'POST' : 'GET'),
    credentials: 'same-origin',
    headers: opts.body ? { 'Content-Type': 'application/json' } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let d = '';
    try { d = (await res.json()).detail || ''; } catch (e) { /* keep */ }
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

function disconnectWs() {
  if (state.ws) { state.ws.onclose = null; state.ws.close(); state.ws = null; }
}

function connectWs() {
  disconnectWs();
  if (!state.chatId) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/chat/${state.chatId}`);
  state.ws = ws;
  ws.onmessage = (ev) => handleEvent(JSON.parse(ev.data));
  /* gh #65: a fresh socket is the moment the busy picture can have gone
     stale -- the server died mid-turn, or a turn finished while the tab
     had no connection. Re-take the authoritative flag and repaint the
     composer, so a stale Stop outlives the turn by a reconnect instead
     of by every reload after it. */
  ws.onopen = () => {
    setConn('');
    loadChats().then(() => state.refreshSend?.()).catch(() => {});
  };
  ws.onclose = () => {
    if (state.chatId) {
      setConn('reconnecting…');
      setTimeout(connectWs, 2000);
    }
  };
}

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

/* ---------------- shell ---------------- */

const TABS = ['chat', 'feed', 'ideas', 'goals', 'library', 'approvals', 'projects'];

async function renderShell() {
  const app = $('#app');
  app.textContent = '';
  const shell = el('div', 'app-shell');
  /* sidebar */
  const side = el('aside', 'sidebar');
  const sHead = el('div', 'sidebar__head');
  sHead.appendChild(el('span', 'wordmark', 'T'));
  const newBtn = el('button', 'sidebar__new', '＋ New chat');
  newBtn.onclick = () => memGuard(async () => {
    /* gh #48: New chat is a side chat. gh #64: side threads are always
       visible now, so nothing has to be expanded for the new row to
       appear where it was created. */
    const c = await api('/api/chats',
      { body: { title: 'New chat', kind: 'side' } });
    await loadChats(); state.chatId = c.id; state.view = 'chat'; connectWs(); draw();
  });
  sHead.appendChild(newBtn);
  side.appendChild(sHead);
  const list = el('nav', 'sidebar__list');
  side.appendChild(list);
  const foot = el('div', 'sidebar__foot');
  const setBtn = el('button', null, '⚙ Settings');
  setBtn.onclick = () => nav('settings');
  const outBtn = el('button', null, '⎋ Sign out');
  outBtn.onclick = async () => { await api('/api/logout', { method: 'POST' }); renderAuth(); };
  const agentBtn = el('button', null,
    '🤖 agent chats: ' + (state.showAgent ? 'shown' : 'hidden'));
  agentBtn.title = 'Show or hide chats created by subagents (gh #35, '
    'gh #64: the kind is agent)';
  agentBtn.onclick = () => {
    state.showAgent = !state.showAgent;
    localStorage.setItem('tb-showside', state.showAgent ? '1' : '0');
    agentBtn.textContent = '🤖 agent chats: ' +
      (state.showAgent ? 'shown' : 'hidden');
    loadChats();
  };
  foot.append(agentBtn, setBtn, outBtn);
  side.appendChild(foot);
  /* main */
  const main = el('main', 'main');
  const header = el('header', 'header');
  const burger = el('button', 'hamburger', '☰');
  const closeSide = () => {
    side.classList.remove('open');
    const s = side.nextElementSibling;
    if (s && s.classList.contains('sidebar__scrim')) s.remove();
  };
  burger.onclick = () => {
    if (side.classList.contains('open')) { closeSide(); return; }
    side.classList.add('open');
    const scrim = el('div', 'sidebar__scrim');
    scrim.onclick = closeSide;
    side.after(scrim);
  };
  const tabs = el('nav', 'header__tabs');
  TABS.forEach((t) => {
    const b = el('button', 'tab', t[0].toUpperCase() + t.slice(1));
    b.dataset.tab = t;
    b.onclick = () => nav(t);
    tabs.appendChild(b);
  });
  const av = el('button', 'avatar');
  /* gh #48: the header slot is the agent's, not the user's (the reference app's
     under-avatar identity); tapping it opens the agent's day. */
  const who = state.user?.agent_name || 'Assistant';
  const circle = el('span', 'avatar__circle', who[0].toUpperCase());
  const nm = el('span', 'avatar__name', who);
  const st = el('span', 'avatar__status', 'ready');
  st.title = 'ready';
  st.setAttribute('aria-label', 'ready');
  st.setAttribute('aria-live', 'polite');
  av.append(circle, nm, st);
  av.title = `${who} — today`;
  av.onclick = showActivity;
  const paneBtn = el('button', 'header__toggle', '🖥 Sandbox');
  paneBtn.setAttribute('aria-pressed', String(!!state.paneOpen));
  paneBtn.onclick = () => memGuard(() => {
    state.paneOpen = !state.paneOpen;
    localStorage.setItem('tb-pane', state.paneOpen ? '1' : '0');
    paneBtn.setAttribute('aria-pressed', String(state.paneOpen));
    pane.classList.toggle('open', state.paneOpen);
    draw();
  });
  /* gh #59: taking the desktop has to read from every view. The pane's
     own status line is inside a drawer that is display:none until
     opened, so the header carries the persistent state. */
  const tkChip = el('span', 'chip chip--takeover header__takeover');
  /* Two labels, one painted: the sentence reads properly on a desktop
     header and costs the tab strip too much room at 375px. */
  tkChip.append(
    el('span', 'header__takeover__long', 'You have control'),
    el('span', 'header__takeover__short', 'Your control'));
  tkChip.hidden = true;
  tkChip.title = 'You hold the desktop - the agent is paused';
  header.append(burger, tabs, av, tkChip, paneBtn);
  main.appendChild(header);
  const content = el('div', 'content');
  const inner = el('div', 'content__inner');
  content.appendChild(inner);
  /* gh #18: .content is the real scroller; remember per-chat position.
     gh #41: a torn-down scroller reports scrollTop 0 with no overflow -
     that frame must not persist 0 over the real position; saves also
     mirror to sessionStorage so a full reload restores, and every real
     scroll re-evaluates the jump-to-latest pill. */
  content.addEventListener('scroll', () => {
    if (content.scrollTop === 0
        && content.scrollHeight <= content.clientHeight) return;
    if (state.view === 'chat' && state.chatId) {
      state.chatScroll[state.chatId] = content.scrollTop;
      try {
        sessionStorage.setItem('tb-cs-' + state.chatId,
                               String(content.scrollTop));
      } catch (e) { /* storage full/private: in-memory copy stands */ }
    } else if (state.view !== 'chat') {
      /* gh #22: tabs are companion context — remember where you were. */
      state.tabScroll[state.view] = content.scrollTop;
    }
    pillSync();
  });
  main.appendChild(content);
  shell.append(side, main);
  /* pane */
  const pane = el('aside', 'pane');
  if (state.paneOpen) pane.classList.add('open');
  const pHead = el('div', 'pane__head');
  pHead.appendChild(el('h3', null, 'Sandbox desktop'));
  const pClose = el('button', 'pane__close', '✕');
  pClose.title = pClose.ariaLabel = 'Close the sandbox pane';
  pClose.onclick = paneBtn.onclick;
  pHead.appendChild(pClose);
  const pBody = el('div', 'pane__body');
  const frame = el('iframe', 'pane__frame');
  frame.style.display = 'none';
  /* gh #14: clipboard-read only after an explicit user grant below */
  frame.allow = 'clipboard-write';
  /* gh #39: the desktop is always on — no Start/Stop here. Pause
     and the VM-admin actions live in Settings › Agent. */
  const hint = el('div', 'pane__hint', 'The desktop appears here once it is live.');
  const pStatus = el('div', 'pane__status');
  const dot = el('span', 'dot dot--off');
  pStatus.append(dot, el('span', 'pane__chip', 'connecting'));
  const pCtl = el('div', 'pane__controls');
  /* gh #27: never toggle against the client cache — derive the
     desired state from a fresh GET at click time, toast from the
     POST response, and disable the button while the desktop is
     not live. */
  const tk = el('button', 'btn btn--sm btn--ghost pane__takeover', 'Take control');
  tk.disabled = true;
  tk.title = TK_NOT_LIVE;
  tk.setAttribute('aria-pressed', 'false');
  tk.onclick = async () => {
    let s;
    try {
      s = await api('/api/sandbox');
    } catch (e) {
      toast(String(e.message || e), { error: true });
      return;
    }
    state.sandboxStatus = s.status;
    state.takeover = !!s.takeover;
    if (s.status !== 'running') {
      tk.disabled = true;
      tk.title = TK_NOT_LIVE;
      toast(TK_NOT_LIVE, { error: true });
      return;
    }
    const on = !s.takeover;
    const r = await api('/api/sandbox/takeover', { body: { on } });
    state.takeover = !!r.takeover;
    toast(state.takeover ? 'takeover on — agent paused' : 'hand back sent');
    refreshSandbox();
  };
  /* gh #39: pane Stop is the composer's stop-task action (halts the
     running turn), never a sandbox stop. */
  const stop = el('button', 'btn btn--sm btn--danger-ghost pane__stoptask', 'Stop task');
  stop.title = 'Stop the running turn';
  stop.onclick = async () => {
    if (!state.chatId) { toast('no task is running'); return; }
    try {
      const r = await api('/api/chats/' + state.chatId + '/stop', { method: 'POST' });
      toast(r && r.stopped ? 'stopping the task' : 'no task is running');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  const clip = el('button', 'btn btn--sm btn--ghost',
    `Paste access: ${state.clipRead ? 'on' : 'off'}`);
  clip.onclick = () => {
    state.clipRead = !state.clipRead;
    frame.allow = state.clipRead
      ? 'clipboard-read; clipboard-write' : 'clipboard-write';
    clip.textContent = `Paste access: ${state.clipRead ? 'on' : 'off'}`;
    if (frame.getAttribute('src')) frame.src = frame.src;
    toast(state.clipRead
      ? 'sandbox can read the clipboard until you toggle this off'
      : 'clipboard read off');
  };
  pCtl.append(tk, stop, clip);
  pBody.append(frame, hint, pStatus, pCtl);
  pane.append(pHead, pBody);
  shell.append(pane);
  app.appendChild(shell);
  draw._list = list; draw._inner = inner;
  /* gh #4: first-run gate — is a model endpoint configured at all? */
  try {
    const set = await api('/api/settings');
    state.llmSet = !!(set.base_url && set.model);
    /* gh #38: thinking rows honor the server-side preference. */
    state.showReason = set.show_reasoning || 'collapsed';
    /* gh #76: the picture-send window, so a preview whose pixels are no
       longer sent can be marked. Absent means no marking, never a
       client-side guess at the server's default. */
    state.imageTurns = Number.isFinite(set.image_turns)
      ? set.image_turns : null;
  } catch (e) { state.llmSet = false; }
  await loadChats();
  if (!state.chatId) {
    const first = state.chats.find((c) => state.showAgent || c.kind !== 'agent');
    if (first) state.chatId = first.id;
  }
  maybeGreet(); /* gh #48: chatId exists only from here */
  connectWs();
  draw();
  refreshSandbox();
}

function threadRow(c, anchored) {
  const row = el('div', 'thread' + (c.id === state.chatId ? ' is-active' : ''));
  /* gh #29: sibling buttons, no nesting - Tab reaches open / rename /
     delete and each carries its own accessible name. */
  /* gh #63: the row names a place, not a persona. gh #30 pulled the
     invented name out of the header; this was the same noun's second
     home, so the anchor reads for what it is. */
  const title = el('button', 'thread__title',
    anchored ? 'Main Chat' : (c.title || 'Chat'));
  title.title = 'Open chat';
  title.onclick = () => memGuard(() => {
    state.chatId = c.id; state.view = 'chat'; connectWs(); draw();
  });
  row.appendChild(title);
  if (anchored) return row; /* gh #48: the anchor is fixed */
  /* gh #9: chat delete is reversible — 5 s undo toast, DELETE after */
  const del = el('button', 'thread__del', '🗑');
  del.title = del.ariaLabel = 'Delete chat';
  del.onclick = () => {
    memGuard(async () => {
      const id = c.id;
      state.chats = state.chats.filter((x) => x.id !== id);
      if (state.chatId === id) {
        const nxt = state.chats.find(
          (x) => state.showAgent || state.agentOpen || x.kind !== 'agent');
        state.chatId = nxt ? nxt.id : null;
      }
      loadChats(); draw();
      let undone = false;
      toast('Chat deleted', {
        ms: 5200,
        action: { label: 'Undo', fn: () => { undone = true; loadChats(); } },
      });
      setTimeout(async () => {
        if (undone) return;
        await api(`/api/chats/${id}`, { method: 'DELETE' });
        if (state.chatId === id) { state.chatId = null; connectWs(); }
        loadChats();
      }, 5000);
    });
  };
  const ren = el('button', 'thread__del', '✎');
  ren.title = ren.ariaLabel = 'Rename chat';
  ren.onclick = () => {
    promptModal('Chat title', c.title || 'Chat', async (t) => {
      if (t && t.trim()) {
        await api(`/api/chats/${c.id}`, { method: 'PATCH', body: { title: t.trim() } });
        await loadChats();
      }
    });
  };
  row.append(ren, del);
  return row;
}

/* gh #48 first-login greeting: once per session, only while /api/me
   says fresh and the open chat is the anchor. The server owns the
   one-shot claim; a refusal here costs nothing. */
let greetTried = false;
async function maybeGreet() {
  if (greetTried || !state.user?.fresh) return;
  const a = state.chats.find((c) => c.kind === 'assistant');
  if (!a || a.id !== state.chatId || state.view !== 'chat') return;
  greetTried = true;
  try { await api('/api/greeting', { body: {} }); }
  catch (e) { greetTried = false; }
}

async function loadChats() {
  state.chats = await api('/api/chats');
  state.busy = Object.fromEntries(state.chats.map((c) => [c.id, !!c.busy]));
  const list = draw._list;
  if (!list) return;
  list.textContent = '';
  /* gh #48: the anchored main thread leads, fixed, with no heading.
     gh #64: the taxonomy is assistant / side / agent. The pre-#48
     ``main`` fossil is migrated away at boot, so it earns no group and
     no heading; the section that hides behind the toggle is the
     agent's own transcripts, never the user's side threads. */
  const groups = [['assistant', null], ['side', 'Side chats'],
    ['agent', 'Agent chats']];
  for (const [kind, label] of groups) {
    const rows = state.chats.filter((c) => (c.kind || 'side') === kind);
    if (!rows.length) continue;
    if (kind === 'agent') {
      const open = state.agentOpen || state.showAgent;
      const head = el('button', 'thread-group' + (open ? ' is-open' : ''));
      head.textContent = `${label} (${rows.length})`;
      head.title = "Show or hide the agent's own transcripts";
      head.onclick = () => { state.agentOpen = !state.agentOpen; loadChats(); };
      list.appendChild(head);
      if (!open) continue;
    } else if (label) {
      list.appendChild(el('div', 'thread-group is-static', label));
    }
    rows.forEach((c) => list.appendChild(threadRow(c, kind === 'assistant')));
  }
}

function draw() {
  const sb = document.querySelector('.sidebar');
  if (sb) {
    sb.classList.remove('open');
    const sc = sb.nextElementSibling;
    if (sc && sc.classList.contains('sidebar__scrim')) sc.remove();
  }
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  const inner = draw._inner;
  if (!inner) return;
  /* gh #21: the chat view pins its composer to the scrollport bottom;
     every other view keeps the padded scrolling surface. */
  const cont = $('.content');
  if (cont) {
    cont.classList.toggle('content--chat',
      state.view === 'chat' && !!state.chatId);
  }
  /* gh #22: capture the target position BEFORE the rebuild; the
     shrink-to-zero scroll this clear causes fires the listener under
     the NEW view, which would clobber the saved value. */
  const keepScroll = state.view !== 'chat' ? state.tabScroll[state.view] : null;
  /* gh #41: same BEFORE-teardown capture for the chat view - the
     shrink-to-zero scroll of the clear fires the listener under the
     NEW view; only capture while the scroller actually scrolls so an
     already-collapsed frame can never write 0 over the truth. */
  if (cont && state.view === 'chat' && state.chatId
      && cont.scrollHeight > cont.clientHeight) {
    state.chatScroll[state.chatId] = cont.scrollTop;
    try {
      sessionStorage.setItem('tb-cs-' + state.chatId, String(cont.scrollTop));
    } catch (e) { /* storage full/private: in-memory copy stands */ }
  }
  /* gh #47: render generation. Every async view fetches before it
     appends; if a newer draw() starts while an older view's fetch is
     in flight, the older call must NOT append beside the new one --
     double-append mounts every id in the view twice. Async views
     check draw.gen after their first await. */
  draw.gen = (draw.gen || 0) + 1;
  inner.textContent = '';
  const sk = drawSkeleton();
  inner.appendChild(sk);
  document.querySelectorAll('.tab').forEach((b) =>
    b.classList.toggle('is-active', b.dataset.tab === state.view));
  const done = ({
    chat: drawChat, feed: drawFeed, ideas: drawIdeas, goals: drawGoals,
    library: drawLibrary, approvals: drawApprovals, settings: drawSettings,
    projects: drawProjects,
  }[state.view] || drawChat)(inner);
  Promise.resolve(done).finally(() => {
    sk.remove();
    if (state.view !== 'chat') {
      const sc = $('.content');
      if (sc && keepScroll != null) sc.scrollTop = keepScroll;
    }
  });
}

/* ---------------- chat ---------------- */

function drawChat(root) {
  if (!state.chatId) {
    if (!state.llmSet) {
      /* gh #4: first-run dead end — offer the one action that works */
      const c = el('div', 'empty');
      c.append(el('div', 'empty__title', 'No model configured'),
        el('p', null, 'Point Troubadour at an OpenAI-compatible endpoint to start.'));
      const b = el('button', 'btn btn--primary btn--sm', 'Configure model');
      b.onclick = () => nav('settings');
      c.appendChild(b);
      root.appendChild(c);
      return;
    }
    const e = el('div', 'empty');
    e.append(el('div', 'empty__title', 'Start a chat'),
      el('p', null, 'New chat in the sidebar — your agent answers through it.'));
    root.appendChild(e);
    return;
  }
  const chat = el('section', 'chat');
  chat.appendChild(chatbar());
  const scroll = el('div', 'chat__scroll');
  const inner = el('div', 'chat__inner');
  scroll.appendChild(inner);
  /* gh #18: off-screen replies surface the pill. gh #41: the pill is
     the general jump-to-latest control - position-driven, not event-
     only (see pillSync); clicking pins and hides. */
  const pill = el('button', 'newmsg', '↓ Jump to latest');
  pill.hidden = true;
  pill.onclick = () => {
    const sc = $('.content');
    sc.scrollTop = sc.scrollHeight;
    /* gh #54: a stray wide element pans .chat__scroll sideways and
       nothing else ever brings it back — jump-to-latest owes the
       horizontal reset too. The chat-switch restore path needs no
       twin: drawChat rebuilds .chat__scroll, so it is born at 0. */
    scroll.scrollLeft = 0;
    pillNew = false;
    pill.hidden = true;
  };
  const comp = el('div', 'composer');
  const cInner = el('div', 'composer__inner');
  const box = el('div', 'composer__box');
  const ta = el('textarea', 'composer__ta');
  ta.placeholder = 'Message your agent…';
  ta.rows = 1;
  const send = el('button', 'composer__send', '➤');
  /* gh #45: paperclip picks files; each one uploads immediately to
     POST /api/uploads (extension allow-list + size cap are server-side)
     and waits as a removable chip until the send carries its id. */
  const clip = el('button', 'composer__clip', '📎');
  clip.title = 'Attach files';
  clip.setAttribute('aria-label', 'Attach files');
  const fileIn = el('input', 'composer__file');
  fileIn.type = 'file';
  fileIn.multiple = true;
  fileIn.hidden = true;
  fileIn.accept = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg',
                   '.pdf', '.txt', '.md', '.csv', '.json', '.zip'].join(',');
  const tray = el('div', 'attach-tray');
  tray.hidden = true;
  const pending = [];
  const renderTray = () => {
    tray.textContent = '';
    pending.forEach((a, i) => {
      const chip = el('span', 'attach-chip');
      chip.appendChild(el('span', 'attach-chip__name', a.name));
      const x = el('button', 'attach-chip__x', '✕');
      x.title = `Remove ${a.name}`;
      x.onclick = () => { pending.splice(i, 1); renderTray(); };
      chip.appendChild(x);
      tray.appendChild(chip);
    });
    tray.hidden = pending.length === 0;
    refreshSend();
  };
  clip.onclick = () => fileIn.click();
  fileIn.onchange = async () => {
    for (const f of Array.from(fileIn.files)) {
      const fd = new FormData();
      fd.append('file', f);
      if (state.chatId) fd.append('chat_id', String(state.chatId));
      const r = await fetch('/api/uploads', { method: 'POST', body: fd });
      if (!r.ok) {
        const j = await r.json().catch(() => ({}));
        toast(j.detail || 'upload failed', { error: true });
        continue;
      }
      pending.push(await r.json());
    }
    fileIn.value = '';
    renderTray();
  };
  /* gh #17: auto-grow with the text, cap 160px then scroll internally */
  const grow = () => {
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight, 160) + 'px';
  };
  const refreshSend = () => {
    /* gh #29: icon-only primary control - the name flips with the icon */
    const stopMode = !!state.busy[state.chatId] && !ta.value.trim()
      && !pending.length;
    send.textContent = stopMode ? '■' : '➤';
    send.classList.toggle('composer__stop', stopMode);
    const lbl = stopMode ? 'Stop the running turn' : 'Send message';
    send.title = lbl;
    send.setAttribute('aria-label', lbl);
  };
  state.refreshSend = refreshSend;
  const submit = () => {
    const text = ta.value.trim();
    if (!text && !pending.length) return;
    /* gh #74: never a silent no-op. With the socket down the draft
       stays exactly where it is and the banner says what is wrong. */
    if (!sendFrame(text, pending.slice())) {
      setConn('reconnecting…');
      toast('not sent — reconnecting; your draft is still here',
        { error: true });
      return;
    }
    ta.value = '';
    pending.length = 0;
    renderTray();
    grow();
  };
  ta.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } };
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
          await loadChats();
          refreshSend();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      });
    } else submit();
  };
  box.append(clip, ta, send, fileIn);
  ta.oninput = () => { grow(); refreshSend(); };
  refreshSend();
  cInner.append(tray, box, el('p', 'composer__hint', 'Enter to send · Shift+Enter newline'));
  comp.appendChild(cInner);
  chat.append(scroll, pill, comp);
  root.textContent = '';
  root.appendChild(chat);
  state.events = state.events.filter((e) => e.chat_id !== state.chatId);
  /* gh #74: rows the server has never seen ride across redraws; the
     engine's queue is refetched below and owns the rest. */
  state.queued = state.queued.filter((e) => e.sending || e.failed);
  const qcid = state.chatId;
  const evidenceSeq = state.evidenceSeq;
  state.evidenceSeq = null;
  Promise.all([fetchEvents(),
    api(`/api/chats/${qcid}/queued`).catch(() => [])])
    .then(([, q]) => {
      /* gh #24 reload parity: live engine queue paints the same rows;
         gh #74: unsent local rows are kept and paint on their chat. */
      if (state.chatId === qcid) state.queued = (Array.isArray(q) ? q : [])
        .concat(state.queued);
      renderChat(() => {
        const target = evidenceSeq && inner.querySelector(`[data-event-seq="${evidenceSeq}"]`);
        if (target) {
          target.scrollIntoView({ block: 'center' });
          target.tabIndex = -1;
          target.focus({ preventScroll: true });
          pillSync();
          return;
        }
        const sc = $('.content');
        let saved = state.chatScroll[state.chatId];
        const mem = sessionStorage.getItem('tb-cs-' + state.chatId);
        if (saved == null && mem != null) saved = Number(mem);
        sc.scrollTop = saved != null ? saved : sc.scrollHeight;
      });
    });
}

async function fetchEvents() {
  for (const k of handleEvent.seen) {
    if (k.startsWith(`${state.chatId}:`)) handleEvent.seen.delete(k);
  }
  /* gh #20: replay fills state.events only; renderChat paints once. */
  handleEvent.pause = true;
  try {
    const evs = await api(`/api/chats/${state.chatId}/events?after=0`);
    (Array.isArray(evs) ? evs : evs.events || [])
      .forEach((ev) => handleEvent(ev));
  } finally {
    handleEvent.pause = false;
  }
  return state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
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
function pillSync() {
  const pill = $('.newmsg');
  const sc = $('.content');
  if (!pill || !sc) return;
  const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
  if (dist < 60) pillNew = false;
  pill.hidden = !(dist > sc.clientHeight || pillNew);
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
   appendEvent/streamAppend see `filling` and re-enter renderChat so a
   live row can never splice into a half-filled list (the provisional
   stream bubble is then rebuilt by the next delta - same loss contract
   as a mid-turn reload, see streamAppend). renderQueued defers to fill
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
  const evs = state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
  let i = 0;
  const step = () => {
    if (gen !== fillGen) return;
    const t0 = performance.now();
    while (i < evs.length) {
      try {
        if (!ingestRun(evs[i], (node) => inner.appendChild(node))) {
          const node = renderEvent(evs[i]);
          if (node) {
            node.dataset.eventSeq = evs[i].seq;
            inner.appendChild(node);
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
    renderQueued();
    pinOrPill(sc, wasBottom);
    markStalePictures();
    if (done) done();
  };
  step();
}
/* gh #20: one appended node per live event; a full renderChat() on every
   WS event re-rendered every bubble (markdown included) per token. */
function appendEvent(ev) {
  const inner = $('.chat__inner');
  const sc = $('.content');
  if (!inner) return;
  if (filling) { renderChat(); return; }
  const wasBottom = atBottom(sc);
  const ins = (node) => insertAboveQueued(inner, node);
  if (!ingestRun(ev, ins)) {
    const node = renderEvent(ev);
    if (node) {
      /* gh #76: the seq is what the stale-picture pass reads back to
         find this row's event; skipping it left live-appended rows
         invisible to the pass, which is the bug the chip-state first
         shipped with. */
      node.dataset.eventSeq = ev.seq;
      insertAboveQueued(inner, node);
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
  if (filling) return;   /* fill end paints the queued rows, in order */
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
    if (item.sending) {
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

function openBtn(name, raw) {
  const a = el('a', 'b__attach__open', 'Preview ↗');
  a.href = `${raw}?inline=1`;
  a.target = '_blank';
  a.rel = 'noopener';
  a.title = `Preview ${name}`;
  return a;
}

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
  document.body.appendChild(box);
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
  if (ev.type === 'status') return (ev.payload || {}).kind === 'activity';
  return ev.type === 'tool_call' || ev.type === 'tool_result'
    || ev.type === 'thinking';
}

function groupReset() { runBuf = []; runGroup = null; }

function actText(ev) {
  const p = ev.payload || {};
  if (ev.type === 'tool_call') {
    return JSON.stringify(p.args === undefined ? null : p.args, null, 2);
  }
  if (ev.type === 'tool_result') return String(p.output || '');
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
  const esc = (e) => {
    if (e.key === 'Escape') {
      ov.remove();
      window.removeEventListener('keydown', esc);
    }
  };
  window.addEventListener('keydown', esc);
  document.body.appendChild(ov);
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
         user bubble; the digest itself arrives through the Feed. */
      return el('div', 'bubble bubble--system',
        `${p.label || 'Background task'} ran`);
    }
    const cls = t === 'user_message' ? 'bubble bubble--user'
      : t === 'assistant_message' ? 'bubble bubble--agent'
        : t === 'error' ? 'bubble bubble--error'
          : 'bubble bubble--system';
    const b = el('div', cls);
    const body = el('div', 'b__body');
    body.appendChild(renderMarkdown(p.text || ''));
    b.appendChild(body);
    /* gh #45: attachment rows ride both user_message and
       assistant_message; attachRow applies the preview matrix per
       row (issue #45). */
    if ((t === 'user_message' || t === 'assistant_message')
        && Array.isArray(p.attachments) && p.attachments.length) {
      const strip = el('div', 'b__attach');
      for (const a of p.attachments) attachRow(strip, a);
      b.appendChild(strip);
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
  if (t === 'thinking') {
    /* gh #38: the model's thinking as a collapsed disclosure above
       the reply (gh #31 details precedent). ms is the observed
       reasoning window; a non-stream turn reports none, so the label
       drops the duration there. show_reasoning picks the policy. */
    if (state.showReason === 'off') return null;
    const det = el('details', 'think');
    const label = p.ms > 0
      ? `Thought for ${Math.max(1, Math.round(p.ms / 1000))}s` : 'Thought';
    const sum = el('summary');
    sum.appendChild(el('span', null,
      `${label} · ${p.words || 0} words`));
    sum.appendChild(copyBtn('thinking', p.text || ''));
    det.appendChild(sum);
    det.appendChild(el('pre', 'think__body', p.text || ''));
    if (state.showReason === 'expanded') det.open = true;
    return det;
  }
  if (t === 'tool_call' || t === 'tool_result') {
    /* gh #31: never silently truncate — preview 600 chars, full text
       in a scrollable <details> (args pretty-printed when expanded),
       and the head always carries the payload size. */
    const full = t === 'tool_call'
      ? JSON.stringify(p.args === undefined ? null : p.args)
      : String(p.output || '');
    /* gh #70: what the copy button writes matches the disclosure, not
       the size header: pretty-printed args, full output. */
    const copyText = t === 'tool_call'
      ? JSON.stringify(p.args === undefined ? null : p.args, null, 2)
      : full;
    const card = el('div', 'tool');
    const head = el('div', 'tool__head');
    head.appendChild(el('span', null, (t === 'tool_call'
      ? `⚙ ${p.name}` : `↩ ${p.ok ? 'ok' : 'failed'}`)
      + ` · ${fmtSize(full.length)}`));
    head.appendChild(copyBtn(t === 'tool_call' ? 'arguments' : 'output',
      copyText));
    card.appendChild(head);
    if (full.length > 600) {
      const body = el('div', 'tool__body', full.slice(0, 600));
      body.addEventListener('click', selectAllIn);
      card.appendChild(body);
      const det = el('details', 'tool__more');
      det.appendChild(el('summary', null, '… show more'));
      const pre = el('pre', null, t === 'tool_call'
        ? JSON.stringify(p.args, null, 2) : full);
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
  if (t === 'approval_request') return renderApproval(ev, p);
  if (t === 'approval_resolved') {
    const chip = el('div', 'list-item');
    chip.appendChild(el('span', `chip chip--${p.decision === 'deny' ? 'deny'
      : p.decision === 'always' ? 'always' : 'allow'}`, String(p.decision)));
    return chip;
  }
  return el('div', 'bubble bubble--system', t);
}

function renderApproval(ev, p) {
  const card = el('div', 'approval');
  card.appendChild(el('div', 'approval__tool', `Approve ${p.tool}?`));
  card.appendChild(el('div', 'approval__purpose', p.purpose || JSON.stringify(p.args).slice(0, 200)));
  const actions = el('div', 'approval__actions');
  const resolve = (decision) => {
    /* gh #74: the chip lands on click; a refused request puts the
       buttons back with a toast (the shared rollback idiom). */
    const prev = Array.from(actions.childNodes);
    const chip = `chip chip--${decision === 'deny'
      ? 'deny' : decision === 'always' ? 'always' : 'allow'}`;
    const paint = (on) => {
      actions.textContent = '';
      if (on) actions.appendChild(el('span', chip, decision));
      else prev.forEach((n) => actions.appendChild(n));
    };
    optimistic(() => { paint(true); refreshApprovalBadge(); },
      () => api(`/api/approvals/${p.approval_id}`, { body: { decision } }),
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

/* ---------------- tabs ---------------- */

async function drawFeed(root) {
  const generation = draw.gen;
  const data = await api('/api/feed');
  if (generation !== draw.gen) return;
  const items = (data && data.items) || [];
  setFeedBadge((data && data.unseen) || 0);
  const pendingIds = await pendingApprovalIds();
  if (generation !== draw.gen) return;
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Feed'));
  sec.appendChild(feedPromptForm(data.prompt || ''));
  const list = el('div', 'feed-list');
  if (!items.length) {
    list.appendChild(el('div', 'empty--section', 'Posts will appear here as your agent gets to know your interests.'));
  }
  items.forEach((i) => list.appendChild(feedItem(i, pendingIds)));
  /* gh #61: the table is append-only and its read was uncapped, so the
     tab now takes one page at a time. The end of the feed says so out
     loud -- a silently shortened list is the thing this app refuses to
     do to a reader elsewhere. */
  let before = data.next_before_id || null;
  let busy = false;
  const ctl = el('div', 'feed-older');
  const renderCtl = () => {
    ctl.textContent = '';
    if (!before) {
      ctl.appendChild(el('div', 'feed-older__end', 'That is the whole feed.'));
      return;
    }
    const b = el('button', 'btn btn--sm btn--ghost feed-older__btn',
      'Load older posts');
    b.onclick = async () => {
      if (busy) return;
      busy = true;
      b.disabled = true;
      try {
        const page = await api(`/api/feed?before=${before}`);
        if (generation !== draw.gen) return;
        ((page && page.items) || []).forEach((r) => list
          .insertBefore(feedItem(r, pendingIds), ctl));
        before = page.next_before_id || null;
      } catch (error) {
        toast(String(error.message || error), { error: true });
      } finally {
        busy = false;
        renderCtl();
      }
    };
    ctl.appendChild(b);
  };
  renderCtl();
  list.appendChild(ctl);
  sec.appendChild(list);
  root.appendChild(sec);
}

// Save the prompt in place and keep the draft visible if the request fails.
function feedPromptForm(initialPrompt) {
  const form = el('form', 'feed-prompt');
  const label = el('label', null, 'Feed prompt');
  label.htmlFor = 'feed-prompt';
  const field = el('textarea');
  field.id = label.htmlFor;
  field.rows = 3;
  field.placeholder = 'Make me a feed about my interests. Keep the tone clear and direct.';
  field.value = initialPrompt;
  const save = el('button', 'btn btn--sm btn--primary', 'Save prompt');
  const status = el('span', 'feed-prompt__status');
  status.setAttribute('role', 'status');
  form.append(label, field, save, status);
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = field.readOnly = true;
    status.textContent = 'Saving…';
    try {
      await api('/api/feed/prompt', { method: 'PUT', body: { prompt: field.value } });
      status.textContent = 'Prompt saved';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      save.disabled = field.readOnly = false;
    }
  };
  field.oninput = () => { status.textContent = ''; };
  return form;
}

function feedKindLabel(k) {
  return ({ work_done: 'Work done', found: 'Found', alert: 'Alert',
    digest: 'Digest', needs_you: 'Needs you', post: 'Post' })[k] || k;
}
/* gh #61 G3: the glyph a card leads with. The tile replaces the word
   chip on every kind except needs_you - the glyph already says
   "Found"; a decision waiting on the user says it better in a word. */
const FEED_GLYPH = { post: '✨', work_done: '✅', found: '🔍',
  alert: '⚠️', digest: '📋', needs_you: '🖐' };
/* gh #43: the approvals still pending, derived from the approvals list
   the app already polls for the badge. A needs_you feed row is actionable
   inline only while its ref_id names one of these. */
async function pendingApprovalIds() {
  try {
    const rows = await api('/api/approvals');
    return new Set((rows || []).filter((a) => a.status === 'pending')
      .map((a) => a.id));
  } catch (e) { return new Set(); }
}

/* gh #43: inline Allow/Deny for a needs_you feed row. Uses the same
   endpoint and payload shape as the chat/approvals decision handlers.
   On resolve the buttons are swapped for the resolved decision chip,
   the approvals badge is refreshed, and propagation is stopped so the
   inline action does not also fire the row's mark-seen / deep-link. */
function feedApprovalActions(refId) {
  const actions = el('div', 'feed-row__actions');
  const resolve = (decision) => {
    /* gh #74: same rollback idiom as the inline approval card. */
    const prev = Array.from(actions.childNodes);
    const chip = `chip chip--${decision === 'deny'
      ? 'deny' : decision === 'always' ? 'always' : 'allow'}`;
    const paint = (on) => {
      actions.textContent = '';
      if (on) actions.appendChild(el('span', chip, decision));
      else prev.forEach((n) => actions.appendChild(n));
    };
    optimistic(() => { paint(true); refreshApprovalBadge(); },
      () => api(`/api/approvals/${refId}`, { body: { decision } }),
      () => { paint(false); refreshApprovalBadge(); });
  };
  const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
  deny.addEventListener('click', (ev) => { ev.stopPropagation(); resolve('deny'); });
  const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
  allow.addEventListener('click', (ev) => { ev.stopPropagation(); resolve('allow_once'); });
  actions.append(deny, allow);
  return actions;
}

function feedItem(i, pendingIds) {
  const unseen = i.seen_at == null || i.seen_at === undefined;
  const cls = 'feed-row feed-item feed-entry ' +
    (unseen ? 'feed-row--unseen feed-item--unseen feed-row--unread ' +
              'unread is-unread unseen' : 'feed-row--seen is-seen');
  const row = el('div', cls);
  row.dataset.id = String(i.id);
  row.dataset.seen = String(!unseen);
  row.dataset.unseen = String(unseen);
  row.dataset.kind = i.kind;
  /* gh #61 G3/G8: the card leads with a kind tile; the word chip is
     gone except on needs_you, where actionable urgency earns a word. */
  const tile = el('div', 'feed-tile', FEED_GLYPH[i.kind] || '✨');
  const kind = i.kind === 'needs_you'
    ? el('span', 'feed-kind chip', feedKindLabel(i.kind)) : null;
  const title = el('div', 'feed-title card__title', i.title);
  /* gh #61: the body is markdown-capable text - the nightly digest
     arrives as LLM prose with paragraph breaks and bullets - and it was
     set through textContent into a div with no white-space rule, so
     every newline collapsed and the row the owner actually reads each
     morning rendered as one run-on wall with literal asterisks. Chat
     already trusts renderMarkdown; the Feed now uses the same renderer. */
  const body = el('div', 'feed-body card__body');
  body.appendChild(renderMarkdown(i.body || ''));
  const meta = el('div', 'feed-meta card__meta',
    new Date((i.created_at || 0) * 1000).toLocaleString());
  row.append(tile, ...(kind ? [kind] : []), title, body, meta);
  /* gh #61: every card can die, from a menu on its own meta line. Until
     now the only way a feed row ended was account deletion. */
  const more = el('button', 'feed__more', '⋯');
  more.title = more.ariaLabel = 'Post actions';
  more.onclick = (e) => { e.stopPropagation(); feedMenu(more, i, row); };
  /* gh #61 G2-UI: the heart is the reader's grade on the card and the
     cheapest selection signal the next Feed writer can read.
     stopPropagation keeps a grade from firing the row's mark-seen /
     deep-link side effect. */
  const heart = el('button', 'feed-react', i.liked ? '♥' : '♡');
  heart.title = heart.ariaLabel = 'Like';
  heart.onclick = async (event) => {
    event.stopPropagation();
    let res;
    try {
      res = await api(`/api/feed/${i.id}/react`,
        { method: 'POST', body: { kind: 'like' } });
    } catch (e) {
      toast(String(e.message || e), { error: true });
      return;
    }
    if (!res || res.ok !== true) {
      toast(String((res && res.error) || 'reaction failed'),
        { error: true });
      return;
    }
    i.liked = res.liked === true;
    heart.textContent = i.liked ? '♥' : '♡';
  };
  meta.append(heart, more);
  if (unseen) {
    const m = el('span', 'unread-marker feed__unread marker', 'unread');
    m.dataset.unread = 'true';
    row.appendChild(m);
  }
  row.onclick = async () => {
    if (unseen) {
      try {
        await api(`/api/feed/${i.id}/seen`, { method: 'POST' });
      } catch (e) { /* keep */ }
      setFeedBadge(Math.max(0, (parseInt(
        (document.querySelector('[data-tab="feed"] .tab__badge') || {}).textContent || '0', 10) || 0) - 1));
      refreshFeedBadge();
      row.classList.remove('feed-row--unseen', 'feed-item--unseen',
        'feed-row--unread', 'unread', 'is-unread', 'unseen');
      row.classList.add('feed-row--seen', 'is-seen');
      row.dataset.seen = 'true';
      row.dataset.unseen = 'false';
      const mm = row.querySelector('.unread-marker');
      if (mm) mm.remove();
    }
    /* gh #36: a feed row authored from a chat deep-links to it - the
       Feed is the durable record of the proactive stream, and the
       conversation it came from is the context. A chat_id that no
       longer resolves (deleted thread) must not dead-end the click:
       the row still marked seen above, so stay put. */
    if (i.chat_id && state.chats.some((c) => c.id === i.chat_id)) {
      state.chatId = i.chat_id;
      state.view = 'chat';
      connectWs();
      draw();
    }
  };
  /* gh #43: a needs_you row whose ref_id names a pending approval is
     actionable inline — render inline Allow/Deny. stopPropagation on the
     buttons keeps a decision from also firing the row's mark-seen /
     deep-link; the row click itself is untouched. */
  if (i.kind === 'needs_you' && i.ref_id != null && pendingIds
      && pendingIds.has(i.ref_id)) {
    row.appendChild(feedApprovalActions(i.ref_id));
  }
  if (i.kind === 'post') {
    const actions = el('div', 'feed-row__actions');
    /* gh #61: the card's own flag, not ref_id === 1. That column is the
       approval-id namespace on needs_you rows. */
    for (const label of ['Discuss', ...(i.actionable ? ["Let's do it"] : [])]) {
      /* gh #61: two filled blue buttons under every post competed with
         the composer's primary action; a card's own actions are quiet.
         Same labels, same behaviour, ghost face. */
      const button = el('button', 'btn btn--sm btn--ghost', label);
      button.onclick = (event) => {
        event.stopPropagation();
        row.onclick();
        const chat = state.chats.find((item) => item.kind === 'assistant');
        if (chat) {
          state.chatId = chat.id;
          connectWs();
        }
        nav('chat');
        const composer = $('.composer__ta');
        if (!composer) return;
        const prefix = label === 'Discuss' ? 'Can we discuss this Feed post?'
          : "Let's do the work proposed in this Feed post.";
        composer.value = `${prefix}\n\n${i.title}\n${i.body}`;
        composer.dispatchEvent(new Event('input'));
        composer.focus();
      };
      actions.appendChild(button);
    }
    row.appendChild(actions);
  }
  return row;
}

/* gh #61: the card menu. One item today -- Delete -- because the row had
   no death path at all: the store only ever dropped feed rows when the
   account did. Dismissal is soft server-side, so the toast carries Undo
   for as long as it lives, which is why no inline confirm is needed the
   way an unrecoverable goal delete needs one. */
function feedMenu(anchor, i, row) {
  document.querySelectorAll('.menu').forEach((m) => m.remove());
  const m = el('div', 'menu');
  const del = el('button', 'danger', 'Delete');
  del.onclick = async () => {
    try {
      await api(`/api/feed/${i.id}/dismiss`, { method: 'POST' });
    } catch (e) {
      toast(String(e.message || e), { error: true });
      return;
    }
    m.remove();
    row.remove();
    toast('Post deleted', {
      action: {
        label: 'Undo',
        fn: async () => {
          try {
            await api(`/api/feed/${i.id}/restore`, { method: 'POST' });
          } catch (e) { /* the poll below is the recovery path */ }
          draw();
        },
      },
    });
    refreshFeedBadge();
  };
  m.append(del);
  anchor.parentElement.appendChild(m);
  menuDismiss(m);
}

/* gh #69: "Do" graduates an idea into an object the user can edit
   afterwards — a schedule, a goal, a watched page — instead of only a
   composer string. The modal states what each kind does; chat is the
   default because that is what the button always did. */
function graduateModal(i, card) {
  modalForm('Make it real', [
    { key: 'spec', label: 'What this becomes', type: 'note',
      text: 'Scheduled task — runs on its cadence and posts a summary '
          + 'to the Feed, not a chat interruption; edit or delete it '
          + 'in Settings. Goal — appears in your Goals list. Watch a '
          + 'page — the nightly pass reads it and posts material '
          + 'changes to the Feed. Just talk — nothing is created; the '
          + 'idea opens a chat turn.' },
    { key: 'kind', label: 'Make it', type: 'select', value: 'chat',
      options: [
        { value: 'chat', label: 'Just talk about it' },
        { value: 'cron', label: 'Scheduled task' },
        { value: 'goal', label: 'Goal' },
        { value: 'watch', label: 'Watch a page' }] },
    { key: 'every', label: 'Every (seconds, or HH:MM daily)',
      value: '86400' },
    { key: 'url', label: 'Page URL (https://…)', value: '' },
  ], async (vals) => {
    const body = { kind: vals.kind };
    if (vals.kind === 'cron') body.every = vals.every;
    if (vals.kind === 'watch') body.url = vals.url;
    await api(`/api/ideas/${i.id}/graduate`, { method: 'POST', body });
    card.remove();
    if (vals.kind === 'chat') {
      const text = `Let's do this: ${i.title}. ${i.body || ''}`;
      if (!state.chatId) {
        const c = await api('/api/chats',
          { body: { title: 'New chat' } });
        await loadChats(); state.chatId = c.id; connectWs();
        await waitSocket(3000);
      }
      /* gh #74: the send rides the optimistic rail; offline hands
         the text to the composer, never drops it. */
      if (!sendFrame(text, [])) {
        nav('chat');
        const ta = $('.composer__ta');
        if (ta) { ta.value = text; ta.focus(); }
        setConn('reconnecting…');
      } else {
        toast('Sent to chat',
          { action: { label: 'Open chat', fn: () => nav('chat') } });
      }
    } else if (vals.kind === 'cron') {
      toast('Scheduled — summaries land in the Feed');
    } else if (vals.kind === 'goal') {
      toast('Added to your Goals',
        { action: { label: 'Open Goals', fn: () => nav('goals') } });
    } else {
      toast('Watching — nightly checks post changes to the Feed');
    }
  });
}

function ideaCard(i) {
  const card = el('div', 'card' + (i.source === 'agent' ? ' card--agent' : ''));
  if (i.source === 'agent') {
    const chip = el('span', 'chip chip--agent source-chip', 'agent');
    chip.dataset.source = 'agent';
    card.appendChild(chip);
  }
  card.append(el('div', 'card__title', i.title), el('div', 'card__body', i.body || ''),
    el('div', 'card__meta', new Date(i.created_at * 1000).toLocaleDateString()));
  const act = el('div', 'idea-actions');
  if (i.source === 'agent') {
    const go = el('button', 'btn btn--sm btn--primary', 'Do');
    go.dataset.action = 'do';
    go.onclick = () => graduateModal(i, card);
    const snooze = el('button', 'btn btn--sm btn--ghost', 'Snooze (Later)');
    snooze.dataset.action = 'snooze';
    snooze.onclick = () => {
      const holder = card.parentElement; const next = card.nextElementSibling;
      optimistic(() => card.remove(),
        () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                         body: { state: 'snoozed' } }),
        () => holder.insertBefore(card, next));
    };
    const dismiss = el('button', 'btn btn--sm btn--danger-ghost', 'Dismiss (Never)');
    dismiss.dataset.action = 'dismiss';
    dismiss.onclick = () => {
      const holder = card.parentElement; const next = card.nextElementSibling;
      /* gh #69: "Never" is an intent, not amnesia — it records the
         dismissal (the suppression input for the nightly writers);
         hard delete stays on the user card's 🗑. */
      optimistic(() => card.remove(),
        () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                         body: { state: 'dismissed' } }),
        () => holder.insertBefore(card, next));
    };
    act.append(go, snooze, dismiss);
  } else {
    const go = el('button', 'btn btn--sm btn--primary', "Let's do it");
    go.onclick = () => graduateModal(i, card);
    const edit = el('button', 'btn btn--sm btn--ghost', 'Edit');
    edit.dataset.action = 'edit';
    edit.onclick = async () => {
      modalForm('Edit idea', [
        { key: 'title', label: 'Title', value: i.title },
        { key: 'body', label: 'Body', value: i.body || '' },
      ], async (vals) => {
        const body = {};
        if (vals.title && vals.title.trim()) body.title = vals.title.trim();
        body.body = vals.body || '';
        /* gh #74: patch the card in place; no view redraw, no skeleton. */
        await api(`/api/ideas/${i.id}`, { method: 'POST', body });
        i.title = body.title || i.title;
        i.body = body.body;
        card.querySelector('.card__title').textContent = i.title;
        card.querySelector('.card__body').textContent = i.body || '';
      });
    };
    const del = el('button', 'btn btn--sm btn--ghost', '🗑');
    del.title = 'Delete idea';
    del.dataset.action = 'delete';
    del.onclick = () => {
      const holder = card.parentElement; const next = card.nextElementSibling;
      optimistic(() => card.remove(),
        () => api(`/api/ideas/${i.id}`, { method: 'DELETE' }),
        () => holder.insertBefore(card, next));
    };
    act.append(go, edit, del);
  }
  card.appendChild(act);
  return card;
}

/* gh #34: human relative time until a future epoch (cron "next").
   Boundaries fixed by tests/test_manage_wiring_pixel.py CRON_EXPECTED:
   minutes under an hour, hours under two days, days beyond. */
function relFuture(ts) {
  const s = ts - Math.floor(Date.now() / 1000);
  if (s <= 0) return 'now';
  const m = Math.round(s / 60);
  if (m < 60) return `in ${m} min`;
  const h = Math.round(s / 3600);
  if (h < 48) return `in ${h} h`;
  return `in ${Math.round(s / 86400)} d`;
}

/* gh #8: add rows submit on Enter and say why an empty submit did
   nothing, instead of silence. */
function bindAddRow(t, addFn) {
  const hint = el('div', 'field__hint create-row__hint', 'type something first');
  hint.hidden = true;
  const run = async () => {
    if (!t.value.trim()) {
      t.focus();
      hint.hidden = false;
      clearTimeout(run._t);
      run._t = setTimeout(() => { hint.hidden = true; }, 1600);
      return;
    }
    await addFn(t.value.trim());
  };
  t.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); run(); } };
  return { add: run, hint };
}

async function drawIdeas(root) {
  const ideas = await api('/api/ideas');
  const all = ideas || [];
  /* gh #69: 'accepted' is read, not inert — a Do'd suggestion has
     graduated into the chat turn, so it leaves the working grids. */
  const agentOpen = all.filter((i) => i.source === 'agent'
    && i.state !== 'snoozed' && i.state !== 'accepted');
  const agentSnoozed = all.filter((i) => i.source === 'agent'
    && i.state === 'snoozed');
  const userIdeas = all.filter((i) => i.source !== 'agent'
    && i.state !== 'accepted');

  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Suggestions'));
  const agentGrid = el('div', 'idea-grid');
  if (!agentOpen.length) {
    agentGrid.appendChild(el('div', 'empty--section', 'No suggestions right now.'));
  }
  agentOpen.forEach((i) => agentGrid.appendChild(ideaCard(i)));
  sec.appendChild(agentGrid);

  const userSec = el('section', 'section');
  userSec.appendChild(el('h2', 'section__title', 'Your ideas'));
  const create = el('div', 'create-row');
  const t = el('input'); t.type = 'text'; t.placeholder = 'New idea…';
  const details = el('input'); details.type = 'text';
  details.placeholder = 'details (optional)';
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  const row = bindAddRow(t, async (v) => {
    try {
      await api('/api/ideas', { body: { title: v, body: details.value.trim() } });
      details.value = '';
    } catch (e) { toast(String(e.message || e), { error: true }); }
    draw();
  });
  add.onclick = row.add;
  create.append(t, details, add, row.hint);
  const userGrid = el('div', 'idea-grid');
  if (!userIdeas.length) {
    userGrid.appendChild(el('div', 'empty--section', 'No ideas yet — add one above.'));
  }
  userIdeas.forEach((i) => userGrid.appendChild(ideaCard(i)));
  userSec.append(create, userGrid);
  sec.appendChild(userSec);

  if (agentSnoozed.length) {
    const snSec = el('section', 'section');
    snSec.appendChild(el('h2', 'section__title', 'Snoozed'));
    const snGrid = el('div', 'idea-grid');
    agentSnoozed.forEach((i) => {
      const card = el('div', 'card card--agent');
      const chip = el('span', 'chip chip--agent source-chip', 'agent');
      chip.dataset.source = 'agent';
      card.appendChild(chip);
      card.append(el('div', 'card__title', i.title), el('div', 'card__body', i.body || ''));
      const act = el('div', 'idea-actions');
      const uns = el('button', 'btn btn--sm btn--primary', 'Unsnooze (restore)');
      uns.dataset.action = 'unsnooze';
      uns.onclick = () => {
        const holder = card.parentElement;
        const next = card.nextElementSibling;
        optimistic(() => card.remove(),
          () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                           body: { state: 'open' } }),
          () => holder.insertBefore(card, next));
      };
      const dismiss = el('button', 'btn btn--sm btn--danger-ghost', 'Dismiss (Never)');
      dismiss.dataset.action = 'dismiss';
      dismiss.onclick = () => {
        const holder = card.parentElement;
        const next = card.nextElementSibling;
        optimistic(() => card.remove(),
          () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                           body: { state: 'dismissed' } }),
          () => holder.insertBefore(card, next));
      };
      act.append(uns, dismiss);
      card.appendChild(act);
      snGrid.appendChild(card);
    });
    snSec.appendChild(snGrid);
    sec.appendChild(snSec);
  }

  root.appendChild(sec);
}

/* gh #9: goal "⋯" opens a real menu; Delete asks once inline. */
function goalMenu(anchor, x) {
  document.querySelectorAll('.menu').forEach((m) => m.remove());
  const m = el('div', 'menu');
  const done = el('button', null, x.done ? 'Reopen' : 'Complete');
  done.onclick = () => {
    m.remove();
    const row = anchor.closest('.goal-row');
    const want = !x.done;
    const paint = (v) => {
      x.done = v;
      row.classList.toggle('is-done', v);
      const c = row.querySelector('input');
      if (c) c.checked = v;
    };
    optimistic(() => paint(want),
      () => api(`/api/goals/${x.id}`, { body: { done: want } }),
      () => paint(!want));
  };
  const mv = el('button', null,
    x.section === 'goal' ? 'Move to Tracking' : 'Move to Goals');
  mv.onclick = async () => {
    m.remove();
    const to = x.section === 'goal' ? 'tracking' : 'goal';
    await api(`/api/goals/${x.id}`, { body: { section: to } });
    draw();
  };
  const rename = el('button', null, 'Rename…');
  rename.onclick = () => {
    m.remove();
    const row = anchor.closest('.goal-row');
    promptModal('Rename goal', x.title, async (t) => {
      if (!t || !t.trim()) return;
      const titleEl = row.querySelector('.g__title');
      const old = x.title;
      optimistic(() => { x.title = t.trim(); titleEl.textContent = x.title; },
        () => api(`/api/goals/${x.id}`, { body: { title: x.title } }),
        () => { x.title = old; titleEl.textContent = old; });
    });
  };
  const detail = el('button', null, 'Add detail…');
  detail.onclick = () => {
    m.remove();
    const row = anchor.closest('.goal-row');
    promptModal('Add detail', x.subtitle || '', async (v) => {
      const subEl = row.querySelector('.g__sub');
      const oldText = subEl.textContent;
      const old = x.subtitle;
      optimistic(() => { x.subtitle = v || ''; subEl.textContent = v || oldText; },
        () => api(`/api/goals/${x.id}`, { body: { subtitle: v || '' } }),
        () => { x.subtitle = old; subEl.textContent = oldText; });
    });
  };
  const del = el('button', 'danger', 'Delete');
  del.onclick = () => {
    if (del.dataset.c) {
      m.remove();
      const row = anchor.closest('.goal-row');
      const holder = row.parentElement; const next = row.nextElementSibling;
      optimistic(() => row.remove(),
        () => api(`/api/goals/${x.id}`, { method: 'DELETE' }),
        () => holder.insertBefore(row, next));
    } else {
      del.dataset.c = '1'; del.textContent = 'Confirm delete?';
    }
  };
  m.append(done, rename, detail, mv, del);
  anchor.parentElement.appendChild(m);
  menuDismiss(m);
}

/* Shared menu dismissal, factored out of goalMenu for the Feed menu in
   gh #61 and unchanged in behaviour (gh #25): the old { once: true }
   listener fired on the bubbled first Delete click and destroyed the
   menu before the inline confirm could run. Dismiss only on clicks
   outside the menu; Escape always closes. Registered synchronously: the
   opening click is stopped at the "⋯" button, and a deferred register
   raced real keypresses (live probe — Escape landed before the next
   macrotask and hit no listener). */
function menuDismiss(m) {
  const dismiss = () => {
    m.remove();
    document.removeEventListener('click', off);
    document.removeEventListener('keydown', esc);
  };
  const off = (e) => {
    if (!m.contains(e.target)) dismiss();
  };
  const esc = (e) => {
    if (e.key === 'Escape') dismiss();
  };
  document.addEventListener('click', off);
  document.addEventListener('keydown', esc);
}

async function drawGoals(root) {
  const goals = await api('/api/goals');
  const sec = el('section', 'section');
  const title = el('h2', 'section__title', 'Goals');
  sec.appendChild(title);
  const create = el('div', 'create-row');
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  add.onclick = () => {
    modalForm('New goal', [
      { key: 'title', label: 'Title', value: '' },
      { key: 'subtitle', label: 'Subtitle', value: '' },
      { key: 'section', label: 'Section', type: 'select', value: 'goal',
        options: [{label:'Goals', value:'goal'}, {label:'Tracking', value:'tracking'}] },
      { key: 'done', label: 'Done', type: 'checkbox', value: false },
    ], async (vals) => {
      if (!vals.title || !vals.title.trim()) throw new Error('title required');
      await api('/api/goals', { body: { title: vals.title.trim(),
        subtitle: vals.subtitle || '', section: vals.section || 'goal',
        done: !!vals.done } });
      draw();
    });
  };
  create.append(add);
  sec.appendChild(create);

  [['tracking', 'Tracking', 'dot dot--ok'], ['goal', 'Goals', 'dot']].forEach(
    ([key, label, dotCls]) => {
      const g = el('div', 'section');
      const h = el('h3', 'section__title');
      h.append(el('span', dotCls), document.createTextNode(' ' + label));
      g.appendChild(h);
      const rows = (goals || []).filter((x) => x.section === key);
      rows.forEach((x) => {
        const r = el('div', 'goal-row' + (x.done ? ' is-done' : ''));
        const lab = el('label');
        const cb = el('input'); cb.type = 'checkbox'; cb.checked = !!x.done;
        cb.onchange = () => {
          /* gh #74: the row answers the click, not the network. */
          const want = cb.checked;
          const paint = (v) => {
            x.done = v;
            cb.checked = v;
            r.classList.toggle('is-done', v);
          };
          optimistic(() => paint(want),
            () => api(`/api/goals/${x.id}`, { body: { done: want } }),
            () => paint(!want));
        };
        lab.appendChild(cb);
        const mainEl = el('div', 'g__main');
        mainEl.append(el('div', 'g__title', x.title),
          el('div', 'g__sub', x.subtitle || new Date(x.created_at * 1000)
            .toLocaleDateString()));
        const dots = el('button', 'goal__del', '⋯');
        dots.title = dots.ariaLabel = 'Goal actions';
        dots.onclick = (e) => { e.stopPropagation(); goalMenu(dots, x); };
        r.append(lab, mainEl, dots);
        g.appendChild(r);
      });
      if (!rows.length) {
        g.appendChild(el('div', 'empty--section', 'Nothing here yet.'));
      }
      sec.appendChild(g);
    });
  root.appendChild(sec);
}

/* gh #34: in-app preview for text artifacts. The card keeps its raw
   href (middle-click/download); left-click fetches and shows the text
   in a dialog. role=dialog + .lib-preview are the suite's selectors. */
function libPreview(title, text) {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card lib-preview');
  card.setAttribute('role', 'dialog');
  card.appendChild(el('h3', null, title));
  card.appendChild(el('pre', 'lib-preview__body', text));
  const close = el('button', 'btn btn--ghost btn--sm', 'Close');
  ov.appendChild(card);
  close.onclick = () => ov.remove();
  card.appendChild(close);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
}

/* ---------------- projects (background agent runs) ---------------- */

const PROJECT_ORDER = ['running', 'waiting', 'queued', 'done', 'failed', 'cancelled'];
const PROJECT_LIVE = ['queued', 'running', 'waiting'];
const PROJECT_REPORT_MAX = 160;

/* Transcript rows go through the chat's own renderEvent, one row per
   event. The chat's grouping layer (ingestRun/actFlush) is deliberately
   not used: it keeps module-level run buffers that belong to the open
   chat, and a transcript must not disturb them. */
function renderTranscriptRows(host, events) {
  events.forEach((ev, i) => {
    try {
      /* the contract carries ts and no seq; renderEvent reads created_at
         for the time stamp and seq for the row marker. */
      const row = renderEvent({ ...ev, seq: i, created_at: ev.ts });
      if (row) {
        row.dataset.eventSeq = String(i);
        host.appendChild(row);
      }
    } catch (e) {
      console.error('renderEvent failed at index', i, e);
      host.appendChild(el('div', 'bubble bubble--system',
        'This message could not be rendered.'));
    }
  });
}

/* Read-only modal (libPreview precedent). Never navigates and never adds
   the agent chat to state.chats, which would surface it in the sidebar. */
async function openProjectTranscript(project) {
  let data;
  try {
    data = await api(`/api/projects/${project.id}/events`);
  } catch (error) {
    /* A project removed since the list was drawn closes silently and the
       list catches up, so the click never dead-ends (gh #36 guard). */
    let gone = false;
    try {
      const rows = (await api('/api/projects')) || [];
      gone = !rows.some((p) => p.id === project.id);
    } catch (e) { /* list unreachable: report the original failure */ }
    if (gone) {
      if (state.view === 'projects') draw();
      return;
    }
    toast(String(error.message || error), { error: true });
    return;
  }
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card lib-preview');
  card.setAttribute('role', 'dialog');
  card.appendChild(el('h3', null, data.title || project.title));
  const body = el('div', 'lib-preview__body');
  const events = data.events || [];
  if (!events.length) body.appendChild(el('p', 'field__hint', 'No events yet.'));
  renderTranscriptRows(body, events);
  const close = el('button', 'btn btn--ghost btn--sm', 'Close');
  close.onclick = () => ov.remove();
  card.append(body, close);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
}

function projectRow(p) {
  const item = el('div', 'list-item');
  item.dataset.id = String(p.id);
  const mainEl = el('div', 'list-item__main');
  const firstLine = String(p.last_report || '').split('\n')[0];
  const report = firstLine.length > PROJECT_REPORT_MAX
    ? firstLine.slice(0, PROJECT_REPORT_MAX - 1) + '…' : firstLine;
  const reportEl = el('div', 'list-item__sub', report);
  reportEl.title = p.last_report || '';
  mainEl.append(el('div', 'list-item__tool', p.title),
    reportEl,
    el('div', 'list-item__meta', `check ${p.checks} of ${p.max_turns}`),
    el('div', 'list-item__meta',
      `${p.spent_chars} of ${p.budget_chars} chars`));
  if ((p.status === 'failed' || p.status === 'cancelled') && p.error) {
    mainEl.appendChild(el('div', 'list-item__sub', p.error));
  }
  const chip = el('span', 'chip', p.status);
  chip.dataset.status = p.status;
  item.append(mainEl, chip);
  const acts = el('div', 'approval__actions');
  const transcript = el('button', 'btn btn--sm btn--ghost', 'Transcript');
  transcript.onclick = () => openProjectTranscript(p);
  acts.appendChild(transcript);
  if (PROJECT_LIVE.includes(p.status)) {
    const stop = el('button', 'btn btn--sm btn--danger-ghost', 'Stop');
    stop.onclick = async () => {
      /* disabled before the await so a second click cannot POST again */
      stop.disabled = true;
      let res;
      try {
        res = await api(`/api/projects/${p.id}/stop`, { method: 'POST' });
      } catch (e) {
        stop.disabled = false;
        toast(String(e.message || e), { error: true });
        return;
      }
      if (!res || res.ok !== true) {
        stop.disabled = false;
        toast('stop failed', { error: true });
        return;
      }
      if (state.view === 'projects') draw();
    };
    acts.appendChild(stop);
  }
  item.appendChild(acts);
  return item;
}

async function drawProjects(root) {
  const generation = draw.gen;
  const rows = (await api('/api/projects')) || [];
  if (generation !== draw.gen) return;
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Projects'));
  if (!rows.length) sec.appendChild(el('p', 'field__hint', 'No projects yet.'));
  /* an unknown status still gets a group rather than vanishing */
  const extra = [...new Set(rows.map((r) => r.status))]
    .filter((s) => !PROJECT_ORDER.includes(s));
  [...PROJECT_ORDER, ...extra].forEach((status) => {
    const group = rows.filter((r) => r.status === status);
    if (!group.length) return;
    sec.appendChild(el('h4', null, status));
    group.forEach((p) => sec.appendChild(projectRow(p)));
  });
  root.appendChild(sec);
}

async function drawLibrary(root) {
  const arts = await api('/api/artifacts');
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Library'));
  const grid = el('div', 'lib-grid');
  if (!(arts || []).length) {
    grid.appendChild(el('div', 'empty__title', 'Nothing created yet'));
    grid.appendChild(el('div', 'empty--section',
      'Files your agent produces land here automatically.'));
  }
  (arts || []).forEach((a) => {
    const card = el('a', 'lib-card');
    card.href = `/api/artifacts/${a.id}/raw`;
    card.append(
      el('div', 'lib-card__label', `Artifact • ${new Date(a.created_at * 1000)
        .toLocaleDateString()}`),
      el('div', 'lib-card__name', a.title));
    if (/\.(md|markdown|txt|text|csv|json|log)$/i.test(a.title || '')) {
      card.onclick = async (e) => {
        e.preventDefault();
        try {
          const res = await fetch(card.href, { credentials: 'same-origin' });
          if (!res.ok) throw new Error(res.statusText || String(res.status));
          libPreview(a.title, (await res.text()).slice(0, 200000));
        } catch (err) { toast(String(err.message || err), { error: true }); }
      };
    }
    grid.appendChild(card);
  });
  sec.appendChild(grid);
  root.appendChild(sec);
}

async function drawApprovals(root) {
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Approvals'));
  let approvals = [];
  try { approvals = await api('/api/approvals'); } catch (e) { approvals = []; }
  (approvals || []).slice().reverse().forEach((a) => {
    const item = el('div', 'list-item');
    const mainEl = el('div', 'list-item__main');
    mainEl.append(el('div', 'list-item__tool', a.tool),
      el('div', 'list-item__sub', a.purpose || ''));
    const chipCls = (pend, dec) => `chip chip--${pend ? 'pending'
      : dec === 'deny' ? 'deny' : dec === 'always' ? 'always' : 'allow'}`;
    const pend = a.status === 'pending';
    const chip = el('span', chipCls(pend, a.decision), pend ? 'pending' : a.decision);
    item.append(mainEl, chip);
    if (pend) {
      /* gh #32: act from the list itself — a blocked turn must be
         releasable wherever its request is visible, not only from the
         source chat's inline card. */
      const acts = el('div', 'approval__actions');
      const decide = async (decision) => {
        try {
          await api(`/api/approvals/${a.id}`, { body: { decision } });
          acts.remove();
          chip.className = chipCls(false, decision);
          chip.textContent = decision;
          refreshApprovalBadge();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
      deny.onclick = () => decide('deny');
      const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
      allow.onclick = () => decide('allow_once');
      acts.append(deny, allow);
      if (a.class !== 'sensitive-write') {
        const always = el('button', 'btn btn--sm btn--ghost', 'Allow always');
        always.onclick = () => decide('always');
        acts.appendChild(always);
      }
      item.appendChild(acts);
    }
    sec.appendChild(item);
  });
  if (!(approvals || []).length) sec.appendChild(el('div', 'empty--section',
    'Nothing yet — your agent asks here before it acts.'));
  root.appendChild(sec);
}

// Show inferred interests with links to the conversations that support them.
async function drawInterests(root) {
  const section = el('section', 'settings-interests');
  section.appendChild(el('h4', null, 'Interests'));
  const list = el('div');
  section.appendChild(list);
  root.appendChild(section);
  try {
    const rows = await api('/api/interests');
    if (!rows.length) {
      list.appendChild(el('p', 'field__hint', 'No interests recorded yet.'));
    }
    for (const row of rows) {
      const item = el('div', 'interest-row');
      item.appendChild(el('strong', null, row.topic));
      const status = row.state === 'active' ? 'Active' : 'Dormant';
      item.appendChild(el('span', 'chip', status));
      row.evidence.forEach((source) => {
        const chat = state.chats.find((c) => c.id === source.chat_id);
        if (!chat) return;
        const evidence = el('button', 'btn btn--sm btn--ghost',
          `${chat.title} · message ${source.seq}`);
        evidence.onclick = () => memGuard(() => {
          state.chatId = chat.id;
          state.evidenceSeq = source.seq;
          connectWs();
          state.view = 'chat';
          draw();
        });
        item.appendChild(evidence);
      });
      const remove = el('button', 'btn btn--sm btn--danger-ghost', 'Remove');
      remove.setAttribute('aria-label', `Remove interest ${row.topic}`);
      remove.onclick = async () => {
        remove.disabled = true;
        try {
          await api(`/api/interests/${row.id}`, { method: 'DELETE' });
          item.remove();
          if (!list.childElementCount) {
            list.appendChild(el('p', 'field__hint', 'No interests recorded yet.'));
          }
        } catch (error) {
          remove.disabled = false;
          toast(error.message, { error: true });
        }
      };
      item.appendChild(remove);
      list.appendChild(item);
    }
  } catch (error) {
    list.appendChild(el('p', 'field__hint', error.message));
  }
}

async function drawSettings(root) {
  const gen = draw.gen;
  const s = await api('/api/settings');
  if (gen !== draw.gen) return;  // gh #47: newer draw owns the surface
  const g1 = el('div', 'settings-group');
  g1.appendChild(el('h3', null, 'LLM endpoint'));
  /* gh #11: labels bound by for/id; key masked with show/hide;
     gh #3: the key field is empty unless you type — the display mask
     never round-trips through Save again. */
  let n = 0;
  const mk = (label, val, hint, opts = {}) => {
    const f = el('div', 'field');
    const id = 'set-' + (++n);
    const lab = el('label', null, label);
    lab.htmlFor = id;
    f.appendChild(lab);
    const i = el('input');
    i.id = id; i.value = val || '';
    if (opts.type) i.type = opts.type;
    if (opts.placeholder) i.placeholder = opts.placeholder;
    if (opts.autocomplete) i.autocomplete = opts.autocomplete;
    f.appendChild(i);
    if (opts.toggle) {
      const b = el('button', 'btn btn--sm btn--ghost field__toggle', 'Show');
      b.type = 'button';
      b.onclick = () => {
        const p = i.type === 'password';
        i.type = p ? 'text' : 'password';
        b.textContent = p ? 'Hide' : 'Show';
      };
      f.appendChild(b);
    }
    if (hint) f.appendChild(el('div', 'field__hint', hint));
    g1.appendChild(f);
    return i;
  };
  const url = mk('Base URL', s.base_url, 'OpenAI-compatible, e.g. http://host:8080/v1',
    { placeholder: 'http://host:8080/v1', autocomplete: 'off' });
  const key = mk('API key', '',
    s.api_key_set ? 'a key is saved — type to replace, leave empty to keep it'
      : 'stored as-is; accounts are the boundary',
    { type: 'password', autocomplete: 'new-password', toggle: true,
      placeholder: s.api_key_set ? '•••• (saved)' : 'sk-…' });
  const model = mk('Model', s.model, '',
    { placeholder: 'model name', autocomplete: 'off' });
  /* gh #58: the context window the compaction trigger budgets
     against. Blank = the override chain (endpoint discovery, then
     the small built-in default); the detected value and the live
     measured ratio show through so a blank field is not a blind one. */
  const winPh = s.context_window_detected
    ? `auto - detected ${s.context_window_detected} tokens`
    : 'auto - not detected';
  const winHint = (typeof s.token_ratio === 'number' && s.token_ratio)
    ? `blank = auto-detect; measured ${s.token_ratio.toFixed(2)} `
      + 'chars/token on your traffic'
    : 'blank = auto-detect from the endpoint';
  const win = mk('Context window', s.context_window ? s.context_window : '',
    winHint, { type: 'number', autocomplete: 'off', placeholder: winPh });
  const f = el('div', 'field');
  const plab = el('label', null, 'Policy');
  plab.htmlFor = 'set-policy';
  f.appendChild(plab);
  const pol = el('select');
  pol.id = 'set-policy';
  ['standard', 'cautious'].forEach((p) => {
    const o = el('option', null, p); o.value = p;
    if (s.policy === p) o.selected = true;
    pol.appendChild(o);
  });
  f.appendChild(pol);
  g1.appendChild(f);
  /* gh #38: where the model's thinking should show at all. */
  const rf = el('div', 'field');
  const rlab = el('label', null, 'Show reasoning');
  rlab.htmlFor = 'set-reason';
  rf.appendChild(rlab);
  const rea = el('select');
  rea.id = 'set-reason';
  ['off', 'collapsed', 'expanded'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.show_reasoning || 'collapsed') === v) o.selected = true;
    rea.appendChild(o);
  });
  rf.appendChild(rea);
  g1.appendChild(rf);
  /* gh #45: whether image attachments ride the model call. */
  const vf = el('div', 'field');
  const vlab = el('label', null, 'Vision (image attachments)');
  vlab.htmlFor = 'set-vision';
  vf.appendChild(vlab);
  const vis = el('select');
  vis.id = 'set-vision';
  ['off', 'auto', 'on'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.vision || 'auto') === v) o.selected = true;
    vis.appendChild(o);
  });
  vf.appendChild(vis);
  g1.appendChild(vf);
  /* gh #47: the cross-chat read tools (chat.list/chat.read). Off
     removes them from the model's tool list entirely. */
  const cf = el('div', 'field');
  const clab = el('label', null, 'Cross-chat reads');
  clab.htmlFor = 'set-crosschat';
  cf.appendChild(clab);
  const cch = el('select');
  cch.id = 'set-crosschat';
  ['on', 'off'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.cross_chat_reads === false ? 'off' : 'on') === v)
      o.selected = true;
    cch.appendChild(o);
  });
  cf.appendChild(cch);
  g1.appendChild(cf);
  const save = el('button', 'btn btn--primary btn--sm', 'Save');
  save.onclick = async () => {
    /* gh #58: blank saves 0 (auto); a typed value must be a positive
       whole number before it costs the user a round trip. */
    let winTok = 0;
    if (win.value !== '') {
      winTok = parseInt(win.value, 10);
      if (Number.isNaN(winTok) || winTok < 1) {
        toast('context window must be a positive whole number',
          { error: true });
        return;
      }
    }
    const body = { base_url: url.value, model: model.value,
                   policy: pol.value, show_reasoning: rea.value,
                   vision: vis.value,
                   cross_chat_reads: cch.value === 'on',
                   context_window: winTok };
    if (key.value) body.api_key = key.value;
    try {
      await api('/api/settings', { method: 'PUT', body });
      state.showReason = body.show_reasoning;
      toast('saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  g1.appendChild(save);
  const g2 = el('div', 'settings-group');
  g2.appendChild(el('h3', null, 'Appearance'));
  const sw = el('label', 'switch');
  const cb = el('input'); cb.type = 'checkbox'; cb.checked = state.theme === 'dark';
  cb.onchange = () => {
    state.theme = cb.checked ? 'dark' : 'light';
    localStorage.setItem('tb-theme', state.theme);
    document.documentElement.classList.toggle('dark', cb.checked);
  };
  sw.append(cb, el('span', 'toggle'));
  g2.appendChild(sw);
  g2.appendChild(document.createTextNode(' Dark mode'));
  /* gh #1: host-side secret vault. The API exposes names only, and
     this UI follows: values are typed into password fields, sent once,
     and never re-rendered. Rotate replaces the value; delete revokes. */
  const gsec = el('div', 'settings-group settings-secrets');
  gsec.appendChild(el('h3', null, 'Secrets'));
  const vlist = el('div', 'vault-list');
  const vdraw = async () => {
    vlist.textContent = '';
    const vs = (await api('/api/vault')).names;
    if (!vs.length) {
      vlist.appendChild(el('div', 'field__hint',
        'no secrets yet — the agent uses them through secret.exec'));
    }
    vs.forEach((v) => {
      const row = el('div', 'vault-row');
      row.appendChild(el('span', 'vault-row__name', v.name));
      const rot = el('input', 'vault-row__rot');
      rot.type = 'password'; rot.autocomplete = 'new-password';
      rot.placeholder = 'new value';
      rot.setAttribute('aria-label', 'New value for ' + v.name);
      const rb = el('button', 'btn btn--sm btn--ghost', 'Rotate');
      rb.onclick = async () => {
        if (!rot.value) { toast('new value required', { error: true }); return; }
        try {
          await api(`/api/vault/${v.name}`,
                    { method: 'PUT', body: { value: rot.value } });
          rot.value = '';
          toast('rotated ' + v.name);
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      const del = el('button', 'btn btn--sm btn--ghost', 'Delete');
      del.onclick = async () => {
        try {
          await api(`/api/vault/${v.name}`, { method: 'DELETE' });
          toast('deleted ' + v.name);
          vdraw();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      row.append(rot, rb, del);
      vlist.appendChild(row);
    });
  };
  const addRow = el('div', 'vault-row');
  const an = el('input'); an.placeholder = 'name'; an.autocomplete = 'off';
  an.setAttribute('aria-label', 'Secret name');
  const av = el('input'); av.type = 'password'; av.placeholder = 'value';
  av.autocomplete = 'new-password';
  av.setAttribute('aria-label', 'Secret value');
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  add.onclick = async () => {
    try {
      await api('/api/vault',
        { method: 'POST', body: { name: an.value, value: av.value } });
      toast('secret ' + an.value + ' added');
      an.value = ''; av.value = '';
      vdraw();
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  addRow.append(an, av, add);
  gsec.append(vlist, addRow);
  vdraw();
  const g3 = el('div', 'settings-group');
  g3.appendChild(el('h3', null, 'Memory files'));
  const tabs = el('div', 'memory-tabs');
  /* gh #68: every file tab carries a non-persisted preamble - what
     the file is for, when the agent reads it, that it can go stale -
     plus the last-edit stamp. UI copy; never written into the file. */
  const MEM_NOTE = {
    MEMORY: 'Durable facts the agent keeps between conversations. '
      + 'A nightly pass keeps it tidy.',
    SOUL: 'ACCESS WITH CARE: the persona you agreed to in chat. The '
      + 'agent only rewrites it with your approval; saving here '
      + 'replaces the whole thing.',
    IDENTITY: 'One-line identity facts the agent leads with.',
    AGENTS: 'How work gets done here: conventions, tool and site '
      + 'quirks, mistakes not to repeat. Do not pad it - a short, '
      + 'accurate file beats a long, stale one.',
    TOOLS: 'Only what is unique to this machine: hosts, devices, '
      + 'aliases, workarounds.',
    USER: 'Who you are - only what you have told the agent. It '
      + 'never assumes what you have not said.',
    PROACTIVE_PREFERENCES: 'Your consent sheet for reaching out '
      + 'unasked: what to say, what never to say, when and how. Read '
      + 'before every compose; never-topics never surface.',
    HEARTBEAT: 'One check per line, run on the schedule set under '
      + 'Proactive. An empty file means nothing runs.',
  };
  const memNote = el('p', 'memory-note');
  /* gh #26: bound label + filename-aware aria/Save; memBase holds the
     loaded/saved text so memDirty can see unsaved edits. */
  const memField = el('div', 'field');
  const memLab = el('label', null, 'Text of MEMORY');
  memLab.htmlFor = 'memory-ta';
  const ta = el('textarea', 'memory__ta');
  ta.rows = 8;
  ta.id = 'memory-ta';
  ta.setAttribute('aria-label', 'Memory file MEMORY');
  memField.append(memLab, ta);
  const saveMem = el('button', 'btn btn--sm btn--primary', 'Save MEMORY');
  const load = async (name) => {
    state.memName = name;
    tabs.querySelectorAll('button').forEach((b) =>
      b.classList.toggle('is-active', b.textContent === name));
    const m = await api(`/api/memory/${name}`);
    ta.value = m.text || '';
    state.memBase = ta.value;
    memLab.textContent = 'Text of ' + name;
    ta.setAttribute('aria-label', 'Memory file ' + name);
    saveMem.textContent = 'Save ' + name;
    memNote.textContent = (MEM_NOTE[name] || '') + ' The agent '
      + 're-reads this file at the start of every conversation, so '
      + 'edits take effect next conversation; it can be out of date. ';
    const stamp = el('span', 'mem-stamp');
    stamp.textContent = m.mtime ? 'edited ' + ago(m.mtime) : '';
    memNote.append(stamp);
  };
  ['MEMORY', 'SOUL', 'IDENTITY', 'AGENTS', 'TOOLS', 'USER',
   'PROACTIVE_PREFERENCES', 'HEARTBEAT']
    .forEach((n2) => {
    const b = el('button', null, n2);
    b.onclick = () => memGuard(() => load(n2));
    tabs.appendChild(b);
  });
  saveMem.onclick = async () => {
    await api(`/api/memory/${state.memName}`,
      { method: 'PUT', body: { text: ta.value } });
    state.memBase = ta.value;
    toast('memory saved');
  };
  const redoBtn = el('button', 'btn btn--sm', 'Regenerate persona…');
  redoBtn.title = 'Re-run the persona interview in your Main Chat';
  redoBtn.onclick = () => memGuard(async () => {
    await api('/api/persona/interview', { body: {} });
    toast('Persona interview restarted in your Main Chat');
  });
  g3.append(tabs, memNote, memField, saveMem, redoBtn);
  /* gh #39: Agent group — Pause, plus the VM-admin actions as a
     destructive subsection, each behind the confirm modal. */
  const gag = el('div', 'settings-group settings-agent');
  gag.appendChild(el('h3', null, 'Agent'));
  const psw = el('label', 'switch');
  const pcb = el('input'); pcb.type = 'checkbox'; pcb.id = 'set-paused';
  pcb.checked = !!s.paused;
  pcb.onchange = async () => {
    const want = pcb.checked;
    try {
      await api('/api/settings', { method: 'PUT', body: { paused: want } });
      state.sbPaused = want;
      toast(want ? 'agent paused — its desktop is stopping'
        : 'agent resumed — the desktop starts on its next action');
      refreshSandbox();
    } catch (e) {
      pcb.checked = !want;
      toast(String(e.message || e), { error: true });
    }
  };
  psw.append(pcb, el('span', 'toggle'), document.createTextNode(' Paused'));
  gag.appendChild(psw);
  gag.appendChild(el('div', 'field__hint',
    'While paused the agent refuses new messages, scheduled tasks are skipped and its desktop is stopped.'));
  /* gh #75: an optional dedicated endpoint for subagents. Blank =
     the main model; when set, the main model becomes the one-shot
     fallback if that endpoint fails before the delegated turn's
     first tool call (loop.subagent_cfg owns the rule). */
  const sub = el('div', 'settings-subagent');
  sub.appendChild(el('h4', null, 'Subagent model (optional)'));
  const mkSub = (label, val, hint, opts = {}) => {
    const f = el('div', 'field');
    const id = 'set-' + (++n);
    const lab = el('label', null, label);
    lab.htmlFor = id;
    f.appendChild(lab);
    const i = el('input');
    i.id = id; i.value = val || '';
    if (opts.type) i.type = opts.type;
    if (opts.placeholder) i.placeholder = opts.placeholder;
    if (opts.autocomplete) i.autocomplete = opts.autocomplete;
    f.appendChild(i);
    if (opts.toggle) {
      const b = el('button', 'btn btn--sm btn--ghost field__toggle',
        'Show');
      b.type = 'button';
      b.onclick = () => {
        const p = i.type === 'password';
        i.type = p ? 'text' : 'password';
        b.textContent = p ? 'Hide' : 'Show';
      };
      f.appendChild(b);
    }
    if (hint) f.appendChild(el('div', 'field__hint', hint));
    sub.appendChild(f);
    return i;
  };
  const INHERIT = 'defaults to your main model';
  sub.appendChild(el('div', 'field__hint',
    'Leave blank to use your main model. When set, your main model '
    + 'is used as fallback if this one fails.'));
  const su = mkSub('Base URL', s.subagent_base_url, '',
    { placeholder: INHERIT, autocomplete: 'off' });
  const sk = mkSub('API key', '',
    s.subagent_api_key_set ? 'a key is saved — type to replace, '
      + 'leave empty to keep it' : '',
    { type: 'password', autocomplete: 'new-password', toggle: true,
      placeholder: s.subagent_api_key_set ? '•••• (saved)' : 'sk-…' });
  const sm = mkSub('Model', s.subagent_model, '',
    { placeholder: INHERIT, autocomplete: 'off' });
  const ssave = el('button', 'btn btn--primary btn--sm', 'Save');
  ssave.onclick = async () => {
    const sbody = { subagent_base_url: su.value,
                    subagent_model: sm.value };
    if (sk.value) sbody.subagent_api_key = sk.value;
    try {
      await api('/api/settings', { method: 'PUT', body: sbody });
      toast('saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  sub.appendChild(ssave);
  gag.appendChild(sub);
  drawInterests(gag);
  /* gh #46: Skills — the desktop directory is the source of truth
     (GET syncs the DB view first), so a SKILL.md the agent authored
     with fs.write appears here and in its prompt unprompted. The
     checkbox PUTs `enabled`; disabled skills leave the catalog. */
  const sks = el('div', 'settings-skills');
  sks.appendChild(el('h4', null, 'Skills'));
  const skList = el('div', 'skill-list');
  sks.appendChild(skList);
  sks.appendChild(el('div', 'field__hint',
    'The agent can author a skill by writing '
    + '.troubadour/skills/<id>/SKILL.md on its desktop; it appears '
    + 'here and in the agent catalog automatically.'));
  const renderSkills = async () => {
    skList.textContent = '';
    let rows = [];
    try { rows = await api('/api/skills'); } catch (e) { rows = []; }
    if (!(rows || []).length) {
      skList.appendChild(el('div', 'empty--section',
        'No skills yet.'));
      return;
    }
    (rows || []).forEach((r) => {
      const row = el('div', 'skill-row');
      const cb = el('input');
      cb.type = 'checkbox'; cb.checked = !!r.enabled;
      cb.setAttribute('aria-label',
        'Enable skill ' + r.skill_id);
      cb.onchange = async () => {
        try {
          await api('/api/skills/' + encodeURIComponent(r.skill_id),
            { method: 'PUT', body: { enabled: cb.checked } });
          toast(cb.checked ? 'skill enabled' : 'skill disabled');
        } catch (e) {
          cb.checked = !cb.checked;
          toast(String(e.message || e), { error: true });
        }
      };
      const main = el('div', 'g__main');
      main.appendChild(el('div', null, r.skill_id));
      if (r.description) {
        main.appendChild(el('div', 'field__hint', r.description));
      }
      const view = el('button', 'btn btn--sm btn--ghost', 'View');
      view.onclick = async () => {
        try {
          const one = await api('/api/skills/'
            + encodeURIComponent(r.skill_id));
          libPreview(r.skill_id, one.body || '(empty)');
        } catch (e) {
          toast(String(e.message || e), { error: true });
        }
      };
      const del = el('button', 'btn btn--sm btn--danger-ghost',
        'Delete');
      let armed = false;
      del.onclick = async () => {
        if (!armed) { armed = true; del.textContent = 'Sure?'; return; }
        try {
          await api('/api/skills/' + encodeURIComponent(r.skill_id),
            { method: 'DELETE' });
          toast('skill deleted');
          renderSkills();
        } catch (e) {
          toast(String(e.message || e), { error: true });
        }
      };
      row.append(cb, main, view, del);
      skList.appendChild(row);
    });
  };
  gag.appendChild(sks);
  renderSkills();
  const danger = el('div', 'settings-danger');
  danger.appendChild(el('h4', null, 'Sandbox desktop'));
  const adminRow = el('div', 'settings-danger__row');
  const admin = (label, cls, title, ok, path, body, done) => {
    const b = el('button', `btn btn--sm ${cls}`, label);
    b.onclick = () => confirmModal(title, ok, async () => {
      b.disabled = true;
      toast(label.toLowerCase() + '…');
      try {
        await api(path, { body });
        toast(done);
      } catch (e) { toast(String(e.message || e), { error: true }); }
      b.disabled = false;
      refreshSandbox();
    }, 'Cancel');
    adminRow.appendChild(b);
  };
  admin('Restart desktop', 'btn--ghost',
    'Restart the sandbox desktop? Open windows and running programs in it close; files are kept.',
    'Restart', '/api/sandbox/restart', {}, 'desktop restarted');
  admin('Reset desktop', 'btn--danger-ghost',
    'Reset the sandbox desktop? This permanently erases every file in it — workspace, memory files and skills — and starts a fresh one.',
    'Erase and reset', '/api/sandbox/reset', { confirm: true }, 'desktop reset');
  admin('Delete desktop', 'btn--danger-ghost',
    'Delete the sandbox desktop? This stops it and permanently erases every file in it — workspace, memory files and skills.',
    'Erase and delete', '/api/sandbox/delete', { confirm: true }, 'desktop deleted');
  danger.appendChild(adminRow);
  gag.appendChild(danger);
  /* Scheduled (crons) subsection inside Agent group */
  const sched = el('div', 'settings-scheduled');
  sched.appendChild(el('h4', null, 'Scheduled'));
  const cronList = el('div', 'cron-list');
  const renderCrons = async () => {
    cronList.textContent = '';
    let crons = [];
    try { crons = await api('/api/crons'); } catch (e) { crons = []; }
    if (!(crons || []).length) {
      cronList.appendChild(el('div', 'empty--section',
        'Nothing scheduled yet.'));
      return;
    }
    (crons || []).forEach((c) => {
      const row = el('div', 'cron-row');
      const mainEl = el('div', 'g__main');
      const abs = c.next_run ? new Date(c.next_run * 1000).toLocaleString() : '';
      const next = c.next_run ? relFuture(c.next_run) : '';
      const sub = el('div', 'g__sub', `every ${c.cron} · next ${next}`);
      if (c.next_run) sub.title = abs;
      const titleEl = el('div', 'g__title', c.prompt);
      mainEl.append(titleEl, sub);
      const toggle = el('input'); toggle.type = 'checkbox';
      toggle.checked = (c.active !== 0);
      toggle.onchange = () => {
        const want = toggle.checked;
        optimistic(() => { c.active = want; },
          () => api(`/api/crons/${c.id}`, { method: 'PUT',
                                           body: { active: want } }),
          () => { c.active = !want; toggle.checked = !want; });
      };
      const edit = el('button', 'btn btn--sm btn--ghost', 'Edit');
      edit.dataset.action = 'edit';
      edit.onclick = () => {
        modalForm('Edit scheduled task', [
          { key: 'prompt', label: 'Prompt', value: c.prompt },
          { key: 'cron', label: 'Every (seconds, or HH:MM daily)', value: c.cron },
          { key: 'active', label: 'Active', type: 'checkbox', value: (c.active !== 0) },
        ], async (vals) => {
          const body = { prompt: vals.prompt, cron: vals.cron,
                         active: !!vals.active };
          /* gh #74: the PUT answers with the stored row, whose next_run
             is server truth, so the row patches in place — no list
             refetch and no settings redraw. */
          const fresh = await api(`/api/crons/${c.id}`,
            { method: 'PUT', body });
          Object.assign(c, fresh && fresh.id ? fresh : body);
          titleEl.textContent = c.prompt;
          const nx = c.next_run ? relFuture(c.next_run) : '';
          sub.textContent = `every ${c.cron} · next ${nx}`;
          if (c.next_run) {
            sub.title = new Date(c.next_run * 1000).toLocaleString();
          }
          toggle.checked = (c.active !== 0);
        });
      };
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      del.dataset.action = 'delete';
      del.onclick = () => {
        confirmModal('Delete this scheduled task?', 'Delete', async () => {
          await api(`/api/crons/${c.id}`, { method: 'DELETE' });
          renderCrons();
        }, 'Cancel');
      };
      const runNow = el('button', 'btn btn--sm btn--ghost', 'Run now');
      runNow.onclick = async () => {
        try { await api(`/api/crons/${c.id}/run`, { method: 'POST' }); toast('triggered'); }
        catch (e) { toast(String(e.message||e), {error:true}); }
      };
      row.append(toggle, mainEl, edit, del, runNow);
      cronList.appendChild(row);
      /* gh #69: one cron's run history, fetched on first open —
         each closed run as status · trigger · time, newest first. */
      const hist = el('details', 'cron-history');
      hist.appendChild(el('summary', null, 'Run history'));
      const histBody = el('div', 'cron-history__body');
      hist.appendChild(histBody);
      hist.ontoggle = async () => {
        if (!hist.open || hist.dataset.loaded) return;
        hist.dataset.loaded = '1';
        try {
          const runs = (await api(`/api/crons/${c.id}/runs`)).items || [];
          if (!runs.length) {
            histBody.appendChild(el('div', 'cron-history__empty',
              'No runs yet.'));
            return;
          }
          runs.forEach((r) => {
            const when = new Date(r.started_at * 1000).toLocaleString();
            histBody.appendChild(el('div', 'cron-history__row',
              `${r.status} · ${r.triggered_by} · ${when}`));
          });
        } catch (e) {
          hist.dataset.loaded = '';
          histBody.appendChild(el('div', 'cron-history__empty',
            'Could not load runs.'));
        }
      };
      cronList.appendChild(hist);
    });
  };
  const cronAdd = el('button', 'btn btn--sm btn--primary', 'Add');
  cronAdd.id = 'cron-add';
  cronAdd.onclick = () => {
    modalForm('New scheduled task', [
      { key: 'prompt', label: 'Prompt', value: '' },
      { key: 'cron', label: 'Every (seconds, or HH:MM daily)', value: '' },
      { key: 'active', label: 'Active', type: 'checkbox', value: true },
    ], async (vals) => {
      if (!vals.prompt || !vals.prompt.trim()) throw new Error('prompt required');
      await api('/api/crons', { body: { prompt: vals.prompt.trim(), cron: vals.cron, active: !!vals.active } });
      renderCrons();
    });
  };
  sched.append(cronAdd, cronList);
  gag.appendChild(sched);
  renderCrons();

  /* Proactive sub-section */
  const gpro = el('div', 'settings-group settings-proactive');
  gpro.appendChild(el('h3', null, 'Proactive'));
  const dialField = el('div', 'field');
  const dialLabel = el('label', null, 'Proactive');
  dialLabel.htmlFor = 'set-proactive';
  dialField.appendChild(dialLabel);
  const dial = el('select');
  dial.id = 'set-proactive';
  ['off', 'only-important', 'all'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.proactive || 'only-important') === v) o.selected = true;
    dial.appendChild(o);
  });
  dialField.appendChild(dial);
  gpro.appendChild(dialField);

  const qh = (typeof s.quiet_hours === 'object' && s.quiet_hours) ? s.quiet_hours
    : { on: false, start: '01:00', end: '05:00' };
  const qhWrap = el('div', 'field');
  const qhLab = el('label', null, 'Quiet hours');
  qhWrap.appendChild(qhLab);
  const qhOn = el('input'); qhOn.type = 'checkbox'; qhOn.checked = !!qh.on;
  qhOn.id = 'set-qh-on';
  const qhOnLab = el('label', null, 'On'); qhOnLab.htmlFor = 'set-qh-on';
  const qhStart = el('input'); qhStart.type = 'time'; qhStart.value = qh.start || '01:00';
  qhStart.id = 'set-qh-start';
  const qhEnd = el('input'); qhEnd.type = 'time'; qhEnd.value = qh.end || '05:00';
  qhEnd.id = 'set-qh-end';
  qhWrap.append(qhOn, qhOnLab, qhStart, qhEnd);
  gpro.appendChild(qhWrap);

  const hint = el('div', 'field__hint', '');
  const nextDigestText = (nl) => {
    const v = Number(nl || 0);
    if (!v) return 'Next digest: within 24 hours';
    try { return 'Next digest: ' + new Date(v * 1000).toLocaleString(); }
    catch (e) { return 'Next digest: within 24 hours'; }
  };
  const hintEl = el('div', 'field__hint', nextDigestText(s.nightly_last));
  gpro.appendChild(hintEl);
  /* gh #67: the heartbeat checklist is HEARTBEAT.md itself; the
     schedule belongs to the server (heartbeat_tick_s), never to this
     file. The count parses the same rule the server uses: body lines
     under "## Checks"; parenthetical guidance is not a check. */
  const hbChecks = (text) => {
    const lines = String(text || '').split('\n');
    const start = lines.findIndex((l) => /^##\s*checks\b/i.test(l.trim()));
    if (start < 0) return 0;
    let n = 0;
    for (const l of lines.slice(start + 1)) {
      const t = l.trim();
      if (t.startsWith('#')) break;
      if (!t || (t.startsWith('(') && t.endsWith(')'))) continue;
      n += 1;
    }
    return n;
  };
  const hbRow = el('div', 'field settings-heartbeat');
  const hbText = el('span', 'settings-heartbeat__status',
                   'Heartbeat: loading…');
  const hbEdit = el('button', 'btn btn--sm', 'Edit checks…');
  hbEdit.onclick = () => memGuard(() => load('HEARTBEAT'));
  hbRow.append(hbText, hbEdit);
  gpro.appendChild(hbRow);
  const tickMin = Math.round(Number(s.heartbeat_tick_s || 1800) / 60);
  api('/api/memory/HEARTBEAT').then((m) => {
    const n = hbChecks(m.text);
    hbText.textContent = 'Heartbeat: '
      + (n ? n + ' scheduled check' + (n === 1 ? '' : 's') : 'no checks yet')
      + ' — runs about every ' + tickMin + ' minutes';
  }).catch(() => {
    hbText.textContent = 'Heartbeat — runs about every ' + tickMin
      + ' minutes';
  });

  const errEl = el('div', 'field__hint', '');
  errEl.style.color = 'var(--danger)';
  gpro.appendChild(errEl);

  const applyProactive = async (patch) => {
    errEl.textContent = '';
    try {
      await api('/api/settings', { method: 'PUT', body: patch });
    } catch (e) {
      errEl.textContent = String(e.message || e);
      // keep stored values displayed: reload settings
      try {
        const fresh = await api('/api/settings');
        if (fresh.proactive) dial.value = fresh.proactive;
        const fqh = (typeof fresh.quiet_hours === 'object' && fresh.quiet_hours) ? fresh.quiet_hours : qh;
        qhOn.checked = !!fqh.on;
        qhStart.value = fqh.start || '01:00';
        qhEnd.value = fqh.end || '05:00';
        hintEl.textContent = nextDigestText(fresh.nightly_last);
      } catch (e2) { /* keep */ }
    }
  };

  dial.onchange = () => applyProactive({ proactive: dial.value });
  qhOn.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });
  qhStart.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });
  qhEnd.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });

  root.append(g1, gag, g2, gsec, g3, gpro);
  load('MEMORY');
}

/* ---------------- sandbox + activity ---------------- */

/* gh #59: one paint of the control state, from every source that knows
   it (the click that toggled it, the pane refresh, the poll). The
   drawer's button says what it will do next and reads as pressed while
   taken; the header chip says the same thing with the drawer closed. */
function paintTakeover(on) {
  const chip = $('.header__takeover');
  if (chip) chip.hidden = !on;
  const tk = $('.pane__takeover');
  if (tk) {
    tk.textContent = on ? 'You have control' : 'Take control';
    tk.setAttribute('aria-pressed', on ? 'true' : 'false');
    tk.classList.toggle('is-on', !!on);
  }
}

/* The flag is server-side, so a control taken in another tab or from
   the phone has to reach this view. Read-only: unlike refreshSandbox
   this never asks the server to ensure a desktop and never rebuilds the
   pane, so it is safe on the shared poll. */
async function syncTakeover() {
  let s;
  try {
    s = await api('/api/sandbox');
  } catch (e) {
    return;
  }
  state.takeover = !!s.takeover;
  paintTakeover(state.takeover);
}

async function refreshSandbox() {
  try {
    const s = await api('/api/sandbox');
    state.sandboxStatus = s.status; state.takeover = !!s.takeover;
    state.sbPaused = !!s.paused;
    if (s.status === 'running') state.sbFailed = null;
    const chip = sandboxChip(s);
    paintTakeover(state.takeover);
    const tkEl = $('.pane__takeover');
    if (tkEl) {
      const live = chip === 'live';
      tkEl.disabled = !live;
      tkEl.title = !live ? TK_NOT_LIVE
        : state.takeover ? 'Hand the desktop back to the agent'
          : 'Hold the desktop; the agent pauses while you do';
    }
    const statusEl = $('.pane__status');
    if (statusEl) {
      /* gh #39 chip vocabulary: connecting | live | paused by you |
         failed (+Retry). Raw docker states never render here. */
      statusEl.textContent = '';
      const label = chip === 'paused-by-you' ? 'paused by you' : chip;
      const c = el('span', 'pane__chip', label);
      c.dataset.state = chip;
      const extra = chip === 'live'
        ? `${state.takeover ? ' · you have control' : ''}${s.last_active ? ' · last activity ' + ago(s.last_active) : ''}`
        : '';
      statusEl.append(dot(state), c);
      if (extra) statusEl.append(document.createTextNode(extra));
      if (chip === 'failed') {
        const retry = el('button', 'btn btn--sm btn--ghost pane__retry', 'Retry');
        retry.title = state.sbFailed || 'retry';
        retry.onclick = async () => {
          state.sbFailed = null;
          retry.disabled = true;
          try { await api('/api/sandbox/restart', { body: {} }); }
          catch (e) { state.sbFailed = String(e.message || e); }
          refreshSandbox();
        };
        statusEl.append(retry);
      }
    }
    /* Connecting: ask the server to ensure the desktop (always-on, or
       the user opened the pane in elastic mode). One request at a time. */
    if (chip === 'connecting' && !state.sbEnsuring
        && (s.mode === 'always-on' || state.paneOpen)) {
      state.sbEnsuring = true;
      api('/api/sandbox/start', { body: {} })
        .catch((e) => { state.sbFailed = String(e.message || e); })
        .finally(() => { state.sbEnsuring = false; refreshSandbox(); });
    }
    const frame = $('.pane__frame'), hint = $('.pane__hint');
    if (frame) {
      frame.style.display = s.status === 'running' ? '' : 'none';
      if (s.status === 'running' && !frame.getAttribute('src')) {
        fetch('/desktop/vnc.html')
          .then(r => {
            if (r.ok) {
              const q = 'autoconnect=true&resize=scale&path=desktop/websockify';
              frame.src = '/desktop/vnc.html?' + q;
              frame.addEventListener('load', () => {
                /* gh #1: the noVNC pane authenticates with the
                   per-sandbox password (owner-scoped endpoint). */
                api('/api/desktop/password')
                  .then((p) => {
                    try {
                      frame.contentWindow.postMessage(
                        { type: 'password', password: p.password }, '*');
                    } catch (e) { /* cross-origin: no auth needed */ }
                  })
                  .catch(() => { /* not owner/absent: leave as-is */ });
              }, { once: true });
            } else {
              setTimeout(refreshSandbox, 5000);
            }
          })
          .catch(() => setTimeout(refreshSandbox, 5000));
      }
    }
    if (hint) {
      hint.style.display = s.status === 'running' ? 'none' : '';
      hint.textContent = state.sbPaused
        ? 'Agent paused — turn Paused off in Settings › Agent to resume.'
        : 'The desktop appears here once it is live.';
    }
  } catch (e) { /* auth races */ }
}

/* gh #39: Take control is disabled until the desktop is live
   (gh #27 pins the word "start" in this tooltip). */
const TK_NOT_LIVE = 'the desktop is not live yet — it starts automatically';

/* gh #39: map server state to the chip vocabulary. */
function sandboxChip(s) {
  if (s.paused) return 'paused-by-you';
  if (s.status === 'running') return 'live';
  if (state.sbFailed) return 'failed';
  return 'connecting';
}

function dot(ok) {
  return el('span', `dot ${state.sandboxStatus === 'running' ? 'dot--ok' : 'dot--off'}`);
}

function ago(epoch) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - epoch));
  if (s < 45) return 'just now';
  if (s < 3600) return Math.round(s / 60) + 'm ago';
  return Math.round(s / 3600) + 'h ago';
}

async function showActivity() {
  const overlay = el('div', 'overlay');
  const panel = el('div', 'panel');
  const head = el('div', 'panel__head');
  const who = state.user?.agent_name || 'Assistant';
  head.appendChild(el('h3', null, `${who} — today`));
  const close = el('button', 'pane__close', '✕');
  close.title = close.ariaLabel = 'Close activity panel';
  close.onclick = () => overlay.remove();
  head.appendChild(close);
  const body = el('div', 'panel__body');
  panel.append(head, body);
  overlay.appendChild(panel);
  overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  document.body.appendChild(overlay);
  const today = new Date().toDateString();
  for (const c of state.chats) {
    const evs = await api(`/api/chats/${c.id}/events?after=0`);
    const rows = (Array.isArray(evs) ? evs : evs.events || []).filter((ev) =>
      ['tool_call', 'status'].includes(ev.type) &&
      new Date(ev.created_at * 1000).toDateString() === today);
    if (!rows.length) continue;
    body.appendChild(el('div', 'panel__group-title', c.title || 'Chat'));
    rows.forEach((ev) => {
      const e = el('div', 'panel__event');
      e.append(
        el('span', 'panel__time', new Date(ev.created_at * 1000).toLocaleTimeString(
          undefined, { hour: '2-digit', minute: '2-digit' })),
        el('span', 'panel__text',
          ev.type === 'tool_call' ? `⚙ ${ev.payload.name}` : ev.payload.text || ''));
      body.appendChild(e);
    });
  }
  /* gh #12: errors survive their toast — last N live in this panel */
  if (state.errors.length) {
    body.appendChild(el('div', 'panel__group-title', 'Recent errors'));
    state.errors.slice().reverse().forEach((er) => {
      const e = el('div', 'panel__event');
      e.append(
        el('span', 'panel__time', new Date(er.at).toLocaleTimeString(
          undefined, { hour: '2-digit', minute: '2-digit' })),
        el('span', 'panel__text', er.msg));
      body.appendChild(e);
    });
  }
  /* gh #48: the panel doubles as the agent's profile - what the user
     already said yes to (the reference app's approved-permissions list). */
  try {
    const apps = await api('/api/approvals');
    const okBy = {};
    (Array.isArray(apps) ? apps : []).forEach((a) => {
      if (a.status === 'resolved'
          && (a.decision === 'allow_once' || a.decision === 'always')) {
        okBy[a.tool] = (okBy[a.tool] || 0) + 1;
      }
    });
    body.appendChild(el('div', 'panel__group-title',
      'Approved permissions'));
    const names = Object.keys(okBy).sort();
    if (!names.length) {
      body.appendChild(el('div', 'panel__event panel__muted',
        'nothing approved yet'));
    }
    names.forEach((t) => {
      const e = el('div', 'panel__event');
      e.append(el('span', 'panel__text', `✓ ${t} (×${okBy[t]})`));
      body.appendChild(e);
    });
  } catch (e) { /* approvals unreadable: the day log above stands */ }
}

/* ---------------- boot ---------------- */

(async function boot() {
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  try {
    state.user = await api('/api/me');
    renderShell();
    refreshApprovalBadge();
    /* gh #59: the control flag rides the poll that already exists; a
       third timer for one chip would only cost another round trip. */
    setInterval(() => {
      refreshApprovalBadge();
      syncTakeover();
    }, APPROVAL_POLL_MS);
    refreshFeedBadge();
    setInterval(refreshFeedBadge, APPROVAL_POLL_MS);
  } catch (e) {
    renderAuth();
  }
})();
