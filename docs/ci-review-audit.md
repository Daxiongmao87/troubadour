# CI/CD and Review-O-Tron Infrastructure Audit (#180)

Dated snapshot measured 2026-12-15 against `origin/main` at `6a60f7c` and
the live GitHub API for `Daxiongmao87/troubadour`. Re-query before relying on
a live value later: branch protection and the workflow set move independently
of this document.

For current release-gate coverage of Docker, CodeQL and OpenUI, see
[release-ci-coverage.md](release-ci-coverage.md), which is checked against the
workflow files and `.github/rulesets/main.json` by a dedicated test.

## 1. GitHub Actions Workflows

Seven workflows exist in `.github/workflows/`:

| Workflow file | Workflow name | Triggers | Jobs (check names) | Notes |
| --- | --- | --- | --- | --- |
| `.github/workflows/ci.yml` | CI | `pull_request`, `push`, `workflow_dispatch` | `lint`, `docs`, `tests (no browser)`, `tests (browser)`, `tests (desktop X11)`, `CI ok`, `CI no new failures` | `CI no new failures` compares against `.github/ci-baseline.json` via `scripts/ci_gate.py`. `docs` runs `scripts/doc_impact.py` on pull requests. |
| `.github/workflows/android.yml` | Android | `pull_request`, `push`, `workflow_dispatch` | `Android emulator journey (J13)` | Runs end-to-end Android companion journey in an emulator. |
| `.github/workflows/security.yml` | Security | `pull_request`, `push`, `schedule`, `workflow_dispatch` | `secrets`, `dependencies`, `static analysis`, `dependency review` | `dependency review` runs on `pull_request` for public repos. |
| `.github/workflows/codeql.yml` | CodeQL | `pull_request`, `push`, `schedule`, `workflow_dispatch` | `Analyze (python)`, `Analyze (javascript-typescript)` | Runs when `!github.event.repository.private`. |
| `.github/workflows/pr-title.yml` | PR title | `pull_request` | `conventional title` | Validates `pull_request.title` via `amannn/action-semantic-pull-request`; complemented by `scripts/pr_title.py`. |
| `.github/workflows/release.yml` | Release | `push` (tags), `pull_request` (release paths), `workflow_dispatch` | `Release dry run`, `Release gate`, `GitHub release` | Dry run publishes nothing; `Release gate` verifies `CI` and `Security` passed on the exact tagged commit (`scripts/release_ci_gate.py`); `GitHub release` only runs after a successful gate on tag pushes. |
| `.github/workflows/openui.yml` | OpenUI | `pull_request`, `push` to main (path-filtered), `workflow_dispatch` | `OpenUI parser contract` | Runs the pinned OpenUI parser, replay and registry checks in `docs/spikes/openui`. |

## 2. Branch Protection & Rulesets (Declared vs. Live)

`scripts/protect_main.sh` and `.github/rulesets/main.json` declare a repository
ruleset (`protect main`), while live GitHub API state on `Daxiongmao87/troubadour`
currently uses classic branch protection with no active ruleset:

| Control | Declared in `.github/rulesets/main.json` | Live GitHub state (`main`) | Status |
| --- | --- | --- | --- |
| Repository ruleset (`GET /rulesets`) | `protect main` (`active`) | `[]` (none configured) | Gap — ruleset not applied |
| Required status checks | 10 checks (`CI no new failures`, `lint`, `docs`, `secrets`, `dependencies`, `dependency review`, `conventional title`, `Analyze (python)`, `Analyze (javascript-typescript)`, `Android emulator journey (J13)`) | 2 checks (`CI no new failures`, `Android emulator journey (J13)`) | Gap — 8 declared checks are currently advisory |
| Up-to-date branch before merge (`strict`) | `false` | `false` | Matches declaration; no merge queue |
| Required approving reviews | `0` (`REVIEWS=N` supported by `scripts/protect_main.sh`) | `0` | Gap for mandatory review enforcement |
| Dismiss stale reviews on push | `true` | `false` | Gap — approvals survive new commits |
| Required conversation resolution | `true` | `true` | Enforced |
| Enforce admins | n/a (ruleset bypass list empty) | `true` | Enforced |
| Linear history | `true` | `false` (`allow_merge_commit: true`, `allow_rebase_merge: true`, `allow_squash_merge: true`) | Gap — merge commits still permitted |
| Force pushes / deletions blocked | `true` / `true` | `allow_force_pushes: false`, `allow_deletions: false` | Enforced |
| Auto-merge / delete head branch | not specified | `allow_auto_merge: false`, `delete_branch_on_merge: false` | Manual merge required |

