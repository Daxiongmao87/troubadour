#!/usr/bin/env bash
# Build, sign and publish this server's Android app.
#
#   scripts/build_android.sh
#
# The app carries no server address: whoever installs it enters the address
# they reach their server at (LAN, VPN or domain; http or https) on first
# launch, or gets it handed over by the server's page. One APK serves anyone.
#
# What it does, all on this machine:
#   1. builds the toolchain image from android/build.Dockerfile (pinned,
#      checksummed; downloads from Docker Hub, dl.google.com and
#      services.gradle.org -- never GitHub);
#   2. creates the signing key once, in $TROUBADOUR_ANDROID_DIR (default
#      ./data/android), and reuses it forever: Android installs an update only
#      over an app signed with the same key, so back that directory up;
#   3. bundles web/ into the app and stamps the web UI's build id and the
#      server's page policy (scripts/android_stamp.py);
#   4. builds and signs the APK in the container, verifies the signature, and
#      publishes it where the server serves it (/android/troubadour.apk) with
#      its record (build.json, including the signing key's digest, so apps
#      signed by another server are never offered an update that cannot
#      install). The web UI then offers it to Android visitors.
#
# Needs: docker, python3 (3.11+). Building the image accepts the Android SDK
# licenses on your behalf. Re-run after updating the server so the app's
# bundled UI matches it; installed apps offer the update themselves.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
if [ $# -gt 0 ]; then
  echo "scripts/build_android.sh takes no arguments: the app asks for the" \
       "server address when it is first opened." >&2
  exit 2
fi
command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }

OUT=${TROUBADOUR_ANDROID_DIR:-$ROOT/data/android}
case "$OUT" in /*) ;; *) OUT="$ROOT/$OUT" ;; esac
CACHE=${TROUBADOUR_ANDROID_CACHE:-$OUT/gradle-cache}
IMAGE=troubadour-android-build:1
mkdir -p "$OUT" "$CACHE"
chmod 700 "$OUT"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/tb-android-XXXXXX")
trap 'rm -rf "$WORK"' EXIT
AS_ME=(--user "$(id -u):$(id -g)" -e HOME=/tmp)

# TB_ANDROID_REUSE_IMAGE=1 uses an already loaded toolchain image as it is
# (CI restores it from a cache keyed on android/build.Dockerfile).
if [ "${TB_ANDROID_REUSE_IMAGE:-0}" = 1 ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "== toolchain image (reusing $IMAGE)"
else
  echo "== toolchain image"
  # Host networking: the build needs the internet but no container network of
  # its own, and it keeps working on hosts whose docker0 bridge is down.
  docker build -q --network host -t "$IMAGE" -f "$ROOT/android/build.Dockerfile" "$ROOT/android" >/dev/null
fi

if [ ! -f "$OUT/release.jks" ]; then
  echo "== creating this server's signing key (once; keep $OUT backed up)"
  ( umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(24))' \
      > "$OUT/keystore.pass" )
  docker run --rm --network none "${AS_ME[@]}" -v "$OUT:/out" -e TB_PASS="$(cat "$OUT/keystore.pass")" \
    "$IMAGE" sh -c 'keytool -genkeypair -keystore /out/release.jks -storetype PKCS12 \
      -storepass "$TB_PASS" -keypass "$TB_PASS" -alias troubadour -keyalg RSA \
      -keysize 3072 -validity 10000 -dname "CN=Troubadour"' >/dev/null
  chmod 600 "$OUT/release.jks"
fi

echo "== staging the app with this server's web UI"
cp -r "$ROOT/android/." "$WORK/"
rm -rf "$WORK/app/src/main/assets" "$WORK/qa"
mkdir -p "$WORK/app/src/main/assets/web"
cp -r "$ROOT/web/." "$WORK/app/src/main/assets/web/"
python3 "$ROOT/scripts/android_stamp.py" "$WORK/app/src/main/assets/instance.json"
read -r VERSION WEB_BUILD < <(python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); print(d["version"], d["web_build"])' "$WORK/app/src/main/assets/instance.json")
VCODE=$(( $(date +%s) / 60 ))     # grows every minute: each build installs over the last

echo "== building $VERSION (web $WEB_BUILD)"
docker run --rm --network host "${AS_ME[@]}" \
  -e GRADLE_USER_HOME=/cache -e TB_KEYSTORE=/out/release.jks \
  -e TB_KEYSTORE_PASS="$(cat "$OUT/keystore.pass")" \
  -v "$WORK:/src" -v "$CACHE:/cache" -v "$OUT:/out" -w /src "$IMAGE" \
  gradle --no-daemon -q :app:assembleRelease \
    -PtbVersionCode="$VCODE" -PtbVersionName="$VERSION+$WEB_BUILD"
APK="$WORK/app/build/outputs/apk/release/app-release.apk"
[ -f "$APK" ] || { echo "the build produced no APK" >&2; exit 1; }

echo "== verifying the signature"
CERTS=$(docker run --rm --network none "${AS_ME[@]}" -v "$WORK:/src" "$IMAGE" \
  apksigner verify --print-certs /src/app/build/outputs/apk/release/app-release.apk)
SIGNER=$(printf '%s\n' "$CERTS" | sed -n 's/^Signer #1 certificate SHA-256 digest: *//p' | head -1)
[ -n "$SIGNER" ] || { echo "could not read the signing certificate" >&2; exit 1; }

cp "$APK" "$OUT/troubadour.apk.new"
python3 - "$OUT" "$VERSION" "$WEB_BUILD" "$VCODE" "$SIGNER" <<'EOF'
import hashlib, json, os, sys, time
out, version, web_build, vcode, signer = sys.argv[1:]
apk = os.path.join(out, "troubadour.apk.new")
data = open(apk, "rb").read()
# signer: the first 16 hex digits of the certificate's SHA-256, the same id
# the app computes for itself (android/.../Signer.java).
rec = {"version": version, "web_build": web_build, "version_code": int(vcode),
       "signer": signer.replace(":", "").lower()[:16], "size": len(data),
       "sha256": hashlib.sha256(data).hexdigest(), "built_at": time.time()}
os.replace(apk, os.path.join(out, "troubadour.apk"))
tmp = os.path.join(out, "build.json.new")
open(tmp, "w").write(json.dumps(rec, indent=1))
os.replace(tmp, os.path.join(out, "build.json"))
print(f"== published {out}/troubadour.apk ({len(data)} bytes, signer {rec['signer']})")
EOF
