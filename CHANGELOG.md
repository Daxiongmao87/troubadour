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

[Read the 1.1.0 release notes](docs/changelog/1.1.0.md).

## [1.0.0] - 2026-12-02

[Read the 1.0.0 release notes](docs/changelog/1.0.0.md).

## [0.1.0] - 2026-11-19

[Read the 0.1.0 release notes](docs/changelog/0.1.0.md).
