/* Core account control. Never supplied by an extension or a chat message. */
'use strict';

function extensionControl(settings) {
  const root = el('div', settings ? 'settings-group' : 'extension-quick');
  if (settings) {
    root.append(el('h3', null, 'Extensions'), groupLede('Safe Mode pauses extensions across your account. '
      + 'It keeps your chats and installed packages. It cannot undo completed actions or stop unrelated commands.'));
  }
  const status = el('span', 'extension-status');
  status.setAttribute('role', 'status');
  const button = el('button', 'btn btn--sm btn--ghost');
  button.type = 'button';
  const row = el('div', 'extension-actions');
  row.append(status, button);
  root.appendChild(row);
  let busy = false;
  let current;
  async function refresh(body) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    button.textContent = body ? 'Updating…' : 'Checking…';
    try {
      current = await api('/api/extensions/safe', body ? { body } : {});
      const stopping = current.safe && current.active > 0;
      status.textContent = current.admin ? 'Paused by administrator'
        : stopping ? 'Stopping extensions…' : current.safe ? 'Extensions paused' : '';
      button.hidden = current.admin;
      if (!current.admin && current.safe && !settings && !stopping) {
        button.textContent = 'Manage';
        button.onclick = () => {
          state.pendingSettingsSection = 'extensions';
          nav('settings');
        };
        return;
      }
      button.textContent = stopping ? 'Check progress' : current.safe ? 'Resume extensions' : 'Pause extensions';
      button.onclick = () => refresh(stopping ? null : current.safe
        ? { safe: false, generation: current.generation } : { safe: true });
    } catch (error) {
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
    document.querySelectorAll('.extension-actions').forEach(row => row.refreshStatus?.());
  }
}
window.addEventListener('focus', refreshExtensionControls);
document.addEventListener('visibilitychange', refreshExtensionControls);
