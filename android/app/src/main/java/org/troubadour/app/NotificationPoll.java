package org.troubadour.app;

import java.util.List;
import java.util.function.BooleanSupplier;

/** One invocation of the notification job. Cancellation is never reset. */
final class NotificationPoll {
    static final String GROUP_ORDINARY = "tb_ordinary";

    private volatile boolean stopped;

    void cancel() { stopped = true; }
    boolean stopped() { return stopped; }

    interface Action { void run() throws Exception; }

    interface ItemPoster<T> { void post(T item, boolean grouped) throws Exception; }

    /** Overflow-safe NotificationManager tag for any 64-bit SQLite row id. */
    static String rowTag(long rowId) {
        return "row:" + rowId;
    }

    /** Unique Intent data URI keeping PendingIntents distinct across 64-bit row ids. */
    static String rowIntentUri(long rowId) {
        return "troubadour://notify/row/" + rowId;
    }

    static void dispatch(String category, String target, boolean foreground,
                         Action postReply, Action queueOrdinary) throws Exception {
        if ("chat_reply".equals(category) && target.matches("chat/[0-9]+/[0-9]+")) {
            postReply.run();
        } else if (!foreground) {
            queueOrdinary.run();
        }
    }

    /**
     * Post every ordinary notification individually so no alert is dropped when
     * a batch exceeds {@code groupThreshold}; when it does, group the alerts
     * and also post an Android group summary notification.
     */
    static <T> void deliverOrdinary(List<T> items, int groupThreshold,
                                    ItemPoster<T> postItem, Action postSummary) throws Exception {
        if (items.isEmpty()) return;
        boolean grouped = items.size() > groupThreshold;
        for (T item : items) {
            postItem.post(item, grouped);
        }
        if (grouped) {
            postSummary.run();
        }
    }

    void drain(BooleanSupplier deliverPage) {
        while (!stopped && deliverPage.getAsBoolean()) {
            // Each successful page has committed its cursor before returning.
        }
    }
}
