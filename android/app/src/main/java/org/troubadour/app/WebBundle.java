package org.troubadour.app;

import android.content.Context;
import android.net.Uri;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;

import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;

/**
 * Serves the web UI from the APK under the chosen server's own origin, and
 * hands /api/ reads to {@link ApiCache}.
 *
 * The page is loaded at the server's real address, and every GET for a
 * file the APK carries (index.html, the scripts, the stylesheets, sw.js) is
 * answered from assets/web/ instead of the network. So the UI appears at
 * once on a slow connection and with none at all, while cookies, the
 * WebSocket, the API and the Content-Security-Policy behave exactly as in a
 * browser: same origin, same rules. Data paths always go to the network.
 *
 * When the server's web UI is newer than the one bundled here
 * ({@link #enabled} false, decided by MainActivity) every request goes to
 * the network, so the app never runs an older UI against a newer server.
 */
final class WebBundle {
    /** Paths that are data or live endpoints, never bundled files. */
    private static final String[] NETWORK = {
        "/api/", "/ws/", "/android/", "/desktop", "/websockify",
        "/uploads", "/artifacts",
    };

    static volatile boolean enabled = true;

    private WebBundle() {}

    static WebResourceResponse serve(Context context, Instance inst,
                                     WebResourceRequest request) {
        WebResourceResponse api = ApiCache.serve(context, request);
        if (api != null) return api;
        if (!enabled || request == null
                || !"GET".equalsIgnoreCase(request.getMethod())) {
            return null;
        }
        Uri u = request.getUrl();
        if (!Instance.sameOrigin(context, u)) return null;
        String path = u.getPath();
        if (path == null || path.isEmpty() || "/".equals(path)) {
            path = "/index.html";
        }
        if (path.contains("..")) return null;
        for (String p : NETWORK) {
            if (path.startsWith(p)) return null;
        }
        InputStream in;
        try {
            in = context.getAssets().open("web" + path);
        } catch (IOException e) {
            return null;            /* not a bundled file: the network has it */
        }
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-cache");
        if (path.endsWith(".html") && !inst.csp.isEmpty()) {
            headers.put("Content-Security-Policy", inst.csp);
        }
        return new WebResourceResponse(mime(path), "utf-8", 200, "OK",
                headers, in);
    }

    static String mime(String path) {
        String p = path.toLowerCase();
        if (p.endsWith(".html")) return "text/html";
        if (p.endsWith(".js")) return "text/javascript";
        if (p.endsWith(".css")) return "text/css";
        if (p.endsWith(".json") || p.endsWith(".webmanifest")) return "application/json";
        if (p.endsWith(".svg")) return "image/svg+xml";
        if (p.endsWith(".png")) return "image/png";
        if (p.endsWith(".ico")) return "image/x-icon";
        if (p.endsWith(".woff2")) return "font/woff2";
        return "application/octet-stream";
    }
}
