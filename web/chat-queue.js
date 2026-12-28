/* Troubadour SPA - The chat send path: pending rows, the bounded send, queued-message
   recall and the offline outbox. Split from chat.js, which loads first. */
'use strict';

/* gh #24: messages sent while a turn runs wait as pending rows below
   the live output. Rows mirror engine state: a queued frame adds one;
   cancel (unqueued) or the drain echo (user_message carrying qid)
   removes it; drawChat refetches the snapshot so a reload matches. */
function queueSet(ev) {
  if (!state.chatId || ev.chat_id !== state.chatId) return;
  const p = ev.payload || {};
  state.queued = state.queued.filter((i) => i.qid !== p.qid);
  state.queued.push({ qid: p.qid, text: p.text,
                      attachments: p.attachments || [],
                      chat: ev.chat_id });
  renderQueued();
}

function queueDel(qid) {
  const n = state.queued.length;
  state.queued = state.queued.filter((i) => i.qid !== qid);
  if (state.queued.length !== n) renderQueued();
}

/* gh #114: while history is loading (fetch paused) or filling, the echo
   must not retire the local row — the bubble is not painted yet. The
   history paint owns the transition and queueSettled retires the row in
   the same frame its bubble lands. */
function queueEcho(qid) {
  if (handleEvent.pause || filling) return;
  queueDel(qid);
}

/* gh #114: a persisted user_message carrying the client qid is now on
   screen; drop its pending row so the message is painted once. */
function queueSettled() {
  if (!state.queued.length) return;
  const ids = new Set();
  for (const ev of state.events) {
    if (ev.chat_id === state.chatId && ev.type === 'user_message'
        && ev.payload && ev.payload.qid != null) ids.add(ev.payload.qid);
  }
  if (!ids.size) return;
  state.queued = state.queued.filter((i) => !ids.has(i.qid));
}

/* gh #74: the local pending row. The frame carries a client qid so the
   echo — the direct user_message or the busy queued frame — retires
   this exact row; if neither lands inside the window, the row says
   failed and offers Retry instead of letting the message evaporate. */
const SEND_TIMEOUT_MS = 8000;
function sendFrame(text, atts, again) {
  if (!state.ws || state.ws.readyState !== 1) return false;
  /* #251: Retry re-sends the SAME qid, so a message the server already
     holds (only its echo was late) is never run twice. */
  const qid = again || Date.now() * 100 + Math.floor(Math.random() * 100);
  const frame = { type: 'user_message', text, qid };
  if (atts.length) frame.attachments = atts.map((a) => a.id);
  state.ws.send(JSON.stringify(frame));
  state.queued.push({ qid, text, attachments: atts.slice(),
                      sending: true, chat: state.chatId });
  renderQueued();
  setTimeout(() => {
    const it = state.queued.find((x) => x.qid === qid);
    if (it && it.sending) {
      it.sending = false;
      it.failed = true;
      renderQueued();
    }
  }, SEND_TIMEOUT_MS);
  return true;
}

/* gh #74: the bounded form of the old 6×300 ms blind retry — the send
   fires the moment the fresh socket actually opens. */
function waitSocket(ms) {
  return new Promise((res) => {
    const t0 = Date.now();
    const iv = setInterval(() => {
      if (state.ws && state.ws.readyState === 1) {
        clearInterval(iv); res(true);
      } else if (Date.now() - t0 > ms) {
        clearInterval(iv); res(false);
      }
    }, 100);
  });
}

const recallingQids = new Set();
let pendingQueueFocus = null;

function rememberQueueCancelFocus(qid, origin) {
  if (!origin || !(document.activeElement === origin || origin.contains(document.activeElement))) return;
  const mine = state.queued.filter((x) => !x.chat || x.chat === state.chatId);
  const idx = mine.findIndex((x) => String(x.qid) === String(qid));
  const targets = [mine[idx + 1]?.qid, mine[idx - 1]?.qid]
    .filter((v) => v != null).map(String);
  pendingQueueFocus = { chatId: state.chatId, removedQid: String(qid), targets };
}

async function recallQueuedItem(item) {
  if (!item || item.sending || recallingQids.has(item.qid)) return;
  const chatId = item.chat || state.chatId;
  if (item.offline) {
    outboxDrop(item.qid);
    state.recallToComposer?.(item.text, item.attachments || []);
    return;
  }
  if (item.failed) {
    state.queued = state.queued.filter((x) => x !== item);
    renderQueued();
    state.recallToComposer?.(item.text, item.attachments || []);
    return;
  }
  recallingQids.add(item.qid);
  try {
    await api(`/api/chats/${chatId}/queue/${item.qid}`, { method: 'DELETE' });
    state.queued = state.queued.filter((x) => x.qid !== item.qid);
    renderQueued();
    state.recallToComposer?.(item.text, item.attachments || []);
  } catch (e) {
    if (/not queued/.test(e.message)) toast('That message was already sent');
    else toast(e.message, { error: true });
  } finally {
    recallingQids.delete(item.qid);
  }
}

