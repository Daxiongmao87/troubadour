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

## Extension packages

The [package SDK](extension-sdk.md) validates manifests without importing
extension code. The server stores canonical package bytes and their digest
in SQLite under account, ID and version. Concurrent conflicting imports
cannot replace an existing version. Staging confers no execution rights. An internal dispatcher checks an
account generation before and after approval and at completion. Its
per-invocation Docker worker is separate from the account desktop. Before that
worker starts a package, it reads the created container back from the daemon
and refuses to run when a control it asked for is missing or weaker.
SQLite holds the suspension flag and generation. The active set belongs
to a single runtime in the server process.

The session routes in `server/extension_routes.py` use the signed-in
account. They expose status and suspension through `/api/extensions/safe`.
Resumption requires the generation displayed to that user. The web service
worker and Android API cache both bypass these requests.

The per-server broker in `server/extension_broker.py` maps a user and
package ID to one approved immutable digest. Each inference round
rebuilds the granted tool schemas before token accounting. If fitting
removes tools, leases are dropped too. Calls recheck the account,
digest and generation before dispatch and before accepting output.
The ordinary chat approval gate still applies. A grant change invalidates
other outstanding leases on that account, including unrelated calls.

Settings reads the broker inventory and changes grants through the session
API. A tool may request a display card. The broker checks the lease again,
passes the restricted spec through the core validator and attaches the
package identity. The normal chat event stream persists and replays the
result on web and Android. Expansion of chart data is local to the viewer.

Interactive top-level turns can call the built-in management tools in
`agentcore/extension_management.py`. The broker binds one-time approval
to the validated package and current suspension generation. Trials use
the same tracked disposable workers as regular invocations. Only a
successful trial can proceed to registration. The store records retired
grants by account and digest for explicit rollback. A managed installation
checks the latest accepted project cycle before approval and after testing.

## Modules

| Path | Owns |
|---|---|
| `server/` | HTTP and WebSocket routes, auth and sessions, the desktop reverse proxy (`desktop.py`), the engine that runs turns, project supervision (`supervisor.py`), managed work-cycle orchestration (`work_cycle_engine.py`), the schedulers, security checks (`security.py`) |
| `server/storage/` | The SQLite store, one mixin per domain: schema, accounts, settings, chats and events, interests, planning (goals, ideas), feed, schedule, projects, managed work cycles (`work_cycles.py`), files (artifacts, attachments, skills, memory), approvals. `server/db.py` assembles `Store` from them |
| `agentcore/` | The OpenAI-compatible client, the tool loop, tool definitions and safety checks (`project_tools.py`, `work_cycle_tools.py`, `desktop.py`), prompts, history compaction, vision encoding |
| `sandboxctl/` | Container lifecycle (create, start, stop, reset, delete), `docker exec`, port/IP lookup, and isolated project desktop session brokering (`desktop_sessions.py`) |
| `web/` | The front end: classic scripts and stylesheets served as files, no build step |
| `scripts/` | The systemd and journal wrapper (`host/troubadour`), host prerequisite check (`doctor.py`), sandbox image definition and build script, the run script, a scripted fake LLM used by the tests |
| `tests/` | Unit, end-to-end, pixel and journey suites, and the runner `tests/run_all.py` |

### Reopening chat pictures

`chat.attachments` lists metadata for files posted in this conversation.
The store checks the chat and file owners and requires a message or attachment
event, so drafts stay private. The text-only result marks pictures actually in
the request with `in_window`. Neither tool requires cross-chat access.

`chat.show_attachment` takes one of those IDs. With vision enabled it reads the
stored picture, reports the estimated token cost and sends the encoded image
to the model for this turn. It shares the desktop and sandbox image slot.
A context rebuild retains the active picture within the same turn. A new
user turn starts without the recovery slot.
A configured `TROUBADOUR_IMAGE_TURNS` window counts the recovered picture as
the newest picture turn. Zero keeps all picture turns. Image bytes stay out
of tool results and event history. Missing or unreadable images produce a
status message and a failed tool result.

## A turn

1. The browser sends a `user_message` frame over `WS /ws/chat/{id}` (or the
   engine submits one for a schedule or a project).
2. The engine appends it to the chat's **append-only event log** and starts a
   turn on a worker thread. Events are the single source of truth: the browser
   renders them, and after a reload or a dropped socket it replays from the last
   sequence number it saw.
3. The loop sends the history, trimmed by compaction to fit the model's context
   window, to the account's endpoint and streams the reply back as events.
   StreamRound keeps a lexical state for assistant text only. A newline after
   an opening fence starts a [provisional view](spikes/openui/README.md).
   Only the transient payload carries proposed delimiters. The accumulated
   message, copied text and database still use the original source. A closed
   fence reports framing completion only. It grants no action or rendering
   permissions.
   Compaction splits the history by size: the newest ~20% stays word for word
   and only the older ~80% is summarised, into a structured memory that later
   folds update rather than rewrite (`agentcore/fold.py`, `agentcore/summary.py`).
   At each model call, `agentcore/fit.py` prunes already-consumed tool
   results oldest first, names losses separately, and preserves the newest
   whole tool-call batch for the next inference. Replay marks actual turn
   starts so an engine/continuation note does not make live assistant prose
   into old history. The fit never splices in-progress assistant text;
   the full transcript remains in the log. It can shorten older rows,
   summaries, the original request or instructions, and omit tool definitions
   when the budget requires it. If the remaining protected request cannot
   fit, the transcript says so and the endpoint may reject it.
   A `rewind` event withdraws a chat's tail from the same replay without
   deleting it; only events stored by the removed Edit & resend /
   Regenerate controls remain, and are still honoured
   ([chat rewind](chat-rewind.md)).
   A context-overflow refusal (including llama.cpp's message and
   `exceed_context_size_error` type) triggers one forced compaction and
   smaller resend when compaction is enabled. A second context overflow
   surfaces the error. Numeric llama.cpp counts calibrate the model's
   stored chars/token estimate; a generic refusal only tightens this turn.
   Capability discovery (`agentcore/client.py:discover_capabilities`) probes
   `/models` for both context windows and output limits without fabricating
   unknown ceilings, and `agentcore/budgets.py` handles `finish_reason=length`
   recovery (raising restrictive budgets, compacting tight context, continuing
   partial outputs, rejecting incomplete tool arguments without executing them
   or replaying completed side effects, and halting repeated non-progressing
   failure loops via progress detection; see `docs/generation-caps.md`).
4. A tool call goes through the **approval gate**: reads run, anything that
   changes state raises an approval card and waits for *Allow once*, *Allow
   always* or *Deny*. The `cautious` policy asks for more than `standard`.
