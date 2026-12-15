"""Check CLI dispatch with private stand-ins. Never start a host service."""
import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "scripts" / "host" / "troubadour"

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    suffix = f" {detail[:160]}" if detail else ""
    print(f"{'PASS' if ok else 'FAIL'} {name}{suffix}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = root / "log"
        active_flag = root / "active"
        custom_py_flag = root / "custom_py_used"

        custom_py = root / "python3.99"
        custom_py.write_text(f"""#!/bin/bash
printf '' > "{custom_py_flag}"
exec "{sys.executable}" "$@"
""")
        custom_py.chmod(0o700)

        systemctl = root / "systemctl"
        systemctl.write_text(f"""#!/bin/bash
if [[ $1 == is-active && $2 == --quiet && $3 == troubadour.service ]]; then
  [[ -f "{active_flag}" ]] && exit 0 || exit 3
fi
if [[ $1 == show && $2 == -p && $3 == ExecStart ]]; then
  if [[ -f "{root / 'use_custom_py'}" ]]; then
    echo "{{ path={custom_py} ; argv[]={custom_py} -m server.main ; }}"
  fi
  exit 0
fi
printf '%s\\n' "${{0##*/}}" "$@" > "{log}"
echo response
exit 3
""")
        systemctl.chmod(0o700)

        journalctl = root / "journalctl"
        journalctl.write_text(f"""#!/bin/bash
printf '%s\\n' "${{0##*/}}" "$@" > "{log}"
echo response
exit 3
""")
        journalctl.chmod(0o700)

        docker = root / "docker"
        docker.write_text(f"""#!/bin/bash
printf '%s\\n' "${{0##*/}}" "$@" > "{log}"
if [[ $1 == version ]]; then
  echo '{{"Client":{{"Version":"25"}},"Server":{{"Version":"25"}}}}'
  exit 0
fi
echo response
exit 3
""")
        docker.chmod(0o700)

        for util in ("readlink", "dirname", "pwd"):
            for candidate in (Path("/usr/bin") / util, Path("/bin") / util):
                if candidate.exists():
                    (root / util).symlink_to(candidate)
                    break

        def run(*args, binary=CLI):
            return subprocess.run(["/bin/bash", str(binary), *args], cwd=root,
                                  env={"PATH": str(root)},
                                  capture_output=True, text=True, check=False)

        for action in ("start", "stop", "restart", "status"):
            result = run(action)
            ok = (result.returncode == 3 and result.stdout.strip() == "response"
                  and log.exists()
                  and log.read_text().splitlines() == ["systemctl", "--no-pager", action, "troubadour.service"])
            check(f"{action} forwards native output and status", ok, repr(result.stdout))

        for extra in ([], ["--follow"]):
            result = run("logs", *extra)
            ok = (result.returncode == 3 and log.exists()
                  and log.read_text().splitlines() == ["journalctl", "--no-pager", "--unit=troubadour.service", *extra])
            check(f"logs {' '.join(extra) or 'default'} forwards journalctl args", ok)

        log.unlink()
        bad_ok = True
        for args in ([], ["stop", "another.service"], ["logs", "--unit=other"], ["shell"], ["start;exit"],
                     ["doctor", "--service", "other.service"], ["doctor", "--service=other.service"],
                     ["doctor", "--servic=x"], ["doctor", "--s", "x"]):
            r = run(*args)
            if r.returncode != 2 or log.exists():
                bad_ok = False
                break
        help_r = run("--help")
        check("help and malformed requests invoke no service command",
              bad_ok and help_r.returncode == 0 and not log.exists())

        (root / "python3").symlink_to(sys.executable)

        # Invoke through a symlink outside the repo to verify normalized script lookup.
        symlink_cli = root / "troubadour"
        symlink_cli.symlink_to(CLI)

        # Active service occupying the checked port passes doctor cleanly.
        active_flag.touch()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            busy_port = listener.getsockname()[1]
            res_active = run("doctor", "--json", "--port", str(busy_port), binary=symlink_cli)
            data_active = json.loads(res_active.stdout) if res_active.stdout.strip() else {}
            check("symlinked doctor treats active service port as healthy",
                  res_active.returncode == 0
                  and data_active.get("port", {}).get("number") == busy_port
                  and data_active.get("port", {}).get("status") == "in_use_by_service"
                  and data_active.get("port", {}).get("attribution") == "assumed"
                  and log.read_text().splitlines() == ["docker", "version", "--format", "json"],
                  f"rc={res_active.returncode} port={data_active.get('port')} problems={data_active.get('problems')}")

            # Inactive service with occupied port still fails doctor.
            active_flag.unlink()
            res_inactive = run("doctor", "--json", "--port", str(busy_port))
            data_inactive = json.loads(res_inactive.stdout) if res_inactive.stdout.strip() else {}
            check("doctor still flags occupied port when service is inactive",
                  res_inactive.returncode == 1
                  and data_inactive.get("port", {}).get("status") == "busy",
                  f"rc={res_inactive.returncode} port={data_inactive.get('port')}")

        # Unit's ExecStart python is preferred over bare python3 when executable.
        (root / "use_custom_py").touch()
        res_py = run("doctor", "--json", "--port", "8123")
        check("doctor prefers unit ExecStart python when available",
              custom_py_flag.exists() and json.loads(res_py.stdout)["port"]["number"] == 8123,
              f"used={custom_py_flag.exists()}")

        # A wrapper script as ExecStart is not a Python interpreter; fall back to repo python3.
        (root / "use_custom_py").unlink()
        custom_py_flag.unlink()
        wrapper_py = root / "use_sh_wrapper"
        wrapper_py.write_text("#!/bin/bash\nexit 99\n")
        wrapper_py.chmod(0o700)
        systemctl.write_text(systemctl.read_text().replace(
            f'echo "{{ path={custom_py} ; argv[]={custom_py} -m server.main ; }}"',
            'echo "{ path=/bin/sh ; argv[]=/bin/sh -c true ; }"'))
        systemctl.chmod(0o700)
        res_wrap = run("doctor", "--json", "--port", "8123")
        check("non-python ExecStart falls back to python3",
              res_wrap.returncode in (0, 1) and json.loads(res_wrap.stdout)["port"]["number"] == 8123
              and not custom_py_flag.exists())

        systemctl.unlink()
        check("missing manager fails visibly", run("status").returncode == 127)

    fails = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