/* #240: a failed row says "no confirmation yet" while the socket is open
   and "not delivered" while it is closed; core.js repaints on open/close. */
function repaintFailed() {
  if (state.queued.some((x) => x.failed)) renderQueued();
}

function renderQueued() {
  const inner = $('.chat__inner');
  if (!inner) return;
  const activeEl = document.activeElement;
  const activeRow = activeEl && inner.contains(activeEl) ? activeEl.closest('.queued-row') : null;
  const savedFocus = activeRow && activeEl.dataset?.act
    ? { qid: activeRow.dataset.qid, act: activeEl.dataset.act } : null;
  inner.querySelectorAll('.queued-row').forEach((n) => n.remove());
  /* gh #74: a row that lands below the fold is a message the user
     cannot see they sent. Chase the bottom only when the view was
     already pinned there; a scrolled-up reader keeps their place. */
  const sc = $('.content');
  const pinned = !!sc
    && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 80;
  const act = (path, method) => api(path, { method }).catch((e) => {
    if (!/not queued/.test(e.message)) toast(e.message, { error: true });
  });
  for (const item of state.queued) {
    /* gh #74: unsent local rows ride across chat switches inside the
       module-level list; only the owning chat paints them. */
    if (item.chat && item.chat !== state.chatId) continue;
    const cls = 'queued-row'
      + (item.offline ? ' queued-row--offline' : '')
      + (item.sending ? ' queued-row--sending' : '')
      + (item.failed ? ' queued-row--failed' : '');
    const row = el('div', cls);
    row.dataset.qid = String(item.qid);
    row.append(el('div', 'queued-row__text', item.text));
    /* gh #45: the queued frame carries attachment rows; the pending
       row names them so a mid-turn send shows what rides with it. */
    if (item.attachments && item.attachments.length) {
      row.append(el('div', 'queued-row__atts',
        item.attachments.map((a) => a.name).join(', ')));
    }
    const acts = el('div', 'queued-row__acts');
    if (item.offline) {
      acts.append(el('span', 'queued-row__meta', 'waiting for a connection'));
      const drop = el('button', 'queued-row__btn', '✕');
      drop.type = 'button';
      drop.dataset.act = 'cancel';
      drop.title = 'Cancel waiting message';
      drop.setAttribute('aria-label', 'Cancel waiting message');
      drop.onclick = () => {
        rememberQueueCancelFocus(item.qid, row);
        outboxDrop(item.qid);
      };
      acts.append(drop);
    } else if (item.sending) {
      acts.append(el('span', 'queued-row__meta', 'sending…'));
    } else if (item.failed) {
      /* gh #74: the 8 s timer only means no echo yet. With the socket
         open the server may still have the message (Retry is safe: the
         qid makes the re-send idempotent, #251), so do not claim it was
         not delivered; a closed socket really is undelivered. */
      const open = state.ws && state.ws.readyState === 1;
      acts.append(el('span', 'queued-row__meta',
        open ? 'no confirmation yet' : 'not delivered'));
      const retry = el('button', 'queued-row__btn', 'Retry');
      retry.type = 'button';
      retry.dataset.act = 'retry';
      retry.title = 'Send this message again';
      retry.onclick = () => {
        state.queued = state.queued.filter((x) => x !== item);
        if (!sendFrame(item.text, item.attachments || [], item.qid)) {
          state.queued.push(item);
          setConn('reconnecting…');
          toast('still offline — the message waits here',
            { error: true });
          renderQueued();
        }
      };
      const drop = el('button', 'queued-row__btn', '✕');
      drop.type = 'button';
      drop.dataset.act = 'cancel';
      drop.title = 'Drop undelivered message';
      drop.setAttribute('aria-label', 'Drop undelivered message');
      drop.onclick = () => {
        rememberQueueCancelFocus(item.qid, row);
        state.queued = state.queued.filter((x) => x !== item);
        renderQueued();
      };
      acts.append(retry, drop);
    } else {
      const edit = el('button', 'queued-row__btn', 'Edit');
      edit.type = 'button';
      edit.dataset.act = 'edit';
      edit.title = 'Move this queued message back to the composer';
      edit.onclick = () => recallQueuedItem(item);
      const send = el('button', 'queued-row__btn', 'Send now');
      send.type = 'button';
      send.dataset.act = 'force';
      send.title = 'Stop this turn and send it next';
      send.onclick = () => act(
        `/api/chats/${state.chatId}/queue/${item.qid}/force`, 'POST');
      const kill = el('button', 'queued-row__btn', '✕');
      kill.type = 'button';
      kill.dataset.act = 'cancel';
      kill.title = 'Cancel queued message';
      kill.setAttribute('aria-label', 'Cancel queued message');
      kill.onclick = () => {
        rememberQueueCancelFocus(item.qid, row);
        act(`/api/chats/${state.chatId}/queue/${item.qid}`, 'DELETE');
      };
      acts.append(edit, send, kill);
    }
    row.append(acts);
    inner.appendChild(row);
  }
  const hasRemoved = pendingQueueFocus && pendingQueueFocus.chatId === state.chatId
    && !state.queued.some((x) => (!x.chat || x.chat === state.chatId)
      && String(x.qid) === pendingQueueFocus.removedQid);
  if (hasRemoved) {
    const pf = pendingQueueFocus;
    pendingQueueFocus = null;
    if (document.activeElement === document.body || !inner.contains(document.activeElement)) {
      let next = null;
      for (const tid of pf.targets) {
        const r = inner.querySelector(`.queued-row[data-qid="${tid}"]`);
        if (r) { next = r.querySelector('[data-act="cancel"]') || r.querySelector('.queued-row__btn'); break; }
      }
      if (!next) next = inner.querySelector('.queued-row .queued-row__btn') || $('.composer__ta');
      if (next) next.focus({ preventScroll: true });
    }
  } else if (savedFocus && document.activeElement === document.body) {
    const same = inner.querySelector(`.queued-row[data-qid="${savedFocus.qid}"]`);
    const next = (same && (same.querySelector(`[data-act="${savedFocus.act}"]`) || same.querySelector('.queued-row__btn')))
      || inner.querySelector('.queued-row .queued-row__btn') || $('.composer__ta');
    if (next) next.focus({ preventScroll: true });
  }
  if (pinned && sc) sc.scrollTop = sc.scrollHeight;
}

