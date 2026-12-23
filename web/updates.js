/* Troubadour SPA - Conditional navbar update indicators, Android update/promo
   modals, and owner-only Settings -> System server update flow (#43).
   One classic script in index.html's shared global scope; zero innerHTML. */
'use strict';

const APP_CODE_UA = /TroubadourAppCode\/(\d+)/;
const APP_VER_UA = /TroubadourAppVersion\/([^\s+]+)/;
const PROMO_SESSION_KEY = 'tb-android-promo-session';
const PROMO_NEVER_KEY = 'tb-android-promo-never';

const _updState = {
  serverBtn: null,
  appBtn: null,
  wrap: null,
  serverInfo: null,
  androidInfo: null,
  pollTimer: null,
  nativeModalSync: null,
  nativeModalDismissed: false,
  nativeJob: null,
};

window.__troubadourAppUpdateState = function __troubadourAppUpdateState(st) {
  if (!st || typeof st !== 'object') return;
  _updState.nativeJob = st;
  if (st.status === 'idle' || st.status === 'succeeded') {
    _updState.nativeModalDismissed = false;
  }
  if (typeof _updState.nativeModalSync !== 'function'
      && !_updState.nativeModalDismissed
      && st.status && st.status !== 'idle') {
    openNativeUpdateModal(_updState.androidInfo || { url: '/android/troubadour.apk' });
  }
  if (typeof _updState.nativeModalSync === 'function') {
    _updState.nativeModalSync(st);
  }
  if (st.status === 'succeeded') {
    refreshUpdateIndicators();
  }
};

function nativeAppMeta() {
  const bridge = window.TroubadourApp;
  const ua = navigator.userAgent || '';
  const uaBuild = (ua.match(/TroubadourAndroid\/([0-9a-f]+)/) || [])[1] || '';
  const uaSigner = (ua.match(/TroubadourSigner\/([0-9a-z]+)/) || [])[1] || '';
  const uaCode = Number((ua.match(APP_CODE_UA) || [])[1] || 0);
  const uaVer = (ua.match(APP_VER_UA) || [])[1] || '';
  const isNative = !!(bridge || uaBuild);
  if (!isNative) return null;
  let code = uaCode;
  let version = uaVer;
  let webBuild = uaBuild;
  let signer = uaSigner;
  try {
    if (bridge && typeof bridge.installedVersionCode === 'function') {
      const bc = Number(bridge.installedVersionCode() || 0);
      if (bc > 0) code = bc;
    }
    if (bridge && typeof bridge.installedVersionName === 'function') {
      const bv = String(bridge.installedVersionName() || '').split('+')[0].trim();
      if (bv) version = bv;
    }
    if (bridge && typeof bridge.installedWebBuild === 'function') {
      const bb = String(bridge.installedWebBuild() || '').trim();
      if (bb) webBuild = bb;
    }
    if (bridge && typeof bridge.installedSigner === 'function') {
      const bs = String(bridge.installedSigner() || '').trim();
      if (bs) signer = bs;
    }
  } catch (e) { /* ignore bridge read errors, fall back to UA */ }
  return { versionCode: code, version, webBuild, signer };
}

