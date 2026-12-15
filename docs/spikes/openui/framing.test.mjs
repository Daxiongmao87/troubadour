import assert from "node:assert/strict";
import { project, suffixFor } from "./framing.mjs";

const opening = "```openui\n";
const initial = opening + 'root = Card([Text("Hi';
const end = '")])\n```';
const full = initial + end;
const at = (source, done = false) => project(source, done).at(-1);
assert.equal(at(opening).state, "preview");
assert.equal(at(initial).suffix, '")])');
assert.equal(at(initial).source, 'root = Card([Text("Hi');
assert.equal(at(initial + '"').suffix, ")])");
assert.equal(at(initial + '")').suffix, "])");
assert.equal(at(initial + '")])').suffix, "");
assert.equal(at(initial, true).state, "incomplete");
assert.equal(at(full, true).state, "closed");
assert.equal(at(initial + '\n```', true).state, "incomplete");
assert.equal(at(opening + 'root = Card([)\n```', true).state, "invalid");
assert.equal(suffixFor('F({"x": [T(")]}'), '")]})');
assert.equal(suffixFor("F(['('"), "])");
assert.equal(suffixFor("F([# ) ]"), "\n])");
assert.equal(suffixFor("F([// ) ]\n"), "])");
assert.equal(suffixFor('T("abc\\'), null);
assert.equal(suffixFor('T("abc\\u0a'), null);
assert.equal(suffixFor('T("abc\\u0abc'), '")');
assert.equal(suffixFor('T("abc\\"'), '")');
assert.equal(suffixFor("T(]"), null);
assert.equal(at("```op").kind, "pending");
assert.equal(at("~~~openui\r\nx\r\n~~~~", true).state, "closed");
assert.equal(at("    " + full, true).kind, "markdown");
assert.equal(at("````openui\nx\n```", true).state, "incomplete");
const literal = "````md\n" + full + "\n````\n";
assert.deepEqual(project(literal, true), [{kind: "markdown", raw: literal}]);
const mixed = "Before\n" + full + "\nBetween\n" + full + "\nAfter";
assert.deepEqual(project(mixed, true).map(b => b.kind),
                 ["markdown", "openui", "markdown", "openui", "markdown"]);

let splits = 0;
for (const source of [mixed, literal, initial, full, initial + '🌒\\u000a' + end,
                      opening + 'root = Text("a\n```\nb")\n```\n',
                      opening + "root = Card([later])\nlater = Text('hi')\n```"]) {
  const expected = project(source, true);
  for (let i = 0; i <= source.length; i++) {
    const buffer = source.slice(0, i);
    const preview = project(buffer, false);
    const raw = preview.map(b => b.raw).join("");
    assert.equal(raw, buffer);
    const restored = raw + source.slice(i);
    assert.deepEqual(project(restored, true), expected);
    assert.equal(expected.map(b => b.raw).join(""), source);
    splits++;
  }
}
console.log(splits, "prefixes round-tripped without synthetic characters");
