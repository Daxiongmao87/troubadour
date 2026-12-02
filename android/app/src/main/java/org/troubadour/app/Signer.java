package org.troubadour.app;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;

import java.security.MessageDigest;

/**
 * The first 16 hex digits of the SHA-256 of this app's signing certificate:
 * the same digest `apksigner verify --print-certs` reports, which the build
 * script records next to each APK it publishes (build.json, "signer").
 *
 * Every server signs its own APK with its own key, and Android installs an
 * update only over an app signed with the same key. So an app that came from
 * one server and now talks to another must not be offered the other's APK as
 * an "update": it would refuse to install (J13 V14).
 */
final class Signer {
    private static String cached;

    private Signer() {}

    @SuppressWarnings("deprecation")
    static synchronized String id(Context c) {
        if (cached != null) return cached;
        try {
            PackageManager pm = c.getPackageManager();
            Signature[] sigs;
            if (Build.VERSION.SDK_INT >= 28) {
                PackageInfo pi = pm.getPackageInfo(c.getPackageName(),
                        PackageManager.GET_SIGNING_CERTIFICATES);
                sigs = pi.signingInfo.getApkContentsSigners();
            } else {
                PackageInfo pi = pm.getPackageInfo(c.getPackageName(),
                        PackageManager.GET_SIGNATURES);
                sigs = pi.signatures;
            }
            byte[] d = MessageDigest.getInstance("SHA-256").digest(sigs[0].toByteArray());
            StringBuilder b = new StringBuilder();
            for (int i = 0; i < 8; i++) b.append(String.format("%02x", d[i]));
            cached = b.toString();
        } catch (Exception e) {
            cached = "unknown";
        }
        return cached;
    }
}
