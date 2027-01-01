package org.troubadour.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.RemoteInput;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Turns new Feed/notice rows into Android notifications, with no push service:
 * every 15 minutes (the shortest period Android allows) a job asks the
 * server the person connected to what became visible since the last look
 * (GET /api/notifications). Nothing goes through Google or GitHub.
 *
 * Notifications are routed onto native Android NotificationChannels matching
 * the server's canonical categories (#40), and local preference mirroring
 * provides defense-in-depth alongside server-side pre-dispatch filtering.
 *
 * The job has no WebView, so the activity hands it the session cookie on
 * every pause. When the session has ended the job says so once, instead of
 * going silent.
 */
final class Notify {
    static final String PREFS = "notify";
    static final String COOKIE = "cookie";
    private static final String AFTER_ID = "after_id";
    private static final String SINCE = "since";
    private static final String TOLD_SIGNIN = "told_signin";
    private static final String PREFS_JSON = "prefs_json";
    private static final String TAG = "TBNotify";
    static final String CH_CHAT_REPLY = "tb_chat_reply";
    static final String CH_PROJECT_UPDATES = "tb_project_updates";
    static final String CH_PROJECT_COMPLETE = "tb_project_complete";
    static final String CH_APPROVALS = "tb_approvals";
    static final String CH_FAILURES = "tb_failures";
    static final String CH_SCHEDULED_UPDATES = "tb_scheduled_updates";
    static final String CH_FEED_ITEMS = "tb_feed_items";
    private static final int JOB_ID = 4201;
    private static final int NOTIFY_ROW_ID = 100;
    private static final long PERIOD_MS = 15 * 60 * 1000L;
    /** More new ordinary rows than this are bundled under a group summary while still posting every item. */
    private static final int MAX_SINGLE = 4;

    private Notify() {}

