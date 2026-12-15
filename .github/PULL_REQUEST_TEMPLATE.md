## What and why

<!-- One or two sentences. Link the issue: "Fixes #123". -->

## How it was checked

- [ ] `python3 tests/run_all.py` (or the suites that cover this change) passes
- [ ] A bug fix has a regression test that failed before the fix
- [ ] A UI change was looked at at 1280 px and 375 px, light and dark (no screenshots committed)
- [ ] `CHANGELOG.md` has an entry under *Unreleased* (or this is docs/tests only)
- [ ] The title is `type(scope): summary (#issue)`; for a pull request opened from an
      issue `python3 scripts/pr_title.py` composed it (see CONTRIBUTING.md)

## Limits

<!-- Does this add or tighten any cap, timeout, retry ceiling, backoff, truncation,
page size, concurrency bound or auto-disable? If not, write "none". If so, for each:
what requires it (issue requirement, documented behaviour, or a named technical /
security bound), the evidence it fits the real workload, that it defaults to no limit
unless the evidence says otherwise, and its row in docs/generation-caps.md. "To be
safe" is not evidence. -->

## Risk

<!-- What could this break? Does it touch auth, the sandbox, uploads, or the database schema? -->
