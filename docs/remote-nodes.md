# Cross-Platform Remote Execution Nodes

Troubadour Remote Execution Nodes allow users to connect their own **Windows,
macOS, and Linux** machines directly to their Troubadour instance without SSH
setup, inbound firewall ports, or VPN configuration.

See the [desktop helper experiment](node-desktop-probe.md) for current desktop support gaps and the isolated X11 check.

## Architecture Evaluation: Transport & Client Stack

We evaluated candidate stacks against Troubadour's existing architecture
(single self-hosted FastAPI/uvicorn Python server, zero cloud relays, Dockerized
build toolchains for optional native binaries):

| Dimension | Outbound Authenticated WebSocket RPC (`/ws/nodes`) | Custom gRPC / mTLS Port |
|---|---|---|
| Reverse proxies (nginx, Caddy, Cloudflare, Tailscale) | Works natively on the existing HTTP(S) port | Often needs extra port or HTTP/2 gRPC config |
| Multiplexing, streaming & cancellation | Multiplexed JSON-RPC (`rpc_call`, `rpc_stream`, `rpc_result`, `rpc_cancel`, `heartbeat`) over one outbound socket | Native, but heavier dependency footprint |
| Existing server fit | Native FastAPI WebSocket (`server/node_routes.py`, `server/node_broker.py`) | Adds new server runtime & protobuf toolchain |

**Transport decision:** **Outbound authenticated WebSocket multiplexed RPC**
over `/ws/nodes` (`wss://` in production with TLS verification).

| Dimension | Go Static Binary | Zero-Dependency Python Reference Daemon + Optional Prebuilt Binaries |
|---|---|---|
| Runtime dependencies | None (single static binary per OS/arch) | Stock Python 3.11+ (zero pip dependencies via stdlib RFC 6455 client `ws_proto.py`) |
| Self-hosted server distribution | Requires cross-compiling or shipping 5 platform binaries | Always works out-of-the-box on every self-hosted install; packager also transparently bundles operator-provided precompiled binaries from `TROUBADOUR_NODES_BIN_DIR/<platform>/` |
| End-to-end CI verification | Requires Go toolchain installed on every CI/dev host | Tested live end-to-end on every run (`tests/test_remote_nodes.py`) |

**Client decision:** Ship a **zero-dependency cross-platform Python node
daemon** (`nodes/troubadour_node/`) with native OS keystore and service
installers, served via an instance-branded packager
(`server/node_packages.py`) that also supports bundling operator-supplied native binaries
from `TROUBADOUR_NODES_BIN_DIR/<platform>/` without per-instance compilation.

## Instance-Branded Distribution & One-Time Enrollment

1. From **Settings → Nodes → Download Node**, the authenticated user selects
   their platform (`linux-x86_64`, `linux-arm64`, `macos-arm64`,
   `macos-x86_64`, `windows-x86_64`) and downloads `troubadour-node-<platform>.zip`.
2. The archive bundles `instance.json` containing **only** the canonical server
   endpoint (`server_url`), TLS verification flag, platform metadata, SHA-256
   file checksums, and an HMAC-SHA256 manifest tag. The server holds the
   secret. A client cannot independently authenticate updates with this tag.
   **No user credentials, cookies, passwords, or device tokens are ever
   packaged.**
3. On first launch, the node calls `POST /api/nodes/enroll/start` to obtain a
   short-lived (10-minute), single-use pairing code and opens
   `<server>/#enroll=<CODE>` in the user's browser.
4. The user signs in through their normal Troubadour account flow (honoring
   configured auth/MFA/SSO) and clicks **Approve device**
   (`POST /api/nodes/enroll/approve`).
5. The node polls `POST /api/nodes/enroll/poll` once to collect a unique,
   revocable device token (`tbn_...`), stored strictly as `SHA-256` in SQLite
   (`nodes.token_hash`) and saved locally in the OS credential store
   (`macos-keychain` via `security`, `linux-secret-service` via `secret-tool`
   with `0600` XDG fallback, or Windows current-user private storage). The
   enrollment session is immediately marked consumed (`410 Gone` on replay).
6. Subsequent launches reconnect automatically with exponential backoff and
   heartbeats without repeating account login. Revoking a node in **Settings →
   Nodes** closes the socket immediately (`4001`) and rejects future
   connections until explicit re-enrollment.

