"""Check waiver authorship without executing proposed code (#201)."""
import json
import os
import subprocess
import sys
from pathlib import Path

PATH = ".github/release-known-failures.json"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def api(route):
    command = ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{route}"]
    if route.startswith("commits/"):
        return json.loads(subprocess.check_output(command))
    rows = subprocess.check_output(command + [
        "--paginate", "--jq", ".[] | @json"
    ], text=True)
    return [json.loads(line) for line in rows.splitlines()]


def check(pr, run=git, read=api):
    """Return a refusal reason, or None if this PR meets the policy."""
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    start = run("merge-base", base, head)
    if not run("diff", "--name-only", "--no-renames", start, head, "--", PATH):
        return None
    author = pr["user"]["login"].casefold()
    previous = run("log", "-1", "--format=%H", base, "--", PATH)
    if not previous:
        return None
    account = read(f"commits/{previous}")["author"]
    if not account or not account.get("login"):
        return "Cannot verify the last known-failures waiver author on the base branch."
    if account["login"].casefold() == author:
        return "The previous known-failures waiver author must ask another contributor to propose this change."
    return None


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    try:
        reason = check(event["pull_request"])
    except (KeyError, ValueError, TypeError, OSError, subprocess.CalledProcessError):
        sys.exit("Cannot verify release waiver evidence. Check the file, repository history and API access.")
    if reason:
        sys.exit(reason)
    print("Release waiver review passed")