5. Approved calls run in the account's sandbox through `docker exec`; the result
   is appended as a `tool_result` event and the loop continues until the model
   stops calling tools. When the model also supplied ordinary prose, an
   `assistant_progress` event commits it before the calls. Its block ID
   becomes the round ID on the related calls. Replay restores that text
   once, on the assistant message containing the calls, with tool results
   immediately following. The same projection feeds compaction. These
   segments leave the turn open. Copy on the final reply includes them in
   order and excludes reasoning and tool output. A user message (including
   an engine note), completed reply, error or interruption starts a new
   copy range, matching the history projection. Mid-batch cards accompany
   their tool result to keep the batch contiguous. Cards after the last
   result remain separate in replay. The server and browser retain full
   live text until settlement. Memory use scales with unfinished blocks.
   Reconnect snapshots cannot reinsert committed progress into live text.
6. Two kinds of frame never enter the log at all (`engine._TRANSIENT`): stream
   deltas and queue frames, which are pure paint, and the two "something
   changed" notices -- `identity_updated` and `chat_renamed`. Because they are
   never stored, a reload or a reconnect replays no copy of them, so each needs
   its own fan-out and its own recovery. `server/fanout.py` decides WHO a frame
   is addressed to: a frame that describes the account (what the agent is
   called, what it looks like) goes to every chat of that chat's owner that has
   a live socket, not to the chat where the agent happened to change it
   (`#65`); the owner is read from the stored chat row, never asserted by the
   caller, so a frame cannot cross tenants. Fan-out alone is still one-shot --
   a surface that was offline at that instant misses it for good -- so the
   shell's 8-second poll re-reads `/api/me` and repaints only on a difference,
   which makes the header self-healing rather than lucky. The poll skips an
   answer the service worker served from the device's saved copy
   (`X-TB-Offline`): that copy is the identity as of the last reachable
   moment, so painting it would move a correct header backward.
   **Operator note:** the hub is in-process, so user-wide fan-out reaches only
   the sockets registered in the process that emitted the frame. Under several
   uvicorn workers, or several instances behind separate hubs, a tab attached
   to another worker is not reached by the broadcast and heals on the next
   poll instead (within 8 s) -- that is the per-process limit, not a
   regression. A user-wide bus would be the fix and is not implemented.

### Recorded attachments

`agentcore/builtin_audio.py` provides the read-only `troubadour-audio`
skill. When `agentcore/fold.py` projects a user turn, it adds file IDs,
declared MIME types, sizes and account sandbox paths for audio files,
including possible audio tracks in WebM or MP4. The stored event and
original bytes remain unchanged. MIME labels come from the extension.
The projection never asserts a measured duration, codec or track layout.
The skill tells the agent to check available tools before claiming it
can transcribe or recognize a song. No decoder runs in the projection.

For `audio.inspect`, the server verifies that the signed-in user posted the
attachment in this chat. It sends the stored bytes over standard input to a
fixed command in the account sandbox. FFprobe accepts only the pipe protocol
and selected media containers. The tool returns measured audio fields and
omits tags, stderr and any missing duration. No filename enters the command.
Each inspection reads the upload and its base64 representation into memory.
An older sandbox without FFprobe reports that the tool is unavailable.

