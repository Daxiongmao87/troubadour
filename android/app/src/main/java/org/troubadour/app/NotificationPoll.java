package org.troubadour.app;

import java.util.function.BooleanSupplier;

/** One invocation of the notification job. Cancellation is never reset. */
final class NotificationPoll {
    private volatile boolean stopped;

    void cancel() { stopped = true; }
    boolean stopped() { return stopped; }

    interface Action { void run() throws Exception; }

    static void dispatch(String category, String target, boolean foreground,
                         Action postReply, Action queueOrdinary) throws Exception {
        if ("chat_reply".equals(category) && target.matches("chat/[0-9]+/[0-9]+")) {
            postReply.run();
        } else if (!foreground) {
            queueOrdinary.run();
        }
    }

    void drain(BooleanSupplier deliverPage) {
        while (!stopped && deliverPage.getAsBoolean()) {
            // Each successful page has committed its cursor before returning.
        }
    }
}
