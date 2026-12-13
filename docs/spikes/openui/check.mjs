import assert from "node:assert/strict";
import { createLibrary, createParser, createStreamingParser, defineComponent } from "@openuidev/lang-core";
import { z } from "zod";

const Text = defineComponent({
  name: "Text", description: "Plain text", props: z.object({ text: z.string() }),
});
const Card = defineComponent({
  name: "Card", description: "Group of text items", props: z.object({ children: z.array(Text.ref) }),
});
const schema = createLibrary({ root: "Card", components: [Card, Text] }).toJSONSchema();
const stream = () => createStreamingParser(schema, "Card");
const prefix = 'root = Card([Text("Hello';
const partial = stream().set(prefix, true);
assert.equal(partial.meta.incomplete, true);
assert.equal(partial.root.props.children[0].props.text, "Hello");

const forward = 'root = Card([title])';
assert.deepEqual(stream().set(forward, true).meta.unresolved, ["title"]);
const unknown = stream().set('root = Card([Unknown("x")])', true);
assert.equal(unknown.meta.errors[0].code, "unknown-component");
assert.ok(unknown.root); // A root alone is not evidence of validity.

let splits = 0;
for (const source of [
  prefix + '")])',
  forward + '\ntitle = Text("World")',
  'root = Card([Text("A \\"quoted\\" ) ] 🌒"), Text("B")])',
]) {
  const expected = createParser(schema, "Card").parse(source);
  assert.deepEqual(expected.meta.errors, []);
  assert.deepEqual(expected.meta.unresolved, []);
  assert.equal(expected.meta.incomplete, false);
  assert.ok(expected.root);
  for (let i = 0; i <= source.length; i++) {
    const parser = stream();
    parser.set(source.slice(0, i));
    const result = parser.set(source, true);
    assert.deepEqual(result.root, expected.root, 'split ' + i + ' of ' + source);
    assert.deepEqual(result.meta, expected.meta);
    splits++;
  }
}
console.log(splits, "two-chunk splits matched one-shot parsing");
