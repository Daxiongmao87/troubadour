"""Exercise this branch's scripts/waiver_review.py check() against PR #560's real
coordinates, and against a synthetic PR that does edit the waivers file."""
import importlib.util, json, os, subprocess, sys

REPO = "/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170"
spec = importlib.util.spec_from_file_location("waiver_review", f"{REPO}/scripts/waiver_review.py")
wr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wr)

BASE = "9bc900d80f44a32f154670f9d26da1e674573d29"   # PR #560 base sha (GitHub API)
HEAD = "b098978faf49cafb1cbf17767e57a681e8eb0666"   # PR #560 head sha (GitHub API)

def git(*args):
    return subprocess.check_output(["git", "-C", REPO, *args], text=True).strip()

pr = {"base": {"sha": BASE}, "head": {"sha": HEAD}, "user": {"login": "work-o-tron[bot]"}}

calls = []
def record_git(*args):
    out = git(*args)
    calls.append((" ".join(args), out if out != "" else "<empty>"))
    return out

def fake_api(route):
    calls.append((f"gh api {route}", "<not reached>"))
    return {"author": {"login": "Daxiongmao87"}}

reason = wr.check(pr, run=record_git, read=fake_api)
print("PR #560 as it stands (head %s, base %s, author work-o-tron[bot]):" % (HEAD[:7], BASE[:7]))
for c, o in calls:
    print(f"    git {c}  ->  {o}")
print("    waiver_review.check() ->", repr(reason), "=> the workflow prints 'Release waiver review passed'")

# Control: a PR whose head DOES touch .github/release-known-failures.json.
print()
print("Control (same head, but a head that edits the waivers file, e.g. PR #500's head):")
calls.clear()
def control_git(*args):
    if args[0] == "diff":
        out = wr.PATH            # pretend the diff names the waivers file
    else:
        out = git(*args)
    calls.append((" ".join(args), out))
    return out
pr_control = dict(pr, user={"login": "Daxiongmao87"})   # author == last waivers-file author
reason = wr.check(pr_control, run=control_git, read=fake_api)
print("    waiver_review.check() ->", repr(reason))
