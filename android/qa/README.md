# Checking the app on Android

`j13_check.py` walks every transition of `docs/journeys/J13-android-app.json`
on an Android 14 emulator and prints a verdict per edge (pass, fail, not-run
with the reason). It drives the native setup screen with `uiautomator` and the
web UI with DevTools, against private test servers on this machine, which the
emulator reaches at plain-`http` `10.0.2.2` (the case a browser service
worker cannot cover).

Needs Docker, KVM, Python with the repo's test dependencies (Playwright), and
ports 18971-18973 free.

```bash
docker build -t troubadour-android-emu:1 -f android/qa/emulator.Dockerfile android/qa
TB_ANDROID_WEBVIEW_DEBUG=1 TROUBADOUR_ANDROID_DIR=/tmp/apk-test scripts/build_android.sh
python3 android/qa/j13_check.py /tmp/apk-test /tmp/j13-shots
```

`python3 android/qa/j13_summary.py /tmp/j13-shots` turns `verdicts.json` into the
same pass/fail the CI job reports: it fails on any failed edge and on any edge
the run never reached because a segment crashed, and lists edges the emulator
cannot show (not run, with the reason) without counting them as passes.
`J13_ONLY=setup,external` runs only the named segments; `J13_KEEP=1` keeps the
emulator container for the next run.

## In CI

`.github/workflows/android.yml` runs this on GitHub's `ubuntu-24.04` runners
for pull requests that touch `android/`, `web/`, the J13 journey file or the
Android build scripts. Those runners have `/dev/kvm`; the job opens it to the
runner user with a udev rule, restores the two images from the Actions cache
(keyed on both Dockerfiles), and builds the APK with
`TB_ANDROID_REUSE_IMAGE=1` so the cached toolchain image is used as it is. The
APK's signing key is made fresh in the runner's temp directory and is never
uploaded. A self-hosted runner needs the same things the local recipe does:
Linux x86_64 with `/dev/kvm` readable by the runner user, Docker, Python 3.12,
ports 18971-18973 free, and disk for the images: on GitHub's runner the two
loaded images took 10 GB (emulator 7.6 GB, toolchain 1.4 GB) and their cached
archive 2.8 GB, before the emulator's own data, so leave 15 GB or more free.

`TB_ANDROID_WEBVIEW_DEBUG=1` lets DevTools attach to the app's WebView: use it
only for test builds, never for an APK you hand out. Screenshots and
`verdicts.json` land in the shots directory; they are never committed.

TalkBack is installed in the emulator image, but what it speaks cannot be read
back headlessly, so the screen-reader half of J13-E25 is reported as not
verified. What is checked instead: the keyboard path (focus starts in the
address field, Tab reaches Connect, Enter activates it), 48 dp targets, and
that every control that can be focused or activated has a name for a screen
reader to announce.

## Diagnosing the Chrome hand-off

For J13-E26, inspect the recorded foreground activity and the screenshot
after tapping. Chrome can expose the “Open the app” link behind a fixed
bottom tab. The driver skips a covered center and continues its existing
scroll search. It still requires the installed app to show the expected
server address. Every reset starts the activity without waiting for Android launch timing, then waits
for both the app's foreground activity and the address field. If no app
activity is in front after that wait, the reset starts the activity once
more and logs `reset_setup: relaunching`: Android can kill the new process
when the previous task's removal times out (#484). A launch that still
fails aborts the segment before any address is typed. Check the saved
abort screenshot, launch result and filtered device log for the cause.

Run `python3 tests/test_android_handoff_target.py` from the project root
for the coordinate cases. This does not exercise Android intent delivery.
