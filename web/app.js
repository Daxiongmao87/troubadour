/* Troubadour SPA — vanilla JS, no build step, no CDN deps.
   Talks to the REST + WS contract (see SPEC.md). Data is rendered with
   textContent only; never innerHTML with server data. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const state = {
  user: null, chats: [], chatId: null, ws: null, view: 'chat', busy: {},
  events: [], theme: localStorage.getItem('tb-theme') || 'light',
  paneOpen: localStorage.getItem('tb-pane') === '1',
  takeover: false, sandboxStatus: 'missing', memName: 'MEMORY',
};

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { t.hidden = true; }, 3500);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || (opts.body ? 'POST' : 'GET'),
    credentials: 'same-origin',
    headers: opts.body ? { 'Content-Type': 'application/json' } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let d = '';
    try { d = (await res.json()).detail || ''; } catch (e) { /* keep */ }
    if (res.status === 401) { state.user = null; renderAuth(); throw new Error(d || 'not signed in'); }
    throw new Error(`${res.status} ${d}`);
  }
  return res.status === 204 ? null : res.json();
}

/* ---------------- auth ---------------- */

function renderAuth() {
  disconnectWs();
  const app = $('#app');
  app.textContent = '';
  let mode = 'login';
  const draw = () => {
    app.textContent = '';
    const wrap = el('div', 'auth');
    const card = el('div', 'auth__card');
    const head = el('div', 'auth__head');
    head.appendChild(el('span', 'wordmark', 'T'));
    head.appendChild(el('h1', null, mode === 'login' ? 'Sign in' : 'Create account'));
    head.appendChild(el('p', 'auth__sub', 'Your personal agent sandbox'));
    card.appendChild(head);
    const email = el('input'); email.type = 'email'; email.placeholder = 'email';
    const pass = el('input'); pass.type = 'password'; pass.placeholder = 'password';
    const g1 = el('div', 'auth__group'); g1.appendChild(email); card.appendChild(g1);
    const g2 = el('div', 'auth__group'); g2.appendChild(pass); card.appendChild(g2);
    const actions = el('div', 'auth__actions');
    const btn = el('button', 'btn btn--primary', mode === 'login' ? 'Sign in' : 'Sign up');
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api(`/api/${mode}`, { body: { email: email.value, password: pass.value } });
        state.user = await api('/api/me');
        renderShell();
      } catch (e) { toast(String(e.message || e)); }
      btn.disabled = false;
    };
    actions.appendChild(btn);
    card.appendChild(actions);
    const toggle = el('p', 'auth__toggle');
    toggle.appendChild(document.createTextNode(mode === 'login' ? 'No account? ' : 'Have one? '));
    const link = el('a', null, mode === 'login' ? 'Sign up' : 'Sign in');
    link.onclick = () => { mode = mode === 'login' ? 'register' : 'login'; draw(); };
    toggle.appendChild(link);
    card.appendChild(toggle);
    wrap.appendChild(card);
    app.appendChild(wrap);
  };
  draw();
}

/* ---------------- websockets ---------------- */

function disconnectWs() {
  if (state.ws) { state.ws.onclose = null; state.ws.close(); state.ws = null; }
}

