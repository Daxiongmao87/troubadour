# Inline cards and OpenUI Lang

Decision for #174, 2026-12-13. Pin the MIT-licensed
[OpenUI Lang Core 1.3.0](https://github.com/thesysdev/openui/tree/%40openuidev%2Flang-core%401.3.0/packages/lang-core)
in this spike. Use its schema, parser and prompt APIs with a shared DOM
renderer for the web app and Android WebView. No production dependency or
migration in this step. Preserve the [MIT notice](https://github.com/thesysdev/openui/blob/main/LICENSE)
if distributing the package.

## Dependency ownership

This directory is the npm project that imports the parser. Its
[manifest](package.json) and [lockfile](package-lock.json) own the exact
versions. Configure npm dependency scans for `docs/spikes/openui`.
A second pin in the server dependency list would describe a runtime
dependency the server does not use. Revisit the build manifest when a
production client imports the parser.

## What ships today

- The model calls `card.emit`. In agentcore/tools.py this is a read tool.
  The loop collects pending cards. In agentcore/cards.py the emitter checks
  the version-one graph against the catalog in web/cards.schema.json and
  emits a separate card event. Saved templates have their own save and list
  tools. Limits include 100,000 serialized bytes, 48 components and depth 24.
  Projection into model context is separate from the stored spec.
- Live text uses revised blocks, deltas and reconnect snapshots in
  web/streaming.js. Its 65,536-character live preview can be truncated.
  An assistant message, interruption or error clears live nodes. Never
  finalize a program from that preview. Use the actual stored text.
- For a stored card, web/chat-rows.js passes the spec, metadata and sequence
  to renderCard in web/cards.js. The renderer dispatches known components.
  The card action route in server/card_routes.py checks the stored card and
  proposed action. The engine reserves a single settlement. Vault inputs
  use a separate path. A text block has no such authorized card sequence.
- Android MainActivity hosts the same web app in a WebView. Keep the same
  renderer and validation on both platforms. Preserve J03-E21 for legacy
  cards and J03-E24 for link handling. Exercise permissions under J04,
  reconnect under J02 and native navigation and touch under J13.

## Compatibility matrix

| Concern | Upstream contract | Troubadour integration |
| --- | --- | --- |
| Grammar | [Language specification](https://openui.com/docs/openui-lang/specification), named statements and references | Fenced openui blocks in assistant Markdown, ordered alongside prose. Keep other code literal. |
| Schema | defineComponent, createLibrary and toJSONSchema | Define an explicit typed subset. Card and Text in this spike are sample registrations. Existing version-one JSON is a different format. |
| Streaming | createStreamingParser with set on accumulated source | One parser per block. Preview provisional closures only. Never append them to history, copy, export or model input. |
| Completion | createParser, parse result tree and metadata | Check actual source, incomplete flags, errors, references and component schemas. Show a text fallback for unsupported or invalid content. |
| Rendering | Library elements carry component IDs and partial state | Key DOM nodes by message, block and component identity. Preserve focus and local values. No framework switch or remote scripts. |
| Prompts | generateSystemPrompt with a library spec | Derive guidance from the allowed library. No hosted gateway or extra generation pass. |
| Effects | The package also offers evaluation, queries, mutations and actions | Keep these inactive. Require validated host handlers and server authorization for future submissions. Never interpret model HTML or JavaScript. |

## Migration and verification

Keep historical card events, templates and their settlement paths intact.
Start with read-only previews. Add validation for component cost, URL schemes
and nesting before rendering untrusted data. Test split tokens, literal fences,
escaped delimiters, unresolved references, multiple blocks, cancellation and
replay against original bytes. Cover keyboard, touch, accessible names, theme,
motion preferences and stable focus before enabling interactions. Only consider
retiring the existing emission tool for new responses after parity tests pass.
No parser result by itself grants permission to act.

The OpenUI workflow runs the parser contract on relevant pull requests
and main pushes. Run from this directory with Node and npm. Ignore lifecycle scripts to skip
installation telemetry. The lockfile pins Zod and the core package. The optional
MCP peer is unused.

```sh
npm ci --ignore-scripts --no-audit --no-fund
OPENUI_TELEMETRY_DISABLED=1 npm test --ignore-scripts
```

With Node 18.19.1, all 126 two-chunk splits of the three samples produced the
same final tree and metadata as one-shot parsing. This includes a split inside
a surrogate pair. An unfinished string returned visible text and an incomplete
flag even with the final flag supplied. A missing reference populated unresolved.
An unknown component still yielded a root with an error. These observations
explain why checking for a root is insufficient. This spike does not measure
browser cost, establish production limits or test interaction safety.

## Streaming projection (#175)

Run `OPENUI_TELEMETRY_DISABLED=1 npm test` with the app Python environment
active after the clean install above. The tests run the pinned parser,
exercise the framing projection and replay two responses using StreamRound
and a temporary Store. The live closing chunk must replace a visible preview,
discard the proposed suffix and parse to the same root as the reopened
message. The interrupted response never closes. These checks do not cover
legacy rendering, exports or browser reconnect. They use no browser or model.

Pass cumulative raw text to `project`. Concatenating all returned raw fields
must recover the exact input. Prose and non-OpenUI examples stay Markdown.
A partial opening line can be held pending. An opening fence becomes a preview
when its line terminates. Inside it, quotes, escapes, line comments and nested
delimiters determine which closing characters are safe to propose. An unfinished
escape yields a null suffix. Hold the last valid preview in that case. An
empty suffix means no extra delimiters are needed. The block itself is already
separated from surrounding Markdown, so never append a Markdown fence to the
parser input.

Only a preview may pass source plus its suffix to the parser. On a terminal
event call `project(raw, true)`. A closed fence still needs upstream parsing,
reference resolution, schema checks and host authorization. Never store the proposed suffix or include it in a model request.

The backend emits an optional `openui` list on transient text deltas and
block ends. Each entry contains start and exclusive end offsets in Unicode
code points within the accumulated text block, a state and a nullable
suffix. Slice by code points, including on UTF-16 clients. These entries
are suggestions for display only. A later frame replaces the list. Drop
the projection on discard or disconnect. The current renderer still
shows Markdown. The replay harness compares the backend ranges, states
and suffixes against the JavaScript projection on every emitted frame.
The Python tests also check every two-chunk split, including the actual
intermediate deltas. No tools or reasoning frames are projected. Interrupted source can remain incomplete after replay.

This prototype handles top-level backtick and tilde fences, including longer
literal wrappers. It does not implement nested list or blockquote containers.
It scans the accumulated text per call. Measure incremental cost and implement
resource accounting before wiring it to live paint. It does not run actions
or modify the current Markdown renderer.

## Shared component contract (#176)

The registry module exports a library for the pinned upstream parser and a
validator for a restricted, data-only subset. Web and Android WebView can use
the same module. Neither shipping client imports the prototype yet. Run the
same npm test command above to exercise it.

## Browser preview (#177)

The isolated preview module takes a container for one message and an optional
host gate. Its update function accepts cumulative text and a completion flag.
It keeps the last validated view through partial syntax. Each component is
keyed by its position, upstream identity, type and input name. A replacement
reply drops local input. Repeating the same final snapshot preserves it.

Use the Python test environment with Chromium installed. After npm ci as
above, run `python3 preview_test.py` from this directory. Supply an optional
output directory to keep the screenshots. The browser fixture intercepts
all requests and uses local modules only. GitHub CI does not run this test;
the OpenUI workflow runs only the npm suite.

The test checks every prefix of a mixed reply for premature source display.
It types before the card closes, checks focus, disables incomplete actions,
then exercises the stub with touch or keyboard. It repeats final delivery,
interrupts a new reply and renders two blocks in one message. It checks
accessible names through browser roles. Human screen reader and native
WebView checks remain open.

The harness displays surrounding prose as plain text. It uses the data
fallbacks for charts, links and images. Actual Markdown integration, live
stream batching, serving the modules under the app policy, and server
authorization remain separate work. No user action is submitted.

## Persistence, replay, export and legacy compatibility (#179)

`persistence.mjs` and `persistence.test.mjs` (plus the Python integration suite
`tests/test_openui_persistence.py`) verify the persistence and migration
boundaries against the real SQLite `Store`, `ChatStreams`, `StreamRound`,
`WS /ws/chat/{id}`, `agentcore/cards.py`, and `server/card_routes.py`:

- **Deterministic replay:** `describePersisted(raw, { completed })` derives
  versioned metadata (`openui-inline/1`) strictly from stored raw bytes without
  mutating `raw` or appending synthetic suffixes; `replayPersisted()` verifies
  exact reload determinism across multi-block, CRLF, Unicode, and interrupted
  records (interrupted/unclosed blocks never promote to finalized cards).
- **Raw-source export:** `exportMarkdown(events)` and `exportJson(events)` emit
  each assistant message's exact raw text with zero synthetic closures on both
  closed and interrupted blocks while preserving legacy v1 `card` events.
- **Reconnect reconciliation:** `reconcileReconnect()` and live
  `WS /ws/chat/{id}?after=...` checks verify mid-stream `stream_snapshot`
  recovery, revision deduplication, long live snapshots matching the full
  persisted `assistant_message` row (a flagged truncated snapshot refuses to
  finalize its partial preview and reconciles on settle), and empty snapshots
  after settle.
- **Legacy card isolation:** legacy v1 `card` events emitted by `card.emit`
  continue to persist and settle once via `/api/chats/{id}/card_action`
  (200 then 409) in the same chat, while an inline OpenUI `assistant_message`
  sequence is refused (404).

Run `OPENUI_TELEMETRY_DISABLED=1 npm test` from this directory and
`python3 tests/test_openui_persistence.py` from the repository root. The
OpenUI CI workflow runs `npm ci --ignore-scripts --no-audit --no-fund` and
`npm test` (which includes `persistence.test.mjs`) for changes here.

## Android WebView comparison (#178)

Use a disposable Android emulator and a test APK built with
`TB_ANDROID_WEBVIEW_DEBUG=1` as in the [Android harness](../../../android/qa/README.md).
This test navigates the debug WebView to a local fixture. It needs no login.
It does not ship the parser in the APK or send a real chat message.

1. Install the locked packages here as for the browser preview and use the
   same Python environment as J13. Start `python3 android_test.py 18476`.
2. In the emulator, open the test APK and connect to
   `http://10.0.2.2:18476`. This is a loopback fixture with a setup probe
   and preview files only. The normal chat server is absent.
3. Forward the WebView socket from the disposable device. For a single
   emulator, use `adb forward tcp:19476 localabstract:webview_devtools_remote_$(adb shell pidof org.troubadour.app)`.
4. In this directory run `python3 android_test.py 18476 --cdp 19476`.
   Remove the test forward with `adb forward --remove tcp:19476` and stop
   the fixture when finished.

The test uses the same partial and final text as the browser check. It checks
each prefix for visible program text, enters local text, verifies the focused
element survives, checks accessible names, sends one touch and interrupts
the next reply. The control minimum follows Android's
[48 dp recommendation](https://developer.android.com/guide/topics/ui/accessibility/apps)
at the initial viewport scale. Inspecting the accessibility tree does not
verify TalkBack speech or navigation.

When files under this prototype change, Android CI retains its disposable
J13 emulator long enough to run the same check. It clears only the test
app on that hosted runner, connects to a loopback fixture and removes the
emulator afterward. The WebView check has its own verdict.
