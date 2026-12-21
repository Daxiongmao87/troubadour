# Release CI coverage: Docker, CodeQL and OpenUI

This is the policy reference for what the release gate actually requires from
Docker, CodeQL and OpenUI. It is checked against the workflow files and
`.github/rulesets/main.json` by `tests/test_release_ci_coverage.py` so the text
cannot drift from the checked-in policy. Reconciling the live hosted ruleset
with the checked-in policy remains an owner action tracked by open issue #502.

## What the release gate requires

`.github/workflows/release.yml` sets `REQUIRED_WORKFLOWS: CI,Security`. The tag
gate (`scripts/release_ci_gate.py`) requires both workflows to have concluded
`success` on the tagged commit and every push job inside them to have reported
(see the waiver policy in [CONTRIBUTING.md](../CONTRIBUTING.md#continuous-integration)).
It does not require CodeQL, OpenUI, the PR-only checks, or the Docker viewer
comparison. On a tag push, the workflow separately runs
`Android journey on the tagged commit`, which calls `android.yml` with
`force: true`; that run walks J13 whatever paths changed (#504).

## Declared main ruleset

`.github/rulesets/main.json` declares these required status contexts and one
required approving review. A read-only live audit of `main` found only
`CI no new failures` and `Android emulator journey (J13)` required, with
0 approving reviews: reconciling live protection with the committed ruleset is
an owner action tracked by open issue #502. This document records the local
non-gating rationale for CodeQL and OpenUI requested by #507; the same
rationale still needs to be recorded on #502 when the live ruleset is
reconciled.

<!-- ruleset-contexts:start -->
- `CI no new failures`
- `CI ok`
- `static analysis`
- `release waiver review`
- `lint`
- `docs`
- `secrets`
- `dependencies`
- `dependency review`
- `conventional title`
- `PR evidence`
- `Analyze (python)`
- `Analyze (javascript-typescript)`
- `Android emulator journey (J13)`
<!-- ruleset-contexts:end -->

## Media checks

The fast job installs the `ffmpeg` package on the runner. Its FFmpeg and
FFprobe binaries let `test_audio_inspect.py` and `test_media_validation.py`
probe synthetic audio and decode browser recordings. Without those tools
the suites report skipped checks even when the job succeeds.

## Docker CI coverage

- **Viewer comparison in CI (`ci.yml`)**: the `tests (browser)` job builds the
  `viewer-test` image with `scripts/Dockerfile.sandbox` only on `pull_request`,
  and only when `web/sandbox.js` differs from `HEAD^1` (the PR base). The
  comparison and image build do not run on `push` or tag runs, and the release
  gate does not require this image.
- **Desktop fixtures in CI (`ci.yml`)**. The fast job builds the sandbox and
  passes its local image ID as `TB_TEST_DESKTOP_IMAGE`. The VNC check reads
  the security types from a disposable container with networking disabled.
  The browser job sets `TB_TEST_MISSING_DESKTOP=1` to check the paused state
  against a unique absent container. The private test server can only inspect
  that name. Both jobs keep the Docker stub for ordinary app requests.
- **Android emulator images (`android.yml`)**: the workflow runs on
  `pull_request`, `push` to `main`, `workflow_dispatch`, and `workflow_call`.
  Its change check builds and boots the emulator only when the diff touches
  `android/`, `web/`, the J13 journey, the Android build/stamp/version scripts,
  `.github/workflows/android.yml`, or `docs/spikes/openui/**` (the last also
  sets `cards=1`); `workflow_dispatch`, an unavailable base, or `inputs.force`
  forces the walk. Otherwise the job passes quickly without building or booting
  anything. The release tag's `.github/workflows/release.yml` call uses
  `force: true`, so a release tag always walks J13.
- **Registry publication (`release.yml`)**: the `github-release` job logs in to
  `ghcr.io` and runs `scripts/release_desktop.py publish` only after the gate,
  archive boot and release-state checks; it skips all later steps when an
  intact public release already exists. A replay does not re-check the registry
  image digest (see the release recovery boundaries).

## CodeQL and OpenUI policy

- **CodeQL (`codeql.yml`)**: runs on every `pull_request`, `push` to `main`,
  weekly schedule and `workflow_dispatch`; the analyze job is skipped when
  `!github.event.repository.private` is false, so a private repository gets no
  CodeQL result. It scans `python` and `javascript-typescript` with
  `security-extended`, `build-mode: none`. It is not in `REQUIRED_WORKFLOWS`;
  the release workflow comment treats CodeQL as a merge gate only. Both
  `Analyze (...)` contexts are in the declared main ruleset, so hosted merge
  protection before #502 is reconciled does not enforce them.
- **OpenUI (`openui.yml`)**: path-filtered on `pull_request` and `push` to
  `main` to the workflow file and these paths (also `workflow_dispatch`); it
  runs locked parser and replay fixtures and is not in `REQUIRED_WORKFLOWS` or
  the declared main ruleset:

<!-- openui-paths:start -->
- `.github/workflows/openui.yml`
- `docs/spikes/openui/**`
- `agentcore/cards.py`
- `agentcore/streaming.py`
- `web/cards.schema.json`
<!-- openui-paths:end -->

  The Android job separately sets `cards=1` and runs the OpenUI fixture in the
  test WebView when `docs/spikes/openui/` changes.

  OpenUI is documented as non-gating rather than made a required release check
  because it is path-filtered: it is absent on commits that touch none of
  those paths, so it cannot be a required check on every commit, and the
  Android job already runs the fixture when `docs/spikes/openui/` changes.
  The alternative (making it required or recording this rationale on the
  ruleset issue) is tracked by #507 and #502.

## Accepted residual gaps

- Docker viewer coverage is PR-only and delta-triggered on `web/sandbox.js`; tag
  and push runs do not rebuild or compare it. Docker-dependent paths beyond
  the fixtures described above remain scoped out and tracked by #507.
- Android main pushes skip the emulator when no Android-dependent path changed;
  a merged release commit gets a dispatched `workflow_dispatch` Android walk from
  `.github/workflows/release-walk.yml` for the ops signing gate, and the release
  tag forces the J13 walk itself (`.github/workflows/release.yml` requires that
  job before publication).
- CodeQL (public repositories only) and OpenUI are not release-gate blockers,
  and the live ruleset has not yet been reconciled with `.github/rulesets/main.json`
  (owner action tracked by #502; the rationale requested by #507 is documented
  above). No live settings are changed by this document.
- A duplicate release replay verifies public assets and attestations, not the
  registry image digest.
- This document is a local policy audit; hosted workflow runs and Docker builds
  were not executed for it.
