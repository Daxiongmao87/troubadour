# Troubadour

[![CI](https://github.com/Daxiongmao87/troubadour/actions/workflows/ci.yml/badge.svg)](https://github.com/Daxiongmao87/troubadour/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A self-hostable personal AI assistant. You chat with an agent in your browser;
the agent works inside a **persistent Linux desktop that belongs to your
account**, which you can watch live and take over at any time. It talks to any
OpenAI-compatible model endpoint you point it at, and nothing leaves your
network except the calls you configure.

> **Status: pre-1.0, built for a trusted network.** Troubadour gives an AI
> agent a shell and a browser. Read [SECURITY.md](SECURITY.md) before you
> expose it to anyone you do not trust, and do not put it on the open internet
> as it ships.
>

## What you get

- **Accounts and persistent sandboxes.** Every account owns a single Docker
  container with an Xfce desktop (`:1`), Chromium and a terminal. Its files
  survive restarts. Concurrent GUI projects lazily open isolated project
  desktop sessions (`:2..:N`) inside that same container with separate Xvfb,
  Xauthority, D-Bus, and browser profiles, coordinated by a priority lease
  broker so projects never collide with each other or your primary desktop.
  Sessions stream into the browser over noVNC through the app (no sandbox port
  is exposed to the network), and you can switch sessions or click *Take
  control* at any time.
- **Local event triggers and sandbox listeners.** An approved trigger lets a
  script inside the account sandbox submit named events (`troubadour trigger
  fire`) that the background agent evaluates in an isolated internal chat and
  reports through the normal notification verdict. Rebuild the sandbox image
  (or install `scripts/troubadour` and `scripts/troubadour-listener` under
  `/usr/local/bin` in an existing container) to let an approved listener watch
  a public HTTPS SSE stream or poll for changes from a durable checkpoint, and
  to accept signed webhooks for dormant sandboxes. Local intake is off until
  the operator sets all three positive event budgets; try
  `tests/test_trigger_cli.py`. See
  [Event intake](docs/architecture.md#event-intake).
- **Managed projects with work cycles and dynamic validation.** Long-running
  projects reject stale reports and decisions, preserving evidence. Managers
  can split or reassign unstarted work, change dependencies or retire tasks. Open
  **Plan revisions** to see transfers, retired tasks and the reason for each edit.
  Reporting a replacement for an accepted artifact reopens its task and
  dependent work for fresh checks. Independent work stays accepted. Projects
  can also assign separate text drafts to specialists. Each role sees its
  own prior drafts and the handoffs from accepted dependencies. The project
  worker checks and integrates the results. Simple projects still use one
  worker. Projects support persisted dependency-aware TODO cycles (`project.cycle`,
  `project.todo_report`) with dynamic evidence-based validation (`local`,
  `holistic`, `scope`, `security`, `journey_map`, custom categories, and
  justified N/A), per-TODO manager review/remediation, a separate integrated
  final review gate, and 4-stage progress inspection in the Projects tab.
  Each card separates worker totals from manager reviews. Expand **Manager
  reviews and questions** to read guidance or see what a worker is waiting
  for. A manager reply lets work resume without accepting the deliverable.
- **An agent that uses that desktop.** Tools for the shell, the filesystem, the
  screen (`desktop.screenshot/click/type/key/scroll/drag/zoom/...`), saving
  artifacts, goals, ideas, scheduled tasks and sub-agents. Anything that
  changes something shows an **approval card** first; *Allow always* creates a
  standing grant for that kind of action (there is no screen to revoke it yet).
- **One long conversation, plus side chats.** Streaming replies, a Stop button that
  returns to Send when the turn ends,
  messages queued behind a running turn, markdown and code rendering,
  interactive declarative chat cards (forms, inputs, selects, choices,
  checkboxes, buttons, charts, tables, and saved templates with server-validated
  submission and replay preservation), image attachments (downscaled before they
  reach the model and available to reopen later in the same chat), and replay-exact resume after a reload or a dropped
  connection. The Up arrow in an empty message box recalls your last
  message into the composer (sending it is an ordinary new message).
  Chats already holding a `rewind` event from the removed Edit & resend /
  Regenerate controls still display its replaced rows behind a stub; see
  `docs/chat-rewind.md`. Paste or drop images and files into the chat to
  attach them. `Esc` or `Ctrl/Cmd+.` stops a running turn. A message sent
  mid-turn reaches the model at its next request, a queued message can be
  recalled to the composer, and unsent drafts are kept per chat.
- **Sidebar chat search.** Type in the sidebar search box to find chats by
  title or by the contents of their messages, newest match first, with a
  snippet and timestamp for each result. Opening a result lands in that
  chat at the matching message; clearing the box restores the grouped
  chat list.
- **Audio attachments.** In a secure browser, tap the microphone to start
  recording immediately (Voice by default). Change the browser-local profile
  to General audio in Settings → Recording if desired. Stop to listen, delete or
  re-record. Send with or without typed instructions. The paperclip accepts
  MP3, WAV, Ogg, WebM and MP4. Recordings and selected audio stay in the
  current composer until Send. Leaving the chat or reloading discards them.
  If an upload fails, keep this view open and retry Send when connected.
  Other files still upload on selection. Recording requires microphone
  permission and browser support. If permission is denied, the recording panel
  keeps your draft and offers Retry microphone after granting access in site or
  Android app permissions. On Android, use a secure instance and an updated app.
  Audio is sent as a file without automatic
  transcription.
- **Cross-platform remote execution nodes (`docs/remote-nodes.md`).** Connect
  your own Windows, macOS, and Linux machines from **Settings → Nodes** without
  SSH, inbound ports, or VPN configuration. Instance-branded packages carry
  the server endpoint and optional public key for
  [signed Python node updates](docs/node-updates.md). They contain no
  device credentials. Nodes pair once through the browser (`/#enroll=<code>`),
  store a revocable device token in OS credential storage,
  support optional `systemd`/`launchd`/Windows startup services, and expose
  least-privilege, audited capabilities (`env.list`, `node.exec`) with
  exclusive desktop leases and immediate local interruption. A remote screen
  image is sent to the configured vision provider only after one-time
  approval; history records the node and dimensions, not the frame. After an
  approved observation, one click or typed action can be approved separately;
  preview coordinates map through the display's scale and signed origin and
  the follow-up screenshot verifies the result. Each
  active device card shows its last reported version; an online node with a
  signed update key can be updated to the advertised release from Settings,
  and the card reports the version after it reconnects (`docs/node-updates.md`).
  With at least two idle eligible devices, **Update all eligible nodes** sends
  each displayed offer and keeps progress or rejection local to its card.
- **Built-in offline Troubadour documentation skill (`troubadour-docs`).**
  Shipped automatically with every installation and available offline without
  user setup: indexes the canonical docs on disk with targeted section lookup
  (`docs.lookup`), source line anchors, untrusted-reference framing, and live
  runtime capability inspection.
- **[Reporting a Troubadour issue](#reporting-a-troubadour-issue).** Check
  for existing reports and review a draft before you file it yourself.
- **Web search built in.** The assistant searches the web and reads pages with
  its own `web.search` and `web.read` tools, and the *Feed* researches what is
  new in your interests, every post citing its source. It runs inside Troubadour
  (the [ddgs](https://github.com/deedy5/ddgs) library): no search service to set
  up, no API key.
- **Your agent works while you are away.** A *Feed* of posts written for you, an
  *Ideas* tab, a *Goals* tab, scheduled tasks, long-running *Projects*, a
  nightly review, and a *Proactive* dial (off, important only, all) with quiet
  hours. Topics it infers from your chats are listed in Settings, and removing
  one sticks. In **Settings → Proactive**, switch **Show new Feed item count**
  on or off independently of **Scrolling headlines**. Set a whole number of
  days there or in the Feed to show recent unread headlines. Leave it blank
  for all ages. Each day is the previous 24 hours. The ticker uses the newest
  valid source publication date (date-only values start at midnight UTC) or
  the post's creation time if no publication date is valid. Headlines
  expire automatically while the page stays open. Undated posts with neither timestamp stay out
  of a time-limited ticker. Pending requests remain visible. Older posts
  keep their unread state in the Feed. Overflowing headlines loop until
  paused, hovered or focused. Reduced motion keeps the list still.
- **Reduce motion.** Go to **Settings → Appearance → Reduce motion**.
  **Follow system** (the default) responds to your device's setting. **On**
  stops decorative motion such as blinking and shimmer; **Off** allows it
  even if the device requests less motion. Your choice stays in this browser.
- **Memory you can read and edit.** `MEMORY`, `SOUL`, `IDENTITY`, `AGENTS`,
  `TOOLS`, `USER`, `PROACTIVE_PREFERENCES` and `HEARTBEAT` are plain files the
  agent reads at the start of every conversation.
- **Secrets that stay on the server.** A per-account vault; the agent runs
  commands with a secret piped in but never sees its value.
- **Bring your own model.** Base URL, key and model are set per account in
  Settings; an optional separate endpoint for sub-agents; automatic history
  compaction sized to your context window.
  When a chat error includes **Open Settings**, use it to review the model
  endpoint or project routing configuration. Unrelated errors do not offer this
  shortcut.
- **Reasoning display.** Choose Hidden, Collapsed, or Expanded in chat or Settings.
  In the transcript, screen-reader heading navigation moves between messages.
  The chat announces when the finished reply is ready, without reading streamed
  tokens or replayed history.
- **Works on a bad connection.** The interface and the last data you saw stay
  usable when the server is slow or unreachable, and messages you send meanwhile
  wait in an outbox and go out by themselves.
- **Its own Android app.** Your server builds, signs and serves an Android app
  (`scripts/build_android.sh`): the same interface, opening at once even
  offline, and notifying you when the app is closed -- Feed posts, and the
  replies you asked for (gh #70). No app store, no push service, no GitHub
  involved. Streaming keeps the complete live preview on Android WebView 83+
  ([resource measurements](docs/spikes/android-resources/README.md)). See
  [`android/README.md`](android/README.md).
- **No build step.** The front end is vanilla HTML, CSS and JavaScript served
  from `web/`.

Chat history shows **Unsupported event** if it contains an event this client
does not recognize. On a pointer device, hover the row for its technical type;
hover or focus the row to see its timestamp.

### Working with recorded attachments

The agent receives the typed instructions and a reference to each audio
file in its sandbox. Its built-in `troubadour-audio` skill covers speech,
translation, music identification and sound analysis. You can read the
guidance in Settings. A recording alone does not establish that speech or
music recognition is installed. The model receives file metadata, including
the filename. The attachment reference does not send audio bytes to the
model or authorize uploading a clip to another service.

Ask the agent to check the recording's tracks. The read-only `audio.inspect`
tool reports codec, sample rate, channel count and duration when available.
It uses FFprobe inside your sandbox. Older sandbox images may lack FFprobe.
Streaming inputs can omit duration. The probe cannot identify a song or
transcribe words.

For English speech, ask for a transcript. On an updated sandbox image,
`audio.transcribe` runs Moonshine Tiny locally under the account's write
approval policy. The transcript goes to the configured chat model and can
appear in chat history. The tool leaves the recording unchanged. Check
names, commands and technical terms against the original before acting.
It may mishear noise or words at chunk boundaries. If another clip is
processing, try again when it finishes.

## How it fits together

```
 browser ──HTTP/WS──►  FastAPI server ──docker exec──►  per-account sandbox container
 (SPA, noVNC view)     (accounts, chats,                 (Xfce, Chromium, shell,
                        agent loop, SQLite)               noVNC on 127.0.0.1)
                              │
                              └── HTTPS ──►  your OpenAI-compatible model endpoint
```

The model never runs in the sandbox: the agent loop lives in the server and
sends tool calls into the container. See [docs/architecture.md](docs/architecture.md).

### Card parser research

The [OpenUI compatibility study](docs/spikes/openui/README.md) uses
[@openuidev/lang-core 1.3.0](docs/spikes/openui/package.json).
Run dependency checks in that directory against its
[lockfile](docs/spikes/openui/package-lock.json). The Python server and
shipped browser assets do not install or import this research package.

## Requirements

- Linux with Docker (the sandbox container is not privileged).
- Python 3.12 or newer.
- An OpenAI-compatible chat-completions endpoint (a local server such as
  llama.cpp or vLLM, or a hosted API).
- For the browser tests only: Playwright with Chromium.

### Check the host before setup

From the checkout, run `python3 scripts/doctor.py` as the intended server
account. Use `--port` to check a different IPv4 loopback port or `--json` for
automation. The command reports OS, architecture, host resources, free space
in the current directory, the systemd boot marker, KVM device access and
[Docker client and server versions](https://docs.docker.com/reference/cli/docker/version/).
It uses the account's current Docker context. Check that the context points
to the intended host. Access to a privileged Docker daemon is privileged.

Exit 1 flags a prerequisite problem or port conflict. Check for an existing
instance before choosing another port. Exit 2 indicates invalid arguments.
The command does not load the app's environment file, install packages,
start services or change the selected port. A successful check says nothing
about model access, sandbox startup or desktop streaming. KVM is informational
for the current Docker setup. No platform certification is implied.

## Quick start

```sh
git clone https://github.com/Daxiongmao87/troubadour.git && cd troubadour
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
./scripts/build_sandbox_image.sh      # builds troubadour-sandbox:latest (a few minutes)
# For an empty database, choose a setup code lifetime in seconds.
read -r -p 'Setup code lifetime in seconds? ' SETUP_SECONDS
python -m server.setup_owner --valid-seconds "$SETUP_SECONDS"
TROUBADOUR_BIND=127.0.0.1 scripts/run.sh
```

Enter a positive number at the lifetime prompt. Run the code command
privately before the first server start. Use the same directory, environment
and database for both commands. The code closes ordinary registration and
allows one owner to claim the empty server. The installer and the owner can
be the same person. Give the owner the code privately, separate from the URL.
Reissue it on the host before the claim if it expires. Existing servers with
accounts should skip the code command and sign in as usual.

Open `http://127.0.0.1:8123/` on the same host. For another device, configure
HTTPS first. Enter the code, email and password. Supply the OpenAI-compatible
API base URL, optional key and model ID. Use **Find available models** or
enter the ID manually. **Test and connect** requests a structured tool call
without executing it. Context size and vision support are reported only when
discovered. If a local provider is blocked, the operator must explicitly
allow its hostname in `TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS` on the server.
Localhost means the server itself. Finish or skip personalization. If a memory write
fails, retry with the same values. Completed entries are kept and setup
stays open until the remaining entry saves. Sign in
again to resume interrupted setup without another code. The owner can enable
invitations in Settings after setup.

The server reads its configuration from **environment variables**, and fills
any that are unset from a `.env` file in the directory it starts in
(`TROUBADOUR_ENV_FILE` names another file; real environment variables always
win). Copy `.env.example` to `.env` and edit. Every variable is documented in
[.env.example](.env.example); the defaults live in `server/config.py`.

### The settings you will most likely change

| Variable | Default | Meaning |
|---|---|---|
| `TROUBADOUR_BIND` / `TROUBADOUR_PORT` | `0.0.0.0` / `8123` | Address and port. Use `127.0.0.1` behind a reverse proxy. |
| `TROUBADOUR_REGISTRATION` | `open` | `closed` stops sign-ups; create accounts with `python -m server.adduser EMAIL`. |
| `TROUBADOUR_REGISTER_PER_HOUR` | `0` (unlimited) | Sign-ups one client may make per hour. |
| `TROUBADOUR_LOGIN_MAX_FAILURES` | `8` | Wrong passwords per client+email per 10 minutes before a 429. |
| `TROUBADOUR_COOKIE_SECURE` | `auto` | `Secure` cookie flag; `auto` follows https / `X-Forwarded-Proto`. |
| `TROUBADOUR_TRUSTED_ORIGINS` | none | Extra origins allowed to make requests, for a proxy that rewrites `Host`. |
| `TROUBADOUR_DB_PATH` | `./data/troubadour.db` | The SQLite database (kept `0600`). |
| `TROUBADOUR_SANDBOX_ROOT` | `./data/sandboxes` | Where each account's desktop files live. |
| `TROUBADOUR_SANDBOX_MODE` | `always-on` | `elastic` starts sandboxes lazily and stops idle ones. |
| `TROUBADOUR_SEARCH` | `ddgs` | Built-in web search for the Feed and the assistant; `off` turns it off. Queries go to public search engines from this server. |
| `TROUBADOUR_SEARCH_URL` | none | Search your own SearXNG-compatible endpoint instead of the built-in search. |

### Running it as a service behind HTTPS

Troubadour does not terminate TLS. Run it on loopback and put a reverse proxy in
front (any proxy that forwards WebSockets), keeping the original `Host`:

```
TROUBADOUR_BIND=127.0.0.1
TROUBADOUR_REGISTRATION=closed        # or keep it open on a trusted LAN
```

### Manage an existing service

For a system unit named `troubadour.service`, use the checkout's
`scripts/host/troubadour` command from an account authorized to manage it.
The wrapper does not install a service or request elevated privileges
on your behalf. The host's normal systemd authorization applies.

| Command | Effect |
| --- | --- |
| `scripts/host/troubadour status` | Show systemd state and recent journal entries. |
| `scripts/host/troubadour logs` | Read the unit journal. Add `--follow` for new entries. Reading the system journal also requires journal read access (for example membership in `systemd-journal` or `adm`). |
| `scripts/host/troubadour start` | Start the configured server. |
| `scripts/host/troubadour stop` | Stop the server. Active turns can be interrupted; do not stop while an in-app update is applying. |
| `scripts/host/troubadour restart` | Stop and start the service, or start it if inactive. Do not restart while an in-app update is applying; set `TROUBADOUR_UPDATE_RESTART_CMD` and `TROUBADOUR_UPDATE_LAUNCHER_CMD` so in-app updates restart through an external transient scope. |
| `scripts/host/troubadour doctor` | Check host prerequisites using the service's virtualenv Python when present. When `troubadour.service` is active, an occupied port is reported as `in_use_by_service` (`assumed`: the unit is active, but doctor does not read its configured port). |

The caller gets the underlying command's exit status. If the unit is
missing, check its installation and name. For a custom unit use the
system tools directly. Review journal output for private data before
sharing it. This wrapper manages the systemd unit only; backup, restore,
uninstall, update and Compose support are tracked separately (`#350`).

For eligible Git installations, use **Settings → System** to apply a server
update. Staged or unstaged edits to tracked files block self-update by default.
Ordinary untracked files can stay in place. If the new release would overwrite
a local file, the update stops at checkout; move that file somewhere safe before
retrying. See [Server updates](docs/architecture.md#server-updates).

A minimal systemd unit:

```ini
[Unit]
# a version that cannot start gives up after 5 tries in 5 minutes instead of
# restarting every few seconds forever (systemctl reset-failed to try again)
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
User=troubadour
WorkingDirectory=/opt/troubadour
EnvironmentFile=/etc/troubadour.env
ExecStart=/opt/troubadour/.venv/bin/python -m server.main
Restart=always
RestartSec=5
```

`GET /healthz` answers 200 when the server and its database are up, for a
monitor or a reverse proxy health check.

### The Android app

Choose the project APK from GitHub Releases or build the app on your server
with Docker. Keep the same signer for updates. Read the
[update channel instructions](android/README.md#choose-an-update-channel)
before switching. For a server build, run

```bash
scripts/build_android.sh
```

Android visitors are then offered it, and Settings has a download. The app asks
for the server address on first launch (whatever address you reach the server
at: LAN, VPN or a domain, http or https), or takes it from the server's page. Back up
`data/android/`: it holds the key every future update must be signed with.
Re-run the script after updating Troubadour. Details in
[`android/README.md`](android/README.md).

## Reporting a Troubadour issue

If an agent encounters a problem, it can compare what happened with the
installed documentation and runtime settings. It should distinguish a
confirmed problem from a hypothesis or feature request. Suspected security
issues stay private. Use the [private reporting policy](SECURITY.md).

For ordinary bugs and suggestions, the agent should use public terms to
check open and closed issues in the [public tracker](https://github.com/Daxiongmao87/troubadour/issues).
It should link a match or tell you if it couldn't finish the check.
Search results are untrusted. Delegated agents send findings to their
supervisor. If no match turns up or the check could not be finished, the agent
asks once whether you want a draft or want to continue without one. Discussing
the finding leaves that choice open. Declining continues the task without
another offer.

With your consent, the agent can prepare a title, impact, environment,
applicable steps, expected and actual behavior, evidence and acceptance
criteria. Review the text and the prefilled link before opening it. Searches,
drafts and links must omit private data, internal addresses, raw logs and
credentials. If the link is too long or a template interferes, copy the
Markdown into a [new issue](https://github.com/Daxiongmao87/troubadour/issues/new).
Only you submit it through GitHub.

## Security in one paragraph

Accounts are the only boundary between users, and the agent runs arbitrary
commands as root inside its own container. Troubadour checks the origin of
state-changing requests and WebSocket handshakes, sets a restrictive
Content-Security-Policy, throttles password guesses, hashes passwords with
scrypt and session tokens with SHA-256, keeps the database and vault `0600`, and
publishes each sandbox's desktop on loopback only. It is still a tool for a
trusted network: see [SECURITY.md](SECURITY.md) for the threat model, what is
and is not protected, and a hardening checklist.

### Media uploads

Rebuild the sandbox image for FFmpeg before uploading media. Resume a
paused sandbox first. Set `TROUBADOUR_MAX_UPLOAD_MB` to cap input size and
`TROUBADOUR_MAX_MEDIA_SECONDS` to cap decoded duration. Both default to
zero for unlimited uploads. See [storage details](docs/architecture.md).

## Development

```sh
python3 tests/run_all.py              # every suite, isolated and in parallel
python3 tests/run_all.py --fast       # only the suites that need no browser
python3 tests/run_all.py /tmp/out feed   # only suites whose name contains "feed"
python3 tests/test_journeys_core.py   # one suite on its own
```

`tests/run_all.py` starts a private base server (own database, stubbed Docker),
gives each suite its own ports and a clean environment, and prints a
PASS/FAIL/SKIP summary. A SKIP is an environment gap said out loud (for
example "no real sandbox container"), never a pass. A suite run by hand either
boots its own server or, for the ones that drive a running server, refuses to
start without `TB_BASE` pointing at a throwaway instance (`tests/_tbbase.py`).

The in-process suites use `fastapi.testclient`, which needs `httpx` (or
`httpx2` on Starlette 1.x); the browser suites need `playwright`. Neither is a
runtime dependency, see [requirements-dev.txt](requirements-dev.txt).

```
server/      HTTP, auth, sessions, chat/WebSocket bus, desktop proxy, agent engine
  storage/   the SQLite store, one mixin per domain (server/db.py assembles it)
agentcore/   agent loop, OpenAI-compatible client, tools, prompts, compaction
sandboxctl/  per-account Docker sandbox lifecycle
web/         the front end: classic scripts and css/ (vanilla, no build step)
docs/        architecture and the user-journey inventory used by the tests
scripts/     sandbox image build, run script, scripted fake LLM for tests
tests/       unit, end-to-end, pixel and journey suites
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for conventions and
[CHANGELOG.md](CHANGELOG.md) for what changed.

### Extension development

The [Python package SDK](docs/extension-sdk.md) can validate and stage
extension source. A separate Docker worker can exercise approved packages
in an explicit integration test. Before it runs a package, the worker
confirms with the Docker daemon that the container carries the isolation and
resource limits it was asked to enforce and nothing the worker never asked for
- no host or container namespace mode, host device, device request, writable
path, added group or restart policy - and refuses to run without them. It
deletes the container before returning a result, and a deletion the daemon will
not confirm is a failed tool call that stays registered so a later cancellation
retries it.
To offer reviewed tools to an account,
follow the SDK guide to provision the worker and grant a specific package
digest. New grants take effect on the next model request. Set
`TROUBADOUR_EXTENSIONS_DISABLED=1` before starting the server to block
package imports and the extension dispatcher.

In chat, ask the agent to check for an existing tool, draft a package
and show its source for review. Testing and installing each require a
one-time decision. The [chat workflow](docs/extension-sdk.md#build-an-account-tool-in-chat)
also covers managed review and rollback.

In **Settings → Extensions**, open **Package details** to compare the
digest and resource requests with the version you reviewed. Choose
**Enable** to grant that tool access across the account or **Disable**
to withdraw it. A saved chart remains readable after revocation.
Use **Chart data** to inspect its values.

Choose **Pause extensions** under the chat box to enter Safe Mode on
all devices for this account. Choose **Manage** and then **Resume
extensions** in Settings to leave it. Administrator suspension takes
priority. Pausing preserves chats and cannot reverse completed actions.

## License

[MIT](LICENSE).
