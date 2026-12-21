/* Troubadour SPA - Projects review cards, deliverables strip, Review modal,
   and formatted Briefing dialog. Classic script loaded before views.js. */
'use strict';

const PROJECT_STATUS_ICONS = {
  stakeholder_review: 'eye', review: 'bot', running: 'loader', waiting: 'hand',
  queued: 'clock', done: 'check', failed: 'alert', cancelled: 'x',
};

function projectStatusChip(status, grouped = false) {
  const label = (PROJECT_LABEL[status] || status).toLowerCase();
  const chip = el('span', 'chip');
  chip.dataset.status = status;
  if (grouped) {
    // The heading already names the status. Keep the row accessible on its own.
    chip.setAttribute('role', 'img');
    chip.setAttribute('aria-label', label);
    chip.title = label;
    chip.appendChild(icon(PROJECT_STATUS_ICONS[status] || 'info', { size: 16 }));
  } else {
    chip.textContent = label;
  }
  return chip;
}

function appendLinkified(parent, text, cls) {
  const node = el('div', cls);
  if (typeof linkifyText === 'function') linkifyText(String(text || ''), node);
  else node.textContent = String(text || '');
  parent.appendChild(node);
  return node;
}

function verdictSummaryText(verdicts) {
  const list = Array.isArray(verdicts) ? verdicts : [];
  if (!list.length) return null;
  const met = list.filter((v) => v.verdict === 'met').length;
  const unmet = list.length - met;
  return {
    met,
    unmet,
    total: list.length,
    label: unmet ? `${met}/${list.length} met · ${unmet} unmet` : `${met}/${list.length} met`,
  };
}

function appendProjectFiles(host, files, heading) {
  const list = Array.isArray(files) ? files : [];
  if (!list.length || typeof buildFileCard !== 'function') return null;
  const wrap = el('div', 'proj-files');
  const title = heading || `Files & deliverables (${list.length})`;
  wrap.appendChild(el('div', 'proj-files__head', title));
  const strip = el('div', 'file-strip proj-files__strip');
  list.forEach((item) => strip.appendChild(buildFileCard(item)));
  wrap.appendChild(strip);
  host.appendChild(wrap);
  return wrap;
}

function buildVerdictList(verdicts, { compact = true } = {}) {
  const list = el('ul', compact ? 'project-verdicts project-verdicts--compact' : 'project-verdicts');
  for (const item of verdicts) {
    const isMet = item.verdict === 'met';
    const li = el('li', `project-verdict ${isMet ? 'project-verdict--met' : 'project-verdict--unmet'}`);
    const verdict = isMet ? 'Met' : 'Unmet';
    const origin = item.origin === 'owner' ? 'You asked' : 'Agent chose';
    const head = el('div', 'project-verdict__head');
    const label = item.text || (item.n ? `Criterion ${item.n}` : 'Criterion');
    head.appendChild(el('strong', null, `${verdict} · ${origin}: ${label}`));
    li.appendChild(head);
    appendLinkified(li, item.how || 'No supporting check was recorded.', 'list-item__sub project-verdict__how');
    list.appendChild(li);
  }
  return list;
}

function buildEvidenceDisclosure(checks, { openByDefault = false } = {}) {
  const disclosure = el('details', 'project-evidence');
  if (openByDefault) disclosure.open = true;
  const count = checks.length;
  disclosure.appendChild(el('summary', null, count > 1 ? `Check output (${count})` : 'Check output'));
  for (const check of checks) {
    const heading = check.ok === false ? `${check.cmd} (failed)` : check.cmd;
    disclosure.append(
      el('div', 'project-evidence__command', heading),
      el('pre', null, check.out || (check.ok === null ? 'No output was recorded.' : 'No output.')));
    if (check.truncated) {
      disclosure.appendChild(el('div', 'list-item__meta', 'Output excerpt reached its limit.'));
    }
  }
  return disclosure;
}

/* Compact, structured review card embedded inside a stakeholder_review row.
   Preserves all audit strings & keyboard disclosures while bounding height
   and surfacing clickable links and verified deliverables. */
