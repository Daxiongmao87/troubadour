"""The release workflow's dry run builds what a tag would, and a tag publishes
only after CI and Security passed on the commit it points at (troubadour-ops#7, #76).

Reads .github/workflows/release.yml as text (CI has no YAML parser installed),
so it checks the few properties that matter, not the whole file: what the tag
release is allowed to touch, that it asks the gate script about the tagged
commit before it builds anything, that the gate's escape hatch is checked on the
pull request that would change it, and that nothing anywhere continues after an
error. The gate's own behaviour is tests/test_release_ci_gate.py.
Standard library only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
ACTION = ROOT / ".github" / "actions" / "release-build" / "action.yml"
RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


def jobs(text: str) -> dict[str, str]:
    """Each job's block, keyed by its id (two-space indented under `jobs:`)."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body, flags=re.MULTILINE)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def permissions(job: str) -> list[list[str]]:
    """Each `permissions:` map in a job block, as its entries ("contents: read")."""
    found, lines = [], job.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != "permissions:":
            continue
        indent = len(line) - len(line.lstrip())
        entries = []
        for nxt in lines[i + 1:]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            entry = nxt.split("#", 1)[0].strip()
            if entry:
                entries.append(entry)
        found.append(entries)
    return found


def run_blocks(text: str) -> list[str]:
    """The body of every `run: |` script: the lines indented deeper than `run:`."""
    blocks, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != "run: |":
            continue
        indent = len(line) - len(line.lstrip())
        body = []
        for nxt in lines[i + 1:]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            body.append(nxt)
        blocks.append("\n".join(body))
    return blocks


