/* Troubadour SPA - The app shell: sidebar, header, sandbox pane frame, chat list, and the view router (draw).
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* ---------------- shell ---------------- */

const TABS = ['chat', 'feed', 'ideas', 'goals', 'library', 'approvals', 'projects'];

function renderAvatarCircle(circle, name, avatarId) {
  const who = (name || '').trim() || 'Assistant';
  circle.textContent = '';
  const hasImg = Number.isInteger(Number(avatarId)) && Number(avatarId) > 0;
  circle.classList.toggle('avatar__circle--img', hasImg);
  if (hasImg) {
    const img = document.createElement('img');
    img.className = 'avatar__img';
    img.src = `/api/attachments/${Number(avatarId)}/raw?inline=1`;
    img.alt = '';
    img.onerror = () => {
      circle.classList.remove('avatar__circle--img');
      circle.textContent = who[0].toUpperCase();
    };
    circle.appendChild(img);
  } else {
    circle.textContent = who[0].toUpperCase();
  }
}

/* An identity change is a status message, not only a repaint (WCAG 4.1.3):
   gh #65 made the header heal on a tab that never received the frame, and a
   screen-reader user on that tab would still learn nothing. One polite region
   for the whole shell, text set ONLY on an actual name change, and never on a
   first paint -- describing the starting state announces nothing that
   happened. */
function announceIdentityChange(from, to) {
  /* Deliberately keyed on the NAME, so an avatar-only change is silent: the
     avatar is decoration (renderAvatarCircle sets img.alt = ''), and the
     control's accessible name carries only the agent's name, so there is no
     change in what assistive tech reports and nothing for a status message
     to say. Announcing "My agent is now Vigil" when the name did not change
     would be a status message that contradicts itself. */
  if (!from || from === to) return;
  let live = document.getElementById('identity-live');
  if (!live) {
    live = el('span', 'sr-only');
    live.id = 'identity-live';
    live.setAttribute('aria-live', 'polite');
    document.body.appendChild(live);
  }
  /* `to` is what the header now SAYS, fallback included, so a cleared name
     announces "Assistant" -- the same word the circle carries. There is no
     "no name" state to announce: an unnamed agent renders as Assistant, and
     telling a screen-reader user about a state they cannot see would be a
     status message that contradicts the control's own accessible name. */
  live.textContent = `My agent is now ${to}`;
}

function paintAgentIdentity(name, avatarId) {
  /* Compare what was ON SCREEN, fallback included: an unnamed agent reads
     "Assistant", and "Assistant" -> "Vigil" is a change a user has to hear.
     Comparing the raw setting instead would swallow exactly that case. */
  const was = (state.user?.agent_name || '').trim() || 'Assistant';
  if (state.user) {
    if (name !== undefined) state.user.agent_name = String(name || '');
    if (avatarId !== undefined) state.user.agent_avatar = avatarId ? Number(avatarId) : null;
  }
  const who = (state.user?.agent_name || '').trim() || 'Assistant';
  const avId = state.user?.agent_avatar ?? null;
  const av = $('.avatar');
  if (!av) return;
  const circle = av.querySelector('.avatar__circle');
  const nm = av.querySelector('.avatar__name');
  if (circle) renderAvatarCircle(circle, who, avId);
  if (nm) nm.textContent = who;
  av.title = `${who} — today`;
  av.setAttribute('aria-label', `${who}: what I did today`);
  /* Heal signal for the suite, set on EVERY repaint -- not inside the
     announcement. The first version set it in announceIdentityChange, which
     returns early when the NAME is unchanged, so it contradicted its own
     docstring: an avatar-only change, or a wait for the name that is already
     showing, never fired it and the suite silently paid the full timeout
     instead of failing fast. __identityRepaints lets a test wait on "any
     repaint" when the name is not what changed. */
  window.__identityHealed = who;
  window.__identityRepaints = (window.__identityRepaints || 0) + 1;
  announceIdentityChange(was, who);
}
const TAB_ICONS = { chat: 'chat', feed: 'feed', ideas: 'bulb', goals: 'target',
  library: 'folder', approvals: 'shield', projects: 'layers' };

/* First in the signed-in shell's tab order, but only when both targets
   exist. Keep app deep links and browser history unchanged. */
function chatSkipLinks() {
  const nav = el('nav', 'chat-skip-links');
  nav.hidden = true;
  nav.setAttribute('aria-label', 'Skip links');
  for (const [id, label] of [
    ['chat-conversation', 'Skip to conversation'],
    ['chat-composer', 'Skip to composer'],
  ]) {
    const link = el('a', null, label);
    link.href = '#' + id;
    link.addEventListener('click', (event) => {
      event.preventDefault();
      const target = document.getElementById(id);
      if (!target) return;
      if (id === 'chat-conversation') {
        target.scrollIntoView({ block: 'start' });
        target.focus({ preventScroll: true });
      } else {
        target.focus();
      }
    });
    nav.appendChild(link);
  }
  return nav;
}

