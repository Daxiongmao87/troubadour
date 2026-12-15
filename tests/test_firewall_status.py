"""#67. Exercise the firewall script's status and apply with local substitutes."""
import os
from pathlib import Path
import subprocess
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sandbox_firewall.sh"
RESULTS: list[bool] = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


def run(action, case, net_name=None):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        docker = root / "docker"
        docker.write_text("""#!/bin/bash
echo "$*" >> "$DLOG"
[[ "$1 $2" == 'network inspect' ]] || exit 90
[[ "$CASE" != daemon ]] || { echo 'daemon unavailable' >&2; exit 1; }
if [[ "$4" == '{{.Id}}' ]]; then echo 1234567890abcdef
elif [[ "$CASE" == noname ]]; then echo '<no value>'
else echo br-test; fi
""")
        docker.chmod(0o700)
        tools = ["iptables", "ip6tables"] if case != "no6" else ["iptables"]
        for binary in tools:
            tool = root / binary
            tool.write_text("""#!/bin/bash
echo "${0##*/} $*" >> "$LOG"
if [[ "${0##*/}" == ip6tables && "$CASE" == v6fail && "$1 $2" == "-A TB_SB_EGRESS" ]]; then
  echo "ip6tables: fake failure" >&2
  exit 1
fi
case "$1" in
  -D) exit 1 ;;
  -S)
    if [[ "$CASE" == flushed ]]; then echo "-A $2 -j ACCEPT"
    else echo "-A $2 -m comment --comment troubadour-sandbox-egress"; fi
    exit 0 ;;
  -L)
    if [[ "$CASE" == denied ]]; then echo 'permission denied' >&2; exit 4; fi
    exit 0 ;;
  -C)
    if [[ "$CASE" == detached && "${0##*/}" == ip6tables ]]; then exit 1; fi
    exit 0 ;;
esac
exit 0
""")
            tool.chmod(0o700)
        sysctl = root / "sysctl"
        sysctl.write_text("""#!/bin/bash
if [[ "$1" == -n ]]; then
  if [[ "$CASE" == nondf ]]; then echo 0; else echo 1; fi
fi
exit 0
""")
        sysctl.chmod(0o700)
        modprobe = root / "modprobe"
        modprobe.write_text("#!/bin/bash\nexit 0\n")
        modprobe.chmod(0o700)
        log = root / "calls"
        dlog = root / "docker-calls"
        argv = ["/bin/bash", str(SCRIPT), action]
        if net_name:
            argv.append(net_name)
        result = subprocess.run(argv, capture_output=True,
                                env=dict(os.environ, PATH=directory, CASE=case, LOG=str(log),
                                         DLOG=str(dlog)), text=True)
        return (result,
                log.read_text().splitlines() if log.exists() else [],
                dlog.read_text().splitlines() if dlog.exists() else [])


def expected_status_calls(case, bridge, has_v6=True):
    expected = set()
    for tool in (["iptables", "ip6tables"] if has_v6 else ["iptables"]):
        for parent, chain in (("INPUT", "TB_SB_INPUT"), ("DOCKER-USER", "TB_SB_EGRESS")):
            expected.add(f"{tool} -L {chain} -n -v")
            if case != "denied":
                expected.add(f"{tool} -S {chain}")
            expected.add(f"{tool} -C {parent} -i {bridge} -j {chain} -m comment "
                         "--comment troubadour-sandbox-egress")
    return expected


