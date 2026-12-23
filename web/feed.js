/* Troubadour SPA - The Feed and Ideas tabs.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* ---------------- tabs ---------------- */

async function drawFeed(root) {
  const generation = draw.gen;
  const focusId = takeFeedFocus();
  const data = await api(focusId ? `/api/feed?focus=${focusId}` : '/api/feed');
  if (generation !== draw.gen) return;
  const items = (data && data.items) || [];
  if (data.focused && !items.some(item => item.id === focusId)) items.unshift(data.focused);
  setFeedBadge((data && data.unseen) || 0);
  const sec = el('section', 'section');
  sec.appendChild(pageHead('Feed',
    'Posts your agent writes for you, shaped by what you care about.'));
  sec.appendChild(feedPromptForm(data.prompt || ''));
  /* say what the Feed researches, every few hours, and where to change it */
  const about = el('div', 'feed-about field__hint');
  const topics = (data && data.topics) || [];
  const topicItems = Array.isArray(data && data.topic_items) && data.topic_items.length
    ? data.topic_items
    : topics.map((t) => ({ topic: t, new: false }));
  if (data && data.research === false) {
    about.textContent = 'Web search is turned off on this server, so your Feed has '
      + 'nothing to research. Whoever runs it can turn it on (TROUBADOUR_SEARCH).';
  } else if (!topicItems.length) {
    about.textContent = 'Your Feed researches what you follow. Add something '
      + 'you want to hear about in Settings \u2192 Interests.';
  } else {
    about.appendChild(document.createTextNode('Researching every few hours: '));
    topicItems.forEach((item, idx) => {
      if (idx > 0) about.appendChild(document.createTextNode(' \u00b7 '));
      const sp = el('span', item.new
        ? 'feed-about__topic feed-about__topic--new' : 'feed-about__topic',
        item.topic);
      if (item.new) sp.dataset.new = 'true';
      about.appendChild(sp);
    });
    about.appendChild(document.createTextNode('.'));
  }
  if (!(data && data.research === false)) {
    const change = el('button', 'linkbtn', 'Change');
    change.type = 'button';
    change.onclick = () => nav('settings');
    about.append(' ', change);
  }
  sec.appendChild(about);
  if (topicItems.some((item) => item.new)) {
    api('/api/feed/topics/seen', {
      method: 'POST',
      body: { topics: topicItems.map((item) => item.topic) },
    }).catch(() => {});
  }
  sec.appendChild(buildTickerControls({ idPrefix: 'feed-ticker', compact: true }));
  const list = el('div', 'feed-list');
  if (!items.length) {
    list.appendChild(emptyState('feed', 'Nothing new yet',
      'Posts appear here as your agent finds news about what you follow, each with its source.'));
  }
  items.forEach((i) => list.appendChild(feedItem(i)));
  /* gh #61: the table is append-only and its read was uncapped, so the
     tab now takes one page at a time. The list simply ends where the
     oldest post is: there is no "you're all caught up" line (gh #61),
     and the Load-older button disappearing is the signal. */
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
        ((page && page.items) || []).forEach((r) => {
          if (!list.querySelector(`[data-id="${r.id}"]`))
            list.insertBefore(feedItem(r), ctl);
        });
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
  if (focusId) requestAnimationFrame(() => {
    if (generation !== draw.gen) return;
    const row = list.querySelector(`[data-id="${focusId}"]`);
    if (!row) {
      toast('That post is no longer available.');
      return;
    }
    row.tabIndex = -1;
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: 'center' });
    row.classList.add('feed-ticker-target');
    setTimeout(() => row.classList.remove('feed-ticker-target'), 1600);
    row.click();
  });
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

/* The soft tile each card leads with. A post takes a glyph from its own
   subject when the title names one (the onboarding cards do) and from a
   stable hash of the title otherwise, so a column of posts reads as a
   column of different things instead of one repeated sparkle. The hue
   is part of the same choice. The Feed holds posts only: notifications
   (approvals, project status, digests) live in chat and on the phone. */
const POST_GLYPHS = ['sparkle', 'bulb', 'target', 'folder', 'chat', 'layers',
  'feed', 'monitor'];
