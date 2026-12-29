/* Settings -> Nodes: cross-platform remote execution nodes management (#80).

   Classic script, shared global scope; loaded before settings.js. Uses DOM
   helpers only (zero innerHTML). Handles:
   - Downloading instance-branded platform packages (no embedded credentials)
   - Approving one-time browser pairing codes (including /#enroll=<code> links)
   - Inspecting live node status, OS/arch, capabilities, leases, and audit logs
   - Least-privilege permission toggles with explicit unrestricted-shell disclosure
   - Pausing, resuming, disconnecting, and revoking devices
*/

const NODE_PERM_META = [
  ['sysinfo', 'System info', 'OS, CPU, memory, disk, and capability discovery.'],
  ['fs_read', 'Read files', 'List directories and read files inside allowed paths.'],
  ['fs_write', 'Write files', 'Create or overwrite files inside allowed paths.'],
  ['file_transfer', 'File transfer', 'Upload and download bounded files (<= 10 MiB) inside allowed paths.'],
  ['shell_readonly', 'Read-only commands', 'Run allowlisted inspection commands (ls, cat, git status, etc.).'],
  ['shell', 'Unrestricted shell', 'Run arbitrary terminal commands on this machine.'],
  ['app_launch', 'Launch applications', 'Open local files or apps using the OS launcher.'],
  ['desktop', 'Share screen', 'Each approved screenshot goes to your configured model provider. Turning this off also removes control.'],
  ['desktop_control', 'Control screen', 'Allow input only while sharing. Requires an interactive helper and a desktop lease.'],
];

/* Presence refresh (#84): /api/nodes is fetched once when the panel mounts,
   so a node that drops afterwards kept showing Online until the panel was
   rebuilt. While the Nodes group is visible, presence is re-fetched every
   NODE_PRESENCE_POLL_MS and patched in place (see nodesSettingsGroup). */
const NODE_PRESENCE_POLL_MS = 15000;

