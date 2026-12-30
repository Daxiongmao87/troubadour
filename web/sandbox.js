/* Troubadour SPA - Sandbox status and takeover, the agent activity panel, and boot.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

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
   the phone has to reach this view. So does a desktop that stopped or
   started: the pane then repaints once. An elastic desktop stopped to
   save resources, so watching it never starts it again. */
async function syncTakeover() {
  let s;
  try {
    s = await api('/api/sandbox');
  } catch (e) {
    return;
  }
  state.takeover = !!s.takeover;
  paintTakeover(state.takeover);
  if (s.status !== state.sandboxStatus && !state.sbEnsuring) refreshSandbox(true);
}

async function refreshDesktopSessions() {
  try {
    const data = await api('/api/desktop/sessions');
    const sessions = Array.isArray(data?.sessions) ? data.sessions : [];
    const waiting = Array.isArray(data?.waiting) ? data.waiting : [];
    state.desktopSessions = sessions;
    const sid = state.desktopSession || 'primary';
    const active = sessions.find((x) => x.session_id === sid) || sessions[0] || null;
    state.desktopSession = active ? active.session_id : 'primary';

    const sel = $('.pane__session-select');
    if (sel) {
      const sig = sessions.map((x) => `${x.session_id}:${x.display}:${x.holder_role || ''}:${x.user_takeover ? 1 : 0}`).join('|');
      if (sel.dataset.sig !== sig) {
        sel.dataset.sig = sig;
        sel.textContent = '';
        sessions.forEach((x) => {
          const opt = el('option');
          opt.value = x.session_id;
          const ctl = x.user_takeover ? ' · you' : (x.holder_role ? ` · ${x.holder_role}` : '');
          const baseTitle = x.title || x.session_id;
          const disp = x.display && !baseTitle.includes(x.display) ? ` (${x.display})` : '';
          opt.textContent = `${baseTitle}${disp}${ctl}`;
          sel.appendChild(opt);
        });
      }
      sel.value = state.desktopSession;
    }

    const meta = $('.pane__session-meta');
    if (meta) {
      const cap = `${data?.active_project_desktops || 0} project desktops`;
      const ctl = active?.user_takeover ? 'you have control'
        : (active?.holder_role ? `controlled by ${active.holder_role}` : 'idle');
      const waitTxt = waiting.length
        ? ` · ${waiting.length} waiting (${waiting[0].reason || 'desktop slot'})`
        : '';
      meta.textContent = `${active ? active.display : ':1'} (${ctl}) · ${cap}${waitTxt}`;
    }

    if (active && active.session_id !== 'primary') {
      paintTakeover(!!active.user_takeover);
    }
  } catch (e) { /* desktop sessions optional when signed out */ }
}

/* Conceal the viewer before navigation. Its credentials dialog may paint
   before load, and the RFB challenge may also arrive much later. */
function desktopHint(frame, message, retry) {
  const hint = $('.pane__hint');
  frame.style.display = message ? 'none' : '';
  hint.style.display = message ? '' : 'none';
  hint.textContent = message;
  if (retry) {
    const button = document.createElement('button');
    button.className = 'btn btn--sm btn--ghost';
    button.textContent = 'Retry';
    button.onclick = retry;
    hint.append(button);
  }
}

function signInDesktopViewer(frame, target, sid) {
  const doc = frame.contentDocument;
  const current = () => frame.isConnected && frame.contentDocument === doc
    && frame.dataset.sessionSrc === target && (state.desktopSession || 'primary') === sid
    && state.sandboxStatus === 'running' && doc.URL === location.origin + target;
  if (!doc || !current()) return;
  const dialog = doc.getElementById('noVNC_credentials_dlg');
  const input = doc.getElementById('noVNC_password_input');
  const send = doc.getElementById('noVNC_credentials_button');
  const status = doc.getElementById('noVNC_status');
  const open = () => dialog.classList.contains('noVNC_open')
    && input.isConnected && send.isConnected && !input.value;
  let timeout, pending = false;
  const observer = new MutationObserver(update);
  function cancel() {
    observer.disconnect();
    clearTimeout(timeout);
    frame.cancelViewer = null;
  }
  const active = () => frame.cancelViewer === cancel && current();
  function failed() {
    if (!active()) return;
    cancel();
    desktopHint(frame, 'Could not connect to the desktop. ', () => {
      if (current()) loadDesktopSessionFrame(true);
    });
  }
  async function update() {
    if (!active()) return;
    if (!open() && doc.documentElement.classList.contains('noVNC_connected')) {
      clearTimeout(timeout);
      timeout = null;
      desktopHint(frame, '');
      return;
    }
    if (status.matches('.noVNC_open.noVNC_status_error')) return failed();
    desktopHint(frame, 'Connecting to the desktop…');
    timeout ??= setTimeout(failed, 30000);
    if (pending || !open()) return;
    pending = true;
    try {
      const result = await api('/api/desktop/password');
      if (!active() || !open()) return;
      if (!result.password) return failed();
      // Dismiss the challenge warning before showing a connected desktop.
      if (status.matches('.noVNC_open.noVNC_status_warn')) status.click();
      input.value = result.password;
      try { send.click(); } finally { input.value = ''; }
    } catch (e) { failed(); }
    finally { pending = false; }
  }
  frame.cancelViewer = cancel;
  doc.defaultView.addEventListener('pagehide', () => {
    if (frame.cancelViewer !== cancel) return;
    cancel();
    frame.style.display = 'none';
  }, { once: true });
  if (!dialog || !input || !send || !status) return failed();
  for (const node of [dialog, doc.documentElement, status]) {
    observer.observe(node, { attributeFilter: ['class'] });
  }
  update();
}

