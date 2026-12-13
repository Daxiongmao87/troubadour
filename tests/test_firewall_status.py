"""#67. Exercise only the read-only status command with local substitutes."""
import os
from pathlib import Path
import subprocess
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sandbox_firewall.sh"


def run(case):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        docker = root / "docker"
        docker.write_text("""#!/bin/bash
[[ "$1 $2" == 'network inspect' ]] || exit 90
[[ "$CASE" != daemon ]] || { echo 'daemon unavailable' >&2; exit 1; }
if [[ "$4" == '{{.Id}}' ]]; then echo 1234567890abcdef; else echo br-test; fi
""")
        docker.chmod(0o700)
        for binary in ("iptables", "ip6tables"):
            tool = root / binary
            tool.write_text("""#!/bin/bash
echo "${0##*/} $*" >> "$LOG"
if [[ "$CASE" == denied && "$1" == -L ]]; then echo 'permission denied' >&2; exit 4; fi
if [[ "$CASE" == detached && "$1" == -C && "${0##*/}" == ip6tables ]]; then exit 1; fi
""")
            tool.chmod(0o700)
        log = root / "calls"
        result = subprocess.run(["/bin/bash", str(SCRIPT), "status"], capture_output=True,
                                env=dict(os.environ, PATH=directory, CASE=case, LOG=str(log)), text=True)
        return result, log.read_text().splitlines() if log.exists() else []


def main():
    failures = []
    for case in ("denied", "detached", "daemon", "ok"):
        result, calls = run(case)
        text = result.stdout + result.stderr
        ok = (result.returncode == 0) == (case == "ok") and "not installed" not in text
        if case == "daemon":
            ok &= not calls and "daemon unavailable" in text
        else:
            expected = set()
            for tool in ("iptables", "ip6tables"):
                for parent, chain in (("INPUT", "TB_SB_INPUT"), ("DOCKER-USER", "TB_SB_EGRESS")):
                    expected.add(f"{tool} -L {chain} -n -v")
                    expected.add(f"{tool} -C {parent} -i br-test -j {chain} -m comment "
                                 "--comment troubadour-sandbox-egress")
            ok &= set(calls) == expected and len(calls) == len(expected)
            if case == "denied":
                ok &= "permission denied" in text
            if case == "detached":
                ok &= "IPv6" in text and "unverified" in text
        print("PASS" if ok else "FAIL", case)
        if not ok:
            failures.append(case)
    print("TOTAL 4 FAIL", len(failures))
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
