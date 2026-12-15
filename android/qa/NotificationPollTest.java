package org.troubadour.app;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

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

        // Overflow-safe 64-bit SQLite row identities.
        long[] ids = {1L, Integer.MAX_VALUE - 100L, Integer.MAX_VALUE,
                Integer.MAX_VALUE + 1L, (1L << 32) + 1L, Long.MAX_VALUE};
        Set<String> tags = new HashSet<>();
        Set<String> uris = new HashSet<>();
        for (long id : ids) {
            tags.add(NotificationPoll.rowTag(id));
            uris.add(NotificationPoll.rowIntentUri(id));
        }
        if (tags.size() != ids.length || uris.size() != ids.length) {
            throw new AssertionError("row identity collision: " + tags + " / " + uris);
        }
        System.out.println("PASS 64-bit row tags and PendingIntent URIs never overflow or collide");

        // Large ordinary batches post every individual alert plus a group summary.
        List<String> large = Arrays.asList("a", "b", "c", "d", "e", "f");
        List<String> posted = new ArrayList<>();
        boolean[] groupedFlags = {true};
        int[] summaryCount = {0};
        NotificationPoll.deliverOrdinary(large, 4, (item, grouped) -> {
            posted.add(item);
            if (!grouped) groupedFlags[0] = false;
        }, () -> summaryCount[0]++);
        if (!posted.equals(large) || !groupedFlags[0] || summaryCount[0] != 1) {
            throw new AssertionError("large batch dropped items: " + posted + " summary=" + summaryCount[0]);
        }
        List<String> small = Arrays.asList("x", "y");
        List<String> smallPosted = new ArrayList<>();
        int[] smallSummary = {0};
        NotificationPoll.deliverOrdinary(small, 4, (item, grouped) -> {
            if (grouped) throw new AssertionError("small batch should not group");
            smallPosted.add(item);
        }, () -> smallSummary[0]++);
        if (!smallPosted.equals(small) || smallSummary[0] != 0) {
            throw new AssertionError("small batch mismatch");
        }
        System.out.println("PASS ordinary batch above threshold posts every alert plus group summary");
    }
}
