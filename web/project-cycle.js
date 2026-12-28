/* Troubadour SPA - Managed Project Work Cycles, 4-stage progress, TODO DAG,
   dynamic validations, N/A reasons, and remediation history (#79).
   Classic script loaded before project-review.js and views.js; ZERO innerHTML. */
'use strict';

const CYCLE_STATE_LABEL = {
  pending: 'Pending',
  ready: 'Ready',
  queued: 'Queued',
  in_progress: 'In progress',
  verification: 'Verifying',
  manager_review: 'Manager review',
  remediation: 'Remediation',
  blocked: 'Blocked',
  accepted: 'Accepted',
  cancelled: 'Cancelled',
};

const VAL_STATUS_CLASS = {
  passed: 'chip--allow',
  failed: 'chip--deny',
  blocked: 'chip--deny',
  stale: 'chip--pending',
  pending: 'chip--pending',
  not_applicable: 'chip--muted',
};

function buildCycleProgressStrip(cycle, desktopWait) {
  const wrap = el('div', 'cycle-strip');
  if (cycle && cycle.progress) {
    const pr = cycle.progress;
    const total = Number(pr.total || 0);
    const bar = el('div', 'cycle-strip__bar');
    bar.setAttribute('aria-label', `Work cycle progress: ${pr.manager_accepted || 0} of ${total} accepted`);
    if (total > 0) {
      const impPct = Math.min(100, Math.round(((pr.implemented || 0) / total) * 100));
      const verPct = Math.min(100, Math.round(((pr.verified || 0) / total) * 100));
      const accPct = Math.min(100, Math.round(((pr.manager_accepted || 0) / total) * 100));
      const fImp = el('div', 'cycle-strip__seg cycle-strip__seg--imp');
      fImp.style.width = `${impPct}%`;
      const fVer = el('div', 'cycle-strip__seg cycle-strip__seg--ver');
      fVer.style.width = `${verPct}%`;
      const fAcc = el('div', 'cycle-strip__seg cycle-strip__seg--acc');
      fAcc.style.width = `${accPct}%`;
      bar.append(fImp, fVer, fAcc);
    }
    wrap.appendChild(bar);

    const chips = el('div', 'cycle-strip__chips');
    chips.append(
      el('span', 'cycle-pill', `Cycle #${cycle.cycle_num || 1}`),
      el('span', 'cycle-pill', `Implemented ${pr.implemented || 0}/${total}`),
      el('span', 'cycle-pill', `Verified ${pr.verified || 0}/${total}`),
      el('span', `cycle-pill ${pr.manager_accepted === total && total > 0 ? 'cycle-pill--ok' : ''}`,
        `Manager accepted ${pr.manager_accepted || 0}/${total}`),
      el('span', `cycle-pill ${pr.stakeholder_accepted ? 'cycle-pill--ok' : ''}`,
        pr.stakeholder_accepted ? 'Stakeholder accepted' : (
          pr.final_review_passed ? 'Final review passed' : 'Awaiting final review')));
    if ((pr.blocked_todos || []).length) {
      chips.appendChild(el('span', 'cycle-pill cycle-pill--warn',
        `Blocked: ${pr.blocked_todos.join(', ')}`));
    }
    wrap.appendChild(chips);
  }
  if (desktopWait) {
    wrap.appendChild(el('div', 'cycle-strip__wait', `Desktop resource: ${desktopWait}`));
  }
  return wrap;
}

function appendCycleSummary(parent, p) {
  if (!p || (!p.cycle && !p.desktop_wait)) return null;
  const strip = buildCycleProgressStrip(p.cycle, p.desktop_wait);
  parent.appendChild(strip);
  return strip;
}

