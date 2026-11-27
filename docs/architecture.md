# Architecture

Troubadour is one Python process, one SQLite database, and one Docker
container per account.

```
 browser ──HTTP/WS──►  FastAPI server ──docker exec──►  sandbox container (one per account)
 (SPA, noVNC view)     ├ accounts, sessions               Xfce + Chromium + shell
                       ├ chat bus, event log              noVNC on 127.0.0.1:<port>
                       ├ agent engine and loop
                       └ schedulers (cron, projects,
                         nightly review, heartbeat)
                              │
                              └── HTTPS ──► your OpenAI-compatible endpoint
```

## Modules

| Path | Owns |
|---|---|
| `server/` | HTTP and WebSocket routes, auth and sessions, the desktop reverse proxy, the engine that runs turns, the schedulers, security checks (`security.py`) |
| `server/storage/` | The SQLite store, one mixin per domain: schema, accounts, settings, chats and events, interests, planning (goals, ideas), feed, schedule, projects, files (artifacts, attachments, skills, memory), approvals. `server/db.py` assembles `Store` from them |
| `agentcore/` | The OpenAI-compatible client, the tool loop, tool definitions and safety checks, prompts, history compaction, vision encoding |
| `sandboxctl/` | Container lifecycle (create, start, stop, reset, delete), `docker exec`, port lookup |
| `web/` | The front end: classic scripts and stylesheets served as files, no build step |
| `scripts/` | The sandbox image definition and build script, the run script, a scripted fake LLM used by the tests |
| `tests/` | Unit, end-to-end, pixel and journey suites, and the runner `tests/run_all.py` |

## A turn

1. The browser sends a `user_message` frame over `WS /ws/chat/{id}` (or the
   engine submits one for a schedule or a project).
2. The engine appends it to the chat's **append-only event log** and starts a
   turn on a worker thread. Events are the single source of truth: the browser
   renders them, and after a reload or a dropped socket it replays from the last
   sequence number it saw.
3. The loop sends the history, trimmed by compaction to fit the model's context
   window, to the account's endpoint and streams the reply back as events.
4. A tool call goes through the **approval gate**: reads run, anything that
   changes state raises an approval card and waits for *Allow once*, *Allow
   always* or *Deny*. The `cautious` policy asks for more than `standard`.
5. Approved calls run in the account's sandbox through `docker exec`; the result
   is appended as a `tool_result` event and the loop continues until the model
   stops calling tools.

## The sandbox

Each account has a container `troubadour-<user id>` built from
`scripts/Dockerfile.sandbox` (Debian, Xfce, Xvfb, x11vnc, noVNC, Chromium,
xdotool, scrot). It runs unprivileged with memory, CPU and pid limits, one bind
mount for the account's files, and noVNC published only on `127.0.0.1`. The
server reverse-proxies `/desktop/*` to it for the signed-in owner. The agent
drives the desktop with screenshots and xdotool; *Take control* pauses the
agent while the user drives.

Lifecycle: `always-on` (default) keeps desktops running and warms recently seen
accounts at boot; `elastic` starts them lazily and stops idle ones. A paused
account refuses new work and has its desktop stopped. Restart, reset and delete
are available per account in Settings, each behind a confirmation.

## Data

SQLite in WAL mode with one connection per thread, `0600`. Tables cover users,
sessions (stored hashed), settings, chats, events, approvals and grants, goals,
ideas, the feed and its reactions, crons and their runs, projects, interests
and their evidence, artifacts and attachments, and skills. Memory files live
under the account's sandbox directory and are read through the store. The secret
vault is a separate `0600` JSON file keyed by account.

## Background work

- **Scheduled tasks** (crons) fire a turn in their own chat.
- **Projects** are long-running tasks supervised on a timer, with their own
  budget and approvals handled as standing permissions.
- **The nightly review** distils interests from recent chats, writes Feed posts
  and tidies memory.
- **The heartbeat** runs the checks listed in the account's `HEARTBEAT` file.
- A **proactive** dial and quiet hours decide whether and when the agent may
  start a conversation.

## Front end

`web/` is a set of classic scripts loaded in order from `index.html` (shell,
chat, feed, views, settings, sandbox pane) over a design-token stylesheet set in
`web/css/`. There is no bundler and no framework; the page is served with
`Cache-Control: no-cache` and a strict Content-Security-Policy.
