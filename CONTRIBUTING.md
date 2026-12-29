# Contributing

Thanks for looking. Troubadour is small and opinionated; these notes keep
changes easy to review.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
./scripts/build_sandbox_image.sh      # only needed for tests that want a real sandbox
python3 tests/run_all.py              # every suite, isolated, about ten minutes
python3 tests/desktop/test_attended_x11.py  # attended X11 node suite (needs Xvfb and Tk)
```

A single suite: `python3 tests/test_feed_onboarding.py`. Suites print one
`PASS`/`FAIL`/`SKIP` line per check and exit non-zero on a failure.

## Conventions

- **Tests prove behaviour.** A bug fix lands with a regression test that was red
  before the fix; a new route or rule lands with a test of its contract.
- **User journeys.** When changing a user-facing flow, check the
  [journey coverage backlog](docs/journeys/README.md#journey-coverage-backlog).
  Link its acceptance criteria to existing edges or extend the map where a
  transition is missing. Install the local Git hooks with
  `./scripts/install-hooks.sh` so file-size, JS syntax, documentation,
  secret-scan, and Playwright journey checks run before each commit.
  The commit-msg hook checks the first subject against the same types
  as PR evidence. Use `fix(chat): restore focus` or `feat(api)!: replace endpoint`.
  Git-generated `Merge ...`, `Revert "..."`, `fixup! ...`, `squash! ...` and
  `amend! ...` subjects are allowed.
  Run the installer again to check existing wrappers. If a custom hook
  differs, retain it and invoke the matching tracked check from that hook.
  Linked worktrees share hooks and must contain the checker. Local checks
  cannot enforce protection on the remote.
- **UI changes are looked at.** Run the page at 1280 px and 375 px, light and
  dark, and look at the result. Screenshots are never committed (`shots/` is
  ignored).
- **Stylesheets take their values from `web/css/tokens.css`.** Outside that file
  a color (hex, rgb/hsl/hwb, lab/lch/oklab/oklch/color(), or named), radius, font size,
  line-height, padding, margin, gap or box-shadow is a `var(--…)`.
  Snap a size to the nearest step; add a step to tokens.css only when the design
  needs one. `scripts/check_css_tokens.py` (run by `tests/test_css_tokens.py`)
  fails on a raw value; a line that truly needs one says why with
  `/* token-exempt: <reason> */`.
- **Files stay under 1000 lines**, tests included. Split along a real seam.
- **No new dependency without a reason** stated in the pull request.
- **Configuration comes from the environment** (`server/config.py`), never from
  a hard-coded path or host. Real values never go in the repository; `.env.example`
  is the template.
- **A limit needs evidence, and the default is no limit.** A limit is any cap,
  quota, timeout, retry ceiling, backoff, auto-disable, truncation, page size,
  concurrency bound, size ceiling or "give up after N". Do not add or tighten one
  unless you can name what requires it: an explicit requirement in the issue,
  documented intended behaviour, or a verified technical dependency (a named API
  or protocol bound, a security boundary), and you have checked the number against
  the real workload. "To be safe", "to avoid a runaway", "a sensible default" and
  a number you picked are not evidence. Concretely:
  - Write the evidence in the pull request (`Limits` section) and as a row in the
    [limit ledger](docs/generation-caps.md#limit-ledger). `scripts/check_docs.py`
    fails a limit-like setting with no row.
  - Prefer **no limit by default**: an operator who has a real constraint on their
    host opts in through `server/config.py` / `.env.example` (0, empty or -1 =
    unlimited).
  - **Never drop work to enforce a limit.** Keep completed work, resume from where
    it stopped, and make paginated reads able to reach the whole input.
  - A guard that stops a loop must be about **progress or cancellation**, not a
    count: only the user's Stop ends a turn.
  - Fail loudly and say which limit fired and how to change it; never truncate
    silently.
  - Do not "fix" an arbitrary number by replacing it with a bigger one.
- **Replace, do not accumulate.** When a path is superseded, remove the old
  path, its flag and its tests.
- **Documentation is part of the definition of done.** Every change must review
  its impact on canonical documentation. Changes to features, behaviour, UI,
  workflows, configuration, APIs, agent tools, skills, permissions, installation
  or architecture must update all affected documentation in the same change,
  including examples, reference material and user journeys where applicable.
  Remove obsolete guidance when replacing functionality. Keep user-facing
  documentation accurate for the version being shipped; the built-in
  documentation skill must consume the same canonical source, not a duplicate.
  Contributors (human or agent) must verify documentation against implemented
  behaviour and identify updated documentation in the pull request, or explicitly
  justify why no documentation changes are applicable. Reviewers must reject
  changes with missing, stale or inaccurate documentation; documentation work
  must not be deferred to a separate follow-up as a substitute for completion.
  The `docs` check (`python3 scripts/check_docs.py`) enforces the parts a machine
  can: links and `#anchors` resolve, repository paths named in docs exist, the
  built-in docs skill's files exist, `.env.example` documents every
  `TROUBADOUR_*` setting the runtime reads (and only those) at its source
  default, and the journey maps are well-formed. A new setting goes in
  `.env.example` in the same change.
  On pull requests, `scripts/doc_impact.py` compares the branch to its merge
  base. Its `SURFACES` table maps source paths to documentation. For example,
  web changes need the README or a journey map, server API changes need the
  README or architecture guide, and workflow changes need contributor, setup,
  security or Android testing guidance. Deleting a guide does not count as
  updating one. When any affected area needs no documentation, add a visible
  line to the PR body explaining every exception, for example

  > Documentation: N/A — The refactor preserves the existing API and behavior.

  Put the line outside quotes, comments and code blocks. After editing the
  body, rerun the check on the current commit. This rationale cannot waive
  broken links, configuration drift or invalid journeys. Reviewers verify the
  explanation and whether the changed sections actually cover the work.
