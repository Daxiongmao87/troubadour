# Attended node desktop verification

Use [the foreground panel](remote-nodes.md) in an isolated account.
These tests authorize no production change. No platform has completed
the physical acceptance matrix. A passing runner check alone does not
establish access to the logged-in user's desktop.

## Results

| Platform | Tested | Still open |
| --- | --- | --- |
| Ubuntu 24.04 x86-64, Xvfb 21.1.12, 1024 × 768 | Extracted Linux package, HTTPS pairing, authenticated WSS, MSS 10.2.0, XTEST through python-xlib 0.33, local denial, click, text, visual verification and a scripted model request | Real logind seat and local approval, lock and unlock, multiple monitors, keyboard layouts, desktop scaling |
| Wayland, libportal 0.7.1 | Simulated single-monitor grant, real GStreamer test pattern, stream change and revocation. Both requests failed closed on a private D-Bus session with no service. | GNOME and KDE compositor sessions, PipeWire capture, restore behavior. No wlroots compatibility claim. |
| Windows Server 2025, build 26100 | [Native mouse input structure size and simulated Windows calls](https://github.com/Daxiongmao87/troubadour/actions/runs/49102672970) | Interactive Windows console, DXGI, rotation, mixed DPI, SendInput, secure desktop and higher-integrity windows |
| macOS 15.8.3, Intel and Apple Silicon | [Native framework symbols through PyObjC 13.1 and simulated authorization](https://github.com/Daxiongmao87/troubadour/actions/runs/49102929195) | Real ScreenCaptureKit and Quartz, Retina and external displays, signed host identity, consent prompts and permissions after upgrade |

## Reproduce the Linux journey

Install the development requirements and the [X11 prerequisites](remote-nodes.md).
Run as an ordinary user. The test starts its own X server with TCP disabled.
Do not reuse a login display.

```sh
python tests/desktop/test_attended_x11.py
python tests/test_node_frame.py
python tests/test_node_coordinates.py
python tests/test_attended_native.py
python tests/test_attended_mac.py
```

J09-E20 covers the sharing and control settings. J09-E21 covers a private
red test window. A local refusal leaves it red. A confirmed click turns
it green. A new observation confirms the pixel independently of the click
receipt. The fixture types into its focused window and checks the input.
A live chat with a scripted model receives an untrusted image part showing
the green window. Chat history and audit rows must omit image data. The
screen lease must be released. The fixture supplies the lock state and
local approval decisions. It does not use a live inference provider.

Two runs measured the following elapsed times from the tool call through
the returned model image. Each action includes a fresh capture. The PNG is
the compressed node payload before base64. The JPEG is the encoded image
before wrapping it in a data URL.

| Operation | First run (ms) | Second run (ms) | PNG bytes | JPEG bytes |
| --- | ---: | ---: | ---: | ---: |
| First view | 191.3 | 148.8 | 10623 | 22856 |
| View after denial | 141.7 | 583.5 | 10623 | 22856 |
| Click | 209.9 | 120.0 | 10488 | 22860 |
| Independent verification | 149.8 | 116.3 | 10623 | 23274 |
| Type | 144.1 | 128.0 | 10488 | 22860 |

These observations use a local TLS connection and a simple test window.
They exclude human and inference latency. The two runs do not establish
a latency target. Compare identical content on the managed sandbox and
on LAN and WAN connections before choosing performance defaults.

## Foreground upgrade and shutdown

A separate integration run combined the foreground panel with the
[signed updater and service changes](https://github.com/Daxiongmao87/troubadour/pull/281).
A private Xvfb display showed the panel on 1.1.0, after a manual update to
1.1.1 and after an automatic update to 1.1.2. The process restarted for
each version. The node kept its enrollment and reconnected over WSS.
The test used a temporary profile and signing key. It did not approve
screen access or install a startup service.

On Linux, run `xvfb-run -a python tests/desktop/test_node_panel.py` to
check local stop and idle process termination. The child sends itself
SIGTERM after the window appears. It needs no desktop input or server
traffic to exit. The panel checks the worker at the interpreter's Tk
thread polling interval so an idle window can handle Python signals.

## Physical acceptance checklist

1. Use an approved test login on each platform. Pair the installed package
   over HTTPS. Confirm device identity, advertised outputs and separate
   grants in Settings. Check that view access alone cannot issue input.
2. Deny a request on each side. Confirm no action. Repeat with approved
   non-sensitive content. Inspect the local prompt, model request, visible
   result, audit and history. Do not publish passwords or desktop images.
3. Move the test window between displays. Change scale, lock the session,
   switch user, revoke a permission, close the panel and disconnect the
   network during separate trials. Each invalidated observation must be
   discarded. Verify no button or modifier remains held. Reobserve before
   retrying an unconfirmed action.
4. Check another account, a busy desktop, a background task and a text-only
   model. Confirm that no request falls back to a different environment.
   Repeat after a signed update with the same user profile. Record the OS,
   compositor, helper version, bytes, latency and any permission changes.
