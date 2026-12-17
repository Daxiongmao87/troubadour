# The suites that fail in this VM fail the same way on origin/main

`tests/run_all.py --fast` fails 15-16 suites here (`fullfast-check8.log`,
`fullfast-check8-rerun.log`). Each was then run with the same command in both
trees - an archive of `origin/main` in `/tmp/base-main`, and this branch in the
worktree - same venv, same 4-way parallelism, same `python` PATH shim. The
`test_vault` row is a solo run of each tree on its own `TB_PORT`, because the
4-way parallel runs collided on ports in both trees.

| suite | origin/main | this branch |
|---|---|---|
| `e2e.py` | 0 pass / 0 fail | 0 pass / 0 fail |
| `test_attach_tool_server` | 4 pass / 10 fail | 4 pass / 10 fail |
| `test_blank_completion` | 1 pass / 0 fail | 1 pass / 0 fail |
| `test_feed_signal` | 31 pass / 2 fail | 31 pass / 2 fail |
| `test_lifecycle` | 47 pass / 0 fail | 47 pass / 0 fail |
| `test_persona` | 35 pass / 1 fail | 35 pass / 1 fail |
| `test_proactive` | 37 pass / 4 fail | 37 pass / 4 fail |
| `test_release_workflow` | 62 pass / 7 fail | 63 pass / 7 fail |
| `test_signed_tag_verification` | 0 pass / 0 fail | 0 pass / 0 fail |
| `test_thinking` | 1 pass / 0 fail | 1 pass / 0 fail |
| `test_uploads_server` | 14 pass / 2 fail | 14 pass / 2 fail |
| `test_vault` | 30 pass / 6 fail | 30 pass / 6 fail |
| `test_vision_payload_server` | 1 pass / 1 fail | 1 pass / 1 fail |

`test_lifecycle` passes alone in both trees, so its 7 failures are parallel-run
timing only (CI reruns a failed suite once, `RETRIES=1`). `test_ci_baseline`
fails only on `bash: python: command not found` and passes 4/4 with a `python`
shim on PATH. `test_event_hooks` and `test_release_ci_gate` fail only under the
parallel run and pass alone (4/4 and 204/4). No extension suite is involved,
and with this change every extension suite is green in the same run.