- **Changelog.** Add a short entry under *Unreleased* in `CHANGELOG.md`, with the
  SemVer class (pre-1.0: a new capability or contract is a minor bump, a fix a
  patch).

## PR evidence

Keep the fenced `pr-evidence` JSON in the pull request template. Link each
issue in the prose, for example **Refs #182**. Use **Fixes** only when the
change completes the ticket. For multiple issues, provide a list of the
addressed criterion IDs for each number, for example
`"issues": {"182": ["AC-1", "AC-2"], "49": ["AC-3"]}`. Use the published IDs
when available. For an unnumbered checklist use the issue number and item
position, such as `182:1`, and name the item in the summary.

Leave `maintenance` null for linked changes. A narrow maintenance update of
type chore, ci, build, style, docs or test may use an empty issues object
with a specific explanation in `maintenance`. This also applies to dependency
bot updates. Existing PRs need the block when checked against this workflow.

Describe scope and deviations, actual test command and result, regression
before and after, journey IDs, documentation changes, security impact,
dependencies, migration or rollback, known limitations and any new limits.
Use **none** for absent dependencies or limits. Explain inapplicable checks
with **N/A** followed by a reason. Keep credentials and private data out.
The structural check cannot prove the issues exist, that evidence is true,
or that approvals are current. Review these against the current head. Because
the job runs the PR's own checker, a change to `scripts/check_pr_evidence.py`
or the workflow is itself a review item.

Reproduce locally from a saved Markdown body:

```sh
python3 -I scripts/check_pr_evidence.py --body body.md --title 'ci: validate PR evidence'
python3 tests/test_pr_evidence.py
```

The checked-in main ruleset requests stale review dismissal on push and lists
`PR evidence` among its required checks. The repository owner applies live
protection separately (`scripts/protect_main.sh`); merging this workflow does
not change live required checks or approval counts.

## Continuous integration

Every pull request runs these checks (see `.github/workflows/`). A dated inventory of workflows, protection and gaps is in [docs/ci-review-audit.md](docs/ci-review-audit.md). The required ones are listed in
`.github/rulesets/main.json`:

| Check | What it does | Run it locally |
|---|---|---|
| `lint` | ruff for syntax errors and undefined names, `compileall`, `node --check` on `web/*.js` | `ruff check --select E9,F server agentcore sandboxctl scripts tests` |
| `docs` | links, named paths, the docs skill's files, `.env.example` against the settings the runtime reads, journey graphs | `python3 scripts/check_docs.py` |
| `tests (no browser)` | every suite that needs no Chromium | `python3 tests/run_all.py --fast` |
| `tests (browser)` | the pixel and journey suites in headless Chromium | `python3 tests/run_all.py --browser` |
| `tests (desktop X11)` | attended X11 and Wayland portal suites and Tk panel checks under Xvfb | `python3 tests/desktop/test_attended_x11.py`, `python3 tests/desktop/test_wayland.py` and `xvfb-run -a python3 tests/desktop/test_node_panel.py` (needs Xvfb, xauth, Tk, GI/GStreamer bindings and `requirements-dev.txt`) |
| `Sandbox image build` | builds the real sandbox image when CI, dependency manifests or its script context change; also builds if no comparison base is available | `docker build -t sandbox-ci -f scripts/Dockerfile.sandbox scripts/` |
| `CI ok` | one status that is green only when all six jobs above are | |
| `CI no new failures` | fails if the sandbox image check fails or if tests have new failures relative to main (below) | `python3 scripts/ci_gate.py .github/ci-baseline.json --fast OUT/results.json` |
| `secrets` | gitleaks over the whole history (allowlist: `.gitleaks.toml`) | `gitleaks git .` |
| `dependencies` | `pip-audit` on the pinned `requirements.txt`; also runs weekly | `pip-audit -r requirements.txt --no-deps --ignore-vuln GHSA-rr9w-vmjp-9cg9` |
| `static analysis` | bandit at medium and above | `bandit -r server agentcore sandboxctl scripts -ll` |
| `dependency review` | a PR that adds a vulnerable dependency fails | |
| `Analyze (...)` | CodeQL for Python and JavaScript | |
| `conventional title` | the PR title is `type(scope): summary` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `security`, `build`, `style`, `revert`) -- and only the title, re-read over REST, so no commit can satisfy it | `python3 scripts/pr_title.py` composes one from the branch; see [Pull request titles](#pull-request-titles) |
| `PR evidence` | a single machine-readable block with linked issues and evidence, checked on edits and pushes | |

Both test jobs publish `evidence-<kind>-<sha>-<run attempt>` on success
and failure. The SHA identifies the tested checkout (the merge commit on
a pull request). Download `evidence.json` for per-suite exit codes and
counts from every attempt. A recovered failure is `flaky`. A timeout
or silent zero exit is `inconclusive`, a skip-only suite is `not-run`,
and partial skips retain their count. Logs and individual failure text
stay out of this file. To reproduce, run `python3 tests/run_all.py --fast
/tmp/run-fast` or use `--browser`. Local evidence describes HEAD, so
use a clean checkout for comparison. Outside Git the SHA is null.
The regression gate still reads `results.json` and verifies the SHA,
exact suite membership for each job, exit status, nonnegative counts and
failure names. Focused local runs still work but cannot stand in for a
complete CI group.

**Main is always releasable (#506).** Every suite and Bandit finding is clean on main, so a merge
never adds to a list of known breakage. `.github/ci-baseline.json` is empty and stays empty:
`CI no new failures` (`scripts/ci_gate.py`) reads the copy on the base branch, so a pull request
cannot widen it, and with nothing listed any failing suite or finding fails the job. If the base
copy is missing, the job exits 2. Restore the file on the base branch before retrying.
`.github/rulesets/main.json` also requires `CI ok` and `static analysis`, which cover the desktop
suites the comparison does not read. `CI no new failures` can be dropped once the applied
protection no longer names it; removing the job first would block every merge.
There is no quarantine waiver on main. A suite that passes only after a CI retry is reported as
flaky and the main-push quarantine job files or updates one expiring tracking issue for it; the
suite is not waived. When a suite fails for a reason that cannot be fixed at once, track it in an
issue; a release past it needs a dated entry in the known-failures list described below.
The release gate never reads the baseline: it publishes when the `CI` and `Security` runs for the
tagged commit concluded `success` and every push job inside them reported, or when a current
known-failures entry covers the jobs that reported `failure`.

**Release commit walk.** When a release pull request merges, `main` receives a
`chore(release): prepare X.Y.Z` commit. The signed-tag gate in troubadour-ops
requires a `workflow_dispatch` Android walk on that exact commit, and a push run
skips the emulator because the release commit changes no Android path.
`.github/workflows/release-walk.yml` runs `scripts/release_walk.py` on pushes to
`main` and dispatches `android.yml` with `workflow_dispatch` while `main` still
points at that release commit. It publishes nothing; the release cadence in
troubadour-ops waits for the walk before dispatching signing.

**What must be green to publish.** A `v*` tag is published only after `scripts/release_ci_gate.py`
says the tagged commit may be released. It reads the workflow runs of that exact SHA - never a
branch head, never a later commit, and it refuses a tag whose commit id it was not given whole -
and requires each workflow named in `REQUIRED_WORKFLOWS` in `.github/workflows/release.yml`
(`CI` and `Security`: lint, docs, the suites, the merge gate, the secret scan, pip-audit and
Bandit) to have concluded `success` there, and every push job inside them to have reported -
a run that concluded `success` but skipped or never reported a push job still refuses, and
the one path that lifts a job that reported `failure` is the committed known-failures list
described below. A run that is missing, queued, in progress, cancelled
or skipped blocks as surely as a failed one, and the log names every blocker down to the job
inside the run.

The conclusion of a whole workflow is not enough on its own, because a job can stop running
without turning the run red: `if: github.event_name != 'push'` on `static analysis` would leave
`Security` concluding `success` with Bandit never executed, and no known-failures entry could
record it. So inside a run that concluded `success` the gate also reads that workflow's own file
in `.github/workflows/` and requires every job it runs on a push to have reported - a job whose
own `if:` keeps it off a push is not expected, because a tag commit has none (Security's
`dependency review` is exactly that, and GitHub reports it `skipped`); the reading is of the
comparison, not of the word, so `if: github.event_name != 'pull_request'` still counts as a job
that runs on a push and stays expected. A job that was skipped or never reported refuses,
naming the job and the run: a job that never reported is a blocker of the commit - start the run
or re-run it. On a failed run, a skipped job may depend on a failed
prerequisite. Fix that failure first. On a successful run, investigate
the push conditions on the skipped job and fix the workflow on main.
A workflow file the lookup cannot resolve - missing, or named with quotes
the API does not echo - refuses the run it was asked about rather than passing it over: the check
is the one place an unreadable input used to become a note nobody had to act on. The expectation
comes from the workflow file itself, so there is no second list to drift from the workflows it
describes.

The release gate checks the full `CI` and `Security` workflow conclusions
on the tagged commit. This is the scope of #76. Merge rules also require
CodeQL analysis and the Android emulator journey. Both report on pushes
to main, but those conclusions do not block publication. The Android one
can be green without walking anything, because it skips commits that change
no Android path. So the tag's own `Android journey on the tagged commit`
job walks J13 on the gated commit whatever changed, and publication needs
it to succeed (#504). No known-failures entry can lift it. If it fails on
a flake, rerun the failed jobs of the tag's *Release* run. Pull-request-only
checks such as conventional titles and dependency review have no push result.
Changing one list is a decision about the other: a new workflow that must be
green before a release goes into `REQUIRED_WORKFLOWS` in `.github/workflows/release.yml`, and the
release dry run then refuses a name no workflow in `.github/workflows` defines - and one that
more than one workflow file claims at once, because the gate identifies a required workflow by
its display name and a green run of one file could otherwise stand for the red run of the
other.

Two things are waited for, and each has its own bound, because they are different waits. A run
that is going may take as long as CI takes, so it is waited for up to `--wait-minutes` (measured
against CI's measured 3-8 minutes on main, median 3.0 over the 50 most recent completed runs); a workflow that has reported *nothing* for the commit is a
matter of seconds or nothing, so it is waited for up to `--missing-run-minutes` and then refused
as never having run. Both print every read - what is still unfinished, what is left of the wait,
and the flag and environment variable that move the bound - so a release job that waits shows
progress instead of looking hung, and both refuse with the bound that fired named in the message
and in the job summary. A defect of the gate's own inputs - a workflow file the lookup cannot
resolve, a required name two files claim, a waiver that matches nothing, or an API read that
answers `401`, a bare `403`, `404` or `422` for the repository and commit the workflow itself named - refuses
at once beside the unfinished rows rather than being waited out: it is a settled fact no re-read of the same
commit changes, and holding a release job (a fast-tracked security patch included) for an hour
on a refusal no re-run clears serves nobody. A row the gate stopped reading before it had an answer for - unfinished
runs beside a refusal the other rows already settled - is printed marked `(not waited on: ...)`,
so the audit text never claims a verdict the gate had no time to establish: `never started` is a
thing the gate observed, `not waited on` is the absence of that observation. A read GitHub turns away because the token is being rate limited is
waited out too: GitHub answers a rate limit with `403 or 429` plus `retry-after` or
`x-ratelimit-remaining: 0`, so the header decides what is transient and the gate holds off for as
long as GitHub asked. Only what cannot fix itself - `401`, `404`, `422`, and a `403` carrying no
rate-limit header and saying nothing about a rate limit - refuses at once, and each names its own
cause: a `401` and a bare `403` say to check the token, a `404` says the repository or commit is
not there and a `422` says GitHub refused the request as malformed. A busy API is never reported
to whoever is releasing as a token bug, and a typo'd `--repo` never sends them to audit one. The
routing follows the cause. A bare `403` takes the same gate-defect route
as `401`, `404` and `422`. Correct the inputs or credentials. A rate-limited
response or a server error can clear on retry.
If the whole run was cancelled or timed out, re-run it before deciding
whether an entry has expired, even if one job already reported failure.
The API root itself (`--api-base`, `$GITHUB_API_URL`) is checked before the runner's token is
attached to it and again at every redirect: https only, or plain http to a loopback host.

**When a release is refused.** The refusal names each blocking check and then says what to do,
because the next step is not inferable from the workflow: a tag push is the only event that runs
the `GitHub release` job, so re-running the *Release* workflow from the Actions tab selects the
dry run and publishes nothing. Get the named check to pass for that commit - `gh run rerun <run id>`
re-runs the run that failed or was cancelled and keeps its run id, and `gh workflow run
<the workflow file that blocker names> --ref vX.Y.Z` starts one for a commit that has none (the
blocker names the file, because `Security` is as likely as `CI` to be the workflow that never
ran) - then re-run the release job itself with `gh run rerun <the tag push's run id>`. Note that
`CI` and `Security` both run with `cancel-in-progress: true`, and the group is per ref, not per
branch: a *later* push to `main` lands in the group `main`'s head holds and cancels the run of
the commit you are releasing while it is still going; that concludes `cancelled`, which blocks,
and no entry in the known-failures list can lift it. Re-run the cancelled run for the tagged
commit (the gate takes the new conclusion of the same run) and re-run the release job - but check
first that no `CI`/`Security` run for `main`'s head is still in flight, or wait for it: a re-run
re-enters the group and cancels whatever it finds there, which for a run started on a push to
`main` is the run the *next* release will be gated on. `gh workflow run <file> --ref vX.Y.Z` is
the safe command while `main` is busy: its run lands in `ci-CI-refs/tags/vX.Y.Z`, a group of its
own.

One refusal no command clears, and it is the case that motivated the gate: the tagged commit is
genuinely red - a suite fails on the code the tag points at. `gh run rerun` of that run re-runs
the same code and fails again, and a commit cannot be repaired in place: the tag names a commit,
not a branch. The release is abandoned, not recovered. Fix the code on `main`, then cut the next
version by the normal recipe above - bump `pyproject.toml`, rename *Unreleased* in
`CHANGELOG.md` to the new version, merge, push the new tag - which moves the version bump and the
changelog section onto the tag that can actually publish. The refused tag stays unpublished;
nothing about the abandoned release needs undoing beyond that.

Exit 2 means the gate could not judge the commit. Look for **bad input**
under **Release gate input** for a configuration error, or **the gate failed**
under **Release gate failure** for an internal error. Correct the named input
or the gate itself before retrying. Neither result permits publication.

Not every refusal is a refusal of reality. In the job summary, read the `- **blocked**` rows
after `Refused:` - the rows above them can read `- ok`, `- accepted`, `- waived` or
`- unfinished`, and those are not refusals - a row carrying `(not waited on ...)` was never read
to an answer - and triaging from the first row sends you to the one row that says the commit
is fine. A `- **blocked**` row naming a job or a run describes the commit; a `- **blocked**` row
naming the gate's own inputs -
"holds no file naming it", "no job names could be read", "listed no workflows at all", an
entry that matches nothing because the check has gone green (the tag's own
copy of the list still carries it, so re-running the job cannot remove it - remove the entry on
`main` and cut a new tag; an entry whose job reported `timed_out`, `cancelled` or
`action_required` is *not* this class - its row names the state and routes to the re-run), or a
job reported `skipped` inside a successful run - is a gate defect, and the known-failures list cannot lift it, because it
lifts only a reported `failure`. A rate limit or 5xx that outlasted `--wait-minutes` is *not* in
this class: it is a blocker of the run, and re-running is the fix that transient answer needs. A re-run does not fix a gate defect
either: a tag push runs the `release.yml` committed to the tag, so `gh run rerun` of the tag
push's release job re-runs the *tag's own* copy of the workflow, the gate and every bound, and a
fix merged to `main` changes nothing for a tag already pushed. The route for a gate defect, then,
is revert and re-tag - merge a revert of the offending change to `main`, bump the version in
`pyproject.toml` and `CHANGELOG.md`, cut a new tag - which is the emergency path for a
fast-tracked security patch between the weekly releases #76 records. The same rule bites in the
other direction, and it is the half an operator needs in a hurry: the gate is not retroactive,
because the workflow file runs from the tagged commit. Never re-push a `v*` tag that points at a
commit older than this gate - that tag's older *Release* job publishes ungated, straight into the
updater's latest-stable (#43) - and cut fast-tracked security patches only from a `main` commit
that already carries the gate.

The knobs are `RELEASE_REQUIRED_WORKFLOWS`, `RELEASE_KNOWN_FAILURES`, `RELEASE_GATE_WAIT_MINUTES`,
`RELEASE_GATE_INTERVAL_SECONDS` and `RELEASE_GATE_MISSING_RUN_MINUTES`, each the default of the
flag of the same name; a value that is not a number, a negative bound, a zero interval while a
wait is configured, or a `--wait-minutes` above 300 - which cannot fit inside GitHub's 6-hour
job limit for the gate job itself, which still has to hold the wait plus the checkout and
the report that bracket it - is bad input
(exit 2) rather than a quiet change of behaviour. All five are read from the `release.yml` the
tag carries, so none of them - and no flag either - can be changed for a tag already pushed:
raising a bound means a commit on `main` and a new tag. The bounds and
their evidence are in [`docs/generation-caps.md`](docs/generation-caps.md).

The only way past the gate is `.github/release-known-failures.json`: one entry per accepted
failing check, and every entry carries all six keys - `suites` (the list of exact failed test filenames, including `.py`), `check` (the job name exactly as its
workflow reports it), `workflow` (the workflow that job belongs to), `reason` (why the failure is
accepted), `expires` (the last day it is accepted, as `YYYY-MM-DD`, at most 14 days ahead) and
`issue` (the issue or pull request that carries that decision, as `#123` or a
`https://github.com/OWNER/REPO/issues|pull/N` link - not free text, and not plain http, which is
printed into the release job's summary as though it were the decision; at release time the gate
scopes the link to the repository it is releasing, so a link to some other repository is a
well-formed entry and nothing more, and the `--lint-known-failures` dry run has no repository to
scope to and says that links are shape-checked only there). The `lint` job reads the list on
every run, so once an entry's last day (UTC) has passed, CI and the release gate both refuse it:
fix the failure, or have a new decision reviewed. All six are required,
because an entry without `workflow` would waive that job name in *every* required workflow at
once: a wildcard smuggled in through a missing key, in the one mechanism the rule demands be
explicit. It lifts a job that reported `failure` and nothing else - an unfinished, cancelled,
skipped or unreported run always blocks - a wildcard is never accepted, and every use of an entry
is printed in the release job's summary as one line: the gate collapses the whitespace of a
`reason` before it prints it, so one entry cannot reflow or truncate the audit line a human reads
at release time, and the rows it writes to the job summary are markdown-escaped, so a `reason`
carrying a link or a heading of its own cannot render in the audit row as a decision the gate
never made (the log and the `::warning::` annotations stay verbatim).

Only `CI` jobs `tests (no browser)` and `tests (browser)` can have entries.
The gate uses `gh run download` for the selected run, commit and attempt.
It checks the full inventory against the checkout. Name every failing suite,
including failures that passed on retry. A missing report, extra waiver,
skipped check, timeout or failure outside the test step blocks publication.
A failure of `CI ok` or `CI no new failures` can follow a verified suite
waiver only when the aggregate comparison alone failed. The latter job
must first validate both test reports and pass its separate Bandit check.
Security checks cannot be waived.
The release notes list each accepted suite, reason, issue and last valid day.

The file is read from the tagged commit, so a tag cannot borrow an allowance added after it, and
the release dry run (`python3 scripts/release_ci_gate.py --lint-known-failures`) refuses a
malformed list on the pull request that would have needed it - with the same exit status the gate
itself gives the same defect (`2`, bad input), because the exit status is the only
machine-readable signal that step has. Keep it empty: an entry is a decision to ship something
known to be broken, and it must be removed as soon as the check goes green. An entry that matches
nothing now *refuses* the release like any other blocker, naming the entry - and the refusal
distinguishes why: an entry whose check has gone green has expired, and the row says to remove it
on `main` and cut a new tag; an entry whose job reported a bad state no waiver can lift
(`timed_out`, `cancelled` or `action_required`) is not expired at all - the row names the state
it reported and routes to the re-run, because `gh run rerun <run id>` reports `failure`, which an
entry lifts, or `success`, which retires it. And the committed file has to describe the commit
being published. What the gate cannot do is prove a human made the decision - it checks the shape of an
entry, not who wrote it - so the ruleset enforces the review instead:
`.github/rulesets/main.json` sets `required_approving_review_count: 1`, so an entry
cannot reach `main` without an approving review once `scripts/protect_main.sh` has
applied the ruleset. `require_code_owner_review` stays false deliberately:
`.github/CODEOWNERS` names the same account that authors agent pull requests, and
GitHub does not let an author approve their own pull request, so that flag would
block every merge rather than enforce review of this file. That
is why the one class of entry that must never ride on a convention is refused outright: `secrets`,
`dependencies`, `static analysis` and `dependency review` are non-waivable (`NON_WAIVABLE` in
`scripts/release_gate_list.py`), because a failed job there means a leaked secret or a
known-vulnerable dependency, and no acceptance turns that into something shippable - both the
gate and the `--lint-known-failures` dry run refuse an entry naming one as bad input, on the pull
request that would have needed it. Once the ruleset is applied, the human-decision property of the remaining entries rests on that enforced
approving review, not on convention. A path that
is named and is not there is bad input too, rather than an empty list: the documented opt-out is
`--known-failures ""`, and the run prints which list it read. Nothing in the release path uses
`continue-on-error`, and `tests/test_release_ci_gate.py` is the executable statement of all of
this.

The `release waiver review` check compares the pull request author with the
GitHub author of the last base-branch commit that touched
`.github/release-known-failures.json`. Any edit to the file, including only its
explanation, fails when those authors match or when the previous commit cannot
be attributed. Duplicate events for the same pull request and head commit
queue without cancelling the running check. GitHub allows up to 100 pending
runs per group. The workflow checks out the pull request head through
`refs/pull/<number>/head` with full history so fork pull requests and deleted
head branches still have the commits the check needs, and it runs the policy
script from the base revision once that revision contains it. If the last
base-branch commit that touched the file is unattributed or belongs to a
deleted account, the check fails closed and blocks all edits to the file; a
maintainer must restore attribution or use the repository-admin route to
update the file, recording the recovery reason in the pull request. The check
becomes a merge requirement when the maintainer applies the updated ruleset;
it does not change the review count for other PRs. Duplicate events for the
same pull request and head commit queue instead of cancelling the in-flight
or pending review checks. The group uses GitHub Actions' `queue: max` rather
than cancellation; GitHub can still cancel new runs if its queue fills.

Five files, along the seam between asking and deciding: `scripts/release_gate_api.py` is the half
that talks to GitHub (paging, what a rate limit means, and the check that the runner's token is
only ever sent to an https root it was allowed to be sent to), `scripts/release_ci_gate.py` is the
rule and the waits, `scripts/release_gate_report.py` is the half that says what was found (the
recovery tails, the log labels and the job summary the verdict is written to),
`scripts/release_gate_jobs.py` reads the required workflow's own
file in `.github/workflows/` and derives the job list the coverage check asks about, and
`scripts/release_gate_list.py` reads and validates the known-failures list - the one input the
refusal can be lifted by - so its rules sit with the file, not inside the deciding half. Each
half is re-exported by `release_ci_gate.py`, so the workflow, the tests and the ledger name one
module for the gate. The test harness - the stand-in API and the two ways to run
the gate against it - is `tests/_releasegate_kit.py`, which `run_all.py` does not collect because
of its leading underscore.

### Pull request titles

The title is the squash-merge commit message on main, so it is what the changelog and the
SemVer class are built from. The house shape is `type(scope): summary (#issue)`: a release type
the check accepts, the area the change touches (`nodes`, `notify`, `cards`, `broker`, ...), a
lower-case summary of the change, and the issue it resolves named at the end --
`fix(notify): let a completed direct reply actually reach you (#70) (#121)`.

`conventional title` can only be satisfied by the title itself. The action re-fetches the pull
request over REST and validates `pull_request.title` and nothing else, so no commit, no workflow
step and no file in this repository can make a wrong title pass. That matters most for a pull
request **opened from an issue**, which otherwise inherits the issue's title: issue titles are
written as stories ("node.exec ignores the timeout you pass: any remote command over ~30s always
fails") and a story carries no release type, so the check is red at `opened`, before anyone can
react, and red again on `edited`.

So compose the title where the pull request is created:

```sh
TITLE=$(python3 scripts/pr_title.py --issue 70)     # --json also says why each part was chosen
gh pr create --title "$TITLE" --body-file description.md
```

`scripts/pr_title.py` reads the change, never the issue's prose: the release type comes from the
dominant `fix`/`feat` commit among the branch's own conventional subjects (or, when none of them
is conventional, from the changelog class of the changed paths: `chore` for dependency pins, `ci`
for `.github/`, `docs`, `test`, `feat` for a new product file, `fix` otherwise), the scope from the
commit or from the scopes this repository's own titles have already used for the paths the change
touches -- and left out rather than invented when nobody has named that area, because
`requireScope` is false -- and the summary from the chosen commit's subject. `(#issue)` comes from
`--issue`, or from a branch named `issue-298`, `fix/70-reply-notify` or `vesper/101-card-preflight`.

It composes only what it can read. A branch whose commits say nothing usable (`wip`, `address
review`) exits 1 and names what is missing rather than inventing a title: pass the issue's words
with `--issue-title "..."` and the script supplies the type and scope that make them a title. If
even that is unavailable, say so in the report and ask for the title; do not open with the story.

If the pull request is already open, retitle it in the same step that publishes its description --
a description written after the title leaves the title alone, which is exactly how `#297` stayed
red while its description was republished:

```sh
python3 scripts/pr_title.py --set "$PR_NUMBER" --slug owner/repo    # gh, or REST with GH_TOKEN
```

`--set` checks the answer against what it asked for and fails with GitHub's own reason when the
write does not land, so the step fails instead of a merge blocking quietly later. Automation with
no write access to pull-request metadata cannot retitle anything either; it reports the title it
wanted (`--json`) and asks for it.

The check is not where this is fixed, and it is not to be relaxed: no `[WIP] ` titles, no
`ignoreLabels`, no `continue-on-error`, and no second repository-side title lint -- the check can
already fail, and a second one changes nothing (see [AGENTS.md](AGENTS.md)).

The `Android emulator journey (J13)` check (`.github/workflows/android.yml`) reports on every
pull request and push to `main`, and walks the journey only when one touches `android/`, `web/`,
`docs/spikes/openui/`,
`docs/journeys/J13-android-app.json`, `scripts/build_android.sh`, `scripts/android_stamp.py` or
the workflow itself. OpenUI changes add a WebView preview check after J13.
Other paths pass without a build. A tag release calls the same workflow and
always walks the journey. When selected, the job builds a
test-only APK (WebView debugging on, a throwaway signing key that is never uploaded), boots an
Android 14 emulator on the runner's KVM and walks every J13 edge with `android/qa/j13_check.py`.
A failed edge fails the check, and so does an edge the harness never reached because a segment
crashed; an edge the emulator cannot show is listed as not run with its reason, never counted as
a pass. The job summary has one row per edge, and the `j13-emulator` artifact holds
`verdicts.json` and the screenshots. `android/qa/README.md` has the local recipe.

CI reruns a failed suite once, alone (`RETRIES=1`), and says so loudly if it then passes:
timing-sensitive suites on a shared runner are the reason, and a suite listed under
"passed only on retry" is a bug to fix, not a pass to ignore.

The browser suites measure text, so they expect Noto Sans (`fonts-noto-core` on Debian and
Ubuntu); with another default font a few line-count assertions will differ.

Dependabot opens weekly pull requests for Python pins and for the pinned GitHub Actions.
Actions are pinned to commit SHAs on purpose; let Dependabot move them.

Maintainers:

- `scripts/harden_repo.sh` (once, after the repository is public) turns on Dependabot alerts and
  security updates, private vulnerability reporting, secret scanning with push protection, and
  squash-only merges titled by the PR title. `DESCRIPTION=... TOPICS=a,b,c` set those too.
- `scripts/protect_main.sh` applies `.github/rulesets/main.json` (pull request required, the
  checks above required, no force pushes, linear history) to the default branch.
- A release: bump `version` in `pyproject.toml`, rename *Unreleased* in `CHANGELOG.md` to the new
  version and date (and start a fresh *Unreleased*), merge, then push an annotated tag:
  `git tag -a vX.Y.Z -m "Troubadour vX.Y.Z" && git push origin vX.Y.Z`. The *Release* workflow
  refuses a tag that disagrees with the manifest, has no changelog section, is not on main, or
  whose commit did not pass `CI` and `Security` (above; it waits while they run). If it refuses,
  make the named check pass for that commit (`gh run rerun <run id>`, or `gh workflow run
  ci.yml --ref vX.Y.Z` for a commit with no run - `gh workflow run` takes the workflow file's
  bare name, not a path, and both `CI` and `Security` declare `workflow_dispatch`, so the
  command works for either) and then re-run the tag push's
  release job - re-running the *Release* workflow from the Actions tab runs the dry run instead.
  Merge nothing to `main` while the tag's runs are still going if you can help it: both workflows
  cancel an in-progress run on the same branch, and a cancelled run blocks the release. Otherwise it
  builds the source archive, SBOM, provenance and `SHA256SUMS` (`scripts/release_artifacts.py`),
  verifies them, and publishes the GitHub release with that section as its notes and those files
  attached. Before creating it, the job re-reads the tag's remote target and requires it to be
  the commit the gate accepted (`gh release create --target` then pins the release to that SHA),
  so a tag force-pushed while the gate waited is refused rather than published.
  Before building, the job reads what GitHub already holds for the tag. Running it again
  on an intact public release changes nothing; a damaged one is refused. The steps for every
  failed or partial release are in [docs/release-recovery.md](docs/release-recovery.md).
  The archive build and Android build check the packaged `index.html` against
  the scripts and stylesheets actually included. Keep `settings-scheduled.js`
  before `settings.js` and include new web files in the release commit. To
  check an existing APK, run `python3 scripts/release_artifacts.py --check-apk FILE.apk`.
  The gated tag job also uses GitHub's signing identity to attest the checksum
  manifest. Only that job has `id-token: write` and `attestations: write`.
  The signed bundle is attached as `release.sigstore.json`. The draft stays
  unpublished if the downloaded manifest differs from the build, if signature
  verification fails, or if an asset fails its checksum. Signing the bundle
  can create a public attestation even when publication later fails.

  To check a release from this workflow, put its files in an empty directory.
  Set `TAG` to the expected tag and `COMMIT` to the independently verified
  full commit ID of that tag. Use a GitHub CLI with the
  [attestation verification options](https://cli.github.com/manual/gh_attestation_verify)
  below. Only use the files named in the verified manifest.

  ```sh
  gh attestation verify SHA256SUMS --bundle release.sigstore.json \
    --repo Daxiongmao87/troubadour \
    --signer-workflow Daxiongmao87/troubadour/.github/workflows/release.yml \
    --source-ref "refs/tags/${TAG:?}" --source-digest "${COMMIT:?}" &&
    sha256sum -c SHA256SUMS
  ```

  Both jobs build the desktop from the exact commit on Linux amd64.
  The container has no external network, published ports or mounted data.
  The probe checks the display, XFCE, noVNC and the VNC greeting using
  the existing sandbox manager readiness window. The desktop CycloneDX
  file lists installed Debian packages and records the image ID.
  This smoke check cannot establish full host or arm64 support.

  Only the gated job has `packages: write`. It checks the tag before
  pushing to `ghcr.io/<owner>/<repo>-sandbox`, pulls the registry digest to
  confirm the image ID, writes the pushed tag and digest into
  `$GITHUB_STEP_SUMMARY`, and probes anonymous pull readability (emitting a
  workflow warning if the package is still private). The signed checksums
  cover both the desktop inventory and `sandbox-amd64.txt`. After verifying
  the manifest and checksums above, pull the digest and pass it to the server
  (without setting `TROUBADOUR_SANDBOX_IMAGE` or retagging, the server keeps
  using the local `troubadour-sandbox:latest` image):

  ```sh
  docker pull "$(cat sandbox-amd64.txt)"
  TROUBADOUR_SANDBOX_IMAGE="$(cat sandbox-amd64.txt)" scripts/run.sh
  # Or retag as the default local image name:
  # docker tag "$(cat sandbox-amd64.txt)" troubadour-sandbox:latest
  ```

  A failed release can leave an image in the registry; the exact tag and
  digest appear in the job's step summary so an operator can remove an
  abandoned version via GitHub Packages settings or `gh api -X DELETE
  /users/<owner>/packages/container/<repo>-sandbox/versions/<version-id>`.
  Never infer a release from an image tag. Check [package access and visibility](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)
  before rollout. This job does not change package visibility. A package
  already present but unlinked to the repository can refuse the upload; set
  repository variable `TROUBADOUR_SKIP_DESKTOP_PUBLISH=true` to bypass
  registry publication and still ship signed server artifacts while the
  package link is fixed. The local source build remains available.

  The dry run skips signing and registry access. It does the same build and checksum verification
  on any pull request that changes the release
  path (`.github/actions/release-build/action.yml`, the gate or the accepted-failures list), or
  when run by hand from the Actions tab, and keeps the files as a workflow artifact; it also
  checks the gate's inputs - that every `REQUIRED_WORKFLOWS` name is a real workflow, resolved
  through the gate's own lookup (`--lint-required`) rather than a shell grep with its own quoting
  and extension rules, and that no two workflow files claim one required name, and that
  `.github/release-known-failures.json` is well-formed - and it
  publishes nothing and can write nothing.

  New tagged releases attach a checksummed `release-boot.txt` report from the read-only boot job; an incomplete asset inventory blocks publication.
  Both the dry run and the tag workflow boot the server archive twice with disposable storage
  (`scripts/release_smoke.py`), checking packaged assets, sign-in, session
  expiry and private-endpoint defaults. The tag workflow uses a read-only
  runner after the gate passes. The publisher checks that the archive has
  the same SHA-256 digest before publishing anything. The dry run also runs
  weekly on the default branch. Bounds are in `docs/generation-caps.md` and the regression
  record is [docs/release-gate-regressions.md](docs/release-gate-regressions.md).

- When a release is published, move its released section to a versioned file under
  `docs/changelog/` and leave the release heading with a link. Archive only after
  publication: the release workflow reads the tagged section from `CHANGELOG.md`.

## Security

Please do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).

## App icons

Edit the single path in `web/mark.svg`. The sign-in screen and sidebar use
it as a mask. With the browser test environment installed, run
`python3 scripts/build_mark.py` to regenerate the favicon, touch and manifest
images, Android foreground and notification vectors. Commit those outputs
together. Run `python3 tests/test_brand_mark.py` to check the shared shape,
sizes and cropping.