Reconnect delays start at 2 s and double per attempt, with equal jitter so a
fleet of nodes does not reconnect in lockstep. Two caps apply, because the two
failure modes are different problems. A connection that is established and then
drops at once grows to 120 s: only a session that stays up for 60 s counts as
proof the link is healthy again, so a flapping link stops hammering the server.
A server that never answers at all keeps the older 30 s cap, so a node still
comes back promptly after a server restart or update instead of waiting out a
long flap delay. Revocation and expiry are unaffected: they clear the token and
halt the daemon.

## Updating a paired node manually

Settings → Nodes shows the last version reported on connection. An offline
device may have changed since then. An unknown version means the server
has no version to display. Neither value indicates update availability.
Signed releases can also update a node automatically when idle; see
[node updates](node-updates.md) for that policy and its manual fallback.
When multiple idle devices have verified offers, Settings offers **Update all
eligible nodes**, submitting each card's displayed digest and showing its own
progress or rejection (busy, leased, reserved or active devices are refused).

1. Use **Download Node** on the same trusted instance. Match the OS and CPU
   architecture. Keep the previous package and record its installation path,
   server URL and OS user. Wait for active work to finish.
2. Stop the node on the device, including its startup service if used. If
   Windows still locks a file, leave the installation intact and check for
   another running copy before retrying.
3. Preserve the credential store and state directory. Check for an explicit
   `TROUBADOUR_NODE_STATE_DIR` before using these defaults.
   - Windows uses `%LOCALAPPDATA%\TroubadourNode`.
   - macOS uses `~/Library/Application Support/TroubadourNode`.
   - Linux uses `$XDG_CONFIG_HOME/troubadour-node` or `~/.config/troubadour-node`.
4. Keep state outside any folder being replaced. Unpack into a clean folder
   at the original path so the existing service can find the launcher.
   Start the node under the same OS user with the same URL. On macOS check
   desktop permissions again before resuming desktop work.
5. Verify that the same device returns online with the expected reported
   version and permissions. If prompted to pair again, stop and check the
   URL, account and state path. If startup fails, stop the new copy and
   restore the previous package at its original path with the preserved state.

## Security Model & Least Privilege

- **Least privilege by default:** newly paired nodes enable **only** `sysinfo`.
  `fs_read`, `fs_write`, `file_transfer`, `shell_readonly`, `shell`,
  `app_launch`, and `desktop` all default to `false` with `allowed_paths: []`.
- **Dual enforcement:** every operation is authorized server-side
  (`server/node_broker.py`) **and** re-checked node-side
  (`nodes/troubadour_node/handlers.py`) against the intersection of synced
  permissions and resolved canonical `allowed_paths`.
- **Unrestricted shell disclosure:** enabling `shell` permits arbitrary
  terminal commands that can bypass filesystem-level `allowed_paths`
  restrictions unless OS-enforced isolation is used. The UI displays an
  explicit warning whenever `shell` is enabled.
- **Desktop & OS permissions:** remote desktop commands never bypass macOS
  Screen Recording/Accessibility or Linux/Windows user-session permissions and
  explicitly report unavailable/unsupported capabilities.
- **Audit trail:** every connection, policy change, authorization refusal, and
  RPC call is persisted in `node_audit` (`GET /api/nodes/{id}/audit`).

### Sharing a screen with the model

Check the [platform tests and known gaps](desktop-acceptance.md)
before enabling a helper. Keep the test account separate from production.

In a live chat, `node.exec` with `desktop.screenshot` asks for permission
to send one screen image from the selected node to your configured model
provider. Close private windows before allowing it. A standing grant for
other node operations does not authorize sharing. A background job,
subagent or text-only chat cannot request a screen this way.

Under **Settings → Nodes → Standing screen approval**, the signed-in
account can opt in to offering **Allow always** on live chat and Approvals
cards. This is off by default, including for existing accounts. Enabling
it does not itself authorize any screen access: approve the first request
for each node, operation (view or input), and configured endpoint/model.
View permission never grants input, and neither grant authorizes another
node, another provider or other node tools. Each permitted capture may
send a private screen image to that provider. Disabling the option erases
standing screen grants and invalidates pending standing offers; choose
**Allow** for a one-time request instead. Turning off node sharing or
control removes the corresponding standing grants, too. Local attended
confirmation, leases, fresh frame checks, vision and live-chat restrictions
still apply. An input already dispatched may have happened before a
withdrawal; the agent does not claim that it was undone, and discards a
standing-authorized frame if the grant has been withdrawn before it returns.

