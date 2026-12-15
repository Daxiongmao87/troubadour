# Android compatibility and resource measurements

## Decision for the next iteration

Keep one shell and the current API 26 minimum for now. Test the installed
WebView separately before describing a device as compatible. A second APK
with the same JavaScript would still fail on the Android 8 image below.
Lowering the manifest minimum alone would also leave unguarded Android 8
notification calls in the app. These results do not establish a new
minimum browser version.

## What the Android 8 test showed

A debug APK built from the compatibility branch with the bundled web UI
was 263,490 bytes. It installed on the Google APIs x86_64 emulator running
Android 8.0, API 26, with a 2,048 MiB allocation. The guest reported
2,046,764 KiB of memory. Chrome 69.0.3497.100 provided the WebView.
Native setup reached the HTTP warning and connected to the test server.
The web page stayed blank. DevTools reported no navigation function and
the WebView logged ten JavaScript syntax errors, including the optional
chaining expression in `web/core.js` and the nullish expression in
`web/markdown.js`. [Optional chaining support](https://v8.dev/features/optional-chaining)
arrived in Chrome 80. Other features may require a newer engine.

The first setup activity took 1,824 ms. Six subsequent process starts
returned Android activity times between 1,182 and 2,452 ms. The composer
appeared in zero of six trials. The app process used 55,580 to 56,162 KiB
of proportional set size (PSS) at the six measurement points. That measures
a broken page. It cannot be used as a memory target for a working chat.
The desktop viewer and recording flow were unreachable.

## Measurement method

Start each image with the same baseline APK and local server fixture. Record
`adb shell dumpsys webviewupdate` and the guest's memory before install.
Launch with `am start -S -W` and record TotalTime. This is an activity
measurement. Check the composer separately through WebView DevTools.
Sample the app process with [dumpsys meminfo](https://developer.android.com/tools/dumpsys).
These snapshots exclude separate renderer processes and do not measure a
peak. Alternate the Android animator duration scale between its default
and zero on the disposable devices. Check the actual reduced motion media
query in each page before attributing any difference to reduced motion.
The exercise does not simulate a complete adaptive client.

## Android 11 and 14

The Android 11 guest had 2,028,176 KiB available to the kernel and
WebView 83.0.4103.106. The same stock APK stopped at the logical assignment
in the streaming module. The console reported a syntax error at line 40
and subsequent code could not access the stream state.
[Logical assignment](https://v8.dev/features/logical-assignment) requires
Chrome 85. Replacing both uses with short-circuit conditionals let the
composer open on all six cold starts. The rebuilt debug APK was 265,761
bytes. Install used the same test key and retained app data. Treat file
sizes as build observations, since a rebuild can change ZIP compression.

The Android 14 emulator increased the requested allocation to 2,560 MiB
and reported 2,534,120 KiB with WebView 113.0.5672.136. See the
[emulator memory handling](https://android.googlesource.com/platform/external/qemu/+/emu-master-dev/android/android-emu/android/main-common.c).
This is a comparison device outside the 2 GB group. The original APK
loaded the composer after signing in again on the first trial. Five
subsequent launches retained the session. All six launches reported the
permission controller as the activity, so their activity times are omitted.

Each row contains three observations in run order. The groups alternated.
Page time is navigation start through DOMContentLoaded, which may precede
a usable composer. App PSS was sampled after reaching the composer.
The desktop column gives seconds from selecting the desktop to observing
a connected 1600 × 900 noVNC canvas. An external test helper answered the
viewer login prompt after the first Android 14 trial timed out. These
measurements include the helper and do not establish unattended sign-in.

| System and motion | Activity ms | Page ms | App PSS KiB | Desktop seconds | Connected app PSS KiB |
| --- | --- | --- | --- | --- | --- |
| 11 default | 2692, 2208, 3073 | 2084, 1774, 2865 | 96631, 96904, 95660 | 5.05, 6.86, 5.64 | 101206, 101144, 100790 |
| 11 reduced | 1459, 3029, 2030 | 1310, 2212, 1931 | 94413, 92874, 95586 | 6.83, 14.92, 6.59 | 100835, 100491, 102488 |
| 14 default | — | 5105, 2464, 3103 | 70019, 71881, 74986 | timeout, 8.15, 6.76 | —, 78950, 79492 |
| 14 reduced | — | 3909, 3308, 2351 | 72131, 74303, 73883 | 14.94, 7.46, 6.21 | 79337, 80173, 79155 |

The page reported the expected motion preference on each run. Reducing
motion alone did not consistently improve desktop connection time. These
small samples on a shared host cannot separate system version, WebView,
renderer placement, storage contention and login time.

## Lower-resolution desktop trial

A third debug build (271,927 bytes) combined the streaming syntax change
with the separate desktop sign-in correction. Use that combination on
both sides of this comparison. This removes the external login helper.
On the same Android 11 guest, alternate the default profile with a
prototype that combines reduced motion and a smaller virtual desktop.
Start Xvfb, x11vnc and websockify in a fresh display directory for each
run. Earlier attempts that reused a stale display lock were discarded.
Use the packaged noVNC client and a static desktop. Check for the
connected state and the expected canvas dimensions after opening it.
The test harness selected the dimensions before launch. No device policy
or desktop resolution change ships with this report.

| Profile | Activity ms | Page ms | Composer PSS KiB | Desktop seconds | Connected PSS KiB |
| --- | --- | --- | --- | --- | --- |
| Default, 1600 × 900 | 3793, 3600, 4047 | 1179, 1863, 1448 | 96997, 96625, 96544 | 5.61, 6.82, 5.01 | 99926, 101199, 99974 |
| Reduced, 1280 × 720 | 3462, 3689, 3091 | 1861, 1485, 1488 | 96270, 98216, 93584 | 5.93, 4.68, 10.21 | 99509, 100558, 100857 |

All six launches reached the composer and connected without assistance.
Median activity time fell from 3,793 to 3,462 ms. Median connected app
PSS went from 99,974 to 100,558 KiB and median desktop connection time
went from 5.61 to 5.93 seconds. A smaller canvas contains 36% fewer pixels,
but these process snapshots show no clear memory benefit. The test pairs
two changes and does not isolate their individual effects. Keep desktop
quality under user control pending renderer and moving-screen measurements.


## What would need to change below API 26

- `Notify.ensureChannels` and the channel-aware notification builder rely
  on [Android 8 notification channels](https://developer.android.com/develop/ui/compose/notifications/channels).
  Older targets would need a separate notification path and a way to
  preserve category preferences. Test permission grants and refusals
  separately on [Android 13 and later](https://developer.android.com/develop/ui/compose/notifications/notification-permission).
- `MainActivity` guards the [service worker controller](https://developer.android.com/reference/android/webkit/ServiceWorkerController)
  at API 24. Below that, check bundle interception and offline replay
  independently. Changing the SDK number cannot provide newer JavaScript
  syntax. Test a minimal script before loading the main bundle so an
  incompatible engine can display a native update or browser instruction.
- The emulator used a local HTTP fixture. Before widening support, test
  public and private trust chains, hostname errors and expired certificates
  on each actual OS and WebView. Keep the existing plain HTTP warning.
  Do not suppress certificate errors or broaden the trust store.
  See [Android network security configuration](https://developer.android.com/privacy-and-security/security-config).

## Proposed adaptive behavior and costs

Keep one signed package. Use the local low-RAM classification to defer
optional work, keep noVNC available on demand and release the viewer when
the user closes it. Keep attachments and recording available when supported.
Respect reduced motion independently. Do not treat heap class as physical
RAM or send device details to a profiling service. Compare these changes
against the unchanged app under the same load before enabling them.

The bundled UI and cached responses can make previously read material
available offline. They cannot deliver a live desktop or a fresh transcript.
Distinguish pending uploads from completed posts. Keep retry and deletion
visible, protect local drafts and do not silently replay an ambiguous upload.
Sending audio to the account sandbox avoids loading a second model on the
phone but adds upload time, compute and queueing at the server.

The separate [CPU comparison](https://github.com/Daxiongmao87/troubadour/pull/247)
measured six English clips. Moonshine Tiny used up to 295.8 MiB per process
with one worker. Median time per clip increased from 4.31 seconds with one
worker to 5.58 seconds with two. Those are server measurements. The APK
under test did not include the pending audio composer and does not provide
a microphone-to-transcript latency measurement.

## Remaining validation

Repeat on physical 2 GB devices and updated and stock WebViews. Capture
app plus renderer peak memory, time to usable composer, touch latency,
desktop reconnects and frame latency. Repeat with the audio branch and
time recording through completed transcript, including offline recovery.
Verify a signed upgrade with saved sessions, notification preferences and
queued work intact. Revisit a separate Lite build only if measured failures
remain after testing the shared adaptive path.
