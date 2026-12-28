"""gh #322: no raw color or size literal outside web/css/tokens.css.

Expected values, written first: the shipped stylesheets report zero raw values
(main at a69ef99 reported 402: 29 colors, 373 px sizes); the checker flags
each kind of literal the issue names, ignores comments, layout sizes and
tokens.css itself, and honours a ``token-exempt`` comment only when it gives a
reason. The fixture checks keep the stylesheet check from passing because
the checker went blind.
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_css_tokens",
                                              ROOT / "scripts" / "check_css_tokens.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def kinds(css: str) -> list[tuple[int, str]]:
    return [(line, kind) for line, kind, _p, _v in mod.check_text(css)]


shipped = mod.check_dir(ROOT / "web" / "css")
hits = {name: found for name, found in shipped.items() if found}
check("1 shipped stylesheets take every color and size from tokens.css",
      not hits and len(shipped) >= 7, hits or f"{len(shipped)} files")

check("2 hex color flagged", kinds(".a { color: #9db8ff; }") == [(1, "color")])
check("3 rgba and hsl flagged",
      kinds(".a { background: rgba(0, 0, 0, 0.78); }\n.b { color: hsl(0 0% 0%); }")
      == [(1, "color"), (2, "color")])
check("4 px in padding, margin, gap, radius, font-size, font and box-shadow flagged",
      [k for _l, k in kinds(
          ".a { padding: 0 8px; margin-top: -2px; gap: 6px; border-top-left-radius: 7px;"
          " font-size: 11.5px; font: 600 12.5px/1.5 var(--mono);"
          " box-shadow: 0 0 0 3px var(--primary-soft); }")] == ["px"] * 7)
check("5 tokens, zero and layout sizes pass",
      kinds(".a { padding: var(--s2) 0; margin: 0px; width: 38px; height: calc(58px + 1em);"
            " border: 1px solid var(--border); color: var(--text); box-shadow: none; }") == [])
check("6 comments ignored",
      kinds("/* was #fff and 12px */\n.a { padding: var(--s3); } /* rgba(0,0,0,.1) */") == [])
check("7 token-exempt with a reason allows the literal",
      kinds(".a { background: #000; /* token-exempt: video letterbox is always black */ }")
      == [])
check("8 token-exempt with no reason does not",
      kinds(".a { background: #000; /* token-exempt: */ }") == [(1, "color")])
check("9 rules inside @media are checked",
      kinds("@media (max-width: 760px) {\n  .a { padding: 4px; }\n}") == [(2, "px")])
check("10 an id selector is not a color", kinds("#abc .a { color: var(--text); }") == [])
check("10a uppercase units, named colors, modern functions and non-px/line-height sizes flagged",
      kinds(".a { margin: 4PX; }\n"
            ".b { color: red; }\n"
            ".c { color: oklch(0.7 0.1 180); }\n"
            ".d { color: lab(50% 20 30); }\n"
            ".e { color: color-mix(in srgb, red 40%, blue); }\n"
            ".f { padding: 1rem; }\n"
            ".g { padding: .5em; }\n"
            ".h { line-height: 20px; }\n"
            ".i { color: color(display-p3 1 0 0); }")
      == [(1, "px"), (2, "color"), (3, "color"), (4, "color"), (5, "color"),
          (6, "px"), (7, "px"), (8, "px"), (9, "color")])
check("10b token-only color-mix, transparent/currentColor and unitless line-height pass",
      kinds(".a { color: color-mix(in srgb, var(--danger) 35%, transparent); }\n"
            ".b { color: currentColor; background: transparent; line-height: 1.5; }\n"
            ".c { content: \"red 4px\"; font-family: var(--font); }") == [])
check("10d an apostrophe in a comment does not hide the rules after it",
      kinds("/* the row's edge */\n.a { padding: 4px; }\n/* the agent's slot */")
      == [(2, "px")])
check("10e a comment opener inside a string does not hide the rules after it",
      kinds(".a { content: \"/*\"; }\n.b { padding: 4px; }") == [(2, "px")])
check("10c uppercase px in a checked property is flagged",
      kinds(".a { border-radius: 4PX; }") == [(1, "px")])

with tempfile.TemporaryDirectory() as tmp:
    (Path(tmp) / "tokens.css").write_text(":root { --x: #fff; --s1: 4px; }")
    (Path(tmp) / "a.css").write_text(".a { color: #fff; }")
    out = mod.check_dir(Path(tmp))
    check("11 tokens.css skipped, other files checked",
          list(out) == ["a.css"] and len(out["a.css"]) == 1, out)
    check("12 the script exits non-zero when something is found",
          mod.main(["x", tmp]) == 1)

fails = RESULTS.count(False)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
