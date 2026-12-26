package org.troubadour.app;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.NotificationManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * The whole app: one WebView showing this instance's web UI.
 *
 * Features live in web/ only; this class carries just what a browser tab
 * cannot do: serve the UI from the APK ({@link WebBundle}),
 * pick files, download, open notifications at the right tab, hand the
 * session to the background check, and notice when the server's UI has
 * moved past the bundled one.
 */
public class MainActivity extends Activity {
    /** True while the UI is on screen: the background check stays quiet. */
    static volatile boolean foreground;

    private static final int FILE_REQUEST = 1;
    private static final int NOTIFY_REQUEST = 2;
    private static final int MICROPHONE_REQUEST = 3;

    /** Writes the WebView's cookies to disk every few seconds while in front
     *  (see {@link #onResume}): a sign-in is a single-page action, so nothing
     *  else would flush it before a crash or a kill. */
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable flusher = new Runnable() {
        @Override
        public void run() {
            CookieManager.getInstance().flush();
            handler.postDelayed(this, 3000);
        }
    };

    private WebView web;
    private Instance inst;
    private AppUpdater appUpdater;
    private ValueCallback<Uri[]> fileCallback;
    private MicrophonePermission microphone;
    private String pendingView;
    /** Last page URL loaded in the WebView, readable from JavascriptInterface threads. */
    private volatile String currentPageUrl;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (Instance.server(this) == null) {
            /* first run: no server yet. Ask for one (J13 V01). */
            startActivity(new Intent(this, SetupActivity.class));
            finish();
            return;
        }
        inst = Instance.load(this);
        if (inst.webviewDebug) WebView.setWebContentsDebuggingEnabled(true);
        web = new WebView(this);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        /* The web UI reads this to know it runs in the app, its installed APK
           version/build metadata, and which key signed it -- so it offers an
           update only when a newer compatible APK is available (web/updates.js;
           #43, J13 V13, V14). */
        long appVersionCode = 0;
        String appVersionName = "";
        try {
            android.content.pm.PackageInfo pi = getPackageManager()
                    .getPackageInfo(getPackageName(), 0);
            appVersionCode = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P
                    ? pi.getLongVersionCode() : pi.versionCode;
            appVersionName = pi.versionName == null ? "" : pi.versionName;
        } catch (PackageManager.NameNotFoundException ignored) { }
        final long installedCode = appVersionCode;
        final String installedName = appVersionName;
        final String installedSigner = Signer.id(this);
        s.setUserAgentString(s.getUserAgentString()
                + " TroubadourAndroid/" + inst.webBuild
                + " TroubadourSigner/" + installedSigner
                + (installedCode > 0 ? " TroubadourAppCode/" + installedCode : "")
                + (!installedName.isEmpty() ? " TroubadourAppVersion/" + installedName : ""));
        CookieManager.getInstance().setAcceptCookie(true);

