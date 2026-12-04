"""gh #47: workspace path extraction never reads a path out of an http(s) URL.

The chat UI (``extractWorkspacePaths`` in web/preview.js) and the project
review deliverables (``extract_workspace_paths`` in server/file_preview.py)
scan text for sandbox workspace paths and probe each one. Before #47 both
scanned for ``/workspace/...`` anywhere, so ``https://example.com/workspace/
index.html`` yielded ``/workspace/index.html`` and a local file card could
appear for an external link.

This suite runs the same cases through both extractors (the browser one in
Node, with web/markdown.js and web/preview.js loaded as the page loads them) and checks that they
agree. The cases cover bare and Markdown URLs, query and fragment lookalikes,
punctuation, several links in one message, and genuine local paths beside
them.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:200]}]" if detail and not ok else ""))


CASES: list[tuple[str, str, list[str]]] = [
    ("bare URL with a workspace path segment",
     "Open https://example.com/workspace/index.html", []),
    ("Markdown link destination",
     "See [the demo](https://example.com/workspace/index.html) for details.", []),
    ("Markdown link with title-less query",
     "[docs](https://example.com/home/guest/workspace/a.html?v=2)", []),
    ("query string lookalike",
     "https://example.com/login?next=/workspace/report.html", []),
    ("fragment lookalike",
     "https://example.com/app#/config/workspace/report.html", []),
    ("relative lookalike inside a query",
     "https://example.com/?f=workspace/notes.md&g=artifacts/x.py", []),
    ("artifacts segment in a URL path",
     "https://cdn.example.com/artifacts/chart.png", []),
    ("plain http and upper-case scheme",
     "http://example.com/workspace/a.html and HTTPS://EXAMPLE.COM/workspace/b.htm", []),
    ("angle-bracket autolink and trailing punctuation",
     "(<https://example.com/workspace/a.html>), (https://example.com/workspace/b.html).", []),
    ("several links, no local path",
     "https://a.example/workspace/a.html https://b.example/artifacts/b.html\nhttps://c.example/workspace/c.html", []),
    ("mixed: URL then genuine absolute and relative paths",
     "See https://example.com/workspace/index.html, then open "
     "/home/guest/workspace/index.html and workspace/notes.md.",
     ["/home/guest/workspace/index.html", "workspace/notes.md"]),
    ("mixed: Markdown link label and genuine path in one line",
     "[site](https://example.com/workspace/site.html) built from `/workspace/site.html`",
     ["/workspace/site.html"]),
    ("genuine paths keep their order and drop trailing punctuation",
     "Saved /config/workspace/out.html. Also (artifacts/helper.py) and workspace/a.csv;",
     ["/config/workspace/out.html", "artifacts/helper.py", "workspace/a.csv"]),
    ("genuine path right after a URL on its own line",
     "https://example.com/workspace/index.html\n/home/guest/workspace/report.pdf",
     ["/home/guest/workspace/report.pdf"]),
    ("URL inside quotes, genuine path after it",
     'href="https://example.com/workspace/a.html" saved to "workspace/a.html"',
     ["workspace/a.html"]),
    ("compact table row: Markdown link cell then a genuine path cell",
     "|[Hosted](https://example.com)|/workspace/report.html|",
     ["/workspace/report.html"]),
    ("compact table row: bare URL cell then a genuine path cell",
     "|https://example.com/workspace/a.html|/workspace/notes.md|",
     ["/workspace/notes.md"]),
    ("URL used as a Markdown link label",
     "[https://example.com/workspace/a.html](https://example.com/b) and artifacts/c.py",
     ["artifacts/c.py"]),
    ("bracketed bare URL next to a bracketed genuine path",
     "(see https://example.com/workspace/a.html) (/workspace/b.html)",
     ["/workspace/b.html"]),
    ("empty and whitespace", "   ", []),
]

JS_RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = vm.createContext({});
// The page loads markdown.js (splitUrlTail) before preview.js.
for (const f of process.argv.slice(1)) {
  vm.runInContext(fs.readFileSync(f, 'utf8'), ctx, { filename: f });
}
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(cases.map((t) => ctx.extractWorkspacePaths(t))));
"""


def js_results(texts: list[str]) -> list[list[str]] | None:
    node = shutil.which("node")
    if not node:
        return None
    out = subprocess.run(
        [node, "-e", JS_RUNNER, str(ROOT / "web" / "markdown.js"), str(ROOT / "web" / "preview.js")],
        input=json.dumps(texts), capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-800:])
    return json.loads(out.stdout)


def main() -> int:
    from server.file_preview import extract_workspace_paths

    texts = [c[1] for c in CASES]
    py = [extract_workspace_paths(t) for t in texts]
    for (name, _text, want), got in zip(CASES, py):
        check(f"server extractor: {name}", got == want, f"got={got} want={want}")

    js = js_results(texts)
    if js is None:
        print("SKIP browser extractor [node not on PATH]")
    else:
        for (name, _text, want), got in zip(CASES, js):
            check(f"browser extractor: {name}", got == want, f"got={got} want={want}")
        check("browser and server extractors agree on every case", js == py,
              f"js={js} py={py}")

    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