function nodesSettingsGroup() {
  const g = el('div', 'settings-group settings-nodes');
  g.appendChild(el('h2', null, 'Nodes'));
  g.appendChild(groupLede(
    'Connect your own Windows, macOS, or Linux machines without SSH, inbound '
    + 'ports, or a VPN. Downloaded packages already know this server’s address '
    + 'and contain zero credentials — pair once via your browser, then grant '
    + 'only the permissions you want.'));

  /* 1. Download instance-branded node package */
  const dlCard = el('div', 'node-box');
  dlCard.appendChild(el('strong', null, 'Download Node'));
  dlCard.appendChild(el('div', 'field__hint',
    'Pre-configured for this server. No passwords, cookies, or device keys are embedded in the package.'));
  const dlRow = el('div', 'node-dl-row');
  const platSel = el('select', 'node-select');
  platSel.setAttribute('aria-label', 'Target platform');
  [
    ['linux-x86_64', 'Linux (x86_64)'],
    ['linux-arm64', 'Linux (ARM64)'],
    ['macos-arm64', 'macOS (Apple Silicon / ARM64)'],
    ['macos-x86_64', 'macOS (Intel / x86_64)'],
    ['windows-x86_64', 'Windows (x86_64)'],
  ].forEach(([val, lbl]) => {
    const o = el('option', null, lbl);
    o.value = val;
    platSel.appendChild(o);
  });
  const dlLink = el('a', 'btn btn--primary btn--sm', 'Download Node');
  const syncHref = () => {
    dlLink.href = '/api/nodes/package?platform=' + encodeURIComponent(platSel.value);
  };
  platSel.onchange = syncHref;
  syncHref();
  dlRow.append(platSel, dlLink);
  dlCard.appendChild(dlRow);

  /* 2. Approve one-time browser pairing code */
  const pairCard = el('div', 'node-box');
  pairCard.appendChild(el('strong', null, 'Pair a device'));
  pairCard.appendChild(el('div', 'field__hint',
    'Launch the downloaded node on your machine, then enter the one-time code it prints.'));
  const pairRow = el('div', 'node-pair-row');
  const codeInp = el('input', 'node-input');
  codeInp.type = 'text';
  codeInp.placeholder = 'ABCD-EFGH';
  codeInp.setAttribute('aria-label', 'One-time pairing code');
  if (state.pendingEnrollCode) {
    codeInp.value = state.pendingEnrollCode;
    state.pendingEnrollCode = null;
  }
  const nameInp = el('input', 'node-input');
  nameInp.type = 'text';
  nameInp.placeholder = 'Optional device name';
  nameInp.setAttribute('aria-label', 'Device display name');
  const pairBtn = el('button', 'btn btn--primary btn--sm', 'Approve device');
  pairBtn.type = 'button';
  const pairMsg = el('div', 'field__hint', '');
  pairRow.append(codeInp, nameInp, pairBtn);
  pairCard.append(el('p', 'field__hint',
    'When you pair a device with signed updates, it installs verified releases automatically when idle. '
    + 'You can turn this off on the device card. Pairing again keeps your previous choice.'),
  pairRow, pairMsg);

  /* 3. Connected & enrolled nodes list */
  const listWrap = el('div', 'node-list');
  listWrap.appendChild(el('p', 'field__hint', 'Loading nodes…'));

  /* Bumped on every full list rebuild so an in-flight presence refresh can
     tell its data is stale and drop it instead of patching a rebuilt list. */
  let listSeq = 0;
  const batch = el('button', 'btn btn--sm btn--primary', 'Update all eligible nodes');
  batch.type = 'button';
  batch.hidden = true;
  const candidates = () => Array.from(listWrap.querySelectorAll('[data-node-action="update"]'))
    .filter(button => !button.hidden && !button.disabled);
  const showBatch = () => { batch.hidden = candidates().length < 2; };
  batch.onclick = () => {
    // Snapshot the displayed offers. Each card submits its own digest now
    // and retains its own progress, reconnect result or rejection message.
    candidates().forEach(button => button.click());
  };
  listWrap.addEventListener('releasechange', showBatch);
  listWrap.addEventListener('releasecommitted', () => { listSeq += 1; });

  const loadNodes = async () => {
    const seq = ++listSeq;
    batch.hidden = true;
    listWrap.textContent = '';
    let nodes = [];
    try {
      const res = await api('/api/nodes');
      if (seq !== listSeq) return;
      nodes = Array.isArray(res.nodes) ? res.nodes : [];
    } catch (e) {
      if (seq !== listSeq) return;
      listWrap.appendChild(el('p', 'field__hint', 'Could not load nodes: ' + String(e.message || e)));
      return;
    }
    if (!nodes.length) {
      listWrap.appendChild(el('div', 'empty--section',
        'No remote nodes paired yet. Download a package above to connect your computer.'));
      return;
    }
    nodes.forEach((n) => listWrap.appendChild(renderNodeRow(n, loadNodes)));
    showBatch();
  };

  /* Presence refresh (#84). A full rebuild would reset expanded cards,
     in-progress edits, and armed confirmations, so presence updates patch
     each card's status chip (and the Disconnect button's enabled state) in
     place. The interval runs only while this group is visible, and stops
     when it scrolls out of view, the tab is hidden, or the group leaves the
     document. A refresh that fails marks every chip "Status unavailable"
     instead of leaving a stale Online on screen; the next good refresh
     restores the live status. If the node set itself changed (enrolled or
     revoked elsewhere), fall back to a full rebuild, which is the same
     refresh local actions already do. */
  const applyPresence = (nodes) => {
    const cards = Array.from(listWrap.querySelectorAll('.node-card'));
    const byId = new Map(nodes.map((n) => [String(n.id), n]));
    if (cards.length !== nodes.length
      || cards.some((c) => !byId.has(c.dataset.nodeId))) return false;
    cards.forEach((card) => {
      const n = byId.get(card.dataset.nodeId);
      card.querySelector('.node-release')?.paint(n);
      const chip = card.querySelector('.node-status');
      if (chip) {
        chip.textContent = n.status;
        chip.className = `chip node-status node-status--${n.status}`;
      }
      const info = card.querySelector('.node-reported');
      if (info) info.textContent = reportedNodeInfo(n);
      const disc = card.querySelector('[data-node-action="disconnect"]');
      if (disc) disc.disabled = !n.online;
    });
    return true;
  };
  const markPresenceStale = () => {
    listWrap.querySelectorAll('.node-release').forEach(panel => panel.paint(null));
    listWrap.querySelectorAll('.node-status').forEach((chip) => {
      chip.textContent = 'Status unavailable';
      chip.className = 'chip node-status node-status--unknown';
    });
  };
  let presenceTimer = null;
  let groupVisible = false;
  const stopPresencePoll = () => {
    if (presenceTimer !== null) { clearInterval(presenceTimer); presenceTimer = null; }
  };
  const refreshPresence = async () => {
    if (!g.isConnected) { stopPresencePoll(); presenceIO.disconnect(); return; }
    if (document.hidden) return;
    const seq = listSeq;
    try {
      const res = await api('/api/nodes');
      if (seq !== listSeq || !g.isConnected) return;
      const nodes = Array.isArray(res.nodes) ? res.nodes : [];
      if (!applyPresence(nodes)) await loadNodes();
    } catch (e) { if (seq === listSeq) markPresenceStale(); }
  };
  const startPresencePoll = () => {
    if (presenceTimer !== null || !groupVisible || document.hidden) return;
    refreshPresence();
    presenceTimer = setInterval(refreshPresence, NODE_PRESENCE_POLL_MS);
  };
  const presenceIO = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (en.target !== g) return;
      groupVisible = en.isIntersecting;
      if (groupVisible) startPresencePoll();
      else stopPresencePoll();
    });
  });
  presenceIO.observe(g);

  pairBtn.onclick = async () => {
    const code = (codeInp.value || '').trim();
    if (!code) {
      pairMsg.textContent = 'Enter the one-time pairing code shown by your node.';
      pairMsg.style.color = 'var(--danger)';
      return;
    }
    pairBtn.disabled = true;
    pairMsg.textContent = '';
    try {
      const res = await api('/api/nodes/enroll/approve', {
        method: 'POST',
        body: { user_code: code, name: (nameInp.value || '').trim() || undefined },
      });
      codeInp.value = '';
      nameInp.value = '';
      pairMsg.style.color = 'var(--success)';
      pairMsg.textContent = `Approved ${res.name} (${res.os}/${res.arch}). Waiting for it to connect…`;
      toast('device approved');
      setTimeout(loadNodes, 600);
    } catch (e) {
      pairMsg.style.color = 'var(--danger)';
      pairMsg.textContent = String(e.message || e);
    } finally {
      pairBtn.disabled = false;
    }
  };

  const presenceHint = el('p', 'field__hint',
    'Presence refreshes every ' + (NODE_PRESENCE_POLL_MS / 1000)
    + ' seconds while this section is visible. If a refresh fails, statuses '
    + 'show as Status unavailable instead of the last known value.');
  const screenPolicy = el('div', 'node-box');
  screenPolicy.appendChild(el('strong', null, 'Standing screen approval'));
  const toggle = el('input'); toggle.type = 'checkbox'; toggle.disabled = true;
  const label = el('label', 'node-perm-row'); label.append(toggle,
    el('span', null, 'Offer Allow always for screen sharing and control'));
  const hint = el('div', 'field__hint',
    'Off by default. Each approved capture is sent to your configured model provider. '
    + 'Allow always is separate for each node, screen view or input operation, and provider. '
    + 'Turning this off clears standing screen grants. Node permissions and local confirmation still apply.');
  screenPolicy.append(label, hint);
  api('/api/nodes/screen-policy', { meta: true }).then(({ value, offline }) => {
    if (offline) {
      hint.append(' Current permission unavailable offline; reconnect to change it.');
      return;
    }
    toggle.checked = value.standing === true; toggle.disabled = false;
  }).catch(e => toast(String(e.message || e), { error: true }));
  toggle.onchange = async () => {
    const wanted = toggle.checked; toggle.disabled = true;
    try {
      const p = await api('/api/nodes/screen-policy', { method: 'PUT', body: { standing: wanted } });
      toggle.checked = p.standing === true;
    } catch (e) {
      toggle.checked = !wanted; toast(String(e.message || e), { error: true });
    } finally { toggle.disabled = false; }
  };
  g.append(screenPolicy, dlCard, pairCard, batch, listWrap, presenceHint);
  loadNodes();
  return g;
}

