Closes #170

# Build versioned Python SDK and extension registry (#170) — round 8

## Summary

The four acceptance criteria are met on this branch. The SDK manifest validator
(`agentcore/extension_sdk.py`), the account registry with byte-exact
import/export and immutable digest-addressed versions
(`server/storage/extensions.py`) and the permission checks around the dispatcher
have been on `main` since PRs #261, #263, #560 and #562. This round closes the
two things that were still not true about criterion 2, "isolated worker
execution with CPU/memory/network limits **enforced**", and grew criterion 4
around them.

**1. The read-back only noticed the controls the worker named.**
`DockerWorker._confirm()` compared CPU, memory, swap, process, duration,
network, capability, user, mount, namespace and the reach fields the previous
round added — and was silent about every other field of the record. A client, a
wrapper or an API default could therefore put anything else in the container the
daemon promised, and the package ran with it. `moby`'s own `HostConfig`
(`api/types/container/hostconfig.go`) lists what was missing: a **new-style
mount** (`HostConfig.Mounts`, which is what `--mount type=bind,…` writes, and is
a different node in the record from the top-level `Mounts` the worker already
checked), `ContainerIDFile` (the daemon writes to a host path),
`VolumeDriver`, `Links`, `PortBindings`, `PublishAllPorts`, `ExtraHosts`,
`Dns`/`DnsOptions`/`DnsSearch`, `Sysctls`, `Ulimits`, `Annotations`, `Init`,
`CpuShares`, `CpusetCpus`/`CpusetMems`, **`CpuRealtimePeriod`/`CpuRealtimeRuntime`**
(real-time CPU scheduling is scheduled outside the CFS bandwidth control the
declared `--cpus` quota applies to, so a record with a runtime there has no
declared CPU limit), `MemoryReservation` (host memory the account never asked
for) and the six `Blkio*` controls that name host devices. The worker now
refuses any of them on any recorded value; a stock daemon records each absent,
null, empty or zero, so a value means someone asked. `evidence/behaviour-before-check8.txt`
shows four of these — a host-config bind mount, real-time CPU scheduling, a
block IO read throttle on `/dev/sda`, an unrequested ulimit — **running the
package** on `main`; `evidence/behaviour-after-check8.txt` shows each refused
before `docker start` with the reason, and a record that carries all of them in
their empty form still runs.

**2. Removal was confirmed by an exit code, not by the container being gone.**
`_remove()` treated `docker rm -f` returning 1 as "not confirmed" — but `docker
rm -f` answers 1 for a container the daemon does not hold either. So a container
deleted by an operator, by `docker container prune`, or lost by the daemon in
between, left the worker registered as **active forever**: every cancellation
retried a delete that can never succeed, `_cancel` raised "Worker cancellation
unconfirmed", `_change` refuses resume while any worker is active, and the
account could never leave Safe Mode again except by restarting the server — the
failsafe wedged by a container that does not exist. The worker now asks the
daemon whether it still holds the container (`docker ps -aq --no-trunc
--filter id=…`, the same question `tests/_extension_docker.py` already asks).
A failed delete over a container the daemon no longer holds **is** confirmed:
the package is stopped, so the result stands and nothing stays active. A
container it still lists, or a daemon that cannot answer, is the same refusal it
was — named, and registered for a retry. `evidence/behaviour-{before,after}-check8.txt`
shows the wedge and its absence.

Docs and security notes were corrected to say what is actually checked, and to
stop claiming a check that cannot fire: `HostConfig.Cgroup` is the legacy
`CgroupSpec` string that no daemon code reads (grep of moby master finds its
methods only in `hostconfig.go`); the live placement field is
`CgroupParent`, which this change deliberately does **not** refuse — `withCgroups`
appends the container id (`filepath.Join(parent, c.ID)`), so the container's
cgroup holds only that container, and a legitimate daemon-level `cgroup-parent`
would otherwise refuse every package on a correctly delegated host. Daemon-owned
defaults that are never "empty" (`ShmSize`, `OomScoreAdj`, `StorageOpt`, the
resolved OCI `Runtime`) stay the operator's, and the docs now state the
consequence: a daemon configured to add controls to *every* container
(`default-ulimits`, `init`, `default-annotations`) is a host this dispatcher
refuses, by name.

