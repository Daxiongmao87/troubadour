package org.troubadour.app;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.webkit.CookieManager;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.ref.WeakReference;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * In-app native Android APK updater (#43).
 *
 * Downloads the instance's signed APK into app-private cache storage (never
 * public Downloads or a browser download), verifies SHA-256, package identity,
 * version monotonicity, and full signing-certificate compatibility, guides the
 * user through Android's "Install unknown apps" permission screen with automatic
 * resume when required, and streams the verified APK into Android's native
 * {@link PackageInstaller} session so the OS confirmation dialog opens directly.
 */
final class AppUpdater {
    static final int INSTALL_PERM_REQUEST = 43;
    private static final int MAX_REDIRECTS = 3;
    private static final int CONNECT_TIMEOUT_MS = 15000;
    private static final int READ_TIMEOUT_MS = 30000;

    interface StateListener {
        void onStateChanged(JSONObject state);
    }

    private static final Object LOCK = new Object();
    private static WeakReference<AppUpdater> ACTIVE = new WeakReference<>(null);

    private final Activity activity;
    private final Context appCtx;
    private final StateListener listener;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final long installedVersionCode;

    private final AtomicBoolean cancelled = new AtomicBoolean(false);
    private boolean busy;
    private boolean awaitingPermission;
    private boolean awaitingConfirm;
    private boolean receivedTerminalStatus;
    private String pendingUrl;
    private String pendingSha256;
    private String pendingSigner;
    private long pendingVersionCode;
    private File pendingVerifiedApk;
    /* Bumped under LOCK by every start() and cancel(). A worker thread
       remembers the value it began with, so it can tell that the request it
       is verifying was cancelled - or cancelled and replaced by a new one -
       while it worked (#52 review). */
    private long generation;
    private JSONObject lastState;

    AppUpdater(Activity activity, long installedVersionCode, StateListener listener) {
        this.activity = activity;
        this.appCtx = activity.getApplicationContext();
        this.installedVersionCode = installedVersionCode;
        this.listener = listener;
        this.lastState = makeState("idle", "", 0, 0, -1, "", false);
        synchronized (LOCK) {
            ACTIVE = new WeakReference<>(this);
        }
        cleanupTempDir(appCtx);
    }

    String currentStateJson() {
        synchronized (LOCK) {
            return lastState == null ? "{}" : lastState.toString();
        }
    }

    boolean start(String rawUrl, String expectedSha256, String expectedSigner,
                  long expectedVersionCode) {
        String base = Instance.server(appCtx);
        if (base == null || rawUrl == null || rawUrl.trim().isEmpty()) {
            emit("download_failed", "Update URL is unavailable.", 0, 0, -1,
                    "invalid_url", true);
            return false;
        }
        String trimmed = rawUrl.trim();
        Uri target = trimmed.startsWith("/") ? Uri.parse(base + trimmed) : Uri.parse(trimmed);
        if (!Instance.sameOrigin(appCtx, target)
                || target.getPath() == null || !target.getPath().endsWith(".apk")) {
            emit("verification_failed",
                    "Refused update URL outside this Troubadour server.",
                    0, 0, -1, "invalid_origin", true);
            return false;
        }
        synchronized (LOCK) {
            if (busy && !awaitingPermission) {
                emitExisting();
                return true;
            }
            busy = true;
            awaitingPermission = false;
            awaitingConfirm = false;
            receivedTerminalStatus = false;
            cancelled.set(false);
            generation++;
            pendingUrl = target.toString();
            pendingSha256 = expectedSha256 == null ? "" : expectedSha256.trim().toLowerCase(Locale.US);
            pendingSigner = expectedSigner == null ? "" : expectedSigner.trim().toLowerCase(Locale.US);
            pendingVersionCode = Math.max(0L, expectedVersionCode);
            deleteFileQuietly(pendingVerifiedApk);
            pendingVerifiedApk = null;
            ACTIVE = new WeakReference<>(this);
        }
        emit("downloading", "Downloading update…", 0, 0, 0, "", false);
        new Thread(this::downloadVerifyAndInstall, "tb-apk-update").start();
        return true;
    }

    void cancel() {
        synchronized (LOCK) {
            cancelled.set(true);
            generation++;
            awaitingPermission = false;
            awaitingConfirm = false;
            busy = false;
            deleteFileQuietly(pendingVerifiedApk);
            pendingVerifiedApk = null;
        }
        cleanupTempDir(appCtx);
        emit("cancelled", "Update download cancelled.", 0, 0, -1, "cancelled", true);
    }