function buildValidationRow(v) {
  const row = el('div', 'cycle-val');
  const head = el('div', 'cycle-val__head');
  const cat = String(v.category || 'check').replace(/_/g, ' ');
  head.appendChild(el('strong', 'cycle-val__cat', cat));
  const st = String(v.status || 'pending');
  const chip = el('span', `chip ${VAL_STATUS_CLASS[st] || 'chip--pending'} cycle-val__chip`,
    st === 'not_applicable' ? 'N/A' : st);
  head.appendChild(chip);
  if (v.deliverable_state) {
    head.appendChild(el('span', 'cycle-val__state', `rev: ${v.deliverable_state}`));
  }
  row.appendChild(head);

  if (st === 'not_applicable') {
    row.appendChild(el('div', 'cycle-val__meta',
      `N/A reason: ${v.na_reason || 'No reason recorded.'}`));
    return row;
  }
  if (v.condition_text || v.method_text) {
    row.appendChild(el('div', 'cycle-val__meta',
      [v.condition_text, v.method_text ? `Method: ${v.method_text}` : '']
        .filter(Boolean).join(' · ')));
  }
  if (v.threshold_text) {
    row.appendChild(el('div', 'cycle-val__meta', `Pass bar: ${v.threshold_text}`));
  }
  if ((v.journey_refs || []).length) {
    row.appendChild(el('div', 'cycle-val__meta', `Journeys: ${v.journey_refs.join(', ')}`));
  }
  if ((v.evidence_refs || []).length) {
    row.appendChild(el('div', 'cycle-val__evidence',
      `Evidence: ${v.evidence_refs.join(' · ')}`));
  }
  return row;
}

function buildTodoCard(todo, idx) {
  const det = el('details', 'cycle-todo');
  if (todo.state !== 'accepted' || idx === 0) det.open = true;
  const sum = el('summary', 'cycle-todo__sum');
  const left = el('span', 'cycle-todo__title');
  left.append(
    el('span', 'cycle-todo__key', todo.key || `T${idx + 1}`),
    document.createTextNode(` ${todo.title || ''}`));
  const st = String(todo.state || 'pending');
  const badge = el('span', `chip cycle-todo__state ${st === 'accepted' ? 'chip--allow'
    : (st === 'blocked' || st === 'remediation' ? 'chip--deny' : 'chip--pending')}`,
    CYCLE_STATE_LABEL[st] || st);
  sum.append(left, badge);
  det.appendChild(sum);

  const inner = el('div', 'cycle-todo__body');
  const metaBits = [];
  if ((todo.dependencies || []).length) metaBits.push(`Depends on: ${todo.dependencies.join(', ')}`);
  if (todo.attempts) metaBits.push(`Attempts: ${todo.attempts}`);
  if (todo.deliverable_ref) metaBits.push(`Deliverable: ${todo.deliverable_ref}`);
  if (todo.criteria_version > 1) metaBits.push(`Criteria v${todo.criteria_version}`);
  if (metaBits.length) inner.appendChild(el('div', 'list-item__meta', metaBits.join(' · ')));

  if (todo.specialist) {
    const { role, artifact } = todo.specialist;
    inner.appendChild(el('div', 'cycle-owner', `Assigned to ${role} · ${artifact}`));
  }
  if (todo.assignment) {
    inner.appendChild(el('div', 'cycle-todo__assign', todo.assignment));
  }
  if (todo.blocked_reason) {
    inner.appendChild(el('div', 'cycle-strip__wait', `Blocked: ${todo.blocked_reason}`));
  }
  if (todo.stale_reason) {
    inner.appendChild(el('div', 'cycle-strip__wait', `Reopened: ${todo.stale_reason}`));
  }

  if ((todo.acceptance_criteria || []).length) {
    const cWrap = el('div', 'cycle-subsec');
    cWrap.appendChild(el('div', 'cycle-subsec__title', 'Acceptance criteria'));
    const ul = el('ul', 'cycle-crit');
    todo.acceptance_criteria.forEach((c) => {
      const li = el('li', 'cycle-crit__item');
      const origin = c.origin === 'owner' ? 'You asked' : 'Agent chose';
      li.append(el('span', 'cycle-crit__origin', origin),
        document.createTextNode(` ${c.text || ''}`));
      ul.appendChild(li);
    });
    cWrap.appendChild(ul);
    inner.appendChild(cWrap);
  }

  if ((todo.validations || []).length) {
    const vWrap = el('div', 'cycle-subsec');
    vWrap.appendChild(el('div', 'cycle-subsec__title',
      `Validations (${todo.validations.length})`));
    todo.validations.forEach((v) => vWrap.appendChild(buildValidationRow(v)));
    inner.appendChild(vWrap);
  }

  if ((todo.review_history || []).length) {
    const hWrap = el('details', 'cycle-history');
    hWrap.appendChild(el('summary', null,
      `Review & remediation history (${todo.review_history.length})`));
    todo.review_history.forEach((h) => {
      const line = el('div', 'cycle-history__row');
      const when = h.at ? ` (${ago(h.at)})` : '';
      const msg = h.feedback || h.summary || h.reason || '';
      line.textContent = `${h.event || 'event'} · ${h.actor || 'system'}${when}${msg ? ': ' + msg : ''}`;
      hWrap.appendChild(line);
    });
    inner.appendChild(hWrap);
  }

  det.appendChild(inner);
  return det;
}

