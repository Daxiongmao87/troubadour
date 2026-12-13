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
  transition is missing. Install the local Git hooks with
  `./scripts/install-hooks.sh` so file-size, JS syntax, documentation,
  secret-scan, and Playwright journey checks run before each commit.
  The commit-msg hook checks the first subject against the same types
  as PR evidence. Use `fix(chat): restore focus` or `feat(api)!: replace endpoint`.
  Run the installer again to check existing wrappers. If a custom hook
  differs, retain it and invoke the matching tracked check from that hook.
  Linked worktrees share hooks and must contain the checker. Local checks
  cannot enforce protection on the remote.
- **UI changes are looked at.** Run the page at 1280 px and 375 px, light and
  dark, and look at the result. Screenshots are never committed (`shots/` is
  ignored).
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
or that approvals are current. Review these against the current head.

Reproduce locally from a saved Markdown body:

```sh
python3 -I scripts/check_pr_evidence.py --body body.md --title 'ci: validate PR evidence'
python3 tests/test_pr_evidence.py
```

The checked-in main ruleset requests stale review dismissal on push. The
repository owner applies live protection separately. Adding a workflow here
does not change required checks or approval counts.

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
| `conventional title` | the PR title is `type: summary` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `security`, `build`, `style`, `revert`) | |
| `PR evidence` | a single machine-readable block with linked issues and evidence, checked on edits and pushes | |

**While main is red.** Main fails some suites and Bandit findings today (issue #77), so `CI ok`
and `static analysis` cannot be required yet. The rule meanwhile is that a pull request may not
add a failure: `CI no new failures` (`scripts/ci_gate.py`) compares each suite's FAIL names and
each Bandit finding (test id, file and code line, not line number) with
`.github/ci-baseline.json` as it stands on the base branch, so a pull request cannot widen it.
A suite main fails must also pass at least as many checks as it does on main, so a suite that
stops early cannot hide failures. A pull request that fixes a failure removes its entry; the
job prints what to remove. Once the file is empty, require `CI ok` and `static analysis` in
`.github/rulesets/main.json` and drop this job.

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
