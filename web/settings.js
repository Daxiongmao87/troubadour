/* Troubadour SPA - The Settings tab: endpoint, agent, memory files, skills, vault, proactive.
   One of the classic scripts index.html loads in order; they share one
   global scope (no bundler, no modules). */
'use strict';

/* one line under a group's title saying what the group is for */
function groupLede(text) {
  return el('p', 'settings-group__lede', text);
}

/* Event tasks share the settings panel with scheduled work. */
function drawEventTasks(parent) {
  const panel = el('section', 'event-tasks');
  parent.appendChild(panel);
  let version = 0;
  async function refresh() {
    const request = ++version;
    const title = el('h4', null, 'Event tasks');
    const reload = el('button', 'btn btn--sm btn--ghost', 'Refresh');
    reload.onclick = refresh;
    const head = el('div', 'event-tasks__head');
    head.append(title, reload);
    let state;
    try { state = await api('/api/triggers'); }
    catch (err) {
      if (request === version) panel.replaceChildren(head, groupLede('Could not load event tasks.'));
      return;
    }
    if (request !== version) return;
    if (!state.items.length && state.listener === 'disabled') { panel.replaceChildren(); return; }
    panel.replaceChildren(head);
    if (!state.items.length) {
      panel.appendChild(groupLede('Ask in chat to register an event task for a local script.'));
      return;
    }
    const health = { ready: 'Local listener ready', disabled: 'Local delivery disabled on this server',
      unavailable: 'Local listener unavailable' };
    panel.appendChild(groupLede(health[state.listener] + (state.paused ? ' · Agent paused' : '')));
    for (const item of state.items) {
      const row = el('article', 'cron-row event-task');
      const titleEl = el('strong', null, item.prompt);
      const when = item.last_event ? new Date(item.last_event * 1000).toLocaleString() : '';
      const last = item.last_run ? 'Run #' + item.last_run + ' · ' + item.last_status : 'No runs yet';
      const details = [item.active ? 'Active' : 'Paused', last, item.queued + ' queued'];
      row.append(titleEl, el('div', 'event-task__info', details.join(' · ')));
      if (when) row.appendChild(el('div', 'event-task__info', 'Last event ' + when));
      if (item.failures) row.appendChild(el('div', 'cron-failing',
        item.failures + ' failed or interrupted ' + (item.failures === 1 ? 'run' : 'runs')));
      const actions = el('div', 'event-task__actions');
      const toggle = el('button', 'btn btn--sm btn--ghost', item.active ? 'Pause' : 'Resume');
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      async function change(options) {
        toggle.disabled = del.disabled = true;
        try { await api('/api/triggers/' + item.id, options); await refresh(); }
        catch (err) { toast('Could not change the event task.', 'error'); }
        finally { toggle.disabled = del.disabled = false; }
      }
      toggle.onclick = () => change({ method: 'PUT', body: { active: !item.active } });
      del.onclick = () => confirmModal('Delete this event task and its queued events? A running turn may finish.',
        'Delete', () => change({ method: 'DELETE' }), 'Cancel');
      actions.append(toggle, del);
      row.appendChild(actions);
      panel.appendChild(row);
    }
  }
  refresh();
}