    void onPermissionReturn() {
        File verified;
        String url;
        synchronized (LOCK) {
            if (!awaitingPermission) return;
            awaitingPermission = false;
            verified = pendingVerifiedApk;
            url = pendingUrl;
        }
        if (appCtx.getPackageManager().canRequestPackageInstalls()) {
            emit("installing", "Permission granted. Opening Android installer…",
                    0, 0, 100, "", false);
            if (verified != null && verified.isFile()) {
                new Thread(() -> commitVerifiedApk(verified), "tb-apk-commit").start();
            } else if (url != null && !url.isEmpty()) {
                new Thread(this::downloadVerifyAndInstall, "tb-apk-resume").start();
            } else {
                finishIdle("install_failed", "Pending update expired. Tap Install to retry.",
                        "expired");
            }
        } else {
            deleteFileQuietly(verified);
            synchronized (LOCK) {
                pendingVerifiedApk = null;
                busy = false;
            }
            cleanupTempDir(appCtx);
            emit("permission_denied",
                    "Install permission was not granted. Enable \"Allow from this source\" "
                            + "for Troubadour, then tap Install to try again.",
                    0, 0, -1, "permission_denied", true);
        }
    }

    void onActivityResumed() {
        boolean checkPerm;
        boolean checkConfirm;
        synchronized (LOCK) {
            checkPerm = awaitingPermission;
            checkConfirm = awaitingConfirm;
        }
        if (checkPerm) {
            /* Some Android builds resume MainActivity before/without delivering
               a useful ActivityResult from unknown-sources settings. */
            mainHandler.postDelayed(this::onPermissionReturn, 250);
            return;
        }
        if (checkConfirm) {
            /* If the user backed out of the system confirmation dialog without
               a timely STATUS_FAILURE_ABORTED broadcast, restore retryable UI. */
            mainHandler.postDelayed(() -> {
                boolean stillWaiting;
                synchronized (LOCK) {
                    stillWaiting = awaitingConfirm && !receivedTerminalStatus;
                    if (stillWaiting) {
                        awaitingConfirm = false;
                        busy = false;
                    }
                }
                if (stillWaiting) {
                    cleanupTempDir(appCtx);
                    emit("cancelled",
                            "Installation was cancelled. Tap Install whenever you want to try again.",
                            0, 0, -1, "cancelled", true);
                }
            }, 800);
        }
    }

    private void downloadVerifyAndInstall() {
        File dir = updateDir(appCtx);
        if (!dir.exists() && !dir.mkdirs()) {
            finishIdle("download_failed", "Could not prepare temporary update storage.", "storage");
            return;
        }
        File dest = new File(dir, "update-" + System.currentTimeMillis() + ".apk");
        /* One consistent snapshot of the request, taken under LOCK (#52
           review): verification used to read the pending fields unlocked, so
           a cancel() - or a cancel() followed by a new start() - between the
           digest and the signature checks could verify one request's file
           against another request's expectations, and the verified file was
           then committed without anyone asking whether the request still
           stood. */
        final long gen;
        final String url;
        final String expectedSha256;
        final String expectedSigner;
        final long expectedVersionCode;
        synchronized (LOCK) {
            gen = generation;
            url = pendingUrl;
            expectedSha256 = pendingSha256 == null ? "" : pendingSha256;
            expectedSigner = pendingSigner == null ? "" : pendingSigner;
            expectedVersionCode = pendingVersionCode;
        }
        String sha256;
        try {
            sha256 = downloadSameOriginApk(url, dest);
        } catch (CancelledException e) {
            deleteFileQuietly(dest);
            return;
        } catch (IOException e) {
            deleteFileQuietly(dest);
            finishIdle("download_failed",
                    "Download failed: " + safeErrorMessage(e), "download_failed");
            return;
        }

        if (!stillCurrent(gen)) {
            deleteFileQuietly(dest);
            return;
        }

        emit("verifying", "Verifying package identity and signature…", 0, 0, 100, "", false);
        String verifyErr = verifyDownloadedApk(dest, sha256,
                expectedSha256, expectedSigner, expectedVersionCode);
        if (!stillCurrent(gen)) {
            /* Cancelled while verifying: cancel() already told the user and
               cleared the temp dir, so neither report a failure nor install. */
            deleteFileQuietly(dest);
            return;
        }
        if (verifyErr != null) {
            deleteFileQuietly(dest);
            String code = verifyErr.split(":", 2)[0];
            String msg = verifyErr.contains(":") ? verifyErr.split(":", 2)[1] : verifyErr;
            finishIdle(code, msg, code);
            return;
        }

        if (!appCtx.getPackageManager().canRequestPackageInstalls()) {
            synchronized (LOCK) {
                if (gen != generation || cancelled.get()) {
                    deleteFileQuietly(dest);
                    return;
                }
                pendingVerifiedApk = dest;
                awaitingPermission = true;
            }
            emit("permission_required",
                    "Allow Troubadour to install app updates in Android Settings, "
                            + "then return here to continue.",
                    0, 0, 100, "permission_required", false);
            mainHandler.post(this::openUnknownSourcesSettings);
            return;
        }

        if (!stillCurrent(gen)) {
            deleteFileQuietly(dest);
            return;
        }
        commitVerifiedApk(dest);
    }

