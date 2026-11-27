# Changelog

All notable changes to Troubadour. The project follows [Semantic Versioning](https://semver.org/);
while it is pre-1.0 a new capability or contract bumps the minor version and a
fix bumps the patch.

## [Unreleased]

### Security
- State-changing requests (POST, PUT, PATCH, DELETE) and WebSocket handshakes
  from another origin or site are refused, closing cross-site request forgery
  and cross-site WebSocket hijacking (`TROUBADOUR_TRUSTED_ORIGINS` for proxies
  that rewrite `Host`).
- Every response carries `X-Content-Type-Options`, `X-Frame-Options` and
  `Referrer-Policy`; the app's pages carry a strict Content-Security-Policy; uploads
  and artifacts are served under `Content-Security-Policy: sandbox`, so an SVG
  can no longer run script with a user's session.
- Wrong passwords are throttled per client and email; optional per-client
  sign-up limit; `TROUBADOUR_REGISTRATION=closed` plus `python -m server.adduser`
  for closed servers; the session cookie is `Secure` over https.
- The secret vault is scoped per account (it was one flat file any signed-in
  account could read); a read-only shell tool replaced a no-approval "read" that
  could write; the database and vault are `0600`.
- Dependencies: Pillow 10.2.0 (65 known advisories) is now 13.0.0. Defaults no
  longer point at a developer's disk: the sandbox root is `./data/sandboxes`.
- New `SECURITY.md` with the threat model, known limits and a hardening checklist.

### Added
- **A Feed that starts populated:** a new account opens onto six welcome cards,
  each card's menu offers *Report post* and *Delete* (a report also steers the
  nightly writer away from that subject, and Undo withdraws it), the prompt is one
  quiet line that grows as you type, cards lead with a soft subject-driven tile,
  dates read "Nov 7", an unread card is a small dot.
- **Interests that stop duplicating:** the nightly pass is shown what it already
  holds and what you removed; paraphrases merge, evidence accumulates, an active
  topic is never demoted, a topic seen on a second day is promoted, and Remove
  sticks even when the topic returns reworded. Evidence reads as quoted messages.
- **Settings regrouped:** seven ordered groups with a one-line purpose each,
  Interests in its own group, separated sub-sections, drawn selects, a quiet-hours
  switch.
- **A UI/UX pass:** a design-token stylesheet set, an inline SVG icon set, a
  fixed header with a bottom tab bar on phones, empty states that say what to do,
  focus-managed modals, and twelve enumerated user journeys run as browser tests
  at 1280 and 375 px.
- Projects (long-running background work, opt in with `TROUBADOUR_SUBAGENT_ENABLED=true`), a separate model endpoint for
  sub-agents, consent and heartbeat files you own, persona files with a nightly
  memory tidy, recall tools over past chats, image attachments that ride the newest
  turns, copy buttons on every transcript row, grouped activity rows, optimistic
  UI, token-based history compaction, and per-schedule run history.
- Continuous integration: lint, the full suite split into no-browser and browser jobs,
  gitleaks, pip-audit, bandit, dependency review, CodeQL and a conventional-PR-title check,
  all with SHA-pinned actions, plus Dependabot, CODEOWNERS, PR and issue templates and a
  ruleset for `main` (`scripts/protect_main.sh`). A test now enforces the 1000-line file
  limit.
- `.env` support: unset `TROUBADOUR_*` settings are read from `./.env` (or
  `TROUBADOUR_ENV_FILE`); the real environment wins.
- `tests/run_all.py`: one command that runs every suite in isolation.

### Fixed
- A fresh `pip install -r requirements.txt` produced a server that refused to
  start: `python-multipart` (needed by the upload route) was not listed. It is
  pinned now, and `tests/test_requirements.py` checks that every runtime import
  is covered by an exact pin.
- "Allow always" now reaches the agent; a stuck turn can always be stopped;
  chats that lost their server turn no longer wedge the Send button.
- The chat socket closes with actionable codes and reconnects with backoff;
  a dead model endpoint reads as one sentence.
- Chat scroll position survives a tab round trip and chat switches.
- Dormant accounts no longer start sandboxes at boot; sessions expire after
  seven days; error responses are always JSON and never leak paths or SQL.

### Changed
- `server/db.py` is a thin shell over eleven storage mixins in `server/storage/`.
- Tests no longer sleep and hope after starting a server; browser suites bypass
  the CSP (Playwright evaluates strings) and one suite, `tests/test_csp_app.py`,
  runs the real front end under the policy.

## [0.1.0] - 2026-11-19

First release. Accounts and sessions; one persistent Docker desktop per account,
streamed live with take-over; an agent loop with shell, filesystem and desktop
tools behind approval cards; streaming chat with queueing, stop and markdown;
OpenAI-compatible endpoints configured per account; goals, ideas, scheduled
tasks, a Feed with a nightly review; skills; a host-side secret vault; image
attachments; and history compaction.