The authenticated account's setting is read/written at
`GET /api/nodes/screen-policy` / `PUT /api/nodes/screen-policy` with
`{"standing": true}` or `{"standing": false}`. It is not an agent-editable
setting. The approval decision and its scoped grant commit together.

In **Settings → Nodes → Permissions & allowed paths**, **Share screen**
allows an approved capture. **Control screen** is a separate grant that
requires screen sharing and an active input helper. Existing view grants
never enable control. Turning off sharing cancels pending desktop requests
and clears both grants. Enabling sharing again restores only view access.

For an attended foreground session, set `TROUBADOUR_DESKTOP_PANEL=1` in
the node process environment before starting the usual launcher. Install
Tk for that Python interpreter. The window identifies the device and server
and shows the last screen request. Minimize it to refuse new screen requests.
**Pause** interrupts active work locally. **Resume** clears only that local
pause. **Stop node** or closing the panel ends the connection. Background
services do not open this window by default.

The node needs a working capture command. The chat
holds the desktop lease during capture. The broker checks the existing
10 MiB raw transfer boundary, PNG content, dimensions and session before
returning a frame. The vision encoder uses the same JPEG conversion as
sandbox images. Chat history records the node ID and native dimensions.
The model sees a separate image with an untrusted-content label. The frame
is absent from stored chat and audit results. Model responses may still
describe visible information.

### Attended Linux X11 sessions

Install Tk and, in the Python environment used by the launcher,
`python3 -m pip install mss==10.2.0 python-xlib==0.33`. Run the launcher
in the foreground as the logged-in user with `TROUBADOUR_DESKTOP_PANEL=1`.
The panel requires an active local X11 session that logind reports as
unlocked, with the same user and display. XTEST and MIT-SHM must be
available. A root process, remote session or XWayland cannot use this
helper. The node checks the session again before input and capture.

Choose a display listed by `env.list` when there are multiple outputs.
Each request asks for confirmation on the local screen, including the
follow-up capture for an action. Read the proposed coordinates or text.
Deny the request if the intended window has changed. Moving or restacking
a window can invalidate an observation. Pause or close the panel to stop.

X11 uses root pixels for both capture and input. Text entry supports
printable symbols mapped directly or with Shift on the active keyboard.
The focused window must fit on the selected display. The helper refuses
unmapped characters and leaves clipboard contents and keyboard maps alone.
It does not handle key combinations or drag gestures.

The panel refuses a click point that lands on its own always-topmost
window, rechecks the pointer and window layout between motion and press,
and keeps confirmation dialogs on the Tk thread. A loginctl probe that hangs
is bounded to 5 seconds. Typed text is bounded by the existing 10 MiB node
transfer boundary and shown truncated in the confirmation dialog; if typing
stops partway (pause, focus change or cancellation) the error reports how
many characters were sent.

To exercise an isolated display, install Xvfb, xauth and the development
requirements, then run `python tests/desktop/test_attended_x11.py` as an
ordinary user. The fixture extracts a node package and uses HTTPS and WSS.
It substitutes the logind state and local yes/no responses. Test physical
lock transitions and real prompts separately on the intended desktop. CI's
`tests (desktop X11)` job runs this suite, the simulated Wayland portal suite
(`tests/desktop/test_wayland.py`) and `tests/desktop/test_node_panel.py`.

### Attended Wayland sessions

The experimental foreground panel uses the desktop portal when
`WAYLAND_DISPLAY` is set. Install the desktop's ScreenCast and RemoteDesktop
portal backend, PipeWire, GStreamer with pipewiresrc, videoconvert, pngenc
and appsink, and the Python GI bindings for Xdp and Gst. Run as the local
unlocked desktop user with the panel visible. Do not start a second
X11 helper through XWayland.

On KDE Wayland, install `kscreen-doctor` for pointer control. The node runs
`kscreen-doctor -j` to detect changes in display layout or scale before
clicking. Without this tool, sharing is view-only.

