"""The rules the fifth review round of #76 found, each checked until it bites.

This suite is the regression half of the round, and the red-before-fix claim is
scoped to what was actually demonstrated: `evidence/round5/mutation-battery.txt`
lists nine mutations of the round-5 fixes, each applied to the working tree and
the suite re-run, and names the checks that went red for each (the proxy opener,
the paging progress guard, `clean()`'s Cc/Cf filter, the issue-link repository
scope, the not-waited-on marking, the bad-input annotation, `--lint-required`'s
unresolved names, the Bearer header, and `push_jobs`' second-`name:` flush).
The remaining checks are companion assertions that were green before those fixes
and exist to stop the fixes over-reaching - that normal paging still terminates
when the pages move, that a transport error without a policy marker is not
permanent, that a same-repository link is still accepted, and so on. Each check
names the rule it pins. It shares `tests/_releasegate_kit.py` with the other two
gate suites and stays a file of its own because that file is at the 1000-line
limit the repository keeps (`tests/test_file_sizes.py`).

What it pins, and why each one was a hole:

* the credentialed opener carries an empty `ProxyHandler`, so `HTTP(S)_PROXY` in
  the environment cannot route the token's request to a peer no destination
  check saw - the opener is inspected, and the gate then runs against the
  stand-in with every proxy variable set;
* `paged()` refuses a list that stops moving instead of paging one answer
  forever: a stalled read is a failed read the waits already cover, not a hang
  that ends at GitHub's job limit with no verdict;
* `clean()` drops control and format characters (CWE-117), not just whitespace,
  so an ESC sequence or a zero-width character cannot rewrite what the audit
  line says in the log, the annotation or the summary;
* an entry's `issue` link is scoped to the repository being released at gate
  time (`--repo`), while `--lint-known-failures` - which has no repository -
  says plainly that it checks shape only, so neither mode overclaims what it
  proved;
* an unfinished row the gate stopped reading is marked "not waited on", both
  when a blocker ends the first poll and when the short missing-run bound fires,
  so the audit text only claims what the gate observed;
* a step that dies on its own input (bad `--sha`, a named-but-missing
  known-failures file) writes the `::error::` annotation and the summary
  section, because CONTRIBUTING sends an operator to the summary's first
  refusal line and a missing file must say what a tag push can actually do;
* `--lint-required` resolves the required names through the gate's own workflow
  lookup - quoted `name:`, a `.yaml` file - instead of a shell grep with its
  own quoting and extension rules;
* the gate really puts the runner's token on the wire as a Bearer header,
  observed at the stand-in rather than inferred from the script's spelling;
* `push_jobs` closes a block at a second `name:` instead of overwriting the job
  before it, and reads a trailing comment as what it is while treating every
  indent-2 key under `jobs:` - including one named `defaults` - as a job id.

Standard library only, and no network: the same fake fetch and local stand-in
API as the main suite.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import unicodedata
import urllib.request
from contextlib import redirect_stdout

from _releasegate_kit import (  # noqa: F401
    QUIET, REPO, RESULTS, ROOT, SHA, TMP, SUMMARY_IDS, check, cli, fail_job,
    gate_command, green_api, private_summary, serve, verdict, write_list,
    RudeHandler,
)
import release_ci_gate as gate_mod  # noqa: E402
import release_gate_api as api_mod  # noqa: E402
import release_gate_list as list_mod  # noqa: E402


def main() -> int:
    # --- the opener carries no environment proxy -----------------------------
    # The distinguishing check: a default ProxyHandler() reads HTTP(S)_PROXY from
    # the environment, an empty one ignores it. Inspected at build time, because
    # urllib would not otherwise say which peer the token rode to.
    captured: list = []
    real_build = urllib.request.build_opener

    def spy(*handlers):
        captured.extend(handlers)
        return real_build(*handlers)

    urllib.request.build_opener = spy
    try:
        api_mod.http_fetch("https://api.github.com", "not-a-token")
    finally:
        urllib.request.build_opener = real_build
    proxied = [h for h in captured if isinstance(h, urllib.request.ProxyHandler)]
    check("the credentialed opener carries an empty ProxyHandler, so a proxy in the environment "
          "cannot route the token's request to a peer no destination check saw",
          len(proxied) == 1 and proxied[0].proxies == {}, [type(h).__name__ for h in captured])
    check("and it still carries the redirect re-check the token's every hop depends on",
          any(isinstance(h, api_mod.CheckedRedirects) for h in captured),
          [type(h).__name__ for h in captured])

    # ...and behaviourally: with every proxy variable set, the gate reads the
    # stand-in it was pointed at and publishes, not the proxy.
    dead = "http://127.0.0.1:9"
    code, out, _ = cli(green_api(), env={"HTTP_PROXY": dead, "HTTPS_PROXY": dead,
                                         "ALL_PROXY": dead})
    check("and with HTTP(S)_PROXY/ALL_PROXY set to a dead proxy the gate still reads the API "
          "root it checked and publishes",
          code == 0 and "OK:" in out, out.strip()[-200:])

    # --- a list that stops moving refuses instead of paging forever ----------
    same_page = {"workflow_runs": [{"id": i} for i in range(gate_mod.PAGE_SIZE)]}

    def stall(path, params):
        return same_page

    try:
        gate_mod.paged(stall, "/repos/x/actions/runs", {}, key="workflow_runs")
        stalled, detail = False, "no refusal"
    except gate_mod.ApiError as exc:
        stalled, detail = "repeated ids" in str(exc), str(exc)
    check("a full page that repeats ids already read raises instead of paging the same answer "
          "forever, so a stalled read is a failed read the waits already cover",
          stalled, detail)

    def two_pages(path, params):
        if int(params.get("page", 1)) == 1:
            return {"workflow_runs": [{"id": i} for i in range(gate_mod.PAGE_SIZE)]}
        return {"workflow_runs": [{"id": gate_mod.PAGE_SIZE}]}

    items = gate_mod.paged(two_pages, "/repos/x/actions/runs", {}, key="workflow_runs")
    check("and normal paging still terminates when the pages move",
          len(items) == gate_mod.PAGE_SIZE + 1, len(items))

    # --- clean() drops control and format characters -------------------------
    dirty = "a\x1bb\x07c\u200bd\u202ee\u0000f\tg"
    cleaned = gate_mod.clean(dirty)
    check("clean() drops Cc and Cf characters, not just whitespace, so an ESC of an ANSI/OSC "
          "sequence or a zero-width character cannot rewrite the audit line",
          all(unicodedata.category(c) not in ("Cc", "Cf") for c in cleaned)
          and "abc" in cleaned and cleaned.endswith("g"), repr(cleaned))

    # --- the issue link is scoped to the repository being released -----------
    # A waivable job on purpose (review round 13): the Security jobs that mean a
    # leaked secret or a vulnerable dependency are non-waivable, so the entry
    # whose link is scoped - and lifted - here names a CI job.
    entry = {"check": "tests (no browser)", "workflow": "CI", "reason": "flake"}
    same = {**entry, "issue": f"https://github.com/{REPO}/issues/77"}
    foreign = {**entry, "issue": "https://github.com/someone/else/issues/77"}
    _, problems = list_mod.validate_allowances({"failures": [same]}, "x.json", repo=REPO)
    check("an issue link scoped to the repository being released is accepted",
          not problems, problems)
    _, problems = list_mod.validate_allowances({"failures": [foreign]}, "x.json", repo=REPO)
    check("a link to another repository is refused at release time, not merely shaped: it proves "
          "the entry is well formed, not that a human reviewed this release",
          bool(problems) and REPO in problems[0], problems)
    _, problems = list_mod.validate_allowances({"failures": [foreign]}, "x.json")
    check("and --lint-known-failures, which has no repository, keeps checking shape only",
          not problems, problems)

    linted = io.StringIO()
    foreign_file = write_list({"_about": "shape fixture", "failures": [foreign]})
    with redirect_stdout(linted):
        code = gate_mod.main(["--lint-known-failures", str(foreign_file)])
    check("and the dry run says so in its output, so neither mode overclaims what it proved",
          code == 0 and "shape-checked only" in linted.getvalue(), linted.getvalue()[-200:])

    api = green_api()
    fail_job(api, 110, "tests (no browser)")
    code, out, _ = verdict(api, ["--known-failures", str(foreign_file)])
    check("the gate path scopes the link to --repo: a foreign-repo link is bad input, not a "
          "waiver that lifts the job",
          code == 2 and REPO in out, out.strip()[-260:])
    api = green_api()
    fail_job(api, 110, "tests (no browser)")
    same_file = write_list({"failures": [same]})
    code, out, _ = verdict(api, ["--known-failures", str(same_file)])
    check("and a link scoped to the released repository lifts exactly the job it names",
          code == 0, out.strip()[-260:])

    # --- an unfinished row the gate stopped reading is marked not waited on ---
    api = green_api()
    fail_job(api, 110, "tests (no browser)")     # CI refuses at once
    api.runs[1]["status"] = "queued"             # Security was never read to an answer
    g = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 0, 0, say=QUIET, workflow_dir=None)
    check("when a blocker ends the first poll, the unfinished row beside it is marked not "
          "waited on, not never started, and the blocker itself is not",
          bool(g.blocked) and any("not waited on" in p for p in g.pending)
          and not any("not waited on" in b for b in g.blocked), (g.blocked, g.pending))
    check("and the row still says what was observed of it",
          any("queued" in p and "Security" in p for p in g.pending), g.pending)

    api = green_api()
    api.runs = [api.runs[0]]                     # Security never reported at all
    api.runs[0]["status"] = "in_progress"        # CI going
    g = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 0, 0,
                          missing_minutes=0, say=QUIET, workflow_dir=None)
    check("when the short missing-run bound fires, the absent row refuses with its bound while "
          "the still-running row is kept but marked not waited on",
          any("not waited on" in p for p in g.pending)
          and any("nothing reported it" in b for b in g.blocked)
          and not any("not waited on" in b for b in g.blocked), (g.blocked, g.pending))

    # --- a step that dies on its input is as legible as one that refuses -----
    code, out, summary = cli(green_api(), ["--sha", "main"])
    check("bad input under GITHUB_ACTIONS writes the ::error:: annotation and the summary "
          "section, because CONTRIBUTING sends an operator to the summary's first refusal line",
          code == 2 and "::error::" in out and "Release gate input" in summary
          and "bad input" in summary, out[-160:] + " || " + summary[-160:])

    absent_list = TMP / f"absent-list-{next(SUMMARY_IDS)}.json"
    code, out, summary = cli(green_api(), ["--known-failures", str(absent_list)])
    check("a named-but-missing known-failures file says what a tag push can actually do, not a "
          "flag no tag push can pass",
          code == 2 and "no such file" in out
          and "cut the tag from a commit that carries the list" in out
          and "run the gate by hand" in out and "Release gate input" in summary,
          out.strip()[-260:])

    # --- --lint-required resolves names through the gate's own lookup --------
    with private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"), redirect_stdout(io.StringIO()) as out:
        code = gate_mod.main(["--workflows", "CI,Security", "--lint-required"])
    check("--lint-required resolves the required names through the gate's own workflow lookup",
          code == 0 and out.getvalue().split() == ["CI", "Security"], out.getvalue())

    qdir = TMP / f"wf-{next(SUMMARY_IDS)}"
    qdir.mkdir()
    (qdir / "ci.yaml").write_text('name: "CI"\njobs:\n  lint:\n    runs-on: ubuntu-latest\n')
    saved_dir = gate_mod.WORKFLOWS_DIR
    gate_mod.WORKFLOWS_DIR = str(qdir)
    try:
        with private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"), \
                redirect_stdout(io.StringIO()) as quoted:
            quoted_code = gate_mod.main(["--workflows", "CI", "--lint-required"])
        with private_summary(TMP / f"summary-{next(SUMMARY_IDS)}"), \
                redirect_stdout(io.StringIO()) as unknown:
            unknown_code = gate_mod.main(["--workflows", "CI, Nope", "--lint-required"])
    finally:
        gate_mod.WORKFLOWS_DIR = saved_dir
    check("and it resolves a quoted name in a .yaml file, which the shell grep it replaced "
          "could not",
          quoted_code == 0 and quoted.getvalue().split() == ["CI"], quoted.getvalue())
    check("and refuses a name the lookup cannot resolve, naming it, instead of listing it as "
          "resolved",
          unknown_code == 2 and "'Nope'" in unknown.getvalue()
          and "BAD INPUT" in unknown.getvalue(), unknown.getvalue()[-200:])

    # --- the token really goes on the wire -----------------------------------
    # Assembled at runtime so the literal never reaches the file: a committed
    # `secret = "<22 chars>"` trips gitleaks' generic-api-key rule (the same
    # reason security.yml builds its planted secrets at runtime). The value is
    # still a fake, and the checks below are unchanged: the stand-in sees the
    # Bearer header carry it, and it never appears in the log.
    secret = "ghS_round5" + "_on_the_wire"
    server, api_base = serve(green_api())
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    try:
        proc = subprocess.run(
            gate_command(api_base), capture_output=True, text=True,
            env={**os.environ, "GITHUB_TOKEN": secret, "GH_TOKEN": "",
                 "GITHUB_STEP_SUMMARY": str(summary)})
    finally:
        server.shutdown()
        server.server_close()
    seen = list(server.auth)
    check("the gate puts the runner's token on the wire as a Bearer header, observed at the "
          "stand-in rather than inferred from the script's spelling",
          proc.returncode == 0 and any(a == f"Bearer {secret}" for a in seen),
          seen[:2] or proc.stdout[-160:])
    check("and the token never appears in the log", secret not in proc.stdout,
          proc.stdout[-160:])

    server, api_base = serve(green_api())
    try:
        proc = subprocess.run(gate_command(api_base), capture_output=True, text=True,
                              env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": secret,
                                   "GITHUB_STEP_SUMMARY": str(summary)})
        check("GH_TOKEN supplies the header when GITHUB_TOKEN is empty",
              proc.returncode == 0 and f"Bearer {secret}" in server.auth
              and secret not in proc.stdout, proc.returncode)
    finally:
        server.shutdown()
        server.server_close()

    # --- push_jobs: the shapes the parser must not silently misread ----------
    check("a second `name:` closes the block it was in instead of overwriting the job before it",
          gate_mod.push_jobs(["jobs:", "  a:", "    name: first",
                              "    name: second"]) == ["first", "second"],
          gate_mod.push_jobs(["jobs:", "  a:", "    name: first", "    name: second"]))
    check("every indent-2 key under `jobs:` is a job id, including one named "
          "`defaults` (review round 13: Actions has workflow-level and job-level "
          "`defaults`, not a `jobs.defaults` settings block, and a keyless job "
          "the parser dropped is the silent waiver this check exists to catch)",
          gate_mod.push_jobs(["jobs:", "  defaults:", "    run:", "      shell: bash",
                              "  lint:", "    name: lint"]) == ["defaults", "lint"],
          gate_mod.push_jobs(["jobs:", "  defaults:", "    run:", "      shell: bash",
                              "  lint:", "    name: lint"]))
    check("a job key with a trailing comment is still a job key",
          gate_mod.push_jobs(["jobs:", "  gate: # the merge gate",
                              "    name: lint"]) == ["lint"],
          gate_mod.push_jobs(["jobs:", "  gate: # the merge gate", "    name: lint"]))

    # --- round 13: a response cut short is a transport failure, not a crash ----
    # urllib wraps only the request half of the exchange, so a body cut short
    # mid-read raises `http.client.IncompleteRead` - not a `URLError`. The gate
    # documents "a failed read is retried until the wait runs out", so the row
    # must land in the gate's unfinished reads and exit with the wait's status,
    # not surface in main()'s crash wrapper as "the gate failed" and send the
    # operator down the revert-and-re-tag route over a self-healing blip.
    server, api_base = serve(green_api(), handler=RudeHandler)
    try:
        proc = subprocess.run(gate_command(api_base), capture_output=True, text=True,
                              env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                                   "GITHUB_STEP_SUMMARY": str(summary)})
    finally:
        server.shutdown()
        server.server_close()
    check("a response the server hangs up mid-body is a retried transport failure: "
          "the row lands among the gate's unfinished reads and the exit is the "
          "wait's (1), not the crash wrapper's (2)",
          proc.returncode == 1 and "could not be read" in proc.stdout
          and "the gate failed" not in proc.stdout,
          proc.stdout.strip()[-300:])

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
