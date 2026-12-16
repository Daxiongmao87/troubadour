package org.troubadour.app;

import android.content.Context;
import android.net.Uri;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The app's own copy of what the server last answered, so the app works on a
 * bad connection on http and https alike (docs/personas.md, "The Android
 * app", decision 3; J13 V07, V08).
 *
 * The web UI's service worker (web/sw.js) does this in a browser, but a
 * browser runs service workers only on https, and many self-hosted servers
 * are reached at a plain-http LAN or VPN address. So the shell does the same
 * thing natively, with the same rules:
 *
 * - every same-origin GET to /api/ goes to the network first; a 2xx answer
 *   is kept (one file per URL, per server);
 * - when a copy exists and the network has not answered within a few
 *   seconds, or failed, the copy is served with X-TB-Offline: 1, which the
 *   UI turns into "offline — showing what was saved";
 * - with no copy, the network gets its normal time; a failure becomes a 504
 *   whose message the UI already shows as "can't reach the server";
 * - a 401, or a POST to /api/logout, drops the whole copy: it is one
 *   account's data.
 *
 * Cookies: the WebView does not hand its cookies to an intercepted request
 * and does not see the response's, so both are carried across here.
 */
final class ApiCache {
    private static final int FAST_MS = 4000;
    private static final int SLOW_MS = 30000;
    /**
     * When the server last failed to answer a request that had a saved copy.
     * For a short while after that, saved copies are served at once: the page
     * makes several API calls in a row at startup (who am I, my chats, the
     * Feed, ...) and, with each waiting out its own timeout, saved data took
     * ~16 s to appear on an unreachable server. One failure now tells the
     * rest. Reset by any success; the window is short so a server that comes
     * back is noticed.
     */
    private static volatile long downUntil = 0;
    private static final long DOWN_MS = 8000;
    private static final String TAG = "TBCache";
    /** Live or polled endpoints a saved copy would only mislead. */
    private static final String[] SKIP = {"/api/notifications", "/api/android",
            "/api/system/updates", "/api/extensions/"};

    private ApiCache() {}

    static WebResourceResponse serve(Context c, WebResourceRequest request) {
        Uri u = request.getUrl();
        if (!Instance.sameOrigin(c, u) || u.getPath() == null
                || !u.getPath().startsWith("/api/")) {
            return null;
        }
        String method = request.getMethod();
        if ("POST".equalsIgnoreCase(method) && "/api/logout".equals(u.getPath())) {
            forget(c);
            return null;
        }
        if (!"GET".equalsIgnoreCase(method)) return null;
        for (String s : SKIP) {
            if (u.getPath().startsWith(s)) return null;
        }
        Map<String, String> reqHeaders = request.getRequestHeaders();
        if (reqHeaders != null && reqHeaders.containsKey("Range")) return null;

        File file = fileFor(c, u.toString());
        boolean saved = file.isFile();
        if (saved && System.currentTimeMillis() < downUntil) {
            WebResourceResponse quick = readSaved(file);
            if (quick != null) {
                Log.i(TAG, u.getPath() + ": server known down, served the saved copy");
                return quick;
            }
        }
        long t0 = System.currentTimeMillis();
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(u.toString()).openConnection();
            conn.setConnectTimeout(saved ? FAST_MS : SLOW_MS);
            conn.setReadTimeout(saved ? FAST_MS : SLOW_MS);
            if (reqHeaders != null) {
                for (Map.Entry<String, String> h : reqHeaders.entrySet()) {
                    String k = h.getKey().toLowerCase();
                    /* transport headers are this client's own business: a
                       copied Accept-Encoding would hand the page gzip bytes */
                    if (k.equals("accept-encoding") || k.equals("cookie")
                            || k.equals("host") || k.equals("connection")
                            || k.equals("content-length")) continue;
                    conn.setRequestProperty(h.getKey(), h.getValue());
                }
            }
            String cookie = CookieManager.getInstance().getCookie(u.toString());
            if (cookie != null) conn.setRequestProperty("Cookie", cookie);
            int code = conn.getResponseCode();
            List<String> setCookies = conn.getHeaderFields().get("Set-Cookie");
            if (setCookies != null) {
                for (String sc : setCookies) {
                    CookieManager.getInstance().setCookie(u.toString(), sc);
                }
            }
            InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            byte[] body = in == null ? new byte[0] : readBytes(in);
            String type = conn.getContentType() == null
                    ? "application/json" : conn.getContentType();
            downUntil = 0;
            if (code == 401) forget(c);
            if (code >= 200 && code < 300) write(file, type, body);
            return response(code, conn.getResponseMessage(), type, body, false);
        } catch (IOException e) {
            if (saved) {
                downUntil = System.currentTimeMillis() + DOWN_MS;
                Log.i(TAG, u.getPath() + ": network failed after "
                        + (System.currentTimeMillis() - t0) + " ms, served the saved copy");
                WebResourceResponse r = readSaved(file);
                if (r != null) return r;
            }
            byte[] body = "{\"detail\":\"can't reach the server - check your connection\"}"
                    .getBytes(StandardCharsets.UTF_8);
            return response(504, "Gateway Timeout", "application/json", body, false);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** Drop every saved answer (sign-out, an ended session, a new server). */
    static void forget(Context c) {
        File dir = new File(c.getFilesDir(), "apicache");
        File[] servers = dir.listFiles();
        if (servers == null) return;
        for (File s : servers) {
            File[] files = s.listFiles();
            if (files != null) for (File f : files) f.delete();
            s.delete();
        }
    }

    private static WebResourceResponse response(int code, String reason, String type,
                                                byte[] body, boolean offline) {
        String mime = type;
        String charset = "utf-8";
        int semi = type.indexOf(';');
        if (semi >= 0) {
            mime = type.substring(0, semi).trim();
            int cs = type.toLowerCase().indexOf("charset=");
            if (cs >= 0) charset = type.substring(cs + 8).trim();
        }
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-store");
        if (offline) headers.put("X-TB-Offline", "1");
        return new WebResourceResponse(mime, charset, code,
                reason == null || reason.isEmpty() ? "OK" : reason, headers,
                new ByteArrayInputStream(body));
    }

    /** One directory per server, one file per URL: content type, newline, body. */
    private static File fileFor(Context c, String url) {
        String server = Instance.server(c);
        File dir = new File(new File(c.getFilesDir(), "apicache"), hash(server == null ? "" : server));
        dir.mkdirs();
        return new File(dir, hash(url));
    }

    private static void write(File f, String type, byte[] body) {
        File tmp = new File(f.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write((type + "\n").getBytes(StandardCharsets.UTF_8));
            out.write(body);
        } catch (IOException e) {
            tmp.delete();
            return;
        }
        tmp.renameTo(f);
    }

    private static WebResourceResponse readSaved(File f) {
        try (FileInputStream in = new FileInputStream(f)) {
            byte[] all = readBytes(in);
            int nl = 0;
            while (nl < all.length && all[nl] != '\n') nl++;
            if (nl >= all.length) return null;
            String type = new String(all, 0, nl, StandardCharsets.UTF_8);
            byte[] body = new byte[all.length - nl - 1];
            System.arraycopy(all, nl + 1, body, 0, body.length);
            return response(200, "OK", type, body, true);
        } catch (IOException e) {
            return null;
        }
    }

    private static byte[] readBytes(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        return out.toByteArray();
    }

    private static String hash(String s) {
        try {
            byte[] d = MessageDigest.getInstance("SHA-256")
                    .digest(s.getBytes(StandardCharsets.UTF_8));
            StringBuilder b = new StringBuilder();
            for (int i = 0; i < 16; i++) b.append(String.format("%02x", d[i]));
            return b.toString();
        } catch (Exception e) {
            return Integer.toHexString(s.hashCode());
        }
    }
}
