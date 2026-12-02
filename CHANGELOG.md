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
- Minor (#24): Managers can inspect a worker's stint directly: `project.status`
  exposes `chat_id` and `manager_chat_id`, `project.evidence` paginates the
  worker's tool calls and outputs in order, `last_report` raises its cap to
  6,000 characters and announces truncation with a `chat.read_at` handle,
  write-time 4,000-character `tool_result` cuts record `truncated: true` and
  `output_chars`, and review prompts warn when `cross_chat_reads` is off.
- Minor (#23): Review submissions retain the manager's criterion verdicts and
  cited command output. The stakeholder can inspect both and see whose review
  each project is waiting for.
- Minor (#8): A tool-free, bounded decision can surface a project milestone
  to its originating chat independently of the manager's review turn.
- Minor (#17): Appearance offers an opt-in strip of unread Feed headlines.
  Selecting a headline opens and focuses the post. The strip pauses on
  hover and focus and stays static when reduced motion is enabled.
- Minor (#14): The agent can present read-only cards with facts, tables,
  charts, progress, images and nested layouts. The server validates each card,
  and charts offer copyable data and announce sampling.
- Minor (#13): Project workers can create and reuse a per-project briefing.
  The Projects tab opens the briefing and any separate refresh proposal.
- Minor (#16): New researched Feed posts share a notification written by the
  model after a short configurable window. Each source remains reachable from
  the notification's Feed destination. Approvals and urgent work keep their
  existing delivery cadence.
- Minor (#9): The agent can read and change approved account settings. Endpoint
  and policy changes require fresh approval. The password field on the approval
  card sends a new API key directly to the server.
- **A Feed that looks outward.** Using the built-in web search the Feed writer researches what is new in your interests and writes a
  card about one fetched item at a time: a headline that states the fact, a short
  paragraph using only what the page said, the item linked inline and a "Source"
  line. A card may cite only a page it was shown (anything else is dropped or its
  link removed), the same story is not written twice, a topic you dismissed is not
  searched, and a pass that finds nothing writes only offers of work you left
  open, no filler. Cards are dated by age ("14m ago") like the reference Feed. The
  page fetcher refuses non-public addresses at connection time, re-checks
  redirects and bounds what it reads (SECURITY.md). Without a search endpoint
  nothing changes. A card may carry the source page's own preview picture (its
  og:image), fetched under the same rules, re-encoded and size-checked, shown as a
  link to the source; at most `TROUBADOUR_RESEARCH_IMAGES_MAX` (3) per pass.
  A card reports one specific development (a named release, launch, result or
  change, with a concrete detail); lists, trending pages, tutorials and diaries
  are skipped, and a page that reads to under
  `TROUBADOUR_RESEARCH_EXCERPT_MIN_CHARS` (400) is never offered (a snippet
  carries no facts). Dated results come first, and a card that talks about its
  source text instead of the news is dropped. Inferred topics are named so a
  search finds that thing alone ("Godot Engine", not "Godot") and leave out
  platforms you merely work on.
  Nothing is generated.
- **You say what the Feed is about.** Settings → Interests has *Add something you
  want to hear about*, and the Tell-me-about section of your preferences file is now
  read (the template always said the Feed followed it). The Feed researches those
  first, then the topics your chats suggest; an open question about your own bug is
  never searched for on the web. A topic you added is kept until you remove it, and a
  chat paraphrase of it folds into yours.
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
- Projects (long-running background work), a separate model endpoint for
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

- **An Android app each server builds for itself.** `scripts/build_android.sh`
  builds, signs (a key kept in `data/android/`) and publishes an APK that wraps
  the server's own `web/`, bundled so it opens at once even offline. The app
  asks for the server address on first launch (any route: LAN, VPN, domain;
  `http` with a warning), checks that a Troubadour server answers there and
  says plainly why not when one does not; the server's page can hand the
  address over ("Open the app"); *Change server* changes it later. It keeps its
  own copy of the server's answers, so it works offline on `http` as well as
  `https`, and it is offered only updates that can install (same signing key). A
  15-minute background check turns new Feed rows into notifications without a
  push service (`GET /api/notifications`, keyed on delivery time so rows held
  for quiet hours still notify). Android visitors are offered the app; Settings
  has an *Android app* section; the app loads the server's interface instead
  of its bundle when they differ. No GitHub or app store involved. Audience and
  paths: `docs/personas.md` (*The Android app*), `docs/journeys/J13-android-app.json`.
  The app keeps its sign-in (its session is written to disk every few seconds
  while it is in front, so a kill or crash does not sign you out) and shows saved
  data at once when the server is unreachable. Verified on an Android 14 emulator
  across every path in `docs/journeys/J13-android-app.json` (`android/qa`).
- **The web UI on a bad connection.** A service worker keeps the interface and
  the last data seen (network first, the saved copy after a few seconds or on
  failure, marked "offline — showing what was saved"); messages sent with no
  connection wait in an outbox, survive a reload and are sent by themselves,
  once. Signing out leaves none of the account's data on the device. `/#feed`
  style links open a tab.

### Fixed
- Patch (#15): Heartbeat keeps track of reported incidents across restarts, skips
  project caps the manager can handle, and groups new findings into one notice
  per tick. Existing databases acquire an empty observation table on startup.
- A project worker's turn was unbounded and unstoppable: the stint cap was
  checked only between turns (one check spent 554,000 characters against a
  30,000 budget) and a running worker never received its Stop signal, so Stop,
  `project.stop` and `project.submit` could not interrupt it. The turn is now cut
  off at the stint's remaining budget and honours Stop.
- An instruction the engine gave a turn (a scheduled task, the nightly review,
  a check-in, a project supervision check, a note to a project) never reached the
  model: replay dropped every engine-sourced row, including the prompt of the
  turn it had just started, so the model saw only the system message. The prompt
  of the turn now starting is sent, an answered one still leaves later context,
  and a project note or approval decision stays in the worker's context.
- The system prompt claimed unconditionally that desktop frames arrive in the
  model's context. It now says so only when they will: with vision off the
  model is told it cannot see the screen, and when the endpoint rejects images
  (the `auto` strip) the model is told its chat is text-only, and keeps being
  told on later turns.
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
- Minor (#18): Live replies use typed blocks. Reasoning opens in the same
  disclosure used for saved replies, reconnecting shows a snapshot of the
  running turn, and Stop keeps the partial reply. Tool argument errors are
  visible and the invalid call never runs.
- **The stakeholder decides when a project is done, not the manager.** The
  agent that manages a project submits it (`project.submit`, formerly
  `project.done`) and it waits in a new *Stakeholder review* state, shown in the
  Projects tab with what was submitted: the summary, what is not done, whose
  rubric it was held to and the checks it ran. You *Accept as done* or *Request
  changes* in your own words; your words go to the agent as written and it picks
  the project back up. You can send a done project back too (you changed your
  mind, or want more). A card in your Feed asks for the review, and the tab
  counts how many submissions were accepted as submitted and how many needed
  changes.
- **No more "Too many open files".** Every thread that touched the database opened
  its own SQLite connection and none was ever closed; every chat turn and background
  pass runs on a thread of its own, so open files only grew (measured: 300 short
  threads left 273 open; a change that ran account passes on parallel threads hit
  the 1,024 limit in minutes on the live server and the sandbox could not start).
  The store now closes the connection of every thread that has ended, and at most
  six account passes run at once.
- **Background work has no wall-clock cap and retries.** A model call nobody is
  waiting on (the Feed, the nightly review, interests, the heartbeat, project
  workers, scheduled tasks) streams and is abandoned only after 30 minutes of
  silence (`TROUBADOUR_BACKGROUND_IDLE_S`), whatever timeout its caller passed; a
  transient failure (timeout, 408/409/425/429/5xx) from a server that answers is
  retried within the call (15 s doubling to 2 min, 4 retries). An endpoint where
  nothing answers, or one still failing after those retries, is marked down: for a
  cool-down that doubles each time (1 min up to 30 min,
  `TROUBADOUR_ENDPOINT_COOLDOWN_S` / `_MAX_S`) background calls to it fail at once
  and the loops try again after, so a dead endpoint never parks a thread; success
  clears the mark, and your own turns are never held by it. A Feed pass that still
  fails is due again in 30 minutes, not after four hours. Each account's nightly
  pass, Feed pass and heartbeat runs on its own thread, so one account's dead
  endpoint never holds the others. The nightly review and scheduled tasks wait up to two
  hours for their own turn instead of 120 and 60 seconds. Your own turns still fail
  fast so you see the error.
- **A scheduled task cannot fail forever.** A task on an account with no model
  is no longer run (it is recorded as `misconfigured`, not as an error written
  into the chat every hour); a failing task waits longer after each failure
  (its interval doubling, up to a day) and turns itself off after
  `TROUBADOUR_CRON_FAIL_LIMIT` (5) failures in a row; you are told once when it
  first fails and once when it turns off, and Settings shows a failing task
  without opening its history. One success, or turning it back on, starts it
  fresh. Live, one task had failed 126 times in a row over five days. gh #12.
- **The agent can see, cancel and time-limit its scheduled tasks**: `cron.list`
  and `cron.cancel` join `cron.add`, which gains `once` (runs a single time when
  first due, also if the server was down then: a wake-up after a restart) and
  `expires_in`; `POST /api/crons` accepts `expires` and `once`. A new
  unauthenticated `GET /healthz` answers 200 only when the database does. gh #11.
- **Skills the agent can find, list and write.** The system prompt now says where
  skills live (`/config/.troubadour/skills/<id>/`: a `SKILL.md` plus any scripts)
  and the folder exists from the start; before, the agent had to read
  Troubadour's own source to learn where a skill goes. Three tools replace the
  blind `read_skill`: `skill.list` (every skill, its folder and files, and which
  ones you turned off), `skill.read` (the instructions plus the folder's files;
  a miss names the skills that exist) and `skill.write` (creates or updates a
  skill in the right place with valid front matter, keeping its scripts; asks
  for approval). A skill you turn off in Settings is now off: the agent cannot
  load it (it used to load by id while hidden from the catalog). gh #10.
- **Web search is built in, and the assistant can use it.** Search runs inside
  Troubadour through the ddgs metasearch library (part of `requirements.txt`;
  nothing else to install or run): the Feed asks for this week's news on a topic
  plus an "<topic> announced" web search, which finds a project's own release post
  the news engines miss. The assistant gets two tools: `web.search` (web pages or,
  with `news`, dated news; a thin web search is topped up with news) and
  `web.read` (a page's text in parts, through the same guarded fetcher as the
  Feed, so private and local addresses are refused). Both are read-only, no
  approval. `TROUBADOUR_SEARCH=off` turns search off; `TROUBADOUR_SEARCH_URL`
  searches your own SearXNG-compatible endpoint instead;
  `TROUBADOUR_SEARCH_REGION` (us-en) sets region and language. Topics are short names ("llama.cpp", "Godot"), a pass takes
  turns through them, headlines carry no full stop, and a body never repeats its
  headline.
- **The Feed is researched posts, and nothing else.** The Feed tab was one
  stream of every kind of row: approvals, project status, digests, cron summaries,
  "work done", heartbeat notes, and the old first-person "I can ..." offers, with
  the researched posts drowned among them (the owner's reference, muse.ai, has
  researched posts there and nothing else). Now the tab shows only posts that cite
  a source, plus a new account's welcome cards. Notifications still reach the phone,
  and a project or heartbeat notification appears as a notice in the chat it
  concerns; tapping one on the phone opens where it lives. The writer researches
  every four hours (`TROUBADOUR_FEED_REFRESH_S`) instead of once a night, writes
  only posts that cite what it found (no offers, nothing when nothing new turned
  up, nothing without a search configured), and researches what you said you want
  plus subjects from the wider world your chats show you follow (removable in
  Settings → Interests), never your own projects. The Feed page says what it is
  researching.
- **Compaction keeps the newest 20% word for word and summarises the older 80% well.**
  The tail is now a share of the conversation (about the newest fifth, whole turns,
  never less than the live turn) instead of "the last two turns", and the summariser
  sees only the older remainder. The summary follows the structure the compaction
  literature favours (intent and your own words, decisions and constraints, work done
  and state, exact files/commands/identifiers, errors and fixes, open questions, where
  it left off with a verbatim next step) behind a discarded scratchpad, and a later
  fold *updates* the existing memory instead of rewriting it from scratch. A summary
  that was cut off before it closed is retried with twice the room and never stored
  (one was stored mid-sentence), and its ceiling is 12,288 tokens on a large window
  instead of 2,048. `scripts/eval_compaction.py` scores a summary by asking questions
  of an assistant that has only the summary.
- **Project cards say something true, once.** A stint cut off at its budget no longer
  makes the harness's own sentence the project's report (a worker that kept hitting its
  budget was reported as "stalled on the same report"); "stalled" and "overran its
  budget" cards are posted once per project per six hours instead of every stint, the
  overrun card says the worker is still working, and the manager's "stopped" card says
  why (`project.stop` now requires a reason). A compaction summary is one collapsed row,
  *Earlier conversation summarized*, that opens into an ordinary card, instead of a long
  text inside a centred pill.
- **Your chat comes first on a shared model.** While you are in the middle of a
  turn, background work that uses the same model (project workers, scheduled
  tasks, check-ins, a manager's report turn) waits at its next request and carries
  on when you are done; a request already running is never cut off, a turn waiting
  on your approval does not hold anyone back, and Stop ends a wait. The Projects tab
  says "Paused while you are chatting" and the worker's transcript says so once.
  Settings → Agent → *Sharing the model* turns it off and sets how many requests each
  endpoint takes at once (main and subagent separately; the stricter number applies
  when they share an address). Subagents inside your turn keep your priority.
- **A project is a whole body of work, not a task.** The agent is told that the
  game (or app, or codebase) itself is the project, and that a new feature, fix
  or changed mind inside it goes into that project with `project.note`, even when
  it is done or waiting for your review: the project picks up again with your new
  words added to its ask and new entries on its checklist. `project.add` is
  refused while you already have a project, listing them, unless the agent says it
  is `separate` work.
- **A submission has to be earned.** `project.submit` now needs the
  checks the manager ran *itself in that turn* (a worker's report is not
  evidence), a required `not_done` statement measured against the owner's
  words (`project.add` takes the `ask` verbatim), and survives an independent
  reader that sees only the ask, the spec and what those checks printed: one
  objection refuses the first submission, and the second goes through with the
  objection recorded. The submission posts an *important* Feed card that carries
  what is not done and the evidence.
- **A project is held to a checklist whose origin is recorded.** `project.add`
  takes `criteria`, each marked as the owner's own requirement or the manager's
  idea. With a checklist, `project.submit` needs a verdict (met, with the check
  that shows it, or unmet) on every criterion, and a criterion the owner stated
  cannot be submitted unmet. The card to you names the criteria left unmet and
  the ones your agent chose itself, and says so when none of them came from your
  own words or when no checklist was recorded; the independent reader sees the
  checklist with its origins.
- **Background work reaches you.** A background turn (scheduled task, project
  report, check-in) ends with `[notify: none|feed|urgent]`, the agent that did
  the work telling the engine whether to tell you; a failure always does.
  Projects add a deterministic floor: needs-input, a stint that overran its
  budget (with the numbers) and the same report twice in a row each post a card
  in the manager's chat, held through quiet hours. Any stint
  that ends while nobody is looking at the manager's or the project's chat also
  posts a card, so being away never means finding out by asking. The heartbeat is now sent the
  account's projects, scheduled tasks and approvals, and its notes survive
  "only important". Subagent results link to their hidden transcript.
- **You can see what the agent shows you, when it shows it.** `message.attach`
  (now with a caption, and mentioned in the system prompt) puts the file in the
  chat the moment the call returns, not when the turn ends, so a long task or a
  worker that stops at its cap has still shown what it made; the turn's final
  message still carries it and the chat draws each file once. An explicit desktop
  screenshot is published too (folded into the activity group), which makes
  "the user sees this same frame" true. `artifact.save` can keep a binary file
  from a sandbox path, image artifacts preview in the Library (thumbnail and the
  chat's lightbox) and are served inline (images only; SVG and HTML stay
  downloads), and a running project's transcript dialog now refreshes by itself.
- **Projects can be archived** (and restored) from the tab or by the agent;
  they keep their verdict and transcript.
- **Projects have a manager.** The worker's turn and output caps now bound one
  *stint*, not the project, and hitting one no longer fails it. A stint that ends
  (the worker claims done, asks for input, or reaches its cap) parks the project
  in a new `review` state and wakes the agent that created it with a Project
  report. That agent is not capped: it verifies the work, then submits the
  project with the new `project.submit`, sends the worker out again with
  `project.note` (optionally widening its caps), or stops it. A worker's own
  `[project: done]` is a claim, not a result. `failed` is kept for real errors
  (no endpoint, no sandbox), and a note after the fix starts the project again.
  The Projects tab shows *In review* and the current stint's numbers.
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
