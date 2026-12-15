// Shared, data-only OpenUI profile. No network, DOM, evaluation or tool execution.
import { createLibrary, createParser, defineComponent } from "@openuidev/lang-core";
import { z } from "zod";

// Reuse the corresponding v1 limits in agentcore/cards.py and web/cards.schema.json.
const bytes = 100000, components = 48, depth = 24;
const text = size => z.string().min(1).refine(s => Array.from(s).length <= size && s.trim() && !/[<>\u0000]/u.test(s));
const label = text(120);
const items = z.array(text(300)).min(1).max(40);
const url = text(1000).refine(value => {
  if (!/^https:\/\/[^/]/u.test(value) || /[\s\\\u0000-\u001f]/u.test(value)) return false;
  try {
    const target = new URL(value);
    return target.protocol === "https:" && !target.username && !target.password;
  } catch { return false; }
});
const shapes = {
  Text: {text: text(4000)}, Metric: {label, value: text(160)},
  Progress: {label, value: z.number().min(0).max(100)},
  Table: {columns: z.array(label).min(1).max(12),
          rows: z.array(z.array(text(500)).min(1).max(12)).max(60)},
  List: {items}, Chart: {label, values: z.array(z.number().min(-1e12).max(1e12)).min(1).max(5000)},
  Image: {attachment: z.int().positive(), alt: text(300)}, Diagram: {steps: items},
  Input: {name: text(64), label}, Button: {label, message: text(1000)},
  Link: {label: text(160), url},
  Project: {label, status: text(160)}, Task: {label, status: text(160)},
  Agent: {label, status: text(160)},
};
const define = (name, props) => defineComponent({name, props: z.strictObject(props),
  description: name + " for an inline card"});
const leaves = Object.entries(shapes).map(([name, props]) => define(name, props));
const children = entries => z.array(z.union(entries.map(e => e.ref))).min(1).max(12);
const layouts = ["Row", "Column", "Grid"].map(name => define(name, {children: children(leaves)}));
const card = define("Card", {children: children([...leaves, ...layouts])});
export const library = createLibrary({root: "Card", components: [card, ...layouts, ...leaves]});
const schema = library.toJSONSchema();
const names = new Set(Object.keys(schema.$defs));
const buttons = new WeakSet();

// Refuse references, expressions and further statements before parsing. The
// upstream parser still owns argument binding, grammar and type diagnostics.
function bounded(source) {
  if (typeof source !== "string" || source.length > bytes ||
      new TextEncoder().encode(source).length > bytes) return false;
  const start = /^\s*root\s*=\s*(?=Card\s*\()/u.exec(source);
  if (!start) return false;
  const token = /\s+|"(?:[^"\\\r\n]|\\.)*"|[A-Za-z]+(?=\s*\()|-?\d+(?:\.\d+)?|[()[\],]/uy;
  let count = -1, i = start[0].length, previous = "";
  const stack = [];
  while (i < source.length) {
    token.lastIndex = i;
    const hit = token.exec(source);
    if (!hit) return false;
    i = token.lastIndex;
    const t = hit[0];
    if (!t.trim()) continue;
    if (t[0] === '"') {
      try { JSON.parse(t); } catch { return false; }
    }
    // Check adjacency before changing state for the next constructor.
    if (previous === "value" && ![",", ")", "]"].includes(t)) return false;
    previous = [",", "(", "["].includes(t) || /^[A-Za-z]/u.test(t) ? "open" : "value";
    if (/^[A-Za-z]/u.test(t)) {
      if (!names.has(t) || ++count > components) return false;
    } else if (t === "(" || t === "[") {
      stack.push(t === "(" ? ")" : "]");
      if (stack.length > depth) return false;
    } else if (t === ")" || t === "]") {
      if (stack.pop() !== t) return false;
      if (!stack.length) return !source.slice(i).trim();
    }
  }
  return false;
}

function freeze(node) {
  if (node && typeof node === "object") {
    Object.values(node).forEach(freeze);
    Object.freeze(node);
  }
}

export function validate(source, preview = false) {
  if (!bounded(source)) return null;
  try {
    const {root, meta, queryStatements, mutationStatements, stateDeclarations} =
      createParser(schema, "Card").parse(source);
    if (meta.incomplete || meta.statementCount !== 1 || meta.errors.length ||
        meta.orphaned.length || meta.unresolved.length || queryStatements.length ||
        mutationStatements.length || Object.keys(stateDeclarations).length ||
        root?.typeName !== "Card") return null;
    const inputs = new Set(), actions = [];
    let count = -1; // v1 counts components below the card envelope.
    function valid(node, level) {
      if (++count > components || node.type !== "element" || node.partial || node.hasDynamicProps) return false;
      const {typeName: name, props} = node;
      if (name === "Card" || ["Row", "Column", "Grid"].includes(name)) {
        return (name === "Card" ? level === 0 : level === 1) &&
          Object.keys(props).length === 1 && Array.isArray(props.children) &&
          props.children.length > 0 && props.children.length <= 12 &&
          props.children.every(child => valid(child, level + 1));
      }
      if (!Object.hasOwn(shapes, name) || !z.strictObject(shapes[name]).safeParse(props).success) return false;
      if (name === "Table" && props.rows.some(row => row.length !== props.columns.length)) return false;
      if (name === "Input") {
        if (inputs.has(props.name)) return false;
        inputs.add(props.name);
      }
      if (name === "Button") actions.push(node);
      return true;
    }
    if (!valid(root, 0)) return null;
    freeze(root);
    if (!preview) actions.forEach(button => buttons.add(button));
    return root;
  } catch { return null; }
}

// The host must independently authorize the original message and user action.
// This spike has no transport or default action handler.
export function requestAction(button, gate) {
  if (!buttons.has(button) || typeof gate !== "function") return false;
  return gate({kind: "turn", message: button.props.message});
}
