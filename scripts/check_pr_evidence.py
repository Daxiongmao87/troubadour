"""Read a PR event or Markdown body. Never execute or echo contributor text."""
import argparse
import json
import re
from pathlib import Path

FIELDS = {
    "scope", "deviations", "test_evidence", "test_output", "red_before_green",
    "journey_edges", "documentation", "security_impact", "dependencies",
    "migration", "limitations", "limits",
}
TYPES = {"feat", "fix", "perf", "security", "refactor", "docs", "test",
         "chore", "ci", "build", "style", "revert"}
MAINTENANCE = {"chore", "ci", "build", "style", "docs", "test"}
GENERATED = re.compile(r"^(?:Merge |Revert \"|fixup! |squash! |amend! )")


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def answered(value):
    if not isinstance(value, str):
        return False
    value = value.strip().casefold()
    return bool(value.strip(". -:")) and value not in {
        "null", "tbd", "todo", "n/a", "na", "n/a:", "not applicable", "..."
    }


def sections(body):
    """Only prose outside fenced examples can supply issue references."""
    prose, blocks, lines = [], [], []
    marker = None
    recording = False
    for line in body.splitlines():
        if marker:
            if line.strip().rstrip(marker[0]) == "" and line.strip().startswith(marker):
                marker = None
                if recording:
                    blocks.append("\n".join(lines))
                    recording = False
            elif recording:
                lines.append(line)
        elif match := re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line):
            marker = match[1]
            recording = match[2].strip() == "pr-evidence"
            lines.clear()
        else:
            prose.append(line)
    if recording or len(blocks) != 1:
        raise ValueError("expected a single fenced manifest")
    return json.loads(blocks[0], object_pairs_hook=unique), "\n".join(prose)


def conventional(title):
    match = re.fullmatch(r"([a-z]+)(?:\([^()\r\n]+\))?!?: [^\s].*", title)
    return match if match and match[1] in TYPES else None


def validate(title, body):
    if not isinstance(title, str) or not isinstance(body, str):
        return False
    match = conventional(title)
    if not match:
        return False
    # Remove HTML comments without letting hidden links count.
    visible = []
    for i, part in enumerate(body.split("<!--")):
        if i and "-->" not in part:
            return False
        visible.append(part.partition("-->")[2] if i else part)
    data, prose = sections("".join(visible))
    if not isinstance(data, dict) or set(data) != FIELDS | {"issues", "maintenance"}:
        return False
    if not all(answered(data[key]) for key in FIELDS):
        return False
    for key in ("test_evidence", "test_output", "scope"):
        if data[key].strip().lower().startswith(("n/a", "none")):
            return False
    issues, reason = data["issues"], data["maintenance"]
    if not isinstance(issues, dict):
        return False
    if not issues:
        return (match[1] in MAINTENANCE and answered(reason)
                and reason.strip().lower() != "none" and any(c.isalpha() for c in reason))
    links = set(re.findall(r"(?<![\w/])#([1-9][0-9]*)\b", prose))
    return reason is None and all(
        number in links and isinstance(ids, list) and ids and
        all(answered(key) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", key) for key in ids)
        and len(set(ids)) == len(ids)
        for number, ids in issues.items()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--event", type=Path)
    source.add_argument("--body", type=Path)
    source.add_argument("--commit-message", type=Path)
    parser.add_argument("--title")
    args = parser.parse_args()
    try:
        if args.commit_message:
            with args.commit_message.open(encoding="utf-8") as stream:
                subject = next((line.rstrip("\r\n") for line in stream
                                if line.strip() and not line.startswith("#")), "")
            if not conventional(subject) and not GENERATED.match(subject):
                print("Expected a conventional subject such as fix(chat): restore focus")
                return 1
            return 0
        if args.event:
            pr = json.loads(args.event.read_text(encoding="utf-8"))["pull_request"]
            ok = validate(pr["title"], pr["body"])
        else:
            ok = validate(args.title, args.body.read_text(encoding="utf-8"))
    except (KeyError, OSError, RecursionError, TypeError, ValueError):
        ok = False
    if not ok:
        print("Check the conventional title, issue links and pr-evidence block against CONTRIBUTING.md.")
        return 1
    print("PR evidence structure verified. Reviewers still need to check the evidence.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
