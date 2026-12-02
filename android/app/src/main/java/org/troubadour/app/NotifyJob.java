package org.troubadour.app;

import android.app.job.JobParameters;
import android.app.job.JobService;

/** The periodic background check; the work is in {@link Notify#check}. */
public class NotifyJob extends JobService {
    @Override
    public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            try {
                Notify.check(this);
            } finally {
                jobFinished(params, false);
            }
        }, "tb-notify").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return true;                /* stopped by the system: try again later */
    }
}