## Changes

One commit, `3ad8afe fix(extensions): hold the record and the removal to what the worker asked`
(6 files, +313/-52). No new setting, no new limit, no schema change, no new
daemon call on the happy path; rollback is reverting the commit.

* `server/extension_worker.py`
  * `_UNASKED` — the 26 controls the worker never asks for, each with the
    wording of its refusal; `_confirm()` refuses any that carries a value, last,
    so a more specific refusal (e.g. "the CPU limit is not the declared …")
    still wins. Module and `_remove()` docstrings state the rule.
  * `_gone()` — the daemon's own container list answers "is it gone"; an
    unreachable daemon answers no. `_remove()` accepts a failed delete when the
    daemon reports the container absent, and still refuses when it is listed or
    unknown (`evidence/unasked-fields-check8.txt` lists all 37 fields the
    read-back now holds to the worker's request).
* `tests/test_extension_worker.py` — the stand-in daemon now models **what the
  daemon holds**: `create` records the container, `rm` drops it only when it
  succeeds (or when told the daemon lost it anyway), and `ps` answers the filter
  the way Docker does, including a daemon that cannot answer at all. 39 new
  checks: 28 refusals (each also asserting `start` was never called), one
  acceptance of every unasked control in the empty form a stock daemon records,
  and a new "a delete that failed over a container the daemon no longer holds"
  section plus an account-level section proving the vanished container returns
  its result, leaves no active worker, and lets the account pause **and** resume.
  157 → 196 checks.
* `SECURITY.md`, `docs/extension-sdk.md` — the boundary in force, the fields, the
  daemon-owned defaults, the removal semantics and the `default-ulimits`/`init`
  consequence.
* `docs/generation-caps.md` — the existing `TROUBADOUR_EXTENSION_MAX_*` ledger
  row's evidence text names the new refusals and the removal confirmation.
  No new row: this change adds no limit.
* `CHANGELOG.md` — Unreleased → Extension development, **Patch**.

## Acceptance criteria, where each one stands

| criterion | where |
|---|---|
| `extension.toml` schema validation for ID, version and capabilities | `agentcore/extension_sdk.py::_manifest` — namespaced ID, three-part numeric version, `sdk = 1`, capability list `[]`/`["tool"]`, scope, positive resource declarations, `network = false`, path and encoding rules. `tests/test_extension_packages.py`, 37 checks. |
| Isolated worker execution with CPU/memory/network limits **enforced** | `server/extension_worker.py`: create read-only, `--network=none`, `--cap-drop=ALL`, `no-new-privileges`, `--user=65534:65534`, `--log-driver=none`, declared `--cpus`/`--memory`/`--memory-swap`/`--pids-limit`, duration on an isolated interpreter; the record is then read back and must hold exactly that — nothing weaker, and nothing else (37 HostConfig fields) — before `docker start`; the container's absence is confirmed before any result is returned. |
| Registry supports import/export and immutable version artifacts | `server/storage/extensions.py`: `extension_import`/`extension_export`/`extension_versions`, canonical SDK byte-exact encoding, `PRIMARY KEY(user_id,name,version)` + `UNIQUE(user_id,digest)` with no update path, digest re-verified on every read. |
| Unit tests verify isolation boundaries and permission enforcement | `test_extension_worker.py` (196), `test_extension_packages.py` (37), `test_extension_runtime.py` (18), `test_extension_live.py` (11), `test_extension_lifecycle.py` (7); `test_extension_grants`/`_safe_ui`/`_management` cover the UI and grants in Chromium. |

## Verification

Environment: `python3 -m venv /tmp/venv && /tmp/venv/bin/pip install -r requirements.txt httpx ruff`, plus `sudo apt-get install -y nodejs` for the JS lint.

| command | result |
|---|---|
| `/tmp/venv/bin/python tests/test_extension_worker.py` | `exit=0`, **196 `PASS`**, 0 fail (`evidence/worker-suite-check8.log`) — 157 before this commit |
| `for s in test_extension_packages test_extension_runtime test_extension_live test_extension_lifecycle; do /tmp/venv/bin/python tests/$s.py; done` | 37 / 18 / 11 / 7 `PASS`, all `exit=0` (`evidence/gates-check8.log`) |
| `/tmp/venv/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests` (CI's lint command) | `All checks passed!` |
| `/tmp/venv/bin/python -m compileall -q server agentcore tests` | `exit=0` |
| `for f in web/*.js; do node --check "$f"; done` | `exit=0` (no JS changed) |
| `/tmp/venv/bin/python scripts/check_docs.py` (CI's docs command) | `TOTAL 6 FAIL 0` |
| `/tmp/venv/bin/python tests/run_all.py --fast /tmp/fast-full` | `suites=173 pass=3633 fail=83 skip=7 nonzero_rc=15`; rerun `/tmp/fast-full2` → `pass=3659 fail=84 skip=5`. All extension suites `rc=0`. Every failing suite needs a real account sandbox, signing tools or a live image (e2e, `test_vault`, `test_lifecycle`, `test_release_workflow`, …); `test_ci_baseline` is only `bash: python: command not found` (with a `python` shim on PATH it passes 4/4), and `test_event_hooks` / `test_release_ci_gate` fail only under the 6-way parallel run and pass alone (4/4 and 204/4, `exit=0`). Each failing suite was then run with the same command against an archive of `origin/main`: identical pass/fail profile in both trees (`evidence/baseline-compare-check8.md`). `evidence/fullfast-check8.log`, `fullfast-check8-rerun.log`, `fullfast-check8.md` |
| `bash evidence/mutation-check8.sh` | **5 of 5 deliberate weakenings caught**: drop the unasked-control check → `a mount recorded on the host config: expected WorkerError`; return to the exit code alone → the failed-removal check sees `['create','inspect','start','rm']` with no `ps`; treat every removal as confirmed → `a container the daemon will not delete: expected WorkerError`; treat a daemon that cannot answer as gone → `a daemon that cannot say what it holds: expected WorkerError`; treat a still-listed container as gone → refused again. Pristine tree at the end: `exit=0 checks=196` |
| `python3 evidence/behaviour-probe-check8.py /tmp/before` and `… <this worktree>` | before/after over a stand-in daemon, through the real `Broker`/`DockerWorker`. `main`: blkio / real-time CPU / host-config bind mount / ulimit → `tool call: ok`, `package ran: yes`; vanished container → `tool call: FAILED`, `active afterwards: 1`, `pause: refused: Worker cancellation unconfirmed`, `resume: refused`. This branch: each refusal names the control with `start` never called and `active afterwards: 0`; vanished container → `tool call: ok -> {"untrusted_extension_output": "echo"}`, `active: 0`, `pause / resume : ok / ok`. A record carrying every unasked control in its empty form runs on both |
| `bash evidence/live-docker-attempt-check8.sh` | A real Docker Engine 29.1.3 does start here (`server=29.1.3 storage=vfs cgroup=2`) but no image can ever be unpacked: `failed to register layer: unshare: operation not permitted`, `docker import … unshare: operation not permitted`, because the VM's bounding set has no `cap_sys_admin` (`unshare -m` → EPERM, `mount -t tmpfs` → EPERM). `unshare -Urm` works, and dockerd inside a user namespace dies at startup (socket `chown … invalid argument`, then a panic in `Shutdown`). So kernel enforcement cannot be observed here — see open question 1 |
| `/tmp/venv/bin/python scripts/pr_title.py --issue 170 --base origin/main` | `fix(extensions): hold the record and the removal to what the worker asked (#170)` |

## Evidence (files in `jobs/Daxiongmao87__troubadour/170/evidence`)

* `behaviour-probe-check8.py`, `behaviour-before-check8.txt`, `behaviour-after-check8.txt`
  — the observable boundary through `Broker.dispatch` + `pause/resume`, on `main`
  and on this branch.
* `unasked-fields-check8.txt` — all 37 `HostConfig` fields the read-back holds to
  the worker's request, with each refusal's wording.
* `worker-suite-check8.log` — the 196 checks of `tests/test_extension_worker.py`.
* `mutation-check8.sh` / `.log` — the five weakenings and the labels that caught them.
* `gates-check8.sh` / `.log` — CI's lint, `compileall`, `node --check`,
  `check_docs.py` and the five extension suites, at the committed tree.
* `fullfast-check8.log`, `fullfast-check8-rerun.log`, `fullfast-check8.md` — every
  browser-free suite, and why each failure is environmental.
* `moby-record-evidence-check8.md` — the moby source lines behind the field list,
  the `Cgroup` vs `CgroupParent` finding, and the daemon-default reasoning.
* `live-docker-attempt-check8.sh` / `.log` — what a real daemon could and could
  not do in this VM, with the exact errors.
* `baseline-compare-check8.md` — every suite that fails here, run the same way against `origin/main` and against this branch: the same numbers.
  * `branch-state-check8.txt` — branch, HEAD, `0 1` against `origin/main`, clean tree,
  the commit's diffstat. Composed PR title:
  `jobs/Daxiongmao87__troubadour/170/pr-title-check8.txt`.

## Open questions

1. **Kernel enforcement still needs one operator run.** This VM cannot start a
   container (no `CAP_SYS_ADMIN`: `unshare -m` and `mount` are EPERM, so no image
   can be unpacked — see `live-docker-attempt-check8.log`), so the record the
   daemon keeps and the cgroups it applies are proved against a recorded
   stand-in daemon, not a live one. `python3 tests/_extension_docker.py
   "$IMAGE_ID"` and `tests/test_extension_live.py --live-image "$IMAGE_ID"` on a
   host with cgroups v2 and Docker remain the last evidence for "enforced" in the
   kernel sense; until then #170 is `Refs`, not `Fixes`.
2. **A host whose daemon adds controls to every container is refused.** The
   refusal list assumes a stock daemon records each of the 26 fields empty,
   which is what the moby struct supports (no daemon-side default writes them)
   except for daemon-wide `default-ulimits`, `init` and `default-annotations`,
   which do. This round chose fail-closed and documented it. The alternative is
   to read `docker info` and accept whatever the daemon says it applies to every
   container — one more daemon call per package and a wider trust surface. Please
   confirm the refusal is wanted (a named refusal an operator can diagnose
   against a silently wider container is my recommendation).
3. **The daemon stays trusted.** `SECURITY.md` names the Docker daemon, host
   kernel, image and approval callback as trusted, so the worker does not try to
   detect a substituted `runc`, a re-pointed socket or a daemon-level
   `cgroup-parent`; it confirms the limits and the absence of unrequested reach
   instead. If that trust is ever withdrawn, the read-back needs the daemon's own
   configuration as a second input (out of #170's scope).
4. **Pull-request metadata is outside this worktree.** I have no push or PR
   access; the title to use is
   `fix(extensions): hold the record and the removal to what the worker asked (#170)`
   (AGENTS.md: the title is the check, not the commit message).

### Evidence files

- [baseline-compare-check8.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/baseline-compare-check8.md?raw=true)
- [behaviour-after-check8.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-after-check8.txt?raw=true)
- [behaviour-before-check8.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-before-check8.txt?raw=true)
- [behaviour-probe-check8.py](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/behaviour-probe-check8.py?raw=true)
- [branch-state-check8.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/branch-state-check8.txt?raw=true)
- [fullfast-check8-rerun.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/fullfast-check8-rerun.log?raw=true)
- [fullfast-check8.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/fullfast-check8.log?raw=true)
- [fullfast-check8.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/fullfast-check8.md?raw=true)
- [gates-check8.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/gates-check8.log?raw=true)
- [gates-check8.sh](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/gates-check8.sh?raw=true)
- [live-docker-attempt-check8.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/live-docker-attempt-check8.log?raw=true)
- [live-docker-attempt-check8.sh](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/live-docker-attempt-check8.sh?raw=true)
- [moby-record-evidence-check8.md](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/moby-record-evidence-check8.md?raw=true)
- [mutation-check8.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check8.log?raw=true)
- [mutation-check8.sh](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/mutation-check8.sh?raw=true)
- [unasked-fields-check8.txt](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/unasked-fields-check8.txt?raw=true)
- [worker-suite-check8.log](https://github.com/Daxiongmao87/troubadour/blob/work-o-tron/evidence/issue-170/implement/worker-suite-check8.log?raw=true)

---
_Opened by Work-O-Tron._