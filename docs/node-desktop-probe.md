# Desktop helper feasibility (#129)

The node still has one desktop permission. In
[the current handler](../nodes/troubadour_node/handlers.py), a positive
desktop probe can mean only that an executable exists. Interactive input is
unavailable. The experiment below runs separately and grants no capabilities.

## Decision to test

Keep Python and the existing authenticated node transport. Evaluate one
local adapter per platform. Require separate evidence of screen access and
input control for the current session. Test revocation and a switch of user,
display or scale before enabling either operation in a package.

| Platform | Candidate and rationale | What would change the recommendation |
| --- | --- | --- |
| Windows | Use [DXGI desktop duplication](https://learn.microsoft.com/en-us/windows/win32/direct3ddxgi/desktop-dup-api) per output and [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) in the interactive user session. Rotation and pointer composition belong to the capture adapter. A denied injection can lack a specific UIPI error. Require a fresh observation to confirm the outcome. | Compare a signed helper against the Rust pair on mixed DPI, a rotated display and a negative origin. Reject locked sessions and secure desktops. Verify that higher-integrity windows remain inaccessible. |
| macOS | Test [ScreenCaptureKit](https://developer.apple.com/videos/play/wwdc2022/10156/) with [CGEvent](https://developer.apple.com/documentation/coregraphics/cgevent) in a signed per-user helper. Check Screen Recording and Accessibility independently. Map frame pixels to display points using the selected source geometry. | Compare the same identity before and after an update on Intel and Apple Silicon. Test Retina and external displays, then revoke each grant separately. |
| Linux X11 | XGetImage and [XTEST](https://www.x.org/releases/current/doc/libXtst/xtestlib.html) worked on a private X server below. The [MIT-SHM](https://www.x.org/releases/current/doc/xextproto/shm.html) comparison below covers a single test window. | Recheck on an actual X11 session with multiple monitors, non-US layouts, a lock and a local interruption. Measure the full image path before selecting a capture implementation. |
| Linux Wayland | Request [RemoteDesktop](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) and [ScreenCast](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html) together. Bind granted input to the selected PipeWire stream and its logical dimensions. Negotiate session restoration and re-prompt when authorization is unavailable. | Test GNOME and KDE separately. Test the installed [wlroots backend](https://github.com/emersion/xdg-desktop-portal-wlr) for both interfaces. A capture stream alone cannot establish input support. XWayland coverage cannot establish native Wayland support. |

## Library and packaging comparison

Upstream manifests reviewed on 2026-12-13 list
[XCap 0.10.1](https://raw.githubusercontent.com/nashaofu/xcap/master/Cargo.toml)
and [Enigo 0.6.1](https://raw.githubusercontent.com/enigo-rs/enigo/main/Cargo.toml).
This pair offers a shared Rust capture and input interface across targets.
Enigo's default selects x11rb. Wayland and libei are separate features.
Neither manifest proves that a capture and input pair shares a particular
compositor grant or coordinate system. On Windows and macOS the pair would
still need native session and consent tests. On X11 compare it with the
small native probe. On Wayland prefer the combined portal session until
the pair demonstrates that same session binding.

XCap ships an [Apache 2.0 license](https://raw.githubusercontent.com/nashaofu/xcap/master/LICENSE)
and Enigo an [MIT license](https://raw.githubusercontent.com/enigo-rs/enigo/main/LICENSE).
Before redistributing either, pin revisions, inventory transitive dependencies,
review notices and measure signed binaries for each architecture. No Rust
build or dependency ships with this experiment. Distribution approval and
relative package sizes remain open.

## Reproduce the X11 result

Use a disposable Xvfb display. Build with a C compiler and the development
headers for Xlib, libXext and libXtst. Run as an ordinary user with xvfb-run, xauth
and xdpyinfo installed. Never point the probe at an existing desktop.

```sh
cc -Wall -Wextra -Werror scripts/qa/x11_probe.c -o "$TMPDIR/probe" -lX11 -lXtst -lXext
for dpi in 96 144 192; do
  xvfb-run -a -s "-screen 0 1024x768x24 -dpi $dpi -nolisten tcp" \
    sh -c 'xdpyinfo | grep resolution
    TROUBADOUR_TEST_XVFB=$DISPLAY "$TMPDIR/probe"'
done
```

The [probe](../scripts/qa/x11_probe.c) uses MIT-SHM to find a white pixel in its own
320 × 180 window, translates it to the root, checks what is under the
pointer, presses and releases button one, then clears the marker after both
events and reads the changed pixel through both capture paths. The Linux
test uses an owner-only shared segment, marks it for deletion immediately
after mapping and checks removal after both clients detach. Without MIT-SHM
the probe exits before moving the pointer. No image is written to disk.

| Requested DPI | Reported DPI | Window → root pixels | XGetImage | XShmGetImage | Motion and click |
| --- | --- | --- | --- | --- | --- |
| 96 | 96 × 96 | (219, 93) → (260, 126) | 0.925 ms | 0.338 ms | 0.308 ms |
| 144 | 144 × 144 | (219, 93) → (260, 126) | 0.741 ms | 0.335 ms | 0.278 ms |
| 192 | 193 × 191 | (219, 93) → (260, 126) | 0.713 ms | 0.349 ms | 0.290 ms |

Single local samples on Linux x86-64, Xvfb 21.1.12, XTEST 2.2. Each raw
image occupied 230,400 bytes. The dynamically linked probe was 21,520 bytes,
excluding system libraries. Timings exclude shared buffer setup. This tests pixel translation under different
reported DPI values. It leaves toolkit scaling, monitor transforms, actual
desktop permissions, model vision, node transport and end-to-end latency
unverified. No other platform was exercised.
