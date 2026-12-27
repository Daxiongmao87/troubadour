package org.troubadour.app;

import android.webkit.PermissionRequest;

import java.util.function.BooleanSupplier;
import java.util.function.Predicate;

/** WebView's audio-only permission gate, called on the Activity UI thread. */
final class MicrophonePermission {
    private final Predicate<PermissionRequest> allowedOrigin;
    private final BooleanSupplier osGranted;
    private final Runnable askOs;
    private PermissionRequest pending;
    // Keep this true even after the WebView cancels, until Android returns.
    // Otherwise an old OS result could be applied to a new WebView request.
    private boolean promptOpen;

    MicrophonePermission(Predicate<PermissionRequest> allowedOrigin,
                         BooleanSupplier osGranted, Runnable askOs) {
        this.allowedOrigin = allowedOrigin;
        this.osGranted = osGranted;
        this.askOs = askOs;
    }

    private boolean allowed(PermissionRequest request) {
        String[] resources = request.getResources();
        return resources != null && resources.length == 1
                && PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resources[0])
                && allowedOrigin.test(request);
    }

    void request(PermissionRequest request) {
        if (promptOpen || !allowed(request)) {
            request.deny();
        } else if (osGranted.getAsBoolean()) {
            request.grant(new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        } else {
            pending = request;
            promptOpen = true;
            askOs.run();
        }
    }

    void onResult() {
        PermissionRequest request = pending;
        pending = null;
        promptOpen = false;
        if (request == null) return;
        if (allowed(request) && osGranted.getAsBoolean()) {
            request.grant(new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        } else {
            request.deny();
        }
    }

    void canceled(PermissionRequest request) {
        if (pending == request) pending = null;
    }

    void abandon() {
        PermissionRequest request = pending;
        pending = null;
        if (request != null) request.deny();
    }
}
