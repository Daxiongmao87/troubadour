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

### Empty states and loading

This design note resolves the source check in
[#345](https://github.com/Daxiongmao87/troubadour/issues/345) for the
[#335](https://github.com/Daxiongmao87/troubadour/issues/335) implementation
backlog. It describes what to build and verify, not what already ships.

- **Empty is a result, not a wait.** [NN/G's empty-state guidance](https://www.nngroup.com/articles/empty-state-interface-design/)
  separates a successful empty result from a request still running, a
  failure, or a space that has never been set up. Keep the two sizes and
  concise headline/body from [Canva's pattern](https://www.canva.dev/docs/apps/design-guidelines/empty-states/).
  Name the specific condition (no projects yet vs. no matches for this
  filter); say what will appear here when that helps. If there is a useful
  next step, link directly to it: create the first project or clear the
  current filter. A successfully empty list with nothing for the person
  to do does not need a button. First-run chat is an intentional exception
  to the single-action pattern: briefly state real capabilities and
  provide the three or four suggested prompt buttons tracked in
  [#344](https://github.com/Daxiongmao87/troubadour/issues/344), consistent
  with [NN/G's first-run chatbot observations](https://www.nngroup.com/articles/ai-chatbots-design-guidelines/).
- **Choose loading feedback by scope.** [NN/G's skeleton guide](https://www.nngroup.com/articles/skeleton-screens/)
  agrees with [Vercel's design guidance](https://github.com/vercel-labs/web-interface-guidelines/blob/main/AGENTS.md#content--accessibility)
  that a placeholder should match the expected content layout. NN/G
  narrows the backlog's generic list/transcript rule: use a matched
  skeleton for a full content view such as a first transcript or project
  list load, not for one card, a button, or a shell with an empty middle.
  Keep usable content on screen during an in-place refresh and show
  pending status near the changed region. Avoid flashing a placeholder
  for fast responses and keep skeletons static under reduced motion.
- **Long operations need honest progress.** The timing bands summarized
  in #335 and [NN/G's time scales](https://www.nngroup.com/articles/powers-of-10-time-scales-in-ux/)
  are presentation heuristics, not latency guarantees or abort limits.
  Show measured progress or known steps for long tasks when available;
  otherwise show truthful pending status, and offer Cancel only when the
  operation supports it. Surface a real failure with a recovery action;
  never turn an unfinished request into an empty result or invent a
  percent or timeout to fit the pattern. Skeletons are not a proven
  universal speed improvement: the
  [comparison study cited by NN/G](https://doi.org/10.1145/3232078.3232086)
  found no statistically significant difference between the two indicators
  it tested.
- **Journey checks when implementing.** For a representative list and
  transcript, separately exercise quick response, delayed initial view,
  successful empty result, in-place refresh with old content, and an
  actual failure with retry. Assert the state changes, not a screenshot
  alone. Check desktop and narrow layouts with light/dark themes and
  reduced motion. These checks belong to the implementation issues
  [#342](https://github.com/Daxiongmao87/troubadour/issues/342) and
  [#343](https://github.com/Daxiongmao87/troubadour/issues/343).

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

- **J09-E16** covers fixed worker defaults and opt-in promotion as well as
  legacy routing. **J07-E12** retains the route override and now also
  covers visible promotion history. The [worker scheduler test](../../tests/test_project_model_promotion.py)
  checks the actual next model round with completed tool evidence preserved.

- **J09-E12** now matches the fourteen groups in the runner. Check the rail,
  keyboard jumps and memory editor feedback with
  [the Settings UI suite](../../tests/test_settings_polish.py).
- **J03-E11** one-tap capture, the optional Recording preference, review and
  permission retry are exercised with real synthetic microphone input by
  [recording UI](../../tests/test_recording_ui.py) and
  [permission recovery](../../tests/test_recording_permission.py).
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
