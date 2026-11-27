/* Troubadour SPA - The Feed and Ideas tabs.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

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
  sec.appendChild(pageHead('Feed',
    'Posts your agent writes for you, shaped by what you care about.'));
  sec.appendChild(feedPromptForm(data.prompt || ''));
  const list = el('div', 'feed-list');
  if (!items.length) {
    list.appendChild(emptyState('feed', 'Your Feed is empty',
      'Posts will appear here as your agent gets to know your interests.'));
  }
  items.forEach((i) => list.appendChild(feedItem(i, pendingIds)));
  /* gh #61: the table is append-only and its read was uncapped, so the
     tab now takes one page at a time. The list simply ends where the
     oldest post is: the reference app's Feed has no "you're all caught up" line
     (gh #61), and the Load-older button disappearing is the signal. */
  let before = data.next_before_id || null;
  let busy = false;
  const ctl = el('div', 'feed-older');
  const renderCtl = () => {
    ctl.textContent = '';
    if (!before) return;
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

/* The Feed prompt: one quiet line at the top of the page, like a
   search box with a tune glyph, that grows as the reader types. Save
   appears only while the draft differs from what is stored, so an
   untouched field is not a form with a button waiting to be pressed.
   A failed save keeps the draft and says why. */
function feedPromptForm(initialPrompt) {
  const form = el('form', 'feed-prompt');
  const label = el('label', 'sr-only', 'Feed prompt');
  label.htmlFor = 'feed-prompt';
  const glyph = el('span', 'feed-prompt__icon');
  glyph.appendChild(icon('settings', { size: 18 }));
  const field = el('textarea');
  field.id = label.htmlFor;
  field.rows = 1;
  field.placeholder = 'Make me a feed about my interests. Keep the tone clear and direct.';
  field.value = initialPrompt;
  const save = el('button', 'btn btn--sm btn--primary', 'Save prompt');
  save.hidden = true;
  const status = el('span', 'feed-prompt__status');
  status.setAttribute('role', 'status');
  form.append(label, glyph, field, save, status);
  let saved = initialPrompt;
  const grow = () => {
    field.style.height = 'auto';
    field.style.height = Math.min(field.scrollHeight, 160) + 'px';
  };
  requestAnimationFrame(grow);
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = field.readOnly = true;
    status.textContent = 'Saving…';
    try {
      await api('/api/feed/prompt', { method: 'PUT', body: { prompt: field.value } });
      saved = field.value;
      save.hidden = true;
      status.textContent = 'Prompt saved';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      save.disabled = field.readOnly = false;
    }
  };
  field.oninput = () => {
    status.textContent = '';
    save.hidden = field.value === saved;
    grow();
  };
  return form;
}

function feedKindLabel(k) {
  return ({ work_done: 'Work done', found: 'Found', alert: 'Alert',
    digest: 'Digest', needs_you: 'Needs you', post: 'Post' })[k] || k;
}
/* gh #61 G3: the glyph a card leads with. The tile replaces the word
   chip on every kind except needs_you - the glyph already says
   "Found"; a decision waiting on the user says it better in a word. */
const FEED_ICON = { post: 'sparkle', work_done: 'check', found: 'search',
  alert: 'alert', digest: 'file', needs_you: 'hand' };
/* gh #43: the approvals still pending, derived from the approvals list
   the app already polls for the badge. A needs_you feed row is actionable
   inline only while its ref_id names one of these. */
async function pendingApprovalIds() {
  try {
    const rows = await api('/api/approvals');
    return new Map((rows || []).filter((a) => a.status === 'pending')
      .map((a) => [a.id, a]));
  } catch (e) { return new Map(); }
}

/* gh #43: inline Allow/Deny for a needs_you feed row. Uses the same
   endpoint and payload shape as the chat/approvals decision handlers.
   On resolve the buttons are swapped for the resolved decision chip,
   the approvals badge is refreshed, and propagation is stopped so the
   inline action does not also fire the row's mark-seen / deep-link. */
