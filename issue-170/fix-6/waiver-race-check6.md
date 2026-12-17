# Why `release waiver review` shows a red row on PR #564 that is not a failure

Cited by the review: run 50036442676 / job 154247173544,
https://github.com/Daxiongmao87/troubadour/actions/runs/50036442676/job/154247173544
Head `7141bec7069c6bac1a39cb02fafed4941d637b6c`, base `2323e7576779`, PR #564.
Records: `evidence/waiver-check-runs-check6.txt` (all read live, unauthenticated).

## 1. The cited job never ran, so nothing of this branch was executed in it

`GET /actions/jobs/154247173544` → `status=completed`, **`conclusion=cancelled`**,
`started_at 2026-12-17T10:55:28Z`, `completed_at 2026-12-17T10:55:29Z`, `steps: []`.
An empty `steps` list is what that endpoint returns when no step ran: the same call for
job 154247185425 below returns 5 populated steps. `actions/checkout` never ran, so the
repository was never even fetched, let alone `scripts/waiver_review.py`.

Two more runs of the same workflow on the same head sha finished after it:

| run | job | conclusion | window | steps ok |
|---|---|---|---|---|
| 50036442676 | 154247173544 | cancelled | 10:55:28 → 10:55:29 | 0/0 |
| 50036444553 | 154247185425 | success | 10:55:32 → 10:55:38 | 5/5 |
| 50050735312 | 154296195152 | success | 12:16:35 → 12:16:46 | 5/5 |

Job 154247185425 and 154296195152 both ran the workflow's only policy step,
`Check authorship and current owner approval`, and both passed. GitHub's own verdict for
the head is `mergeable: true`, `mergeable_state: clean` (`GET /pulls/564`), i.e. all
twelve required contexts of `.github/rulesets/main.json` are satisfied, and the newest
row of every check name on the head, `release waiver review` included, is `success`.

## 2. What cancelled it: the workflow's own concurrency group meeting two events 1 s apart

`.github/workflows/waiver-review.yml` on this branch:

```yaml
on:
  pull_request:
    types: [opened, synchronize, reopened, edited, ready_for_review]
  pull_request_review:
    types: [submitted, edited, dismissed]
concurrency:
  group: waiver-review-${{ github.event.pull_request.number }}-${{ github.event.pull_request.head.sha }}
  cancel-in-progress: true
```

