#!/usr/bin/env python3
"""release_gate_jobs.py - what a workflow's own file says must report on a push.

    python3 -c "import sys; sys.path.insert(0, 'scripts'); from release_gate_jobs import push_jobs; print(push_jobs(open('.github/workflows/ci.yml').read().splitlines()))"

The gate's (scripts/release_ci_gate.py) pass condition is a whole run's conclusion,
so a job that stops running is invisible in it: this is the reading half of the
job-coverage control, the expectation side of `job_gaps`. The workflow file is the
single source of truth for what runs on a push - a second, hand-kept list is the
drift this module exists to prevent - so the expectation is derived from it.

The split that produced this module is the repo's 1000-line rule (CONTRIBUTING.md,
`tests/test_file_sizes.py`), and nothing else: the functions are unchanged, and
`release_ci_gate.py` re-imports them under their old names so the workflow, the
tests and the ledger all keep naming one module. Standard library only, like the
rest of scripts/.
"""
from __future__ import annotations

import os
import re

from release_gate_api import clean


def _workflow_file(directory: str, workflow: str) -> tuple[str, list[str]] | None:
    """The workflow file in `directory` that names `workflow`, and its lines."""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for name in names:
        if not name.endswith((".yml", ".yaml")):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            # The workflow's own `name:` is at column 0; a job's `name:` is
            # indented, and YAML allows the quotes and inline comments the
            # API does not echo back.
            # Comparing the raw line to `name: <workflow>` let one quote
            # character (`name: "CI"`) or one trailing comment (`name: CI  #
            # gates main`) make the API's name unresolvable locally, which
            # used to switch the job-coverage check off behind a single
            # character (review round 8 for the quote, round 13 for the
            # comment - now both go through the same `_name_value`).
            if line.startswith("name:") and _name_value(line[len("name:"):]) == workflow:
                return path, lines
    return None


def push_jobs(lines: list[str]) -> list[str]:
    """The job names a workflow runs on a `push`, read from its own file.

    The gate's pass condition is a whole run's conclusion, so a job that stops
    running is invisible in it: `if: github.event_name != 'push'` on one job leaves
    the run concluding `success` with that job never executed, which is a waiver
    that needs no entry, names no issue and leaves no trace. The workflow file is
    the single source of truth for what runs on a push - a job whose own `if:`
    mentions a pull request does not (Security's `dependency review` is exactly
    that) - so the expectation is derived from it instead of kept as a second list
    that can drift from the workflows it describes.

    Deliberately small: job blocks are two-space indented under `jobs:`, and a job's
    own `name:` and `if:` are the four-space keys inside one. Step-level `if:` lines
    are deeper and start with `- `, so they are not read as job conditions. A job
    with no `name:` of its own is expected under its key - GitHub reports a job
    under the name the workflow gives it, and a job that declares none is reported
    under its key, so a block without `name:` must not drop out of the expectation
    silently, so every indent-2 key under `jobs:` is read as a job id,
    including one named `defaults`: Actions has workflow-level and
    job-level `defaults`, not a `jobs.defaults` settings block (review
    round 13), and a keyless job the parser dropped is the silent waiver
    this check exists to catch. Shapes this
    parser cannot read at all are `push_job_problems`' business, and a refusal.

    Only a single-line `    if: ` is read as a job condition, and a folded or
    block scalar (`if: >-`) is refused as an unreadable shape by
    `push_job_problems` instead of silently narrowing the expectation (review
    round 12): a folded condition that keeps a job off a push would leave the job
    in the expectation while the run concluded `success`, so every tag would
    refuse with the job named as missing - discovered at release time, by the
    heavier route, unless the shape is refused here and pinned single-line in
    `tests/test_release_workflow.py`.
    """
    jobs: list[str] = []
    in_jobs = False
    key: str | None = None
    name: str | None = None
    conditional = False
    def flush() -> None:
        nonlocal key, name, conditional
        if not conditional:
            jobs.append(name or key or "")
        key, name, conditional = None, None, False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue          # a blank line or a comment is never a top-level key
        if not line.startswith(" "):
            if in_jobs:
                flush()
            in_jobs = line.rstrip() == "jobs:"
            continue
        if not in_jobs:
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 2:
            match = re.match(r"^  ([A-Za-z0-9_-]+):", line.rstrip())
            if match:
                flush()
                key = match.group(1)
        elif indent == 4 and line.startswith("    name: "):
            if name is not None:
                flush()       # a second `name:` closes the block it was in, not overwrites it
            name = _name_value(line[len("    name: "):])
        elif indent == 4 and line.startswith("    if: ") and "pull_request" in line:
            # A job that only runs on a pull request does not run on a push, and
            # a tag commit has no pull request. Read the comparison, not the
            # word: `if: github.event_name != 'pull_request'` runs the job on
            # every push to main, and dropping it from the expectation set would
            # be the untraceable waiver this check exists to catch.
            conditional = _pull_request_only(line)
    flush()
    return [job for job in jobs if job]