const POST_TOPICS = [[/getting started|what's new/i, 'sparkle'], [/idea/i, 'bulb'], [/goal|track|watch/i, 'target'],
  [/\b(library|files?)\b|\bmake\b|\bmade\b/i, 'folder'],
  [/computer|desktop|background/i, 'monitor'], [/chat|talk|discuss/i, 'chat'],
  [/prompt|shape|tone/i, 'settings']];
const POST_TONES = ['primary', 'violet', 'success'];
function titleHash(text) {
  let h = 0;
  for (const ch of String(text)) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return h;
}
function feedGlyph(i) {
  const topic = POST_TOPICS.find(([re]) => re.test(i.title || ''));
  return topic ? topic[1] : POST_GLYPHS[titleHash(i.title) % POST_GLYPHS.length];
}
function feedTone(i) {
  return POST_TONES[titleHash(i.title) % POST_TONES.length];
}
/* "14m ago", "12h ago", "2d ago" for the first week, then "Nov 7" (the year
   only when it is not this one): the reference Feed dates a card by how long
   ago it appeared, and a Feed is read for what is new. The full timestamp
   stays on hover. */
function feedDate(ts) {
  const age = Date.now() / 1000 - (ts || 0);
  if (age >= 0 && age < 7 * 86400) {
    if (age < 60) return 'now';
    if (age < 3600) return `${Math.floor(age / 60)}m ago`;
    if (age < 86400) return `${Math.floor(age / 3600)}h ago`;
    return `${Math.floor(age / 86400)}d ago`;
  }
  const d = new Date((ts || 0) * 1000);
  const opts = { month: 'short', day: 'numeric' };
  if (d.getFullYear() !== new Date().getFullYear()) opts.year = 'numeric';
  return d.toLocaleDateString(undefined, opts);
}

function feedItem(i) {
  const unseen = i.seen_at == null || i.seen_at === undefined;
  const cls = 'feed-row feed-item feed-entry ' +
    (unseen ? 'feed-row--unseen feed-item--unseen feed-row--unread ' +
              'unread is-unread unseen' : 'feed-row--seen is-seen');
  const row = el('div', cls);
  row.dataset.id = String(i.id);
  row.dataset.seen = String(!unseen);
  row.dataset.unseen = String(unseen);
  row.dataset.kind = i.kind;
  /* gh #61 G3/G8: the card leads with a tile, no word chip */
  const tile = el('div', 'feed-tile');
  tile.dataset.icon = feedGlyph(i);
  tile.dataset.tone = feedTone(i);
  tile.appendChild(icon(tile.dataset.icon, { size: 22 }));
  const title = el('div', 'feed-title card__title', i.title);
  /* gh #61: the body is markdown-capable text - the nightly digest
     arrives as LLM prose with paragraph breaks and bullets - and it was
     set through textContent into a div with no white-space rule, so
     every newline collapsed and the row people actually read each
     morning rendered as one run-on wall with literal asterisks. Chat
     already trusts renderMarkdown; the Feed now uses the same renderer. */
  const body = el('div', 'feed-body card__body');
  body.appendChild(renderMarkdown(i.body || ''));
  /* where a researched card's facts came from: the sites, as links */
  const cited = (Array.isArray(i.sources) ? i.sources : [])
    .filter((s) => s && /^https?:\/\//i.test(s.url || ''));
  /* the source page's own picture, as a link preview: it opens the source */
  const pic = cited.find((s) => Number.isInteger(s.image));
  if (pic) {
    const link = el('a', 'feed-image-link');
    link.href = pic.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer nofollow';
    link.onclick = (e) => e.stopPropagation();
    const img = el('img', 'feed-image');
    img.src = `/api/attachments/${pic.image}/raw?inline=1`;
    img.alt = pic.title || '';
    img.loading = 'lazy';
    link.appendChild(img);
    body.appendChild(link);
  }
  if (cited.length) {
    const src = el('div', 'feed-sources', 'Source: ');
    cited.forEach((s, k) => {
      if (k) src.appendChild(document.createTextNode(' \u00b7 '));
      let host = s.url;
      try { host = new URL(s.url).hostname.replace(/^www\./, ''); } catch (e) { /* keep url */ }
      const a = el('a', null, host);
      a.href = s.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer nofollow';
      a.title = s.title || s.url;
      a.onclick = (e) => e.stopPropagation();
      src.appendChild(a);
    });
    body.appendChild(src);
  }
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
  main.append(head, body);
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
  };
  {
    /* gh #61: the card's own flag (only the welcome cards still offer work;
       the writer never does) */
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
    /* A keyboard user's focus sat on the menu item or row just removed:
       keep it in the Feed on the adjacent post's actions button, or the
       active tab if that was the last post. */
    const hadFocus = !!(document.activeElement
      && (row.contains(document.activeElement) || m.contains(document.activeElement)));
    const rows = [...document.querySelectorAll('.feed-row')];
    const idx = rows.indexOf(row);
    const neighbor = rows[idx + 1] || rows[idx - 1] || null;
    m.remove();
    row.remove();
    if (hadFocus) {
      const next = (neighbor && neighbor.querySelector('.feed__more'))
        || document.querySelector('.tab.is-active') || $('#main-content');
      if (next) next.focus({ preventScroll: true });
    }
    toast(message, {
      action: {
        label: 'Undo',
        fn: async () => {
          const fromToast = !!(document.activeElement
            && document.activeElement.closest && document.activeElement.closest('#toasts'));
          try {
            await api(`/api/feed/${i.id}/restore`, { method: 'POST' });
          } catch (e) { /* the poll below is the recovery path */ }
          draw();
          /* Wait for the redrawn row, then return keyboard focus to its
             actions button, scrolling it into view only if the list
             shrink after the delete had left it below the fold. */
          const focusRestored = (attempt = 0) => {
            if (fromToast || document.activeElement === document.body) {
              const btn = document.querySelector(`.feed-row[data-id="${i.id}"] .feed__more`);
              if (btn) {
                btn.focus({ preventScroll: true });
                btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
                return;
              }
            }
            if (attempt < 180) requestAnimationFrame(() => focusRestored(attempt + 1));
          };
          requestAnimationFrame(() => focusRestored());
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
      text: 'Scheduled task — runs in your main chat on its cadence, '
          + 'and its summary reaches your phone; edit or delete it '
          + 'in Settings. Goal — appears in your Goals list. Watch a '
          + 'page — the nightly pass reads it and tells you about '
          + 'material changes in your chat. Just talk — nothing is '
          + 'created; the idea opens a chat turn.' },
    { key: 'kind', label: 'Make it', type: 'select', value: 'chat',
      options: [
        { value: 'chat', label: 'Just talk about it' },
        { value: 'cron', label: 'Scheduled task' },
        { value: 'goal', label: 'Goal' },
        { value: 'watch', label: 'Watch a page' }] },
    { key: 'every', label: 'Every (seconds, or HH:MM daily)',
      value: '86400', showWhen: (v) => v.kind === 'cron' },
    { key: 'url', label: 'Page URL (https://…)', value: '',
      showWhen: (v) => v.kind === 'watch' },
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
      toast('Scheduled — it runs in your main chat');
    } else if (vals.kind === 'goal') {
      toast('Added to your Goals',
        { action: { label: 'Open Goals', fn: () => nav('goals') } });
    } else {
      toast('Watching — changes are told in your chat');
    }
  });
}

/* One source for the Ideas empty-state copy (initial draw and optimistic
   last-card removal must show the same thing). */
const IDEA_EMPTY_TEXT = {
  agent: 'No suggestions right now. Your agent adds one when it spots something worth doing.',
  user: 'No ideas yet — add one above and your agent can help you act on it.',
};

/* Snooze/Dismiss/Delete/Unsnooze remove an idea card optimistically. A
   keyboard user's focus sat on the button in that card, so settle it on
   the adjacent remaining card's same action (next else previous), or the
   Ideas title input when that was the last card; on failure return it to
   the card's own action button after the rollback reinserts the card.
   Removing the last card in a group also reconciles the empty state: a
   placeholder in Suggestions / Your ideas, or dropping the empty Snoozed
   section, and undoes that on rollback. */
function retireIdeaCard(card, btn, action, request, fromCard, group) {
  const hadFocus = !!(fromCard || card.contains(document.activeElement));
  const grid = card.parentElement;
  const next = card.nextElementSibling;
  const sec = group === 'snoozed' ? card.closest('section.section') : null;
  const secParent = sec ? sec.parentNode : null;
  const secNext = sec ? sec.nextElementSibling : null;
  let insertedEmpty = null;
  let removedSection = null;
  const cards = [...grid.children].filter((n) => n.classList && n.classList.contains('card'));
  const idx = cards.indexOf(card);
  const neighbor = cards[idx + 1] || cards[idx - 1] || null;
  const settleEmpty = () => {
    if (grid.querySelector('.card')) return;
    if (group === 'agent' || group === 'user') {
      insertedEmpty = el('div', 'empty--section', IDEA_EMPTY_TEXT[group]);
      grid.appendChild(insertedEmpty);
    }
    if (sec && sec.isConnected) {
      sec.remove();
      removedSection = sec;
    }
  };
  const reveal = (target) => {
    if (!target) return;
    const go = () => {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    };
    /* confirmModal keeps the page inert until its close observer runs:
       wait one microtask so the Delete confirmation's focus can take. */
    if (target.closest('[inert]')) queueMicrotask(go);
    else go();
  };
  return optimistic(() => {
    card.remove();
    settleEmpty();
    if (!hadFocus) return;
    reveal((neighbor && neighbor.querySelector(`button[data-action="${action}"]`))
      || document.querySelector('input[aria-label="Idea title"]'));
  }, request, () => {
    if (insertedEmpty) {
      insertedEmpty.remove();
      insertedEmpty = null;
    }
    if (removedSection && secParent) {
      secParent.insertBefore(removedSection,
        secNext && secNext.parentNode === secParent ? secNext : null);
      removedSection = null;
    }
    if (grid && !card.isConnected) {
      grid.insertBefore(card, next && next.parentElement === grid ? next : null);
    }
    if (hadFocus) reveal(btn);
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
    snooze.onclick = () => retireIdeaCard(card, snooze, 'snooze',
      () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                      body: { state: 'snoozed' } }),
      undefined, 'agent');
    const dismiss = el('button', 'btn btn--sm btn--danger-ghost', 'Dismiss (Never)');
    dismiss.dataset.action = 'dismiss';
    dismiss.onclick = () => {
      /* gh #69: "Never" is an intent, not amnesia — it records the
         dismissal (the suppression input for the nightly writers);
         hard delete stays on the user card's 🗑. */
      retireIdeaCard(card, dismiss, 'dismiss',
        () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                        body: { state: 'dismissed' } }),
        undefined, 'agent');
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
    del.onclick = () => {
      const fromCard = card.contains(document.activeElement);
      confirmModal(`Delete "${i.title}"?`, 'Delete', () => {
        retireIdeaCard(card, del, 'delete',
          () => api(`/api/ideas/${i.id}`, { method: 'DELETE' }), fromCard, 'user');
      }, 'Cancel');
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
  const generation = draw.gen;
  const ideas = await api('/api/ideas');
  if (generation !== draw.gen) return;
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
      IDEA_EMPTY_TEXT.agent));
  }
  agentOpen.forEach((i) => agentGrid.appendChild(ideaCard(i)));
  sec.appendChild(agentGrid);

  const userSec = el('section', 'section');
  userSec.appendChild(el('h2', 'section__title', 'Your ideas'));
  const create = el('div', 'create-row');
  const t = el('input'); t.type = 'text'; t.placeholder = 'New idea…';
  t.setAttribute('aria-label', 'Idea title');
  const details = el('input'); details.type = 'text';
  details.placeholder = 'details (optional)';
  details.setAttribute('aria-label', 'Idea details (optional)');
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  const row = bindAddRow(t, async (v) => {
    if (add.disabled) return;
    const body = details.value.trim();
    add.disabled = t.readOnly = details.readOnly = true;
    try {
      const { id } = await api('/api/ideas', { body: { title: v, body } });
      if (generation !== draw.gen) return;
      userGrid.querySelector('.empty--section')?.remove();
      userGrid.prepend(ideaCard({ id, title: v, body, source: 'user', created_at: Date.now() / 1000 }));
      t.value = details.value = '';
      t.focus();
    } catch (e) {
      toast(String(e.message || e), { error: true });
    } finally {
      add.disabled = t.readOnly = details.readOnly = false;
    }
  });
  add.onclick = row.add;
  create.append(t, details, add, row.hint);
  const userGrid = el('div', 'idea-grid');
  if (!userIdeas.length) {
    userGrid.appendChild(el('div', 'empty--section',
      IDEA_EMPTY_TEXT.user));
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
      uns.onclick = () => retireIdeaCard(card, uns, 'unsnooze',
        () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                        body: { state: 'open' } }),
        undefined, 'snoozed');
      const dismiss = el('button', 'btn btn--sm btn--danger-ghost', 'Dismiss (Never)');
      dismiss.dataset.action = 'dismiss';
      dismiss.onclick = () => retireIdeaCard(card, dismiss, 'dismiss',
        () => api(`/api/ideas/${i.id}`, { method: 'POST',
                                        body: { state: 'dismissed' } }),
        undefined, 'snoozed');
      act.append(uns, dismiss);
      card.appendChild(act);
      snGrid.appendChild(card);
    });
    snSec.appendChild(snGrid);
    sec.appendChild(snSec);
  }

  root.appendChild(sec);
}
