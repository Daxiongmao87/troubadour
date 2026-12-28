# Changelog

All notable changes to Troubadour. The project follows [Semantic Versioning](https://semver.org/);
while it is pre-1.0 a new capability or contract bumps the minor version and a
fix bumps the patch.
## [Unreleased]
### Contributor checks
- **Sandbox image build (#513).** Build the image in CI when speech files, sandbox scripts,
  dependencies or the build workflow change. CI only. No version change.
### Settings
- **Open the app (#493).** A direct link to Android app settings opens
  that section instead of restoring an unrelated Settings scroll position. Patch.
### Chat
- **Copy controls (#461).** Transcript and fenced-code copy buttons are
  visible without hovering and confirm a successful copy for about one second. Patch.
### Chat
- **Keyboard focus (#462).** Tabbing through chat keeps the focused
  transcript control above the composer, even as drafts grow. Patch.
### Accessibility
- **Mobile navigation (#319).** Bottom tabs keep a 44 px touch-target
  height instead of inheriting the smaller mobile button minimum. Patch.

### Accessibility
- **Reduce motion (#359).** Choose Follow system, On, or Off in Appearance.
  The browser remembers the choice and keeps the caret, loading placeholders,
  and scrolling headlines still when motion is reduced. Minor.
### Web usability
- **Extension Safe Mode (#613).** Pause or resume extensions in Settings.
  Chat reports account-wide status without a button and keeps your draft when
  you return from Settings. Patch.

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
### Chat
- **Keyboard skip links (#349).** Tab into an open chat to reveal links
  that move focus directly to the conversation or message composer. Minor.

### Card tests
- **Android preview comparison (#178).** Check progressive cards, local
  input and touch targets in a debug WebView. Test only. No version change.

### Dependencies (patch)
- Update starlette to 1.11.2, fastapi to 0.168.4, uvicorn to 0.58.0,
  python-multipart to 0.0.37 and playwright to 1.66.1.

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
- Stop the agent's `chat.read` from repeating messages on the next page. When
  a page filled up, its `next_after` cursor pointed back past every row the
  page had skipped (tool calls, status rows, messages withdrawn by a rewind),
  so the next page showed lines the agent had already read. The cursor now
  resumes right after the last row the page used.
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
### Feed
- **Interest evidence across days (#596).** A burst of messages on one day no
  longer erases the only citation from another day. Repeated non-watch
  interests can become active on the first pass. Patch.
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
- **Unknown chat events (#456).** Show a neutral transcript line with the
  event type in its tooltip and one warning per type per page. Patch.
- **Legacy project cap reviews (#24).** Resume projects parked solely by
  retired limits on normal startup without losing history or bypassing review
  or approval for other projects. Patch.
- **Project review routing (#24).** Honor project and account model routing
  for periodic reviews and worker questions. Patch.
- **Preempted project reviews (#24).** Resume periodic reviews and worker
  questions on the next scheduler tick after yielding to foreground chat. Patch.
- **Chat transcript accessibility (#458).** Add message headings and announce
  finished live replies once, without announcing streamed tokens or history. Patch.
- **Node service migration paths (#140).** Preserve interpreter and
  installation paths when generating systemd, LaunchAgent and Windows logon
  task entries across migrations; write Windows task scripts with a UTF-8
  BOM and escape PowerShell single-quote variants for non-ASCII paths. Patch.
- **Settings product-name spelling (#363).** Spell the product name
  Troubadour in the settings page lede. Patch.
- **Reasoning labels (#364).** Show Hidden, Collapsed, and Expanded in chat
  and Settings without changing saved values. Patch.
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
- Run the browser's earlier-photo recall journey with the same synthetic sandbox
  as the other chat journeys. Test only. No version change.

### Release verification (patch)
- File or update one expiring quarantine issue when a suite passes only after a
  CI retry; only the main-push quarantine job may write issues.

### Web usability (patch)
- Label the owner server update indicator as manual-update-required when the
  installation cannot self-update, instead of offering an update with no apply
  action.

## [1.1.0] - 2026-12-17

[Read the 1.1.0 release notes](docs/changelog/1.1.0.md).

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
- **Waiver review queue (#574).** Duplicate events for the same pull request
  and head commit wait rather than cancelling in-flight or pending waiver
  checks. CI only. No version change.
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
