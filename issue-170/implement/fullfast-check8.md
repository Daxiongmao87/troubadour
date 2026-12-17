# `python3 tests/run_all.py --fast /tmp/fast-full` at this branch

`suites=173 pass=3633 fail=83 skip=7 nonzero_rc=15` (see `fullfast-check8.log`).

The 83 individual FAIL lines and the 15 non-zero suites are the environment gaps
this VM has, not this change: they are the suites that need a real account
sandbox, signing tools or a live image (e2e, test_attach_tool_server,
test_blank_completion, test_feed_signal, test_lifecycle, test_persona,
test_proactive, test_release_workflow, test_signed_tag_verification,
test_thinking, test_uploads_server, test_vault, test_vision_payload_server),
plus two suites that are not failures at all here:

* `test_ci_baseline.py` - `bash: line 8: python: command not found`; with a
  `python` shim on PATH the same suite exits 0 (`PASS` x4).
* `test_event_hooks.py` - a mock-timing failure only under the 6-way parallel
  run; run alone it passes 4/4 three times in a row (CI reruns a failed suite
  once for exactly this reason, `RETRIES=1`).

No extension suite is among the failures:

    test_extension_lifecycle.py   rc=0 pass=7   fail=0 skip=0
    test_extension_live.py        rc=0 pass=11  fail=0 skip=0
    test_extension_packages.py    rc=0 pass=37  fail=0 skip=0
    test_extension_runtime.py     rc=0 pass=18  fail=0 skip=0
    test_extension_worker.py      rc=0 pass=196 fail=0 skip=0   (was 157)

The browser suites (test_extension_grants, test_extension_safe_ui,
test_extension_management) are not part of `--fast`; none of them touches the
worker, which runs behind a stub in those suites.

## rerun at the committed tree (bbc680f -> 3ad8afe, same content)

DONE suites=173 pass=3659 fail=84 skip=5 nonzero_rc=16
failing suites: e2e.py test_attach_tool_server.py test_blank_completion.py test_ci_baseline.py test_event_hooks.py test_feed_signal.py test_lifecycle.py test_persona.py test_proactive.py test_release_ci_gate.py test_release_workflow.py test_signed_tag_verification.py test_thinking.py test_uploads_server.py test_vault.py test_vision_payload_server.py 
each of test_release_ci_gate, test_event_hooks, test_ci_baseline passes standalone (204/4/4 checks, exit 0).