/* The outbox: messages written with no connection. They live in
   localStorage (so a reload or a closed app keeps them), belong to the
   account that wrote them (by email: /api/me carries no id), show as "waiting for a connection" rows, and
   are sent in order the moment a socket opens -- the open chat's over its
   own socket, any other chat's over a short side socket. An item leaves
   storage before it is sent and returns if the send cannot happen, so a
   crash mid-flush can lose the send attempt, never duplicate it. */
function outboxRead() {
  try { return JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]'); }
  catch (e) { return []; }
}

function outboxWrite(list) {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(list)); }
  catch (e) { /* storage full or private mode: the rows stay in memory */ }
}

function outboxAdd(chat, text, atts) {
  outboxWrite([...outboxRead(), {
    oid: Date.now() * 100 + Math.floor(Math.random() * 100), chat, text,
    attachments: (atts || []).map((a) => ({ id: a.id, name: a.name })),
    who: state.user && state.user.email }]);
  outboxPaint();
}

function outboxDrop(oid) {
  outboxWrite(outboxRead().filter((o) => o.oid !== oid));
  outboxPaint();
}

function outboxPaint() {
  state.queued = state.queued.filter((x) => !x.offline);
  const who = state.user && state.user.email;
  for (const o of outboxRead()) {
    if (!who || o.who !== who) continue;
    state.queued.push({ qid: o.oid, text: o.text, chat: o.chat,
      attachments: o.attachments || [], offline: true });
  }
  renderQueued();
}

function outboxFrame(o) {
  const f = { type: 'user_message', text: o.text };
  if (o.attachments && o.attachments.length) {
    f.attachments = o.attachments.map((a) => a.id);
  }
  return f;
}

/* Send one other chat's waiting messages over a socket of its own; after=
   the far future, so the server replays nothing back. */
function outboxSide(chat, items) {
  return new Promise((resolve) => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    let ws;
    try {
      ws = new WebSocket(`${proto}://${location.host}/ws/chat/${chat}`
        + `?after=${Number.MAX_SAFE_INTEGER}`);
    } catch (e) { resolve(false); return; }
    let settled = false;
    const end = (ok) => { if (!settled) { settled = true; resolve(ok); } };
    const timer = setTimeout(() => { end(false); try { ws.close(); } catch (e) { /* gone */ } }, 8000);
    ws.onopen = () => {
      clearTimeout(timer);
      items.forEach((o) => ws.send(JSON.stringify(outboxFrame(o))));
      end(true);
      setTimeout(() => ws.close(), 1500);
    };
    ws.onerror = () => { clearTimeout(timer); end(false); };
  });
}

let outboxBusy = false;
async function outboxFlush() {
  if (outboxBusy || !state.user) return;
  const all = outboxRead();
  const mine = all.filter((o) => o.who === state.user.email);
  if (!mine.length) return;
  outboxBusy = true;
  outboxWrite(all.filter((o) => o.who !== state.user.email));
  const back = [];
  try {
    const chats = [...new Set(mine.map((o) => o.chat))];
    for (const chat of chats) {
      const items = mine.filter((o) => o.chat === chat);
      if (chat === state.chatId && state.ws && state.ws.readyState === 1) {
        for (const o of items) {
          if (!sendFrame(o.text, o.attachments || [])) back.push(o);
        }
      } else if (!(await outboxSide(chat, items))) {
        back.push(...items);
      }
    }
  } finally {
    if (back.length) outboxWrite([...outboxRead(), ...back]);
    outboxBusy = false;
    outboxPaint();
  }
}