function _parseSemver(raw) {
  const m = String(raw || '').trim().match(/^v?(\d+)\.(\d+)\.(\d+)$/);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

function _semverGt(a, b) {
  const pa = _parseSemver(a);
  const pb = _parseSemver(b);
  if (!pa || !pb) return false;
  for (let i = 0; i < 3; i += 1) {
    if (pa[i] !== pb[i]) return pa[i] > pb[i];
  }
  return false;
}

/* Compare actual APK version/build metadata (never merely an unrelated live
   web UI edit on info.web_build) and verify signing-key compatibility (#43). */
function compareApkUpdate(info) {
  const meta = nativeAppMeta();
  if (!meta || !info || !info.available) return 'none';
  if (info.signer && meta.signer && info.signer !== meta.signer) return 'foreign';
  const srvCode = Number(info.version_code || 0);
  if (meta.versionCode > 0 && srvCode > 0) {
    return srvCode > meta.versionCode ? 'newer' : 'current';
  }
  if (meta.version && info.version && _parseSemver(meta.version) && _parseSemver(info.version)) {
    return _semverGt(info.version, meta.version) ? 'newer' : 'current';
  }
  /* Legacy build comparison (#52 review). An APK built before this change
     exposes only the web-build and signer UA tokens - no version code and no
     version name - so both comparisons above are skipped. Falling through to
     'current' there hid the indicator AND removed the Settings download
     action while telling the user their app was up to date, which is how a
     user on a legacy APK got stranded. The web build the installed APK
     carries is the pre-#43 signal, so use it.
     Known consequence, stated rather than hidden: a differing build can also
     mean the INSTALLED app is newer than what this server publishes, and this
     then offers an update that cannot install. The native path refuses it with
     version_mismatch rather than downgrading, so the failure direction is a
     declined install, not a corrupted app. */
  if (meta.webBuild && info.app_build) {
    return meta.webBuild === info.app_build ? 'current' : 'newer';
  }
  return 'current';
}

/* Compatibility is a local display hint. Never send the device profile to
   the server or use it to replace the installer's verification. */
let _apkDevice = null;
if (typeof window.TroubadourApp?.requestDeviceProfile === 'function') {
  window.__troubadourDeviceProfile = (profile) => {
    if (!Number.isSafeInteger(profile?.sdk) || profile.sdk <= 0
        || !Array.isArray(profile.abis) || !profile.abis.length
        || !Array.from(profile.abis).every(abi => typeof abi === 'string'
          && /^(?:armeabi(?:-v7a)?|arm64-v8a|x86(?:_64)?|mips(?:64)?|riscv64)$/.test(abi))) return;
    _apkDevice = { sdk: profile.sdk, abis: [...profile.abis] };
    delete window.__troubadourDeviceProfile;
    if (_updState.androidInfo) _applyIndicatorDom();
    const settings = document.querySelector('.settings-android');
    if (settings) settings.replaceWith(androidSettingsGroup());
  };
  try { window.TroubadourApp.requestDeviceProfile(); } catch (e) {
    delete window.__troubadourDeviceProfile;
  }
}

async function apkOffer() {
  const info = await api('/api/android');
  if (!info?.available || !isSupportedAndroidBrowser()) return info;
  const hints = navigator.userAgentData;
  const offer = { ...info, platformVersion: null };
  if (hints?.platform && hints.platform !== 'Android') return { ...offer, conflict: true };
  try {
    if (hints?.platform === 'Android' && hints.getHighEntropyValues) {
      const data = await hints.getHighEntropyValues(['platformVersion']);
      if (data.platform && data.platform !== 'Android') return { ...offer, conflict: true };
      if (data.platformVersion) {
        if (typeof data.platformVersion !== 'string' || !androidApiLevel(data.platformVersion)) {
          return { ...offer, conflict: true };
        }
        offer.platformVersion = data.platformVersion;
      }
    }
  } catch (e) { /* declined hints: use only an unreduced Android version */ }
  return offer;
}

function androidApiLevel(version) {
  const match = /^(\d+)(?:\.(\d+))?(?:\.\d+)?$/.exec(version || '');
  if (!match) return null;
  const major = Number(match[1]);
  const minor = Number(match[2] || 0);
  // Android releases with multiple API levels per major need their minor.
  if (major === 5 || major === 7 || major === 8 || major === 12) {
    if (minor > 1) return null;
    return ({ 5: 21, 7: 24, 8: 26, 12: 31 })[major] + minor;
  }
  if (minor !== 0) return null;
  return ({ 6: 23, 9: 28, 10: 29, 11: 30,
    13: 33, 14: 34, 15: 35, 16: 36 })[major] || null;
}

function apkFit(info) {
  const uncertain = { blocked: false,
    note: 'Compatibility is unknown. You can keep using Troubadour in your browser.' };
  if (!Number.isInteger(info?.min_sdk) || info.min_sdk <= 0) return uncertain;
  const ua = navigator.userAgent || '';
  const version = ua.match(/\bAndroid (\d+(?:\.\d+){0,2})(?=[; )]|$)/i)?.[1];
  // Reduced Android user agents report 10 even on newer phones.
  const fallback = /^10(?:\.|$)/.test(version || '') ? null : version;
  if (!_apkDevice && (info.conflict || (info.platformVersion && fallback
      && androidApiLevel(info.platformVersion) !== androidApiLevel(fallback)))) return uncertain;
  const reported = info.platformVersion || fallback;
  // Never use a browser estimate while waiting for the native bridge.
  // Legacy installations can still download with an explicit unknown label.
  if (!_apkDevice && nativeAppMeta()) return uncertain;
  const sdk = _apkDevice ? _apkDevice.sdk : androidApiLevel(reported);
  if (sdk && sdk < info.min_sdk && !(sdk === 31 && !_apkDevice && info.min_sdk === 32)) {
    return { blocked: true, note: `This APK requires Android API ${info.min_sdk} or later. `
      + 'Keep using Troubadour in your browser.' };
  }
  if (Array.isArray(info.abis) && info.abis.length && _apkDevice?.abis.length
      && !info.abis.some(abi => _apkDevice.abis.includes(abi))) {
    return { blocked: true, note: 'This APK does not support your processor. Use Troubadour in your browser.' };
  }
  if (!sdk || sdk < info.min_sdk || !Array.isArray(info.abis)
      || (info.abis.length && !_apkDevice?.abis.length)) return uncertain;
  return { blocked: false, note: '' };
}

function isSupportedAndroidBrowser() {
  if (nativeAppMeta()) return false;
  const ua = navigator.userAgent || '';
  if (/iPhone|iPad|iPod/i.test(ua)) return false;
  return /Android/i.test(ua);
}

