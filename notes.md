
### Removed
- **Arbitrary caps and timers on the agent and its background work.** Only the
  user's stop ends a turn now: the identical-failure halt (`LOOP_STALL_LIMIT`) and
  the partial-output continuation limit are gone (`agentcore/loop.py`,
  `agentcore/budgets.py`). A scheduled task that fails keeps its own schedule: no
  doubling backoff, no auto-off after five failures (`CRON_FAIL_LIMIT`,
  `CRON_BACKOFF_MAX_S`); the owner is still told on the first failure. The nightly
  review and cron digests wait for their turn however long it takes
  (`NIGHTLY_WAIT_S`, `CRON_WAIT_S` removed), so a long turn is no longer reported as a
  timeout and its digest is no longer dropped; orphaned run rows are closed
  `interrupted` once at startup instead of by an age threshold. Interest watches are
  all checked each pass (the first three used to starve the rest). Minor.
- **Arbitrary caps on projects, tool output and the sandbox.** A project worker's stint no
  longer ends on a turn or character budget, project checks no longer back off, and there is
  no concurrency semaphore or report cap. Tool results, subagent answers, `web.read` pages and
  project briefs are stored and shown whole. There is no limit on concurrent project
  desktops, and idle project desktops are no longer reaped by default. Sandbox
  memory/CPU/pids/shares ceilings, the host-RAM and disk admission checks, the upload size
  cap, the image-turn window, the interactive LLM timeout, the warm-start limits and the
  Feed research caps now default to "no limit" and apply only when an operator sets them
  (`.env.example`). The `max_turns`/`budget_chars` project columns remain at 0 for rollback. Work-cycle requirements, TODO assignments, rationales and evidence, feed card sources and URLs, digest and "Work done" feed bodies, and heartbeat notes are stored whole instead of cut at fixed lengths, and a worker is shown every actionable TODO, not six. Minor.

### Added
- **Release dry run (troubadour-ops `#7`):** the *Release* workflow now also runs on a pull request
  that changes the release path, and by hand, building and verifying the release files from that
  commit without tagging or publishing, with read-only access, and keeping them as a workflow
  artifact. The tag release and the dry run share one build-and-verify action
  (`.github/actions/release-build/action.yml`), so a change to it is exercised before a tag needs
  it (`tests/test_release_workflow.py`). No version change on its own (`ci`).
- **A release cannot publish a commit that did not pass CI (`#76`):** the *Release* workflow now
  refuses a `v*` tag unless `CI` and `Security` each completed `success` on the exact commit the
  tag points at (`scripts/release_ci_gate.py`, `tests/test_release_ci_gate.py`): a missing,
  queued, running, cancelled, skipped or failed run blocks, every blocker is named down to the
  job in the log and the job summary, and a run that concluded `success` is still asked which
  jobs it reported inside it. Two bounded waits cover a tag that arrives mid-CI - while a run is
  going (`--wait-minutes`, default 60; a wait above 300 minutes is bad input, because GitHub
  cancels a job at its 6-hour limit) and while a required workflow has reported nothing at all
  (`--missing-run-minutes`, default 2) - and a rate-limited read is waited out like the
  unfinished run it is. The one escape hatch is `.github/release-known-failures.json`: one
  committed entry per accepted failing job, each naming a reason and a linked issue, lifting
  only a job that reported `failure`; it is empty in this repository, and an entry that matches
  nothing refuses the release like any other blocker. `CONTRIBUTING.md` describes the rules and
  the recovery from a refusal, including the route for a gate defect; the bounds and their
  evidence are in `docs/generation-caps.md`. No version change on its own (`ci`).
