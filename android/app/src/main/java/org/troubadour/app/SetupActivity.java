package org.troubadour.app;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

import javax.net.ssl.SSLException;

/**
 * First run, "Change server", and an address handed over by a server's page
 * (troubadour://connect?server=...). docs/journeys/J13-android-app.json,
 * V01-V04, V15, V16.
 *
 * The person enters the address they open Troubadour at in a browser. It is
 * checked before it is kept: something must answer, and it must be a
 * Troubadour server (GET /api/android names its web build). Each way that can
 * fail is said in words, naming the address. A plain-http address is allowed
 * (LAN and VPN servers often have no certificate) after one warning. Nothing
 * is stored until the person connects.
 */
public class SetupActivity extends Activity {
    private static final int TIMEOUT_MS = 8000;

    private EditText address;
    private TextView message;
    private Button connect;
    private View httpChoice;
    private String pending;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.setup);
        address = findViewById(R.id.address);
        message = findViewById(R.id.message);
        connect = findViewById(R.id.connect);
        httpChoice = findViewById(R.id.http_choice);

        String start = handedAddress(getIntent());
        if (start == null) start = Instance.server(this);
        if (start != null) address.setText(start);

        // TalkBack can interrupt the live region when focus returns to the editor.
        // Include the error on the focused node, without marking the HTTP warning invalid.
        address.setAccessibilityDelegate(new View.AccessibilityDelegate() {
            @Override
            public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                super.onInitializeAccessibilityNodeInfo(host, info);
                if (pending == null && message.length() > 0) {
                    info.setContentInvalid(true);
                    info.setError(message.getText());
                }
            }
        });

        connect.setOnClickListener(v -> check());
        address.setOnEditorActionListener((v, action, e) -> {
            if (action == EditorInfo.IME_ACTION_GO) {
                check();
                return true;
            }
            return false;
        });
        findViewById(R.id.http_back).setOnClickListener(v -> {
            pending = null;
            httpChoice.setVisibility(View.GONE);
            connect.setVisibility(View.VISIBLE);
            say("");
            address.requestFocus();
        });
        findViewById(R.id.http_use).setOnClickListener(v -> keep(pending));
        address.requestFocus();
    }

    /** The address a server's page handed over, if this launch came from one. */
    static String handedAddress(Intent intent) {
        Uri data = intent == null ? null : intent.getData();
        if (data == null || !"troubadour".equals(data.getScheme())) return null;
        return data.getQueryParameter("server");
    }

    /**
     * What the person typed, reduced to an origin (scheme://host[:port]), or
     * null when it is not a web address. A bare host gets https://, the
     * common case for a server with a name.
     */
    static String origin(String typed) {
        String t = typed == null ? "" : typed.trim();
        if (t.isEmpty() || t.contains(" ")) return null;
        if (!t.contains("://")) t = "https://" + t;
        Uri u = Uri.parse(t);
        String scheme = u.getScheme();
        String host = u.getHost();
        if (scheme == null || host == null || host.isEmpty()) return null;
        scheme = scheme.toLowerCase();
        if (!scheme.equals("https") && !scheme.equals("http")) return null;
        String port = u.getPort() == -1 ? "" : ":" + u.getPort();
        return scheme + "://" + host.toLowerCase() + port;
    }

    private void check() {
        String o = origin(address.getText().toString());
        if (o == null) {
            say(getString(R.string.err_not_address));
            address.requestFocus();
            return;
        }
        address.setText(o);
        connect.setEnabled(false);
        connect.setText(R.string.setup_checking);
        say("");
        new Thread(() -> {
            String[] result = probe(o);
            String found = result[0];
            String error = result[1];
            runOnUiThread(() -> {
                connect.setEnabled(true);
                connect.setText(R.string.setup_connect);
                if (error != null) {
                    say(error);
                    address.requestFocus();
                    return;
                }
                address.setText(found);
                if (found.startsWith("http://")) {
                    pending = found;
                    say(getString(R.string.warn_http, found));
                    connect.setVisibility(View.GONE);
                    httpChoice.setVisibility(View.VISIBLE);
                    findViewById(R.id.http_back).requestFocus();
                } else {
                    keep(found);
                }
            });
        }, "tb-setup-check").start();
    }

    /**
     * {origin a Troubadour server answers at, null} or {null, what to say}.
     * An http address that redirects to https on the same host is followed
     * once, so the stored address is the encrypted one.
     */
    private String[] probe(String o) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(o + "/api/android").openConnection();
            c.setConnectTimeout(TIMEOUT_MS);
            c.setReadTimeout(TIMEOUT_MS);
            c.setInstanceFollowRedirects(false);
            int code = c.getResponseCode();
            if (code >= 300 && code < 400 && o.startsWith("http://")) {
                String to = origin(c.getHeaderField("Location"));
                if (to != null && to.startsWith("https://")
                        && Uri.parse(to).getHost().equals(Uri.parse(o).getHost())) {
                    c.disconnect();
                    c = null;
                    return probe(to);
                }
            }
            if (code != 200) return new String[] {null, getString(R.string.err_not_troubadour, o)};
            try (InputStream in = c.getInputStream()) {
                JSONObject j = new JSONObject(Instance.readAll(in));
                if (!j.has("web_build")) {
                    return new String[] {null, getString(R.string.err_not_troubadour, o)};
                }
            }
            return new String[] {o, null};
        } catch (SSLException e) {
            return new String[] {null, getString(R.string.err_tls, o)};
        } catch (IOException e) {
            return new String[] {null, getString(R.string.err_no_answer, o)};
        } catch (Exception e) {
            return new String[] {null, getString(R.string.err_not_troubadour, o)};
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private void keep(String o) {
        if (o == null) return;
        Instance.setServer(this, o);
        startActivity(new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
        finish();
    }

    /** Keep the visible message in a polite live region. */
    private void say(String text) {
        message.setText(text);
    }
}
