# `release waiver review` on PR #560 — what the cited job actually was

Reviewed point: *Check 'release waiver review' failed:
https://github.com/Daxiongmao87/troubadour/actions/runs/49877441173/job/153703711785*

## 1. The job never ran, so nothing failed

`GET /repos/Daxiongmao87/troubadour/actions/runs/49877441173/jobs` (see
`waiver-jobs-compared-fix4.txt`) returns one job, `release waiver review`, with

| field | value |
|---|---|
| conclusion | **`cancelled`** — not `failure` |
| started_at / completed_at | 18:53:35Z / 18:53:36Z (1 second) |
| steps | `[]` — no *Set up job*, no checkout, no `Check authorship and current owner approval` |

The policy step therefore never executed: no `git diff`, no `gh api`, no verdict about this
pull request. The run that did execute it is the sibling of the same workflow on the same
commit, `49877443343` / job `153703725536`, `success` 18:53:39Z → 18:53:47Z, all five steps
green. A genuine refusal from this check looks different: `scripts/waiver_review.py`
`sys.exit(reason)` prints the policy sentence and marks that step `failure`.

## 2. Why there were two runs, and why the older one was cancelled

`.github/workflows/waiver-review.yml`:

```
4  on:
5    pull_request:
       types: [opened, synchronize, reopened, edited, ready_for_review]
6    pull_request_review:
       types: [submitted, edited, dismissed]
13 concurrency:
14   group: waiver-review-${{ github.event.pull_request.number }}-${{ github.event.pull_request.head.sha }}
15   cancel-in-progress: true
```

The group names the pull request and its head commit, and `cancel-in-progress: true` means any
second event for that same commit kills the run already in the group. Two events landed in the
same second at 18:53:35Z — the push of `b098978` (`synchronize`) and a body edit (`edited`; the
maintainer announced it in the 18:53:31Z comment "Body uses Refs #170", and the body's own
`test_output` line is what that edit wrote). Every workflow on the PR reacted as its trigger list
predicts (`waiver-runs-head-b098978-fix4.txt`):

| workflow | `pull_request` types | runs at 18:53:35Z | outcome |
|---|---|---|---|
| `ci.yml`, `security.yml`, `codeql.yml`, `android.yml` | default `[opened, synchronize, reopened]` | 1 each | success |
| `pr-title.yml` | `opened, edited, synchronize, reopened` — **no concurrency block** | 2 (`49877441368`, `49877443422`) | both success |
| `waiver-review.yml` | `opened, synchronize, reopened, edited, ready_for_review` — **`cancel-in-progress: true`** | 2 (`49877441173`, `49877443343`) | first **cancelled**, second success |

That is the whole mechanism: only the two workflows that listen for `edited` saw the second
event, and only the one with `cancel-in-progress` turned it into a red attempt. The same thing
repeated at 20:06:40Z on this head with two `pull_request_review` events (the approval and the
dismissal of the stale changes-requested review): `49892753940` cancelled, `49892754450`
success 13 seconds later.

## 3. The check is green on that head, and GitHub agreed

`waiver-checkruns-head-fix4.txt`, from
`GET /repos/.../commits/b098978…/check-runs?filter=all`:

```
153703711785  cancelled  18:53:35Z -> 18:53:36Z   (the cited job, no steps)
153703725536  success    18:53:39Z -> 18:53:47Z   (same workflow, same commit)
153757839834  cancelled  20:06:41Z -> 20:06:41Z   (no steps)
153757852913  success    20:06:45Z -> 20:06:53Z
```

Latest attempt of every one of the 19 check names on `b098978`: `success` — including
`release waiver review`, which is in the required list in `.github/rulesets/main.json`.
`release waiver review` is the only name with any non-success attempt, and both of those
attempts are cancellations. While the PR was open GitHub reported `mergeable: true`,
`mergeable_state: clean` (see `pr-state-fix4.txt`), and the PR merged as `fe37ed2` at
20:06:49Z, which a required failing check prevents.

## 4. The policy itself has nothing to say about this pull request

`scripts/waiver_review.py::check()` returns early — before any API call — when the pull request
does not change `.github/release-known-failures.json`. Running the module's own `check()` with
PR #560's real coordinates (`waiver-policy-local-fix4.log`):

```
git merge-base 9bc900d8 b098978f                -> ad99fbfd
git diff --name-only --no-renames ad99fbfd b098978f -- .github/release-known-failures.json -> <empty>
waiver_review.check() -> None      # the workflow prints "Release waiver review passed"
```

The ten files this PR changes are `CHANGELOG.md`, `README.md`, `SECURITY.md`,
`docs/architecture.md`, `docs/extension-sdk.md`, `docs/generation-caps.md`,
`server/extension_broker.py`, `server/extension_worker.py`, `tests/_extension_docker.py`,
`tests/test_extension_worker.py` — the waivers file is not among them. With a control that
pretends the head *does* edit that file, the same call returns the refusal sentence
("The previous known-failures waiver author must ask another contributor to propose this
change."), so the check works; it simply has no jurisdiction here. `tests/test_waiver_review.py`
on this head: `TOTAL 11 FAIL 0`.

## 5. It is not this branch: the workflow self-cancels repo-wide

`waiver-cancelled-census-fix4.txt` — all 259 runs of this workflow since it landed
(2026-12-13 → 2026-12-16): 212 success, **41 cancelled (15 %), 6 failure**, spread over 22
different branches (`feat/node-update-batch` 4, `fix/changed-deliverable` 3,
`feat/event-management` 3, `feat/worker-requests` 3 … and `work-o-tron/issue-170` 2). In every
one of the 41 cases a later run of the same head executed the job, so a red `cancelled` attempt
is a cosmetic duplicate rather than an unmet requirement — but it is a red attempt on a
*required* check, and CONTRIBUTING.md already describes exactly this hazard for the two other
workflows that use `cancel-in-progress` ("… a *later* push … cancels the run … that concludes
`cancelled`, which blocks … Re-run the cancelled run…", CONTRIBUTING.md ~line 283) and prescribes
`gh run rerun <run id>` for it.

## 6. What would stop it (not part of #170)

One line in `.github/workflows/waiver-review.yml` — the file and the policy script come from
#201, not from this issue:

```
 concurrency:
   group: waiver-review-${{ github.event.pull_request.number }}-${{ github.event.pull_request.head.sha }}
-  cancel-in-progress: true
+  cancel-in-progress: false
```

The job costs ~8 s, so queueing two of them is free, and nothing is lost: a queued run still
reports on the head. (Narrowing the `types` list is an alternative — the script reads only
`base.sha`, `head.sha` and `user.login`, none of which an `edited` or `pull_request_review`
event can change — but that changes #201's policy surface, so it deserves its own discussion.)
The immediate tidy-up for the two red rows on `b098978`, if anyone wants them green-by-rerun, is
`gh run rerun 49877441173` and `gh run rerun 49892753940`; it re-enters the group and updates the
conclusion of the same run.
