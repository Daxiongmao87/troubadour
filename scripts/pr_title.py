#!/usr/bin/env python3
"""pr_title.py - compose the conventional title a pull request deserves (issue #298).

    python3 scripts/pr_title.py [--base REF] [--issue N] [--issue-title TEXT] [--json]
    python3 scripts/pr_title.py --set PR_NUMBER [--slug owner/repo] [--no-gh]

Why this exists. A pull request opened straight from an issue is titled with the raw
issue title, and an issue title is written as a story ("node.exec ignores the timeout
you pass: any remote command over ~30s always fails") which never carries a release
type. The required check `conventional title` (`.github/workflows/pr-title.yml`,
amannn/action-semantic-pull-request) re-reads `pull_request.title` over REST and
validates only that string, so nothing in the repository -- no commit, no workflow
step, no file -- can make such a title pass. The title is also the squash-merge
commit message on main, which is where the changelog and the SemVer class come from.
So the title has to be right where the pull request is created; this script is what
that step composes, and `--set` is the retitle that the step which publishes the
description must also do (issue #297 published the description and left the title).

What it composes, in this order (CONTRIBUTING.md, "Pull request titles"):

1. **The branch's own commits.** Subjects on `BASE..HEAD` that already parse as
   `type(scope): summary` are the cheapest reliable source. The type is the dominant
   `fix`/`feat` one (a tie goes to `feat`, because a new capability is what decides
   the release class); with neither, the most frequent type. Merge commits and
   non-descriptive subjects ("wip", "address review", "fixup!") are not sources.
2. **The changelog class of the change**, when no commit subject parses: `chore` for
   dependency pins, `ci` for `.github/`, `docs` for documentation, `test` for tests,
   `feat` when a product file is added, `fix` otherwise.
3. **The summary text** is the chosen commit's own subject, without its prefix,
   without a trailing issue reference, lower-cased at the front like main writes it.
   Only when no commit says anything usable does `--issue-title` supply the words --
   with the type and scope composed here, which is what makes it a title.
4. **The scope** is the chosen commit's own scope; otherwise the area the changed
   paths fall in, taken from the scopes this repository's own history has used for
   those paths (`SEED_SCOPES` for the directories whose name is their scope), and
   omitted when the area is not one the repository has a name for. A scope is never
   invented: `requireScope` is false in the check, so no scope beats a wrong one.
5. **`(#issue)`** is appended, from `--issue` or the branch name, as main's titles
   have it (`fix(notify): let a completed direct reply actually reach you (#70)`).

What it never does. It does not truncate: a title is printed whole, and if GitHub
refuses it the API's own answer is what the step reports. It does not invent a
limit -- no window on the history it reads, no timeout of our own on the one call
that writes the title, because a number picked here would only decide how long to
wait before giving up on the rule (AGENTS.md, "never add a limit without
evidence"). And it does not guess: a branch it cannot name is refused with what is
missing said out loud, and a scope nobody has used for these paths is left out,
since `requireScope` is false and no scope beats a wrong one.

Exit status: 0 a title was composed (and applied, with `--set`), 1 the title could not
be composed (the branch says nothing to title) or could not be applied, 2 bad input
(no git repository, no base branch to compare against, no token or repository slug
to retitle with).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TITLE_WORKFLOW = ".github/workflows/pr-title.yml"
API_VERSION = "2022-11-28"

# The check's own grammar: conventional-commits-parser's header pattern as
# conventional-changelog-conventionalcommits defines it, which is what
# amannn/action-semantic-pull-request parses the title with (its
# src/validatePrTitle.js) when the workflow sets no headerPattern.
HEADER_RE = re.compile(r"^(?P<type>\w*)(?:\((?P<scope>[\w$.\-*\s]*)\))?(?P<breaking>!)?: (?P<subject>.*)$")
ISSUE_REF_RE = re.compile(r"\s*\(#\d+\)\s*$")
BRANCH_ISSUE_RES = (re.compile(r"issue-(\d+)"), re.compile(r"(?:^|/)(\d+)[-_]"),
                    re.compile(r"-(\d+)$"))
# a dependabot branch ends in an abbreviated commit SHA, which is not an issue number
NO_ISSUE_BRANCHES = ("dependabot/", "renovate/", "release-", "release/")
# A subject that names no change at all; the description lives elsewhere on the branch.
NOISE_RES = (
    re.compile(r"^(fixup|squash)!\s", re.I),
    re.compile(r"^merge\b", re.I),
    re.compile(
        r"^(wip|wiip|typo|typos|lint|format|formatting|style|style ?fix|cleanup|clean up|rebase|"
        r"bump|changelog|follow-?up|address(es)? review( ?comments?)?|review( ?comments?| ?feedback)|"
        r"minor|comments?|fix tests?|test fix|update (pr|branch)|debug)[.!]?$", re.I),
)
# Below this a subject names no change ("sure", "ok then", "as discussed"); it is a
# filter on what may *describe* the pull request, not a cap on anything.
MIN_SUMMARY_CHARS = 8

PRODUCT_DIRS = {"server", "agentcore", "web", "nodes", "android", "sandboxctl", "scripts"}
DEPENDENCY_PATHS = {"requirements.txt", "requirements-dev.txt", "package.json",
                    "package-lock.json", ".github/dependabot.yml", ".env.example"}
HISTORY_PATHS = {"CHANGELOG.md", "LICENSE"}
# Directories whose name is the scope main's titles use for them; only used when the
# branch's commits carry no scope and history teaches nothing about the changed paths.
SEED_SCOPES = {".github": "ci", "android": "android", "docs": "docs",
               "nodes": "nodes", "tests": "tests"}


class ComposeError(Exception):
    """The composer cannot name this change; it says why instead of guessing."""


class ApplyError(Exception):
    """The pull request exists; its title could not be written."""


class ConfigError(Exception):
    """Something the caller has to supply is missing; the tool cannot guess it."""


class GitError(Exception):
    """A git command this tool needs failed."""


def git(root: Path, *args: str, required: bool = True) -> str:
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if proc.returncode != 0:
        if required:
            raise GitError(f"git {' '.join(args)}: {proc.stderr.strip() or proc.stdout.strip()}")
        return ""
    return proc.stdout


def release_types(root: Path = ROOT) -> list[str]:
    """The release types the `conventional title` check accepts, read from its workflow.

    The list lives in one place: if the check ever accepts another type, the composer
    follows it without a second edit, and a title composed here cannot drift from the
    check that has to accept it.
    """
    path = root / TITLE_WORKFLOW
    if not path.exists():
        path = ROOT / TITLE_WORKFLOW
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    types: list[str] = []
    for i, line in enumerate(lines):
        if not re.match(r"^\s*types:\s*\|\s*$", line):
            continue
        indent = len(line) - len(line.lstrip())
        for nxt in lines[i + 1:]:
            if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                break
            word = nxt.split("#", 1)[0].strip()
            if word:
                types.append(word)
        break
    if not types:
        raise ComposeError(f"{TITLE_WORKFLOW} lists no release types; cannot compose a title "
                           f"that the `conventional title` check will accept")
    return types


def parse_conventional(subject: str, types: list[str]) -> tuple[str, str, str, bool] | None:
    """``(type, scope, summary, breaking)`` for a conventional header of a known type."""
    m = HEADER_RE.match(subject)
    if not m or m.group("type") not in types or not m.group("subject").strip():
        return None
    return (m.group("type"), (m.group("scope") or "").strip(),
            m.group("subject").strip(), bool(m.group("breaking")))


def is_descriptive(subject: str) -> bool:
    """Whether a commit subject says what the branch changed."""
    text = subject.strip()
    if any(r.match(text) for r in NOISE_RES):
        return False
    return len(text) >= MIN_SUMMARY_CHARS


def commit_subjects(root: Path, base: str) -> list[str]:
    """This branch's own commit subjects, oldest first, merge commits left out."""
    out = git(root, "log", "--reverse", "--no-merges", "--format=%s", f"{base}..HEAD")
    return [line for line in out.splitlines() if line.strip()]


