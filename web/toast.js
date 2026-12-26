/* Toast stack (gh #12): errors get role=alert, a red style, a longer
   window, click-to-dismiss, a persistent error log, and an optional
   action button (used by delete-undo). Action toasts and explicit
   pauseOnHover callers pause their countdown while hovered or focused.
   Max 3 on screen; the oldest is evicted, resuming a paused caller. */
function toast(msg, opts = {}) {
  const box = $('#toasts');
  syncToastClearance();
  const t = el('div', 'toast' + (opts.error ? ' toast--error' : ''));
  t.appendChild(document.createTextNode(msg));
  if (opts.error) {
    t.setAttribute('role', 'alert');
    state.errors.push({ at: Date.now(), msg });
    if (state.errors.length > 30) state.errors.shift();
  }
  let dead = false;
  let remaining = opts.ms || (opts.error ? 9000 : 3500);
  let started = 0;
  let timer = null;
  let paused = false;
  let hoverPaused = false;
  let focusPaused = false;
  const stopTimer = () => {
    if (timer === null) return;
    clearTimeout(timer);
    timer = null;
    remaining = Math.max(0, remaining - (Date.now() - started));
  };
  const kill = () => {
    if (dead) return;
    dead = true;
    paused = false;
    stopTimer();
    t.remove();
  };
  const startTimer = () => {
    if (dead || timer !== null) return;
    started = Date.now();
    timer = setTimeout(kill, remaining);
  };
  const syncPause = () => {
    if (dead) return;
    const want = hoverPaused || focusPaused;
    if (want === paused) return;
    paused = want;
    if (paused) {
      stopTimer();
      if (opts.onPause) opts.onPause();
    } else {
      if (opts.onResume) opts.onResume();
      startTimer();
    }
  };
  if (opts.action) {
    const b = el('button', 'toast__action', opts.action.label);
    b.onclick = (e) => { e.stopPropagation(); opts.action.fn(); kill(); };
    t.appendChild(b);
  } else {
    t.onclick = kill;
  }
  if (opts.pauseOnHover || opts.action) {
    t.addEventListener('mouseenter', () => { hoverPaused = true; syncPause(); });
    t.addEventListener('mouseleave', () => { hoverPaused = false; syncPause(); });
    t.addEventListener('focusin', () => { focusPaused = true; syncPause(); });
    t.addEventListener('focusout', (e) => {
      if (!t.contains(e.relatedTarget)) { focusPaused = false; syncPause(); }
    });
  }
  /* gh #657: a toast pushed out of the stack gets no mouseleave or
     focusout, so if it was paused its caller's own timer (the chat
     delete) would never restart. Evicting ends the toast like its
     timeout does, and hands a paused caller back its countdown once. */
  t._evict = () => {
    const wasPaused = paused;
    const hadFocus = t.contains(document.activeElement);
    kill();
    if (wasPaused && opts.onResume) opts.onResume();
    /* gh #278: removing the focused toast would drop keyboard focus to
       <body> (WCAG 2.4.3). Hand it to the caller's targets (opts.focusAfter),
       else the composer, else the menu button. */
    if (hadFocus) focusFirstVisible(...(opts.focusAfter || []), '.composer__ta', '.hamburger');
  };
  box.appendChild(t);
  while (box.children.length > 3) {
    const old = box.firstChild;
    if (old._evict) old._evict(); else old.remove();
  }
  startTimer();
}

/* Focus the first visible target: a function returning an element, or a
   selector. Used when the focused element is about to vanish. */
function focusFirstVisible(...targets) {
  for (const t of targets) {
    const n = typeof t === 'function' ? t() : (t ? $(t) : null);
    if (n && n.isConnected && n.getClientRects().length) {
      n.focus({ preventScroll: true });
      if (document.activeElement === n) return true;
    }
  }
  return false;
}