function connectWs() {
  disconnectWs();
  if (!state.chatId) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/chat/${state.chatId}`);
  state.ws = ws;
  ws.onmessage = (ev) => handleEvent(JSON.parse(ev.data));
  ws.onclose = () => { if (state.chatId) setTimeout(connectWs, 2000); };
}

function handleEvent(ev) {
  const key = `${ev.chat_id}:${ev.seq}`;
  if (handleEvent.seen.has(key)) return;
  handleEvent.seen.add(key);
  state.events.push(ev);
  if (ev.type === 'user_message') state.busy[ev.chat_id] = true;
  if (ev.type === 'assistant_message' || ev.type === 'error') state.busy[ev.chat_id] = false;
  state.refreshSend?.();
  if (ev.chat_id === state.chatId && state.view === 'chat') renderChat();
  if (ev.type === 'user_message' && ev.chat_id === state.chatId) {
    const c = state.chats.find((x) => x.id === state.chatId);
    if (c && c.title === 'New chat') loadChats();
  }
  if (ev.type === 'status' || ev.type === 'error') setStatus(ev.type, ev.payload?.text || '');
}
handleEvent.seen = new Set();

function setStatus(kind, text) {
  const s = $('.avatar__status');
  if (s) { s.textContent = text || (kind === 'status' ? 'working…' : 'error'); }
}

/* ---------------- shell ---------------- */

const TABS = ['chat', 'feed', 'ideas', 'goals', 'library', 'approvals'];

async function renderShell() {
  const app = $('#app');
  app.textContent = '';
  const shell = el('div', 'app-shell');
  /* sidebar */
  const side = el('aside', 'sidebar');
  const sHead = el('div', 'sidebar__head');
  sHead.appendChild(el('span', 'wordmark', 'T'));
  const newBtn = el('button', 'sidebar__new', '＋ New chat');
  newBtn.onclick = async () => {
    const c = await api('/api/chats', { body: { title: 'New chat' } });
    await loadChats(); state.chatId = c.id; state.view = 'chat'; connectWs(); draw();
  };
  sHead.appendChild(newBtn);
  side.appendChild(sHead);
  const list = el('nav', 'sidebar__list');
  side.appendChild(list);
  const foot = el('div', 'sidebar__foot');
  const setBtn = el('button', null, '⚙ Settings');
  setBtn.onclick = () => { state.view = 'settings'; draw(); };
  const outBtn = el('button', null, '⎋ Sign out');
  outBtn.onclick = async () => { await api('/api/logout', { method: 'POST' }); renderAuth(); };
  foot.append(setBtn, outBtn);
  side.appendChild(foot);
  /* main */
  const main = el('main', 'main');
  const header = el('header', 'header');
  const burger = el('button', 'hamburger', '☰');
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
  TABS.forEach((t) => {
    const b = el('button', 'tab', t[0].toUpperCase() + t.slice(1));
    b.dataset.tab = t;
    b.onclick = () => { state.view = t; draw(); };
    tabs.appendChild(b);
  });
  const av = el('button', 'avatar');
  const circle = el('span', 'avatar__circle', (state.user?.email || '?')[0].toUpperCase());
  const st = el('span', 'avatar__status', 'ready');
  av.append(circle, st);
  av.onclick = showActivity;
  const paneBtn = el('button', 'header__toggle', '🖥 Sandbox');
  paneBtn.onclick = () => {
    state.paneOpen = !state.paneOpen;
    localStorage.setItem('tb-pane', state.paneOpen ? '1' : '0');
    pane.classList.toggle('open', state.paneOpen);
    draw();
  };
  header.append(burger, tabs, av, paneBtn);
  main.appendChild(header);
  const content = el('div', 'content');
  const inner = el('div', 'content__inner');
  content.appendChild(inner);
  main.appendChild(content);
  shell.append(side, main);
  /* pane */
  const pane = el('aside', 'pane');
  if (state.paneOpen) pane.classList.add('open');
  const pHead = el('div', 'pane__head');
  pHead.appendChild(el('h3', null, 'Sandbox desktop'));
  const pClose = el('button', 'pane__close', '✕');
  pClose.onclick = paneBtn.onclick;
  pHead.appendChild(pClose);
  const pBody = el('div', 'pane__body');
  const frame = el('iframe', 'pane__frame');
  frame.style.display = 'none';
  frame.allow = 'clipboard-read; clipboard-write';
  const hint = el('div', 'pane__hint', 'Sandbox stopped — press Start to launch the desktop.');
  const pStatus = el('div', 'pane__status');
  const dot = el('span', 'dot dot--off');
  pStatus.append(dot, el('span', null, 'checking…'));
  const pCtl = el('div', 'pane__controls');
  const start = el('button', 'btn btn--sm btn--primary', 'Start');
  start.onclick = async () => { toast('starting sandbox…'); await api('/api/sandbox/start', { body: {} }); refreshSandbox(); };
  const tk = el('button', 'btn btn--sm btn--ghost', 'Take control');
  tk.onclick = async () => {
    await api('/api/sandbox/takeover', { body: { on: !state.takeover } });
    toast(state.takeover ? 'hand back sent' : 'takeover on — agent paused');
    refreshSandbox();
  };
  const stop = el('button', 'btn btn--sm btn--danger-ghost', 'Stop');
  stop.onclick = async () => { await api('/api/sandbox/stop', { body: {} }); refreshSandbox(); };
  pCtl.append(start, tk, stop);
  pBody.append(frame, hint, pStatus, pCtl);
  pane.append(pHead, pBody);
  shell.append(pane);
  app.appendChild(shell);
  draw._list = list; draw._inner = inner;
  await loadChats();
  if (!state.chatId && state.chats.length) state.chatId = state.chats[0].id;
  connectWs();
  draw();
  refreshSandbox();
}

async function loadChats() {
  state.chats = await api('/api/chats');
  state.busy = Object.fromEntries(state.chats.map((c) => [c.id, !!c.busy]));
  const list = draw._list;
  if (!list) return;
  list.textContent = '';
  state.chats.forEach((c) => {
    const row = el('button', 'thread' + (c.id === state.chatId ? ' is-active' : ''));
    row.appendChild(el('span', 'thread__title', c.title || 'Chat'));
    const del = el('span', 'thread__del', '✕');
    del.onclick = async (e) => {
      e.stopPropagation();
      await api(`/api/chats/${c.id}`, { method: 'DELETE' });
      if (state.chatId === c.id) state.chatId = null;
      await loadChats(); connectWs();
    };
    const ren = el('span', 'thread__del', '✎');
    ren.onclick = async (e) => {
      e.stopPropagation();
      const t = prompt('Chat title', c.title || 'Chat');
      if (t && t.trim()) {
        await api(`/api/chats/${c.id}`, { method: 'PATCH', body: { title: t.trim() } });
        await loadChats();
      }
    };
    row.append(ren, del);
    row.onclick = () => { state.chatId = c.id; state.view = 'chat'; connectWs(); draw(); };
    list.appendChild(row);
  });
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
  inner.textContent = '';
  document.querySelectorAll('.tab').forEach((b) =>
    b.classList.toggle('is-active', b.dataset.tab === state.view));
  ({
    chat: drawChat, feed: drawFeed, ideas: drawIdeas, goals: drawGoals,
    library: drawLibrary, approvals: drawApprovals, settings: drawSettings,
  }[state.view] || drawChat)(inner);
}

/* ---------------- chat ---------------- */

function drawChat(root) {
  if (!state.chatId) {
    const e = el('div', 'empty');
    e.append(el('div', 'empty__title', 'Start a chat'),
      el('p', null, 'New chat in the sidebar — your agent answers through it.'));
    root.appendChild(e);
    return;
  }
  const chat = el('section', 'chat');
  const scroll = el('div', 'chat__scroll');
  const inner = el('div', 'chat__inner');
  scroll.appendChild(inner);
  const comp = el('div', 'composer');
  const cInner = el('div', 'composer__inner');
  const box = el('div', 'composer__box');
  const ta = el('textarea', 'composer__ta');
  ta.placeholder = 'Message your agent…';
  ta.rows = 1;
  const send = el('button', 'composer__send', '➤');
  const refreshSend = () => {
    const stopMode = !!state.busy[state.chatId] && !ta.value.trim();
    send.textContent = stopMode ? '■' : '➤';
    send.classList.toggle('composer__stop', stopMode);
  };
  state.refreshSend = refreshSend;
  const submit = () => {
    const text = ta.value.trim();
    if (!text || !state.ws || state.ws.readyState !== 1) return;
    state.ws.send(JSON.stringify({ type: 'user_message', text }));
    ta.value = '';
  };
  ta.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } };
  send.onclick = () => {
    if (send.classList.contains('composer__stop')) {
      api('/api/chats/' + state.chatId + '/stop', { method: 'POST' });
    } else submit();
  };
  box.append(ta, send);
  ta.oninput = refreshSend;
  refreshSend();
  cInner.append(box, el('p', 'composer__hint', 'Enter to send · Shift+Enter newline'));
  comp.appendChild(cInner);
  chat.append(scroll, comp);
  root.textContent = '';
  root.appendChild(chat);
  state.events = state.events.filter((e) => e.chat_id !== state.chatId);
  fetchEvents().then(renderChat);
}

async function fetchEvents() {
  for (const k of handleEvent.seen) {
    if (k.startsWith(`${state.chatId}:`)) handleEvent.seen.delete(k);
  }
  const evs = await api(`/api/chats/${state.chatId}/events?after=0`);
  (Array.isArray(evs) ? evs : evs.events || []).forEach((ev) => handleEvent(ev));
  return state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
}

function renderChat() {
  const inner = $('.chat__inner');
  if (!inner) return;
  inner.textContent = '';
  const evs = state.events.filter((e) => e.chat_id === state.chatId)
    .sort((a, b) => a.seq - b.seq);
  evs.forEach((ev) => inner.appendChild(renderEvent(ev)));
  const sc = $('.chat__scroll');
  if (sc) sc.scrollTop = sc.scrollHeight;
}

function renderEvent(ev) {
  const p = ev.payload || {};
  const t = ev.type;
  if (t === 'user_message' || t === 'assistant_message' || t === 'system'
      || t === 'error' || t === 'status' || t === 'summary') {
    const cls = t === 'user_message' ? 'bubble bubble--user'
      : t === 'assistant_message' ? 'bubble bubble--agent'
        : t === 'error' ? 'bubble bubble--error'
          : 'bubble bubble--system';
    const b = el('div', cls);
    const body = el('div', 'b__body');
    body.appendChild(renderMarkdown(p.text || ''));
    b.appendChild(body);
    if (t === 'assistant_message' || t === 'user_message') {
      b.appendChild(el('div', 'b__meta', new Date(ev.created_at * 1000)
        .toLocaleTimeString()));
    }
    return b;
  }
  if (t === 'tool_call' || t === 'tool_result') {
    const card = el('div', 'tool');
    const head = el('div', 'tool__head');
    head.appendChild(el('span', null, t === 'tool_call'
      ? `⚙ ${p.name}` : `↩ ${p.ok ? 'ok' : 'failed'}`));
    card.appendChild(head);
    const body = el('div', 'tool__body');
    body.textContent = t === 'tool_call'
      ? JSON.stringify(p.args).slice(0, 400)
      : String(p.output || '').slice(0, 600);
    card.appendChild(body);
    return card;
  }
  if (t === 'approval_request') return renderApproval(ev, p);
  if (t === 'approval_resolved') {
    const chip = el('div', 'list-item');
    chip.appendChild(el('span', `chip chip--${p.decision === 'deny' ? 'deny'
      : p.decision === 'always' ? 'always' : 'allow'}`, String(p.decision)));
    return chip;
  }
  return el('div', 'bubble bubble--system', t);
}

function renderApproval(ev, p) {
  const card = el('div', 'approval');
  card.appendChild(el('div', 'approval__tool', `Approve ${p.tool}?`));
  card.appendChild(el('div', 'approval__purpose', p.purpose || JSON.stringify(p.args).slice(0, 200)));
  const actions = el('div', 'approval__actions');
  const resolve = async (decision) => {
    try {
      await api(`/api/approvals/${p.approval_id}`, { body: { decision } });
      card.classList.add('approval--resolved');
      actions.textContent = '';
      actions.appendChild(el('span', `chip chip--${decision === 'deny'
        ? 'deny' : decision === 'always' ? 'always' : 'allow'}`, decision));
    } catch (e) { toast(String(e.message || e)); }
  };
  const deny = el('button', 'btn btn--sm btn--danger-ghost', 'Deny');
  deny.onclick = () => resolve('deny');
  const allow = el('button', 'btn btn--sm btn--primary', 'Allow');
  allow.onclick = () => resolve('allow_once');
  actions.append(deny, allow);
  if (p.class !== 'sensitive-write') {
    const always = el('button', 'btn btn--sm btn--ghost', 'Allow always');
    always.onclick = () => resolve('always');
    actions.appendChild(always);
  }
  card.appendChild(actions);
  return card;
}

/* ---------------- tabs ---------------- */

async function drawFeed(root) {
  const ideas = await api('/api/ideas');
  const crons = await api('/api/crons');
  const s1 = el('section', 'section');
  s1.appendChild(el('h2', 'section__title', 'Ideas'));
  const grid = el('div', 'idea-grid');
  (ideas || []).forEach((i) => grid.appendChild(ideaCard(i)));
  s1.appendChild(grid);
  const s2 = el('section', 'section');
  s2.appendChild(el('h2', 'section__title', 'Scheduled'));
  (crons || []).forEach((c) => {
    const row = el('div', 'cron-row');
    row.appendChild(el('span', null, `${c.prompt} — every ${c.cron}s`));
    s2.appendChild(row);
  });
  root.append(s1, s2);
}

function ideaCard(i) {
  const card = el('div', 'card');
  card.append(el('div', 'card__title', i.title), el('div', 'card__body', i.body || ''),
    el('div', 'card__meta', new Date(i.created_at * 1000).toLocaleDateString()));
  const act = el('div', 'idea-actions');
  const go = el('button', 'btn btn--sm btn--primary', "Let's do it");
  go.onclick = () => { state.view = 'chat'; draw(); const ta = $('.composer__ta');
    if (ta) { ta.value = `Let's do this: ${i.title}. ${i.body || ''}`; ta.focus(); } };
  const del = el('button', 'btn btn--sm btn--ghost', '✕');
  del.onclick = async () => { await api(`/api/ideas/${i.id}`, { method: 'DELETE' }); draw(); };
  act.append(go, del);
  card.appendChild(act);
  return card;
}

