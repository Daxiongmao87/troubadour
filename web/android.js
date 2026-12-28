/* The phone side of the web UI: the offline layer's switches, deep links,
   and the Android app, offered.

   One UI, several shells: the Android app is this same web/ bundled into an
   APK (android/README.md), so features never live here or in the shell --
   only what differs by where the UI runs. Who this is for, and every path,
   are written down first: docs/personas.md ("The Android app") and
   docs/journeys/J13-android-app.json.

   - registerOffline(): the service worker (sw.js) that keeps the UI and the
     last data seen usable on a bad connection, in browsers on https. (The app
     keeps its own copy, on http too: android/.../ApiCache.java.)
   - forgetLocal(): sign-out leaves none of the account's data on the device.
   - #feed, #chat, ... open that tab (the app's notifications use it).
   - offerApp(): on an Android phone in the browser, offer this server's APK
     once it has built one; inside the app, offer a newer build only when it
     can install (same signing key).
   - In the app: "Change server" (troubadour://setup). In the browser: "Open
     in the app" (troubadour://connect?server=...), which hands this address
     to the app so nobody has to type it.

   The app names itself in its user agent: "TroubadourAndroid/<web build>
   TroubadourSigner/<key id>". */
const APP_UA = /TroubadourAndroid\/([0-9a-f]+)/;
const SIGNER_UA = /TroubadourSigner\/([0-9a-z]+)/;
const OFFER_DISMISSED = 'tb-app-offer-dismissed';
const OUTBOX_KEY = 'tb-outbox';
const DATA_CACHE = 'tb-data-v1';

function inAndroidApp() {
  const m = navigator.userAgent.match(APP_UA);
  return m ? m[1] : null;
}

function appSigner() {
  const m = navigator.userAgent.match(SIGNER_UA);
  return m ? m[1] : null;
}

/* The link that opens the app with this server's address filled in. */
function connectLink() {
  return `troubadour://connect?server=${encodeURIComponent(location.origin)}`;
}

function registerOffline() {
  if (!('serviceWorker' in navigator) || !window.isSecureContext) return;
  navigator.serviceWorker.register('/sw.js').catch(() => {
    /* no service worker: the UI still works, online only */
  });
}

/* A newer server UI can replace the bundled page while someone is typing.
   Carry only unsent text, in this origin and WebView, for one reload. */
const RELOAD_DRAFT = 'tb-reload-draft';
if (inAndroidApp()) window.addEventListener('pagehide', () => {
  const text = document.querySelector('.composer__ta')?.value;
  try {
    sessionStorage.removeItem(RELOAD_DRAFT);
    if (text && state.view === 'chat' && state.chatId && state.user?.email) {
      sessionStorage.setItem(RELOAD_DRAFT, JSON.stringify({
        who: state.user.email, chatId: state.chatId, text,
      }));
    }
  } catch (e) { /* storage unavailable */ }
});

function takeReloadDraft() {
  if (!inAndroidApp()) return null;
  try {
    const raw = sessionStorage.getItem(RELOAD_DRAFT);
    sessionStorage.removeItem(RELOAD_DRAFT);
    if (raw && performance.getEntriesByType('navigation')[0]?.type === 'reload') {
      const draft = JSON.parse(raw);
      if (typeof draft?.text === 'string' && Number.isSafeInteger(draft.chatId)) return draft;
    }
  } catch (e) { /* unavailable or invalid */ }
  return null;
}

async function forgetLocal() {
  if (typeof clearAllChatDrafts === 'function') clearAllChatDrafts();
  try { sessionStorage.removeItem(RELOAD_DRAFT); } catch (e) { /* private mode */ }
  try { localStorage.removeItem(OUTBOX_KEY); } catch (e) { /* private mode */ }
  try {
    const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (sw) sw.postMessage('tb-forget');
    if (window.caches) await caches.delete(DATA_CACHE);
  } catch (e) { /* nothing cached */ }
}