function reportedNodeInfo(node) {
  return `${node.os}/${node.arch}`
    + (node.version ? ` · last reported v${node.version}` : ' · version unknown')
    + (node.desktop_lease ? ` · desktop lease: ${node.desktop_lease}` : '');
}

function renderNodeRow(node, refresh) {
  const card = el('div', 'node-card');
  card.dataset.nodeId = String(node.id);

  const head = el('div', 'node-card__head');
  const titleWrap = el('div', 'g__main');
  const nameRow = el('div', 'node-card__title');
  nameRow.append(
    el('strong', null, node.name),
    el('span', `chip node-status node-status--${node.status}`, node.status));
  titleWrap.append(
    nameRow,
    el('div', 'field__hint node-reported', reportedNodeInfo(node)));

  const acts = el('div', 'node-card__actions');
  if (!node.revoked_at) {
    const pauseBtn = el('button', 'btn btn--sm btn--ghost', node.paused ? 'Resume' : 'Pause');
    pauseBtn.type = 'button';
    pauseBtn.onclick = async () => {
      try {
        await api(`/api/nodes/${node.id}`, { method: 'PATCH', body: { paused: !node.paused } });
        toast(node.paused ? 'node resumed' : 'node paused');
        refresh();
      } catch (e) { toast(String(e.message || e), { error: true }); }
    };
    const discBtn = el('button', 'btn btn--sm btn--ghost', 'Disconnect');
    discBtn.type = 'button';
    discBtn.disabled = !node.online;
    discBtn.dataset.nodeAction = 'disconnect';
    discBtn.onclick = async () => {
      try {
        await api(`/api/nodes/${node.id}/disconnect`, { method: 'POST', body: {} });
        toast('node disconnected');
        refresh();
      } catch (e) { toast(String(e.message || e), { error: true }); }
    };
    const revBtn = el('button', 'btn btn--sm btn--danger-ghost', 'Revoke');
    revBtn.type = 'button';
    let armed = false;
    revBtn.onclick = async () => {
      if (!armed) { armed = true; revBtn.textContent = 'Confirm revoke?'; return; }
      try {
        await api(`/api/nodes/${node.id}/revoke`, { method: 'POST', body: {} });
        toast('device credential revoked');
        refresh();
      } catch (e) { toast(String(e.message || e), { error: true }); }
    };
    acts.append(pauseBtn, discBtn, revBtn);
  }
  head.append(titleWrap, acts);
  card.appendChild(head);
  if (!node.revoked_at) card.appendChild(nodeReleasePanel(node));

  if (node.revoked_at) {
    card.appendChild(el('div', 'field__hint',
      'Revoked — this device can no longer connect until explicitly re-enrolled.'));
    return card;
  }

  const guide = el('details', 'node-migration');
  guide.append(
    el('summary', null, 'Updating this device manually'),
    el('p', 'field__hint', 'Use Download Node on this server for the device’s OS and architecture. '
      + 'Let active sessions finish and stop the old node on that device.'),
    el('p', 'field__hint', 'Keep the old files for rollback. Preserve the state directory and OS keyring. '
      + 'Extract the new package into a clean folder at the original path.'),
    el('p', 'field__hint', 'Start it as the same OS user. Check that this device reconnects with the expected version. '
      + 'If asked for pairing, stop and check the server URL, account and saved state.'));
  card.appendChild(guide);

  /* Permissions & allowed paths disclosure */
  const details = el('details', 'node-perms');
  details.appendChild(el('summary', null, 'Permissions & allowed paths'));
  const perms = Object.assign({}, node.permissions || {});
  const shellWarn = el('div', 'node-shell-warn',
    'Warning: enabling Unrestricted shell allows commands that can bypass '
    + 'filesystem-level allowed-path restrictions unless OS-enforced isolation is used.');
  shellWarn.hidden = !perms.shell;

  const permGrid = el('div', 'node-perm-grid');
  let savingScreen = false;
  const syncScreen = () => {
    const view = permGrid.querySelector('[data-node-perm="desktop"]');
    const control = permGrid.querySelector('[data-node-perm="desktop_control"]');
    view.checked = !!perms.desktop;
    view.disabled = savingScreen;
    control.checked = !!perms.desktop && !!perms.desktop_control;
    control.disabled = savingScreen || !perms.desktop
      || (!control.checked && node.capabilities?.desktop_control !== true);
  };
  NODE_PERM_META.forEach(([key, label, hint]) => {
    const row = el('label', 'node-perm-row');
    const cb = el('input');
    cb.type = 'checkbox';
    cb.checked = !!perms[key];
    cb.dataset.nodePerm = key;
    cb.onchange = async () => {
      const screen = key === 'desktop' || key === 'desktop_control';
      const prev = !!perms[key];
      perms[key] = cb.checked;
      if (screen) {
        savingScreen = true;
        syncScreen();
      }
      if (key === 'shell') shellWarn.hidden = !cb.checked;
      try {
        await api(`/api/nodes/${node.id}`, {
          method: 'PATCH',
          body: { permissions: { [key]: cb.checked } },
        });
        if (key === 'desktop' && !cb.checked) perms.desktop_control = false;
        toast(`${label} ${cb.checked ? 'enabled' : 'disabled'}`);
      } catch (e) {
        perms[key] = prev;
        cb.checked = prev;
        if (key === 'shell') shellWarn.hidden = !prev;
        toast(String(e.message || e), { error: true });
      }
      if (screen) {
        savingScreen = false;
        syncScreen();
      }
    };
    const m = el('div', 'g__main');
    m.append(el('div', null, label), el('div', 'field__hint', hint));
    row.append(cb, m);
    permGrid.appendChild(row);
  });

  syncScreen();
  if (node.capabilities?.desktop_control !== true) {
    permGrid.appendChild(el('p', 'field__hint', 'Control unavailable. This node has no active input helper.'));
  }

  const pathsWrap = el('div', 'node-paths');
  pathsWrap.appendChild(el('label', 'field__hint',
    'Allowed directories (one per line; required before Read/Write/File transfer work):'));
  const pathsTa = el('textarea', 'node-paths__ta');
  pathsTa.rows = 2;
  pathsTa.value = (perms.allowed_paths || []).join('\n');
  const savePaths = el('button', 'btn btn--sm btn--ghost', 'Save allowed paths');
  savePaths.type = 'button';
  savePaths.onclick = async () => {
    const lines = pathsTa.value.split('\n').map(s => s.trim()).filter(Boolean);
    try {
      await api(`/api/nodes/${node.id}`, {
        method: 'PATCH',
        body: { permissions: { allowed_paths: lines } },
      });
      toast('allowed paths saved');
    } catch (e) { toast(String(e.message || e), { error: true }); }
  };
  pathsWrap.append(pathsTa, savePaths);

  details.append(shellWarn, permGrid, pathsWrap);
  card.appendChild(details);
  return card;
}