function feedApprovalActions(refId, approval) {
  const actions = el('div', 'feed-row__actions');
  const resolve = (decision) => {
    /* gh #74: same rollback idiom as the inline approval card. */
    const prev = Array.from(actions.childNodes);
    const paint = (on) => {
      actions.textContent = '';
      if (on) actions.appendChild(decisionChip(decision));
      else prev.forEach((n) => actions.appendChild(n));
    };
    optimistic(() => { paint(true); refreshApprovalBadge(); },
      () => api(`/api/approvals/${refId}`, { body: { decision } }),
      () => { paint(false); refreshApprovalBadge(); });
  };
  const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
  deny.addEventListener('click', (ev) => { ev.stopPropagation(); resolve('deny'); });
  /* a project runs unattended: only a standing permission can be honoured
     (server/engine.py resolve_approval), so "Allow once" is not offered */
  const unattended = !!(approval && approval.unattended);
  const allow = el('button', 'btn btn--sm btn--primary',
    unattended ? 'Allow always' : 'Allow');
  allow.addEventListener('click', (ev) => {
    ev.stopPropagation();
    resolve(unattended ? 'always' : 'allow_once');
  });
  actions.append(deny, allow);
  return actions;
}

/* The soft tile each card leads with. A post takes a glyph from its own
   subject when the title names one (the onboarding cards do) and from a
   stable hash of the title otherwise, so a column of posts reads as a
   column of different things instead of one repeated sparkle. The hue
   is part of the same choice; amber and red stay reserved for the two
   kinds that mean "needs you" and "something is wrong". */
const POST_GLYPHS = ['sparkle', 'bulb', 'target', 'folder', 'chat', 'layers',
  'feed', 'monitor'];
const POST_TOPICS = [[/getting started|what's new/i, 'sparkle'], [/idea/i, 'bulb'], [/goal|track|watch/i, 'target'],
  [/\b(library|files?)\b|\bmake\b|\bmade\b/i, 'folder'],
  [/computer|desktop|background/i, 'monitor'], [/chat|talk|discuss/i, 'chat'],
  [/prompt|shape|tone/i, 'settings']];
const POST_TONES = ['primary', 'violet', 'success'];
const KIND_TONE = { work_done: 'success', found: 'primary', alert: 'danger',
  digest: 'violet', needs_you: 'warn' };
function titleHash(text) {
  let h = 0;
  for (const ch of String(text)) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return h;
}
function feedGlyph(i) {
  if (i.kind !== 'post') return FEED_ICON[i.kind] || 'sparkle';
  const topic = POST_TOPICS.find(([re]) => re.test(i.title || ''));
  return topic ? topic[1] : POST_GLYPHS[titleHash(i.title) % POST_GLYPHS.length];
}
function feedTone(i) {
  return KIND_TONE[i.kind] || POST_TONES[titleHash(i.title) % POST_TONES.length];
}
/* "Nov 7", the way the Feed it copies dates a card; the year only when
   it is not this one. The full timestamp stays on hover. */
function feedDate(ts) {
  const d = new Date((ts || 0) * 1000);
  const opts = { month: 'short', day: 'numeric' };
  if (d.getFullYear() !== new Date().getFullYear()) opts.year = 'numeric';
  return d.toLocaleDateString(undefined, opts);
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
  /* gh #61 G3/G8: the card leads with a tile; the word chip is gone
     except on needs_you, where actionable urgency earns a word. */
  const tile = el('div', 'feed-tile');
  tile.dataset.icon = feedGlyph(i);
  tile.dataset.tone = feedTone(i);
  tile.appendChild(icon(tile.dataset.icon, { size: 22 }));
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
  const meta = el('div', 'feed-meta card__meta');
  if (unseen) {
    /* a quiet dot beside the date, not a bar down the card; the text
       stays in the DOM for assistive technology */
    const m = el('span', 'unread-marker feed__unread marker', 'unread');
    m.dataset.unread = 'true';
    m.title = 'Unread';
    meta.appendChild(m);
  }
  meta.appendChild(el('span', 'feed-date', feedDate(i.created_at)));
  meta.title = new Date((i.created_at || 0) * 1000).toLocaleString();
  const head = el('div', 'feed-head', null);
  head.append(title, meta);
  const main = el('div', 'feed-main');
  main.append(...(kind ? [kind] : []), head, body);
  const foot = el('div', 'feed-foot');
  const actions = el('div', 'feed-row__actions');
  const tools = el('div', 'feed-tools');
  foot.append(actions, tools);
  main.appendChild(foot);
  row.append(tile, main);
  /* gh #61: every card can die, from a menu on its own line. Until
     now the only way a feed row ended was account deletion. */
  const more = el('button', 'feed__more');
  more.appendChild(icon('more', { size: 18 }));
  more.title = more.ariaLabel = 'Post actions';
  more.onclick = (e) => { e.stopPropagation(); feedMenu(more, i, row); };
  /* gh #61 G2-UI: the heart is the reader's grade on the card and the
     cheapest selection signal the next Feed writer can read.
     stopPropagation keeps a grade from firing the row's mark-seen /
     deep-link side effect. */
  const heart = el('button', 'feed-react', i.liked ? '♥' : '♡');
  heart.title = heart.ariaLabel = 'Like';
  heart.classList.toggle('feed-react--on', !!i.liked);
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
    heart.classList.toggle('feed-react--on', i.liked);
  };
  tools.append(heart, more);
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
    actions.replaceWith(feedApprovalActions(i.ref_id, pendingIds.get(i.ref_id)));
  }
  if (i.kind === 'post') {
    /* gh #61: the card's own flag, not ref_id === 1. That column is the
       approval-id namespace on needs_you rows. */
    for (const label of ['Discuss', ...(i.actionable ? ["Let's do it"] : [])]) {
      /* gh #61: two filled blue buttons under every post competed with
         the composer's primary action; a card's own actions are quiet.
         Same labels, same behaviour, ghost face with a small glyph. */
      const button = el('button', 'btn btn--sm btn--ghost feed-act');
      button.append(icon(label === 'Discuss' ? 'chat' : 'sparkle', { size: 15 }),
        document.createTextNode(label));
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
  }
  return row;
}