function isBrowserPromoDismissed() {
  try {
    if (localStorage.getItem(PROMO_NEVER_KEY) === '1') return true;
    if (sessionStorage.getItem(PROMO_SESSION_KEY) === '1') return true;
  } catch (e) { /* private storage */ }
  return false;
}

function hasBrowserPromoNever() {
  try { return localStorage.getItem(PROMO_NEVER_KEY) === '1'; } catch (e) { return false; }
}

function resetBrowserPromoDismissal() {
  try {
    localStorage.removeItem(PROMO_NEVER_KEY);
    sessionStorage.removeItem(PROMO_SESSION_KEY);
  } catch (e) { /* ignore */ }
  refreshUpdateIndicators();
}

function createNavbarUpdateIndicators() {
  bindUpdateIndicatorRefresh();
  const wrap = el('div', 'header__updates');
  wrap.hidden = true;

  const srvBtn = el('button', 'header__update-btn');
  srvBtn.type = 'button';
  srvBtn.dataset.updateKind = 'server';
  srvBtn.hidden = true;
  srvBtn.setAttribute('aria-label', 'Server update available');
  srvBtn.title = 'Server update available — open System settings';
  srvBtn.append(icon('serverStack', { size: 18 }), el('span', 'header__update-dot'));
  srvBtn.onclick = () => {
    state.pendingSettingsSection = 'system';
    if (typeof applyDeepLink === 'function') applyDeepLink('#settings/system');
    else nav('settings');
  };

  const appBtn = el('button', 'header__update-btn');
  appBtn.type = 'button';
  appBtn.dataset.updateKind = 'app';
  appBtn.hidden = true;
  appBtn.setAttribute('aria-label', 'App update available');
  appBtn.title = 'App update available';
  appBtn.append(icon('phoneDownload', { size: 18 }), el('span', 'header__update-dot'));
  appBtn.onclick = () => {
    const info = _updState.androidInfo;
    if (!info || !info.available || apkFit(info).blocked) return;
    if (nativeAppMeta()) openNativeUpdateModal(info);
    else openBrowserAppModal(info);
  };

  wrap.append(srvBtn, appBtn);
  _updState.wrap = wrap;
  _updState.serverBtn = srvBtn;
  _updState.appBtn = appBtn;
  return wrap;
}

function _syncUpdateWrapVisibility() {
  if (!_updState.wrap) return;
  const anyVisible = (!_updState.serverBtn?.hidden) || (!_updState.appBtn?.hidden);
  _updState.wrap.hidden = !anyVisible;
}

function _applyIndicatorDom() {
  const srvBtn = _updState.serverBtn;
  const appBtn = _updState.appBtn;
  if (!srvBtn || !appBtn) return;

  const isOwner = state.user?.role === 'owner';
  const srv = _updState.serverInfo;
  const showServer = !!(isOwner && srv && srv.server_update_available);
  srvBtn.hidden = !showServer;
  if (showServer) {
    const ver = srv.available_version ? ` (v${srv.available_version})` : '';
    /* An installation that cannot self-update must not look like a one-click
       offer: label the indicator as a manual update and let it open the
       Settings -> System manual guidance (owner report on message #11). */
    if (srv.server_update_supported === false) {
      srvBtn.title = `Manual server update required${ver} — open System settings for steps`;
      srvBtn.setAttribute('aria-label', `Manual server update required${ver}`);
    } else {
      srvBtn.title = `Server update available${ver} — open System settings`;
      srvBtn.setAttribute('aria-label', `Server update available${ver}`);
    }
  }

  const aInfo = _updState.androidInfo;
  const native = !!nativeAppMeta();
  let showApp = false;
  if (aInfo && aInfo.available && !apkFit(aInfo).blocked) {
    if (native) {
      showApp = compareApkUpdate(aInfo) === 'newer';
      appBtn.title = 'App update available';
      appBtn.setAttribute('aria-label', 'App update available');
    } else if (isSupportedAndroidBrowser() && !isBrowserPromoDismissed()) {
      showApp = true;
      appBtn.title = 'Get the Android app';
      appBtn.setAttribute('aria-label', 'Get the Android app');
    }
  }
  appBtn.hidden = !showApp;
  _syncUpdateWrapVisibility();
  _announceIndicators(showServer && srvBtn.getAttribute('aria-label'),
    showApp && appBtn.getAttribute('aria-label'));
}

/* The amber dot is visual only and the buttons' names exist only while they
   are shown, so a screen-reader user would learn of an update only by
   happening onto the button (#52 review). Announce each indicator once, when
   it appears - not on every refresh while it stays, which would be the
   background noise #43 rules out. The region sits on <body> because the
   header wrapper is hidden whenever neither indicator applies. */
function _announceIndicators(serverLabel, appLabel) {
  const said = _updState.announced || (_updState.announced = { server: '', app: '' });
  const fresh = [];
  if (serverLabel && serverLabel !== said.server) fresh.push(serverLabel);
  if (appLabel && appLabel !== said.app) fresh.push(appLabel);
  said.server = serverLabel || '';
  said.app = appLabel || '';
  if (!fresh.length) return;
  let region = document.getElementById('update-announcer');
  if (!region) {
    region = el('div', 'sr-only');
    region.id = 'update-announcer';
    region.setAttribute('role', 'status');
    region.setAttribute('aria-live', 'polite');
    region.setAttribute('aria-atomic', 'true');
    document.body.appendChild(region);
  }
  region.textContent = fresh.join('. ');
}

