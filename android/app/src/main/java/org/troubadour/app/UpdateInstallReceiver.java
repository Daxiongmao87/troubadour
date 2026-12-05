package org.troubadour.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;

/**
 * Receives Android {@link PackageInstaller} session status callbacks for
 * in-app updates (#43) and forwards user-confirmation or terminal outcomes to
 * {@link AppUpdater}.
 *
 * Non-exported in {@code AndroidManifest.xml}: only Android's system package
 * installer can deliver status broadcasts via our explicit {@code PendingIntent}.
 */
public class UpdateInstallReceiver extends BroadcastReceiver {
    static final String ACTION_INSTALL_STATUS =
            "org.troubadour.app.action.UPDATE_INSTALL_STATUS";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !ACTION_INSTALL_STATUS.equals(intent.getAction())) {
            return;
        }
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS,
                PackageInstaller.STATUS_FAILURE);
        String msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
        AppUpdater.dispatchInstallStatus(context.getApplicationContext(), status, msg, confirm);
    }
}
