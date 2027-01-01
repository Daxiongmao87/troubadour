package org.troubadour.app;

import android.app.NotificationManager;
import android.app.RemoteInput;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.util.Log;

import org.json.JSONObject;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Handles the Reply and Mark as read actions on chat-reply notifications.
 * Runs without opening the app: reads the session cookie the activity
 * hands off on pause, then POSTs to the same HTTP endpoints the web UI
 * uses. Cancels the notification once the action lands.
 */
public class NotifyActionReceiver extends BroadcastReceiver {
    public static final String ACTION_REPLY = "org.troubadour.app.NOTIFY_REPLY";
    public static final String ACTION_MARK_READ = "org.troubadour.app.NOTIFY_MARK_READ";
    public static final String KEY_CHAT_ID = "chat_id";
    public static final String KEY_TAG = "tag";
    public static final String KEY_ID = "id";
    public static final String KEY_REMOTE_INPUT = "reply_text";
    private static final String TAG = "TBNotifyAction";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null) return;
        long chatId = intent.getLongExtra(KEY_CHAT_ID, 0);
        if (chatId <= 0) return;
        String action = intent.getAction();
        if (!ACTION_REPLY.equals(action) && !ACTION_MARK_READ.equals(action)) return;
        String text = null;
        if (ACTION_REPLY.equals(action)) {
            Bundle remote = RemoteInput.getResultsFromIntent(intent);
            if (remote != null) {
                CharSequence v = remote.getCharSequence(KEY_REMOTE_INPUT);
                if (v != null) text = v.toString().trim();
            }
            if (text == null || text.isEmpty()) return;
        }
        String tag = intent.getStringExtra(KEY_TAG);
        int id = intent.getIntExtra(KEY_ID, 100);
        final String replyText = text;
        final PendingResult pending = goAsync();
        Thread worker = new Thread(() -> {
            try {
                SharedPreferences p = context.getSharedPreferences(Notify.PREFS, Context.MODE_PRIVATE);
                String cookie = p.getString(Notify.COOKIE, null);
                String server = Instance.server(context);
                if (cookie == null || server == null) return;
                if (ACTION_REPLY.equals(action)) {
                    JSONObject body = new JSONObject();
                    body.put("text", replyText);
                    post(context, server, cookie, "/api/chats/" + chatId + "/messages", body.toString());
                } else {
                    post(context, server, cookie, "/api/chats/" + chatId + "/read", "{}");
                }
                NotificationManager nm = context.getSystemService(NotificationManager.class);
                if (nm != null) nm.cancel(tag, id);
            } catch (Exception e) {
                Log.i(TAG, "action failed: " + e);
            } finally {
                pending.finish();
            }
        }, "tb-notify-action");
        worker.start();
    }

    private static void post(Context context, String server, String cookie, String path, String json) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(server + path).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(15000);
        conn.setRequestMethod("POST");
        conn.setRequestProperty("Cookie", cookie);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setDoOutput(true);
        try (OutputStream out = conn.getOutputStream()) {
            out.write(json.getBytes(StandardCharsets.UTF_8));
        }
        int code = conn.getResponseCode();
        try (InputStream in = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream()) {
            // minSdk is 26: drain with a buffer loop, not InputStream.readAllBytes().
            if (in != null) {
                byte[] buf = new byte[4096];
                while (in.read(buf) != -1) {
                    // discard: the response body carries nothing the action needs
                }
            }
        } finally {
            conn.disconnect();
        }
        if (code < 200 || code >= 300) throw new IllegalStateException(path + " answered " + code);
    }
}