/* gh #43 review: indicators used to be computed once, at boot, so a release
   published after load was invisible until a reload, and a check that failed
   at boot was never retried. Refreshing on the lifecycle events that actually
   mark a session resuming (tab shown again, connection back) bounds the
   staleness at no polling cost; both endpoints are owner-scoped and the server
   caches release checks for TROUBADOUR_UPDATE_CHECK_TTL_S, so there is nothing
   to gain from a timer and a timer would only add requests that return cached
   data. */
let _updLifecycleBound = false;
function bindUpdateIndicatorRefresh() {
  if (_updLifecycleBound) return;
  _updLifecycleBound = true;
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refreshUpdateIndicators();
  });
  window.addEventListener('online', () => refreshUpdateIndicators());
}

async function refreshUpdateIndicators() {
  if (!state.user) return;
  const [srvRes, appRes] = await Promise.allSettled([
    api('/api/updates/indicators'),
    apkOffer(),
  ]);
  if (srvRes.status === 'fulfilled') _updState.serverInfo = srvRes.value;
  if (appRes.status === 'fulfilled') _updState.androidInfo = appRes.value;
  _applyIndicatorDom();
}

function _openUpdateModal(titleText, bodyNodes, actions, onClose) {
  const closeExisting = document.querySelector('.modal.update-modal-overlay');
  if (closeExisting) closeExisting.remove();
  const prevFocus = document.activeElement;
  const overlay = el('div', 'overlay modal update-modal-overlay');
  const card = el('div', 'modal__card update-modal');
  card.setAttribute('role', 'dialog');
  card.setAttribute('aria-modal', 'true');
  const heading = el('h3', 'update-modal__title', titleText);
  heading.id = 'update-modal-title';
  card.setAttribute('aria-labelledby', heading.id);
  card.appendChild(heading);
  (bodyNodes || []).forEach((n) => card.appendChild(n));
  /* The dialog's description is its copy, so a screen reader announces what
     the dialog is about with its title, not just the title (#52 review). */
  const copyNodes = card.querySelectorAll('.update-modal__copy');
  const descIds = [];
  copyNodes.forEach((n, i) => {
    if (!n.id) n.id = `update-modal-copy-${i}`;
    descIds.push(n.id);
  });
  if (descIds.length) card.setAttribute('aria-describedby', descIds.join(' '));
  const actWrap = el('div', 'update-modal__actions');
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    document.removeEventListener('keydown', onKey);
    overlay.remove();
    syncModalInert();
    if (typeof onClose === 'function') onClose();
    if (prevFocus && typeof prevFocus.focus === 'function') prevFocus.focus();
  };
  /* aria-modal alone does not stop Tab from walking into the page behind the
     overlay, so keep keyboard focus inside the dialog (#52 review, WCAG
     2.4.3): Tab past the last control returns to the first, and Shift+Tab
     before the first goes to the last. */
  const focusables = () => Array.from(card.querySelectorAll(
    'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'))
    .filter((n) => !n.disabled && !n.closest('[hidden]'));
  const onKey = (ev) => {
    /* Another view can sweep every .overlay off the page (chat-rows.js), so
       drop this listener rather than run close() for a dialog already gone. */
    if (!overlay.isConnected) { document.removeEventListener('keydown', onKey); return; }
    if (ev.key === 'Escape') { close(); return; }
    if (ev.key !== 'Tab') return;
    const items = focusables();
    if (!items.length) { ev.preventDefault(); return; }
    const first = items[0];
    const last = items[items.length - 1];
    const inside = card.contains(document.activeElement);
    if (ev.shiftKey && (document.activeElement === first || !inside)) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && (document.activeElement === last || !inside)) {
      ev.preventDefault();
      first.focus();
    }
  };
  document.addEventListener('keydown', onKey);
  overlay.addEventListener('click', (ev) => { if (ev.target === overlay) close(); });
  actions.forEach((a) => {
    const btn = el('button', a.cls, a.label);
    btn.type = 'button';
    btn.onclick = () => a.onClick(close);
    actWrap.appendChild(btn);
  });
  card.appendChild(actWrap);
  overlay.appendChild(card);
  document.body.appendChild(overlay);
  syncModalInert();
  const firstBtn = actWrap.querySelector('button');
  if (firstBtn) firstBtn.focus();
  return close;
}

