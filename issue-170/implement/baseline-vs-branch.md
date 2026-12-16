# Does this branch add a failure that `main` does not have?

The whole no-browser suite set ran twice on the committed branch (HEAD `f30534e`) with `python tests/run_all.py --fast <dir>`, and both runs answered the same: 130 suites, 2913 PASS lines, 78 FAIL lines, 5 SKIP lines, 11 suites failing (the second run is `run_all-fast-branch.log` and `run_all-fast-branch-results.json` here). Each of those 11 then ran on a pristine copy of `main` -- this branch's own base commit, before any of this work, extracted with `git archive HEAD | tar -x -C /tmp/base` -- with the same interpreter, the same harness and this same container, so the PASS/FAIL counts are comparable line for line.

What is failing is the container rather than the code: those suites drive a chat turn through a model endpoint and a sandbox container and answer `error` rows here exactly as they answer them on `main`. (Two failures in the session's first run were missing binaries, `ss` and `ssh-keygen`, and went away once `iproute2` and `openssh-client` were installed.)

| suite | this branch | pristine main | identical |
|---|---|---|---|
| `e2e.py` | pass=7 fail=6 | pass=7 fail=6 | yes |
| `test_attach_tool_server.py` | pass=4 fail=10 | pass=4 fail=10 | yes |
| `test_blank_completion.py` | pass=5 fail=20 | pass=5 fail=20 | yes |
| `test_feed_signal.py` | pass=31 fail=2 | pass=31 fail=2 | yes |
| `test_lifecycle.py` | pass=40 fail=7 | pass=40 fail=7 | yes |
| `test_persona.py` | pass=35 fail=1 | pass=35 fail=1 | yes |
| `test_proactive.py` | pass=38 fail=3 | pass=38 fail=3 | yes |
| `test_thinking.py` | pass=5 fail=11 | pass=5 fail=11 | yes |
| `test_uploads_server.py` | pass=14 fail=2 | pass=14 fail=2 | yes |
| `test_vault.py` | pass=30 fail=6 | pass=30 fail=6 | yes |
| `test_vision_payload_server.py` | pass=5 fail=10 | pass=5 fail=10 | yes |

- 130 suites ran; 11 fail; all of them fail identically on `main`. Nothing that passes on `main` fails here.
- The suites covering this change pass: `test_extension_worker.py` 73 checks, `test_extension_packages.py` 31 checks, `test_file_sizes.py`, `test_pr_title.py`, `test_docs_gate.py` (102 checks, which is the gate that reads the documentation this branch writes), `test_acceptance_ledger.py`.
- `--browser` is a separate CI job and is untouched: this change adds no route, no page and no script, so there is no user-visible web surface to screenshot. `server-boot-sanity.log` shows the server still boots and answers.