async function openProjectCycle(p) {
  document.querySelectorAll('.overlay.proj-cycle-ov').forEach((o) => o.remove());
  const ov = el('div', 'overlay proj-cycle-ov');
  const modal = el('div', 'modal__card proj-modal');
  modal.setAttribute('role', 'dialog');

  const head = el('div', 'proj-modal__head');
  const titleWrap = el('div', 'proj-modal__titlewrap');
  const titleRow = el('div', 'proj-modal__titlerow');
  titleRow.appendChild(el('h3', 'proj-modal__title', `Work cycle: ${p.title}`));
  const close = el('button', 'btn btn--sm btn--ghost', '✕');
  close.type = 'button';
  close.setAttribute('aria-label', 'Close work cycle');
  close.onclick = () => ov.remove();
  titleWrap.appendChild(titleRow);
  head.append(titleWrap, close);

  const body = el('div', 'proj-modal__body');
  body.appendChild(el('div', 'list-item__meta', 'Loading work cycle…'));

  const foot = el('div', 'proj-modal__foot');
  const doneBtn = el('button', 'btn btn--sm btn--ghost', 'Close');
  doneBtn.type = 'button';
  doneBtn.onclick = () => ov.remove();
  foot.appendChild(doneBtn);

  modal.append(head, body, foot);
  ov.appendChild(modal);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  mountModal(ov, modal, `Work cycle: ${p.title}`, close);

  let cycle = p.cycle || null;
  try {
    const res = await api(`/api/projects/${p.id}/cycle`);
    if (res && res.cycle) cycle = res.cycle;
  } catch (e) { /* fall back to embedded cycle snapshot */ }

  body.textContent = '';
  if (!cycle) {
    body.appendChild(el('div', 'list-item__sub', 'No managed work cycle is recorded for this project yet.'));
    return;
  }

  const stChip = el('span', 'chip', String(cycle.status || 'active'));
  titleRow.appendChild(stChip);
  if (cycle.scope) titleWrap.appendChild(el('div', 'proj-modal__sub', `Scope: ${cycle.scope}`));

  body.appendChild(buildCycleProgressStrip(cycle, p.desktop_wait));

  if (cycle.stakeholder_request) {
    const sec = el('section', 'proj-modal__sec');
    sec.append(
      el('h4', 'proj-modal__sec-title', 'Stakeholder request'),
      el('div', 'list-item__sub', cycle.stakeholder_request));
    if (cycle.plan_summary) {
      sec.appendChild(el('div', 'list-item__meta', `Plan: ${cycle.plan_summary}`));
    }
    body.appendChild(sec);
  }

  if (cycle.final_review) {
    const fr = cycle.final_review;
    const sec = el('section', 'proj-modal__sec cycle-final');
    const frHead = el('div', 'cycle-val__head');
    frHead.append(
      el('h4', 'proj-modal__sec-title', 'Integrated final review'),
      el('span', `chip ${fr.status === 'passed' ? 'chip--allow' : 'chip--deny'}`,
        fr.status || 'pending'));
    sec.appendChild(frHead);
    if (fr.summary) sec.appendChild(el('div', 'list-item__sub', fr.summary));
    if (fr.deliverable_state) {
      sec.appendChild(el('div', 'list-item__meta', `Deliverable state: ${fr.deliverable_state}`));
    }
    if (fr.objection) {
      sec.appendChild(el('div', 'cycle-strip__wait',
        `Independent reviewer objection: ${fr.objection}`
        + (fr.objection_resolution ? ` — Resolution: ${fr.objection_resolution}` : '')));
    }
    body.appendChild(sec);
  }

  const todosSec = el('section', 'proj-modal__sec');
  todosSec.appendChild(el('h4', 'proj-modal__sec-title',
    `TODOs & validations (${(cycle.todos || []).length})`));
  (cycle.todos || []).forEach((td, i) => todosSec.appendChild(buildTodoCard(td, i)));
  body.appendChild(todosSec);

  if ((cycle.revisions || []).length) {
    const revDet = el('details', 'cycle-history');
    revDet.appendChild(el('summary', null,
      `Plan revisions (${cycle.revisions.length})`));
    cycle.revisions.forEach((rv) => {
      const row = el('div', 'cycle-history__row');
      row.textContent = `Rev ${rv.revision} · ${rv.actor}${rv.created_at ? ' (' + ago(rv.created_at) + ')' : ''}: ${rv.rationale || ''}`;
      const diff = rv.diff || {};
      if (diff.deliverable_after !== undefined) {
        row.appendChild(el('div', 'cycle-owner',
          `Deliverable: ${diff.deliverable_before || 'none'} → ${diff.deliverable_after}`));
      }
      if (diff.event === 'graph_revised') {
        const changes = [];
        for (const key of Object.keys(diff.added || {})) changes.push(`Added ${key}`);
        for (const key of diff.dropped || []) changes.push(`Retired ${key}`);
        for (const [key, edit] of Object.entries(diff.changed || {})) {
          const prior = edit.before.specialist?.role || 'project worker';
          const next = edit.after.specialist?.role || 'project worker';
          changes.push(prior === next ? `Revised ${key}` : `${key} · ${prior} → ${next}`);
        }
        row.appendChild(el('div', 'cycle-owner', changes.join(' · ')));
      }
      revDet.appendChild(row);
    });
    body.appendChild(revDet);
  }
}

