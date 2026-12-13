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
