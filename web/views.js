/* Troubadour SPA - Goals, Projects, Library, Approvals and the interest ledger.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* gh #9: goal "⋯" opens a real menu; Delete asks once inline. */
function goalMenu(anchor, x) {
  document.querySelectorAll('.menu').forEach((m) => m.remove());
  const m = el('div', 'menu');
  const row = anchor.closest('.goal-row');
  const done = el('button', null, x.done ? 'Reopen' : 'Complete');
  done.onclick = () => {
    m.remove();
    row.querySelector('input').click();
    anchor.focus();
  };
  const mv = el('button', null,
    x.section === 'goal' ? 'Move to Tracking' : 'Move to Goals');
  mv.onclick = async () => {
    m.remove();
    const to = x.section === 'goal' ? 'tracking' : 'goal';
    try { await api(`/api/goals/${x.id}`, { body: { section: to } }); }
    catch (e) { anchor.focus(); toast(e.message, { error: true }); return; }
    if (state.view === 'goals') draw();
  };
  const rename = el('button', null, 'Rename…');
  rename.onclick = () => {
    m.remove();
    anchor.focus();
    promptModal('Rename goal', x.title, async (t) => {
      if (!t || !t.trim()) return;
      const paint = (title) => {
        x.title = title;
        row.querySelector('.g__title').textContent = title;
        row.querySelector('input').setAttribute('aria-label', `Done: ${title}`);
        anchor.setAttribute('aria-label', `Goal actions: ${title}`);
      };
      const old = x.title;
      optimistic(() => paint(t.trim()),
        () => api(`/api/goals/${x.id}`, { body: { title: x.title } }),
        () => paint(old));
    });
  };
  const detail = el('button', null, 'Add detail…');
  detail.onclick = () => {
    m.remove();
    anchor.focus();
    promptModal('Add detail', x.subtitle || '', async (v) => {
      const subEl = row.querySelector('.g__sub');
      const oldText = subEl.textContent;
      const old = x.subtitle;
      optimistic(() => { x.subtitle = v || ''; subEl.textContent = goalDetail(x); },
        () => api(`/api/goals/${x.id}`, { body: { subtitle: v || '' } }),
        () => { x.subtitle = old; subEl.textContent = oldText; });
    });
  };
  const del = el('button', 'danger', 'Delete');
  del.onclick = () => {
    if (del.dataset.c) {
      m.remove();
      const holder = row.parentElement;
      const next = row.nextElementSibling;
      optimistic(() => {
        row.remove();
        if (!holder.querySelector('.goal-row')) holder.appendChild(emptyGoals(x.section));
        const target = next || holder.querySelector('.goal-row');
        (target ? target.querySelector('.goal__del')
          : holder.parentElement.querySelector('.page-head__actions button')).focus();
      }, () => api(`/api/goals/${x.id}`, { method: 'DELETE' }), () => {
        holder.querySelector('.empty--section')?.remove();
        holder.insertBefore(row, next && holder.contains(next) ? next : null);
      });
    } else {
      del.dataset.c = '1'; del.textContent = 'Confirm delete?';
    }
  };
  m.append(done, rename, detail, mv, del);
  anchor.parentElement.appendChild(m);
  menuDismiss(m, anchor);
  m.scrollIntoView({ block: 'nearest' });
}

/* Goals and Feed (#25, #61): register synchronously to catch immediate
   Escape. Only outside clicks dismiss, so inline Delete can confirm. */
