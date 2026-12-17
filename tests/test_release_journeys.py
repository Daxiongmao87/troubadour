"""A release cannot claim journey coverage it did not record on that commit (#507).

Standard library only. Every check builds a record or a policy by hand against a
two-edge journey map, so a green run means each refusal was provoked on purpose
and the accepting path still accepts a real first-attempt pass. The dates are
read in UTC because the waiver window is judged there: a check written against
local time would pass on one side of midnight and fail on the other, which is
how an inverted comparison survived a first review.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_journeys as j

SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "f" * 40
RESULTS: list[bool] = []
EDGES = {"J01-E01": "J01", "J01-E02": "J01"}
UTC = datetime.datetime.now(datetime.timezone.utc).date()
YESTERDAY = (UTC - datetime.timedelta(days=1)).isoformat()
TODAY = UTC.isoformat()
SOON = (UTC + datetime.timedelta(days=7)).isoformat()
TOO_FAR = (UTC + datetime.timedelta(days=15)).isoformat()


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" {detail[:160]}" if not ok and detail else ""))


def record(edge: str, verdict: str, **over) -> dict:
    """One verdict as tests/journey_kit.py writes it: commit and attempt included."""
    rec = {"edge": edge, "verdict": verdict, "detail": "ok", "sha": SHA, "attempt": 1}
    if verdict == "pass":
        rec["viewports"] = ["d"]
    return {**rec, **over}


def passed(edge="J01-E01", **over) -> dict:
    return record(edge, "pass", **over)


def failed(edge="J01-E01", **over) -> dict:
    return {**record(edge, "fail", detail="boom"), **over}


def notrun(edge="J01-E02", **over) -> dict:
    return {**record(edge, "not-run", detail="no executable check yet"), **over}


def report(*records, sha=SHA, unbound=(), kind="journeys") -> dict:
    body = {"sha": sha, "kind": kind, "records": list(records)}
    if unbound:
        body["unbound"] = list(unbound)
    return body


def refused(name, body, granted=frozenset(), edges=EDGES, sha=SHA):
    try:
        j.gaps(body, sha, edges, set(granted))
    except ValueError:
        check(name, True)
    else:
        check(name, False)


def gap_names(body, granted=frozenset()):
    return [g.split(":")[0] for g in j.gaps(body, SHA, EDGES, set(granted))]


def gap_text(body, edge, granted=frozenset()):
    return next((g for g in j.gaps(body, SHA, EDGES, set(granted))
                 if g.startswith(f"{edge}:")), "")


def main():
    full = report(passed(), passed("J01-E02"))
    check("a first-attempt pass at a viewport covers its edge", j.gaps(full, SHA, EDGES) == [])
    check("extra records do not invent coverage for an absent edge",
          gap_names(report(passed())) == ["J01-E02"])

    # --- the report must be about this commit --------------------------------
    no_sha = dict(full)
    del no_sha["sha"]
    refused("reject a report naming no commit", no_sha)
    refused("reject an empty commit", report(passed(), passed("J01-E02"), sha=""))
    refused("reject evidence from another commit", report(passed(), passed("J01-E02"), sha=OTHER))
    refused("reject a report of a different kind",
            report(passed(), passed("J01-E02"), kind="suites"))
    refused("reject a report without records", {"sha": SHA, "kind": "journeys"})
    refused("reject a record without an edge", {"sha": SHA, "kind": "journeys",
                                               "records": [{"verdict": "pass"}]})
    refused("reject an unknown verdict", {"sha": SHA, "kind": "journeys",
                                         "records": [{"edge": "J01-E01", "verdict": "maybe"}]})
    refused("reject an edge no journey documents",
            report(passed(), passed("J01-E02"), passed("J99-E01")))
    refused("reject an unbound edge no journey documents",
            report(passed(), passed("J01-E02"), unbound=["J99-E01"]))

    # A top-level commit is not evidence: every row has to carry it, or a log
    # from a previous commit reads as same-commit proof once it is wrapped.
    def stripped(*records):
        return report(*[{k: v for k, v in r.items() if k != "sha"} for r in records])

    refused("reject records that name no commit of their own", stripped(passed(), passed("J01-E02")))
    refused("reject a record whose commit is an empty string",
            report(passed(sha=""), passed("J01-E02")))
    refused("reject one record carried in from another commit",
            report(passed(), passed("J01-E02", sha=OTHER)))
    refused("reject a losing row that names another commit",
            report(failed(sha=OTHER), passed(), passed("J01-E02")))
    refused("reject a record with no attempt", report(passed(attempt=None), passed("J01-E02")))
    refused("reject an attempt written as a string", report(passed(attempt="2"), passed("J01-E02")))
    refused("reject attempt zero", report(passed(attempt=0), passed("J01-E02")))
    refused("reject a negative attempt", report(passed(attempt=-1), passed("J01-E02")))
    refused("reject a boolean attempt", report(passed(attempt=True), passed("J01-E02")))
    for bad in ("false", 5, [""], [1], {"d": 1}, ["d", ""], [" "], ["\t"], ["d", " "]):
        refused(f"reject viewports {json.dumps(bad)}", report(passed(viewports=bad),
                                                             passed("J01-E02")))

    # --- verdicts -------------------------------------------------------------
    check("report a fail", gap_names(report(failed(), passed("J01-E02"))) == ["J01-E01"])
    check("report inconclusive", "J01-E02" in gap_names(
        report(passed(), record("J01-E02", "inconclusive"))))
    check("report not-run", gap_names(report(passed(), notrun())) == ["J01-E02"])
    check("silence is not coverage", gap_names(report(passed("J01-E02"))) == ["J01-E01"])
    check("a not-run cannot erase a pass",
          j.fold([passed(), notrun("J01-E01")], SHA)["J01-E01"]["verdict"] == "pass")
    check("a pass survives a later not-run from a suite that does not own it",
          "J01-E01" not in gap_names(report(passed(), notrun("J01-E01"), passed("J01-E02"))))

    # --- retries --------------------------------------------------------------
    check("report a pass that only arrived after a failure",
          "J01-E01" in gap_names(report(failed(), passed(), passed("J01-E02"))))
    check("a pass that failed in between is still a retry",
          "J01-E01" in gap_names(report(passed(), failed(), passed(), passed("J01-E02"))),
          )
    check("a pass after an inconclusive attempt is a retry",
          "J01-E01" in gap_names(report(record("J01-E01", "inconclusive"), passed(),
                                        passed("J01-E02"))))
    check("a pass after an inconclusive attempt, first pass first, is a retry",
          "J01-E01" in gap_names(report(passed(), record("J01-E01", "inconclusive"),
                                        passed(), passed("J01-E02"))))
    check("a not-run placeholder does not make a pass a retry",
          "J01-E01" not in gap_names(report(notrun("J01-E01"), passed(), passed("J01-E02"))))
    check("a not-run placeholder after a pass does not make it a retry",
          "J01-E01" not in gap_names(report(passed(), notrun("J01-E01"), passed("J01-E02"))))
    check("report a pass after a failure", j.verdicts_before_a_pass(["fail", "pass"]))
    check("report a pass that failed in between",
          j.verdicts_before_a_pass(["pass", "fail", "pass"]))
    check("report a pass that went inconclusive in between",
          j.verdicts_before_a_pass(["pass", "inconclusive", "pass"]))
    check("a not-run placeholder is not a contradiction",
          not j.verdicts_before_a_pass(["not-run", "pass"]))
    check("a clean run of passes is not a retry", not j.verdicts_before_a_pass(["pass", "pass"]))
    check("a pass that ends in a fail is judged on the fail",
          not j.verdicts_before_a_pass(["pass", "fail"]))

    # --- the winning pass itself ---------------------------------------------
    check("report a pass on a later runner attempt",
          "passed on runner attempt 2, not the first" in gap_text(
              report(passed(attempt=2), passed("J01-E02")), "J01-E01"))
    check("a first-attempt pass is not held to a later attempt",
          gap_names(report(passed(attempt=1), passed("J01-E02"))) == [])
    check("report a pass with no viewport",
          "J01-E01" in gap_names(report(passed(viewports=[]), passed("J01-E02"))))
    check("report a pass with a missing viewport key",
          "J01-E01" in gap_names(report({"edge": "J01-E01", "verdict": "pass", "detail": "ok",
                                         "sha": SHA, "attempt": 1}, passed("J01-E02"))))
    check("an edge can carry one gap line for several reasons",
          len([g for g in j.gaps(report(passed(viewports=[], attempt=3), passed("J01-E02")),
                                 SHA, EDGES)]) == 1)
    check("report an unbound edge",
          gap_names(report(passed(), passed("J01-E02"), unbound=["J01-E01"])) == ["J01-E01"])

    # --- waivers --------------------------------------------------------------
    with tempfile.TemporaryDirectory() as folder:
        policy = Path(folder) / "policy.json"

        def write_policy(body, repo=""):
            policy.write_text(json.dumps(body), encoding="utf-8")
            return j.waived(policy, EDGES, repo)

        check("a waiver expiring today is still current",
              write_policy({"waivers": [{"edge": "J01-E01", "issue": "#507",
                                         "expires": TODAY}]}) == {"J01-E01"})
        check("a waiver a week out is current",
              write_policy({"waivers": [{"edge": "J01-E01", "issue": "#507",
                                         "expires": SOON}]}) == {"J01-E01"})
        check("a waiver excuses only the edge it names",
              gap_names(report(passed(), notrun()), {"J01-E01"}) == ["J01-E02"])
        check("an issue link on the released repository is a decision",
              write_policy({"waivers": [{"edge": "J01-E01", "expires": SOON,
                                         "issue": "https://github.com/Daxiongmao87/troubadour"
                                                  "/issues/507"}],
                            }, "Daxiongmao87/troubadour") == {"J01-E01"})
        try:
            write_policy({"waivers": [{"edge": "J01-E01", "expires": SOON,
                                       "issue": "https://github.com/other/repo/issues/1"}]},
                         "Daxiongmao87/troubadour")
        except ValueError:
            check("a link to someone else's repository is not this release's decision", True)
        else:
            check("a link to someone else's repository is not this release's decision", False)
        for name, bad in (
                ("a waiver list that is not a list", {"waivers": "x"}),
                ("an edge no journey documents", {"waivers": [{"edge": "J99-E01",
                                                               "issue": "#507",
                                                               "expires": SOON}]}),
                ("no issue", {"waivers": [{"edge": "J01-E01", "expires": SOON}]}),
                ("a bare hash", {"waivers": [{"edge": "J01-E01", "issue": "#",
                                              "expires": SOON}]}),
                ("a hash with text", {"waivers": [{"edge": "J01-E01", "issue": "#abc",
                                                   "expires": SOON}]}),
                ("a number without a hash", {"waivers": [{"edge": "J01-E01", "issue": "507",
                                                          "expires": SOON}]}),
                ("free text", {"waivers": [{"edge": "J01-E01", "issue": "see the meeting",
                                            "expires": SOON}]}),
                ("plain http", {"waivers": [{"edge": "J01-E01", "expires": SOON,
                                             "issue": "http://github.com/a/b/issues/1"}]}),
                ("yesterday", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                            "expires": YESTERDAY}]}),
                ("the zero date", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                "expires": "0000-00-00"}]}),
                ("no expiry at all", {"waivers": [{"edge": "J01-E01", "issue": "#507"}]}),
                ("fifteen days out", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                   "expires": TOO_FAR}]}),
                ("a date far in the future", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                           "expires": "2099-01-01"}]}),
                ("an expiry that is not a date", {"waivers": [{"edge": "J01-E01",
                                                               "issue": "#507",
                                                               "expires": "next week"}]}),
                ("an unknown key", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                 "expires": SOON, "wildcard": "*"}]}),
                ("the same edge twice", {"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                      "expires": SOON},
                                                     {"edge": "J01-E01", "issue": "#507",
                                                      "expires": TODAY}]})):
            try:
                write_policy(bad)
            except ValueError:
                check(f"reject waiver: {name}", True)
            else:
                check(f"reject waiver: {name}", False)

        # --- collecting the report out of a real log -------------------------
        log = Path(folder) / "coverage.jsonl"

        def collect(*lines):
            log.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
            return j.collect(log, EDGES)

        built = collect(passed(), notrun())
        check("collect reads the commit out of the records",
              built["sha"] == SHA and built["kind"] == "journeys")
        check("collect carries every verdict", len(built["records"]) == 2)
        check("collect names an edge no suite owns", built["unbound"] == ["J01-E02"])
        check("a collected report is accepted once the gap is waived",
              j.gaps(built, SHA, EDGES, {"J01-E02"}) == [])
        check("a collected report still reports its unwaived gap",
              gap_names(built) == ["J01-E02"])
        stamped = passed()
        stamped["detail"] = "server unreachable, skipped offline"
        check("a deliberate skip is not an unowned edge",
              collect(passed(), stamped, passed("J01-E02"))["unbound"] == [])
        try:
            collect()
        except ValueError as error:
            check("refuse an empty log", "no journey verdicts" in str(error))
        else:
            check("refuse an empty log", False)
        stale = [{k: v for k, v in passed().items() if k != "sha"},
                 {k: v for k, v in passed("J01-E02").items() if k != "sha"}]
        try:
            collect(*stale)
        except ValueError as error:
            check("refuse a log whose rows name no commit",
                  "Re-run the journey suites" in str(error))
            check("naming the commit of undated rows tells the operator what to do",
                  "cannot be credited" in str(error))
        else:
            check("refuse a log whose rows name no commit", False)
            check("naming the commit of undated rows tells the operator what to do", False)
        try:
            collect(passed(), passed("J01-E02", sha=OTHER))
        except ValueError as error:
            check("refuse a log that mixes commits", "mixes commits" in str(error))
        else:
            check("refuse a log that mixes commits", False)
        try:
            neighbour = collect(passed(sha=OTHER), passed("J01-E02", sha=OTHER))
        except ValueError:
            check("a log from a neighbour commit is collected as what it is", False)
            check("and the check for this release refuses it", False)
        else:
            check("a log from a neighbour commit is collected as what it is",
                  neighbour["sha"] == OTHER
                  and j.gaps(neighbour, OTHER, EDGES) == [])
            check("and the check for this release refuses it", _refused_check(neighbour))
        log.write_text("{not json\n", encoding="utf-8")
        try:
            j.collect(log, EDGES)
        except ValueError as error:
            check("refuse a log line that is not JSON", "line 1 is not a JSON object" in str(error))
        else:
            check("refuse a log line that is not JSON", False)

    # --- the release gate actually refuses on this report ----------------------
    # Green CI says the suites passed; it does not say the journeys were walked.
    # These drive release_ci_gate.main() with its own fake API so the wiring, not
    # just the checker, is held: a report is only enforcement if a commit that
    # cannot prove its journeys is refused by the thing that publishes.
    import _releasegate_kit as kit

    with tempfile.TemporaryDirectory() as folder:
        every = j.edge_inventory(Path(__file__).resolve().parents[1])

        def covering(drop=(), notrun_edges=()):
            recs = []
            for edge in sorted(every):
                if edge in drop:
                    continue
                if edge in notrun_edges:
                    recs.append({"edge": edge, "verdict": "not-run",
                                 "detail": j.NO_CHECK, "sha": kit.SHA, "attempt": 1})
                else:
                    recs.append({"edge": edge, "verdict": "pass", "detail": "ok",
                                 "sha": kit.SHA, "attempt": 1, "viewports": ["d"]})
            return {"sha": kit.SHA, "kind": "journeys", "records": recs,
                    "unbound": sorted(notrun_edges)}

        def write_report(body, name="report.json"):
            path = Path(folder) / name
            path.write_text(json.dumps(body), encoding="utf-8")
            return path

        clean_report = write_report(covering())
        code, out, summary = kit.verdict(kit.green_api(), ["--journeys", str(clean_report)])
        check("the gate publishes when every edge is a first-attempt pass on this commit",
              code == 0 and "journey coverage:" in out, out[-200:])
        check("and it names the report it believed, so an unread one cannot pass quietly",
              str(clean_report) in out)

        one_gap = write_report(covering(notrun_edges=["J01-E01"]), "gap.json")
        code, out, summary = kit.verdict(kit.green_api(), ["--journeys", str(one_gap)])
        check("the gate refuses green CI over one unwalked journey", code == 1,
              f"exit {code}")
        check("naming the edge it refuses", "J01-E01" in out and "journey coverage" in out)
        check("and putting that refusal in the job summary an operator reads",
              "J01-E01" in summary)

        policy = Path(folder) / "waivers.json"
        policy.write_text(json.dumps({"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                   "expires": SOON}]}), encoding="utf-8")
        code, out, _ = kit.verdict(kit.green_api(), ["--journeys", str(one_gap),
                                                     "--journey-waivers", str(policy)])
        check("a current waiver is the only thing that publishes over the gap", code == 0,
              f"exit {code}")
        expired = Path(folder) / "expired.json"
        expired.write_text(json.dumps({"waivers": [{"edge": "J01-E01", "issue": "#507",
                                                    "expires": YESTERDAY}]}), encoding="utf-8")
        code, out, _ = kit.verdict(kit.green_api(), ["--journeys", str(one_gap),
                                                     "--journey-waivers", str(expired)])
        check("an expired waiver is refused as bad input, not carried as a gap", code == 2,
              f"exit {code}")

        unreadable = Path(folder) / "junk.json"
        unreadable.write_text("{not json", encoding="utf-8")
        code, out, summary = kit.verdict(kit.green_api(), ["--journeys", str(unreadable)])
        check("a report that cannot be read blocks instead of publishing", code == 1,
              f"exit {code}")
        check("saying so in the words the operator acts on",
              "cannot be verified" in out and "not evidence that the journeys ran" in out)
        missing = Path(folder) / "absent.json"
        code, out, _ = kit.verdict(kit.green_api(), ["--journeys", str(missing)])
        check("a report the run never produced blocks too", code == 1, f"exit {code}")
        stale = write_report({"sha": kit.SHA, "kind": "journeys", "records": [
            {"edge": e, "verdict": "pass", "detail": "ok", "sha": OTHER, "attempt": 1,
             "viewports": ["d"]} for e in sorted(every)]}, "stale.json")
        code, out, _ = kit.verdict(kit.green_api(), ["--journeys", str(stale)])
        check("rows carried in from another commit block the release", code == 1,
              f"exit {code}")
        check("and the refusal says which commit they came from", OTHER in out)

        code, out, _ = kit.verdict(kit.green_api())
        check("a gate run without --journeys is unchanged by this work", code == 0
              and "journey coverage" not in out)
        linted = kit.gate_mod.main(["--lint-journey-waivers", str(policy)])
        check("--lint-journey-waivers accepts a current waiver", linted == 0)
        kit_code = kit.gate_mod.main(["--lint-journey-waivers", str(expired)])
        check("and refuses an expired one on the pull request that added it", kit_code == 2)

    # --- the command line scopes waivers to the repository being released ------
    # The gate passes --repo; the checker used to call waived() with no repository
    # at all, which accepted an issue link to anybody's project. These drive main()
    # itself, because the defect was in the wiring, not in waived().
    with tempfile.TemporaryDirectory() as folder:
        every_edge = sorted(j.edge_inventory(Path(__file__).resolve().parents[1]))
        cli_report = Path(folder) / "report.json"
        cli_report.write_text(json.dumps({"sha": SHA, "kind": "journeys", "records": [
            {"edge": e, "verdict": "pass", "detail": "ok", "sha": SHA, "attempt": 1,
             "viewports": ["d"]} for e in every_edge]}), encoding="utf-8")
        cli_policy = Path(folder) / "policy.json"
        saved_env = dict(os.environ)

        def run_cli(issue: str, repo: str | None) -> tuple[int, str]:
            cli_policy.write_text(json.dumps({"waivers": [{"edge": "J01-E01", "issue": issue,
                                                           "expires": SOON}]}),
                                  encoding="utf-8")
            os.environ.clear()
            os.environ.update(saved_env)
            if repo is None:
                os.environ.pop("GITHUB_REPOSITORY", None)
            else:
                os.environ["GITHUB_REPOSITORY"] = repo
            captured = io.StringIO()
            try:
                with redirect_stdout(captured), redirect_stderr(captured):
                    return j.main([SHA, str(cli_report), str(cli_policy)]), captured.getvalue()
            finally:
                os.environ.clear()
                os.environ.update(saved_env)

        ours = "https://github.com/Daxiongmao87/troubadour/issues/507"
        theirs = "https://github.com/someone/else/issues/507"
        code, text = run_cli(ours, "Daxiongmao87/troubadour")
        check("the checker accepts a waiver on the repository being released", code == 0,
              f"exit {code} {text[-120:]}")
        code, text = run_cli("#507", "Daxiongmao87/troubadour")
        check("and a plain #123 in any repository's run", code == 0, f"exit {code}")
        code, text = run_cli(theirs, "Daxiongmao87/troubadour")
        check("the checker refuses a waiver pointing at someone else's repository",
              code == 2, f"exit {code}")
        check("naming the link it refused, so the fix is obvious", "someone/else" in text)
        code, text = run_cli(theirs, None)
        check("with no repository in the environment the link is shape-checked only",
              code == 0, f"exit {code}")

    # --- the inventory this checkout publishes -------------------------------
    inventory = j.edge_inventory(Path(__file__).resolve().parents[1])
    check("the checkout documents 191 edges in 13 flows",
          len(inventory) == 191 and len(set(inventory.values())) == 13)
    check("every edge id names the flow it is filed under",
          all(edge.split("-")[0] == flow.split("-")[0] for edge, flow in inventory.items()))

    with tempfile.TemporaryDirectory() as folder:
        broken = Path(folder)
        (broken / "docs" / "journeys").mkdir(parents=True)
        (broken / "docs/journeys/J90.json").write_text(
            json.dumps({"flow": "J90", "edges": [{"from": "a"}]}), encoding="utf-8")
        try:
            j.edge_inventory(broken)
        except ValueError:
            check("refuse a journey map with an unidentified edge", True)
        else:
            check("refuse a journey map with an unidentified edge", False)
        (broken / "docs/journeys/J90.json").unlink()
        (broken / "docs/journeys/J91.json").write_text(
            json.dumps({"flow": "J91", "edges": []}), encoding="utf-8")
        try:
            j.edge_inventory(broken)
        except ValueError:
            check("refuse an empty journey map", True)
        else:
            check("refuse an empty journey map", False)

    ci_mode(inventory)

    n_fail = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {n_fail}")
    return 1 if n_fail else 0


FAKE_GH = """#!/usr/bin/env python3
import json, os, pathlib, sys
a = sys.argv[1:]
d = json.loads(pathlib.Path(os.environ["FAKE_GH"]).read_text())
if a[0] != "api":
    name = a[a.index("--name") + 1]
    pathlib.Path(a[a.index("--dir") + 1], "journeys.json").write_text(json.dumps(d["files"][a[2] + "/" + name]))
