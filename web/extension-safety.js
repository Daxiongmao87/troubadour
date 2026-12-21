/* Core account control. Never supplied by an extension or a chat message. */
'use strict';

function extensionStateLabel(state) {
  return state.admin ? 'Paused by administrator'
    : state.safe && state.active > 0 ? 'Stopping extensions…'
      : state.safe ? 'Extensions paused' : '';
}

function extensionChatStatus() {
  const status = el('p', 'extension-status extension-chat-status');
  status.setAttribute('role', 'status');
  status.dataset.extensionRefresh = '';
  let busy = false;
  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      status.textContent = extensionStateLabel(await api('/api/extensions/safe'));
    } catch (_) {
      status.textContent = 'Extension status unavailable';
    } finally {
      busy = false;
    }
  }
  status.refreshStatus = refresh;
  refresh();
  return status;
}

function extensionControl() {
  const root = el('div', 'settings-group');
  root.append(el('h3', null, 'Extensions'), groupLede('Safe Mode pauses extensions across your account. '
    + 'It keeps your chats and installed packages. It cannot undo completed actions or stop unrelated commands.'));
  const status = el('span', 'extension-status');
  status.setAttribute('role', 'status');
  const button = el('button', 'btn btn--sm btn--ghost');
  button.type = 'button';
  const row = el('div', 'extension-actions');
  row.dataset.extensionRefresh = '';
  row.append(status, button);
  root.appendChild(row);
  const list = el('div', 'extension-list');
  root.appendChild(list);
  let busy = false;
  let current;
  let rendered;
  async function refresh(body, grant = false) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    button.textContent = body ? 'Updating…' : 'Checking…';
    try {
      if (body) {
        current = await api(grant ? '/api/extensions/grant' : '/api/extensions/safe', { body });
      }
      current = await api('/api/extensions/packages');
      const snapshot = JSON.stringify(current);
      if (snapshot !== rendered) {
        renderExtensionList(list, current, patch => refresh(patch, true));
        rendered = snapshot;
      }
      const stopping = current.safe && current.active > 0;
      status.textContent = extensionStateLabel(current);
      button.hidden = current.admin;
      button.textContent = stopping ? 'Check progress' : current.safe ? 'Resume extensions' : 'Pause extensions';
      button.onclick = () => refresh(stopping ? null : current.safe
        ? { safe: false, generation: current.generation } : { safe: true });
    } catch (error) {
      rendered = undefined;
      list.replaceChildren();
      status.textContent = 'Extension status unavailable';
      button.hidden = false;
      button.textContent = 'Retry';
      button.onclick = () => refresh();
      if (body) toast(error.message, { error: true });
    } finally {
      button.disabled = false;
      busy = false;
    }
  }
  refresh();
  row.refreshStatus = () => refresh();
  return root;
}

function refreshExtensionControls() {
  if (!document.hidden) {
    document.querySelectorAll('[data-extension-refresh]').forEach(node => node.refreshStatus());
  }
}
window.addEventListener('focus', refreshExtensionControls);
document.addEventListener('visibilitychange', refreshExtensionControls);

function renderExtensionList(list, state, change) {
  const expanded = new Set(Array.from(list.querySelectorAll('details[open]'), d => d.dataset.digest));
  const focused = document.activeElement?.closest('.extension-item')?.querySelector('details')?.dataset.digest;
  list.replaceChildren();
  if (!state.packages.length) {
    list.appendChild(groupLede('No extensions installed.'));
    return;
  }
  if (!state.configured) list.appendChild(groupLede('Execution is unavailable on this server.'));
  for (const pkg of state.packages) {
    const name = `${pkg.id} ${pkg.version}`;
    const item = el('section', 'extension-item');
    const row = el('div', 'extension-actions');
    const supported = pkg.scope === 'account' && pkg.capabilities.includes('tool');
    const status = pkg.enabled ? (state.safe ? 'Suspended' : state.configured ? 'Enabled' : 'Unavailable')
      : supported ? 'Disabled' : 'Staged only';
    row.append(el('strong', null, name), el('span', 'extension-status', status));
    item.appendChild(row);
    const r = pkg.resources;
    const details = el('details');
    details.dataset.digest = pkg.digest;
    details.open = expanded.has(pkg.digest);
    details.append(el('summary', null, 'Package details'),
      groupLede(`${pkg.scope} · ${pkg.capabilities.join(', ') || 'No capabilities'} · No network`),
      groupLede(`${r.cpu_millis} millicores · ${r.memory_bytes} bytes · ${r.processes} processes · ${r.seconds} seconds`),
      el('code', null, 'SHA-256 ' + pkg.digest));
    item.appendChild(details);
    if (!state.safe && supported && (state.configured || pkg.enabled)) {
      const action = el('button', 'btn btn--ghost btn--sm', pkg.enabled ? 'Disable' : 'Enable');
      action.type = 'button';
      action.setAttribute('aria-label', action.textContent + ' ' + name);
      const submit = () => change({ digest: pkg.digest, enabled: !pkg.enabled, generation: state.generation });
      action.onclick = () => {
        if (pkg.enabled) submit();
        else confirmModal(`Enable ${name} for all chats and background tasks? This replaces any active version and permits the tool to receive conversation data. Review the package and its resource requests first.`,
          'Enable tool', submit, 'Cancel');
      };
      row.appendChild(action);
    }
    list.appendChild(item);
    if (focused === pkg.digest) item.querySelector('button, summary')?.focus();
  }
}
