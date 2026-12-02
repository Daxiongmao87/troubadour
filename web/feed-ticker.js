/* An opt-in, one-line view of unread Feed posts with configurable length. */
let feedFocusId = null;
const reduceTickerMotion = matchMedia('(prefers-reduced-motion: reduce)');
const TICKER_SPEED = 28;
const TICKER_MAX_CHARS = 500;

/** Return the signed-in account's persisted opt-in. */
function feedTickerEnabled() {
  return state.user?.scrolling_headlines === true;
}

/** Return the configured max headline length (0 = full headline, no cut). */
function feedTickerMaxChars() {
  const n = Number(state.user?.scrolling_headlines_chars || 0);
  return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), TICKER_MAX_CHARS) : 0;
}

/** Truncate a headline only when the user configured a positive char limit. */
function formatTickerTitle(title, maxChars) {
  const text = String(title || '').trim();
  if (!maxChars || text.length <= maxChars) return text;
  if (maxChars === 1) return '\u2026';
  return text.slice(0, maxChars - 1).trimEnd() + '\u2026';
}

async function setFeedTickerConfig(patch) {
  const body = {};
  if (Object.prototype.hasOwnProperty.call(patch, 'scrolling_headlines'))
    body.scrolling_headlines = !!patch.scrolling_headlines;
  if (Object.prototype.hasOwnProperty.call(patch, 'scrolling_headlines_chars'))
    body.scrolling_headlines_chars = patch.scrolling_headlines_chars;
  await api('/api/settings', { method: 'PUT', body });
  if (!state.user) return;
  if (Object.prototype.hasOwnProperty.call(body, 'scrolling_headlines')) {
    state.user.scrolling_headlines = body.scrolling_headlines;
    if (!body.scrolling_headlines) paintFeedTicker([]);
  }
  if (Object.prototype.hasOwnProperty.call(body, 'scrolling_headlines_chars')) {
    state.user.scrolling_headlines_chars = Number(body.scrolling_headlines_chars) || 0;
  }
  await refreshFeedBadge();
}

async function setFeedTickerEnabled(enabled) {
  await setFeedTickerConfig({ scrolling_headlines: enabled });
}

/** Shared opt-in + headline-length controls for Settings -> Proactive and Feed. */
function buildTickerControls(opts = {}) {
  const prefix = opts.idPrefix || 'ticker';
  const enabled = opts.enabled !== undefined ? !!opts.enabled : feedTickerEnabled();
  const initialChars = opts.chars !== undefined ? Number(opts.chars || 0) : feedTickerMaxChars();
  const wrap = el('div', 'field feed-ticker-prefs' + (opts.compact ? ' feed-ticker-prefs--compact' : ''));
  const row = el('div', 'feed-ticker-prefs__row');
  const sw = el('label', 'switch');
  const cb = el('input');
  cb.type = 'checkbox';
  cb.id = `${prefix}-on`;
  cb.checked = enabled;
  cb.onchange = async () => {
    cb.disabled = true;
    try { await setFeedTickerConfig({ scrolling_headlines: cb.checked }); }
    catch (error) {
      cb.checked = !cb.checked;
      toast(String(error.message || error), { error: true });
    } finally {
      cb.disabled = false;
    }
  };
  sw.append(cb, el('span', 'toggle'), el('span', 'switch__label', 'Scrolling headlines'));

  const lenWrap = el('div', 'feed-ticker-prefs__len');
  const lenLab = el('label', null, 'Headline max length');
  lenLab.htmlFor = `${prefix}-chars`;
  const lenIn = el('input');
  lenIn.id = `${prefix}-chars`;
  lenIn.type = 'number';
  lenIn.min = '0';
  lenIn.max = String(TICKER_MAX_CHARS);
  lenIn.step = '1';
  lenIn.inputMode = 'numeric';
  lenIn.placeholder = 'Full';
  lenIn.value = initialChars > 0 ? String(initialChars) : '';
  let savedChars = initialChars;
  lenIn.onchange = async () => {
    const raw = lenIn.value.trim();
    const parsed = raw === '' ? 0 : Number(raw);
    if (!Number.isInteger(parsed) || parsed < 0 || parsed > TICKER_MAX_CHARS) {
      toast(`Headline max length must be 0 to ${TICKER_MAX_CHARS} characters`, { error: true });
      lenIn.value = savedChars > 0 ? String(savedChars) : '';
      return;
    }
    lenIn.disabled = true;
    try {
      await setFeedTickerConfig({ scrolling_headlines_chars: parsed });
      savedChars = parsed;
      lenIn.value = parsed > 0 ? String(parsed) : '';
    } catch (error) {
      lenIn.value = savedChars > 0 ? String(savedChars) : '';
      toast(String(error.message || error), { error: true });
    } finally {
      lenIn.disabled = false;
    }
  };
  lenWrap.append(lenLab, lenIn);
  row.append(sw, lenWrap);
  wrap.appendChild(row);
  if (!opts.compact) {
    wrap.appendChild(el('div', 'field__hint',
      'Show unread Feed posts in a scrolling bar below the header. Leave max length blank or 0 to show full headlines.'));
  }
  return wrap;
}

