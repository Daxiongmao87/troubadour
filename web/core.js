/* Troubadour SPA — vanilla JS, no build step, no CDN deps.
   Talks to the REST + WS contract (see docs/architecture.md). Data is rendered with
   textContent only; never innerHTML with server data. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const state = {
  user: null, chats: [], chatId: null, ws: null, view: 'chat', busy: {},
  events: [], theme: localStorage.getItem('tb-theme') || 'light',
  paneOpen: localStorage.getItem('tb-pane') === '1',
  takeover: false, sandboxStatus: '', memName: 'MEMORY', memBase: null,
  sbPaused: false, sbFailed: null, sbEnsuring: false,
  chatScroll: {}, tabScroll: {}, chatLoaded: {}, chatForceBottom: {},
  refCache: {}, streamNode: null, streamThink: null,
  showReason: 'collapsed', errors: [], llmSet: true,
  agentOpen: localStorage.getItem('tb-agent-open') === '1',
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

/* A tab's opening: title (the .section__title the suites read), one
   line of what the tab is for, and the primary action(s) on the right.
   Every tab starts the same way, so the page never jumps between them. */
function pageHead(title, sub, ...actions) {
  const head = el('div', 'page-head');
  const text = el('div', 'page-head__text');
  text.appendChild(el('h1', 'section__title', title));
  if (sub) text.appendChild(el('p', 'page-sub', sub));
  head.appendChild(text);
  if (actions.length) {
    const box = el('div', 'page-head__actions');
    box.append(...actions);
    head.appendChild(box);
  }
  return head;
}

/* An empty state says what is missing, why that is fine, and offers the
   one action that changes it. `action` is an optional <button>. */
function emptyState(iconName, title, text, action) {
  const box = el('div', 'empty');
  const ic = el('div', 'empty__icon');
  ic.appendChild(icon(iconName, { size: 24 }));
  box.append(ic, el('div', 'empty__title', title));
  if (text) box.appendChild(el('p', null, text));
  if (action) box.appendChild(action);
  return box;
}

function syncToastClearance() {
  const box = $('#toasts');
  if (!box) return;
  const comp = document.querySelector('.composer');
  if (comp && comp.offsetParent !== null) {
    const r = comp.getBoundingClientRect();
    if (r.height > 0) {
      box.style.bottom = `${Math.ceil(window.innerHeight - r.top + 10)}px`;
      return;
    }
  }
  box.style.bottom = '';
}
window.addEventListener('resize', syncToastClearance);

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

/* What the connection line says while the page runs on saved copies
   (sw.js served them because the server was unreachable or too slow). */
const SAVED_NOTE = 'offline — showing what was saved';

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
  /* sw.js marks an answer it served from the device's copy because the
     network failed or was too slow: say so, and clear it once fresh data
     arrives (only this notice; a reconnect notice is the socket's). */
  if (res.headers.get('X-TB-Offline')) {
    /* A meta caller is a background self-heal (the identity poll), and it has
       no business declaring the whole app's connectivity: it runs every tick
       on every visible tab, so letting it raise SAVED_NOTE would paint a
       notice the user never caused and cannot act on. It still reads the flag
       off its own response. Clearing on a FRESH answer is deliberately left
       open to every caller -- recovery is a signal worth showing. A saved
       copy is not recovery, so a meta caller leaves the notice alone. */
    if (!opts.meta) {
      state.savedCopy = true;
      setConn(SAVED_NOTE);
    }
  } else if (state.savedCopy) {
    state.savedCopy = false;
    if (connEl && connEl.textContent === SAVED_NOTE) setConn('');
  }
  if (!res.ok) {
    let d = '';
    try { d = errorDetail(await res.json()); } catch (e) { /* keep */ }
    if (res.status === 401) {
      /* Only a session that ENDED re-draws the sign-in card. A wrong
         password is also a 401, and redrawing then wiped the card's own
         error message and the email the user had just typed. */
      if (state.user) {
        state.user = null;
        renderAuth('Your session ended. Sign in again to continue.');
      }
      const err = new Error(d || 'not signed in');
      err.status = res.status;
      throw err;
    }
    /* Callers match on err.status (e.g. a vault 409 means "exists, rotate")
       instead of substring-matching the message text. */
    const err = new Error(d || res.statusText || String(res.status));
    err.status = res.status;
    throw err;
  }
  const value = res.status === 204 ? null : await res.json();
  /* opt-in: one caller needs to know whether what it just got was the
     device's saved copy, and must not learn it from a flag another poll's
     response could have flipped in between. */
  return opts.meta ? { value, offline: !!res.headers.get('X-TB-Offline') } : value;
}

