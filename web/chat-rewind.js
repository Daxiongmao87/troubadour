/* Legacy stored rewinds in the browser (#313): the Edit & resend and
   Regenerate controls and their POST /api/chats/{id}/rewind creation path
   are gone — editing or regenerating message text does not undo what a
   turn did. What stays is read-side only: a `rewind` event stored by the
   old controls still withdraws its range, behind a stub, and Up arrow
   still recalls the last message the user typed into the composer as a
   plain new message (no withdrawal).

   The span rule mirrors agentcore/rewind.py for display only: the
   browser still receives the full log, so the withdrawn rows stay
   readable behind the stub. chat.js calls in at fixed points:
   rewindPlan (history fill) and recallLastTyped (composer). */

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
   guidance. */
function rewindTyped(ev) {
  const p = ev.payload || {};
  return ev.type === 'user_message' && (p.source || 'user') === 'user'
    && !p.guidance;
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

/* Up arrow on an empty composer: the last message the user typed (not
   withdrawn by a legacy rewind) comes back in the composer, with its
   attachments, as an ordinary new message. chat.js has already ruled
   out IME composition, a draft and a queued message; this rules out an
   open menu or dialog. */
function recallLastTyped() {
  if (state.queued.length) return false;
  if (document.querySelector('.menu, .overlay')) return false;
  if (typeof state.recallToComposer !== 'function') return false;
  const evs = state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => b.seq - a.seq);
  const spans = rewindSpans(evs);
  for (const ev of evs) {
    if (!rewindTyped(ev) || rewindGone(ev.seq, spans)) continue;
    state.recallToComposer(ev.payload.text || '', ev.payload.attachments || []);
    return true;
  }
  return false;
}
