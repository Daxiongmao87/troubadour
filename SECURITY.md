# Security

Troubadour hands an AI agent a shell, a browser and your files, so it deserves
a clear statement of what it protects and what it does not.

## Reporting a vulnerability

Please report problems **privately**, not in a public issue: use *Report a
vulnerability* under this repository's **Security** tab (GitHub private
vulnerability reporting). Include what you found, how to reproduce it and the
version or commit. You will get an acknowledgement, and a fix or a decision
before anything is disclosed.

## Threat model

Troubadour is designed for **one household or team on a network they trust**.

| Boundary | What holds it |
|---|---|
| One account from another | The account: every query is scoped by the signed-in user, WebSocket chats refuse foreign chat ids, the secret vault is keyed by account. Model endpoints are SSRF-guarded for every account including the owner by default (`TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none`, redirects disabled; specific local hosts require an explicit host-side `TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS` allowlist). |
| Account creation | `TROUBADOUR_REGISTRATION` (`open`, `invite-owner`, `invite-user`, `closed`) plus a live owner-only control in **Settings → Access & invites**; invite tokens are single- or bounded-use, expiring, revocable, and stored SHA-256 hashed. |
| The agent from the host & LAN | A single Docker container per account (not privileged, no Docker socket, memory/CPU/pids limits, `enable_icc=false`, explicit public DNS, one bind mount for that account's files, primary noVNC published on `127.0.0.1` only). Isolated per-project desktop sessions (`DISPLAY=:2..:N`) run inside the same account container with separate `Xauthority`, `XDG_RUNTIME_DIR`, D-Bus, and browser profiles, proxied only through owner-authenticated `/desktop/sessions/{session_id}/...` routes over the internal container bridge with zero new host-exposed ports. Optional VM-backed runtime (`TROUBADOUR_SANDBOX_RUNTIME=kata` or `runsc`) and host-side `scripts/sandbox_firewall.sh` isolate sandboxes from the host, sibling containers, LAN, and host overlay/VPN subnets while still allowing outbound internet. |
| A web page from your session | The session cookie is `HttpOnly` and `SameSite=Lax` (and `Secure` over https). State-changing requests and WebSocket handshakes from another origin or site are refused; the app's pages carry a Content-Security-Policy; user-uploaded files and HTML/SVG workspace previews are served under `Content-Security-Policy: sandbox`. |
| Password guessing | scrypt password hashes; wrong passwords are throttled per client and email (default 8 per 10 minutes). |
| Data at rest | The SQLite database, the vault and each sandbox's VNC password are mode `0600`. |

**Not** in scope: an anonymous visitor on the public internet, a hostile account
holder on the same server, and a compromised host.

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
  injection can make it run commands. Inside its container it is root. Container
  isolation is the only wall unless you enable a VM-backed runtime
  (`TROUBADOUR_SANDBOX_RUNTIME=kata` or `runsc`) and run
  `sudo ./scripts/sandbox_firewall.sh apply` on the host so sandboxes cannot
  reach host services, sibling sandboxes, your LAN, or host overlay networks.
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
  owner may opt in to share their configured endpoint read-only with invited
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
  logging. Enabling **Unrestricted shell** on a remote node allows commands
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
5. Docker: enable a VM-backed runtime (`TROUBADOUR_SANDBOX_RUNTIME=kata` or
   `runsc`) or rootless Docker where available; keep the host patched.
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
prove provenance. Package parsing and inventory use server memory and
database space.

## Running an extension package

`agentcore/extension_worker.py` (#170) runs a staged package in a second
process. The child bounds itself before it reads any package source, and the
bounds cannot be widened from inside: rlimits can only be lowered without
`CAP_SYS_RESOURCE`, the seccomp filter cannot be removed once `NO_NEW_PRIVS` is
set, and a process cannot rejoin the namespace it left. That filter denies
every socket call -- by number, through the `io_uring` operations that can
create and drive a socket without one, and under a syscall number carrying
another ABI's alias bit -- and every call that reaches past the process:
`ptrace`, `process_vm_readv` and `process_vm_writev` (another process's
memory), `kcmp`, `userfaultfd`, `perf_event_open`, `bpf`, and the privileged
machinery a container escape begins with (modules, keyring, mounts, namespaces,
reboot, kexec, swap, accounting, syslog) -- forty-seven names, numbered from each
supported architecture's own syscall table, with any number at or past the x32
alias bit refused whatever it names. The worker gets an environment the
server composes -- `PATH`, `HOME`, `TMPDIR`, and the `LC_CTYPE` the interpreter
writes for itself -- no store,
session or credential handle, its declared cpu, address space, process count
and wall clock, and a private run directory that is removed when the call
returns. It runs on a host that cannot enforce those declarations not at all.

What this is not: a filesystem or user boundary. The worker runs as the
server's own user and can read what that user can read -- the database file
among it -- and it runs the server's own interpreter, so the packages the
server installed are importable, and so is the server's own code wherever those
paths expose it. Nothing calls the worker from a route, staging grants no
capability, and a call is refused unless the account granted the capability its
operation requires. Approval, audit, per-package cgroups, namespaced filesystem
isolation and the emergency stop are #169; registration and activation are
#171. Keep the surface closed until they land: until then a package runs only
when trusted server code asks for it, and that code, not the manifest, is the
security decision.
