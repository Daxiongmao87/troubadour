package org.troubadour.app;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;

import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;

/**
 * SHA-256 fingerprint helpers for this app's signing certificate and for
 * downloaded update APKs (#43).
 *
 * {@link #id(Context)} returns the first 16 hex digits of the SHA-256 digest:
 * the same digest {@code apksigner verify --print-certs} reports, which the
 * build script records next to each APK it publishes ({@code build.json},
 * {@code "signer"}). {@link #signaturesMatch(Context, PackageManager, String)}
 * compares the full 64-hex SHA-256 certificate digest before handing an APK to
 * Android's native package installer.
 */
final class Signer {
    private static String cachedFull;

    private Signer() {}

    static synchronized String fullSha256(Context c) {
        if (cachedFull != null) return cachedFull;
        try {
            List<String> digests = installedDigests(c);
            if (!digests.isEmpty()) {
                cachedFull = digests.get(0);
                return cachedFull;
            }
        } catch (Exception ignored) { }
        return "";
    }

    static synchronized String id(Context c) {
        String full = fullSha256(c);
        if (full.length() >= 16) return full.substring(0, 16);
        return "unknown";
    }

    @SuppressWarnings("deprecation")
    static List<String> installedDigests(Context c) {
        PackageManager pm = c.getPackageManager();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                PackageInfo pi = pm.getPackageInfo(c.getPackageName(),
                        PackageManager.GET_SIGNING_CERTIFICATES);
                List<String> out = extractDigests(pi);
                if (!out.isEmpty()) return out;
            }
            PackageInfo legacy = pm.getPackageInfo(c.getPackageName(),
                    PackageManager.GET_SIGNATURES);
            return extractDigests(legacy);
        } catch (Exception ignored) {
            return new ArrayList<>();
        }
    }

    @SuppressWarnings("deprecation")
    static List<String> apkDigests(PackageManager pm, String apkPath) {
        if (pm == null || apkPath == null || apkPath.isEmpty()) {
            return new ArrayList<>();
        }
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                PackageInfo pi = pm.getPackageArchiveInfo(apkPath,
                        PackageManager.GET_SIGNING_CERTIFICATES);
                List<String> out = extractDigests(pi);
                if (!out.isEmpty()) return out;
            }
            PackageInfo legacy = pm.getPackageArchiveInfo(apkPath,
                    PackageManager.GET_SIGNATURES);
            return extractDigests(legacy);
        } catch (Exception ignored) {
            return new ArrayList<>();
        }
    }

    /** True only when the downloaded APK carries a valid signing certificate
     *  matching this installed app's full SHA-256 certificate digest. */
    static boolean signaturesMatch(Context c, PackageManager pm, String apkPath) {
        List<String> ours = installedDigests(c);
        List<String> theirs = apkDigests(pm, apkPath);
        if (ours.isEmpty() || theirs.isEmpty()) return false;
        for (String mine : ours) {
            if (theirs.contains(mine)) return true;
        }
        return false;
    }

    @SuppressWarnings("deprecation")
    private static List<String> extractDigests(PackageInfo pi) {
        List<String> out = new ArrayList<>();
        if (pi == null) return out;
        Signature[] sigs = null;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && pi.signingInfo != null) {
            sigs = pi.signingInfo.hasMultipleSigners()
                    ? pi.signingInfo.getApkContentsSigners()
                    : pi.signingInfo.getSigningCertificateHistory();
        }
        if ((sigs == null || sigs.length == 0) && pi.signatures != null) {
            sigs = pi.signatures;
        }
        if (sigs == null) return out;
        for (Signature sig : sigs) {
            if (sig == null) continue;
            String hex = sha256Hex(sig.toByteArray());
            if (!hex.isEmpty() && !out.contains(hex)) out.add(hex);
        }
        return out;
    }

    static String sha256Hex(byte[] data) {
        try {
            byte[] d = MessageDigest.getInstance("SHA-256").digest(data);
            StringBuilder b = new StringBuilder(d.length * 2);
            for (byte x : d) b.append(String.format("%02x", x));
            return b.toString();
        } catch (Exception ignored) {
            return "";
        }
    }
}