- **Limits need evidence (guidance and gate).** `CONTRIBUTING.md` and a new `AGENTS.md` say a
  cap, timeout, retry ceiling, truncation or auto-disable needs a named requirement, documented
  behaviour or verified technical dependency, defaults to no limit and never drops completed work.
  The PR template asks for it in a `Limits` section, `docs/generation-caps.md` carries a limit
  ledger, and `scripts/check_docs.py` fails a limit-like setting with no ledger row
  (`tests/test_docs_gate.py`). Auto-title retries and manual watches no longer give up by default
  (`TROUBADOUR_AUTO_TITLE_MAX_FAILURES`, `TROUBADOUR_WATCH_TTL_S`). Minor.
- **Agent-side vision for sandbox image files (`#64`):** `fs.read_image` attaches a sandbox
  image to its own tool round (downscaled to ≤1024px JPEG q85, the same contract uploads use)
  instead of the agent having to paint the file onto the user's desktop and screenshot it.
  The image shares the single slot the desktop frame already maintains, so three reads leave
  one `image_url` part; unreadable bytes and vision-off degrade loudly in-array and as a
  status row (`agentcore/loop.py`, `agentcore/tools.py`, `tests/test_fs_image_read.py`). Minor.
- **A completed reply can finally notify you (gh #70).** A finished direct
  conversation turn -- main or side chat, text-only, tool-assisted or
  attachment-only -- now writes one durable notification, `Reply ready`, on the
  existing `chat_reply` category and Android `tb_chat_reply` channel. It is
  written beside the proactive dial, never through it, so `proactive = off`
  silences digests and not your answers. Intrusion is suppressed only when that
  specific reply has been read: the test is the chat's own read cursor, which
  any device advances, so a hidden tab, a second device, or a chat left open in
  the background no longer swallows an alert the way a connected socket did.
  Polling notifications marks nothing read. A stopped or failed turn never poses
  as a completed reply (a cancellation stays silent; an error keeps its
  important `Work done` row), internal channels and project transcripts never
  raise reply alerts, and a turn is announced at most once: identity is the
  closing row's global event id, so a reconnect, an offline catch-up or a retried
  write cannot double it, while two replies in one chat stay two notices. The
  deep link names the exact chat (`chat/<id>/<event id>`), and a turn never
  arrives as both `Reply ready` and `Work done`. Rule in `server/replies.py`,
  write in `server/reply_surface.py` and `server/storage/replies.py`, dispatch
  filter in `server/android.py`, pinned by `tests/test_reply_notifications.py`
  and Android journey edges `J13-E28`/`J13-E29`; the two assertions in
  `tests/test_feed_signal.py` that a text-only reply and a watched chat earn
  nothing are replaced -- they were the defect. Minor: `GET /api/notifications`
  items now carry `ref_id`, and a new notification path exists.
- **Android version code that only grows (troubadour-ops `#7`):** `scripts/build_android.sh`
  now gets each build's `versionCode` from `scripts/android_version.py`, which keeps it above
  every code the signing directory has used (a clock set back, or two builds in one minute,
  no longer reuse one), allocates it under a lock, and refuses to publish an APK over one a
  newer build already published (`tests/test_android_version.py`). Codes still start from the
  minutes since the epoch, so installed apps keep updating. Patch.
- **Verified release files (troubadour-ops `#7`):** the *Release* workflow now publishes, beside
  the notes, a source archive built from the tagged commit, a CycloneDX SBOM of what a server
  installs, SLSA provenance and `SHA256SUMS` (`scripts/release_artifacts.py`,
  `tests/test_release_artifacts.py`). It refuses a tag that is not on main or whose commit did
  not pass CI, and publishes only after the checksums verify, first as a draft. Minor.
- **Acceptance ledger (`#93`):** every acceptance is listed on the Projects tab with the evidence claimed at submit time (criterion verdicts and cited command output), the owner's mark per acceptance (`good` / `reopened` / `overclaimed`), and a visible overclaim rate (overclaimed over marked). Acceptances are snapshotted in `project_acceptances` at accept time (`server/storage/schema.py`, `server/storage/projects.py`), served by `GET /api/projects/acceptance-ledger` and marked via `POST /api/projects/acceptances/{id}/mark` (`server/project_routes.py`); marks come from the owner only, and a mark is a record, not a status transition. A project already done when the ledger appears is backfilled from its retained proposal at its retained acceptance time, and the snapshot keeps the disclosed caveats (`not_done`, `notes`), shown on the ledger row beside the evidence. Tests: `tests/test_acceptance_ledger.py`, `tests/test_acceptance_ledger_ui.py`.
- **CI merge gate while main is red (`#83`):** the `CI no new failures` job
  (`scripts/ci_gate.py`) fails a pull request on any test failure or Bandit
  finding that main does not already have, against `.github/ci-baseline.json`
  read from the base branch (`tests/test_ci_gate.py`); `tests/run_all.py`
  writes `results.json` per run.
  The Android J13 job now reports on every pull request (it walks the emulator
  only when Android paths change), and `.github/rulesets/main.json` requires
  both. The ruleset no longer requires a branch to be up to date with main
  before merging: the gate already compares each PR with main, and forcing
  every open PR to update after each merge restarts its review wait. Patch.
- **Idle automatic chat naming (`#41`):** added an asynchronous idle background
  chore (`server/chat_titles.py`) that gives eligible visible side chats a
  concise context-based title at most once once sufficient conversation context
  exists, persists explicit title provenance (`title_source`, `auto_titled_at`,
  backoff state) with conservative handling of legacy chats, enforces atomic
  write-time precedence for manual renames (including mid-flight races), stays
  completely silent under `#38`, and updates open sidebars live via transient
  `chat_renamed` WebSocket frames without disrupting active conversations.
- **Capability-aware generation budgets & `finish_reason=length` recovery (`#42`):**
  extended `/models` capability discovery to read output limits alongside
  context windows without fabricating unknown caps (`agentcore/client.py`),
  added `agentcore/budgets.py` for telemetry-based `finish_reason=length`
  recovery (budget lift, tight-context compaction, partial-output continuation,
  non-executing incomplete tool-call handling preserving side effects, concise
  reasoning recovery, and progress-based stall detection), removed arbitrary
  hardcoded caps in background callers (`server/project_attention.py`,
  `server/feed_notifications.py`, `server/acceptance.py`), kept internal
  background failures silent under `#38`, and added the canonical cap inventory
  in `docs/generation-caps.md` and `CONTRIBUTING.md`.
- **Integrated server & Android update management (`#43`):**
  - Replaced floating Android update banners/toasts with conditional top-navbar
    glyphs (`serverStack` and `phoneDownload` with amber dots immediately before
    the avatar and sandbox control) that hide completely when irrelevant without
    reserving space.
  - Added owner-only server update management (`server/updater.py`,
    `server/update_routes.py`, `scripts/apply_update.py`, **Settings → System**)
    with cached GitHub Releases polling, graceful network failure, installation
    compatibility checks with safe manual guidance, a detached out-of-process
    updater with `fcntl.flock` concurrency lock, consistent SQLite backups,
    verified release checkout, migrations, conditional Android APK rebuild
    preserving signing keys, health verification, automatic git+DB rollback,
    and secret redaction.
  - Exposed the release-signature policy to the owner: `system_status()` now
    reports `require_signed_tags` (delegated to the same fail-closed rule the
    detached updater enforces), and **Settings → System** renders a persistent
    alert whenever it is off, because an update executes the release's own code
    as the service user and the tag signature is the only control over which
    code runs. `.env.example` states the same consequence instead of calling
    the opt-out merely "not recommended".
  - Android: same-origin APK links and downloads now fetch the server's
    published `sha256`/`version_code`/`signer` before starting an install, and
    fall back to the browser when the server publishes none, so a plain
    Settings update link is no longer intercepted and then refused for having
    no digest.
  - `start_update()` now records the child updater's PID in `state.json`
    before releasing `start.lock`. A state file reading `starting` with
    `pid: null` is only reconciled after `read_state()`'s ten-second grace, so
    a parent killed inside that window left a job every other reader saw as
    alive-but-stuck.
  - An Android APK installed before this change reports no version code or
    version name, so the version comparisons in `compareApkUpdate` were both
    skipped and it always reported "current": the navbar indicator stayed
    hidden and **Settings → Android app** dropped the download action while
    saying the app was up to date. The web build the installed APK carries is
    now compared against the server's published APK build as the fallback, so a
    stranded legacy app is offered the update again.
  - Rollback restores the published Android APK and build record whenever the
    rebuild was invoked at all, not only when it completed: the build script
    replaces the APK before writing its record, so a build that dies in
    between used to leave the rejected APK published next to the old record.
  - Added native Android in-app APK updates (`AppUpdater.java`,
    `UpdateInstallReceiver.java`, `Signer.java`, `TroubadourApp` bridge) that
    download into app-private cache storage, verify SHA-256, package identity,
    version monotonicity, and full signing-certificate match, guide/resume
    `REQUEST_INSTALL_PACKAGES` permission when needed, and hand directly to
    Android's `PackageInstaller` system confirmation dialog; browser mobile
    promotion offers **Download / Dismiss / Never show again** with a reset
    control in **Settings → Android app**.
- **Android emulator journey in CI (`#78`):** `.github/workflows/android.yml`
  builds a test-only APK and walks every J13 edge on an Android 14 emulator for
  pull requests that touch the app, the web UI or the Android build; the job
  summary lists each edge's verdict and a failed or unreached edge fails it.
  New edge J13-E27: an external `https://` link tapped in a chat opens in the
  system browser while the app stays on the chat, with no file preview.

### Fixed
- **The `secrets` check stays green on this branch (`#76`):** the review round-5 gate test
  committed a literal fake wire token that gitleaks' `generic-api-key` rule flags, and the
  whole-history scan the *Security* workflow runs still reads that commit after the tree stopped
  carrying it, so the job stayed red on the PR head. The test now assembles the token at runtime
  (already done in this branch), and the one literal that remains in history is silenced by a
  path-bound `.gitleaks.toml` entry - exact string, only under `tests/`, reason and issue named -
  that the `security.yml` allowlist proof now covers: the rule fires on the token with no
  allowlist, the entry silences it under `tests/`, and the same token outside `tests/` is still
  caught. Verified with gitleaks 8.24.3 (the pinned fallback) and 8.30.1 (what the action
  installs): `gitleaks git .` over the full history reports no leaks. No version change on its
  own (`ci`).
- **Main's red checks (`#77`):** six suites still asserted that a routine cron run posts a Feed digest on the anchor chat; since `#38` it runs quietly in an internal channel, and they now assert that. `chats_list` binds its internal-chat filter as a query parameter (Bandit B608), and the sandbox's in-container `/tmp` paths are marked for Bandit with the reason (B108). `.github/ci-baseline.json` drops every entry this fixes. Patch.
- **An agent-driven name or avatar change now reaches every open surface
  (`#65`):** `identity_updated` was published only to the socket subscribed to
  the chat where the agent happened to call `identity.set` / `persona.write`,
  and being transient it is never stored, so no reconnect or reload could
  recover it either. One tab repainted and everything else -- a second window,
  the Android app -- kept the old face until it was restarted. The frame is now
  addressed to the account instead of the chat: `server/fanout.py` resolves the
  chat's owner from the stored row (`Store.chat_owner`) and publishes to every
  one of that user's chats with a live subscriber, the shape `chat_renamed`
  already used, still transient (no stored row, no unread, no Feed row, and a
  different user's socket gets nothing). Because a broadcast is still one-shot,
  the shell's existing 8-second poll also re-reads `/api/me` and repaints only
  on a difference (`refreshAgentIdentity`, `web/core.js`), which heals a surface
  that was offline at the instant of the change; an answer the service worker
  served from the device's saved copy is skipped, because painting it would
  move a correct header backward. A healed header is now also announced
  through a polite live region (WCAG 4.1.3) -- `paintAgentIdentity` rewrites
  the avatar control's accessible name, so on a screen reader the change was
  otherwise as silent as it was on a second tab. If the audience cannot be
  read, the frame still goes to the chat that emitted it, so a store read that
  fails degrades to the old one-tab repaint rather than to no repaint.
  `docs/architecture.md` states the per-process limit of the hub for
  multi-worker deployments. Tests: `tests/test_identity_broadcast.py` (two
  clients on two chats, a cross-tenant control, the `chat_renamed` audience
  that now shares this path, and the failed-audience fallback) and
  `tests/test_identity_propagation_ui.py` (the issue's acceptance steps:
  repaint without reload, a fresh `/api/me` agreeing with the DB, the avatar
  still matching the DB after a socket reconnect, the announcement, and a
  saved `/api/me` never repainting the header back to the old identity, the
  announcement on the tab that heals only through the poll, one `/api/me` per
  focus event, and the vanished-chat fallback. The announcement says only what
  the header actually shows -- an unnamed agent renders as `Assistant`, so
  there is no separate "no name" state to announce and the branch that claimed
  otherwise is gone. The heal-on-visible now rides the shell's single
  `visibilitychange` handler instead of registering a second one.
  `docs/architecture.md` also prices the poll (one settings-row read per
  visible surface per tick) so an operator can weigh an `ETag`/304 or a
  cross-tab debounce instead of rediscovering the cost. Two defects the review
  rounds turned up are fixed in the same entry: the identity poll used to raise
  the app-wide "showing what was saved" banner on a request the user never made
  (a background self-heal now reads the offline flag off its own response
  without touching the banner), and `publish_user` returned CHATS with a
  subscriber while documented as sockets -- it now sums subscribers, which is
  what `hub.publish` actually reaches. The visibility gate also gained a
  bounded escape hatch: a hidden tab whose heal attempt failed keeps retrying
  (3 tries) instead of sitting stale until the next focus, and stops the moment
  a read lands, so a background tab cannot wake every tick during a long
  outage. Patch.
- **Remote nodes report the release they were downloaded from (troubadour-ops `#7`):**
  the node daemon sent its built-in `VERSION` ("1.0.0") when enrolling and in
  its hello, so after a version bump Settings -> Nodes would still show v1.0.0.
  It now reports the version in its package's `instance.json`, which the server
  stamps from `pyproject.toml`; `VERSION` is only the fallback for a checkout run
  (`tests/test_node_version.py`). Patch.
- **A desktop auto-frame no longer tells the model the user sees it (`#5`):**
  the harness caption on an auto-attached frame (`agentcore/loop.py`)
  claimed "the user sees this same frame in their UI" even when the frame
  never reached the transcript — only an explicit screenshot is published
  for the owner, an auto-frame reaches the model only. The caption now
  states the truth for each case, and the explicit screenshot is published
  before the frame is attached so the claim reflects the actual publish
  result. Regression suite: `tests/test_provenance.py` (new check
  `auto_frame_does_not_claim_ui_visibility`, red before the fix, and
  `published_frame_claims_ui_visibility` pinning the explicit case).
- **`.env.example` digest waits matched the source again:** it set
  `TROUBADOUR_NIGHTLY_WAIT_S=120` and `TROUBADOUR_CRON_WAIT_S=60` while
  `server/config.py` defaults both to 7200, so a server started from a copied
  `.env.example` gave up on a still-running nightly or cron digest after one or
  two minutes instead of two hours. An existing `.env` keeps its own values.
- **External links are no longer read as workspace files (`#47`):** the chat
  file-card extractor (`web/preview.js`) and the project deliverables
  extractor (`server/file_preview.py`) blank every `http(s)://` link, found
  the way the chat renders links (Markdown destinations, bare URLs with their
  trailing punctuation peeled, table pipes as cell edges), before looking for
  workspace paths, so a link such as
  `https://example.com/workspace/index.html` (bare, as a Markdown link
  destination, or in a query or fragment) no longer probes
  `/api/files/resolve` or shows a card for a same-named local file. Genuine
  workspace paths next to links still resolve under the same owner scoping.
  Regression suites: `tests/test_workspace_path_extract.py` (both extractors,
  red before the fix) and journey J03-E24 (`tests/test_external_links_ui.py`).
- **Server boots on a fresh install again:** FastAPI's built-in OpenTelemetry
  instrumentation is switched off (`telemetry=` on `FastAPI()`; Troubadour
  configures no OpenTelemetry). `opentelemetry-api` 1.46.0, which FastAPI
  pulls in with no upper bound, made FastAPI 0.165.0 treat telemetry as
  configured and then fail every request with a 500. The test LLM stub
  (`scripts/fake_llm.py`) gets the same switch, since the e2e and browser
  suites talk to it.
- **Vision `auto` learns when the model cannot see (`#6`):** after an endpoint
  refuses images, the rest of the turn attaches no frame (a second desktop
  action used to attach one, get refused again and fail the turn). A refusal
  that says the model takes no images at all is remembered for an hour per
  account, API key, base URL and model, so later turns send no images and
  tell the model it cannot see because the endpoint does not accept images;
  a request-specific refusal (too many images, an unsupported format or MIME
  type, an image too large) is not. Only the error's message is read, not
  the rest of its JSON envelope. The
  cached `GET /models` discovery now also reads whether the model takes images
  (`architecture.input_modalities` or `modality`, `supports_vision`,
  `capabilities`); a model listed as text only gets the "cannot see" prompt
  from its first request. Vision `on` and `off` are never changed by either.
- **A tool call written as plain text no longer ends the turn (`#21`):** the
  agent gets one resend that carries its own text and a note naming the
  mistake, and the note is stored as a kept engine row so later turns know the
  call never ran. A second plain-text tool call in the same turn ends on a
  terminal `error` row that says what happened and to resend, instead of a
  bare `status` row; the model's text is kept on the stored row for review.
- **Every way a turn ends writes a closing row (`#22`):** the system prompt now
  says tools run only as structured calls and to say so in words when one
  cannot be made; `subagent.spawn` closes its transcript with an `error` row
  when its turn raises, and reports a turn that ended on an error to the parent
  instead of "(no answer)"; the boot heal looks past `notice` rows, so a
  finished chat that last received a notice is no longer rewritten as an
  interrupted turn at every restart. `tests/test_turn_tails.py` pins the class:
  every `return` in `run_turn` follows a terminal emit, and every `run_turn`
  call site writes an `error` row if it raises.
- **Secrets scan for this change (`#43`):** `security.yml` passes
  `GITLEAKS_CONFIG: .gitleaks.toml`, and `.gitleaksignore` lists by fingerprint
  the two inert fixture-password findings left in this change's own commit
  history.

### Documentation
- Non-release-affecting: a `docs` CI check (`scripts/check_docs.py`, standard
  library only, also run by the pre-commit hook) fails a change whose relative
  links or `#anchors` do not resolve, whose docs name a repository path that
  does not exist, whose built-in docs skill lists a missing file, whose
  `.env.example` omits a setting the runtime reads (or names one nothing reads,
  or shows a value other than the source default), or whose journey maps are
  not well-formed graphs. It replaces the hook's inline journey-graph check.
  `.env.example` now documents the 34 settings it was missing (sandbox limits
  and mode, private model hosts, background retry and cool-down, projects,
  heartbeat and others) and every invite-only registration mode; the docs
  skill no longer lists a personas document that the repository never had
  (the personas live in `docs/journeys/README.md`).

