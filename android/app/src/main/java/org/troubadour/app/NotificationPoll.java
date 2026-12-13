package org.troubadour.app;

import java.util.function.BooleanSupplier;

/** One invocation of the notification job. Cancellation is never reset. */
final class NotificationPoll {
    private volatile boolean stopped;

    void cancel() { stopped = true; }
    boolean stopped() { return stopped; }

    void drain(BooleanSupplier deliverPage) {
        while (!stopped && deliverPage.getAsBoolean()) {
            // Each successful page has committed its cursor before returning.
        }
    }
}