def changed_paths(root: Path, base: str) -> list[tuple[str, str]]:
    """``(status, path)`` of the change, the way a pull request shows it (merge-base)."""
    out = git(root, "diff", "--name-status", "--find-renames", f"{base}...HEAD")
    entries: list[tuple[str, str]] = []
    for line in out.splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        entries.append((fields[0].split(",", 1)[0].strip(), fields[-1].strip()))
    return entries


def class_from_paths(entries: list[tuple[str, str]]) -> str:
    """The changelog class of a change whose commits say nothing conventional."""
    real = [p for _, p in entries if p not in HISTORY_PATHS] or [p for _, p in entries]
    if not real:
        raise ComposeError("the branch changes no files, so there is nothing to title")
    statuses = {p: s for s, p in entries}

    def is_dep(path: str) -> bool:
        return path in DEPENDENCY_PATHS or path.startswith(".github/dependabot")

    def is_ci(path: str) -> bool:
        return path.startswith(".github/")

    def is_docs(path: str) -> bool:
        return path.startswith("docs/") or path.endswith(".md")

    def is_test(path: str) -> bool:
        return path.startswith("tests/")

    if all(is_dep(p) for p in real):
        return "chore"
    if all(is_ci(p) for p in real):
        return "ci"
    if all(is_docs(p) for p in real):
        return "docs"
    if all(is_test(p) for p in real):
        return "test"
    if any(statuses.get(p) == "A" and p.split("/")[0] in PRODUCT_DIRS and not is_test(p)
           and not is_docs(p) for p in real):
        return "feat"
    return "fix"


