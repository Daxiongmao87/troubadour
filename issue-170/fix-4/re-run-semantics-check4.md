# Why job 154145989422 cannot be cleared by a re-run, and what clears it

Fetched 2026-12-17 ~10:40 UTC from this VM.

## The situation

`.github/workflows/pr-title.yml` runs on `pull_request: [opened, edited,
synchronize, reopened]` and its `PR evidence` job evaluates the PR body held in
the **event payload** (`$GITHUB_EVENT_PATH`). Job 154145989422 belongs to run
50006739812, created 08:06:17Z on 2026-12-17, four seconds after PR #564
(`created_at 2026-12-17T08:06:13Z`) - the `opened` event. The body in that
payload had no fenced `pr-evidence` block, so the step exited 1. The body was
replaced at 08:49Z and every run since is green, but the stored conclusion of
the old job stays `failure` next to the new ones in the head's check-run list.

## Re-running replays the old payload

GitHub's own docs, "Re-running workflows and jobs"
<https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs>:

> The workflow will also use the same `GITHUB_SHA` (commit SHA) and `GITHUB_REF`
> (git ref) of the original event that triggered the workflow run.

GitHub Community discussion "Re-run failed jobs, doesn't use the updated PR
body" #48251 (answered, 2023-02-22) describes this repository's exact case - a
workflow that enforces content in the PR body:

> When someone forget to add this "text" to the body, he edit the PR and re-run
> the failed job or even the entire pipeline. However, the job doesn't use the
> updated PR body so it fails again.
>
> The only way to overcome this, is by triggering the workflow again with a
> commit. It can be done with an empty commit like
> `git commit --allow-empty -m "trigger GitHub actions"` but that still sounds
> strange to me.

<https://github.com/orgs/community/discussions/48251>

Same finding, phrased as "Re-running replays the original workflow event":
<https://konadu.dev/github-actions-re-run-stale-merge-ref>, and the empty-commit
poke as the standard way to fire a new event:
<https://stackoverflow.com/questions/56435547/how-do-i-re-run-github-actions>.

So a maintainer clicking *Re-run jobs* on run 50006739812 would get the same
`ValueError: expected a single fenced manifest` and the same exit 1, because the
payload still carries the 08:06 body.

## What does clear it

A **new event on a new head**. `pull_request: synchronize` (a push) delivers a
fresh payload containing the body as it is now, which is what made the 08:49,
09:16, 09:45 and 10:13 UTC runs green after the body was published. Those runs
are attached to the head SHA, so pushing any new commit also means the head's
check-run list contains only runs made against the new SHA: the 08:06 `failure`
stops being part of this branch's status. Commit `7141bec` is that push-ready
commit: `git commit --allow-empty`, no file changed
(`git diff HEAD^ HEAD` empty, both commits' trees are
`dc2dd93349b9ea57a60c4b4f971340d3c1f8dd62`), subject conventional so the
sibling `conventional title` job and `scripts/check_pr_evidence.py
--commit-message` both accept it.

## Consequences worth knowing before pushing

* `.github/rulesets/main.json` lists `PR evidence` and `conventional title`
  among the required checks; required checks are read per head SHA from the
  latest run of each name, which is why the merge box was already green on
  `3ad8afe` while a per-job scan still finds one red job.
* The same ruleset sets `dismiss_stale_reviews_on_push: true`, so the push
  dismisses reviews made before it; `required_linear_history` is satisfied
  because the commit is a plain child of `3ad8afe`.
* The full workflow set re-runs on the new head (tests, browser, Android,
  CodeQL ...). The tree is byte-identical to `3ad8afe`, which every one of those
  checks passed, so they are expected to be green; read them after they finish.
