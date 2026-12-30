# Security

Troubadour hands an AI agent a shell, a browser and your files, so it deserves
a clear statement of what it protects and what it does not.

## Reporting a vulnerability

Please report problems **privately**, not in a public issue: use *Report a
vulnerability* under this repository's **Security** tab (GitHub private
vulnerability reporting). Include what you found, how to reproduce it and the
version or commit. You will get an acknowledgement, and a fix or a decision
before anything is disclosed.

## First owner

For an empty database use the [host-issued setup code](README.md#quick-start)
before starting the server. Without that step the existing source defaults
allow open registration and the first registrant becomes owner. Use a private
terminal. Anyone holding an unused code before expiry can claim the account.
Only the digest and expiry are stored. Reissuing replaces the digest. A claim
creates the owner and consumes the code in one database transaction.
Registration remains closed after expiry and after the claim. Never put the
code or provider key into a URL. Use loopback or HTTPS.

Setup checks the provider address against the server policy and connects
directly to the first resolved address, keeping the original HTTP Host and
TLS identity. It does not use environment proxies or netrc credentials.
Only the original provider URL is saved. Regular chat networking is unchanged.

## Threat model

Troubadour is designed for **one household or team on a network they trust**.

| Boundary | What holds it |
|---|---|
| One account from another | The account: every query is scoped by the signed-in user, WebSocket chats refuse foreign chat ids, the secret vault is keyed by account. Model endpoints are SSRF-guarded for every account including the owner by default (`TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none`, redirects disabled; specific local hosts require an explicit host-side `TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS` allowlist). |
| Account creation | `TROUBADOUR_REGISTRATION` (`open`, `invite-owner`, `invite-user`, `closed`) plus a live owner-only control in **Settings → Access & invites**; invite tokens are single- or bounded-use, expiring, revocable, and stored SHA-256 hashed. |
| The agent from the host & LAN | A single Docker container per account (not privileged, no Docker socket, memory/CPU/pids limits, `enable_icc=false`, explicit public DNS, one bind mount for that account's files, primary noVNC published on `127.0.0.1` only). Isolated per-project desktop sessions (`DISPLAY=:2..:N`) run inside the same account container with separate `Xauthority`, `XDG_RUNTIME_DIR`, D-Bus, and browser profiles, proxied only through owner-authenticated `/desktop/sessions/{session_id}/...` routes over the internal container bridge with zero new host-exposed ports. Runtime selection and host firewall rules are separate controls. Verify both on the target host using the [runtime assessment](docs/runtime-assessment.md). |
| A web page from your session | The session cookie is `HttpOnly` and `SameSite=Lax` (and `Secure` over https). State-changing requests and WebSocket handshakes from another origin or site are refused; the app's pages carry a Content-Security-Policy; user-uploaded files and HTML/SVG workspace previews are served under `Content-Security-Policy: sandbox`. |
| Password guessing | scrypt password hashes; wrong passwords are throttled per client and email (default 8 per 10 minutes). |
| Data at rest | The SQLite database, the vault and each sandbox's VNC password are mode `0600`. |

**Not** in scope: an anonymous visitor on the public internet, a hostile account
holder on the same server, and a compromised host.

## Event webhooks

The signed delivery endpoint authenticates the exact body, trigger ID and
delivery ID using HMAC-SHA256. It does not trust a session cookie as proof
of delivery. The sender and host need the shared key. Webhook keys are
stored in the server database in clear text, separate from agent tools and
the sandbox. Protect database backups accordingly. Local script capabilities
are separate. Follow the [webhook guide](docs/architecture.md#signed-webhook-delivery)
for setup, retries and revocation.

## Feed research

If you configure `TROUBADOUR_SEARCH_URL`, the server fetches pages that search
results name. Those addresses are untrusted, and the fetch runs from inside your
network, so `server/research.py` treats it as an SSRF surface: it speaks only
http(s), refuses any address that is not public **after the socket connects**
(a name that resolves to a public address when checked and a private one when
used is caught), re-checks every redirect, ignores proxy variables, reads a
bounded amount of text and keeps only plain text. The search endpoint itself is
yours and may be private. Cards the model writes can link only to a page it was
shown; any other link is removed.

A card's picture is the source page's own `og:image`, fetched by the same
guarded fetcher, then treated as hostile bytes: image types only, 5 MB read
cap, a 40-megapixel decode limit (a decompression bomb is refused, not decoded),
a minimum size (no logos or tracking pixels), and re-encoded to a plain JPEG so
no metadata or appended payload survives. It is served inline only as an image
with the sandbox CSP. Set `TROUBADOUR_RESEARCH_IMAGES_MAX=0` for no pictures.

Web search is built in (the ddgs library, in this process; no service listens).
It sends the Feed's topic words and the assistant's `web.search` queries to
public search engines (Bing, Yahoo and others) from this server's address.
`web.read` and the Feed's page reads go through the guarded fetcher above.
`TROUBADOUR_SEARCH=off` turns all of it off.

## Known limits (read these before exposing it)

- **The agent runs untrusted code.** It reads web pages and files, so a prompt
  injection can make it run commands. Inside its container it is root. The default deployment shares the host kernel.
  Kata uses a virtual machine. gVisor (`runsc`) supplies a userspace
  application kernel and can run without virtualization. Neither choice
  alone establishes a network policy or hides credentials supplied to a process:
  set `TROUBADOUR_SANDBOX_RUNTIME` to the strongest runtime the host supports
  and verify what each container actually got (`docs/runtime-assessment.md`),
  run `sudo ./scripts/sandbox_firewall.sh apply` for the host-side network
  policy (rule order matters), and see `docs/credential-broker-spike.md` (#20)
  for the credential question.
- **Approval cards are the main control, and *Allow always* is permanent.** It
  grants a tool (for example `shell`) for the account with no screen to revoke
  it yet. Prefer *Allow once*, or the `cautious` policy, for shell and
  filesystem writes.
- **The desktop proxy shares the app's origin.** `/desktop/*` relays whatever
  the sandbox's noVNC port serves. Code running in the sandbox can replace that
  page, and script on it would run with your session. Treat sandbox compromise
  as account compromise.
- **API keys are stored in clear text** in the database (it is `0600`; the API
  never returns them). Anyone who can read the file can read the keys. Use
  endpoint keys you can revoke.
- **Server-side LLM requests and shared owner endpoint.** By default
  (`TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none`), **every** account including
  the owner is blocked from pointing `base_url` / `subagent_base_url` at
  loopback, RFC1918, CGNAT, or link-local addresses (checked at save time and
  again at request time, with HTTP redirects disabled for all accounts). To
  connect to a specific local/LAN model host, allowlist it explicitly in host
  configuration (`TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS=127.0.0.1,...`). The
  hostname form trusts that name and its DNS answers. For a fixed private
  destination, list the address instead. Setup resolves and pins the address
  for each probe and does not follow redirects during discovery, chat or
  capability lookup. The owner may opt in to share their configured endpoint read-only with invited
  members; sharing never exposes the owner's URL, API key, or model name to
  members.
- **No TLS and no rate limit on the whole API.** Terminate TLS at a reverse
  proxy. Only password guesses and (optionally) sign-ups are throttled, and the
  counters live in memory, so a restart clears them.
- **Registration defaults to `open`** for single-LAN first boot, and can be
  switched live to `invite-owner`, `invite-user`, or `closed` from
  **Settings → Access & invites** or `TROUBADOUR_REGISTRATION`. Every account
  gets a sandbox container.
- **Passwords need only 6 characters.**
- **Remote execution nodes (`docs/remote-nodes.md`).** Downloaded node packages
  embed only the canonical server URL and manifest signature — never user
  credentials, cookies, or pre-authorized tokens. Pairing uses a short-lived,
  single-use browser enrollment exchange that issues a unique revocable device
  token stored hashed (`SHA-256`) in SQLite and persisted in the host OS
  credential store (`0600` fallback). Permissions default to least privilege
  (`sysinfo` only) and are enforced both server-side and node-side with audit
  logging. Sharing a node screenshot with the model provider requires
  one-time permission in a live chat. Treat the screen as untrusted input.
  Screen control has a separate grant. Removing screen sharing also revokes
  control and cancels pending desktop requests. Use the optional foreground
  panel to interrupt a session locally. Check the selected monitor, target
  window and proposed action before confirming. Typed text is part of
  the chat request and can be stored. Keep secrets out of these requests.
  The model may repeat visible information in its response. A capture
  grant can expose other applications and notifications on that display.
  The panel and input checks cannot isolate an untrusted local application
  from other clients on the same X11 display. Close unrelated windows and
  use a dedicated test login. If an action loses confirmation, inspect
  the result before another attempt. See the [desktop test matrix](docs/desktop-acceptance.md)
  for unverified session, permission and platform behavior.
  A provider may retain images under its own terms. Enabling **Unrestricted shell** on a remote node allows commands
  that can bypass filesystem-level `allowed_paths` restrictions unless
  OS-enforced isolation is used.
- **Dependencies:** `requirements.txt` pins the direct dependencies; run
  `pip-audit -r requirements.txt` before each deployment.

## Hardening checklist for anything beyond a home LAN

1. `TROUBADOUR_BIND=127.0.0.1` and a reverse proxy with TLS that forwards
   WebSockets and preserves `Host` (or set `TROUBADOUR_TRUSTED_ORIGINS`).
2. Set `TROUBADOUR_REGISTRATION=invite-owner` (or `closed` +
   `python -m server.adduser EMAIL`); keep
   `TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none` (the default) and allowlist
   any trusted local inference host via `TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS`.
3. Run `sudo ./scripts/sandbox_firewall.sh apply` on the host (and persist it
   across reboots) to block sandbox-to-host, sandbox-to-sandbox, and
   sandbox-to-LAN/overlay traffic while keeping outbound internet open.
4. Run the server as an unprivileged user; keep `data/` and the sandbox root on
   a disk only that user can read.
5. Choose the strongest sandbox runtime the host supports - Kata where
   virtualization is available, otherwise gVisor (`runsc`), otherwise rootless
   Docker - with `TROUBADOUR_SANDBOX_RUNTIME`, then verify the runtime each account
   container actually got and review firewall rules for both address families
   (`docs/runtime-assessment.md`). Keep the host patched.
6. Install from `requirements.txt` into a virtualenv and re-audit it regularly.
7. Back up `data/` (database and vault) and the sandbox root.

## What the project checks

Every commit is covered by the suites under `tests/` (run
`python3 tests/run_all.py`); `tests/test_security_hardening.py` pins the origin
checks, headers, throttles and cookie flags, and `tests/test_vault_scope.py`,
`tests/test_tool_safety.py` and `tests/test_account_hygiene.py` pin account
scoping and tool safety. The repository history was scanned for credentials
(gitleaks and pattern searches) before publication.

## Staged extension packages

Only trusted server code can call the [registry](docs/extension-sdk.md).
Packages stay in account-scoped database rows. The registry never extracts
files, imports Python, installs dependencies or dispatches tools. Manifest
declarations are requests. The digest identifies content and does not
prove provenance. Keep the API private until worker isolation, resource
enforcement and emergency shutdown are verified. Package parsing and
inventory use server memory and database space.

The internal extension dispatcher needs a trusted local image with no
embedded credentials or untrusted entrypoint dependencies. It rejects
mounts, runs without network access beyond loopback and receives no
desktop files or host service credentials. Treat returned JSON as data.
The Docker daemon, host kernel, selected image and approval callback
remain trusted. Resource enforcement depends on working Linux cgroups.
Before a package runs, the worker reads the created container back from the daemon and
refuses to run when a control it asked for is missing or weaker, or when the record
carries reach it never asked for: a process, IPC, hostname, user or cgroup namespace
mode that is not empty/private (empty accepts the daemon default, which can be
userns-remap or a host cgroup namespace on cgroup v1 hosts), a host device, device
request or device cgroup rule, a writable path, an added group, a restart policy other
than none, or a cgroup taken from another container. Nor may it hold a control the
worker never names: a host config mount, a container-id file, a volume driver, a
container link, published ports, extra hosts, DNS settings, sysctls, ulimits, runtime
annotations, an injected init process, CPU shares, a CPU or memory node set, real-time
CPU scheduling (which is scheduled outside the quota the package declared), a memory
reservation or block IO controls. A stock daemon records every one of those empty, null
or zero, so a value means a client, a wrapper or an API default put it there.
Daemon-owned defaults - shm size, OOM score, storage options and the OCI runtime
identity - stay with the operator, who owns the daemon, and a daemon set to add controls
to every container is a host this dispatcher refuses, by name. That record is what the
daemon promised, so read the real cgroup controls with `python3
tests/_extension_docker.py IMAGE_ID` on the host that will run workers; the same probe
shows the container cannot see host processes and does not carry the host hostname. A
refusal names the control and leaves the active version unchanged. The worker deletes
the container before it returns a result and confirms the deletion with the daemon's own
container list, not with the exit code of the delete command: a delete that failed over
a container the daemon no longer holds has stopped the package, while a container it
still holds - or a daemon that cannot answer - has not, and is reported as a failed tool
call that keeps the container registered as active so a later suspension or grant
removal retries the deletion; suspension cannot be resumed while that worker remains
active. A server crash loses its in-memory worker list. Review remaining containers
before resuming after a crash.
Suspension cannot undo a committed external effect.
Only a signed-in account can grant one of its staged package digests.
The grant covers one immutable tool version, including its declared
resource requests. Only trusted server code stages packages. Operators
must inspect the source and resource settings before staging and must
configure positive extension resource maxima; declarations above any
maximum are refused at grant and worker creation. For chat installations the
account holder must inspect the source and resource settings before
allowing execution. A managed installation verifies project ownership,
reviewed digest and stakeholder acceptance. The caller can request a
standalone installation instead. Check the approval text and deny it
when a project review is required. A passing probe is no security
guarantee. Operators providing packages directly must review them too.
Do not
stage unreviewed packages or mount host data into the worker image.
Revocation cancels workers for the removed version and invalidates
outstanding account leases. Requests already sent cannot be recalled.
Tool input and output may contain conversation data and are recorded
in history. No privileged host capabilities are offered to workers.

Treat saved extension displays as untrusted claims. The server supplies
the package identity and digest. Cards accept only flat statistics,
progress and charts under the existing card limits. They cannot supply
interactive commands, external resources or scripts. Revoking a grant
does not remove output already saved to the conversation.

## Release publishing

The release workflow is the only CI path with write grants. Its read-only `gate`
job checks CI and Security evidence for the exact tagged commit, while the
`github-release` job alone holds `contents: write`, `id-token: write`,
`attestations: write` and `packages: write`. It signs the checksum manifest,
pushes the tested Linux amd64 desktop image to GHCR, and publishes only after
the downloaded manifest and registry digest verify against the gated commit.
Pull request dry runs hold `contents: read` only and skip registry access and
signing.

The Safe Mode endpoints accept the current session's account only.
A stale generation cannot resume after another pause. A successful pause
rejects new dispatches. Check the active count before assuming every
worker exited. Neither web nor Android should serve cached status.
