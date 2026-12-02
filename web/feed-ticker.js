/* An opt-in, one-line view of unread Feed posts. */
let feedFocusId = null;
const reduceTickerMotion = matchMedia('(prefers-reduced-motion: reduce)');
const TICKER_SPEED = 28;

/** Return the signed-in account's persisted opt-in. */
function feedTickerEnabled() {
  return state.user?.scrolling_headlines === true;
}

async function setFeedTickerEnabled(enabled) {
  await api('/api/settings', { method: 'PUT', body: { scrolling_headlines: enabled } });
  if (!state.user) return;
  state.user.scrolling_headlines = enabled;
  if (!enabled) paintFeedTicker([]);
  await refreshFeedBadge();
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
  const signature = JSON.stringify(unread.map(row => [row.id, row.title]));
  if (old?.dataset.signature === signature) return;
  const strip = el('section', 'feed-ticker');
  strip.dataset.signature = signature;
  strip.setAttribute('aria-label', 'Unread Feed headlines');
  strip.setAttribute('aria-live', 'off');
  const scroller = el('div', 'feed-ticker__scroll');
  const list = el('ul', 'feed-ticker__list');
  list.setAttribute('role', 'list');
  for (const row of unread) {
    const li = el('li');
    const headline = el('button', 'feed-ticker__item', row.title);
    headline.type = 'button';
    headline.title = row.title;
    headline.dataset.feedId = row.id;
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