Choose `portal` as the display and pick one monitor locally. The node asks
for the pointer only when both grants allow control. If the portal lacks
RemoteDesktop, use view-only sharing. The node accepts a click in the
selected stream's logical coordinate space and requires a new view if
the stream changes. Keyboard input and nonuniform scaling are unsupported.

The helper keeps the portal session only in memory for further approved
clicks. It never saves a restore token. A new view asks for a fresh grant.
Pause, disconnect or change permissions to close the session. If the
compositor closes the session, request a new view. No persisted approval
is assumed across desktop implementations. Physical GNOME and KDE tests
are outstanding. The protocol tests use simulated grants and GStreamer
video test patterns.

### Attended Windows sessions

Run the Python launcher in the local console with
`TROUBADOUR_DESKTOP_PANEL=1`. Install Tk, Pillow and `dxcam==0.3.0` for
that interpreter. Choose the advertised DXGI output name. Each capture
and click needs local confirmation. The helper uses desktop duplication
and physical screen coordinates. It refuses Session 0, disconnected
sessions and non-default input desktops. A blocked or partial SendInput
request is unconfirmed. Do not elevate the node. Inspect the actual
screen before repeating an action.

This experimental backend supports clicks only. Restart the foreground
panel after changing adapters. The protocol checks use simulated Windows
calls. Hardware capture, lock transitions and integrity boundaries need
an interactive console test before deployment.

### Attended macOS sessions

Use macOS 14 or later with Tk, `pyobjc-framework-ScreenCaptureKit`
and `pyobjc-framework-ApplicationServices` installed for the node's
Python interpreter. Run the panel in the foreground under the logged-in
user. Grant Screen Recording to the application hosting the interpreter
in System Settings. Grant Accessibility separately only if clicks are
wanted. Restart the panel after changing permissions. Keep the same
signed host application and interpreter when updating.

Select the display ID from the node's advertised outputs. The helper
maps captured pixels to display points and submits locally confirmed
clicks through Quartz. It refuses capture if the console user changes
or the session reports a lock. Check the resulting frame. A posted
event does not guarantee that an application acted on it.

This experimental adapter has no separately signed native helper.
Physical Retina and external display behavior, privacy prompts and
permission retention after updates require interactive testing.

### Acting on an observed screen

With an interactive helper, select a display by passing its advertised
`display` name in `desktop.screenshot` parameters. A control-capable frame
includes a fresh `frame_id`. In the next response, request one
`desktop.input` action with this ID and either `action: "click"` plus
zero-based preview coordinates `x` and `y`, or `action: "type"` plus
`text`. The chat asks again before an action and its follow-up screenshot.
Typed text is visible in the chat tool request. Keep secrets out of it.

The helper returns a PNG with a `screen` object. Its `display` identifies
the selected display, `generation` identifies the display configuration,
`origin` gives signed logical offsets, and `scale` gives native pixels per
logical unit. Each `frame_id` is a new 32-digit lowercase hexadecimal ID.
The server maps preview coordinates using the actual JPEG and PNG sizes,
then applies scale and origin. The helper must verify the observation
before acting. The resulting screenshot must have a new ID on the same
display and configuration. If confirmation fails, inspect the current
screen before trying again. A reconnect, another chat taking control,
a policy update or a local interruption invalidates the prior observation.

## Unified Execution Environments & Project Scheduling

`agentcore/exec_env.py` exposes one common discovery and targeting surface for
both the managed Linux sandbox (`id="sandbox"`) and authorized remote nodes
(`id="node:<id>"`):

- `env.list` (`read`): lists the managed sandbox and every remote node owned by
  the current account with OS, architecture, live status (`online`, `paused`,
  `offline`, `revoked`), capabilities, permissions, active leases, and the
  `timeouts` block described below.
- `node.exec` (`read` for read-only ops, `write` for mutating ops, and one-time
  approval for screen requests): targets a
  specific `node_id` explicitly.
- **Strict non-substitution:** if a targeted remote node is offline, paused,
  revoked, at capacity, or missing a permission, execution fails explicitly and
  **never** silently falls back to the managed sandbox or another node.
