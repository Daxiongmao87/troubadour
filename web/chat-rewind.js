/* Chat rewind in the browser (#259): Edit & resend on the user's own
   messages, Regenerate on finished replies, and the stub that stands in
   for the rows a stored `rewind` event withdrew.

   The server owns the rule and every refusal (agentcore/rewind.py,
   server/engine_rewind.py, docs/chat-rewind.md). This file mirrors the
   span rule for display only: the browser still receives the full log,
   so the withdrawn rows stay readable behind the stub. Nothing here
   stops a turn by itself; Stop is only ever a button the user presses.

   chat.js calls in at fixed points: rewindPlan (history fill),
   rewindDecorate (after a row is inserted), rewindSubmit / rewindRecall /
   rewindCancel (composer) and rewindSync (send-button refresh). */

/* [[from_seq, rewind_seq]] per rewind event, as agentcore/rewind.py
   spans(): a malformed marker withdraws nothing. */
function rewindSpans(evs) {
  const out = [];
  for (const e of evs) {
    if (e.type !== 'rewind') continue;
    const from = Number((e.payload && e.payload.from_seq) || 0);
    if (Number.isInteger(from)) out.push([from, e.seq]);
  }
  return out;
}

function rewindGone(seq, spans) {
  return spans.some(([a, b]) => a < seq && seq < b);
}

/* A message the user typed: not an engine note (cron, nightly) and not
   guidance. The server refuses any other target with 400. */
function rewindTyped(ev) {
  const p = ev.payload || {};
  return ev.type === 'user_message' && (p.source || 'user') === 'user'
    && !p.guidance;
}

/* One pass over the open chat, kept until the event list or the chat
   changes: the rows still in the conversation, the newest summary's
   covers_to (older messages cannot be rewound) and, per reply, the
   message it answers. */
let rewindMemo = null;
function rewindView() {
  const m = rewindMemo;
  if (m && m.n === state.events.length && m.chat === state.chatId) return m;
  const evs = state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
  const spans = rewindSpans(evs);
  const kept = evs.filter((e) => !rewindGone(e.seq, spans));
  const asks = new Map();
  let covers = 0;
  let prev = null;
  for (const e of kept) {
    if (e.type === 'summary') covers = Number((e.payload || {}).covers_to || 0);
    if (e.type === 'assistant_message' && prev && prev.type === 'user_message')
      asks.set(e.seq, prev);
    if (e.type === 'user_message' || e.type === 'assistant_message') prev = e;
  }
  rewindMemo = { n: state.events.length, chat: state.chatId, kept, covers, asks };
  return rewindMemo;
}

function rewindCan(ev, v) {
  return !!ev && rewindTyped(ev) && ev.seq > v.covers;
}

/* How many conversation messages a rewind to `seq` replaces. */
function rewindLater(seq, v, inclusive) {
  return v.kept.filter((e) => (inclusive ? e.seq >= seq : e.seq > seq)
    && (rewindTyped(e) || e.type === 'assistant_message')).length;
}

function rewindCount(n) {
  return n === 1 ? '1 message' : `${n} messages`;
}

/* History fill: withdrawn rows collect into one stub per contiguous
   run, and the rewind row itself draws nothing (the stub is its mark).
   take() answers true when it consumed the event. */
function rewindPlan(evs) {
  const spans = rewindSpans(evs);
  let run = null;
  return {
    take(ev, ins) {
      if (rewindGone(ev.seq, spans)) {
        if (!run) {
          run = rewindStub();
          ins(run.det);
        }
        run.add(ev);
        return true;
      }
      run = null;
      return ev.type === 'rewind';
    },
  };
}

/* The stub is a native disclosure, like the compaction summary row. Its
   rows render on first open, ungrouped, so the main column's exchange
   grouping state is never touched. Cards inside are inert: the server
   answers 409 for a card in a withdrawn range. */
