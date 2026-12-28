"""The release CI coverage document matches the checked-in workflows and ruleset."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
DOC = ROOT / "docs" / "release-ci-coverage.md"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), str(detail)[:400]))


def between(text: str, start: str, end: str) -> list[str]:
    body = text.split(start, 1)[1].split(end, 1)[0]
    return [re.sub(r"^-\s+`|`$", "", line)
            for line in body.splitlines() if line.startswith("- ")]


def main() -> int:
    doc = DOC.read_text(encoding="utf-8")
    audit = (ROOT / "docs" / "ci-review-audit.md").read_text(encoding="utf-8")
    ruleset = json.loads((ROOT / ".github" / "rulesets" / "main.json").read_text(encoding="utf-8"))
    contexts = [c["context"] for r in ruleset["rules"] if r["type"] == "required_status_checks"
                for c in r["parameters"]["required_status_checks"]]
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    android = (WORKFLOWS / "android.yml").read_text(encoding="utf-8")
    codeql = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    openui = (WORKFLOWS / "openui.yml").read_text(encoding="utf-8")

    check("coverage doc is linked from the CI audit", "release-ci-coverage.md" in audit)
    check("doc declares the exact ruleset contexts",
          between(doc, "<!-- ruleset-contexts:start -->", "<!-- ruleset-contexts:end -->") == contexts,
          "doc must list the ruleset contexts in order")
    env = re.search(r"^\s*REQUIRED_WORKFLOWS:\s*(.+)$", release, re.M)
    required = [p.strip() for p in env.group(1).split(",")] if env else []
    check("release workflow requires CI and Security",
          required == ["CI", "Security"] and "REQUIRED_WORKFLOWS: CI,Security" in doc, required)
    check("CodeQL and OpenUI are not release-gate workflows",
          "CodeQL" not in required and "OpenUI" not in required
          and "not in `REQUIRED_WORKFLOWS`" in doc)
    check("tag release forces the Android journey",
          "uses: ./.github/workflows/android.yml" in release and "force: true" in release
          and "Android journey on the tagged commit" in release
          and "`Android journey on the tagged commit`" in doc)

    # Docker viewer build scope in CI.
    fast, browser = ci.split("\n  tests-browser:", 1)
    fast_setup = fast.split("\n  tests-fast:", 1)[1].split("python tests/run_all.py --fast", 1)[0]
    check("CI installs FFmpeg and FFprobe before the fast media tests",
          "sudo apt-get install -y --no-install-recommends ffmpeg" in fast_setup
          and all(name in doc for name in ("FFprobe", "test_audio_inspect.py", "test_media_validation.py")))
    check("CI builds a disposable desktop for the VNC check in the fast job",
          fast.count("docker build") == 1
          and 'docker build --iidfile "$RUNNER_TEMP/desktop.id" -f scripts/Dockerfile.sandbox scripts/' in fast
          and 'TB_TEST_DESKTOP_IMAGE=$(cat "$RUNNER_TEMP/desktop.id")' in fast
          and 'TB_TEST_MISSING_DESKTOP: "1"' in browser
          and all(key in doc for key in ("TB_TEST_DESKTOP_IMAGE", "TB_TEST_MISSING_DESKTOP")))
    # the browser job alone: later jobs (the sandbox image build) are not it
    check("the only browser Docker build is the PR viewer comparison",
          browser.split("\n  desktop:", 1)[0].count("docker build") == 1
          and "docker build -t viewer-test -f scripts/Dockerfile.sandbox scripts/" in ci
          and "if: github.event_name == 'pull_request'" in ci
          and "git show HEAD^1:web/sandbox.js" in ci)
    check("doc records the viewer Docker scope",
          all(token in doc for token in ("viewer-test", "`scripts/Dockerfile.sandbox`",
                                         "only on `pull_request`", "`web/sandbox.js`",
                                         "do not run on `push` or tag runs")))
    check("Android workflow has workflow_call with force and Docker build",
          "workflow_call:" in android and "force:" in android and "docker build" in android)
    check("doc records Android forced release walk and path skip",
          "`force: true`" in doc and "always walks" in doc
          and "without building or booting" in doc)

    # OpenUI exact path filters.
    trigger = openui.split("on:\n", 1)[1].split("permissions:", 1)[0]
    ui_paths = re.findall(r"^\s+- (\S+)$", trigger, re.M)
    check("doc declares exact OpenUI workflow paths",
          between(doc, "<!-- openui-paths:start -->", "<!-- openui-paths:end -->")
          == sorted(set(ui_paths), key=ui_paths.index),
          ui_paths)
    check("OpenUI runs locked parser tests", "npm test" in openui)

    # CodeQL conditions and matrix match the doc.
    check("CodeQL skips private repositories and scans both languages",
          "!github.event.repository.private" in codeql
          and "language: [python, javascript-typescript]" in codeql
          and "build-mode: none" in codeql
          and "`!github.event.repository.private`" in doc
          and "`python` and `javascript-typescript`" in doc)
    check("doc records the live ruleset gap and owner action",
          "0 approving reviews" in doc and "#502" in doc
          and "found only\n`CI no new failures` and `Android emulator journey (J13)`" in doc)
    check("doc records OpenUI non-gating rationale",
          "path-filtered" in doc and "absent on commits" in doc and "#507" in doc)
    check("doc records residual gaps and only public tracking issues",
          "Accepted residual gaps" in doc and "#507" in doc
          and all(token not in doc for token in
                  ("#21", "#55", "#62", "#65", "#531", "#532", "r53/")))

    failed = 0
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}"
              + ("" if ok else f": {detail}"))
        failed += not ok
    print(f"TOTAL {len(results)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
