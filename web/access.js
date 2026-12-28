/* Troubadour SPA - Settings -> Access & invites (owner policy, opt-in shared
   owner LLM endpoint, and invite-link generation/revocation).
   Classic script in index.html; shares global scope with core.js & settings.js. */
'use strict';

const REG_MODE_OPTIONS = [
  ['open', 'Open'],
  ['invite-owner', 'Owner invites only'],
  ['invite-user', 'Member invites'],
  ['closed', 'Closed'],
];

const REG_MODE_HINT = {
  open: 'New visitors can create an account on the sign-in screen without an invite.',
  'invite-owner': 'Only invite links created by the server owner can register new accounts.',
  'invite-user': 'Any signed-in account can generate invite links to onboard someone new.',
  closed: 'Web registration is turned off; create accounts with python -m server.adduser.',
};

/* Restore focus after an async section redraw/hide only when focus dropped
   to document.body or stayed inside the section (never steal external focus). */
function restoreSectionFocus(section, target) {
  const active = document.activeElement;
  if (active !== document.body && !(section && section.contains(active))) return;
  if (target && target.isConnected) focusAndReveal(target);
}

function accessSettingsGroup() {
  const g = el('div', 'settings-group settings-access');
  g.appendChild(el('h2', null, 'Access & invites'));
  g.appendChild(groupLede('Control who can create accounts on this server and share invite links.'));
  const body = el('div', 'access-body');
  body.appendChild(el('p', 'field__hint', 'Loading access settings…'));
  g.appendChild(body);

  const load = async () => {
    let cfg;
    let inv;
    try {
      [cfg, inv] = await Promise.all([api('/api/access/config'), api('/api/invites')]);
    } catch (err) {
      body.textContent = '';
      body.appendChild(el('p', 'field__hint', String(err.message || err)));
      return;
    }
    body.textContent = '';

    if (cfg.is_owner) {
      const modeField = el('div', 'field');
      const mLab = el('label', null, 'Account creation');
      mLab.htmlFor = 'set-reg-mode';
      const mSel = el('select');
      mSel.id = 'set-reg-mode';
      REG_MODE_OPTIONS.forEach(([val, label]) => {
        const o = el('option', null, label);
        o.value = val;
        if (cfg.registration_mode === val) o.selected = true;
        mSel.appendChild(o);
      });
      const mHint = el('div', 'field__hint', REG_MODE_HINT[cfg.registration_mode] || '');
      mHint.id = 'set-reg-mode-hint';
      mSel.setAttribute('aria-describedby', mHint.id);
      mSel.onchange = async () => {
        mSel.disabled = true;
        try {
          const next = await api('/api/access/config', {
            method: 'PUT',
            body: { registration_mode: mSel.value },
          });
          cfg.registration_mode = next.registration_mode;
          cfg.can_invite = next.can_invite;
          mHint.textContent = REG_MODE_HINT[next.registration_mode] || '';
          toast('Access policy saved');
          await load();
          restoreSectionFocus(g, g.querySelector('#set-reg-mode'));
        } catch (err) {
          mSel.value = cfg.registration_mode;
          mSel.disabled = false;
          toast(String(err.message || err), { error: true });
          restoreSectionFocus(g, mSel);
        } finally {
          if (mSel.isConnected) mSel.disabled = false;
        }
      };
      modeField.append(mLab, mSel, mHint);
      body.appendChild(modeField);

      const shareField = el('div', 'field');
      const sw = el('label', 'switch');
      const swIn = el('input');
      swIn.type = 'checkbox';
      swIn.id = 'set-share-endpoint';
      swIn.checked = !!cfg.share_owner_endpoint;
      sw.append(swIn, el('span', 'toggle'),
        el('span', null, 'Share my model endpoint with other accounts (read-only)'));
      const sHint = el('div', 'field__hint',
        'Other accounts can chat right away using your configured model without seeing your '
        + 'URL, API key, or model name. They cannot change your shared settings, and can '
        + 'override with their own public endpoint anytime.'
        + (!cfg.owner_endpoint_configured
          ? ' Configure a Base URL and Model above first for sharing to take effect.' : ''));
      swIn.onchange = async () => {
        swIn.disabled = true;
        try {
          const next = await api('/api/access/config', {
            method: 'PUT',
            body: { share_owner_endpoint: swIn.checked },
          });
          cfg.share_owner_endpoint = !!next.share_owner_endpoint;
          toast(cfg.share_owner_endpoint
            ? 'Shared model endpoint enabled' : 'Shared model endpoint turned off');
        } catch (err) {
          swIn.checked = !!cfg.share_owner_endpoint;
          toast(String(err.message || err), { error: true });
        } finally {
          swIn.disabled = false;
        }
      };
      shareField.append(sw, sHint);
      body.appendChild(shareField);
    } else {
      body.appendChild(el('p', 'field__hint',
        `Account creation policy: ${REG_MODE_HINT[cfg.registration_mode] || cfg.registration_mode}`));
    }

    if (cfg.can_invite) {
      const box = el('div', 'invite-creator');
      const row = el('div', 'invite-creator__row');
      const labelIn = el('input');
      labelIn.type = 'text';
      labelIn.id = 'invite-label';
      labelIn.placeholder = 'Note (optional, e.g. For Alex)';
      labelIn.maxLength = 80;
      labelIn.setAttribute('aria-label', 'Invite note');

      const usesSel = el('select');
      usesSel.id = 'invite-uses';
      usesSel.setAttribute('aria-label', 'Max uses');
      [[1, '1 use'], [5, '5 uses'], [20, '20 uses'], [0, 'Unlimited uses']].forEach(([v, t]) => {
        const o = el('option', null, t); o.value = String(v);
        if (v === 1) o.selected = true;
        usesSel.appendChild(o);
      });

      const expSel = el('select');
      expSel.id = 'invite-expires';
      expSel.setAttribute('aria-label', 'Invite expiry');
      [[1, '24 hours'], [7, '7 days'], [30, '30 days'], [0, 'No expiry']].forEach(([v, t]) => {
        const o = el('option', null, t); o.value = String(v);
        if (v === 7) o.selected = true;
        expSel.appendChild(o);
      });

      const mkBtn = el('button', 'btn btn--primary btn--sm', 'Create invite link');
      mkBtn.type = 'button';
      const createdBox = el('div', 'invite-created');
      createdBox.hidden = true;

      mkBtn.onclick = async () => {
        mkBtn.disabled = true;
        try {
          const res = await api('/api/invites', {
            body: {
              label: labelIn.value.trim(),
              max_uses: Number(usesSel.value),
              expires_in_days: Number(expSel.value),
            },
          });
          const fullUrl = `${location.origin}${res.path}`;
          createdBox.textContent = '';
          createdBox.hidden = false;
          const linkCode = el('code', 'invite-created__url', fullUrl);
          const cp = el('button', 'btn btn--sm btn--primary', 'Copy link');
          cp.type = 'button';
          cp.onclick = () => copyBlock(fullUrl, cp);
          const top = el('div', 'invite-created__row');
          top.append(linkCode, cp);
          createdBox.append(top, el('div', 'field__hint',
            'Send this link to the person you want to invite. It is shown once here — you can revoke it anytime below.'));
          labelIn.value = '';
          toast('Invite link created');
          const refreshed = await api('/api/invites');
          paintInvites(listWrap, refreshed.items || [], load, g);
        } catch (err) {
          toast(String(err.message || err), { error: true });
        } finally {
          mkBtn.disabled = false;
        }
      };
      row.append(labelIn, usesSel, expSel, mkBtn);
      box.append(row, createdBox);
      body.appendChild(box);
    }

    const listWrap = el('div', 'invite-list');
    paintInvites(listWrap, (inv && inv.items) || [], load, g);
    body.appendChild(listWrap);
  };

  load();
  return g;
}