function appendProjectSubmission(mainEl, p) {
  const proposal = p.proposal || {};
  const box = el('div', 'list-item__proposal proj-review');

  const head = el('div', 'proj-review__head');
  const headLeft = el('div', 'proj-review__badges');
  headLeft.appendChild(el('span', 'proj-review__kicker', 'Your agent submitted this for your review.'));
  const tally = verdictSummaryText(proposal.verdicts);
  if (tally) {
    headLeft.appendChild(el('span',
      `chip ${tally.unmet ? 'chip--deny' : 'chip--allow'} proj-review__tally`,
      tally.label));
  }
  const inspect = el('button', 'btn btn--sm btn--ghost proj-review__inspect', 'Inspect review');
  inspect.type = 'button';
  inspect.onclick = () => openProjectReview(p);
  head.append(headLeft, inspect);
  box.appendChild(head);

  if (proposal.summary) {
    const sumWrap = el('div', 'proj-review__summary b__body');
    if (typeof renderMarkdown === 'function') sumWrap.appendChild(renderMarkdown(String(proposal.summary)));
    else appendLinkified(sumWrap, proposal.summary, 'list-item__sub');
    box.appendChild(sumWrap);
  }

  if (proposal.not_done) {
    const nd = el('div', 'proj-review__notdone');
    nd.appendChild(el('strong', null, 'Not done: '));
    const span = el('span');
    if (typeof linkifyText === 'function') linkifyText(String(proposal.not_done), span);
    else span.textContent = String(proposal.not_done);
    nd.appendChild(span);
    box.appendChild(nd);
  }

  if ((proposal.notes || []).length) {
    const notes = el('div', 'proj-review__notes');
    proposal.notes.forEach((n) => appendLinkified(notes, n, 'list-item__meta'));
    box.appendChild(notes);
  }

  if ((p.files || []).length) {
    appendProjectFiles(box, p.files);
  }

  if (proposal.verdicts?.length) {
    box.appendChild(buildVerdictList(proposal.verdicts, { compact: true }));
  } else {
    box.appendChild(el('div', 'list-item__meta', 'No verdicts were recorded for this submission.'));
  }

  if (proposal.evidence?.length) {
    const checks = el('div', 'list-item__meta proj-review__checks');
    checks.textContent = `Checks it ran: ${proposal.evidence.join('; ')}`;
    box.appendChild(checks);
  }

  if (proposal.evidence_detail?.length) {
    box.appendChild(buildEvidenceDisclosure(proposal.evidence_detail));
  } else {
    box.appendChild(el('div', 'list-item__meta', 'No check output was recorded for this submission.'));
  }

  mainEl.appendChild(box);
}

/* Dedicated spacious Review modal so stakeholders can read the full formatted
   summary, preview/download deliverables, inspect every criterion & check, and
   accept or request changes without cramming into a list row. */