function _triggerApkDownload(url) {
  const a = document.createElement('a');
  a.href = url;
  a.download = 'troubadour.apk';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function openNativeUpdateModal(info) {
  const fit = apkFit(info);
  if (fit.blocked) {
    toast(fit.note, { error: true });
    return;
  }
  _updState.nativeModalDismissed = false;
  const copy = el('p', 'update-modal__copy',
    'A newer version is available from your server.');
  if (fit.note) copy.append(' ' + fit.note);

  const statusWrap = el('div', 'update-modal__status');
  statusWrap.hidden = true;
  /* A live region that starts hidden and is unhidden at the same moment its
     text changes is announced unreliably, and download progress repaints
     every ~150 ms. So the announcement lives in its own always-present,
     visually hidden region that changes once per phase (#52 review). */
  const announce = el('p', 'sr-only');
  announce.setAttribute('role', 'status');
  announce.setAttribute('aria-live', 'polite');
  announce.setAttribute('aria-atomic', 'true');
  let announcedPhase = '';

  const statusText = el('p', 'update-modal__status-text', '');
  const barTrack = el('div', 'sys-update__bar update-modal__bar');
  barTrack.setAttribute('role', 'progressbar');
  barTrack.setAttribute('aria-valuemin', '0');
  barTrack.setAttribute('aria-valuemax', '100');
  const barFill = el('div', 'sys-update__bar-fill');
  barTrack.appendChild(barFill);
  statusWrap.append(statusText, barTrack);

  let installBtn = null;
  let closeBtn = null;

  const hasInstaller = () => typeof window.TroubadourApp?.installUpdate === 'function';
  const showManual = () => {
    installBtn.disabled = false;
    installBtn.textContent = 'Download APK';
    barTrack.hidden = true;
    statusWrap.hidden = false;
    statusWrap.classList.remove('is-error', 'is-warn');
    statusText.textContent = 'When the download finishes, open the APK in Downloads and confirm the update in Android. '
      + 'If nothing downloads, open this server in your browser and download the app from Settings.';
    announce.textContent = statusText.textContent;
  };

  const applyNativeState = (st) => {
    if (!hasInstaller()) return showManual();
    if (!st || !st.status || st.status === 'idle') {
      statusWrap.hidden = true;
      announcedPhase = '';
      if (installBtn) {
        installBtn.disabled = false;
        installBtn.textContent = 'Install update';
      }
      return;
    }
    statusWrap.hidden = false;
    const phase = String(st.status);
    const active = ['downloading', 'verifying', 'installing', 'confirming', 'permission_required'].includes(phase);
    const isErr = ['download_failed', 'verification_failed', 'signature_mismatch',
      'package_mismatch', 'version_mismatch', 'permission_denied', 'install_failed'].includes(phase);
    const isCancel = phase === 'cancelled';

    statusWrap.classList.toggle('is-error', isErr);
    statusWrap.classList.toggle('is-warn', isCancel || phase === 'permission_required');
    statusText.textContent = st.message || 'Preparing update…';
    if (phase !== announcedPhase) {
      announcedPhase = phase;
      announce.textContent = statusText.textContent;
    }

    const pct = Number(st.percent);
    if (active && pct >= 0) {
      barTrack.hidden = false;
      const clamped = Math.max(0, Math.min(100, pct));
      barFill.style.width = `${clamped}%`;
      barTrack.setAttribute('aria-valuenow', String(clamped));
    } else if (active) {
      barTrack.hidden = false;
      barFill.style.width = '100%';
      barTrack.removeAttribute('aria-valuenow');
    } else {
      barTrack.hidden = true;
    }

    if (installBtn) {
      const retry = (isErr || isCancel) && st.retryable === true
        && !['signature_mismatch', 'package_mismatch', 'version_mismatch'].includes(phase);
      installBtn.disabled = active || ((isErr || isCancel) && !retry) || phase === 'succeeded';
      if (phase === 'downloading') installBtn.textContent = 'Downloading…';
      else if (phase === 'verifying') installBtn.textContent = 'Verifying…';
      else if (phase === 'permission_required') installBtn.textContent = 'Waiting for permission…';
      else if (phase === 'installing' || phase === 'confirming') installBtn.textContent = 'Installing…';
      else if (retry) installBtn.textContent = 'Retry install';
      else installBtn.textContent = 'Install update';
    }
  };

  const close = _openUpdateModal('App update available', [copy, statusWrap, announce], [
    {
      label: hasInstaller() ? 'Install update' : 'Download APK',
      cls: 'btn btn--primary update-modal__btn',
      onClick: () => {
        const latest = apkFit(info);
        if (latest.blocked) {
          close();
          toast(latest.note, { error: true });
          return;
        }
        _updState.nativeModalDismissed = false;
        const bridge = window.TroubadourApp;
        if (bridge && typeof bridge.installUpdate === 'function') {
          try {
            applyNativeState({ status: 'downloading', message: 'Downloading update…', percent: 0 });
            let started = true;
            if (bridge.installUpdate.length >= 4 || typeof bridge.canInstallUpdates === 'function') {
              started = bridge.installUpdate(
                info.url,
                String(info.sha256 || ''),
                String(info.signer || ''),
                Number(info.version_code || 0),
              );
            } else {
              started = bridge.installUpdate(info.url);
            }
            if (started === false) {
              applyNativeState({
                status: 'install_failed',
                message: 'Could not start update installer. Tap Retry install to try again.',
                percent: -1,
                retryable: true,
              });
            }
          } catch (e) {
            applyNativeState({
              status: 'install_failed',
              message: 'Could not start update installer. Tap Retry install to try again.',
              percent: -1,
              retryable: true,
            });
          }
          return;
        }
        /* Fallback for previously installed pre-#43 APKs that do not yet expose
           TroubadourApp.installUpdate: trigger the existing APK download URL so
           users can upgrade to the new APK carrying the native PackageInstaller. */
        _triggerApkDownload(info.url);
        showManual();
      },
    },
    {
      label: 'Close',
      cls: 'btn btn--ghost update-modal__btn',
      onClick: (closeFn) => {
        /* Close NEVER dismisses the native update badge (#43). */
        closeFn();
      },
    },
  ], () => {
    _updState.nativeModalSync = null;
    _updState.nativeModalDismissed = true;
  });

  const card = document.querySelector('.modal.update-modal-overlay .update-modal');
  if (card) {
    const btns = card.querySelectorAll('.update-modal__actions button');
    installBtn = btns[0] || null;
    closeBtn = btns[1] || null;
  }
  _updState.nativeModalSync = (st) => {
    if (!statusWrap.isConnected) {
      _updState.nativeModalSync = null;
      return;
    }
    applyNativeState(st);
  };

  /* Rehydrate in-progress or previous retryable state from native bridge. */
  try {
    const bridge = window.TroubadourApp;
    if (bridge && typeof bridge.updateState === 'function') {
      const raw = bridge.updateState();
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.status && parsed.status !== 'idle') {
          applyNativeState(parsed);
        }
      }
    } else if (_updState.nativeJob && _updState.nativeJob.status && _updState.nativeJob.status !== 'idle') {
      applyNativeState(_updState.nativeJob);
    }
  } catch (e) { /* ignore malformed bridge state */ }
  return close;
}