/* Every modal goes through here (audit U-2): Esc closes it, Tab stays
   inside it, focus starts where the caller says and returns to the
   control that opened it; #app is inert while an overlay is mounted. */
const syncModalInert = () => { const app = $('#app'); if (app) app.inert = !!document.querySelector('.overlay'); };

function mountModal(ov, card, title, focusEl) {
  const opener = document.activeElement;
  card.setAttribute('role', 'dialog');
  card.setAttribute('aria-modal', 'true');
  card.setAttribute('aria-label', title);
  // Callers dismiss overlays with remove(), including after async saves.
  // Restore focus on removal, before the next key can land on the page.
  const closed = new MutationObserver(() => {
    if (ov.isConnected) return;
    closed.disconnect(); document.removeEventListener('keydown', keys, true); syncModalInert();
    if (document.activeElement === document.body && opener?.isConnected) opener.focus();
  });
  const keys = (e) => {
    if (!ov.isConnected || !ov.contains(e.target)) return;
    if (e.key === 'Escape') { e.stopPropagation(); ov.remove(); return; }
    if (e.key !== 'Tab') return;
    const f = [...card.querySelectorAll('button, input, select, textarea, a[href], [tabindex]:not([tabindex="-1"])')]
      .filter((n) => !n.disabled && n.offsetParent !== null);
    if (!f.length) return;
    const first = f[0];
    const last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  document.addEventListener('keydown', keys, true);
  document.body.appendChild(ov);
  syncModalInert(); closed.observe(document.body, { childList: true });
  if (focusEl && focusEl.focus) focusEl.focus();
}

/* Small custom modal replacing window.prompt (gh #10). */
function promptModal(title, value, onok) {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, title));
  const i = el('input'); i.value = value || '';
  i.setAttribute('aria-label', title);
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
  mountModal(ov, card, title, i);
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
  mountModal(ov, card, title, no);
}
let modalFieldId = 0;
function modalForm(title, fields, onSave) {
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card');
  card.appendChild(el('h3', null, title));
  const inputs = {};
  const visibility = [];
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
    inp.id = f.id || 'modal-field-' + ++modalFieldId;
    lab.htmlFor = inp.id;
    if (f.type === 'checkbox') wrap.classList.add('field--check');
    wrap.append(lab, inp);
    card.appendChild(wrap);
    inputs[f.key] = inp;
    if (typeof f.showWhen === 'function') visibility.push({ f, wrap });
  });
  const readValues = () => {
    const vals = {};
    Object.keys(inputs).forEach((k) => {
      const inp = inputs[k];
      vals[k] = inp.type === 'checkbox' ? inp.checked : inp.value;
    });
    return vals;
  };
  const applyVisibility = () => {
    const vals = readValues();
    visibility.forEach(({ f, wrap }) => { wrap.hidden = !f.showWhen(vals); });
  };
  if (visibility.length) {
    Object.values(inputs).forEach((inp) => {
      inp.addEventListener('change', applyVisibility);
      inp.addEventListener('input', applyVisibility);
    });
    applyVisibility();
  }
  const err = el('div', 'field__error', '');
  err.setAttribute('role', 'alert'); card.appendChild(err);
  const row = el('div', 'modal__row');
  const cancel = el('button', 'btn btn--ghost btn--sm', 'Cancel');
  const save = el('button', 'btn btn--primary btn--sm', 'Save');
  cancel.onclick = () => ov.remove();
  let saving = false; save.onclick = async () => {
    if (saving) return; saving = true;
    try { await onSave(readValues(), err); ov.remove(); }
    catch (e) { err.textContent = String(e.message || e); }
    finally { saving = false; }
  };
  card.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || e.altKey || e.ctrlKey
        || e.metaKey || e.shiftKey || e.repeat || !(e.target instanceof HTMLInputElement)
        || !/^(text|search|url|email|password|number|tel)$/.test(e.target.type)) return;
    e.preventDefault(); save.click();
  });
  row.append(cancel, save); card.appendChild(row);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  const firstShown = Object.values(inputs).find((n) => !n.closest('.field').hidden);
  mountModal(ov, card, title, firstShown || Object.values(inputs)[0]);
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

