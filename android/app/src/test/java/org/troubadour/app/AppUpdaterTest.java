package org.troubadour.app;

import android.app.Activity;
import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.webkit.CookieManager;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.ServerSocket;
import java.util.concurrent.CompletableFuture;
import java.io.File;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.HexFormat;

import org.json.JSONObject;
import org.junit.After;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;
import org.mockito.MockedConstruction;
import org.mockito.MockedStatic;

import static org.junit.Assert.*;
import static org.mockito.Mockito.*;

/** Exercise the worker synchronously. Only Android services and package metadata are mocked. */
public class AppUpdaterTest {
    private static final byte[] APK = "sample package".getBytes(StandardCharsets.UTF_8);

    @Rule public TemporaryFolder cache = new TemporaryFolder();
    private ServerSocket server;
    private CompletableFuture<Void> serving;
    private MockedStatic<Looper> looper;
    private MockedConstruction<Handler> handlers;
    private MockedStatic<CookieManager> cookies;
    private MockedStatic<Uri> uris;
    private MockedStatic<Instance> instance;
    private MockedStatic<Signer> signing;
    private AppUpdater updater;
    private CookieManager cookieManager;
    private Context context;
    private PackageManager packages;
    private String url;

    private Field field(String name) throws Exception {
        Field field = AppUpdater.class.getDeclaredField(name);
        field.setAccessible(true);
        return field;
    }

    @Before public void setup() throws Exception {
        server = new ServerSocket();
        server.bind(new InetSocketAddress("127.0.0.1", 0));
        url = "http://127.0.0.1:" + server.getLocalPort() + "/app.apk";
        serving = CompletableFuture.runAsync(() -> {
            try (var client = server.accept()) {
                var input = new BufferedReader(new InputStreamReader(
                        client.getInputStream(), StandardCharsets.US_ASCII));
                assertEquals("GET /app.apk HTTP/1.1", input.readLine());
                while (!input.readLine().isEmpty()) { /* consume request headers */ }
                var output = client.getOutputStream();
                output.write(("HTTP/1.1 200 OK\r\nContent-Length: " + APK.length
                        + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                output.write(APK);
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        });
        looper = mockStatic(Looper.class);
        handlers = mockConstruction(Handler.class);
        cookies = mockStatic(CookieManager.class);
        uris = mockStatic(Uri.class);
        instance = mockStatic(Instance.class);
        signing = mockStatic(Signer.class);
        cookieManager = mock(CookieManager.class);
        cookies.when(CookieManager::getInstance).thenReturn(cookieManager);
        Uri target = mock(Uri.class);
        uris.when(() -> Uri.parse(url)).thenReturn(target);
        Activity activity = mock(Activity.class);
        context = mock(Context.class);
        when(activity.getApplicationContext()).thenReturn(context);
        when(context.getCacheDir()).thenReturn(cache.getRoot());
        when(context.getPackageName()).thenReturn("org.troubadour.app");
        instance.when(() -> Instance.sameOrigin(context, target)).thenReturn(true);
        packages = mock(PackageManager.class);
        when(context.getPackageManager()).thenReturn(packages);
        PackageInfo archive = mock(PackageInfo.class);
        archive.packageName = "org.troubadour.app";
        archive.versionCode = 2;
        when(archive.getLongVersionCode()).thenReturn(2L);
        when(packages.getPackageArchiveInfo(anyString(), eq(0))).thenReturn(archive);
        signing.when(() -> Signer.id(context)).thenReturn("installed");
        signing.when(() -> Signer.signaturesMatch(eq(context), eq(packages), anyString())).thenReturn(true);
        updater = new AppUpdater(activity, 1L, state -> {});
        field("pendingUrl").set(updater, url);
        field("pendingSha256").set(updater,
                HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(APK)));
        field("pendingSigner").set(updater, "installed");
        field("pendingVersionCode").setLong(updater, 2L);
    }

    @After public void teardown() throws IOException {
        if (server != null) server.close();
        if (signing != null) signing.close();
        if (instance != null) instance.close();
        if (uris != null) uris.close();
        if (cookies != null) cookies.close();
        if (handlers != null) handlers.close();
        if (looper != null) looper.close();
    }

    private String runWorker() throws Exception {
        Method worker = AppUpdater.class.getDeclaredMethod("downloadVerifyAndInstall");
        worker.setAccessible(true);
        worker.invoke(updater);
        verify(cookieManager).getCookie(url);
        serving.join();
        verify(packages, never()).getPackageInstaller();
        return new JSONObject(updater.currentStateJson()).getString("status");
    }

    @Test public void missingDigestFailsBeforePackageInspection() throws Exception {
        field("pendingSha256").set(updater, null);
        assertEquals("verification_failed", runWorker());
        verify(packages, never()).getPackageArchiveInfo(anyString(), anyInt());
        assertNull(field("pendingVerifiedApk").get(updater));
    }

    @Test public void mismatchedDigestFailsBeforePackageInspection() throws Exception {
        field("pendingSha256").set(updater, "0".repeat(64));
        assertEquals("verification_failed", runWorker());
        verify(packages, never()).getPackageArchiveInfo(anyString(), anyInt());
    }

    @Test public void differentArchiveSignerIsRejected() throws Exception {
        signing.when(() -> Signer.signaturesMatch(eq(context), eq(packages), anyString())).thenReturn(false);
        assertEquals("signature_mismatch", runWorker());
        assertNull(field("pendingVerifiedApk").get(updater));
    }

    @Test public void downloadUsesOneSnapshotOfAllExpectations() throws Exception {
        // The real worker consults cookies after taking its snapshot but before reading any bytes.
        when(cookieManager.getCookie(url)).thenAnswer(call -> {
            field("pendingSha256").set(updater, "");
            field("pendingSigner").set(updater, "different");
            field("pendingVersionCode").setLong(updater, 99L);
            return null;
        });
        assertEquals("permission_required", runWorker());
        File verified = (File) field("pendingVerifiedApk").get(updater);
        assertArrayEquals(APK, Files.readAllBytes(verified.toPath()));
    }

    @Test public void cancellationDuringVerificationDiscardsTheFile() throws Exception {
        signing.when(() -> Signer.signaturesMatch(eq(context), eq(packages), anyString()))
                .thenAnswer(call -> {
                    updater.cancel();
                    return true;
                });
        assertEquals("cancelled", runWorker());
        verify(packages, never()).canRequestPackageInstalls();
        assertNull(field("pendingVerifiedApk").get(updater));
    }
}
