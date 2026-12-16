# Changelog
All notable changes to Troubadour. The project follows [Semantic Versioning](https://semver.org/);
while it is pre-1.0 a new capability or contract bumps the minor version and a
fix bumps the patch.
## [Unreleased]
### Research
- **Speech recognition (#160).** Compare local CPU transcribers on the same
  recordings with one and two workers. Documentation only. No version bump.
### Extension development
- **Package SDK (#170).** Validate text packages and keep immutable versions
  per account. No execution or activation. Minor.
- **Isolated extension tests (#169, #170).** Verify approved account tools
  in a disposable worker with persistent suspension and cancellation.
  No new chat tools. Minor.
### Agent skills
- **Recorded attachments (#161).** Include a sandbox file reference on
  audio-only and mixed turns and provide built-in audio guidance.
  Inspect posted audio tracks with FFprobe in the sandbox. Transcribe
  English speech locally with Moonshine Tiny in the updated sandbox image.
  The configured model receives the transcript. Minor.
### Fixed
- **Desktop readiness probe (#149).** `SandboxManager._vncd_ready` now waits
  for the RFB greeting over a bounded one-second socket instead of parsing
  `ss`/`netstat`, which the slim sandbox image does not install. Patch.
- **Node update hardening (#401).** Cap and time out release downloads and
  extraction against a compromised server, fall back to the bootstrap
  installation when the active release is missing or corrupt, refuse
  updates for a paused node, and accept standard ZIP directory entries.
  Patch.
- **Release gate follow-ups (#76).** A cancelled run is re-run before its
  waiver is called stale, a skipped job on a failed run blocks instead of
  being treated as a gate defect, publishing explicitly requires gate success
  and reports its outcome, a moved tag directs to a new tag, CLI output keeps
  UTF-8 and single audit/refusal lines, and the workflow catalog is read once
  per invocation. CI only. Patch.
- **Event intake hardening (#398).** Bound JSON nesting explicitly (100
  levels) instead of relying on the interpreter recursion threshold, and
  length-check capabilities before hashing. Patch.
### Test maintenance
- **Android reset sequencing (#397).** Extract the J13 app-reset sequence
  into an injectable helper and unit-test its adb order, delayed readiness,
  and fail-closed abort. No version bump.
- **Main CI green again (#444).** Feed routes split from `server/routes.py`
  into `server/feed_routes.py` (the file-size rule), and the projects
  suite's scripted model no longer lets fold summaries consume scripted
  tool rounds. Patch.
- **Post-merge review fixes (#404, #406, #409).** `pr_title.py` titles from
  the branch's own commits on a diverged base, keeps breaking-change `!`,
  and validates slug/API-base/issue inputs; the HTML preview spike shims are
  linted in CI, its dead font-CORS claim is dropped, and the inline fixture
  runs at phone width. Patch.
- **Secret-scan allowlist proof (#106).** The Gitleaks positive control is
  generated from a fixed public test phrase and asserts the expected rule in
  the planted file, so the allowlist proof is reproducible and a scanner
  error cannot satisfy it. CI only. Patch.
- Check all 900 worker connections directly and count remaining file handles
  after the last database lock is released. The previous mid-run file count
  depended on how many threads overlapped.
### Removed
- **Arbitrary caps and timers on the agent and its background work.** Only the
  user's stop ends a turn now: the identical-failure halt (`LOOP_STALL_LIMIT`) and
  the partial-output continuation limit are gone (`agentcore/loop.py`,
  `agentcore/budgets.py`). Scheduled tasks no longer stop at five
  failures (`CRON_FAIL_LIMIT`, `CRON_BACKOFF_MAX_S`). Instead, retry
  transient failures quietly after one tick and verify in the background
  after two ticks if the retry fails (#108). Settings shows the pending
  phase. Ask for help if a previous action might repeat or verification
  fails. The nightly
  review and cron digests wait for their turn however long it takes
  (`NIGHTLY_WAIT_S`, `CRON_WAIT_S` removed), so a long turn is no longer reported as a
  timeout and its digest is no longer dropped; orphaned run rows are closed
  `interrupted` once at startup instead of by an age threshold. Interest watches are
  all checked each pass (the first three used to starve the rest). Minor.
- **Live reply truncation (#188, #189).** Long replies retain their ending
  during streaming and reconnect. Chat keeps explanations between tool
  calls and includes them when copying the final reply. Patch.
- **Arbitrary caps on projects, tool output and the sandbox.** A project worker's stint no
  longer ends on a turn or character budget, project checks no longer back off, and there is
  no concurrency semaphore or report cap. Tool results, subagent answers, `web.read` pages and
  project briefs are stored and shown whole. There is no limit on concurrent project
  desktops, and idle project desktops are no longer reaped by default. Sandbox
  memory/CPU/pids/shares ceilings, the host-RAM and disk admission checks, the upload size
  cap, the image-turn window, the interactive LLM timeout, the warm-start limits and the
  Feed research caps now default to "no limit" and apply only when an operator sets them
  (`.env.example`). The `max_turns`/`budget_chars` project columns remain at 0 for rollback. Work-cycle requirements, TODO assignments, rationales and evidence, feed card sources and URLs, digest and "Work done" feed bodies, and heartbeat notes are stored whole instead of cut at fixed lengths, and a worker is shown every actionable TODO, not six. Minor.
### Audio attachments
- **Browser audio composer (#159).** Record, preview and replace clips locally,
  then attach them with the message on Send. Interrupted recordings are
  discarded. Keyboard focus moves to playback after Stop. Minor.
### Added
- **Release archive boot check (#153).** The read-only dry run now boots the verified release
  archive twice with disposable storage (`scripts/release_smoke.py`): packaged page and assets,
  packaged sign-in, session expiry, database health and the default endpoint policy, with the
  import origin pinned to the extracted tree; a fixture archive missing `web/index.html` must
  fail the check (`tests/test_release_workflow.py`). The same dry run also runs weekly on the
  default branch. CI only. No version bump.
- **Release desktop image (#149).** Check the Linux amd64 desktop and
  record its Debian packages. The gated release pushes the image to GHCR,
  verifies the digest and includes the pull reference in the signed checksums.
  CI only. No version bump.
- **Signed release checksums (#149).** The tag job attaches a signed
  provenance bundle for the checksum manifest and verifies the downloaded
  draft against the gated commit before publication. CI only. No version bump.
- **CI/CD and Review-O-Tron infrastructure audit (#180).** Dated snapshot of
  workflows, branch protection, local hooks and Review-O-Tron integration
  points with remaining gaps and tracked issues. Documentation only. No
  version bump.
- **Feathered cap (#194, #195).** Use the same silhouette on the sign-in
  screen, sidebar, browser tab, home screen and Android notifications. Patch.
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
  going (`--wait-minutes`, default 60; a wait above 300 minutes is bad input, because the gate
  is its own job and GitHub cancels a job at its 6-hour limit) and while a required workflow has reported nothing at all
  (`--missing-run-minutes`, default 2) - and a rate-limited read is waited out like the
  unfinished run it is. The one escape hatch is `.github/release-known-failures.json`: one
  committed entry per accepted failing job, each naming a reason and a linked issue, lifting
  only a job that reported `failure`, and the four jobs whose failure means a leaked secret or a
  known-vulnerable dependency (`secrets`, `dependencies`, `static analysis`, `dependency review`)
  are non-waivable outright - no entry can lift them; it is empty in this repository, and an
  entry that matches nothing refuses the release like any other blocker - an expired one names the entry to remove
  on `main`, while one whose job reported `timed_out`, `cancelled` or `action_required` names the
  state and routes to the re-run that clears it. The gate runs in its own read-only job
  (`contents`, `actions` and `checks` read only), so the only credential the release run sends
  out cannot write, and the publishing job holds `contents: write` alone behind it - it checks
  out the gated commit and re-reads the tag's remote target before creating the release, so a
  tag force-pushed while the gate waited cannot hand the publication to an unaudited commit.
  `CONTRIBUTING.md` describes the rules and
  the recovery from a refusal, including the route for a gate defect; the bounds and their
  evidence are in `docs/generation-caps.md`. No version change on its own (`ci`).
- **Limits need evidence (guidance and gate).** `CONTRIBUTING.md` and a new `AGENTS.md` say a
  cap, timeout, retry ceiling, truncation or auto-disable needs a named requirement, documented
  behaviour or verified technical dependency, defaults to no limit and never drops completed work.
  The PR template asks for it in a `Limits` section, `docs/generation-caps.md` carries a limit
  ledger, and `scripts/check_docs.py` fails a limit-like setting with no ledger row
  (`tests/test_docs_gate.py`). Auto-title retries and manual watches no longer give up by default
  (`TROUBADOUR_AUTO_TITLE_MAX_FAILURES`, `TROUBADOUR_WATCH_TTL_S`). Minor.
- **Signed Python node updates (#137).** Enrolled users can verify and stage
  an offline-signed release, test its authenticated connection in a fresh
  process and switch versions without replacing local credentials.
- **Agent-side vision for sandbox image files (`#64`):** `fs.read_image` attaches a sandbox
  image to its own tool round (downscaled to ≤1024px JPEG q85, the same contract uploads use)
  instead of the agent having to paint the file onto the user's desktop and screenshot it.
  The agent can also list files posted in this chat and reopen a picture by ID
  after it leaves the vision window, without asking for another upload (#196, #197).
  The image shares the single slot the desktop frame already maintains, so three reads leave
  one `image_url` part; unreadable bytes and vision-off degrade loudly in-array and as a
  status row (`agentcore/loop.py`, `agentcore/tools.py`, `tests/test_fs_image_read.py`). Minor.
- **Feed headlines** can show a rolling number of days or all unread posts.
  Long lists now loop continuously. The independent unread badge setting
  has a visible switch again (#39, #48, #66). Minor.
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
  The emulator test now drives the engine over the chat socket and checks
  the API response, Android notification and focused message after a tap (#148).
- **Android version code that only grows (troubadour-ops `#7`):** `scripts/build_android.sh`
  now gets each build's `versionCode` from `scripts/android_version.py`, which keeps it above
  every code the signing directory has used (a clock set back, or two builds in one minute,
  no longer reuse one), allocates it under a lock, and refuses to publish an APK over one a
  newer build already published (`tests/test_android_version.py`). Codes still start from the
  minutes since the epoch, so installed apps keep updating. Patch.
- **Issue drafts (#44).** Agents can offer to draft a sanitized issue for
  your review. You decide whether to file it on GitHub. Minor.
- **Verified release files (troubadour-ops `#7`):** the *Release* workflow now publishes, beside
  the notes, a source archive built from the tagged commit, a CycloneDX SBOM of what a server
  installs, SLSA provenance and `SHA256SUMS` (`scripts/release_artifacts.py`,
  `tests/test_release_artifacts.py`). It refuses a tag that is not on main or whose commit did
  not pass CI, and publishes only after the checksums verify, first as a draft. Minor.
- **Documentation impact check (#49).** Pull requests touching a mapped area
  need a relevant documentation change or a justified exception. The existing
  link, configuration and journey checks still run independently. Minor.
- **Acceptance ledger (`#93`):** every acceptance is listed on the Projects tab with the evidence claimed at submit time (criterion verdicts and cited command output), the owner's mark per acceptance (`good` / `reopened` / `overclaimed`), and a visible overclaim rate (overclaimed over marked). Acceptances are snapshotted in `project_acceptances` at accept time (`server/storage/schema.py`, `server/storage/projects.py`), served by `GET /api/projects/acceptance-ledger` and marked via `POST /api/projects/acceptances/{id}/mark` (`server/project_routes.py`); marks come from the owner only, and a mark is a record, not a status transition. A project already done when the ledger appears is backfilled from its retained proposal at its retained acceptance time, and the snapshot keeps the disclosed caveats (`not_done`, `notes`), shown on the ledger row beside the evidence. Tests: `tests/test_acceptance_ledger.py`, `tests/test_acceptance_ledger_ui.py`.
- **Android reply delivery (#146–148).** Unread replies can alert while
  another chat is open. Notifications hide reply text and link to the final
  message. Paging preserves equal delivery timestamps. Patch.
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
- **First-owner setup.** Issue an expiring code on the host to close
  registration before startup. Claim the account, check model tool support
  and optionally personalize the agent. Reload to resume (#151).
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
- **Legacy Android updates (#154–156)** show Download APK and manual steps
  when the native installer is absent. The badge remains until the app is current.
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
- **Android compatibility (#157)**. Settings explains known incompatibilities
  and keeps the web option available. Uncertain devices can still download.
- **Android emulator journey in CI (`#78`):** `.github/workflows/android.yml`
  builds a test-only APK and walks every J13 edge on an Android 14 emulator for
  pull requests that touch the app, the web UI or the Android build; the job
  summary lists each edge's verdict and a failed or unreached edge fails it.
  J13-E26 now rejects a Chrome link covered by a bottom tab and continues
  scrolling. The setup check waits for the address field. Test only.
  New edge J13-E27: an external `https://` link tapped in a chat opens in the
  system browser while the app stays on the chat, with no file preview.
- **A pull request opened from an issue arrives with a title (`#298`):** automation that copies the
  issue's title into a pull request got `conventional title` red at `opened` and red again on
  `edited`, and nothing in the repository could fix it -- the action re-reads `pull_request.title`
  over REST and validates nothing else, and the title is the squash-merge commit message that feeds
  the changelog and the SemVer class. `scripts/pr_title.py` composes the title where the pull
  request is created: the release type from the branch's dominant `fix`/`feat` commit or, when no
  commit is conventional, the changelog class of the changed paths; the scope from the commit, or
  learned from the scopes this repository's own titles have used for the paths the change touches,
  and left out rather than invented when nobody has named that area; the summary from the branch's
  own subject; `(#issue)` from `--issue` or the branch name. `--set PR` writes it onto an open pull
  request in the step that publishes its description (issue `#297` republished the description and
  left the story title), verifying the answer and failing loudly with GitHub's reason when the
  write does not land. It composes only what it can read and refuses otherwise, never truncates,
  and adds no limit; the check itself is unchanged -- no bypass, no second title lint.
  `CONTRIBUTING.md` and `AGENTS.md` state the rule for whoever opens the pull request
  (`tests/test_pr_title.py`). Patch.
### Changed
- **Every color and size in the stylesheets comes from `web/css/tokens.css`** (#322). The
  other stylesheets held 402 raw values (29 colors, 373 px radii, font sizes, spaces and
  shadow rings); each is now a `var(--…)`. Colors keep their exact values through new
  named tokens. Sizes snap to the token scale, which gains the steps the design used
  (`--s0` 2 px, `--s1h` 6, `--s2h` 10, `--s3h` 14, `--fs-3xs` 10, `--fs-2xs` 11, `--fs-3xl` 36,
  `--radius-2xs` 4, `--radius-lg` 18, `--tabbar-h` 58), so a few paddings, radii and font
  sizes move by a pixel or two. `scripts/check_css_tokens.py` and `tests/test_css_tokens.py` fail on
  a new literal unless its line says `/* token-exempt: <reason> */`;
  `tests/test_css_tokens_ui.py` saves before and after screenshots (CI artifact
  `css-token-screenshots`). Patch.
### Installation
- **Service commands (#152).** Use `scripts/host/troubadour` to check an existing
  system service, read its logs, start, stop or restart it, or run the
  host diagnostic. Minor.
- **Host diagnostics (#150, #152).** Check source setup prerequisites,
  Docker access and the intended loopback port before starting the server.
  Minor.
### Inline cards
- **OpenUI framing (#175).** Report provisional closures on live text
  frames while preserving the original reply. Minor.
### Fixed
- The main ruleset now requires one approving review (#372), so a
  release known-failures entry cannot reach main on convention alone.
  `scripts/protect_main.sh` applies the spec as written. Patch.
- **Firewall status reports incomplete enforcement as a failure (`#67`):**
  `scripts/sandbox_firewall.sh status` now reads both IPv4 and IPv6 chains,
  verifies the parent jumps and bridge netfilter, fails when a chain holds no
  tagged rules or a tool is missing, and names what it could not verify;
  `apply` now fails closed too: it exits non-zero and does not claim the
  firewall was applied when IPv6 rules could not be installed or bridge
  netfilter could not be enabled, while still installing the other family for
  inspection. Anything shelling out to `status` or `apply` must treat a
  non-zero exit as "incomplete" (both commands' exit contract changed from
  always zero). Patch.
- CI stops when the base branch failure list is missing. A pull request can no longer
  supply its own list in that case (#141).
- **The timeout you pass to a remote node is the timeout you get (`#296`):**
  `node.exec` accepted `params.timeout` and the node ran the command for up to
  300 s of it, while `server/node_broker.py:call` abandoned the RPC after a
  hardcoded 30 s that nothing on the call path could raise - so a render, a build
  or a test suite over half a minute came back
  `remote node operation 'shell' timed out` however long its caller had asked for
  (measured: `{"cmd": "sleep 45", "timeout": 120}` failed at 30.01 s), and the
  message was indistinguishable from a real failure. The declared duration is now
  the wait, plus a 5 s grace that covers only the node stopping the command and
  reporting what it did; a call that declares nothing is bounded by the ceiling
  the node advertises for itself (`timeout_max_s`) instead of a broker default,
  and `TROUBADOUR_NODE_RPC_MAX_S` (0 = no ceiling of the server's own) lets an
  operator bound every node from the server. A timeout above the smaller of the
  two is refused the moment the call is made, naming the requested and the
  permitted value, and nothing is sent to the node. A timeout now states the
  disposition of the remote process in fact: the node stops the command's whole
  process group - `proc.terminate()` used to reach only the direct child, leaving
  a backgrounded job running on the host - waits for the exit, counts what is
  left, and says `pid 4321 terminated (exit rc -15)` or `pid 4321 is STILL
  RUNNING ... inspect it before retrying`; where the node never answers the
  cancel the broker says it did not observe the outcome rather than claiming one.
  Work that finishes inside the grace window comes back instead of being thrown
  away at the deadline, and `env.list` reports each node's `timeouts` so the
  limit is read rather than guessed (`docs/remote-nodes.md`, `.env.example`,
  `tests/test_node_timeout.py`). Patch.
- **Main's red checks (`#77`):** six suites still asserted that a routine cron run posts a Feed digest on the anchor chat; since `#38` it runs quietly in an internal channel, and they now assert that. `chats_list` binds its internal-chat filter as a query parameter (Bandit B608), and the sandbox's in-container `/tmp` paths are marked for Bandit with the reason (B108). `.github/ci-baseline.json` drops every entry this fixes. Patch.
- **Stop returns to Send after interruption (`#191`).** A delayed list of chats
  could put Stop back after the final event arrived. New live turn events now
  take precedence over an older snapshot for that chat. Patch.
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
- **Reply alerts (#146).** A background tab or a delayed read receipt no
  longer clears a newer reply that the browser has not shown. Patch.
- **Remote nodes report the release they were downloaded from (troubadour-ops `#7`):**
  the node daemon sent its built-in `VERSION` ("1.0.0") when enrolling and in
  its hello, so after a version bump Settings -> Nodes would still show v1.0.0.
  It now reports the version in its package's `instance.json`, which the server
  stamps from `pyproject.toml`; `VERSION` is only the fallback for a checkout run
  (`tests/test_node_version.py`). Patch.
- **Sandbox desktop sign-in (#158).** The viewer now answers the packaged
  noVNC password dialog when it opens. A late response is discarded after
  changing sessions or leaving the viewer. Patch.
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
- **Node screenshots (#135).** Ask before sharing a screen with the model
  provider. Send the image as a vision input and keep only the frame metadata
  in chat history. Minor.
- **`.env.example` digest waits matched the source again:** it set
  `TROUBADOUR_NIGHTLY_WAIT_S=120` and `TROUBADOUR_CRON_WAIT_S=60` while
  `server/config.py` defaults both to 7200, so a server started from a copied
  `.env.example` gave up on a still-running nightly or cron digest after one or
  two minutes instead of two hours. An existing `.env` keeps its own values.
- **Attachment storage (#162).** Clean up failed composer uploads, reject
  inaccessible chat targets and recheck ownership before sandbox copy.
  Decode media in the account sandbox and check duration before indexing.
  Rebuild the sandbox image for FFmpeg. Patch.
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
- **Project reports and reviews** now require the current task revision.
  Rejected stale writes and malformed batches leave evidence unchanged.
  Dependent tasks wait for revised inputs to be accepted again. Minor.
- **Work cycle editing.** Managers can add tasks, split unstarted work,
  change dependencies and retire unused tasks with a recorded reason. Minor.
- **Project specialists (#126).** Assign independent text drafts to roles with separate context and pass accepted handoffs to a verifier. Requests fit the model context window; a failed draft is skipped with a note while other roles continue. Minor.
- **Server boots on a fresh install again:** FastAPI's built-in OpenTelemetry
  instrumentation is switched off (`telemetry=` on `FastAPI()`; Troubadour
  configures no OpenTelemetry). `opentelemetry-api` 1.46.0, which FastAPI
  pulls in with no upper bound, made FastAPI 0.165.0 treat telemetry as
  configured and then fail every request with a 500. The test LLM stub
  (`scripts/fake_llm.py`) gets the same switch, since the e2e and browser
  suites talk to it.
- **Android streaming (#158).** WebView 83 can parse the streaming module.
  Keep the complete live preview as in #209. The Android resource report
  compares cold launches, app memory and desktop connections on three
  emulator images.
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
- Workers waiting for a busy model during a chat keep their place when a
  request slot opens. New chat requests still go first (#143).
- **A tool call written as plain text no longer ends the turn (`#21`):** the
  agent gets one resend that carries its own text and a note naming the
  mistake, and the note is stored as a kept engine row so later turns know the
  call never ran. A second plain-text tool call in the same turn ends on a
  terminal `error` row that says what happened and to resend, instead of a
  bare `status` row; the model's text is kept on the stored row for review.
- **Manual node updates (#138, #140).** Settings shows the last reported
  version after a reconnect without resetting permission edits. Paired devices
  include instructions for replacing older packages. Patch.
- **Every way a turn ends writes a closing row (`#22`):** the system prompt now
  says tools run only as structured calls and to say so in words when one
  cannot be made; `subagent.spawn` closes its transcript with an `error` row
  when its turn raises, and reports a turn that ended on an error to the parent
  instead of "(no answer)"; the boot heal looks past `notice` rows, so a
  finished chat that last received a notice is no longer rewritten as an
  interrupted turn at every restart. `tests/test_turn_tails.py` pins the class:
  every `return` in `run_turn` follows a terminal emit, and every `run_turn`
  call site writes an `error` row if it raises.
- CI rejects release known-failures changes when the last base author matches the PR author (#201). No version bump.
- **Secrets scan for this change (`#43`):** `security.yml` passes
  `GITLEAKS_CONFIG: .gitleaks.toml`, and `.gitleaksignore` lists by fingerprint
  the two inert fixture-password findings left in this change's own commit
  history.
- **Desktop journey check.** Wait for the session label to reflect the
  selected project before reading it. Test only, no version bump.
### Contributor checks
- **Pull request evidence (#182).** CI checks the issue links and evidence
  block on edits and pushes. The hook installer adds conventional subject
  checks for local commits. Minor.
### Documentation
- CI now publishes suite counts and retry outcomes for the tested commit.
  The regression check rejects missing or mismatched results (#183).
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
  skill no longer lists `docs/personas.md`, which is not in the repository (the
  personas are in `docs/journeys/README.md`).
- **OpenUI compatibility study (#174).** The standalone parser check under
  `docs/spikes/openui/` compares streamed and complete responses. It does not
  change the shipped app or its dependencies. No version change (`docs`).
### Event tasks
- **Event storage (#166).** The server can record and deduplicate scoped
  trigger deliveries across restarts. This adds storage only. No new
  network endpoint or background task is active.
- **Local event tasks (#163).** With local delivery enabled, ask the agent
  to register a task and approve it once. Sandbox scripts can submit a
  JSON object with `troubadour trigger fire`. Each evaluation runs without
  tools and can request a notification. Minor.
## [1.0.0] - 2026-12-02
### Added
- **Cross-platform remote execution nodes (`docs/remote-nodes.md`):** added outbound authenticated WebSocket
  multiplexed RPC (`/ws/nodes`), instance-branded signed package downloads (`GET /api/nodes/package`) with zero
  embedded credentials, browser-based single-use pairing (`/#enroll=<code>`), OS-native revocable device
  credential storage (`nodes/troubadour_node/`), optional `systemd`/`launchd`/Windows service installers,
  **Settings → Nodes** management UI (`web/settings-nodes.js`) with least-privilege permissions and explicit
  unrestricted-shell disclosure, dual server+node authorization, audit logging, exclusive desktop leases,
  immediate local interruption, and unified agent execution-environment discovery/targeting (`env.list`,
  `node.exec`).
- **Interactive declarative chat cards & bounded card replay:** extended `web/cards.schema.json`,
  `agentcore/cards.py`, and `web/cards.js` with input-capable components (`form`, `input`, `textarea`, `select`,
  `choice`, `checkbox`, `button` with closed `send`/`open` actions), server-validated `POST
  /api/chats/{chat_id}/card_action` (`server/card_routes.py`) with single-submit settle-in-place via
  non-terminal `card_action` events, and bounded card-spec replay in `agentcore/loop.py` and `agentcore/fold.py`
  (replacing the legacy blanked replay placeholder).
- **Built-in offline Troubadour documentation skill (`troubadour-docs`):**
  shipped automatically with every install (`agentcore/builtin_docs.py`),
  indexing the repository's canonical docs directly from disk with targeted
  section search/retrieval (`docs.lookup`), file+line citations,
  untrusted-reference prompt-injection framing, and live instance capability
  snapshots without exposing secrets.
- **Quiet background & inter-agent channels:** scheduled tasks, routine
  heartbeats, autonomous project stints, and spawned subagent conversations now
  stay in invisible internal channels (`chats.internal = 1`) with zero
  user-visible messages, unread badges, or alerts unless explicitly escalated
  or actionably failing; history remains persisted for authorized diagnostics
  (`GET /api/chats?include_internal=1` and agent `chat.list`/`chat.read`).
- **Granular Android notification preferences & native channels:** added owner-scoped **Settings →
  Notifications** (`GET`/`PUT /api/notifications/preferences`) with a master switch, 7 independent category
  toggles mapped to native Android `NotificationChannel`s (`tb_chat_reply`, `tb_project_updates`,
  `tb_project_complete`, `tb_approvals`, `tb_failures`, `tb_scheduled_updates`, `tb_feed_items`), pre-dispatch +
  local filtering, batch deduplication, and deep links into Android OS notification channel settings.
- **UX & Feed polish:** enlarged mobile `New chat` target (`>= 48px`),
  default-collapsed Agent chats persisted per browser, compact fixed-height
  single-line glyph activity status bar, color-only newly-added Feed topic
  highlighting (`POST /api/feed/topics/seen`), and **Settings → Show new Feed
  item count** (`show_feed_count`).
### Documentation
- Non-release-affecting: recorded the user-journey coverage backlog, mapped 17
  new executable web journey edges (reconciling `J04-E09`, `J09-E12`, and
  `J13-E17`), added `tests/test_journeys_backlog.py`, and added a tracked
  pre-commit hook (`scripts/pre-commit.sh`, installed via
  `scripts/install-hooks.sh`) that runs file-size, JS syntax, secret-scan,
  and Playwright user-journey gates before each commit.
### Security
- Added account roles (`owner` / `member`) and invite-only registration modes
  (`open`, `invite-owner`, `invite-user`, `closed`) manageable via
  `TROUBADOUR_REGISTRATION` and **Settings → Access & invites**, with expiring,
  bounded-use, revocable invite links (`/#invite=<token>`, SHA-256 hashed in
  SQLite) and `python -m server.adduser --owner`.
- Enforced LLM SSRF protection for **every** account including the owner by default
  (`TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none`): model endpoints must resolve to public internet addresses
  (checked at save time and again at request time, with HTTP redirects disabled unconditionally). Operators
  running a local/LAN inference host can allowlist specific hosts or CIDRs via
  `TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS`. Added an opt-in owner toggle to share the owner's configured model
  endpoint read-only with members without ever exposing the owner's URL, API key, or model name.
- Hardened sandbox networking in `sandboxctl/manager.py` (`enable_icc=false`,
  explicit public DNS via `TROUBADOUR_SANDBOX_DNS`, configurable container
  runtime `TROUBADOUR_SANDBOX_RUNTIME`, optional `TROUBADOUR_SANDBOX_ALLOW_VPN`)
  and added an idempotent host firewall script (`scripts/sandbox_firewall.sh`)
  blocking sandbox-to-host, sandbox-to-sandbox, and sandbox-to-LAN/overlay
  egress while permitting outbound public internet.
- State-changing requests (POST, PUT, PATCH, DELETE) and WebSocket handshakes
  from another origin or site are refused, closing cross-site request forgery
  and cross-site WebSocket hijacking (`TROUBADOUR_TRUSTED_ORIGINS` for proxies
  that rewrite `Host`).
- Every response carries `X-Content-Type-Options`, `X-Frame-Options` and
  `Referrer-Policy`; the app's pages carry a strict Content-Security-Policy; uploads
  and artifacts are served under `Content-Security-Policy: sandbox`, so an SVG
  can no longer run script with a user's session.
- Wrong passwords are throttled per client and email; optional per-client
  sign-up limit; `TROUBADOUR_REGISTRATION=closed` plus `python -m server.adduser`
  for closed servers; the session cookie is `Secure` over https.
- The secret vault is scoped per account (it was one flat file any signed-in
  account could read); a read-only shell tool replaced a no-approval "read" that
  could write; the database and vault are `0600`.
- Dependencies: Pillow 10.2.0 (65 known advisories) is now 13.0.0. Defaults no
  longer point at a developer's disk: the sandbox root is `./data/sandboxes`.
- New `SECURITY.md` with the threat model, known limits and a hardening checklist.
### Added
- Minor (#34, #36, #37, #39): Shell, chat activity, and Feed UX polish:
  - Replaced the verbose collapsed agent activity pill with a fixed-height
    single-line glyph status bar (chevron, tool calls, error count highlighted
    red when nonzero, real thinking word count, live/frozen elapsed runtime,
    and active spinner → terminal state indicator; Copy moved into expanded
    details only; respects `prefers-reduced-motion`).
  - Increased the mobile sidebar **New chat** touch target to `>= 48px` with
    centered icon/label and persisted the default-collapsed **Agent chats**
    group preference (`tb-agent-open`).
  - Highlighted Feed research topics added since the owner's last Feed visit
    using a light/dark WCAG-AA color token (`--topic-new`) across all three
    topic sources (`Tell me about`, `owner`, `world`), marked seen only by
    explicit `POST /api/feed/topics/seen` when the Feed tab draws (never by
    `GET /api/feed` badge/ticker polls).
  - Added the persisted **Show new Feed item count** toggle (`show_feed_count`,
    default `true`) in Settings → Proactive to hide or show the numeric Feed
    nav badge without disabling the Feed or notifications.
- Minor: Managed project work cycles, dynamic evidence-based validation, and
  isolated project desktop sessions within the single per-account sandbox:
  - Added persisted SQLite work cycles, dependency-aware TODO DAGs, plan
    revisions, and dynamic per-TODO validation plans (`local`, `holistic`,
    `scope`, `security`, `journey_map`, custom categories, and justified N/A)
    with anti-downgrade, stakeholder-criteria immutability, criteria-revision
    stale invalidation, per-TODO manager review/remediation, and a separate
    integrated final review gate (`project.cycle`, `project.todo_report`,
    `GET /api/projects/{id}/cycle`).
  - Added `DesktopSessionBroker` (`sandboxctl/desktop_sessions.py`) lazily
    provisioning isolated project displays (`DISPLAY=:2..:N`) inside the same
    account container with separate Xvfb, Xauthority, D-Bus, runtime/home/tmp,
    isolated browser profiles, unique per-capture screenshot paths, priority
    leases (`user_takeover > manager > worker > subagent`), stale-frame
    invalidation after ownership handoff, slot-cap queuing, deadlock avoidance,
    idle reclamation, and owner-scoped routing (`/api/desktop/sessions`,
    `/desktop/sessions/{session_id}/...`) with zero new host ports.
  - Added compact 4-stage work-cycle progress strips and an on-demand **Work
    cycle** inspection modal on Projects, a **Desktop session** selector in the
    Sandbox pane, and mapped executable Playwright journeys `J07-E11` and
    `J08-E09`.
- Minor (#27, #30): Sidebar chat taps now cache loaded chats (using incremental `?after=<lastSeq>` gap-fills
  instead of full `events?after=0` replays), land at the newest message whenever unread/new tail content arrived
  while preserving scroll position for fully-read chats, and clear saved offsets once the reader returns to the
  bottom; live streaming machinery (`thinking` and `tool` blocks plus live `thinking`/`status` events) now
  mounts directly inside `.actgroup` from frame one so nothing pops out standalone or reparents mid-turn.
- Minor (#28): Added agent identity controls: `identity.set` tool (and optional
  `soul` on `persona.write`), `settings.agent_avatar` attachment support,
  `POST /api/agent/avatar`, live `identity_updated` WebSocket repaint without
  reload, circular image rendering in the header at desktop and narrow
  breakpoints, and owner name/avatar edit & reset controls in Settings → Agent.
- Minor (#29): Made sandbox resource ceilings configurable via `TROUBADOUR_SANDBOX_MEMORY`,
  `TROUBADOUR_SANDBOX_CPUS`, `TROUBADOUR_SANDBOX_PIDS`, `TROUBADOUR_SANDBOX_SHM`,
  `TROUBADOUR_SANDBOX_CPU_SHARES`, and `TROUBADOUR_SANDBOX_RAM_RESERVE_GB`, added live `docker update`
  HostConfig reconciliation on `ensure()`, host `MemAvailable` admission control, `/api/sandbox` limit
  reporting, and explicit OOM-kill surfacing (`sandbox ran out of memory (limit ...)`) on exit 137.
- Minor (#31, #33): Added owner-scoped typed clickable references (`#Project_N`,
  `#Chat_N`, `#project:N`, `#chat:N`) batch-resolved via `POST /api/refs/resolve`
  and `GET /api/refs/{kind}/{id}` (keeping code fences literal and foreign/missing
  ids identically inert/404); ticker headlines now lead with the exact same
  decorative glyph and tone as their Feed row without eating headline char limit.
- Minor (#32): Expanded the declarative card catalog with `document` (sandboxed
  same-origin iframe under `RAW_CSP` with scripts disabled, `APP_CSP` unchanged),
  `code`, `checklist`, `timeline`, and `link`, and added per-user saved reusable
  card templates (`card.save`, `card.list_saved`, `card.emit {template, values}`)
  with declarative `{{placeholder}}` substitution validated against the schema
  plus owner Edit/Delete controls in Settings → Agent.
- Fixed shell chrome and overlay layering across desktop, tablet, portrait phone, and landscape phone viewports:
  `#conn-banner` and `.app-offer` now mount in-flow inside `.shell-banners` below `.feed-ticker` so
  offline/reconnecting notices never obscure scrolling headlines, `.toasts` dynamically clears the chat composer
  instead of covering input controls, `.newmsg` centers over `.main`, expanded `.actgroup` disclosures survive
  live-to-stored handoff, and compacted tool schemas reclaim context-window headroom on small-window models.
- Minor: Overhauled Projects review and auditability UX: project cards stay compact with bounded Markdown
  summaries, structured Met/Unmet verdict rows, hyperlinked URLs, and verified expandable/downloadable file &
  artifact thumbnails (`GET /api/projects` resolves linked Library artifacts and cited workspace files); added a
  dedicated spacious **Inspect review** modal with full deliverables, verdicts, checks, and stakeholder actions,
  and upgraded the **Briefing** modal to formatted Markdown with a Raw toggle and workspace file previews.
- Minor: Overhauled chat presentation and file previews: `card.emit` now embeds the full catalog schema in its
  tool description, normalizes common LLM formatting variants, and emits cards after `tool_result`; exchange
  machinery (tool calls, thinking, activity chatter, desktop frames) folds into one compact collapsed disclosure
  pinned to the top of each exchange above user-facing outputs; URLs auto-hyperlink across markdown prose,
  tables, blockquotes, notices, and cards; workspace file paths mentioned in chat are verified for existence on
  the server (`/api/files/resolve`, `/api/files/raw`) and rendered as expandable, downloadable thumbnail cards
  with a unified in-app previewer for sandboxed HTML/SVG, PDF, images, audio, video, Markdown, CSV/TSV tables,
  pretty JSON, and code/text.
- Minor: Sidebar chats display an unread indicator dot (and bold title) when
  agent output is newer than the chat's last focus timestamp
  (`POST /api/chats/{id}/read`), plus unread dots on the mobile menu button and
  Chat tab; Android and web notification taps now deep-link directly to
  `#projects/<id>` (expanding archived projects and highlighting the target)
  for project lifecycle notices and `#chat/<id>` for chat notices.
- Minor (#24): Managers can inspect a worker's stint directly: `project.status`
  exposes `chat_id` and `manager_chat_id`, `project.evidence` paginates the
  worker's tool calls and outputs in order, `last_report` raises its cap to
  6,000 characters and announces truncation with a `chat.read_at` handle,
  write-time 4,000-character `tool_result` cuts record `truncated: true` and
  `output_chars`, and review prompts warn when `cross_chat_reads` is off.
- Minor (#23): Review submissions retain the manager's criterion verdicts and
  cited command output. The stakeholder can inspect both and see whose review
  each project is waiting for.
- Minor (#8): A tool-free, bounded decision can surface a project milestone
  to its originating chat independently of the manager's review turn.
- Minor (#17): Feed and Settings → Proactive offer an opt-in strip of unread
  Feed headlines with a configurable max character length (blank or 0 shows full
  headlines). Selecting a headline opens and focuses the post. The strip pauses
  on hover and focus and stays static when reduced motion is enabled.
- Minor (#14): The agent can present read-only cards with facts, tables,
  charts, progress, images and nested layouts. The server validates each card,
  and charts offer copyable data and announce sampling.
- Minor (#13): Project workers can create and reuse a per-project briefing.
  The Projects tab opens the briefing and any separate refresh proposal.
- Minor (#16): New researched Feed posts share a notification written by the
  model after a short configurable window. Each source remains reachable from
  the notification's Feed destination. Approvals and urgent work keep their
  existing delivery cadence.
- Minor (#9): The agent can read and change approved account settings. Endpoint
  and policy changes require fresh approval. The password field on the approval
  card sends a new API key directly to the server.
- **A Feed that looks outward.** Using the built-in web search the Feed writer researches what is new in your
  interests and writes a card about one fetched item at a time: a headline that states the fact, a short
  paragraph using only what the page said, the item linked inline and a "Source" line. A card may cite only a
  page it was shown (anything else is dropped or its link removed), the same story is not written twice, a topic
  you dismissed is not searched, and a pass that finds nothing writes only offers of work you left open, no
  filler. Cards are dated by age ("14m ago") like the reference Feed. The page fetcher refuses non-public
  addresses at connection time, re-checks redirects and bounds what it reads (SECURITY.md). Without a search
  endpoint nothing changes. A card may carry the source page's own preview picture (its og:image), fetched under
  the same rules, re-encoded and size-checked, shown as a link to the source; at most
  `TROUBADOUR_RESEARCH_IMAGES_MAX` (3) per pass. A card reports one specific development (a named release,
  launch, result or change, with a concrete detail); lists, trending pages, tutorials and diaries are skipped,
  and a page that reads to under `TROUBADOUR_RESEARCH_EXCERPT_MIN_CHARS` (400) is never offered (a snippet
  carries no facts). Dated results come first, and a card that talks about its source text instead of the news
  is dropped. Inferred topics are named so a search finds that thing alone ("Godot Engine", not "Godot") and
  leave out platforms you merely work on. Nothing is generated.
- **You say what the Feed is about.** Settings → Interests has *Add something you
  want to hear about*, and the Tell-me-about section of your preferences file is now
  read (the template always said the Feed followed it). The Feed researches those
  first, then the topics your chats suggest; an open question about your own bug is
  never searched for on the web. A topic you added is kept until you remove it, and a
  chat paraphrase of it folds into yours.
- **A Feed that starts populated:** a new account opens onto six welcome cards,
  each card's menu offers *Report post* and *Delete* (a report also steers the
  nightly writer away from that subject, and Undo withdraws it), the prompt is one
  quiet line that grows as you type, cards lead with a soft subject-driven tile,
  dates read "Nov 7", an unread card is a small dot.
- **Interests that stop duplicating:** the nightly pass is shown what it already
  holds and what you removed; paraphrases merge, evidence accumulates, an active
  topic is never demoted, a topic seen on a second day is promoted, and Remove
  sticks even when the topic returns reworded. Evidence reads as quoted messages.
- **Settings regrouped:** seven ordered groups with a one-line purpose each,
  Interests in its own group, separated sub-sections, drawn selects, a quiet-hours
  switch.
- **A UI/UX pass:** a design-token stylesheet set, an inline SVG icon set, a
  fixed header with a bottom tab bar on phones, empty states that say what to do,
  focus-managed modals, and twelve enumerated user journeys run as browser tests
  at 1280 and 375 px.
- Projects (long-running background work), a separate model endpoint for
  sub-agents, consent and heartbeat files you own, persona files with a nightly
  memory tidy, recall tools over past chats, image attachments that ride the newest
  turns, copy buttons on every transcript row, grouped activity rows, optimistic
  UI, token-based history compaction, and per-schedule run history.
- Continuous integration: lint, the full suite split into no-browser and browser jobs,
  gitleaks, pip-audit, bandit, dependency review, CodeQL and a conventional-PR-title check,
  all with SHA-pinned actions, plus Dependabot, CODEOWNERS, PR and issue templates and a
  ruleset for `main` (`scripts/protect_main.sh`). A test now enforces the 1000-line file
  limit.
- `.env` support: unset `TROUBADOUR_*` settings are read from `./.env` (or
  `TROUBADOUR_ENV_FILE`); the real environment wins.
- `tests/run_all.py`: one command that runs every suite in isolation.
- **An Android app each server builds for itself.** `scripts/build_android.sh` builds, signs (a key kept in
  `data/android/`) and publishes an APK that wraps the server's own `web/`, bundled so it opens at once even
  offline. The app asks for the server address on first launch (any route: LAN, VPN, domain; `http` with a
  warning), checks that a Troubadour server answers there and says plainly why not when one does not; the
  server's page can hand the address over ("Open the app"); *Change server* changes it later. It keeps its own
  copy of the server's answers, so it works offline on `http` as well as `https`, and it is offered only updates
  that can install (same signing key). A 15-minute background check turns new Feed rows into notifications
  without a push service (`GET /api/notifications`, keyed on delivery time so rows held for quiet hours still
  notify). Android visitors are offered the app; Settings has an *Android app* section; the app loads the
  server's interface instead of its bundle when they differ. No GitHub or app store involved. Audience and
  paths: `docs/personas.md` (*The Android app*), `docs/journeys/J13-android-app.json`. The app keeps its sign-in
  (its session is written to disk every few seconds while it is in front, so a kill or crash does not sign you
  out) and shows saved data at once when the server is unreachable. Verified on an Android 14 emulator across
  every path in `docs/journeys/J13-android-app.json` (`android/qa`).
- **The web UI on a bad connection.** A service worker keeps the interface and
  the last data seen (network first, the saved copy after a few seconds or on
  failure, marked "offline — showing what was saved"); messages sent with no
  connection wait in an outbox, survive a reload and are sent by themselves,
  once. Signing out leaves none of the account's data on the device. `/#feed`
  style links open a tab.
### Fixed
- Patch (#60): Make the attachment browser suite verify that the requested
  agent turn attaches its file, even when an earlier reply is still in flight.
- Patch (#15): Heartbeat keeps track of reported incidents across restarts, skips
  project caps the manager can handle, and groups new findings into one notice
  per tick. Existing databases acquire an empty observation table on startup.
- A project worker's turn was unbounded and unstoppable: the stint cap was
  checked only between turns (one check spent 554,000 characters against a
  30,000 budget) and a running worker never received its Stop signal, so Stop,
  `project.stop` and `project.submit` could not interrupt it. The turn is now cut
  off at the stint's remaining budget and honours Stop.
- An instruction the engine gave a turn (a scheduled task, the nightly review,
  a check-in, a project supervision check, a note to a project) never reached the
  model: replay dropped every engine-sourced row, including the prompt of the
  turn it had just started, so the model saw only the system message. The prompt
  of the turn now starting is sent, an answered one still leaves later context,
  and a project note or approval decision stays in the worker's context.
- The system prompt claimed unconditionally that desktop frames arrive in the
  model's context. It now says so only when they will: with vision off the
  model is told it cannot see the screen, and when the endpoint rejects images
  (the `auto` strip) the model is told its chat is text-only, and keeps being
  told on later turns.
- A fresh `pip install -r requirements.txt` produced a server that refused to
  start: `python-multipart` (needed by the upload route) was not listed. It is
  pinned now, and `tests/test_requirements.py` checks that every runtime import
  is covered by an exact pin.
- "Allow always" now reaches the agent; a stuck turn can always be stopped;
  chats that lost their server turn no longer wedge the Send button.
- The chat socket closes with actionable codes and reconnects with backoff;
  a dead model endpoint reads as one sentence.
- Chat scroll position survives a tab round trip and chat switches.
- Dormant accounts no longer start sandboxes at boot; sessions expire after
  seven days; error responses are always JSON and never leak paths or SQL.
### Changed
- Minor (#18): Live replies use typed blocks. Reasoning opens in the same
  disclosure used for saved replies, reconnecting shows a snapshot of the
  running turn, and Stop keeps the partial reply. Tool argument errors are
  visible and the invalid call never runs.
- **The stakeholder decides when a project is done, not the manager.** The agent that manages a project submits
  it (`project.submit`, formerly `project.done`) and it waits in a new *Stakeholder review* state, shown in the
  Projects tab with what was submitted: the summary, what is not done, whose rubric it was held to and the
  checks it ran. You *Accept as done* or *Request changes* in your own words; your words go to the agent as
  written and it picks the project back up. You can send a done project back too (you changed your mind, or want
  more). A card in your Feed asks for the review, and the tab counts how many submissions were accepted as
  submitted and how many needed changes.
- **No more "Too many open files".** Every thread that touched the database opened its own SQLite connection and
  none was ever closed; every chat turn and background pass runs on a thread of its own, so open files only grew
  (measured: 300 short threads left 273 open; a change that ran account passes on parallel threads hit the 1,024
  limit in minutes on the live server and the sandbox could not start). The store now closes the connection of
  every thread that has ended, and at most six account passes run at once.
- **Background work has no wall-clock cap and retries.** A model call nobody is waiting on (the Feed, the
  nightly review, interests, the heartbeat, project workers, scheduled tasks) streams and is abandoned only
  after 30 minutes of silence (`TROUBADOUR_BACKGROUND_IDLE_S`), whatever timeout its caller passed; a transient
  failure (timeout, 408/409/425/429/5xx) from a server that answers is retried within the call (15 s doubling to
  2 min, 4 retries). An endpoint where nothing answers, or one still failing after those retries, is marked
  down: for a cool-down that doubles each time (1 min up to 30 min, `TROUBADOUR_ENDPOINT_COOLDOWN_S` / `_MAX_S`)
  background calls to it fail at once and the loops try again after, so a dead endpoint never parks a thread;
  success clears the mark, and your own turns are never held by it. A Feed pass that still fails is due again in
  30 minutes, not after four hours. Each account's nightly pass, Feed pass and heartbeat runs on its own thread,
  so one account's dead endpoint never holds the others. The nightly review and scheduled tasks wait up to two
  hours for their own turn instead of 120 and 60 seconds. Your own turns still fail fast so you see the error.
- **A scheduled task cannot fail forever.** A task on an account with no model is no longer run (it is recorded
  as `misconfigured`, not as an error written into the chat every hour); a failing task waits longer after each
  failure (its interval doubling, up to a day) and turns itself off after `TROUBADOUR_CRON_FAIL_LIMIT` (5)
  failures in a row; you are told once when it first fails and once when it turns off, and Settings shows a
  failing task without opening its history. One success, or turning it back on, starts it fresh. Live, one task
  had failed 126 times in a row over five days. gh #12.
- **The agent can see, cancel and time-limit its scheduled tasks**: `cron.list`
  and `cron.cancel` join `cron.add`, which gains `once` (runs a single time when
  first due, also if the server was down then: a wake-up after a restart) and
  `expires_in`; `POST /api/crons` accepts `expires` and `once`. A new
  unauthenticated `GET /healthz` answers 200 only when the database does. gh #11.
- **Skills the agent can find, list and write.** The system prompt now says where skills live
  (`/config/.troubadour/skills/<id>/`: a `SKILL.md` plus any scripts) and the folder exists from the start;
  before, the agent had to read Troubadour's own source to learn where a skill goes. Three tools replace the
  blind `read_skill`: `skill.list` (every skill, its folder and files, and which ones you turned off),
  `skill.read` (the instructions plus the folder's files; a miss names the skills that exist) and `skill.write`
  (creates or updates a skill in the right place with valid front matter, keeping its scripts; asks for
  approval). A skill you turn off in Settings is now off: the agent cannot load it (it used to load by id while
  hidden from the catalog). gh #10.
- **Web search is built in, and the assistant can use it.** Search runs inside Troubadour through the ddgs
  metasearch library (part of `requirements.txt`; nothing else to install or run): the Feed asks for this week's
  news on a topic plus an "<topic> announced" web search, which finds a project's own release post the news
  engines miss. The assistant gets two tools: `web.search` (web pages or, with `news`, dated news; a thin web
  search is topped up with news) and `web.read` (a page's text in parts, through the same guarded fetcher as the
  Feed, so private and local addresses are refused). Both are read-only, no approval. `TROUBADOUR_SEARCH=off`
  turns search off; `TROUBADOUR_SEARCH_URL` searches your own SearXNG-compatible endpoint instead;
  `TROUBADOUR_SEARCH_REGION` (us-en) sets region and language. Topics are short names ("llama.cpp", "Godot"), a
  pass takes turns through them, headlines carry no full stop, and a body never repeats its headline.
- **The Feed is researched posts, and nothing else.** The Feed tab was one stream of every kind of row:
  approvals, project status, digests, cron summaries, "work done", heartbeat notes, and the old first-person "I
  can ..." offers, with the researched posts drowned among them (the owner's reference, muse.ai, has researched
  posts there and nothing else). Now the tab shows only posts that cite a source, plus a new account's welcome
  cards. Notifications still reach the phone, and a project or heartbeat notification appears as a notice in the
  chat it concerns; tapping one on the phone opens where it lives. The writer researches every four hours
  (`TROUBADOUR_FEED_REFRESH_S`) instead of once a night, writes only posts that cite what it found (no offers,
  nothing when nothing new turned up, nothing without a search configured), and researches what you said you
  want plus subjects from the wider world your chats show you follow (removable in Settings → Interests), never
  your own projects. The Feed page says what it is researching.
- **Compaction keeps the newest 20% word for word and summarises the older 80% well.** The tail is now a share
  of the conversation (about the newest fifth, whole turns, never less than the live turn) instead of "the last
  two turns", and the summariser sees only the older remainder. The summary follows the structure the compaction
  literature favours (intent and your own words, decisions and constraints, work done and state, exact
  files/commands/identifiers, errors and fixes, open questions, where it left off with a verbatim next step)
  behind a discarded scratchpad, and a later fold *updates* the existing memory instead of rewriting it from
  scratch. A summary that was cut off before it closed is retried with twice the room and never stored (one was
  stored mid-sentence), and its ceiling is 12,288 tokens on a large window instead of 2,048.
  `scripts/eval_compaction.py` scores a summary by asking questions of an assistant that has only the summary.
- **Project cards say something true, once.** A stint cut off at its budget no longer makes the harness's own
  sentence the project's report (a worker that kept hitting its budget was reported as "stalled on the same
  report"); "stalled" and "overran its budget" cards are posted once per project per six hours instead of every
  stint, the overrun card says the worker is still working, and the manager's "stopped" card says why
  (`project.stop` now requires a reason). A compaction summary is one collapsed row, *Earlier conversation
  summarized*, that opens into an ordinary card, instead of a long text inside a centred pill.
- **Your chat comes first on a shared model.** While you are in the middle of a turn, background work that uses
  the same model (project workers, scheduled tasks, check-ins, a manager's report turn) waits at its next
  request and carries on when you are done; a request already running is never cut off, a turn waiting on your
  approval does not hold anyone back, and Stop ends a wait. The Projects tab says "Paused while you are
  chatting" and the worker's transcript says so once. Settings → Agent → *Sharing the model* turns it off and
  sets how many requests each endpoint takes at once (main and subagent separately; the stricter number applies
  when they share an address). Subagents inside your turn keep your priority.
- **A project is a whole body of work, not a task.** The agent is told that the game (or app, or codebase)
  itself is the project, and that a new feature, fix or changed mind inside it goes into that project with
  `project.note`, even when it is done or waiting for your review: the project picks up again with your new
  words added to its ask and new entries on its checklist. `project.add` is refused while you already have a
  project, listing them, unless the agent says it is `separate` work.
- **A submission has to be earned.** `project.submit` now needs the checks the manager ran *itself in that turn*
  (a worker's report is not evidence), a required `not_done` statement measured against the owner's words
  (`project.add` takes the `ask` verbatim), and survives an independent reader that sees only the ask, the spec
  and what those checks printed: one objection refuses the first submission, and the second goes through with
  the objection recorded. The submission posts an *important* Feed card that carries what is not done and the
  evidence.
- **A project is held to a checklist whose origin is recorded.** `project.add` takes `criteria`, each marked as
  the owner's own requirement or the manager's idea. With a checklist, `project.submit` needs a verdict (met,
  with the check that shows it, or unmet) on every criterion, and a criterion the owner stated cannot be
  submitted unmet. The card to you names the criteria left unmet and the ones your agent chose itself, and says
  so when none of them came from your own words or when no checklist was recorded; the independent reader sees
  the checklist with its origins.
- **Background work reaches you.** A background turn (scheduled task, project report, check-in) ends with
  `[notify: none|feed|urgent]`, the agent that did the work telling the engine whether to tell you; a failure
  always does. Projects add a deterministic floor: needs-input, a stint that overran its budget (with the
  numbers) and the same report twice in a row each post a card in the manager's chat, held through quiet hours.
  Any stint that ends while nobody is looking at the manager's or the project's chat also posts a card, so being
  away never means finding out by asking. The heartbeat is now sent the account's projects, scheduled tasks and
  approvals, and its notes survive "only important". Subagent results link to their hidden transcript.
- **You can see what the agent shows you, when it shows it.** `message.attach` (now with a caption, and
  mentioned in the system prompt) puts the file in the chat the moment the call returns, not when the turn ends,
  so a long task or a worker that stops at its cap has still shown what it made; the turn's final message still
  carries it and the chat draws each file once. An explicit desktop screenshot is published too (folded into the
  activity group), which makes "the user sees this same frame" true. `artifact.save` can keep a binary file from
  a sandbox path, image artifacts preview in the Library (thumbnail and the chat's lightbox) and are served
  inline (images only; SVG and HTML stay downloads), and a running project's transcript dialog now refreshes by
  itself.
- **Projects can be archived** (and restored) from the tab or by the agent;
  they keep their verdict and transcript.
- **Projects have a manager.** The worker's turn and output caps now bound one *stint*, not the project, and
  hitting one no longer fails it. A stint that ends (the worker claims done, asks for input, or reaches its cap)
  parks the project in a new `review` state and wakes the agent that created it with a Project report. That
  agent is not capped: it verifies the work, then submits the project with the new `project.submit`, sends the
  worker out again with `project.note` (optionally widening its caps), or stops it. A worker's own `[project:
  done]` is a claim, not a result. `failed` is kept for real errors (no endpoint, no sandbox), and a note after
  the fix starts the project again. The Projects tab shows *In review* and the current stint's numbers.
- `server/db.py` is a thin shell over eleven storage mixins in `server/storage/`.
- Tests no longer sleep and hope after starting a server; browser suites bypass
  the CSP (Playwright evaluates strings) and one suite, `tests/test_csp_app.py`,
  runs the real front end under the policy.
## [0.1.0] - 2026-11-19
First release. Accounts and sessions; one persistent Docker desktop per account,
streamed live with take-over; an agent loop with shell, filesystem and desktop
tools behind approval cards; streaming chat with queueing, stop and markdown;
OpenAI-compatible endpoints configured per account; goals, ideas, scheduled
tasks, a Feed with a nightly review; skills; a host-side secret vault; image
attachments; and history compaction.