    /** Register all canonical Android NotificationChannels (idempotent). */
    static void ensureChannels(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) return;
        createChannel(nm, CH_CHAT_REPLY, c.getString(R.string.channel_chat_reply),
                c.getString(R.string.channel_chat_reply_desc),
                NotificationManager.IMPORTANCE_DEFAULT);
        createChannel(nm, CH_PROJECT_UPDATES, c.getString(R.string.channel_project_updates),
                c.getString(R.string.channel_project_updates_desc),
                NotificationManager.IMPORTANCE_DEFAULT);
        createChannel(nm, CH_PROJECT_COMPLETE, c.getString(R.string.channel_project_complete),
                c.getString(R.string.channel_project_complete_desc),
                NotificationManager.IMPORTANCE_DEFAULT);
        createChannel(nm, CH_APPROVALS, c.getString(R.string.channel_approvals),
                c.getString(R.string.channel_approvals_desc),
                NotificationManager.IMPORTANCE_HIGH);
        createChannel(nm, CH_FAILURES, c.getString(R.string.channel_failures),
                c.getString(R.string.channel_failures_desc),
                NotificationManager.IMPORTANCE_HIGH);
        createChannel(nm, CH_SCHEDULED_UPDATES, c.getString(R.string.channel_scheduled_updates),
                c.getString(R.string.channel_scheduled_updates_desc),
                NotificationManager.IMPORTANCE_DEFAULT);
        createChannel(nm, CH_FEED_ITEMS, c.getString(R.string.channel_feed_items),
                c.getString(R.string.channel_feed_items_desc),
                NotificationManager.IMPORTANCE_DEFAULT);
    }

    private static void createChannel(NotificationManager nm, String id,
                                      String name, String desc, int importance) {
        NotificationChannel ch = new NotificationChannel(id, name, importance);
        ch.setDescription(desc);
        nm.createNotificationChannel(ch);
    }

    /** Mirror the user's notification preferences locally for background enforcement. */
    static void savePrefs(Context c, String json) {
        if (json == null || json.isEmpty()) return;
        try {
            new JSONObject(json);
            c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                    .edit().putString(PREFS_JSON, json).apply();
        } catch (Exception ignored) {
            /* ignore malformed payloads */
        }
    }

    private static boolean isAllowedLocally(SharedPreferences p, String category) {
        String raw = p.getString(PREFS_JSON, null);
        if (raw == null || raw.isEmpty()) return true;
        try {
            JSONObject obj = new JSONObject(raw);
            if (!obj.optBoolean("enabled", true)) return false;
            JSONObject cats = obj.optJSONObject("categories");
            if (cats != null && category != null && !category.isEmpty() && cats.has(category)) {
                return cats.optBoolean(category, true);
            }
            return true;
        } catch (Exception ignored) {
            return true;
        }
    }

    private static String normalizeChannel(String channelId) {
        if (CH_CHAT_REPLY.equals(channelId)
                || CH_PROJECT_UPDATES.equals(channelId)
                || CH_PROJECT_COMPLETE.equals(channelId)
                || CH_APPROVALS.equals(channelId)
                || CH_FAILURES.equals(channelId)
                || CH_SCHEDULED_UPDATES.equals(channelId)
                || CH_FEED_ITEMS.equals(channelId)) {
            return channelId;
        }
        return CH_FEED_ITEMS;
    }

    static void schedule(Context c) {
        ensureChannels(c);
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

    static synchronized void check(Context c, NotificationPoll poll) {
        if (poll.stopped()) return;
        ensureChannels(c);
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
        poll.drain(() -> checkPage(c, server, cookie, p, poll));
    }

    private static boolean checkPage(Context c, String server, String cookie, SharedPreferences p,
                                     NotificationPoll poll) {
        if (!server.equals(Instance.server(c)) || !cookie.equals(p.getString(COOKIE, null))) return false;
        double since = Double.longBitsToDouble(p.getLong(SINCE, 0L));
        long afterId = p.getLong(AFTER_ID, 0L);
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(server
                    + "/api/notifications?since=" + since + "&after_id=" + afterId).openConnection();
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(15000);
            conn.setRequestProperty("Cookie", cookie);
            int code = conn.getResponseCode();
            if (poll.stopped()) return false;
            Log.i(TAG, "check: " + server + " answered " + code + " (since " + since + ")");
            if (code == 401) {
                if (!p.getBoolean(TOLD_SIGNIN, false) && isAllowedLocally(p, "failures")) {
                    post(c, 1, c.getString(R.string.signin_title),
                            c.getString(R.string.signin_body), "chat", CH_FAILURES);
                    p.edit().putBoolean(TOLD_SIGNIN, true).apply();
                }
                return false;
            }
            if (code != 200) return false;
            JSONObject d;
            try (InputStream in = conn.getInputStream()) {
                d = new JSONObject(Instance.readAll(in));
            }
            if (!server.equals(Instance.server(c)) || !cookie.equals(p.getString(COOKIE, null))) return false;
            if (poll.stopped()) return false;
            boolean more = d.optBoolean("more", false);
            double next = more ? d.getDouble("next_since") : d.getDouble("now");
            long nextId = more ? d.getLong("after_id") : 0;
            if (more && !(next > since || (next == since && nextId > afterId))) {
                throw new IllegalStateException("notification cursor did not advance");
            }
            if (!d.optBoolean("muted", false)) deliver(c, p, d);
            if (!server.equals(Instance.server(c)) || !cookie.equals(p.getString(COOKIE, null))) return false;
            boolean saved = p.edit().putLong(SINCE, Double.doubleToLongBits(next))
                    .putLong(AFTER_ID, nextId).putBoolean(TOLD_SIGNIN, false).commit();
            return saved && more;
        } catch (Exception e) {
            /* offline or the server is down: the next run tries again */
            Log.i(TAG, "check failed: " + e);
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static void deliver(Context c, SharedPreferences p, JSONObject d) throws Exception {
        JSONArray rawItems = d.getJSONArray("items");
        List<JSONObject> items = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < rawItems.length(); i++) {
            JSONObject it = rawItems.getJSONObject(i);
            String cat = it.optString("category", "");
            if (!isAllowedLocally(p, cat)) continue;
            String target = it.optString("target", "");
            if (target.isEmpty()) target = it.optString("view", "chat");
            String key = cat + "\0" + it.optString("title", "") + "\0" + target;
            if (!"chat_reply".equals(cat) && !it.isNull("ref_id")) {
                key += "\0ref:" + it.optLong("ref_id");
            }
            if (!seen.add(key)) continue;
            // The server already filtered read replies using this chat's
            // acknowledged sequence. A foreground app may show another chat.
            String destination = target;
            long rowId = it.getLong("id");
            NotificationPoll.dispatch(cat, target, MainActivity.foreground,
                    () -> postRow(c, rowId, it.getString("title"),
                            it.optString("body", ""), destination, CH_CHAT_REPLY,
                            null, it.optLong("chat_id", 0)),
                    () -> items.add(it));
        }
        Log.i(TAG, "check: " + items.size() + " new, app in front: " + MainActivity.foreground);
        NotificationPoll.deliverOrdinary(items, MAX_SINGLE, (it, grouped) -> {
            String target = it.optString("target", "");
            if (target.isEmpty()) target = it.optString("view", "chat");
            String channelId = normalizeChannel(it.optString("channel_id", CH_FEED_ITEMS));
            postRow(c, it.getLong("id"), it.getString("title"),
                    it.optString("body", ""), target, channelId,
                    grouped ? NotificationPoll.GROUP_ORDINARY : null,
                    it.optLong("chat_id", 0));
        }, () -> {
            String summaryTarget = "chat";
            String firstView = items.get(0).optString("view", "chat");
            String firstChannel = normalizeChannel(
                    items.get(0).optString("channel_id", CH_FEED_ITEMS));
            boolean sameView = true;
            boolean sameChannel = true;
            for (int i = 1; i < items.size(); i++) {
                JSONObject it = items.get(i);
                if (!firstView.equals(it.optString("view", "chat"))) sameView = false;
                if (!firstChannel.equals(normalizeChannel(
                        it.optString("channel_id", CH_FEED_ITEMS)))) sameChannel = false;
            }
            if (sameView && !firstView.isEmpty()) summaryTarget = firstView;
            String summaryChannel = sameChannel ? firstChannel : CH_FEED_ITEMS;
            post(c, null, 2, null, c.getString(R.string.more_title, items.size()),
                    c.getString(R.string.more_body), summaryTarget, summaryChannel,
                    NotificationPoll.GROUP_ORDINARY, 0, true, 0);
        });
    }

    private static void postRow(Context c, long rowId, String title, String body,
                                String view, String channelId, String groupKey, long chatId) {
        post(c, NotificationPoll.rowTag(rowId), NOTIFY_ROW_ID,
                NotificationPoll.rowIntentUri(rowId),
                title, body, view, channelId, groupKey, chatId, false, rowId);
    }

    private static void post(Context c, int id, String title, String body,
                             String view, String channelId) {
        post(c, null, id, null, title, body, view, channelId, null, 0, false, 0);
    }

    private static void post(Context c, String tag, int id, String intentUri,
                             String title, String body, String view, String channelId,
                             String groupKey, long chatId, boolean groupSummary, long rowId) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) throw new IllegalStateException("Notification service unavailable");
        ensureChannels(c);
        String ch = normalizeChannel(channelId);
        Intent open = new Intent(c, MainActivity.class)
                .putExtra("view", view)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (intentUri != null) {
            open.setData(Uri.parse(intentUri));
        }
        PendingIntent pi = PendingIntent.getActivity(c, id, open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder builder = new Notification.Builder(c, ch)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(new Notification.BigTextStyle().bigText(body))
                .setOnlyAlertOnce(true)
                .setAutoCancel(true)
                .setContentIntent(pi);
        if (groupKey != null) {
            builder.setGroup(groupKey);
            if (groupSummary) builder.setGroupSummary(true);
        }
        if (CH_CHAT_REPLY.equals(ch) && chatId > 0) {
            RemoteInput replyInput = new RemoteInput.Builder(NotifyActionReceiver.KEY_REMOTE_INPUT)
                    .setLabel(c.getString(R.string.notify_reply_hint))
                    .build();
            Intent replyIntent = new Intent(c, NotifyActionReceiver.class)
                    .setAction(NotifyActionReceiver.ACTION_REPLY)
                    .putExtra(NotifyActionReceiver.KEY_CHAT_ID, chatId)
                    .putExtra(NotifyActionReceiver.KEY_TAG, tag)
                    .putExtra(NotifyActionReceiver.KEY_ID, id);
            PendingIntent replyPi = PendingIntent.getBroadcast(c, (int) (chatId * 31L + rowId),
                    replyIntent, PendingIntent.FLAG_MUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            builder.addAction(new Notification.Action.Builder(null,
                    c.getString(R.string.notify_reply), replyPi).addRemoteInput(replyInput).build());
            Intent readIntent = new Intent(c, NotifyActionReceiver.class)
                    .setAction(NotifyActionReceiver.ACTION_MARK_READ)
                    .putExtra(NotifyActionReceiver.KEY_CHAT_ID, chatId)
                    .putExtra(NotifyActionReceiver.KEY_TAG, tag)
                    .putExtra(NotifyActionReceiver.KEY_ID, id);
            PendingIntent readPi = PendingIntent.getBroadcast(c, (int) (chatId * 31L + rowId + 1),
                    readIntent, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            builder.addAction(new Notification.Action.Builder(null,
                    c.getString(R.string.notify_mark_read), readPi).build());
        }
        if (tag != null) {
            nm.notify(tag, id, builder.build());
        } else {
            nm.notify(id, builder.build());
        }
    }
}
