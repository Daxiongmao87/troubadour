/* Sidebar chat list rendering (#732), split out of shell.js so the
   shell stays under the 1000-line file-size ceiling. Classic script:
   shares one global scope with shell.js, which loads first and owns
   chatSearchQuery / chatSearchRequest. loadChats() calls
   renderChatList(); the search box calls it on every keystroke. */
'use strict';

async function renderChatList() {
  const list = draw._list;
  if (!list) return;
  if (chatSearchQuery.trim()) return renderSearchResults(list);
  renderGroupedList(list);
}

async function renderSearchResults(list) {
  const query = chatSearchQuery.trim();
  const request = ++chatSearchRequest;
  list.textContent = '';
  let results;
  try {
    results = await api('/api/chats/search?q=' + encodeURIComponent(query));
  } catch (e) {
    if (request !== chatSearchRequest || chatSearchQuery.trim() !== query) return;
    list.appendChild(el('p', 'sidebar__no-results', 'Search failed. ' + e.message));
    return;
  }
  /* A newer keystroke (or a cleared box) supersedes this response. */
  if (request !== chatSearchRequest || chatSearchQuery.trim() !== query
      || !list.isConnected) return;
  list.textContent = '';
  if (!results.length) {
    list.appendChild(el('p', 'sidebar__no-results',
      `No chats match “${query}”.`));
    return;
  }
  for (const r of results) {
    const row = el('button', 'search-result');
    row.type = 'button';
    row.dataset.chatId = String(r.chat_id);
    if (r.seq != null) row.dataset.eventSeq = String(r.seq);
    const head = el('span', 'search-result__head');
    head.appendChild(el('span', 'search-result__title',
      r.kind === 'assistant' ? 'Main Chat' : (r.title || 'Chat')));
    if (r.match === 'content') {
      head.appendChild(el('span', 'search-result__time',
        new Date((r.created_at || 0) * 1000).toLocaleString()));
    }
    row.appendChild(head);
    if (r.snippet) row.appendChild(el('span', 'search-result__snippet', r.snippet));
    row.onclick = () => {
      state.chatId = r.chat_id; state.view = 'chat';
      if (r.seq != null) state.evidenceSeq = r.seq;
      else state.evidenceSeq = null;
      /* Back to the grouped list so the opened chat shows as active;
         the query is spent once its result has been chosen. */
      chatSearchQuery = '';
      const input = $('.sidebar__search');
      if (input) input.value = '';
      markChatRead(r.chat_id); connectWs(); draw(); loadChats();
    };
    list.appendChild(row);
  }
}

function renderGroupedList(list) {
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