function openBrowserAppModal(info) {
  const fit = apkFit(info);
  if (fit.blocked) return;
  const notes = fit.note ? [el('p', 'update-modal__copy', fit.note)] : [];
  _openUpdateModal('Get the Android app', notes, [
    {
      label: 'Download',
      cls: 'btn btn--primary update-modal__btn',
      onClick: (close) => {
        _triggerApkDownload(info.url);
        close();
      },
    },
    {
      label: 'Dismiss',
      cls: 'btn btn--ghost update-modal__btn',
      onClick: (close) => {
        try { sessionStorage.setItem(PROMO_SESSION_KEY, '1'); } catch (e) { /* ignore */ }
        _applyIndicatorDom();
        close();
      },
    },
    {
      label: 'Never show again',
      cls: 'btn btn--link update-modal__link',
      onClick: (close) => {
        try { localStorage.setItem(PROMO_NEVER_KEY, '1'); } catch (e) { /* ignore */ }
        _applyIndicatorDom();
        close();
      },
    },
  ]);
}

function _confirmServerUpdate(rel, maxFenceMinutes, onConfirm) {
  const p1 = el('p', 'update-modal__copy',
    `Update this server to v${rel.version}? Troubadour will back up your `
    + 'database, install the verified release, run migrations, and restart '
    + 'the service.');
  const p2 = el('p', 'field__hint',
    'Expect a brief interruption while the server restarts. If health '
    + 'verification fails, the updater rolls back automatically while '
    + 'preserving your configuration, data, and Android signing keys.');
  /* #97: the write fence is an availability decision -- the owner must
     see the pause and its bound BEFORE clicking Update, not discover it
     from refused writes. The bound comes from the server, so the screen
     and the enforcer share one constant. */
  const bound = Number(maxFenceMinutes) > 0 ? Number(maxFenceMinutes) : 20;
  const p3 = el('p', 'field__hint',
    `Writes will be paused for up to ${bound} minutes while the update `
    + 'runs (from just before the database backup until the update '
    + 'finishes, whether it succeeds or rolls back). Chats and background '
    + 'work attempted during the pause are refused with a clear error and '
    + 'can be retried after -- nothing is applied and then reverted.');
  _openUpdateModal('Confirm server update', [p1, p2, p3], [
    {
      label: `Update to v${rel.version}`,
      cls: 'btn btn--primary update-modal__btn',
      onClick: (close) => { close(); onConfirm(); },
    },
    {
      label: 'Cancel',
      cls: 'btn btn--ghost update-modal__btn',
      onClick: (close) => close(),
    },
  ]);
}

