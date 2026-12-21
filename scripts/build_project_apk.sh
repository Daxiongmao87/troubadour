#!/usr/bin/env bash
# Unsigned project build. No server signing directory or signing credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
version=${1:?release version}
out=${2:?output file}
code=$(python3 scripts/release_apk.py "$version")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R android/. "$work/"
rm -rf "$work/app/src/main/assets" "$work/qa"
mkdir -p "$work/app/src/main/assets/web"
cp -R web/. "$work/app/src/main/assets/web/"
TB_ANDROID_WEBVIEW_DEBUG=0 python3 scripts/android_stamp.py "$work/app/src/main/assets/instance.json"
image=troubadour-project-build
network=bridge
args=()
cache="$work/cache"
if [[ -n "${TB_OFFLINE_GRADLE_CACHE:-}" ]]; then
    image=troubadour-android-build:1
    network=none
    cache=$TB_OFFLINE_GRADLE_CACHE
    args+=(--offline)
else
    docker build -q -t "$image" -f android/build.Dockerfile android
fi
mkdir -p "$cache"
docker run --rm --network "$network" --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -e GRADLE_USER_HOME=/cache -v "$work:/src" -v "$cache:/cache" -w /src "$image" \
    gradle --no-daemon -q "${args[@]}" :app:assembleRelease -PtbUnsignedProject \
    -PtbVersionCode="$code" -PtbVersionName="$version"
apk="$work/app/build/outputs/apk/release/app-release-unsigned.apk"
python3 scripts/release_artifacts.py --check-apk "$apk"
cp "$apk" "$out"
