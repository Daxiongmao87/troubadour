package org.troubadour.app;

/** Standalone JVM checks using the same polling loop as the Android job. */
public class NotificationPollTest {
    public static void main(String[] args) throws Exception {
        StringBuilder events = new StringBuilder();
        NotificationPoll.Action post = () -> events.append("reply ");
        NotificationPoll.Action queue = () -> events.append("feed ");
        NotificationPoll.dispatch("feed_items", "feed", true, post, queue);
        NotificationPoll.dispatch("chat_reply", "chat/17/32", true, post, queue);
        NotificationPoll.dispatch("chat_reply", "chat", true, post, queue);
        if (!events.toString().equals("reply ")) throw new AssertionError(events);
        System.out.println("PASS foreground posted the other chat reply and suppressed Feed");
        NotificationPoll.dispatch("feed_items", "feed", false, post, queue);
        NotificationPoll.dispatch("chat_reply", "chat/17/33", false, post, queue);
        if (!events.toString().equals("reply feed reply ")) throw new AssertionError(events);
        System.out.println("PASS background queued Feed and posted reply");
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
