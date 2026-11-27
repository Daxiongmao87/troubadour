/* Troubadour SPA - Goals, Projects, Library, Approvals and the interest ledger.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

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
  menuDismiss(m, anchor);
}

/* Shared menu dismissal, factored out of goalMenu for the Feed menu in
   gh #61 and unchanged in behaviour (gh #25): the old { once: true }
   listener fired on the bubbled first Delete click and destroyed the
   menu before the inline confirm could run. Dismiss only on clicks
   outside the menu; Escape always closes. Registered synchronously: the
   opening click is stopped at the "⋯" button, and a deferred register
   raced real keypresses (live probe — Escape landed before the next
   macrotask and hit no listener). */
function menuDismiss(m, anchor) {
  const dismiss = () => {
    m.remove();
    document.removeEventListener('click', off);
    document.removeEventListener('keydown', esc);
  };
  const off = (e) => {
    if (!m.contains(e.target)) dismiss();
  };
  const esc = (e) => {
    if (e.key === 'Escape') {
      dismiss();
      /* the control that opened it gets focus back, or a keyboard user
         lands at the top of the page */
      if (anchor && anchor.isConnected) anchor.focus();
    }
  };
  document.addEventListener('click', off);
  document.addEventListener('keydown', esc);
  /* opened from the keyboard: the first item is where Tab/Enter should go */
  const first = m.querySelector('button');
  if (first) first.focus();
}

async function drawGoals(root) {
  const goals = await api('/api/goals');
  const sec = el('section', 'section');
  const add = el('button', 'btn btn--primary');
  add.append(icon('plus', { size: 16 }), el('span', null, 'Add'));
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
  sec.appendChild(pageHead('Goals',
    'What you are working toward, and what your agent is keeping an eye on.', add));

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
        cb.setAttribute('aria-label', `Done: ${x.title}`.slice(0, 120));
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
  mountModal(ov, card, title, close);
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
  mountModal(ov, card, data.title || project.title, close);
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
  sec.appendChild(pageHead('Projects',
    'Long-running work your agent supervises on its own.'));
  if (!rows.length) {
    sec.appendChild(emptyState('layers', 'No projects yet',
      'Ask your agent to take on something big and it will run as a project you can follow here.'));
  }
  /* an unknown status still gets a group rather than vanishing */
  const extra = [...new Set(rows.map((r) => r.status))]
    .filter((s) => !PROJECT_ORDER.includes(s));
  [...PROJECT_ORDER, ...extra].forEach((status) => {
    const group = rows.filter((r) => r.status === status);
    if (!group.length) return;
    const gt = el('div', 'group-title', status[0].toUpperCase() + status.slice(1));
    gt.appendChild(el('span', 'group-title__count', String(group.length)));
    sec.appendChild(gt);
    group.forEach((p) => sec.appendChild(projectRow(p)));
  });
  root.appendChild(sec);
}

