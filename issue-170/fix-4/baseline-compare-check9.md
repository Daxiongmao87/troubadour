# Every suite this branch fails, run the same way on `origin/main` in the same VM

Head: `3ad8afe` (`work-o-tron/issue-170`), `python3 tests/run_all.py --fast /tmp/fast-now`
  -> `suites=173 pass=3660 fail=83 skip=5 nonzero_rc=15`  (`run_all-fast-check9.log`)
Base: `origin/main` = `2323e75`, unpacked with `git archive origin/main`, the 15 failing
  suite names passed as substrings -> `suites=18 pass=347 fail=83 nonzero_rc=15`
  (`run_all-fast-origin-main-check9.log`)

Failure names are compared with row ids, timestamps and temp paths normalised, the way
`scripts/ci_gate.py` compares them - the same failure must not look new because a clock
moved.

| suite | origin/main | this branch | same failure names |
|---|---|---|---|
| `e2e.py` | rc=1 pass=7 fail=6 | rc=1 pass=7 fail=6 | yes |
| `test_attach_tool_server.py` | rc=1 pass=4 fail=10 | rc=1 pass=4 fail=10 | yes |
| `test_blank_completion.py` | rc=1 pass=5 fail=20 | rc=1 pass=5 fail=20 | yes |
| `test_ci_baseline.py` | rc=1 pass=0 fail=0 | rc=1 pass=0 fail=0 | yes |
| `test_event_hooks.py` | rc=1 pass=2 fail=0 | rc=1 pass=2 fail=0 | yes |
| `test_feed_signal.py` | rc=1 pass=31 fail=2 | rc=1 pass=31 fail=2 | yes |
| `test_lifecycle.py` | rc=1 pass=40 fail=7 | rc=1 pass=40 fail=7 | yes |
| `test_persona.py` | rc=1 pass=35 fail=1 | rc=1 pass=35 fail=1 | yes |
| `test_persona_files.py` | rc=0 pass=22 fail=0 | rc=0 pass=22 fail=0 | yes |
| `test_proactive.py` | rc=1 pass=38 fail=3 | rc=1 pass=38 fail=3 | yes |
| `test_proactive_files.py` | rc=0 pass=26 fail=0 | rc=0 pass=26 fail=0 | yes |
| `test_release_workflow.py` | rc=1 pass=62 fail=7 | rc=1 pass=63 fail=7 | yes |
| `test_signed_tag_verification.py` | rc=1 pass=0 fail=0 | rc=1 pass=0 fail=0 | yes |
| `test_thinking.py` | rc=1 pass=5 fail=11 | rc=1 pass=5 fail=11 | yes |
| `test_uploads_server.py` | rc=1 pass=9 fail=1 | rc=1 pass=9 fail=1 | yes |
| `test_vault.py` | rc=1 pass=30 fail=6 | rc=1 pass=30 fail=6 | yes |
| `test_vault_scope.py` | rc=0 pass=26 fail=0 | rc=0 pass=26 fail=0 | yes |
| `test_vision_payload_server.py` | rc=1 pass=5 fail=9 | rc=1 pass=5 fail=9 | yes |

Same failure names in every suite, and the same fail count (83 against 83): **True**.
`test_release_workflow.py` holds one extra PASS on this branch (63 against 62) because the
branch adds a `CHANGELOG.md` entry the suite counts; its 7 failures are the same 7, all
`jq: command not found` from the fake `gh` this VM has no jq for. The rest of the failing
suites need a real account sandbox, signing tools, a live image or a `python` shim on PATH,
as the pull-request body records. On the runner these pass, and `CI no new failures`
(`scripts/ci_gate.py` against `.github/ci-baseline.json` as it stands on the base branch)
is green for this head.
