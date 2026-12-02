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

`TB_ANDROID_WEBVIEW_DEBUG=1` lets DevTools attach to the app's WebView: use it
only for test builds, never for an APK you hand out. Screenshots and
`verdicts.json` land in the shots directory; they are never committed.

TalkBack is installed in the emulator image, but what it speaks cannot be read
back headlessly, so the screen-reader half of J13-E25 is reported as not
verified. What is checked instead: the keyboard path (focus starts in the
address field, Tab reaches Connect, Enter activates it), 48 dp targets, and
that every control that can be focused or activated has a name for a screen
reader to announce.