function openProjectReview(p) {
  document.querySelectorAll('.overlay.proj-review-ov').forEach((o) => o.remove());
  const proposal = p.proposal || {};
  const ov = el('div', 'overlay proj-review-ov');
  const modal = el('div', 'modal__card proj-modal');
  modal.setAttribute('role', 'dialog');

  const head = el('div', 'proj-modal__head');
  const titleWrap = el('div', 'proj-modal__titlewrap');
  const titleRow = el('div', 'proj-modal__titlerow');
  titleRow.appendChild(el('h3', 'proj-modal__title', `Review: ${p.title}`));
  titleRow.appendChild(projectStatusChip(p.status));
  const tally = verdictSummaryText(proposal.verdicts);
  if (tally) {
    titleRow.appendChild(el('span',
      `chip ${tally.unmet ? 'chip--deny' : 'chip--allow'}`,
      tally.label));
  }
  titleWrap.appendChild(titleRow);
  const subParts = [];
  if (proposal.submitted_at) subParts.push(`Submitted ${ago(proposal.submitted_at)}`);
  if (p.review_rounds > 0) {
    subParts.push(`Sent back ${p.review_rounds} time${p.review_rounds === 1 ? '' : 's'}`);
  }
  if (subParts.length) titleWrap.appendChild(el('div', 'proj-modal__sub', subParts.join(' · ')));

  const close = el('button', 'btn btn--sm btn--ghost', '✕');
  close.type = 'button';
  close.setAttribute('aria-label', 'Close review');
  close.onclick = () => ov.remove();
  head.append(titleWrap, close);

  const body = el('div', 'proj-modal__body');

  if (p.cycle && typeof appendCycleSummary === 'function') {
    appendCycleSummary(body, p);
  }

  if (proposal.summary) {
    const sec = el('section', 'proj-modal__sec');
    sec.appendChild(el('h4', 'proj-modal__sec-title', 'Summary'));
    const prose = el('div', 'proj-modal__prose b__body');
    if (typeof renderMarkdown === 'function') prose.appendChild(renderMarkdown(String(proposal.summary)));
    else appendLinkified(prose, proposal.summary, 'list-item__sub');
    sec.appendChild(prose);
    body.appendChild(sec);
  }

  if (proposal.not_done) {
    const nd = el('div', 'proj-review__notdone proj-review__notdone--modal');
    nd.appendChild(el('strong', null, 'Not done: '));
    const span = el('span');
    if (typeof linkifyText === 'function') linkifyText(String(proposal.not_done), span);
    else span.textContent = String(proposal.not_done);
    nd.appendChild(span);
    body.appendChild(nd);
  }

  if ((p.files || []).length) {
    const sec = el('section', 'proj-modal__sec');
    appendProjectFiles(sec, p.files, `Files & deliverables (${p.files.length})`);
    body.appendChild(sec);
  }

  if (proposal.verdicts?.length) {
    const sec = el('section', 'proj-modal__sec');
    sec.appendChild(el('h4', 'proj-modal__sec-title', `Criteria & verdicts (${proposal.verdicts.length})`));
    sec.appendChild(buildVerdictList(proposal.verdicts, { compact: false }));
    body.appendChild(sec);
  } else if ((p.criteria || []).length) {
    const sec = el('section', 'proj-modal__sec');
    sec.appendChild(el('h4', 'proj-modal__sec-title', `Checklist (${p.criteria.length})`));
    const ul = el('ul', 'project-verdicts');
    p.criteria.forEach((c) => {
      const li = el('li', 'project-verdict');
      li.appendChild(el('div', 'list-item__sub',
        `${c.origin === 'owner' ? 'You asked' : 'Agent chose'}: ${c.text}`));
      ul.appendChild(li);
    });
    sec.appendChild(ul);
    body.appendChild(sec);
  }

  if ((proposal.notes || []).length) {
    const sec = el('section', 'proj-modal__sec');
    sec.appendChild(el('h4', 'proj-modal__sec-title', 'Notes'));
    proposal.notes.forEach((n) => appendLinkified(sec, n, 'list-item__sub'));
    body.appendChild(sec);
  }

  if (proposal.evidence?.length || proposal.evidence_detail?.length) {
    const sec = el('section', 'proj-modal__sec');
    sec.appendChild(el('h4', 'proj-modal__sec-title', 'Verification checks'));
    if (proposal.evidence?.length) {
      const checks = el('div', 'list-item__meta proj-review__checks');
      checks.textContent = `Checks it ran: ${proposal.evidence.join('; ')}`;
      sec.appendChild(checks);
    }
    if (proposal.evidence_detail?.length) {
      sec.appendChild(buildEvidenceDisclosure(proposal.evidence_detail, { openByDefault: true }));
    }
    body.appendChild(sec);
  }

  const foot = el('div', 'proj-modal__foot');
  const footLeft = el('div', 'proj-modal__foot-group');
  const briefBtn = el('button', 'btn btn--sm btn--ghost', 'Briefing');
  briefBtn.type = 'button';
  briefBtn.onclick = () => openProjectBrief(p);
  const transBtn = el('button', 'btn btn--sm btn--ghost', 'Transcript');
  transBtn.type = 'button';
  transBtn.onclick = () => openProjectTranscript(p);
  footLeft.append(transBtn, briefBtn);
  if (p.cycle && typeof openProjectCycle === 'function') {
    const cycBtn = el('button', 'btn btn--sm btn--ghost proj-cycle-btn', 'Work cycle');
    cycBtn.type = 'button';
    cycBtn.onclick = () => openProjectCycle(p);
    footLeft.appendChild(cycBtn);
  }
  if (p.proposal) {
    const checksBtn = el('button', 'btn btn--sm btn--ghost', "Manager's checks");
    checksBtn.type = 'button';
    checksBtn.onclick = () => openProjectChecks(p);
    footLeft.appendChild(checksBtn);
  }

  const footRight = el('div', 'proj-modal__foot-group');
  if (p.status === 'stakeholder_review' || p.status === 'done') {
    const back = el('button', 'btn btn--sm btn--ghost', 'Request changes');
    back.type = 'button';
    back.onclick = async () => {
      const note = await askForChanges(p);
      if (note) {
        ov.remove();
        decideProject(p, 'changes', back, note);
      }
    };
    footRight.appendChild(back);
  }
  if (p.status === 'stakeholder_review') {
    const ok = el('button', 'btn btn--sm btn--primary', 'Accept as done');
    ok.type = 'button';
    ok.onclick = () => {
      ov.remove();
      decideProject(p, 'accept', ok);
    };
    footRight.appendChild(ok);
  }
  const doneBtn = el('button', 'btn btn--sm btn--ghost', 'Close');
  doneBtn.type = 'button';
  doneBtn.onclick = () => ov.remove();
  footRight.appendChild(doneBtn);

  foot.append(footLeft, footRight);
  modal.append(head, body, foot);
  ov.appendChild(modal);
  ov.addEventListener('click', (e) => { if (e.target === ov) ov.remove(); });
  mountModal(ov, modal, `Review: ${p.title}`, close);
}

