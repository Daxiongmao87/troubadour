import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { project } from "./framing.mjs";
import { createParser } from "@openuidev/lang-core";
import { schema } from "./schema.mjs";

const fixtures = JSON.parse(execFileSync("python3", [fileURLToPath(new URL("./replay.py", import.meta.url))]));
const parse = createParser(schema, "Card");
for (const { frames, views, saved } of fixtures) {
  let raw = "";
  let previews = 0;
  let live;
  const closing = "\r\n```\r\n";
  for (const [i, chunk] of frames.entries()) {
    raw += chunk;
    const blocks = project(raw);
    const points = Array.from(raw);
    assert.deepEqual(views[i].map(({ start, end, state, suffix }) => ({
      source: points.slice(start, end).join(""), state, suffix
    })), blocks.filter(b => b.kind === "openui").map(({ source, state, suffix }) => ({
      source, state, suffix
    })));
    assert.equal(blocks.map(b => b.raw).join(""), raw);
    if (!live && raw.includes(closing)) {
      assert.ok(previews, "the closing chunk must follow a visible preview");
      live = blocks.find(block => block.kind === "openui");
      assert.equal(live.state, "closed");
      assert.equal(live.suffix, null);
      assert.equal(parse.parse(live.source).meta.incomplete, false);
    }
    for (const block of blocks) {
      if (block.state !== "preview" || block.suffix === null) continue;
      const result = parse.parse(block.source + block.suffix);
      if (result.root?.props.children?.[0]?.props.text) previews++;
    }
  }
  assert.ok(previews);
  assert.deepEqual(project(raw, true), project(saved, true));
  const ui = project(saved, true).find(b => b.kind === "openui");
  assert.equal(ui.suffix, null);
  const result = parse.parse(ui.source);
  if (saved.endsWith("After")) {
    assert.ok(live, "closed before finalization");
    assert.deepEqual(live, ui);
    assert.deepEqual(parse.parse(live.source).root, result.root);
    assert.equal(ui.state, "closed");
    assert.equal(result.meta.incomplete, false);
    assert.equal(result.root.props.children[0].props.text, "First 🌒");
  } else {
    assert.equal(live, undefined);
    assert.equal(ui.state, "incomplete");
    assert.equal(result.meta.incomplete, true);
  }
  console.log(ui.state, frames.length, "frames,", previews, "visible previews, exact replay");
}
