/* Scheduled tasks settings section, split from settings.js to keep that
   file under the 1000-line limit (CONTRIBUTING.md). */
/* A Settings list row was deleted and its list rebuilt: the button that had
   focus left the DOM, so focus fell to <body>. Move it to the row now at
   the deleted row's position (the next one, else the last), preferring the
   first matching button in `btnSels`; an emptied list lands on `fallback`.
   Does nothing when the user has already moved focus elsewhere. */
function refocusAfterRowRemoved(list, rowSel, btnSels, index, fallback) {
  const a = document.activeElement;
  if (a && a !== document.body && a.isConnected) return;
  const rows = [...list.querySelectorAll(rowSel)];
  const row = rows[Math.min(index, rows.length - 1)];
  const btn = row && btnSels.map((s) => row.querySelector(s)).find(Boolean);
  const target = btn || fallback;
  if (!target) return;
  if (target.tabIndex < 0) target.tabIndex = -1;
  /* 'center', not 'nearest': on phones the sticky .settings-nav would
     otherwise cover a target that is merely inside the viewport. */
  focusAndReveal(target, 'center');
}

function buildScheduledSection() {
  /* Scheduled (crons) subsection inside Agent group */
  const sched = el('div', 'settings-scheduled');
  sched.appendChild(el('h3', null, 'Scheduled'));
  const cronList = el('div', 'cron-list');
  /* J07-E03: a paused task has no meaningful next run; the server keeps
     next_run frozen only so resuming does not replay the missed backlog. */
  const cronActive = (c) => c.active !== 0 && c.active !== false;
  const paintCronSchedule = (sub, c) => {
    const cadence = `${c.once ? 'once, after' : 'every'} ${c.cron}`;
    if (!cronActive(c)) {
      sub.textContent = `${cadence} · paused`;
      sub.removeAttribute('title');
      return;
    }
    const next = c.next_run ? relFuture(c.next_run) : '';
    sub.textContent = `${cadence} · next ${next}`;
    if (c.next_run) {
      sub.title = new Date(c.next_run * 1000).toLocaleString();
    } else {
      sub.removeAttribute('title');
    }
  };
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
      const sub = el('div', 'g__sub');
      paintCronSchedule(sub, c);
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
      toggle.checked = cronActive(c);
      /* J07-E03: row mutations run one at a time, so a slow response can
         never overwrite a later toggle or edit while the save is pending. */
      let rowQueue = Promise.resolve();
      const queueRow = (task) => {
        rowQueue = rowQueue.then(task, task);
        return rowQueue;
      };
      toggle.onchange = () => {
        const want = toggle.checked;
        if (toggle.disabled) { toggle.checked = cronActive(c); return; }
        toggle.disabled = true;
        queueRow(async () => {
          if (cronActive(c) === want) {
            toggle.checked = cronActive(c);
            toggle.disabled = false;
            return;
          }
          const prev = { ...c };
          await optimistic(() => {
            c.active = want;
            paintCronSchedule(sub, c);
          }, async () => {
            const fresh = await api(`/api/crons/${c.id}`, { method: 'PUT',
                                                           body: { active: want } });
            if (fresh && fresh.id) Object.assign(c, fresh);
            toggle.checked = cronActive(c);
            paintCronSchedule(sub, c);
          }, () => {
            Object.assign(c, prev);
            toggle.checked = cronActive(c);
            paintCronSchedule(sub, c);
          });
          toggle.disabled = false;
        });
      };
      const edit = el('button', 'btn btn--sm btn--ghost', 'Edit');
      edit.dataset.action = 'edit';
      edit.onclick = () => {
        modalForm('Edit scheduled task', [
          { key: 'prompt', label: 'Prompt', value: c.prompt },
          { key: 'cron', label: 'Every (seconds, or HH:MM daily)', value: c.cron },
          { key: 'active', label: 'Active', type: 'checkbox', value: cronActive(c) },
        ], async (vals) => {
          const body = { prompt: vals.prompt, cron: vals.cron,
                         active: !!vals.active };
          await queueRow(async () => {
            /* gh #74: the PUT answers with the stored row, whose next_run
               is server truth, so the row patches in place — no list
               refetch and no settings redraw. */
            const fresh = await api(`/api/crons/${c.id}`,
              { method: 'PUT', body });
            Object.assign(c, fresh && fresh.id ? fresh : body);
            titleEl.textContent = c.prompt;
            paintCronSchedule(sub, c);
            toggle.checked = cronActive(c);
          });
        });
      };
      const del = el('button', 'btn btn--sm btn--danger-ghost', 'Delete');
      del.dataset.action = 'delete';
      del.onclick = () => {
        confirmModal('Delete this scheduled task?', 'Delete', async () => {
          await queueRow(async () => {
            const at = [...cronList.querySelectorAll('.cron-row')].indexOf(row);
            await api(`/api/crons/${c.id}`, { method: 'DELETE' });
            await renderCrons();
            refocusAfterRowRemoved(cronList, '.cron-row',
              ['[data-action="delete"]'], at, cronAdd);
          });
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
  renderCrons();
  drawEventTasks(sched);
  return sched;
}
