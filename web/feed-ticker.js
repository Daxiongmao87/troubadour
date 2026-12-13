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
  if ('scrolling_headlines_days' in patch) body.scrolling_headlines_days = patch.scrolling_headlines_days;
  await api('/api/settings', { method: 'PUT', body });
  if (!state.user) return;
  if (Object.prototype.hasOwnProperty.call(body, 'scrolling_headlines')) {
    state.user.scrolling_headlines = body.scrolling_headlines;
    if (!body.scrolling_headlines) paintFeedTicker([]);
  }
  if (Object.prototype.hasOwnProperty.call(body, 'scrolling_headlines_chars')) {
    state.user.scrolling_headlines_chars = Number(body.scrolling_headlines_chars) || 0;
  }
  if ('scrolling_headlines_days' in body) state.user.scrolling_headlines_days = body.scrolling_headlines_days;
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
  const age = el('div', 'feed-ticker-prefs__len');
  const label = el('label', null, 'Show headlines from the last (days)');
  const days = el('input');
  label.htmlFor = days.id = `${prefix}-days`;
  days.type = 'number';
  days.inputMode = 'numeric';
  days.min = days.step = '1';
  days.placeholder = 'Unlimited';
  let saved = opts.days ?? state.user?.scrolling_headlines_days ?? '';
  days.value = saved;
  days.onchange = async () => {
    const value = days.value === '' ? null : Number(days.value);
    if (!days.validity.valid || (value !== null && !Number.isSafeInteger(value))) {
      days.value = saved;
      toast('Enter a positive whole number of days or leave blank.', { error: true });
      return;
    }
    days.disabled = true;
    try {
      await setFeedTickerConfig({ scrolling_headlines_days: value });
      saved = value ?? '';
    } catch (error) {
      days.value = saved;
      toast(String(error.message || error), { error: true });
    } finally {
      days.disabled = false;
    }
  };
  age.append(label, days);
  row.append(sw, lenWrap, age);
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
  const list = scroller.firstElementChild;
  let copy;
  let period = 0;
  const resize = () => {
    // Measure the original items without the extra separator at the join.
    const width = list.lastElementChild.getBoundingClientRect().right
      - list.firstElementChild.getBoundingClientRect().left;
    const loop = !reduceTickerMotion.matches && width > scroller.clientWidth;
    scroller.classList.toggle('looping', loop);
    if (loop && !copy) {
      copy = list.cloneNode(true);
      copy.setAttribute('aria-hidden', 'true');
      // Pointer targets only. Keyboard and screen readers use the originals.
      copy.querySelectorAll('button').forEach((button, index) => {
        const item = el('span', 'feed-ticker__copy');
        item.title = button.title;
        item.append(...button.childNodes);
        item.onclick = () => list.children[index].firstElementChild.click();
        button.replaceWith(item);
      });
      scroller.appendChild(copy);
    } else if (!loop && copy) {
      copy.remove();
      copy = null;
    }
    period = loop ? list.getBoundingClientRect().width : 0;
  };
  const observer = new ResizeObserver(resize);
  observer.observe(scroller);
  observer.observe(list);
  let frame = 0;
  const tick = stamp => {
    frame = 0;
    if (!strip.isConnected) return;

    const dt = previous ? Math.min(.1, (stamp - previous) / 1000) : 0;
    previous = stamp;
    if (!document.hidden && !pause && !reduceTickerMotion.matches
        && !strip.matches(':hover, :focus-within') && period > 0) {
      if (Math.abs(scroller.scrollLeft - lastScroll) > 2) position = scroller.scrollLeft;
      position = (position + dt * TICKER_SPEED) % period;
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
    resize();
    if (reduceTickerMotion.matches) {
      cancelAnimationFrame(frame);
      frame = 0;
    }
    else if (!frame) frame = requestAnimationFrame(tick);
  };
  reduceTickerMotion.addEventListener('change', onMotion);
  onMotion();
  return {
    setPause(stopped) { pause = stopped; },
    dispose() {
      observer.disconnect();
      cancelAnimationFrame(frame);
      reduceTickerMotion.removeEventListener('change', onMotion);
    },
  };
}

// Feed timestamps are Unix seconds. Source dates are UTC dates or zoned ISO instants.
function tickerDeadline(row, days, now) {
  if (row.seen_at != null || row.dismissed_at != null) return NaN;
  if (!days || row.kind !== 'post' || row.actionable) return Infinity;
  const created = Number.isFinite(row.created_at) ? row.created_at * 1000 : NaN;
  let published = NaN;
  for (const source of row.sources || []) {
    const date = source?.published || '';
    if (!/^\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d))?$/.test(date)) continue;
    const stamp = Date.parse(date);
    if (!Number.isFinite(stamp) || stamp > now) continue;
    if (new Date(date.slice(0, 10)).toISOString().slice(0, 10) !== date.slice(0, 10)) continue;
    if (!Number.isFinite(published) || stamp > published) published = stamp;
  }
  const time = Number.isFinite(published) ? published : created;
  // The boundary is inclusive. Expire on the first whole millisecond after it.
  return time <= now ? Math.floor(time + days * 86400000) + 1 : NaN;
}

function tickerEligible(row, days, now) {
  return tickerDeadline(row, days, now) > now;
}

function scheduleTickerExpiry(strip, rows, deadline) {
  clearTimeout(strip.expiryTimer);
  if (!Number.isFinite(deadline)) return;
  // Browser delays are signed 32-bit milliseconds. Chain longer waits.
  strip.expiryTimer = setTimeout(() => {
    if (strip.isConnected) paintFeedTicker(rows);
  }, Math.min(2147483647, Math.max(0, deadline - Date.now())));
}

/** Reconcile unread rows without replacing a focused, unchanged headline. */
function paintFeedTicker(rows) {
  const old = $('.feed-ticker');
  const header = $('.main > .header');
  const now = Date.now();
  let next = Infinity;
  const unread = feedTickerEnabled() ? rows.filter(row => {
    const deadline = tickerDeadline(row, state.user.scrolling_headlines_days, now);
    if (!(deadline > now)) return false;
    next = Math.min(next, deadline);
    return true;
  }) : [];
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
  if (old?.dataset.signature === signature) {
    scheduleTickerExpiry(old, rows, next);
    return;
  }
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
  const stopped = old?.querySelector('.feed-ticker__pause')?.getAttribute('aria-pressed') === 'true';
  const motion = animateHeadlines(strip, scroller, false);
  scheduleTickerExpiry(strip, rows, next);
  strip.disposeTicker = () => {
    clearTimeout(strip.expiryTimer);
    motion.dispose();
  };
  pause.onclick = () => {
    const value = pause.getAttribute('aria-pressed') !== 'true';
    pause.setAttribute('aria-pressed', String(value));
    pause.textContent = value ? 'Resume' : 'Pause';
    pause.setAttribute('aria-label', `${pause.textContent} scrolling headlines`);
    motion.setPause(value);
  };
  if (stopped) pause.click();
  if (focusId) list.querySelector(`[data-feed-id="${focusId}"]`)?.focus();
}
