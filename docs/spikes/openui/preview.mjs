import { project } from "./framing.mjs";
import { validate, requestAction } from "./registry.mjs";

function make(tag, text = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function child(parent, index, key, tag) {
  let el = parent.children[index];
  if (el?.dataset.key !== key) {
    const next = make(tag);
    next.dataset.key = key;
    if (el) el.replaceWith(next);
    else parent.append(next);
    el = next;
  }
  return el;
}

function trim(parent, size) {
  while (parent.children.length > size) parent.lastElementChild.remove();
}

function paint(parent, index, item, final, gate) {
  const {typeName: name, props: p, componentId: id} = item;
  const tags = {Input:"label", Button:"button", Progress:"label", Table:"table",
                List:"ol", Diagram:"ol", Chart:"figure"};
  const key = [id, name, p.name || ""].join("/");
  const el = child(parent, index, key, tags[name] || "div");
  el.className = "inline-" + name;
  if (p.children) {
    p.children.forEach((value, i) => paint(el, i, value, final, gate));
    trim(el, p.children.length);
  } else if (name === "Input") {
    child(el, 0, "label", "span").textContent = p.label;
    const field = child(el, 1, "local", "input");
    field.autocomplete = "off";
  } else if (name === "Button") {
    el.type = "button";
    el.textContent = p.label;
    el.disabled = !final || typeof gate !== "function";
    el.onclick = final ? () => requestAction(item, gate) : null;
  } else if (name === "Progress") {
    child(el, 0, "label", "span").textContent = p.label;
    const bar = child(el, 1, "progress", "progress");
    bar.max = 100;
    bar.value = p.value;
  } else if (name === "Table") {
    [p.columns, ...p.rows].forEach((row, i) => {
      const tr = child(el, i, "row", "tr");
      row.forEach((value, j) => {
        const cell = child(tr, j, "cell", i ? "td" : "th");
        if (!i) cell.scope = "col";
        cell.textContent = value;
      });
      trim(tr, row.length);
    });
    trim(el, p.rows.length + 1);
  } else if (name === "List" || name === "Diagram") {
    const entries = p.items || p.steps;
    entries.forEach((value, i) => { child(el, i, "entry", "li").textContent = value; });
    trim(el, entries.length);
  } else if (name === "Chart") {
    child(el, 0, "caption", "figcaption").textContent = p.label;
    child(el, 1, "values", "div").textContent = p.values.join(", ");
  } else if (name === "Link") el.textContent = p.label + " · " + p.url;
  else if (name === "Image") el.textContent = p.alt;
  else if (name === "Text") el.textContent = p.text;
  else el.textContent = p.label + " · " + (p.status ?? p.value);
}

// One instance per assistant message. A fresh message or a non-append
// revision discards the old local state and all live action handles.
export function preview(container, gate) {
  let previous = "", settled = false;
  return function update(raw, done = false) {
    if (settled && done && raw === previous) return;
    if (settled || !raw.startsWith(previous)) container.replaceChildren();
    previous = raw;
    settled = done;
    const blocks = project(raw, done);
    blocks.forEach((block, i) => {
      const part = child(container, i, block.kind, "div");
      if (block.kind === "markdown") {
        part.className = "inline-prose";
        part.textContent = block.raw;
      }
      if (block.kind !== "openui") return;
      const closed = block.state === "closed";
      const final = done && closed;
      const value = closed ? block.source : block.state === "preview" && block.suffix !== null
        ? block.source + block.suffix : "";
      const root = validate(value, !final);
      part.setAttribute("role", "group");
      part.setAttribute("aria-label", done ? "Card" : "Card preview");
      if (root) {
        if (!part.children.length) part.textContent = "";
        paint(part, 0, root, final, gate);
      } else if (done || !part.children.length) {
        part.textContent = done ? "Card incomplete or unsupported." : "Preparing card…";
      }
    });
    trim(container, blocks.length);
  };
}
