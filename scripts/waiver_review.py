"""Check waiver authorship and human review without executing proposed code."""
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
        "--paginate", "--jq", ".[] | {user,state,commit_id} | @json"
    ], text=True)
    return [json.loads(line) for line in rows.splitlines()]


def check(pr, owner, run=git, read=api):
    """Return a refusal reason, or None if this PR meets the policy."""
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    start = run("merge-base", base, head)
    if not run("diff", "--name-only", "--no-renames", start, head, "--", PATH):
        return None

    author = pr["user"]["login"].casefold()
    previous = run("log", "-1", "--format=%H", base, "--", PATH)
    if previous:
        account = read(f"commits/{previous}")["author"]
        if not account or not account.get("login"):
            return "Cannot verify the last known-failures waiver author on the base branch."
        if account["login"].casefold() == author:
            return "The previous known-failures waiver author must ask another contributor to propose this change."

    def failures(revision):
        entry = run("ls-tree", revision, "--", PATH)
        if not entry:
            return "[]"
        if not entry.startswith("100644 blob "):
            raise ValueError("The known-failures file must be a regular JSON file")
        values = json.loads(run("show", f"{revision}:{PATH}"))["failures"]
        if not isinstance(values, list):
            raise ValueError("Expected a failures array")
        return json.dumps(values, sort_keys=True)

    if failures(start) == failures(head):
        return None
    if author == owner.casefold():
        return "An independent contributor must propose the waiver so the owner can review it."
    # GitHub lists reviews in chronological order. Comments do not change a decision.
    approved = False
    for review in read(f"pulls/{pr['number']}/reviews"):
        user = review.get("user") or {}
        if user.get("type") != "User" or user.get("login", "").casefold() != owner.casefold():
            continue
        if review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            approved = review["state"] == "APPROVED" and review["commit_id"] == head
    if not approved:
        return "Release waiver changes require repository owner approval on the current PR head."
    return None


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    try:
        reason = check(event["pull_request"], os.environ["GITHUB_REPOSITORY_OWNER"])
    except (KeyError, ValueError, TypeError, OSError, subprocess.CalledProcessError):
        sys.exit("Cannot verify release waiver evidence. Check the file, repository history and API access.")
    if reason:
        sys.exit(reason)
    print("Release waiver review passed")