        microphone = new MicrophonePermission(
                request -> web != null && web.getUrl() != null && !isFinishing() && !isDestroyed()
                        && Instance.sameOrigin(this, Uri.parse(web.getUrl()))
                        && Instance.sameOrigin(this, request.getOrigin()),
                () -> checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                        == PackageManager.PERMISSION_GRANTED,
                () -> requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO},
                        MICROPHONE_REQUEST));
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener(this::download);
        appUpdater = new AppUpdater(this, installedCode, this::dispatchAppUpdateState);
        web.addJavascriptInterface(new NotifyBridge(), "TroubadourNotify");
        web.addJavascriptInterface(new AppUpdateBridge(installedCode, installedName, installedSigner),
                "TroubadourApp");
        Notify.ensureChannels(this);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            /* the service worker's own fetches get the same bundle */
            ServiceWorkerController.getInstance().setServiceWorkerClient(
                    new ServiceWorkerClient() {
                        @Override
                        public WebResourceResponse shouldInterceptRequest(
                                WebResourceRequest request) {
                            return WebBundle.serve(
                                    MainActivity.this, inst, request);
                        }
                    });
        }

        if (saved != null) {
            web.restoreState(saved);
            currentPageUrl = web.getUrl();
            String launchView = getIntent() == null ? null : getIntent().getStringExtra("view");
            if (launchView != null && !launchView.isEmpty()) {
                pendingView = launchView;
                navigateTo(launchView);
            }
        } else {
            String initialUrl = target(getIntent());
            currentPageUrl = initialUrl;
            web.loadUrl(initialUrl);
        }
        Notify.schedule(this);
        askNotifyPermission();
        checkServerBuild();
    }

    /** The server address, opened at the route a notification asked for. */
    private String target(Intent intent) {
        String view = intent == null ? null : intent.getStringExtra("view");
        return Instance.server(this) + "/" + (view == null || view.isEmpty() ? "" : "#" + view);
    }

    private void navigateTo(String view) {
        if (view == null || view.isEmpty() || web == null) return;
        String q = JSONObject.quote(view);
        /* Call applyDeepLink directly when the SPA is ready so repeated taps
           to the same tab (or a specific chat/project id) always navigate
           without losing drafts; fall back to location.hash during boot. */
        web.evaluateJavascript(
                "(function(){ if (typeof applyDeepLink === 'function') { applyDeepLink(" + q + "); }"
                        + " else { location.hash = " + q + "; } })()", null);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String view = intent == null ? null : intent.getStringExtra("view");
        if (view != null && !view.isEmpty() && web != null) {
            pendingView = view;
            navigateTo(view);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
        handler.postDelayed(flusher, 3000);
        if (appUpdater != null) appUpdater.onActivityResumed();
    }

    @Override
    protected void onPause() {
        foreground = false;
        handler.removeCallbacks(flusher);
        /* Hand the session to the background check, which runs without a
           WebView. Taken on every pause, so a fresh sign-in is picked up. */
        CookieManager cm = CookieManager.getInstance();
        cm.flush();
        String cookie = cm.getCookie(Instance.server(this));
        SharedPreferences.Editor e = getSharedPreferences(Notify.PREFS, MODE_PRIVATE).edit();
        if (cookie != null) e.putString(Notify.COOKIE, cookie);
        e.apply();
        super.onPause();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(request, permissions, results);
        if (request == MICROPHONE_REQUEST && microphone != null) microphone.onResult();
    }

    @Override
    protected void onDestroy() {
        if (microphone != null) microphone.abandon();
        super.onDestroy();
    }

    private void askNotifyPermission() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {
                    Manifest.permission.POST_NOTIFICATIONS}, NOTIFY_REQUEST);
        }
    }

    /**
     * Ask the server which web UI it serves. When it is not the one in this
     * APK, stop serving the bundle and reload from the network: the app must
     * never run an older UI against a newer server. The web UI then offers
     * the newer APK if the server has built one. Offline, the bundle stays.
     */
    private void checkServerBuild() {
        new Thread(() -> {
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(
                        Instance.server(this) + "/api/android").openConnection();
                c.setConnectTimeout(5000);
                c.setReadTimeout(5000);
                if (c.getResponseCode() != 200) return;
                String served;
                try (InputStream in = c.getInputStream()) {
                    served = new JSONObject(Instance.readAll(in))
                            .optString("web_build", "");
                }
                if (!served.isEmpty() && !served.equals(inst.webBuild)) {
                    WebBundle.enabled = false;
                    runOnUiThread(() -> web.reload());
                }
            } catch (Exception ignored) {
                /* offline or unreachable: the bundled UI is the right one */
            } finally {
                if (c != null) c.disconnect();
            }
        }, "tb-build-check").start();
    }

    private void download(String url, String userAgent, String disposition,
                          String mime, long length) {
        Uri u = Uri.parse(url);
        if (url.endsWith(".apk")) {
            /* Same-origin APK downloads use the verified in-app PackageInstaller
               updater instead of handing off to a browser or public Downloads (#43).
               The digest comes from the server first (#52 review): see
               startVerifiedApkUpdate. */
            if (Instance.sameOrigin(this, u)) {
                startVerifiedApkUpdate(url);
            } else {
                openOutside(u);
            }
            return;
        }
        if (!"http".equals(u.getScheme()) && !"https".equals(u.getScheme())) {
            Toast.makeText(this, "This file can only be saved from a browser.",
                    Toast.LENGTH_LONG).show();
            return;
        }
        String name = URLUtil.guessFileName(url, disposition, mime);
        DownloadManager.Request r = new DownloadManager.Request(u)
                .setMimeType(mime)
                .addRequestHeader("User-Agent", userAgent)
                .setTitle(name)
                .setNotificationVisibility(
                        DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(
                        Environment.DIRECTORY_DOWNLOADS, name);
        String cookie = CookieManager.getInstance().getCookie(url);
        if (cookie != null && Instance.sameOrigin(this, u)) r.addRequestHeader("Cookie", cookie);
        ((DownloadManager) getSystemService(DOWNLOAD_SERVICE)).enqueue(r);
        Toast.makeText(this, "Downloading " + name, Toast.LENGTH_SHORT).show();
    }

    /**
     * Install a same-origin APK link through the verified in-app updater.
     *
     * A plain link (a Settings update link, a tapped href) carries no digest,
     * and AppUpdater refuses a download it cannot verify (#52 review) - so
     * fetch the digest and version this server publishes for its own APK
     * before starting, exactly as the four-argument JS bridge does. If the
     * server publishes none (a pre-#43 build) or the fetch fails, hand the
     * link to the browser: that was the behaviour before this intercept
     * existed, and it beats downloading a file we then refuse.
     */
    private void startVerifiedApkUpdate(String url) {
        new Thread(() -> {
            String sha = "";
            String signer = Signer.id(this);
            long code = 0L;
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(
                        Instance.server(this) + "/api/android").openConnection();
                c.setConnectTimeout(5000);
                c.setReadTimeout(5000);
                if (c.getResponseCode() == 200) {
                    try (InputStream in = c.getInputStream()) {
                        JSONObject j = new JSONObject(Instance.readAll(in));
                        sha = j.optString("sha256", "");
                        code = j.optLong("version_code", 0L);
                        String s = j.optString("signer", "");
                        if (!s.isEmpty()) signer = s;
                    }
                }
            } catch (Exception ignored) {
                /* no metadata: fall through to the browser */
            } finally {
                if (c != null) c.disconnect();
            }
            final String dig = sha;
            final long verCode = code;
            final String sig = signer;
            if (dig.isEmpty()) {
                /* No published digest: nothing can verify this download, so
                   do not intercept it - use the browser as before. */
                runOnUiThread(() -> openOutside(Uri.parse(url)));
                return;
            }
            if (appUpdater == null || !appUpdater.start(url, dig, sig, verCode)) {
                runOnUiThread(() -> openOutside(Uri.parse(url)));
            }
        }, "tb-apk-meta").start();
    }

    private void openOutside(Uri u) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, u.toString(), Toast.LENGTH_LONG).show();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == AppUpdater.INSTALL_PERM_REQUEST && appUpdater != null) {
            appUpdater.onPermissionReturn();
            return;
        }
        if (request == FILE_REQUEST && fileCallback != null) {
            fileCallback.onReceiveValue(
                    WebChromeClient.FileChooserParams.parseResult(result, data));
            fileCallback = null;
            return;
        }
        super.onActivityResult(request, result, data);
    }

    private void dispatchAppUpdateState(JSONObject state) {
        if (web == null || state == null) return;
        String current = web.getUrl();
        if (current == null || !Instance.sameOrigin(this, Uri.parse(current))) return;
        String payload = JSONObject.quote(state.toString());
        web.evaluateJavascript(
                "(function(){ if (typeof window.__troubadourAppUpdateState === 'function') {"
                        + " try { window.__troubadourAppUpdateState(JSON.parse(" + payload + ")); }"
                        + " catch (e) {} } })()", null);
    }

    private class Client extends WebViewClient {
        @Override
        public void onPageStarted(WebView view, String url, Bitmap favicon) {
            if (microphone != null) microphone.abandon();
            currentPageUrl = url;
            super.onPageStarted(view, url, favicon);
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            currentPageUrl = url;
            /* The session cookie is written to disk only when flushed. It used
               to be flushed only on pause, so a process killed while the app
               was in front (low memory, a crash, a force-stop soon after
               signing in) lost the sign-in. Flushing here is cheap. */
            CookieManager.getInstance().flush();
            if (pendingView != null) {
                String targetView = pendingView;
                pendingView = null;
                navigateTo(targetView);
            }
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(
                WebView view, WebResourceRequest request) {
            return WebBundle.serve(MainActivity.this, inst, request);
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view,
                                                WebResourceRequest request) {
            Uri u = request.getUrl();
            if ("troubadour".equals(u.getScheme())) {
                /* troubadour://setup (Change server) or troubadour://connect
                   (an address handed over): both are the setup screen. */
                startActivity(new Intent(Intent.ACTION_VIEW, u,
                        MainActivity.this, SetupActivity.class));
                return true;
            }
            if (Instance.sameOrigin(MainActivity.this, u)) {
                if (u.getPath() != null && u.getPath().endsWith(".apk")) {
                    startVerifiedApkUpdate(u.toString());
                    return true;
                }
                return false;
            }
            openOutside(u);         /* other sites belong in the browser */
            return true;
        }
    }

    private class Chrome extends WebChromeClient {
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            if (!foreground || microphone == null) request.deny();
            else microphone.request(request);
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest request) {
            if (microphone != null) microphone.canceled(request);
        }

        @Override
        public boolean onShowFileChooser(WebView view,
                                         ValueCallback<Uri[]> callback,
                                         FileChooserParams params) {
            if (fileCallback != null) fileCallback.onReceiveValue(null);
            fileCallback = callback;
            try {
                startActivityForResult(params.createIntent(), FILE_REQUEST);
            } catch (ActivityNotFoundException e) {
                fileCallback = null;
                Toast.makeText(MainActivity.this, R.string.no_chooser,
                        Toast.LENGTH_LONG).show();
                return false;
            }
            return true;
        }
    }

    /** Native notification bridge for the instance's own origin (#40). */
    private class NotifyBridge {
        @JavascriptInterface
        public boolean isAndroid() {
            return true;
        }

        @JavascriptInterface
        public String permissionState() {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null && !nm.areNotificationsEnabled()) return "blocked";
            if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                return "denied";
            }
            return "granted";
        }

        @JavascriptInterface
        public void openSystemSettings(String channelId) {
            runOnUiThread(() -> {
                String current = web == null ? null : web.getUrl();
                if (current == null || !Instance.sameOrigin(MainActivity.this, Uri.parse(current))) {
                    return;
                }
                Notify.ensureChannels(MainActivity.this);
                Intent intent;
                if (channelId != null && !channelId.isEmpty()
                        && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    intent = new Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName())
                            .putExtra(Settings.EXTRA_CHANNEL_ID, channelId);
                } else {
                    intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
                }
                try {
                    startActivity(intent);
                } catch (ActivityNotFoundException e) {
                    Toast.makeText(MainActivity.this,
                            "Open Android Settings → Apps → Troubadour → Notifications.",
                            Toast.LENGTH_LONG).show();
                }
            });
        }

        @JavascriptInterface
        public void syncPreferences(String json) {
            runOnUiThread(() -> {
                String current = web == null ? null : web.getUrl();
                if (current == null || !Instance.sameOrigin(MainActivity.this, Uri.parse(current))) {
                    return;
                }
                Notify.savePrefs(MainActivity.this, json);
            });
        }
    }

    /** Native APK metadata & installer handoff bridge for same-origin UI (#43). */
    private class AppUpdateBridge {
        private final long versionCode;
        private final String versionName;
        private final String signer;

        AppUpdateBridge(long versionCode, String versionName, String signer) {
            this.versionCode = versionCode;
            this.versionName = versionName;
            this.signer = signer;
        }

        /** A JavascriptInterface is reachable from frames. Return the profile
         * only to the main frame at the configured origin, never to the caller. */
        @JavascriptInterface
        public void requestDeviceProfile() {
            runOnUiThread(() -> {
                String current = web == null ? null : web.getUrl();
                if (current == null || !Instance.sameOrigin(MainActivity.this, Uri.parse(current))) {
                    return;
                }
                android.app.ActivityManager manager = getSystemService(android.app.ActivityManager.class);
                java.util.Map<String, Object> profile = new java.util.HashMap<>();
                profile.put("sdk", Build.VERSION.SDK_INT);
                profile.put("abis", java.util.Arrays.asList(Build.SUPPORTED_ABIS));
                if (manager != null) {
                    profile.put("lowRam", manager.isLowRamDevice());
                    profile.put("memoryClassMb", manager.getMemoryClass());
                }
                // Check again in the page in case navigation won the race.
                Uri page = Uri.parse(current);
                String origin = page.getScheme() + "://" + page.getEncodedAuthority();
                web.evaluateJavascript("if (location.origin === " + JSONObject.quote(origin)
                        + " && typeof window.__troubadourDeviceProfile === 'function') {"
                        + "window.__troubadourDeviceProfile(" + new JSONObject(profile) + ");}", null);
            });
        }

        @JavascriptInterface
        public long installedVersionCode() {
            return versionCode;
        }

        @JavascriptInterface
        public String installedVersionName() {
            return versionName;
        }

        @JavascriptInterface
        public String installedWebBuild() {
            return inst == null ? "" : inst.webBuild;
        }

        @JavascriptInterface
        public String installedSigner() {
            return signer == null ? "" : signer;
        }

        @JavascriptInterface
        public boolean canInstallUpdates() {
            return true;
        }

        @JavascriptInterface
        public String updateState() {
            return appUpdater == null ? "{}" : appUpdater.currentStateJson();
        }

        @JavascriptInterface
        public void cancelUpdate() {
            runOnUiThread(() -> {
                String current = web == null ? null : web.getUrl();
                if (current == null || !Instance.sameOrigin(MainActivity.this, Uri.parse(current))) {
                    return;
                }
                if (appUpdater != null) appUpdater.cancel();
            });
        }

        @JavascriptInterface
        public boolean installUpdate(String relativeOrFullUrl) {
            return installUpdate(relativeOrFullUrl, "", signer, 0L);
        }

        @JavascriptInterface
        public boolean installUpdate(String relativeOrFullUrl, String expectedSha256,
                                     String expectedSigner, long expectedVersionCode) {
            String current = currentPageUrl;
            if (current == null || !Instance.sameOrigin(MainActivity.this, Uri.parse(current))) {
                return false;
            }
            if (appUpdater == null) {
                return false;
            }
            return appUpdater.start(relativeOrFullUrl, expectedSha256,
                    expectedSigner, expectedVersionCode);
        }
    }
}
