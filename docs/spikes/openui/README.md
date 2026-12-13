# Inline cards and OpenUI Lang

Decision for #174, 2026-12-13. Pin the MIT-licensed
[OpenUI Lang Core 1.3.0](https://github.com/thesysdev/openui/tree/%40openuidev%2Flang-core%401.3.0/packages/lang-core)
in this spike. Use its schema, parser and prompt APIs with a shared DOM
renderer for the web app and Android WebView. No production dependency or
migration in this step. Preserve the [MIT notice](https://github.com/thesysdev/openui/blob/main/LICENSE)
if distributing the package.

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

Run from this directory with Node and npm. Ignore lifecycle scripts to skip
installation telemetry. The lockfile pins Zod and the core package. The optional
MCP peer is unused.

```sh
npm ci --ignore-scripts --no-audit --no-fund
OPENUI_TELEMETRY_DISABLED=1 node check.mjs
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
and a temporary Store. They do not start a browser or a model.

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
reference resolution, schema checks and host authorization. Do not send or
store the projection. Interrupted source can remain incomplete after replay.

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

Use one root statement, named constructors, positional arguments, arrays,
double-quoted JSON strings and decimal numbers. For example:

```openui
root = Card([Text("Release checks"), Row([Metric("Passed","4"), Progress("Run",80)]), Button("Ask","Check progress")])
```

| Constructor | Data and fallback |
| --- | --- |
| Card(children) | Root. Up to twelve leaf items or groups. |
| Row(children), Column(children), Grid(children) | One group level. Up to twelve leaves per group. |
| Text(text), Metric(label,value), Progress(label,percent) | Plain text, a text value or a number from 0 to 100. |
| Table(columns,rows), List(items) | Rectangular text cells or ordered text. |
| Chart(label,values), Diagram(steps) | Numeric series or a linear sequence of plain steps. Use a list when graphics are unavailable. |
| Image(attachment,alt) | Positive local attachment ID. Display the alternative text unless the host authorizes the asset. |
| Project(label,status), Task(label,status), Agent(label,status) | Application extensions for model-reported status. Never treat these strings as a trusted state change. |
| Input(name,label) | Unique names within the card. Keep ordinary text local. Never use for secrets. |
| Link(label,url) | Absolute HTTPS with no embedded credentials. Display the destination as text pending host confirmation. |
| Button(label,message) | Propose a new turn only. No direct tool invocation. |

Pass preview source with the second argument of validate set to true.
Revalidate original source only after normal completion and a real closing
fence. Invalid, unsupported, cancelled or incomplete programs fall back to
inert text. References, queries, mutations, expressions and additional
statements are outside this profile. Render text through text nodes only.

The host gate stub receives a proposed turn only for an immutable button
from final validation. Without a gate it refuses. This is a client contract,
not proof of authorization. A future handler must recheck the signed-in
account, stored original message, current button and user consent on the
server. No inline message can claim a legacy card action sequence.

Reuse the current card budgets from agentcore/cards.py and web/cards.schema.json:
100,000 UTF-8 bytes before parsing, 48 constructors, 24 nested delimiters,
120 plotted points and the corresponding field and collection bounds. The
registry rejects over-budget input as a whole. History stays untouched.

## Browser preview (#177)

The isolated preview module takes a container for one message and an optional
host gate. Its update function accepts cumulative text and a completion flag.
It keeps the last validated view through partial syntax. Each component is
keyed by its position, upstream identity, type and input name. A replacement
reply drops local input. Repeating the same final snapshot preserves it.

Use the Python test environment with Chromium installed. After npm ci as
above, run `python3 preview_test.py` from this directory. Supply an optional
output directory to keep the screenshots. The browser fixture intercepts
all requests and uses local modules only.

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