The `audio.transcribe` tool uses the same posted-file check and stdin
transport. It follows write approval policy because the transcript returns
to the configured model. FFmpeg decodes the first audio track to 16 kHz
mono PCM. The CPU worker processes consecutive blocks through sherpa-onnx
2.0.4 and [Moonshine Tiny English](https://huggingface.co/UsefulSensors/moonshine-tiny).
The model's MIT license is installed at `/opt/troubadour-speech/model/LICENSE`.
Image builds verify the k2-fsa archive checksum and install only the model
files and license. Wheel hashes cover CPython 3.11 Linux amd64 and arm64.
Rebuild the sandbox image to add this tool to an existing installation.

For a direct transcript, POST to
`/api/chats/{chat_id}/attachments/{attachment_id}/transcribe` with the
account session. This starts the account sandbox on demand. It returns
`id`, `language` and `untrusted_transcript` with no-store caching and does
not send text to a model. Drafts and other accounts return 404, pause
returns 409, concurrent work returns 429 and a missing runtime returns 503.
The endpoint and agent tool share admission before loading any bytes.

One worker per account acquires a nonblocking file lock in the container's
writable layer. The existing sandbox CPU and memory settings and command
timeout apply. Long recordings may fail. Rejected requests are not queued.
Digital silence yields no transcript. There is no voice activity detector,
speaker separation, language detection or song recognition.

## The sandbox

Each account has a single container `troubadour-<user id>` built from
`scripts/Dockerfile.sandbox` (Debian, Xfce, Xvfb, x11vnc, noVNC, Chromium,
xdotool, scrot). It runs unprivileged with memory, CPU and pid limits, one bind
mount for the account's files, and primary noVNC (`DISPLAY=:1`) published only
on `127.0.0.1`. The server reverse-proxies `/desktop/*` to it for the signed-in
owner. The web client waits for the packaged noVNC credentials dialog
before requesting the account's desktop password. It checks the session
and the exact viewer document again before submitting the form. The
password stays out of the URL. The pane hides the frame before navigation
and reveals it only after noVNC reports a connection. A failed sign-in
or a handshake that stalls for 30 seconds offers Retry in the pane.
Retry reloads the selected viewer. When updating noVNC, verify the dialog,
connection and error classes with `tests/test_viewer_signin.py` and a real sandbox.

The agent drives the desktop with screenshots (unique per-capture temp
files cleaned up immediately) and xdotool; *Take control* pauses the agent while
the user drives.

**Isolated project desktop sessions (`sandboxctl/desktop_sessions.py`).** To
prevent concurrent GUI projects from colliding on mouse/keyboard/clipboard or
disrupting the user's primary desktop `:1`, each project lazily provisions its
own temporary desktop session (`DISPLAY=:2..:N`) inside the *same* account
container on first `desktop.*` tool use, with separate `Xvfb`, `Xauthority`,
D-Bus session, `XDG_RUNTIME_DIR`, `HOME`, `TMPDIR`, and isolated browser
profiles (`--user-data-dir` / `-profile`). Non-GUI projects never start a
desktop. A per-account priority lease broker
(`user_takeover > manager > worker > subagent`) enforces exclusive control per
session, stale-frame invalidation after any ownership handoff until a fresh
screenshot is taken, no cap on concurrent project desktops,
and completion teardown (idle reaping only if `TROUBADOUR_DESKTOP_IDLE_S` > 0) without touching
`/config/workspace`. Authenticated owner-scoped routes (`GET /api/desktop/sessions`,
`POST /api/desktop/sessions/{session_id}/takeover|release`,
`DELETE /api/desktop/sessions/{session_id}`, and
`/desktop/sessions/{session_id}/...`) proxy isolated sessions over the internal
Docker bridge with zero new host-exposed ports.

Lifecycle: `always-on` (default) keeps desktops running and warms recently seen
accounts at boot; `elastic` starts them lazily and stops idle ones. A paused
account refuses new work and has its desktop stopped. Restart, reset and delete
are available per account in Settings, each behind a confirmation.

## Data

The composer sends attachments to the authenticated `POST /api/uploads`
route. Omitting the chat ID or passing zero leaves the upload unbound.
An explicit missing or foreign chat returns 404 before file storage.
The server creates an exclusive per-account file and removes an incomplete
write or an upload whose row could not be stored. Successful uploads keep
their original bytes. Download and sandbox copy both check the stored owner.
For WAV, Ogg, MP3, MP4 and WebM the server also checks the corresponding
demuxer family and positive decoded duration in the account sandbox. The
first three require audio. MP4 and WebM can also carry video. The decoder
uses pipes and a null sink, leaving no derivative files. Rejection removes
the unindexed original. Successful originals follow normal attachment
retention. Rebuild the sandbox image to install FFmpeg.

The sandbox manager's 120 second command timeout applies. CPU and memory
limits follow the operator's sandbox configuration. The host holds the
encoded file and its Base64 representation in memory. Configure the upload
byte cap accordingly. The optional duration check uses FFmpeg's final
output timestamp after decoding. Files requiring seekable input may fail.
This checks playability of selected streams, not every track or metadata
field. An account controls its own sandbox, including its installed tools.

SQLite in WAL mode with one connection per thread, `0600`. Tables cover users,
sessions (stored hashed), settings, chats, events, approvals and grants, goals,
ideas, the feed and its reactions, crons and their runs, projects, managed
project work cycles (`project_cycles`, `project_todos`, `project_plan_revisions`,
`project_validations`), interests and their evidence, artifacts and attachments,
and skills (plus the built-in offline `troubadour-docs` skill in
`agentcore/builtin_docs.py` and `docs.lookup` read-only tool, which indexes the
shipped canonical docs directly from disk with line anchors, untrusted-data
framing, and live instance capability snapshots). Cross-platform remote
execution nodes (`server/storage/nodes.py`, `server/node_broker.py`,
`server/node_packages.py`, `server/node_routes.py`, `nodes/troubadour_node/`,
`agentcore/exec_env.py`, `web/settings-nodes.js`, detailed in
`docs/remote-nodes.md`) connect outbound over authenticated WebSocket RPC
(`/ws/nodes`), pair via single-use browser enrollment, enforce dual server+node
least-privilege permissions, separate screen sharing from input control, and
exclusive desktop leases. Optional standing screen approval, off by default,
stores account opt-in, pending scope and device/operation/provider grants separately
from generic grants. Scope is checked at consent, dispatch and return; opting out
clears standing grants. Node permissions and local confirmation remain authoritative.
Nodes map approved click/text actions through display scale and signed origin, require a fresh verifying frame,
offer an optional foreground Tk panel that shows screen requests and lets the
local user pause or stop the node, verify signed node releases before install
with a per-node automatic policy that queues a check while busy or offline and
installs when idle (`docs/node-updates.md`), and integrate with
the managed sandbox under one explicit-target execution-environment surface
(`env.list`, `node.exec`; `node.exec` takes a `params` object, and a bare
string is accepted only as the command for `shell` ops). Declarative chat cards
(`web/cards.schema.json`, `agentcore/cards.py`, `web/cards.js`,
`server/card_routes.py`) support both display and interactive input components
(`form`, `input`, `textarea`, `select`, `choice`, `checkbox`, `button` with
closed `send`/`open` actions, plus `secret_input`, whose value the browser
POSTs straight to the vault and never enters a `card_action` payload or the
event log), bounded replay in `agentcore/loop.py` and
`agentcore/fold.py`, and server-validated `POST /api/chats/{chat_id}/card_action`
submission that settles in place via non-terminal `card_action` events. Memory
files live under the account's sandbox directory and are read
through the store. The secret vault is a separate `0600` JSON file keyed by
account.

Ids in a path are integers, and SQLite holds 64-bit ones, so an id larger
than that cannot name a stored row. `server/errors.py` answers one with the
ordinary 404 "not found" rather than a 500, and it does so for every
integer-id route at once, so a route added later needs no catch of its own.
The match is on the database's own bind message: `OverflowError` also covers
float arithmetic (`int(1e999)`, `math.exp`), and calling one of those a bad
id would hide a real fault. Routes that catch a bare `Exception` around a
store write answer through `_err_or_raise` (`server/routes.py`), which
re-raises this one instead of returning `str(exc)`, because that text is the
database's wording and must not reach a client. For the same reason it shows
a `StoreError`'s message (written by this app) and answers any other
exception with a fixed "could not complete this request", logging the
traceback on the server (gh #661). `tests/test_integer_id_routes.py`
walks the route table through the include wrappers and compares each route's
answer for an unbindable id against the answer for an ordinary unknown id.

## Event intake

The storage interface in `server/storage/triggers.py` accepts a UTF-8 JSON
object for one registered source. A trusted local caller supplies the account,
trigger, scoped capability, stable event ID, raw bytes and a deployment
policy. Enforce the same byte budget while reading the request. Keep
credentials separate from event data. Only the capability digest is stored;
a capability of any other length than the generated 43 characters is refused
before hashing, and rotation revokes the old value. Event objects nest at
most 100 levels, an explicit bound rather than the interpreter's recursion
threshold. A scheduled channel serves one run per account at a time.

### Turn on local delivery

Leave the three event settings at zero to disable local delivery. To opt in,
set all three to positive integers for the host. Choose
`TROUBADOUR_EVENT_PAYLOAD_BYTES` for the largest UTF-8 JSON object or event
ID you want to accept. Set `TROUBADOUR_EVENT_PENDING` for concurrent input
connections and queued plus running jobs per account, and
`TROUBADOUR_EVENT_PER_MINUTE` for new jobs per account per rolling minute.
Send the complete request and close its write side within one intake
window (60 seconds). Partial requests expire without a receipt. Retry
unconfirmed requests with the same event ID.
Restart the server. Rebuild the sandbox image with
`scripts/build_sandbox_image.sh` and use that image for the sandbox.
Existing containers need the new `scripts/troubadour` executable installed
at `/usr/local/bin/troubadour`. The server and sandbox share the Linux
`/config` volume. No TCP listener or web session is involved.

### Manage event tasks

Open Settings → Agent → Event tasks below Scheduled. Refresh to see the
local listener status, latest receipt time, queue count, last run ID and
outcome, and the number of failed or interrupted runs. Listener status
reflects the server socket. Each row identifies its source; a supervised
source shows its last recorded lifecycle event and any pending retry. It
cannot prove a separate sending script is running. Pausing a task stops new
receipts and claims. Resume keeps queued
work. Deleting revokes the capability and erases queued events and run
receipts. A running turn can finish and its internal chat remains.
The event history panel shows no payloads or capability values.

Choose **Test** on an active task and confirm **Run test**. This runs
the approved prompt with a fixed `{"test":true}` sample. It can use model
capacity and send a notification. Refresh to check the returned run ID.
The test exercises the evaluation, not the sender or its connection.
It shares the account's queue, rate and payload budgets without resetting
the listener's retry delay. No sender credentials are needed.

The signed-in owner can POST a JSON object with only a `request_id` UUID
to `/api/triggers/{id}/test`. Retry with the same UUID to retrieve the same
receipt. Each new UUID represents another requested evaluation. Test IDs
and source delivery IDs are independent.

The proactive setting governs whether the model's notification request
is accepted. Quiet hours hold notifications until the end of the window.
The Android notification poll applies the Scheduled updates preference.

### Register a local source

In a live chat, ask "Create an event trigger to assess incoming release
announcements and notify me of important updates." The agent proposes
`trigger.manage` with action `create` and the task prompt. Review the prompt
and approve once. Ask to list triggers to see IDs, prompts and active state.
Use `update` to change the prompt or set `active` to pause or resume, `rotate`
to replace a capability, or `delete` to remove the trigger. Each change needs
fresh approval. Without a source this registers a receiver for an existing
script. Prefer a source's push signal. If polling is required,
compare the previous state and send only changes.

For example, for trigger 1, run the following inside the sandbox.

```sh
printf '%s\n' '{"tag":"v2.0"}' > event.json
troubadour trigger fire 1 --event-id release-v2 --payload event.json
```

A successful exit prints a durable run ID. Without `--event-id` the script
uses the SHA-256 digest of the file, so identical files represent the same
event. Use a stable upstream ID for distinct occurrences. A failed or lost
reply can be retried with the same file and ID. Never include credentials
in the file. The event is sent to the configured background model and the
internal run transcript retains it. The capability file lives in the
account sandbox, separate from the payload. Any script with access to the
file can submit to that trigger until revocation. The database stores only
its digest.

The engine evaluates each event in a separate internal chat without tools.
It treats event data as untrusted and uses the normal notification verdict.
Data can still influence the model's judgment. The engine waits behind
interactive work and checks for queued work after restart or account resume
at the existing scheduler cadence. No model runs for an idle trigger.
This does not install a public webhook or mobile push provider; local
senders are described above. Background phone delivery still uses the
existing notification poll.
The receipt is the run ID committed in SQLite. Retry a failed delivery with
the same ID and body, preserving object member order. A duplicate returns
the first receipt even under backpressure. Reusing an ID with changed data
fails. One account shares a rolling minute of admissions and a queue budget
across all its sources. Deleting a source erases its queue and history
without resetting the account rate.

A worker claims the oldest eligible event after obtaining background capacity.
The approved task at receipt time and untrusted event object are separate
fields. Never merge the data into instructions or authorization. Pausing
blocks intake and new claims. Resume retains queued tasks including their
original instructions. Delete a trigger to discard its queued work. Editing
a task changes future deliveries only. Terminal runs discard payload and task
text. After restart, queued work remains eligible and a running claim becomes
interrupted because it might already have caused an effect. Migration-only
opens leave live claims intact. This gives at-most-once claims, with no
guarantee that an external effect finished.

### Supervise a local sender

After enabling local event delivery, rebuild the sandbox image. For an existing
container install both executables from `scripts/troubadour` and
`scripts/troubadour-listener` under `/usr/local/bin`. Ask in a live chat to
watch a public HTTPS source. Review the proposed URL, task and method before
approving. Do not put tokens or private data in the URL. The sender runs
inside your sandbox and uses its network rules. It does not follow redirects.

Use `trigger.manage` with action `create`, the task prompt and a `source`.
For push, set `mode` to `sse` and give the stream `url`. The supported SSE
subset requires each JSON object to have a stable printable ASCII event ID.
The receiver handles multiline data, waits for the blank record terminator
and reconnects with the last acknowledged ID. The upstream must support
resuming from that ID to recover missed events.

When push is unavailable, choose `poll` and explicitly set the interval in
seconds for the upstream's allowed request rate. The first JSON object sets
a baseline. Later requests deliver only changes. Whitespace and object key
order do not count. A pending change is saved before sending. If delivery
is uncertain, the sender retries the pending bytes with the same saved
event ID before reading a newer one. Each changed poll state gets a fresh
event ID (saved with the pending bytes), so returning to an earlier state
wakes the agent again; a semantic digest detects unchanged content across
whitespace or key order, and resetting the volume cannot collide with old
IDs. A hung HTTPS upstream is bounded by the configured socket timeout;
an idle or cleanly closed SSE stream reconnects without adding to failure
backoff. A missing delivery receipt (busy intake or capacity) is retryable
and is not dead-lettered.

The server reconciles definitions at the scheduler cadence. An active
receiver keeps only its own sandbox awake in elastic mode. Closing the
control stream ends the child on server shutdown. Disconnections retry
after one scheduler tick, then double the delay on repeated failures.
A confirmed new delivery clears the failure count, as does resuming a paused task. Ask to list triggers to
see the source, most recent lifecycle event and next retry. Pausing the task
or account blocks intake immediately and stops the sender at reconciliation.
Deleting the task removes the definition, receipts and lifecycle log.
Checkpoints live in the sandbox volume, so resetting the volume also erases
them. Recreate the task to change sources. A malformed, missing-ID or
oversize upstream event is dead-lettered: the listener logs `rejected`, stops
retrying, and resumes only after the task is re-enabled or its prompt is
updated. No polling or stream read calls a model until a delivery is accepted.

### Signed webhook delivery

With event intake enabled you can instead provision a webhook. Use HTTPS
and a private account session to POST a JSON object with your approved
`prompt` to `/api/event-hooks`. Keep the returned `id`, `key` and relative
`path` in the sender's protected configuration. The signing key is shown
once. Do not give the sender your session, or put the key into a chat,
URL, payload, log or sandbox. The sender needs no sandbox listener.

Send a JSON object as the raw body of a POST to the returned path. Supply
a stable printable ASCII upstream delivery ID in `X-Troubadour-Event`.
Compute `X-Troubadour-Signature` in the sender with the exact bytes to send.

```python
import hashlib
import hmac

def signature(trigger_id, event_id, body_bytes, key):
    message = f"{trigger_id}\n{event_id}\n".encode("ascii") + body_bytes
    return "sha256=" + hmac.new(key.encode("ascii"), message, hashlib.sha256).hexdigest()
```

A 202 response contains the durable run ID. Retry a lost response or 429
with the same ID and bytes. Replaying an accepted event never schedules a
second run for that ID. This protocol does not establish freshness for an
event that has never arrived. Use an adapter for senders that cannot sign
this format. Check the upstream's permission requirements first.

To revoke a hook, DELETE `/api/event-hooks/{id}` using your session.
This removes its event history and signing key. Provision a new hook to
rotate the key. A run already started can still complete. In elastic mode
a valid new event wakes the sandbox through the normal engine. A webhook
alone does not start a sandbox or keep one alive.

## Background work

- **Scheduled tasks** share a hidden chat per account. A SQLite claim keeps
  overlapping turns from mixing their events. Other due tasks stay due.
  A failed recurring turn with no tool or approval event retries quietly
  after one scheduler tick. A second failure pauses the normal schedule.
  The task row holds a single recovery job due after two ticks. Its prompt
  includes the previous run ID, times and outcome without raw diagnostics.
  One background verification turn can restore the schedule by completing
  successfully with a final `[verified]` marker. This is an agent report,
  not an independent check of external state. A tool or approval before
  failure, an interrupted retry, or failed verification requires owner
  review in Settings. A manually edited or disabled task invalidates the
  pending job and any old watcher. An unavailable model endpoint before
  tools leaves the failure count unchanged. Missing configuration still
  asks the owner for the model. A one-off never repeats automatically.
- **Projects** are long-running tasks with two roles (`server/supervisor.py`).
  Routine alignment reviews are separate from acceptance. The worker records
  each completed model round, and every three rounds by default it makes one
  review pending; subsequent due rounds replace only that pending cursor.
  A hidden background reviewer reads redacted worker evidence when cross-chat
  reads are enabled. It uses the model’s existing context window and identifies
  any earlier event omitted from the request; the stored evidence stays whole.
  An omitted event that could fit on its own is re-presented next review; an
  event too large to fit even alone is counted as seen so it cannot freeze
  the cursor, and metadata is trimmed with an explicit note when needed.
  Its verdict and reviewed
  cursor persist; it can adjust the next interval or leave ordered guidance in
  the same worker transcript at the next inference boundary. Periodic review
  cannot accept TODOs, submit a project, or replace independent verification.
  On normal startup after an upgrade, projects parked solely by the retired
  turn or character cap rejoin the queue in the same worker chat, keeping
  reports and counters. Completion claims, requests for input, archived
  projects and owner reviews are unchanged. The upgrade's schema-only
  preflight does not change project status.

  A worker can use `project.ask_manager` for an explicit question. A standalone
  blocking request yields the worker slot until answered. The project stays
  running but the scheduler excludes it while any blocking answer is missing.
  Persisting the last answer makes it eligible on the next scheduler tick.
  A separate user approval still keeps a project in the waiting state.
  Other questions let the worker continue.
  The same background reviewer handles each project's
  questions in request order, using the configured subagent when separate.
  Replies and their delivery markers persist across restarts. The next worker
  boundary consumes replies once, without posting to the visible chat. Projects
  shows cumulative tool calls and failures, review cadence, and an expandable
  record of the reviews, questions and replies for that account.

  A *worker* runs in the project's own hidden chat, without a routine
  check or character cap. The originating *manager* is the chat that created
  the project. When the worker hands back a stint for review, the project
  moves to `review` and the manager is woken with a Project report. It checks
  the work and decides: `project.submit` (hands it to *you*, the stakeholder:
  the manager never declares a project done), `project.note` (a fresh stint),
  or `project.stop`. A submission waits in
  `stakeholder_review` until you accept it (`done`) or send it back with your
  own words, which wakes the manager again; you can send a done project back
  too. Only the project's state ends a project; `failed` is kept for what nobody inside it
  can fix (no model endpoint, no sandbox). Approvals a worker needs are
  recorded for you and handled as standing permissions.
  - **Managed work cycles & dynamic validation (`server/work_cycle_engine.py`,
    `server/storage/work_cycles.py`, `agentcore/work_cycle_tools.py`).** A
    manager can plan a persisted work cycle (`project.cycle`) with a
    dependency-aware TODO DAG before dispatching work. Each TODO requires a
    dynamic validation plan explicitly addressing the 5 baseline categories
    (`local`, `holistic`, `scope`, `security`, `journey_map`) plus optional
    custom categories — each either specifying condition, method, required
    evidence, and pass threshold, or explicitly marked `not_applicable` with a
    recorded rationale. Workers report progress and evidence via
    `project.todo_report` and can never self-accept. Reports and manager
    `review_todo` decisions must echo the task's `expected_revision` from
    the assignment, report result or `project.cycle` status. After a stale
    response, reread the criteria and evidence before trying again. The
    task check, validation batch and transition share one write transaction.
    A failed manager check stays visible even when it prevents acceptance.
    When an accepted artifact changes in an active or remediation cycle,
    the manager reports a new immutable `deliverable_ref` with action
    `revise`, the task's `expected_revision`, `todo_key` and a rationale.
    A different reference records both versions in the plan history and
    reopens the task and dependent work; the Work cycle modal shows the
    replacement (`Deliverable: before → after`). Unrelated branches keep their
    evidence. Repeating the current reference alone leaves the plan alone.
    File edits under an unchanged reference cannot be detected this way.
    A manager uses `project.cycle` action `replan` with the **top-level**
    `expected_revision` from status and a rationale. Include new keyed tasks
    with the same fields as the original plan in `todos`. For an existing
    unstarted task, include its key and the changed assignment, dependencies
    or complete `specialist` object. Set `specialist` to null to restore
    the project worker. Replanning archives the previous draft in the
    manager revision and clears it from the reassigned task. Late results
    must still match the task revision. An active task cannot be transferred.
    To split work, add the new task and point the original task at it in one
    call. Use `drop` for unused keys without owner criteria. The store validates
    the resulting graph before writing. Dropped rows remain visible as cancelled.
    Started work cannot be redirected by this action. The revision history
    records new tasks, changed values and retired keys.
    For independent text work, set a TODO's optional `specialist` object
    when adding it to a plan. Give it a `role`, a stable `brief` describing
    responsibilities, exclusions and checks, and an `artifact` label unique
    within the active plan. For example, use
    `{"role":"editor","brief":"Check terminology only and list discrepancies","artifact":"terms"}`.
    Keep task inputs in `assignment`. A verifier with its own role depends on
    the tasks it checks. It gets the accepted handoffs, evidence and proposed
    text, without the other roles' requests or conversation. It cannot open
    files. The integrating worker must check actual files and run validations.

    Before a supervision turn, `server/specialists.py` rotates ready roles
    through the configured project endpoint. One call at a time per role,
    with independent roles sharing endpoint capacity through the model gate.
    Each call produces text only. A label grants no filesystem access.
    `project_specialists` stores the assignment and latest proposed output
    for each assigned task. No assignment means no specialist calls.
    Stale writes fail, unchanged drafts survive restart and a preempted call
    can be retried. A draft cannot mark a validation passed or accept work.
    The integrating worker receives drafts as untrusted data. Context use
    grows with earlier work in the same role and the size of handoffs.
    Each specialist request is fitted to the configured model context window
    with the same fit ladder turns use, and an output longer than one window
    is refused. A failed, stale or oversized draft is skipped with one
    visible note in the project transcript; the supervision turn continues
    without it and other roles still rotate. A live-user preemption still
    requeues the turn.
    Revising an accepted task's criteria or validation plan reopens the task
    and its dependents. Active descendants wait for their inputs again.
    Manager acceptance of the last missing input refreshes the child revision.
    Independent tasks keep their evidence and state. The engine enforces
    anti-downgrade (failed/blocked checks cannot silently become N/A),
    stakeholder-origin criteria immutability, criteria-revision stale evidence
    invalidation, cascading downstream reopen on integration changes, per-TODO
    manager acceptance/remediation, and a separate integrated final review gate
    where unresolved substantive objections from the independent reviewer cannot
    be bypassed by repeated submission. `GET /api/projects/{id}/cycle` exposes
    the cycle ledger and computed 4-stage progress (`implemented`, `verified`,
    `manager_accepted`, `stakeholder_accepted`) to the Projects UI.
- **The model is shared by priority.** Every request passes `agentcore/llm_gate.py`
  (in `client.chat`). With *Your chat comes first* enabled under Settings →
  Agent → *Sharing the model*, background requests can use spare slots on
  a limited endpoint. When full, chat requests take priority and can preempt
  workers. Queued workers keep their arrival order. With no limit, background
  requests on that endpoint pause through the chat turn and its grace period.
  A different endpoint is unaffected.
- **Small project context windows can end a tool-heavy turn early.** The
  request fitter trims older tool output first, then some of the prompt if
  needed. If it still cannot fit the request, it tells the worker transcript
  that it is sending without tool definitions and lets the model answer in
  text. This does not mark the project complete or erase completed calls
  and results. It is a context fallback, not a tool-round or stint cap.
  At 16,384 tokens the long-worker regression reaches the fallback; the
  same scripted workload finishes all 80 rounds at 24,000. These are
  fixture results, not a required minimum or a guarantee. If you see the
  notice in your project transcript, use a larger context window that your
  selected worker model and endpoint actually support.
  A preempted periodic review or worker question stays pending for the next
  scheduler tick without error backoff. A blocking question still holds its
  worker until it has an answer.
  If a project review or worker-question prompt overflows the endpoint,
  the retry retains a smaller measured request budget across scheduler
  ticks and restarts. It does not send the same prompt to a fallback model
  first. A successful review clears the temporary bound; deferred evidence
  remains eligible for the next review. A question is not cut to fit: if the
  reduced prompt cannot fit, it remains pending instead of being resent
  unchanged. A changed model route or window can try afresh.
- **Project worker models.** [Routing and competence-based promotion](project-models.md)
  describe legacy routing, fixed defaults, opt-in promotion and its audit trail.
- Failed worker turns keep their last error and consecutive failure count in the
  project ledger. The Projects tab reports both while the worker is running.
  Failed checks use the existing background backoff pacing; checks continue
  indefinitely, and a successful turn clears the failure state and restores
  normal scheduling. Foreground preemption does not count as failure or success.
- **The nightly review** distils interests from recent chats, writes Feed posts
  and tidies memory. For non-watch interests, evidence from two UTC days
  can make an interest active on the first or a later pass. If a burst of
  recent messages would otherwise erase all evidence of a second day, the
  keeper retains its newest citation from that other day within the existing
  evidence limit. Expiry follows the newest message, not the review time.
  An explicit watch still uses the existing source rules.
- **Idle automatic chat naming (`server/chat_titles.py`):** an asynchronous
  background chore identifies visible side chats with default or
  first-message-derived titles (`title_source IN ('default', 'first_message')`)
  once sufficient conversation context exists, generates a concise contextual
  title at most once without adding interactive latency, enforces manual-rename
  precedence atomically at write time, handles legacy chats conservatively
  (`title_source = 'legacy'`), stays invisible/silent under `#38`, and pushes a
  transient `chat_renamed` WebSocket frame so open sidebars update in place
  without reload.
- **The heartbeat** runs the checks listed in the account's `HEARTBEAT` file.
- **Invisible background & inter-agent channels:** scheduled tasks, routine
  heartbeats, autonomous project stints, and spawned subagent conversations run
  in internal channels (`chats.internal = 1`) omitted from `GET /api/chats` and
  unread badges by default. History remains persisted and inspectable via
  `GET /api/chats?include_internal=1` and agent `chat.list`/`chat.read` tools;
  user-facing alerts surface only on explicit escalation (`[notify: feed]` /
  `[notify: urgent]`) or actionable failures/approvals.
- **In-chat delegation:** with the existing operator opt-in
  `TROUBADOUR_SUBAGENT_ENABLED=true`, normal chats can call `subagent.spawn`
  without creating a project. The full delegated task is the first durable
  user event of a new internal agent chat, not the parent's history or just
  the truncated title. The child shares account settings and the existing
  endpoint routing/approval policy, but receives its own transcript context.
  A delegated child cannot spawn another child; project worker routing is
  unchanged. The calling turn receives the result or a failure, with an
  **Open transcript** button in its activity drawer. The button opens the
  child's task and result without navigating away from the calling chat.
- A **proactive** dial and quiet hours decide whether and when the agent may
  start a conversation -- and never decide whether a reply you asked for can
  reach you. That is gh #70, below.

## Browser audio attachments

The chat composer keeps selected audio files and the recorded clip in memory.
In a secure browser, `web/recording.js` opens a MediaRecorder and Web Audio
analyser on the microphone tap, with no chooser. Voice is the default;
Settings → Recording stores the optional General audio preference in this
browser. Retries preserve the attempted profile. It prefers Opus in WebM or
Ogg and falls back to MP4.
Voice requests mono at 24 kHz and 32 kbps with speech processing. General
requests stereo at 48 kHz and 96 kbps without speech processing. The browser
chooses the actual capture format. Stop releases the microphone. Leaving the
composer discards the draft and revokes the local playback URL. A denied
microphone request releases the attempted capture context but keeps the panel,
profile, text and attachments. The retry button requests access only on a user
gesture. The Android shell forwards audio-only WebView requests for the
configured origin to Android’s runtime microphone permission; navigation,
cancellation and foreign or mixed-resource requests cannot grant capture.

Send uses the normal authenticated upload endpoint and forwards attachment
IDs with the text. The outbox holds uploaded references only. The existing
server classifies WebM and MP4 by container as video. No new decoder,
transcription service or offline blob store is included.

## What a finished turn tells you

Two rows can follow a turn, from one call (`Engine._surface_done`), and a turn
earns **at most one of them**.

- **The reply notice** (`server/replies.py` for the rule,
  `server/reply_surface.py` for the write, `server/storage/replies.py` for the
  row). A completed direct conversation turn -- main or side chat, text-only,
  tool-assisted or attachment-only -- writes one `feed_items` row titled
  `Reply ready`, which `GET /api/notifications` delivers on the `chat_reply`
  category and Android posts on `tb_chat_reply`. It is written **without**
  `server/feed.py:feed_post`, because that helper is the proactive dial and a
  reply you asked for is not a proactive message: `proactive = off` suppresses
  digests, never your answers.
- **The absence digest** (gh #43): a user-source turn that stored a `tool_call`
  or an error while nobody was watching earns one important-or-not `Work done`
  row, gated by the dial and by `hub.count`. It keeps that hub gate because a
  watcher really does make a digest redundant; the reply notice does not,
  because a hidden tab, a second device and a chat left open in the background
  all hold sockets and none of them means you read the reply. Suppression is
  `chats.last_read_seq`, the same cursor the unread dot subtracts, so the alert
  and the dot agree by construction. Read on any device, no alert on any other.
  After painting, a visible, focused chat posts the last visible row's sequence
  as `through` on its read request. The server advances only through that row,
  even when a later reply arrived while the request was in flight. Older
  clients omitting the parameter still acknowledge the current chat tip.

Two numbers, deliberately different: a notice is keyed by the closing row's
**global** `events.id` (unique across chats, so two chats can never dedup each
other away) while the read test uses the **per-chat** `events.seq` (the only
thing comparable with `last_read_seq`). A wall clock was tried first and is
wrong: `Store._now` truncates to whole seconds while `last_read_at` is
fractional, so a reply in its chat's own second reads as already-seen.

Stopped and failed turns never raise a reply notice -- a cancellation earns
silence and an error earns the important `Work done` row -- and internal
channels and project transcripts never do either (gh #38). The deep link is
`chat/<chat id>/<event id>`: `parseDeepLink` (`web/android.js`) opens exactly
that chat, and the trailing id keeps two replies in one chat apart, since
Android dedups a poll batch on `(category, title, target)` (`Notify.java`).

Reply alerts carry the reply's own body text, truncated to the notification
API's 280-character cap. Chat-reply notifications also carry Reply and
Mark as read actions, handled by `NotifyActionReceiver` without opening the
app: Reply (inline `RemoteInput`) posts to `POST /api/chats/{chat_id}/messages`
(the web UI sends over a WebSocket, which the background receiver has no
access to) and Mark as read reuses `POST /api/chats/{chat_id}/read`; the
receiver cancels the notification once the action lands. The app resolves
the global event ID to a sequence within the target chat and focuses the
matching message if present.
The server checks read acknowledgments before returning a reply. Foreground
status alone only suppresses ordinary Feed alerts. Android posts direct replies
individually, even in a large batch, with stable notification IDs on retry.

The notification API returns `more`, `next_since` and `after_id` for paged
responses. The Feed security setting `TROUBADOUR_FEED_MAX_PAGE` also bounds
each notification page. Resume using `since=next_since` and `after_id` from the last input
row, including when all its page's rows were filtered. Delivery time then
row ID orders ties after quiet hours. Android saves progress after posting
or explicitly suppressing the page. On the final page it saves `now` and
clears the tie breaker. If Android stops the job, the worker checks for
cancellation after network reads and between pages. A new job continues
from the saved cursor.

Posting a notification and saving a cursor are separate operations. If
a later post on the page fails, the next job retries the page. It can
update a notification already shown or recreate one that was dismissed.
Stable IDs and Android’s only-alert-once flag reduce repeated alerts while
a notification remains visible. Delivery is not exactly once.

Older clients still receive `now` and `items`.

## Phones and the Android app

One interface, several shells. `web/sw.js` (a service worker) keeps the
interface and the last data seen usable when the server is slow or unreachable;
messages sent meanwhile wait in a device-side outbox (`web/chat-queue.js`) and are sent
when a socket opens. The Android app (`android/`) is a thin shell around the
same `web/`, bundled into the APK and served under the origin of whatever server
the person connected it to (the address is asked on first launch, never built
in), so cookies, the WebSocket and the CSP behave as in a browser. It keeps its
own copy of the server's answers so it works offline on `http` too, and adds
granular native-channel notifications (a 15-minute check of
`GET /api/notifications`, keyed on delivery time, filtered server-side and
locally by owner-scoped master and per-category preferences at
`GET`/`PUT /api/notifications/preferences` across 7 Android
`NotificationChannel`s, plus an origin-checked `TroubadourNotify` JS bridge to
Android notification settings), file picking, downloads and opening at a tab.
When the Android WebView reloads to use a different server UI, `web/android.js`
carries unsent composer text through that one reload in origin-scoped
`sessionStorage`. The next boot consumes the record. Only the same account
and an existing chat can receive the text, and explicit links take precedence.
This handoff does not send a message or save attachments. The shell shows
a loading indicator while the initial chat list is pending.

Each server builds and signs its own APK (`scripts/build_android.sh`) and serves
it at `/android/troubadour.apk`; `server/webbuild.py` gives `web/` one build id,
which the app and the server compare so the app never runs an older interface
against a newer server. When an updated APK signed with the same key is
available (`version_code` / APK metadata comparison, independent of live web UI
edits), a conditional navbar indicator (`web/updates.js`) opens an **App update
available** modal that drives the native `AppUpdater` (`TroubadourApp` bridge):
it downloads the APK into app-private cache storage, verifies SHA-256, package
identity, version monotonicity, and full signing-certificate match, handles
`REQUEST_INSTALL_PACKAGES` permission return/resume, and streams directly into
Android's native `PackageInstaller` system confirmation dialog. Supported
Android mobile browsers show an independent **Get the Android app** promotion
glyph with session dismissal and persistent dismissal (resettable in
**Settings → Android app**).

The compiled manifest and Gradle output supply the minimum Android API,
supported ABIs (empty for a universal shell) and build variant to
`/api/android`. Older records leave those fields null. Browser offers prefer
[platform version hints](https://developer.chrome.com/docs/privacy-security/user-agent-client-hints)
and translate known versions using [Android API levels](https://developer.android.com/tools/releases/platforms).
A reduced Android 10 user agent alone cannot establish compatibility.
A contradictory platform, conflicting versions or an unsupported hint
leaves the result unknown. These checks cannot detect a consistent spoof.
New publications require both build records. Native shells wait for a
valid SDK and nonempty list of recognized ABIs before deciding. Missing
or invalid profiles show unknown even if the browser reports a version.
The shell posts its SDK, ABIs, low-RAM flag and heap class to the main frame
at the configured origin. These values stay on the device. Only the SDK and
ABIs affect APK offers. The installer still checks the package itself.

## Server updates

`server/updater.py` and `server/update_routes.py` check canonical GitHub
Releases for newer stable versions on a cached schedule (gracefully tolerating
offline hosts) and expose conditional owner-only indicators
(`GET /api/updates/indicators`) and owner-only management endpoints
(`GET /api/system/updates`, `POST /api/system/updates/check`,
`POST /api/system/updates/apply`, surfaced under **Settings → System**).
Updates execute outside the restarting server process via
`scripts/apply_update.py` under an exclusive `fcntl.flock` lock: preflight
checks, verified tag fetch/checkout, dependency sync, a consistent `sqlite3`
backup taken just before migrations, migrations, conditional Android APK rebuild preserving signing keys,
service restart, `/healthz` verification, and automatic git + database rollback
on failure with redacted state/logs. Unsupported installations receive safe
manual update instructions instead of attempting an in-place mutation. When a
newer stable release exists on such an installation, the owner indicator is
labelled **manual server update required** and opens the Settings → System
manual guidance instead of presenting an apply action. Staged and unstaged
changes to tracked files block self-update by default. Untracked files alone do
not block it. If the verified release would overwrite a local untracked or
ignored file, Git refuses the checkout and the update reports the collision.

Write fence (#97): before the backup, the updater sets a fence
(`<update_dir>/write-fence.json`: job id, start, bound, child pid) and drains
in-flight writers with a bounded `BEGIN IMMEDIATE`, so no write acknowledged
before the snapshot can be reverted by a rollback. While the fence is active
every `Store` write method (all 110, via the `_rolls_back` choke point)
refuses with `WriteFencedError` -- never applied, never spooled -- and the
HTTP edge answers 503 with `Retry-After`. Admission and draining share one
synchronization, the SQLite write lock itself (the drain runs in a separate
process, so no in-process lock can reach it): each write takes the store
lock, opens its write transaction with `BEGIN IMMEDIATE`, and re-checks the
fence once that transaction is held. A fence set after the first check but
before the `BEGIN` is caught by the re-check; a fence set after the `BEGIN`
leaves the drain waiting on the write until it commits, so the snapshot
includes it. Either a write commits before the snapshot or it refuses --
never after it. Known limitation (#110 review, round 5): the unconditional
`BEGIN IMMEDIATE` means a decorated method that ends up only reading (a
guard-clause early return) now takes the RESERVED lock and can die
`database is locked` where it previously succeeded as a read. In practice
the window does not exist outside an update: the migration subprocess
holds the write lock only while the fence is active, when every Store
write is refused at the pre-check and never reaches the `BEGIN`, and the
drain is 60 s bounded and also runs fenced. Deferring the `BEGIN` to the
first write would reopen the admission race above, so the lock profile is
accepted as a documented trade-off, pinned by
`test_decorated_early_return_under_contention`. A chat message refused by the fence is reported back over
the WebSocket as a transient `write_fenced` frame (never stored: a stored
error event would call the same fenced append and die silently), and
read-only authentication keeps working while fenced: `session_user`
skips the incidental `last_seen` refresh (and the expired-session reap)
instead of failing the request, retrying the touch once the fence lifts.
A message that arrives while the fence is active is refused at once, not
queued: a queued message would vanish on a service restart with no
refusal, or run once the fence lifts despite being submitted during the
refusal window. A message admitted just before the fence was set is
refused when its turn starts -- the queue drain re-checks the fence at
dequeue, and the turn start re-checks it before the echo row -- but if
the fence has already lifted by then the turn runs: that message was
submitted before the fence existed, so it was never in the refusal
window, and the update is complete or rolled back. A durable spool-and-replay queue across a server restart
(ordering, conflicts, expiry) was judged a larger build than the
guarantee needs.
The bound is 20 minutes (dependencies 300 s + migrations 120 s + Android
build 600 s + restart 60 s + health 30 s + margin), one constant
(`WRITE_FENCE_MAX_MINUTES`) shared by the enforcer and the Settings screen,
which states the pause before the owner clicks Update. The fence releases
after the health check passes, or after rollback completes on failure;
a SIGKILLed child leaves a fence that goes stale as soon as its pid is gone,
and the TTL bounds it even if the pid were reused. An unreadable fence
file fails closed: it is treated as active until its mtime plus the TTL,
so a corrupt file can never silently re-admit writes. The health wait is
capped to the fence's remaining lifetime (less a reserve for the rollback),
and a rollback whose fence has already expired does not restore the
snapshot: writes acknowledged after expiry stay live for manual recovery
instead of being reverted. Each refused write is
counted, and the job state records the window and the count, so the failure
path can say what was fenced, for how long, and that nothing was spooled.
Boot-time schema/heal writes are exempt from the fence: a server restarting
mid-update must be able to heal its own interrupted turns or it can never
pass its health check, and the heals are idempotent, so a rollback that
reverts them loses nothing. The pre-rollback archive + warning stays as the
backstop for anything the fence cannot cover (a write that slipped through
before the fence was set, a crashed fence, a writer outside the Store).

## Front end

`web/` is a set of classic scripts loaded in order from `index.html` (shell,
chat, feed, `project-cycle.js`, `project-review.js`, `updates.js`, views,
`settings-notifications.js`, settings, sandbox pane with desktop session
selector) over a design-token stylesheet set in `web/css/`. There is no bundler
and no framework; the page is served with `Cache-Control: no-cache` and a
strict Content-Security-Policy.

The shell keeps its own state honest on a timer rather than trusting frames it
may not have received: approvals, the feed badge, the chat list and the agent's
name and avatar all ride `APPROVAL_POLL_MS` in `startShellPollers`
(`web/sandbox.js`), each comparing before it paints (`refreshAgentIdentity` in
`web/core.js`, `#65`).

### Visual tool actions

A desktop capture or sandbox image read can replace the single tool image
slot. After the next model call succeeds with that slot still present,
the loop records an activity status with a `visual_action` identifier
(round plus call index) and a short label. The activity group counts
distinct identifiers. Tool counts remain independent. Reusing the image
on a later request emits nothing. Slots replaced before sending, removed
during compaction or stripped on text fallback contribute nothing.
Failures retain their visible explanation. Older success notices have
no action identifier, so replay hides those notices without guessing
a count. User attachments and published screenshots keep their own rows.
Only the allowlisted tools (`fs.read_image`, `desktop.screenshot`,
`desktop.zoom`, `chat.show_attachment`, and an approved `node.exec`
`desktop.screenshot` frame labelled Node screenshot) emit a visual action; a
capture path from any other tool is not counted. A node frame replaces the
slot and its standalone success notice is gone, so a mixed round marks the
surviving node frame only. A model call preempted mid-flight or lost
to a process restart emits no action: the requeued turn rebuilds from events
and counts only a later successful call that actually carries an image. That
is an accepted undercount for the aborted request, pinned by the image-read
suite.
