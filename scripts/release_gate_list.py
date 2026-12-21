#!/usr/bin/env python3
"""release_gate_list.py - read and validate the release gate's known-failures list.

    python3 -c "from release_gate_list import load_allowances; print(load_allowances('.github/release-known-failures.json'))"

The gate (scripts/release_ci_gate.py) is the deciding half of #76: it asks GitHub
and it refuses. This module is the one untrusted input the refusal can be lifted
by, so it lives apart and every entry is held to the same standard - a check
named exactly, in one named workflow, with a reason, a linked issue and a last day.

An entry's `issue` is the only free text the gate prints, and the link is the
evidence that a human made the decision. `#123`, or an issue or pull request on
the repository being released, over https - not any URL, and not plain http,
which would be printed into the release job's summary as though it were the
decision. `--lint-known-failures` runs without a repository, so it checks the
shape and says so; the gate runs with `--repo` and scopes the link to it.
"""
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

from release_gate_api import clean, in_suite
from release_suites import KINDS, suite_names

# The six keys an entry may carry; anything else in a committed file that can
# turn a failing job into a published release is a typo, not an extension.
ENTRY_KEYS = {"check", "workflow", "reason", "issue", "expires", "suites"}
# An accepted failure is a short loan (#505): the last day an entry counts may be
# at most this many days ahead of the day it is checked, so none can be open-ended.
MAX_WAIVER_DAYS = 14

# The jobs whose failure means a leaked secret or a known-vulnerable dependency
# (review round 13). No known-failures entry may lift one: the escape hatch
# stays where it is genuinely needed - a flaky suite in CI - and is withdrawn
# where "accepted failure" would mean publishing a known secret leak or a
# vulnerable dependency into the updater's latest stable (#43). `validate_-
# allowances` refuses an entry naming one as bad input (exit 2), on the pull
# request that would have needed it. The review `.github/rulesets/main.json` asks
# for counts only once the ruleset is applied, so the file itself refuses them.
NON_WAIVABLE = {"secrets", "dependencies", "static analysis", "dependency review"}
ISSUE_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/(issues|pull)/\d+$")


def load_allowances(path: str | None, repo: str = "") -> tuple[list[dict], list[str]]:
    """The known-failures list, or the problems with it.

    No path at all is the documented opt-out (`--known-failures ""`): nothing is
    accepted. A path that was *named* and is not there is bad input instead - the
    same as a file that does not parse - because a typo in the flag or a relative
    default that does not resolve from this directory would otherwise read as "no
    exceptions", silently disabling the one mechanism the rule says must be
    explicit, and reporting nothing while an entry that matches nothing is
    reported at every release. `repo`, when given, scopes every link to it.
    """
    if not path:
        return [], []
    if not os.path.exists(path):
        return [], [f"{path}: no such file. The list arrives with the gate, so no flag can "
                    f"redirect a tag push - cut the tag from a commit that carries the "
                    f"list, or run the gate by hand with --known-failures \"\" to accept "
                    f"nothing"]
    # JSON is UTF-8 (review round 13): the system locale must not decide how the
    # file decodes, and a body that is not valid UTF-8 raises UnicodeDecodeError,
    # a ValueError like JSONDecodeError - caught here, because main() has not
    # entered its broad gate-failure wrapper yet and the documented contract is
    # "a broken known-failures file is exit 2 with a reason", not a traceback.
    try:
        with open(path, encoding="utf-8") as fh:
            body = json.load(fh)
    except (OSError, ValueError) as exc:
        return [], [f"{path}: cannot be read ({exc}); a broken known-failures file is not a pass"]
    return validate_allowances(body, path, repo)