function parseDeepLink(raw) {
  const cleaned = decodeURIComponent(String(raw || '').replace(/^#/, '')).trim();
  if (!cleaned) return null;
  if (cleaned.startsWith('enroll=')) {
    const code = cleaned.slice(7).trim();
    if (code) return { view: 'settings', enrollCode: code };
  }
  const parts = cleaned.split('/').filter(Boolean);
  const head = parts[0];
  if (!head || (!TABS.includes(head) && head !== 'settings')) return null;
  const out = { view: head };
  const id = parts[1] ? Number(parts[1]) : NaN;
  if (head === 'chat' && Number.isSafeInteger(id) && id > 0) out.chatId = id;
  const eventId = Number(parts[2]);
  if (out.chatId && parts.length === 3 && Number.isSafeInteger(eventId) && eventId > 0) {
    out.eventId = eventId;
  }
  if (head === 'projects' && Number.isSafeInteger(id) && id > 0) out.projectId = id;
  if (head === 'settings' && parts[1]) out.section = parts[1].toLowerCase().replace(/[^a-z0-9-]+/g, '');
  return out;
}

function viewFromHash() {
  const link = parseDeepLink(location.hash);
  return link ? link.view : null;
}

function clearHash() {
  if (location.hash) history.replaceState(null, '', location.pathname);
}

async function applyDeepLink(raw) {
  const link = parseDeepLink(raw);
  if (!link) return false;
  clearHash();
  if (!state.user) {
    state.pendingLink = link;
    return true;
  }
  if (link.view === 'chat' && link.chatId) {
    if (!state.chats.some((c) => c.id === link.chatId)) {
      try { await loadChats(); } catch (e) { /* keep existing list */ }
    }
    const target = state.chats.find((c) => c.id === link.chatId);
    if (target) {
      if (target.kind === 'agent') state.agentOpen = true;
      state.chatId = target.id;
      state.replyTarget = link.eventId ? link : null;
      state.view = 'chat';
      if (typeof markChatRead === 'function') markChatRead(target.id);
      await loadChats();
      connectWs();
      draw();
      return true;
    }
  }
  if (link.view === 'projects' && link.projectId) {
    state.focusProjectId = link.projectId;
  }
  if (link.enrollCode) {
    state.pendingEnrollCode = link.enrollCode;
  }
  if (link.section) {
    state.pendingSettingsSection = link.section;
  }
  nav(link.view);
  if (link.enrollCode) {
    setTimeout(() => {
      const elNode = document.getElementById('settings-nodes');
      if (elNode) elNode.scrollIntoView({ block: 'start' });
    }, 80);
  } else if (link.section) {
    setTimeout(() => {
      const target = document.getElementById(`settings-${link.section}`);
      if (target) target.scrollIntoView({ block: 'start' });
    }, 80);
  }
  return true;
}

window.addEventListener('hashchange', () => {
  if (location.hash) applyDeepLink(location.hash);
});

async function appInfo() {
  try { return await apkOffer(); } catch (e) { return null; }
}

/* Inside the app: can the server's APK install over this one? Compares actual
   APK version/build metadata and signing key compatibility (#43, J13 V13/V14). */
function updateState(info) {
  if (typeof compareApkUpdate === 'function') return compareApkUpdate(info);
  const inApp = inAndroidApp();
  if (!inApp || !info || !info.available) return 'none';
  if (info.app_build === inApp) return 'current';
  if (info.signer && appSigner() && info.signer !== appSigner()) return 'foreign';
  return 'newer';
}

/* Conditional top-navbar update indicators replace floating update toasts/banners (#43). */
async function offerApp() {
  if (typeof refreshUpdateIndicators === 'function') {
    await refreshUpdateIndicators();
  }
}

/* Inside the app, the sign-in card also offers to change server: an address
   that was right last week may not be the one in use now (J13 E14). */
function appAuthExtras(card) {
  if (!inAndroidApp() || !card) return;
  const a = el('a', 'auth__alt', `Connected to ${location.host} · Change server`);
  a.href = 'troubadour://setup';
  card.appendChild(a);
}

/* The bundle loaded but /api/me has no saved answer (J13-E13). */
function showUnreachableServer() {
  const wrap = el('div', 'auth');
  const card = el('div', 'auth__card');
  const head = el('div', 'auth__head');
  head.appendChild(el('h1', null, 'Offline'));
  const message = el('div', 'auth__error');
  message.setAttribute('role', 'alert');
  message.appendChild(el('span', null, `Can’t reach your Troubadour server at ${location.origin}.`));
  const retry = el('button', 'btn btn--primary', 'Retry');
  retry.onclick = () => location.reload();
  const change = el('a', 'auth__toggle linkbtn', 'Change server');
  change.href = 'troubadour://setup';
  const actions = el('div', 'auth__group');
  actions.append(retry, change);
  card.append(head, message, actions);
  wrap.appendChild(card);
  $('#app').replaceChildren(wrap);
  retry.focus();
}

/* Settings -> Android app. */
function androidSettingsGroup() {
  const g = el('div', 'settings-group settings-android');
  g.appendChild(el('h2', null, 'Android app'));
  g.appendChild(groupLede('An Android app for this server: the same interface, '
    + 'opening at once even offline, with notifications from your Feed. It is '
    + 'downloaded from here, not from a store, and works with any address you '
    + 'reach this server at.'));
  const body = el('div', 'android-app');
  body.appendChild(el('p', 'field__hint', 'Checking…'));
  g.appendChild(body);
  appInfo().then((info) => {
    body.textContent = '';
    const inApp = inAndroidApp();
    if (inApp) {
      body.appendChild(el('p', null, `This app is connected to ${location.host}.`));
      const change = el('a', 'btn btn--sm', 'Change server');
      change.href = 'troubadour://setup';
      body.appendChild(change);
    }
    if (info && info.available) {
      const when = info.built_at
        ? new Date(info.built_at * 1000).toLocaleDateString() : '';
      const mb = !info.size ? '' : info.size < 1048576
        ? `${Math.max(1, Math.round(info.size / 1024))} KB`
        : `${(info.size / 1048576).toFixed(1)} MB`;
      body.appendChild(el('p', null,
        `This server offers version ${info.version}`
        + `${when ? `, built ${when}` : ''}${mb ? `, ${mb}` : ''}.`));
      const fit = apkFit(info);
      if (fit.note) body.appendChild(el('p', 'field__hint', fit.note));
      if (fit.blocked) return;
      const up = updateState(info);
      if (inApp) {
        body.appendChild(el('p', 'field__hint', {
          current: 'Your app is up to date.',
          newer: 'A newer build is ready.',
          foreign: 'Your app was installed from a different server, so this '
            + 'server’s build cannot install over it. To use this server’s '
            + 'build, uninstall the app and install it from here.',
        }[up] || ''));
      }
      if (!inApp || up === 'newer') {
        const hasNativeBridge = !!(window.TroubadourApp
          && typeof window.TroubadourApp.installUpdate === 'function');
        if (inApp && hasNativeBridge && typeof openNativeUpdateModal === 'function') {
          const btn = el('button', 'btn btn--primary btn--sm', 'Update the app');
          btn.type = 'button';
          btn.onclick = () => openNativeUpdateModal(info);
          body.appendChild(btn);
        } else {
          const a = el('a', 'btn btn--primary btn--sm',
            inApp ? 'Update the app' : 'Download the app');
          a.href = info.url;
          body.appendChild(a);
        }
      }
      if (!inApp) {
        const open = el('a', 'btn btn--sm', 'Open the app');
        open.href = connectLink();
        body.append(' ', open);
        if (typeof hasBrowserPromoNever === 'function' && hasBrowserPromoNever()) {
          const resetBtn = el('button', 'btn btn--sm btn--ghost android-promo-reset',
            'Show mobile app prompt again');
          resetBtn.type = 'button';
          resetBtn.onclick = () => {
            resetBrowserPromoDismissal();
            resetBtn.remove();
            toast('Mobile app prompt restored');
          };
          body.append(' ', resetBtn);
        }
        body.appendChild(el('p', 'field__hint', 'Already installed? Open the '
          + 'app from here and it connects to this server for you. Android asks '
          + 'once to allow installs from your browser. Notifications arrive within '
          + 'about 15 minutes: the app asks this server, so no push service is '
          + 'involved.'));
      }
    } else {
      body.appendChild(el('p', null, 'This server has not built its app yet.'));
    }
    const how = el('p', 'field__hint', 'To build or refresh it, run this on '
      + 'the server (Docker required; rerun after updating Troubadour):');
    body.append(how, el('code', 'android-app__cmd', 'scripts/build_android.sh'));
  });
  return g;
}