const drawerLayout = matchMedia('(max-width: 1023px)');
function closeChatDrawer() {
  const side = $('.sidebar');
  if (!side) return;
  const wasOpen = side.classList.contains('open');
  side.classList.remove('open');
  side.toggleAttribute('inert', drawerLayout.matches);
  $('.sidebar__scrim')?.remove();
  const burger = $('.hamburger');
  burger.setAttribute('aria-expanded', 'false');
  if (wasOpen && drawerLayout.matches) burger.focus({ preventScroll: true });
}
drawerLayout.addEventListener('change', closeChatDrawer);

async function renderShell(draft = null) {
  const app = $('#app');
  app.textContent = '';
  const shell = el('div', 'app-shell' + (state.paneOpen ? ' has-pane' : ''));
  const skipLinks = chatSkipLinks();
  /* sidebar */
  const side = el('aside', 'sidebar');
  side.setAttribute('aria-label', 'Chats');
  const sHead = el('div', 'sidebar__head');
  const brand = el('div', 'brand');
  brand.append(brandMark(30), el('span', 'brand__name', 'Troubadour'));
  sHead.appendChild(brand);
  side.appendChild(sHead);
  const newBtn = el('button', 'sidebar__new');
  newBtn.append(icon('plus', { size: 17 }), el('span', null, 'New chat'));
  newBtn.onclick = () => memGuard(async () => {
    /* gh #48: New chat is a side chat. gh #64: side threads are always
       visible now, so nothing has to be expanded for the new row to
       appear where it was created. */
    const c = await api('/api/chats',
      { body: { title: 'New chat', kind: 'side' } });
    await loadChats(); state.chatId = c.id; state.view = 'chat'; connectWs(); draw();
  });
  side.appendChild(newBtn);
  const list = el('nav', 'sidebar__list');
  list.setAttribute('aria-label', 'Chat list');
  side.appendChild(list);
  const foot = el('div', 'sidebar__foot');
  const agentBtn = el('button', 'sidebar__toggle');
  const agentLabel = el('span');
  const paintAgent = () => {
    agentLabel.textContent = 'agent chats: ' + (state.showAgent ? 'shown' : 'hidden');
    agentBtn.setAttribute('aria-pressed', String(!!state.showAgent));
  };
  agentBtn.append(icon('bot', { size: 17 }), agentLabel);
  paintAgent();
  agentBtn.title = 'Show or hide chats created by subagents (gh #35, '
    + 'gh #64: the kind is agent)';
  agentBtn.onclick = () => {
    state.showAgent = !state.showAgent;
    localStorage.setItem('tb-showside', state.showAgent ? '1' : '0');
    paintAgent();
    loadChats();
  };
  const setBtn = el('button');
  setBtn.append(icon('settings', { size: 17 }), el('span', null, 'Settings'));
  setBtn.onclick = () => nav('settings');
  const themeBtn = el('button', 'sidebar__icon theme-toggle');
  themeBtn.setAttribute('aria-label', 'Dark mode');
  themeBtn.onclick = () => setTheme(state.theme !== 'dark');
  const outBtn = el('button');
  outBtn.append(icon('logout', { size: 17 }), el('span', null, 'Sign out'));
  outBtn.onclick = async () => {
    await api('/api/logout', { method: 'POST' });
    await forgetLocal();          /* this device keeps none of the account */
    renderAuth();
  };
  const row = el('div', 'sidebar__row');
  row.append(setBtn, themeBtn);
  foot.append(agentBtn, row, outBtn);
  side.appendChild(foot);
  setTheme(state.theme === 'dark');
  /* main */
  const main = el('main', 'main');
  const header = el('header', 'header');
  const burger = el('button', 'hamburger');
  burger.appendChild(icon('menu', { size: 20 }));
  burger.setAttribute('aria-label', 'Open the chat list');
  side.id = 'chat-list';
  if (!('inert' in side)) side.classList.add('sidebar--legacy');
  side.toggleAttribute('inert', drawerLayout.matches);
  burger.setAttribute('aria-controls', side.id);
  burger.setAttribute('aria-expanded', 'false');
  const dismiss = el('button', 'sidebar__close');
  dismiss.setAttribute('aria-label', 'Close the chat list');
  dismiss.appendChild(icon('x', { size: 20 }));
  dismiss.onclick = closeChatDrawer;
  sHead.appendChild(dismiss);
  burger.onclick = () => {
    if (side.classList.contains('open')) return closeChatDrawer();
    side.removeAttribute('inert');
    side.classList.add('open');
    burger.setAttribute('aria-expanded', 'true');
    const scrim = el('div', 'sidebar__scrim');
    scrim.onclick = closeChatDrawer;
    side.after(scrim);
    newBtn.focus({ preventScroll: true });
  };
  side.onkeydown = (e) => {
    if (!side.classList.contains('open')) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      closeChatDrawer();
    } else if (e.key === 'Tab' && e.shiftKey && e.target === dismiss) {
      e.preventDefault();
      outBtn.focus();
    } else if (e.key === 'Tab' && !e.shiftKey && e.target === outBtn) {
      e.preventDefault();
      dismiss.focus();
    }
  };
  const tabs = el('nav', 'header__tabs');
  tabs.setAttribute('aria-label', 'Sections');
  TABS.forEach((t) => {
    const b = el('button', 'tab');
    b.append(icon(TAB_ICONS[t], { size: 16 }),
      el('span', 'tab__label', t[0].toUpperCase() + t.slice(1)));
    b.dataset.tab = t;
    b.title = t[0].toUpperCase() + t.slice(1);
    b.onclick = () => nav(t);
    tabs.appendChild(b);
  });
  /* gh #256: beside a docked pane the strip can be narrower than its
     seven tabs (768-850 px), and a hidden scrollbar gives a mouse no way
     to the rest. Edge chevrons appear only while tabs are cut off. Tab
     already scrolls a focused tab into view, so they stay out of the tab
     order and out of the accessibility tree. */
  const edge = (dir) => {
    const b = el('button', `tabs-more tabs-more--${dir}`);
    b.append(icon('chevron', { size: 16 }));
    b.tabIndex = -1;
    b.setAttribute('aria-hidden', 'true');
    b.title = dir === 'prev' ? 'Earlier sections' : 'More sections';
    b.onclick = () => tabs.scrollBy({
      left: (dir === 'prev' ? -1 : 1) * tabs.clientWidth * 0.8, behavior: 'smooth' });
    return b;
  };
  tabs.prepend(edge('prev'));
  tabs.append(edge('next'));
  const syncMore = () => {
    const max = tabs.scrollWidth - tabs.clientWidth;
    tabs.classList.toggle('has-prev', tabs.scrollLeft > 1);
    tabs.classList.toggle('has-next', tabs.scrollLeft < max - 1);
  };
  tabs.addEventListener('scroll', syncMore, { passive: true });
  new ResizeObserver(syncMore).observe(tabs);
  const av = el('button', 'avatar');
  /* gh #48/#28: the header slot is the agent's, not the user's
     (the under-avatar identity); tapping it opens the agent's day. */
  const who = (state.user?.agent_name || '').trim() || 'Assistant';
  const circle = el('span', 'avatar__circle');
  renderAvatarCircle(circle, who, state.user?.agent_avatar);
  const nm = el('span', 'avatar__name', who);
  const st = el('span', 'avatar__status', 'ready');
  st.title = 'ready';
  st.setAttribute('aria-label', 'ready');
  st.setAttribute('aria-live', 'polite');
  const txt = el('span', 'avatar__text');
  txt.append(nm, st);
  av.append(circle, txt);
  av.title = `${who} — today`;
  av.setAttribute('aria-label', `${who}: what I did today`);
  av.onclick = showActivity;
  const paneBtn = el('button', 'header__toggle');
  paneBtn.append(icon('monitor', { size: 17 }), el('span', 'btn__text', 'Sandbox'));
  paneBtn.setAttribute('aria-label', 'Sandbox desktop');
  paneBtn.title = 'Watch or take over the agent\'s desktop';
  paneBtn.setAttribute('aria-pressed', String(!!state.paneOpen));
  paneBtn.onclick = () => memGuard(() => {
    const focusInPane = pane.contains(document.activeElement);
    state.paneOpen = !state.paneOpen;
    localStorage.setItem('tb-pane', state.paneOpen ? '1' : '0');
    paneBtn.setAttribute('aria-pressed', String(state.paneOpen));
    pane.classList.toggle('open', state.paneOpen);
    pane.toggleAttribute('inert', !state.paneOpen);
    shell.classList.toggle('has-pane', state.paneOpen);
    draw();
    if (state.paneOpen) refreshSandbox();
    else if (focusInPane) paneBtn.focus();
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
  /* phones: the tab strip moves to a bottom bar, so the header names
     where you are instead */
  const hTitle = el('span', 'header__title', 'Chat');
  const updIndicators = typeof createNavbarUpdateIndicators === 'function'
    ? createNavbarUpdateIndicators() : el('div', 'header__updates');
  header.append(burger, hTitle, tabs, tkChip, updIndicators, av, paneBtn);
  main.appendChild(header);
  const banners = el('div', 'shell-banners');
  main.appendChild(banners);
  const content = el('div', 'content');
  content.id = 'main-content';
  content.tabIndex = -1;
  content.setAttribute('role', 'region');
  content.setAttribute('aria-label', 'Main content');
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
    if (state.view === 'chat' && state.chatId && !filling) {
      if (atBottom(content)) {
        delete state.chatScroll[state.chatId];
        try { sessionStorage.removeItem('tb-cs-' + state.chatId); } catch (e) { /* ignore */ }
      } else {
        state.chatScroll[state.chatId] = content.scrollTop;
        try {
          sessionStorage.setItem('tb-cs-' + state.chatId,
                                 String(content.scrollTop));
        } catch (e) { /* storage full/private: in-memory copy stands */ }
      }
    } else if (state.view !== 'chat') {
      /* gh #22: tabs are companion context — remember where you were. */
      state.tabScroll[state.view] = content.scrollTop;
    }
    pillSync();
  });
  main.appendChild(content);
  /* WCAG 2.2 SC 2.4.1: the first Tab stop bypasses the repeated sidebar,
     header tabs and chat chrome and lands on the view content instead. */
  const skip = el('a', 'skip-link', 'Skip to content');
  skip.href = '#main-content';
  skip.onclick = (e) => {
    e.preventDefault();
    const target = $('#main-content');
    if (!target) return;
    target.scrollTop = 0;
    target.focus({ preventScroll: true });
  };
  shell.append(skip, skipLinks, side, main);
  /* pane */
  const pane = el('aside', 'pane');
  if (state.paneOpen) pane.classList.add('open');
  pane.toggleAttribute('inert', !state.paneOpen);
  const pHead = el('div', 'pane__head');
  pHead.appendChild(el('h2', null, 'Sandbox desktop'));
  const pClose = el('button', 'pane__close');
  pClose.appendChild(icon('x', { size: 18 }));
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
  const pSessions = el('div', 'pane__sessions');
  const sessSel = el('select', 'pane__session-select');
  sessSel.setAttribute('aria-label', 'Desktop session');
  const primOpt = el('option', null, 'Primary desktop (:1)');
  primOpt.value = 'primary';
  sessSel.appendChild(primOpt);
  sessSel.onchange = () => {
    state.desktopSession = sessSel.value || 'primary';
    if (typeof loadDesktopSessionFrame === 'function') loadDesktopSessionFrame(true);
    refreshSandbox();
  };
  const sessMeta = el('div', 'pane__session-meta', 'Primary (:1) · 0 project desktops');
  pSessions.append(sessSel, sessMeta);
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
    const sid = state.desktopSession || 'primary';
    if (sid !== 'primary') {
      const cur = (state.desktopSessions || []).find((x) => x.session_id === sid);
      const act = cur && cur.user_takeover ? 'release' : 'takeover';
      try {
        await api(`/api/desktop/sessions/${encodeURIComponent(sid)}/${act}`, { method: 'POST' });
        toast(act === 'takeover' ? `taking control of ${sid}` : `released ${sid}`);
      } catch (e) {
        toast(String(e.message || e), { error: true });
      }
      refreshSandbox();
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
  pBody.append(frame, hint, pStatus, pSessions, pCtl);
  pane.append(pHead, pBody);
  shell.append(pane);
  app.appendChild(shell);
  if (typeof mountShellBanner === 'function' && connEl) {
    mountShellBanner(connEl, 'conn--floating');
  }
  draw._list = list; draw._inner = inner; draw._chatSkipLinks = skipLinks;
  if (state.view === 'chat' && inAndroidApp()) {
    const loading = drawSkeleton();
    loading.setAttribute('role', 'status');
    loading.setAttribute('aria-label', 'Loading chats');
    inner.appendChild(loading);
  }
  /* gh #4: first-run gate — is a model endpoint configured at all? */
  try {
    const set = await api('/api/settings');
    state.llmSet = !!(set.base_url && set.model) || !!set.using_shared_endpoint;
    /* gh #38: thinking rows honor the server-side preference. */
    state.showReason = set.show_reasoning || 'collapsed';
    /* gh #76: the picture-send window, so a preview whose pixels are no
       longer sent can be marked. Absent means no marking, never a
       client-side guess at the server's default. */
    state.imageTurns = Number.isFinite(set.image_turns)
      ? set.image_turns : null;
  } catch (e) { state.llmSet = false; }
  await loadChats();
  if (draft && state.view === 'chat' && !state.chatId && !state.pendingChatId) {
    state.pendingChatId = draft.chatId;
  }
  if (state.pendingChatId) {
    const wanted = state.chats.find((c) => c.id === state.pendingChatId);
    state.pendingChatId = null;
    if (wanted) {
      if (wanted.kind === 'agent') state.agentOpen = true;
      state.chatId = wanted.id;
      await loadChats();
    }
  }
  if (!state.chatId) {
    const first = state.chats.find((c) => state.showAgent || c.kind !== 'agent');
    if (first) state.chatId = first.id;
  }
  if (state.view === 'chat' && state.chatId && !document.hidden) {
    markChatRead(state.chatId);
  }
  maybeGreet(); /* gh #48: chatId exists only from here */
  connectWs();
  draw();
  if (draft && draft.who === state.user?.email && state.chatId === draft.chatId) {
    const box = inner.querySelector('.composer__ta');
    if (box && !box.value) {
      box.value = draft.text;
      box.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
  refreshSandbox();
}

/* #146: focus and socket events can precede the actual paint. Acknowledge
   the visible prefix, never the tip of a chat the server may have extended. */
const chatReadThrough = new WeakMap();
let readFrame = 0;
function markChatRead(chatId) {
  if (!chatId || chatId !== state.chatId || readFrame) return;
  readFrame = requestAnimationFrame(() => {
    readFrame = 0;
    acknowledgeVisibleChat();
  });
}
document.addEventListener('scroll', (e) => {
  if (e.target.classList?.contains('content')) markChatRead(state.chatId);
}, true);

function acknowledgeVisibleChat() {
  const chatId = state.chatId;
  if (filling || !state.user || !chatId || state.view !== 'chat' || document.hidden || !document.hasFocus()) return;
  const inner = document.querySelector('.chat__inner');
  if (!inner || Number(inner.dataset.chatId) !== chatId) return;
  const sc = inner.closest('.content');
  if (!sc) return;
  const bounds = sc.getBoundingClientRect();
  const bottom = Math.min(bounds.bottom, sc.querySelector('.composer')?.getBoundingClientRect().top ?? bounds.bottom);
  const rows = inner.querySelectorAll('[data-event-seq]');
  let through = 0;
  for (let i = rows.length - 1; i >= 0; i--) {
    const rect = rows[i].getBoundingClientRect();
    if (rect.height && rect.bottom > bounds.top && rect.top < bottom) {
      through = Number(rows[i].dataset.eventSeq);
      break;
    }
  }
  if (!Number.isSafeInteger(through) || through <= (chatReadThrough.get(inner) || 0)) return;
  chatReadThrough.set(inner, through);
  api(`/api/chats/${chatId}/read?through=${through}`, { method: 'POST' }).catch(() => {
    if (chatReadThrough.get(inner) === through) chatReadThrough.delete(inner);
  });
  // A newer status or frame does not count as unread. Preserve the badge
  // for actual agent output below the viewport or awaiting render.
  if (state.events.some(ev => ev.chat_id === chatId && ev.seq > through && countsAsUnread(ev))) return;
  const target = state.chats.find((x) => x.id === chatId);
  if (target) target.unread = false;
  const row = document.querySelector(`.thread[data-chat-id="${chatId}"]`);
  if (row) {
    row.classList.remove('thread--unread');
    row.querySelector('.thread__unread')?.remove();
  }
  syncUnreadChrome();
}

function syncUnreadChrome() {
  const activeFocused = state.view === 'chat' && !document.hidden ? state.chatId : null;
  const anyUnread = state.chats.some((c) =>
    c.unread && c.id !== activeFocused && (state.showAgent || state.agentOpen || c.kind !== 'agent'));
  const burger = $('.hamburger');
  if (burger) burger.classList.toggle('has-unread', anyUnread);
  const chatTab = document.querySelector('.tab[data-tab="chat"]');
  if (chatTab) chatTab.classList.toggle('has-unread', anyUnread && state.view !== 'chat');
}

// A refresh during the five-second Undo window still includes the row
// on the server. Keep it out of the list until Undo or a failed delete.
const pendingChatDeletes = new Set();
const pendingChatUndos = [];
window.addEventListener('keydown', (e) => {
  if (e.altKey || e.shiftKey || !(e.ctrlKey || e.metaKey)) return;
  if (e.key !== 'z' && e.key !== 'Z') return;
  const t = e.target;
  if (t && t.closest && t.closest('textarea, input, select, [contenteditable]')) return;
  if (hasOpenModal()) return;
  while (pendingChatUndos.length) {
    const btn = pendingChatUndos.pop();
    if (btn && btn.isConnected) { e.preventDefault(); btn.click(); return; }
  }
});

function threadRow(c, anchored) {
  const activeFocused = state.view === 'chat' && c.id === state.chatId && !document.hidden;
  const unread = !!c.unread && !activeFocused;
  const row = el('div', 'thread'
    + (c.id === state.chatId ? ' is-active' : '')
    + (unread ? ' thread--unread' : ''));
  row.dataset.chatId = String(c.id);
  /* gh #29: sibling buttons, no nesting - Tab reaches open / rename /
     delete and each carries its own accessible name. */
  /* gh #63: the row names a place, not a persona. gh #30 pulled the
     invented name out of the header; this was the same noun's second
     home, so the anchor reads for what it is. */
  const title = el('button', 'thread__title',
    anchored ? 'Main Chat' : (c.title || 'Chat'));
  if (c.id === state.chatId) title.setAttribute('aria-current', 'true');
  title.title = unread ? 'Open chat (unread agent response)' : 'Open chat';
  title.onclick = () => memGuard(() => {
    const hadUnread = !!c.unread;
    if (hadUnread) {
      state.chatForceBottom[c.id] = true;
      delete state.chatScroll[c.id];
      try { sessionStorage.removeItem('tb-cs-' + c.id); } catch (e) { /* ignore */ }
    }
    if (state.view === 'chat' && state.chatId === c.id) {
      /* Already on this chat: close mobile drawer, jump to bottom without
         tearing down or re-fetching the whole transcript. */
      closeChatDrawer();
      markChatRead(c.id);
      const scroller = $('.content');
      if (scroller) {
        scroller.scrollTop = scroller.scrollHeight;
        delete state.chatScroll[c.id];
        try { sessionStorage.removeItem('tb-cs-' + c.id); } catch (e) { /* ignore */ }
        pillSync();
      }
      return;
    }
    state.chatId = c.id; state.view = 'chat'; markChatRead(c.id); connectWs(); draw();
  });
  row.appendChild(title);
  if (!anchored && c.title_pending) {
    /* #309: a side chat still waiting on its contextual title says so,
       instead of showing a bare first-message title with no indication.
       Sibling of the title button, so the button's text stays exact. */
    const pending = el('span', 'thread__pending', 'Title pending');
    pending.title = 'Auto-title pending';
    /* The badge sits where the row's centre click lands in a narrow
       sidebar, so it must open the chat too, not swallow the click. */
    pending.onclick = () => title.click();
    row.appendChild(pending);
  }
  if (unread) {
    const dot = el('span', 'thread__unread');
    dot.title = 'Unread agent response';
    dot.setAttribute('aria-label', 'Unread');
    row.appendChild(dot);
  }
  if (anchored) return row; /* gh #48: the anchor is fixed */
  /* gh #9: chat delete is reversible — 5 s undo toast, DELETE after */
  const del = el('button', 'thread__del');
  del.appendChild(icon('trash', { size: 15 }));
  del.title = del.ariaLabel = 'Delete chat';
  del.onclick = () => {
    memGuard(async () => {
      const id = c.id;
      const shell = row.closest('.app-shell');
      if (!shell || pendingChatDeletes.has(id)) return;
      const list = draw._list;
      const hadFocus = row.contains(document.activeElement);
      const rows = list ? [...list.querySelectorAll('.thread[data-chat-id]')] : [];
      const idx = rows.indexOf(row);
      const neighbor = rows[idx + 1] || rows[idx - 1] || null;
      const neighborId = neighbor ? neighbor.dataset.chatId : null;
      let restoreFocus = hadFocus;
      pendingChatDeletes.add(id);
      state.chats = state.chats.filter((x) => x.id !== id);
      if (state.chatId === id) {
        const nxt = state.chats.find(
          (x) => state.showAgent || state.agentOpen || x.kind !== 'agent');
        state.chatId = nxt ? nxt.id : null;
        connectWs();
        if (state.view === 'chat') draw();
      }
      const refresh = async (forceFocusId) => {
        if (!shell.isConnected) return;
        try { await loadChats(); } catch (e) { toast(e.message, { error: true }); return; }
        let focusId = forceFocusId;
        if (focusId === undefined) {
          if (!restoreFocus) return;
          restoreFocus = false;
          focusId = neighborId || '';
        }
        if (document.activeElement !== document.body) return;
        focusFirstVisible(...nearTargets(focusId), '.hamburger');
      };
      /* Where keyboard focus goes when the delete row or its toast vanishes:
         the given row's title, else New chat. */
      const nearTargets = (focusId) => [
        () => (focusId && list
          ? list.querySelector(`.thread[data-chat-id="${focusId}"] .thread__title`) : null),
        () => list && list.querySelector('.sidebar__new'),
      ];
      refresh();
      const undoMs = 5000;
      let deleteRemaining = undoMs;
      let deleteStarted = 0;
      let deleteTimer = null;
      const stopDeleteTimer = () => {
        if (deleteTimer === null) return;
        clearTimeout(deleteTimer);
        deleteTimer = null;
        deleteRemaining = Math.max(0, deleteRemaining - (Date.now() - deleteStarted));
      };
      const startDeleteTimer = () => {
        if (!pendingChatDeletes.has(id) || deleteTimer !== null || !shell.isConnected) return;
        deleteStarted = Date.now();
        deleteTimer = setTimeout(async () => {
          deleteTimer = null;
          try {
            if (shell.isConnected) await api(`/api/chats/${id}`, { method: 'DELETE' });
          } catch (e) {
            if (shell.isConnected) toast(`Could not delete chat. ${e.message}`, { error: true });
          } finally {
            pendingChatDeletes.delete(id);
            refresh();
          }
        }, deleteRemaining);
      };
      startDeleteTimer();
      toast('Chat deleted', {
        ms: undoMs,
        pauseOnHover: true,
        onPause: stopDeleteTimer,
        onResume: startDeleteTimer,
        focusAfter: nearTargets(neighborId),
        action: { label: 'Undo', fn: () => {
          const fromToast = !!(document.activeElement
            && document.activeElement.closest && document.activeElement.closest('#toasts'));
          stopDeleteTimer();
          pendingChatDeletes.delete(id);
          refresh(fromToast ? String(id) : undefined);
        } },
      });
      const undos = document.querySelectorAll('#toasts .toast__action');
      const undoBtn = undos[undos.length - 1];
      if (undoBtn) pendingChatUndos.push(undoBtn);
    });
  };
  const ren = el('button', 'thread__del');
  ren.appendChild(icon('pencil', { size: 15 }));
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

function updateChatTitleInSidebar(chatId, newTitle) {
  const id = Number(chatId);
  const title = String(newTitle || '').trim();
  if (!id || !title) return;
  const c = state.chats.find((x) => x.id === id);
  if (c && c.kind !== 'assistant') {
    c.title = title;
    c.title_pending = false;
  }
  const list = draw._list;
  if (!list) return;
  const row = list.querySelector(`.thread[data-chat-id="${id}"]`);
  if (!row) return;
  const btn = row.querySelector('.thread__title');
  if (btn && (!c || c.kind !== 'assistant')) btn.textContent = title;
  row.querySelector('.thread__pending')?.remove();
}

async function loadChats() {
  const before = new Map(busyFrames);
  state.chats = (await api('/api/chats')).filter(c => !pendingChatDeletes.has(c.id));
  // A newer live frame wins over the older snapshot for that chat only.
  for (const c of state.chats) {
    if (before.get(c.id) !== busyFrames.get(c.id)) c.busy = !!state.busy[c.id];
  }
  state.busy = Object.fromEntries(state.chats.map((c) => [c.id, !!c.busy]));
  state.refreshSend?.();
  if (typeof syncWorkingIndicator === 'function') syncWorkingIndicator();
  const list = draw._list;
  if (!list) return;
  const active = document.activeElement;
  const activeRow = active && list.contains(active)
    ? active.closest('.thread[data-chat-id]') : null;
  const keepCls = active && typeof active.className === 'string'
    ? active.className.split(' ')[0] : '';
  const keepFocus = activeRow && keepCls
    ? { id: activeRow.dataset.chatId, cls: keepCls } : null;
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
      head.type = 'button';
      head.setAttribute('aria-expanded', String(open));
      head.textContent = `${label} (${rows.length})`;
      head.title = "Show or hide the agent's own transcripts";
      head.onclick = () => {
        const next = !open;
        const hadFocus = document.activeElement === head;
        state.agentOpen = next;
        try { localStorage.setItem('tb-agent-open', next ? '1' : '0'); } catch (e) { /* ignore */ }
        if (!next && state.showAgent) {
          state.showAgent = false;
          try { localStorage.setItem('tb-showside', '0'); } catch (e) { /* ignore */ }
          const agBtn = $('.sidebar__toggle');
          if (agBtn) {
            agBtn.setAttribute('aria-pressed', 'false');
            const sp = agBtn.querySelector('span');
            if (sp) sp.textContent = 'agent chats: hidden';
          }
        }
        loadChats().then(() => {
          /* The rebuild removes the focused button; keep keyboard focus on
             the new toggle (and inside the mobile drawer, so Escape works). */
          if (!hadFocus || document.activeElement !== document.body) return;
          const again = list.querySelector('.thread-group:not(.is-static)');
          if (again) again.focus({ preventScroll: true });
        });
      };
      list.appendChild(head);
      if (!open) continue;
    } else if (label) {
      list.appendChild(el('div', 'thread-group is-static', label));
    }
    rows.forEach((c) => list.appendChild(threadRow(c, kind === 'assistant')));
  }
  if (keepFocus) {
    const row = list.querySelector(`.thread[data-chat-id="${keepFocus.id}"]`);
    const control = row && row.querySelector(`.${keepFocus.cls}`);
    if (control) control.focus({ preventScroll: true });
  }
  syncUnreadChrome();
}

function draw() {
  if (draw._releaseChatComposer) draw._releaseChatComposer();
  if (draw._releaseSettingsAnchor) draw._releaseSettingsAnchor();
  closeChatDrawer();
  paintTitle();
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  const inner = draw._inner;
  if (!inner) return;
  /* gh #21: the chat view pins its composer to the scrollport bottom;
     every other view keeps the padded scrolling surface. */
  const cont = $('.content');
  const hasComposer = state.view === 'chat' && !!state.chatId;
  document.body.classList.toggle('has-composer', hasComposer);
  draw._chatSkipLinks.hidden = !hasComposer;
  if (cont) {
    cont.classList.toggle('content--chat', hasComposer);
  }
  if (typeof syncToastClearance === 'function') requestAnimationFrame(syncToastClearance);
  /* gh #22: capture the target position BEFORE the rebuild; the
     shrink-to-zero scroll this clear causes fires the listener under
     the NEW view, which would clobber the saved value. */
  const keepScroll = state.view !== 'chat' ? state.tabScroll[state.view] : null;
  const settingsSection = state.view === 'settings' ? state.pendingSettingsSection : null;
  /* gh #41: same BEFORE-teardown capture for the chat view - the
     shrink-to-zero scroll of the clear fires the listener under the
     NEW view; only capture while the scroller actually scrolls so an
     already-collapsed frame can never write 0 over the truth. */
  /* Nor while a fill is running (gh #247 paints before the fetch): a
     half-painted transcript sits at 0, which is not where the reader is. */
  /* ...and only when the page holds that chat. state.view already names
     the NEW view when draw() runs, so on a Feed -> Chat switch the
     scroller still holds the Feed: a Feed taller than the viewport used
     to write its own scrollTop (0) over the chat's saved position, and
     a chat -> chat switch wrote the old chat's offset into the new
     chat's slot. draw.shown is what the scroller actually holds. */
  const shown = draw.shown;
  if (cont && shown && shown.view === 'chat' && shown.chatId && !filling
      && cont.scrollHeight > cont.clientHeight) {
    if (atBottom(cont)) {
      delete state.chatScroll[shown.chatId];
      try { sessionStorage.removeItem('tb-cs-' + shown.chatId); } catch (e) { /* ignore */ }
    } else {
      state.chatScroll[shown.chatId] = cont.scrollTop;
      try {
        sessionStorage.setItem('tb-cs-' + shown.chatId, String(cont.scrollTop));
      } catch (e) { /* storage full/private: in-memory copy stands */ }
    }
  }
  draw.shown = { view: state.view, chatId: state.chatId };
  /* gh #47: render generation. Every async view fetches before it
     appends; if a newer draw() starts while an older view's fetch is
     in flight, the older call must NOT append beside the new one --
     double-append mounts every id in the view twice. Async views
     check draw.gen after their first await. */
  draw.gen = (draw.gen || 0) + 1;
  const generation = draw.gen;
  /* a reload returns to the section you were in, not always to Chat */
  try { localStorage.setItem('tb-view', state.view); } catch (e) { /* private mode */ }
  inner.textContent = '';
  const sk = drawSkeleton();
  inner.appendChild(sk);
  /* #641: a tab with no saved position starts at the top. Every view shares
     this scroller, and the offset of the view just cleared stays on it
     until a layout finds the content shorter - which never happens when
     the new view's data arrives before the next frame. Done here, before
     the view draws, so a view that scrolls to a target of its own (the
     Projects focus row) is not undone. */
  if (cont && state.view !== 'chat' && keepScroll == null) cont.scrollTop = 0;
  document.querySelectorAll('.tab').forEach((b) => {
    const on = b.dataset.tab === state.view;
    b.classList.toggle('is-active', on);
    if (on) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  const ht = $('.header__title');
  if (ht) ht.textContent = state.view[0].toUpperCase() + state.view.slice(1);
  if (state.view === 'chat' && state.chatId && !document.hidden) {
    markChatRead(state.chatId);
  } else {
    syncUnreadChrome();
  }
  const done = ({
    chat: drawChat, feed: drawFeed, ideas: drawIdeas, goals: drawGoals,
    library: drawLibrary, approvals: drawApprovals, settings: drawSettings,
    projects: drawProjects,
  }[state.view] || drawChat)(inner);
  /* A tab whose data cannot be loaded says so, with a way to try again:
     the rejection used to vanish, leaving a blank page after the
     skeleton and no clue why. */
  const failed = Promise.resolve(done).catch((err) => {
    if (generation !== draw.gen) return;
    const msg = String((err && err.message) || err);
    toast(msg, { error: true });
    const retry = el('button', 'btn btn--primary', 'Try again');
    retry.onclick = () => draw();
    inner.textContent = '';
    inner.appendChild(emptyState('alert', "Couldn't load this page", msg, retry));
  });
  failed.finally(() => {
    sk.remove();
    if (generation !== draw.gen || state.view === 'chat') return;
    // Explicit Settings links beat the remembered offset, even when the
    // network delays rendering. Resolve the target after the skeleton leaves.
    const target = settingsSection && document.getElementById(`settings-${settingsSection}`);
    if (target) {
      draw._releaseSettingsAnchor = revealSettingsSection(target);
    } else if (cont && keepScroll != null) {
      cont.scrollTop = keepScroll;
    }
  });
}