function menuDismiss(m, anchor) {
  const dismiss = () => {
    m.remove();
    document.removeEventListener('click', off);
    document.removeEventListener('keydown', esc);
  };
  const off = (e) => {
    if (!m.isConnected || !m.contains(e.target)) dismiss();
  };
  const esc = (e) => {
    if (!m.isConnected) return dismiss();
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

function goalDetail(x) {
  return x.subtitle || new Date(x.created_at * 1000).toLocaleDateString();
}

function emptyGoals(section) {
  return el('div', 'empty--section', section === 'tracking'
    ? 'To track something, choose Add and set Section to Tracking.'
    : 'Choose Add to set your first goal.');
}

async function drawGoals(root) {
  const generation = draw.gen;
  const goals = await api('/api/goals');
  if (generation !== draw.gen) return;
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
      if (!vals.title || !vals.title.trim()) throw new Error('Enter a title for your goal.');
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
      const h = el('h2', 'section__title section__title--goal');
      h.append(el('span', dotCls), document.createTextNode(' ' + label));
      g.appendChild(h);
      const rows = (goals || []).filter((x) => x.section === key);
      rows.forEach((x) => {
        const r = el('div', 'goal-row' + (x.done ? ' is-done' : ''));
        const lab = el('label');
        const cb = el('input'); cb.type = 'checkbox'; cb.checked = !!x.done;
        cb.setAttribute('aria-label', `Done: ${x.title}`);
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
          el('div', 'g__sub', goalDetail(x)));
        const dots = el('button', 'goal__del', '⋯');
        dots.title = 'Goal actions';
        dots.setAttribute('aria-label', `Goal actions: ${x.title}`);
        dots.onclick = (e) => { e.stopPropagation(); goalMenu(dots, x); };
        r.append(lab, mainEl, dots);
        g.appendChild(r);
      });
      if (!rows.length) g.appendChild(emptyGoals(key));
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

const PROJECT_ORDER = ['stakeholder_review', 'review', 'running', 'waiting', 'queued', 'done', 'failed', 'cancelled'];
const PROJECT_LIVE = ['queued', 'running', 'waiting', 'review'];
const PROJECT_REPORT_MAX = 160;
const PROJECT_FINISHED = ['done', 'cancelled', 'failed'];
/* review = the worker's stint ended and the main agent has to decide; waiting
   = a person has to (an approval). The words say whose move it is. */
const PROJECT_LABEL = { review: 'Needs your agent', waiting: 'Waiting on you',
  stakeholder_review: 'Needs you to review' };
const PROJECT_REVIEW_WHY = {
  'done-claimed': 'The worker says it is done; your agent is checking.',
  'needs-input': 'The worker needs input; your agent is deciding.',
  'changes-requested': 'You asked for changes; your agent is working on them.',
};

/* Transcript rows go through the chat's own renderEvent, one row per
   event. The chat's grouping layer (ingestRun/actFlush) is deliberately
   not used: it keeps module-level run buffers that belong to the open
   chat, and a transcript must not disturb them. */
function renderTranscriptRows(host, events) {
  withFreshAttachments(() => renderTranscriptRowsInner(host, events));
}

function renderTranscriptRowsInner(host, events) {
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
  await openTranscript(project.title,
    () => api(`/api/projects/${project.id}/events`),
    async () => {
      const rows = (await api('/api/projects')) || [];
      return !rows.some((p) => p.id === project.id);
    },
    (data) => PROJECT_LIVE.includes(data.status));
}

async function openProjectChecks(project) {
  await openTranscript(`Manager's checks for ${project.title}`,
    () => api(`/api/projects/${project.id}/checks`));
}

/* A subagent's hidden chat, opened from the tool row that spawned it. */
async function openChatTranscript(chatId) {
  await openTranscript('Subagent transcript', async () => {
    const d = await api(`/api/chats/${chatId}/events?after=0`);
    const evs = Array.isArray(d) ? d : (d.events || []);
    return { title: 'Subagent transcript',
      events: evs.map((e) => ({ type: e.type, payload: e.payload, ts: e.created_at })) };
  });
}

/* load() -> {title, status?, events}; isGone() says a removed project closes
   quietly; live(data) says whether to keep refreshing: a running worker's
   transcript used to be a one-shot read, so its previews and progress only
   appeared if you closed and reopened it. */
async function openTranscript(title, load, isGone, live) {
  let data;
  const project = { title };
  try {
    data = await load();
  } catch (error) {
    /* A project removed since the list was drawn closes silently and the
       list catches up, so the click never dead-ends (gh #36 guard). */
    let gone = false;
    try {
      gone = isGone ? await isGone() : false;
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
  if (!events.length) body.appendChild(el('p', 'field__hint', data.empty || 'No events yet.'));
  renderTranscriptRows(body, events);
  const close = el('button', 'btn btn--ghost btn--sm', 'Close');
  close.onclick = () => ov.remove();
  card.append(body, close);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  mountModal(ov, card, data.title || project.title, close);
  if (live && live(data)) {
    let shown = events.length;
    const timer = setInterval(async () => {
      if (!document.body.contains(ov)) { clearInterval(timer); return; }
      let next;
      try { next = await load(); } catch (e) { return; }
      const evs = next.events || [];
      if (evs.length !== shown) {
        const atEnd = body.scrollHeight - body.scrollTop - body.clientHeight < 40;
        body.textContent = '';
        renderTranscriptRows(body, evs);
        if (atEnd) body.scrollTop = body.scrollHeight;
        shown = evs.length;
      }
      if (!live(next)) clearInterval(timer);
    }, 4000);
  }
}

async function decideProject(p, decision, btn, note) {
  btn.disabled = true;
  try {
    await api(`/api/projects/${p.id}/decision`, { method: 'POST', body: { decision, note } });
  } catch (e) {
    btn.disabled = false;
    toast(String(e.message || e), { error: true });
    return;
  }
  if (state.view === 'projects') { afterNextFocus(`.list-item[data-id="${p.id}"]`, null, btn); draw(); }
}

/* The stakeholder's own words for what should change: resolves to the text,
   or null when they cancel. */
function askForChanges(p) {
  return new Promise((resolve) => {
    const ov = el('div', 'overlay');
    const card = el('div', 'modal__card');
    card.appendChild(el('h3', null, `Request changes: ${p.title}`));
    card.appendChild(el('p', 'field__hint',
      'Your agent gets your words as written and picks the project back up.'));
    const ta = el('textarea', 'memory__ta');
    ta.rows = 5;
    ta.setAttribute('aria-label', 'What should change');
    ta.placeholder = 'What should be different, or added?';
    const send = el('button', 'btn btn--primary btn--sm', 'Send back');
    const cancel = el('button', 'btn btn--ghost btn--sm', 'Cancel');
    const acts = el('div', 'approval__actions');
    acts.append(send, cancel);
    card.append(ta, acts);
    ov.appendChild(card);
    let settled = false;
    const finish = (v) => { if (settled) return; settled = true; ov.remove(); resolve(v); };
    send.onclick = () => {
      const v = ta.value.trim();
      if (!v) { ta.focus(); return; }
      finish(v);
    };
    cancel.onclick = () => finish(null);
    ov.onclick = (e) => { if (e.target === ov) finish(null); };
    new MutationObserver(() => { if (!ov.isConnected) finish(null); })
      .observe(document.body, { childList: true });
    mountModal(ov, card, 'Request changes', ta);
  });
}

function projectRoutingSelect(current, defaultLabel) {
  const select = el('select', 'project-routing');
  select.setAttribute('aria-label', 'Project model routing');
  for (const [value, label] of [
    ['', defaultLabel], ['main', 'Main only'], ['subagent', 'Subagent only'],
    ['overflow', 'Main with subagent overflow'], ['fallback', 'Subagent with main fallback']
  ]) {
    const option = el('option', null, label);
    option.value = value;
    select.appendChild(option);
  }
  select.value = current || '';
  return select;
}
function projectRow(p, grouped = false) {
  const item = el('div', 'list-item project-card');
  item.dataset.id = String(p.id);
  const mainEl = el('div', 'list-item__main');
  const firstLine = String(p.last_report || '').split('\n')[0];
  const report = firstLine.length > PROJECT_REPORT_MAX
    ? firstLine.slice(0, PROJECT_REPORT_MAX - 1) + '…' : firstLine;
  const reportEl = el('div', 'list-item__sub');
  if (typeof linkifyText === 'function') linkifyText(report, reportEl);
  else reportEl.textContent = report;
  reportEl.title = p.last_report || '';
  const topRow = el('div', 'project-card__top');
  const chip = projectStatusChip(p.status, grouped);
  topRow.append(el('div', 'list-item__tool', p.title), chip);
  mainEl.append(topRow, reportEl);
  if (p.supervision) appendSupervision(mainEl, p);
  if ((p.status === 'failed' || p.status === 'cancelled') && p.error) {
    appendLinkified(mainEl, p.error, 'list-item__sub');
  }
  if (p.status === 'running' && p.failure_streak > 0 && p.error)
    mainEl.appendChild(el('div', 'list-item__sub',
      `Worker failures: ${p.failure_streak} consecutive. Last error: ${p.error}`));
  if (p.status === 'review' && PROJECT_REVIEW_WHY[p.review_reason]) {
    mainEl.appendChild(el('div', 'list-item__sub',
      PROJECT_REVIEW_WHY[p.review_reason]));
  }
  if (p.llm_wait) {
    mainEl.appendChild(el('div', 'list-item__sub', p.llm_wait === 'pause'
      ? 'Paused while you are chatting; it carries on when you are done.'
      : 'Waiting for the model, which is busy with another request.'));
  }
  if (typeof appendCycleSummary === 'function' && (p.cycle || p.desktop_wait)) {
    appendCycleSummary(mainEl, p);
  }
  /* what a person would otherwise have to dig out of the ledger */
  if (p.stall_count > 0 && PROJECT_LIVE.includes(p.status)) {
    mainEl.appendChild(el('div', 'list-item__sub',
      `Stalled: ${p.stall_count + 1} stints in a row ended on the same report.`));
  }
  if (p.status === 'stakeholder_review' && p.proposal) {
    appendProjectSubmission(mainEl, p);
  } else if ((p.files || []).length) {
    appendProjectFiles(mainEl, p.files);
  }
  /* the checklist the agent committed to, whose words each clause is, and the
     owner's verdict on the accept: the ledger a scrutiny rate is read from */
  if ((p.criteria || []).length && (PROJECT_FINISHED.includes(p.status)
      || p.status === 'stakeholder_review')) {
    const det = el('details', 'list-item__meta project-checklist');
    det.appendChild(el('summary', null, `Checklist (${p.criteria.length})`));
    p.criteria.forEach((c) => appendLinkified(det,
      `${c.origin === 'owner' ? 'You asked' : 'Agent chose'}: ${c.text}`,
      'list-item__sub'));
    mainEl.appendChild(det);
  }
  if (p.review_rounds > 0) {
    mainEl.appendChild(el('div', 'list-item__meta',
      `You have sent this back ${p.review_rounds} time${p.review_rounds === 1 ? '' : 's'}.`));
  }
  if (!p.archived && PROJECT_LIVE.includes(p.status)) {
    const routing = projectRoutingSelect(p.model_routing, 'Account default');
    const label = el('label', 'field', 'Project model routing');
    label.appendChild(routing);
    mainEl.appendChild(label);
    routing.onchange = async () => {
      routing.disabled = true;
      try {
        await api(`/api/projects/${p.id}/routing`, { method: 'POST', body: { mode: routing.value } });
        p.model_routing = routing.value;
        toast(p.supervision && p.supervision.model_run ? 'Saved for the next worker stint' : 'Saved for the next worker turn');
      } catch (e) {
        routing.value = p.model_routing || '';
        toast(String(e.message || e), { error: true });
      } finally { routing.disabled = false; }
    };
  }
  item.append(mainEl);
  const acts = el('div', 'approval__actions');
  const transcript = el('button', 'btn btn--sm btn--ghost', 'Transcript');
  transcript.onclick = () => openProjectTranscript(p);
  const brief = el('button', 'btn btn--sm btn--ghost', 'Briefing');
  brief.onclick = () => openProjectBrief(p);
  acts.append(transcript, brief);
  if (p.cycle && typeof openProjectCycle === 'function') {
    const cycBtn = el('button', 'btn btn--sm btn--ghost proj-cycle-btn', 'Work cycle');
    cycBtn.onclick = () => openProjectCycle(p);
    acts.appendChild(cycBtn);
  }
  if (p.proposal && p.status !== 'stakeholder_review') {
    const inspect = el('button', 'btn btn--sm btn--ghost', 'Inspect review');
    inspect.onclick = () => openProjectReview(p);
    acts.appendChild(inspect);
  }
  if (p.proposal) {
    const checks = el('button', 'btn btn--sm btn--ghost', "Manager's checks");
    checks.onclick = () => openProjectChecks(p);
    acts.appendChild(checks);
  }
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
      if (state.view === 'projects') { afterNextFocus(`.list-item[data-id="${p.id}"]`, null, stop); draw(); }
    };
    acts.appendChild(stop);
  }
  /* the stakeholder decides: accept a submission, or send it back (also
     after accepting: they may change their mind, or want more) */
  if (p.status === 'stakeholder_review') {
    const ok = el('button', 'btn btn--sm btn--primary', 'Accept as done');
    ok.dataset.decision = 'accept';
    ok.onclick = () => decideProject(p, 'accept', ok);
    acts.appendChild(ok);
  }
  if (p.status === 'stakeholder_review' || p.status === 'done') {
    const back = el('button', 'btn btn--sm btn--ghost', 'Request changes');
    back.dataset.decision = 'changes';
    back.title = 'Send it back to your agent, in your own words';
    back.onclick = async () => {
      const note = await askForChanges(p);
      if (note) decideProject(p, 'changes', back, note);
    };
    acts.appendChild(back);
  }
  if (p.status === 'stakeholder_review') {
    const stop = el('button', 'btn btn--sm btn--danger-ghost', 'Stop');
    stop.onclick = async () => {
      stop.disabled = true;
      try { await api(`/api/projects/${p.id}/stop`, { method: 'POST' }); } catch (e) {
        stop.disabled = false; toast(String(e.message || e), { error: true }); return;
      }
      if (state.view === 'projects') { afterNextFocus(`.list-item[data-id="${p.id}"]`, null, stop); draw(); }
    };
    acts.appendChild(stop);
  }
  if (PROJECT_FINISHED.includes(p.status) || p.archived > 0) {
    const archived = p.archived > 0;
    const btn = el('button', 'btn btn--sm btn--ghost', archived ? 'Restore' : 'Archive');
    btn.title = archived ? 'Put this back on the list'
      : 'Move it off the list; its verdict and transcript are kept';
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api(`/api/projects/${p.id}/${archived ? 'restore' : 'archive'}`,
          { method: 'POST' });
      } catch (e) {
        btn.disabled = false;
        toast(String(e.message || e), { error: true });
        return;
      }
      if (state.view === 'projects') { afterNextFocus(archived || state.showArchivedProjects ? `.list-item[data-id="${p.id}"]` : '.project-archived__toggle', '.project-archived__toggle', btn); draw(); }
    };
    acts.appendChild(btn);
  }
  item.appendChild(acts);
  return item;
}

