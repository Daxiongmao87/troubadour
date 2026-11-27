# Troubadour

A self-hostable personal AI assistant: a web chat surface backed by an
agent that works inside a persistent, virtualized Linux desktop sandbox
that belongs to your account. Point it at any OpenAI-compatible
endpoint; nothing leaves your network.

## What you get

- **Accounts + persistent sandboxes.** Every account owns a Dockerized
  Xfce desktop (Chromium, terminal, Noto fonts) that survives restarts
  and is streamed live into the browser (noVNC, one-time tickets).
  Take-over and agent-drive share the same desktop.
- **A desktop-driving agent.** `desktop.screenshot/open/click/type/key/
  scroll/drag/zoom/focus` plus shell, filesystem, web fetch/search,
  cron, and subagents — each side-effecting call shows an approval card
  before it runs.
- **OpenAI-compatible by configuration.** Base URL + API key + model are
  set per account in Settings; streaming, vision (screenshots attach to
  the next model call when your model supports image input).
- **Chat UX.** Markdown/code rendering, streaming replies, stop button,
  chat history, tool-call cards with outputs and approvals.

## Requirements

- Linux host with Docker (the sandbox image needs no privileged
  containers; Chromium runs `--no-sandbox` inside the isolation).
- Python 3.12+.
- An OpenAI-compatible chat-completions endpoint.

## Quick start

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # optional; defaults work for dev
./scripts/build_sandbox_image.sh
python3 -m server.main        # or scripts/run.sh — binds 0.0.0.0:8123
```

Register at `http://<host>:8123/`, open Settings, paste your endpoint
and key, chat. First message starts your sandbox (first pull is large).

## Configuration

All runtime values are environment-driven (see `.env.example`):
bind/port, SQLite path, sandbox root/image, idle-stop seconds, session
TTL, feature flags. Source defaults live in `server/config.py`; no
secrets or host paths are committed.

## Tests

```sh
python3 tests/test_desktop.py   # desktop driver (needs Docker + image)
python3 tests/e2e.py            # HTTP+WS end-to-end against a fake LLM
python3 tests/chat_mgmt.py
python3 tests/chat_stop.py
python3 tests/test_journeys_core.py    # user journeys, real Chromium (docs/journeys/)
```

Most suites boot a private server on `TB_PORT`. A few (`e2e.py`,
`chat_stop.py`, `chat_mgmt.py`, and the older pixel suites) drive whatever
`TB_BASE` points at and **default to the live :8123 server**, where they create
accounts and real sandbox containers: point `TB_BASE` at a throwaway server.

## Layout

```
server/     HTTP, auth, sessions, chat/WS bus, sandbox streaming
agentcore/  agent loop, OpenAI-compatible client, tools, prompts
sandboxctl/ per-account Docker sandbox lifecycle
web/        frontend: classic scripts + css/ (vanilla, no build step)
docs/       personas and the user-journey inventory (docs/journeys/)
scripts/    image build, run script, fake LLM
tests/      driver, end-to-end, pixel and journey suites
research/   primary-source notes
SPEC.md     intent of record
```

## Security

Accounts are the security boundary; this app is built for LAN/trusted
network exposure, not the public internet.
