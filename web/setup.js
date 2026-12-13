/* First installation only. The server owns the current step, including after reload. */
function renderOwnerSetup(step, capabilities = null) {
  const steps = {
    claim: ['1', 'Create your owner account', 'Use the one-time code from the person setting up this server. You’ll use your email and password to sign in later.'],
    model: ['2', 'Connect your model', 'Use your provider’s OpenAI-compatible API address. Troubadour will send a test request to check tool support.'],
    profile: ['3', 'Personalize your agent', 'These details are optional. You can change them later in Settings.'],
  };
  const [number, title, hint] = steps[step];
  const wrap = el('div', 'auth owner-setup');
  const card = el('div', 'auth__card');
  const head = el('div', 'auth__head');
  const brand = el('div', 'brand');
  brand.append(brandMark(32), el('span', 'brand__name', 'Troubadour'));
  head.append(brand, el('p', 'field__hint', 'Step ' + number + ' of 3'),
    el('h1', null, title), el('p', 'auth__sub', hint));
  if (capabilities) {
    const vision = capabilities.vision === true ? 'supported' :
      capabilities.vision === false ? 'unsupported' : 'unknown';
    const context = capabilities.context_window ? capabilities.context_window + ' tokens' : 'unknown';
    head.appendChild(el('p', 'field__hint', 'Tool check passed. Reported context ' + context + ' · Vision ' + vision));
  }
  const form = el('form');
  const message = el('p', 'auth__error');
  message.setAttribute('role', 'alert');
  message.hidden = true;
  const fields = {};
  const field = (name, label, type = 'text', required = true, autocomplete = 'off') => {
    const group = el('div', 'auth__group');
    const caption = el('label', null, label);
    const input = el('input');
    input.id = 'setup-' + name;
    input.type = type;
    input.autocomplete = autocomplete;
    input.required = required;
    caption.htmlFor = input.id;
    group.append(caption, input);
    form.appendChild(group);
    fields[name] = input;
    return input;
  };
  const secondary = (label, action) => {
    const button = el('button', 'linkbtn', label);
    button.type = 'button';
    button.onclick = action;
    return button;
  };
  const values = () => Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, v.value]));
  const say = (content, problem = false) => {
    message.hidden = false;
    message.classList.toggle('auth__error--info', !problem);
    message.textContent = content;
    message.scrollIntoView({ block: 'nearest' });
  };
  async function run(label, action) {
    const buttons = [...form.querySelectorAll('button, input')];
    buttons.forEach(b => { b.disabled = true; });
    say(label);
    try { await action(); }
    catch (e) { say(e.message || 'Could not finish this step. Try again.', true); }
    finally { buttons.forEach(b => { b.disabled = false; }); }
  }
  if (step === 'claim') {
    field('code', 'One-time setup code', 'password');
    field('email', 'Owner email', 'email', true, 'username');
    const pass = field('password', 'Password (at least 6 characters)', 'password', true, 'new-password');
    pass.minLength = 6;
  } else if (step === 'model') {
    const address = field('base_url', 'API base URL', 'url');
    address.placeholder = 'https://example.com/v1';
    const key = field('api_key', 'API key (optional)', 'password', false);
    const model = field('model', 'Model ID');
    model.placeholder = 'ID from your provider';
    const list = el('datalist');
    list.id = 'setup-models';
    model.setAttribute('list', list.id);
    form.append(list, secondary('Find available models', () => {
      if (!address.reportValidity()) return;
      run('Waiting for your provider’s model list. You can reload to retry.', async () => {
        const { models } = await api('/api/setup/discover', { body: values() });
        list.replaceChildren(...models.map(id => new Option(id, id)));
        if (models.length === 1) model.value = models[0];
        say(models.length === 1 ? 'Model ID filled in. Check it before connecting.' :
          models.length ? 'Choose a suggestion in Model ID or type one.' :
          'No list available. Enter the model ID from your provider.');
      });
    }));
    address.oninput = () => { key.value = ''; list.replaceChildren(); };
  } else {
    field('agent_name', 'Agent name', 'text', false).maxLength = 40;
    field('identity', 'How should your agent introduce itself?', 'text', false);
    field('preferences', 'What should it remember about you?', 'text', false);
    form.appendChild(el('p', 'field__hint', 'Saved in your agent’s memory. Leave out secrets.'));
  }
  const next = el('button', 'btn btn--primary',
    {claim: 'Create owner account', model: 'Test and connect', profile: 'Start chatting'}[step]);
  next.type = 'submit';
  form.append(message, next);
  const submit = (skip = false) => run(step === 'model'
    ? 'Waiting for a tool call from your provider. Reload to retry without recreating your account.'
    : 'Saving your setup…', async () => {
    const body = skip ? {} : values();
    if (step === 'profile' && !skip) {
      for (const [key, file] of [['identity', 'IDENTITY'], ['preferences', 'USER']]) {
        const text = body[key].trim();
        if (!text) continue;
        const path = '/api/memory/' + file;
        const prev = await api(path);
        if (!prev.text.trimEnd().endsWith('\n' + text)) {
          await api(path, { method: 'PUT', body: { text: prev.text.trimEnd() + '\n\n' + text + '\n' } });
        }
        delete body[key];
      }
    }
    const info = await api('/api/setup/' + step, { body });
    state.user = await api('/api/me');
    if (state.user.setup_step) return renderOwnerSetup(state.user.setup_step, step === 'model' ? info : null);
    clearHash();
    state.view = 'chat';
    renderShell();
    startShellPollers();
  });
  form.onsubmit = e => { e.preventDefault(); submit(); };
  if (step === 'profile') {
    const skip = el('div', 'auth__toggle');
    skip.append(secondary('Skip personalization', () => submit(true)));
    form.append(skip);
  }
  card.append(head, form);
  wrap.append(card);
  $('#app').replaceChildren(wrap);
  form.querySelector('input').focus();
}
