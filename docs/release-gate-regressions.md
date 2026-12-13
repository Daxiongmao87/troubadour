# Release gate regression checks for #76

The original review logs are unavailable. This record describes fresh tests
on the #208 branch. Each row changes one behavior in a disposable checkout,
runs `python3 tests/test_release_ci_gate_round5.py`, then restores the file.
All nine runs exited 1. The table identifies the failing assertions by subject.

| Change in scripts/ | Failure observed |
| --- | --- |
| release_gate_api.py, omit the empty proxy handler | Both the opener check and the dead-proxy control failed |
| release_gate_api.py, return accumulated items on repeated page IDs | The stalled-page check expected a refusal |
| release_gate_api.py, retain control and format characters in clean | The Cc/Cf check detected retained characters |
| release_gate_list.py, validate links without the repository argument's value | Both the validator and gate accepted a foreign link |
| release_gate_report.py, omit the unfinished-row suffix | Both the early blocker and missing-run cases lost the marker |
| release_ci_gate.py, omit the bad input annotation | The Actions error check failed |
| release_ci_gate.py, skip the unresolved-name branch | Lint failed to reject an unknown workflow |
| release_gate_api.py, send the test token without the Bearer prefix | Both token-variable header checks failed |
| release_gate_jobs.py, skip the flush at a second name | The parser lost the preceding job |

The workflow suite has a separate control. Replace the executed commit
argument with another variable and leave the correct argument on a shell
comment line. The old test passed all 60 checks. The updated suite failed
the tagged-commit assertion, then passed all 60 after restoring the argument.

The publish rehearsal uses a local stand-in for the GitHub CLI. It runs the
notes and publish blocks for stable and moved lightweight and annotated tags.
It does not verify the transfer of outputs between jobs on a hosted runner.