/* Update just the release controls. Preserve edits and focus between polls. */
function nodeReleasePanel(node) {
  const panel = el('div', 'node-release');
  const status = el('div', 'field__hint');
  status.setAttribute('role', 'status');
  const notes = el('details', 'node-release__notes');
  const text = el('div', 'field__hint');
  notes.append(el('summary', null, 'Release notes'), text);
  const progress = el('progress');
  progress.setAttribute('aria-label', 'Updating node');
  const install = el('button', 'btn btn--sm btn--primary', 'Update');
  install.type = 'button';
  install.dataset.nodeAction = 'update';
  const error = el('div', 'field__hint');
  error.setAttribute('role', 'alert');
  const auto = el('input');
  auto.type = 'checkbox';
  const label = el('label', 'field__hint');
  label.append(auto, ' Automatically update when idle');
  panel.append(status, notes, progress, install, label, error);
  let current = node;
  let sending = false;
  const changed = () => panel.dispatchEvent(new Event('releasechange', { bubbles: true }));
  panel.paint = (n) => {
    if (sending) return;
    current = n;
    if (n) {
      const info = panel.closest('.node-card')?.querySelector('.node-card__head .field__hint');
      if (info && !info.classList.contains('node-reported')) {
        info.textContent = n.os + '/' + n.arch + (n.version ? ' · v' + n.version : '')
          + (n.desktop_lease ? ' · desktop lease: ' + n.desktop_lease : '');
      }
    }
    const offer = n?.release;
    const job = n?.update;
    const running = job?.phase === 'installing';
    const busy = n?.desktop_lease || n?.reservations?.length || n?.release_busy;
    const eligible = !busy && n?.online && offer?.state === 'available' && n.status === 'online' && !running;
    const msg = [];
    auto.checked = !!n?.update_policy?.automatic;
    auto.disabled = !n || running;
    if (!n) msg.push('Update status unavailable.');
    else if (n.update_policy?.queued) msg.push(n.online
      ? 'Queued. Waiting for the node to be idle.'
      : 'Offline. Update check queued for reconnect.');
    else if (running) msg.push(`Updating to ${job.version}. Waiting for the node to reconnect.`);
    else {
      if (job?.phase === 'failed') msg.push(`Update to ${job.version} failed. Check the node and retry.`);
      if (!n.online) msg.push('Offline. Reconnect to check for updates.');
      else if (n.status === 'paused') msg.push('Paused. Resume before updating.');
      else if (busy && offer?.state === 'available') msg.push('Busy. Wait for current work to finish.');
      else if (eligible) msg.push(`Installed ${n.version} · Version ${offer.version} available`);
      else if (offer?.state === 'current') msg.push(`Version ${n.version} is current.`);
      else if (offer?.state === 'incompatible') msg.push('Release incompatible or signature invalid.');
      else if (offer?.state === 'unavailable') msg.push('Could not check for updates.');
      else if (offer?.state === 'unpublished') msg.push('No release published for this platform.');
      else if (job?.phase !== 'installed') msg.push('No verified offer. Older nodes need a manual update.');
      if (job?.phase === 'installed') msg.push(`Verified version ${job.version} after reconnect.`);
    }
    if (job?.last_success) msg.push('Last updated ' + new Date(job.last_success * 1000).toLocaleString());
    const label = msg.join(' ');
    if (status.textContent !== label) status.textContent = label;
    progress.hidden = !running;
    notes.hidden = !eligible || !offer.notes;
    text.textContent = eligible ? offer.notes : '';
    install.hidden = !eligible;
    install.textContent = job?.phase === 'failed' ? 'Retry update' : 'Update';
    changed();
  };
  auto.onchange = async () => {
    sending = true;
    install.disabled = true;
    changed();
    auto.disabled = true;
    error.textContent = '';
    try {
      const next = await api(`/api/nodes/${node.id}/update-policy`, {
        method: 'PATCH', body: { automatic: auto.checked },
      });
      panel.dispatchEvent(new Event('releasecommitted', { bubbles: true }));
      sending = false;
      panel.paint(next);
    } catch (e) {
      auto.checked = !auto.checked;
      auto.disabled = false;
      error.textContent = String(e.message || e);
    } finally {
      sending = false;
      install.disabled = false;
      changed();
    }
  };
  install.onclick = async () => {
    if (sending || !current || install.hidden) return;
    sending = true;
    install.disabled = true;
    changed();
    auto.disabled = true;
    error.textContent = '';
    try {
      const next = await api(`/api/nodes/${node.id}/release`, {
        method: 'POST', body: { target: current.release.target },
      });
      panel.dispatchEvent(new Event('releasecommitted', { bubbles: true }));
      sending = false;
      panel.paint(next);
    } catch (e) {
      error.textContent = String(e.message || e);
      auto.disabled = false;
    } finally {
      install.disabled = false;
      changed();
      sending = false;
    }
  };
  panel.paint(node);
  return panel;
}
