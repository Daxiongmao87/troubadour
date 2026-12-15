# CI/CD and Review-O-Tron Infrastructure Audit (#180)

Measured inventory and gap analysis of Troubadour's public CI/CD workflows,
branch protections, local hooks, and Review-O-Tron integration points (part of
epic #49). Every live enforcement fact below was queried directly against
`Daxiongmao87/troubadour` rather than inferred from committed specifications.

## 1. GitHub Actions Workflows

Six workflows exist in `.github/workflows/`:

| Workflow file | Workflow name | Triggers | Jobs (check names) | Notes |
| --- | --- | --- | --- | --- |
| `.github/workflows/ci.yml` | CI | `pull_request`, `push`, `workflow_dispatch` | `lint`, `docs`, `tests (no browser)`, `tests (browser)`, `CI ok`, `CI no new failures` | `CI no new failures` compares against `.github/ci-baseline.json` via `scripts/ci_gate.py`. |
| `.github/workflows/android.yml` | Android | `pull_request`, `push`, `workflow_dispatch` | `Android emulator journey (J13)` | Runs end-to-end Android companion journey in an emulator. |
| `.github/workflows/security.yml` | Security | `pull_request`, `push`, `schedule`, `workflow_dispatch` | `secrets`, `dependencies`, `static analysis`, `dependency review` | `dependency review` runs on `pull_request` for public repos. |
| `.github/workflows/codeql.yml` | CodeQL | `pull_request`, `push`, `schedule`, `workflow_dispatch` | `Analyze (python)`, `Analyze (javascript-typescript)` | Runs when `!github.event.repository.private`. |
| `.github/workflows/pr-title.yml` | PR title | `pull_request` | `conventional title` | Validates `pull_request.title` via `amannn/action-semantic-pull-request`; complemented by `scripts/pr_title.py`. |
| `.github/workflows/release.yml` | Release | `push` (tags), `pull_request`, `workflow_dispatch` | `Release dry run`, `GitHub release` | Dry-run runs on PR/dispatch; `GitHub release` runs on tag push. |

## 2. Branch Protection & Rulesets (Declared vs. Live)

`scripts/protect_main.sh` and `.github/rulesets/main.json` declare a repository
ruleset (`protect main`), while live GitHub API state on `Daxiongmao87/troubadour`
currently uses classic branch protection with no active ruleset:

| Control | Declared in `.github/rulesets/main.json` | Live GitHub state (`main`) | Status |
| --- | --- | --- | --- |
| Repository ruleset (`GET /rulesets`) | `protect main` (`active`) | `[]` (none configured) | Gap — ruleset not applied |
| Required status checks | 10 checks (`CI no new failures`, `lint`, `docs`, `secrets`, `dependencies`, `dependency review`, `conventional title`, `Analyze (python)`, `Analyze (javascript-typescript)`, `Android emulator journey (J13)`) | 2 checks (`CI no new failures`, `Android emulator journey (J13)`) | Gap — 8 declared checks are currently advisory |
| Up-to-date branch before merge (`strict`) | `false` | `false` | Matches declaration; no merge queue |
| Required approving reviews | `0` (`REVIEWS=1` supported by `scripts/protect_main.sh`) | `0` | Gap for mandatory review enforcement |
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
  Re-reviews automatically on new commits (`synchronize`) and on explicit
  `@review-o-tron review` mentions for unchanged heads.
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
3. **No PR evidence manifest or documentation-impact gate on PRs:** `scripts/check_docs.py`
   verifies link/path/config/limit integrity, but does not yet enforce structured
   PR evidence manifests or code-to-doc completeness checks on `pull_request`
   (tracked in sibling sub-issues #182, #183).
4. **No local `commit-msg` hook:** Local commits are not checked against
   conventional commit syntax before push; only PR titles are checked in CI.
5. **Release gating and orchestration:** `release.yml` runs a dry run on PRs and
   publishes on tag push, without automated release PR orchestration or a
   pre-publish check verifying CI/Security on the tagged commit (tracked in #76
   and #185).
6. **Review-O-Tron audit gate enforcement:** Review-O-Tron runs as a GitHub App
   and posts reviews/threads, but is not yet bound as a required approval or
   required status check on `main` (tracked in #184).
