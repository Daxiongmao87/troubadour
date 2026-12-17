# Why job 154247173544 reads as a failing check, and why it is not one

Written 2026-12-17 ~11:40 UTC against PR #564, head
`7141bec7069c6bac1a39cb02fafed4941d637b6c`, base
`2323e7576779e3e0357e011886caecce802fc894` (= `origin/main`).
Every API line below is the unauthenticated REST answer read in this VM; the same
calls are listed with their data in `waiver-check-runs-check5.txt`.

## 1. What the cited job actually says

```
GET /repos/Daxiongmao87/troubadour/actions/jobs/154247173544
  "status":     "completed",  "conclusion": "cancelled"
  "started_at": "2026-12-17T10:55:28Z", "completed_at": "2026-12-17T10:55:29Z"   # 1 second
  "steps":      []        # not one step ran: no checkout, no policy step
GET /repos/Daxiongmao87/troubadour/actions/jobs/154247185425   (the run described in 2.)
  "conclusion": "success", 10:55:32 -> 10:55:38
  step 1 Set up job                                 success
  step 2 Run actions/checkout@...                   success
  step 3 Check authorship and current owner approval success   <- the policy step
  step 6/7 post + complete                          success
Both read the same unauthenticated endpoint, so an empty `steps` list on the cited
job is "no step ran", not a stripped response.
GET /repos/Daxiongmao87/troubadour/actions/runs/50036442676
  "name": "Release waiver policy", "event": "pull_request", "conclusion": "cancelled",
  "head_sha": "7141bec...", "run_started_at": "2026-12-17T10:55:27Z"
```

`cancelled` is not `failure`, and with zero executed steps no repository code of
any kind ran in that job - so nothing this branch contains can be its cause.
`GET .../actions/jobs/154247173544/logs` answers `403 Must have admin rights to
Repository.` without an elevated token, which is why the review point carries no
log for it (the three earlier points in this cycle did have logs).

## 2. The same check passed on the same head seconds later

`GET /actions/runs?per_page=50` filtered to `head_sha=7141bec` shows
`.github/workflows/waiver-review.yml` ran **twice** on this head:

| run | event | conclusion | started |
|---|---|---|---|
| 50036442676 | pull_request | cancelled | 10:55:27 |
| 50036444553 | pull_request | **success** (job 154247185425, done 10:55:38) | 10:55:28 |

`GET /commits/7141bec.../check-runs` (23 rows, `waiver-check-runs-check5.txt`)
has every name `success` - `CI no new failures`, `CI ok`, `lint`, `docs`,
`secrets`, `dependencies`, `dependency review`, `static analysis`, `conventional
title`, `PR evidence`, `Analyze (python)`, `Analyze (javascript-typescript)`,
`CodeQL`, `GitGuardian Security Checks`, `Android emulator journey (J13)`,
`tests (no browser)`, `tests (browser)`, `tests (desktop X11)`, `release waiver
review` - except the one `cancelled` row above.

`GET /repos/Daxiongmao87/troubadour/pulls/564` answers `"mergeable": true`,
`"mergeable_state": "clean"`: GitHub's own verdict, with all twelve required
contexts of `.github/rulesets/main.json` satisfied on this head.

## 3. What cancelled it: the workflow's own concurrency policy

`.github/workflows/waiver-review.yml`:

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

