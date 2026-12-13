// Derived view of a cumulative assistant text block. Only the original input
// belongs in history. The grammar and component validation remain upstream.
const closer = new Map([["(", ")"], ["[", "]"], ["{", "}"]]);

function lexer() {
  return { quote: "", comment: false, invalid: false, escape: false, unicode: 0, stack: [] };
}

function scan(state, text) {
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (state.comment) {
      if (c === "\n") state.comment = false;
    } else if (state.quote) {
      if (state.unicode) {
        if (!/[0-9a-f]/i.test(c)) state.invalid = true;
        state.unicode--;
      } else if (state.escape) {
        if (state.quote === '"' && c === "u") state.unicode = 4;
        state.escape = false;
      } else if (c === "\\") state.escape = true;
      else if (c === state.quote) state.quote = "";
    } else if (c === "#" || (c === "/" && text[i + 1] === "/")) {
      state.comment = true;
    } else if (c === '"' || c === "'") {
      state.quote = c;
    } else if (closer.has(c)) {
      state.stack.push(closer.get(c));
    } else if (")]}".includes(c) && state.stack.pop() !== c) {
      state.invalid = true;
    }
  }
}

function suffix(state) {
  if (state.invalid || state.escape || state.unicode) return null;
  return (state.comment ? "\n" : state.quote) + [...state.stack].reverse().join("");
}

export function suffixFor(source) {
  const state = lexer();
  scan(state, source);
  return suffix(state);
}

export function project(raw, done = false) {
  const blocks = [];
  let start = 0;
  let fence = null;
  function markdown(end) {
    if (end > start) blocks.push({ kind: "markdown", raw: raw.slice(start, end) });
    start = end;
  }
  function ui(end, bodyEnd, closed) {
    const append = suffix(fence.lex);
    // "closed" describes framing alone. Never infer validity or authorization.
    const state = fence.lex.invalid ? "invalid" : closed
      ? (append === "" ? "closed" : "invalid")
      : done ? "incomplete" : "preview";
    blocks.push({ kind: "openui", raw: raw.slice(start, end),
                  source: raw.slice(fence.body, bodyEnd), state,
                  suffix: state === "preview" ? append : null });
    start = end;
  }
  let pos = 0;
  while (pos < raw.length) {
    const nl = raw.indexOf("\n", pos);
    const end = nl < 0 ? raw.length : nl + 1;
    const line = raw.slice(pos, nl < 0 ? end : nl).replace(/\r$/, "");
    const match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      if (!fence.lex?.quote && match && match[1].startsWith(fence.mark)
          && !match[2].trim()) {
        if (fence.lex) ui(end, pos, true);
        fence = null;
      } else if (fence.lex) {
        scan(fence.lex, raw.slice(pos, end));
      }
    } else if (!done && nl < 0 && /^ {0,3}(`+|~+)[ \t]*(?:o(?:p(?:e(?:n(?:u(?:i)?)?)?)?)?)?[ \t]*$/.test(line)) {
      markdown(pos);
      blocks.push({ kind: "pending", raw: raw.slice(pos) });
      start = end;
    } else if (match && !(match[1][0] === "`" && match[2].includes("`"))) {
      fence = { mark: match[1] };
      if (match[2].trim() === "openui") {
        markdown(pos);
        fence.body = end;
        fence.lex = lexer();
      }
    }
    pos = end;
  }
  if (fence?.lex) ui(raw.length, raw.length, false);
  else markdown(raw.length);
  return blocks;
}
