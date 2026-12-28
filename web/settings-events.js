'use strict';

/* Event tasks share the settings panel with scheduled work. */
function drawEventTasks(parent) {
  const panel = el('section', 'event-tasks');
  parent.appendChild(panel);
  const pending = new Map();
  let version = 0;

  function resolveFocus(intent) {
    if (!intent) return null;
    const byId = (id, act) => (id != null
      ? panel.querySelector(
        `.event-task[data-trigger-id="${CSS.escape(String(id))}"] [data-event-action="${act}"]`)
      : null);
    if (intent.kind === 'refresh') return panel.querySelector('[data-event-action="refresh"]');
    if (intent.kind === 'toggle') {
      return byId(intent.id, 'toggle') || panel.querySelector('[data-event-action="refresh"]');
    }
    if (intent.kind === 'test') {
      const btn = byId(intent.id, 'test');
      if (btn && !btn.disabled) return btn;
      return byId(intent.id, 'toggle') || panel.querySelector('[data-event-action="refresh"]');
    }
    if (intent.kind === 'delete') {
      return byId(intent.nextId, 'delete') || byId(intent.prevId, 'delete')
        || panel.querySelector('[data-event-action="refresh"]')
        || document.querySelector('#main-content');
    }
    return null;
  }

  function restore(target) {
    if (!target || !target.isConnected) return;
    if (target.tabIndex < 0 && !target.matches('button, input, select, textarea, a[href]')) {
      target.tabIndex = -1;
    }
    focusAndReveal(target, 'center');
  }

  async function refresh(focusIntent = null) {
    const request = ++version;
    const title = el('h3', null, 'Event tasks');
    const reload = el('button', 'btn btn--sm btn--ghost', 'Refresh');
    reload.dataset.eventAction = 'refresh';
    reload.onclick = () => refresh(panel.contains(document.activeElement) ? { kind: 'refresh' } : null);
    const head = el('div', 'event-tasks__head');
    head.append(title, reload);
    let state;
    try { state = await api('/api/triggers'); }
    catch (err) {
      if (request === version) {
        const active = document.activeElement;
        const shouldRestore = !!(focusIntent && (active === document.body || panel.contains(active)));
        panel.replaceChildren(head, groupLede('Could not load event tasks.'));
        if (shouldRestore) restore(resolveFocus({ kind: 'refresh' }));
      }
      return;
    }
    if (request !== version) return;
    const active = document.activeElement;
    const shouldRestore = !!(focusIntent && (active === document.body || panel.contains(active)));
    if (!state.items.length && state.listener === 'disabled') {
      panel.replaceChildren();
      if (shouldRestore) restore(resolveFocus(focusIntent));
      return;
    }
    panel.replaceChildren(head);
    if (!state.items.length) {
      panel.appendChild(groupLede('Ask in chat to register an event task for a local script.'));
      if (shouldRestore) restore(resolveFocus(focusIntent));
      return;
    }
    const health = { ready: 'Local listener ready', disabled: 'Local delivery disabled on this server',
      unavailable: 'Local listener unavailable' };
    const local = state.items.some(item => item.source !== 'webhook');
    const info = local ? health[state.listener]
      : state.listener === 'disabled' ? 'Event delivery disabled on this server' : 'Webhook delivery enabled';
    panel.appendChild(groupLede(info + (state.paused ? ' · Agent paused' : '')));
    for (let idx = 0; idx < state.items.length; idx += 1) {
      const item = state.items[idx];
      const nextId = idx + 1 < state.items.length ? state.items[idx + 1].id : null;
      const prevId = idx > 0 ? state.items[idx - 1].id : null;
      const row = el('article', 'cron-row event-task');
      row.dataset.triggerId = String(item.id);
      const titleEl = el('strong', null, item.prompt);
      const when = item.last_event ? new Date(item.last_event * 1000).toLocaleString() : '';
      const last = item.last_run ? 'Run #' + item.last_run + ' · ' + item.last_status : 'No runs yet';
      const details = [item.active ? 'Active' : 'Paused', last, item.queued + ' queued'];
      row.append(titleEl, el('div', 'event-task__info', details.join(' · ')));
      const source = { webhook: 'Signed webhook', script: 'Local script', sse: 'Event stream', poll: 'Polling' };
      let status = source[item.source];
      if (item.active && !state.paused && state.listener !== 'disabled'
          && (item.source === 'sse' || item.source === 'poll')) {
        status += ' · ' + (item.lifecycle ? 'Last recorded state: ' + item.lifecycle : 'Waiting to start');
        if (item.retry_at > Date.now() / 1000) {
          status += ' · Retry after ' + new Date(item.retry_at * 1000).toLocaleString();
        }
      }
      row.appendChild(el('div', 'event-task__info', status));
      if (when) row.appendChild(el('div', 'event-task__info', 'Last event ' + when));
      if (item.failures) row.appendChild(el('div', 'cron-failing',
        item.failures + ' failed or interrupted ' + (item.failures === 1 ? 'run' : 'runs')));
      const actions = el('div', 'event-task__actions');
      const toggle = el('button', 'btn btn--sm btn--ghost', item.active ? 'Pause' : 'Resume');
      toggle.dataset.eventAction = 'toggle';
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      del.dataset.eventAction = 'delete';
      async function change(options, intent, origin) {
        toggle.disabled = del.disabled = true;
        try {
          await api('/api/triggers/' + item.id, options);
          await refresh(intent);
        } catch (err) {
          toast('Could not change the event task.', { error: true });
          toggle.disabled = del.disabled = false;
          if (intent && origin && (document.activeElement === document.body || panel.contains(document.activeElement))) {
            restore(origin);
          }
          return;
        } finally {
          toggle.disabled = del.disabled = false;
        }
      }
      toggle.onclick = () => change(
        { method: 'PUT', body: { active: !item.active } },
        panel.contains(document.activeElement) ? { kind: 'toggle', id: item.id } : null,
        toggle);
      del.onclick = () => confirmModal('Delete this event task and its queued events? A running turn may finish.',
        'Delete', () => change(
          { method: 'DELETE' },
          { kind: 'delete', nextId, prevId },
          del), 'Cancel');
      const test = el('button', 'btn btn--sm btn--ghost', 'Test');
      test.dataset.eventAction = 'test';
      test.disabled = !item.active || state.paused || state.listener === 'disabled';
      test.onclick = () => confirmModal(
        'Run this task with a sample event? It can use the model and send notifications. ' +
        'This does not contact the event source.', 'Run test', async () => {
          if (test.disabled || !panel.contains(test)) return;
          test.disabled = true;
          if (!pending.has(item.id)) {
            const bytes = crypto.getRandomValues(new Uint8Array(16));
            pending.set(item.id, Array.from(bytes, b => b.toString(16).padStart(2, '0')).join(''));
          }
          try {
            const result = await api('/api/triggers/' + item.id + '/test',
              { body: { request_id: pending.get(item.id) } });
            pending.delete(item.id);
            toast('Test accepted as run #' + result.run_id + '. Refresh to check the result.');
            await refresh({ kind: 'test', id: item.id });
          } catch (err) {
            toast(err.message, { error: true });
            test.disabled = false;
            if (document.activeElement === document.body || panel.contains(document.activeElement)) {
              restore(test);
            }
          }
        }, 'Cancel');
      actions.append(toggle, test, del);
      row.appendChild(actions);
      panel.appendChild(row);
    }
    if (shouldRestore) restore(resolveFocus(focusIntent));
  }
  refresh();
}