elif "/workflows/ci.yml/runs" in a[1]:
    print(json.dumps(d["runs"]))
elif "/jobs" in a[1]:
    print(json.dumps({"jobs": d["jobs"].get(a[1].split("/")[5], [])}))
else:
    print(json.dumps(d["artifacts"].get(a[1].split("/")[5], {"artifacts": []})))
"""


def ci_mode(inventory):
    """The tag workflow's path: fetch this commit's own report, leave J13 to its job."""
    web = sorted(e for e in inventory if not e.startswith("J13-"))
    good = report(*(passed(e) for e in web))
    short = report(*(passed(e) for e in web[1:]))
    name = f"evidence-browser-{SHA}-"

    def run(number, event="push", sha=SHA):
        return {"id": number, "run_number": number, "event": event, "head_sha": sha}

    def art(attempt, expired=False):
        return {"name": f"{name}{attempt}", "expired": expired}

    def job(attempt=1, conclusion="success", sha=SHA, name=None):
        return {"name": name or j.BROWSER_JOB, "head_sha": sha, "conclusion": conclusion,
                "run_attempt": attempt}

    def run_check(path):
        """check mode on a report file: the audit question, so no gh is involved."""
        done = subprocess.run([sys.executable, str(Path(j.__file__)), SHA, str(path)],
                              capture_output=True, text=True,
                              env={**os.environ, "GITHUB_REPOSITORY": "o/r"})
        return done.returncode, done.stdout + done.stderr

    def result(runs, artifacts, files, repo="o/r", jobs=None):
        """One --ci run against a scripted gh. jobs defaults to a clean attempt 1."""
        with tempfile.TemporaryDirectory() as folder:
            tool = Path(folder) / "gh"
            tool.write_text(FAKE_GH, encoding="utf-8")
            tool.chmod(0o755)
            state = Path(folder) / "state.json"
            # Every run gets a browser job unless the case says otherwise: the
            # artifact to read is named after the attempt that job ran on. A run
            # with no id is left out, since the checker must refuse it before it
            # ever asks that run for jobs.
            auto = {str(r["id"]): [job(sha=r["head_sha"])] for r in runs if "id" in r}
            auto.update(jobs or {})
            state.write_text(json.dumps({"runs": {"workflow_runs": runs}, "files": files,
                                         "jobs": auto,
                                         "artifacts": {k: {"artifacts": v} for k, v in artifacts.items()}}))
            env = {**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
                   "FAKE_GH": str(state)}
            if repo:
                env["GITHUB_REPOSITORY"] = repo
            else:
                # Must not touch os.environ: every later case here runs with the
                # real repository set, and a pop would leak into them.
                env.pop("GITHUB_REPOSITORY", None)
            done = subprocess.run([sys.executable, str(Path(j.__file__)), "--ci", SHA],
                                  capture_output=True, text=True, env=env)
            return done.returncode, done.stdout + done.stderr

    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good})
    check("release mode passes when every browser edge passed", code == 0, out)
    check("release mode counts the browser edges only", f"{len(web)}/{len(web)} edges" in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": short})
    check("release mode names a missing browser edge", code == 1 and web[0] in out, out)
    code, out = result([run(7)], {"7": [art(1), art(2)]},
                       {f"7/{name}1": good, f"7/{name}2": short}, jobs={"7": [job(1)]})
    check("release mode reads the attempt its job ran on, not the newest artifact",
          code == 0 and web[0] not in out, out)
    code, out = result([run(7)], {"7": [art(1), art(2)]},
                       {f"7/{name}1": good, f"7/{name}2": short}, jobs={"7": [job(2)]})
    check("release mode reads attempt 2 when the job ran there", code == 1 and web[0] in out, out)
    # The three cases @agy-da3c07ee72 and @deepseek-5aa0e7f7c5 reproduced on
    # fb7073f3: each exited 0 by quietly reading the older unexpired artifact,
    # letting a rerun that lost its own evidence be certified by a run nobody
    # green-lit for it. All three must now refuse.
    code, out = result([run(7)], {"7": [art(2, True), art(1)]},
                       {f"7/{name}2": short, f"7/{name}1": good}, jobs={"7": [job(2)]})
    check("expired attempt-2 evidence is refused, not replaced by attempt 1",
          code == 2 and "expired" in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good}, jobs={"7": [job(2)]})
    check("absent attempt-2 evidence is refused, not replaced by attempt 1",
          code == 2 and "not there to read" in out, out)
    code, out = result([run(7)], {"7": [art(2), art(1)]},
                       {f"7/{name}2": short, f"7/{name}1": good}, jobs={"7": [job(2)]})
    check("the attempt the job ran on is the artifact downloaded", code == 1 and web[0] in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good}, jobs={"7": []})
    check("a run with no browser job is refused", code == 2 and "0 tests (browser) jobs" in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good},
                       jobs={"7": [job(1), job(1)]})
    check("two browser jobs are refused as ambiguous", code == 2 and "ambiguous" in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good},
                       jobs={"7": [job(1, conclusion="failure")]})
    check("a browser job that did not succeed is refused", code == 2 and "did not succeed" in out, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good},
                       jobs={"7": [job(1, sha="c" * 40)]})
    check("a browser job on another commit is refused", code == 2, out)
    headless = job(1)
    del headless["run_attempt"]
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good}, jobs={"7": [headless]})
    check("a browser job reporting no run attempt is refused", code == 2 and "no run attempt" in out,
          out)
    code, out = result([run(7), run(8)], {"7": [art(1)], "8": [art(1)]},
                       {f"7/{name}1": good, f"8/{name}1": short})
    check("release mode reads the newest run", code == 1, out)
    code, out = result([run(7), run(8)], {"7": [art(1)], "8": [art(1)]},
                       {f"7/{name}1": short, f"8/{name}1": good})
    check("release mode reads the newest run by id, not the oldest", code == 0, out)
    code, out = result([run(7, "pull_request"), run(8, sha="c" * 40)],
                       {"7": [art(1)], "8": [art(1)]}, {f"7/{name}1": good, f"8/{name}1": good})
    check("release mode ignores pull request runs and other commits", code == 2, out)
    code, out = result([run(7, "pull_request_target")], {"7": [art(1)]}, {f"7/{name}1": good})
    check("release mode ignores a pull_request_target run", code == 2, out)
    # release_ci_gate.py accepts any non-pull_request run and picks the newest by
    # id, including the workflow_dispatch run its own recovery hint starts. If
    # this step narrowed that to push runs, the two would read different CI runs.
    code, out = result([run(7, "workflow_dispatch")], {"7": [art(1)]}, {f"7/{name}1": good})
    check("release mode reads the recovery run the gate accepted", code == 0, out)
    code, out = result([run(7, "push"), run(8, "workflow_dispatch")],
                       {"7": [art(1)], "8": [art(1)]}, {f"7/{name}1": short, f"8/{name}1": good})
    check("release mode reads the recovery run over the push run it replaced", code == 0, out)
    code, out = result([run(7)], {"7": [art(1)]}, {f"7/{name}1": good}, repo=None)
    check("release mode says the repository is unset rather than querying /",
          code == 2 and "GITHUB_REPOSITORY" in out, out)
    orphan = run(7)
    del orphan["id"]
    code, out = result([orphan], {"7": [art(1)]}, {f"7/{name}1": good})
    check("release mode refuses a run record with no id rather than fetching run None",
          code == 2 and "no run id" in out and "run None" not in out, out)
    code, out = result([run(7)], {"7": [art(1, True)]}, {f"7/{name}1": good})
    check("release mode refuses expired evidence", code == 2, out)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "report.json"
        path.write_text(json.dumps(good), encoding="utf-8")
        check("the gate does not ask the browser report for Android edges",
              j.blockers(SHA, path) == [])
        # The documented disagreement: the publishing path scopes J13 out, the
        # audit path does not. If these two ever agree, the unscoped view that
        # made the 30 unwalked Android edges visible has been quietly deleted.
        code, out = run_check(path)
        check("check mode still counts the Android edges the report is silent about",
              code == 1 and out.count("J13-E") == len([e for e in inventory
                                                       if e.startswith("J13-")]), out)
        check("check mode and the gate answer different questions on one file",
              j.blockers(SHA, path) == [] and code == 1)
        path.write_text(json.dumps(report(*good["records"], failed("J13-E01"))), encoding="utf-8")
        check("an Android failure the report does record still blocks",
              len(j.blockers(SHA, path)) == 1)
        check("and check mode refuses it too", run_check(path)[0] == 1)
    release = (Path(__file__).resolve().parents[1] / ".github/workflows/release.yml").read_text()
    gate = release.index("scripts/release_ci_gate.py \\\n")
    check("the tag workflow checks journeys after the gate has waited for CI",
          gate < release.find('scripts/release_journeys.py --ci "$COMMIT"') < release.index("\n  android:\n"))
    step = release[gate:release.index("\n  android:\n")]
    check("a refusal survives the pipe into the job summary", "set -euo pipefail" in
          step[step.find("- name: Every browser journey"):])
    check("publication needs the Android job", "needs: [gate, archive-boot, android]" in release
          and "needs.android.result == 'success'" in release)


def _refused_check(body):
    try:
        j.gaps(body, SHA, EDGES)
    except ValueError:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
