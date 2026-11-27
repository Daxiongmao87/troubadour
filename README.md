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
python3 tests/run_all.py                # every suite, isolated, in parallel (see below)
python3 tests/run_all.py /dev/shm/out test_feed   # only suites matching a name
python3 tests/e2e.py                    # HTTP+WS end-to-end against a fake LLM
python3 tests/test_journeys_core.py     # user journeys, real Chromium (docs/journeys/)
python3 tests/test_desktop.py           # desktop driver (needs Docker + image)
```

`tests/run_all.py` is the one way to run everything: it starts a private base
server (own database, a docker stub), gives each suite its own block of ten
free ports and a clean environment, and prints a PASS/FAIL/SKIP summary. A
SKIP is an environment gap said out loud (for example "no real sandbox
container"), never a pass.

Run one suite by hand and it either boots its own server on `TB_PORT`, or, for
the ones that drive an already-running server (`chat_stop.py`, `chat_mgmt.py`,
`issue_fixes.py` and the older pixel suites), **refuses to start without
`TB_BASE`** pointing at a throwaway server (`tests/_tbbase.py` explains how to
make one). Pointing them at the live :8123 service takes an explicit
`TB_ALLOW_LIVE=1`.

## Layout

```
server/     HTTP, auth, sessions, chat/WS bus, sandbox streaming;
            db.py + storage/ is the SQLite store, one mixin per domain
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