async function drawIdeas(root) {
  const ideas = await api('/api/ideas');
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Ideas'));
  const create = el('div', 'create-row');
  const t = el('input'); t.type = 'text'; t.placeholder = 'New idea…';
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  add.onclick = async () => {
    if (!t.value.trim()) return;
    await api('/api/ideas', { body: { title: t.value.trim(), body: '' } });
    draw();
  };
  create.append(t, add);
  const grid = el('div', 'idea-grid');
  (ideas || []).forEach((i) => grid.appendChild(ideaCard(i)));
  sec.append(create, grid);
  root.appendChild(sec);
}

async function drawGoals(root) {
  const goals = await api('/api/goals');
  const sec = el('section', 'section');
  const create = el('div', 'create-row');
  const t = el('input'); t.type = 'text'; t.placeholder = 'Add a goal…';
  const sel = el('select');
  ['tracking', 'goal'].forEach((s) => {
    const o = el('option', null, s === 'tracking' ? 'Tracking' : 'Goals'); o.value = s;
    sel.appendChild(o);
  });
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  add.onclick = async () => {
    if (!t.value.trim()) return;
    await api('/api/goals', { body: { title: t.value.trim(), section: sel.value } });
    draw();
  };
  create.append(t, sel, add);
  sec.appendChild(el('h2', 'section__title', 'Goals'));
  sec.appendChild(create);
  [['tracking', 'Tracking', 'dot dot--ok'], ['goal', 'Goals', 'dot']].forEach(
    ([key, label, dotCls]) => {
      const g = el('div', 'section');
      const title = el('h3', 'section__title');
      title.append(el('span', dotCls), document.createTextNode(' ' + label));
      g.appendChild(title);
      (goals || []).filter((x) => x.section === key).forEach((x) => {
        const row = el('div', 'goal-row' + (x.done ? ' is-done' : ''));
        const lab = el('label');
        const cb = el('input'); cb.type = 'checkbox'; cb.checked = !!x.done;
        cb.onchange = async () => {
          await api(`/api/goals/${x.id}`, { body: { done: cb.checked } }); draw();
        };
        lab.appendChild(cb);
        const mainEl = el('div', 'g__main');
        mainEl.append(el('div', 'g__title', x.title),
          el('div', 'g__sub', x.subtitle || new Date(x.created_at * 1000)
            .toLocaleDateString()));
        const del = el('button', 'goal__del', '⋯');
        del.onclick = async () => { await api(`/api/goals/${x.id}`,
          { method: 'DELETE' }); draw(); };
        row.append(lab, mainEl, del);
        g.appendChild(row);
      });
      sec.appendChild(g);
    });
  root.appendChild(sec);
}