def push_job_problems(lines: list[str]) -> list[str]:
    """Unreadable shapes under `jobs:`: bad indent-2 keys and folded job `if:` scalars.

    A shifted workflow shape - a quoted key, a stray list item - would otherwise
    narrow the expectation silently: the jobs under it stop being asked about and
    nothing in the log says so, which is the failure mode this whole check exists
    to close. A job `if:` written as a folded or block scalar joins the same rule:
    its condition lives on lines below and cannot be read in one line, so the job
    stays in the expectation while the run may conclude `success` without ever
    executing it - a refusal discovered at release time instead of at the pull
    request that introduced it (review round 12), and a job `if:` comparing
    `github.event_name` against an event other than `push` or `pull_request`
    joins the same rule (review round 13). `job_gaps` turns one of these
    problems into a refusal.
    """
    problems: list[str] = []
    in_jobs = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            in_jobs = line.rstrip() == "jobs:"
            continue
        indent = len(line) - len(line.lstrip())
        if in_jobs and indent == 2:
            if not re.match(r"^  ([A-Za-z0-9_-]+):", line.rstrip()):
                problems.append(f"{line.strip()!r} is neither a comment nor a `key:` job key")
        elif in_jobs and indent == 4 and line.startswith("    if: "):
            # Step-level `if:` lines are deeper and start with `- `, so a four-space
            # `if: ` is a job condition; a folded or block value is one this reader
            # cannot judge and must not silently narrow the expectation to.
            if line[len("    if: "):].lstrip()[:1] in (">", "|"):
                problems.append(f"{line.strip()!r} is a job `if:` in a folded or block "
                                f"scalar, which this reader cannot judge; keep push "
                                f"conditions single-line")
            # A comparison against an event other than push or pull_request
            # is one this reader judges the wrong way round: `if: github.
            # event_name == 'schedule'` is read as running on a push, so the
            # job stays in the expectation on every tag, reports skipped,
            # and each release refuses as a gate defect (review round 13) -
            # a fix is only cheap if the shape dies here, on the pull
            # request that introduces it.
            for event in re.findall(
                    r"github\.event_name\s*(?:==|!=)\s*['\"]?([A-Za-z_]+)", line):
                if event not in ("push", "pull_request"):
                    problems.append(
                        f"job `if:` compares github.event_name against {event!r}, "
                        f"which is neither `push` nor `pull_request`: this reader "
                        f"judges any other event comparison as running on a push, "
                        f"so the expectation would be wrong; compare only `push` "
                        f"and `pull_request`, or leave the job out of a required "
                        f"workflow")
    return problems


def _name_value(raw: str) -> str:
    """The value of a `name:` line, as the API reports the job.

    YAML allows the two spellings the API's job names do not echo - quotes
    (`name: "CI ok"`) and a trailing inline comment (`name: lint  # the merge
    gate`) - so the expectation is stripped the same way the workflow's own
    `name:` is in `_workflow_file`. One quote character must not turn into a
    job that "never reported", on every tag, with a message pointing at an `if:`
    waiver instead of at the quote (review round 8).
    """
    value = raw.strip()
    if " #" in value:            # a YAML inline comment: a `#` preceded by whitespace
        value = value.split(" #", 1)[0].strip()
    return value.strip("\"'")


