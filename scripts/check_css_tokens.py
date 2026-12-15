#!/usr/bin/env python3
"""check_css_tokens.py - fail on raw colors and sizes outside tokens.css (gh #322).

    python3 scripts/check_css_tokens.py [CSS_DIR]

Every color, radius, font size and space in the stylesheets comes from a
custom property in web/css/tokens.css, so a theme or scale change is made in
one place. This script reads every other stylesheet in CSS_DIR (default
web/css) and reports, per file and line:

  * a color literal anywhere in a declaration: #hex, rgb(), rgba(), hsl(), hsla();
  * a non-zero px value in border-radius, font-size, the font shorthand,
    padding, margin, gap or box-shadow (and their longhands).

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
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(")
PX = re.compile(r"(?<![\w.])-?(\d*\.?\d+)px\b")
SIZED = re.compile(r"^(?:border(?:-[a-z]+)*-radius|font-size|font|padding(?:-[a-z]+)*"
                   r"|margin(?:-[a-z]+)*|(?:row-|column-)?gap|box-shadow)$")
EXEMPT = re.compile(r"/\*\s*token-exempt:\s*\S[^*]*\*/")
COMMENT = re.compile(r"/\*.*?\*/", re.S)


def _blank_comments(text: str) -> str:
    """Comments become spaces, newlines kept, so line numbers still match."""
    return COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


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
            if COLOR.search(value):
                found.append((line, "color", prop, " ".join(value.split())))
            if SIZED.match(prop) and any(float(m.group(1)) != 0 for m in PX.finditer(value)):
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