function takeFeedFocus() {
  const id = feedFocusId;
  feedFocusId = null;
  return id;
}

function selectHeadline(id) {
  memGuard(() => {
    feedFocusId = id;
    state.view = 'feed';
    draw();
  });
}

function animateHeadlines(strip, scroller, pause) {
  let previous = 0;
  let position = scroller.scrollLeft;
  let lastScroll = scroller.scrollLeft;
  let direction = 1;
  let frame = 0;
  const tick = stamp => {
    frame = 0;
    if (!strip.isConnected) return;
    const max = scroller.scrollWidth - scroller.clientWidth;
    const dt = previous ? Math.min(.1, (stamp - previous) / 1000) : 0;
    previous = stamp;
    if (!document.hidden && !pause && !reduceTickerMotion.matches
        && !strip.matches(':hover, :focus-within') && max > 0) {
      if (Math.abs(scroller.scrollLeft - lastScroll) > 2) position = scroller.scrollLeft;
      position = Math.max(0, Math.min(max, position + direction * dt * TICKER_SPEED));
      if (position === 0 || position === max) direction = position === 0 ? 1 : -1;
      scroller.scrollLeft = position;
      lastScroll = scroller.scrollLeft;
    }
    if (!reduceTickerMotion.matches) frame = requestAnimationFrame(tick);
  };
  const onMotion = () => {
    if (!strip.isConnected) {
      reduceTickerMotion.removeEventListener('change', onMotion);
      return;
    }
    if (reduceTickerMotion.matches) cancelAnimationFrame(frame);
    else if (!frame) frame = requestAnimationFrame(tick);
  };
  reduceTickerMotion.addEventListener('change', onMotion);
  onMotion();
  return {
    setPause(stopped) { pause = stopped; },
    dispose() {
      cancelAnimationFrame(frame);
      reduceTickerMotion.removeEventListener('change', onMotion);
    },
  };
}

/** Reconcile unread rows without replacing a focused, unchanged headline. */
function paintFeedTicker(rows) {
  const old = $('.feed-ticker');
  const header = $('.main > .header');
  const unread = feedTickerEnabled() ? rows.filter(row => !row.seen_at && !row.dismissed_at) : [];
  if (!unread.length || !header) {
    old?.disposeTicker?.();
    old?.remove();
    return;
  }
  const maxChars = feedTickerMaxChars();
  const entries = unread.map(row => ({
    row,
    glyph: typeof feedGlyph === 'function' ? feedGlyph(row) : 'feed',
    tone: typeof feedTone === 'function' ? feedTone(row) : 'primary',
  }));
  const signature = JSON.stringify([
    maxChars,
    entries.map(e => [e.row.id, e.row.title, e.glyph, e.tone]),
  ]);
  if (old?.dataset.signature === signature) return;
  const strip = el('section', 'feed-ticker');
  strip.dataset.signature = signature;
  strip.setAttribute('aria-label', 'Unread Feed headlines');
  strip.setAttribute('aria-live', 'off');
  const scroller = el('div', 'feed-ticker__scroll');
  const list = el('ul', 'feed-ticker__list');
  list.setAttribute('role', 'list');
  for (const { row, glyph, tone } of entries) {
    const li = el('li');
    const headline = el('button', 'feed-ticker__item');
    headline.type = 'button';
    headline.title = row.title;
    headline.dataset.feedId = row.id;
    headline.dataset.icon = glyph;
    headline.dataset.tone = tone;
    const glyphWrap = el('span', 'feed-ticker__glyph');
    glyphWrap.dataset.icon = glyph;
    glyphWrap.dataset.tone = tone;
    glyphWrap.setAttribute('aria-hidden', 'true');
    if (typeof icon === 'function') glyphWrap.appendChild(icon(glyph, { size: 14 }));
    headline.append(glyphWrap, el('span', 'feed-ticker__title', formatTickerTitle(row.title, maxChars)));
    headline.onclick = () => selectHeadline(row.id);
    li.appendChild(headline);
    list.appendChild(li);
  }
  scroller.appendChild(list);
  const pause = el('button', 'feed-ticker__pause', 'Pause');
  pause.type = 'button';
  pause.setAttribute('aria-label', 'Pause scrolling headlines');
  pause.setAttribute('aria-pressed', 'false');
  strip.append(scroller, pause);
  const focusId = document.activeElement?.dataset.feedId;
  old?.disposeTicker?.();
  old?.remove();
  header.after(strip);
  const motion = animateHeadlines(strip, scroller, false);
  strip.disposeTicker = motion.dispose;
  pause.onclick = () => {
    const value = pause.getAttribute('aria-pressed') !== 'true';
    pause.setAttribute('aria-pressed', String(value));
    pause.textContent = value ? 'Resume' : 'Pause';
    pause.setAttribute('aria-label', `${pause.textContent} scrolling headlines`);
    motion.setPause(value);
  };
  if (focusId) list.querySelector(`[data-feed-id="${focusId}"]`)?.focus();
}
