import subprocess, sys, pathlib
WORK = pathlib.Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
MUTATIONS = {
 "skip the read-back confirmation": ("server/extension_worker.py", "        self._confirm(info, limits)", "        pass"),
 "ask for a bridge network": ("server/extension_worker.py", '_NETWORK = "none"', '_NETWORK = "bridge"'),
 "drop the swap cap": ("server/extension_worker.py", '            "--memory-swap",\n            str(limits["memory_bytes"]),\n', ''),
 "trust any CPU record": ("server/extension_worker.py", '    nano = host.get("NanoCpus")', '    return True\n    nano = host.get("NanoCpus")'),
 "ignore the operator maxima": ("server/extension_worker.py", '        if self.resource_caps is not None:\n            for key in _LIMITS:', '        if False:\n            for key in _LIMITS:'),
 "let the daemon reply go unbounded": ("server/extension_worker.py", '                    if len(output) > self.output_bytes:\n                        raise WorkerError("Extension output exceeded its allowance")\n', ''),
 "run a cancelled worker again": ("server/extension_worker.py", '                    if self._cancelled:\n                        raise Suspended("EXTENSIONS_SUSPENDED")\n', ''),
 "report a refusal as an internal error": ("server/extension_broker.py", '        except WorkerError as exc:\n            # A worker refusal (an unapplied limit, a failed or overlong run) is\n            # a tool failure the model can act on, never a package\'s result.\n            return False, str(exc)\n', ''),
 "hand the whole package to the container": ("server/extension_worker.py", '        script = (\n            source', '        script = (\n            "# " + json.dumps(files) + "\\n"\n            + source'),
 "let host files in": ("server/extension_worker.py", '        if info.get("Mounts") or host.get("Binds") or host.get("VolumesFrom"):\n            refuse("the container would receive host files")\n', ''),
}
for name, (rel, old, new) in MUTATIONS.items():
    path = WORK / rel
    original = path.read_text()
    assert old in original, name
    path.write_text(original.replace(old, new, 1))
    result = subprocess.run(["/tmp/tv/bin/python", "tests/test_extension_worker.py"], cwd=WORK,
                            capture_output=True, text=True,
                            env={"PATH": "/usr/bin:/bin", "HOME": "/home/agent", "TMPDIR": "/tmp",
                                 "TROUBADOUR_ENV_FILE": ""})
    path.write_text(original)
    first = [line for line in result.stdout.splitlines() if line.startswith("FAIL")]
    tail = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "(no output)"
    status = "CAUGHT" if result.returncode != 0 else "SURVIVED !!!"
    print(f"{status:12} {name}: rc={result.returncode} last={tail[:90]}")