    /** True while the request this worker began with is neither cancelled nor replaced. */
    private boolean stillCurrent(long gen) {
        synchronized (LOCK) {
            return gen == generation && !cancelled.get();
        }
    }

    private void openUnknownSourcesSettings() {
        Intent permIntent = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:" + appCtx.getPackageName()));
        try {
            activity.startActivityForResult(permIntent, INSTALL_PERM_REQUEST);
        } catch (ActivityNotFoundException e) {
            synchronized (LOCK) {
                awaitingPermission = false;
                busy = false;
                deleteFileQuietly(pendingVerifiedApk);
                pendingVerifiedApk = null;
            }
            emit("permission_denied",
                    "Open Android Settings → Apps → Troubadour → Install unknown apps, "
                            + "then tap Install again.",
                    0, 0, -1, "permission_denied", true);
        }
    }

    private String downloadSameOriginApk(String startUrl, File dest)
            throws IOException, CancelledException {
        String current = startUrl;
        HttpURLConnection conn = null;
        for (int hops = 0; hops <= MAX_REDIRECTS; hops++) {
            Uri uri = Uri.parse(current);
            if (!Instance.sameOrigin(appCtx, uri)) {
                throw new IOException("Refused cross-origin redirect.");
            }
            conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setRequestProperty("Accept", "application/vnd.android.package-archive");
            String cookie = CookieManager.getInstance().getCookie(current);
            if (cookie != null && !cookie.isEmpty()) {
                conn.setRequestProperty("Cookie", cookie);
            }
            int code = conn.getResponseCode();
            if (code >= 300 && code < 400) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                conn = null;
                if (loc == null || loc.isEmpty()) {
                    throw new IOException("Redirect without location header.");
                }
                current = new URL(new URL(current), loc).toString();
                continue;
            }
            if (code != 200) {
                conn.disconnect();
                throw new IOException("Server returned HTTP " + code + ".");
            }
            break;
        }
        if (conn == null) {
            throw new IOException("Too many redirects while downloading APK.");
        }