Two `pull_request` events for PR #564 landed one second apart on the same head
sha: the push of `7141bec` (the pull request's `updated_at` is 10:55:25,
GitGuardian's push scan is stamped 10:55:25) and the pull-request body publish a
second or two later. Consistent with that, the only two workflows that produced
*two* runs on this head are the two whose `types` name `edited` -
`.github/workflows/pr-title.yml` and `.github/workflows/waiver-review.yml`;
`ci.yml`, `security.yml`, `codeql.yml` and `android.yml` produced one run each.

GitHub docs, *Control workflow concurrency*
(<https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency>):

> "there can be at most one running job or workflow in a concurrency group at any
> time. When a concurrent job or workflow is queued, if another job or workflow
> using the same concurrency group in the repository is in progress, the queued
> job or workflow will be `pending`. By default, any existing `pending` job or
> workflow in the same concurrency group will be canceled and the new queued job
> or workflow will take its place. To also cancel any currently running job or
> workflow in the same concurrency group, specify `cancel-in-progress: true`."

The first run's job existed but had not begun its steps, so the second event's
run took its place and the first was recorded `cancelled`. That is the documented
behaviour of that file, not an outcome of this pull request's content.

## 4. The pair recurs on this repository's branches - and those pull requests merge

`GET /actions/workflows/451882434/runs` (Release waiver policy, 283 runs). A
cancelled run always sits beside a successful run of the same head sha, e.g.

| head sha | runs of that workflow on it | notes |
|---|---|---|
| `b098978` - this branch's head for **PR #560, merged** `2026-12-16T20:06:49Z` | `49877441173` cancelled + `49877443343` success (18:53:35); `49892753940` cancelled + `49892754450` success (20:06:40); `49901008487` success (20:46:58) | both 20:06 runs were `pull_request_review` events; `GET /commits/b098978/check-runs` still lists two `cancelled` and three `success` rows for `release waiver review` on that merged sha |
| `c076098` (test/desktop-acceptance) | `49839975918` cancelled + `49839976306` success (both 15:59:41), `49840083904` success (16:00:10) | |
| `e6c77e9` (feat/attended-macos) | `49797309746` + `49797310084` cancelled, `49797311375` success (12:32:04-05), `49797376347` success (12:32:26) | three events in 22 seconds |
| `beff3f3` (feat/attended-windows) | `49736587220` + `49736587223` cancelled, `49736587572` success (06:38:15-16), `49736639576` success (06:38:37) | two events in 1 second |

So the shape is a property of that workflow's `concurrency` block on this
repository, seen on four other branches, and at least one pull request with such
a pair on its head sha (`#560`, this same branch, an hour before the point was
raised) merged.

## 5. Why a reader of the rollup calls the stale record "failed"

<https://github.com/cli/cli/issues/12895> (*pr status counts cancelled runs as
failures despite newer successful run*, labelled bug/priority-2, open):

> "When a GitHub Actions workflow uses `concurrency` with `cancel-in-progress:
> true`, cancelled runs are counted as failures in `gh pr status` and `gh pr view
> --json statusCheckRollup`, even when a newer run for the same check name has
> succeeded. The GitHub web UI handles this correctly and shows 'All checks
> passed'. Also `gh pr checks` correctly shows the check as passing."

The check-run list for this head does hold both rows for `release waiver review`
(`waiver-check-runs-check5.txt`), which is what a tool reading the rollup sees.
`.github/rulesets/main.json` lists `release waiver review` among the required
contexts, so a report of "check failed" is worth reading carefully against the
`mergeable_state` - which here is `clean`.

## 6. What would and would not change that record

* **Nothing in this branch could.** `scripts/waiver_review.py` is byte-identical
  to the base revision's copy that the workflow prefers (`git show
  2323e75:scripts/waiver_review.py | diff - scripts/waiver_review.py` is empty),
  and this pull request does not touch
  `.github/release-known-failures.json`, the only file whose edit can make the
  script report anything other than `Release waiver review passed`. Replaying the
  whole CI step with this pull request's payload exits 0
  (`waiver-policy-check5.log`).
* **Editing this body cannot.** The job is finished and its conclusion stored.
* **A re-run would clear it.** Unlike the `PR evidence` job reported last round,
  this workflow reads only `github.event.pull_request.base.sha`,
  `.head.sha` and the git history - never the pull-request body - so `gh run
  rerun 50036442676` re-executes the same code against the same shas and prints
  `Release waiver review passed`. It needs write access to the repository; this
  worktree has none, and Work-O-Tron owns pushes and pull-request metadata. That
  is also the route CONTRIBUTING.md documents for a run that reported a state a
  waiver cannot lift: "an entry whose job reported a bad state no waiver can lift
  (`timed_out`, `cancelled` or `action_required`) is not expired at all - the row
  names the state it reported and routes to the re-run, because `gh run rerun
  <run id>` reports `failure` ... or `success`, which retires it".
* **A new push does not fix the class of problem.** Check runs belong to a sha, so
  the cancelled record would stay on `7141bec` while a new head got a fresh pair -
  and the same push-then-publish sequence would race that workflow again. That is
  why no commit was added this round.
* **To stop the pattern** (both outside #170): publish the body a couple of
  minutes after the push instead of one second after it, or drop `edited` (and the
  `pull_request_review` types) from that workflow's trigger list, since the check
  reads neither the body nor reviews. Either is an edit to
  `.github/workflows/waiver-review.yml`, which belongs to the waiver-policy work
  (#201) and which CONTRIBUTING.md treats as one reviewed whole, so nothing was
  changed here.