/* Acceptance ledger (gh #93): every acceptance with the evidence claimed,
   the owner's mark, and the overclaim rate. Marks come from the owner: the
   buttons post to the owner's mark route and the tab redraws. */
function appendAcceptanceLedger(sec, data) {
  const wrap = el('section', 'acceptance-ledger');
  /* a section heading, not a project group: .group-title is the
     journey contract for project groups (J07-E05 counts four). An h2
     under the page's h1, so the ledger is visible in the document
     outline and screen-reader heading navigation. */
  wrap.appendChild(el('h2', 'acceptance-ledger__title', 'Acceptance ledger'));
  const rows = data.acceptances || [];
  if (data.marked) {
    const pct = Math.round((data.overclaim_rate || 0) * 100);
    wrap.appendChild(el('div', 'field__hint',
      `Overclaim rate: ${data.overclaimed} of ${data.marked} marked (${pct}%) · `
      + `${data.good} good, ${data.reopened} reopened, ${data.overclaimed} overclaimed.`));
  } else {
    wrap.appendChild(el('div', 'field__hint',
      rows.length
        ? 'No acceptances marked yet — mark each one good, reopened or overclaimed and the overclaim rate appears here.'
        : 'No acceptances yet — accepted projects will be listed here with the evidence claimed.'));
  }
  rows.forEach((a) => {
    const row = el('div', 'acceptance-ledger__row');
    const top = el('div', 'list-item__top');
    const chip = el('span', 'chip', a.status || '');
    chip.dataset.status = a.status || '';
    top.append(el('div', 'list-item__tool', a.title || 'Project'), chip);
    row.appendChild(top);
    row.appendChild(el('div', 'list-item__meta',
      `Accepted ${ago(a.accepted_at)}`
      + (a.submitted_at ? ` · submitted ${ago(a.submitted_at)}` : '')));
    if (a.summary) appendLinkified(row, a.summary, 'list-item__sub');
    /* the disclosed caveats travel with the snapshot (gh #93): what
       was still undone and the submission's notes, as the review card
       showed them before the owner accepted. */
    if (a.not_done) {
      const nd = el('div', 'proj-review__notdone');
      nd.appendChild(el('strong', null, 'Not done: '));
      const span = el('span');
      if (typeof linkifyText === 'function') linkifyText(String(a.not_done), span);
      else span.textContent = String(a.not_done);
      nd.appendChild(span);
      row.appendChild(nd);
    }
    if ((a.notes || []).length) {
      const notes = el('div', 'proj-review__notes');
      a.notes.forEach((n) => appendLinkified(notes, n, 'list-item__meta'));
      row.appendChild(notes);
    }
    const tally = verdictSummaryText(a.verdicts);
    if (tally) {
      const tallyWrap = el('div', 'acceptance-ledger__tally');
      tallyWrap.appendChild(el('span',
        `chip ${tally.unmet ? 'chip--deny' : 'chip--allow'}`,
        tally.label));
      row.appendChild(tallyWrap);
    }
    if ((a.verdicts || []).length) {
      row.appendChild(buildVerdictList(a.verdicts, { compact: true }));
    }
    if ((a.evidence || []).length) {
      row.appendChild(el('div', 'list-item__meta',
        `Checks it ran: ${a.evidence.join('; ')}`));
    }
    if ((a.evidence_detail || []).length) {
      row.appendChild(buildEvidenceDisclosure(a.evidence_detail));
    }
    const marks = el('div', 'approval__actions acceptance-ledger__marks');
    ['good', 'reopened', 'overclaimed'].forEach((mark) => {
      const btn = el('button', 'btn btn--sm btn--ghost',
        mark[0].toUpperCase() + mark.slice(1));
      /* the same three buttons repeat on every row: name each one with
         its project so a screen reader hears which acceptance it marks. */
      btn.setAttribute('aria-label',
        `${mark[0].toUpperCase() + mark.slice(1)}: ${a.title || 'Project'}`);
      btn.setAttribute('aria-pressed', String(a.mark === mark));
      if (a.mark === mark) btn.classList.add('acceptance-mark--active');
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/projects/acceptances/${a.id}/mark`,
            { method: 'POST', body: { mark } });
        } catch (e) {
          btn.disabled = false;
          toast(String(e.message || e), { error: true });
          return;
        }
        if (state.view === 'projects') draw();
      };
      marks.appendChild(btn);
    });
    row.appendChild(marks);
    wrap.appendChild(row);
  });
  sec.appendChild(wrap);
}

function openChatButton() {
  const button = el('button', 'btn btn--primary', 'Open chat');
  button.onclick = () => nav('chat');
  return button;
}

async function drawProjects(root) {
  const generation = draw.gen;
  const [projects, led, archive, accLedger] = await Promise.all([
    api('/api/projects'), api('/api/projects/ledger'), api('/api/projects?archived=1'),
    api('/api/projects/acceptance-ledger'),
  ]);
  if (generation !== draw.gen) return;
  const rows = projects || [];
  const archivedRows = archive || [];
  const sec = el('section', 'section');
  sec.appendChild(pageHead('Projects',
    'Long-running work your agent supervises on its own.'));
  if (!rows.length && !archivedRows.length) {
    sec.appendChild(emptyState('layers', 'No projects yet',
      'Ask your agent in chat to start a project. Follow its progress and review the work here.',
      openChatButton()));
  }
  if (led && (led.manager_review || led.awaiting || led.accepted || led.needed_changes)) {
    const counts = [];
    if (led.manager_review) counts.push(`${led.manager_review} your agent is deciding on`);
    if (led.awaiting) counts.push(`${led.awaiting} waiting for your review`);
    counts.push(`${led.accepted} accepted (${led.as_submitted} as submitted)`,
      `${led.needed_changes} sent back for changes`);
    sec.appendChild(el('div', 'field__hint project-ledger', `${counts.join(', ')}.`));
  }
  /* an unknown status still gets a group rather than vanishing */
  const extra = [...new Set(rows.map((r) => r.status))]
    .filter((s) => !PROJECT_ORDER.includes(s));
  [...PROJECT_ORDER, ...extra].forEach((status) => {
    const group = rows.filter((r) => r.status === status);
    if (!group.length) return;
    const gt = el('div', 'group-title', PROJECT_LABEL[status]
      || status[0].toUpperCase() + status.slice(1));
    gt.appendChild(el('span', 'group-title__count', String(group.length)));
    sec.appendChild(gt);
    group.forEach((p) => sec.appendChild(projectRow(p, true)));
  });
  /* archived projects are one click away, never gone */
  const focusId = state.focusProjectId ? Number(state.focusProjectId) : null;
  if (focusId && archivedRows.some((p) => p.id === focusId)) {
    state.showArchivedProjects = true;
  }
  if (archivedRows.length) {
    const open = !!state.showArchivedProjects;
    const toggle = el('button', 'btn btn--sm btn--ghost',
      `${open ? 'Hide' : 'Show'} archived (${archivedRows.length})`);
    toggle.classList.add('project-archived__toggle'); toggle.onclick = () => { state.showArchivedProjects = !open; afterNextFocus('.project-archived__toggle', null, toggle); draw(); };
    sec.appendChild(el('div', 'group-title')).appendChild(toggle);
    if (open) archivedRows.forEach((p) => sec.appendChild(projectRow(p)));
  }
  if (accLedger) appendAcceptanceLedger(sec, accLedger);
  root.appendChild(sec); applyPendingFocus(sec);
  if (focusId) {
    state.focusProjectId = null;
    const hit = sec.querySelector(`.list-item[data-id="${focusId}"]`);
    if (hit) {
      hit.classList.add('project-target');
      hit.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setTimeout(() => hit.classList.remove('project-target'), 2400);
    }
  }
}

async function drawLibrary(root) {
  const generation = draw.gen;
  const arts = await api('/api/artifacts');
  if (generation !== draw.gen) return;
  const sec = el('section', 'section');
  sec.appendChild(pageHead('Library',
    'Files your agent has kept for you.'));
  const grid = el('div', 'lib-grid');
  if (!(arts || []).length) {
    sec.appendChild(emptyState('folder', 'No files saved yet',
      'Ask your agent in chat to save a file to your Library.', openChatButton()));
  }
  (arts || []).forEach((a) => {
    const card = el('a', 'lib-card');
    card.href = `/api/artifacts/${a.id}/raw`;
    const isImage = /^(png|jpe?g|gif|webp)$/i.test(String(a.kind || '').replace(/^\./, ''));
    if (isImage) {
      const thumb = el('img', 'lib-card__thumb');
      thumb.src = `/api/artifacts/${a.id}/raw?inline=1`;
      thumb.alt = a.title;
      thumb.loading = 'lazy';
      card.appendChild(thumb);
    }
    card.append(
      el('div', 'lib-card__label', `Artifact • ${new Date(a.created_at * 1000)
        .toLocaleDateString()}`),
      el('div', 'lib-card__name', a.title));
    if (isImage) {
      /* the lightbox the chat's images use */
      card.onclick = (e) => {
        e.preventDefault();
        openLightbox(`/api/artifacts/${a.id}/raw?inline=1`, a.title, card.href);
      };
    }
    if (/\.(md|markdown|txt|text|csv|json|log)$/i.test(a.title || '')) {
      card.onclick = async (e) => {
        e.preventDefault();
        try {
          const res = await fetch(card.href, { credentials: 'same-origin' });
          if (!res.ok) throw new Error(res.statusText || String(res.status));
          libPreview(a.title, (await res.text()).slice(0, 200000));
        } catch (err) { toast(String(err.message || err), { error: true }); }
      };
    } else if (!isImage && typeof openFilePreview === 'function' && a.path) {
      const ext = String(a.kind || '').replace(/^\./, '').toLowerCase()
        || (String(a.title || '').split('.').pop() || '').toLowerCase();
      if (/^(html?|pdf|svg|mp3|wav|ogg|m4a|flac|aac|mp4|webm|mov|py|js|ts|css|sh|ya?ml|toml|xml|sql|tsv)$/i.test(ext)) {
        card.onclick = (e) => {
          e.preventDefault();
          openFilePreview({
            name: a.title,
            ext,
            rel_path: a.path,
            preview_url: `/api/files/raw?path=${encodeURIComponent(a.path)}&inline=1`,
            download_url: card.href,
          });
        };
      }
    }
    grid.appendChild(card);
  });
  sec.appendChild(grid);
  root.appendChild(sec);
}

async function drawApprovals(root) {
  const sec = el('section', 'section');
  sec.appendChild(pageHead('Approvals', 'Review requests from your agent and past decisions.'));
  const generation = draw.gen;
  const approvals = await api('/api/approvals');
  if (generation !== draw.gen) return;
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
      const secret = a.unattended ? null : approvalSecret(a.tool, a.args);
      if (secret) acts.appendChild(secret);
      const decide = async (decision) => {
        const body = approvalDecision(decision, secret);
        if (!body) return;
        const keep = item.contains(document.activeElement);
        try {
          await api(`/api/approvals/${a.id}`, { body });
          if (secret) secret.value = '';
          acts.remove();
          chip.className = chipCls(false, decision);
          chip.textContent = DECISION_LABEL[decision] || decision;
          refreshApprovalBadge();
          if (keep) focusAfterApproval(item);
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
      deny.onclick = () => decide('deny');
      acts.append(deny);
      if (a.unattended && a.tool === 'settings.set' && a.class === 'sensitive-write') {
        mainEl.appendChild(el('div', 'list-item__meta',
          'Ask in a chat to approve this settings change.'));
      } else if (a.unattended) {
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
      'When your agent needs permission, you can respond here or in chat.'));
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
  /* what you want to hear about, in your own words: the Feed researches
     these first (the topics your chats suggest come after) */
  const addForm = el('form', 'interest-add');
  const addLabel = el('label', null, 'Add something you want to hear about');
  const addId = 'interest-add-input';
  addLabel.htmlFor = addId;
  const addInput = el('input');
  addInput.id = addId;
  addInput.maxLength = 120;
  addInput.autocomplete = 'off';
  addInput.placeholder = 'e.g. open-weight models';
  const addBtn = el('button', 'btn btn--primary btn--sm', 'Add');
  addBtn.type = 'submit';
  const addRow = el('div', 'field__row');
  addRow.append(addInput, addBtn);
  addForm.append(addLabel, addRow, el('div', 'field__hint',
    'Your Feed looks these up on the web and writes about what is new, with the source. '
    + 'Topics from your chats are researched after yours.'));
  addForm.onsubmit = async (e) => {
    e.preventDefault();
    const topic = addInput.value.trim();
    if (!topic) { addInput.focus(); return; }
    addBtn.disabled = true;
    try {
      await api('/api/interests', { method: 'POST', body: { topic } });
    } catch (error) {
      addBtn.disabled = false;
      toast(error.message, { error: true });
      return;
    }
    addForm.remove();
    list.remove();
    await drawInterests(group);
  };
  group.appendChild(addForm);
  const list = el('div', 'interest-list');
  group.appendChild(list);
  const empty = () => el('p', 'field__hint',
    'No interests yet. Add one above, or they appear after your agent has read a few of your chats overnight.');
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
      meta.append(el('span', 'chip', row.source === 'owner' ? 'You asked for this'
        : (INTEREST_KIND[row.kind] || row.kind)), status);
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