async function drawLibrary(root) {
  const arts = await api('/api/artifacts');
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Library'));
  const grid = el('div', 'lib-grid');
  if (!(arts || []).length) {
    grid.appendChild(el('div', 'empty__title', 'Nothing created yet'));
  }
  (arts || []).forEach((a) => {
    const card = el('a', 'lib-card');
    card.href = `/api/artifacts/${a.id}/raw`;
    card.append(
      el('div', 'lib-card__label', `Artifact • ${new Date(a.created_at * 1000)
        .toLocaleDateString()}`),
      el('div', 'lib-card__name', a.title));
    grid.appendChild(card);
  });
  sec.appendChild(grid);
  root.appendChild(sec);
}

async function drawApprovals(root) {
  const sec = el('section', 'section');
  sec.appendChild(el('h2', 'section__title', 'Approvals'));
  let approvals = [];
  try { approvals = await api('/api/approvals'); } catch (e) { approvals = []; }
  (approvals || []).slice().reverse().forEach((a) => {
    const item = el('div', 'list-item');
    const mainEl = el('div', 'list-item__main');
    mainEl.append(el('div', 'list-item__tool', a.tool),
      el('div', 'list-item__sub', a.purpose || ''));
    item.append(mainEl,
      el('span', `chip chip--${a.status === 'pending' ? 'pending'
        : a.decision === 'deny' ? 'deny' : a.decision === 'always' ? 'always'
          : 'allow'}`, a.status === 'pending' ? 'pending' : a.decision));
    sec.appendChild(item);
  });
  if (!(approvals || []).length) sec.appendChild(el('div', 'empty__title',
    'No approvals yet'));
  root.appendChild(sec);
}