- **Leases & user interruption priority:** `NodeBroker.reserve_node` enforces
  per-node concurrency limits (`max_concurrent`) and **exclusive desktop
  leases**. Pressing `Ctrl+C` locally on the node (or clicking **Pause** /
  **Disconnect** / **Revoke** in Settings → Nodes) cancels in-flight commands
  and preempts active leases immediately.

## Timeouts: the time a call declares is the time it gets (#296)

One number, chosen by the caller, bounded by policy, honoured by every hop. The
server no longer waits a duration of its own choosing while the node waits
longer for a reply nobody is listening for.

- **The caller declares the duration.** `node.exec` passes `params.timeout`
  (seconds) to the node, and the broker waits that long too, plus a grace of
  `RPC_TIMEOUT_GRACE_S` (5 s) for the node to stop the command and report what
  it did; if that deadline passes without a reply, the broker sends `rpc_cancel`
  and waits up to one more `RPC_TIMEOUT_GRACE_S` (5 s) for the node's stop
  report before declaring the disposition unconfirmed (so an unresponsive node
  can spend up to two grace windows beyond the declared timeout). A programmatic
  caller may declare the same thing with `NodeBroker.call(timeout=...)`; if both
  are given, the longer intent wins and is forwarded to the node.
- **A call that declares nothing is bounded by the node, not by a broker
  default.** Every node advertises its own timing policy in its capabilities -
  `timeout_max_s` (300 s in the shipped node, `handlers.py:
  MAX_COMMAND_TIMEOUT_S`) and `timeout_default_s` (what a command that declares
  nothing gets: 60 s for `shell`, 30 s for `shell.readonly`) - and an undeclared
  call is given that ceiling plus the same grace. The broker's own 30 s default
  is gone; it abandoned commands the node was still allowed to run.
- **The limit is the smaller of the two ceilings, and it is discoverable.**
  `env.list` returns, per node, a `timeouts` block: `max_timeout_s` (the largest
  `params.timeout` this node accepts), `node_max_timeout_s`,
  `broker_max_timeout_s` (`TROUBADOUR_NODE_RPC_MAX_S`, 0 for none of the
  server's own), `grace_s`, `undeclared_timeout_s`, and `policy`, the sentence
  saying which two numbers were compared.
- **The ceiling bounds one RPC, whatever the op does, and it is not close to
  what an op needs.** Every node handler is bounded by its own contract: a
  transfer is at most 10 MiB (`MAX_TRANSFER_BYTES`), command output at most
  64 KiB (`MAX_OUTPUT_CHARS`), a screenshot command has 10 s, and a command runs
  for at most `MAX_COMMAND_TIMEOUT_S`. `TROUBADOUR_NODE_RPC_MAX_S` is compared
  with the node's ceiling and the smaller wins, so it can tighten what your nodes
  allow but never widen it - raising a node's own bound means its
  `MAX_COMMAND_TIMEOUT_S`.
- **An over-ceiling timeout is refused at the moment of the call**, naming the
  requested and the permitted value and how to raise it, and nothing is sent to
  the node. It is not a timeout that looks like a hung command 30 seconds later.
- **A timeout says what became of the remote process, in fact.** The node is the
  only party that can see it, so the node decides the wording: it stops the
  command's whole process group (`start_new_session` + `killpg`, `taskkill /T`
  on Windows, because `proc.terminate()` reached only the direct child and left
  a backgrounded job running), waits for the exit, then enumerates the group.
  `pid 4321 terminated (exit rc -15); no process from its process group is left`
  means retrying is safe; `pid 4321 is STILL RUNNING ... - inspect it before
  retrying` says the opposite, with the surviving pids. When the node never
  answers the cancel, the broker says exactly that - it did not observe a
  disposition, so it does not claim one.
- **Work that finishes inside the grace window is returned, not discarded.** A
  command that completed while the broker was waiting for it to be stopped comes
  back as a normal result instead of being thrown away at the deadline.

## Optional Startup Service

- **Linux:** `./troubadour-node.sh --install-service` (installs
  `~/.config/systemd/user/troubadour-node.service`)
- **macOS:** `./troubadour-node.command --install-service` (installs
  `~/Library/LaunchAgents/org.troubadour.node.plist`)
- **Windows:** `.\troubadour-node.bat --install-service` (generates
  `install-troubadour-node-task.ps1` for per-user logon Scheduled Task)
- Pass `--uninstall-service` to remove startup persistence cleanly.