def path_tokens(path: str) -> list[tuple[str, int]]:
    """The areas a path belongs to, weighted by how much each one says.

    Both the branch's paths and the historical ones come through here, so a scope is
    credited against exactly the tokens the change asks about. A top-level directory
    names a broad area (``server`` is half the product); the file or the directory a
    level down names a place; a file stem is weak on its own (``cards`` is a server
    module, a client module and a test) but a repository-root file *is* its own area,
    which is why ``requirements.txt`` is worth as much as a place.
    """
    parts = Path(path).parts
    tokens: list[tuple[str, int]] = []
    if len(parts) > 1:
        tokens.append((parts[0].lower(), 2))
        if len(parts) > 2:
            tokens.append(("/".join(parts[:2]).lower(), 3))
    stem = Path(path).stem
    if stem.startswith("test_"):
        stem = stem[5:]
    if stem and stem != "__init__":
        tokens.append((stem.lower(), 3 if len(parts) == 1 else 1))
    return tokens


def history_scopes(root: Path, types: list[str]) -> dict[str, Counter]:
    """Which paths each scope this repository has used covers, from its own whole log.

    One ``git log`` pass, not one per commit, and the whole history rather than a
    window: an area named once in 2024 is still the area's name. Scopes are learned,
    not listed, so the vocabulary follows the project ("notify", "cards",
    "scheduler") and retires with it.
    """
    out = git(root, "log", "--no-merges", "--format=\x01%s", "--name-only", "HEAD",
              required=False)
    vocab: dict[str, Counter] = {}
    scope: str | None = None
    for line in out.splitlines():
        if line.startswith("\x01"):
            parsed = parse_conventional(line[1:].strip(), types)
            scope = parsed[1] or None if parsed else None
            if scope:
                vocab.setdefault(scope, Counter())
        elif line.strip() and scope:
            for token, weight in path_tokens(line.strip()):
                vocab[scope][token] += weight
    return vocab


def scope_from_paths(entries: list[tuple[str, str]], root: Path, types: list[str]) -> tuple[str, str]:
    """The area the change falls in, or ``""`` when the repository has no name for it."""
    paths = [p for _, p in entries if p not in HISTORY_PATHS] or [p for _, p in entries]
    tokens: Counter = Counter()
    for path in paths:
        for token, weight in path_tokens(path):
            tokens[token] += weight
    tops = {p.split("/")[0] for p in paths}
    vocab = history_scopes(root, types)
    scores = {scope: sum(weight for token, weight in tokens.items() if token in counter)
              for scope, counter in vocab.items()}
    scores = {scope: score for scope, score in scores.items() if score >= 3}
    if scores:
        best = max(scores.values())
        winners = [s for s, v in scores.items() if v == best]
        if len(winners) == 1:
            return winners[0], f"scope learned from this repository's own titles for {sorted(tops)}"
    if len(tops) == 1 and next(iter(tops)) in SEED_SCOPES:
        seed = SEED_SCOPES[next(iter(tops))]
        return seed, f"scope taken from the only directory the change touches ({next(iter(tops))}/)"
    return "", "no scope: the changed paths fall in an area this repository has no name for"