function rewindStub() {
  const det = el('details', 'bubble bubble--rewound');
  const sum = el('summary');
  const body = el('div', 'rewound__body');
  body.setAttribute('role', 'group');
  body.setAttribute('aria-label', 'Replaced messages');
  det.append(sum, body);
  const evs = [];
  let n = 0;
  const label = () => {
    sum.textContent = (n ? rewindCount(n) : 'Earlier activity')
      + ' replaced — side effects were not undone';
  };
  label();
  det.addEventListener('toggle', () => {
    if (!det.open || body.childElementCount) return;
    for (const ev of evs) {
      if (ev.type === 'rewind') continue;
      if (ev.type === 'thinking' && state.showReason === 'off') continue;
      let node = null;
      try { node = renderEvent(ev); } catch (e) {
        console.error('renderEvent failed at seq', ev.seq, e);
        node = el('div', 'bubble bubble--system', 'This message could not be rendered.');
      }
      if (!node) continue;
      node.dataset.eventSeq = ev.seq;
      if (ev.type === 'card') node.inert = true;
      if (ev.type === 'approval_request') {
        node.inert = true;
        /* Keep the decision chip a settled card shows; drop only live controls. */
        node.querySelectorAll('.approval__actions button, .approval__actions input')
          .forEach((c) => c.remove());
      }
      body.appendChild(node);
    }
  });
  return {
    det,
    add(ev) {
      evs.push(ev);
      if (rewindTyped(ev) || ev.type === 'assistant_message') {
        n += 1;
        label();
      }
    },
  };
}

function rewindQuote(text) {
  const t = String(text || '').replace(/\s+/g, ' ').trim();
  return t.length > 40 ? t.slice(0, 40) + '…' : (t || 'attachment only');
}

function rewindBtn(text, name, target, onclick) {
  const b = el('button', 'btn btn--sm btn--ghost rwbtn', text);   /* styled like Copy, never matched as Copy */
  b.type = 'button';
  b.dataset.rw = target;   /* the user message a press would rewind to */
  b.setAttribute('aria-label', `${text}: “${name}”`);
  b.onclick = onclick;
  return b;
}

/* Called for every row the main column inserts (fill and live). Adds
   the controls next to Copy and hands focus on after a Regenerate. */
function rewindDecorate(ev, node) {
  rewindFocusStep(ev, node);
  if (ev.type === 'summary') {
    /* A compaction that lands live summarises rows already painted: the
       server now refuses those targets, so their controls go. */
    const covers = Number((ev.payload || {}).covers_to || 0);
    document.querySelectorAll('.chat__inner .rwbtn').forEach((b) => {
      if (Number(b.dataset.rw) <= covers) b.remove();
    });
    return;
  }
  if (ev.type !== 'user_message' && ev.type !== 'assistant_message') return;
  const meta = node.querySelector(':scope > .b__meta');
  if (!meta) return;
  const v = rewindView();
  if (ev.type === 'user_message') {
    if (!rewindCan(ev, v)) return;
    meta.appendChild(rewindBtn('Edit & resend', rewindQuote(ev.payload.text),
      ev.seq, () => rewindStartEdit(ev)));
    return;
  }
  const ask = v.asks.get(ev.seq);
  if (!rewindCan(ask, v)) return;
  meta.appendChild(rewindBtn('Regenerate', rewindQuote(stripNotify(ev.payload.text)),
    ask.seq, () => rewindRegen(ev, ask)));   /* straight to mode=regen, as the ticket says */
}

/* Regenerate repaints the column, so focus would fall to the page.
   It rests on the kept question until the turn's outcome arrives, then
   moves to that row, unless the user has put focus somewhere else. */
function rewindFocusStep(ev, node) {
  const f = state.rewindFocus;
  if (!f || f.chat !== state.chatId) return;
  const a = document.activeElement;
  const free = !a || a === document.body || !!a.closest?.('.chat__inner');
  const outcome = ev.seq > f.since
    && (ev.type === 'assistant_message' || ev.type === 'error' || ev.type === 'interrupted');
  if (!outcome && ev.seq !== f.to) return;
  if (outcome) state.rewindFocus = null;
  if (!free) return;
  node.tabIndex = -1;
  node.focus({ preventScroll: true });
}