async function drawSettings(root) {
  const s = await api('/api/settings');
  const g1 = el('div', 'settings-group');
  g1.appendChild(el('h3', null, 'LLM endpoint'));
  const mk = (label, val, hint) => {
    const f = el('div', 'field');
    f.appendChild(el('label', null, label));
    const i = el('input'); i.value = val || '';
    f.appendChild(i);
    if (hint) f.appendChild(el('div', 'field__hint', hint));
    g1.appendChild(f);
    return i;
  };
  const url = mk('Base URL', s.base_url, 'OpenAI-compatible, e.g. http://host:8080/v1');
  const key = mk('API key', s.api_key, 'stored as-is; accounts are the boundary');
  const model = mk('Model', s.model);
  const f = el('div', 'field');
  f.appendChild(el('label', null, 'Policy'));
  const pol = el('select');
  ['standard', 'cautious'].forEach((p) => {
    const o = el('option', null, p); o.value = p;
    if (s.policy === p) o.selected = true;
    pol.appendChild(o);
  });
  f.appendChild(pol);
  g1.appendChild(f);
  const save = el('button', 'btn btn--primary btn--sm', 'Save');
  save.onclick = async () => {
    await api('/api/settings', { method: 'PUT', body: { base_url: url.value, api_key: key.value,
      model: model.value, policy: pol.value } });
    toast('saved');
  };
  g1.appendChild(save);
  const g2 = el('div', 'settings-group');
  g2.appendChild(el('h3', null, 'Appearance'));
  const sw = el('label', 'switch');
  const cb = el('input'); cb.type = 'checkbox'; cb.checked = state.theme === 'dark';
  cb.onchange = () => {
    state.theme = cb.checked ? 'dark' : 'light';
    localStorage.setItem('tb-theme', state.theme);
    document.documentElement.classList.toggle('dark', cb.checked);
  };
  sw.append(cb, el('span', 'toggle'));
  g2.appendChild(sw);
  g2.appendChild(document.createTextNode(' Dark mode'));
  const g3 = el('div', 'settings-group');
  g3.appendChild(el('h3', null, 'Memory files'));
  const tabs = el('div', 'memory-tabs');
  const ta = el('textarea', 'memory__ta');
  ta.rows = 8;
  const load = async (name) => {
    state.memName = name;
    tabs.querySelectorAll('button').forEach((b) =>
      b.classList.toggle('is-active', b.textContent === name));
    const m = await api(`/api/memory/${name}`);
    ta.value = m.text || '';
  };
  ['MEMORY', 'SOUL', 'IDENTITY'].forEach((n) => {
    const b = el('button', null, n);
    b.onclick = () => load(n);
    tabs.appendChild(b);
  });
  const saveMem = el('button', 'btn btn--sm btn--primary', 'Save memory');
  saveMem.onclick = async () => {
    await api(`/api/memory/${state.memName}`,
      { method: 'PUT', body: { text: ta.value } });
    toast('memory saved');
  };
  g3.append(tabs, ta, saveMem);
  root.append(g1, g2, g3);
  load('MEMORY');
}