function loadDesktopSessionFrame(forceReload) {
  const frame = $('.pane__frame');
  if (!frame || state.sandboxStatus !== 'running') return;
  const sid = state.desktopSession || 'primary';
  if (sid !== 'primary' && !/^project-[0-9]+$/.test(sid)) return;
  const base = sid === 'primary' ? 'desktop' : 'desktop/sessions/' + sid;
  const viewerUrl = '/' + base + '/vnc.html';
  const target = `${viewerUrl}?autoconnect=true&resize=scale&path=${encodeURIComponent(base + '/websockify')}`;
  if (!forceReload && frame.dataset.sessionSrc === target) return;
  frame.cancelViewer?.();
  delete frame.dataset.sessionSrc;
  desktopHint(frame, 'Connecting to the desktop…');
  const probe = new AbortController();
  const deadline = setTimeout(unavailable, 30000);
  frame.cancelViewer = () => {
    clearTimeout(deadline);
    probe.abort();
  };
  const current = () => !probe.signal.aborted && frame.isConnected
    && (state.desktopSession || 'primary') === sid && state.sandboxStatus === 'running';
  function unavailable() {
    if (!current()) return;
    frame.cancelViewer();
    desktopHint(frame, 'Could not reach the desktop. ', () => loadDesktopSessionFrame(true));
    setTimeout(refreshSandbox, 5000);
  }
  /* Probe availability server-side first: fetching vnc.html directly
     logs a browser console error on the 502 a dead upstream returns,
     even though unavailable() handles it. The probe always answers
     200 JSON, so a down sandbox shows the hint without a bad fetch. */
  fetch('/api/desktop/available?session_id=' + encodeURIComponent(sid), { signal: probe.signal })
    .then(async (r) => {
      if (!current()) return;
      if (!r.ok) throw Error();
      const data = await r.json();
      if (!current()) return;
      if (!data || !data.available) throw Error();
      return fetch(viewerUrl, { signal: probe.signal });
    })
    .then((r) => {
      if (!r) return;
      if (!current()) return;
      if (!r.ok) throw Error();
      frame.dataset.sessionSrc = target;
      frame.onload = () => {
        if (!current()) return;
        clearTimeout(deadline);
        signInDesktopViewer(frame, target, sid);
      };
      frame.src = target;
    })
    .catch(unavailable);
}

async function refreshSandbox(watching = false) {
  try {
    const s = await api('/api/sandbox');
    state.sandboxStatus = s.status; state.takeover = !!s.takeover;
    state.sbPaused = !!s.paused;
    if (s.status === 'running') state.sbFailed = null;
    state.sbStopped = watching && s.mode !== 'always-on' && s.status !== 'running';
    const chip = sandboxChip(s);
    paintTakeover(state.takeover);
    const tkEl = $('.pane__takeover');
    if (tkEl) {
      const live = chip === 'live';
      tkEl.disabled = !live;
      tkEl.title = chip === 'stopped' ? SB_STOPPED
        : !live ? TK_NOT_LIVE
        : state.takeover ? 'Hand the desktop back to the agent'
          : 'Hold the desktop; the agent pauses while you do';
    }
    const statusEl = $('.pane__status');
    if (statusEl) {
      /* gh #39 chip vocabulary: connecting | live | paused by you |
         failed (+Retry) | stopped (+Start). Raw docker states never render here. */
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
      if (chip === 'stopped') {
        const start = el('button', 'btn btn--sm btn--ghost pane__retry', 'Start');
        start.onclick = () => { start.disabled = true; refreshSandbox(); };
        statusEl.append(start);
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
    await refreshDesktopSessions();
    if (s.status === 'running') {
      loadDesktopSessionFrame(false);
    } else if (frame && hint) {
      frame.cancelViewer?.();
      frame.style.display = 'none';
      delete frame.dataset.sessionSrc;
      hint.style.display = '';
      hint.textContent = state.sbPaused
        ? 'Agent paused — turn Paused off in Settings › Agent to resume.'
        : state.sbStopped ? SB_STOPPED : 'The desktop appears here once it is live.';
    }
  } catch (e) { /* auth races */ }
}

/* gh #39: Take control is disabled until the desktop is live
   (gh #27 pins the word "start" in this tooltip). */
const TK_NOT_LIVE = 'the desktop is not live yet — it starts automatically';

const SB_STOPPED = 'The desktop stopped. Press Start to open it again.';

/* gh #39: map server state to the chip vocabulary. */
function sandboxChip(s) {
  if (s.paused) return 'paused-by-you';
  if (s.status === 'running') return 'live';
  if (state.sbFailed) return 'failed';
  return state.sbStopped ? 'stopped' : 'connecting';
}

function dot(ok) {
  return el('span', `dot ${state.sandboxStatus === 'running' ? 'dot--ok' : 'dot--off'}`);
}

function ago(epoch) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - epoch));
  if (s < 45) return 'just now';
  if (s < 3600) return Math.round(s / 60) + 'm ago';
  if (s < 2 * 86400) return Math.round(s / 3600) + 'h ago';
  if (s < 45 * 86400) return Math.round(s / 86400) + 'd ago';
  return new Date(epoch * 1000).toLocaleDateString();
}

