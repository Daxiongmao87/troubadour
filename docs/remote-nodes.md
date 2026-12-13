# Cross-Platform Remote Execution Nodes

Troubadour Remote Execution Nodes allow users to connect their own **Windows,
macOS, and Linux** machines directly to their Troubadour instance without SSH
setup, inbound firewall ports, or VPN configuration.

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

## Updating a paired node manually

Settings → Nodes shows the last version reported on connection. An offline
device may have changed since then. An unknown version means the server
has no version to display. Neither value indicates update availability.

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

## Unified Execution Environments & Project Scheduling

`agentcore/exec_env.py` exposes one common discovery and targeting surface for
both the managed Linux sandbox (`id="sandbox"`) and authorized remote nodes
(`id="node:<id>"`):

- `env.list` (`read`): lists the managed sandbox and every remote node owned by
  the current account with OS, architecture, live status (`online`, `paused`,
  `offline`, `revoked`), capabilities, permissions, and active leases.
- `node.exec` (`read` for read-only ops, `write` for mutating ops): targets a
  specific `node_id` explicitly.
- **Strict non-substitution:** if a targeted remote node is offline, paused,
  revoked, at capacity, or missing a permission, execution fails explicitly and
  **never** silently falls back to the managed sandbox or another node.
- **Leases & user interruption priority:** `NodeBroker.reserve_node` enforces
  per-node concurrency limits (`max_concurrent`) and **exclusive desktop
  leases**. Pressing `Ctrl+C` locally on the node (or clicking **Pause** /
  **Disconnect** / **Revoke** in Settings → Nodes) cancels in-flight commands
  and preempts active leases immediately.

## Optional Startup Service

- **Linux:** `./troubadour-node.sh --install-service` (installs
  `~/.config/systemd/user/troubadour-node.service`)
- **macOS:** `./troubadour-node.command --install-service` (installs
  `~/Library/LaunchAgents/org.troubadour.node.plist`)
- **Windows:** `.\troubadour-node.bat --install-service` (generates
  `install-troubadour-node-task.ps1` for per-user logon Scheduled Task)
- Pass `--uninstall-service` to remove startup persistence cleanly.
