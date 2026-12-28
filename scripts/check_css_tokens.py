#!/usr/bin/env python3
"""check_css_tokens.py - fail on raw colors and sizes outside tokens.css (gh #322).

    python3 scripts/check_css_tokens.py [CSS_DIR]

Every color, radius, font size, line height and space in the stylesheets comes from a
custom property in web/css/tokens.css, so a theme or scale change is made in
one place. This script reads every other stylesheet in CSS_DIR (default
web/css) and reports, per file and line:

  * a color literal anywhere in a declaration: #hex, rgb(), rgba(), hsl(), hsla(),
    hwb(), lab(), lch(), oklab(), oklch(), color(), or a CSS named color
    (transparent and currentColor are keywords, not raw palette values);
  * a non-zero length value (px, rem, em, ch, ex, vw, vh, vmin, vmax, cm, mm,
    in, pt, pc, q; units are case-insensitive) in border-radius, font-size,
    line-height, the font shorthand, padding, margin, gap or box-shadow (and
    their longhands). Unitless line-height is layout and passes.

Widths, heights, offsets and border widths are layout, not scale, and are not
checked. A declaration that truly needs a literal keeps it with a comment on
the same line that says why: ``/* token-exempt: <reason> */``. A marker with
no reason does not count. Exit status 0 when clean, 1 when anything is found.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKENS = "tokens.css"
COLOR = re.compile(
    r"#[0-9a-fA-F]{3,8}\b"
    r"|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(")
NAMED_COLORS = (
    "aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond "
    "blue blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue "
    "cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey "
    "darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon "
    "darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet "
    "deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen "
    "fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew "
    "hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon "
    "lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey "
    "lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey "
    "lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine "
    "mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen "
    "mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin "
    "navajowhite navy oldlace olive olivedrab orange orangered orchid palegoldenrod "
    "palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue "
    "purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen "
    "seashell sienna silver skyblue slateblue slategray slategrey snow springgreen "
    "steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow "
    "yellowgreen"
).split()
NAMED = re.compile(r"(?<![\w.-])(?:" + "|".join(NAMED_COLORS) + r")(?![\w.-])", re.I)
LENGTH = re.compile(
    r"(?<![\w.])-?(\d*\.?\d+)(?:px|rem|em|ch|ex|vw|vh|vmin|vmax|cm|mm|in|pt|pc|q)\b",
    re.I)
SIZED = re.compile(r"^(?:border(?:-[a-z]+)*-radius|font-size|line-height|font|"
                   r"padding(?:-[a-z]+)*|margin(?:-[a-z]+)*|(?:row-|column-)?gap|box-shadow)$")
EXEMPT = re.compile(r"/\*\s*token-exempt:\s*\S[^*]*\*/")
COMMENT = re.compile(r"/\*.*?\*/", re.S)
STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')


def _blank_comments(text: str) -> str:
    """Comments and quoted strings become spaces, newlines kept, line numbers match."""
    def blank(match):
        return re.sub(r"[^\n]", " ", match.group(0))
    # one left-to-right pass: an apostrophe inside a comment ("row's") must
    # not open a string that runs to the next comment's apostrophe and hides
    # every declaration in between, nor a "/*" inside a string open a comment
    return re.sub(f"{COMMENT.pattern}|{STRING.pattern}", blank, text, flags=re.S)


def check_text(text: str) -> list[tuple[int, str, str, str]]:
    """(line, kind, property, value) for each raw value in one stylesheet."""
    exempt_lines = {text.count("\n", 0, m.start()) + 1 for m in EXEMPT.finditer(text)}
    clean = _blank_comments(text)
    found = []
    # Declaration lists are the innermost { ... } bodies (rules, also inside @media).
    for body in re.finditer(r"\{([^{}]*)\}", clean):
        offset = body.start(1)
        for decl in re.finditer(r"([^;]+)", body.group(1)):
            prop, sep, value = decl.group(1).partition(":")
            if not sep:
                continue
            prop = prop.strip().lower()
            line = clean.count("\n", 0, offset + decl.start()) + 1
            # a declaration may span lines: its exemption may sit on any of them
            span = range(line, line + decl.group(1).count("\n") + 1)
            if any(n in exempt_lines for n in span):
                continue
            if COLOR.search(value) or NAMED.search(value):
                found.append((line, "color", prop, " ".join(value.split())))
            if SIZED.match(prop) and any(
                    float(m.group(1)) != 0 for m in LENGTH.finditer(value)):
                found.append((line, "px", prop, " ".join(value.split())))
    return found


def check_dir(css_dir: Path) -> dict[str, list[tuple[int, str, str, str]]]:
    return {p.name: check_text(p.read_text()) for p in sorted(css_dir.glob("*.css"))
            if p.name != TOKENS}


def main(argv: list[str]) -> int:
    css_dir = Path(argv[1]) if len(argv) > 1 else ROOT / "web" / "css"
    results = check_dir(css_dir)
    total = 0
    for name, hits in results.items():
        colors = sum(1 for h in hits if h[1] == "color")
        print(f"{name}: {colors} color, {len(hits) - colors} px")
        for line, kind, prop, value in hits:
            print(f"  {name}:{line}: {kind}: {prop}: {value}")
        total += len(hits)
    print(f"{total} raw value(s) outside {TOKENS}" if total else
          f"clean: every stylesheet takes its colors and sizes from {TOKENS}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
