Closes #170

# Build versioned Python SDK and extension registry (#170)

## Summary

Three of the four acceptance criteria were already carried by `main` when this branch was
cut: the `extension.toml` schema validator (`agentcore/extension_sdk.py`), the account
registry with byte-exact import/export and immutable digest-addressed versions
(`server/storage/extensions.py`), and permission enforcement around the dispatcher
(`server/extension_runtime.py`, `server/extension_broker.py`,
`server/extension_lifecycle.py`) with their suites.

The criterion that was **not** met was "isolated worker execution with CPU/memory/network
limits **enforced**". `server/extension_worker.py` asked the Docker daemon for
`--read-only --network=none --cap-drop=ALL --security-opt=no-new-privileges
--user=65534:65534 --cpus --memory --memory-swap --pids-limit`, checked only the image
identity and the mount list, and then started the container whatever the daemon had
recorded. A wrapper, an older API or a host missing a controller can accept a flag and
apply nothing, and the package would run unbounded with no signal to the account that
granted it. "Unit tests verify isolation boundaries" was also unmet: the only proof lived
in `tests/_extension_docker.py`, which needs a real daemon and a trusted image, and the
normal runner deliberately stubs Docker, so it never runs in CI.

This branch makes the worker prove the boundary before it runs a package, and pins every
line of it with unit tests that need no daemon:

* **Read-back confirmation.** After `docker create` and before `docker start`, the worker
  reads the created container back from the daemon and runs the package only when every
  control it asked for is recorded: no host files (mounts, binds, volumes-from), a
  read-only root filesystem, network mode `none`, every capability dropped and none
  added, `no-new-privileges`, the unprivileged user `65534:65534`, no host-side logging of
  the reply, the declared `Memory` **and** `MemorySwap`, a memory limit that can kill, the
  declared `PidsLimit`, a CPU **quota** equal to the declaration (shares are a weight, not
  a bound) and the declared duration wrapping an isolated interpreter. A control that is
  missing or weaker raises a `WorkerError` naming it; the container is removed by the
  existing `finally`, no package code runs, and the account keeps its active version.
  The CPU check accepts both forms a real daemon reports (`NanoCpus`, or
  `CpuQuota`/`CpuPeriod`) so it does not refuse a healthy host over a representation.
* **No new limits, no new settings, no new daemon calls.** Every value checked is one the
  package itself declared or one the worker already asked for, so the limit ledger gains no
  row; `docker inspect` was already called once per invocation, only its answer is now read.
* **Malformed daemon replies are refusals.** `[]`, `""`, `not json` or a record with no
  `HostConfig` previously escaped as `IndexError`/`KeyError`; they now raise `WorkerError`.
* **A refusal is a tool failure, not a crash.** `Broker.dispatch` converts a worker
  refusal into `(False, "Worker configuration is not enforced: …")` so the model sees why
  the tool failed instead of `tool error: WorkerError(...)`.
* **Documentation, security notes, limit ledger row and changelog** updated to say that the
  worker confirms the container and what still depends on the host kernel.