async function showActivity() {
  const overlay = el('div', 'overlay');
  const panel = el('div', 'panel');
  const head = el('div', 'panel__head');
  const who = state.user?.agent_name || 'Assistant';
  head.appendChild(el('h3', null, `${who} — today`));
  const close = el('button', 'pane__close');
  close.appendChild(icon('x', { size: 18 }));
  close.title = close.ariaLabel = 'Close activity panel';
  close.onclick = () => overlay.remove();
  head.appendChild(close);
  const body = el('div', 'panel__body');
  panel.append(head, body);
  overlay.appendChild(panel);
  overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  mountModal(overlay, panel, `${who} - today`, close);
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
     already said yes to (its approved-permissions list). */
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

let shellPollersStarted = false;
function startShellPollers() {
  outboxPaint();
  offerApp();
  refreshApprovalBadge();
  refreshFeedBadge();
  if (shellPollersStarted) return;
  shellPollersStarted = true;
  /* gh #59: the control flag rides the poll that already exists; a
     third timer for one chip would only cost another round trip. */
  setInterval(() => {
    if (!state.user) return;
    refreshApprovalBadge();
    syncTakeover();
    loadChats().catch(() => {});
    /* gh #65: identity rides this poll rather than a third timer: the
       frame that announces a change is transient, so the poll is what
       makes the header self-healing instead of one-shot. It reads the
       network, so it runs only on a tab the user can see -- a tab kept in
       the background for hours costs one request per tick for a header
       nobody is looking at. The approval badge and takeover deliberately
       KEEP polling while hidden: a background tab that stopped would miss a
       live blocker, which is the one thing that poll exists to catch. */
    /* gh #65: the visibility gate has one escape hatch -- a hidden tab whose
       heal has NOT landed keeps retrying (bounded) so a transient failure at
       the moment of focus cannot leave it stale until the NEXT focus. */
    if (identityShouldHeal()) refreshAgentIdentity();
  }, APPROVAL_POLL_MS);
  /* gh #65: the heal on becoming visible lives in core.js's single
     visibilitychange handler, not here -- a second listener would fire one
     extra /api/me on every focus. */
  setInterval(() => {
    if (!state.user) return;
    refreshFeedBadge();
  }, APPROVAL_POLL_MS);
}

(async function boot() {
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  registerOffline();
  const address = parseDeepLink(location.hash);
  const draft = takeReloadDraft();
  try {
    state.user = await api('/api/me');
    if (state.user.setup_step) return renderOwnerSetup(state.user.setup_step);
    const saved = localStorage.getItem('tb-view');
    if (saved && (TABS.includes(saved) || saved === 'settings')) state.view = saved;
    /* A notification (or any #projects/<id> / #chat/<id> link) names where to open.
       One tapped while this page was starting waits in pendingLink and is newer. */
    const linked = state.pendingLink || address;
    state.pendingLink = null;
    if (linked) {
      state.view = linked.view;
      if (linked.chatId) state.pendingChatId = linked.chatId;
      if (linked.eventId) state.replyTarget = linked;
      if (linked.projectId) state.focusProjectId = linked.projectId;
      if (linked.enrollCode) state.pendingEnrollCode = linked.enrollCode;
      if (linked.section) state.pendingSettingsSection = linked.section;
    }
    clearHash();
    renderShell(!linked && draft?.who === state.user.email ? draft : null);
    startShellPollers();
  } catch (e) {
    /* No answer at all (and no saved copy): that is a connection problem,
       not a signed-out user, so say so and come back when the network does. */
    if (/can't reach the server/.test(String(e.message))) {
      window.addEventListener('online', () => location.reload(), { once: true });
      if (inAndroidApp()) return showUnreachableServer();
      renderAuth('Can\u2019t reach your Troubadour server right now. This '
        + 'page reconnects by itself when your connection returns.');
    } else {
      renderAuth();
    }
    offerApp();
  }
})();