/* ---------------- sandbox + activity ---------------- */

async function refreshSandbox() {
  try {
    const s = await api('/api/sandbox');
    state.sandboxStatus = s.status; state.takeover = !!s.takeover;
    const statusEl = $('.pane__status');
    if (statusEl) {
      statusEl.querySelector('.dot').className =
        `dot ${s.status === 'running' ? 'dot--ok' : 'dot--off'}`;
      statusEl.textContent = '';
      statusEl.append(dot(state), document.createTextNode(
        `${state.sandboxStatus}${state.takeover ? ' · you have control' : ''}`));
    }
    const frame = $('.pane__frame'), hint = $('.pane__hint');
    if (frame) {
      frame.style.display = s.status === 'running' ? '' : 'none';
      if (s.status === 'running' && !frame.getAttribute('src')) {
        fetch('/desktop/vnc.html')
          .then(r => {
            if (r.ok)
              frame.src = '/desktop/vnc.html?autoconnect=true&resize=scale&path=desktop/websockify';
            else
              setTimeout(refreshSandbox, 2000);
          })
          .catch(() => setTimeout(refreshSandbox, 2000));
      }
    }
    if (hint) hint.style.display = s.status === 'running' ? 'none' : '';
  } catch (e) { /* auth races */ }
}

function dot(ok) {
  return el('span', `dot ${state.sandboxStatus === 'running' ? 'dot--ok' : 'dot--off'}`);
}

