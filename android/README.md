# Troubadour for Android

Each Troubadour server builds and serves its own Android app. Nothing about
it depends on GitHub or an app store once you have cloned the repository.

See the [Android resource measurements](../docs/spikes/android-resources/README.md)
for tested WebView versions and desktop connection costs.

## What the app is

One interface, several shells. The app is a thin native shell around the
**same `web/` files the server serves**, bundled into the APK:

- **It works with any server, on any route.** On first launch it asks for the
  address you open Troubadour at in a browser (a LAN address, a VPN address,
  a domain; `http` or `https`), checks that a Troubadour server answers there,
  and says plainly what is wrong when one does not. Opening it from the
  server's own page ("Open the app") fills the address in for you. Settings,
  *Android app*, *Change server* changes it later. Nothing about a server is
  built into the APK.
- **It opens at once, even with no connection.** Every file of the interface
  comes out of the APK (`WebBundle.java`); only data goes over the network. The
  app keeps a copy of what the server last answered (`ApiCache.java`), on
  `http` and `https` alike, so on a bad connection you read your chats and
  Feed; messages you send wait in an outbox and go out by themselves.
  If nothing is saved yet and the server is unreachable, check the address
  shown and tap **Retry** or **Change server**.
- **Notifications, with no push service.** Every 15 minutes (the shortest
  period Android allows) a background job asks your server what is new
  (`GET /api/notifications`) and routes alerts onto 7 native Android
  `NotificationChannel`s (`tb_chat_reply`, `tb_project_updates`,
  `tb_project_complete`, `tb_approvals`, `tb_failures`, `tb_scheduled_updates`,
  `tb_feed_items`). Master and per-category preferences in **Settings →
  Notifications** filter before dispatch on the server and mirror locally on
  device, with direct links into Android's per-channel system settings via
  `TroubadourNotify`. Tapping an alert opens the exact tab, chat, or project.
  Chat-reply alerts carry the reply text itself plus Reply and Mark as read
  actions, so you can answer or clear the unread state without opening the app.
- **It never runs an old interface against a new server**, and it is only
  offered an update that can actually install (one signed with the same key).
- **Everything else is the web UI.** Features are built once, in `web/`.

Who it is for and every path through it: the personas in
`docs/journeys/README.md` and the edges in `docs/journeys/J13-android-app.json`.

## Choose an update channel

Every GitHub release must include `troubadour-X.Y.Z.apk` signed with the
project key. Install subsequent project updates from the same release
channel. The emulator journey uses a separate disposable build with WebView
debugging enabled. That build must never appear in the release assets.

A server-built APK and a project APK use the same Android package name.
You can connect either one to any server. A server with a different signer
cannot update the installed app, so no compatible in-app update is offered.
Changing server addresses leaves the installed signer unchanged.

To switch signers, first reconnect and confirm that pending work has synced.
Save any local drafts and make sure you can sign in again. Uninstall the old
app, install the other build, reconnect and sign in. Uninstalling removes local
data, including cached conversations and unsent work. Server data remains.
Android normally refuses an older project build over a newer one. Prefer a
newer corrective release. Installing an older project version requires the
same uninstall precautions.

### Project build verification

The gated publisher builds the tagged sources without credentials, then signs
only the resulting APK. Provision a dedicated backed-up project keystore
(alias `troubadour`, same store and key password) separately in the app
repository. The signing step expects secrets `ANDROID_PROJECT_KEY_BASE64`
and `ANDROID_PROJECT_PASSWORD` and the independently recorded certificate
digest variable `ANDROID_PROJECT_CERT_SHA256` (64 hex digits, no separators).
Never substitute a server or emulator key. The workflow verifies the APK
with `apksigner`, checks the signer, package, version and debug flags, and
includes the APK in the attested checksum manifest before publication.

For stable X.Y.Z the project version name is X.Y.Z and the version code is
`(X * 1280 + Y) * 1280 + Z`. For example, 1.1.0 yields 1639680. The
[encoding bounds](../docs/generation-caps.md) prevent collisions. Rebuilding
the same release keeps its code. Server builds retain their own counter.

## For the server's owner: build and offer the app

You need Docker and Python 3.11+. On the server, from the repository:

```bash
scripts/build_android.sh
```

It takes no arguments. It:

1. builds a pinned, checksummed build toolchain image (`build.Dockerfile`):
   a JDK from Docker Hub, the Android SDK from `dl.google.com`, Gradle from
   `services.gradle.org`, libraries from Google's Maven and Maven Central.
   Building it accepts the Android SDK licenses on your behalf;
2. creates a signing key **once**, in `data/android/` (or
   `TROUBADOUR_ANDROID_DIR`), and reuses it for every later build. Android
   installs an update only over an app signed with the same key, so **back that
   directory up**; lose the key and everyone must uninstall and reinstall;