## 3. Local Git Hooks

Tracked hook tooling in `scripts/`:

- `scripts/install-hooks.sh` installs a `pre-commit` wrapper pointing to
  `scripts/pre-commit.sh` (worktree-safe via `git rev-parse --git-path`).
- `scripts/pre-commit.sh` enforces:
  1. File size ceiling (`<= 1000` lines via `tests/test_file_sizes.py`).
  2. Staged `web/*.js` syntax (`node --check`) and zero `.innerHTML =` assignments.
  3. Documentation integrity (`scripts/check_docs.py`: links, named paths,
     canonical docs files, `.env.example` config alignment, `docs/generation-caps.md`
     limit ledger, and journey maps).
  4. Secret scanning (`gitleaks protect --staged`) when `gitleaks` is installed.
  5. Playwright user-journey suites (`tests/test_journeys_core.py`,
     `tests/test_journeys_views.py`, `tests/test_journeys_backlog.py`, plus
     `tests/journey_report.py`) whenever runtime, UI, test, or journey files are staged.
- No `commit-msg` hook is tracked in this repository; conventional commit format
  is checked at the PR-title layer (`conventional title` workflow and
  `scripts/pr_title.py`), not on local commits.

## 4. Review-O-Tron Integration Points

Based on observed GitHub pull request and issue interactions on
`Daxiongmao87/troubadour`:

- **Deployment & auth model:** Operates as an installed GitHub App
  (`review-o-tron[bot]`), decoupled from the repository's GitHub Actions runners.
- **PR review surface:** Submits structured pull request reviews (`APPROVED`,
  `CHANGES_REQUESTED`, `COMMENTED`) with inline review threads keyed by
  severity and review scope labels (`domain:*`, `workflow:*`, `test:*`).
  The bot has been observed to re-review on new commits (`synchronize`) and on
  explicit `@review-o-tron review` mentions for unchanged heads; its queue is
  best-effort (it posted no review in this repository between 2026-12-14
  23:56Z and the measurement time).
- **Issue triage surface:** Applies priority/domain/workflow/test labels and
  decomposes large stories into INVEST sub-issues (`story: split`).
- **Enforcement boundary:** Because `required_approving_review_count` is `0` on
  `main` and no ruleset requires a Review-O-Tron status check, Review-O-Tron's
  `CHANGES_REQUESTED` verdict is currently enforced socially and via
  `required_conversation_resolution: true` (unresolved review threads block
  merge), not via a required approving review gate.

## 5. Gaps Against Desired Automated Lifecycle (Epic #49)

1. **Declared ruleset not active on `main`:** Eight of the ten checks in
   `.github/rulesets/main.json` (`lint`, `docs`, `secrets`, `dependencies`,
   `dependency review`, `conventional title`, and both CodeQL jobs) are not yet
   required by live branch protection; stale-review dismissal and linear history
   are also off live.
2. **No required approving review / code-owner gate:** `required_approving_review_count`
   is `0` and `require_code_owner_reviews` is `false`, so bot or maintainer
   approvals are not merge-blocking beyond unresolved review threads.
3. **PR evidence manifest and doc completeness remain gaps:** `scripts/doc_impact.py`
   now runs in the `docs` job on `pull_request`, requiring a documentation change or a
   justified `Documentation: N/A` line for mapped paths; it does not yet enforce a
   structured PR evidence manifest or broader code-to-doc completeness checks
   (the PR evidence manifest is tracked in #182; documentation completeness has no tracking issue yet).
4. **No local `commit-msg` hook:** Local commits are not checked against
   conventional commit syntax before push; only PR titles are checked in CI.
5. **Release gating and orchestration:** Tag publication now runs `Release gate`
   (`scripts/release_ci_gate.py`), which verifies CI and Security passed on the exact
   tagged commit and blocks publication otherwise; remaining release orchestration
   (automated release PR/versioning) is tracked separately (#185).
6. **Review-O-Tron audit gate enforcement:** Review-O-Tron runs as a GitHub App
   and posts reviews/threads, but is not yet bound as a required approval or
   required status check on `main` (tracked in #184).
