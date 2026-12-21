#!/usr/bin/env python3
"""scripts/pr_title.py: the title a pull request gets where it is created (issue #298).

A pull request opened from an issue arrives titled with the issue's story, so the
required `conventional title` check is red before anyone can do anything about it:
the action re-reads `pull_request.title` over REST and validates nothing else
(`.github/workflows/pr-title.yml`). The title therefore has to be composed by the
step that opens the pull request, out of the branch's own change.

So every rule is tested with the branch it is meant to serve, in a real git
repository: expected values written first. The dominant `fix`/`feat` commit supplies
type, scope and summary; a branch whose commits say nothing conventional takes the
release class of its paths; a scope is taken from the repository's own titles or
left out, never invented; a story issue title becomes a summary with a type rather
than a title; the `(#issue)` suffix is added once; a branch with nothing to say is
refused rather than filled with the issue title; and every title composed parses
under the check's own grammar -- which the titles on main also satisfy. `--set`
covers the retitle that issue #297 missed: against a stubbed GitHub API and a stubbed
`gh`, including that a refusal is reported and the token never reaches the output.

Standard library only, no network: the API stub is a loopback HTTP server.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pr_title.py"
sys.path.insert(0, str(ROOT / "scripts"))

import pr_title  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
TMP = Path(tempfile.mkdtemp(prefix="pr-title-"))

STORY = ("node.exec ignores the timeout you pass: any remote command over ~30s "
         "always fails")

BASE_FILES = {
    "server/notify.py": "def dial():\n    return 1\n",
    "server/cards.py": "def validate():\n    return 1\n",
    "server/nodes.py": "def poll():\n    return 1\n",
    "web/cards.js": "export const card = 1;\n",
    "web/nodes.js": "export const row = 1;\n",
    "tests/test_input_cards.py": "def test_card():\n    assert True\n",
    "docs/guide.md": "# Guide\n",
    ".github/workflows/ci.yml": "name: CI\n",
    "nodes/agent.py": "def main():\n    return 1\n",
    "CHANGELOG.md": "# Changelog\n",
    "requirements.txt": "fastapi==0.121.2\n",
}


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:220]}")


def git(repo: Path, *args: str, required: bool = True) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    assert proc.returncode == 0 or not required, (args, proc.stderr)
    return proc.stdout


def new_repo(name: str) -> Path:
    """A throwaway repository with the shape of this one and a history to learn from."""
    repo = TMP / name
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "author@example.invalid"), ("user.name", "Author"),
                       ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    for rel, text in BASE_FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feat: Troubadour 1.0.0")
    return repo


def commit(repo: Path, message: str, files: dict[str, str], branch: str = "") -> None:
    if branch:
        git(repo, "checkout", "-q", "-b", branch)
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


def history(repo: Path, entries: list[tuple[str, dict[str, str]]]) -> None:
    """Commits already on main, so a scope can be learned from them the way it is here."""
    for message, files in entries:
        commit(repo, message, files)


def compose(repo: Path, **kwargs) -> dict:
    return pr_title.compose(repo, **kwargs)


def title_of(repo: Path, **kwargs) -> str:
    return compose(repo, **kwargs)["title"]


def refused(repo: Path, **kwargs) -> str:
    try:
        compose(repo, **kwargs)
    except pr_title.ComposeError as exc:
        return str(exc)
    return ""


def cli(args: list[str], env: dict[str, str] | None = None):
    run_env = {k: v for k, v in os.environ.items()
               if k not in ("GITHUB_BASE_REF", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_REPOSITORY")}
    run_env.update(env or {})
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, env=run_env, cwd=ROOT)
    return proc.returncode, proc.stdout, proc.stderr


# ---------------------------------------------------------------- the check's grammar
def test_the_grammar_is_the_check_s() -> None:
    types = pr_title.release_types()
    check("the release types are read from the check's own workflow",
          types == ["feat", "fix", "docs", "refactor", "test", "chore", "ci", "perf",
                    "security", "build", "style", "revert"], types)
    ok, why = pr_title.parses(STORY, types)
    check("the issue's story is what the check fails: no release type",
          not ok and "No release type" in why.replace("no release type", "No release type"),
          why)
    check("a bare type with no subject fails", pr_title.parses("fix: ", types)[0] is False
          or pr_title.parses("fix:", types)[0] is False)
    check("an unknown release type fails with the list named",
          not pr_title.parses("release(notify): a thing", types)[0]
          and "feat, fix" in pr_title.parses("release(notify): a thing", types)[1])
    check("the house title parses",
          pr_title.parses("fix(notify): let a completed direct reply actually reach you "
                          "(#70) (#121)", types)[0])


# ---------------------------------------------------------------- from the branch
def test_conventional_commits_decide() -> None:
    repo = new_repo("conventional")
    history(repo, [("fix(cards): make validate_only preflight single-flight per card (#101)",
                    {"server/cards.py": "def validate():\n    return 2\n"})])
    commit(repo, "feat(cards): secret_input capture card that vaults without entering the "
                 "event log", {"server/cards.py": "def validate():\n    return 3\n"},
           branch="vesper/55-secret-input")
    commit(repo, "test(cards): cover the vaulted path",
           {"tests/test_input_cards.py": "def test_card():\n    assert 1\n"})
    commit(repo, "wip", {"tests/test_input_cards.py": "def test_card():\n    assert 2\n"})
    commit(repo, "fix(cards): close the review round on card preflight",
           {"server/cards.py": "def validate():\n    return 4\n"})
    decision = compose(repo)
    check("the type, scope and summary come from the branch's own commits",
          decision["title"] == ("feat(cards): secret_input capture card that vaults without "
                                "entering the event log (#55)"), decision["title"])
    check("a feat and a fix tie goes to feat, because the capability sets the class",
          "feat wins the tie" in " ".join(decision["reasons"]), decision["reasons"])
    check("'wip' and a review follow-up are never the source of the title",
          "wip" not in decision["title"] and "review round" not in decision["title"],
          decision["title"])

    repo2 = new_repo("fix-wins")
    commit(repo2, "fix(cards): preflight is single-flight again",
           {"server/cards.py": "def validate():\n    return 9\n"}, branch="fix/cards-101")
    commit(repo2, "test(cards): a case for it",
           {"tests/test_input_cards.py": "def test_card():\n    assert 3\n"})
    for n in (2, 3):
        commit(repo2, f"feat(cards): a card gallery that shows card {n}",
               {"web/cards.js": f"export const card = {n};\n"})
    check("the dominant fix/feat type wins, not the first commit",
          title_of(repo2) == "feat(cards): a card gallery that shows card 2 (#101)",
          title_of(repo2))

    repo3 = new_repo("test-only")
    commit(repo3, "test(identity): fake store resolves only the chats the test made",
           {"tests/test_input_cards.py": "def test_card():\n    assert 4\n"},
           branch="work-o-tron/issue-125")
    check("conventional test commits still title a test change",
          title_of(repo3) == ("test(identity): fake store resolves only the chats the test "
                              "made (#125)"), title_of(repo3))

    repo4 = new_repo("scope-from-commit")
    commit(repo4, "fix(notify): the completed reply reaches you",
           {"server/nodes.py": "def poll():\n    return 2\n", "web/nodes.js": "x\n"},
           branch="fix/70-reply")
    check("the commit's own scope beats anything derived from the paths",
          title_of(repo4) == "fix(notify): the completed reply reaches you (#70)",
          title_of(repo4))

    committed = new_repo("noise-with-fix")
    commit(committed, "wip", {"server/nodes.py": "def poll():\n    return 3\n"},
           branch="work-o-tron/issue-199")
    commit(committed, "fixup! the poll loop", {"server/nodes.py": "def poll():\n    return 4\n"})
    commit(committed, "Merge branch 'main' into work-o-tron/issue-199",
           {"server/nodes.py": "def poll():\n    return 4.5\n"})
    commit(committed, "address review comments", {"server/nodes.py": "def poll():\n    return 4.6\n"})
    commit(committed, "fix(nodes): poll keeps its place when the endpoint is down",
           {"server/nodes.py": "def poll():\n    return 5\n"})
    check("the one conventional commit among the noise is the source",
          title_of(committed) == ("fix(nodes): poll keeps its place when the endpoint is "
                                  "down (#199)"), title_of(committed))


def test_class_of_the_change_when_no_commit_is_conventional() -> None:
    docs = new_repo("docs")
    commit(docs, "expand the broker spike with the OpenShell evaluation",
           {"docs/guide.md": "# Guide\n\nmore\n", "CHANGELOG.md": "# Changelog\n\n- entry\n"},
           branch="docs/broker-spike")
    check("documentation-only change is a docs title",
          title_of(docs) == "docs: expand the broker spike with the OpenShell evaluation",
          title_of(docs))

    tests = new_repo("tests")
    commit(tests, "fake store resolves only the chats the test made",
           {"tests/test_input_cards.py": "def test_card():\n    assert 5\n"},
           branch="work-o-tron/issue-125")
    check("tests-only change is a test title, and never test(tests)",
          title_of(tests) == "test: fake store resolves only the chats the test made (#125)",
          title_of(tests))

    ci = new_repo("ci")
    commit(ci, "add a dry run that builds and verifies without publishing",
           {".github/workflows/ci.yml": "name: CI\n\non: pull_request\n"}, branch="ci/dry-run")
    check("workflow-only change is a ci title, and never ci(ci)",
          title_of(ci) == "ci: add a dry run that builds and verifies without publishing",
          title_of(ci))

    deps = new_repo("deps")
    history(deps, [("chore(deps): bump the python group with five updates",
                    {"requirements.txt": "fastapi==0.121.3\n"})])
    commit(deps, "bump fastapi to the release that fixes the header leak",
           {"requirements.txt": "fastapi==0.122.0\n"}, branch="chore/pin-fastapi")
    check("a dependency-only change is a chore title",
          title_of(deps) == ("chore(deps): bump fastapi to the release that fixes the header "
                             "leak"), title_of(deps))

    added = new_repo("added")
    commit(added, "let the agent see sandbox image files",
           {"server/images.py": "def read_image():\n    return 1\n"}, branch="feat/image-read")
    check("a new product file is a feat title",
          title_of(added).startswith("feat: let the agent see sandbox image files"),
          title_of(added))

    code = new_repo("code")
    commit(code, "the reply dial rings once per reply",
           {"server/notify.py": "def dial():\n    return 7\n"}, branch="fix/reply-dial")
    check("a change to existing product code is a fix title",
          title_of(code).startswith("fix"), title_of(code))


def test_the_scope_is_the_area_the_change_touches() -> None:
    repo = new_repo("learned-scope")
    history(repo, [("fix(notify): the dial rings twice for one reply",
                    {"server/notify.py": "def dial():\n    return 2\n"}),
                   ("feat(notify): a reply notice that survives a reconnect",
                    {"server/notify.py": "def dial():\n    return 3\n"})])
    commit(repo, "the completed reply never reaches the phone",
           {"server/notify.py": "def dial():\n    return 8\n"}, branch="work-o-tron/issue-70")
    decision = compose(repo)
    check("the scope is learned from the titles this repository has already used",
          decision["type"] == "fix" and decision["scope"] == "notify", decision["title"])

    repo2 = new_repo("node-scope")
    commit(repo2, "the agent keeps its place when a node drops",
           {"nodes/agent.py": "def main():\n    return 2\n"}, branch="fix/84-nodes")
    check("a directory whose name is the scope gives the scope",
          title_of(repo2) == "fix(nodes): the agent keeps its place when a node drops (#84)",
          title_of(repo2))

    repo3 = new_repo("no-scope")
    commit(repo3, "the reply and the poll agree on one clock",
           {"server/notify.py": "def dial():\n    return 4\n",
            "server/nodes.py": "def poll():\n    return 4\n"}, branch="fix/clock")
    check("no scope is invented where the repository has no name for the area",
          title_of(repo3) == "fix: the reply and the poll agree on one clock", title_of(repo3))

    repo4 = new_repo("two-scopes")
    history(repo4, [("fix(notify): the dial rings twice", {"server/notify.py": "a\n"}),
                    ("fix(cards): the preflight runs once", {"server/cards.py": "b\n"})])
    commit(repo4, "the dial and the card agree", {"server/notify.py": "c\n",
                                                  "server/cards.py": "d\n"},
           branch="fix/both")
    check("a change that splits between two known areas takes no scope",
          title_of(repo4) == "fix: the dial and the card agree", title_of(repo4))


def test_the_issue_story_never_lands_as_the_title() -> None:
    repo = new_repo("story")
    history(repo, [("fix(nodes): the exec call waits for the answer",
                    {"nodes/agent.py": "def main():\n    return 3\n"})])
    commit(repo, "wip", {"nodes/agent.py": "def main():\n    return 4\n"},
           branch="work-o-tron/issue-296")
    decision = compose(repo, issue_title=STORY)
    check("the story title is not the title (issue #297)",
          decision["title"] != STORY and not decision["title"].startswith("node.exec"),
          decision["title"])
    check("it becomes the summary, with a release type and the issue named",
          decision["title"] == f"fix(nodes): {STORY} (#296)", decision["title"])

    prose = new_repo("prose")
    commit(prose, "make the exec call honour the timeout you pass",
           {"nodes/agent.py": "def main():\n    return 5\n"}, branch="work-o-tron/issue-296")
    check("a branch's own prose wins over the issue's words",
          title_of(prose, issue_title=STORY) == ("fix(nodes): make the exec call honour the "
                                                 "timeout you pass (#296)"),
          title_of(prose, issue_title=STORY))

    silent = new_repo("silent")
    commit(silent, "wip", {"nodes/agent.py": "def main():\n    return 6\n"},
           branch="work-o-tron/issue-296")
    check("a branch with nothing to say is refused, not titled from the issue",
          "cannot compose a title" in refused(silent) and "--issue-title" in refused(silent),
          refused(silent))

    empty = new_repo("empty")
    git(empty, "checkout", "-q", "-b", "work-o-tron/issue-9")
    check("a branch with no commits is a refusal, not an empty title",
          "nothing to title" in refused(empty), refused(empty))


def test_the_issue_reference() -> None:
    repo = new_repo("reference")
    commit(repo, "fix(notify): let a completed direct reply actually reach you (#70)",
           {"server/notify.py": "def dial():\n    return 9\n"}, branch="fix/70-reply-notify")
    check("the (#issue) reference is added once, and the squash title reads right",
          title_of(repo) == ("fix(notify): let a completed direct reply actually reach you "
                             "(#70)"), title_of(repo))

    other = new_repo("other-reference")
    commit(other, "fix(cards): the card that follows #101 lands",
           {"server/cards.py": "def validate():\n    return 5\n"}, branch="fix/105-follow")
    check("a reference inside the sentence is not the issue suffix",
          title_of(other) == "fix(cards): the card that follows #101 lands (#105)",
          title_of(other))

    plain = new_repo("plain-reference")
    commit(plain, "fix(cards): the card opens once", {"server/cards.py": "x\n"},
           branch="fix/cards")
    check("--issue names the issue when the branch cannot",
          title_of(plain, issue=137) == "fix(cards): the card opens once (#137)",
          title_of(plain, issue=137))

    caps = new_repo("caps")
    commit(caps, "CI must not swallow the allowlist proof",
           {".github/workflows/ci.yml": "name: CI\n\non: push\n"}, branch="ci/proof")
    check("an all-caps first word keeps its case; a sentence loses its capital",
          title_of(caps) == "ci: CI must not swallow the allowlist proof", title_of(caps))

    sentence = new_repo("sentence")
    commit(sentence, "The reply dial rings once", {"server/notify.py": "x\n"},
           branch="fix/dial")
    check("a sentence-cased subject is lower-cased the way main writes it",
          title_of(sentence) == "fix: the reply dial rings once", title_of(sentence))


# ---------------------------------------------------------------- every title parses
def test_every_composed_title_parses_under_the_check() -> None:
    types = pr_title.release_types()
    titles = []
    for name in ("conventional", "fix-wins", "test-only", "docs", "tests", "ci", "deps",
                 "added", "code", "learned-scope", "node-scope", "no-scope", "story", "caps"):
        repo = TMP / name
        try:
            titles.append(title_of(repo, issue=1, issue_title=STORY))
        except pr_title.ComposeError:
            titles.append(title_of(repo, issue=1))
    bad = [t for t in titles if not pr_title.parses(t, types)[0]]
    check(f"all {len(titles)} titles composed here parse under the check", not bad, bad)


def test_the_titles_on_main_parse_too() -> None:
    """Acceptance: `git log --format=%s main -20` still reads as PR titles.

    The titles on main *are* the merged pull request titles, so if they stop parsing
    under the grammar the check uses, the grammar this suite mirrors is wrong.
    """
    # Detached PR and tag checkouts have origin/main but no local main.
    ref = "refs/heads/main"
    if not git(ROOT, "rev-parse", "--verify", "--quiet", ref, required=False):
        ref = "refs/remotes/origin/main"
    subjects = [s for s in git(ROOT, "log", "--format=%s", "--no-merges", "-n", "20",
                               ref, required=False).splitlines() if s.strip()]
    if len(subjects) < 10:      # a shallow or main-less checkout: an environment gap
        print("SKIP the last 20 titles on main parse [no main branch with 20 commits here]")
        return
    types = pr_title.release_types()
    bad = [s for s in subjects if not pr_title.parses(s, types)[0]]
    check(f"the last {len(subjects)} non-merge titles on main parse under the same grammar",
          not bad, bad[:3])


# ---------------------------------------------------------------- the retitle step
class StubAPI(BaseHTTPRequestHandler):
    """A stand-in for the REST endpoint that retitle talks to (no network)."""

    status = 200
    payload: dict = {}
    seen: list[dict] = []

    def do_PATCH(self) -> None:  # noqa: N802 - the HTTP verb is the method name
        length = int(self.headers.get("Content-Length") or 0)
        StubAPI.seen.append({"path": self.path, "body": self.rfile.read(length).decode(),
                             "auth": self.headers.get("Authorization"),
                             "api": self.headers.get("X-GitHub-Api-Version")})
        data = json.dumps(StubAPI.payload).encode()
        self.send_response(StubAPI.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), StubAPI)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
API_URL = f"http://127.0.0.1:{SERVER.server_address[1]}"
TOKEN = "ghp_realtoken-looking-string"


def set_repo() -> Path:
    """A fixture branch to retitle, with a title to give it."""
    repo = TMP / "retitle"
    if not repo.exists():
        commit(new_repo("retitle"), "the dial rings for a reply that is already read",
               {"server/notify.py": "def dial():\n    return 11\n"},
               branch="work-o-tron/issue-70")
    return repo


def test_retitle_over_the_rest_api() -> None:
    repo = set_repo()
    want = title_of(repo)
    StubAPI.seen, StubAPI.status, StubAPI.payload = [], 200, {"title": want}
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298",
                          "--no-gh"],
                         env={"GITHUB_API_URL": API_URL, "GH_TOKEN": TOKEN})
    body = json.loads(StubAPI.seen[0]["body"]) if StubAPI.seen else {}
    check("--set patches exactly the pull request asked for",
          code == 0 and StubAPI.seen and StubAPI.seen[0]["path"] ==
          "/repos/octo/troubadour/pulls/298" and body.get("title") == want,
          [code, StubAPI.seen[:1]])
    check("the retitle sends the composed title, the bearer token and the API version",
          StubAPI.seen and StubAPI.seen[0]["auth"] == f"Bearer {TOKEN}"
          and StubAPI.seen[0]["api"] == "2022-11-28", StubAPI.seen[:1])
    check("the token never reaches the output", TOKEN not in out + err, (out + err)[:200])

    StubAPI.seen, StubAPI.status = [], 403
    StubAPI.payload = {"message": "Resource not accessible by integration"}
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298",
                          "--no-gh"], env={"GITHUB_API_URL": API_URL, "GH_TOKEN": TOKEN})
    check("a refused retitle fails the step instead of leaving the story title (issue #297)",
          code == 1 and "403" in err and "Resource not accessible" in err, err[:220])
    check("a refusal still does not print the token", TOKEN not in out + err, err[:200])

    StubAPI.seen, StubAPI.status, StubAPI.payload = [], 200, {"title": STORY}
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298",
                          "--no-gh"], env={"GITHUB_API_URL": API_URL, "GH_TOKEN": TOKEN})
    check("a title the pull request did not take is reported, not assumed",
          code == 1 and "still reads" in err, err[:220])

    StubAPI.seen = []
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298",
                          "--no-gh"], env={"GITHUB_API_URL": API_URL})
    check("no token to retitle with is bad input, said at once",
          code == 2 and "token" in err, [code, err[:200]])

    StubAPI.seen = []
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298",
                          "--no-gh"], env={"GITHUB_API_URL": "file:///tmp", "GH_TOKEN": TOKEN})
    check("an API base that is not https (or loopback http) is refused before sending",
          code == 2 and "https" in err and not StubAPI.seen, [code, err[:200]])

    StubAPI.seen = []
    code, out, err = cli(["--root", str(repo), "--set", "298", "--no-gh"],
                         env={"GITHUB_API_URL": API_URL, "GH_TOKEN": TOKEN})
    check("with no owner/repo to retitle the step fails rather than guessing one",
          code == 2 and "owner/repo" in err and not StubAPI.seen, [code, err[:200]])


def test_retitle_through_gh() -> None:
    repo = set_repo()
    want = title_of(repo)
    bindir = TMP / "bin"
    bindir.mkdir(exist_ok=True)
    log = TMP / "gh-calls.txt"
    log.unlink(missing_ok=True)
    stub = bindir / "gh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf \'%s\\n\' "$@" >> "{log}"\n'
        'title=""\n'
        'for a in "$@"; do case "$a" in title=*) title="${a#title=}";; esac; done\n'
        'printf \'{"title": "%s"}\\n\' "$title"\n')
    stub.chmod(0o755)
    if shutil.which("gh", path=str(bindir) + os.pathsep + os.environ.get("PATH", "")) != str(stub):
        check("gh retitle [cannot put the stub first on PATH]", True, "skipped")
        return
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298"],
                         env={"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
                              "GH_TOKEN": TOKEN})
    calls = log.read_text().splitlines() if log.exists() else []
    check("gh patches the same endpoint with the composed title",
          code == 0 and "repos/octo/troubadour/pulls/298" in calls
          and f"title={want}" in calls, calls[:6])
    check("gh is called with the token in the environment, never in the arguments",
          "--header" not in " ".join(calls) and TOKEN not in " ".join(calls), calls[:6])

    stub.write_text("#!/usr/bin/env bash\n"
                    'echo "gh: could not authenticate" >&2\n'
                    "exit 4\n")
    stub.chmod(0o755)
    code, out, err = cli(["--root", str(repo), "--slug", "octo/troubadour", "--set", "298"],
                         env={"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
                              "GH_TOKEN": TOKEN})
    check("a gh that fails fails the step, with gh's own reason",
          code == 1 and "could not authenticate" in err, err[:200])


def test_the_cli() -> None:
    repo = set_repo()
    code, out, err = cli(["--root", str(repo)])
    check("the plain run prints the title and nothing else",
          code == 0 and out.strip() == title_of(repo), out[:200])
    code, out, err = cli(["--root", str(repo), "--json"])
    data = json.loads(out) if code == 0 else {}
    check("--json explains every part of the title it composed",
          code == 0 and data.get("parses") is True and data.get("issue") == 70
          and len(data.get("reasons") or []) >= 2, out[:220])
    silent = TMP / "silent"
    code, out, err = cli(["--root", str(silent)])
    check("a refusal is exit 1 with the reason on stderr, and no title on stdout",
          code == 1 and "cannot compose" in err and out == "", [code, err[:200]])
    code, out, err = cli(["--root", str(TMP / "nowhere")])
    check("a directory that is not a repository is exit 2", code == 2 and "not a git" in err,
          [code, err[:160]])
    code, out, err = cli(["--root", str(repo), "--base", "no-such-branch"])
    check("a base branch that does not exist is exit 2 and names --base",
          code == 2 and "--base" in err, [code, err[:160]])


def test_post_merge_review_409() -> None:
    """Findings from the post-merge review of #318 (issue #409)."""
    # Diverged base: main advances after branching; title must come from the branch.
    repo = new_repo("diverged")
    commit(repo, "fix(notify): ring only for unread replies",
           {"server/notify.py": "def dial():\n    return 2\n"}, branch="fix/70-ring")
    git(repo, "checkout", "-q", "main")
    commit(repo, "feat(server): add a shiny main-only capability",
           {"server/cards.py": "def validate():\n    return 2\n"})
    commit(repo, "feat(server): add another main-only capability",
           {"server/nodes.py": "def poll():\n    return 2\n"})
    git(repo, "checkout", "-q", "fix/70-ring")
    check("a diverged base titles from the branch's own commits, not main's",
          title_of(repo) == "fix(notify): ring only for unread replies (#70)", title_of(repo))
    # Breaking marker survives composition and parsing.
    repo = new_repo("breaking")
    commit(repo, "feat(api)!: drop the old reply API",
           {"server/notify.py": "def dial():\n    return 3\n"}, branch="feat/api")
    check("a breaking commit keeps its ! in the composed title",
          title_of(repo, issue=71) == "feat(api)!: drop the old reply API (#71)",
          title_of(repo, issue=71))
    check("a breaking title parses under the check grammar",
          pr_title.parses("feat(api)!: drop the old reply API", pr_title.release_types())[0])
    # Slug / API-base / number validation.
    for bad in ("../..", "owner/..", "owner/repo?x=1", "owner/repo#frag"):
        try:
            pr_title.repo_slug(repo, bad); ok = False
        except pr_title.ConfigError:
            ok = True
        check(f"hostile slug {bad!r} is refused", ok)
    code, out, err = cli(["--root", str(repo), "--issue", "-5"])
    check("a negative --issue is exit 2", code == 2 and "positive" in err, [code, err[:120]])
    code, out, err = cli(["--root", str(repo), "--set", "0"])
    check("a zero --set is exit 2", code == 2 and "positive" in err, [code, err[:120]])
    # Branch inference and summary cleaning do not invent issue numbers or eat words.
    check("renovate/release branch numbers are not issue numbers",
          pr_title.issue_number(repo, "renovate/actions-checkout-5") is None
          and pr_title.issue_number(repo, "release-2") is None)
    check("clean_summary keeps a non-type leading word",
          pr_title.clean_summary("Note: the dial never rings", pr_title.release_types())
          == "note: the dial never rings")


if __name__ == "__main__":
    for fn in (test_the_grammar_is_the_check_s, test_conventional_commits_decide,
               test_class_of_the_change_when_no_commit_is_conventional,
               test_the_scope_is_the_area_the_change_touches,
               test_the_issue_story_never_lands_as_the_title, test_the_issue_reference,
               test_every_composed_title_parses_under_the_check, test_the_titles_on_main_parse_too,
               test_retitle_over_the_rest_api, test_retitle_through_gh, test_the_cli,
               test_post_merge_review_409):
        fn()
    SERVER.shutdown()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    sys.exit(1 if failed else 0)