def _pull_request_only(line: str) -> bool:
    """Whether a job's `if:` admits an event other than a pull request.

    Small on purpose: it reads the comparisons against `github.event_name` in one
    line of a workflow file, not the expression language. A job is read as
    pull-request-only when the line carries no `||` and every event comparison in
    it is `==` against `pull_request`; anything else - an `!=`, an `==` against
    another event, an `||` with any other term, or a line this cannot read at all
    - is treated as running on a push, because a job asked about twice can only
    block a release and a job never asked about is the waiver this check exists
    to find.
    """
    expr = line[len("    if: "):]
    # An `||` anywhere admits something this reader cannot judge -
    # `github.event_name == 'pull_request' || github.actor == 'dependabot[bot]'`
    # runs on a push - so the whole line is read as running on a push. The
    # expression language is deliberately not parsed; the fail-closed rule is the
    # one `push_job_problems` already applies to unreadable job keys: an
    # unrelated workflow edit can only widen the questions asked, never narrow
    # them (review round 8).
    if "||" in expr:
        return False
    comparisons = re.findall(r"github\.event_name\s*(==|!=)\s*['\"]?([A-Za-z_]+)", expr)
    if not comparisons:
        return False
    return all(op == "==" and event == "pull_request" for op, event in comparisons)


def job_expectation_problems(directory: str | None, workflow: str,
                             run_id: object) -> list[str]:
    """What the gate could not ask about, because the expectation itself is unreadable.

    Everything here is a defect of the gate's inputs rather than a verdict on the
    commit - a workflow file the local lookup cannot resolve, a job shape under
    `jobs:` this parser cannot read, or a job name that is a template expression
    no reported check name can ever equal - so the refusal routes to the
    revert-and-re-tag tail, not to a re-run: re-running re-runs the same file the
    gate cannot read. An unresolvable expectation is a refusal, like every other
    missing source of truth here - a control that quietly asks about fewer jobs is
    the waiver it exists to catch.
    """
    if not directory:
        return []
    found = _workflow_file(directory, workflow)
    if found is None:
        return [f"{clean(workflow)}: {directory} holds no file naming it, so which jobs had to "
                f"report for run {run_id} is unknown; refusing a run this gate cannot ask about"]
    _, lines = found
    unreadable_shape = push_job_problems(lines)
    if unreadable_shape:
        return [f"{clean(workflow)}: the jobs under `jobs:` in {os.path.basename(found[0])} "
                f"could not all be read ({'; '.join(unreadable_shape)}), so which jobs had to "
                f"report for run {run_id} is unknown; refusing a run this gate cannot ask about"]
    expected = push_jobs(lines)
    templated = [name for name in expected if "${{" in name]
    if templated:
        return [f"{clean(workflow)}: {os.path.basename(found[0])} names a job with a template "
                f"expression in its name ({'; '.join(repr(name) for name in templated)}), "
                f"which no reported check name can equal, so job coverage for run {run_id} "
                f"cannot be checked; give the job a literal name or leave it out of a "
                f"required workflow"]
    if not expected:
        return [f"{clean(workflow)}: no job names could be read from {found[0]}, so nothing "
                f"inside run {run_id} can be checked; refusing a run this gate cannot ask about"]
    return []