Deliberately out of scope (siblings of #54): routes, dynamic registration, hot activation,
management UI, the nuclear failsafe, and any second execution path. An earlier branch for
this issue (PR #521, closed as superseded) added a competing user-namespace worker; this
branch hardens the Docker worker that `main` and Settings already drive instead.

## PR evidence

Machine-readable evidence for [CONTRIBUTING.md](CONTRIBUTING.md#pr-evidence); criteria 2 and 4 of the unnumbered checklist in #170.

```pr-evidence
{
  "issues": {
    "170": [
      "170:2",
      "170:4"
    ]
  },
  "maintenance": null,
  "scope": "Criterion 2 (\"isolated worker execution with CPU/memory/network limits enforced\") and criterion 4 (\"unit tests verify isolation boundaries and permission enforcement\") of #170. server/extension_worker.py reads the created container back from the Docker daemon between create and start and runs a package only when every control it asked for is recorded; tests/test_extension_worker.py pins each boundary with no daemon. Criteria 1 and 3 (manifest schema validation, registry import/export with immutable version artifacts) were already on main and are untouched here.",
  "deviations": "Nothing beyond reading back what the worker already asked for: no new setting, no new limit, no new daemon call (docker inspect already ran once per invocation, only its answer is now read). One behaviour change is deliberate: Broker.dispatch reports a worker refusal as a failed tool call naming the boundary instead of an internal tool error. Routes, dynamic registration, hot activation, the management UI and the nuclear failsafe stay with their sibling issues under #54. The branch also carries one merge of origin/main (2c601eb, commit 69f61b0) added this round: its first diff is main's own commits and the added and removed lines of this pull request are identical before and after it (git diff origin/main...HEAD, 610 +/- lines, no difference), so it reviews as nothing. It advances the head off 6249632, whose only failing check attempt predates the evidence block and cannot be repaired in place.",
  "test_evidence": "python3 tests/test_extension_worker.py (new suite, 85 checks) against a stand-in daemon that reports the configuration its own create arguments describe and weakens one recorded control at a time; python3 tests/run_all.py --fast and --browser with the extension filter; a red-before-green mutation check over the new code; python3 -I scripts/check_pr_evidence.py on this body and title; python3 tests/test_pr_evidence.py; ruff, compileall and python3 scripts/check_docs.py.",
  "test_output": "Every check on head 6249632 is green on its latest attempt: CI ok, CI no new failures, tests (no browser), tests (browser), tests (desktop X11), docs, lint, static analysis, secrets, dependencies, dependency review, conventional title, PR evidence, both Analyze runs, CodeQL and the J13 journey. PR evidence has four successful attempts since the block was published (17:26:39Z, 17:41:19Z, 17:50:10Z, 18:37:27Z); its only failing attempt is the 16:52:41Z opened run, which read a body that carried no block. Re-run this round on head 69f61b0 (this branch merged with origin/main 2c601eb) on Python 3.12: test_extension_worker.py exit 0, 85 PASS / 0 FAIL / 0 SKIP; the five extension suites inside the whole fast run 158 pass / 0 fail (worker 85, packages 37, runtime 18, live 11, lifecycle 7); ruff 0.17.7 --select E9,F \"All checks passed!\"; compileall exit 0; check_docs.py TOTAL 6 FAIL 0; test_docs_gate.py TOTAL 104 FAIL 0; test_file_sizes.py 585 files, none over; test_pr_evidence.py exit 0; check_pr_evidence.py exit 0 on the body fetched back from the pull request (in --body and in CI's --event form), on this body and on each of the three commit subjects, and exit 1 with the job's own message on that body with the block removed. Whole fast suite: branch 172 suites / 3540 pass / 77 fail against pristine main 2c601eb 171 suites / 3458 pass / 83 fail - the same 14 failing suites on both sides, none new on the branch, all of them needing a real sandbox container.",
  "red_before_green": "Each control was red before it was implemented, and 10 deliberate weakenings of the finished code each turn the new suite red (10/10 CAUGHT): skip the read-back, ask for a bridge network, drop the swap cap, trust any CPU record, ignore the operator maxima, let the reply go unbounded, run a cancelled worker, report a refusal as an internal error, hand the whole package to the container, let host files in. The suite also caught itself once: an early check passed vacuously and turned red when the stand-in daemon helper was fixed.",
  "journey_edges": "No journey edge changed. J09-E17 (Settings extensions), J09-E19 (enable, pause, resume, disable a staged tool) and J03-E29 (a chart from an approved extension) pass in the browser suites, so a refusal leaves Settings and chat as they were; their captures are in the evidence folder.",
  "documentation": "docs/extension-sdk.md (what the worker confirms before a package runs, and the refusal a caller sees), docs/architecture.md (the dispatcher paragraph), docs/generation-caps.md (the TROUBADOUR_EXTENSION_MAX_* row now names the read-back and the new suite), README.md, SECURITY.md (the record is what the daemon promised; the probe reads the kernel's answer) and CHANGELOG.md under Unreleased. CONTRIBUTING.md needs no change.",
  "security_impact": "Untrusted package code now runs only after the daemon has recorded: no host files, a read-only root filesystem, network mode none, every capability dropped and none added, no-new-privileges, user 65534:65534, log driver none, the declared memory, swap, process and CPU quota values, and the declared duration on an isolated interpreter. A host that applies less is refused by name and no package code runs; an unreadable docker inspect reply is a WorkerError instead of an IndexError or KeyError. Only the entrypoint crosses the boundary and the call value travels on stdin, not in argv (pinned by tests). The daemon, the image and the host kernel and cgroups remain trusted: tests/_extension_docker.py reads the real cgroup values on the host that will run workers.",
  "dependencies": "none",
  "migration": "none - no storage, schema or configuration change. Rollback is reverting 6249632 and 949c450, which returns to a worker that started the container without reading it back. The merge commit 69f61b0 authored no line of its own (its second parent is origin/main), so it changes neither the rollback nor the diff.",
  "limitations": "The live Docker probe (tests/_extension_docker.py IMAGE_ID and tests/test_extension_live.py --live-image IMAGE_ID) was not run here: this VM has no Docker daemon. The unit suite proves the worker asks and refuses; only a real host can prove the kernel applied what the daemon recorded, and SECURITY.md and docs/extension-sdk.md tell the operator to run the probe. A refusal is a failed tool call and a log line; surfacing it in Settings belongs to #173.",
  "limits": "none added or tightened. Every value the read-back compares is a package declaration or one of the four operator maxima already in docs/generation-caps.md; that row's evidence text is updated to name the confirmation, and no new setting means no new ledger row."
}
```

## Changes

Commit `949c450` — `feat(extensions): confirm the container limits before a package runs (#170)`

* `server/extension_worker.py` — the boundary the worker asks for is now stated once as
  module constants (`_NETWORK`, `_USER`, `_NO_NEW_PRIVS`, `_LOG`, `_WORKDIR`, `_TIMEOUT`,
  `_PYTHON`, `_INTERPRETER`) and used by both `_command()` (unchanged argv, so behaviour
  on a healthy host is identical) and the new `_confirm()` read-back; `_cpu_bound()`
  accepts a quota or a quota/period pair; `_create()` turns an unreadable inspect reply
  into `WorkerError`.
* `server/extension_broker.py` — `dispatch` reports a worker refusal as a failed tool call
  naming the boundary; `DockerWorker` now imported once at module level.
* `tests/test_extension_worker.py` (new, 85 checks) — a stand-in daemon that logs every
  argv, reports the configuration its own `create` arguments describe, and lets one
  recorded control be weakened at a time (`FAKE_TAMPER`).
* `tests/_extension_docker.py` — the live probe gains "nothing is created at all above an
  operator maximum" and a docstring saying the run also proves the read-back against a real
  daemon.
* `docs/extension-sdk.md`, `docs/architecture.md`, `SECURITY.md`, `README.md`,
  `docs/generation-caps.md`, `CHANGELOG.md` — what the worker confirms, that the record is
  what the daemon promised and the probe reads the kernel's answer, and the refusal a
  caller sees.

Commit `6249632` — `test(extensions): pin that only the entrypoint crosses the boundary (#170)`

* Asserts the manifest, README and non-entrypoint modules never reach the container, and
  that the call value travels in the piped script rather than in an argv a host process
  could read.

Commit `69f61b0` — `Merge origin/main into work-o-tron/issue-170`

* Brings the branch up to date with `main` (`2c601eb`), which is what the merge brings: nothing
  authored here. `git diff origin/main...HEAD` lists the same 610 added/removed lines as before it.
  It also moves the head off `6249632`, whose one failing check attempt — `PR evidence`, 16:52:41Z,
  before this body carried a block — is recorded against that commit permanently.

## Verification

All commands ran in the worktree on Python 3.12 with `pip install -r requirements.txt httpx`
`playwright` (and apt `iproute2`, `nodejs`, `libatomic1`) (`J` = parallel jobs). Exit code 0 unless stated. Every row was re-run this round on head
`69f61b0` — this branch merged with `origin/main` (`2c601eb`) — and this round's artefacts carry a
`-fix3` suffix.

| command | result |
|---|---|
| `python3 tests/test_extension_worker.py` | `exit=0`, 85 `PASS`, no `FAIL`/`SKIP` |
| `python3 -I scripts/check_pr_evidence.py --body <this description> --title "<the title above>"` (and the same body through `--event`, as CI runs it) | `exit=0` — `PR evidence structure verified.` The `PR evidence` check was red on this PR because the body carried no `pr-evidence` block; the **PR evidence** section above is that block, checked with the script from this branch (byte-identical to `origin/main`, so the job runs the same checker). The same body was verified again this round straight from the pull request over REST, in both the `--body` and CI's `--event` form, and `python3 tests/test_pr_evidence.py` exits 0. That body with **only** its `pr-evidence` block removed exits 1 with the cited job's message, which is the whole of the reported failure (`pr-evidence-check-fix3.log`) |
| checks on head `6249632` | **every check green on its latest attempt**: `CI ok`, `CI no new failures`, `tests (no browser)`, `tests (browser)`, `tests (desktop X11)`, `docs`, `lint`, `static analysis`, `secrets`, `dependencies`, `dependency review`, `conventional title`, `PR evidence`, both `Analyze (…)` runs, `CodeQL` and the J13 journey. `PR evidence` re-ran on each body edit (17:26:39Z, 17:41:19Z, 17:50:10Z, 18:37:27Z) and every one of those attempts is `success`; its only failing attempt is the original 16:52:41Z run, from before the body carried a block (`pr-check-runs-fix3.txt`) |
| head advance off `6249632` | That one failing attempt cannot be repaired in place: it is recorded against `6249632` for good, and a further body edit only adds another attempt next to it. `git merge origin/main` (`2c601eb`) moved the head to `69f61b0`, where the required checks run once, on a title and body the checker accepts. **The merge adds no line to this pull request** — see the two rows below |
| `git diff origin/main...HEAD` before and after that merge | the same 610 added/removed lines (`diff` of the two diffs shows only two `index` header lines, which move because main's own copies of `CHANGELOG.md` and `docs/architecture.md` moved); `git merge-tree --write-tree HEAD origin/main` had reported no conflict |
| `python3 -I scripts/check_pr_evidence.py --commit-message` for each subject on the branch | `exit=0` for all three: `Merge origin/main into work-o-tron/issue-170` is accepted as a generated subject, as are the two conventional ones. `python3 tests/test_commit_subject.py` exits 0 |
| `python3 tests/run_all.py --fast /tmp/ext-fix3 extension` | `exit=0` — 5 suites, 158 pass, 0 fail: `test_extension_worker` 85, `test_extension_packages` 37, `test_extension_runtime` 18, `test_extension_live` 11, `test_extension_lifecycle` 7 (`run_all-fast-extension-fix3.log`) |
| `python3 tests/run_all.py --browser /tmp/extbrowser-fix3 extension` | `exit=0` — 3 suites, 12 pass, 0 fail (`test_extension_grants`, `test_extension_management`, `test_extension_safe_ui`) on Chromium 160 (`run_all-browser-extension-fix3.log`; `shots/extension-safe/*-fix3.png` copied to the evidence folder) |
| `python3 tests/run_all.py --fast /tmp/run-full-fast` (whole fast suite, merged head) | `exit=1` — 172 suites, 3540 pass, 77 fail, 5 skip, 14 suites non-zero |
| same run in a fresh clone checked out as `main` at `2c601eb` | `exit=1` — 171 suites, 3458 pass, 83 fail, 5 skip, **the same 14 suites** non-zero. No suite fails on the branch that main passes, and no suite fails a check main passes; the one suite whose FAIL names differ (`e2e.py`) fails six checks on main and dies earlier on the branch. All 14 need a real sandbox container or outbound network, and this VM has neither. Side by side in `branch-vs-baseline-fix3.md`, from `run_all-fast-full-fix3.log` and `run_all-fast-baseline-fix3.log` |
| `ruff check --select E9,F server agentcore sandboxctl scripts tests` (ruff 0.17.7 here, CI's selection) | `All checks passed!` |
| `python3 -m compileall -q server agentcore sandboxctl scripts tests` | `exit=0` |
| `python3 scripts/check_docs.py` | `TOTAL 6 FAIL 0` |
| `python3 tests/test_docs_gate.py` | `TOTAL 104 FAIL 0` |
| `python3 tests/test_file_sizes.py` | `PASS no tracked file exceeds 1000 lines [585 checked]` |
| `python3 tests/test_commit_subject.py` | `exit=0` — the commit-msg hook accepts the twelve types and generated subjects, so the merge subject passes; `check_pr_evidence.py --commit-message` returns 0 for all three subjects on the branch |
| `python3 /tmp/behaviour_demo.py` | printed the create argv, four refusals and the broker tool result; see `behaviour-demo-fix3.txt` (re-run this round on the merged head) |
| mutation check (`mutation_check.py`, 10 deliberate weakenings of the new code) | 10/10 CAUGHT — including "skip the read-back", "ask for a bridge network", "drop the swap cap", "trust any CPU record", "ignore the operator maxima", "let the reply go unbounded", "run a cancelled worker", "report a refusal as an internal error", "hand the whole package to the container", "let host files in" — re-run on the merged head in `mutation-check-fix3.log`, worktree left clean |

The mutation check matters here: the first version of the suite contained a check that
passed vacuously (the fake daemon logged `create` where the helper expected `docker
create`). Rewriting the helper turned it red; every check in the final suite was then
confirmed red-when-the-implementation-is-weakened.

**Not executed here, and what that means.** This VM has no Docker daemon
(`docker: command not found`, no `/var/run/docker.sock`, no privileges to start one), so
`python3 tests/_extension_docker.py IMAGE_ID` and
`python3 tests/test_extension_live.py --live-image IMAGE_ID` were not run. They remain the
per-host check that the kernel applied what the daemon recorded: the unit suite proves the
worker asks and refuses, the probe proves a real host honours it. `docs/extension-sdk.md`
and `SECURITY.md` say to run the probe on any host that will run workers, because a refusal
names the control the host did not apply. `tests/test_ci_baseline.py` fails in this VM
because the image ships no `python` executable (only `python3`); it fails identically on
the pristine base and passes on this branch once a `python` shim is on `PATH`.

## Evidence

`/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence/`

* `test_extension_worker.log` — the new suite, all 85 checks.
* `behaviour-demo.txt` + `behaviour_demo.py` — end-to-end demo: the create argv for the
  example manifest, a host that applies everything returning `echo-from-the-package`, and
  four hosts (network on, memory ignored, a directory mounted in, duration limit removed)
  refused with `calls ['create','inspect','rm']` — the package never ran. Ends with the
  broker handing the refusal to the model as a failed tool call with the grant intact.
* `mutation_check.py` + `mutation-check.log` — the ten weakenings and that each turns the suite red.
* `run_all-fast-extension-branch.log`, `run_all-browser-extension.log` — extension suites under the project runner.
* `run_all-fast-branch.log`, `run_all-fast-baseline.log`, `run_all-fast-branch-results.json`,
  `run_all-fast-baseline-results.json`, `branch-vs-baseline.md` — whole fast suite, branch vs pristine `origin/main`.
* `static-analysis.log`, `docs-gate.log` — ruff, compileall, `scripts/check_docs.py`.
* `live-docker-probe.md` — what the real-Docker probe covers, why it could not run here, the operator command.
* `acceptance-criteria.md` — each acceptance criterion mapped to code and to the checks that prove it.
* `screenshots/` — `J09-E17-d.png` (Settings → Extensions), `J09-E19-d-light-enabled.png`,
  `J09-E19-d-dark-enabled.png` (granted tool, light and dark), `J03-E29-d-light.png` (chat),
  `375-dark-paused.png` (paused chat at 375 px) from the journey suites.
* `pr-title.txt` — the pull-request title to compose (see below).

Round 2, the `PR evidence` check. `pr-evidence-check.log` runs this branch's
`scripts/check_pr_evidence.py` against the body as published on the pull request at the time
(exit 1, what CI saw) and against this description (exit 0, in both the `--body` form and CI's
`--event` form); `ci-checks-on-head.txt` lists every check on head `6249632`, all green but this
one; `pr-evidence.json` is the block above on its own.

Round 3, the same check after the body was published. `pr-evidence-check-round3.log` runs the
branch's checker against the body fetched back from the pull request (exit 0, `--body` and
`--event`), against this description (exit 0), and against that same body with the `pr-evidence`
block removed (exit 1, the exact message and exit code the cited job printed) — that is the
whole cause, and it is gone. `pr-body-published-on-github.md` and `pr-body-without-block.md` are
those two inputs, and `pr-evidence-failing-job-excerpt.txt` is the cited job's own log lines.
`pr-check-runs-round3.txt` lists every check run on head `6249632` with its attempt timestamps: `PR evidence` failed once, at 16:52:41Z, and succeeded on all three
re-runs that followed the body edit, so all 19 checks on the head are now green. The suites were
re-run again for this round: `test_extension_worker-round3.log` (85 PASS, 0 FAIL, 0 SKIP),
`run_all-fast-extension-round3.log` (5 suites, 158 pass, 0 fail), `static-analysis-round3.log`
(ruff `All checks passed!`, `compileall` exit 0, `check_docs.py TOTAL 6 FAIL 0`,
`test_docs_gate.py TOTAL 104 FAIL 0`, `test_pr_evidence.py` and `test_file_sizes.py` exit 0),
`mutation-check-round3.log` (10/10 CAUGHT, worktree left clean) and
`behaviour-demo-round3.txt` (a healthy host returns `echo-from-the-package`; four weakened hosts
refused with `calls ['create','inspect','rm']`; the broker hands the refusal to the model as a
failed tool call with the grant intact).

This round (`fix-3`), the same check and the head it is recorded against.
`pr-evidence-check-fix3.log` runs the branch's checker on the body as published on the pull request
today — fetched back over REST, checked in `--body` and in CI's `--event` form, exit 0 — on this
description (exit 0), on that body with the `pr-evidence` block removed (exit 1, the cited job's
message) and on each of the three commit subjects on the branch (exit 0 each).
`pr-check-runs-fix3.txt` lists every check run on head `6249632` attempt by attempt: `PR evidence`
failed once, at 16:52:41Z, and succeeded on the four attempts that followed the body edit
(17:26:39Z, 17:41:19Z, 17:50:10Z, 18:37:27Z), so the only failing attempt anywhere on that head is
the historical one. Everything the evidence block quotes was re-run on the merged head
`69f61b0`: `test_extension_worker-fix3.log` (85 PASS, 0 FAIL, 0 SKIP),
`run_all-fast-extension-fix3.log` (5 suites, 158 pass, 0 fail),
`run_all-browser-extension-fix3.log` (3 suites, 12 pass, 0 fail, Chromium 160) with
`screenshots/1280-light-settings-fix3.png`, `screenshots/1280-light-chat-fix3.png`,
`screenshots/1280-light-paused-fix3.png`, `screenshots/1280-dark-settings-fix3.png` and
`screenshots/375-dark-paused-fix3.png`, `run_all-fast-full-fix3.log` and
`run_all-fast-baseline-fix3.log` with `branch-vs-baseline-fix3.md` (branch vs pristine `main` in the
same VM: the same 14 failing suites, none new), `static-analysis-fix3.log` (ruff, `compileall`,
`node --check`), `docs-gate-fix3.log` (`check_docs.py TOTAL 6 FAIL 0`, `test_docs_gate.py TOTAL 104
FAIL 0`, `test_file_sizes.py` 585 files), `mutation-check-fix3.log` (10/10 CAUGHT, worktree clean),
`behaviour-demo-fix3.txt`, and `pr-description-fix3.md` / `pr-evidence-fix3.json` (this description
and its block on its own).

## Open questions

1. **Pull-request title - set.** The pull request is titled
   `feat(extensions): confirm the container limits before a package runs (#170)`
   (`pr-title.txt`, the subject of `949c450`) and `conventional title` is green on it.
   `feat`, so a minor bump: the worker now refuses calls it used to make. In this worktree
   `python3 scripts/pr_title.py --issue 170` still falls back to the issue title, because the
   local `main` ref is behind `origin/main`, so it cannot be used to re-compose it here.
2. **Should a refusal be visible in Settings?** A worker refusal is currently a failed tool
   result in the conversation and a log line. Surfacing "this host did not apply X" in
   **Settings → Extensions** belongs to #173 (management UI) rather than here; say the word
   and I will not open anything, but it seemed worth flagging.
3. **PR evidence block - in the body; the red attempt lives on the retired head.** The
   `pr-evidence` JSON sits under **PR evidence** above, which is what the `PR evidence` check reads;
   this description passes `python3 -I scripts/check_pr_evidence.py` with the title above and the job
   has been green on every run since the block was published (four attempts, latest 18:37:27Z). The
   red run the report cites is the 16:52:41Z `opened` attempt on head `6249632`, which read a body
   that carried no block. GitHub keeps attempts, so that row stays on that commit however the body
   reads now; the head has therefore moved to `69f61b0` - a merge of `origin/main`, no line of this
   diff - where `PR evidence` runs for the first time against an accepted body and reports beside no
   failing attempt. Keep all eleven
   evidence fields plus `issues` and `maintenance` if the body is edited again - the checker
   rejects a missing field, and `N/A`/`TBD` counts as missing. The checklist in #170 is
   unnumbered, so per CONTRIBUTING the mapping uses the issue number and item position:
   `{"issues": {"170": ["170:2", "170:4"]}}`, naming item 2 (isolated worker execution with
   CPU/memory/network limits enforced) and item 4 (unit tests verify isolation boundaries and
   permission enforcement). Items 1 (manifest schema validation) and 3 (registry
   import/export with immutable version artifacts) are already satisfied on `main` by PRs
   #261 and #263 with the checks in `tests/test_extension_packages.py`; with items 2 and 4
   closed here, all four are met and #170 can be closed. New limits: none — the change adds
   no setting and no cap, it verifies the caps the package declared.

### Evidence files

- [acceptance-criteria.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/acceptance-criteria.md?raw=true)
- [behaviour-demo.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-demo.txt?raw=true)
- [behaviour_demo.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour_demo.py?raw=true)
- [branch-vs-baseline.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/branch-vs-baseline.md?raw=true)
- [docs-gate.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/docs-gate.log?raw=true)
- [live-docker-probe.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/live-docker-probe.md?raw=true)
- [mutation-check.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check.log?raw=true)
- [mutation_check.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation_check.py?raw=true)
- [pr-title.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-title.txt?raw=true)
- [run_all-browser-extension.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-browser-extension.log?raw=true)
- [run_all-fast-baseline-results.json](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-baseline-results.json?raw=true)
- [run_all-fast-baseline.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-baseline.log?raw=true)
- [run_all-fast-branch-results.json](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-branch-results.json?raw=true)
- [run_all-fast-branch.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-branch.log?raw=true)
- [run_all-fast-extension-branch.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-extension-branch.log?raw=true)
- [static-analysis.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/static-analysis.log?raw=true)
- [test_extension_worker.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/test_extension_worker.log?raw=true)

---
_Opened by Work-O-Tron._