        try {
            long total = conn.getContentLengthLong();
            long readTotal = 0;
            long lastEmitMs = 0;
            MessageDigest md;
            try {
                md = MessageDigest.getInstance("SHA-256");
            } catch (Exception e) {
                throw new IOException("SHA-256 unavailable.");
            }
            try (InputStream in = conn.getInputStream();
                 OutputStream out = new FileOutputStream(dest)) {
                byte[] buf = new byte[16384];
                int n;
                while ((n = in.read(buf)) > 0) {
                    if (cancelled.get()) throw new CancelledException();
                    out.write(buf, 0, n);
                    md.update(buf, 0, n);
                    readTotal += n;
                    long now = System.currentTimeMillis();
                    if (now - lastEmitMs >= 150) {
                        lastEmitMs = now;
                        int pct = total > 0 ? (int) Math.min(99, (readTotal * 100L) / total) : -1;
                        emit("downloading",
                                pct >= 0 ? ("Downloading update… " + pct + "%")
                                        : "Downloading update…",
                                readTotal, Math.max(0L, total), pct, "", false);
                    }
                }
                out.flush();
            }
            if (readTotal <= 0) {
                throw new IOException("Downloaded APK is empty.");
            }
            if (total > 0 && readTotal != total) {
                throw new IOException("Download was interrupted before completion.");
            }
            byte[] digest = md.digest();
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) hex.append(String.format("%02x", b));
            return hex.toString();
        } finally {
            conn.disconnect();
        }
    }

    @SuppressWarnings("deprecation")
    private String verifyDownloadedApk(File apkFile, String computedSha256,
            String expectedSha256, String expectedSigner, long expectedVersionCode) {
        /* A missing expected digest is a metadata/bridge failure, not a licence to
           install whatever the origin served (#52 review): the signature and
           package checks below would still pass for a *different* APK from the
           same server. Require the digest the server published. */
        if (expectedSha256.isEmpty()) {
            return "verification_failed:This server did not publish an APK SHA-256, "
                    + "so the download cannot be verified. Rebuild the app with "
                    + "scripts/build_android.sh or install manually.";
        }
        if (!expectedSha256.equalsIgnoreCase(computedSha256)) {
            return "verification_failed:Downloaded APK failed SHA-256 integrity verification.";
        }
        if (!expectedSigner.isEmpty()
                && !expectedSigner.equalsIgnoreCase(Signer.id(appCtx))) {
            return "signature_mismatch:Server APK was signed by a different key than this app.";
        }
        PackageManager pm = appCtx.getPackageManager();
        PackageInfo archive = pm.getPackageArchiveInfo(apkFile.getAbsolutePath(), 0);
        if (archive == null) {
            return "verification_failed:Downloaded file is not a valid Android package.";
        }
        if (!appCtx.getPackageName().equals(archive.packageName)) {
            return "package_mismatch:Downloaded package ID does not match Troubadour.";
        }
        long apkVersionCode = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P
                ? archive.getLongVersionCode() : archive.versionCode;
        if (apkVersionCode <= installedVersionCode) {
            return "version_mismatch:Downloaded APK is not newer than the installed version.";
        }
        if (expectedVersionCode > 0 && apkVersionCode < expectedVersionCode) {
            return "version_mismatch:Downloaded APK version does not match server metadata.";
        }
        if (!Signer.signaturesMatch(appCtx, pm, apkFile.getAbsolutePath())) {
            return "signature_mismatch:APK signing certificate does not match this installed app.";
        }
        return null;
    }

    private void commitVerifiedApk(File apkFile) {
        emit("installing", "Handing verified package to Android installer…",
                0, 0, 100, "", false);
        PackageInstaller installer = appCtx.getPackageManager().getPackageInstaller();
        PackageInstaller.Session session = null;
        int sessionId = -1;
        boolean committed = false;
        try {
            abandonStaleSessions(installer);
            PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                    PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            params.setAppPackageName(appCtx.getPackageName());
            params.setSize(apkFile.length());
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                params.setRequireUserAction(
                        PackageInstaller.SessionParams.USER_ACTION_REQUIRED);
            }
            sessionId = installer.createSession(params);
            session = installer.openSession(sessionId);
            try (InputStream in = new FileInputStream(apkFile);
                 OutputStream out = session.openWrite("troubadour-update.apk", 0, apkFile.length())) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                }
                session.fsync(out);
            }
            /* Temp file is now safely copied into the OS PackageInstaller session. */
            deleteFileQuietly(apkFile);
            synchronized (LOCK) {
                if (pendingVerifiedApk != null
                        && pendingVerifiedApk.getAbsolutePath().equals(apkFile.getAbsolutePath())) {
                    pendingVerifiedApk = null;
                }
            }

            Intent statusIntent = new Intent(appCtx, UpdateInstallReceiver.class);
            statusIntent.setAction(UpdateInstallReceiver.ACTION_INSTALL_STATUS);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                flags |= PendingIntent.FLAG_MUTABLE;
            }
            PendingIntent pi = PendingIntent.getBroadcast(appCtx, sessionId, statusIntent, flags);
            /* Ownership transfers the instant commit() returns -- nothing between
               commit() and this assignment may run without it (#52 review): an
               exception in between would land in the catch, which abandons the
               session and deletes the APK of an install the system has already
               accepted. Nothing is inserted here on purpose. */
            session.commit(pi.getIntentSender());
            committed = true;
        } catch (Exception e) {
            deleteFileQuietly(apkFile);
            if (sessionId >= 0) {
                try { installer.abandonSession(sessionId); } catch (Exception ignored) { }
            }
            finishIdle("install_failed",
                    "Could not start Android installer: " + safeErrorMessage(e),
                    "install_failed");
        } finally {
            /* Only the paths that never reached commit() still own the session. */
            if (session != null && !committed) {
                try { session.close(); } catch (Exception ignored) { }
            }
        }
    }

    static void dispatchInstallStatus(Context ctx, int status, String statusMessage,
                                      Intent confirmIntent) {
        AppUpdater active;
        synchronized (LOCK) {
            active = ACTIVE.get();
        }
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            if (confirmIntent == null) {
                if (active != null) {
                    active.finishIdle("install_failed",
                            "Android installer did not provide a confirmation dialog.",
                            "confirm_missing");
                }
                return;
            }
            if (active != null) {
                active.launchConfirmDialog(confirmIntent);
            } else {
                confirmIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                try { ctx.startActivity(confirmIntent); } catch (Exception ignored) { }
            }
            return;
        }
        cleanupTempDir(ctx);
        if (active == null) return;
        synchronized (LOCK) {
            active.awaitingConfirm = false;
            active.receivedTerminalStatus = true;
            active.busy = false;
        }
        if (status == PackageInstaller.STATUS_SUCCESS) {
            active.emit("succeeded", "Update installed.", 0, 0, 100, "", false);
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            active.emit("cancelled",
                    "Installation was cancelled. Tap Install whenever you want to try again.",
                    0, 0, -1, "cancelled", true);
        } else {
            active.emit("install_failed",
                    friendlyInstallerError(status, statusMessage),
                    0, 0, -1, "install_failed", true);
        }
    }

    private void launchConfirmDialog(Intent confirmIntent) {
        synchronized (LOCK) {
            awaitingConfirm = true;
        }
        emit("confirming", "Confirm installation in Android's system prompt.",
                0, 0, 100, "", false);
        mainHandler.post(() -> {
            try {
                confirmIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                activity.startActivity(confirmIntent);
            } catch (Exception e) {
                synchronized (LOCK) {
                    awaitingConfirm = false;
                    busy = false;
                }
                cleanupTempDir(appCtx);
                emit("install_failed",
                        "Could not open Android's install confirmation dialog.",
                        0, 0, -1, "confirm_launch_failed", true);
            }
        });
    }

    private static String friendlyInstallerError(int status, String raw) {
        switch (status) {
            case PackageInstaller.STATUS_FAILURE_CONFLICT:
                return "Update conflicts with the installed app signature or package.";
            case PackageInstaller.STATUS_FAILURE_INCOMPATIBLE:
                return "This APK is incompatible with this Android device.";
            case PackageInstaller.STATUS_FAILURE_INVALID:
                return "Android rejected the downloaded APK as invalid.";
            case PackageInstaller.STATUS_FAILURE_STORAGE:
                return "Not enough free storage on this device to install the update.";
            case PackageInstaller.STATUS_FAILURE_BLOCKED:
                return "Installation was blocked by device security policy.";
            default:
                if (raw != null && !raw.trim().isEmpty()) {
                    return "Installation failed (" + raw.trim() + "). Tap Install to try again.";
                }
                return "Installation failed. Tap Install to try again.";
        }
    }

    private static void abandonStaleSessions(PackageInstaller installer) {
        try {
            for (PackageInstaller.SessionInfo info : installer.getMySessions()) {
                try { installer.abandonSession(info.getSessionId()); } catch (Exception ignored) { }
            }
        } catch (Exception ignored) { }
    }

    private void finishIdle(String phase, String message, String code) {
        synchronized (LOCK) {
            busy = false;
            awaitingPermission = false;
            awaitingConfirm = false;
            deleteFileQuietly(pendingVerifiedApk);
            pendingVerifiedApk = null;
        }
        cleanupTempDir(appCtx);
        emit(phase, message, 0, 0, -1, code, true);
    }

    private void emitExisting() {
        JSONObject snap;
        synchronized (LOCK) {
            snap = lastState;
        }
        if (snap != null) {
            mainHandler.post(() -> listener.onStateChanged(snap));
        }
    }

    private void emit(String status, String message, long bytes, long total,
                      int percent, String code, boolean retryable) {
        JSONObject obj = makeState(status, message, bytes, total, percent, code, retryable);
        synchronized (LOCK) {
            lastState = obj;
        }
        mainHandler.post(() -> listener.onStateChanged(obj));
    }

    private static JSONObject makeState(String status, String message, long bytes,
                                        long total, int percent, String code,
                                        boolean retryable) {
        JSONObject obj = new JSONObject();
        try {
            obj.put("status", status);
            obj.put("message", message == null ? "" : message);
            obj.put("bytes", Math.max(0L, bytes));
            obj.put("total", Math.max(0L, total));
            obj.put("percent", percent);
            obj.put("code", code == null ? "" : code);
            obj.put("retryable", retryable);
        } catch (Exception ignored) { }
        return obj;
    }

    private static File updateDir(Context ctx) {
        return new File(ctx.getCacheDir(), "updates");
    }

    static void cleanupTempDir(Context ctx) {
        File dir = updateDir(ctx);
        File[] files = dir.listFiles();
        if (files == null) return;
        for (File f : files) {
            deleteFileQuietly(f);
        }
    }

    private static void deleteFileQuietly(File f) {
        if (f != null && f.exists()) {
            //noinspection ResultOfMethodCallIgnored
            f.delete();
        }
    }

    private static String safeErrorMessage(Throwable t) {
        String msg = t == null ? null : t.getMessage();
        return (msg == null || msg.trim().isEmpty()) ? "unexpected error" : msg.trim();
    }

    private static final class CancelledException extends Exception { }
}
