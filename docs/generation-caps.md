# Generation & Execution Caps Inventory

Canonical audit and policy for model generation budgets, execution limits, and
`finish_reason=length` recovery across Troubadour (`#42`).

## Core Policy

1. **No arbitrary magic caps.** Do not hardcode fixed token, word, character,
   turn, iteration, or wall-clock ceilings inherited from stale conventions or
   guessed by agents. Do not "fix" an arbitrary cap by replacing it with a
   larger arbitrary cap.
2. **Derive from capabilities and explicit policy.** Discover model context
   windows and output limits from `/models` (`agentcore/client.py:discover_capabilities`)
   and combine them with account/host configuration (`server/config.py`) and
   remaining context capacity (`agentcore/budgets.py`). When an endpoint does
   not report an output ceiling, omit `max_tokens` rather than fabricating a
   small cap that starves reasoning models.
3. **Every retained limit needs evidence, not a rationale.** A limit is allowed
   only when an explicit requirement, documented intended behaviour or a verified
   technical dependency needs it, and the number has been checked against the real
   workload. It gets a row in the [limit ledger](#limit-ledger) naming its kind and
   that evidence, and defaults to no limit unless the evidence says otherwise.
   Work already done is never discarded to enforce one.
4. **Cause-specific `finish_reason=length` recovery.** Never blindly retry an
   identical request after `finish_reason=length`. Inspect finish/usage
   telemetry (`prompt_tokens`, `completion_tokens`, `reasoning_tokens`), log
   diagnostics server-side without exposing private reasoning or secrets in
   user UI, and change conditions before retrying:
   - Restrictive `max_tokens` → raise within supported capacity or clear.
   - Tight remaining context window → compact context first.
   - Partial output (`content` present) → checkpoint and resume seamlessly,
     stitching into one response and preserving partial work on hard limits.
   - Incomplete tool call arguments → never execute; preserve already-completed
     side-effectful calls without replay and return explicit length-truncation
     feedback so the model emits smaller/split calls.
   - Reasoning-only exhaustion with room left → inject concise-conclusion
     turn-local guidance once; halt cleanly if a provider hard limit persists.
5. **Nothing but the user's stop ends a turn.** No turn ceiling, no failure
   streak limit, no continuation-hop limit: a model that fails the same way
   many times and then succeeds finishes the turn. Cancellation (`_stop`) is
   honored at every boundary.
6. **Background visibility (`#38`).** Background failures on internal channels
   stay persisted in their internal channel and server logs without flooding
   user chat or notifications.

## Repository-Wide Cap Inventory

### Removed / Remediated Arbitrary Caps

| Location | Prior Cap | Provenance / Impact | Remediation (`#42`) |
|---|---|---|---|
| `server/project_attention.py:decide` | `max_tokens=150`, `timeout=10` | Arbitrary small cap starved reasoning models before emitting JSON, silently dropping milestone updates. | Removed both; omits `max_tokens` (capability-aware) and inherits `LLM_TIMEOUT_S`. Deterministic schema validation bounds accepted output. |
| `server/feed_notifications.py:_compose` | `max_tokens=220` | Arbitrary small cap starved reasoning models before emitting grounded summary JSON. | Removed; omits `max_tokens`. `_grounded_text` enforces concise grounded output deterministically. |
| `server/node_broker.py:call` | hardcoded `timeout: float = 30.0` | The broker abandoned a remote-node RPC after 30 s that nothing on the call path could raise, while `params.timeout` still told the node to run for up to 300 s: every command over ~30 s was reported as `remote node operation 'shell' timed out` however long its caller had asked for (measured: a 45 s command failed at 30.01 s with `timeout: 120`). | Removed (#296): the declared timeout is the wait, plus a 5 s grace for the node to stop the command and report it; with nothing declared the bound is the ceiling the node advertises for itself, and an operator ceiling (`TROUBADOUR_NODE_RPC_MAX_S`, default 0 = none) may be smaller. |
| `agentcore/exec_env.py` `node.exec` | `params.timeout` was inert | Only reached the node; the broker's shorter default always won, so the tool advertised a free-form `params` object whose timeout was decorative. | Honoured end to end (#296), bounded by `min(node timeout_max_s, TROUBADOUR_NODE_RPC_MAX_S)`, refused at call time above it, and the ceiling is published in `env.list`. |
| `server/acceptance.py:read` | `timeout=120` | Hardcoded override ignored configured LLM timeout and background idle streaming policy. | Removed override; inherits caller/configured timeout policy. |
| `agentcore/loop.py:run_turn` | Single blind identical retry on empty `finish_reason=length`; no partial-output resume; no progress-based stall guard | Replayed identical failing requests under `finish_reason=length`, causing repeated `model returned no content after retry (finish_reason=length)` failures on project reports; silently emitted truncated partial outputs; could spin infinitely on repeated malformed tool calls. | Replaced with `agentcore/budgets.py`: capability-aware budget lift, tight-context compaction, partial-output continuation with checkpoint preservation, non-executing incomplete tool-call feedback preserving side effects, concise-completion steer. |
| `agentcore/client.py:_probe_window` | Context window only; no output limit discovery | Callers had no visibility into model `max_output_tokens` / `max_completion_tokens`. | Extended to `discover_capabilities()` probing `meta`, `top_provider`, and top-level fields without fabricating unknown limits. |

### Retained Justified Limits (Technical / Resource / Security / User Policy)

| Location | Limit / Setting | Class | Justification |
|---|---|---|---|
| `agentcore/context.py`, `server/config.py` | `TROUBADOUR_CONTEXT_WINDOW`, `TROUBADOUR_CONTEXT_WINDOW_DEFAULT` (`32768`), `TROUBADOUR_MAX_OUTPUT_TOKENS` (`4096`), `TROUBADOUR_COMPACT_MARGIN_TOKENS` (`1024`) | Technical / Provider Window | Reserves headroom for prompt calibration and replies when calculating compaction trigger; overridden by account setting, host env, or `/models` discovery. |
| `agentcore/summary.py`, `agentcore/fold.py` | `_SUMMARY_TOKENS_SHARE` (`0.12`), floor `256`, ceil `12288`, `_SUMMARY_HEADROOM_TOKENS` (`4096`), `_clamp_summary` | Technical (Compaction Invariant) | A compaction summary must be strictly smaller than the ~80% history it replaces; otherwise compaction fails to shrink the request. |
| `agentcore/fit.py` | `_MIN_MSG_CHARS` (`200`), `_RETRY_SLACK` (`0.75`), `_RECALIBRATE` (`0.8`) | Technical (Guaranteed Fit) | Guarantees outgoing prompt arrays fit endpoint context windows without infinite trim loops. |
| `agentcore/loop.py` context-overflow recovery | one smaller resend | Technical (provider refusal) | #626 explicitly requires one forced compaction and retry, then the error surfaces if the provider still refuses; tests reproduce llama.cpp’s exact error. This is the existing context-recovery guard, not a turn-count limit. |
| `server/config.py`, `agentcore/client.py` | `TROUBADOUR_BACKGROUND_IDLE_S` (`1800`), `BACKGROUND_RETRIES` (`4`), `ENDPOINT_COOLDOWN_*` | Transport (dead-peer detection) | Nobody is watching a background call, so a connection that has gone silent is the only thing that would otherwise hold a job forever. These bound silence and retry transient failures; they never bound how long a model may work. Interactive calls have no timeout (`TROUBADOUR_LLM_TIMEOUT_S`, default `0`): Stop ends them. |
| `server/config.py` | `RESEARCH_PAGE_MAX_KB` (`1024`), `RESEARCH_ALLOW_PRIVATE` | Security | SSRF and memory-bomb defense on pages the server fetches for the Feed; the model sees the page up to that bound. |
| `server/config.py` | `LOGIN_MAX_FAILURES`, `LOGIN_WINDOW_S`, `SESSION_TTL_S` | Security | Credential-guessing throttle and session lifetime. |
| `server/config.py` | `TROUBADOUR_SANDBOX_MEMORY/CPUS/PIDS/CPU_SHARES/RAM_RESERVE_GB`, `TROUBADOUR_DISK_FLOOR_GB`, `TROUBADOUR_MAX_UPLOAD_MB`, `TROUBADOUR_MAX_MEDIA_SECONDS`, `TROUBADOUR_IMAGE_TURNS`, `TROUBADOUR_LLM_TIMEOUT_S`, `TROUBADOUR_WARM_*`, `TROUBADOUR_RESEARCH_TOPICS/FETCH_MAX/IMAGES_MAX`, `TROUBADOUR_DESKTOP_IDLE_S` | Operator opt-in | All default to "no limit". An operator who has a real constraint on their host sets one; nothing is imposed by default. |
| `sandboxctl/manager.py` | `--shm-size=1g` | Technical | Chromium crashes on the container default 64 MB `/dev/shm`. |
| `server/storage/base.py` | `MAX_TITLE`, `MAX_SETTING` | Storage hygiene | Field-length bounds on titles and settings rows. |

### Removed with the project and tool-output work

| Location | Prior cap | Remediation |
|---|---|---|
| `server/supervisor.py`, `server/config.py` | `PROJECT_MAX_TURNS` (40), `PROJECT_BUDGET_CHARS` (200000), overrun stop, check backoff ladder, `REPORT_CAP` (6000), `SUBAGENT_MAX` concurrency semaphore | Removed. A worker stint ends when the worker hands back; reports are stored and shown whole. The `max_turns`/`budget_chars` columns stay at 0 so a rollback still reads the database. |
| `agentcore/loop.py`, `tools.py`, `fold.py`, `exec_env.py`, `web_tools.py` | tool results cut to 4000/6000 chars on write, in the model's context, in subagent answers, and `web.read` paging | Stored and shown whole. |
| `sandboxctl/desktop_sessions.py` | `MAX_PROJECT_DESKTOPS` (2) with a slot queue | One desktop per project, no cap. |
| `server/project_brief.py` | `PROJECT_BRIEF_MAX_BYTES` (12000) | Read and written whole. |

## Limit ledger

Every setting whose name reads as a limit (`MAX`, `LIMIT`, `TIMEOUT`, `TTL`,
`FLOOR`, `RESERVE`, `RETRIES`, `BACKOFF`, `COOLDOWN`, `IDLE`, `WINDOW`, `_S`,
`_MB`, `BYTES`, `CHARS`, `TOKENS`, ...) has a row here, or `python3
scripts/check_docs.py` fails. The row is where a limit has to earn its place:

- **Kind** is one of `opt-in` (default 0 / empty / -1 = no limit), `cadence`
  (how often something runs; no work is dropped), `pacing` (spaces retries; never
  gives up or drops work), `security` (a named boundary), `transport` (detects a
  dead peer), `integrity` (protects stored data from a bad write) or
  `technical` (a named external bound).
- **Evidence** names the requirement, behaviour or measurement that needs it. "To
  be safe", "to avoid runaway", "a sensible default" and a guessed number are
  not evidence. A limit with a non-zero default and no evidence is a defect.

| Setting | Default | Kind | Evidence |
|---|---|---|---|
| `scripts/release_apk.py` stable version fields | 0–1279 each, excluding 0.0.0 | technical | #504 requires deterministic version ordering. 1280 is the largest uniform radix with three fields fitting the existing Android MAX_CODE of 2,100,000,000. 1280³ is 2,097,152,000 and 1281³ is 2,102,071,041. Tag v1.0.0 and candidate 1.1.0 fit. Reject overflow and zero instead of reusing a code. |
| `nodes/troubadour_node/updates.py` `MANIFEST_MAX` (65536), `SIGNATURE_SIZE` (64), `UNPACKED_MAX` (64 MiB), `ENTRIES_MAX` (10000), `TIMEOUT_S` (30) | fixed | security / transport | The update server is not trusted for code (offline signing, #264), so it must not fill the disk or hang the updater. The shipped node package is ~188 KiB across 8 files: the manifest cap is ~10x a real fixed-field manifest, the signature size is the Ed25519 exact length, the unpacked cap is >300x the package, and the entry cap >1000x its file count. Downloads stream under these caps and refuse rather than truncate. |
| `nodes/troubadour_node/client.py` reconnect scheduling: `RECONNECT_BACKOFF_MIN_S` (2), `RECONNECT_RESET_S` (60), `RECONNECT_BACKOFF_MAX_S` (120), `RECONNECT_OUTAGE_MAX_S` (30) | fixed | pacing | #260: a flapping link reconnected ~1/s (10,046 audit connects in 4h measured on a self-hosted instance) because every clean `run_once` return reset the backoff. The 120 s flap cap is measured: a 300 s immediate-drop simulation gives mean 8.8 / max 10 connects over 2000-5000 jitter seeds against the observed ~300, while a 30 s cap would still give 17-19 mean/max. The 30 s outage cap (`run_once` raises) is the pre-#260 value, kept so recovery after a server update does not regress (criterion 4: measured old mean 15 s / max 30 s; one shared 120 s cap made that mean 45 s / max 119 s). The reset needs a sustained 60 s session so a drop-at-once link keeps growing. |
| `server/node_broker.py` `_OFFER_NOTES_MAX` (65536) | fixed | security | A node-reported release offer is displayed in Settings; notes are capped at the same 65536-byte ceiling as the signed release manifest (MANIFEST_MAX), and state/version/target shapes are validated before storing. |
| `TROUBADOUR_EVENT_PAYLOAD_BYTES`, `TROUBADOUR_EVENT_PENDING`, `TROUBADOUR_EVENT_PER_MINUTE` | 0 disables local intake | security | #57 and #166 require bounded event data, queues and admission rates. The trusted caller supplies positive budgets for each ID and body, concurrent connections, queued plus running work, and arrivals per account in a rolling minute. An incomplete frame must release its slot within one admission window (60 seconds), including EOF. Reject and allow retry without truncation or eviction. `MAX_DEPTH` (100) bounds JSON nesting explicitly instead of leaving it to the interpreter recursion threshold, and capabilities are length-checked (43 chars, the generated size) before hashing. The scheduled channel serves one run per account at a time. |
| `TROUBADOUR_EVENT_HTTP_TIMEOUT_S` | 120 | technical | A listener's HTTPS socket must time out a hung upstream instead of stalling silently; configurable, and the control stream still stops the child when the server closes it. |
| `TROUBADOUR_EVENT_RETRY_MAX_S` | 3600 | technical | Listener disconnect backoff doubles from one scheduler tick but is capped below time values that would overflow SQLite's signed 64-bit integer and wedge retries; a confirmed delivery or resume resets it. |
| `scripts/release_desktop.py` | 60 s startup, 1 s probe, 30 s collect/cleanup, 900 s docker, 10 s registry | technical | Release acceptance uses the same readiness window and probe budget as `SandboxManager._wait_ports` and `SandboxManager._novnc_ready`; every docker exec probe is bounded to 1 s so a wedged supervisorctl/xdotool cannot outlive the 60 s window. Post-probe package/OS reads, container logs and `rm -f` are bounded to 30 s, long docker build/push/pull/inspect calls to 900 s, and each GHCR token/manifest request for `check_anonymous_pull` to 10 s. Verified with XFCE, noVNC and the RFB greeting in a network-isolated local container. |
| `TROUBADOUR_SANDBOX_MEMORY`, `TROUBADOUR_SANDBOX_CPUS`, `TROUBADOUR_SANDBOX_PIDS`, `TROUBADOUR_SANDBOX_CPU_SHARES` | none | opt-in | An operator with a shared host sets them; the product imposes none. |
| `TROUBADOUR_SANDBOX_RAM_RESERVE_GB`, `TROUBADOUR_DISK_FLOOR_GB` | 0 | opt-in | Admission checks an operator turns on for their host. |
| `TROUBADOUR_SANDBOX_IDLE_S` | 1800 | cadence | Used only in `elastic` mode (the owner's choice to stop idle containers); `always-on` ignores it. |
| `TROUBADOUR_MAX_MEDIA_SECONDS` | 0 | opt-in | Check decoded duration before indexing an upload. Zero disables the ceiling. |
| `TROUBADOUR_MAX_UPLOAD_MB` | 0 | opt-in | No cap unless the operator sets one. |
| Speech worker lock | 1 per sandbox | technical | #160 requires bounded concurrency. Moonshine peak RSS reached 296 MiB per worker. Median latency increased from 4.31 to 5.58 seconds with two workers on the six-clip CPU probe in #247. Busy calls return an explicit error. |
| Speech `BLOCK` | 16 s plus up to 1 s lookahead | cadence | The longest English sample in #247 ran just under 17 s. Keep that sample together, stream longer input in consecutive blocks and include the final partial block. |
| `TROUBADOUR_IMAGE_TURNS` | 0 | opt-in | 0 sends every picture-bearing turn. |
| `TROUBADOUR_EXTENSION_OUTPUT_BYTES` | blank | opt-in | The operator sets the permitted worker response size before enabling execution (#171). The Docker probe accepts a JSON echo and rejects a 2,000-character reply under a 1,024-byte test allowance. An oversized result fails the call without returning partial data. |
| `TROUBADOUR_EXTENSION_MAX_CPU_MILLIS`, `TROUBADOUR_EXTENSION_MAX_MEMORY_BYTES`, `TROUBADOUR_EXTENSION_MAX_PROCESSES`, `TROUBADOUR_EXTENSION_MAX_SECONDS` | blank (required with extension worker) | security | #171 makes package-declared resources live Docker limits; unvalidated values like 10^15 memory or 10^9 seconds could exhaust the host. All four positive operator maxima must be configured with `TROUBADOUR_EXTENSION_IMAGE` and `TROUBADOUR_EXTENSION_OUTPUT_BYTES`; a package above any maximum is refused at grant, dispatch and `DockerWorker._create`, before any container is created, and the created container is read back to confirm the declared CPU, memory, swap, process and duration values were applied, that no non-private namespace mode (process, IPC, hostname, user, cgroup), device, device request, device cgroup rule, writable path, group, restart policy or foreign cgroup was added, and that none of the controls the worker never names (host config mount, container-id file, volume driver, container link, published ports, extra hosts, DNS, sysctl, ulimit, annotation, init, CPU shares or set, real-time CPU, memory reservation, block IO) is recorded at all; removal is confirmed against the daemon's container list, not the delete command's exit code (checked by `test_extension_packages`, `test_extension_live`, `test_extension_grants`, `test_extension_worker`). |
| `TROUBADOUR_LLM_TIMEOUT_S` | 0 | opt-in | 0 waits for the model; Stop ends the call. |
| `TROUBADOUR_WARM_ACTIVE_DAYS`, `TROUBADOUR_WARM_MAX` | 0 | opt-in | 0 warms every account, as `always-on` mode promises. |
| `TROUBADOUR_DESKTOP_IDLE_S` | 0 | opt-in | A project desktop is released when its project ends. |
| `TROUBADOUR_NODE_RPC_MAX_S` | 0 | opt-in | 0 adds no ceiling of the server's own: a remote-node call gets the timeout its caller declared (which the node honours) and an undeclared call gets the ceiling that node advertises for itself (`timeout_max_s`, 300 s in the shipped node). An operator who wants a harder bound on the nodes they own sets one; a call asking for more is refused when it is made, naming both numbers (`docs/remote-nodes.md`). |
| `TROUBADOUR_DESKTOP_LEASE_S` | 120 | transport | Frees a lease whose holder died; a live holder renews it on every action. |
| `nodes/troubadour_node/x11.py`, `nodes/troubadour_node/wayland.py` loginctl probe | 5.0 s | technical | A hung logind must not wedge the node heartbeat or hold the attended lock; matches the node's existing 5 s local command probes in `handlers.py` and fails closed on timeout. |
| Typed desktop text | 10 MiB (`MAX_TRANSFER_BYTES`) | technical | Reuses the node's existing transfer boundary so one desktop input request cannot exceed what a node result/transfer may carry; oversized text is refused before any XTEST event, and the confirmation dialog shows a truncated preview. |
| `TROUBADOUR_RESEARCH_TOPICS`, `TROUBADOUR_RESEARCH_FETCH_MAX`, `TROUBADOUR_RESEARCH_IMAGES_MAX` | 0 / 0 / -1 | opt-in | All interests, all pages, every card gets its picture unless set. |
| `TROUBADOUR_RESEARCH_PAGE_MAX_KB` | 1024 | security | Bounds what one fetched page may make the server hold (memory-bomb defence); a page is read to this bound, then given whole. |
| `TROUBADOUR_RESEARCH_TIMEOUT_S` | 10 | transport | Fetching a third-party page; a hung site must not hold a Feed pass. |
| `TROUBADOUR_RESEARCH_EXCERPT_MIN_CHARS` | 400 | integrity | A page read to fewer characters gives the writer nothing to cite; posts written from a snippet were empty ("trending list" with no names). |
| `TROUBADOUR_AUTO_TITLE_MIN_CHARS` | 40 | integrity | A chat shorter than this has no context to title from. |
| `TROUBADOUR_AUTO_TITLE_MAX_FAILURES` | 0 | opt-in | 0 never gives up on a chat's title. No built-in ceiling: the audit that found chats at 10 failures was an outage symptom (subagent endpoint down, `allow_main_fallback=False`), and the capped backoff below already spaces retries until the endpoint recovers; a default ceiling would permanently drop titles that would otherwise succeed. An operator may set >0 to bound retry work for a chat. |
| `TROUBADOUR_AUTO_TITLE_BACKOFF_S` | 300 | pacing | Spaces retries of a failing title call; the chat is retried indefinitely unless an operator ceiling above is set. |
| `TROUBADOUR_BACKGROUND_IDLE_S`, `TROUBADOUR_BACKGROUND_RETRIES`, `TROUBADOUR_BACKGROUND_BACKOFF_S`, `TROUBADOUR_BACKGROUND_BACKOFF_MAX_S` | 1800 / 4 / 15 / 120 | transport | Nobody watches a background call, so silence is the only sign a connection died; retries ride out a struggling server. A model that is still producing tokens is never cut off. |
| `TROUBADOUR_ENDPOINT_COOLDOWN_S`, `TROUBADOUR_ENDPOINT_COOLDOWN_MAX_S` | 60 / 1800 | pacing | Stops background work hammering an endpoint that answers nothing; resumes by itself. |
| Scheduled recovery (#108) | one retry, one verification | cadence and duplicate prevention | Exponential backoff spaces the two background attempts by one scheduler tick then two. A single run at a time owns the account's shared scheduled channel to keep tool effects attributable. Other tasks stay due. `tests/test_scheduled_recovery.py` checks both delays, overlapping claims, interruption, edits and unsafe replay. |
| `TROUBADOUR_CRON_TICK_S`, `TROUBADOUR_HEARTBEAT_TICK_S`, `TROUBADOUR_PROJECT_TICK_S` | 30 / 1800 / 15 | cadence | How often a scheduler looks for due work. |
| `TROUBADOUR_FEED_REFRESH_S`, `TROUBADOUR_FEED_RETRY_S`, `TROUBADOUR_FEED_NOTIFY_BATCH_S` | 14400 / 1800 / 120 | cadence | When the Feed researches, retries a failed pass, and groups notifications. |
| `TROUBADOUR_FEED_MAX_PAGE` | 500 | security | Bounds the rows one Feed or notification response can return. Feed uses `before`. Notifications use `next_since` and `after_id`. The reply suite retrieves 52 tied rows with the maximum set to 51. |
| `TROUBADOUR_LOGIN_MAX_FAILURES`, `TROUBADOUR_LOGIN_WINDOW_S` | 8 / 600 | security | Credential-guessing throttle on one (client, email). |
| `docs/spikes/openui/registry.mjs` | 100,000 source bytes, 48 non-root components, 24 delimiters, v1 field maxima | compatibility | Isolated prototype for untrusted model output. Mirrors `agentcore/cards.py` structural budgets and `web/cards.schema.json` field maxima. `registry.test.mjs` checks exact and over-boundary source, component, text, link and chart inputs against those sources. The 120-point plotting reduction is not an input limit. |
| `TROUBADOUR_SESSION_TTL_S` | 604800 | security | Session cookie lifetime; a day signed users out mid-use. |
| `TROUBADOUR_WATCH_TTL_S` | 0 | opt-in | A page watch the owner made lasts until retired. |
| `scrolling_headlines_days` | blank | opt-in | #66 limits only ticker visibility to the selected rolling days. Values must round-trip as positive JavaScript safe integers (up to 2^53 − 1). No data is discarded. |
| `TROUBADOUR_UPDATE_CHECK_TTL_S` | 3600 | cadence | How often the release check hits GitHub (rate limits). |
| Failed project worker checks (#627) | Existing BACKGROUND_BACKOFF_S / BACKGROUND_BACKOFF_MAX_S, at least PROJECT_TICK_S | pacing | #625 reports over 10,000 failed worker requests in three days; #627 requires increasing check delays and visible error state. Reuse the existing endpoint retry pacing, reset after a successful check, and never stop the project because of the failure count. |
| Project supervision no-text deferral (#310) | Existing BACKGROUND_BACKOFF_MAX_S (120), only when a supervision turn produced no assistant text | pacing | A failed supervision turn re-emitted the same error on every 15s PROJECT_TICK_S tick while the endpoint stayed down (15s gap cluster of 15606 events in two days). Defer the next check by the existing endpoint retry ceiling instead; a turn with assistant text still re-checks immediately. No new constant: reuse, as #627 does. |
| Project reviewer context refusal (#628) | strictly below measured rejected request size (aim at existing `_RETRY_SLACK` of 0.75); until success or route/window change | technical | A provider context refusal is evidence that the actual request did not fit; the next durable attempt trims metadata/evidence within a smaller measured bound, never resends an irreducible prompt, never drops the pending question or prematurely marks temporarily omitted review evidence as seen. |
| Project supervision review cadence | 3 completed worker rounds | cadence | #24 requires a project-scoped, manager-adjustable positive interval counted in completed model rounds. Pending periodic checks coalesce; the worker is not stopped. |
| Project supervision review evidence and output | derived from the account's resolved model context window (`_budget` / `_window`), no fixed number | technical | #24 requires review evidence and stored verdict/guidance to fit the configured model context; a review that cannot fit defers representable omitted evidence rather than losing it, counts an event too large to fit even alone as seen so the cursor cannot freeze, trims metadata with a note, and refuses an output larger than one context window. |
| `TROUBADOUR_COMPACT_CHARS` | 0 | opt-in | Extra history bound; the token trigger alone decides by default. |
| `TROUBADOUR_COMPACT_IMAGE_TOKENS` | 1024 | technical | What an attached 1024 px frame costs against the context window; about a thousand tokens on the vision encoders this app talks to (`server/config.py`); overridable per deployment. |
| `TROUBADOUR_MEMORY_TIDY_FLOOR`, `TROUBADOUR_MEMORY_TIDY_MIN_RATIO`, `TROUBADOUR_MEMORY_TIDY_MAX_RATIO` | 2000 / 0.25 / 1.2 | integrity | A model rewrite of MEMORY.md outside this band is discarded unwritten, so a bad tidy can never gut or inflate the file; the old file stays. |
| `scripts/release_smoke.py` `STARTUP_WINDOW_S` / `STARTUP_POLL_S`, `REQUEST_TIMEOUT_S`, `PHASE_TIMEOUT_S`, `SHUTDOWN_TIMEOUT_S` | 60 s / 0.25 s, 10 s, 120 s, 10 s | technical | The archive boot check reuses the same readiness window and polling interval as `SandboxManager._wait_ports`, so a server that never reports started fails the check with its name instead of spinning until GitHub's six-hour job limit. Each probe passes the 10 s timeout the journey suites give requests (`tests/journey_kit.py`), so a handler blocked on the store lock reads as a named failure instead of hanging the dry-run job. Each phase subprocess is bounded at 120 s (60 s readiness window plus its probes) and server shutdown at 10 s, so a wedged child cannot hold the dry-run job open. |
| `scripts/release_ci_gate.py` `--wait-minutes`, `--interval-seconds` | 60 / 20 | technical | #76 requires a tag pushed mid-CI to be refused; waiting is kinder, so the gate waits while a run is unfinished. 60 minutes is measured headroom over a real run (the 50 most recent completed `CI` and `Security` push runs, read from the API on 2026-12-09: median 3.0 minutes, p95 6.6, worst 8.0 - so ~8x the slowest) and stays inside GitHub's 6-hour job limit; `0` refuses at once. Nothing is dropped - the release simply does not publish. 20 s spaces the run and check reads. With one workflow catalog read per invocation, a full 60-minute wait is about 180 polls and 361 single-page reads, within the 1000 requests per hour per repository `GITHUB_TOKEN` is allowed, and the same budget is shared with the CI, Security and CodeQL runs of the repository; the wait is normally ~10-25 polls (~21-51 single-page reads), because a run is over in the 3-8 minutes measured. Reading faster buys nothing - a run takes minutes. Both bounds say which flag and environment variable move them when they fire. A `--wait-minutes` above 300 is bad input (exit 2): GitHub cancels a job at its 6-hour limit, and the gate is its own job (round 12), so the limit that binds here is the gate job's own budget - a wait that cannot fit inside it with room for the checkout and the report that bracket the wait would end with the runner killing the gate job - no verdict, no `::error::` annotation, no summary row to triage, the very outcome the bounded wait exists to prevent. The publish steps run in a later job with their own 6-hour budget and are not constrained by this ceiling. |
| `scripts/release_ci_gate.py` `--missing-run-minutes` | 2 | technical | A required workflow that has reported nothing for the commit is not a run still going: measured on the live API on 2026-12-09, GitHub created the `push` run 3-4 seconds after the commit landed on main for every one of the 15 most recent push runs, and the release job reaches the gate tens of seconds after the tag push. The short bound refuses a workflow that never started in 2 minutes - thirty times what was measured - instead of holding the release job for the full `--wait-minutes` on an answer that will never arrive; the bound is capped by the wait itself, and `0` refuses at once. |
| `scripts/release_gate_api.py` `REQUEST_TIMEOUT_S` | 30 | transport | One HTTPS read of the GitHub API that stops answering must not hold the release job open: it is a dead-peer bound on a single request, and a failed read is retried until the wait above runs out. Measured against the same endpoint on 2026-12-09 (12 reads of the three paths the gate reads): median 0.07 s, slowest 0.46 s, so 30 s is bound to catch only a connection that has gone, never a slow answer. |
| `scripts/release_gate_api.py` `PAGE_SIZE` | 100 | technical | The largest page GitHub's list endpoints answer with (documented maximum for `per_page`). `paged()` asks for page after page until one comes back short, so the whole history is still reached; the number only fixes how many reads each poll costs - the workflow catalog is read once, while runs and checks are read each poll. |
| `scripts/release_gate_api.py` `ERROR_BODY_CHARS` | 200 | technical | The bound on what an API error body contributes to one log line and to the job summary. GitHub answers an error with a JSON object whose first key is `message`, so the reason is inside the first 200 characters; the status code the gate actually decides on is kept whole, as is the path that failed. |
