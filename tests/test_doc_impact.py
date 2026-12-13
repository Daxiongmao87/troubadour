"""Run documentation impact policy against changes, including a real Git diff."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import doc_impact as impact  # noqa: E402


def check(name, success):
    print("PASS" if success else "FAIL", name)
    assert success, name


web = [("M", "web/chat.js")]
both = web + [("M", "server/routes.py")]
check("code without docs", impact.missing(web, "") == ["web"])
check("unrelated docs", impact.missing(web + [("M", "SECURITY.md")], "") == ["web"])
check("deleted guide", impact.missing(web + [("D", "README.md")], "") == ["web"])
check("multiple areas", impact.missing(both + [("M", "docs/architecture.md")], "") == ["web"])
check("matching docs", not impact.missing(both + [("A", "docs/journeys/J03-chat.json"),
                                                  ("M", "docs/architecture.md")], ""))
check("deleting source still affects documentation", impact.missing([("D", "server/auth.py")], ""))
check("test-only", not impact.missing([("A", "tests/test.py")], ""))
line = "Documentation: N/A — internal rename only"
check("justified exception", not impact.missing(both, line))
for body in ("Documentation: N/A", "Documentation: N/A - TBD", "Documentation: N/A - ...",
             "> " + line, "<!-- " + line + " -->", "```\n" + line + "\n```"):
    check("reject bare or hidden exception", impact.missing(web, body) == ["web"])

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        *args], cwd=tmp, text=True).strip()

    git("init", "-q")
    (root / "web").mkdir()
    (root / "web/old.js").write_text("original")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("mv", "web/old.js", "moved\nfile.js")
    git("commit", "-qm", "move")
    head = git("rev-parse", "HEAD")
    path = root / "pr.json"
    import os
    old = os.getcwd()
    try:
        os.chdir(tmp)
        for current, body, result in ((base, line, 2), (head, None, 1), (head, line, 0)):
            path.write_text(json.dumps({"head": {"sha": current}, "base": {"sha": base}, "body": body}))
            check(f"rename and live body, exit {result}", impact.main(base, head, path) == result)
    finally:
        os.chdir(old)