def job_gaps(directory: str | None, workflow: str, run_id: object, url: str,
             jobs: list[dict], sha: str, conclusion: object = "success",
             ) -> tuple[list[str], list[str]]:
    """What a completed run never reported, split by what clears it.

    Returns two lists of rows. The first holds rows a re-run can answer - a job
    that never reported at all, which a re-run of the run gives a check run for -
    and those stay commit blockers, so the recovery tail sends the operator to
    `gh run rerun`. The second holds rows no re-run can answer: a job reported
    `skipped` is skipped again on every re-run of the same commit, so the row is
    a defect of the tag's own inputs and the recovery tail sends the operator to
    main and a new tag instead (review round 9: the old single list routed a
    deterministic skip to "re-run the run", which reproduces the identical
    refusal forever).

    The `skipped` wording follows the run's own `conclusion`, because the two
    causes are different and the old text claimed an `if:` in both of them: on a
    run that concluded `success` a skip is the workflow's own condition, while on
    a run that concluded badly a job under a `needs` that did not pass is skipped
    with no `if:` involved (review round 9). Coverage is kept for both - a run
    whose failing jobs are about to be waived is still asked which push jobs ran,
    or Bandit could be accepted away while never having run - and the question
    does not depend on the conclusion deciding anything.

    Only the per-job verdicts live here; the unreadable-expectation cases that
    used to be folded into this list are `job_expectation_problems`' - they are
    defects of the gate's inputs, not of the commit, and the recovery routes
    differently. This function assumes the expectation is readable; when it is
    not, both gap lists stay empty and the problems refuse on their own.
    """
    if not directory:
        return [], []
    found = _workflow_file(directory, workflow)
    if found is None or job_expectation_problems(directory, workflow, run_id):
        return [], []
    _, lines = found
    expected = push_jobs(lines)
    reported = {}
    for job in jobs:
        reported.setdefault(clean(job.get("name") or ""), job)
    never: list[str] = []
    skipped: list[str] = []
    for job_name in expected:
        job = reported.get(job_name)
        if job is None:
            if conclusion == "success":
                never.append(f"{clean(workflow)}: job \"{job_name}\" never reported for "
                             f"{sha[:12]} although the workflow runs it on a push (run {run_id}, "
                             f"{url}) - a success that skipped it publishes without it")
            else:
                never.append(f"{clean(workflow)}: job \"{job_name}\" never reported for "
                             f"{sha[:12]} although the workflow runs it on a push (run {run_id}, "
                             f"{url}), which concluded {clean(str(conclusion))}")
        elif job.get("status") == "completed" and job.get("conclusion") == "skipped":
            if conclusion == "success":
                skipped.append(f"{clean(workflow)}: job \"{job_name}\" was skipped on run "
                               f"{run_id} ({url}) although {os.path.basename(found[0])} runs "
                               f"it on every push; an `if:` that skips it here is a waiver no "
                               f"known-failures entry can lift and no one would see, and a "
                               f"re-run of the same commit skips it again - the only fix is on "
                               f"`main`")
            else:
                skipped.append(f"{clean(workflow)}: job \"{job_name}\" was skipped on run "
                               f"{run_id} ({url}) of a run that concluded "
                               f"{clean(str(conclusion))}: a job under a `needs` that did not "
                               f"pass is skipped with no `if:` involved, and a skipped job "
                               f"never ran whether or not the run's failures are waived, so no "
                               f"known-failures entry lifts it - the fix is on `main`")
    return never, skipped


def name_claims(directory: str | None) -> dict[str, list[str]]:
    """Every workflow `name:` in `directory`, mapped to the files that claim it.

    A required workflow is identified by its display name, and the API lists
    every file claiming one: two files both saying `name: CI` are two workflows
    to the gate, and without this reading a green run of one would stand for the
    red run of the other (review round 9). `release_ci_gate.py` uses it twice -
    `--lint-required` refuses a required name claimed by more than one file, so
    the collision dies on the pull request that introduces it, and `evaluate`
    refuses the same collision at release time.
    """
    claims: dict[str, list[str]] = {}
    if not directory:
        return claims
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return claims
    for fname in names:
        if not fname.endswith((".yml", ".yaml")):
            continue
        path = os.path.join(directory, fname)
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            # The workflow's own `name:` is at column 0, and a file declares
            # exactly one; a job's `name:` is indented and does not claim the
            # workflow. The quotes and inline comments the API does not
            # echo back are stripped, through the same `_name_value` that
            # `_workflow_file` resolves with (review round 13), so the
            # collision check reads exactly the name the lookup matches.
            if line.startswith("name:"):
                claims.setdefault(_name_value(line[len("name:"):]), []).append(fname)
                break
    return claims
