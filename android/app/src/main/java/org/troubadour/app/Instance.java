package org.troubadour.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * What the app knows about itself, and which server it talks to.
 *
 * Two different kinds of fact, kept apart on purpose:
 *
 * - From the APK (assets/instance.json, stamped at build time): the build id
 *   of the web UI it carries and the page policy its server sends. These say
 *   what the app IS, so they are fixed.
 * - From the person using it (SharedPreferences): the server address. The
 *   same APK serves anyone, on any route to any server (LAN, a VPN, a
 *   domain; http or https), so the address is chosen on first launch and can
 *   be changed later. It is never baked into the build (docs/personas.md,
 *   "The Android app", decision 1).
 */
final class Instance {
    final String webBuild;
    final String csp;
    /** Test builds only (TB_ANDROID_WEBVIEW_DEBUG=1): DevTools may attach. */
    final boolean webviewDebug;

    private static final String PREFS = "server";
    private static final String URL = "url";
    private static Instance cached;

    private Instance(String webBuild, String csp, boolean webviewDebug) {
        this.webBuild = webBuild;
        this.csp = csp;
        this.webviewDebug = webviewDebug;
    }

    static synchronized Instance load(Context context) {
        if (cached != null) return cached;
        try (InputStream in = context.getAssets().open("instance.json")) {
            JSONObject o = new JSONObject(readAll(in));
            cached = new Instance(o.getString("web_build"),
                    o.optString("csp", ""), o.optBoolean("webview_debug", false));
            return cached;
        } catch (IOException | JSONException e) {
            throw new IllegalStateException(
                    "this APK was built without assets/instance.json", e);
        }
    }

    /** The server address the person chose, or null before first setup. */
    static String server(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(URL, null);
    }

    /**
     * Store a new server address. Notifications start over for it: its first
     * check is a first look, so a new server never replays its whole Feed.
     */
    static void setServer(Context c, String url) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putString(URL, url).apply();
        Notify.forget(c);
    }

    /** Same scheme, host and port as the chosen server. */
    static boolean sameOrigin(Context c, Uri u) {
        String s = server(c);
        if (s == null || u == null) return false;
        Uri origin = Uri.parse(s);
        return eq(u.getScheme(), origin.getScheme())
                && eq(u.getHost(), origin.getHost())
                && port(u) == port(origin);
    }

    static int port(Uri u) {
        if (u.getPort() != -1) return u.getPort();
        return "http".equalsIgnoreCase(u.getScheme()) ? 80 : 443;
    }

    private static boolean eq(String a, String b) {
        return a != null && a.equalsIgnoreCase(b);
    }

    static String readAll(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        return out.toString(StandardCharsets.UTF_8.name());
    }
}
