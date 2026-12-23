/* Settings -> Notifications: master and per-category Android/device
   notification controls (#40).

   Classic script, shared global scope; loaded before settings.js. Uses DOM
   helpers only (zero innerHTML). Syncs with server-side pre-dispatch
   preferences (/api/notifications/preferences) and, when inside the Android
   app (window.TroubadourNotify), mirrors preferences locally and exposes
   native Android notification & per-channel OS settings. */

function notificationsSettingsGroup() {
  const g = el('div', 'settings-group settings-notifications');
  g.appendChild(el('h2', null, 'Notifications'));
  g.appendChild(groupLede(
    'Choose which events alert your Android device. Routine background work '
    + 'and inter-agent chatter stay quiet by default. Turning off a category '
    + 'silences device alerts only — it never hides Feed posts, chat history, '
    + 'or the Feed badge.'));

  const body = el('div', 'notify-prefs');
  body.appendChild(el('p', 'field__hint', 'Loading notification preferences…'));
  g.appendChild(body);

  const bridge = (typeof window !== 'undefined' && window.TroubadourNotify)
    ? window.TroubadourNotify
    : null;

  const syncBridge = (prefs) => {
    if (!bridge || typeof bridge.syncPreferences !== 'function') return;
    try {
      bridge.syncPreferences(JSON.stringify({
        enabled: !!prefs.enabled,
        categories: prefs.categories || {},
      }));
    } catch (e) { /* bridge unavailable */ }
  };

  const render = (data) => {
    body.textContent = '';
    const statePrefs = {
      enabled: data.enabled !== false,
      categories: Object.assign({}, data.categories || {}),
    };
    const channels = Array.isArray(data.channels) ? data.channels : [];
    syncBridge(statePrefs);

    /* Android OS permission & settings bar (only inside the Android shell). */
    if (bridge && typeof bridge.isAndroid === 'function' && bridge.isAndroid()) {
      let perm = 'granted';
      try {
        if (typeof bridge.permissionState === 'function') {
          perm = String(bridge.permissionState() || 'granted');
        }
      } catch (e) { perm = 'unknown'; }

      const osRow = el('div', 'notify-os-row' + (perm === 'granted' ? '' : ' notify-os-row--blocked'));
      const osMain = el('div', 'g__main');
      const osTitle = perm === 'granted'
        ? 'Android notifications are allowed by the system'
        : 'Android notifications are currently blocked in system settings';
      osMain.appendChild(el('div', null, osTitle));
      osMain.appendChild(el('div', 'field__hint',
        perm === 'granted'
          ? 'Fine-tune sound, vibration, or lock-screen visibility per channel in Android settings.'
          : 'Enable notifications for Troubadour in Android settings to receive alerts on this device.'));
      const osBtn = el('button', 'btn btn--sm btn--ghost', 'Open Android settings');
      osBtn.type = 'button';
      osBtn.onclick = () => {
        try { bridge.openSystemSettings(''); } catch (e) { /* ignore */ }
      };
      osRow.append(osMain, osBtn);
      body.appendChild(osRow);
    }

    const errEl = el('div', 'field__hint', '');
    errEl.style.color = 'var(--danger)';

    const catControls = [];
    const updateDisabled = () => {
      catControls.forEach(({ cb, row }) => {
        cb.disabled = !statePrefs.enabled;
        row.classList.toggle('is-muted', !statePrefs.enabled);
      });
    };

    const persist = async (patch, rollback) => {
      errEl.textContent = '';
      try {
        const res = await api('/api/notifications/preferences', {
          method: 'PUT',
          body: patch,
        });
        statePrefs.enabled = res.enabled !== false;
        statePrefs.categories = Object.assign({}, res.categories || {});
        syncBridge(statePrefs);
        updateDisabled();
      } catch (e) {
        if (rollback) rollback();
        errEl.textContent = String(e.message || e);
        toast(String(e.message || e), { error: true });
      }
    };

    /* Master switch. */
    const masterRow = el('div', 'notify-master');
    const masterCb = el('input');
    masterCb.id = 'notify-master-cb';
    masterCb.type = 'checkbox';
    masterCb.checked = statePrefs.enabled;
    masterCb.dataset.notifyMaster = '1';
    masterCb.setAttribute('aria-label', 'Enable device notifications');
    const masterMain = el('label', 'g__main notify-toggle');
    masterMain.htmlFor = masterCb.id;
    masterMain.appendChild(el('div', null, 'Enable device notifications'));
    masterMain.appendChild(el('div', 'field__hint',
      'Master switch. Turn off to silence every Android notification while keeping all in-app updates intact.'));
    masterCb.onchange = () => {
      const prev = statePrefs.enabled;
      statePrefs.enabled = masterCb.checked;
      updateDisabled();
      persist({ enabled: masterCb.checked }, () => {
        statePrefs.enabled = prev;
        masterCb.checked = prev;
        updateDisabled();
      });
    };
    masterRow.append(masterCb, masterMain);
    body.appendChild(masterRow);

    /* Per-category toggles. */
    const list = el('div', 'notify-categories');
    channels.forEach((ch) => {
      const row = el('div', 'notify-category');
      const cb = el('input');
      cb.id = 'notify-cat-' + ch.key;
      cb.type = 'checkbox';
      cb.checked = statePrefs.categories[ch.key] !== false;
      cb.dataset.notifyCategory = ch.key;
      cb.setAttribute('aria-label', ch.label || ch.key);

      const main = el('label', 'g__main notify-toggle');
      main.htmlFor = cb.id;
      main.appendChild(el('div', null, ch.label || ch.key));
      if (ch.description) {
        main.appendChild(el('div', 'field__hint', ch.description));
      }

      cb.onchange = () => {
        const prev = statePrefs.categories[ch.key] !== false;
        statePrefs.categories[ch.key] = cb.checked;
        persist({ categories: { [ch.key]: cb.checked } }, () => {
          statePrefs.categories[ch.key] = prev;
          cb.checked = prev;
        });
      };

      row.append(cb, main);
      if (bridge && typeof bridge.openSystemSettings === 'function' && ch.channel_id) {
        const chBtn = el('button', 'btn btn--sm btn--ghost', 'Channel');
        chBtn.type = 'button';
        chBtn.title = 'Open Android channel settings for ' + (ch.label || ch.key);
        chBtn.onclick = () => {
          try { bridge.openSystemSettings(ch.channel_id); } catch (e) { /* ignore */ }
        };
        row.appendChild(chBtn);
      }
      catControls.push({ cb, row });
      list.appendChild(row);
    });
    body.append(list, errEl);
    updateDisabled();
  };

  api('/api/notifications/preferences').then(render).catch((e) => {
    body.textContent = '';
    body.appendChild(el('p', 'field__hint',
      'Could not load notification preferences: ' + String(e.message || e)));
  });

  return g;
}