async function rewindPost(body) {
  const chat = state.chatId;
  rewindNote(null);
  try {
    return await api('/api/chats/' + chat + '/rewind', { body });
  } catch (e) {
    /* A refusal belongs to the chat it was sent from: after a switch it
       is dropped, never shown (or acted on) in the chat now on screen. */
    if (chat === state.chatId) rewindNote(e, chat);
    return null;
  }
}

async function rewindRegen(ev, ask) {
  const v = rewindView();
  const chat = state.chatId;
  const since = v.kept.length ? v.kept[v.kept.length - 1].seq : 0;
  /* One Regenerate at a time: a second click before the busy frame
     arrives would only be refused as "still working". Focus is armed
     before the POST so frames that beat the response are not missed. */
  if (state.rewindRegen === chat) return;
  state.rewindRegen = chat;
  state.rewindFocus = { chat, to: ask.seq, since };
  const r = await rewindPost({ to_seq: ask.seq, mode: 'regen' });
  if (state.rewindRegen === chat) state.rewindRegen = null;
  if (!r && state.rewindFocus && state.rewindFocus.chat === chat) state.rewindFocus = null;
}

/* The inline message for a refused rewind. It sits above the composer,
   which is always on screen. A running turn is never stopped for the
   user: the note offers Stop, and only pressing it stops. */
function rewindNote(err, chat) {
  document.querySelectorAll('.rw-note').forEach((n) => n.remove());
  const host = $('.composer__inner');
  if (!err || !host) return;
  const raw = String(err.message || err);
  const running = err.status === 409 && /running|waiting/.test(raw);
  const text = running
    ? 'Not sent: the agent is still working on a turn, or messages are waiting. '
      + 'Stop the turn, then try again.'
    : err.status === 409 && /paused/.test(raw)
      ? 'Not sent: the agent is paused. Resume it, then try again.'
      : err.status === 409 && /summarised/.test(raw)
        ? 'Not sent: that message is already part of the summarised history and cannot be changed.'
        : 'Not sent: ' + raw;
  const note = el('div', 'rw-note');
  note.setAttribute('role', 'alert');
  note.appendChild(el('span', 'rw-note__text', text));
  if (running) {
    const stop = el('button', 'btn btn--sm btn--ghost', 'Stop the turn');
    stop.type = 'button';
    stop.onclick = async () => {
      try {
        const r = await api('/api/chats/' + chat + '/stop', { method: 'POST' });
        toast(r && r.stopped ? 'stopping the turn' : 'nothing was running');
        if (!r?.stopped) await loadChats();
      } catch (e) { toast(String(e.message || e), { error: true }); }
      note.remove();
      state.composer?.ta.focus({ preventScroll: true });
    };
    note.appendChild(stop);
  }
  const x = el('button', 'btn btn--sm btn--ghost', 'Dismiss');
  x.type = 'button';
  x.onclick = () => { note.remove(); state.composer?.ta.focus({ preventScroll: true }); };
  note.appendChild(x);
  host.prepend(note);
}

/* Edit & resend: the message's text and attachments go into the
   composer, a banner says what sending will replace, and the draft that
   was there is kept so Cancel (or Esc) puts it back. */
