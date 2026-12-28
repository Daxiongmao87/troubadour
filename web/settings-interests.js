/* The Interests group of Settings, split out of views.js along the same seam
   as settings-scheduled.js and settings-events.js: index.html loads this file,
   and settings.js loads it on demand when a cached index.html predates the
   split. Keyboard focus survives every list change here: each action restores
   focus only when focus was lost to the page itself or never left the section,
   so a delayed response never steals focus the user moved elsewhere. */

// Show inferred interests with links to the conversations that support them.
/* How an interest reads in the list: the kind in words, and what makes a
   dormant one dormant. */
const INTEREST_KIND = { interest: 'Interest', open_question: 'Open question',
  watch: 'Watching' };
const INTEREST_SHOWN = 6;

/* A row's Remove button by its stable aria-label prefix: the evidence quote
   buttons nested under the row's main column never match. */
function interestRemove(row) {
  return row ? row.querySelector('button[aria-label^="Remove interest"]') : null;
}

/* The next or previous VISIBLE row: hidden rows are not focus targets. */
function interestSibling(row, step) {
  let node = step > 0 ? row.nextElementSibling : row.previousElementSibling;
  while (node && (!node.classList.contains('interest-row') || node.hidden)) {
    node = step > 0 ? node.nextElementSibling : node.previousElementSibling;
  }
  return node;
}

/* Restore focus after a list change, but only when focus sits on the body
   (the blur a disabled control causes) or never left the section: a delayed
   response must not steal focus the user moved elsewhere. */
function restoreInterestFocus(group, target) {
  const active = document.activeElement;
  if (active !== document.body && !group.contains(active)) return;
  if (target && target.isConnected) focusAndReveal(target);
}

/* The Interests group of Settings. One row per topic: the topic as the
   row's text, a meta line (kind, state, when it last came up), the
   evidence folded away under "From N messages" as quoted lines you can
   click through to, and Remove. A long list shows the newest few first. */
async function drawInterests(group) {
  /* settings.js put the heading and lede in this group before calling, so
     this function owns one container inside it and a redraw clears only
     that - which also drops a stale Show-all button instead of orphaning
     it beside the rebuilt list. */
  let box = null;
  for (const child of group.children) {
    if (child.classList && child.classList.contains('interests-body')) { box = child; break; }
  }
  if (!box) {
    box = el('div', 'interests-body');
    group.appendChild(box);
  }
  box.replaceChildren();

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
      restoreInterestFocus(group, addInput);
      return;
    }
    await drawInterests(group);
    restoreInterestFocus(group, document.getElementById(addId));
  };
  box.appendChild(addForm);
  const list = el('div', 'interest-list');
  box.appendChild(list);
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
        /* capture the adjacent VISIBLE rows' Remove buttons before the
           await: they survive this row's removal, and hidden rows are not
           valid focus targets. */
        const next = interestRemove(interestSibling(item, 1));
        const prev = interestRemove(interestSibling(item, -1));
        remove.disabled = true;
        try {
          await api(`/api/interests/${row.id}`, { method: 'DELETE' });
          item.remove();
          if (!list.querySelector('.interest-row')) list.prepend(empty());
          restoreInterestFocus(group, next || prev
            || document.getElementById(addId));
        } catch (error) {
          remove.disabled = false;
          toast(error.message, { error: true });
          restoreInterestFocus(group, remove);
        }
      };
      item.appendChild(remove);
      list.appendChild(item);
    });
    if (rows.length > INTEREST_SHOWN) {
      const all = el('button', 'btn btn--sm btn--ghost interest-list__all',
        `Show all ${rows.length}`);
      all.onclick = () => {
        const first = list.querySelector('.interest-row[hidden]');
        list.querySelectorAll('.interest-row[hidden]').forEach((r) => { r.hidden = false; });
        all.remove();
        /* land on the first revealed row's control, visible and unobscured;
           synchronous, so there is no window in which focus could move. */
        focusAndReveal((first && (first.querySelector('summary')
          || interestRemove(first))) || document.getElementById(addId));
      };
      box.appendChild(all);
    }
  } catch (error) {
    list.appendChild(el('p', 'field__hint', error.message));
  }
}
