`tests/run_all.py --fast` on the merged branch, against the same command on a pristine
`origin/main`, in the same container with the same interpreter and the same venv
(`requirements.txt` + `ruff==0.17.6` + `httpx`). Five cores, `J=6` as CI's quick job runs it.

```
merged branch HEAD  : DONE suites=167 pass=3475 fail=83 skip=7 nonzero_rc=16
origin/main         : DONE suites=166 pass=3404 fail=83 skip=9 nonzero_rc=15
```

Both trees carry the same 15 failing suites with the same fail counts. They are
environment gaps, not code: this container has no `jq`, no `ssh-keygen`, no `python`
on PATH (only `python3`) and no real Docker sandbox, and those suites shell out to
exactly those tools (`jq: command not found`, `ssh-keygen: command not found`,
`python: command not found`, `sandbox action failed`). The merge changed none of them.
The one number that moves is `test_release_workflow.py`, 62 passes on the `origin/main`
copy against 63 on the branch: both fail the same 7 `jq` checks, and the extra check on
the branch is the archive smoke phase, which runs `git -C <checkout> ls-files` and so
aborts in the `git archive` copy (no `.git` there) -- run side by side, the two logs
differ only in temp paths and that one line.

| suite | origin/main | merged branch |
|---|---|---|
| `e2e.py` | `rc=1 pass=7 fail=6` | `rc=1 pass=7 fail=6` |
| `test_attach_tool_server.py` | `rc=1 pass=4 fail=10` | `rc=1 pass=4 fail=10` |
| `test_blank_completion.py` | `rc=1 pass=5 fail=20` | `rc=1 pass=5 fail=20` |
| `test_ci_baseline.py` | `rc=1 pass=0 fail=0` | `rc=1 pass=0 fail=0` |
| `test_event_hooks.py` | `rc=1 pass=2 fail=0` | `rc=1 pass=2 fail=0` |
| `test_feed_signal.py` | `rc=1 pass=31 fail=2` | `rc=1 pass=31 fail=2` |
| `test_lifecycle.py` | `rc=1 pass=40 fail=7` | `rc=1 pass=40 fail=7` |
| `test_persona.py` | `rc=1 pass=35 fail=1` | `rc=1 pass=35 fail=1` |
| `test_proactive.py` | `rc=1 pass=38 fail=3` | `rc=1 pass=38 fail=3` |
| `test_release_workflow.py` | `rc=1 pass=62 fail=7` | `rc=1 pass=63 fail=7` |
| `test_signed_tag_verification.py` | `rc=1 pass=0 fail=0` | `rc=1 pass=0 fail=0` |
| `test_thinking.py` | `rc=1 pass=5 fail=11` | `rc=1 pass=5 fail=11` |
| `test_uploads_server.py` | `rc=1 pass=9 fail=1` | `rc=1 pass=9 fail=1` |
| `test_vault.py` | `rc=1 pass=30 fail=6` | `rc=1 pass=30 fail=6` |
| `test_vision_payload_server.py` | `rc=1 pass=5 fail=9` | `rc=1 pass=5 fail=9` |

The counts differ by exactly two suites, both explained:

* `test_extension_worker.py` -- only on the branch (rc=0 pass=73 fail=0): this issue's suite.
* `test_project_periodic_review.py` -- a load flake, not the merge. Alone on the branch it is
  `rc=0 pass=6 fail=0`; three runs of the same five-suite batch under `J=6` failed it
  3 of 3 times on pristine `origin/main` and 2 of 3 times on the branch, so the box, not
  the merge, decides. `tests/test_file_sizes.py` and `tests/test_pr_title.py` skip one
  check on the `origin/main` copy because `git archive` leaves no `.git` there.

suites only on one tree: branch ['test_extension_worker.py'], main none

The suites whose counts are identical but whose wall time differs by a second are the
normal run-to-run noise and are not listed.