def validate_allowances(body: object, path: str, repo: str = "") -> tuple[list[dict], list[str]]:
    """Each entry names one job in one workflow, with a reason and a linked issue."""
    problems: list[str] = []
    if not isinstance(body, dict):
        return [], [f"{path}: expected an object with a `failures` list"]
    for key in body:
        if key not in ("_about", "failures"):
            # The key comes from the committed file and lands in a problem line the
            # gate prints, so it is collapsed like every other value from there
            # (review round 8: an unknown key was the one input that skipped clean).
            problems.append(f"{path}: unknown key `{clean(key)}`; the file holds `failures` only")
    entries = body.get("failures", [])
    if not isinstance(entries, list):
        return [], [f"{path}: `failures` must be a list"]
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for i, entry in enumerate(entries):
        where = f"{path}: entry {i}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: expected an object with check, workflow, "
                            f"reason, issue and expires")
            continue
        for key in entry:
            if key not in ENTRY_KEYS:
                problems.append(f"{where}: unknown key `{clean(key)}`; "
                                f"allowed: {sorted(ENTRY_KEYS)}")
        # `check` and `workflow` are as untrusted as `reason` and `issue`: they are
        # printed back verbatim - in the problem lines below, in the stale-waiver
        # blocker, and in the job summary - and a newline or control character in
        # one of them would split or reflow that audit line, exactly the CWE-117
        # shape `clean()` exists for (review round 8).
        name = clean(entry.get("check") or "")
        workflow = clean(entry.get("workflow") or "")
        if not name:
            problems.append(f"{where}: `check` must name the check run exactly")
        if any(c in name for c in "*?"):
            problems.append(f"{where}: `{name}` uses a wildcard; accept checks one by one, never a pattern")
        # An entry without a workflow is a wildcard smuggled in through a missing key:
        # it would lift this job name in every required workflow at once, and this is
        # the one place where a missing key can turn into a published release.
        if name in NON_WAIVABLE:
            problems.append(f"{where}: `{name}` is non-waivable: a failed {name} job means a "
                            f"leaked secret or a known-vulnerable dependency, and no "
                            f"known-failures entry lifts those (NON_WAIVABLE in "
                            f"release_gate_list.py) - fix it on main, do not accept it here")
        if not workflow:
            problems.append(f"{where}: `workflow` must name the workflow the check belongs to "
                            f"(CI, Security); without it the entry would accept a same-named "
                            f"job in every required workflow")
        if any(c in workflow for c in "*?"):
            problems.append(f"{where}: `{workflow}` uses a wildcard; name one workflow exactly")
        if not isinstance(entry.get("reason"), str) or not clean(entry["reason"]):
            problems.append(f"{where}: `reason` must say why this failure is accepted")
        issue = clean(entry.get("issue"))
        if not issue:
            problems.append(f"{where}: `issue` must link the issue that carries the decision "
                            f"(#123 or a github.com issue/pull link), not be empty")
        elif not (re.match(r"^#\d+$", issue) or issue_ok(issue, repo)):
            scope = f"https://github.com/{repo}/(issues|pull)/123" if repo \
                else "https://github.com/OWNER/REPO/(issues|pull)/123"
            problems.append(f"{where}: `issue` must be #123 or {scope}"
                            + ("" if repo else " (shape only here; the gate scopes links to "
                                                "--repo at release time)")
                            + f", got {issue!r}; free text, plain http"
                            + ("" if repo else " and any other repository")
                            + " are not a decision anyone can check")
        kind = KINDS.get(name)
        suites = entry.get("suites")
        if workflow != "CI" or not kind:
            problems.append(f"{where}: only the fast and browser CI jobs have waivable suites")
        elif (not isinstance(suites, list) or not suites
              or not all(isinstance(item, str) for item in suites)
              or len(set(suites)) != len(suites) or not set(suites) <= set(suite_names(kind))):
            problems.append(f"{where}: `suites` must list distinct {kind} suite filenames")
        late = expiry_problem(entry.get("expires"))
        if late:
            problems.append(f"{where}: {late}")
        if name and workflow:
            if (workflow, name) in seen:
                problems.append(f"{where}: `{workflow}` / `{name}` is listed twice")
            seen.add((workflow, name))
        out.append({**entry, "check": name, "workflow": workflow, "issue": issue,
                    "reason": clean(entry.get("reason"))})
    return out, problems


def expiry_problem(value: object, today: date | None = None) -> str:
    """Why `expires` does not limit an entry, or "" when it does.

    Judged on the day the file is read, in UTC like the runners: the same entry is
    fine on its pull request and refused once its last day has passed.
    """
    today = today or datetime.now(timezone.utc).date()
    text = clean(value)
    try:
        last = date.fromisoformat(text) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None
    except ValueError:
        last = None
    if last is None:
        return f"`expires` must be the last day this failure is accepted, as YYYY-MM-DD, got {text!r}"
    if last < today:
        return f"expired on {text}: fix the failure, or have a new decision reviewed"
    if last > today + timedelta(days=MAX_WAIVER_DAYS):
        return f"`expires` {text} is more than {MAX_WAIVER_DAYS} days away"
    return ""