async function showActivity() {
  const overlay = el('div', 'overlay');
  const panel = el('div', 'panel');
  const head = el('div', 'panel__head');
  head.appendChild(el('h3', null, 'Today'));
  const close = el('button', 'pane__close', '✕');
  close.onclick = () => overlay.remove();
  head.appendChild(close);
  const body = el('div', 'panel__body');
  panel.append(head, body);
  overlay.appendChild(panel);
  overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  document.body.appendChild(overlay);
  const today = new Date().toDateString();
  for (const c of state.chats) {
    const evs = await api(`/api/chats/${c.id}/events?after=0`);
    const rows = (Array.isArray(evs) ? evs : evs.events || []).filter((ev) =>
      ['tool_call', 'status'].includes(ev.type) &&
      new Date(ev.created_at * 1000).toDateString() === today);
    if (!rows.length) continue;
    body.appendChild(el('div', 'panel__group-title', c.title || 'Chat'));
    rows.forEach((ev) => {
      const e = el('div', 'panel__event');
      e.append(
        el('span', 'panel__time', new Date(ev.created_at * 1000).toLocaleTimeString(
          undefined, { hour: '2-digit', minute: '2-digit' })),
        el('span', 'panel__text',
          ev.type === 'tool_call' ? `⚙ ${ev.payload.name}` : ev.payload.text || ''));
      body.appendChild(e);
    });
  }
}

/* ---------------- boot ---------------- */

(async function boot() {
  document.documentElement.classList.toggle('dark', state.theme === 'dark');
  try {
    state.user = await api('/api/me');
    renderShell();
  } catch (e) {
    renderAuth();
  }
})();