def main() -> int:
    text = WORKFLOW.read_text()
    found = jobs(text)
    check("the workflow has a dry run and a tag release job",
          sorted(found) == ["dry-run", "github-release"], repr(sorted(found)))
    dry, release = found.get("dry-run", ""), found.get("github-release", "")

    check("no permission is granted to the workflow as a whole",
          re.search(r"^permissions: \{\}$", text, re.MULTILINE) is not None)
    check("the dry run only reads: its one permission is contents: read",
          permissions(dry) == [["contents: read"]], repr(permissions(dry)))
    # A grant list is only a cap if an unexpected key is noticed: `id-token: write` would
    # be as well-formed as the rest and would let a job mint an attestation identity.
    granted = {entry.split(":")[0].strip()
               for job in (dry, release) for entry in sum(permissions(job), [])}
    check("no job asks for a permission key outside the three this workflow needs",
          granted <= {"contents", "actions", "checks"}, repr(sorted(granted)))
    # The rule the name states, checked over every grant in the file rather than
    # re-asserting the dry run's own list (which the check above already pins
    # exactly): the only write in this workflow is the one that publishes.
    writes = [(job_name, entry) for job_name, job in found.items()
              for entry in sum(permissions(job), []) if entry.endswith(": write")]
    check("nothing is granted write access except publishing",
          writes == [("github-release", "contents: write")], repr(writes))
    check("the dry run never runs on a tag push and the release only does",
          "if: github.event_name != 'push'" in dry
          and "if: github.event_name == 'push'" in release)
    check("the dry run publishes nothing",
          "gh release" not in dry and "GH_TOKEN" not in dry and "gh api" not in dry)
    check("both jobs build and verify through the same action",
          dry.count("uses: ./.github/actions/release-build") == 1
          and release.count("uses: ./.github/actions/release-build") == 1)
    check("the dry run runs on pull requests that change the release path, and by hand",
          all(p in text for p in ("  pull_request:\n    paths:\n",
                                  "      - .github/workflows/release.yml\n",
                                  "      - .github/actions/release-build/**\n",
                                  "      - scripts/release_artifacts.py\n",
                                  "  workflow_dispatch:\n")))
    check("the tag release still checks main, CI and the checksums GitHub holds",
          "git merge-base --is-ancestor" in release and "scripts/release_ci_gate.py" in release
          and "gh release download" in release and "--draft --verify-tag" in release)

    # The gate (#76): what it may read, when it runs, and what it must not do.
    check("the token gets exactly the two reads the gate needs, plus what publishing needs",
          sorted(permissions(release)[0]) == sorted(["contents: write", "actions: read",
                                                    "checks: read"]), repr(permissions(release)))
    check("the workflows that must be green are named once, in the environment",
          re.search(r"^  REQUIRED_WORKFLOWS: CI,Security$", text, re.MULTILINE) is not None)
    gate_steps = [i for i, line in enumerate(release.splitlines())
                  if line.strip().startswith("python3 scripts/release_ci_gate.py")]
    build_steps = [i for i, line in enumerate(release.splitlines())
                   if "uses: ./.github/actions/release-build" in line]
    check("the gate runs before anything is built or published",
          len(gate_steps) == 1 and len(build_steps) == 1 and gate_steps[0] < build_steps[0],
          (gate_steps, build_steps))
    check("the gate is asked about the tagged commit, not about the branch head",
          '--sha "$COMMIT"' in release and "--sha HEAD" not in release
          and "$GITHUB_SHA" not in release, "--sha" in release)
    check("the known-failures file it honours is the tagged commit's own copy",
          "github.workspace }}/.github/release-known-failures.json" in release)
    # The gate reads GITHUB_TOKEN, then GH_TOKEN (scripts/release_ci_gate.py, main()).
    # The step hands it `GITHUB_TOKEN`; a third name, or a dropped env block while
    # someone tidies the step, leaves the gate reading unauthenticated - still 200
    # for a public repo, against the 60/h per-IP budget instead of the 1000/h
    # per-repository one, and a 404 refusal on a private one, pointing the release
    # operator at the wrong thing.
    gate_src = (ROOT / "scripts" / "release_ci_gate.py").read_text()
    check("the gate step passes the runner token under the name the gate reads",
          "GITHUB_TOKEN: ${{ github.token }}" in release
          and 'os.environ.get("GITHUB_TOKEN")' in gate_src,
          "the names on both sides must agree, or the gate reads unauthenticated")
    # The rule is over the release *path*, and the tag job's build and
    # verification happen inside the composite action five lines below: a
    # `continue-on-error: true` on one of its steps would publish a broken
    # artifact while this check stayed green (review round 8).
    check("nothing in the release path continues after a failed step",
          "continue-on-error" not in text and "continue-on-error" not in ACTION.read_text())
    # The dry run's own words are not the guarantee: a bash comment names
    # `--lint-required` exactly as a step does, and a check that greps the job
    # text is satisfied by prose - the call it pins was removed once while the
    # comment, CONTRIBUTING and these assertions all survived it (review round
    # 9). These read the executed script - the `run: |` bodies - with comment
    # lines removed, so only a command the runner actually executes can make
    # them pass.
    dry_executed = "\n".join(
        "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))
        for block in run_blocks(dry))
    check("the dry run executes the required-names lint and the known-failures lint, "
          "not merely mentions them",
          "--lint-required" in dry_executed
          and "--lint-known-failures .github/release-known-failures.json" in dry_executed)
    check("the dry run reads the required names from the gate rather than splitting them itself",
          '--workflows "$REQUIRED_WORKFLOWS"' in dry_executed
          and "tr ',' ' '" not in dry_executed
          and "required.txt" not in dry_executed,
          "one parser for a name, in scripts/release_ci_gate.py; the call it "
          "used to duplicate (--list-required > required.txt) wrote a file "
          "nothing read and is gone")
    check("and resolves each name through the gate's own lookup, not a shell grep that "
          "had its own quoting and extension rules (one parser in the repository)",
          "grep -qxF" not in dry_executed,
          "the grep this replaced matched only an unquoted `name:` in a `.yml` file")
    check("the dry run's summary line prints the required names in prose form, so "
          "the machine format `CI,Security` does not render as one workflow",
          "${REQUIRED_WORKFLOWS//,/, }" in dry_executed,
          "the env value stays authoritative for --workflows; only the sentence "
          "changes (review round 9)")
    check("the gate is asked about exactly the workflows the workflow names, by flag",
          '--workflows "$REQUIRED_WORKFLOWS"' in release
          and '--known-failures "$KNOWN_FAILURES"' in release, "the env value is authoritative")
    check("a change to the gate or the accepted-failures list runs the dry run",
          all(p in text for p in ("      - scripts/release_ci_gate.py\n",
                                  "      - .github/release-known-failures.json\n")))
    # The gate is two modules and one test harness; a third file added to any of
    # them that the dry run does not watch would be edited without it ever running.
    gate_files = sorted(str(f.relative_to(ROOT)) for f in ROOT.glob("scripts/release_*.py"))
    check("every module of the gate is on the dry run's path list, not just one of them",
          gate_files and all(f"      - {f}\n" in text for f in gate_files), str(gate_files))

    # The names REQUIRED_WORKFLOWS asks for must be workflows this repository
    # defines. The dry run checks that, but only on the pull-request path filter,
    # and it is not a required status check - so a rename would merge green and be
    # first noticed when a tag refuses. Checked here, where the rename happens.
    sys.path.insert(0, str(ROOT / "scripts"))
    import release_ci_gate  # noqa: E402
    required = re.search(r"^  REQUIRED_WORKFLOWS: (.+)$", text, re.MULTILINE).group(1)
    # The gate's own lookup, not a second workflow-name parser: it strips the
    # quotes the API does not echo and accepts `.yaml`, so a rename test cannot
    # fail a name the gate accepts (review round 8).
    workflows_dir = str(ROOT / ".github" / "workflows")
    for name in release_ci_gate.parse_workflows(required):
        found = release_ci_gate._workflow_file(workflows_dir, name)
        check(f"the required workflow `{name}` is one this repository defines",
              found is not None, name)
        # The key alone proves nothing: `push:` with `branches: [release]` reports
        # for every push except the one a tag commit lands on (review round 10,
        # comment-4884749021). The trigger's own scope is what is asserted: a push
        # with no `branches:` filter runs on every branch, main included.
        wf_text = Path(found[0]).read_text() if found is not None else ""
        on_block = re.search(r"^on:\n((?:[ \t].*\n|\n)*)", wf_text, re.MULTILINE)
        push_block = (re.search(r"^  push:\n((?:[ \t]+.*\n|\n)*)", on_block.group(1),
                                re.MULTILINE) if on_block else None)
        branches = (re.search(r"^    branches: \[(.*)\]", push_block.group(1), re.MULTILINE)
                    if push_block else None)
        scoped = (push_block is not None and (
            branches is None
            or "main" in [b.strip().strip("'\"") for b in branches.group(1).split(",")]))
        check(f"and `{name}`'s `push:` trigger covers main, which is what a tag commit gets",
              scoped, f"{found[0] if found else 'not found'}: no push trigger scoped to main")

    action = ACTION.read_text()
    check("the shared action builds with release_artifacts.py and verifies the sums and archive",
          "scripts/release_artifacts.py dist" in action and "sha256sum -c SHA256SUMS" in action
          and "git archive --format=tar.gz" in action)
    scripts = run_blocks(action) + run_blocks(text)
    check("no run script interpolates an expression; values arrive through the environment",
          scripts and not any("${{" in block for block in scripts), f"{len(scripts)} scripts")

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