/* Settings -> System (owner-only server update management, #43). */
function systemSettingsGroup() {
  if (state.user?.role !== 'owner') return null;
  const g = el('div', 'settings-group settings-system');
  g.appendChild(el('h2', null, 'System'));
  g.appendChild(groupLede('Manage Troubadour server releases, backups, and '
    + 'rollbacks. Only the instance owner can initiate updates.'));
  const body = el('div', 'sys-update');
  body.appendChild(el('p', 'field__hint', 'Checking server update status…'));
  g.appendChild(body);

  const clearPoll = () => {
    if (_updState.pollTimer) {
      clearTimeout(_updState.pollTimer);
      _updState.pollTimer = null;
    }
  };

  const renderStatus = (data) => {
    body.textContent = '';
    const rel = data.release;
    const compat = data.compatibility || {};
    const job = data.job || { status: 'idle', phase: 'idle', progress: 0 };
    const active = ['starting', 'running', 'rolling_back'].includes(job.status);

    const verRow = el('div', 'sys-update__versions');
    verRow.append(
      el('div', 'sys-update__kv', `Installed: v${data.installed_version || 'unknown'}`),
      el('div', 'sys-update__kv', rel
        ? `Latest stable: v${rel.version}`
        : 'Latest stable: unavailable'),
    );
    body.appendChild(verRow);

    if (data.check_error) {
      body.appendChild(el('p', 'field__hint', `Release check note: ${data.check_error}`));
    }

    /* An update executes the release's own code (pip install, migrations,
       build_android.sh) as the service user, so the release-tag signature is
       the only thing deciding which code runs (#52 review). When the owner has
       turned that gate off, say so where the Update button is rendered, not
       only in .env.example. `!== true` so an older server that omits the field
       does not silently read as insecure. */
    if (data.require_signed_tags === false) {
      const warn = el('div', 'sys-update__insecure');
      warn.setAttribute('role', 'alert');
      warn.append(
        el('strong', null, 'Release signature verification is OFF'),
        el('p', 'field__hint',
          'Any newer tag the configured remote serves will be installed and '
          + 'its code executed as the service user, without further '
          + 'confirmation. Only leave this off where release signing is not '
          + 'provisioned yet, and update manually otherwise.'),
      );
      body.appendChild(warn);
    }

    /* #110 review, round 5: an unreadable fence file fails closed
       (writes paused until its mtime + TTL) but the generic "paused
       since <mtime>" line would mislead -- the mtime is arbitrary and
       no job owns it. Say the file is unreadable, when the pause ends,
       and which file to remove if no update is running. The same note
       renders when no job box is showing: a corrupt fence with an idle
       job would otherwise say nothing at all. */
    const corruptFenceNote = () => {
      const until = new Date(
        (data.write_fence.fence_until || 0) * 1000).toLocaleTimeString();
      const path = data.write_fence.path || 'write-fence.json';
      return el('p', 'field__hint sys-update__err',
        'The write-fence file is unreadable, so writes are paused until '
        + until + '. If no update is running, remove ' + path
        + ' and writes will resume.');
    };
    if ((!job.status || job.status === 'idle')
        && data.write_fence && data.write_fence.corrupt) {
      body.appendChild(corruptFenceNote());
    }

    if (data.update_available && rel && rel.notes) {
      const notesWrap = el('details', 'sys-update__notes');
      notesWrap.open = true;
      notesWrap.appendChild(el('summary', null, `Release notes (v${rel.version})`));
      const pre = el('pre', 'sys-update__notes-body', rel.notes);
      notesWrap.appendChild(pre);
      body.appendChild(notesWrap);
    }

    if (job.status && job.status !== 'idle') {
      const box = el('div', `sys-update__progress sys-update__progress--${job.status}`);
      const head = el('div', 'sys-update__progress-head');
      const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
      head.append(
        el('strong', null, `Status: ${job.status.replace('_', ' ')} (${job.phase || 'working'})`),
        el('span', null, `${pct}%`),
      );
      const track = el('div', 'sys-update__bar');
      const fill = el('div', 'sys-update__bar-fill');
      fill.style.width = `${pct}%`;
      track.appendChild(fill);
      box.append(head, track);
      if (job.message) box.appendChild(el('p', 'field__hint', job.message));
      /* #97: while the fence is set, say writes are paused and since
         when; after it releases, the job state records the window and
         how many writes were refused (never applied, nothing spooled).
         #110 review, round 5: a corrupt fence gets its own line, not
         the generic "paused since <mtime>" -- the mtime is arbitrary
         and no job owns it. */
      if (data.write_fence && data.write_fence.corrupt) {
        box.appendChild(corruptFenceNote());
      } else if (data.write_fence && data.write_fence.fenced_at) {
        const since = new Date(data.write_fence.fenced_at * 1000).toLocaleTimeString();
        box.appendChild(el('p', 'field__hint',
          `Writes paused since ${since} (up to ${data.write_fence_max_minutes || 20} minutes). `
          + 'Attempts during the pause are refused with a clear error and can be retried after.'));
      } else if (job.phase === 'fence') {
        /* #110 review: the job phase says "fence" from the moment the
           updater sets it, while the live fence probe only arrives with
           the next system_status() poll -- say writes are paused now
           rather than waiting a poll interval (no "since" time yet). */
        box.appendChild(el('p', 'field__hint',
          'Writes are paused while the update runs. '
          + 'Attempts during the pause are refused with a clear error and can be retried after.'));
      } else if (job.write_fence && job.write_fence.fenced_at) {
        const mins = Math.max(1, Math.round(
          ((job.write_fence.released_at || job.write_fence.fenced_at) - job.write_fence.fenced_at) / 60));
        const refused = job.write_fence.writes_refused || 0;
        box.appendChild(el('p', 'field__hint',
          `Writes were paused for ${mins} minute${mins === 1 ? '' : 's'}; `
          + `${refused} write${refused === 1 ? '' : 's'} refused during the pause `
          + '(never applied, nothing spooled).'));
      }
      if (job.error) {
        const err = el('p', 'field__hint sys-update__err', job.error);
        box.appendChild(err);
      }
      body.appendChild(box);
    }

    const row = el('div', 'sys-update__actions');
    const chkBtn = el('button', 'btn btn--sm btn--ghost sys-update__check', 'Check for updates');
    chkBtn.type = 'button';
    chkBtn.disabled = active;
    chkBtn.onclick = async () => {
      chkBtn.disabled = true;
      try {
        const fresh = await api('/api/system/updates/check', { method: 'POST', body: {} });
        renderStatus(fresh);
        refreshUpdateIndicators();
      } catch (err) {
        toast(String(err.message || err), { error: true });
        chkBtn.disabled = false;
      }
    };
    row.appendChild(chkBtn);

    if (data.update_available && rel && compat.supported) {
      const updBtn = el('button', 'btn btn--sm btn--primary', 'Update server');
      updBtn.type = 'button';
      updBtn.disabled = active;
      updBtn.onclick = () => _confirmServerUpdate(rel, data.write_fence_max_minutes, async () => {
        updBtn.disabled = true;
        try {
          await api('/api/system/updates/apply', {
            method: 'POST',
            body: { version: rel.version },
          });
          pollOnce();
        } catch (err) {
          toast(String(err.message || err), { error: true });
          if (err.status === 400) {
            // The server may have withdrawn the offer during confirmation.
            updBtn.remove();
            refreshUpdateIndicators();
            try {
              const fresh = await api('/api/system/updates');
              if (row.isConnected && !state.savedCopy) renderStatus(fresh);
            } catch { /* Keep Check for updates available for a manual retry. */ }
          } else {
            updBtn.disabled = false;
          }
        }
      });
      row.appendChild(updBtn);
    }
    body.appendChild(row);
    // The server checked as its own user; a launcher may run the updater as
    // another, which checks again before it changes anything (#102 review).
    if (compat.supported && compat.note) body.appendChild(el('p', 'field__hint', compat.note));

    if (!compat.supported) {
      const warn = el('div', 'sys-update__manual');
      warn.appendChild(el('strong', null, 'Manual update required for this installation'));
      if (compat.reason) warn.appendChild(el('p', 'field__hint', compat.reason));
      const ol = el('ol', 'sys-update__steps');
      (compat.manual_guidance || []).forEach((s) => ol.appendChild(el('li', null, s)));
      warn.appendChild(ol);
      body.appendChild(warn);
    }

    clearPoll();
    if (active && body.isConnected) {
      _updState.pollTimer = setTimeout(pollOnce, 1500);
    }
  };

  /* Restart window is bounded work, not an unbounded wait: 15 polls at
     2s→30s backoff spans ~5 minutes, past a normal uvicorn+store restart,
     and the give-up path leaves a working manual refresh. (#52 review) */
  const POLL_RETRY_MAX = 15;

  const pollOnce = async () => {
    if (!body.isConnected) { clearPoll(); return; }
    try {
      const data = await api('/api/system/updates');
      /* sw.js and the Android shell no longer cache this endpoint, but an
         older shell still may: a saved copy is not the server answering, so
         count it as a failed poll and keep the bounded retry (#102 review). */
      if (state.savedCopy) throw new Error('offline copy');
      _updState.pollRetries = 0;
      renderStatus(data);
    } catch (err) {
      /* During restart, server may momentarily disconnect: keep polling calmly,
         but bound retries with backoff so a permanently-down server doesn't
         spin an infinite polling loop. */
      const note = body.querySelector('.sys-update__reconnect')
        || el('p', 'field__hint sys-update__reconnect',
          'Server is restarting… waiting for it to come back online.');
      if (!note.parentNode) body.appendChild(note);
      const retries = (_updState.pollRetries || 0) + 1;
      _updState.pollRetries = retries;
      clearPoll();
      if (retries <= POLL_RETRY_MAX) {
        _updState.pollTimer = setTimeout(pollOnce, Math.min(2000 * retries, 30000));
      } else {
        /* Giving up has to leave a way back: the message below tells the owner
           to click Check for updates, so that button must not still be
           disabled by the active-job rule (#52 review). */
        note.textContent = 'Server not responding; click Check for updates to retry.';
        const stuck = body.querySelector('.sys-update__check');
        if (stuck) stuck.disabled = false;
      }
    }
  };

  queueMicrotask(pollOnce);
  return g;
}
