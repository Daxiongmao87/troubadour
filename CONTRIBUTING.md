# Contributing

Thanks for looking. Troubadour is small and opinionated; these notes keep
changes easy to review.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
./scripts/build_sandbox_image.sh      # only needed for tests that want a real sandbox
python3 tests/run_all.py              # every suite, isolated, about ten minutes
```

A single suite: `python3 tests/test_feed_onboarding.py`. Suites print one
`PASS`/`FAIL`/`SKIP` line per check and exit non-zero on a failure.

## Conventions

- **Tests prove behaviour.** A bug fix lands with a regression test that was red
  before the fix; a new route or rule lands with a test of its contract.
- **User journeys.** When changing a user-facing flow, check the
  [journey coverage backlog](docs/journeys/README.md#journey-coverage-backlog).
  Link its acceptance criteria to existing edges or extend the map where a
  transition is missing. Install the local pre-commit hook with
  `./scripts/install-hooks.sh` so file-size, JS syntax, documentation,
  secret-scan, and Playwright journey checks run before each commit.
- **UI changes are looked at.** Run the page at 1280 px and 375 px, light and
  dark, and look at the result. Screenshots are never committed (`shots/` is
  ignored).
- **Stylesheets take their values from `web/css/tokens.css`.** Outside that file
  a color, radius, font size, padding, margin, gap or box-shadow is a `var(--…)`.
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

## Continuous integration

Every pull request runs these checks (see `.github/workflows/`). The required ones are listed in
`.github/rulesets/main.json`:

| Check | What it does | Run it locally |
|---|---|---|
| `lint` | ruff for syntax errors and undefined names, `compileall`, `node --check` on `web/*.js` | `ruff check --select E9,F server agentcore sandboxctl scripts tests` |
| `docs` | links, named paths, the docs skill's files, `.env.example` against the settings the runtime reads, journey graphs | `python3 scripts/check_docs.py` |
| `tests (no browser)` | every suite that needs no Chromium | `python3 tests/run_all.py --fast` |
| `tests (browser)` | the pixel and journey suites in headless Chromium | `python3 tests/run_all.py --browser` |
| `CI ok` | one status that is green only when the four above are | |
| `CI no new failures` | fails on any failure main does not already have (below) | `python3 scripts/ci_gate.py .github/ci-baseline.json --fast OUT/results.json` |
| `secrets` | gitleaks over the whole history (allowlist: `.gitleaks.toml`) | `gitleaks git .` |
| `dependencies` | `pip-audit` on the pinned `requirements.txt`; also runs weekly | `pip-audit -r requirements.txt --no-deps` |
| `static analysis` | bandit at medium and above | `bandit -r server agentcore sandboxctl scripts -ll` |
| `dependency review` | a PR that adds a vulnerable dependency fails | |
| `Analyze (...)` | CodeQL for Python and JavaScript | |
| `conventional title` | the PR title is `type(scope): summary` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `security`) -- and only the title, re-read over REST, so no commit can satisfy it | `python3 scripts/pr_title.py` composes one from the branch; see [Pull request titles](#pull-request-titles) |

**While main is red.** Main fails some suites and Bandit findings today (issue #77), so `CI ok`
and `static analysis` cannot be required yet. The rule meanwhile is that a pull request may not
add a failure: `CI no new failures` (`scripts/ci_gate.py`) compares each suite's FAIL names and
each Bandit finding (test id, file and code line, not line number) with
`.github/ci-baseline.json` as it stands on the base branch, so a pull request cannot widen it.
A suite main fails must also pass at least as many checks as it does on main, so a suite that
stops early cannot hide failures. A pull request that fixes a failure removes its entry; the
job prints what to remove. Once the file is empty, require `CI ok` and `static analysis` in
`.github/rulesets/main.json` and drop this job.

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
`docs/journeys/J13-android-app.json`, `scripts/build_android.sh`, `scripts/android_stamp.py` or
the workflow itself; otherwise it passes without building anything. It builds a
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
  whose commit did not pass CI (it waits while CI runs). Otherwise it builds the source archive,
  SBOM, provenance and `SHA256SUMS` (`scripts/release_artifacts.py`), verifies them, and
  publishes the GitHub release with that section as its notes and those files attached.
  Its dry run does the same build and verification on any pull request that changes the release
  path (`.github/actions/release-build/action.yml`), or when run by hand from the Actions tab,
  and keeps the files as a workflow artifact; it publishes nothing and can write nothing.

## Security

Please do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).