async function drawLibrary(root) {
  const arts = await api('/api/artifacts');
  const sec = el('section', 'section');
  sec.appendChild(pageHead('Library',
    'Files your agent has kept for you.'));
  const grid = el('div', 'lib-grid');
  if (!(arts || []).length) {
    sec.appendChild(emptyState('folder', 'Nothing created yet',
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
  sec.appendChild(pageHead('Approvals',
    'Your agent asks here before it changes anything.'));
  let approvals = [];
  try { approvals = await api('/api/approvals'); } catch (e) { approvals = []; }
  /* pending first (these are waiting on you), then history, each newest
     first; the list used to be oldest-first, burying a pending request
     under every decision ever made */
  const order = (approvals || []).slice().sort((x, y) =>
    (y.status === 'pending') - (x.status === 'pending') || y.id - x.id);
  order.forEach((a) => {
    const item = el('div', 'list-item');
    const mainEl = el('div', 'list-item__main');
    mainEl.append(el('div', 'list-item__tool', a.tool),
      el('div', 'list-item__sub', a.purpose || ''));
    const chipCls = (pend, dec) => `chip chip--${pend ? 'pending'
      : dec === 'deny' ? 'deny' : dec === 'always' ? 'always'
        : dec === 'expired' ? 'expired' : 'allow'}`;
    const pend = a.status === 'pending';
    const chip = el('span', chipCls(pend, a.decision),
      pend ? 'pending' : (DECISION_LABEL[a.decision] || a.decision));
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
          chip.textContent = DECISION_LABEL[decision] || decision;
          refreshApprovalBadge();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
      deny.onclick = () => decide('deny');
      acts.append(deny);
      if (a.unattended) {
        /* a project runs unattended: only a standing permission can be
           honoured, so that is the one way to say yes */
        const standing = el('button', 'btn btn--sm btn--primary', 'Allow always');
        standing.onclick = () => decide('always');
        acts.appendChild(standing);
        mainEl.appendChild(el('div', 'list-item__meta',
          'From a project, which runs unattended: allowing means always.'));
      } else {
        const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
        allow.onclick = () => decide('allow_once');
        acts.appendChild(allow);
        if (a.class !== 'sensitive-write') {
          const always = el('button', 'btn btn--sm btn--ghost', 'Allow always');
          always.onclick = () => decide('always');
          acts.appendChild(always);
        }
      }
      item.appendChild(acts);
    }
    sec.appendChild(item);
  });
  if (!(approvals || []).length) {
    sec.appendChild(emptyState('shield', 'Nothing to approve',
      'Your agent asks here before it acts. Decisions you make stay listed.'));
  }
  root.appendChild(sec);
}

// Show inferred interests with links to the conversations that support them.
/* How an interest reads in the list: the kind in words, and what makes a
   dormant one dormant. */
const INTEREST_KIND = { interest: 'Interest', open_question: 'Open question',
  watch: 'Watching' };
const INTEREST_SHOWN = 6;

/* The Interests group of Settings. One row per topic: the topic as the
   row's text, a meta line (kind, state, when it last came up), the
   evidence folded away under "From N messages" as quoted lines you can
   click through to, and Remove. A long list shows the newest few first. */
async function drawInterests(group) {
  const list = el('div', 'interest-list');
  group.appendChild(list);
  const empty = () => el('p', 'field__hint',
    'No interests yet. They appear after your agent has read a few of your chats overnight.');
  try {
    const rows = await api('/api/interests');
    if (!rows.length) list.appendChild(empty());
    rows.forEach((row, index) => {
      const item = el('article', 'interest-row');
      if (index >= INTEREST_SHOWN) item.hidden = true;
      const main = el('div', 'interest-row__main');
      main.appendChild(el('div', 'interest-row__topic', row.topic));
      const meta = el('div', 'interest-row__meta');
      const dormant = row.state !== 'active';
      const status = el('span', 'chip' + (dormant ? '' : ' chip--allow'),
        dormant ? 'Dormant' : 'Active');
      if (dormant) {
        status.title = 'Seen once so far. It becomes active when it comes up on another day.';
      }
      meta.append(el('span', 'chip', INTEREST_KIND[row.kind] || row.kind), status);
      const last = Math.max(0, ...row.evidence.map((e) => e.created_at));
      if (last) {
        meta.appendChild(el('span', 'interest-row__when', `last mentioned ${ago(last)}`));
      }
      main.appendChild(meta);
      if (row.evidence.length) {
        const more = el('details', 'interest-row__evidence');
        more.appendChild(el('summary', null,
          `From ${row.evidence.length} message${row.evidence.length === 1 ? '' : 's'}`));
        row.evidence.forEach((source) => {
          const chat = state.chats.find((c) => c.id === source.chat_id);
          const text = source.excerpt
            ? `“${source.excerpt}”` : '(this message is gone)';
          const line = el(chat ? 'button' : 'div', 'interest-quote' + (chat ? ' linkbtn' : ''));
          line.appendChild(el('span', 'interest-quote__text', text));
          line.appendChild(el('span', 'interest-quote__src',
            `${source.chat_title || 'a deleted chat'} · ${ago(source.created_at)}`));
          if (chat) {
            line.type = 'button';
            line.onclick = () => memGuard(() => {
              state.chatId = chat.id;
              state.evidenceSeq = source.seq;
              connectWs();
              state.view = 'chat';
              draw();
            });
          }
          more.appendChild(line);
        });
        main.appendChild(more);
      }
      item.appendChild(main);
      const remove = el('button', 'btn btn--sm btn--danger-ghost', 'Remove');
      remove.setAttribute('aria-label', `Remove interest ${row.topic}`);
      remove.onclick = async () => {
        remove.disabled = true;
        try {
          await api(`/api/interests/${row.id}`, { method: 'DELETE' });
          item.remove();
          if (!list.querySelector('.interest-row')) list.prepend(empty());
        } catch (error) {
          remove.disabled = false;
          toast(error.message, { error: true });
        }
      };
      item.appendChild(remove);
      list.appendChild(item);
    });
    if (rows.length > INTEREST_SHOWN) {
      const all = el('button', 'btn btn--sm btn--ghost interest-list__all',
        `Show all ${rows.length}`);
      all.onclick = () => {
        list.querySelectorAll('.interest-row[hidden]').forEach((r) => { r.hidden = false; });
        all.remove();
      };
      group.appendChild(all);
    }
  } catch (error) {
    list.appendChild(el('p', 'field__hint', error.message));
  }
}