3. bundles `web/`, builds and signs the APK, verifies the signature, and
   publishes it at `/android/troubadour.apk`.

The app's version name is the server's version (`pyproject.toml`) followed by
the bundled web UI's build id, as `1.1.0+<web build>`. Its version code only
ever grows for the signing directory (`scripts/android_version.py`): it starts
from the minutes since the epoch, stays above every code that directory has
used even when the clock is set back, and is allocated under a lock, so two
builds never share a code and a slower build never replaces a newer APK. It
follows the builds, not the release, so after rolling a server back to an older
release and rebuilding, installed apps still accept the APK as an update.

From then on the web UI shows a conditional top-navbar smartphone indicator to
supported Android mobile browsers (with **Download**, **Dismiss** for the
session, and **Never show again**, resettable in **Settings → Android app**).
**Re-run the script after updating Troubadour** (or let the server updater
rebuild it automatically); installed apps compare actual APK metadata and
signing-key compatibility and surface a conditional navbar update indicator.
Tapping **Install update** downloads the APK into app-private cache storage, verifies
its SHA-256, package ID, version code, and full signing certificate, guides the
user through Android's "Install unknown apps" permission screen with automatic
resume when needed, and opens Android's native `PackageInstaller` confirmation
dialog directly without a manual Downloads/file-manager step.

Older clients without the installer show **Download APK**. Open the file in
Downloads and confirm the update in Android. If the WebView does not start
the download, open the same server in your browser and use Settings →
Android app. The update badge stays until the installed build is current.

The first build downloads about 1 GB of toolchain and takes several minutes;
later builds take a minute or two. Gradle's cache lives in
`data/android/gradle-cache` (`TROUBADOUR_ANDROID_CACHE` to move it).

## Updater unit tests

From `android/`, run `gradle --no-daemon :app:testDebugUnitTest` with the
JDK 17, Gradle 8.7 and SDK 34 toolchain used by the build image. The Android
workflow runs this task before starting the emulator. JUnit, Mockito and
the JVM JSON implementation are test dependencies only. The fixture serves
bytes over loopback and runs the actual download and verification worker
against mocked Android services. It stops at the permission boundary.
The emulator journey covers the installed app separately.

## For people installing it

Open your Troubadour server in the phone's browser and tap **Get the app** (or
Settings, *Android app*). Android asks once to allow installs from your
browser; Play Protect may warn about an app that is not from the store. Then
tap **Open the app** on the same page: the app opens already pointed at that
server. (Opened any other way, it asks for the address.) Sign in the way you do
on the web. A plain `http` address works, with a warning that the connection is
not encrypted. Android 8.0 or newer.

## Layout

| File | What it does |
|---|---|
| `app/src/main/java/.../SetupActivity.java` | first run and *Change server*: the address, checked, with plain errors and an `http` warning |
| `.../MainActivity.java` | the WebView, file picker, downloads, opening at a tab, the build check, `TroubadourApp` bridge |
| `.../AppUpdater.java`, `UpdateInstallReceiver.java` | verified in-app APK download, permission resume, and native `PackageInstaller` handoff |
| `.../WebBundle.java` | serves the bundled `web/` under the chosen server's origin |
| `.../ApiCache.java` | the saved copy of the server's answers (offline on `http` and `https`) |
| `.../Notify.java`, `NotifyJob.java`, `.../NotifyActionReceiver.java` | the 15-minute Feed check, its notifications, and the Reply / Mark as read actions |
| `.../Instance.java` | the `web/` build id and page policy from the build, the address from the person |
| `.../Signer.java` | full SHA-256 signing-certificate matching so only compatible signed APKs can install |
| `build.Dockerfile` | the pinned toolchain |
| `../scripts/build_android.sh` | build, sign, publish |
| `../scripts/android_stamp.py` | writes `assets/instance.json` |
| `../server/android.py` | `/api/notifications`, `/api/android`, `/android/troubadour.apk` |
| `../web/extension-safety.js` | account Safe Mode and tool grants in Settings. ApiCache skips extension requests. The shared card renderer labels saved extension output |
| `../web/android.js`, `../web/updates.js`, `../web/sw.js` | conditional update indicators, install/promo modals, offline layer |

The app has no library dependencies: plain Java against the Android SDK.

J13-E28 sends a direct message over the chat socket while the app is in the
background. The scripted model answers without tools. The test checks the
notification API before repeating the announcement, then runs the Android job
and checks that the notification shows the reply body. J13-E29 taps that notification
and checks focus on the closing message by its sequence and text.

### Microphone permission

Audio recording uses the shared secure WebView composer. The app requests
Android microphone permission only for audio capture from the configured
instance origin. If denied, the composer remains open: grant access at the
Android prompt or in Settings → Apps → Troubadour → Permissions → Microphone,
then return and tap **Retry microphone**. No video capture is granted.
