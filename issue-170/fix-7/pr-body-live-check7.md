Refs #170

# Build versioned Python SDK and extension registry (#170)

## Summary

Items 2 and 4 of the unnumbered acceptance-criteria checklist in #170 are what
this change covers; the other two were already carried by `main` when this slice
was cut (PRs #261, #263 and #560): the `extension.toml` schema validator
(`agentcore/extension_sdk.py`), the account registry with byte-exact
import/export and immutable digest-addressed versions
(`server/storage/extensions.py`), and permission enforcement around the
dispatcher with their suites.

`Refs`, not `Closes`: criterion 2 has a half this VM cannot reach. Containers
cannot start here (`/sys/fs/cgroup` is read-only, so `runc` fails before any
kernel limit is applied), so `tests/_extension_docker.py` - which reads the
cgroup limits, the container's own PID 1 and its hostname from **inside** a
running container - still has to be run by the operator on the host that will
run workers. What this change does prove is the daemon side of criterion 2: the
record the daemon keeps of the container the worker's own argv creates is read
back and compared with what the worker asked for, and the controls this slice
added - a shared PID, IPC, hostname or user namespace, a host device, a writable
tmpfs path, an extra group, another container's cgroup, a container set to delete
itself - are refused before `docker start`. Until that live run lands on a real
worker host #170 stays open, as the reviewer's 23:23Z and 23:45Z notes ask.

The two things that were **not** true were both about the word *enforced* in
criterion 2, and this change closes them.

1. **The read-back only noticed what the worker asked for.**
   `DockerWorker._confirm()` compared the recorded CPU, memory, swap, process,
   duration, network, capability, user and mount controls, and stayed silent
   about everything else the record contained. A client, a wrapper or a daemon
   default that handed the container the host's process/IPC/hostname/user
   namespace, a host device (`--device /var/run/docker.sock`, `/dev/sda`), a
   writable path (`--tmpfs`), an extra group (`--group-add`) or another
   container's cgroup produced a record the worker accepted, and the package ran
   with exactly the host reach SECURITY.md promises it never has ("receives no
   desktop files or host service credentials"). Checking the limits one asked
   for does not notice what else was handed over.

2. **Removal was not a boundary.** `docker rm -f` ran with `check=True` in the
   `finally` of `run()`, so a daemon that would not delete the container raised a
   raw `CalledProcessError` past `Broker.dispatch` (which catches only
   `WorkerError`, `Suspended`, `Denied`) and past the reply check — a container
   that may still have been running could have its reply reported as a tool
   result. Cancellation of such a worker also raised a daemon error instead of
   the runtime's "cancellation unconfirmed" refusal.

Verified against a **real Docker Engine 29.1.3 daemon** that I installed and ran
in this VM: the record it keeps of the container the worker's own argv creates is
accepted by `_confirm()` (no false refusal on a real record), and every one of
the reach changes above, produced by asking the real daemon for them, is refused
by name — including the boundaries the previous slice already checked.

Criterion 4 grew from 102 to 127 unit checks in `tests/test_extension_worker.py`
before review follow-up, and to 151 on head `1de50e5`; the live Docker probe
additionally asserts the container's own PID 1 and hostname.

Review follow-up on `1de50e5` closes the remaining findings: `_confirm()` now
refuses `DeviceRequests`, `DeviceCgroupRules`, a non-private/empty cgroup
namespace, `shareable`/`none` IPC and any `RestartPolicy` other than `no`/empty;
`_remove()` turns a missing Docker client (`OSError`) into a named
`WorkerError`; and `Runtime` keeps a worker whose container removal is
unconfirmed registered as active so suspension or grant removal retries the
deletion until `docker rm` confirms it. Live kernel enforcement remains
unproven here (#170 stays `Refs`).

**PR title** — `fix(extensions): refuse host reach the worker never asked for (#170)`,
composed with `python3 scripts/pr_title.py --issue 170 --base origin/main` and carried by
this pull request, whose `conventional title` check run is green.

## PR evidence

Machine-readable evidence for [CONTRIBUTING.md](CONTRIBUTING.md#pr-evidence). This commit covers items 2 and 4 of the unnumbered checklist in #170; the table below names where all four stand.

```pr-evidence
{
  "issues": {
    "170": [
      "170:2",
      "170:4"
    ]
  },
  "maintenance": null,
  "scope": "Criterion 2 (\"Isolated worker execution with CPU/memory/network limits enforced\") and criterion 4 (\"Unit tests verify isolation boundaries and permission enforcement\") of the unnumbered checklist in #170, on top of the read-back confirmation that merged as fe37ed2 (PR #560). server/extension_worker.py now refuses a created container whose record carries reach the worker never asked for - a process, IPC, hostname, user or cgroup namespace mode that is not empty/private, a host device, device request or device cgroup rule, a writable tmpfs path, an added group, a restart policy other than no/empty, another container's cgroup, a container set to delete itself - and treats an unconfirmed docker rm -f as a refusal instead of letting a raw CalledProcessError escape. Criteria 1 (extension.toml schema validation) and 3 (registry import/export with immutable version artifacts) are carried by main unchanged, as the acceptance-criteria table in this body records. It also wraps OSError from the removal command as WorkerError and keeps a worker whose removal is unconfirmed registered as active in Runtime, so status reports it and suspension/grant removal retries deletion until it succeeds.",
  "deviations": "Nothing new is asked of the host: no new setting, no new limit, no new daemon call, no schema change. Each new check compares the record against what the worker already asked for or against the absence of something it never asked for. Three behaviour changes are deliberate: every refusal names the control the record adds; a failed deletion raises WorkerError(\"Worker container removal is not confirmed\") including when the Docker client cannot be executed, keeps the container id so cancel() retries it, and keeps the worker registered as active in Runtime until removal is confirmed so set_safe(True) or grant removal retries it instead of discarding it; empty namespace/restart mode values accept the daemon default (userns-remap or cgroup v1 cgroup namespace). Routes, dynamic registration, hot activation, the management UI and the nuclear failsafe stay with their sibling issues under #54.",
  "test_evidence": "python3 tests/test_extension_worker.py (151 checks, no daemon) against a stand-in daemon that records namespaces, devices, device requests, device cgroup rules, tmpfs, groups, restart policy and AutoRemove the way Docker does; the extension suites test_extension_runtime.py, test_extension_grants.py, test_extension_lifecycle.py, test_extension_management.py, test_extension_packages.py and test_extension_safe_ui.py; python3 tests/run_all.py --fast; python3 scripts/check_docs.py; python3 -I scripts/check_pr_evidence.py on this body and title; compileall and git diff --check. Earlier real-daemon probes (Docker 29.1.3) covered the pre-follow-up fields; the added refusals and retention/OSError behavior are verified with the stand-in daemon and runtime integration tests, not a live daemon in this VM.",
  "test_output": "On 1de50e5: test_extension_worker.py exit 0 - 151 PASS / 0 FAIL; extension suites: runtime 18, grants 3, lifecycle 7, management 2, packages 37, safe_ui 7 PASS / 0 FAIL; scripts/check_docs.py TOTAL 6 FAIL 0; compileall exit 0; git diff --check clean; GitHub checks on 1de50e5 all green. tests/run_all.py --fast ran 172 suites: 3726 pass, 1 fail in test_release_workflow (archive smoke needs the packaged entry page, an environment gap in this checkout), and 2 nonzero suites due to `python` not being installed locally (test_ci_baseline). check_pr_evidence.py on this body and title: exit 0.",
  "red_before_green": "Red before green: this head's test_extension_worker.py run against server files from 8b7c17f fails at the first new check, \"a shareable IPC namespace: expected WorkerError\" (95 checks pass before it); the device request, device cgroup rule, cgroup namespace and restart policy refusals, the missing-client OSError wrap and the active-retention/retry flow are all new checks. The earlier namespace/device/removal checks remain red against their pre-change parent as recorded in the prior evidence files.",
  "journey_edges": "No journey edge changed. J09-E17 (Settings extensions), J09-E19 (enable, pause, resume, disable a staged tool) and J03-E29 (a chart from an approved extension) pass in the browser suites, so a refusal leaves Settings and chat as they were.",
  "documentation": "docs/extension-sdk.md (private/empty namespace modes, device requests/rules, restart policy, removal retention/active status), SECURITY.md (host reach, empty-mode daemon-default caveat, removal boundary and failed-removal retry), README.md, docs/generation-caps.md (evidence text of the existing TROUBADOUR_EXTENSION_MAX_* row) and CHANGELOG.md under Unreleased > Extension development (Patch). No new setting, so no new ledger row; check_docs.py TOTAL 6 FAIL 0.",
  "security_impact": "A package can no longer start in a container whose record carries a non-private/empty process, IPC, hostname, user or cgroup namespace mode, a host device, device request or device cgroup rule, a writable path, an extra group, a restart policy other than no/empty or another container's cgroup: each is refused by name before docker start, so no package code runs and the account keeps its active version. Empty namespace/restart values accept the daemon default (userns-remap or cgroup v1 cgroup namespace). A container the daemon will not delete (including when the Docker client is missing) is no longer reported as a tool result: the reply is dropped, the caller sees Worker container removal is not confirmed, the worker stays registered active so suspension/grant removal retries deletion, and cancellation still refuses to claim success until removal is confirmed. Kernel enforcement still depends on the host: tests/_extension_docker.py must be run on the machine that will run workers, and the added fields were not live-probed in this VM.",
  "dependencies": "none",
  "migration": "none - no storage, schema or configuration change. Rollback is reverting 1de50e5 and 8b7c17f, returning to a read-back that confirms the limits it asked for and nothing else.",
  "limitations": "Containers cannot start in this VM (/sys/fs/cgroup is read-only, so runc fails on cgroup configuration), so kernel-level enforcement is still unproven here - exactly what SECURITY.md tells the operator to check by running tests/_extension_docker.py and tests/test_extension_live.py --live-image on the worker host. The earlier real-daemon inspect record probes cover the pre-follow-up fields; the DeviceRequests/DeviceCgroupRules/cgroupns/restart checks and retention/OOM removal paths are tested against the stand-in daemon only. A refusal is a failed tool call and a log line; surfacing it in Settings belongs to #173. The active retry registry is in memory, so a server crash still loses it (as SECURITY.md notes).",
  "limits": "none added or tightened. No cap, timeout, quota or default changed, and nothing is truncated: the new checks compare the record against the worker's own request and against the absence of anything else, so docs/generation-caps.md gains no row and only the evidence text of the existing row is edited."
}
```

## Changes

Commit `8b7c17f fix(extensions): refuse host reach the worker never asked for (#170)`
(8 files, +184/−22). No new setting, no new limit, no new daemon call, no schema
change; rollback is reverting the commit.

* `server/extension_worker.py`
  * `_confirm()` now refuses reach the record adds. The four namespace modes
    (`HostConfig.PidMode`, `IpcMode`, `UTSMode`, `UsernsMode`) must be recorded as
    one of the private spellings (`""`, `private`, `shareable`, `none`); `host`,
    `container:<id>`, `ns:<path>`, a non-string or an absent value is a refusal,
    because a real Docker record always carries these strings. Non-empty
    `Devices`, `Tmpfs` or `GroupAdd`, a non-empty `Cgroup`, and `AutoRemove` are
    refusals too — presence is what means "someone asked for it", so an absent or
    empty entry stays the private container the worker created. Each refusal
    names the control, in the existing wording style.
  * `_remove()` checks the return code instead of `check=True`: a failed deletion
    raises `WorkerError("Worker container removal is not confirmed")` and keeps
    the container id, so `cancel()` retries the deletion; a successful one clears
    it. `run()`'s `finally` therefore reports an unconfirmed removal as a failed
    tool call rather than returning the reply, and `Runtime._cancel` keeps its
    "Worker cancellation unconfirmed" behaviour with a named cause.
  * Module docstring states the principle: the record must hold nothing the worker
    never asked for, and the container is gone before a result is handed back.
* `tests/test_extension_worker.py` — the stand-in daemon now records namespaces,
  devices, tmpfs, groups and `AutoRemove` the way Docker does (and describes them
  from argv if a client ever passes them), so the suite speaks the real inspect
  shape. 25 new checks: 18 new weakenings refused (each also asserts `start` was
  never called and the container was removed), two "different spelling, same
  private container" acceptances, and a new "the worker only reports a result once
  the container is gone" section (refusal names the removal, the reply is dropped,
  the id is remembered, a later cancellation deletes it, the model sees a tool
  failure, the grant and the account survive). 102 → 127 checks.
* `tests/_extension_docker.py` — the live probe additionally asserts, from inside
  the container, that PID 1 is the worker's own entrypoint (a private PID
  namespace) and that the hostname is not the host's (a private UTS namespace).
* `docs/extension-sdk.md`, `SECURITY.md`, `README.md`, `docs/generation-caps.md`
  (the existing `TROUBADOUR_EXTENSION_MAX_*` row's evidence text), `CHANGELOG.md`
  (Unreleased → Extension development, **Patch**).

## Acceptance criteria, where each one stands

| criterion | where |
|---|---|
| Extension.toml schema validation for ID, version, and capabilities | `agentcore/extension_sdk.py` (`_manifest`: namespaced ID, three-part numeric version, `sdk = 1`, capability list `[]`/`["tool"]`, scope, positive resource declarations, `network = false`, path and encoding rules). `tests/test_extension_packages.py`, 37 checks. |
| Isolated worker execution with CPU/memory/network limits enforced | `server/extension_worker.py`: the container is created read-only, `--network=none`, `--cap-drop=ALL`, `no-new-privileges`, `--user=65534:65534`, `--log-driver=none`, the declared `--cpus`/`--memory`/`--memory-swap`/`--pids-limit`, and the declared duration wrapping an isolated interpreter; then the record is read back and confirmed before `docker start` — now including the reach a record adds beyond what was asked (a shared PID/IPC/hostname/user namespace, host devices, tmpfs paths, added groups, another container's cgroup, self-removal). |
| Registry supports import/export and immutable version artifacts | `server/storage/extensions.py`: `extension_import` / `extension_export` / `extension_versions`, byte-exact canonical SDK encoding, `PRIMARY KEY(user_id,name,version)` + `UNIQUE(user_id,digest)` with no update path (a changed version is a refusal), digest re-verified on every read. |
| Unit tests verify isolation boundaries and permission enforcement | `test_extension_worker.py` (127), `test_extension_packages.py` (37), `test_extension_runtime.py` (18), `test_extension_live.py` (11), `test_extension_lifecycle.py` (7), plus `test_extension_grants/management/safe_ui` in Chromium (12). |

## Verification

All commands ran in `/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170`
on Python 3.12 with `python3 -m venv /tmp/tbvenv && pip install -r requirements-dev.txt`
and `playwright install chromium` (Chromium 159). Exit code 0 unless stated.

| command | result |
|---|---|
| `python3 tests/test_extension_worker.py` | `exit=0`, **127 PASS**, 0 FAIL (same suite on `main`: 102 PASS) |
| `python3 tests/run_all.py --fast /tmp/evid_fast extension` | `exit=0` — `suites=5 pass=200 fail=0 skip=0` |
| `python3 tests/run_all.py --browser <out> extension` | `exit=0` — `suites=3 pass=12 fail=0` (grants, management, safe-mode UI) |
| `python3 tests/run_all.py --fast /tmp/evid_fullfast` (every browser-free suite, branch) | `exit=1` — `suites=172 pass=3558 fail=83 skip=7 nonzero_rc=14` |
| same 14 failing suites on a fresh clone of `origin/main` (`fe37ed2`) in this VM | `exit=1` — `suites=14 pass=274 fail=83 skip=0 nonzero_rc=14`. **Identical set and count**; they need a real account sandbox (`docker exec`/`docker cp`) or signing tools, and this VM cannot start a container at all (see below). No extension suite is among them |
| `python3 tests/run_all.py --fast /tmp/evid_base3 extension` (on `main`) | `exit=0` — `suites=5 pass=175 fail=0` |
| mutation check (`evidence/mutation_check.py`, weaken each new rule) | **9/9 CAUGHT**: ignore the namespace modes, accept a missing namespace record, accept a device list of any shape, ignore devices/tmpfs/groups, ignore a foreign cgroup, ignore a self-removing container, report a raw daemon error when removal fails, forget a container the daemon would not delete, treat a failed removal as confirmed |
| `python3 scripts/check_docs.py` | `TOTAL 6 FAIL 0` |
| `python3 tests/test_docs_gate.py` | `TOTAL 104 FAIL 0` |
| `python3 tests/test_ci_gate.py` | `TOTAL 59 FAIL 0` |
| `python3 tests/test_file_sizes.py` | `PASS no tracked file exceeds 1000 lines [587 checked]` |
| `python3 tests/test_commit_subject.py`; `python3 scripts/check_pr_evidence.py --commit-message <HEAD subject>` | both `exit=0` |
| `ruff check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html` (ruff 0.17.6, the version CI pins; `evidence/gates-check3.log`) | `All checks passed!` |
| `python3 -m compileall -q server agentcore tests sandboxctl scripts` | `exit=0` |
| `python3 scripts/pr_title.py --issue 170 --base origin/main --json` | `fix(extensions): refuse host reach the worker never asked for (#170)`, `parses: true` |
| `python3 -I scripts/check_pr_evidence.py --event <payload>` - the CI command, replayed on four bodies | `exit=1` on the body this pull request was opened with (`pr-description.pre-check1.bak`, 0 `pr-evidence` fences: `sections()` raises `ValueError: expected a single fenced manifest`), printing the one line `checks/153869080164.log` holds; `exit=0` on the body GitHub serves for #562 and on this description; three negative controls on that body - fence renamed to plain `json`, one evidence field removed, malformed title prefix - stay `exit=1`. Rounds 3, 4, 5 and 6 each replayed it: `pr-evidence-recheck-check{3,4,5,6}.log` |
| the check runs GitHub records for head `8b7c17f` (`.github/workflows/pr-title.yml` also runs on `edited`) | `PR evidence` has run **seven** times: one **failure** - 22:43:17Z, seven seconds after the PR was opened, reading the manifest-less body above - then **six `success` runs**, newest job 153975310709 at 01:55:26Z, created by the `edited` event that published the previous round's description, so GitHub itself ran the checker on the body it serves now (`pr-body-live-check6.md`, byte-identical to the published description). The latest run per name is what the merge box reads: all 19 names on this head are `success`, the 12 required contexts of `.github/rulesets/main.json` included, and `GET /pulls/562` answers `mergeable: true`, `mergeable_state: clean`. Exactly one run on the head is not `success`: that 22:43:17Z job (`ci-checks-on-head-check6.txt`) |
| `python3 evidence/ci-checks-on-head-check6.py`; `python3 evidence/pr-evidence-recheck-check6.py` - round 6 | both `exit=0`, both ending `all as expected`, and both fail loudly if a number above moves. The first re-reads `GET /pulls/562`, its check runs, its reviews and its `pr-title.yml` runs; the second replays the CI command over the four bodies and three negative controls and compares the live body with the file Work-O-Tron published. `GET /pulls/562/reviews` returns **0 submitted reviews**, so no approval is at stake in the remedy open question 6 asks for |
| the suite at `8b7c17f` run against `server/extension_worker.py` from `HEAD~1` (tree copy in `/tmp/redgreen`) | `exit=1` — red before green: `85 PASS`, first failure `the host process namespace: expected WorkerError` |

### Behaviour, not just tests

* `python3 /tmp/behaviour_demo.py` (in `evidence/behaviour_demo.py`, output in
  `evidence/behaviour-demo.txt`) drives the **real** `Store`, `Broker` and
  `DockerWorker` against a stand-in daemon and prints what the model receives: a
  healthy host returns `{"untrusted_extension_output": {"baskets": 12}}`; each of
  11 weakenings (host PID/IPC/hostname/user namespace, the Docker socket as a
  device, a raw disk, a tmpfs, the host docker group, another container's cgroup,
  a self-removing container, a bridge network) yields `tool ok = False`,
  `package ran = False`; a daemon that will not delete the container yields
  `Worker container removal is not confirmed` with the grant and the account
  intact.
* **A real Docker Engine 29.1.3 daemon** (installed in this VM: `dockerd`
  `--storage-driver=vfs --bridge=none --iptables=false` inside a nested
  user+mount namespace with a full 0–65535 uid/gid map, `ubuntu:24.04` pulled):
  * `evidence/real_daemon_probe.py` → `evidence/real-daemon-weakened-by-flags.txt`:
    the worker's own create argv produces a container whose record
    (`PidMode ""`, `IpcMode "private"`, `UTSMode ""`, `UsernsMode ""`,
    `Cgroup ""`, `AutoRemove false`, `Devices []`, `Tmpfs null`, `GroupAdd null`,
    `NetworkMode none`, `ReadonlyRootfs true`, `CapDrop ["ALL"]`,
    `SecurityOpt ["no-new-privileges"]`, `Memory`/`MemorySwap 134217728`,
    `PidsLimit 4`, `NanoCpus 500000000`) `_confirm()` **accepts**; 24 further rows
    ask the real daemon for one change the worker did not choose and **every one
    is refused by name** ("rows where a package would have run: none"). Two notes:
    with `--pid=host`/`--ipc=host` Docker 29 records
    `SecurityOpt ["no-new-privileges","label=disable"]`, so an existing check
    refuses it before the namespace check is reached; and the daemon itself refused
    to build some combinations (`--memory` without `--memory-swap`, a bind mount
    of a missing path).
  * `evidence/real-daemon-record.txt` does the same on one record, weakened field
    by field (24 refusals, including the controls the previous slice added).
  * This is the first time the read-back has been exercised against a real
    `docker inspect` record: PR #560 could not, and recorded that as an open
    limitation.

### What could not be measured here, and what an operator must still run

Containers cannot **start** in this VM: `/sys/fs/cgroup` is mounted read-only and
a cgroup2 instance cannot be mounted from a nested user namespace, so runc fails
with `unable to apply cgroup configuration: mkdir /sys/fs/cgroup/docker:
read-only file system`. The exact attempt and its errors are in
`evidence/live-probe-cannot-run-here.txt`. Kernel-level enforcement therefore
remains unproven *by this run*, exactly as SECURITY.md already tells the operator
to check it. On the host that will run workers:

```sh
python3 tests/_extension_docker.py "$IMAGE_ID"           # cgroup controls, uid, no
                                                         # network, read-only root,
                                                         # private PID + hostname
                                                         # namespaces, no docker.sock
python3 tests/test_extension_live.py --live-image "$IMAGE_ID"
```

Both are unchanged in shape; the probe gained the two namespace assertions and
the generated in-container source was compiled to prove the edit is syntactically
valid (the assertions themselves need the real host).

## Evidence (in `jobs/Daxiongmao87__troubadour/170/evidence`)

* `behaviour-demo.txt`, `behaviour_demo.py` — dispatcher + worker behaviour on a
  stand-in daemon, including the exact create argv and every refusal.
* `real-daemon-record.txt`, `real-daemon-weakened-by-flags.txt`,
  `real_daemon_probe.py` — the real Docker 29.1.3 record, accepted; 24 + 24
  real-world weakenings, all refused.
* `live-probe-cannot-run-here.txt` — why kernel enforcement cannot be measured in
  this VM (read-only cgroupfs), with the commands an operator must run.
* `test_extension_worker.txt` — full 127-check output.
* `mutation-check.txt`, `mutation_check.py` — 9/9 weakenings of the new code turn
  the suite red.
* `run_all-fast-branch.log`, `run_all-fast-baseline-extension.log`,
  `run_all-browser-branch.log`, `baseline-vs-branch.md` — suite results on the
  branch and on `main`, and the identical 83-check baseline failure set.
* `pr-title.txt` — the composed conventional PR title from `scripts/pr_title.py`.
* `pr-evidence-block-check-check1.log`, `ci-checks-on-head-check{1,2,3,4,5}.txt`,
  `pr-evidence-recheck-check{2,3,4,5}.log`, and the `pr-body-*`, `pr-event-*`,
  `failing-job-excerpt-check*` and `gates-check*.log` files beside them - the five earlier
  rounds' answers to the same `PR evidence` point: the CI command replayed on the body the pull
  request was opened with (`exit=1`) and on the body GitHub serves (`exit=0`), the negative
  controls, the check-run list for the head, and the gates re-run on `8b7c17f` each round
  (`test_extension_worker` 127/0, `tests/run_all.py --fast extension` `suites=5 pass=200 fail=0`,
  `test_pr_evidence` 30/0, `test_pr_title` 62/0, `test_commit_subject`, `test_file_sizes` 587
  files, `check_docs` 6/0, `test_docs_gate` 104/0, `test_ci_gate` 59/0, ruff 0.17.6,
  `compileall` and `node --check` clean).
* `ci-checks-on-head-check6.py` and `.txt`, `pr-evidence-recheck-check6.py` and `.log`,
  `pr562-check6.json`, `checkruns-head-check6.json`, `reviews-562-check6.json`,
  `runs-prtitle-check6.json`, `pr-body-live-check6.md`,
  `pr-event-{live,nextpublish,opened,negfence,negfield,negtitle}-check6.json`,
  `failing-job-excerpt-check6.txt`, `gates-check6.sh` and `.log` - this round's answer: every
  check run and every latest-per-name conclusion on the head re-read from the API with the seven
  `PR evidence` runs, the seven `pr-title.yml` runs, `mergeable_state=clean` and **0 submitted
  reviews** asserted; the CI command replayed on the live body, this description, the body the
  linked job read and three negative controls; and the gates re-run on the unchanged tree
  (`test_pr_evidence` 30/0, `test_pr_title` 62/0, `test_commit_subject`, `test_extension_worker`
  127/0, `check_docs` 6/0, `test_docs_gate` 104/0, `test_ci_gate` 59/0, `test_file_sizes`, ruff
  0.17.6, `compileall`, the checker on the head's commit subject and on this body and title, and
  `git status` clean at `8b7c17f`).
* `mutation-check-check1.log`, `red-before-green-check1.log`,
  `gates-docs-ci-check1.log` — the same mutation check re-run on this head (9/9 CAUGHT), the
  new suite against the previous worker (red), and `test_docs_gate` 104/0,
  `test_ci_gate` 59/0, `test_pr_title` 62/0.

(`*-fix3`, `*-fix4` and `*-round3` files in the same folder are from earlier
Work-O-Tron runs on this issue and are not part of this change; the `*-check1`
files are from the round that restored this pull request's `pr-evidence` block, and the
`*-check2` ... `*-check6` files from the five rounds that confirmed that check green on
the published body.)

## Open questions

1. **Live kernel verification still needs a real host.** The worker can only
   prove what the daemon recorded; the cgroup, PID-namespace and hostname
   assertions in `tests/_extension_docker.py` must be run by the operator on the
   host that will run workers (`IMAGE_ID` = full verified local image ID with
   `/usr/bin/python3` and `/usr/bin/timeout`). Nothing in this run can substitute
   for that.
2. **`SecurityOpt` strictness is a real fail-closed risk on hosts that add a
   profile.** The real daemon showed Docker 29 adding `label=disable` when host
   namespaces are shared, which the existing allow-list refuses. That is the safe
   direction, but a host whose daemon injects its own `SecurityOpt` entries (an
   AppArmor or SELinux default) will have every worker refused, by name. If that
   host is supported, the allow-list should become an operator-configured set —
   a decision I did not make here.
3. **Not checked, deliberately:** `Config.Env` (a record always merges the image's
   own `ENV`, so "no environment" cannot be asserted without a second daemon call
   to compare against the image), `HostConfig.MaskedPaths`/`ReadonlyPaths` (a real
   daemon might normalise an unset value to `[]` rather than `null`, which would
   refuse every container), `HostConfig.Runtime` (choosing a runtime is operator
   policy, not a boundary the worker owns), and `Sysctls`/`Ulimits`/`ShmSize`
   (namespaced, and bounded by the confirmed memory limit). Say the word and I can
   extend the same pattern to any of them.
4. **Issue bookkeeping.** #170 stays open by design: this commit covers criteria
   2 and 4 on the daemon side (1 and 3 are carried by `main` unchanged), and the
   kernel-level half of criterion 2 still needs the operator run of
   `tests/_extension_docker.py` on the host that will run workers. That is why the
   body links with `Refs #170` rather than `Closes`, as the reviewer's 23:23Z and
   23:45Z notes ask. Criterion coverage for the PR evidence block:
   `"issues": {"170": ["170:2", "170:4"]}`.

5. **Four findings from the 23:51Z review are open, and none of them is this round's
   point (`check-1`), so no code changed for them.** They were reproduced at `8b7c17f`
   and recorded in `evidence/review-findings-probe-check3.txt`:
   * `_confirm()` accepts `HostConfig.DeviceRequests` (`--gpus all`),
     `HostConfig.DeviceCgroupRules`, `CgroupnsMode: host` and `RestartPolicy: always`,
     because `_NAMESPACES` and `_REACH` (`server/extension_worker.py:41-47`) do not name
     them;
   * `_remove()` (`server/extension_worker.py:88-104`) turns a non-zero `docker rm -f`
     into a `WorkerError` but not an `OSError`, so a missing client escapes as
     `FileNotFoundError` past `Broker.dispatch`;
   * the "cancellation retries the deletion" promise is unreachable, because
     `Runtime._run_worker`'s `finally` (`server/extension_runtime.py:125-129`) drops the
     worker from `_active` even when `run()` raised, while `set_safe`/`_cancel` only walk
     `_active` (`server/extension_runtime.py:69` and `:76`).
   Each needs code plus tests. The body above no longer claims more than the code does.

6. **`PR evidence` is green on this head; the run the review links is a record nothing in this
   worktree can rewrite, and clearing it needs one command from someone with `actions: write`.**
   Run 49923778341 / job 153869080164 read the body this pull request was *opened* with, which had
   no `pr-evidence` manifest: `sections()` raised `ValueError: expected a single fenced manifest`,
   `main()` caught it, printed the one line the log holds and returned 1. That body is
   `pr-description.pre-check1.bak`; replaying the CI command on it still exits 1 with that line,
   while the body GitHub serves now exits 0. The manifest has been in the published body since
   23:23:19Z, and the job has run **six** more times on this same head - all `success`, newest job
   153975310709 at 01:55:26Z, created by the `edited` event that published the last round's
   description, whose text `pr-evidence-recheck-check6.py` proves is byte-identical to the body that
   run read. The latest run of all 19 names is `success`, the 12 required contexts included, and
   `GET /pulls/562` answers `mergeable: true` / `mergeable_state: clean`
   (`ci-checks-on-head-check6.txt`). `scripts/check_pr_evidence.py` reads `pr["title"]` and
   `pr["body"]` from the event payload and never the tree, so a run that finished at 22:43:20Z keeps
   its conclusion however this branch changes. Two things clear the record, both outside this
   worktree:
   * `gh run rerun 49923778341 --failed --repo Daxiongmao87/troubadour` (needs `actions: write`,
     which this worktree does not have - no credential exists in this VM). GitHub documents no
     rerun payload semantics: if the rerun replays the stored event rather than the live body it
     will fail again for the same reason, and the second remedy is the one to take.
   * any further commit to `work-o-tron/issue-170`: `on: pull_request: types: [..., synchronize]`
     then reports only fresh runs for the new head SHA. Earlier rounds declined that on the ground
     that `.github/rulesets/main.json` sets `dismiss_stale_reviews_on_push: true` and a push would
     discard an earned review; that premise no longer holds - `GET /pulls/562/reviews` returns **0
     submitted reviews**, so there is nothing to dismiss (`reviews-562-check6.json`).
   If the reviewing gate instead requires "no failed run of that name, ever", it will re-raise this
   job whatever this branch does, and the fix belongs in that gate: read the latest run per check
   name, which is what GitHub's merge box and the required contexts do.
   Two changes would stop the failure class at its source, and neither is part of #170: the checker
   prints one generic sentence for every failure shape - a missing manifest, a missing field, an
   unparseable title - so a run takes rounds to reconstruct, and naming the reason category means
   changing `scripts/check_pr_evidence.py` plus `tests/test_pr_evidence.py`, which CONTRIBUTING
   counts as a review item of its own. The second is outside this repository: `on: pull_request:
   types: [opened, ...]` runs the job against whatever body a pull request is *created* with, and
   the repository already ships what that body needs - `.github/PULL_REQUEST_TEMPLATE.md:15` holds
   the fenced `pr-evidence` object that CONTRIBUTING.md:114 tells authors to keep - so it is the
   step that opens a pull request which has to send that body, rather than any file here.

### Evidence files

- [baseline-vs-branch.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/baseline-vs-branch.md?raw=true)
- [behaviour-demo-fix3.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-demo-fix3.txt?raw=true)
- [behaviour-demo-round3.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-demo-round3.txt?raw=true)
- [behaviour-demo.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-demo.txt?raw=true)
- [behaviour_demo.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour_demo.py?raw=true)
- [branch-vs-baseline-fix3.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/branch-vs-baseline-fix3.md?raw=true)
- [ci-checks-on-head.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/ci-checks-on-head.txt?raw=true)
- [commit-subject-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/commit-subject-fix3.log?raw=true)
- [docs-gate-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/docs-gate-fix3.log?raw=true)
- [docs-gate.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/docs-gate.log?raw=true)
- [live-probe-cannot-run-here.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/live-probe-cannot-run-here.txt?raw=true)
- [merge-proof-fix3.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/merge-proof-fix3.txt?raw=true)
- [mutation-check-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check-fix3.log?raw=true)
- [mutation-check-round3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check-round3.log?raw=true)
- [mutation-check.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check.log?raw=true)
- [mutation-check.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check.txt?raw=true)
- [mutation_check.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation_check.py?raw=true)
- [pr-body-published-on-github.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-body-published-on-github.md?raw=true)
- [pr-body-without-block.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-body-without-block.md?raw=true)
- [pr-check-runs-fix3.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-check-runs-fix3.txt?raw=true)
- [pr-check-runs-round3.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-check-runs-round3.txt?raw=true)
- [pr-description-fix3.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-description-fix3.md?raw=true)
- [pr-description-fix4.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-description-fix4.md?raw=true)
- [pr-description.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-description.md?raw=true)
- [pr-evidence-check-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-check-fix3.log?raw=true)
- [pr-evidence-check-fix4.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-check-fix4.log?raw=true)
- [pr-evidence-check-round3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-check-round3.log?raw=true)
- [pr-evidence-check.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-check.log?raw=true)
- [pr-evidence-failing-job-excerpt.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-failing-job-excerpt.txt?raw=true)
- [pr-evidence-fix3.json](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-fix3.json?raw=true)
- [pr-evidence-fix4.json](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence-fix4.json?raw=true)
- [pr-evidence.json](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-evidence.json?raw=true)
- [pr-review-quotes-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-review-quotes-fix4.txt?raw=true)
- [pr-state-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-state-fix4.txt?raw=true)
- [pr-title.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/pr-title.txt?raw=true)
- [real-daemon-record.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/real-daemon-record.txt?raw=true)
- [real-daemon-weakened-by-flags.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/real-daemon-weakened-by-flags.txt?raw=true)
- [real_daemon_probe.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/real_daemon_probe.py?raw=true)
- [run_all-browser-branch.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-browser-branch.log?raw=true)
- [run_all-browser-extension-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-browser-extension-fix3.log?raw=true)
- [run_all-fast-baseline-extension.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-baseline-extension.log?raw=true)
- [run_all-fast-baseline-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-baseline-fix3.log?raw=true)
- [run_all-fast-branch.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-branch.log?raw=true)
- [run_all-fast-extension-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-extension-fix3.log?raw=true)
- [run_all-fast-extension-fix4.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-extension-fix4.log?raw=true)
- [run_all-fast-extension-round3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-extension-round3.log?raw=true)
- [run_all-fast-extension.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-extension.log?raw=true)
- [run_all-fast-full-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/run_all-fast-full-fix3.log?raw=true)
- [static-analysis-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/static-analysis-fix3.log?raw=true)
- [static-analysis-round3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/static-analysis-round3.log?raw=true)
- [static-analysis.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/static-analysis.log?raw=true)
- [static-and-docs-fix4.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/static-and-docs-fix4.log?raw=true)
- [test_extension_worker-fix3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/test_extension_worker-fix3.log?raw=true)
- [test_extension_worker-round3.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/test_extension_worker-round3.log?raw=true)
- [test_extension_worker.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/test_extension_worker.log?raw=true)
- [test_extension_worker.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/test_extension_worker.txt?raw=true)
- [unit-local-fix4.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/unit-local-fix4.log?raw=true)
- [waiver-cancelled-census-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-cancelled-census-fix4.txt?raw=true)
- [waiver-checkruns-head-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-checkruns-head-fix4.txt?raw=true)
- [waiver-jobs-compared-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-jobs-compared-fix4.txt?raw=true)
- [waiver-policy-local-fix4.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-policy-local-fix4.log?raw=true)
- [waiver-review-analysis-fix4.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-review-analysis-fix4.md?raw=true)
- [waiver-runs-head-b098978-fix4.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver-runs-head-b098978-fix4.txt?raw=true)
- [waiver_probe-fix4.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/waiver_probe-fix4.py?raw=true)

---
_Opened by Work-O-Tron._