def drop_echoed_scope(kind: str, scope: str) -> tuple[str, str]:
    """``ci(ci):`` and ``test(tests):`` say twice what the type already said.

    main writes ``ci:`` and ``test:`` bare when the whole change is that, so a scope
    that only repeats the release type is dropped rather than printed.
    """
    if scope and scope.lower().rstrip("s") == kind.rstrip("s"):
        return "", f"scope {scope!r} only repeats the release type {kind!r}, so it is left out"
    return scope, ""


def clean_summary(text: str, types: list[str] | None = None) -> str:
    """A commit or issue subject as a conventional-commit summary, in main's voice.

    Off comes the conventional prefix, any trailing ``(#12)`` reference (the
    ``(#issue)`` suffix is added once, at the end), trailing punctuation and the
    sentence capital. An all-caps first word ("CI", "SSRF") keeps its case.
    """
    m = HEADER_RE.match(text.strip())
    if m and (types is None or m.group("type") in types):
        text = m.group("subject")
    else:
        text = text.strip()
    text = ISSUE_REF_RE.sub("", text).strip()
    while ISSUE_REF_RE.search(text):
        text = ISSUE_REF_RE.sub("", text).strip()
    text = re.sub(r"\s+", " ", text).rstrip(".;:,").strip()
    if text and text[0].isupper():
        first = text.split(" ", 1)[0]
        if not (first.isalpha() and first.isupper() and len(first) > 1):
            text = text[0].lower() + text[1:]
    return text


def resolve_base(root: Path, base: str) -> str:
    def exists(ref: str) -> bool:
        return bool(git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}",
                        required=False).strip())

    if base:
        if exists(base):
            return base
        raise ConfigError(f"base branch {base!r} does not exist in this repository; pass one "
                          f"with --base (or leave it empty to use $GITHUB_BASE_REF or main)")
    for candidate in (os.environ.get("GITHUB_BASE_REF"), "main", "origin/main"):
        if candidate and exists(candidate):
            return candidate
    raise ConfigError("no base branch to compare against (tried $GITHUB_BASE_REF, main, "
                      "origin/main); pass one with --base")


def issue_number(root: Path, branch: str) -> int | None:
    """The issue this branch belongs to, when its name says so (`issue-298`, `fix/70-x`)."""
    name = branch or git(root, "rev-parse", "--abbrev-ref", "HEAD", required=False).strip()
    if name.startswith(NO_ISSUE_BRANCHES):
        return None
    for pattern in BRANCH_ISSUE_RES:
        m = pattern.search(name)
        if m:
            return int(m.group(1))
    return None


