# Full fast suite: branch against the pristine base

Both runs used the same VM, the same Python 3.12 venv and `tests/run_all.py --fast`.
The base run is a fresh clone of `origin/main` (`ad99fbf`) with no changes; the branch
run is `work-o-tron/issue-170` at `949c450`.

| run | suites | pass | fail | skip | non-zero exits |
|---|---|---|---|---|---|
| base `origin/main` | 169 | 3422 | 83 | 8 | 15 |
| this branch | 170 | 3506 | 83 | 7 | 15 |

The failing suites are identical in both runs (12 of them:
e2e.py, test_attach_tool_server.py, test_blank_completion.py, test_feed_signal.py,
  test_lifecycle.py, test_persona.py, test_proactive.py, test_release_workflow.py,
  test_thinking.py, test_uploads_server.py, test_vault.py, test_vision_payload_server.py.). They are the
suites that drive a real sandbox container or a real `docker exec`/`docker cp`; this VM
has no Docker daemon and the runner's Docker stub cannot serve file reads, so they fail
on main too. Nothing extension-related fails.

Per-suite diff between the two runs:

```
1c1
< DONE suites=169 pass=3422 fail=83 skip=8 nonzero_rc=15
---
> DONE suites=170 pass=3506 fail=83 skip=7 nonzero_rc=15
55a56
> test_extension_worker.py                   rc=0 pass=83 fail=0 skip=0
97c98
< test_pr_title.py                           rc=0 pass=61 fail=0 skip=1
---
> test_pr_title.py                           rc=0 pass=62 fail=0 skip=0
```

* `test_extension_worker.py` is the new suite (83 checks at commit `949c450`, where these
  runs were made; the follow-up commit `6249632` adds two more, 85 in total, all passing —
  see `test_extension_worker.log`).
* `test_pr_title.py` reports 61 pass + 1 skip on the base clone and 62 pass + 0 skip in
  the worktree: the skipped check reads the current branch name, which a detached-HEAD
  clone does not have. Not a product difference.