/* The one owner of the theme switch: the sidebar button and the
   Settings checkbox both call it. */
function setTheme(dark) {
  state.theme = dark ? 'dark' : 'light';
  localStorage.setItem('tb-theme', state.theme);
  document.documentElement.classList.toggle('dark', dark);
  document.querySelectorAll('.theme-toggle').forEach((b) => {
    b.setAttribute('aria-pressed', String(dark));
    b.replaceChildren(icon(dark ? 'sun' : 'moon', { size: 17 }));
    b.title = dark ? 'Switch to light mode' : 'Switch to dark mode';
  });
}

/* ---------------- auth ---------------- */

/* `notice` is a one-line reason shown above the form: a session that
   ended mid-use says so instead of silently showing a login card. */
function inviteFromHash() {
  const m = /^#?invite=([A-Za-z0-9_-]{8,128})$/.exec(String(location.hash || '').trim());
  return m ? m[1] : '';
}

function renderAuth(notice = '') {
  disconnectWs();
  document.body.classList.remove('has-composer');
  approvalTitleCount = 0;
  document.title = APP_TITLE;
  state.user = null;
  state.events = [];
  state.chatLoaded = {};
  state.chatForceBottom = {};
  state.chatScroll = {};
  state.refCache = {};
  liveBlocks.clear();
  $('.feed-ticker')?.disposeTicker?.();
  const app = $('#app');
  app.textContent = '';
  if (connEl && !connEl.isConnected) mountShellBanner(connEl, 'conn--floating');
  const hashInvite = inviteFromHash();
  if (hashInvite) state.inviteToken = hashInvite;
  const inviteToken = state.inviteToken || '';
  let mode = inviteToken ? 'register' : 'login';
  let regInfo = null;
  let updatePolicy;

  const draw = () => {
    app.textContent = '';
    const wrap = el('div', 'auth');
    const card = el('div', 'auth__card');
    const head = el('div', 'auth__head');
    const brand = el('div', 'brand');
    brand.append(brandMark(34), el('span', 'brand__name', 'Troubadour'));
    head.appendChild(brand);
    head.appendChild(el('h1', null, mode === 'login' ? 'Sign in' : 'Create account'));
    head.appendChild(el('p', 'auth__sub', 'Your personal agent sandbox'));
    card.appendChild(head);
    /* One alert region for every failure on this card (role=alert, so a
       screen reader announces it); the notice shares it. */
    const msg = el('div', 'auth__error');
    msg.setAttribute('role', 'alert');
    msg.hidden = true;
    const say = (text, kind) => {
      msg.textContent = '';
      msg.classList.toggle('auth__error--info', kind === 'info');
      if (text) msg.append(icon('alert', { size: 16 }), el('span', null, text));
      msg.hidden = !text;
    };
    if (notice) say(notice, 'info');
    // Registration policy can arrive after autofill or typing. Keep this form
    // and its focus, and never replace a validation error with an invite notice.
    updatePolicy = () => {
      if (mode !== 'register' || !regInfo || !msg.hidden || btn.disabled) return;
      if (regInfo.mode === 'closed') {
        say('Account creation is closed on this server. Ask the owner to create an account for you.', 'info');
      } else if (inviteToken && regInfo.invite_valid) {
        const lbl = regInfo.invite_label ? ` (${regInfo.invite_label})` : '';
        say(`You were invited to join this server${lbl}. Create your account below.`, 'info');
      } else if (inviteToken && regInfo.invite_valid === false) {
        say(`${regInfo.invite_reason || 'This invite link is not valid.'} Ask the person who invited you for a fresh link.`);
      } else if (regInfo.mode === 'invite-owner' || regInfo.mode === 'invite-user') {
        say('An invite link is required to create an account on this server. Ask '
          + (regInfo.mode === 'invite-owner' ? 'the server owner' : 'a member')
          + ' to send you one.', 'info');
      }
    };
    /* gh #5: a real <form> gives Enter-to-submit and required-field
       validation; the toggle is a keyboard-reachable button; copy carries
       no raw status codes (api() strips them). Every field has a real
       <label> - a placeholder is not a name. */
    const form = el('form');
    form.noValidate = true;
    form.appendChild(msg);
    const field = (id, label, type, autocomplete) => {
      const g = el('div', 'auth__group');
      const lab = el('label', null, label);
      lab.htmlFor = id;
      const inp = el('input');
      inp.id = id; inp.type = type; inp.required = true;
      inp.autocomplete = autocomplete;
      g.append(lab, inp);
      form.appendChild(g);
      return { g, inp };
    };
    const { inp: email } = field('auth-email', 'Email', 'email', 'username');
    const { g: g2, inp: pass } = field('auth-pass', 'Password', 'password',
      mode === 'login' ? 'current-password' : 'new-password');
    email.placeholder = 'you@example.com';
    if (mode === 'register') {
      pass.minLength = 6;
      const hint = el('div', 'field__hint', 'At least 6 characters');
      hint.id = 'auth-pass-hint';
      pass.setAttribute('aria-describedby', hint.id);
      g2.appendChild(hint);
    }
    const btn = el('button', 'btn btn--primary', mode === 'login' ? 'Sign in' : 'Create account');
    btn.type = 'submit';
    const action = btn.textContent;
    updatePolicy();
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (btn.disabled) return;
      if (!email.value.trim() || !pass.value) {
        say('Enter your email and password.');
        (email.value.trim() ? pass : email).focus();
        return;
      }
      btn.disabled = link.disabled = true;
      btn.textContent = mode === 'login' ? 'Signing in…' : 'Creating account…';
      say('');
      try {
        const body = { email: email.value, password: pass.value };
        if (mode === 'register' && inviteToken) body.invite = inviteToken;
        await api(`/api/${mode}`, { body });
        state.inviteToken = '';
        if (typeof clearHash === 'function') clearHash();
        state.user = await api('/api/me');
        if (state.user.setup_step) return renderOwnerSetup(state.user.setup_step);
        if (mode === 'register') {
          const s = await api('/api/settings').catch(() => null);
          state.view = (s && s.using_shared_endpoint) ? 'chat' : 'settings';
        }
        renderShell();
        startShellPollers();
        return;
      } catch (e2) {
        /* the values stay put: a typo is one edit away, not a retype */
        say(String(e2.message || e2));
        pass.select();
      }
      btn.textContent = action;
      btn.disabled = link.disabled = false;
    };
    form.appendChild(btn);
    card.appendChild(form);
    const toggle = el('p', 'auth__toggle');
    toggle.appendChild(document.createTextNode(mode === 'login' ? 'No account? ' : 'Already have one? '));
    const link = el('button', 'linkbtn', mode === 'login' ? 'Sign up' : 'Sign in');
    link.type = 'button';
    link.onclick = () => { mode = mode === 'login' ? 'register' : 'login'; notice = ''; draw(); };
    toggle.appendChild(link);
    card.appendChild(toggle);
    appAuthExtras(card);          /* inside the Android app: Change server */
    wrap.appendChild(card);
    app.appendChild(wrap);
    email.focus();
    cardRoot = wrap;
  };
  let cardRoot;
  draw();
  const q = inviteToken ? `?invite=${encodeURIComponent(inviteToken)}` : '';
  api(`/api/auth/registration${q}`).then((info) => {
    if (state.user || !app.contains(cardRoot)) return;
    if (info.setup) return renderOwnerSetup('claim');
    regInfo = info;
    updatePolicy();
  }).catch(() => {});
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