def compose(root: Path, base: str = "", issue: int | None = None, branch: str = "",
            issue_title: str = "") -> dict:
    """The title this change deserves, with the reason for each of its parts."""
    types = release_types(root)
    base = resolve_base(root, base)
    subjects = commit_subjects(root, base)
    entries = changed_paths(root, base)
    if not entries:
        raise ComposeError(f"nothing to title: HEAD is not ahead of {base}")
    reasons: list[str] = [f"{len(subjects)} commit(s) and {len(entries)} file(s) on {base}..HEAD"]

    usable = [s for s in subjects if is_descriptive(s)]
    conventional = [parse_conventional(s, types) for s in usable]
    conventional = [c for c in conventional if c]
    if conventional:
        counts = Counter(c[0] for c in conventional)
        if "fix" in counts and "feat" in counts:
            # a new capability decides the release class, so a tie is a minor bump
            winner = "feat" if counts["feat"] >= counts["fix"] else "fix"
            tie = "feat wins the tie" if counts["feat"] == counts["fix"] else "feat decides"
            reasons.append(f"{counts['feat']} feat and {counts['fix']} fix commit(s): {tie} "
                           f"because it sets the SemVer class")
        else:
            winner = next((t for t in ("fix", "feat") if t in counts), None)
            if winner:
                reasons.append(f"{counts[winner]} {winner} commit(s) decide the release type")
            else:
                first = [c[0] for c in conventional]
                winner = max(sorted(counts), key=lambda t: (counts[t], -first.index(t)))
                reasons.append(f"no fix or feat commit: {winner} is the most frequent type "
                               f"({counts[winner]})")
        kind, chosen = winner, next(c for c in conventional if c[0] == winner)
        scope = chosen[1]
        if scope:
            reasons.append(f"type and scope from the commit {chosen[2][:60]!r}")
        else:
            scope, why = scope_from_paths(entries, root, types)
            reasons.append(why)
        summary = clean_summary(chosen[2], types)
        source = f"commit subject {chosen[2][:60]!r}"
    else:
        kind = class_from_paths(entries)
        reasons.append(f"no commit subject of {base}..HEAD parses as conventional: the release "
                       f"type {kind} comes from the class of the change")
        scope, why = scope_from_paths(entries, root, types)
        reasons.append(why)
        summary = clean_summary(usable[0], types) if usable else ""
        source = f"commit subject {usable[0][:60]!r}" if usable else ""
        if not summary and issue_title.strip():
            summary = clean_summary(issue_title, types)
            source = f"issue title {issue_title[:60]!r}, with the release type composed here"
            reasons.append("no commit subject says anything usable: the summary words come from "
                           "the issue title, which is why the type and scope were composed")
        if not summary:
            raise ComposeError(
                "cannot compose a title: no commit on this branch describes the change "
                f"(saw: {', '.join(repr(s[:40]) for s in subjects[:5]) or 'no commits'}) and no "
                "issue title was given with --issue-title")

    breaking = any(c[3] for c in conventional) if conventional else False
    if breaking:
        reasons.append("a branch commit is marked breaking (!), so the title keeps it")
    kept, why = drop_echoed_scope(kind, scope)
    if why:
        reasons.append(why)
    scope = kept

    if issue is None:
        issue = issue_number(root, branch)
        if issue:
            reasons.append(f"issue {issue} read from branch {name_of(root, branch)!r}")
    bang = "!" if breaking else ""
    title = f"{kind}({scope}){bang}: {summary}" if scope else f"{kind}{bang}: {summary}"
    if issue:
        title = f"{title} (#{issue})"
    ok, why = parses(title, types)
    if not ok:
        raise ComposeError(f"the composed title {title!r} would not pass the check: {why}")
    return {"title": title, "type": kind, "scope": scope, "breaking": breaking,
            "summary": summary, "issue": issue,
            "source": source, "parses": True, "reasons": reasons}


def name_of(root: Path, branch: str) -> str:
    return branch or git(root, "rev-parse", "--abbrev-ref", "HEAD", required=False).strip()


def parses(title: str, types: list[str]) -> tuple[bool, str]:
    """Whether ``amannn/action-semantic-pull-request`` would accept this title."""
    m = HEADER_RE.match(title)
    if not m:
        return False, ("no release type found (the title must read `type: summary` or "
                       "`type(scope): summary`, with a space after the colon)")
    if m.group("type") not in types:
        return False, f"unknown release type {m.group('type')!r}; the check accepts {', '.join(types)}"
    if not m.group("subject").strip():
        return False, "no subject found after the release type"
    return True, "ok"


def repo_slug(root: Path, slug: str) -> str:
    slug = slug or os.environ.get("GITHUB_REPOSITORY") or ""
    if not slug:
        url = git(root, "config", "--get", "remote.origin.url", required=False).strip()
        m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", url)
        if m:
            slug = f"{m.group(1)}/{m.group(2)}"
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/"
                        r"[A-Za-z0-9._-]+", slug) or ".." in slug.split("/")[1]:
        raise ConfigError("no owner/repo to retitle (pass --slug owner/repo, or set "
                          "GITHUB_REPOSITORY on a runner)")
    return slug