/** Read the worker's briefing and any separate update it proposed, rendered as
    clean Markdown with clickable links and interactive workspace file cards. */
async function openProjectBrief(project) {
  let brief;
  let proposal;
  try {
    ({ brief, proposal } = await api(`/api/projects/${project.id}/brief`));
  } catch (error) {
    toast(error.message, { error: true });
    return;
  }
  const briefText = (brief && brief.text) || 'The worker has not written a briefing yet.';
  let rawText = briefText;
  if (brief && brief.truncated) rawText += '\n\nBriefing truncated.';
  if (proposal && proposal.text) rawText += '\n\nProposed update\n\n' + proposal.text;
  if (proposal && proposal.truncated) rawText += '\n\nProposal truncated.';

  const title = `Briefing for ${project.title}`;
  const ov = el('div', 'overlay');
  const card = el('div', 'modal__card proj-modal lib-preview');
  card.setAttribute('role', 'dialog');

  const head = el('div', 'proj-modal__head');
  head.appendChild(el('h3', 'proj-modal__title', title));
  const acts = el('div', 'proj-modal__foot-group');
  let mode = 'rendered';
  const toggle = el('button', 'btn btn--sm btn--ghost', 'Raw');
  toggle.type = 'button';
  const close = el('button', 'btn btn--sm btn--ghost', 'Close');
  close.type = 'button';
  close.onclick = () => ov.remove();
  acts.append(toggle, copyBtn('briefing', rawText), close);
  head.appendChild(acts);

  const stage = el('div', 'proj-modal__body');
  const drawStage = () => {
    stage.textContent = '';
    if (mode === 'rendered' && typeof renderMarkdown === 'function') {
      toggle.textContent = 'Raw';
      const doc = el('div', 'proj-modal__prose b__body');
      doc.appendChild(renderMarkdown(briefText));
      if (brief && brief.truncated) {
        doc.appendChild(el('p', 'field__hint', 'Briefing truncated.'));
      }
      if (proposal && proposal.text) {
        const sub = el('div', 'proj-brief__proposal');
        sub.appendChild(el('h4', 'proj-modal__sec-title', 'Proposed update'));
        sub.appendChild(renderMarkdown(proposal.text));
        if (proposal.truncated) sub.appendChild(el('p', 'field__hint', 'Proposal truncated.'));
        doc.appendChild(sub);
      }
      stage.appendChild(doc);
      if (typeof hydrateFilePreviews === 'function') {
        hydrateFilePreviews(doc, rawText, []);
      }
    } else {
      toggle.textContent = 'Rendered';
      stage.appendChild(el('pre', 'lib-preview__body', rawText));
    }
  };
  toggle.onclick = () => {
    mode = mode === 'rendered' ? 'raw' : 'rendered';
    drawStage();
  };
  drawStage();

  card.append(head, stage);
  ov.appendChild(card);
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  mountModal(ov, card, title, close);
}
