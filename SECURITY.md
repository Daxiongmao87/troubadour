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
| One account from another | The account: every query is scoped by the signed-in user, WebSocket chats refuse foreign chat ids, the secret vault is keyed by account. This is application-level separation, not a multi-tenant security boundary. |
| The agent from the host | A Docker container per account (not privileged, no Docker socket, memory/CPU/pids limits, one bind mount for that account's files, noVNC published on `127.0.0.1` only). |
| A web page from your session | The session cookie is `HttpOnly` and `SameSite=Lax` (and `Secure` over https). State-changing requests and WebSocket handshakes from another origin or site are refused; the app's pages carry a Content-Security-Policy; user-uploaded files are served under `Content-Security-Policy: sandbox`. |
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
  isolation is the only wall; for anything beyond a trusted LAN run Docker in
  rootless mode or use a VM-backed runtime (gVisor, Kata) and restrict the
  sandbox network's egress.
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
- **Server-side requests go where an account tells them to.** The model endpoint
  and sub-agent endpoint are per-account URLs the server calls, so a signed-in
  user can make the server request internal addresses. Another reason not to
  open registration to strangers.
- **No TLS and no rate limit on the whole API.** Terminate TLS at a reverse
  proxy. Only password guesses and (optionally) sign-ups are throttled, and the
  counters live in memory, so a restart clears them.
- **Registration is open by default**, because the default deployment is a home
  LAN. Every account gets a sandbox container.
- **Passwords need only 6 characters.**
- **Dependencies:** `requirements.txt` pins the direct dependencies; run
  `pip-audit -r requirements.txt` before each deployment.

## Hardening checklist for anything beyond a home LAN

1. `TROUBADOUR_BIND=127.0.0.1` and a reverse proxy with TLS that forwards
   WebSockets and preserves `Host` (or set `TROUBADOUR_TRUSTED_ORIGINS`).
2. `TROUBADOUR_REGISTRATION=closed`; create accounts with
   `python -m server.adduser EMAIL`. If it must stay open, set
   `TROUBADOUR_REGISTER_PER_HOUR`.
3. Run the server as an unprivileged user; keep `data/` and the sandbox root on
   a disk only that user can read.
4. Docker: rootless if you can; restrict egress from the `troubadour` network;
   keep the host patched.
5. Install from `requirements.txt` into a virtualenv and re-audit it regularly.
6. Back up `data/` (database and vault) and the sandbox root.

## What the project checks

Every commit is covered by the suites under `tests/` (run
`python3 tests/run_all.py`); `tests/test_security_hardening.py` pins the origin
checks, headers, throttles and cookie flags, and `tests/test_vault_scope.py`,
`tests/test_tool_safety.py` and `tests/test_account_hygiene.py` pin account
scoping and tool safety. The repository history was scanned for credentials
(gitleaks and pattern searches) before publication.