def apply_title(root: Path, slug: str, number: int, title: str, use_gh: bool) -> str:
    """PATCH the pull request title and return what GitHub now says it is."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if use_gh and shutil.which("gh"):
        proc = subprocess.run(["gh", "api", "--method", "PATCH",
                               f"repos/{slug}/pulls/{number}", "-f", f"title={title}"],
                              capture_output=True, text=True,
                              env=dict(os.environ, GH_TOKEN=token, GITHUB_TOKEN=token))
        if proc.returncode != 0:
            raise ApplyError(f"gh api could not set the title: "
                             f"{proc.stderr.strip() or proc.stdout.strip() or f'exit {proc.returncode}'}")
        return str(json.loads(proc.stdout or "{}").get("title", ""))
    if not token:
        raise ConfigError("no token to retitle with: set GH_TOKEN or GITHUB_TOKEN "
                          "(or install gh and let it use its own login)")
    base = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    import urllib.parse
    parsed = urllib.parse.urlparse(base)
    loopback = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if "\n" in base or not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback)):
        raise ConfigError(f"the API base must be https (http only to loopback, so the "
                          f"bearer token never travels in cleartext), GITHUB_API_URL is {base!r}")
    request = urllib.request.Request(f"{base}/repos/{slug}/pulls/{number}", method="PATCH",
                                     data=json.dumps({"title": title}).encode(),
                                     headers={"Accept": "application/vnd.github+json",
                                              "Authorization": f"Bearer {token}",
                                              "X-GitHub-Api-Version": API_VERSION,
                                              "User-Agent": "troubadour-pr-title",
                                              "Content-Type": "application/json"})
    try:
        # no timeout of our own: the rule is that the pull request gets its title, and a
        # number invented here would only decide how long to wait before giving up on it.
        # the scheme is checked to http(s):// above and the host is the operator's own
        # GITHUB_API_URL, which is where the token belongs; the token is never logged.
        with urllib.request.urlopen(request) as response:  # nosec B310
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        raise ApplyError(f"GitHub refused the title (HTTP {exc.code}): "
                         f"{exc.read().decode(errors='replace')}") from exc
    except OSError as exc:
        raise ApplyError(f"could not reach {base} to retitle: {exc}") from exc
    return str(json.loads(body or "{}").get("title", ""))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="compose the conventional title a pull request deserves (issue #298)",
        epilog="exit 0 a title was composed (and applied with --set), 1 it could not be "
               "composed or could not be applied, 2 bad input")
    parser.add_argument("--root", default=str(ROOT), help="repository to read (default this one)")
    parser.add_argument("--base", default="", help="base branch (default $GITHUB_BASE_REF, main)")
    parser.add_argument("--issue", type=int, default=None, help="issue this branch resolves")
    parser.add_argument("--branch", default="", help="branch name (default the current one)")
    parser.add_argument("--issue-title", default="", help="the issue's title, a last resort "
                                                          "for the summary words only")
    parser.add_argument("--json", action="store_true", help="print the decision as JSON")
    parser.add_argument("--set", type=int, metavar="PR", help="also set this title on pull "
                                                             "request PR")
    parser.add_argument("--slug", default="", help="owner/repo for --set")
    parser.add_argument("--no-gh", action="store_true", help="retitle over the REST API "
                                                             "directly, not through gh")
    args = parser.parse_args(argv)
    for flag, value in (("--issue", args.issue), ("--set", args.set)):
        if value is not None and value <= 0:
            print(f"pr_title: {flag} must be a positive number, got {value}", file=sys.stderr)
            return 2
    root = Path(args.root).resolve()
    if not (root / ".git").exists() and git(root, "rev-parse", "--show-toplevel",
                                            required=False).strip() == "":
        print(f"pr_title: {root} is not a git repository", file=sys.stderr)
        return 2

    try:
        decision = compose(root, base=args.base, issue=args.issue, branch=args.branch,
                           issue_title=args.issue_title)
    except ConfigError as exc:
        print(f"pr_title: {exc}", file=sys.stderr)
        return 2
    except (ComposeError, GitError) as exc:
        print(f"pr_title: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(decision, indent=2) if args.json else decision["title"])

    if args.set is None:
        return 0
    try:
        slug = repo_slug(root, args.slug)
        now = apply_title(root, slug, args.set, decision["title"], use_gh=not args.no_gh)
    except ConfigError as exc:
        print(f"pr_title: {exc}", file=sys.stderr)
        return 2
    except ApplyError as exc:
        print(f"pr_title: {exc}", file=sys.stderr)
        return 1
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"pr_title: the API answer was not JSON, so the title is unverified: {exc}",
              file=sys.stderr)
        return 1
    if now != decision["title"]:
        print(f"pr_title: the pull request still reads {now!r}, not {decision['title']!r}",
              file=sys.stderr)
        return 1
    print(f"pr_title: pull request {slug}#{args.set} is titled {now!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
