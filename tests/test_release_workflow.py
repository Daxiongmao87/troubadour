"""The release workflow's dry run builds what a tag would, and a tag publishes
only after CI and Security passed on the commit it points at (#76).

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


def rehearse_publish(release):
    """Run the workflow shell against a disposable ref and a local gh stand-in."""
    import os
    import subprocess
    import tempfile
    import textwrap

    publish = next(block for block in run_blocks(release) if "gh release create" in block)
    notes = next(block for block in run_blocks(release) if "> notes.md" in block)
    for kind, problem in (("commit", ""), ("tag", ""), ("tag", "moved"), ("commit", "moved"),
                          ("tag", "untrusted"), ("tag", "missing"), ("tag", "changed"),
                          ("tag", "draft"), ("tag", "public"), ("tag", "lookup"),
                          ("tag", "extra"), ("tag", "unlisted draft")):
        moved = problem == "moved"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dist").mkdir()
            (root / "scripts").mkdir()
            for name in ("release_state.py", "release_artifacts.py", "release_inventory.py"):
                (root / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
            (root / "dist" / "archive").write_text("fixture")
            import hashlib
            (root / "dist" / "SHA256SUMS").write_text(hashlib.sha256(b"fixture").hexdigest() + "  archive\n")
            (root / "dist" / "release.sigstore.json").write_text("example")
            if problem == "extra":
                (root / "dist" / "unlisted.txt").write_text("fixture")
            stub = root / "gh"
            stub.write_text("""#!/bin/bash
