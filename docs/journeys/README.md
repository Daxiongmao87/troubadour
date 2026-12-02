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
- `tests/test_journeys_core.py` (J01–J04) and `tests/test_journeys_views.py`
  (J05–J12) hold one `@edge(...)` check per transition. Each drives real
  Chromium at **1280×800** and **375×812**, saves a screenshot to
  `shots/journeys/` (git-ignored) and records a verdict.
- `tests/journey_report.py` folds the recorded verdicts over these files and
  prints the matrix.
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

Edge coverage: every transition is attempted once, at the viewports its
check names. **Not claimed:** edge-pair coverage, input-space coverage
(pairwise/t-wise), screen-reader testing (no assistive-technology harness on
the test host; names are checked structurally), real-device touch.

## Run

```sh
rm -f shots/journeys/coverage.jsonl
python3 tests/test_journeys_core.py     # boots a private server + scripted LLM
python3 tests/test_journeys_views.py
python3 tests/journey_report.py         # the matrix, FAILs, NOT-RUNs
```

Both suites boot their own servers (temp DB, stubbed Docker, scripted LLM);
neither touches a running instance.
