package org.troubadour.app;

import android.webkit.PermissionRequest;

import org.junit.Before;
import org.junit.Test;

import static org.junit.Assert.*;
import static org.mockito.Mockito.*;

public class MicrophonePermissionTest {
    private static final String AUDIO = PermissionRequest.RESOURCE_AUDIO_CAPTURE;
    private static final String VIDEO = PermissionRequest.RESOURCE_VIDEO_CAPTURE;
    private boolean trusted = true;
    private boolean granted;
    private int prompts;
    private MicrophonePermission gate;

    @Before public void setup() {
        gate = new MicrophonePermission(r -> trusted, () -> granted, () -> prompts++);
    }

    private PermissionRequest request(String... resources) {
        PermissionRequest r = mock(PermissionRequest.class);
        when(r.getResources()).thenReturn(resources);
        return r;
    }

    @Test public void denyThenRetryAndGrantOnlyAudio() {
        PermissionRequest first = request(AUDIO);
        gate.request(first);
        assertEquals(1, prompts);
        verify(first, never()).grant(any());
        gate.onResult();
        verify(first).deny();

        PermissionRequest retry = request(AUDIO);
        gate.request(retry);
        assertEquals(2, prompts);
        granted = true;
        gate.onResult();
        verify(retry).grant(new String[] {AUDIO});
        verify(retry, never()).deny();
        PermissionRequest next = request(AUDIO);
        gate.request(next);
        verify(next).grant(new String[] {AUDIO});
        assertEquals(2, prompts);
    }

    @Test public void refuseForeignMixedUnknownAndEmptyRequestsEvenWhenGranted() {
        granted = true;
        for (PermissionRequest r : new PermissionRequest[] {
                request(VIDEO), request(AUDIO, VIDEO), request("unknown"), request()}) {
            gate.request(r);
            verify(r).deny();
            verify(r, never()).grant(any());
        }
        trusted = false;
        PermissionRequest foreign = request(AUDIO);
        gate.request(foreign);
        verify(foreign).deny();
        verify(foreign, never()).grant(any());
        assertEquals(0, prompts);
    }

    @Test public void recheckOriginAfterOsPrompt() {
        PermissionRequest r = request(AUDIO);
        gate.request(r);
        trusted = false;
        granted = true;
        gate.onResult();
        verify(r).deny();
        verify(r, never()).grant(any());
    }

    @Test public void canceledPromptCannotAuthorizeNewRequest() {
        PermissionRequest old = request(AUDIO);
        gate.request(old);
        gate.canceled(old);
        PermissionRequest concurrent = request(AUDIO);
        gate.request(concurrent);
        verify(concurrent).deny();
        granted = true;
        gate.onResult();
        verify(old, never()).grant(any());
        verify(old, never()).deny();
        verify(concurrent, never()).grant(any());
        PermissionRequest fresh = request(AUDIO);
        gate.request(fresh);
        verify(fresh).grant(new String[] {AUDIO});
        assertEquals(1, prompts);
    }

    @Test public void navigationAbandonsPendingRequest() {
        PermissionRequest r = request(AUDIO);
        gate.request(r);
        gate.abandon();
        verify(r).deny();
        granted = true;
        gate.onResult();
        verify(r, never()).grant(any());
    }
}