function rewindStartEdit(ev) {
  const c = state.composer;
  if (!c || !c.ta.isConnected || c.ta.readOnly) return false;
  const old = rewindEditing();
  const draft = old ? old.draft : { text: c.ta.value, atts: c.pending.slice() };
  rewindNote(null);
  document.querySelectorAll('.rw-edit').forEach((n) => n.remove());
  const later = rewindLater(ev.seq, rewindView(), false);
  const bar = el('div', 'rw-edit');
  bar.setAttribute('role', 'status');
  const text = el('span', 'rw-edit__text', later
    ? `Editing an earlier message. Sending replaces it and the ${rewindCount(later)} after it. `
      + 'What those turns did is not undone.'
    : 'Editing your last message. Sending replaces it. What the agent already did is not undone.');
  /* The warning is the composer's description while the edit is open, so
     a screen reader reads it with the field focus moves to (WCAG 4.1.3
     covers the status role; focus moving away can cut that off). */
  text.id = 'rw-edit-text';
  bar.appendChild(text);
  const cancel = el('button', 'btn btn--sm btn--ghost', 'Cancel edit');
  cancel.type = 'button';
  cancel.onclick = () => rewindCancel();
  bar.appendChild(cancel);
  $('.composer__inner').prepend(bar);
  state.rewindEdit = { chat: state.chatId, seq: ev.seq, draft, sending: false };
  const p = ev.payload || {};
  c.pending.length = 0;
  for (const a of (Array.isArray(p.attachments) ? p.attachments : []))
    if (a && a.id != null) c.pending.push({ id: a.id, name: a.name || 'file' });
  c.renderTray();
  c.ta.value = p.text || '';
  c.ta.dispatchEvent(new Event('input'));
  c.ta.setAttribute('aria-describedby', text.id);
  c.ta.focus({ preventScroll: true });
  c.ta.setSelectionRange(c.ta.value.length, c.ta.value.length);
  return true;
}

/* The open edit, or null. An edit whose composer was rebuilt (chat
   switch, redraw) is over: its banner went with the old composer, and
   its seq must never be sent to another chat. */
function rewindEditing() {
  const ed = state.rewindEdit;
  if (ed && (ed.chat !== state.chatId || !$('.rw-edit'))) state.rewindEdit = null;
  return state.rewindEdit || null;
}

function rewindEndEdit() {
  state.rewindEdit = null;
  const ta = state.composer && state.composer.ta;
  if (ta && ta.getAttribute('aria-describedby') === 'rw-edit-text') ta.removeAttribute('aria-describedby');
  document.querySelectorAll('.rw-edit').forEach((n) => n.remove());
}

function rewindCancel() {
  const ed = rewindEditing();
  const c = state.composer;
  if (!ed) return false;
  if (ed.sending) return true;   /* the send is in flight: Esc and Cancel wait for its answer */
  rewindEndEdit();
  if (!c || !c.ta.isConnected) return true;
  c.pending.length = 0;
  c.pending.push(...ed.draft.atts);
  c.renderTray();
  c.ta.value = ed.draft.text;
  c.ta.dispatchEvent(new Event('input'));
  c.ta.focus({ preventScroll: true });
  return true;
}

/* The composer's send while an edit is open. true: sent, clear the
   composer. false: nothing was sent and the text stays where it is. */
async function rewindSubmit(text, atts) {
  const ed = rewindEditing();
  if (!ed || ed.sending) return false;
  ed.sending = true;
  const ta = state.composer && state.composer.ta;
  if (ta) ta.readOnly = true;    /* nothing typed during the send can be wiped by its answer */
  const r = await rewindPost({ to_seq: ed.seq, mode: 'edit', text,
                               attachments: atts.map((a) => a.id) });
  ed.sending = false;
  if (ta) ta.readOnly = false;
  if (!r) return false;
  if (state.rewindEdit === ed) rewindEndEdit();
  return true;
}

/* Up arrow on an empty composer: the last message the user typed comes
   back as an edit. chat.js has already ruled out IME composition and a
   draft; this rules out an open edit, queued messages and an open menu
   or dialog. */
function rewindRecall() {
  if (rewindEditing() || state.queued.length) return false;
  if (document.querySelector('.menu, .overlay')) return false;
  const v = rewindView();
  for (let i = v.kept.length - 1; i >= 0; i -= 1) {
    if (!rewindTyped(v.kept[i])) continue;
    return rewindCan(v.kept[i], v) ? rewindStartEdit(v.kept[i]) : false;
  }
  return false;
}

/* The server refuses every rewind while a turn runs, so the controls
   are taken out (display: none) for that time. Called on every
   send-button refresh with the chat section, which is not in the page
   yet the first time. */
function rewindSync(chat) {
  chat.classList.toggle('chat--busy', !!state.busy[state.chatId]);
}
