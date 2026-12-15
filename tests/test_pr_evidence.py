"""Run the public PR contract against inert files, including edited metadata."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
script = root / "scripts/check_pr_evidence.py"
valid = dict(issues={"182": ["AC-1"], "49": ["AC-2"]}, maintenance=None,
             scope="Validate the public contract", deviations="none",
             test_evidence="python3 tests/test_pr_evidence.py", test_output="PASS public contract",
             red_before_green="N/A: new check", journey_edges="N/A: no app changes",
             documentation="CONTRIBUTING.md", security_impact="Read-only event",
             dependencies="none", migration="revert the workflow", limitations="syntax only", limits="none")


def block(data):
    return "```pr-evidence\n" + json.dumps(data) + "\n```"


def check(label, body, expected, title="ci: validate PR evidence"):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "event.json"
        path.write_text(json.dumps({"pull_request": {"title": title, "body": body}}))
        result = subprocess.run([sys.executable, str(script), "--event", str(path)],
                                cwd=tmp, capture_output=True, text=True)
        assert result.returncode == expected, (label, result.stdout, result.stderr)
        assert "::error::" not in result.stdout + result.stderr
        print("PASS", label)


links = "\nRefs #182 and #49"
good = block(valid) + links
check("multi-issue", good, 0)
check("metadata edit removed link", block(valid) + "\nRefs #182", 1)
check("comment cannot supply a link", block(valid) + "\n<!-- Refs #182 and #49 -->", 1)
check("invalid title", good, 1, "do stuff")
check("breaking syntax", good, 0, "build(server)!: update")
check("absent", links, 1)
check("multiple", good + "\n" + good, 1)
check("unfilled", (root / ".github/PULL_REQUEST_TEMPLATE.md").read_text(), 1)
check("duplicate JSON key", good.replace('"scope":', '"scope":"x","scope":'), 1)
check("no criterion", block(dict(valid, issues={"182": []})) + links, 1)
check("maintenance", block(dict(valid, issues={}, maintenance="Refresh dependency lock")), 0,
      "chore(deps): refresh lock")
check("missing reason", block(dict(valid, issues={}, maintenance="N/A")), 1, "chore: cleanup")
check("feature cannot bypass", block(dict(valid, issues={}, maintenance="skip the issue")), 1,
      "feat: new screen")
check("no workflow commands in errors", block(dict(valid, test_output=None, **{"::error::": 1})) + links, 1)
check("punctuated placeholders rejected", block(dict(valid, red_before_green="N/A.")) + links, 1)
check("TBD punctuation rejected", block(dict(valid, red_before_green="TBD.")) + links, 1)
check("todo punctuation rejected", block(dict(valid, test_output="todo.")) + links, 1)
for key in valid.keys() - {"maintenance", "issues"}:
    check("missing " + key, block({k: v for k, v in valid.items() if k != key}) + links, 1)
rules = json.loads((root / ".github/rulesets/main.json").read_text())["rules"]
assert next(rule for rule in rules if rule["type"] == "pull_request")["parameters"]["dismiss_stale_reviews_on_push"]
contexts = {item["context"] for rule in rules if rule["type"] == "required_status_checks"
            for item in rule["parameters"]["required_status_checks"]}
assert {"PR evidence", "conventional title"} <= contexts, contexts
print("PASS stale approval dismissal and PR evidence/conventional title in checked-in policy")