def allowance_for(allowances: list[dict], workflow: str, check_name: str) -> dict | None:
    """The entry for this one workflow and job, or None.

    Both halves must match, so an entry written for a CI job can never lift a
    same-named job in Security; an entry with no workflow matches nothing at all
    and is refused by validate_allowances before it could ever be used.
    """
    for entry in allowances:
        if entry["check"] == check_name and str(entry.get("workflow") or "") == workflow:
            return entry
    return None


def issue_ok(issue: str, repo: str) -> bool:
    """Whether `issue` is an issue or pull link the release this gate serves may cite.

    With `repo`, the link must name that repository - a link to someone else's
    repository proves the entry is well formed, not that a human reviewed this
    release. Without it (the `--lint-known-failures` dry run, which has no
    repository), any well-formed https github.com link passes.
    """
    if ISSUE_RE.match(issue):
        if not repo:
            return True
        # GitHub resolves owner and repository names case-insensitively, so
        # `.../daxiongmao87/troubadour/issues/77` and the canonical-casing form
        # are the same issue - an entry written with different casing is
        # exactly that decision, and refusing it as "not a decision anyone can
        # check" would be an over-refusal no waiver or re-run lifts (review
        # round 9). The scoping rule is unchanged: still this repository only.
        return re.fullmatch(r"https://github\.com/" + re.escape(repo)
                            + r"/(?:issues|pull)/\d+", issue, re.IGNORECASE) is not None
    return False
# A check run that completed in one of these states is a bad state that is not a
# plain failure, and no known-failures entry can lift it (review round 12).
NON_FAILURE_STATES = ("timed_out", "cancelled", "action_required")


def waiver_verdicts(runs: list[dict], checks: list[dict], allowances: list[dict],
                    used: set, sha: str) -> tuple[list[str], list[str]]:
    """What each unmatched entry says about this commit: (stale rows, re-run rows).

    Called by the deciding half only once every required workflow has concluded -
    while a run is going its jobs have not reported, so an entry has matched
    nothing *yet*, and a verdict then is not a fact but a race (review round 12).

    A waiver lifts a plain reported failure. An entry whose job reported a bad
    state that is not failure - timed_out, cancelled, action_required - cannot be
    used at all, and calling it stale ("not failing on ...", remove the entry and
    cut a new tag) would send the operator to the heavier route when the fix is
    the re-run, which reports failure - which an entry lifts - or success, which
    retires the entry. Those rows come back in `rerun`, a blocker of the commit,
    not a defect of the tag's inputs.
    """
    stale: list[str] = []
    rerun: list[str] = []
    for entry in allowances:
        pair = (str(entry.get("workflow") or "*"), entry["check"])
        if pair in used:
            continue
        workflow, check_name = pair
        run = max((r for r in runs if r.get("name") == workflow
                   and r.get("event") != "pull_request"),
                  key=lambda r: r.get("id") or 0, default=None)
        reported = [c for c in checks
                    if run is not None and in_suite(c, run)
                    and clean(c.get("name") or "(unnamed job)") == check_name]
        stuck = [c for c in reported
                 if c.get("status") == "completed"
                 and c.get("conclusion") in NON_FAILURE_STATES]
        if run and run.get("conclusion") not in ("success", "failure"):
            run_id = clean(run.get("id"))
            state = clean(run.get("conclusion") or run.get("status"))
            rerun.append(f'{clean(workflow)}: run {run_id} concluded {state}. '
                         f'Re-check the waiver for "{clean(check_name)}" after '
                         f'a completed run (`gh run rerun {run_id}`).')
        elif stuck:
            states = ", ".join(sorted({f"concluded {clean(c.get('conclusion'))}" for c in stuck}))
            rerun.append(
                f'{clean(workflow)}: the known-failures file still accepts job '
                f'"{clean(check_name)}", which reported {states} in run {clean(run.get("id"))} '
                f'({clean(run.get("html_url", ""))}) rather than a plain failure - no '
                f'known-failures entry lifts a job in any other state, so the entry '
                f'cannot be used here. The fix is the re-run '
                f'(`gh run rerun {clean(run.get("id"))}`), which reports failure - which an '
                f'entry lifts - or success, which retires the entry')
        else:
            stale.append(f'the known-failures file still accepts {clean(pair[0])} job '
                         f'"{clean(pair[1])}", which is not failing on {sha[:12]}: the entry no '
                         f'longer describes this commit. The tag\'s own copy of the list '
                         f'still carries it, so re-running this job cannot remove it - '
                         f'remove the entry on main and cut a new tag '
                         f'(CONTRIBUTING.md, gate defects)')
    return stale, rerun
