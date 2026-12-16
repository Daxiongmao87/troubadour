"""Exercise the preview in a disposable debug WebView with the J13 client."""
import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from preview_test import BEGIN, END, PAGE, ROOT

sys.path.insert(0, str(ROOT.parents[2] / "android" / "qa"))
from cdp import Page


def assets():
    """Read only the installed preview dependencies before receiving requests."""
    paths = [ROOT / name for name in ("preview.mjs", "preview.css", "registry.mjs", "framing.mjs")]
    for package in ("@openuidev/lang-core/dist", "zod"):
        directory = ROOT / "node_modules" / package
        paths.extend(path for path in directory.rglob("*") if path.suffix in {".js", ".mjs"})
    files = {}
    for path in paths:
        if path.is_file() and path.resolve().is_relative_to(ROOT):
            mime = "text/css" if path.suffix == ".css" else "text/javascript"
            files["/" + path.relative_to(ROOT).as_posix()] = (mime, path.read_bytes())
    return files


class Fixture(BaseHTTPRequestHandler):
    files = assets()

    def do_GET(self):
        url = urlsplit(self.path).path
        if url == "/api/android":
            return self.respond("application/json", b'{"web_build":""}')
        if url == "/cards.html":
            return self.respond("text/html", PAGE.encode())
        if url in self.files:
            return self.respond(*self.files[url])
        self.send_error(404)

    def respond(self, mime, data):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def check(page, port):
    origin = page.evaluate("location.origin")
    assert origin in {f"http://{host}:{port}" for host in ("10.0.2.2", "127.0.0.1")}, origin
    page._call("Page.navigate", url=origin + "/cards.html")
    assert page.wait_for("typeof window.update === 'function'"), "preview did not load"
    print(page.evaluate("navigator.userAgent"))
    page.evaluate("""window.stream = (start, rest) => {
      for (let i=0; i<=rest.length; i++) {
        update(start + rest.slice(0,i));
        if (/openui|Card\\(|\\x60/.test(document.body.innerText)) throw Error('raw program');
        if (window.first && (document.activeElement !== first || first.value !== 'Keep my text'))
          throw Error('lost input');
      }
    }""")
    page.evaluate(f"stream('',{json.dumps(BEGIN)})")
    assert page.has("input") and page.evaluate("document.body.innerText.includes('Run')")
    page.evaluate("window.first = document.querySelector('input'); first.focus()")
    page._call("Input.insertText", text="Keep my text")
    page.evaluate(f"stream({json.dumps(BEGIN)},{json.dumps(END)})")
    assert page.evaluate("document.querySelector('button').disabled && proposals.length === 0")
    for _ in range(2):
        page.evaluate(f"update({json.dumps(BEGIN + END)},true)")
        assert page.evaluate("document.activeElement === first && first.value === 'Keep my text'")
    print("PASS every prefix, focus, typed value and repeated completion")
    tree = page._call("Accessibility.getFullAXTree")
    names = {(n["role"]["value"], n["name"]["value"]) for n in tree["nodes"] if "name" in n}
    needed = {("textbox", "Task"), ("progressbar", "Done"), ("button", "Ask")}
    assert needed <= names, needed - names
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # Match the 48 dp target used in J13 at the fixture's initial scale.
    assert page.evaluate("""['input','button'].every(tag => {
      const r = document.querySelector(tag).getBoundingClientRect();
      return Math.min(r.width, r.height) >= 48;
    })""")
    point = page.evaluate("""(() => {
      const button = document.querySelector('button');
      button.scrollIntoView({block:'center'});
      const r = button.getBoundingClientRect();
      return {x:r.x+r.width/2, y:r.y+r.height/2};
    })()""")
    page._call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[point])
    page._call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    assert page.wait_for("proposals.length === 1")
    assert page.evaluate("proposals") == [{"kind": "turn", "message": "Check progress"}]
    print("PASS accessible names, layout, touch target and single host proposal")
    page.evaluate(f"update({json.dumps(BEGIN)},true)")
    assert page.evaluate("!document.querySelector('input') && /incomplete/i.test(document.body.innerText)")
    print("PASS interrupted reply")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int, help="loopback fixture port")
    parser.add_argument("--cdp", type=int, help="forwarded debug port, omit to serve fixtures")
    args = parser.parse_args()
    if args.cdp is None:
        with ThreadingHTTPServer(("127.0.0.1", args.port), Fixture) as server:
            server.serve_forever()
    else:
        client = Page(args.cdp)
        try:
            check(client, args.port)
        finally:
            client.close()
