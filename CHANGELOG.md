# Changelog

All notable changes to Troubadour. The project follows [Semantic Versioning](https://semver.org/);
while it is pre-1.0 a new capability or contract bumps the minor version and a
fix bumps the patch.
## [Unreleased]

### Added
- **Sidebar chat search (#732).** The sidebar now has a search box that
  matches chat titles and message contents across all visible chats,
  newest match first, each result showing its chat, a snippet around
  the match and when it happened. Opening a result lands in that chat
  at the matching message; clearing the box restores the grouped list.
  Content search reuses the owner-scoped `events_recall` store scan.

### Removed
- **Edit & resend and Regenerate removed (#313).** Editing or regenerating
  message text does not undo what an agentic turn did, so the two chat
  controls and `POST /api/chats/{id}/rewind` are gone. The Up arrow still
  recalls the last typed message into the composer as a plain new message.
  Chats already holding a stored `rewind` event keep showing its replaced
  rows behind a stub, and the model replay still honours stored rewinds.

### Accessibility (patch)
- The composer Send button stays visible in forced-colors (Windows High
  Contrast) mode: it now gets a ButtonText border and its arrow is painted
  in ButtonText instead of vanishing on the Canvas background. The active
  thread title keeps a Highlight outline for the same reason.

### Research
- **Speech recognition (#160).** Compare local CPU transcribers on the same
  recordings with one and two workers. Documentation only. No version bump.
### Extension development

- **Worker boundary completion (#170).** The read-back now also refuses a record
  carrying a control the worker never names - a host config mount, a
  container-id file, a volume driver, a container link, published ports, extra
  hosts, DNS servers, options or search domains, a sysctl, an ulimit, runtime
  annotations, an injected init process, CPU shares, a CPU or memory node set,
  real-time CPU scheduling, a memory reservation or any block IO control - each
  of which a stock daemon records absent, null, empty or zero, so a value in it
  means a client, a wrapper or an API default put it there. Removal is confirmed
  by the daemon's own container list rather than by the exit code of
  `docker rm -f`: a delete that failed over a container the daemon no longer
  holds has stopped the package, so the result stands and the account is not left
  suspended forever over a container that does not exist, while a container the
  daemon still holds - or a daemon that cannot say what it holds - is still a
  failed tool call that keeps the worker registered for a retry. Patch.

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
- **Release boot evidence (#501).** Attach the verified read-only boot report to new releases and reject incomplete signed asset inventories before publication. Patch.
- **Desktop probe console error (#300).** When the sandbox is reported running but the noVNC upstream is unreachable, the pane now checks availability server-side and shows the hint without fetching `/desktop/vnc.html` in the browser, so no 502 is logged. Patch.
- **Supervision error flood (#727).** A supervision turn that produced no assistant text (endpoint down, cooling off) no longer re-emits the same error on every 15s tick: the next check is deferred by the existing background backoff ceiling, while turns with assistant text still re-check immediately. Patch.

### Nodes (minor)
- Optional standing screen approval for live chats, off by default and scoped to device, screen operation and provider; local permissions and confirmation remain in force.

### Nodes (patch)
- **Shell params shape (#720).** `node.exec` accepts a bare string as the command for `shell` and `shell.readonly`, and names the expected `params` object for any other non-object value instead of failing with "cmd is required". Patch.

## [1.2.0] - 2026-12-28

### Contributor checks
- **Sandbox image build (#513).** Build the image in CI when speech files, sandbox scripts,
  dependencies or the build workflow change. CI only. No version change.
- **Waiver review queue (#574).** Duplicate events for the same pull request
  and head commit wait rather than cancelling in-flight or pending waiver
  checks. CI only. No version change.

### Feed (patch)
- **Interest evidence across days (#596).** A burst of messages on one day no
  longer erases the only citation from another day. Repeated non-watch
  interests can become active on the first pass. Patch.

### Appearance (minor)
- **Reduce motion (#359).** Choose Follow system, On, or Off in Appearance.
  The browser remembers the choice and keeps the caret, loading placeholders,
  and scrolling headlines still when motion is reduced. Minor.

### Dependencies (patch)
- Update starlette to 1.11.2, fastapi to 0.168.4, uvicorn to 0.58.0,
  python-multipart to 0.0.37 and playwright to 1.66.1.

### Testing (patch)
- Gate the busy-edit journey on live streaming and verify real Stop and persisted Stopped, not normal completion.
- Wait for the real WebSocket close handshake before advancing the reconnect journey's fake clock; check timing, replay cursor and banner clearance,
  and report missing attempts without indexing errors.
- Run the browser's earlier-photo recall journey with the same synthetic sandbox
  as the other chat journeys. Test only. No version change.

### Documentation (patch)
- Document a cross-instance encrypted peer mailbox design and offline two-client
  proof of concept, including owner-granted sharing, identity pinning and receipts.
  No runtime integration or new app dependency. See
  [the peer mailbox spike](docs/spikes/peer-mailbox/README.md).

### Agent context (patch)
- Keep in-progress assistant text and the newest tool-call batch intact when
  fitting a model request. Prune earlier tool output first, distinguish the
  losses in the transcript, and report an irreducible oversized request.

### Project worker models (minor)
- Choose a fixed default worker model and opt into one-way manager promotion
  from subagent to agent on observed evidence; retain the reason in Projects.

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
- **Keyboard skip links (#349).** Tab into an open chat to reveal links
  that move focus directly to the conversation or message composer. Minor.

### Model context recovery (patch)
- Recognise llama.cpp context-overflow errors, calibrate from reported tokens
  and compact before one smaller retry instead of ending the turn immediately.
- Shrink project reviewer prompts after context overflow; preserve pending
  questions and deferred evidence across scheduler ticks and restarts.

### Chat (patch)
- Persist the full delegated subagent task in its own chat before inference;
  return the result or failure to the caller and prevent recursive delegation.
- Start recording on one microphone tap; optional profile in Settings → Recording.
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
- Stop the agent's `chat.read` from repeating messages on the next page. When
  a page filled up, its `next_after` cursor pointed back past every row the
  page had skipped (tool calls, status rows, messages withdrawn by a rewind),
  so the next page showed lines the agent had already read. The cursor now
  resumes right after the last row the page used.
- **Reasoning labels (#364).** Show Hidden, Collapsed, and Expanded in chat
  and Settings without changing saved values. Patch.
- **Unknown chat events (#456).** Show a neutral transcript line with the
  event type in its tooltip and one warning per type per page. Patch.
- **Chat transcript accessibility (#458).** Add message headings and announce
  finished live replies once, without announcing streamed tokens or history. Patch.
- **Copy controls (#461).** Transcript and fenced-code copy buttons are
  visible without hovering and confirm a successful copy for about one second. Patch.
- **Keyboard focus (#462).** Tabbing through chat keeps the focused
  transcript control above the composer, even as drafts grow. Patch.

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
- Preserve per-chat composer draft text and staged uploaded attachments across
  tab switches, chat switches, and browser reloads (cleared on send and
  sign-out).
- Show live working status in the chat header and an in-transcript
  working indicator during model time-to-first-token, and surface the
  active tool step inline in the collapsed activity summary while a turn
  runs.
- Add mobile/tablet `scroll-margin-top` on focusable controls in Settings so
  keyboard focus (`Shift+Tab` and nearest-scroll reveals) always lands clear of
  the sticky horizontal `.settings-nav` bar.
- Keep the Jump to latest pill centred on the chat column at tablet widths
  (768-1023 px) when the Sandbox pane is open; it sat 196 px to the right,
  over the pane's edge.
- Keep the chat Jump to latest pill centred on the chat column when the
  Sandbox pane is open on desktop; a stale `.shell` selector meant the
  pane-aware centring rule never applied, leaving the pill ~196px off.
- Give the chat transcript more room on landscape phones: below 520 px tall
  in landscape the section tabs move from the bottom bar into the header as
  44 px icons (the current tab keeps its name), so a 667x375 screen shows
  192 px of conversation instead of 134 px.
- Show edge chevrons over a fade on the header section tabs while some are
  cut off (768-850 px wide with the Sandbox pane open), so a mouse can reach
  Library, Approvals and Projects; keyboard Tab order is unchanged.
- Fix the stylesheet token check so an apostrophe in a CSS comment no longer
  hides the declarations after it; the one raw value it had hidden, the
  Approvals badge line height, now uses `--lh-xs`.
- Returning to a chat already open in this page (from Approvals, Feed,
  Settings or another chat) paints its transcript at once and catches up
  with the server in the background, instead of showing nothing until the
  history request answers. Saved scroll position is kept; messages that
  arrived while away still jump to the bottom.
- Paste an image (a screenshot from the clipboard) into the message box, or
  drag files onto the chat, to attach them the same way the paperclip does:
  same allowed types, same error messages, same removable chips. A dashed
  "Drop files to attach" outline shows while files are over the chat, and
  pasting text works as before.
- Keep the chat Stop button reachable beside Send while drafting or staging
  files during a running turn, add `Esc` and `Ctrl/Cmd+.` shortcuts to stop a
  running turn, and mark Stop pending (aria-disabled, aria-busy) while
  cancellation is in flight without dropping keyboard focus.
- Let users recall queued chat messages back into the composer via `Edit` or
  `ArrowUp` on an empty composer, add descriptive `aria-label`s to queued,
  failed and offline cancel buttons, and retain keyboard focus when cancelling
  or dropping a queued row.
- Keep the chat Jump to latest pill clear of the composer on phones and
  whenever the composer grows (staged attachments, a multiline draft), so it
  never covers the message box or its focus ring.
- A sent message that has had no echo for 8 seconds while the connection is open now says "no confirmation yet" with Retry, instead of "not delivered": the server may already have it, and Retry is safe because it re-sends the same id. A closed connection still says "not delivered", and the label switches as soon as the connection drops or returns.
- A message sent while the agent is mid-turn now reaches the model at its next
  request instead of after the whole turn: it is stored and shown in order as
  soon as the next tool round starts. Several waiting messages join as one user turn. Messages with attachments,
  from schedules, or sent while paused still queue until the turn ends. The
  activity group above a steering message now settles instead of spinning.
- Pressing Retry on a message that did not show as delivered no longer sends
  it twice when the server had already received it and only the confirmation
  was late: Retry re-sends the original message id and the server ignores an
  id it already holds.
- Raise chat attachment-remove targets to 24x24 px on desktop and 44x44 px on
  mobile, label them `Remove <filename>`, and retain keyboard focus across
  attachment removal and Jump-to-latest activation.
- Raise the dark-mode solid danger and warn fills to WCAG AA: solid danger
  buttons, error-toast glyphs, the composer stop glyph and tab badges take
  the deepened --danger-fill (white ink 5.26:1, >= 3.0:1 against every dark
  surface), and the sandbox pane's Take-control button keeps the bright warn
  fill with dark ink (10.12:1). Light-mode ratios are unchanged.
- Render Settings -> Event tasks API failures as alert error toasts
  (`role="alert"`) and preserve keyboard focus across Refresh, Pause,
  Resume, Test, and Delete redraws.
- Keep keyboard focus in Goals after Move to Tracking/Goals, New goal Add,
  and failed Delete rollback instead of dropping to the page body.
- Keep keyboard focus in Settings -> Interests after Add, Remove and
  Show all redraw the list: the add input takes focus back, a removed row
  passes it to the adjacent visible row's Remove button (or the add input
  when the list empties), and Show all lands on the first revealed row's
  control.
- Give mobile action menu items and navbar update indicators the 44 px touch
  floor, and style important chat notice borders with defined accent tokens.
- Keep keyboard focus in Settings -> Access & invites, Agent avatar reset,
  and Saved card templates across policy changes, revokes, resets, and deletes.
- Upload a picture as the agent avatar from Settings → Agent without the
  internal-error crash: the header and preview avatars repaint and the
  Reset avatar button appears.
- Keep keyboard focus in Settings after deleting a scheduled task or a
  custom skill: it moves to the row that takes the deleted one's place (the
  previous row when it was last), or to Add when no task is left, unless
  you have already moved focus elsewhere.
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
- **Open the app (#493).** A direct link to Android app settings opens
  that section instead of restoring an unrelated Settings scroll position. Patch.
- **Mobile navigation (#319).** Bottom tabs keep a 44 px touch-target
  height instead of inheriting the smaller mobile button minimum. Patch.
- **Extension Safe Mode (#613).** Pause or resume extensions in Settings.
  Chat reports account-wide status without a button and keeps your draft when
  you return from Settings. Patch.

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

[Read the 1.1.0 release notes](docs/changelog/1.1.0.md).

## [1.0.0] - 2026-12-02

[Read the 1.0.0 release notes](docs/changelog/1.0.0.md).

## [0.1.0] - 2026-11-19

[Read the 0.1.0 release notes](docs/changelog/0.1.0.md).
