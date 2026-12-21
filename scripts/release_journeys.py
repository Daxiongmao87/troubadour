"""Fail a release unless journey coverage was recorded on the commit being shipped (#507).

    collect:  python3 scripts/release_journeys.py --collect JSONL OUT
    check:    python3 scripts/release_journeys.py COMMIT REPORT_JSON [POLICY_JSON]
    release:  python3 scripts/release_journeys.py --ci COMMIT [POLICY_JSON]

A journey report is ``{"sha": ..., "kind": "journeys", "records": [...],
"unbound": [...]}`` where a record has the shape ``tests/journey_kit.py`` writes
to ``shots/journeys/coverage.jsonl``: an edge id, a verdict, a detail, the
viewports it ran at, the commit it was recorded on and the runner attempt that
recorded it.

``--collect`` builds that report out of the log a run just wrote and reads the
commit *out of the records*, never from the command line. That is the whole
reason it exists: ``shots/`` is not in git and the log accumulates every run
this checkout has ever made, so a report assembled by hand could wrap evidence
from a neighbour commit in a fresh envelope and read as same-commit proof. A log
whose rows name no commit - written before the runner stamped them, or by a
checkout git cannot read - is refused with the fix named, because the only
honest way to close it is to run the suites again on this commit.

``--ci`` is what the tag workflow runs once CI has passed. It downloads the
report that commit's own push run published and checks every flow except J13:
those edges are walked on an emulator, which the browser job does not have, and
release.yml refuses to publish unless its own Android job walked all of them.

So the same browser report answers two different questions, and the two modes
deliberately disagree. ``--ci`` and the gate's ``--journeys`` ask *may this
release go out*, and there J13 is the Android job's to answer, so an edge that
report is silent about is not a gap. ``check`` asks *what has this checkout
actually proved*, and answers 30 gaps, because that unscoped view is the only
place the J13 hole is visible at all: a report that reads 161/161 on the path
that publishes is exactly how 30 never-walked edges would ship unnoticed. Read
the count as scope, not as disagreement - and note that an Android edge the
report does record still counts, so a J13 failure blocks either way.

Every edge in ``docs/journeys/*.json`` must come out as a first-attempt pass at
at least one viewport. Anything else is a gap: no record, ``not-run``, ``fail``,
``inconclusive``, a pass that only arrived after a contradicting attempt, a pass
recorded on a retry, a pass that names no viewport, or an edge no suite owns.
Anything the report claims but the checkout does not document is bad input, not
a gap - it means the report and the tree are not the same release.

``POLICY_JSON`` holds
``{"waivers": [{"edge": ..., "issue": "#123", "expires": "YYYY-MM-DD"}]}`` and a
waiver is the only thing that closes a gap. It names one edge, so it cannot
excuse an edge nobody reviewed, and it is judged by the same clock and the same
link rule as the known-failures list it sits beside: still current in UTC, at
most fourteen days out, and tied to an issue a person can open. Exit 0 with no
gaps, 1 with gaps, 2 on a report that cannot be read as evidence.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from release_gate_list import expiry_problem, issue_ok

ROOT = Path(__file__).resolve().parent.parent
KIND = "journeys"
ANDROID_FLOW = "J13-"  # walked by android.yml, enforced by release.yml's android job
# The CI job whose artifact carries the browser report, named as ci.yml names it
# and as release_suites.KINDS keys it: the job, not the run, is what the
# artifact's attempt number belongs to.
BROWSER_JOB = "tests (browser)"
VERDICTS = ("pass", "fail", "not-run", "inconclusive")
# The detail tests/journey_kit.py writes for an edge no registered check owns.
# Matching it is how an unowned edge is told apart from one that ran and was
# skipped on purpose: only the first is debt a waiver has to carry.
NO_CHECK = "no executable check yet"
ISSUE_ONLY = re.compile(r"^#\d+$")
WAIVER_KEYS = {"edge", "issue", "expires"}


def edge_inventory(root: Path = ROOT) -> dict[str, str]:
    """Map every documented edge id to its flow, refusing a broken map."""
    edges: dict[str, str] = {}
    for path in sorted((root / "docs/journeys").glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        flow = str(doc.get("flow") or path.stem)
        for edge in doc.get("edges", []):
            if not isinstance(edge, dict) or not isinstance(edge.get("id"), str):
                raise ValueError(f"{path.name}: an edge has no id")
            if edge["id"] in edges:
                raise ValueError(f"{path.name}: duplicate edge {edge['id']}")
            edges[edge["id"]] = flow
    if not edges:
        raise ValueError(f"{root / 'docs/journeys'} holds no journey definitions")
    return edges


def left_to_android(report: object, edges: dict[str, str]) -> set[str]:
    """Android edges a browser report is silent about; a row it does hold still counts."""
    records = report.get("records") if isinstance(report, dict) else None
    held = {rec.get("edge") for rec in records or [] if isinstance(rec, dict)}
    return {edge for edge in edges if edge.startswith(ANDROID_FLOW) and edge not in held}


def gh(*args: str) -> str:
    """Output of one read-only gh call, or the reason there is none."""
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode:
        raise ValueError(f"gh {args[0]} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def browser_attempt(repo: str, run_id: str, sha: str) -> int:
    """The attempt the browser job itself ran on, which is what its artifact is named for.

    Not the run's attempt: a partial rerun of the fast job leaves the browser job
    on the attempt that produced it, and ci.yml names the artifact after
    ``github.run_attempt`` at the time that job ran. Reading it off the job is
    the only way to know which artifact this job's evidence is.
    """
    jobs = json.loads(gh("api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"))["jobs"]
    mine = [job for job in jobs if job.get("name") == BROWSER_JOB and job.get("head_sha") == sha]
    if len(mine) != 1:
        raise ValueError(f"CI run {run_id} reports {len(mine)} {BROWSER_JOB} jobs for "
                         f"{sha[:12]}, so its browser evidence is ambiguous")
    job, = mine
    if job.get("conclusion") != "success":
        raise ValueError(f"the {BROWSER_JOB} job of run {run_id} did not succeed "
                         f"(it reports {clean(job.get('conclusion'))})")
    attempt = job.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ValueError(f"the {BROWSER_JOB} job of run {run_id} reports no run attempt")
    return attempt


def clean(value: object) -> str:
    """An API string, safe to put in a message about a run we do not control."""
    return str(value if value is not None else "unknown")[:120].replace("\x00", "?")


def published(repo: str, sha: str, folder: Path) -> Path:
    """Download the journey report of the CI run the gate already judged.

    The run is looked up first, then the attempt its browser job ran on, then
    that attempt's artifact by its exact name. Nothing is ever substituted: an
    artifact that is missing or expired for that attempt is a refusal, not a
    cue to read the previous attempt, because a rerun that failed and expired
    its evidence would otherwise be certified by the older run that passed.

    Which run counts is decided exactly the way release_ci_gate.py decides it,
    from the same fields: every event except a pull request, newest by run id.
    Narrowing this to push runs would disagree with the gate after the recovery
    it tells the operator to run (`gh workflow run ci.yml --ref <tag>`, a
    workflow_dispatch run): the gate would pass on that run while this read the
    report of the older push run it replaced, certifying journeys from a run
    nobody green-lit. A pull request run is refused here even though the gate
    only refuses pull_request, because refusing is the safe direction to
    disagree and a tag never sits on a pull request head.
    """
    if not repo:
        raise ValueError("GITHUB_REPOSITORY is unset, so there is no repository to ask "
                         "for the CI journey report of " + sha[:12])
    runs = json.loads(gh("api", f"repos/{repo}/actions/workflows/ci.yml/runs"
                                f"?head_sha={sha}&per_page=100"))["workflow_runs"]
    runs = [run for run in runs if run.get("head_sha") == sha
            and run.get("event") not in ("pull_request", "pull_request_target")]
    if not runs:
        raise ValueError(f"no CI run exists for {sha} (never started, or reported only as "
                         "a pull request against another commit)")
    run = max(runs, key=lambda run: run.get("id") or 0)
    run_id = run.get("id")
    if not isinstance(run_id, int):
        # Unlike the gate, which only reads a status off the run it picked, this
        # step has to fetch an artifact from it, so an id-less record cannot be
        # substituted with None: refuse instead of querying run "None".
        raise ValueError(f"the newest CI run for {sha[:12]} reports no run id, so its "
                         "journey report cannot be fetched")
    run_id = str(run_id)
    attempt = browser_attempt(repo, run_id, sha)
    # The exact name ci.yml uploads for that attempt, matched rather than
    # max()'d over whatever is lying around.
    name = f"evidence-browser-{sha}-{attempt}"
    found = json.loads(gh("api", f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"))
    held = [a for a in found["artifacts"] if a.get("name") == name]
    if len(held) != 1:
        raise ValueError(f"CI run {run_id} holds {len(held)} copies of {name}: the browser "
                         "evidence of the attempt this job ran on is not there to read")
    if held[0].get("expired"):
        raise ValueError(f"{name} has expired, so attempt {attempt} of the browser job has "
                         "no readable journey evidence; the older attempt that passed is not "
                         "a substitute for the run being published")
    gh("run", "download", run_id, "--repo", repo, "--name", name, "--dir", str(folder))
    return Path(folder) / "journeys.json"


def validated(rec: object, number: int, sha: str) -> dict:
    """One record, or the reason it cannot be read as evidence about `sha`.

    The commit and the attempt are checked here rather than where verdicts are
    counted, because both decide whether the row is evidence at all. A row that
    names no commit cannot be tied to the release, and a row that names a
    different one belongs to a different candidate; `attempt` has to be the
    runner's own integer, since "first attempt" is the claim being made. A
    boolean is refused with `type(...) is int` on purpose - `True` is a valid
    `int` to Python and would read as attempt one.
    """
    if not isinstance(rec, dict) or not isinstance(rec.get("edge"), str):
        raise ValueError(f"record {number}: expected an object with an edge id")
    edge = rec["edge"]
    if rec.get("verdict") not in VERDICTS:
        raise ValueError(f"record {number}: verdict must be one of {', '.join(VERDICTS)}")
    if str(rec.get("sha") or "") != sha:
        raise ValueError(f"record {number}: {edge} was recorded on "
                         f"{str(rec.get('sha') or 'no commit')!r}, not {sha}")
    if type(rec.get("attempt")) is not int or rec["attempt"] < 1:
        raise ValueError(f"record {number}: {edge} needs the runner attempt that "
                         f"recorded it, as an integer of at least 1")
    if rec.get("viewports") is not None:
        viewports = rec["viewports"]
        # `.strip()`, not just truthiness: a viewport of `" "` is a name-shaped
        # nothing, and the pass it accompanies would claim a browser size that no
        # run ever had. The rule is "names a viewport", so a blank one is refused
        # with the rest rather than counted as coverage.
        if (not isinstance(viewports, list)
                or not all(isinstance(v, str) and v.strip() for v in viewports)):
            raise ValueError(f"record {number}: {edge} must list its viewports as "
                             f"names, not {viewports!r}")
    return rec


def fold(records: list, sha: str) -> dict[str, dict]:
    """One verdict per edge, latest wins; not-run never erases recorded evidence."""
    folded: dict[str, dict] = {}
    for number, rec in enumerate(records, 1):
        rec = validated(rec, number, sha)
        held = folded.get(rec["edge"])
        if rec["verdict"] == "not-run" and held and held["verdict"] != "not-run":
            continue
        folded[rec["edge"]] = rec
    return folded


def collect(jsonl_path: Path, edges: dict[str, str]) -> dict:
    """The report this checkout's journey log entitles it to make, or nothing.

    Rows for edges outside `edges` are kept so `gaps` can refuse the mismatch
    out loud: a log that mentions an edge the checkout no longer documents means
    the log and the tree are not the same release, which is not a coverage gap
    to be waived away.
    """
    rows = []
    for number, line in enumerate(Path(jsonl_path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{jsonl_path}: line {number} is not a JSON object ({error})") from error
        if not isinstance(rec, dict) or not isinstance(rec.get("edge"), str):
            raise ValueError(f"{jsonl_path}: line {number} is not a verdict for one edge")
        rows.append(rec)
    if not rows:
        raise ValueError(f"{jsonl_path} holds no journey verdicts; run the journey suites")
    undated = sorted({str(r["edge"]) for r in rows if not r.get("sha")})
    if undated:
        raise ValueError(
            f"{len(undated)} recorded verdict(s) name no commit ({', '.join(undated[:3])}"
            f"{' …' if len(undated) > 3 else ''}); they were written before the runner stamped "
            f"each line with its commit, so they cannot be credited to this one. Re-run the "
            f"journey suites on the commit being released.")
    shas = sorted({str(r["sha"]) for r in rows})
    if len(shas) > 1:
        raise ValueError(f"the journey log mixes commits ({', '.join(shas[:3])}"
                         f"{' …' if len(shas) > 3 else ''}); one release cites one commit, so "
                         f"collect from a log written by a single run")
    sha = shas[0]
    records = [validated(rec, number, sha) for number, rec in enumerate(rows, 1)]
    unbound = sorted(edge for edge, held in fold(records, sha).items()
                     if edge in edges and held["verdict"] == "not-run"
                     and held.get("detail") == NO_CHECK)
    return {"sha": sha, "kind": KIND, "records": records, "unbound": unbound}


def waived(policy_path: Path | None, edges: dict[str, str], repo: str = "") -> set[str]:
    """Edges a policy closes, each tied to an issue and still inside its window.

    Borrowed from `release_gate_list`, because an accepted gap is the same kind
    of decision as an accepted CI failure and must not be easier to write: the
    link is `#123` or an issue/pull on the repository being released, and the
    last day is read in UTC, may not already have passed, and may not be more
    than `MAX_WAIVER_DAYS` away. A waiver is granted while it is current and
    refused once it is not, so a gap that nobody revisits closes itself - in the
    direction that blocks the release.
    """
    if policy_path is None:
        return set()
    body = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    items = body.get("waivers") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ValueError("policy needs a waivers list")
    granted: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("a waiver must be an object naming one edge")
        if extra := sorted(set(item) - WAIVER_KEYS):
            raise ValueError(f"waiver for {item.get('edge')!r} has unknown key(s) "
                             f"{extra}; allowed: {sorted(WAIVER_KEYS)}")
        edge = item.get("edge")
        if edge not in edges:
            raise ValueError("a waiver names an edge that no journey documents")
        issue = str(item.get("issue") or "")
        if not (ISSUE_ONLY.match(issue) or issue_ok(issue, repo)):
            raise ValueError(f"{edge}: a waiver needs the issue that carries the decision "
                             f"(#123 or a github.com issue/pull link), got {issue!r}")
        if problem := expiry_problem(item.get("expires")):
            raise ValueError(f"{edge}: {problem}")
        if edge in granted:
            raise ValueError(f"{edge}: waived twice; one decision per edge")
        granted.add(edge)
    return granted


def gaps(report: dict, sha: str, edges: dict[str, str],
         granted: set[str] = frozenset()) -> list[str]:
    """Every edge this release cannot claim as covered, with the reason."""
    if not isinstance(report, dict):
        raise ValueError("journey report is not an object")
    if not report.get("sha"):
        raise ValueError("journey report names no commit")
    if report["sha"] != sha:
        raise ValueError(f"journey evidence is from {report['sha']}, not {sha}")
    if report.get("kind") != KIND:
        raise ValueError(f"journey report kind must be {KIND!r}")
    records = report.get("records")
    if not isinstance(records, list):
        raise ValueError("journey report has no records list")
    folded = fold(records, sha)
    if unknown := sorted(set(folded) - set(edges)):
        raise ValueError(f"report covers undocumented edges: {', '.join(unknown)}")
    unbound = report.get("unbound", [])
    if not isinstance(unbound, list) or any(e not in edges for e in unbound):
        raise ValueError("report lists an unbound edge that no journey documents")
    history: dict[str, list[str]] = {}
    for rec in records:
        history.setdefault(rec["edge"], []).append(rec["verdict"])
    reasons: dict[str, list[str]] = {}

    def note(edge: str, why: str) -> None:
        reasons.setdefault(edge, []).append(why)

    for edge in sorted(edges):
        held = folded.get(edge)
        if held is None:
            note(edge, "no record on this commit")
            continue
        verdict, detail = held["verdict"], str(held.get("detail", ""))[:80]
        if verdict != "pass":
            note(edge, f"{verdict} ({detail})")
            continue
        if verdicts_before_a_pass(history[edge]):
            note(edge, "passed only after a failing attempt")
        if held["attempt"] > 1:
            note(edge, f"passed on runner attempt {held['attempt']}, not the first")
        if not held.get("viewports"):
            note(edge, "pass records no viewport")
    for edge in sorted(set(unbound)):
        note(edge, "unbound (no suite owns it)")
    return [f"{edge}: " + "; ".join(reasons[edge]) for edge in sorted(reasons)
            if edge not in granted]


def verdicts_before_a_pass(history: list[str]) -> bool:
    """True when the verdict this release is standing on contradicts its own run.

    The comparison is against the *winning* verdict - the last one the runner
    recorded - and only ``fail`` and ``inconclusive`` contradict a pass, so
    ``pass, fail, pass`` is a retry and not coverage, exactly as ``fail, pass``
    is. ``not-run`` is dropped from the sequence first: it is how the journey
    contract records the silence of a suite that does not own the edge, which
    can land on either side of a pass without saying anything about it, and
    counting it turned every edge one suite ran into an edge that "needed a
    retry".
    """
    executed = [verdict for verdict in history if verdict != "not-run"]
    if not executed or executed[-1] != "pass":
        return False
    return any(verdict in ("fail", "inconclusive") for verdict in executed[:-1])


def blockers(commit: str, report_path: Path, granted: set[str] = frozenset()) -> list[str]:
    """Every gap in a report on disk, for a caller that only needs to refuse.

    The release gate reads journey evidence through this rather than opening the
    file itself: the format and the refusal rules live in one module, so a second
    caller cannot assemble them in a new order and get a looser answer than the
    first. `granted` arrives already validated by `waived`, which keeps the two
    kinds of failure apart the way the gate keeps its known-failures list apart
    from its verdicts - a waiver file nobody can read is bad input about the
    gate's own arguments (exit 2), while a report that will not parse is a claim
    about the commit that no waiver can lift (a blocker).
    """
    edges = edge_inventory()
    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
    granted = set(granted) | left_to_android(report, edges)
    return [f"journey coverage: {gap}" for gap in gaps(report, commit, edges, granted)]


def main(argv: list[str]) -> int:
    try:
        edges = edge_inventory()
        if argv and argv[0] == "--collect":
            if len(argv) != 3:
                print(__doc__, file=sys.stderr)
                return 2
            report = collect(Path(argv[1]), edges)
            Path(argv[2]).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
            print(f"journey coverage: {argv[2]} built from {len(report['records'])} "
                  f"verdict(s) recorded on {report['sha']}")
            return 0
        from_ci = bool(argv) and argv[0] == "--ci"
        if len(argv) not in (2, 3):
            print(__doc__, file=sys.stderr)
            return 2
        # The repository being released, read the way the gate reads it
        # (`--repo` defaults to $GITHUB_REPOSITORY): a waiver must point at an
        # issue on *this* repository, or the link only proves somebody, somewhere
        # accepted something. Without the variable there is no repository to scope
        # to, so the link is shape-checked and the checker says so rather than
        # pretending a stranger's issue number is this release's decision.
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        sha = argv[1] if from_ci else argv[0]
        granted = waived(Path(argv[2]) if len(argv) == 3 else None, edges, repo)
        with tempfile.TemporaryDirectory() as folder:
            path = published(repo, sha, Path(folder)) if from_ci else Path(argv[1])
            report = json.loads(path.read_text(encoding="utf-8"))
        android = left_to_android(report, edges) if from_ci else set()
        found = gaps(report, sha, edges, granted | android)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"journey coverage: {error}", file=sys.stderr)
        return 2
    for gap in found:
        print(gap)
    total = len(edges) - len(android)
    print(f"journey coverage: {total - len(found)}/{total} edges covered, {len(found)} gap(s)"
          + (f"; {len(android)} Android edges are the Android job's to walk" if android else ""))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
