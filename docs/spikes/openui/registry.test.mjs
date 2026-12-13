import assert from "node:assert/strict";
import { validate, requestAction, library } from "./registry.mjs";

const wrap = item => 'root = Card([' + item + '])';
const samples = [
  'Text("Hello")', 'Metric("Remaining","4")', 'Progress("Done",42)',
  'Table(["Month","Sales"],[["May","4"]])', 'List(["a","b"])',
  'Chart("Visits",[1,4,2])', 'Image(2,"Photo")', 'Diagram(["One","Two"])',
  'Input("topic","Topic")', 'Button("Ask","Check progress")',
  'Link("See","https://example.org/page")', 'Project("Alpha","Active")',
  'Task("Run","Pending")', 'Agent("Tester","Idle")',
];
const names = Object.keys(library.toJSONSchema().$defs);
for (const sample of samples) {
  const name = sample.split("(")[0];
  assert(names.includes(name), name);
  for (const layout of ["Row","Column","Grid"]) {
    const result = validate(wrap(layout + "([" + sample + "])"));
    assert(result, sample);
    assert.equal(result.props.children[0].props.children[0].typeName, name);
  }
}
const malicious = [
  'Text("ok") Text("missing comma")', 'Text("\\q")',
  'HTML("<script>")', 'Text("<img onerror=x>")', 'Text("\\u003Cscript>")',
  'Text("hello")]); alert(1); //', 'Text(eval("x"))', 'Text("x", "extra")',
  'Text("x")])\nother = Card([Text("y")', 'Input("x","a"),Input("x","b")',
  'Progress("Bad",101)', 'Progress("Bad",-1)', 'Table(["a"],[["a","b"]])',
  'Image("https://example.org","x")', 'Button("Ask",RunTool("x"))',
  'Text("' + "x".repeat(4001) + '")', 'Chart("points",[' + "1,".repeat(120) + '1])',
  'Text("x")' + ',Text("x")'.repeat(48), '['.repeat(25) + ']'.repeat(25),
  ...["javascript:alert(1)", "data:text/html,a", "//evil.test", "https://a@b",
      "file:///test", "https://a\\\\b", "http://example.org"].map(url => 'Link("Go","' + url + '")'),
];
for (const sample of malicious) assert.equal(validate(wrap(sample)), null, sample);
for (const raw of ['root = Card([Text("unfinished', 'root = Card([a])\na = Card([a])',
  'root = Card([Text("x")]) garbage', "x".repeat(100001), "🌒".repeat(25001)])
  assert.equal(validate(raw), null);
let requests = 0;
const host = proposal => { requests++; assert.deepEqual(proposal, {kind:"turn", message:"Check progress"}); return false; };
const source = wrap(samples[9]);
const approvedShape = validate(source);
const button = approvedShape.props.children[0];
assert.equal(requestAction({...button}, host), false);
assert.equal(requestAction(validate(source, true).props.children[0], host), false);
assert.equal(requestAction(validate(wrap(samples[0])).props.children[0], host), false);
assert.equal(requests, 0);
assert(Object.isFrozen(button.props));
assert.equal(requestAction(button, host), false);
assert.equal(requests, 1);
console.log("PASS", samples.length * 3, "component/layout cases, rejection and host gate tests");