/* The card menu: exactly the two items the Feed it copies offers.
   Delete kills the row; Report post kills it AND tells the writer to
   stay away from that subject (server/suppression.py). Both are soft
   server-side, so the toast carries Undo for as long as it lives, which
   is why neither needs an inline confirm the way an unrecoverable goal
   delete does. */
function feedMenu(anchor, i, row) {
  document.querySelectorAll('.menu').forEach((m) => m.remove());
  const m = el('div', 'menu');
  const retire = async (path, message) => {
    try {
      await api(`/api/feed/${i.id}/${path}`, { method: 'POST' });
    } catch (e) {
      toast(String(e.message || e), { error: true });
      return;
    }
    m.remove();
    row.remove();
    toast(message, {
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
  const report = el('button', null);
  report.append(icon('flag', { size: 15 }), document.createTextNode('Report post'));
  report.onclick = () => retire('report', "Reported. I won't write about this again.");
  const del = el('button', 'danger');
  del.append(icon('trash', { size: 15 }), document.createTextNode('Delete'));
  del.onclick = () => retire('dismiss', 'Post deleted');
  m.append(report, del);
  anchor.parentElement.appendChild(m);
  menuDismiss(m, anchor);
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
  const body = el('div', 'card__body card__body--clamp', i.body || '');
  card.append(el('div', 'card__title', i.title), body,
    el('div', 'card__meta', new Date(i.created_at * 1000).toLocaleDateString()));
  /* once the card is in the page, offer Show more only if text is cut */
  requestAnimationFrame(() => {
    if (!body.isConnected || body.scrollHeight <= body.clientHeight + 1) return;
    const more = el('button', 'card__more', 'Show more');
    more.type = 'button';
    more.setAttribute('aria-expanded', 'false');
    more.onclick = () => {
      const open = body.classList.toggle('card__body--clamp') === false;
      more.textContent = open ? 'Show less' : 'Show more';
      more.setAttribute('aria-expanded', String(open));
    };
    body.after(more);
  });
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
    const del = el('button', 'btn btn--sm btn--ghost btn--icon');
    del.appendChild(icon('trash', { size: 15 }));
    del.setAttribute('aria-label', 'Delete idea');
    del.title = 'Delete idea';
    del.dataset.action = 'delete';
    /* a hard delete: it asks first (goals and chats already do) */
    del.onclick = () => confirmModal(`Delete "${i.title}"?`, 'Delete', () => {
      const holder = card.parentElement; const next = card.nextElementSibling;
      optimistic(() => card.remove(),
        () => api(`/api/ideas/${i.id}`, { method: 'DELETE' }),
        () => holder.insertBefore(card, next));
    }, 'Cancel');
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
  hint.setAttribute('role', 'alert');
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
  sec.appendChild(pageHead('Ideas',
    'Suggestions your agent noticed, and the ideas you want to keep.'));
  sec.appendChild(el('h2', 'section__title', 'Suggestions'));
  const agentGrid = el('div', 'idea-grid');
  if (!agentOpen.length) {
    agentGrid.appendChild(el('div', 'empty--section',
      'No suggestions right now. Your agent adds one when it spots something worth doing.'));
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
    userGrid.appendChild(el('div', 'empty--section',
      'No ideas yet — add one above and your agent can help you act on it.'));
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
