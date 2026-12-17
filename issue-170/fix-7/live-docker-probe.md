# The real-Docker probe: what it covers and why it did not run here

This VM has no Docker daemon (`docker: command not found`, no `/var/run/docker.sock`)
and no privileges to start one, so the two explicit live paths could not be executed:

    python3 tests/_extension_docker.py IMAGE_ID          # real container limits
    python3 tests/test_extension_live.py --live-image IMAGE_ID

What the probe adds over the unit suite, and what an operator must run once per host:

* the unit suite proves the worker asks for the boundary and refuses when the daemon's
  own record of the container is weaker. That record is what the daemon *promised*.
* the probe reads the kernel's answer from inside the container: `/sys/fs/cgroup/cpu.max`,
  `memory.max`, `pids.max`, the effective uid, `/sys/class/net`, the read-only root flag
  and the absence of the Docker socket. That is what the host actually applied.

The probe was extended with one case: a declaration above an operator maximum is refused
before any container exists (`_cid is None` after the refusal), so the unit-level check
"is nothing created past a maximum?" is also proved against a real daemon.

The first probe run is now also the end-to-end proof that the new read-back confirmation
accepts a real daemon's record; a host whose daemon reports the container differently
from the request will refuse there, with a message naming the control, rather than run
a package unbounded.