/* Match chats_list in server/storage/chats.py. */
function countsAsUnread(ev) {
  return ['assistant_message', 'card', 'notice', 'assistant_partial']
    .includes(ev.type)
    || (ev.type === 'attachment' && (ev.payload || {}).kind !== 'frame');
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
  /* No network on the device, or the page is already running on saved
     copies because the server is unreachable: say that, not just
     "reconnecting". The 'online' event and the backoff still reconnect. */
  if (navigator.onLine === false || state.savedCopy) setConn(SAVED_NOTE);
  else setConn(state.wsTries > 2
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
  const after = (opts.resume || state.chatLoaded[chatId]) ? maxSeq(chatId) : 0;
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
    if (opts.resume && feedTickerEnabled()) refreshFeedBadge();
    state.wsTries = 0;
    setConn('');
    outboxFlush();
    loadChats().then(() => state.refreshSend?.()).catch(() => {});
  };
  ws.onclose = (ev) => {
    if (state.ws !== ws || !state.chatId) return;
    if (ev.code === WS_SIGNED_OUT) {
      state.user = null;
      renderAuth('Your session ended. Sign in again to continue.');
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
  if (!document.hidden) {
    reconnectNow();
    if (feedTickerEnabled()) refreshFeedBadge();
    if (state.user && state.view === 'chat' && state.chatId
        && typeof markChatRead === 'function') {
      markChatRead(state.chatId);
    }
    /* gh #65 fix B: becoming visible is the natural heal point -- a tab the
       user comes back to repaints on the tap that shows it rather than up to
       a tick later. This is the shell's ONLY visibilitychange handler, so the
       heal costs one request per focus, never two. */
    if (state.user) refreshAgentIdentity();
  }
});
window.addEventListener('focus', () => {
  if (state.user && state.view === 'chat' && state.chatId
      && !document.hidden && typeof markChatRead === 'function') {
    markChatRead(state.chatId);
  }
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

/* Mount a shell status/offer banner inside .shell-banners (in-flow below
   .header and .feed-ticker so it never overlaps the marquee ticker or content).
   Falls back to floating on document.body only on the unauthenticated auth screen. */
function mountShellBanner(node, floatingClass) {
  if (!node) return;
  const dock = document.querySelector('.main > .shell-banners');
  if (dock) {
    if (floatingClass) node.classList.remove(floatingClass);
    if (node.parentNode !== dock) dock.appendChild(node);
  } else {
    if (floatingClass) node.classList.add(floatingClass);
    if (node.parentNode !== document.body) document.body.appendChild(node);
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
  }
  mountShellBanner(connEl, 'conn--floating');
  connEl.textContent = text || '';
  connEl.hidden = !text;
}

// Track live transitions independently of history and HTTP snapshots.
// A turn can start and finish while the same list request is in flight.
const busyFrames = new Map();
function liveBusy(chatId, busy) {
  if (typeof chatId !== 'number' && typeof chatId !== 'string') return;
  const id = Number(chatId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  state.busy[id] = busy;
  busyFrames.set(id, Symbol());
}

function handleEvent(ev) {
  /* gh #23/#24: transient frames bypass dedupe/history (seq null, never
     stored): deltas paint the stream bubble, queue frames own the rows. */
  if (['assistant_delta', 'block_start', 'block_delta', 'block_end', 'stream_snapshot']
      .includes(ev.type)) { streamFrame(ev); return; }
  if (ev.type === 'queued') { queueSet(ev); return; }
  if (ev.type === 'unqueued') { queueDel(ev.payload.qid); return; }
  if (ev.type === 'identity_updated') {
    if (typeof paintAgentIdentity === 'function') {
      paintAgentIdentity(ev.payload?.agent_name, ev.payload?.agent_avatar);
    }
    return;
  }
  if (ev.type === 'chat_renamed') {
    if (typeof updateChatTitleInSidebar === 'function') {
      updateChatTitleInSidebar(ev.payload?.chat_id, ev.payload?.title);
    }
    return;
  }
  if (ev.type === 'write_fenced') {
    /* #97: a chat message the update fence refused arrives as a
       transient frame (never stored, never replayed): render it like
       an error row so the user gets the pause explanation and retry
       guidance at once, and retire the optimistic row by its qid instead
       of leaving it "sending" until its eight-second timeout. Never
       deduped or kept in state.events: it is a live notice about a
       turn that never ran, not transcript. */
    /* #110 review (Codex P2): a refusal with payload.queued is a
       follow-up refused at queue admission while another turn is still
       running -- retire only that message's optimistic row. Clearing
       the busy flag or the stream here would remove the Stop control
       and erase the running turn's visible stream. A turn refusal
       (no queued flag) means no turn is running: clear busy and the
       stream so the user can send again. */
    const queued = ev.payload && ev.payload.queued === true;
    if (!queued) {
      /* #97: the key comes from the event frame -- coerce it to a finite
         number first, so a crafted chat_id can never write an arbitrary
         property name (e.g. "__proto__") into state.busy. */
      liveBusy(ev.chat_id, false);
    } else {
      /* #110 review (round 3): the running turn may die during the
         update -- its final append refused, so no terminal frame ever
         clears the flag -- and state.busy would then stay true with the
         send button disabled until a reload. The server is authoritative
         (loadChats re-takes is_busy); re-take it shortly after the
         refusal so a dead turn's stale Stop clears on its own. If the
         turn is still running the server still says busy and nothing
         changes; the restart's reconnect re-sync is the backstop for a
         turn that dies later. */
      setTimeout(() => {
        if (typeof loadChats === 'function') loadChats().catch(() => {});
      }, 5000);
    }
    state.refreshSend?.();
    if (ev.payload && ev.payload.qid != null) {
      /* #110 review (Codex P2, round 3): keep the refused message as a
         failed, manually retryable row instead of deleting the only
         remaining client copy -- the composer was already cleared and
         the server never persisted it. The existing failed-row Retry
         button (gh #74) re-sends it; nothing is auto-queued or
         replayed. A qid with no row (an engine-sourced turn) still
         falls through to queueDel, which is a no-op there. */
      const it = state.queued.find((x) => x.qid === ev.payload.qid);
      if (it) {
        it.sending = false;
        it.failed = true;
        if (typeof renderQueued === 'function') renderQueued();
      } else {
        queueDel(ev.payload.qid);
      }
    }
    if (ev.chat_id === state.chatId && state.view === 'chat') {
      if (!queued) streamClear();
      appendEvent({ ...ev, type: 'error' });
    }
    const fresh = Date.now() / 1000 - (ev.created_at || 0) < 30;
    if (fresh && !handleEvent.pause)
      setStatus('error', ev.payload?.text || '');
    return;
  }
  const key = `${ev.chat_id}:${ev.seq}`;
  if (handleEvent.seen.has(key)) return;
  handleEvent.seen.add(key);
  state.events.push(ev);
  if (ev.chat_id === state.chatId) {
    streamClear();
    reconcileStream(ev);
  }
  /* gh #65: busy has exactly two owners -- the server's flag from
     loadChats, and the LIVE frames on this socket. Replaying history
     through handleEvent must not touch it: the last row of a turn that
     died mid-flight is not terminal, so the replay alone decided a dead
     chat was still running, and the Stop button survived every reload
     and every restart because the lie was rebuilt from the database at
     each boot. fetchEvents sets .pause around exactly that loop. */
  if (!handleEvent.pause && (ev.type === 'user_message' || ev.type === 'rewind'))
    liveBusy(ev.chat_id, true);   /* #259: a regenerate starts a turn with no new user_message */
  /* gh #24: the drain echoes the queued text with its qid; the real
     user bubble replaces the pending row. gh #114: while history is
     still loading/filling the row stays until the bubble is painted. */
  if (ev.type === 'user_message' && ev.payload && ev.payload.qid != null) {
    if (typeof queueEcho === 'function') queueEcho(ev.payload.qid);
    else queueDel(ev.payload.qid);
  }
  if (!handleEvent.pause && (ev.type === 'assistant_message'
      || ev.type === 'error' || ev.type === 'interrupted'))
    liveBusy(ev.chat_id, false);
  if (ev.type === 'approval_request' || ev.type === 'approval_resolved')
    refreshApprovalBadge();
  state.refreshSend?.();
  if (!handleEvent.pause && ev.chat_id === state.chatId
      && state.view === 'chat') {
    appendEvent(ev);
    if (countsAsUnread(ev) && !document.hidden && typeof markChatRead === 'function') {
      markChatRead(ev.chat_id);
    }
  }
  if (ev.type === 'user_message' && ev.chat_id === state.chatId) {
    const c = state.chats.find((x) => x.id === state.chatId);
    if (c && c.title === 'New chat') loadChats();
  }
  /* The status line says what the agent is doing NOW. A socket replays
     the whole transcript on connect, so an old error row used to pin
     "That turn ended before it finished" under the avatar for good; only
     a recent row may speak, and a finished reply says "ready" again. */
  const fresh = Date.now() / 1000 - (ev.created_at || 0) < 30;
  if (fresh && !handleEvent.pause) {
    if (ev.type === 'status' || ev.type === 'error' || ev.type === 'interrupted')
      setStatus(ev.type, ev.payload?.text || '');
    else if (ev.type === 'assistant_message') setStatus('ready', 'ready');
  }
}
handleEvent.seen = new Set();

function setStatus(kind, text) {
  const s = $('.avatar__status');
  if (!s) return;
  const txt = text || (kind === 'status' ? 'working…'
    : kind === 'ready' ? 'ready' : 'error');
  s.textContent = txt;
  s.title = txt;              /* gh #15: full text on hover */
  s.setAttribute('aria-label', txt);
}

/* gh #32: pending approvals must be visible from any view: a badge on
   the Approvals tab and the count in the document title. The socket
   only covers the active chat, so a poll keeps other chats' counts
   honest; ws events refresh it instantly for the chat we are on. */
const APP_TITLE = 'Troubadour';
let approvalTitleCount = 0;
const APPROVAL_POLL_MS = 8000;
function paintTitle() {
  const view = String((typeof state !== 'undefined' && state.view) || 'chat');
  const base = `${view.charAt(0).toUpperCase() + view.slice(1)} · ${APP_TITLE}`;
  document.title = approvalTitleCount > 0 ? `(${approvalTitleCount}) ${base}` : base;
}
function setApprovalBadge(n) {
  const tab = document.querySelector('[data-tab="approvals"]');
  if (tab) {
    let b = tab.querySelector('.tab__badge');
    if (!b) { b = el('span', 'tab__badge'); tab.appendChild(b); }
    b.textContent = String(n);
    b.hidden = n <= 0;
  }
  approvalTitleCount = n;
  paintTitle();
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

/* gh #65: what the shell paints at boot is a snapshot of /api/me taken
   once, and the frame that announces a change is transient -- never
   stored, so nothing replays it. A tab that missed that frame (a second
   window, a phone reopened from the task switcher, a socket that was down
   at the moment of the change) would otherwise keep the old face for the
   rest of its life. The poll that already keeps the badges honest
   re-reads the two identity fields; comparing first means the common case
   repaints nothing and costs no layout. */
let identityInFlight = false;
/* Is the header KNOWN to match the server? true after any fresh /api/me and
   after boot's own read; false while a heal attempt is failing. The poll is
   gated on visibility to stop background tabs paying for a header nobody can
   see -- but a hidden tab whose one heal-on-focus request failed (a blip at
   the moment of focus) would otherwise sit stale until the NEXT focus, with
   no recovery path. So the gate is conditional on this: a hidden tab keeps
   polling ONLY while its identity is unverified, and stops the moment a read
   lands. Extra cost is bounded by the outage, not by the tab's lifetime. */
let identityVerified = true;
let identityRetries = 0;
/* Bounded retry: see identityShouldHeal(). Small, and stated here rather
   than read off a wall clock, because there is no cap the app can prove it
   honoured without a timer -- this one is provable from a request count. */
const IDENTITY_HEAL_RETRIES = 3;
/* The visibility gate's escape hatch, exported for the shell poll. */
function identityShouldHeal() {
  return document.visibilityState === 'visible'
    || (!identityVerified && identityRetries < IDENTITY_HEAL_RETRIES);
}
async function refreshAgentIdentity() {
  if (!state.user || identityInFlight) return;
  /* Two triggers now fire this (the visible-tick and the focus handler), so a
     slow /api/me could stack requests -- which is the exact cost the poll was
     gated to reduce. One in flight, drop the rest: a dropped tick is not a
     missed change, because the next tick reads the same authoritative value. */
  identityInFlight = true;
  let got = null;
  try {
    got = await api('/api/me', { meta: true });
  } catch (e) {
    identityInFlight = false;
    identityVerified = false;   /* a failed heal must be retried, see above */
    identityRetries += 1;
    if (identityRetries === IDENTITY_HEAL_RETRIES) {
      /* Give up retrying in the background: an app that has been offline for
         minutes must not keep waking every tab every tick for a header nobody
         is looking at. The next fresh /api/me from ANY caller (a boot read, a
         focus heal, a settings save) re-verifies and re-arms this. */
      console.warn('agent identity could not be re-verified after '
                   + IDENTITY_HEAL_RETRIES + ' tries; the header may be stale '
                   + 'until the next successful read');
    }
    return;
  }
  identityInFlight = false;
  identityVerified = true;
  identityRetries = 0;
  const me = got && got.value;
  if (!me) return;
  /* An answer served from the device's saved copy is the identity as of the
     last time the server was reachable. Painting it can only move the header
     BACKWARD: a tab that already took the live frame (or an earlier fresh
     poll) would repaint the old face the moment the network wobbled. Skip the
     compare and keep what is on screen -- the next reachable tick heals it,
     and the connection banner already says "showing what was saved". */
  if (got.offline) { identityVerified = false; return; }
  const name = me.agent_name, avatar = me.agent_avatar ?? null;
  if ((name ?? '') === (state.user.agent_name ?? '')
      && avatar === (state.user.agent_avatar ?? null)) return;
  if (typeof paintAgentIdentity === 'function') paintAgentIdentity(name, avatar);
  else { state.user.agent_name = name; state.user.agent_avatar = avatar; }
}

function showFeedCountEnabled() {
  return state.user?.show_feed_count !== false;
}
function setFeedBadge(n) {
  state.feedUnseen = Number(n) || 0;
  const tab = document.querySelector('[data-tab="feed"]');
  if (tab) {
    let b = tab.querySelector('.tab__badge');
    if (!b) { b = el('span', 'tab__badge'); tab.appendChild(b); }
    b.textContent = String(state.feedUnseen);
    b.hidden = !showFeedCountEnabled() || state.feedUnseen <= 0;
  }
}
async function refreshFeedBadge() {
  if (!state.user) return;
  try {
    const on = feedTickerEnabled();
    const d = await api(on ? '/api/feed?unread=1' : '/api/feed');
    setFeedBadge((d && d.unseen) || 0);
    paintFeedTicker(on ? (d.items || []) : []);
  } catch (e) { /* keep */ }
}

let pendingViewFocus = null;
function afterNextFocus(selector, fallback, origin) {
  const active = document.activeElement;
  pendingViewFocus = !origin || active === origin || active === document.body
    ? { selector, fallback, generation: (draw.gen || 0) + 1 } : null;
}
function applyPendingFocus(root) {
  const pending = pendingViewFocus;
  pendingViewFocus = null;
  if (!pending || pending.generation !== draw.gen || document.activeElement !== document.body) return;
  const target = root.querySelector(pending.selector)
    || (pending.fallback && root.querySelector(pending.fallback))
    || document.querySelector('.tab[aria-current="page"]') || document.querySelector('#main-content');
  if (!target) return;
  if (target.tabIndex < 0) target.tabIndex = -1;
  target.focus({ preventScroll: true });
  requestAnimationFrame(() => { if (document.activeElement === target && draw.gen === pending.generation) target.scrollIntoView({ block: target.matches('.project-card') ? 'center' : 'nearest', inline: 'nearest' }); });
}

function focusAndReveal(target, block = 'nearest') {
  if (!target) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block, inline: 'nearest' });
}