async function drawSettings(root) {
  const gen = draw.gen;
  const s = await api('/api/settings');
  if (gen !== draw.gen) return;  // gh #47: newer draw owns the surface
  const g1 = el('div', 'settings-group');
  g1.appendChild(el('h3', null, 'LLM endpoint'));
  g1.appendChild(groupLede('The model your agent runs on: any '
    + 'OpenAI-compatible endpoint.'));
  if (s.using_shared_endpoint) {
    const sh = el('div', 'shared-llm-banner',
      'Using the server\u2019s shared model (configured by the server owner). '
      + 'Leave Base URL and Model blank to keep using it, or enter your own public endpoint below to override.');
    g1.appendChild(sh);
  } else if (s.shared_endpoint_available && !s.is_owner) {
    const sh = el('div', 'shared-llm-banner shared-llm-banner--override');
    sh.appendChild(el('span', null,
      'You are overriding the server\u2019s shared model with your own endpoint.'));
    const useShared = el('button', 'btn btn--sm btn--ghost', 'Use server\u2019s shared model');
    useShared.type = 'button';
    useShared.onclick = async () => {
      useShared.disabled = true;
      try {
        await api('/api/settings', {
          method: 'PUT',
          body: { base_url: '', api_key: '', model: '', subagent_base_url: '', subagent_api_key: '', subagent_model: '' },
        });
        state.llmSet = true;
        toast('Switched back to server\u2019s shared model');
        draw();
      } catch (err) {
        useShared.disabled = false;
        toast(String(err.message || err), { error: true });
      }
    };
    sh.appendChild(useShared);
    g1.appendChild(sh);
  }
  /* gh #11: labels bound by for/id; key masked with show/hide;
     gh #3: the key field is empty unless you type — the display mask
     never round-trips through Save again. */
  let n = 0;
  const mk = (label, val, hint, opts = {}) => {
    const f = el('div', 'field');
    const id = 'set-' + (++n);
    const lab = el('label', null, label);
    lab.htmlFor = id;
    f.appendChild(lab);
    const i = el('input');
    i.id = id; i.value = val || '';
    if (opts.type) i.type = opts.type;
    if (opts.placeholder) i.placeholder = opts.placeholder;
    if (opts.autocomplete) i.autocomplete = opts.autocomplete;
    const line = el('div', 'field__row');
    line.appendChild(i);
    f.appendChild(line);
    if (opts.toggle) {
      const b = el('button', 'btn btn--sm btn--ghost field__toggle', 'Show');
      b.type = 'button';
      b.onclick = () => {
        const p = i.type === 'password';
        i.type = p ? 'text' : 'password';
        b.textContent = p ? 'Hide' : 'Show';
      };
      line.appendChild(b);
    }
    if (hint) f.appendChild(el('div', 'field__hint', hint));
    g1.appendChild(f);
    return i;
  };
  const urlHint = (s.allow_private_endpoints === false)
    ? 'Public internet OpenAI-compatible HTTP(S) URL (private/LAN addresses are blocked unless allowlisted on the server)'
    : 'OpenAI-compatible, e.g. http://host:8080/v1';
  const url = mk('Base URL', s.base_url, urlHint,
    { placeholder: s.using_shared_endpoint ? 'Using server shared endpoint (leave blank)' : 'http://host:8080/v1',
      autocomplete: 'off' });
  const key = mk('API key', '',
    s.api_key_set ? 'a key is saved — type to replace, leave empty to keep it'
      : 'stored as-is; accounts are the boundary',
    { type: 'password', autocomplete: 'new-password', toggle: true,
      placeholder: s.api_key_set ? '•••• (saved)' : 'sk-…' });
  const model = mk('Model', s.model, '',
    { placeholder: 'model name', autocomplete: 'off' });
  /* gh #58: the context window the compaction trigger budgets
     against. Blank = the override chain (endpoint discovery, then
     the small built-in default); the detected value and the live
     measured ratio show through so a blank field is not a blind one. */
  const winPh = s.context_window_detected
    ? `auto - detected ${s.context_window_detected} tokens`
    : 'auto - not detected';
  const winHint = (typeof s.token_ratio === 'number' && s.token_ratio)
    ? `blank = auto-detect; measured ${s.token_ratio.toFixed(2)} `
      + 'chars/token on your traffic'
    : 'blank = auto-detect from the endpoint';
  const win = mk('Context window', s.context_window ? s.context_window : '',
    winHint, { type: 'number', autocomplete: 'off', placeholder: winPh });
  /* the four short choices sit two to a row on a wide screen */
  const selGrid = el('div', 'field-grid');
  const f = el('div', 'field');
  const plab = el('label', null, 'Policy');
  plab.htmlFor = 'set-policy';
  f.appendChild(plab);
  const pol = el('select');
  pol.id = 'set-policy';
  ['standard', 'cautious'].forEach((p) => {
    const o = el('option', null, p); o.value = p;
    if (s.policy === p) o.selected = true;
    pol.appendChild(o);
  });
  f.appendChild(pol);
  selGrid.appendChild(f);
  /* gh #38: where the model's thinking should show at all. */
  const rf = el('div', 'field');
  const rlab = el('label', null, 'Show reasoning');
  rlab.htmlFor = 'set-reason';
  rf.appendChild(rlab);
  const rea = el('select');
  rea.id = 'set-reason';
  ['off', 'collapsed', 'expanded'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.show_reasoning || 'collapsed') === v) o.selected = true;
    rea.appendChild(o);
  });
  rf.appendChild(rea);
  selGrid.appendChild(rf);
  /* gh #45: whether image attachments ride the model call. */
  const vf = el('div', 'field');
  const vlab = el('label', null, 'Vision (image attachments)');
  vlab.htmlFor = 'set-vision';
  vf.appendChild(vlab);
  const vis = el('select');
  vis.id = 'set-vision';
  ['off', 'auto', 'on'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.vision || 'auto') === v) o.selected = true;
    vis.appendChild(o);
  });
  vf.appendChild(vis);
  selGrid.appendChild(vf);
  /* gh #47: the cross-chat read tools (chat.list/chat.read). Off
     removes them from the model's tool list entirely. */
  const cf = el('div', 'field');
  const clab = el('label', null, 'Cross-chat reads');
  clab.htmlFor = 'set-crosschat';
  cf.appendChild(clab);
  const cch = el('select');
  cch.id = 'set-crosschat';
  ['on', 'off'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.cross_chat_reads === false ? 'off' : 'on') === v)
      o.selected = true;
    cch.appendChild(o);
  });
  cf.appendChild(cch);
  selGrid.appendChild(cf);
  g1.appendChild(selGrid);
  const save = el('button', 'btn btn--primary btn--sm settings-save', 'Save');
  save.onclick = async () => {
    /* gh #58: blank saves 0 (auto); a typed value must be a positive
       whole number before it costs the user a round trip. */
    let winTok = 0;
    if (win.value !== '') {
      winTok = parseInt(win.value, 10);
      if (Number.isNaN(winTok) || winTok < 1) {
        toast('context window must be a positive whole number',
          { error: true });
        return;
      }
    }
    const body = { base_url: url.value, model: model.value,
                   policy: pol.value, show_reasoning: rea.value,
                   vision: vis.value,
                   cross_chat_reads: cch.value === 'on',
                   context_window: winTok };
    if (key.value) body.api_key = key.value;
    try {
      await api('/api/settings', { method: 'PUT', body });
      state.showReason = body.show_reasoning;
      /* the chat's setup banner answers to this, not to a stale boot read */
      state.llmSet = !!(body.base_url && body.model);
      toast('saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  g1.appendChild(save);
  const g2 = el('div', 'settings-group');
  g2.appendChild(el('h3', null, 'Appearance'));
  g2.appendChild(groupLede('How Troubador looks in this browser.'));
  const sw = el('label', 'switch');
  const cb = el('input'); cb.type = 'checkbox'; cb.checked = state.theme === 'dark';
  cb.onchange = () => setTheme(cb.checked);
  sw.append(cb, el('span', 'toggle'), el('span', 'switch__label', 'Dark mode'));
  g2.appendChild(sw);
  /* gh #1: host-side secret vault. The API exposes names only, and
     this UI follows: values are typed into password fields, sent once,
     and never re-rendered. Rotate replaces the value; delete revokes. */
  const gsec = el('div', 'settings-group settings-secrets');
  gsec.appendChild(el('h3', null, 'Secrets'));
  gsec.appendChild(groupLede('Credentials your agent can use through '
    + 'secret.exec. Values are write-only: this page lists names, never '
    + 'values.'));
  const vlist = el('div', 'vault-list');
  const vdraw = async () => {
    vlist.textContent = '';
    const vs = (await api('/api/vault')).names;
    if (!vs.length) {
      vlist.appendChild(el('div', 'field__hint',
        'no secrets yet — the agent uses them through secret.exec'));
    }
    vs.forEach((v) => {
      const row = el('div', 'vault-row');
      row.appendChild(el('span', 'vault-row__name', v.name));
      const rot = el('input', 'vault-row__rot');
      rot.type = 'password'; rot.autocomplete = 'new-password';
      rot.placeholder = 'new value';
      rot.setAttribute('aria-label', 'New value for ' + v.name);
      const rb = el('button', 'btn btn--sm btn--ghost', 'Rotate');
      rb.onclick = async () => {
        if (!rot.value) { toast('new value required', { error: true }); return; }
        try {
          await api(`/api/vault/${v.name}`,
                    { method: 'PUT', body: { value: rot.value } });
          rot.value = '';
          toast('rotated ' + v.name);
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      const del = el('button', 'btn btn--sm btn--ghost', 'Delete');
      del.onclick = async () => {
        try {
          await api(`/api/vault/${v.name}`, { method: 'DELETE' });
          toast('deleted ' + v.name);
          vdraw();
        } catch (e) { toast(String(e.message || e), { error: true }); }
      };
      row.append(rot, rb, del);
      vlist.appendChild(row);
    });
  };
  const addRow = el('div', 'vault-row');
  const an = el('input'); an.placeholder = 'name'; an.autocomplete = 'off';
  an.setAttribute('aria-label', 'Secret name');
  const av = el('input'); av.type = 'password'; av.placeholder = 'value';
  av.autocomplete = 'new-password';
  av.setAttribute('aria-label', 'Secret value');
  const add = el('button', 'btn btn--sm btn--primary', 'Add');
  add.onclick = async () => {
    try {
      await api('/api/vault',
        { method: 'POST', body: { name: an.value, value: av.value } });
      toast('secret ' + an.value + ' added');
      an.value = ''; av.value = '';
      vdraw();
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  addRow.append(an, av, add);
  gsec.append(vlist, addRow);
  vdraw();
  const g3 = el('div', 'settings-group');
  g3.appendChild(el('h3', null, 'Memory files'));
  g3.appendChild(groupLede('Plain-text files your agent reads at the start '
    + 'of every conversation.'));
  const tabs = el('div', 'memory-tabs');
  /* gh #68: every file tab carries a non-persisted preamble - what
     the file is for, when the agent reads it, that it can go stale -
     plus the last-edit stamp. UI copy; never written into the file. */
  const MEM_NOTE = {
    MEMORY: 'Durable facts the agent keeps between conversations. '
      + 'A nightly pass keeps it tidy.',
    SOUL: 'ACCESS WITH CARE: the persona you agreed to in chat. The '
      + 'agent only rewrites it with your approval; saving here '
      + 'replaces the whole thing.',
    IDENTITY: 'One-line identity facts the agent leads with.',
    AGENTS: 'How work gets done here: conventions, tool and site '
      + 'quirks, mistakes not to repeat. Do not pad it - a short, '
      + 'accurate file beats a long, stale one.',
    TOOLS: 'Only what is unique to this machine: hosts, devices, '
      + 'aliases, workarounds.',
    USER: 'Who you are - only what you have told the agent. It '
      + 'never assumes what you have not said.',
    PROACTIVE_PREFERENCES: 'Your consent sheet for reaching out '
      + 'unasked: what to say, what never to say, when and how. Read '
      + 'before every compose; never-topics never surface.',
    HEARTBEAT: 'One check per line, run on the schedule set under '
      + 'Proactive. An empty file means nothing runs.',
  };
  const memNote = el('p', 'memory-note');
  /* gh #26: bound label + filename-aware aria/Save; memBase holds the
     loaded/saved text so memDirty can see unsaved edits. */
  const memField = el('div', 'field');
  const memLab = el('label', null, 'Text of MEMORY');
  memLab.htmlFor = 'memory-ta';
  const ta = el('textarea', 'memory__ta');
  ta.rows = 8;
  ta.id = 'memory-ta';
  ta.setAttribute('aria-label', 'Memory file MEMORY');
  memField.append(memLab, ta);
  const saveMem = el('button', 'btn btn--sm btn--primary settings-save', 'Save MEMORY');
  const load = async (name) => {
    state.memName = name;
    tabs.querySelectorAll('button').forEach((b) =>
      b.classList.toggle('is-active', b.textContent === name));
    const m = await api(`/api/memory/${name}`);
    ta.value = m.text || '';
    state.memBase = ta.value;
    memLab.textContent = 'Text of ' + name;
    ta.setAttribute('aria-label', 'Memory file ' + name);
    saveMem.textContent = 'Save ' + name;
    memNote.textContent = (MEM_NOTE[name] || '') + ' The agent '
      + 're-reads this file at the start of every conversation, so '
      + 'edits take effect next conversation; it can be out of date. ';
    const stamp = el('span', 'mem-stamp');
    stamp.textContent = m.mtime ? 'edited ' + ago(m.mtime) : '';
    memNote.append(stamp);
  };
  ['MEMORY', 'SOUL', 'IDENTITY', 'AGENTS', 'TOOLS', 'USER',
   'PROACTIVE_PREFERENCES', 'HEARTBEAT']
    .forEach((n2) => {
    const b = el('button', null, n2);
    b.onclick = () => memGuard(() => load(n2));
    tabs.appendChild(b);
  });
  saveMem.onclick = async () => {
    await api(`/api/memory/${state.memName}`,
      { method: 'PUT', body: { text: ta.value } });
    state.memBase = ta.value;
    toast('memory saved');
  };
  const redoBtn = el('button', 'btn btn--sm btn--ghost', 'Regenerate persona…');
  redoBtn.title = 'Re-run the persona interview in your Main Chat';
  redoBtn.onclick = () => memGuard(async () => {
    await api('/api/persona/interview', { body: {} });
    toast('Persona interview restarted in your Main Chat');
  });
  const memActions = el('div', 'settings-actions');
  memActions.append(saveMem, redoBtn);
  g3.append(tabs, memNote, memField, memActions);
  /* gh #39: Agent group — Pause, plus the VM-admin actions as a
     destructive subsection, each behind the confirm modal. */
  const gag = el('div', 'settings-group settings-agent');
  gag.appendChild(el('h3', null, 'Agent'));
  gag.appendChild(groupLede('Pause your agent, give its subagents their own '
    + 'model, and manage its skills, schedule and desktop.'));
  const psw = el('label', 'switch');
  const pcb = el('input'); pcb.type = 'checkbox'; pcb.id = 'set-paused';
  pcb.checked = !!s.paused;
  pcb.onchange = async () => {
    const want = pcb.checked;
    try {
      await api('/api/settings', { method: 'PUT', body: { paused: want } });
      state.sbPaused = want;
      toast(want ? 'agent paused — its desktop is stopping'
        : 'agent resumed — the desktop starts on its next action');
      refreshSandbox();
    } catch (e) {
      pcb.checked = !want;
      toast(String(e.message || e), { error: true });
    }
  };
  psw.append(pcb, el('span', 'toggle'), document.createTextNode(' Paused'));
  gag.appendChild(psw);
  gag.appendChild(el('div', 'field__hint',
    'While paused the agent refuses new messages, scheduled tasks are skipped and its desktop is stopped.'));
  if (typeof agentIdentitySection === 'function') gag.appendChild(agentIdentitySection(s));
  /* gh #75: an optional dedicated endpoint for subagents. Blank =
     the main model; when set, the main model becomes the one-shot
     fallback if that endpoint fails before the delegated turn's
     first tool call (loop.subagent_cfg owns the rule). */
  const sub = el('div', 'settings-subagent');
  sub.appendChild(el('h4', null, 'Subagent model (optional)'));
  const mkSub = (label, val, hint, opts = {}) => {
    const f = el('div', 'field');
    const id = 'set-' + (++n);
    const lab = el('label', null, label);
    lab.htmlFor = id;
    f.appendChild(lab);
    const i = el('input');
    i.id = id; i.value = val || '';
    if (opts.type) i.type = opts.type;
    if (opts.placeholder) i.placeholder = opts.placeholder;
    if (opts.autocomplete) i.autocomplete = opts.autocomplete;
    const line = el('div', 'field__row');
    line.appendChild(i);
    f.appendChild(line);
    if (opts.toggle) {
      const b = el('button', 'btn btn--sm btn--ghost field__toggle',
        'Show');
      b.type = 'button';
      b.onclick = () => {
        const p = i.type === 'password';
        i.type = p ? 'text' : 'password';
        b.textContent = p ? 'Hide' : 'Show';
      };
      line.appendChild(b);
    }
    if (hint) f.appendChild(el('div', 'field__hint', hint));
    sub.appendChild(f);
    return i;
  };
  const INHERIT = 'defaults to your main model';
  sub.appendChild(el('div', 'field__hint',
    'Leave blank to use your main model. When set, your main model '
    + 'is used as fallback if this one fails.'));
  const su = mkSub('Base URL', s.subagent_base_url, '',
    { placeholder: INHERIT, autocomplete: 'off' });
  const sk = mkSub('API key', '',
    s.subagent_api_key_set ? 'a key is saved — type to replace, '
      + 'leave empty to keep it' : '',
    { type: 'password', autocomplete: 'new-password', toggle: true,
      placeholder: s.subagent_api_key_set ? '•••• (saved)' : 'sk-…' });
  const sm = mkSub('Model', s.subagent_model, '',
    { placeholder: INHERIT, autocomplete: 'off' });
  const ssave = el('button', 'btn btn--primary btn--sm settings-save', 'Save');
  ssave.onclick = async () => {
    const sbody = { subagent_base_url: su.value,
                    subagent_model: sm.value };
    if (sk.value) sbody.subagent_api_key = sk.value;
    try {
      await api('/api/settings', { method: 'PUT', body: sbody });
      toast('saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  sub.appendChild(ssave);
  gag.appendChild(sub);
  /* Who gets the model first when your chat and background work (projects,
     scheduled tasks, check-ins) share it, and how many requests an endpoint
     takes at once. Contention is a property of the server, so the limits are
     per endpoint address (agentcore/llm_gate.py owns the rule). */
  const pri = el('div', 'settings-priority');
  pri.appendChild(el('h4', null, 'Sharing the model'));
  const ufw = el('label', 'switch');
  const ufcb = el('input');
  ufcb.type = 'checkbox';
  ufcb.checked = s.user_first !== 'off';
  ufcb.setAttribute('aria-label', 'Your chat comes first');
  ufw.append(ufcb, el('span', 'toggle'),
    document.createTextNode(' Your chat comes first'));
  pri.appendChild(ufw);
  pri.appendChild(el('div', 'field__hint',
    'With a request limit, background work can use spare slots. When all slots '
    + 'are busy, your chat goes first and can interrupt a worker. Waiting workers '
    + 'resume in order. With no limit, background requests on the same endpoint '
    + 'wait until you finish chatting.'));
  const mkNum = (label, val, hint) => {
    const f = el('div', 'field');
    const id = 'set-' + (++n);
    const lab = el('label', null, label);
    lab.htmlFor = id;
    const i = el('input');
    i.id = id; i.type = 'number'; i.min = '0'; i.step = '1';
    i.value = val ? String(val) : '';
    i.placeholder = 'no limit';
    f.append(lab, i, el('div', 'field__hint', hint));
    pri.appendChild(f);
    return i;
  };
  const lim = mkNum('Requests at once: main model', s.llm_concurrency,
    'How many requests your main model takes at the same time (blank = no limit). '
    + 'A local server with one or two slots should say so here.');
  const slim = mkNum('Requests at once: subagent model', s.subagent_concurrency,
    'The same for the subagent model. If it is the same address as the main '
    + 'model, the smaller number applies to both.');
  const routing = projectRoutingSelect(s.project_routing, 'Automatic');
  const field = el('label', 'field', 'Project model routing');
  field.append(routing, el('div', 'field__hint',
    'Automatic uses the subagent when configured, otherwise main. Overflow uses '
    + 'the subagent when main is busy. Fallback retries on main after an eligible '
    + 'subagent error. Change individual workers in Projects.'));
  pri.appendChild(field);
  const psave = el('button', 'btn btn--primary btn--sm settings-save', 'Save');
  psave.onclick = async () => {
    const num = (i) => (i.value.trim() === '' ? 0 : Number(i.value));
    try {
      await api('/api/settings', { method: 'PUT', body: {
        project_routing: routing.value, user_first: ufcb.checked ? 'pause' : 'off',
        llm_concurrency: num(lim), subagent_concurrency: num(slim) } });
      toast('saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  pri.appendChild(psave);
  gag.appendChild(pri);
  /* gh #46: Skills — the desktop directory is the source of truth
     (GET syncs the DB view first), so a SKILL.md the agent authored
     with fs.write appears here and in its prompt unprompted. The
     checkbox PUTs `enabled`; disabled skills leave the catalog. */
  const sks = el('div', 'settings-skills');
  sks.appendChild(el('h4', null, 'Skills'));
  const skList = el('div', 'skill-list');
  sks.appendChild(skList);
  sks.appendChild(el('div', 'field__hint',
    'Skills are know-how your agent reuses. Ask it to make one (it saves '
    + 'it in /config/.troubadour/skills/<id>/ on its desktop) and it appears '
    + 'here. A skill you turn off is not used.'));
  const renderSkills = async () => {
    skList.textContent = '';
    let rows = [];
    try { rows = await api('/api/skills'); } catch (e) { rows = []; }
    if (!(rows || []).length) {
      skList.appendChild(el('div', 'empty--section',
        'No skills yet.'));
      return;
    }
    (rows || []).forEach((r) => {
      const row = el('div', 'skill-row');
      if (r.builtin) {
        row.appendChild(el('span', 'chip chip--muted', 'Built-in'));
      } else {
        const cb = el('input');
        cb.type = 'checkbox'; cb.checked = !!r.enabled;
        cb.setAttribute('aria-label',
          'Enable skill ' + r.skill_id);
        cb.onchange = async () => {
          try {
            await api('/api/skills/' + encodeURIComponent(r.skill_id),
              { method: 'PUT', body: { enabled: cb.checked } });
            toast(cb.checked ? 'skill enabled' : 'skill disabled');
          } catch (e) {
            cb.checked = !cb.checked;
            toast(String(e.message || e), { error: true });
          }
        };
        row.appendChild(cb);
      }
      const main = el('div', 'g__main');
      main.appendChild(el('div', null, r.skill_id));
      if (r.description) {
        main.appendChild(el('div', 'field__hint', r.description));
      }
      const view = el('button', 'btn btn--sm btn--ghost', 'View');
      view.onclick = async () => {
        try {
          const one = await api('/api/skills/'
            + encodeURIComponent(r.skill_id));
          libPreview(r.skill_id, one.body || '(empty)');
        } catch (e) {
          toast(String(e.message || e), { error: true });
        }
      };
      row.append(main, view);
      if (!r.builtin) {
        const del = el('button', 'btn btn--sm btn--danger-ghost',
          'Delete');
        let armed = false;
        del.onclick = async () => {
          if (!armed) { armed = true; del.textContent = 'Sure?'; return; }
          try {
            await api('/api/skills/' + encodeURIComponent(r.skill_id),
              { method: 'DELETE' });
            toast('skill deleted');
            renderSkills();
          } catch (e) {
            toast(String(e.message || e), { error: true });
          }
        };
        row.appendChild(del);
      }
      skList.appendChild(row);
    });
  };
  gag.appendChild(sks);
  renderSkills();
  if (typeof savedCardsSection === 'function') gag.appendChild(savedCardsSection());
  const danger = el('div', 'settings-danger');
  danger.appendChild(el('h4', null, 'Sandbox desktop'));
  const adminRow = el('div', 'settings-danger__row');
  const admin = (label, cls, title, ok, path, body, done) => {
    const b = el('button', `btn btn--sm ${cls}`, label);
    b.onclick = () => confirmModal(title, ok, async () => {
      b.disabled = true;
      toast(label.toLowerCase() + '…');
      try {
        await api(path, { body });
        toast(done);
      } catch (e) { toast(String(e.message || e), { error: true }); }
      b.disabled = false;
      refreshSandbox();
    }, 'Cancel');
    adminRow.appendChild(b);
  };
  admin('Restart desktop', 'btn--ghost',
    'Restart the sandbox desktop? Open windows and running programs in it close; files are kept.',
    'Restart', '/api/sandbox/restart', {}, 'desktop restarted');
  admin('Reset desktop', 'btn--danger-ghost',
    'Reset the sandbox desktop? This permanently erases every file in it — workspace, memory files and skills — and starts a fresh one.',
    'Erase and reset', '/api/sandbox/reset', { confirm: true }, 'desktop reset');
  admin('Delete desktop', 'btn--danger-ghost',
    'Delete the sandbox desktop? This stops it and permanently erases every file in it — workspace, memory files and skills.',
    'Erase and delete', '/api/sandbox/delete', { confirm: true }, 'desktop deleted');
  danger.appendChild(adminRow);
  gag.appendChild(danger);
  /* Scheduled (crons) subsection inside Agent group */
  const sched = el('div', 'settings-scheduled');
  sched.appendChild(el('h4', null, 'Scheduled'));
  const cronList = el('div', 'cron-list');
  const renderCrons = async () => {
    cronList.textContent = '';
    let crons = [];
    try { crons = await api('/api/crons'); } catch (e) { crons = []; }
    if (!(crons || []).length) {
      cronList.appendChild(el('div', 'empty--section',
        'Nothing scheduled yet.'));
      return;
    }
    (crons || []).forEach((c) => {
      const row = el('div', 'cron-row');
      const mainEl = el('div', 'g__main');
      const abs = c.next_run ? new Date(c.next_run * 1000).toLocaleString() : '';
      const next = c.next_run ? relFuture(c.next_run) : '';
      const sub = el('div', 'g__sub', `${c.once ? 'once, after' : 'every'} ${c.cron} · next ${next}`);
      if (c.next_run) sub.title = abs;
      const titleEl = el('div', 'g__title', c.prompt);
      mainEl.append(titleEl, sub);
      /* gh #12: a failing task says so here, not only in its history */
      if (c.failures > 0) {
        mainEl.appendChild(el('div', 'cron-failing', !c.active
          ? `Turned off after ${c.failures} failures in a row (last: ${c.last_status}). Fix the cause, then turn it back on.`
          : c.recovery === 'recovery' ? 'Schedule paused for background recovery.'
          : c.recovery === 'retry' ? 'The last run failed. A quiet retry is pending.'
          : `Failing: ${c.failures} in a row (last: ${c.last_status}).`));
      }
      const toggle = el('input'); toggle.type = 'checkbox';
      toggle.setAttribute('aria-label', `Run this task: ${c.prompt}`.slice(0, 120));
      toggle.checked = (c.active !== 0);
      toggle.onchange = () => {
        const want = toggle.checked;
        optimistic(() => { c.active = want; },
          () => api(`/api/crons/${c.id}`, { method: 'PUT',
                                           body: { active: want } }),
          () => { c.active = !want; toggle.checked = !want; });
      };
      const edit = el('button', 'btn btn--sm btn--ghost', 'Edit');
      edit.dataset.action = 'edit';
      edit.onclick = () => {
        modalForm('Edit scheduled task', [
          { key: 'prompt', label: 'Prompt', value: c.prompt },
          { key: 'cron', label: 'Every (seconds, or HH:MM daily)', value: c.cron },
          { key: 'active', label: 'Active', type: 'checkbox', value: (c.active !== 0) },
        ], async (vals) => {
          const body = { prompt: vals.prompt, cron: vals.cron,
                         active: !!vals.active };
          /* gh #74: the PUT answers with the stored row, whose next_run
             is server truth, so the row patches in place — no list
             refetch and no settings redraw. */
          const fresh = await api(`/api/crons/${c.id}`,
            { method: 'PUT', body });
          Object.assign(c, fresh && fresh.id ? fresh : body);
          titleEl.textContent = c.prompt;
          const nx = c.next_run ? relFuture(c.next_run) : '';
          sub.textContent = `every ${c.cron} · next ${nx}`;
          if (c.next_run) {
            sub.title = new Date(c.next_run * 1000).toLocaleString();
          }
          toggle.checked = (c.active !== 0);
        });
      };
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      del.dataset.action = 'delete';
      del.onclick = () => {
        confirmModal('Delete this scheduled task?', 'Delete', async () => {
          await api(`/api/crons/${c.id}`, { method: 'DELETE' });
          renderCrons();
        }, 'Cancel');
      };
      const runNow = el('button', 'btn btn--sm btn--ghost', 'Run now');
      runNow.onclick = async () => {
        try { await api(`/api/crons/${c.id}/run`, { method: 'POST' }); toast('triggered'); }
        catch (e) { toast(String(e.message||e), {error:true}); }
      };
      row.append(toggle, mainEl, edit, del, runNow);
      cronList.appendChild(row);
      /* gh #69: one cron's run history, fetched on first open —
         each closed run as status · trigger · time, newest first. */
      const hist = el('details', 'cron-history');
      hist.appendChild(el('summary', null, 'Run history'));
      const histBody = el('div', 'cron-history__body');
      hist.appendChild(histBody);
      hist.ontoggle = async () => {
        if (!hist.open || hist.dataset.loaded) return;
        hist.dataset.loaded = '1';
        try {
          const runs = (await api(`/api/crons/${c.id}/runs`)).items || [];
          if (!runs.length) {
            histBody.appendChild(el('div', 'cron-history__empty',
              'No runs yet.'));
            return;
          }
          runs.forEach((r) => {
            const when = new Date(r.started_at * 1000).toLocaleString();
            histBody.appendChild(el('div', 'cron-history__row',
              `${r.status} · ${r.triggered_by} · ${when}`));
          });
        } catch (e) {
          hist.dataset.loaded = '';
          histBody.appendChild(el('div', 'cron-history__empty',
            'Could not load runs.'));
        }
      };
      cronList.appendChild(hist);
    });
  };
  const cronAdd = el('button', 'btn btn--sm btn--primary', 'Add');
  cronAdd.id = 'cron-add';
  cronAdd.onclick = () => {
    modalForm('New scheduled task', [
      { key: 'prompt', label: 'Prompt', value: '' },
      { key: 'cron', label: 'Every (seconds, or HH:MM daily)', value: '' },
      { key: 'active', label: 'Active', type: 'checkbox', value: true },
    ], async (vals) => {
      if (!vals.prompt || !vals.prompt.trim()) throw new Error('prompt required');
      await api('/api/crons', { body: { prompt: vals.prompt.trim(), cron: vals.cron, active: !!vals.active } });
      renderCrons();
    });
  };
  sched.append(cronAdd, cronList);
  gag.appendChild(sched);
  renderCrons();
  drawEventTasks(sched);

  /* Proactive sub-section */
  const gpro = el('div', 'settings-group settings-proactive');
  gpro.appendChild(el('h3', null, 'Proactive'));
  gpro.appendChild(groupLede('How much your agent may reach out unasked, '
    + 'and when it should stay quiet.'));
  const dialField = el('div', 'field');
  const dialLabel = el('label', null, 'Proactive');
  dialLabel.htmlFor = 'set-proactive';
  dialField.appendChild(dialLabel);
  const dial = el('select');
  dial.id = 'set-proactive';
  ['off', 'only-important', 'all'].forEach((v) => {
    const o = el('option', null, v); o.value = v;
    if ((s.proactive || 'only-important') === v) o.selected = true;
    dial.appendChild(o);
  });
  dialField.appendChild(dial);
  gpro.appendChild(dialField);

  const qh = (typeof s.quiet_hours === 'object' && s.quiet_hours) ? s.quiet_hours
    : { on: false, start: '01:00', end: '05:00' };
  /* a switch with its window beside it: "Quiet hours  from 01:00 to
     05:00". ids kept: the suites and the label bindings address them. */
  const qhWrap = el('div', 'field settings-quiet');
  const qhSw = el('label', 'switch');
  const qhOn = el('input'); qhOn.type = 'checkbox'; qhOn.checked = !!qh.on;
  qhOn.id = 'set-qh-on';
  qhSw.append(qhOn, el('span', 'toggle'), el('span', 'switch__label', 'Quiet hours'));
  const qhStart = el('input'); qhStart.type = 'time'; qhStart.value = qh.start || '01:00';
  qhStart.id = 'set-qh-start';
  qhStart.setAttribute('aria-label', 'Quiet hours start');
  const qhEnd = el('input'); qhEnd.type = 'time'; qhEnd.value = qh.end || '05:00';
  qhEnd.id = 'set-qh-end';
  qhEnd.setAttribute('aria-label', 'Quiet hours end');
  const qhTimes = el('div', 'settings-quiet__times');
  qhTimes.append(document.createTextNode('from'), qhStart,
    document.createTextNode('to'), qhEnd);
  qhWrap.append(qhSw, qhTimes);
  qhWrap.appendChild(el('div', 'field__hint',
    'Messages composed in this window wait until it ends; nothing is lost.'));
  gpro.appendChild(qhWrap);
  gpro.appendChild(buildTickerControls({
    idPrefix: 'set-ticker',
    enabled: !!s.scrolling_headlines,
    chars: s.scrolling_headlines_chars,
    days: s.scrolling_headlines_days,
  }));
  const fcField = el('div', 'field');
  const fcSw = el('label', 'switch');
  const fcCb = el('input');
  fcCb.type = 'checkbox';
  fcCb.id = 'set-show-feed-count';
  fcCb.checked = s.show_feed_count !== false;
  fcSw.append(fcCb, el('span', 'toggle'), el('span', 'switch__label', 'Show new Feed item count'));
  fcField.append(fcSw, el('div', 'field__hint',
    'Show the unread count badge on the Feed navigation icon. Hiding it does not disable the Feed or notifications.'));
  fcCb.onchange = async () => {
    const want = fcCb.checked;
    try {
      await api('/api/settings', { method: 'PUT', body: { show_feed_count: want } });
      if (state.user) state.user.show_feed_count = want;
      setFeedBadge(state.feedUnseen || 0);
      toast(want ? 'Feed count badge shown' : 'Feed count badge hidden');
    } catch (e) {
      fcCb.checked = !want;
      toast(String(e.message || e), { error: true });
    }
  };
  gpro.appendChild(fcField);

  const hint = el('div', 'field__hint', '');
  const nextDigestText = (nl) => {
    const v = Number(nl || 0);
    if (!v) return 'Next digest: within 24 hours';
    try { return 'Next digest: ' + new Date(v * 1000).toLocaleString(); }
    catch (e) { return 'Next digest: within 24 hours'; }
  };
  const hintEl = el('div', 'field__hint', nextDigestText(s.nightly_last));
  gpro.appendChild(hintEl);
  /* gh #67: the heartbeat checklist is HEARTBEAT.md itself; the
     schedule belongs to the server (heartbeat_tick_s), never to this
     file. The count parses the same rule the server uses: body lines
     under "## Checks"; parenthetical guidance is not a check. */
  const hbChecks = (text) => {
    const lines = String(text || '').split('\n');
    const start = lines.findIndex((l) => /^##\s*checks\b/i.test(l.trim()));
    if (start < 0) return 0;
    let n = 0;
    for (const l of lines.slice(start + 1)) {
      const t = l.trim();
      if (t.startsWith('#')) break;
      if (!t || (t.startsWith('(') && t.endsWith(')'))) continue;
      n += 1;
    }
    return n;
  };
  const hbRow = el('div', 'field settings-heartbeat');
  const hbText = el('span', 'settings-heartbeat__status',
                   'Heartbeat: loading…');
  const hbEdit = el('button', 'btn btn--sm btn--ghost', 'Edit checks…');
  hbEdit.onclick = () => memGuard(() => load('HEARTBEAT'));
  hbRow.append(hbText, hbEdit);
  gpro.appendChild(hbRow);
  const tickMin = Math.round(Number(s.heartbeat_tick_s || 1800) / 60);
  api('/api/memory/HEARTBEAT').then((m) => {
    const n = hbChecks(m.text);
    hbText.textContent = 'Heartbeat: '
      + (n ? n + ' scheduled check' + (n === 1 ? '' : 's') : 'no checks yet')
      + ' — runs about every ' + tickMin + ' minutes';
  }).catch(() => {
    hbText.textContent = 'Heartbeat — runs about every ' + tickMin
      + ' minutes';
  });

  const errEl = el('div', 'field__hint', '');
  errEl.style.color = 'var(--danger)';
  gpro.appendChild(errEl);

  const applyProactive = async (patch) => {
    errEl.textContent = '';
    try {
      await api('/api/settings', { method: 'PUT', body: patch });
    } catch (e) {
      errEl.textContent = String(e.message || e);
      // keep stored values displayed: reload settings
      try {
        const fresh = await api('/api/settings');
        if (fresh.proactive) dial.value = fresh.proactive;
        const fqh = (typeof fresh.quiet_hours === 'object' && fresh.quiet_hours) ? fresh.quiet_hours : qh;
        qhOn.checked = !!fqh.on;
        qhStart.value = fqh.start || '01:00';
        qhEnd.value = fqh.end || '05:00';
        hintEl.textContent = nextDigestText(fresh.nightly_last);
      } catch (e2) { /* keep */ }
    }
  };

  dial.onchange = () => applyProactive({ proactive: dial.value });
  qhOn.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });
  qhStart.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });
  qhEnd.onchange = () => applyProactive({ quiet_hours: { on: qhOn.checked, start: qhStart.value, end: qhEnd.value } });

  /* Interests: what the agent has picked up from your chats. Its own
     group (it used to sit between the subagent model and Skills). */
  const gint = el('div', 'settings-group settings-interests');
  gint.appendChild(el('h3', null, 'Interests'));
  gint.appendChild(groupLede('Topics your agent has picked up from your '
    + 'chats. It uses them to write Feed posts and, when Proactive allows, '
    + 'to check in. Remove one and it stays removed, even reworded.'));
  drawInterests(gint);

  /* a section rail: the form is long, so each group is one click away and
     the rail follows the scroll (a sticky column on desktop, a scrolling
     chip row on a phone). */
  const gacc = typeof accessSettingsGroup === 'function' ? accessSettingsGroup() : null;
  const gnot = typeof notificationsSettingsGroup === 'function' ? notificationsSettingsGroup() : null;
  const gnod = typeof nodesSettingsGroup === 'function' ? nodesSettingsGroup() : null;
  const gsys = typeof systemSettingsGroup === 'function' ? systemSettingsGroup() : null;
  const gapp = androidSettingsGroup();
  const groups = [g1, gag, gpro, gint, g3, gsec, ...(gacc ? [gacc] : []), ...(gnot ? [gnot] : []), ...(gnod ? [gnod] : []), ...(gsys ? [gsys] : []), gapp, g2];
  groups.splice(1, 0, extensionControl(true));
  const layout = el('div', 'settings-layout');
  const rail = el('nav', 'settings-nav');
  rail.setAttribute('aria-label', 'Settings sections');
  const body = el('div', 'settings-body');
  const railBtns = new Map();
  groups.forEach((g) => {
    const label = g.querySelector('h3').textContent;
    g.id = 'settings-' + label.toLowerCase().replace(/[^a-z0-9]+/g, '-');
    const b = el('button', null, label);
    b.type = 'button';
    b.onclick = () => g.scrollIntoView({ block: 'start' });
    rail.appendChild(b);
    railBtns.set(g, b);
    body.appendChild(g);
  });
  layout.append(rail, body);
  root.append(pageHead('Settings',
    'Connect a model, shape your agent, and decide what it may do.'), layout);
  if (draw._io) draw._io.disconnect();
  draw._io = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (en.isIntersecting) {
        railBtns.forEach((btn) => btn.classList.remove('is-active'));
        railBtns.get(en.target).classList.add('is-active');
      }
    });
  }, { root: $('.content'), rootMargin: '-8% 0px -75% 0px' });
  groups.forEach((g) => draw._io.observe(g));
  railBtns.get(g1).classList.add('is-active');
  if (state.pendingSettingsSection) {
    const secId = `settings-${state.pendingSettingsSection}`;
    state.pendingSettingsSection = null;
    const secEl = document.getElementById(secId);
    if (secEl) {
      secEl.scrollIntoView({ block: 'start' });
      railBtns.forEach((btn) => btn.classList.remove('is-active'));
      const rb = railBtns.get(secEl);
      if (rb) rb.classList.add('is-active');
    }
  }
  load('MEMORY');
}