def main():
    runs = {name: run(*args) for name, args in {
        "ok": ("status", "ok"),
        "denied": ("status", "denied"),
        "detached": ("status", "detached"),
        "daemon": ("status", "daemon"),
        "noname": ("status", "noname"),
        "flushed": ("status", "flushed"),
        "nondf": ("status", "nondf"),
        "no6": ("status", "no6"),
        "named": ("status", "ok", "customnet"),
        "apply": ("apply", "ok"),
        "apply_no6": ("apply", "no6"),
        "apply_nondf": ("apply", "nondf"),
        "apply_v6fail": ("apply", "v6fail"),
    }.items()}

    ok_result, ok_calls, _ = runs["ok"]
    check("a complete firewall reads ok and exits zero",
          ok_result.returncode == 0 and "Bridge: br-test (troubadour)" in ok_result.stdout,
          ok_result.stdout[:120])
    check("status checks chains and parent jumps for both families",
          set(ok_calls) == expected_status_calls("ok", "br-test")
          and len(ok_calls) == len(expected_status_calls("ok", "br-test")),
          f"{len(ok_calls)} calls")

    denied, denied_calls, _ = runs["denied"]
    check("a denied lookup fails the read and names the error",
          denied.returncode != 0 and "permission denied" in denied.stdout + denied.stderr
          and set(denied_calls) == expected_status_calls("denied", "br-test"),
          denied.stderr[-120:])

    detached, _, _ = runs["detached"]
    text = detached.stdout + detached.stderr
    check("an absent IPv6 jump fails only its own family and names both jumps",
          detached.returncode != 0
          and "IPv6 INPUT jump to TB_SB_INPUT unverified" in text
          and "IPv6 DOCKER-USER jump to TB_SB_EGRESS unverified" in text
          and "IPv4 INPUT jump to TB_SB_INPUT unverified" not in text
          and "IPv4 DOCKER-USER jump to TB_SB_EGRESS unverified" not in text,
          text[-200:])

    daemon, daemon_calls, _ = runs["daemon"]
    check("a daemon lookup failure exits before any firewall probe",
          daemon.returncode != 0 and not daemon_calls
          and "daemon unavailable" in daemon.stderr and "Docker bridge unverified" in daemon.stderr,
          daemon.stderr[-120:])

    noname, noname_calls, _ = runs["noname"]
    check("an unset bridge option falls back to the truncated network id",
          noname.returncode == 0
          and set(noname_calls) == expected_status_calls("ok", "br-1234567890ab"),
          f"{sorted(set(noname_calls))[:2]}")

    flushed, _, _ = runs["flushed"]
    check("a chain emptied of the tagged rules fails the read",
          flushed.returncode != 0
          and "no troubadour-sandbox-egress rules" in flushed.stdout + flushed.stderr,
          flushed.stderr[-140:])

    nondf, _, _ = runs["nondf"]
    check("bridge netfilter that is not active fails the read",
          nondf.returncode != 0
          and "net.bridge.bridge-nf-call-iptables is not 1" in nondf.stdout + nondf.stderr,
          nondf.stderr[-140:])

    no6, no6_calls, _ = runs["no6"]
    check("a host without ip6tables fails naming the missing tool",
          no6.returncode != 0
          and "IPv6 ip6tables not installed - IPv6 rules unverified" in no6.stdout + no6.stderr
          and set(no6_calls) == expected_status_calls("no6", "br-test", has_v6=False),
          no6.stderr[-140:])

    named, _, named_docker = runs["named"]
    check("status inspects the network name it was given, not the default",
          named.returncode == 0 and len(named_docker) == 2
          and all("customnet" in line for line in named_docker), str(named_docker))

    apply_result, apply_calls, _ = runs["apply"]
    check("apply inserts the jumps that status verifies",
          apply_result.returncode == 0
          and "IPv6 rules not applied" not in apply_result.stdout + apply_result.stderr,
          apply_result.stdout[-120:])
    inserted = [c for c in apply_calls if " -I " in f" {c} "]
    derived = set()
    for call in inserted:
        parts = call.split()
        derived.add(f"{parts[0]} -C {parts[2]} " + " ".join(parts[4:]))
    status_c = {c for c in ok_calls if " -C " in f" {c} "}
    check("the jumps apply inserts are exactly the jumps status checks",
          len(inserted) == 4 and derived == status_c, f"inserted={len(inserted)}")

    apply_no6, apply_no6_calls, _ = runs["apply_no6"]
    check("apply without ip6tables fails closed and does not claim applied",
          apply_no6.returncode != 0
          and "IPv6 rules not applied (ip6tables not installed)" in apply_no6.stdout
          + apply_no6.stderr
          and "ERROR: sandbox firewall apply incomplete" in apply_no6.stderr
          and "Applied sandbox egress" not in apply_no6.stdout,
          apply_no6.stderr[-160:])
    check("apply without ip6tables still installs IPv4 jumps",
          sum(1 for c in apply_no6_calls if " -I " in f" {c} ") == 2,
          str(len(apply_no6_calls)))

    apply_nondf, apply_nondf_calls, _ = runs["apply_nondf"]
    check("apply fails closed when bridge netfilter could not be enabled",
          apply_nondf.returncode != 0
          and "net.bridge.bridge-nf-call-iptables is not 1" in apply_nondf.stdout
          + apply_nondf.stderr
          and "ERROR: sandbox firewall apply incomplete" in apply_nondf.stderr
          and "Applied sandbox egress" not in apply_nondf.stdout,
          apply_nondf.stderr[-160:])
    check("apply with inactive bridge netfilter still installs both families' jumps",
          sum(1 for c in apply_nondf_calls if " -I " in f" {c} ") == 4,
          str(len(apply_nondf_calls)))

    apply_v6fail, _, _ = runs["apply_v6fail"]
    check("a failing ip6tables command aborts apply without claiming success",
          apply_v6fail.returncode != 0
          and "ip6tables: fake failure" in apply_v6fail.stderr
          and "Applied sandbox egress" not in apply_v6fail.stdout,
          apply_v6fail.stderr[-160:])

    failed = sum(1 for ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
