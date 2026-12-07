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
3. **Every retained limit needs a documented justification.** Only technical,
   resource-admission, security, storage, or explicit user-policy limits are
   permitted, and each must cite its rationale, evidence, and test coverage.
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
| `server/acceptance.py:read` | `timeout=120` | Hardcoded override ignored configured LLM timeout and background idle streaming policy. | Removed override; inherits caller/configured timeout policy. |
| `agentcore/loop.py:run_turn` | Single blind identical retry on empty `finish_reason=length`; no partial-output resume; no progress-based stall guard | Replayed identical failing requests under `finish_reason=length`, causing repeated `model returned no content after retry (finish_reason=length)` failures on project reports; silently emitted truncated partial outputs; could spin infinitely on repeated malformed tool calls. | Replaced with `agentcore/budgets.py`: capability-aware budget lift, tight-context compaction, partial-output continuation with checkpoint preservation, non-executing incomplete tool-call feedback preserving side effects, concise-completion steer. |
| `agentcore/client.py:_probe_window` | Context window only; no output limit discovery | Callers had no visibility into model `max_output_tokens` / `max_completion_tokens`. | Extended to `discover_capabilities()` probing `meta`, `top_provider`, and top-level fields without fabricating unknown limits. |

### Retained Justified Limits (Technical / Resource / Security / User Policy)

| Location | Limit / Setting | Class | Justification |
|---|---|---|---|
| `agentcore/context.py`, `server/config.py` | `TROUBADOUR_CONTEXT_WINDOW`, `TROUBADOUR_CONTEXT_WINDOW_DEFAULT` (`32768`), `TROUBADOUR_MAX_OUTPUT_TOKENS` (`4096`), `TROUBADOUR_COMPACT_MARGIN_TOKENS` (`1024`) | Technical / Provider Window | Reserves headroom for prompt calibration and replies when calculating compaction trigger; overridden by account setting, host env, or `/models` discovery. |
| `agentcore/summary.py`, `agentcore/fold.py` | `_SUMMARY_TOKENS_SHARE` (`0.12`), floor `256`, ceil `12288`, `_SUMMARY_HEADROOM_TOKENS` (`4096`), `_clamp_summary` | Technical (Compaction Invariant) | A compaction summary must be strictly smaller than the ~80% history it replaces; otherwise compaction fails to shrink the request. |
| `agentcore/fit.py` | `_MIN_MSG_CHARS` (`200`), `_RETRY_SLACK` (`0.75`), `_RECALIBRATE` (`0.8`) | Technical (Guaranteed Fit) | Guarantees outgoing prompt arrays fit endpoint context windows without infinite trim loops. |
| `server/config.py`, `agentcore/client.py` | `TROUBADOUR_BACKGROUND_IDLE_S` (`1800`), `BACKGROUND_RETRIES` (`4`), `ENDPOINT_COOLDOWN_*` | Transport (dead-peer detection) | Nobody is watching a background call, so a connection that has gone silent is the only thing that would otherwise hold a job forever. These bound silence and retry transient failures; they never bound how long a model may work. Interactive calls have no timeout (`TROUBADOUR_LLM_TIMEOUT_S`, default `0`): Stop ends them. |
| `server/config.py` | `RESEARCH_PAGE_MAX_KB` (`1024`), `RESEARCH_ALLOW_PRIVATE` | Security | SSRF and memory-bomb defense on pages the server fetches for the Feed; the model sees the page up to that bound. |
| `server/config.py` | `LOGIN_MAX_FAILURES`, `LOGIN_WINDOW_S`, `SESSION_TTL_S` | Security | Credential-guessing throttle and session lifetime. |
| `server/config.py` | `TROUBADOUR_SANDBOX_MEMORY/CPUS/PIDS/CPU_SHARES/RAM_RESERVE_GB`, `TROUBADOUR_DISK_FLOOR_GB`, `TROUBADOUR_MAX_UPLOAD_MB`, `TROUBADOUR_IMAGE_TURNS`, `TROUBADOUR_LLM_TIMEOUT_S`, `TROUBADOUR_WARM_*`, `TROUBADOUR_RESEARCH_TOPICS/FETCH_MAX/IMAGES_MAX`, `TROUBADOUR_DESKTOP_IDLE_S` | Operator opt-in | All default to "no limit". An operator who has a real constraint on their host sets one; nothing is imposed by default. |
| `sandboxctl/manager.py` | `--shm-size=1g` | Technical | Chromium crashes on the container default 64 MB `/dev/shm`. |
| `server/storage/base.py` | `MAX_TITLE`, `MAX_SETTING` | Storage hygiene | Field-length bounds on titles and settings rows. |

### Removed with the project and tool-output work

| Location | Prior cap | Remediation |
|---|---|---|
| `server/supervisor.py`, `server/config.py` | `PROJECT_MAX_TURNS` (40), `PROJECT_BUDGET_CHARS` (200000), overrun stop, check backoff ladder, `REPORT_CAP` (6000), `SUBAGENT_MAX` concurrency semaphore | Removed. A worker stint ends when the worker hands back; reports are stored and shown whole. The `max_turns`/`budget_chars` columns stay at 0 so a rollback still reads the database. |
| `agentcore/loop.py`, `tools.py`, `fold.py`, `exec_env.py`, `web_tools.py` | tool results cut to 4000/6000 chars on write, in the model's context, in subagent answers, and `web.read` paging | Stored and shown whole. |
| `sandboxctl/desktop_sessions.py` | `MAX_PROJECT_DESKTOPS` (2) with a slot queue | One desktop per project, no cap. |
| `server/project_brief.py` | `PROJECT_BRIEF_MAX_BYTES` (12000) | Read and written whole. |
