# Whole fast suite: this branch against pristine `origin/main`, same VM, same environment

* branch: `6a904096472c48d05e69bb907e416a2380fdbb45` (head after merging `origin/main` into the branch) - `tests/run_all.py --fast /tmp/run-full-fast`, `J=4`
* baseline: `git clone --no-hardlinks` of this worktree, checked out as branch `main` at `2c601ebdde2e874a84b315659ddbe8c4278629c3` - `tests/run_all.py --fast /tmp/run-main-fast`, `J=4`
* both on Python 3.12.3, PATH `/tmp/venv/bin:/usr/bin:/bin`, no Docker daemon, no Chromium (`--fast` needs none), node 18, `ss` present
* generated 2026-12-16T19:37:53Z

| run | suites | pass | fail | skip | suites with non-zero rc |
|---|---|---|---|---|---|
| branch `6a90409` | 172 | 3540 | 77 | 5 | 14 |
| main `2c601eb` | 171 | 3458 | 83 | 5 | 14 |

The branch carries one suite more than main - `test_extension_worker.py`, 85 checks, 0 fail - which is most of the pass difference.

## Failing suites side by side (check names normalised: run directories became `<tmp>`)

| suite | branch rc / FAIL | main rc / FAIL | same FAIL names |
|---|---|---|---|
| `e2e.py` | 1 / 0 | 1 / 6 | no (branch fails fewer) |
| `test_attach_tool_server.py` | 1 / 10 | 1 / 10 | yes |
| `test_blank_completion.py` | 1 / 20 | 1 / 20 | yes |
| `test_event_hooks.py` | 1 / 0 | 1 / 0 | yes |
| `test_feed_signal.py` | 1 / 2 | 1 / 2 | yes |
| `test_lifecycle.py` | 1 / 7 | 1 / 7 | yes |
| `test_persona.py` | 1 / 1 | 1 / 1 | yes |
| `test_proactive.py` | 1 / 3 | 1 / 3 | yes |
| `test_release_workflow.py` | 1 / 7 | 1 / 7 | yes |
| `test_signed_tag_verification.py` | 1 / 0 | 1 / 0 | yes |
| `test_thinking.py` | 1 / 11 | 1 / 11 | yes |
| `test_uploads_server.py` | 1 / 1 | 1 / 1 | yes |
| `test_vault.py` | 1 / 6 | 1 / 6 | yes |
| `test_vision_payload_server.py` | 1 / 9 | 1 / 9 | yes |

* suites failing on the branch that main does not: **none**
* suites main fails and the branch fixed: none
* suites failing a check on the branch that main passes: **none**

The one row whose FAIL names differ, `e2e.py`, differs in the branch's favour: on main six checks fail (`approval_request raised`, `assistant finished after approval`, `assistant_message`, `goal persisted`, `tool_call shell`, `tool_result ok w/ hi` - the agent turn ends in `error` with no sandbox container) and on the branch the suite dies earlier still (websocket closed 1012 after the server restarts, 4 of 13 checks reported). Both are non-zero in this VM and both are green in CI's `tests (no browser)`, which has a real sandbox image.

Every suite on that list needs a real sandbox container (`docker exec`, `docker cp`) or outbound network, and this VM has neither. For the same reason `scripts/ci_gate.py .github/ci-baseline.json --fast results.json` is not meaningful here: it flags those same environment failures as new. The table above applies the gate's own rule - a suite main passes must pass here, and a suite main fails may not fail more checks - to two identical runs of the two trees.

## The extension suites on the branch

| suite | rc | pass | fail | skip |
|---|---|---|---|---|
| `test_extension_lifecycle.py` | 0 | 7 | 0 | 0 |
| `test_extension_live.py` | 0 | 11 | 0 | 0 |
| `test_extension_packages.py` | 0 | 37 | 0 | 0 |
| `test_extension_runtime.py` | 0 | 18 | 0 | 0 |
| `test_extension_worker.py` | 0 | 85 | 0 | 0 |

Note: the branch commit was re-authored once for wording after these runs - `6a904096472c48d05e69bb907e416a2380fdbb45` became `69f61b04fa17f78c86a0f54bcbd999af494324d4`, same tree `39482d0c7e7eb54eea5b62c27d99284dd253a2bb`, same two parents. `results.json` therefore names the older id; the tested tree is the head that will be pushed.
