/* Troubadour SPA - The app shell: sidebar, header, sandbox pane frame, chat list, and the view router (draw).
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* ---------------- shell ---------------- */

const TABS = ['chat', 'feed', 'ideas', 'goals', 'library', 'approvals', 'projects'];
const TAB_ICONS = { chat: 'chat', feed: 'feed', ideas: 'bulb', goals: 'target',
  library: 'folder', approvals: 'shield', projects: 'layers' };

async function renderShell() {
  const app = $('#app');
  app.textContent = '';
  const shell = el('div', 'app-shell' + (state.paneOpen ? ' has-pane' : ''));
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
  const av = el('button', 'avatar');
  /* gh #48: the header slot is the agent's, not the user's
     (the under-avatar identity); tapping it opens the agent's day. */
  const who = state.user?.agent_name || 'Assistant';
  const circle = el('span', 'avatar__circle', who[0].toUpperCase());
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
    state.paneOpen = !state.paneOpen;
    localStorage.setItem('tb-pane', state.paneOpen ? '1' : '0');
    paneBtn.setAttribute('aria-pressed', String(state.paneOpen));
    pane.classList.toggle('open', state.paneOpen);
    shell.classList.toggle('has-pane', state.paneOpen);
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
  /* phones: the tab strip moves to a bottom bar, so the header names
     where you are instead */
  const hTitle = el('span', 'header__title', 'Chat');
  header.append(burger, hTitle, tabs, tkChip, av, paneBtn);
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
  const del = el('button', 'thread__del');
  del.appendChild(icon('trash', { size: 15 }));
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
  /* ...and only when the page holds that chat. state.view already names
     the NEW view when draw() runs, so on a Feed -> Chat switch the
     scroller still holds the Feed: a Feed taller than the viewport used
     to write its own scrollTop (0) over the chat's saved position, and
     a chat -> chat switch wrote the old chat's offset into the new
     chat's slot. draw.shown is what the scroller actually holds. */
  const shown = draw.shown;
  if (cont && shown && shown.view === 'chat' && shown.chatId
      && cont.scrollHeight > cont.clientHeight) {
    state.chatScroll[shown.chatId] = cont.scrollTop;
    try {
      sessionStorage.setItem('tb-cs-' + shown.chatId, String(cont.scrollTop));
    } catch (e) { /* storage full/private: in-memory copy stands */ }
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
  document.querySelectorAll('.tab').forEach((b) => {
    const on = b.dataset.tab === state.view;
    b.classList.toggle('is-active', on);
    if (on) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  const ht = $('.header__title');
  if (ht) ht.textContent = state.view[0].toUpperCase() + state.view.slice(1);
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
    if (state.view !== 'chat') {
      const sc = $('.content');
      if (sc && keepScroll != null) sc.scrollTop = keepScroll;
    }
  });
}
