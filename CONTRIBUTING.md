# Contributing

Thanks for looking. Troubadour is small and opinionated; these notes keep
changes easy to review.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
./scripts/build_sandbox_image.sh      # only needed for tests that want a real sandbox
python3 tests/run_all.py              # every suite, isolated, about ten minutes
```

A single suite: `python3 tests/test_feed_onboarding.py`. Suites print one
`PASS`/`FAIL`/`SKIP` line per check and exit non-zero on a failure.

## Conventions

- **Tests prove behaviour.** A bug fix lands with a regression test that was red
  before the fix; a new route or rule lands with a test of its contract.
- **UI changes are looked at.** Run the page at 1280 px and 375 px, light and
  dark, and look at the result. Screenshots are never committed (`shots/` is
  ignored).
- **Files stay under 1000 lines**, tests included. Split along a real seam.
- **No new dependency without a reason** stated in the pull request.
- **Configuration comes from the environment** (`server/config.py`), never from
  a hard-coded path or host. Real values never go in the repository; `.env.example`
  is the template.
- **Replace, do not accumulate.** When a path is superseded, remove the old
  path, its flag and its tests.
- **Changelog.** Add a short entry under *Unreleased* in `CHANGELOG.md`, with the
  SemVer class (pre-1.0: a new capability or contract is a minor bump, a fix a
  patch).

## Security

Please do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).
