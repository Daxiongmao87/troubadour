# User journeys

The test plan for the web UI, written as data before the checks existed.

- Four personas drive the inventory (ids `P1`..`P4` in each edge): **P1**, the
  person who hosts the box and uses the agent daily from a desktop and a phone;
  **P2**, a second household member with their own account; **P3**, someone
  approving and triaging from a phone at 375 px, one thumb; **P4**, a keyboard
  or assistive-technology user (a requirement, not a measured user).
- `J01`–`J12 *.json` — one file per flow: **vertices** (every distinct
  screen *and* data condition: empty, error, expired, first-run, …) and
  **edges** (every transition: a user action, a system event, a failure).
  Each edge carries `expected_before_capture` — what a person must be able
  to *see* — the `oracle` tier that can prove it (structural, pixel), and
  the personas it matters to. The JSON is the authority; verdicts are not
  stored here.
- `tests/test_journeys_core.py` (J01–J04), `tests/test_journeys_views.py`
  (J05–J12), and `tests/test_journeys_backlog.py` (extended J01–J10 flows)
  register executable checks with `@edge(...)`. Each drives real Chromium at
  the viewport or viewports it names, using **1280×800** and **375×812**, and
  records a verdict. Captures go to `shots/journeys/` (git-ignored).
- Focused checks for [sign-up](../../tests/test_auth_polish.py),
  [chat history and composition](../../tests/test_chat_start.py),
  [drawer navigation and Undo](../../tests/test_drawer_keyboard.py),
  [empty and error states](../../tests/test_empty_polish.py),
  [goal persistence](../../tests/test_goal_edits.py) and
  [Settings](../../tests/test_settings_polish.py) run separately.
  They do not add verdicts to the journey matrix.
- `tests/journey_report.py` folds the recorded verdicts over these files and
  prints the matrix. It lists inconclusive checks and missing edges separately.
  A partial run does not establish full coverage. Malformed records stop the
  report with exit code 2 and identify the file and line.
- `J13-android-app.json` — the Android app (first-run address, connection
  errors, `http`, offline on both schemes, the outbox, notifications, updates,
  changing server, keyboard and TalkBack). Its checks run the real APK in an
  Android emulator (`android/qa/`), because a desktop browser cannot show what
  the app does.

## Verdicts

`pass | fail | inconclusive | not-run`. An edge with no executable check is
**not-run, with a reason** — it never counts as a pass, and the report keeps
the number. Where another suite already pins an edge (e.g. a server close
code, restart-mid-turn) the reason names it.

## Coverage claim

The target is edge coverage. Report the transitions that actually ran and
the viewports each check used. Edge-pair coverage, pairwise or t-wise input
coverage, screen-reader speech, and real-device touch need their own evidence.

## Run

```sh
rm -f shots/journeys/coverage.jsonl
python3 tests/test_journeys_core.py     # boots a private server + scripted LLM
python3 tests/test_journeys_views.py
python3 tests/test_journeys_backlog.py
python3 tests/journey_report.py         # the matrix, FAILs, NOT-RUNs
```

To run these journeys automatically before every commit:

```sh
./scripts/install-hooks.sh
```

Both suites boot their own servers (temp DB, stubbed Docker, scripted LLM);
neither touches a running instance.

## Journey coverage backlog

The 2026-12-02 issue and commit audit found the gaps below in J01–J13.
Use this backlog when planning or reviewing user-facing work. Link the issue
to the edge IDs that cover its acceptance criteria, and add or extend edges
where the behavior is missing. Each edge should name its persona, starting
state, trigger, observable result, and check or explicit `not-run` reason.
Reuse an existing regression suite when it proves the same transition.
The audit inventoried maps and test bindings. It did not run the journeys.

### Map first

1. **Access, invites, and model sharing** (J01/J09). Map the owner and invitee
   paths from invite creation through registration and first usable chat.
   Cover revoked, expired, and exhausted links, role-based invite controls,
   model override and clearing, and account isolation. Start with
   [the access and invites suite](../../tests/test_access_invites_ssrf_ui.py).
2. **Project lifecycle and stakeholder review** (J07). Map queued and running
   work through manager review, worker evidence, standing approvals, and the
   stakeholder's acceptance or request for changes. Include archive and
   restore, cancellation while a result is pending, and links to the exact
   project. Start with [the review UI suite](../../tests/test_projects_review_ux_ui.py)
   and [the manager evidence suite](../../tests/test_project_evidence.py).
3. **Live replies and recovery** (J02/J03). Add edges for typed blocks from
   the first frame through replay, reconnect during a reply, Stop preserving
   partial output, queue cancellation and force-send, blank or malformed
   responses, and declarative card validation and reuse. Start with
   [streaming block checks](../../tests/test_stream_blocks_ui.py) and
   [blank-completion checks](../../tests/test_blank_completion.py).
4. **Files, previews, and vision** (J03/J08 and Projects). Connect user uploads
   and agent-published files to preview and download. Include missing and
   unavailable files, account boundaries, text-only models, image context
   aging out, and desktop frames appearing on their capture turn. Start with
   [preview UI checks](../../tests/test_preview_ui.py),
   [external link checks](../../tests/test_external_links_ui.py) and
   [image-turn checks](../../tests/test_image_turns.py).

### Extend next

- **Feed, proactive notices, and Android routing** (J05/J09/J13). Cover
  interest and suppression, no new result, quiet-hour release, batching,
  ticker focus and glyph matching, and the exact destination on notification
  tap. Extend J02 for browser cold start from saved data, outbox replay, and
  sign-out cleanup.
- **Agent settings, identity, skills, and schedules** (J06/J07/J09). Cover
  authoring and disabling skills, agent-requested settings changes, live
  identity changes and avatar reset, and scheduled jobs that validate, run
  once, expire, fail, and recover.
- **Long chats, recall, and navigation** (J03/J10). Cover compaction during
  a live turn, recovery when context will not fit, scoped recall, and
  opening a chat with new content versus keeping your place in a read chat.
- **Operator setup and sandbox lifecycle** (J08/J09). Cover clean boot,
  concurrent first open, pause/resume, reset/delete confirmation, resource
  limits and capacity errors, and persistence across restart and reaping.

The regressions for issues 27–33 provide checks to reuse for the
chat, ticker, identity, card, and sandbox gaps above. See
[chat, references, and ticker](../../tests/test_issues_27_30_31_33_ui.py) and
[identity, sandbox limits, and cards](../../tests/test_issues_28_29_32_ui.py).

### Reconcile existing edges

- **J09-E12** now matches the thirteen groups in the runner. Check the rail,
  keyboard jumps and memory editor feedback with
  [the Settings UI suite](../../tests/test_settings_polish.py).
- **J04-E09** now returns to the pending state. The
  [core suite](../../tests/test_journeys_core.py) checks the Feed, both badges
  and the pending row in Approvals.
- **J13-E16/E17** cover notification delivery and routing. The native check
  taps a Feed post, an approval, a project notice and a chat notice, each from
  another view, and requires the exact destination
  ([notice_targets.py](../../android/qa/notice_targets.py)).
  J13-E25 still needs a TalkBack announcement check.

The web report reads browser evidence. Android verdicts come from the separate
emulator runner under [android/qa](../../android/qa/README.md). Keep missing
native evidence and unrun web edges visible when reporting coverage.