set -eu
echo "$*" >> "$RUNNER_TEMP/calls"
case "$*" in
  "api repos/test/app/git/ref/tags/v1.2.3")
    ref=$TARGET
    if [[ $KIND == tag ]]; then ref=annotation; fi
    jq -n --arg type "$KIND" --arg sha "$ref" '{object: {type:$type,sha:$sha}}' ;;
  "api repos/test/app/git/tags/annotation --jq .object.sha") echo "$TARGET" ;;
  "api repos/test/app/git/tags/annotation") jq -n --arg sha "$TARGET" '{object: {type:"commit",sha:$sha}}' ;;
  "api --paginate repos/test/app/releases --jq "*)
    case "$PROBLEM" in
      draft) echo '{"tag_name":"v1.2.3","draft":true}' ;;
      public) echo '{"tag_name":"v1.2.3","draft":false}' ;;
      lookup) exit 63 ;;
    esac ;;
  "release delete v1.2.3 --yes") test "$PROBLEM" = draft ;;
  "release create v1.2.3 --draft --verify-tag --target $COMMIT "*) test -s notes.md ;;
  "release download v1.2.3 --dir "*)
    mkdir "$5"
    cp dist/* "$5/"
    if [[ $PROBLEM == changed ]]; then
      echo modified > "$5/archive"
      (cd "$5" && sha256sum archive > SHA256SUMS)
    elif [[ $PROBLEM == missing ]]; then rm "$5/release.sigstore.json"
    elif [[ $PROBLEM == "unlisted draft" ]]; then echo unexpected > "$5/extra.txt"; fi ;;
  "attestation verify SHA256SUMS --bundle release.sigstore.json --repo test/app --signer-workflow test/app/.github/workflows/release.yml --source-ref refs/tags/v1.2.3 --source-digest $COMMIT")
    test -s release.sigstore.json && test "$PROBLEM" != untrusted || exit 92 ;;
  "release edit v1.2.3 --draft=false") ;;
  *) exit 91 ;;
esac
""")
            stub.chmod(0o700)
            env = dict(PATH=tmp + os.pathsep + os.defpath, KIND=kind, PROBLEM=problem, RUNNER_TEMP=tmp,
                       GITHUB_REPOSITORY="test/app", GITHUB_REF_NAME="v1.2.3",
                       COMMIT="a" * 40, TARGET=("b" if moved else "a") * 40,
                       NOTES="one\ntwo", GITHUB_STEP_SUMMARY=str(root / "summary"))
            result = subprocess.run(["bash", "-eo", "pipefail", "-c",
                                     textwrap.dedent(notes) + "\n" + textwrap.dedent(publish)],
                                    cwd=tmp, env=env, capture_output=True, text=True, check=False)
            calls = (root / "calls").read_text()
            if moved:
                check(f"moved {kind} refuses before any release operation",
                      result.returncode == 1 and "tag moved" in result.stdout
                      and "release " not in calls, result.stderr)
            elif problem == "draft":
                check("a draft left by a failed attempt is replaced, then published",
                      result.returncode == 0 and calls.endswith("release edit v1.2.3 --draft=false\n")
                      and 0 < calls.find("release delete") < calls.find("release create"), result.stderr)
            elif problem in ("public", "lookup"):
                check(f"{problem} state found after the build leaves every release alone",
                      result.returncode != 0 and "release " not in calls, calls + result.stderr)
            elif problem == "extra":
                check("unlisted build file blocks before any release write",
                      result.returncode != 0 and "release create" not in calls, result.stderr)
            elif problem:
                check(f"{problem} release proof blocks publication",
                      result.returncode != 0 and "release download" in calls and "release edit" not in calls,
                      result.stderr)
            else:
                check(f"{kind} verifies downloads before publishing the gated commit",
                      result.returncode == 0 and calls.endswith("release edit v1.2.3 --draft=false\n")
                      and "attestation verify SHA256SUMS" in calls
                      and (root / "notes.md").read_text() == env["NOTES"] + "\n",
                      result.stderr)


def rehearse_boot_report(boot, release):
    """Run the actual boot and handoff shell, with a disposable smoke shim."""
    import hashlib
    import os
    import subprocess
    import tempfile
    import textwrap

    step = step_bodies(boot)["probe"]
    handoff = next(block for block in run_blocks(release) if 'boot-report/release-boot.txt' in block)
    phases = ("PASS initial: database, web assets, sign-in, session expiry, default policy",
              "PASS restart: database, web assets, sign-in, session expiry, default policy")
    for problem in ("", "failed boot", "missing restart", "changed archive",
                    "tampered report", "wrong commit", "unlisted file", "symlink",
                    "unlisted directory", "symlink asset", "missing listed asset", "duplicate row",
                    "reserved row", "traversal row"):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "scripts" / "release_inventory.py").write_bytes(
                (ROOT / "scripts" / "release_inventory.py").read_bytes())
            bin_dir = root / "bin"
            bin_dir.mkdir()
            git = bin_dir / "git"
            git.write_text('#!/bin/bash\nprintf "exact archive"\n')
            git.chmod(0o700)
            shim = bin_dir / "python"
            shim.write_text("""#!/bin/bash
mkdir -p "$RUNNER_TEMP/venv/bin"
cat > "$RUNNER_TEMP/venv/bin/pip" <<'SH'
#!/bin/sh
exit 0
SH
cat > "$RUNNER_TEMP/venv/bin/python" <<'SH'
#!/bin/bash
test "$PROBLEM" != "failed boot" || exit 13
echo "$INITIAL"
test "$PROBLEM" = "missing restart" || echo "$RESTART"
if [ "$PROBLEM" = "changed archive" ]; then echo changed >> "$3"; fi
SH
chmod +x "$RUNNER_TEMP/venv/bin/"*
""")
            shim.chmod(0o700)
            env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.defpath,
                       RUNNER_TEMP=folder, GITHUB_OUTPUT=str(root / "output"),
                       VERSION="1.2.3", COMMIT="a" * 40, PROBLEM=problem,
                       INITIAL=phases[0], RESTART=phases[1])
            result = subprocess.run(["bash", "-c", textwrap.dedent(step)], cwd=root,
                                    env=env, capture_output=True, text=True, check=False)
            if problem in ("failed boot", "missing restart", "changed archive"):
                check(f"boot evidence refuses {problem}",
                      result.returncode != 0 and not (root / "output").exists(), result.stderr)
                continue
            check(f"boot output exists for {problem or 'success'}",
                  result.returncode == 0 and (root / "output").is_file(), result.stderr)
            if result.returncode:
                continue
            outputs = dict(line.split("=", 1) for line in (root / "output").read_text().splitlines())
            dist = root / "dist"
            dist.mkdir()
            archive = dist / "troubadour-1.2.3.tar.gz"
            archive.write_bytes(b"exact archive")
            (dist / "SHA256SUMS").write_text(
                f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
            report_dir = root / "boot-report"
            report_dir.mkdir()
            report = report_dir / "release-boot.txt"
            report.write_bytes((root / "release-boot.txt").read_bytes())
            if problem == "tampered report":
                report.write_text("changed")
            elif problem == "wrong commit":
                report.write_text(report.read_text().replace("a" * 40, "b" * 40))
                outputs["report-sha256"] = hashlib.sha256(report.read_bytes()).hexdigest()
            elif problem == "unlisted file":
                (dist / "extra.txt").write_text("unexpected")
            elif problem == "unlisted directory":
                (dist / "extra").mkdir()
            elif problem == "symlink asset":
                archive.rename(root / "archive-copy")
                archive.symlink_to(root / "archive-copy")
            elif problem == "missing listed asset":
                with (dist / "SHA256SUMS").open("a") as manifest:
                    manifest.write("a" * 64 + "  missing.txt\n")
            elif problem in ("duplicate row", "reserved row", "traversal row"):
                with (dist / "SHA256SUMS").open("a") as manifest:
                    manifest.write("a" * 64 + "  " + {
                        "duplicate row": archive.name, "reserved row": "release.sigstore.json",
                        "traversal row": "../escape"}[problem] + "\n")
            elif problem == "symlink":
                report.unlink()
                report.symlink_to(root / "release-boot.txt")
            env.update(BOOT_SHA256=outputs["sha256"], REPORT_SHA256=outputs["report-sha256"])
            result = subprocess.run(["bash", "-c", textwrap.dedent(handoff)], cwd=root,
                                    env=env, capture_output=True, text=True, check=False)
            check(f"publisher report handoff {'refuses ' + problem if problem else 'accepts exact report'}",
                  (result.returncode != 0) == bool(problem) and (bool(problem) or
                    (dist / "release-boot.txt").read_bytes() == report.read_bytes()
                    and "release-boot.txt" in (dist / "SHA256SUMS").read_text()), result.stderr)


def rehearse_outcome(release):
    """What the job summary says after each ending."""
    import subprocess
    import tempfile
    import textwrap

    script = textwrap.dedent(next(b for b in run_blocks(release) if 'case' not in b and '"$OUTCOME" = success' in b))
    for outcome, state, want in (("success", "published", "Nothing to do"), ("success", "absent", "Published aaa"),
                                 ("failure", "", "/blob/aaa/docs/release-recovery.md"),
                                 ("cancelled", "draft", "/blob/aaa/docs/release-recovery.md")):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary"
            subprocess.run(["bash", "-eo", "pipefail", "-c", script], check=True, env=dict(
                PATH="/usr/bin:/bin", OUTCOME=outcome, STATE=state, COMMIT="aaa", GITHUB_SERVER_URL="https://x",
                GITHUB_REPOSITORY="test/app", GITHUB_REF_NAME="v1.2.3", GITHUB_STEP_SUMMARY=str(summary)))
            check(f"the summary after {outcome} ({state or 'state unknown'}) says what happened",
                  want in summary.read_text(), summary.read_text())


def rehearse_android_scope(android):
    """Run the workflow's path decision in a repository where only prose changed."""
    import os
    import subprocess
    import tempfile
    import textwrap

    script = textwrap.dedent(next(b for b in run_blocks(android) if 'echo "run=false"' in b))
    with tempfile.TemporaryDirectory() as tmp:
        root, out = Path(tmp), Path(tmp) / "output"
        env = dict(PATH=os.environ["PATH"], HOME=tmp, GIT_CONFIG_NOSYSTEM="1",
                   GITHUB_STEP_SUMMARY=str(root / "summary"), GITHUB_OUTPUT=str(out))
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], cwd=tmp, env=env, check=True)
        for text in ("one", "two"):
            (root / "README.md").write_text(text)
            subprocess.run([*git, "add", "README.md"], cwd=tmp, env=env, check=True)
            subprocess.run([*git, "commit", "-qm", text], cwd=tmp, env=env, check=True)
        before = subprocess.run([*git, "rev-parse", "HEAD^"], cwd=tmp, env=env,
                                capture_output=True, text=True, check=True).stdout.strip()
        for force, want in (("true", "run=true\n"), ("", "run=false\n")):
            out.write_text("")
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp,
                                    env=dict(env, EVENT="push", BEFORE=before, FORCE=force),
                                    capture_output=True, text=True, check=False)
            check("a release walks J13 even when no Android path changed" if force else
                  "control: an ordinary push without Android changes still skips J13",
                  result.returncode == 0 and out.read_text() == want, out.read_text() + result.stderr)


def rehearse_android_verdict(android):
    """Run the workflow's verdict step on a full walk and on one with an edge left out."""
    import json
    import os
    import subprocess
    import tempfile

    step = android.split("- name: Verdicts\n", 1)[1].split("\n\n", 1)[0]
    script = re.search(r"^ +run: (python .+)$", step, re.M).group(1).replace("python", sys.executable, 1)
    wired = "J13_COMPLETE: ${{ inputs.force || github.event_name == 'workflow_dispatch' }}" in step
    check("a release and a run started by hand need every J13 edge", wired)
    edges = json.loads((ROOT / "docs/journeys/J13-android-app.json").read_text())["edges"]
    walked = {e["id"]: ["pass", "seen"] for e in edges}
    partial = dict(walked, **{"J13-E26": ["not-run", "no browser in the emulator image"]})
    for verdicts, force, want, label in (
            (walked, "true", 0, "a release accepts a J13 walk with every edge passed"),
            (partial, "true", 1, "a release refuses a J13 walk with an edge not run on purpose"),
            (partial, "", 0, "control: an ordinary run only reports an edge not run on purpose")):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "j13").mkdir()
            (Path(tmp) / "j13" / "verdicts.json").write_text(json.dumps(verdicts))
            summary = Path(tmp) / "summary"
            env = dict(PATH=os.environ["PATH"], RUNNER_TEMP=tmp, GITHUB_STEP_SUMMARY=str(summary))
            if wired:
                env["J13_COMPLETE"] = force
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT,
                                    env=env, capture_output=True, text=True, check=False)
            check(label, result.returncode == want and ("**Failed:**" in summary.read_text()) == bool(want),
                  result.stdout[:200] + result.stderr)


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


def step_bodies(job: str) -> dict[str, str]:
    """Each step's `run: |` body with comment lines removed, keyed by its `id:`.

    Steps are the six-space `      - ` list items of a job block; the body of a
    step that declares an id is what that step actually executes (review round
    13). A step with no `id:`, or no run body, is not in the mapping.
    """
    bodies = {}
    lines = job.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("      - ")]
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(lines)
        seg = lines[start:end]
        step_id = next((ln.split("id:", 1)[1].strip() for ln in seg
                        if ln.strip().startswith("id:")), None)
        run = next((j for j, ln in enumerate(seg) if ln.strip() == "run: |"), None)
        if step_id is None or run is None:
            continue
        body = []
        for ln in seg[run + 1:]:
            if ln.strip() and len(ln) - len(ln.lstrip()) <= 8:
                break
            body.append(ln)
        bodies[step_id] = "\n".join(ln for ln in body
                                     if not ln.lstrip().startswith("#"))
    return bodies


def push_covers_main(wf_text: str) -> tuple[bool, str]:
    """Whether a workflow's `push:` trigger reports for main, and why if it does not.

    The block reader stops at the next key at the same indent or at column 0, so
    it cannot run past `push:` into a sibling trigger and pick up another event's
    `branches:` (review round 12). A `branches:` key with no parseable inline
    list - the block-sequence spelling `- main`, or any shape this reader cannot
    judge - is refused as unproven rather than read as "unscoped".
    """
    on = re.search(r"^on:\n((?:[ \t].*\n|\n)*)", wf_text, re.MULTILINE)
    if on is None:
        return False, "no `on:` block to read"
    push = re.search(r"^  push:\n(((?:[ \t]{3,}[^\n]*)|([ \t]*\n)|[ \t]*#[^\n]*)*)",
                     on.group(1), re.MULTILINE)
    if push is None:
        return False, "no `push:` trigger"
    block = push.group(1)
    branches = re.search(r"^    branches(-ignore)?: *(.*)$", block, re.MULTILINE)
    if branches is None:
        # No `branches:` key. A bare `push:` runs on every branch, main
        # included - but a sibling filter key (`tags:`, `paths:`) narrows the
        # event to pushes that match that filter, which is not the scope this
        # reader can judge, so it is a refusal, not a pass (review round 13).
        filters = re.findall(r"^    ([A-Za-z0-9_-]+):", block, re.MULTILINE)
        if filters:
            return False, (f"`push:` carries the filter key(s) {filters}, whose scope "
                           "this check does not model; refused as unproven scope")
        return True, ""
    if branches.group(1):
        # `branches-ignore:` is likewise unmodelled: a filter that excludes a
        # branch this reader cannot see is unproven scope, not a pass.
        return False, "`branches-ignore:` is a filter this check does not model; " \
                      "refused as unproven scope (review round 12)"
    inline = re.match(r"\s*\[(.*)\] *$", branches.group(2).rstrip())
    if inline is None:
        # Block sequence (`    branches:\n      - main`) or anything else this
        # reader cannot judge: unproven scope is a refusal, not a pass.
        return False, ("`branches:` is not an inline list this reader can parse; "
                       "write it inline (`branches: [main]`) or teach this check the shape")
    names = [b.strip().strip("'\"") for b in inline.group(1).split(",")]
    if "main" not in names:
        return False, f"`push:` is scoped to {names}, which does not include main"
    return True, ""


def main() -> int:
    text = WORKFLOW.read_text()
    found = jobs(text)
    check("the workflow has a dry run, gate, Android journey, archive boot and publisher",
          sorted(found) == ["android", "archive-boot", "dry-run", "gate", "github-release"], repr(sorted(found)))
    # #504: the Android check on main reports success in seconds when its paths
    # did not change, so a release calls the journey itself on the gated commit.
    caller = found.get("android", "")
    android = (ROOT / ".github" / "workflows" / "android.yml").read_text()
    check("a tag walks the Android journey on the gated commit, read-only and never path-skipped",
          "uses: ./.github/workflows/android.yml" in caller
          and "needs: gate" in caller
          and "if: github.event_name == 'push'" in caller
          and "commit: ${{ needs.gate.outputs.commit }}" in caller
          and "force: true" in caller
          and permissions(caller) == [["contents: read"]])
    check("the Android workflow can be called, checks out that commit and honours force",
          re.search(r"^  workflow_call:\n    inputs:\n", android, re.M) is not None
          and "ref: ${{ inputs.commit }}" in android
          and "FORCE: ${{ inputs.force }}" in android)
    publisher = found.get("github-release", "")
    check("publication needs the Android journey to have succeeded",
          "needs: [gate, archive-boot, android]" in publisher
          and "needs.android.result == 'success'" in publisher)
    rehearse_android_scope(android)
    rehearse_android_verdict(android)
    boot = found.get("archive-boot", "")
    dry, gate, release = (found.get("dry-run", ""), found.get("gate", ""),
                          found.get("github-release", ""))

    check("no permission is granted to the workflow as a whole",
          re.search(r"^permissions: \{\}$", text, re.MULTILINE) is not None)
    check("the dry run only reads: its one permission is contents: read",
          permissions(dry) == [["contents: read"]], repr(permissions(dry)))
    # No other job may publish or request a signing identity.
    signing = ["contents: write", "id-token: write", "attestations: write", "packages: write"]
    granted = {entry.split(":")[0].strip()
               for job in found.values() for grants in permissions(job) for entry in grants}
    check("only the release and signing permissions are available",
          granted == {"contents", "actions", "checks", "id-token", "attestations", "packages"}, repr(sorted(granted)))
    writes = [(job_name, entry) for job_name, job in found.items()
              for grants in permissions(job) for entry in grants if entry.endswith(": write")]
    check("only the gated publisher can sign and publish",
          writes == [("github-release", grant) for grant in signing], repr(writes))
    check("the publisher signs exactly the manifest and attaches the bundle before creating the release",
          release.count("uses: actions/attest@") == 1
          and re.search(r"uses: actions/attest@[a-f0-9]{40} .*?subject-path: dist/SHA256SUMS", release, re.DOTALL)
          and "steps.manifest.outputs.bundle-path" in release
          and release.index("uses: ./.github/actions/release-build") < release.index("uses: actions/attest@")
          < release.index('cp "$BUNDLE" dist/release.sigstore.json') < release.index("gh release create"))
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
    # The by-hand and release-path triggers leave the archive unbooted between
    # release-path changes; the weekly schedule is the standing coverage, and
    # the dry run's own `if:` is what lets it run outside pull_request.
    check("the dry run also runs on a weekly schedule, booting the default branch archive",
          re.search(r"^  schedule:\n    - cron: \"[0-9*/,-]+ [0-9*/,-]+ \* \* [0-9*/,-]+\"\n",
                    text, re.M) is not None
          and "if: github.event_name != 'push'" in dry)
    gate_executed = "\n".join(
        "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))
        for block in run_blocks(gate))
    check("the tag release still checks main, CI and the checksums GitHub holds",
          "git merge-base --is-ancestor" in gate_executed and "scripts/release_ci_gate.py" in gate_executed
          and "gh release download" in release and "--draft --verify-tag" in release)
    # Round 13: the tag is a mutable ref. The gate audits one SHA (steps.main),
    # but `gh release create "$GITHUB_REF_NAME"` resolved the name again at
    # publication time, and a force-push during the gate's wait (up to an hour)
    # or after it returned would hand the release - notes, artifacts and all -
    # to a commit no one audited. The publish step now re-reads the tag's remote
    # target, dereferences an annotated tag, requires it to equal the gated
    # commit, and pins the release to that SHA; the checkout is pinned too.
    rehearse_publish(release)
    check("publish explicitly requires a successful gate", "needs.gate.result == 'success'" in release)
    # #508: a second run must not push an image, sign or create anything for a
    # release that is already public and intact.
    steps = re.split(r"^      - ", release, flags=re.M)[1:]
    reader = next((i for i, s in enumerate(steps) if "id: existing\n" in s), len(steps))
    after = [s for s in steps[reader + 1:] if "if: always()" not in s]
    check("the release state is read before the build, the registry push and signing",
          reader < len(steps) and "python3 scripts/release_state.py\n" in steps[reader]
          and not any(word in s for s in steps[:reader] for word in ("release-build", "release_desktop", "attest@", "gh ")))
    check("an intact public release skips every later step",
          len(after) == 10 and all("        if: steps.existing.outputs.state != 'published'\n" in s for s in after),
          repr([s.splitlines()[0] for s in after]))
    check("only gated release builds a project APK and covers it before attestation",
          "PROJECT_KEY" not in dry + gate and "build_project_apk.sh" not in dry + gate
          and release.index("scripts/build_project_apk.sh") < release.index("apksigner sign")
          < release.index('scripts/release_apk.py "$VERSION" "$RUNNER_TEMP/$apk" "$CERT_SHA256"')
          < release.index('cp "$RUNNER_TEMP/$apk" "dist/$apk"')
          < release.index('sha256sum "$apk" >> SHA256SUMS')
          < release.index("scripts/release_desktop.py publish") < release.index("uses: actions/attest@"))
    rehearse_outcome(release)
    checkouts = re.findall(r"^      - uses: actions/checkout@.*(?:\n        .*)*", text, re.M)
    check("every checkout drops its credentials", bool(checkouts) and
          all("persist-credentials: false" in step for step in checkouts))
    release_executed = "\n".join(
        "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))
        for block in run_blocks(release))
    check("the publish step re-reads the tag's remote target and refuses a moved tag",
          'gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$GITHUB_REF_NAME"' in release_executed
          and "git/tags/$tagged" in release_executed
          and 'test "$tagged" = "$COMMIT"' in release_executed,
          release_executed[-400:])
    check("and pins the publication to the gated commit, not to the tag name",
          '--target "$COMMIT"' in release_executed
          and "ref: ${{ needs.gate.outputs.commit }}" in release)
    # Round 13: the notes value comes from CHANGELOG.md, so a fixed heredoc
    # delimiter could occur inside it - GitHub's guidance is a delimiter that
    # cannot appear on a line of the value, i.e. a runtime-unique one.
    check("the notes output uses a runtime-unique delimiter, not a fixed one",
          "notes<<$delim" in gate_executed and 'echo "$delim"' in gate_executed
          and "notes<<GATE_NOTES" not in text
          and "/dev/urandom" in gate_executed)
    # Round 13: the verdict reaches the publish job only through the gate's
    # declared outputs, and a renamed step id, a renamed output key or a
    # dropped `id:` resolves to an empty string here rather than failing the
    # workflow parse - so nothing would go red until the next tag refused
    # (review round 13). Pinned in the suite's own idiom: every declared
    # output names a step this job declares, that step's executed body writes
    # the key, and the publish job reads back exactly the declared keys.
    outputs_block = re.search(r"^    outputs:\n((?:      [^\n]*\n)*)", gate, re.MULTILINE)
    declared, bad_lines = {}, []
    for ln in (outputs_block.group(1).splitlines() if outputs_block else []):
        m = re.match(r"^      ([A-Za-z0-9_-]+): "
                     r"\$\{\{ steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+) \}\}$", ln)
        if m is None:
            bad_lines.append(ln)
        else:
            declared[m.group(1)] = (m.group(2), m.group(3))
    step_ids = set(re.findall(r"^        id: ([A-Za-z0-9_-]+)$", gate, re.MULTILINE))
    bodies = step_bodies(gate)
    local_refs = set(re.findall(r"steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)", gate))
    check("gate step references resolve to outputs the named step writes",
          ("main", "commit") in local_refs and all(
              step in step_ids and step in bodies and
              any(f'echo "{key}{sep}' in bodies[step] for sep in ("=", "<<"))
              for step, key in local_refs), sorted(local_refs))
    problems = [f"output line is not a steps reference: {ln.strip()}"
                for ln in bad_lines]
    problems += [f"`{key}`: step `{step}` is not an `id:` this job declares"
                 for key, (step, _) in declared.items() if step not in step_ids]
    problems += [f"`{key}`: step `{step}` has no run body here"
                 for key, (step, _) in declared.items()
                 if step in step_ids and step not in bodies]
    problems += [f"`{key}`: `{step}` never writes `{out}` to $GITHUB_OUTPUT"
                 for key, (step, out) in declared.items()
                 if step in bodies
                 and f'echo "{out}=' not in bodies[step]
                 and f'echo "{out}<<' not in bodies[step]]
    check("every output the gate job declares names a step that declares an id "
          "and an executed body that writes the key",
          outputs_block is not None and declared and not problems,
          problems or f"{sorted(declared)}")
    refs = set(re.findall(r"needs\.gate\.outputs\.([A-Za-z0-9_-]+)", release))
    check("and the publish job reads back exactly the keys the gate declares - "
          "no renamed key resolving to an empty string at the next tag",
          refs == set(declared), f"read back {sorted(refs)}, declared {sorted(declared)}")

    # The gate (#76): what it may read, when it runs, and what it must not do.
    # The gate and the publish are separate jobs, so the credential that leaves
    # the runner on the gate's outbound request is read-only even if the API root
    # is misconfigured or substituted (review round 12).
    check("the gate job holds exactly the two reads it needs plus its checkout",
          permissions(gate) == [["contents: read", "actions: read", "checks: read"]],
          repr(permissions(gate)))
    check("the publish job holds only the grants for signing and publication",
          permissions(release) == [signing], repr(permissions(release)))
    check("the publish job needs the gate job, so nothing is built or published "
          "before the gate has run",
          re.search(r"^    needs: \[gate, archive-boot, android\]$", gate + release, re.MULTILINE) is not None
          and "needs: [gate, archive-boot, android]" in release, "needs: gate wires the order across jobs")
    check("the workflows that must be green are named once, in the environment",
          re.search(r"^  REQUIRED_WORKFLOWS: CI,Security$", text, re.MULTILINE) is not None)
    # The old shape of this check compared step *indices* that were never
    # compared - the only ordering fact Actions has is `needs:` - so it now
    # proves the split it was written for instead: the gate job runs the gate
    # and holds no build or publish step of its own, and the publish job is
    # the only one that builds, wired to the gate across the job boundary
    # (review round 13).
    check("the gate job runs the gate and builds or publishes nothing itself",
          "python3 scripts/release_ci_gate.py" in gate_executed
          and "release-build" not in gate and "gh release" not in gate,
          "a build or publish step in the gate job would run before the audit")
    check("and the tag publisher waits on the gate and archive boot "
          "across the job boundary - `needs:` is the only order Actions has",
          release.count("uses: ./.github/actions/release-build") == 1
          and "needs: [gate, archive-boot, android]" in release and "needs: gate" not in gate,
          "the dry run builds too, on its own pull-request path")
    check("the gate is asked about the tagged commit, not about the branch head",
          '--sha "$COMMIT"' in gate_executed and "--sha HEAD" not in text
          and "$GITHUB_SHA" not in text, "--sha" in gate_executed)
    check("the known-failures file it honours is the tagged commit's own copy",
          "github.workspace }}/.github/release-known-failures.json" in gate)
    # The gate reads GITHUB_TOKEN, then GH_TOKEN (scripts/release_ci_gate.py, main()).
    # The step hands it `GITHUB_TOKEN`; a third name, or a dropped env block while
    # someone tidies the step, leaves the gate reading unauthenticated - still 200
    # for a public repo, against the 60/h per-IP budget instead of the 1000/h
    # per-repository one, and a 404 refusal on a private one, pointing the release
    # operator at the wrong thing.
    gate_src = (ROOT / "scripts" / "release_ci_gate.py").read_text()
    check("the gate step passes the runner token under the name the gate reads",
          "GITHUB_TOKEN: ${{ github.token }}" in gate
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
    # The guard asserts on a command the reintroduced path must contain, not on
    # the spelling of one it happens not to have: `grep -qxF` was never the
    # command this replaced (`grep -qF` was), so a grep-based reader could come
    # back green while the check's name promised otherwise. Reading a workflow
    # file out of git - `git show` - is what the duplicate had to do, and it is
    # not in the dry run's executed scripts (review round 13).
    check("and resolves each name through the gate's own lookup, not a shell grep "
          "or `git show` with its own quoting and extension rules (one parser in "
          "the repository)",
          "grep -qxF" not in dry_executed and "git show" not in dry_executed,
          "the grep this replaced matched only an unquoted `name:` in a `.yml` file")
    check("the dry run's summary line prints the required names in prose form, so "
          "the machine format `CI,Security` does not render as one workflow",
          "${REQUIRED_WORKFLOWS//,/, }" in dry_executed,
          "the env value stays authoritative for --workflows; only the sentence "
          "changes (review round 9)")
    check("the gate is asked about exactly the workflows the workflow names, by flag",
          '--workflows "$REQUIRED_WORKFLOWS"' in gate_executed
          and '--known-failures "$KNOWN_FAILURES"' in gate_executed, "the env value is authoritative")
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
        # for every push except the one a tag commit lands on (review round 10).
        # The trigger's own scope is what is asserted, and every shape this reader
        # cannot prove is refused rather than passed (review round 12): a
        # `branches:` key without a parseable inline list - the block-sequence
        # spelling, or a `branches-ignore:` sibling - is unproven scope, not
        # "unscoped, therefore covers main".
        wf_text = Path(found[0]).read_text() if found is not None else ""
        check(f"{name} permits missing-run recovery by dispatch",
              bool(re.search(r"^  workflow_dispatch:", wf_text, re.M)))
        scoped, why = push_covers_main(wf_text)
        check(f"and `{name}`'s `push:` trigger covers main, which is what a tag commit gets",
              scoped, why or (found[0] if found else "not found"))

    # The push-scope reader is fail-closed on the shapes it cannot judge, and the
    # block-sequence spelling is exactly the case the old reader passed by
    # reading `branches is None` as "unscoped" (review round 12).
    for label, sample, want in [
            ("inline main", "on:\n  push:\n    branches: [main]\n", True),
            ("inline other", "on:\n  push:\n    branches: [release]\n", False),
            ("bare push", "on:\n  push:\n", True),
            ("push filtered by tags only", "on:\n  push:\n    tags: ['v*']\n", False),
            ("push filtered by paths only", "on:\n  push:\n    paths: ['docs/**']\n", False),
            ("block sequence", "on:\n  push:\n    branches:\n      - main\n", False),
            ("branches-ignore", "on:\n  push:\n    branches-ignore: [main]\n", False),
            ("sibling trigger not borrowed",
             "on:\n  pull_request:\n    branches: [release]\n  push:\n",
             True),
            ("no push trigger", "on:\n  pull_request:\n", False)]:
        got, why = push_covers_main(sample)
        check(f"the push-scope reader refuses or passes `{label}` as designed",
              got is want, why)
    # A folded or block-scalar job `if:` in a required workflow is a shape the
    # gate's one-line reader cannot judge, and `push_job_problems` refuses it at
    # release time; pinning it here moves the catch to the pull request that
    # introduces it (review round 12).
    import release_gate_jobs
    for path in (ROOT / ".github" / "workflows" / "ci.yml",
                 ROOT / ".github" / "workflows" / "security.yml"):
        bad = [ln.strip() for ln in path.read_text().splitlines()
               if re.match(r"^    if:\s*[>|]", ln)]
        check(f"{path.name} keeps every job-level `if:` a single line the gate can read",
              not bad, bad)
        # Same fail-closed rule, one step earlier (review round 13): a job `if:`
        # comparing github.event_name against an event other than push or
        # pull_request is one this reader judges the wrong way round, so the
        # shape dies here - on the pull request that introduces it - instead of
        # refusing every later tag.
        problems = release_gate_jobs.push_job_problems(path.read_text().splitlines())
        check(f"{path.name} declares no job `if:` this reader judges wrongly",
              not problems, problems)

    action = ACTION.read_text()
    check("the shared action builds with release_artifacts.py and verifies the sums and archive",
          "scripts/release_artifacts.py dist" in action and "sha256sum -c SHA256SUMS" in action
          and "git archive --format=tar.gz" in action)
    smoke = 'scripts/release_smoke.py'
    check("the verified archive runs in the read-only dry run before upload",
          smoke in dry and smoke not in release and smoke not in action
          and dry.index("uses: ./.github/actions/release-build") < dry.index(smoke)
          < dry.index("uses: actions/upload-artifact"))
    boot_script = step_bodies(boot).get("probe", "")
    check("tag archive boots on the gated commit with read-only access",
          permissions(boot) == [["contents: read"]] and "needs: gate" in boot
          and "ref: ${{ needs.gate.outputs.commit }}" in boot
          and "sha256: ${{ steps.probe.outputs.sha256 }}" in boot
          and "if:" not in boot and "set -euo pipefail" in boot_script
          and 'git archive --format=tar.gz --prefix="troubadour-$VERSION/" "$COMMIT"' in boot_script
          and '"$RUNNER_TEMP/venv/bin/python" -I scripts/release_smoke.py "$archive"' in boot_script
          and 'echo "sha256=$digest" >> "$GITHUB_OUTPUT"' in boot_script)
    compare = 'echo "$BOOT_SHA256  dist/troubadour-$VERSION.tar.gz" | sha256sum -c -'
    check("tag publication requires the booted bytes before any registry push or signing",
          "needs.archive-boot.result == 'success'" in release
          and "BOOT_SHA256: ${{ needs.archive-boot.outputs.sha256 }}" in release
          and compare in release_executed
          and release.index("uses: ./.github/actions/release-build") < release.index(compare)
          < release.index("scripts/release_desktop.py publish") < release.index("uses: actions/attest@"))
    check("boot report uses exact same-run artifact id and its digest before publishing",
          "report-id: ${{ steps.report.outputs.artifact-id }}" in boot
          and "artifact-ids: ${{ needs.archive-boot.outputs.report-id }}" in release
          and "digest-mismatch: error" in release
          and "REPORT_SHA256: ${{ needs.archive-boot.outputs.report-sha256 }}" in release
          and "sha256sum release-boot.txt >> SHA256SUMS" in release
          and release.index("sha256sum release-boot.txt") < release.index("scripts/release_desktop.py publish"))
    rehearse_boot_report(boot, release)
    smoke_text = (ROOT / smoke).read_text()
    check("the boot check keeps its password in the phase env and bounds each phase",
          "TROUBADOUR_SMOKE_PASSWORD" in smoke_text and "smoke-password" not in smoke_text
          and "timeout=PHASE_TIMEOUT_S" in smoke_text)
    check("the shared action builds the desktop image without registry login",
          "scripts/release_desktop.py build" in action and "docker login" not in action)
    check("the gated publisher logs in and publishes desktop before signing the manifest",
          'test "$tagged" = "$COMMIT"' in release_executed
          and release_executed.index('test "$tagged" = "$COMMIT"')
          < release_executed.index("docker login")
          < release_executed.index("scripts/release_desktop.py publish")
          and release.index("scripts/release_desktop.py publish") < release.index("uses: actions/attest@"))
    scripts = run_blocks(action) + run_blocks(text)
    check("no run script interpolates an expression; values arrive through the environment",
          scripts and not any("${{" in block for block in scripts), f"{len(scripts)} scripts")

    # A boot check that only ever passes on a good archive is wiring, not a
    # contract: run it against an archive built from this checkout with the
    # packaged entry page removed and require it to fail on the named check.
    import shutil
    import subprocess
    import tarfile
    import tempfile
    with tempfile.TemporaryDirectory(prefix="smoke-neg-") as folder:
        tmp = Path(folder)
        staged = tmp / "troubadour-0.0.0"
        staged.mkdir()
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"],
                                check=True, capture_output=True).stdout.split(b"\0")
        for rel in listed:
            if not rel:
                continue
            src = ROOT / rel.decode()
            if not src.is_file():
                continue
            dest = staged / rel.decode()
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        shutil.copy2(ROOT / smoke, staged / smoke)
        (staged / "web" / "index.html").unlink()
        archive = tmp / "troubadour-0.0.0.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(staged, arcname="troubadour-0.0.0")
        proc = subprocess.run([sys.executable, "-I", str(ROOT / smoke), str(archive)],
                              cwd=ROOT, capture_output=True, text=True, timeout=240)
    check("the boot check fails an archive that is missing the packaged entry page",
          proc.returncode != 0 and "packaged web entry point missing" in proc.stderr,
          f"rc={proc.returncode} {proc.stderr[-160:]}")

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