/* gh #28: Owner control for the agent's display name and circular avatar. */
function agentIdentitySection(s) {
  const sec = el('div', 'settings-identity');
  sec.appendChild(el('h3', null, 'Agent identity'));
  sec.appendChild(el('div', 'field__hint',
    'The name and picture shown in the header. Your agent can also update these on request; reset anytime here.'));
  const row = el('div', 'identity-row');
  const preview = el('span', 'avatar__circle identity-preview');
  let curName = String(s.agent_name || '').trim();
  let curAvatar = s.agent_avatar ? Number(s.agent_avatar) : null;
  const syncPreview = () => {
    if (typeof renderAvatarCircle === 'function') renderAvatarCircle(preview, curName, curAvatar);
    resetBtn.hidden = !curAvatar;
  };
  const nameIn = el('input');
  nameIn.type = 'text';
  nameIn.maxLength = 40;
  nameIn.placeholder = 'Assistant';
  nameIn.value = curName;
  nameIn.setAttribute('aria-label', 'Agent display name');
  const saveName = el('button', 'btn btn--primary btn--sm', 'Save name');
  saveName.type = 'button';
  saveName.onclick = async () => {
    const val = nameIn.value.trim();
    saveName.disabled = true;
    try {
      await api('/api/settings', { method: 'PUT', body: { agent_name: val } });
      curName = val;
      if (typeof paintAgentIdentity === 'function') paintAgentIdentity(curName, curAvatar);
      syncPreview();
      toast('Identity saved');
    } catch (err) { toast(String(err.message || err), { error: true }); }
    saveName.disabled = false;
  };
  const fileIn = el('input');
  fileIn.type = 'file';
  fileIn.accept = 'image/png,image/jpeg,image/gif,image/webp,image/svg+xml';
  fileIn.hidden = true;
  const upBtn = el('button', 'btn btn--ghost btn--sm', 'Upload avatar');
  upBtn.type = 'button';
  upBtn.onclick = () => fileIn.click();
  const resetBtn = el('button', 'btn btn--ghost btn--sm', 'Reset avatar');
  resetBtn.type = 'button';
  fileIn.onchange = async () => {
    const f = fileIn.files && fileIn.files[0];
    fileIn.value = '';
    if (!f) return;
    upBtn.disabled = true;
    try {
      const fd = new FormData();
      fd.append('file', f);
      const res = await fetch('/api/agent/avatar', { method: 'POST', body: fd, credentials: 'same-origin' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      curAvatar = data.agent_avatar;
      if (typeof paintAgentIdentity === 'function') paintAgentIdentity(curName, curAvatar);
      syncPreview();
      toast('Avatar updated');
    } catch (err) { toast(String(err.message || err), { error: true }); }
    upBtn.disabled = false;
  };
  resetBtn.onclick = async () => {
    resetBtn.disabled = true;
    try {
      await api('/api/settings', { method: 'PUT', body: { agent_avatar: null } });
      curAvatar = null;
      if (typeof paintAgentIdentity === 'function') paintAgentIdentity(curName, null);
      syncPreview();
      toast('Avatar reset to letter');
      resetBtn.disabled = false;
      restoreSectionFocus(sec, upBtn);
    } catch (err) {
      resetBtn.disabled = false;
      toast(String(err.message || err), { error: true });
      restoreSectionFocus(sec, resetBtn);
    }
  };
  syncPreview();
  const ctrls = el('div', 'identity-row__ctrls');
  ctrls.append(nameIn, saveName, upBtn, resetBtn, fileIn);
  row.append(preview, ctrls);
  sec.appendChild(row);
  return sec;
}

/* gh #32: Owner control for saved reusable card templates (next to Skills). */
function savedCardsSection() {
  const sec = el('div', 'settings-cards');
  sec.appendChild(el('h3', null, 'Saved card templates'));
  sec.appendChild(el('div', 'field__hint',
    'Reusable card layouts your agent saved. Edit or remove any template here; emitted cards stay immutable.'));
  const list = el('div', 'invite-list');
  sec.appendChild(list);

  const editModal = (tpl) => {
    const ov = el('div', 'overlay');
    const card = el('div', 'modal__card');
    card.setAttribute('role', 'dialog');
    card.appendChild(el('h3', null, `Edit card template: ${tpl.name}`));
    const descIn = el('input');
    descIn.value = tpl.description || '';
    descIn.placeholder = 'Description (optional)';
    descIn.setAttribute('aria-label', 'Template description');
    const ta = el('textarea', 'memory__ta');
    ta.rows = 12;
    ta.value = JSON.stringify(tpl.spec || {}, null, 2);
    ta.setAttribute('aria-label', 'Template spec JSON');
    const acts = el('div', 'modal__row');
    const save = el('button', 'btn btn--primary btn--sm', 'Save');
    save.type = 'button';
    const cancel = el('button', 'btn btn--ghost btn--sm', 'Cancel');
    cancel.type = 'button';
    cancel.onclick = () => ov.remove();
    save.onclick = async () => {
      let parsed;
      try { parsed = JSON.parse(ta.value); }
      catch (err) { toast(`Invalid JSON: ${err.message}`, { error: true }); return; }
      save.disabled = true;
      try {
        await api(`/api/card-templates/${encodeURIComponent(tpl.name)}`, {
          method: 'PUT',
          body: { description: descIn.value.trim(), spec: parsed },
        });
        ov.remove();
        toast('Template saved');
        await refresh();
        const savedRow = [...list.querySelectorAll('.invite-row')]
          .find((r) => r.dataset.tplName === tpl.name);
        restoreSectionFocus(sec, savedRow && savedRow.querySelector('.btn--ghost'));
      } catch (err) {
        save.disabled = false;
        toast(String(err.message || err), { error: true });
      }
    };
    acts.append(cancel, save);
    card.append(descIn, ta, acts);
    ov.appendChild(card);
    ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
    mountModal(ov, card, `Edit card template: ${tpl.name}`, ta);
  };

  const refresh = async () => {
    list.textContent = '';
    let data;
    try { data = await api('/api/card-templates'); }
    catch (_err) { list.appendChild(el('div', 'field__hint', 'Could not load saved card templates.')); return; }
    const items = (data && data.items) || [];
    if (!items.length) {
      const emptyHint = el('div', 'field__hint', 'No saved card templates yet.');
      emptyHint.tabIndex = -1;
      list.appendChild(emptyHint);
      return;
    }
    items.forEach((tpl, idx) => {
      const row = el('div', 'invite-row');
      row.dataset.tplName = tpl.name;
      const info = el('div', 'invite-row__info');
      info.appendChild(el('div', 'invite-row__head', tpl.name));
      if (tpl.description) info.appendChild(el('div', 'list-item__meta', tpl.description));
      const edit = el('button', 'btn btn--sm btn--ghost', 'Edit');
      edit.type = 'button';
      edit.onclick = () => editModal(tpl);
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      del.type = 'button';
      del.onclick = async () => {
        const nextName = (items[idx + 1] || items[idx - 1])?.name || null;
        del.disabled = true;
        try {
          await api(`/api/card-templates/${encodeURIComponent(tpl.name)}`, { method: 'DELETE' });
          toast('Template deleted');
          await refresh();
          const rows = [...list.querySelectorAll('.invite-row')];
          const nextRow = (nextName && rows.find((r) => r.dataset.tplName === nextName)) || rows[0];
          const target = (nextRow && nextRow.querySelector('.btn--danger-ghost'))
            || list.querySelector('.field__hint');
          restoreSectionFocus(sec, target);
        } catch (err) {
          del.disabled = false;
          toast(String(err.message || err), { error: true });
          restoreSectionFocus(sec, del);
        }
      };
      row.append(info, edit, del);
      list.appendChild(row);
    });
  };
  refresh();
  return sec;
}

function paintInvites(wrap, items, reload, group) {
  wrap.textContent = '';
  if (!items.length) {
    wrap.appendChild(el('p', 'field__hint', 'No invite links created yet.'));
    return;
  }
  items.forEach((it) => {
    const row = el('div', 'invite-row');
    const info = el('div', 'invite-row__info');
    const title = it.label || `Invite #${it.id}`;
    const chipCls = it.status === 'active' ? 'chip chip--allow'
      : it.status === 'used' ? 'chip' : 'chip chip--deny';
    const head = el('div', 'invite-row__head');
    head.append(el('strong', null, title), el('span', chipCls, it.status));
    const usesTxt = it.max_uses > 0 ? `${it.uses}/${it.max_uses} used` : `${it.uses} used`;
    const expTxt = it.expires_at
      ? `expires ${new Date(it.expires_at * 1000).toLocaleDateString()}` : 'no expiry';
    const whoTxt = it.used_by_email ? ` · redeemed by ${it.used_by_email}` : '';
    info.append(head, el('div', 'field__hint', `${usesTxt} · ${expTxt}${whoTxt}`));
    row.appendChild(info);
    if (it.status === 'active') {
      const rev = el('button', 'btn btn--sm btn--danger-ghost', 'Revoke');
      rev.type = 'button';
      rev.dataset.inviteId = String(it.id);
      rev.onclick = async () => {
        const activeIds = items.filter((x) => x.status === 'active').map((x) => x.id);
        const pos = activeIds.indexOf(it.id);
        const nextId = activeIds[pos + 1] ?? activeIds[pos - 1] ?? null;
        rev.disabled = true;
        try {
          await api(`/api/invites/${it.id}`, { method: 'DELETE' });
          toast('Invite revoked');
          await reload();
          const scope = group || wrap;
          const target = (nextId != null && scope.querySelector(`button[data-invite-id="${nextId}"]`))
            || scope.querySelector('button[data-invite-id]')
            || scope.querySelector('#invite-label')
            || scope.querySelector('#set-reg-mode');
          restoreSectionFocus(scope, target);
        } catch (err) {
          rev.disabled = false;
          toast(String(err.message || err), { error: true });
          restoreSectionFocus(group || wrap, rev);
        }
      };
      row.appendChild(rev);
    }
    wrap.appendChild(row);
  });
}
