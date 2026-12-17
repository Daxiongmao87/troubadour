# `tests/run_all.py --fast <out>` at head `1de50e5` (round 7)

`export TROUBADOUR_ENV_FILE= ; /tmp/tb7/bin/python tests/run_all.py --fast /tmp/g7-fullfast`
-> `run_all-fast-branch.log` of round 1, same VM shape, for the comparison.

| run | suites | pass | fail | skip | nonzero_rc |
|---|---|---|---|---|---|
| round 1 at `8b7c17f` (`run_all-fast-branch.log`) | 172 | 3558 | **83** | 7 | 14 |
| round 7 at `1de50e5` (`fullfast-check7.log`) | 172 | 3605 | **83** | 5 | 15 |

`pass` rises by 47 because `1de50e5` adds 24 worker checks and the follow-up commit's suites;
`fail` is unchanged at **83**, and the failing suites are the same browser/agent suites
(`e2e`, `test_blank_completion`, `test_thinking`, `test_vault`, `test_lifecycle`,
`test_attach_tool_server`, `test_vision_payload_server`, `test_uploads_server`,
`test_release_workflow`, `test_feed_signal`, `test_persona`, `test_proactive`,
`test_event_hooks`, `test_signed_tag_verification`) that round 1 recorded as identical on a fresh
clone of `origin/main` (`baseline-vs-branch.md`): they drive a real account sandbox or signing
tools, and this VM cannot start a container.

The one extra nonzero suite is `test_ci_baseline.py`, and it is this VM, not the branch:

```
AssertionError: ('base rejects a new failure despite a widened PR list', '',
                 'bash: line 8: python: command not found')
```

With a `python -> /tmp/tb7/bin/python` shim on `PATH` it is green
(`exit=0`, `PASS an absent base cannot select the PR list`), so the set collapses back to the
14 suites of the round-1 baseline. `test_signed_tag_verification.py`, which is in that set in both
runs, stops the same way for a missing binary (`FileNotFoundError: 'ssh-keygen'`).

No extension suite is among the failures: `test_extension_worker` 151, `test_extension_runtime` 18,
`test_extension_packages` 37, `test_extension_live` 11, `test_extension_lifecycle` 7 all pass in the
same run, and GitHub's own `CI no new failures` context on `1de50e5` is `success`.
