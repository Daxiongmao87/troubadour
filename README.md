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

- **Accounts and persistent sandboxes.** Every account owns a Docker container
  with an Xfce desktop, Chromium and a terminal. Its files survive restarts.
  The desktop streams into the browser over noVNC through the app (no sandbox
  port is exposed to the network); *Take control* pauses the agent while you
  drive.
- **An agent that uses that desktop.** Tools for the shell, the filesystem, the
  screen (`desktop.screenshot/click/type/key/scroll/drag/zoom/...`), saving
  artifacts, goals, ideas, scheduled tasks and sub-agents. Anything that
  changes something shows an **approval card** first; *Allow always* creates a
  standing grant for that kind of action (there is no screen to revoke it yet).
- **One long conversation, plus side chats.** Streaming replies, a stop button,
  messages queued behind a running turn, markdown and code rendering, image
  attachments (downscaled before they reach the model), replay-exact resume
  after a reload or a dropped connection.
- **Your agent works while you are away.** A *Feed* of posts written for you, an
  *Ideas* tab, a *Goals* tab, scheduled tasks, long-running *Projects* (opt in with
  `TROUBADOUR_SUBAGENT_ENABLED=true`; each is supervised on a timer and bounded to 40 checks and
  200,000 characters of output by default), a
  nightly review, and a *Proactive* dial (off, important only, all) with quiet
  hours. Topics it infers from your chats are listed in Settings, and removing
  one sticks.
- **Memory you can read and edit.** `MEMORY`, `SOUL`, `IDENTITY`, `AGENTS`,
  `TOOLS`, `USER`, `PROACTIVE_PREFERENCES` and `HEARTBEAT` are plain files the
  agent reads at the start of every conversation.
- **Secrets that stay on the server.** A per-account vault; the agent runs
  commands with a secret piped in but never sees its value.
- **Bring your own model.** Base URL, key and model are set per account in
  Settings; an optional separate endpoint for sub-agents; automatic history
  compaction sized to your context window.
- **No build step.** The front end is vanilla HTML, CSS and JavaScript served
  from `web/`.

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

## Requirements

- Linux with Docker (the sandbox container is not privileged).
- Python 3.12 or newer.
- An OpenAI-compatible chat-completions endpoint (a local server such as
  llama.cpp or vLLM, or a hosted API).
- For the browser tests only: Playwright with Chromium.

## Quick start

```sh
git clone https://github.com/Daxiongmao87/troubadour.git && cd troubadour
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
./scripts/build_sandbox_image.sh      # builds troubadour-sandbox:latest (a few minutes)
scripts/run.sh                        # serves http://0.0.0.0:8123
```

Open `http://<host>:8123/`, create an account, open **Settings**, enter your
endpoint's base URL (for example `http://localhost:8080/v1`), key and model,
and say hello. The first message starts your sandbox.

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
| `TROUBADOUR_SUBAGENT_ENABLED` | `false` | Offers the agent `subagent.spawn` and the `project.*` tools; Projects are off without it. |

### Running it as a service behind HTTPS

Troubadour does not terminate TLS. Run it on loopback and put a reverse proxy in
front (any proxy that forwards WebSockets), keeping the original `Host`:

```
TROUBADOUR_BIND=127.0.0.1
TROUBADOUR_REGISTRATION=closed        # or keep it open on a trusted LAN
```

A minimal systemd unit:

```ini
[Service]
User=troubadour
WorkingDirectory=/opt/troubadour
EnvironmentFile=/etc/troubadour.env
ExecStart=/opt/troubadour/.venv/bin/python -m server.main
Restart=always
```

## Security in one paragraph

Accounts are the only boundary between users, and the agent runs arbitrary
commands as root inside its own container. Troubadour checks the origin of
state-changing requests and WebSocket handshakes, sets a restrictive
Content-Security-Policy, throttles password guesses, hashes passwords with
scrypt and session tokens with SHA-256, keeps the database and vault `0600`, and
publishes each sandbox's desktop on loopback only. It is still a tool for a
trusted network: see [SECURITY.md](SECURITY.md) for the threat model, what is
and is not protected, and a hardening checklist.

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

## License

[MIT](LICENSE).