function appendSupervision(parent, project) {
  const s = project.supervision;
  const state = s.state;
  const active = ['running', 'queued'].includes(project.status);
  const count = (n, label) => n + ' ' + label + (n === 1 ? '' : 's');
  const worker = [state ? count(state.worker_rounds, 'model round') : 'rounds not yet recorded',
    count(s.calls, 'tool call'), s.errors + ' failed'];
  if (project.started_at && (project.finished_at || active)) {
    const elapsed = (project.finished_at || Date.now() / 1000) - project.started_at;
    if (elapsed >= 0) worker.push(Math.floor(elapsed / 60) + ' min elapsed');
  }
  parent.appendChild(el('div', 'list-item__meta', 'Worker totals · ' + worker.join(' · ')));
  const manager = [count(s.reviews, 'review'), count(s.interventions, 'intervention')];
  if (s.questions) manager.push(s.answers + '/' + s.questions + (s.questions === 1 ? ' question answered' : ' questions answered'));
  if (active && s.waiting) manager.push('Worker waiting for a reply');
  if (active && state) {
    const left = state.interval_turns - (state.worker_rounds - state.interval_anchor) % state.interval_turns;
    manager.push(state.pending_round != null ? 'Review pending' :
      'Next review in ' + left + (left === 1 ? ' round' : ' rounds'));
  }
  parent.appendChild(el('div', 'list-item__meta', 'Manager · ' + manager.join(' · ')));
  if (s.verdict) parent.appendChild(el('div', 'list-item__sub', 'Last review · ' + s.verdict));
  if (s.model_run) {
    const m = s.model_run;
    parent.appendChild(el('div', 'list-item__meta', 'Worker model choice · '
      + (m.promoted_model != null || m.initial_role === 'main' ? 'Agent model' : 'Subagent model')));
    if (m.promoted_model != null) {
      parent.appendChild(el('div', 'list-item__sub',
        'Promoted from ' + m.initial_model + ' to ' + m.promoted_model + ' · ' + m.promotion_reason));
    }
  }
  if (!s.questions && !s.reviews && !s.model_run) return;
  const details = el('details', 'project-checklist');
  const body = el('div');
  details.append(el('summary', null, 'Manager reviews and questions'), body);
  details.ontoggle = async () => {
    if (!details.open) return;
    body.textContent = 'Loading project history…';
    try {
      const history = await api('/api/projects/' + project.id + '/supervision');
      body.replaceChildren();
      for (const m of history.model_runs || []) {
        if (m.promoted_model != null) body.append(el('p', null,
          'Stint ' + m.stint + ' · Promoted from ' + m.initial_model + ' to ' + m.promoted_model
          + ' · ' + m.promotion_reason));
      }
      for (const r of history.reviews) {
        body.append(el('p', null, 'Round ' + r.reviewed_round + ' · ' + r.verdict));
        if (r.guidance) body.append(el('p', null, 'Guidance · ' + r.guidance));
      }
      for (const q of history.questions) {
        body.append(el('p', null, 'Worker #' + q.id + ' · ' + q.question));
        body.append(el('p', null, q.answer ? 'Manager #' + q.id + ' · ' + q.answer :
          ['running', 'queued', 'waiting', 'review'].includes(project.status) ? 'Awaiting a manager reply' : 'No reply recorded'));
      }
    } catch {
      body.textContent = 'Could not load the history. Close and reopen to try again.';
    }
  };
  parent.appendChild(details);
}
