package org.troubadour.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Turns new Feed rows into Android notifications, with no push service:
 * every 15 minutes (the shortest period Android allows) a job asks the
 * server the person connected to what became visible since the last look
 * (GET /api/notifications). Nothing goes through Google or GitHub.
 *
 * The job has no WebView, so the activity hands it the session cookie on
 * every pause. When the session has ended the job says so once, instead of
 * going silent.
 */
final class Notify {
    static final String PREFS = "notify";
    static final String COOKIE = "cookie";
    private static final String SINCE = "since";
    private static final String TOLD_SIGNIN = "told_signin";
    private static final String TAG = "TBNotify";
    private static final String CHANNEL = "feed";
    private static final int JOB_ID = 4201;
    private static final long PERIOD_MS = 15 * 60 * 1000L;
    /** More new rows than this become one summary notification. */
    private static final int MAX_SINGLE = 4;

    private Notify() {}

    static void schedule(Context c) {
        JobScheduler js = c.getSystemService(JobScheduler.class);
        if (js == null || js.getPendingJob(JOB_ID) != null) return;
        js.schedule(new JobInfo.Builder(JOB_ID,
                new ComponentName(c, NotifyJob.class))
                .setPeriodic(PERIOD_MS)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build());
    }

    /** A new server, or none: its first check is a first look. */
    static void forget(Context c) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply();
    }

    static void check(Context c) {
        String server = Instance.server(c);
        if (server == null) {
            Log.i(TAG, "check: no server chosen yet");
            return;
        }
        SharedPreferences p = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String cookie = p.getString(COOKIE, null);
        if (cookie == null) {
            Log.i(TAG, "check: no session saved yet (the app saves it when it is paused)");
            return;
        }
        double since = Double.longBitsToDouble(p.getLong(SINCE, 0L));
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(server
                    + "/api/notifications?since=" + since).openConnection();
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(15000);
            conn.setRequestProperty("Cookie", cookie);
            int code = conn.getResponseCode();
            Log.i(TAG, "check: " + server + " answered " + code + " (since " + since + ")");
            if (code == 401) {
                if (!p.getBoolean(TOLD_SIGNIN, false)) {
                    post(c, 1, c.getString(R.string.signin_title),
                            c.getString(R.string.signin_body), "chat");
                    p.edit().putBoolean(TOLD_SIGNIN, true).apply();
                }
                return;
            }
            if (code != 200) return;
            JSONObject d;
            try (InputStream in = conn.getInputStream()) {
                d = new JSONObject(Instance.readAll(in));
            }
            p.edit().putLong(SINCE, Double.doubleToLongBits(d.getDouble("now")))
                    .putBoolean(TOLD_SIGNIN, false).apply();
            JSONArray items = d.getJSONArray("items");
            Log.i(TAG, "check: " + items.length() + " new, app in front: " + MainActivity.foreground);
            if (items.length() == 0 || MainActivity.foreground) return;
            if (items.length() > MAX_SINGLE) {
                post(c, 2, c.getString(R.string.more_title, items.length()),
                        c.getString(R.string.more_body), "chat");
                return;
            }
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.getJSONObject(i);
                /* the server says where it goes: a post is in the Feed, an
                   approval in Approvals, any other notice in its chat */
                post(c, 100 + it.getInt("id"), it.getString("title"),
                        it.optString("body", ""), it.optString("view", "chat"));
            }
        } catch (Exception e) {
            /* offline or the server is down: the next run tries again */
            Log.i(TAG, "check failed: " + e);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static void post(Context c, int id, String title, String body,
                             String view) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) return;
        if (nm.getNotificationChannel(CHANNEL) == null) {
            NotificationChannel ch = new NotificationChannel(CHANNEL,
                    c.getString(R.string.channel_feed),
                    NotificationManager.IMPORTANCE_DEFAULT);
            ch.setDescription(c.getString(R.string.channel_feed_desc));
            nm.createNotificationChannel(ch);
        }
        Intent open = new Intent(c, MainActivity.class)
                .putExtra("view", view)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pi = PendingIntent.getActivity(c, id, open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        nm.notify(id, new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(new Notification.BigTextStyle().bigText(body))
                .setAutoCancel(true)
                .setContentIntent(pi)
                .build());
    }
}
