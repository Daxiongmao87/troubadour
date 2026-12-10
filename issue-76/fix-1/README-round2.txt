Second review round on #76 (release CI gate). Files prefixed `round2-`; the unprefixed files
belong to the first round and are still valid unless a round2 file supersedes them:
round2-states/ and round2-view-* replace state-*.{txt,md} and view-*.png, which were rendered
before the summary wording, the waiting log and the never-started bound changed.

round2-mutation-battery.txt        every rule broken on purpose, one at a time, and the checks that
                                   go red; the last block is the control run (file as committed),
                                   TOTAL 126 FAIL 0.
round2-suites-lint-and-knobs.txt   ruff (CI's lint job), scripts/check_docs.py, the five suites
                                   this change touches, the gate suite run twice in a row, and
                                   each knob rejected as bad input (exit 2).
round2-full-fast-suite-no-new-failures.txt
                                   the whole fast suite on this branch, and scripts/ci_gate.py
                                   against the base commit's baseline: "No new failures".
round2-states/state-<name>-{log.txt,summary.md}
                                   the exact job log (with the `::error::`/`::warning::` commands)
                                   and the exact job-summary markdown for each verdict: pass,
                                   refuse, accepted (known failure), wait-exhausted, never-ran.
round2-view-<state>-<1280|375>-<light|dark>.png
                                   the same two surfaces drawn the way the Actions UI draws them -
                                   annotations in the log, the summary rendered in the Summary
                                   tab - at a desktop and a phone width, in light and dark.
round2-403-with-retry-after-waited.txt
round2-429-no-retry-after-waited-60s.txt
round2-403-bare-headers-refused-at-once.txt
                                   the three error readings against local stand-ins that answer
                                   the way GitHub does: a throttled 403 and a 429 are waited out
                                   (for as long as the header asked), a 403 with no rate-limit
                                   header still refuses at once with the permissions hint.
round2-live-403-rate-limit-waited.txt
                                   the real api.github.com rate limiting the gate mid-run
                                   (HTTP 403, x-ratelimit-remaining: 0) and the gate waiting it
                                   out instead of telling the operator to fix the token.
round2-live-green-main-head.txt    the gate on main's head: publish.
round2-live-red-commit-refused.txt a red commit on main: refused, four failing jobs named.
round2-live-first-commit-red-named.txt
                                   the v1.0.0 tag commit: refused, six named blockers - the tag
                                   the workflow tried to publish on 2026-12-02.

round2-release-workflow-step-run.txt
                                   the *Release* job's gate step, extracted verbatim from
                                   .github/workflows/release.yml and run with the environment the
                                   Actions runner would give it ($COMMIT, $REQUIRED_WORKFLOWS,
                                   $KNOWN_FAILURES, GITHUB_ACTIONS, $GITHUB_STEP_SUMMARY,
                                   GITHUB_API_URL pointed at a stand-in) for four verdicts: green,
                                   red, a workflow that never ran, and a wait that ran out. The
                                   bounds were moved by environment variable, which is the point:
                                   the step passes no flags, so the knobs are the only dial.
round2-step-<verdict>-summary.md   the $GITHUB_STEP_SUMMARY file each of those four step runs left.
round2-final-verification.txt      ruff, compileall, bandit, check_docs, the five suites, and the
                                   known-failures linter, in one transcript.
