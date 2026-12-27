/* Render model-authored data with a closed set of declarative display and input elements. */

/* #55 review (P2): one counter for the page lifetime. Two cards asking
   for the same secret name must not share a label id — the later
   input's aria-labelledby would resolve to the first card's label. */
let secretLabelSeq = 0;

function cardLinked(tag, cls, text) {
  const node = el(tag, cls);
  if (typeof linkifyText === 'function') linkifyText(text, node);
  else node.textContent = String(text ?? '');
  return node;
}

function cardTable(columns, rows) {
  const wrap = el('div', 'card__table');
  const table = el('table', 'md__tbl');
  const headings = el('tr');
  columns.forEach(column => {
    const cell = el('th', null, column);
    cell.scope = 'col';
    headings.appendChild(cell);
  });
  const head = el('thead');
  head.appendChild(headings);
  const body = el('tbody');
  rows.forEach(values => {
    const row = el('tr');
    values.forEach(value => row.appendChild(cardLinked('td', null, value)));
    body.appendChild(row);
  });
  table.append(head, body);
  wrap.appendChild(table);
  return wrap;
}

function svgNode(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function cardChart(component) {
  const root = el('figure', 'card__chart');
  const title = el('figcaption', null, component.label);
  const vals = component.values.slice(0, 120);
  const labels = vals.map((_, i) => component.labels?.[i] ?? String(i + 1));
  const sparkline = component.type === 'sparkline';
  const width = 360;
  const height = sparkline ? 66 : 146;
  const hi = Math.max(0, ...vals);
  const lo = Math.min(0, ...vals);
  const span = hi - lo || 1;
  const cell = (width - 24) / Math.max(vals.length, 1);
  const px = i => 12 + (i + .5) * cell;
  const py = y => height - 10 - (y - lo) * (height - 20) / span;
  const base = py(0);
  const points = vals.map((value, i) => `${px(i)},${py(value)}`);
  const svg = svgNode('svg', { viewBox: `0 0 ${width} ${height}`, 'aria-hidden': 'true' });
  svg.appendChild(svgNode('line', { x1: 8, x2: width - 8, y1: base, y2: base,
    class: 'card__axis' }));
  if (component.kind === 'bar') {
    vals.forEach((value, i) => svg.appendChild(svgNode('rect', {
      x: px(i) - cell * .36, y: Math.min(py(value), base),
      width: cell * .72, height: Math.max(1, Math.abs(base - py(value))),
      class: 'card__plot-fill',
    })));
  } else {
    if (component.kind === 'area') {
      svg.appendChild(svgNode('polygon', {
        points: `${px(0)},${base} ${points.join(' ')} ${px(vals.length - 1)},${base}`,
        class: 'card__plot-area',
      }));
    }
    svg.appendChild(svgNode('polyline', { points: points.join(' '), class: 'card__plot' }));
    if (!sparkline) vals.forEach((value, i) => svg.appendChild(svgNode('circle', {
      cx: px(i), cy: py(value), r: 2, class: 'card__plot-fill',
    })));
  }
  const data = el('details');
  data.appendChild(el('summary', null, 'Chart data'));
  const rows = vals.map((value, i) => [labels[i], String(value)]);
  data.append(cardTable(['Label', 'Value'], rows),
    copyBtn('chart data', ['Label\tValue', ...rows.map(row => row.join('\t'))].join('\n')));
  root.append(title, svg);
  if (component.sampled_from) root.appendChild(el('p', 'card__sample',
    `Showing ${vals.length} of ${component.sampled_from} points.`));
  root.appendChild(data);
  return root;
}

function cardFallback(component) {
  const error = el('details', 'card__unsupported');
  error.append(el('summary', null, `Unsupported component: ${component?.type || 'unknown'}`),
    el('pre', null, JSON.stringify(component, null, 2).slice(0, 12000)));
  return error;
}

function cardIndicator(component, tag) {
  const group = el('div', 'card__indicator');
  const title = el('span', null, component.label);
  const meter = el(tag);
  meter.max = 100;
  meter.value = component.value;
  meter.setAttribute('aria-label', component.label);
  const pct = Math.round(Number(component.value) * 10) / 10;
  group.append(title, meter, el('span', null, `${pct}%`));
  return group;
}

const CARD_RENDERERS = {
  text: c => cardLinked(c.style === 'heading' ? 'h3' : 'p', `card__text card__text--${c.style || 'body'}`, c.text),
  stat(c) {
    const stat = el('div', 'card__stat');
    stat.append(el('span', 'card__label', c.label), el('strong', null, c.value));
    if (c.detail) stat.appendChild(cardLinked('small', null, c.detail));
    return stat;
  },
  factset(c) {
    const facts = el('dl', 'card__facts');
    c.facts.forEach(fact => facts.append(el('dt', null, fact.label), cardLinked('dd', null, fact.value)));
    return facts;
  },
  table: c => cardTable(c.columns, c.rows),
  image(c) {
    if (!['attachment', 'artifact'].includes(c.source)
        || !Number.isSafeInteger(c.id) || c.id < 1) return cardFallback(c);
    const fig = el('figure', 'card__image');
    const img = el('img');
    const raw = `/api/${c.source}s/${c.id}/raw`;
    img.src = `${raw}?inline=1`;
    img.alt = c.alt;
    img.loading = 'lazy';
    img.onclick = () => openLightbox(`${raw}?inline=1`, c.alt || 'image', raw);
    fig.appendChild(img);
    if (c.caption) fig.appendChild(cardLinked('figcaption', null, c.caption));
    return fig;
  },
  badge: c => el('span', `chip card__badge card__badge--${c.tone || 'neutral'}`, c.text),
  progress: c => cardIndicator(c, 'progress'),
  gauge: c => cardIndicator(c, 'meter'),
  sparkline: cardChart,
  chart: cardChart,
  divider: () => el('hr', 'card__divider'),
  container(c, depth, ctx) {
    const group = el('div', `card__layout card__layout--${c.layout || 'stack'}`);
    c.children.forEach(child => group.appendChild(renderComponent(child, depth + 1, ctx)));
    return group;
  },
  document(c) {
    if (!['attachment', 'artifact'].includes(c.source)
        || !Number.isSafeInteger(c.id) || c.id < 1) return cardFallback(c);
    const wrap = el('div', 'card__doc');
    const head = el('div', 'card__doc-head');
    head.append(
      el('strong', 'card__doc-title', c.title || 'Document'),
      el('span', 'card__doc-note', 'Sandboxed · scripts disabled'));
    const raw = `/api/${c.source}s/${c.id}/raw`;
    const dl = el('a', 'btn btn--sm btn--ghost card__doc-dl', 'Download');
    dl.href = raw;
    dl.setAttribute('download', c.title || 'document');
    head.appendChild(dl);
    const frame = document.createElement('iframe');
    frame.className = 'card__doc-frame';
    frame.setAttribute('sandbox', '');
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.title = c.title || 'Sandboxed document';
    const h = Number.isInteger(c.height) ? Math.max(120, Math.min(720, c.height)) : 320;
    frame.style.height = `${h}px`;
    frame.src = `${raw}?inline=1`;
    wrap.append(head, frame);
    return wrap;
  },
  code(c) {
    const wrap = el('div', 'card__code');
    const head = el('div', 'card__code-head');
    head.append(el('span', 'card__code-lang', c.language || 'code'), copyBtn('code', c.code || ''));
    wrap.append(head, el('pre', 'card__code-body', c.code || ''));
    if (c.caption) wrap.appendChild(cardLinked('div', 'card__code-cap', c.caption));
    return wrap;
  },
  checklist(c) {
    const ul = el('ul', 'card__checklist');
    (c.items || []).forEach((it) => {
      const li = el('li', 'card__check-item' + (it.done ? ' is-done' : ''));
      const mark = el('span', 'card__check-mark', it.done ? '✓' : '○');
      mark.setAttribute('aria-hidden', 'true');
      const body = el('div', 'card__check-body');
      body.appendChild(cardLinked('div', 'card__check-text', it.text || ''));
      if (it.detail) body.appendChild(cardLinked('div', 'card__check-detail', it.detail));
      li.append(mark, body);
      ul.appendChild(li);
    });
    return ul;
  },
  timeline(c) {
    const ol = el('ol', 'card__timeline');
    (c.items || []).forEach((it) => {
      const li = el('li', `card__tl-item card__tl-item--${it.tone || 'neutral'}`);
      li.append(
        el('div', 'card__tl-time', it.time || ''),
        cardLinked('div', 'card__tl-title', it.title || ''));
      if (it.detail) li.appendChild(cardLinked('div', 'card__tl-detail', it.detail));
      ol.appendChild(li);
    });
    return ol;
  },
  link(c) {
    if (!/^https?:\/\//i.test(String(c.url || ''))) return cardFallback(c);
    const a = el('a', 'card__link', c.label || c.url);
    a.href = c.url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    return a;
  },
  form(c, depth, ctx) {
    const form = el('form', 'card__form');
    form.dataset.cardFormId = String(c.id || '');
    form.noValidate = true;
    const subCtx = Object.assign({}, ctx, { formId: c.id || null });
    (c.children || []).forEach(child => form.appendChild(renderComponent(child, depth + 1, subCtx)));
    const hasSendBtn = (c.children || []).some(
      ch => ch && ch.type === 'button' && ch.action && ch.action.type === 'send'
    );
    if (!hasSendBtn) {
      const btn = el('button', 'btn btn--primary card__btn', c.submit_label || 'Submit');
      btn.type = 'submit';
      form.appendChild(btn);
    }
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      submitCardAction(form.closest('.chat-card'), {
        action_label: c.submit_label || 'Submit',
        form_id: c.id || null,
        scopeEl: form,
      });
    });
    return form;
  },
  input(c) {
    const wrap = el('label', 'card__field');
    wrap.dataset.cardField = c.name;
    wrap.dataset.cardFieldType = 'input';
    const lbl = el('span', 'card__field-label', c.label + (c.required ? ' *' : ''));
    const inp = el('input', 'card__input');
    inp.type = ['text', 'email', 'number', 'date', 'url'].includes(c.input_type) ? c.input_type : 'text';
    inp.name = c.name;
    if (c.placeholder) inp.placeholder = c.placeholder;
    if (c.value != null) inp.value = String(c.value);
    if (c.required) inp.required = true;
    wrap.append(lbl, inp);
    return wrap;
  },
  secret_input(c) {
    /* #55: agent-requested secret capture. The value is POSTed to /api/vault
       on submit and never enters the card_action payload, the event log, or
       a model turn; the spec carries no value, so a re-render can never
       repopulate it. */
    const wrap = el('label', 'card__field');
    wrap.dataset.cardField = c.name;
    wrap.dataset.cardFieldType = 'secret_input';
    /* #55 review: the `*` marker is driven by the schema like every other
       field — the server normalizes secret_input to required=true at emit,
       so this can never drift from the always-required behavior. */
    const lbl = el('span', 'card__field-label', c.label + (c.required ? ' *' : ''));
    /* #55 review (High): explicit label association for screen readers.
       The wrap <label> gives implicit association, but a secret field
       needs its accessible name to be unambiguous, so the input also
       names its label span via aria-labelledby. The id is unique per
       rendered field (#55 review P2): two cards asking for the same
       secret name — an initial capture followed by a rotation — must
       not share one, or the later input would announce the first
       card's label. */
    const lblId = `card-secret-label-${String(c.name).replace(/[^A-Za-z0-9_-]/g, '-')}-${++secretLabelSeq}`;
    lbl.id = lblId;
    const inp = el('input', 'card__input');
    inp.type = 'password';
    inp.name = c.name;
    inp.autocomplete = 'new-password';
    /* #55 review (Medium): aria-labelledby overrides the wrapping
       <label>'s implicit name, so the visible `*` alone no longer
       carries the required-ness to a screen reader. Name a
       visually-hidden "required" span alongside the label so the
       accessible name says so explicitly; the explicit association
       from the earlier High review is kept. */
    let labelledBy = lblId;
    let req = null;
    if (c.required) {
      req = el('span', 'sr-only', 'required');
      req.id = `${lblId}-required`;
      labelledBy = `${lblId} ${req.id}`;
    }
    inp.setAttribute('aria-labelledby', labelledBy);
    if (c.required) inp.required = true;
    if (c.hint) inp.placeholder = c.hint;
    wrap.append(lbl, ...(req ? [req] : []), inp);
    /* #55 review (Medium): the pattern hint is field help, not a generic
       card caption — it gets its own class so its place in the hierarchy
       (label > input > persistent help, vs the hint placeholder inside
       the input) stays explicit and can't blur with caption restyles.
       It also gets an id the input points at via aria-describedby, so
       screen readers announce the format guidance on focus. */
    if (c.pattern_hint) {
      const hint = el('div', 'card__field-hint', c.pattern_hint);
      hint.id = `${lblId}-hint`;
      inp.setAttribute('aria-describedby', hint.id);
      wrap.appendChild(hint);
    }
    return wrap;
  },
  textarea(c) {
    const wrap = el('label', 'card__field');
    wrap.dataset.cardField = c.name;
    wrap.dataset.cardFieldType = 'textarea';
    const lbl = el('span', 'card__field-label', c.label + (c.required ? ' *' : ''));
    const ta = el('textarea', 'card__textarea');
    ta.name = c.name;
    ta.rows = Number.isInteger(c.rows) ? Math.max(2, Math.min(10, c.rows)) : 3;
    if (c.placeholder) ta.placeholder = c.placeholder;
    if (c.value != null) ta.value = String(c.value);
    if (c.required) ta.required = true;
    wrap.append(lbl, ta);
    return wrap;
  },
  select(c) {
    const wrap = el('label', 'card__field');
    wrap.dataset.cardField = c.name;
    wrap.dataset.cardFieldType = 'select';
    const lbl = el('span', 'card__field-label', c.label + (c.required ? ' *' : ''));
    const sel = el('select', 'card__select');
    sel.name = c.name;
    if (c.required) sel.required = true;
    if (!c.value) {
      const blank = el('option', null, 'Select…');
      blank.value = '';
      sel.appendChild(blank);
    }
    (c.options || []).forEach((opt) => {
      const o = el('option', null, opt.label);
      o.value = opt.value;
      if (c.value === opt.value) o.selected = true;
      sel.appendChild(o);
    });
    wrap.append(lbl, sel);
    return wrap;
  },
  choice(c) {
    const fs = el('fieldset', 'card__field card__choice');
    fs.dataset.cardField = c.name;
    fs.dataset.cardFieldType = c.multi ? 'choice-multi' : 'choice-single';
    if (c.required) fs.dataset.cardRequired = '1';
    fs.appendChild(el('legend', 'card__field-label', c.label + (c.required ? ' *' : '')));
    const group = el('div', 'card__choices');
    const groupName = `card-choice-${c.name}-${Math.random().toString(36).slice(2, 8)}`;
    (c.options || []).forEach((opt) => {
      const lab = el('label', 'card__choice-opt');
      const inp = el('input');
      inp.type = c.multi ? 'checkbox' : 'radio';
      inp.name = c.multi ? c.name : groupName;
      inp.value = opt.value;
      if (!c.multi && c.value === opt.value) inp.checked = true;
      lab.append(inp, el('span', null, opt.label));
      group.appendChild(lab);
    });
    fs.appendChild(group);
    return fs;
  },
  checkbox(c) {
    const lab = el('label', 'card__checkbox');
    lab.dataset.cardField = c.name;
    lab.dataset.cardFieldType = 'checkbox';
    if (c.required) lab.dataset.cardRequired = '1';
    const inp = el('input');
    inp.type = 'checkbox';
    inp.name = c.name;
    inp.checked = !!c.checked;
    if (c.required) inp.required = true;
    lab.append(inp, el('span', null, c.label + (c.required ? ' *' : '')));
    return lab;
  },
  button(c, _depth, ctx) {
    const act = c.action || {};
    const styleCls = c.style === 'primary' ? 'btn--primary'
      : c.style === 'danger' ? 'btn--danger' : 'btn--ghost';
    if (act.type === 'open') {
      if (!/^https?:\/\//i.test(String(act.url || ''))) return cardFallback(c);
      const a = el('a', `btn ${styleCls} card__btn`, c.label);
      a.href = act.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      return a;
    }
    if (act.type !== 'send') return cardFallback(c);
    const btn = el('button', `btn ${styleCls} card__btn`, c.label);
    btn.type = 'button';
    btn.addEventListener('click', () => {
      const card = btn.closest('.chat-card');
      const targetFormId = act.form || (ctx && ctx.formId) || null;
      const scopeEl = targetFormId
        ? (card && card.querySelector(`[data-card-form-id="${CSS.escape(targetFormId)}"]`)) || card
        : card;
      submitCardAction(card, {
        action_label: c.label,
        form_id: targetFormId,
        scopeEl,
      });
    });
    return btn;
  },
};

function collectCardValues(scopeEl, formId) {
  const values = {};
  /* #55 review: a null-prototype dict, so a secret named `__proto__`
     (accepted by the vault's name pattern) is stored as data instead
     of hitting Object.prototype's setter and vanishing. */
  const secrets = Object.create(null);
  if (!scopeEl) return { values, secrets, error: null };
  const fields = scopeEl.querySelectorAll('[data-card-field]');
  for (const field of fields) {
    const ownerForm = field.closest('[data-card-form-id]');
    const ownerId = ownerForm ? ownerForm.dataset.cardFormId : null;
    if (formId ? ownerId !== formId : ownerId !== null) continue;
    const name = field.dataset.cardField;
    const ftype = field.dataset.cardFieldType;
    if (ftype === 'secret_input') {
      /* #55: kept out of `values` entirely — it is POSTed to /api/vault
         by submitCardAction and never reaches card_action. */
      const ctrl = field.querySelector('input');
      const val = ctrl ? ctrl.value : '';
      if (!String(val).trim()) {
        return { values, secrets, error: `Please fill in ${name}.` };
      }
      secrets[name] = val;
    } else if (ftype === 'input' || ftype === 'textarea' || ftype === 'select') {
      const ctrl = field.querySelector('input, textarea, select');
      const val = ctrl ? ctrl.value : '';
      if (ctrl && ctrl.required && !String(val).trim()) {
        return { values, secrets, error: `Please fill in ${name}.` };
      }
      values[name] = val;
    } else if (ftype === 'choice-single') {
      const checked = field.querySelector('input[type="radio"]:checked');
      if (field.dataset.cardRequired === '1' && !checked) {
        return { values, secrets, error: `Please choose an option for ${name}.` };
      }
      if (checked) values[name] = checked.value;
    } else if (ftype === 'choice-multi') {
      const picked = [...field.querySelectorAll('input[type="checkbox"]:checked')].map(i => i.value);
      if (field.dataset.cardRequired === '1' && !picked.length) {
        return { values, secrets, error: `Please select at least one option for ${name}.` };
      }
      values[name] = picked;
    } else if (ftype === 'checkbox') {
      const cb = field.querySelector('input[type="checkbox"]');
      const checked = !!(cb && cb.checked);
      if (field.dataset.cardRequired === '1' && !checked) {
        return { values, secrets, error: `Please check ${name}.` };
      }
      values[name] = checked;
    }
  }
  return { values, secrets, error: null };
}

function showCardError(card, msg) {
  if (!card) return;
  let err = card.querySelector('.card__error');
  if (!msg) {
    if (err) err.remove();
    return;
  }
  if (!err) {
    err = el('div', 'card__error');
    err.setAttribute('role', 'alert');
    card.appendChild(err);
  }
  err.textContent = msg;
}

/* #55: store one captured secret straight to the vault. POST creates, PUT
   rotates when the name already exists (the server answers 409 for a
   duplicate name); the server's own error (e.g. the name pattern) is
   thrown so the card shows it inline. */
/* #55 review (P2): the vault name pattern, mirrored from the server
   (server/routes.py `_VAULT_NAME`) so a bad name is caught before the
   first write — the server stays the enforcer on every write. */
const VAULT_NAME_RE = /^[a-z0-9_-]{1,40}$/;
async function storeCardSecret(name, value) {
  try {
    await api('/api/vault', { method: 'POST', body: { name, value } });
  } catch (e) {
    if (e && e.status === 409) {
      await api(`/api/vault/${encodeURIComponent(name)}`, { method: 'PUT', body: { value } });
      return;
    }
    throw e;
  }
}

async function submitCardAction(card, opts) {
  if (!card || card.classList.contains('is-settled') || card.dataset.submitting === '1') return;
  const seq = Number(card.dataset.cardSeq || 0);
  if (!seq || !state.chatId) {
    showCardError(card, 'Card cannot be submitted right now.');
    return;
  }
  /* #55 review: capture the originating chat before the first await —
     switching chats while a vault write is pending must not retarget
     the settlement at the newly selected chat. */
  const chatId = state.chatId;
  const { values, secrets, error } = collectCardValues(opts.scopeEl || card, opts.form_id || null);
  if (error) {
    showCardError(card, error);
    return;
  }
  const hasSecrets = Object.keys(secrets).length > 0;
  if (hasSecrets) {
    /* #55 review (P2): a bad secret name must abort before any vault
       write — same message the server sends, so the inline error and
       the existing invalid-name test stay identical. */
    for (const name of Object.keys(secrets)) {
      if (!VAULT_NAME_RE.test(name)) {
        showCardError(card, 'name must match [a-z0-9_-]{1,40}');
        return;
      }
    }
  }
  showCardError(card, '');
  card.dataset.submitting = '1';
  const controls = [...card.querySelectorAll('input, textarea, select, button')];
  controls.forEach(c => { c.disabled = true; });
  /* #101: the preflight claims this card's single-flight reservation
     and returns its token; the final call below must present it, so
     a second concurrent submission fails at preflight — before its
     vault PUT — instead of rotating the credential and only then
     learning the card was settled. */
  let submissionToken = null;
  try {
    if (hasSecrets) {
      /* #55 review (P2): validate the whole submission server-side
         BEFORE any vault mutation. A card with an existing secret and
         an over-long ordinary field used to rotate the credential
         first and only then fail validation in card_action, leaving
         the working credential irreversibly replaced on a rejected
         submission. The preflight carries no secret values — they
         still go to /api/vault only, after this passes. */
      let pre;
      try {
        pre = await api(`/api/chats/${chatId}/card_action`, {
          method: 'POST',
          body: {
            card_seq: seq,
            action_label: opts.action_label,
            form_id: opts.form_id || null,
            values,
            validate_only: true,
          },
        });
      } catch (e) {
        if (e && e.status === 409) {
          /* #116 review: a preflight 409 means another tab holds
             this card's reservation (up to 60 s) — say so plainly
             instead of the bare server detail, so the user knows
             to wait a moment and retry rather than seeing a
             generic failure. Other failures rethrow to the shared
             catch below, which re-enables the controls. */
          delete card.dataset.submitting;
          controls.forEach(c => { c.disabled = false; });
          showCardError(card, 'This card is being submitted in another tab — please wait a moment and try again.');
          return;
        }
        throw e;
      }
      submissionToken = pre && pre.submission_token;
    }
    /* Secrets go to the vault and never enter the card_action body;
       a vault failure aborts before anything is submitted or persisted. */
    for (const [name, value] of Object.entries(secrets)) {
      await storeCardSecret(name, value);
    }
    const res = await api(`/api/chats/${chatId}/card_action`, {
      method: 'POST',
      body: {
        card_seq: seq,
        action_label: opts.action_label,
        form_id: opts.form_id || null,
        values,
        submission_token: submissionToken,
      },
    });
    settleCardAction({
      card_seq: seq,
      label: res.label || opts.action_label,
      values: res.values || values,
      stored_secrets: res.stored_secrets || [],
    });
  } catch (e) {
    delete card.dataset.submitting;
    controls.forEach(c => { c.disabled = false; });
    showCardError(card, String(e.message || e));
  }
}

function settleCardAction(payload) {
  if (!payload || !payload.card_seq) return;
  const card = document.querySelector(`.chat-card[data-card-seq="${payload.card_seq}"]`);
  if (!card) return;
  const vals = (payload.values && typeof payload.values === 'object') ? payload.values : {};
  const stored = Array.isArray(payload.stored_secrets) ? payload.stored_secrets : [];
  /* Reflect persisted values into controls so reload shows exact submitted state. */
  card.querySelectorAll('[data-card-field]').forEach((field) => {
    const name = field.dataset.cardField;
    const ftype = field.dataset.cardFieldType;
    if (ftype === 'secret_input' && stored.includes(name)) {
      /* #55: never repopulate a secret — show the stored name instead. */
      const ctrl = field.querySelector('input');
      if (ctrl) ctrl.value = '';
      if (!field.querySelector('.card__stored-note')) {
        field.appendChild(el('div', 'card__text--caption card__stored-note', `Stored \`${name}\``));
      }
      return;
    }
    if (!Object.prototype.hasOwnProperty.call(vals, name)) return;
    const v = vals[name];
    if (ftype === 'input' || ftype === 'textarea' || ftype === 'select') {
      const ctrl = field.querySelector('input, textarea, select');
      if (ctrl && v != null) ctrl.value = String(v);
    } else if (ftype === 'choice-single') {
      field.querySelectorAll('input[type="radio"]').forEach(r => { r.checked = (r.value === String(v)); });
    } else if (ftype === 'choice-multi' && Array.isArray(v)) {
      field.querySelectorAll('input[type="checkbox"]').forEach(c => { c.checked = v.includes(c.value); });
    } else if (ftype === 'checkbox') {
      const cb = field.querySelector('input[type="checkbox"]');
      if (cb) cb.checked = !!v;
    }
  });
  card.querySelectorAll('input, textarea, select, button').forEach(c => { c.disabled = true; });
  showCardError(card, '');
  card.classList.add('is-settled');
  delete card.dataset.submitting;
  let badge = card.querySelector('.card__settled');
  if (!badge) {
    badge = el('div', 'card__settled');
    card.appendChild(badge);
  }
  const summaryBits = Object.entries(vals).map(([k, v]) => {
    const txt = Array.isArray(v) ? v.join(', ') : String(v);
    return `${k}: ${txt.length > 80 ? txt.slice(0, 77) + '…' : txt}`;
  });
  for (const name of stored) summaryBits.push(`stored \`${name}\``);
  badge.textContent = `Submitted: ${payload.label || 'Done'}`
    + (summaryBits.length ? ' · ' + summaryBits.join(' · ') : '');
}

function renderComponent(component, depth, ctx = {}) {
  const render = component && Object.prototype.hasOwnProperty.call(CARD_RENDERERS, component.type)
    && CARD_RENDERERS[component.type];
  if (!render || depth > 8) return cardFallback(component || {});
  try { return render(component, depth, ctx); }
  catch (_error) { return cardFallback(component); }
}

/** Render a stored card or make an incompatible version visible. */
function renderCard(spec, meta = null, seq = null) {
  const size = ['inline', 'normal', 'wide'].includes(spec?.size) ? spec.size : 'normal';
  const root = el('article', `chat-card chat-card--${size}`);
  if (seq) root.dataset.cardSeq = String(seq);
  if (spec?.version !== 1 || !Array.isArray(spec.components)) {
    root.appendChild(cardFallback(spec || {}));
    return root;
  }
  if (meta?.extension) {
    const source = meta.extension;
    root.appendChild(el('div', 'card__meta', `Saved extension output · ${source.id} ${source.version}`));
  }
  if (spec.title) root.appendChild(el('h2', null, spec.title));
  spec.components.forEach(component => root.appendChild(renderComponent(component, 0, {})));
  const bits = [];
  if (meta?.source) bits.push(`Source: ${meta.source}`);
  if (meta?.as_of) bits.push(`As of ${meta.as_of}`);
  if (bits.length) root.appendChild(cardLinked('footer', 'card__meta', bits.join(' \u00b7 ')));
  return root;
}
