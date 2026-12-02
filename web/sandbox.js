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

(async function boot() {
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  registerOffline();
  try {
    state.user = await api('/api/me');
    const saved = localStorage.getItem('tb-view');
    if (saved && (TABS.includes(saved) || saved === 'settings')) state.view = saved;
    /* a notification (or any #feed-style link) names the tab to open */
    const linked = viewFromHash();
    if (linked) state.view = linked;
    clearHash();
    renderShell();
    outboxPaint();
    offerApp();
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
    /* No answer at all (and no saved copy): that is a connection problem,
       not a signed-out user, so say so and come back when the network does. */
    if (/can't reach the server/.test(String(e.message))) {
      renderAuth('Can\u2019t reach your Troubadour server right now. This '
        + 'page reconnects by itself when your connection returns.');
      window.addEventListener('online', () => location.reload(), { once: true });
    } else {
      renderAuth();
    }
    offerApp();
  }
})();