The group names the PR number and the **head sha**, so every event that mentions the pull
request while its head is `7141bec` lands in one group, and `cancel-in-progress: true`
means the newest one wins.
[GitHub's concurrency docs](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency):
*"there can be at most one running job or workflow in a concurrency group at any time …
any existing `pending` job or workflow in the same concurrency group will be canceled and
the new queued job or workflow will take its place"*, and *"To also cancel any currently
running job or workflow in the same concurrency group, specify `cancel-in-progress: true`."*

Two `pull_request` events reached `7141bec` one second apart: the push that created it
(`updated_at 10:55:25`) and the pull-request body publish that Work-O-Tron did in the same
second (`GET /issues/564/comments` holds that round's comment at 10:55:25). No other reading
fits the table below: `opened` and `reopened` cannot fire twice on one push, and a
`pull_request_review` event cannot start `pr-title.yml`, which ran twice as well - only a
second `pull_request` event can, and the only `pull_request` types the two doubled workflows
share beyond `synchronize` are `edited` and `ready_for_review`, of which publishing the body
is the one that happened.

The per-workflow run list for the head is the control experiment
(`GET /actions/runs?head_sha=7141bec…`, 10 runs):

| workflow file | runs on this head | runs twice? | `edited` in `types`? | concurrency group |
|---|---|---|---|---|
| `.github/workflows/ci.yml` | 1 | no | no | `ci-<workflow>-<pr>` |
| `.github/workflows/security.yml` | 1 | no | no | `security-<workflow>-<pr>` |
| `.github/workflows/codeql.yml` | 1 | no | no | `codeql-<workflow>-<pr>` |
| `.github/workflows/android.yml` | 1 | no | no | `android-<pr>` |
| `.github/workflows/pr-title.yml` | 3 | **yes** | **yes** | none |
| `.github/workflows/waiver-review.yml` | 3 | **yes** | **yes** | `waiver-review-<pr>-<head sha>`, `cancel-in-progress: true` |

Only the two files that answer `edited` saw both events. Of those two, the one **without**
a concurrency group (`pr-title.yml`) ran both times to `success`; the one **with** a group
keyed by head sha and `cancel-in-progress: true` cancelled its first run. That is the whole
mechanism, in the same second, on the same head, with the same two events.

The 12:16 UTC run confirms the second half: the body publish of the previous round fired
one `edited` event with no push in flight, and `waiver-review.yml` ran once and passed.
A lone event never cancels anything.

## 3. Why a reader calls this "failed"

`cli/cli#12895` (open, `bug`, `gh-pr`, reported against `gh` 2.87.3, reproduced on
zephyrproject-rtos/zephyr): *"When a GitHub Actions workflow uses `concurrency` with
`cancel-in-progress: true`, cancelled runs are counted as failures in `gh pr status` and
`gh pr view --json statusCheckRollup`, even when a newer run for the same check name has
succeeded. The GitHub web UI handles this correctly and shows 'All checks passed'. Also
`gh pr checks` correctly shows the check as passing."* Its own sample output shows the
rollup carrying both `CANCELLED` and `SUCCESS` for one check name. Any tool that buckets
the rollup and reports a non-`SUCCESS` entry as a failing check reproduces exactly the
point raised here, on a required context that GitHub itself treats as satisfied.

## 4. What changes the stored record, and what does not

| action | effect on the cancelled row |
|---|---|
| edit the pull-request body | none; the row belongs to the head sha, and the run already finished |
| re-run run 50036442676 (`gh run rerun 50036442676`, needs write access) | a new attempt runs the policy step and passes - this workflow reads only `base.sha`, `head.sha` and the git history, so unlike last round's `PR evidence` job the body is not an input; nothing deletes the finished `cancelled` row, because check runs are records attached to the commit (`GET /commits/…/check-runs` lists three rows for `PR evidence` and three for `release waiver review` today) |
| publish the body alone (an `edited` event, no push) | a **new** green run and row appear (12:16, done last round); the cancelled row stays |
| push a commit, moving the head | the check rows that belong to the pull request's current head are only the new ones, so the stale row is out of the head's list |

The last line is not theory, it is what happened to the previous point of this review. The
`PR evidence` job 154145989422 (conclusion `failure`) ran on head `3ad8afeb5635`; the empty
commit `7141bec` moved the head; that job id is **not** among the 25 check rows GitHub now
lists for `7141bec`, its run still reports `failure` for the old sha
(`GET /actions/runs/50006739812`), and the point stopped being raised. A cancelled or failed
row is a permanent record on the commit it ran for, so the only lever inside the branch is
to stop being that commit.

## 5. The durable fix is not in this pull request

The recurring artefact is a property of `.github/workflows/waiver-review.yml`: it answers
`pull_request: edited` and `pull_request_review` while the check reads none of what those
events change (only `pull_request.base.sha`, `head.sha` and the git history of
`.github/release-known-failures.json`), and it keys `cancel-in-progress` on the head sha,
so any second event on the same head deletes the in-flight run and leaves a `cancelled`
row under a required context name. Dropping `edited`/`ready_for_review`/`pull_request_review`
from `on:`, or letting the group fall back to `github.run_id`
(the pattern GitHub documents for workflows that answer more than `pull_request`), would
end it. Both edit the waiver-policy files introduced by #201, which `CONTRIBUTING.md`
describes as a reviewed whole and which `tests/test_waiver_review.py` asserts on, and
neither has anything to do with issue #170 ("versioned SDK and extension registry"), so
nothing was changed here; the recommendation is in the report's open questions.
