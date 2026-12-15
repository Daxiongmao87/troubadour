package org.troubadour.app;

import android.app.job.JobParameters;
import android.app.job.JobService;
import android.os.Handler;
import android.os.Looper;

/** The periodic background check; the work is in {@link Notify#check}. */
public class NotifyJob extends JobService {
    // JobService callbacks and completion run on the main thread.
    private NotificationPoll current;

    @Override
    public boolean onStartJob(JobParameters params) {
        NotificationPoll poll = new NotificationPoll();
        current = poll;
        new Thread(() -> {
            try {
                Notify.check(this, poll);
            } finally {
                new Handler(Looper.getMainLooper()).post(() -> {
                    if (current != poll) return;
                    current = null;
                    jobFinished(params, false);
                });
            }
        }, "tb-notify").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        if (current != null) current.cancel();
        current = null;
        return true;
    }
}
