package org.troubadour.app;

/** Standalone JVM checks using the same polling loop as the Android job. */
public class NotificationPollTest {
    public static void main(String[] args) {
        int[] cursor = {0};
        NotificationPoll first = new NotificationPoll();
        first.drain(() -> {
            cursor[0]++;
            first.cancel();
            return true;
        });
        if (cursor[0] != 1) throw new AssertionError("read after cancellation");
        first.drain(() -> { throw new AssertionError("restarted a cancelled poll"); });
        new NotificationPoll().drain(() -> ++cursor[0] < 4);
        if (cursor[0] != 4) throw new AssertionError("did not finish remaining pages");
        System.out.println("PASS cancellation between pages and fresh continuation");
    }
}
