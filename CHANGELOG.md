# Changelog

All notable changes to Troubadour. The project follows [Semantic Versioning](https://semver.org/);
while it is pre-1.0 a new capability or contract bumps the minor version and a
fix bumps the patch.
## [Unreleased]

### Testing (patch)
- Gate the busy-edit journey on live streaming and verify real Stop and persisted Stopped, not normal completion.
- Wait for the real WebSocket close handshake before advancing the reconnect journey's fake clock; check timing, replay cursor and banner clearance,
  and report missing attempts without indexing errors.

### Documentation (patch)
- Document a cross-instance encrypted peer mailbox design and offline two-client
  proof of concept, including owner-granted sharing, identity pinning and receipts.
  No runtime integration or new app dependency. See
  [the peer mailbox spike](docs/spikes/peer-mailbox/README.md).

### Agent context (patch)
- Keep in-progress assistant text and the newest tool-call batch intact when
  fitting a model request. Prune earlier tool output first, distinguish the
  losses in the transcript, and report an irreducible oversized request.

### Project recovery (patch)
- Back off failed project worker checks, show the last error and consecutive
  failures, restoring normal scheduling after a successful turn.

### Chat (minor)
- Add `POST /api/chats/{id}/rewind`: withdraw a chat from one of your own
  messages and either send an edited version (`edit`) or get a fresh answer
  (`regen`). The log stays append-only; a `rewind` event hides the withdrawn
  turns from the model's history, compaction, the agent's `chat.read`,
  `chat.recall` and `chat.read_at`, and card answers, and the model is told
  their actions were not undone. See
  [docs/chat-rewind.md](docs/chat-rewind.md).
- Add **Edit & resend** on your own chat messages and **Regenerate** on the
  agent's replies, next to Copy. Up arrow in an empty composer recalls your
  last message for editing; Esc cancels. Replaced messages collapse into one
  "N messages replaced — side effects were not undone" row that opens to show
  them, on every device. If a turn is still running the edit is not sent and
  the chat offers Stop instead of stopping for you.
- Fix Up arrow recall stopping at an engine note: it now recalls the last
  message you typed. A replaced approval request in the "replaced" row no
  longer shows Allow or Deny buttons.
- Show the Stop button after a regenerate started on another device or tab;
  a rewind now counts as a turn start in the browser.

### Model context recovery (patch)
- Recognise llama.cpp context-overflow errors, calibrate from reported tokens
  and compact before one smaller retry instead of ending the turn immediately.
- Shrink project reviewer prompts after context overflow; preserve pending
  questions and deferred evidence across scheduler ticks and restarts.

### Chat (patch)
- Persist the full delegated subagent task in its own chat before inference;
  return the result or failure to the caller and prevent recursive delegation.
- Keep the recording panel and draft after microphone denial, explain how to
  grant access and retry. The Android shell requests only audio capture for
  its configured origin, using the OS microphone permission.
- Refuse rewinds or messages whose ids are not whole numbers: `POST
  /api/chats/{id}/rewind` read `to_seq: true` as message 1 and `2.9` as
  message 2; it now answers 400. An attachment id of `true` or `1.9` was
  read as upload 1; such an id, or one too large for the database, is now
  "attachment not found".
- Answer an attachment id too large for the database with "not found" instead
  of an internal error: `GET /api/attachments/{id}/raw` now answers 404, and
  saving such a value as the agent avatar in Settings answers 400 with the
  usual validation message.

### Server (patch)
- Stop quoting the server's own error text when a request fails for a reason
  other than one of this app's checks: a failed file write or database call
  answered with the operating system's or database's wording, which could
  include a file path on the server. It now answers "could not complete
  this request" and logs the details on the server.
- Answer an id too large for the database with the ordinary "not found" on
  every route that takes one, instead of an internal error or a message
  quoting the database. A path accepts any integer, but the database holds
  64-bit ones, so an id like 10^30 raised an error whose text reached the
  client through two routes that reported the exception's own words. One
  handler now covers all 59 such routes, so a route added later is covered
  without a catch of its own.

### Dependency audit (patch)
- Except CVE-2026-137940 from the dependency audit until a fixed Pillow is
  released: it needs Pillow's `ImageMath`, which Troubadour does not use.

### Web usability (patch)
- Keep the app background inert and suppress chat-delete keyboard Undo while
  an image lightbox is open in Chat or Library.
- Keep each key beside its description in the chat's Keyboard shortcuts
  dialog. A description too long for one line used to push its key onto a line
  of its own, right-aligned. The dialog is now a description list, so a screen
  reader also announces each key with what it does.
- A chat deleted from the sidebar is now really deleted when its "Chat
  deleted" notice is pushed off screen by newer notices while the pointer
  rests on it. Before, the chat came back after a reload.
- Keep keyboard focus in place when a focused notice is pushed off screen by
  newer ones. Focus used to fall to the page body. It now moves to the
  neighbouring chat in the sidebar for a "Chat deleted" notice, and to the
  message box for other notices.
- Open a tab that has no saved scroll position at the top. Settings, Feed and
  the other tabs could open scrolled by the offset of the view shown before
  them, most visibly Settings on a narrow phone right after the app loaded.
- Keep the Feed ticker's "Unlimited" placeholder whole on phones now that form
  text is 16px: the recency input sizes with its text and leaves room for its
  spin buttons.
- Keep the chat Jump to latest pill clear of the composer on phones and
  whenever the composer grows (staged attachments, a multiline draft), so it
  never covers the message box or its focus ring.
- Raise chat attachment-remove targets to 24x24 px on desktop and 44x44 px on
  mobile, label them `Remove <filename>`, and retain keyboard focus across
  attachment removal and Jump-to-latest activation.
- Keep keyboard focus on the inline chat approval card after Deny, Allow
  or Allow always settles it, returning to the clicked button if the
  decision fails.
- Keep keyboard focus in Projects after archive, restore, stop, and review actions redraw the list.
- Keep keyboard focus in the Approvals list after Allow, Deny or Allow
  always decides a request, moving to the next pending action or the
  decided row instead of dropping to the page body.
- Show the normal empty-state copy after the last Idea card in a group
  is snoozed or deleted, and drop the empty Snoozed section instead of
  leaving an orphan heading.
- Keep keyboard focus on the adjacent Ideas card's action button after
  Snooze, Dismiss, Delete, or Unsnooze removes a card, falling back to the
  Idea title input and returning to the card's button on failure.
- Keep keyboard focus on the adjacent Feed post's actions button after
  deleting or reporting a post, and inside the restored row after Undo.
- Give switch rows the 44 px mobile touch floor in Feed and Settings
  while keeping the 42x24 toggle track unchanged.
- Give the Sandbox pane's hint Retry button the themed ghost style so its
  dark-mode text meets AA contrast and it separates from the hint text.
- Use a short composer placeholder on narrow phones so the empty-chat
  hint no longer wraps and clips.
- Keep keyboard focus on the sidebar Agent chats toggle after it
  expands or collapses, so Escape still closes the mobile drawer.
- Use 16 px text in mobile form controls so iOS Safari does not zoom
  the page when a field is focused.
- Raise all mobile text-entry, select and textarea controls to the 44 px
  touch floor used by buttons and disclosures.
- Add a first-focusable "Skip to content" link so keyboard users can bypass
  the repeated sidebar, header and tab navigation.
- Give chat disclosure summaries (activity group, thinking, show more,
  compaction summary) usable pointer targets on desktop and mobile.
- Darken the light-theme success and warning status colors so status
  text clears WCAG AA contrast on their soft fills.
- Use accessible dark-theme text colors for toast actions, project status
  chips, and primary-tinted labels and badges.
- Pause Feed action toasts (post delete/report Undo, Open chat, Open
  Goals) while hovered or focused, matching the sidebar delete toast.
- Give short text buttons the 44 px mobile touch floor, so the Ideas
  agent-suggestion Do button is no longer narrower than its neighbours.
- Give the delete toast's Undo button a full 44px touch target on
  phones (24px minimum on desktop) so the only recovery control is
  easy to hit, and use the accessible dark `--toast-action` token so
  its dark-mode label clears WCAG AA contrast.
- Pause the chat-delete undo countdown while its toast is hovered or
  focused, so the Undo button does not vanish under the pointer.
- Keep the mobile bottom-tab "Approvals" label readable at 320 px wide
  screens instead of truncating it, while keeping every tab at 44 px.
- Make Settings -> Notifications rows clickable labels with 44px touch
  targets around the master and category checkboxes.
- Mark the active chat in the sidebar with aria-current so assistive
  technology announces the same current row the highlight shows.
- Keep keyboard focus on the restored sidebar chat when Undo in the
  delete toast is activated from the keyboard.
- Keep keyboard focus on the next sidebar chat after deleting one, and let
  Ctrl/Cmd+Z undo the pending delete while its Undo toast is showing.
- Keep the app background inert while a modal dialog is open so focus and
  assistive-tech navigation cannot leave the dialog for covered content.
- Keep the closed Sandbox pane out of the mobile tab order and restore
  focus to its toggle when the pane is closed from inside it.
- Give every view a single level-one page heading and keep the section
  and settings heading levels nested beneath it.
- Keep the Chat Reasoning label and select at AA text contrast while the
  chatbar is at rest (no opacity dimming).
- Pressing Enter in a modal form's text field now submits it through
  Save, matching standard forms, without duplicate saves.
- Keep switches, active navigation, active chat rows and selected card
  choices visible in Windows High Contrast / forced-colors mode.
- Give the mobile sidebar agent-chat toggle and the Feed Change action
  44 px touch targets.
- Raise the remaining chat, card, attachment, queued-message and preview
  controls to usable pointer targets on mobile and the 24 px floor for
  desktop Copy buttons.
- Give each view a descriptive browser tab title ("Feed · Troubadour" and
  so on) while keeping the pending-approval count prefix.
- Give every remaining disclosure summary at least the 24 px AA pointer
  target on desktop and the 44 px touch target on mobile.
- Return the Settings section rail to the first section when the page is
  scrolled back to the top.
- Give the scheduled-task "Run history" disclosure a 24 px target on
  desktop and a 44 px touch target on mobile.
- Pin the Settings section rail to the top on narrow screens so sections stay
  reachable while scrolling, and keep the active shortcut visible in the rail.
- Separate the Feed hint's "Change" action from the preceding sentence by a
  normal word space.
- Finish the 44 px mobile touch target floor for action buttons, icon
  buttons, Feed card actions, chatbar and sandbox pane controls, and
  Settings navigation.
- Give the Ideas create-row fields explicit accessible names ("Idea title" and
  "Idea details (optional)") instead of relying on placeholder text.
- Raise the tertiary text and placeholder color (`--muted-2`) to WCAG AA
  4.5:1 contrast on every light and dark surface.
- Show the full "Unlimited" placeholder on the Feed ticker's recency input at
  every viewport width instead of clipping it.
- Keep the Account creation select labels readable on narrow screens and
  associate the policy hint with the select for assistive technology.
- Show the full example placeholder in the Interests add-topic input on narrow
  screens instead of clipping it.
- In the Make it real modal, show only the fields the selected outcome uses
  (the schedule for a scheduled task, the page URL for a watched page).

### Chat (patch)
- Deleting a chat now removes its uploaded files as well as their rows.
  A file still used as the agent avatar, posted in another chat, or
  shown by a card in another chat - including one nested inside a
  container or form - is kept, row and file. The first start after the
  upgrade also removes the files left behind by chats deleted before
  this fix - that cleanup is irreversible - and keeps every file still
  referenced.

### Server updates (patch)
- The manual-update backup guidance now names the Android signing key by the configured `TROUBADOUR_ANDROID_DIR` (default `data/android/release.jks`).
- Self-update permits noncolliding untracked files, still refuses tracked edits by default, and refuses checkout or rollback rather than overwrite an untracked or ignored file.

### Nodes (patch)
- A node whose connection keeps dropping now backs off between reconnect
  attempts (up to 120 s) instead of trying about once a second; an
  unreachable server is still retried within 30 s.

## [1.1.1] - 2026-12-21

### Release verification (patch)
- File or update one expiring quarantine issue when a suite passes only after a
  CI retry; only the main-push quarantine job may write issues.

### Web usability (patch)
- Label the owner server update indicator as manual-update-required when the
  installation cannot self-update, instead of offering an update with no apply
  action.

## [1.1.0] - 2026-12-17

### Desktop and transcription fixes (patch)
- On KDE Wayland, pointer control now requires `kscreen-doctor` to detect
  display changes. Without it, sharing is view-only.
- Stop the transcription worker and decoder inside the sandbox before the
  host timeout so the next recording can use the transcription lock.

### Android (patch)

- Keep unsent chat text when the Android app reloads a newer server interface.
  Show a loading indicator while the initial chat list opens.
- Require a project-signed Android APK and verify its certificate and version
  for every GitHub release. Server builds keep their independent signing keys.

### Release verification (patch)
- Tell TalkBack why Android setup failed when focus returns to the server
  address field.
- The Android walk taps a Feed post, an approval, a project notice and a chat
  notice and requires each exact destination (J13-E17), and closes the app before
  checking that an unsent message is kept (J13-E11).
- Check that saved extension results still show their source after pausing
  extensions and reloading chat (J03-E28).
- On Android, show the unreachable server address, Retry and Change server
  when the app opens offline with no saved data (J13-E13).
- Reject server archives and Android packages missing a script or stylesheet
  referenced by the web entry page.
- Stop a timed-out test suite's process group on POSIX, keep every attempt's
  log and report the exit status and counts from the same attempt.
- Keep the Wayland remote-desktop node alive after repeated portal stream
  queries on libportal 0.7.x and notice display changes.
- Wait for activity groups to update before checking their layout on slow systems.
- Require the tagged server archive to boot and restart before publication.
  A different archive digest blocks the release (#501).
- Walk the Android journey on the tagged commit before publication, even when
  no Android file changed, and refuse a walk with any edge not run (#504).
- Keep the Android browser check from tapping the tab bar instead of the link
  behind it, and close the keyboard before looking for the app offer (#493).
- Give every accepted release failure a last day, at most 14 days ahead, and check
  the list on every CI run (#505).
- Excuse no failing suite on main, and ask for the complete CI result and static
  analysis before a merge (#506).
- Check what GitHub already holds before a release job builds or pushes. Running
  it again leaves an intact release alone and refuses a damaged one (#508).
- Wait for a desktop that Docker restarted with the host before giving out its
  address. Opening it in the first seconds after a reboot could fail.
- Walk the Android app's https connection, its checking state and its refusal of
  an untrusted certificate, and check that changing servers also changes whose
  notifications arrive.

### Web usability (patch)
- Recheck the latest stable version before starting a server update. Remove
  stale offers when the release is withdrawn or the check fails.
- Keep the Ideas draft after a failed save and prevent late responses from
  drawing a second form or replacing another view.
- Load scheduled tasks on demand when an upgrade leaves an older page cached.
- Open the project, chat, approval or Feed named by a notification when the
  Android app was closed in the background before the tap.
- Make the three chat approval choices and project actions at least 44 px tall
  on phones.
- Deliver immediate approval decisions to the waiting turn and show the
  request before its resolution in the transcript.
- Show how to start an empty chat and retry a failed history load without losing
  a draft. Let Enter confirm input method selections without sending.
- Keep sign-up fields and focus intact while checking an invitation. Wrap long
  invite names and show progress while signing in or creating an account.
- Keep keyboard focus inside the mobile chat list, return it on dismissal and
  make its controls easier to tap. When deleting the active chat, switch the
  connection too and keep the row hidden during Undo.
- Keep the offline notice in place when a background check reads a saved copy.
- Say when the desktop stopped while its pane is open, disable Take control and
  offer Start. An always-on desktop starts again by itself.
- Connect dialog labels to their fields.
- Save completed goals and moves to Tracking. Keep goal menus in view, offer
  a starting point in empty Projects and Library views, and show a retry
  action when Approvals cannot load.
- Move focus to the selected Settings section, flag unsaved memory edits and
  keep the current file selected if another file fails to load.
- Hide the next-run time while a scheduled task is paused, and restore the
  server's fresh time when it is resumed.

### Card tests
- **Android preview comparison (#178).** Check progressive cards, local
  input and touch targets in a debug WebView. Test only. No version change.

### Research
- **Speech recognition (#160).** Compare local CPU transcribers on the same
  recordings with one and two workers. Documentation only. No version bump.
### Extension development

- **Worker boundary completion (#170).** The worker now refuses a container
  the daemon recorded with reach it never asked for - a host or container
  namespace mode outside the private/empty spelling (process, IPC, hostname,
  user or cgroup), a host device, device request or device cgroup rule, a
  writable path, an added group, a restart policy, or a cgroup taken from
  another container - and reports a container it could not delete (including a
  missing Docker client) as a failed tool call naming the removal, keeping the
  worker registered as active so suspension or grant removal retries the
  deletion; an empty container ID from create is refused rather than wedging
  the account. Checking only the limits one asked for would let a wrapper hand
  over anything else. Patch.

- **Worker limit confirmation (#170).** A package runs only after the Docker
  worker has read its created container back from the daemon and confirmed
  every boundary it asked for: no host files, a read-only root filesystem, no
  network, all capabilities dropped and none added, no privilege escalation,
  the unprivileged user, and the package's own CPU, memory, swap, process and
  duration declarations. A control the host did not apply is a refusal that
  names it; the container is removed, no package code runs, and the account
  keeps its active version. A unit suite proves each refusal against a
  stand-in daemon. Patch.

- **Account tool lifecycle (#172).** Preview a package, approve an
  isolated test and install it from chat. Restore an exact earlier
  version after a passing retest. Minor.

- **Extension management (#173).** Review staged versions, grant or
  withdraw account tools and inspect saved charts in chat. Minor.

- **Live account tools (#171).** Enable an approved package version through
  the account API. The next inference sees the new tool set. Revocation
  invalidates old calls and cancels the removed worker. Operator maxima
  bound the package's declared CPU, memory, process and duration values. Minor.

- **Extension Safe Mode (#169).** Pause from chat and resume in Settings
  across the account, including in the Android web interface. Overlapping
  changes are rejected while workers stop. Minor.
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
- **Legacy project cap reviews (#24).** Resume projects parked solely by
  retired limits on normal startup without losing history or bypassing review
  or approval for other projects. Patch.
- **Project review routing (#24).** Honor project and account model routing
  for periodic reviews and worker questions. Patch.
- **Preempted project reviews (#24).** Resume periodic reviews and worker
  questions on the next scheduler tick after yielding to foreground chat. Patch.
- **Chat error actions (#457).** Show Open Settings for actionable model and
  routing errors that request it, not for arbitrary error wording. Patch.
- **Node service migration paths (#140).** Preserve interpreter and
  installation paths when generating systemd, LaunchAgent and Windows logon
  task entries across migrations; write Windows task scripts with a UTF-8
  BOM and escape PowerShell single-quote variants for non-ASCII paths. Patch.
- **Settings product-name spelling (#363).** Spell the product name
  Troubadour in the settings page lede. Patch.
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
- **J13 reset relaunch (#484).** When the emulator kills the freshly
  launched app along with its previous task, the J13 reset starts the app
  once more instead of aborting the segment. No version bump.
- **OpenUI persistence coverage (#179).** Test-only verification of persistence
  metadata, deterministic replay, raw-source export, legacy v1 card settlement
  and reconnect reconciliation in the isolated spike. No version bump.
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
- **Update a node from Settings (#138).** Update an idle device from the signed release and verify its version after reconnect. Minor.
- **CI/CD and Review-O-Tron infrastructure audit (#180).** Dated snapshot of
  workflows, branch protection, local hooks and Review-O-Tron integration
  points with remaining gaps and tracked issues. Documentation only. No
  version bump.
- **Feathered cap (#194, #195).** Use the same silhouette on the sign-in
  screen, sidebar, browser tab, home screen and Android notifications. Patch.
- Choose how project workers share the main and subagent endpoints in
  Settings, with an optional override for each active project (#144).
  Overflow treats a cooling endpoint as unavailable, keeps one wait order
  across both endpoints, and a missing endpoint defers the project with a
  visible note instead of failing it. Minor.
- **Turn-based project alignment review (`#24`):** a hidden background reviewer
  uses completed worker rounds, coalesces pending reviews and answers explicit
  questions. Workers can wait for a reply. Projects shows totals and history.
  Neither a review nor an answer changes acceptance. Minor.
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
- **Automatic updates for paired nodes (#139).** New nodes with a signing
  key default to updating when idle. Owners can turn this off per device.
  Offline nodes check for verified releases when they reconnect. Minor.
- **Update all eligible nodes (#112).** Submit the displayed releases for
  idle devices together and track each result on its own card. Minor.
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
- **Released notes live in the changelog archive (#494).** Historical sections moved without edits; the release workflow still reads the active section. Documentation only. No version bump.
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
### Chat activity
- Desktop frames and image reads share an eye counter in chat activity;
  expand the group for details, and failed captures stay visible (#56). Patch.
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
- **Idle attended desktop panel shutdown (`#136`):** `nodes/troubadour_node/panel.py`
  now polls `daemon.stop_event` on a positive Tk timer cadence (`_panel_poll_ms()`,
  defaulting to 20 ms when `getbusywaitinterval()` is non-positive or absent) so
  an idle foreground panel honors `SIGTERM` cleanly without busy-spinning. Patch.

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
- **Node screen permissions (#135).** Sharing and control have separate
  grants. The optional foreground panel shows screen requests and lets the
  local user pause or stop the node. Minor.
- **Node screenshots (#135).** Ask before sharing a screen with the model
  provider. Send the image as a vision input and keep only the frame metadata
  in chat history. Minor.
- **Observed screen actions (#130).** Accept one click or typed action after a
  screen observation with separate approval; map preview coordinates using the
  selected display's scale and signed origin and require a fresh verifying
  screenshot. Minor.
- **Attended X11 node actions (#133).** With the foreground panel open, capture
  an attended Linux X11 screen and perform one locally confirmed click or
  typed action on an active unlocked session with unchanged display layout.
  Minor.
- **Attended Wayland portal sessions (#134).** Use ScreenCast/RemoteDesktop
  portals in the foreground panel to select one monitor, capture on demand
  through PipeWire/GStreamer, and allow one locally confirmed stream-local
  click on an unchanged portal observation. Experimental; no persistent
  restore token and no keyboard input. Minor.
- **Attended macOS Quartz sessions (#132).** In the foreground panel on
  macOS 14+, use ScreenCaptureKit for attended capture and Quartz CGEvent
  for one locally confirmed click, with separate Screen Recording and
  Accessibility checks. Experimental and not physically verified on device.
  Minor.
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
- **Project artifact revisions (#127).** Managers can report a replacement
  for an accepted artifact and reopen its dependent work without discarding
  the results of independent tasks. Minor.
- **Project assignment changes (#127).** Reassign an unstarted task and
  see its owner, artifact and plan changes in the work cycle. Minor.
- **Worker comparison (#128).** Measure general and specialist text drafts
  with one application slot and check overlap separately with two. Research only. No version bump.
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
- **Android cards (#496).** Render and restore interactive cards on WebViews
  without `Object.hasOwn`, including WebView 83. Patch.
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
- Duplicate waiver reviews for the same pull request and head commit now
  queue without cancelling the running check (#574). CI only. No version change.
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
- **Event tasks in Settings (#167).** Check local delivery, see the most
  recent run, test with a sample, pause or resume tasks and delete a trigger. Minor.
- **Event storage (#166).** The server can record and deduplicate scoped
  trigger deliveries across restarts. This adds storage only. No new
  network endpoint or background task is active.
- **Sandbox listeners (#164).** Watch a public JSON event stream, or
  check for changes on a specified interval when push is unavailable.
  The local sender resumes from its checkpoint after restart. Minor.
- **Local event tasks (#163).** With local delivery enabled, ask the agent
  to register a task and approve it once. Sandbox scripts can submit a
  JSON object with `troubadour trigger fire`. Each evaluation runs without
  tools and can request a notification. Minor.
- **Signed event webhooks (#165).** Register an external sender without
  a running sandbox listener. A signed delivery receives a durable run ID
  and retries keep that ID. Minor.

## [1.0.0] - 2026-12-02

[Read the 1.0.0 release notes](docs/changelog/1.0.0.md).

## [0.1.0] - 2026-11-19

[Read the 0.1.0 release notes](docs/changelog/0.1.0.md).
