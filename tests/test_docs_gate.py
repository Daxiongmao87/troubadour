"""scripts/check_docs.py: the deterministic documentation gate.

Every check gets a clean fixture repository that passes, then one mutation at a
time that must fail with the defect named, because a gate that only ever sees
green proves nothing. Expected values, written first: the clean fixture passes
all five checks; each mutation fails exactly the check it targets; prose the
gate must ignore (code spans, fenced blocks, URLs, CHANGELOG history, globs,
line anchors) stays green; and this repository passes.
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_docs  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:200]}")


JOURNEY = {
    "vertices": [{"id": "V1"}, {"id": "V2"}],
    "edges": [
        {"id": "J01-E01", "from": "START", "to": "V1", "expected_before_capture": "x",
         "oracle": "structural", "personas": ["P1"]},
        {"id": "J01-E02", "from": "V1", "to": "V2", "expected_before_capture": "y",
         "oracle": "pixel", "personas": ["P3"]},
    ],
}

BASE = {
    "README.md": (
        "# Fixture\n\n## Setup\n\n## Setup\n\n"
        "See [the guide](docs/guide.md#first-steps), [setup again](#setup-1),\n"
        "[a line range](docs/guide.md#L1-L2) and [the web](https://example.com/x).\n"
        "Code lives in `server/config.py` and `server/`, tests under `tests/*.py`.\n"
        "`[not a link](nowhere.md)` and a URL `https://example.com/a/b`.\n\n"
        "```\n[fenced](missing.md) `server/gone.py`\n```\n"
    ),
    "docs/guide.md": "# Guide\n\n## First steps\n\n<a id=\"custom\"></a>\n",
    "CHANGELOG.md": "# Changelog\n\n- removed `server/old.py`\n",
    "server/config.py": (
        "import os\n\n"
        "def _env(name, default):\n    return os.environ.get(name, default)\n\n"
        "PORT = int(_env(\"TROUBADOUR_PORT\", \"8123\"))\n"
        "URL = _env(\n    \"TROUBADOUR_SEARCH_URL\", \"\"\n)\n"
        "ENV_FILE = os.environ.get(\"TROUBADOUR_ENV_FILE\", \".env\")\n"
        "MSG = f\"TROUBADOUR_PORT must be a number\"\n"
    ),
    "agentcore/builtin_docs.py": (
        "CANONICAL_FILES = (\n    \"README.md\",\n    \"docs/guide.md\",\n)\n"
    ),
    "sandboxctl/manager.py": "import os\nICC = os.getenv('TROUBADOUR_SANDBOX_ICC', 'false')\n",
    ".env.example": (
        "# TROUBADOUR_ENV_FILE=/path names another file (\"\" skips it).\n"
        "TROUBADOUR_PORT=8123\n"
        "# TROUBADOUR_SEARCH_URL=http://127.0.0.1:8888\n"
        "TROUBADOUR_SANDBOX_ICC=false\n"
    ),
    "docs/journeys/J01-flow.json": json.dumps(JOURNEY),
}


def fixture(changes: dict | None = None) -> Path:
    """A throwaway non-git repo: BASE with ``changes`` applied (None deletes)."""
    root = Path(tempfile.mkdtemp(prefix="docsgate-"))
    files = dict(BASE)
    files.update(changes or {})
    for rel, text in files.items():
        if text is None:
            continue
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def failures(changes: dict | None = None) -> dict[str, list[str]]:
    root = fixture(changes)
    try:
        return {k: v for k, v in check_docs.run(root).items() if v}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def only(result: dict, name: str, needle: str) -> bool:
    """Exactly one check failed, it is ``name``, and a problem mentions ``needle``."""
    return list(result) == [name] and any(needle in p for p in result[name])


def test_clean_fixture():
    result = failures()
    check("clean fixture passes every check (code spans, fences, URLs, globs, "
          "line anchors, duplicate headings, CHANGELOG history all ignored)",
          result == {}, result)


def test_links():
    result = failures({"docs/guide.md": "# Guide\n\n## First steps\n\nSee [x](../nope.md).\n"})
    check("links: a link to a missing file fails",
          result == {"links": ["docs/guide.md:5: link to a missing file: ../nope.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## Later steps\n"})
    check("links: a #fragment with no matching heading fails",
          only(result, "links", "#first-steps"), result)
    result = failures({"docs/guide.md": "# Guide\n\n## First `steps`!\n"})
    check("links: punctuation and code marks drop out of a heading's anchor",
          result == {}, result)
    result = failures({"docs/first steps.md": "# Steps\n",
                       "README.md": "# Fixture\n\n[a](docs/first%20steps.md) "
                                    "[b](docs/guide.md#first%2Dsteps)\n"})
    check("links: percent-escapes in a path and a fragment are decoded first",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n[custom](docs/guide.md#custom)\n"})
    check("links: an <a id> anchor answers a fragment", result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## First steps\n\n<a id=\"MyAnchor\"></a>\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#MyAnchor) "
                                    "[b](docs/guide.md#First-Steps)\n"})
    check("links: an <a id> keeps its case; a heading anchor matches any case",
          result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n   ## First steps\n",
                       "README.md": "# Fixture\n\nUse ``[example](missing.md)`` as syntax, "
                                    "``a ` b`` and [real](docs/guide.md#first-steps).\n"})
    check("links: a double-backtick code span is code; a heading indented 1-3 spaces "
          "is a heading", result == {}, result)
    result = failures({"docs/guide(v2).md": "# Guide two\n",
                       "README.md": "# Fixture\n\n\\[example](missing.md) is text; "
                                    "[guide](docs/guide\\(v2\\).md), "
                                    "[same](<docs/guide(v2).md>) and \\\\[bad](gone.md).\n"})
    check("links: \\[ is literal text and a backslash-escaped destination is decoded",
          only(result, "links", "gone.md") and len(result["links"]) == 1, result)
    result = failures({"README.md": "# Fixture\n\nUse `example Markdown:\n[example](missing.md)` "
                                    "here, then [bad](gone.md).\n- item `a\n- item b "
                                    "[bad2](gone2.md) `c\n"})
    check("links: a code span wrapped over two lines is code; a list item starts a new "
          "paragraph", only(result, "links", "gone.md") and len(result["links"]) == 2
          and "missing.md" not in str(result), result)
    result = failures({"README.md": "# Fixture\n\nSee [missing](\n  docs/nope.md\n) and [a long\n"
                                    "name](docs/gone.md), then [fine](\nREADME.md).\n"})
    check("links: a destination or link text on the next line of the paragraph is checked",
          sorted(result.get("links", [])) == ["README.md:3: link to a missing file: docs/nope.md",
                                              "README.md:5: link to a missing file: docs/gone.md"],
          result)
    result = failures({"README.md": "# Fixture\n\nExample HTML:\n\n    <!-- an HTML comment\n\n"
                                    "[broken](missing.md)\n"})
    check("comments: a <!-- shown in indented code opens no comment",
          only(result, "links", "missing.md"), result)
    result = failures({"README.md": "# Fixture\n\n[guide](docs/guide&#46;md#first-steps) "
                                    "[amp](docs/guide.md&#x23;first&#45;steps)\n"})
    check("links: character references in a destination are decoded first", result == {},
          result)
    result = failures({"README.md": "# Fixture\n\n[guide](docs/guide.md \"Example: "
                                    "[missing](missing.md)\") and [t](docs/guide.md "
                                    "'[x](gone.md)') then [bad](nope.md)\n"})
    check("links: a link title is tooltip text, not a link",
          only(result, "links", "nope.md") and len(result["links"]) == 1, result)
    result = failures({"README.md": "# Fixture\n\n[![status](https://example.com/badge.svg)]"
                                    "(missing.md) [![local](docs/gone.svg)](docs/guide.md) "
                                    "[a [b] c](docs/guide.md)\n"})
    check("links: a link wrapping a badge image checks both the link and the image",
          sorted(result.get("links", [])) == ["README.md:3: link to a missing file: docs/gone.svg",
                                              "README.md:3: link to a missing file: missing.md"],
          result)
    result = failures({"docs/guide.md": "# Guide\n\n## First &#115;teps\n"})
    check("links: a character reference in a heading is decoded before the anchor is made",
          result == {}, result)
    result = failures({"docs/first steps.md": "# First\n",
                       "README.md": "# Fixture\n\n[guide][g] [bad][b]\n\n"
                                    "[g]: <docs/first steps.md>\n[b]: <docs/gone file.md>\n"})
    check("links: an <angle-bracketed> reference destination may hold spaces",
          result == {"links": ["README.md:6: link to a missing file: docs/gone file.md"]},
          result)
    result = failures({"README.md": "# Fixture\n\n<pre>\n[example](missing.md)\n\n"
                                    "[more](gone.md)\n</pre>\n\n<div align=\"center\">\n"
                                    "[raw](gone2.md) <a id=\"top\"></a>\n</div>\n\n"
                                    "[real](nope.md) [up](#top)\n"})
    check("html blocks: Markdown inside <pre> or a <div> block is not a link; prose after "
          "is, and an <a id> inside still anchors",
          result == {"links": ["README.md:13: link to a missing file: nope.md"]}, result)
    result = failures({"docs/guide.md": "# Setup\n\n## Setup\n\n## Setup-1\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#setup-1) "
                                    "[b](docs/guide.md#setup-1-1)\n"})
    check("links: a repeated heading's anchor skips one an earlier heading already took",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\nSee [broken][ref].\n\n[ref]:\n  missing.md\n"})
    check("links: a reference definition whose destination wraps to the next line is checked",
          result == {"links": ["README.md:5: link to a missing file: missing.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n<pre>\n<!-- example\n</pre>\n\n"
                                    "[broken](missing.md)\n"})
    check("html blocks: an unclosed <!-- inside <pre> does not hide links after the block",
          result == {"links": ["README.md:7: link to a missing file: missing.md"]}, result)
    result = failures({"docs/guide(v2).md": "# Guide v2\n",
                       "docs/guide.md": "# Guide\n\n## [First steps](guide(v2).md)\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps)\n"})
    check("links: a heading's link with parentheses in its destination slugs as its label",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n> ```text\n> example\n\n"
                                    "[broken](missing.md)\n\n- ```text\n  example\n\n"
                                    "[gone](gone.md)\n"})
    check("fences: an unclosed fence ends with its blockquote or list item",
          result == {"links": ["README.md:6: link to a missing file: missing.md",
                               "README.md:11: link to a missing file: gone.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## _First steps_\n\n## The snake_case_name\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps) "
                                    "[b](docs/guide.md#the-snake_case_name)\n"})
    check("links: underscore emphasis in a heading is not in its anchor; an underscore "
          "inside a word is", result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## [First steps][intro]\n\n"
                                        "## [Later][nope]\n\n## The `[a](b)` syntax\n\n"
                                        "[intro]: ../README.md\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps) "
                                    "[b](docs/guide.md#latornope) [c](docs/guide.md#laternope) "
                                    "[d](docs/guide.md#the-ab-syntax)\n"})
    check("links: a heading's reference link slugs as its text when the label is defined, "
          "and a link in a code span stays literal",
          result == {"links": ["README.md:3: no heading for #latornope in "
                               "docs/guide.md#latornope"]}, result)
    result = failures({"README.md": "# Fixture\n\n[guide][g] and [two][h]\n\n"
                                    "[g]: docs/guide.md \"Example: [missing](missing.md)\"\n"
                                    "[h]: docs/guide.md\n  'Also [gone](gone.md)'\n"})
    check("links: a reference definition's title is text, not a link", result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## <https://example.com>\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#httpsexamplecom)\n"})
    check("links: an autolink in a heading keeps its text in the anchor", result == {}, result)
    result = failures({"README.md": "# Fixture\n\nWrite \\` for a backtick; use "
                                    "`[example](missing.md)` for an example.\n"})
    check("links: an escaped backtick does not open a code span", result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n<a class=\"anchor\" id=\"custom\"></a>\n"
                                        "<a data-id=\"not-one\"></a>\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#custom) "
                                    "[b](docs/guide.md#not-one)\n"})
    check("links: an <a> id after another attribute anchors; data-id does not",
          result == {"links": ["README.md:3: no heading for #not-one in "
                               "docs/guide.md#not-one"]}, result)
    result = failures({"README.md": "# Fixture\n\n> [broken][ref]\n>\n> [ref]: missing.md\n"})
    check("links: a reference definition inside a blockquote is checked",
          result == {"links": ["README.md:5: link to a missing file: missing.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## The `&amp;` entity\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#the-amp-entity)\n"})
    check("links: a character reference inside a heading's code span stays literal",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n- Example:\n\n      [example](missing.md)\n\n"
                                    "  Continued: [real](gone.md)\n"})
    check("indented code: four spaces past a list item's content is code; the item's "
          "own continuation is prose",
          result == {"links": ["README.md:7: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n> Example:\n>\n>     [example](missing.md)\n>\n"
                                    "> Real: [real](gone.md)\n"})
    check("indented code: indentation inside a blockquote counts after the >",
          result == {"links": ["README.md:7: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n> - Item\n>\n>     Continued: [real](gone.md)\n"})
    check("indented code: a quoted list item's continuation is prose",
          result == {"links": ["README.md:5: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\nUse <span title=\"[example](missing.md)\">"
                                    "text</span> and [real](gone.md).\n"})
    check("links: an inline HTML tag's attribute is not a link; prose beside it is checked",
          result == {"links": ["README.md:3: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n[a](<span>)\n"})
    check("links: <...> right after ]( is a destination, not a tag",
          result == {"links": ["README.md:3: link to a missing file: span"]}, result)
    result = failures({"README.md": "# Fixture\n\n> <pre>\n> [example](missing.md)\n> </pre>\n\n"
                                    "> <div>\n> [example](missing.md)\n>\n> [real](gone.md)\n"})
    check("html blocks: an HTML block inside a blockquote is read inside the quote",
          result == {"links": ["README.md:10: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\nExample: `<a id=\"not-real\"></a>`.\n\n"
                                    "[broken](#not-real)\n\n<div>\n`<a id=\"real\"></a>`\n</div>\n\n"
                                    "[ok](#real)\n"})
    check("links: an <a id> shown in a code span is no anchor; in an HTML block it is",
          result == {"links": ["README.md:5: no heading for #not-real in #not-real"]}, result)
    result = failures({"README.md": "# Fixture\n\nExample: `some code\nstill <!-- literal comment`\n\n"
                                    "[broken](missing.md)\n"})
    check("comments: a <!-- inside a code span that wraps a line is text",
          result == {"links": ["README.md:6: link to a missing file: missing.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n- <pre>\n  [example](missing.md)\n  </pre>\n\n"
                                    "  Then [real](gone.md).\n"})
    check("html blocks: an HTML block inside a list item is read inside the item",
          result == {"links": ["README.md:7: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\nSome prose\n[example]: missing.md\n\n"
                                    "[real]: gone.md\n"})
    check("links: a reference definition cannot interrupt a paragraph",
          result == {"links": ["README.md:6: link to a missing file: gone.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n> First steps\n> -----------\n\n> Lazy\n---\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps) "
                                    "[b](docs/guide.md#lazy)\n"})
    check("links: a Setext heading inside a blockquote anchors; a lazy underline does not",
          result == {"links": ["README.md:3: no heading for #lazy in docs/guide.md#lazy"]},
          result)
    result = failures({"docs/guide.md": "# Guide\n\n- First steps\n  -----------\n\n"
                                        "- Not one\n---\n\n[ref]: ../README.md\nLater\n=====\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps) "
                                    "[b](docs/guide.md#later) [c](docs/guide.md#not-one)\n"})
    check("links: a Setext heading in a list item anchors; definitions above one are not "
          "its text",
          result == {"links": ["README.md:3: no heading for #not-one in docs/guide.md#not-one"]},
          result)
    result = failures({"docs/guide.md": "# Guide\n\n## Using ` foo ` now\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#using-foo-now)\n"})
    check("links: a code span's padding spaces in a heading are not in its anchor",
          result == {}, result)
    result = failures({"README.md": "# Example\n    [example](missing.md)\n\n***\n"
                                    "    [example](missing.md)\n\nProse\n    [real](gone.md)\n"})
    check("indented code: follows a heading or thematic break directly; not a paragraph",
          result == {"links": ["README.md:8: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n[a]: missing.md\n\nTitle\n=====\n[b]: gone.md\n\n"
                                    "***\n[c]: lost.md\n\n[x][a] [y][b] [z][c]\n"})
    check("links: a reference definition right after a heading or break is checked",
          result == {"links": ["README.md:2: link to a missing file: missing.md",
                               "README.md:6: link to a missing file: gone.md",
                               "README.md:9: link to a missing file: lost.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## First \\<steps>\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps)\n"})
    check("links: an escaped angle bracket in a heading is text, not a tag",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n> ```text\n> quoted code\n```\n"
                                    "[example](missing.md)\n```\n\n[real](gone.md)\n"})
    check("fences: an unquoted fence after an unclosed quoted one opens a new block",
          result == {"links": ["README.md:9: link to a missing file: gone.md"]}, result)
    result = failures({"README.md": "# Fixture\n\n<custom-element>\n[example](missing.md)\n"
                                    "</custom-element>\n\nProse\n<span>\n[real](gone.md)\n"})
    check("html blocks: a lone tag on its line starts a block, but not inside a paragraph",
          result == {"links": ["README.md:9: link to a missing file: gone.md"]}, result)
    result = failures({"docs/guide.md": "# Guide\n\n> ## First steps\n\n- ## Later\n",
                       "README.md": "# Fixture\n\n[a](docs/guide.md#first-steps) "
                                    "[b](docs/guide.md#later)\n"})
    check("links: a heading inside a blockquote or list item answers a fragment",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n<!--\n[Old guide](docs/retired.md)\n"
                                    "`server/retired.py`\n-->\nText <!-- [x](gone.md) --> "
                                    "and `<!--` in code, then [y](missing.md).\n"})
    check("comments: an HTML comment is not prose; a <!-- in a code span opens none",
          only(result, "links", "missing.md") and len(result["links"]) == 1, result)
    result = failures({"README.md": "# Fixture\n\na <!-- [x](gone.md) --> [ok](README.md) "
                                    "<!-- [y](gone2.md)\n[z](gone3.md) --> [bad](missing.md)\n"})
    check("comments: two comments on a line, one running on, leave only the text between",
          only(result, "links", "missing.md") and len(result["links"]) == 1, result)
    result = failures({"README.md": "# Fixture\n\n[a](/docs/guide.md#first-steps) [b](/README.md)\n"})
    check("links: a /root-relative link resolves from the repository root", result == {}, result)
    result = failures({"README.md": "# Fixture\n\n[a](/docs/nope.md)\n"})
    check("links: a /root-relative link to a missing file fails",
          only(result, "links", "/docs/nope.md"), result)
    result = failures({"README.md": "# Fixture\n\n## Setup\n\n[second](#setup-1)\n"})
    check("links: -1 suffix only exists for a repeated heading",
          only(result, "links", "#setup-1"), result)
    result = failures({"docs/guide.md": "Guide\n=====\n\nFirst steps\n-----------\n"})
    check("links: a Setext heading (text over === or ---) answers a fragment",
          result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\nFirst\nsteps\n---\n"})
    check("links: a Setext heading's anchor is its whole paragraph",
          result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n- First steps\n---\n\n```\nFirst steps\n```\n---\n"})
    check("links: --- under a list item or a fence is a rule, not a heading",
          only(result, "links", "#first-steps"), result)
    result = failures({"README.md": "# Fixture\n\n[x][ref]\n\n[ref]: ../nope.md\n"})
    check("links: a reference definition to a missing file fails",
          only(result, "links", "link to a missing file: ../nope.md"), result)
    result = failures({"README.md": "# Fixture\n\n[x][ref]\n\n  [ref]: <docs/guide.md#later>\n"})
    check("links: a reference definition's #fragment is checked too",
          only(result, "links", "#later"), result)
    result = failures({"README.md": "# Fixture\n\n[x][ref] and a note[^1]\n\n"
                                    "[ref]: docs/guide.md#first-steps \"Guide\"\n"
                                    "[^1]: a footnote, not a link\n"})
    check("links: a valid reference definition and a footnote pass", result == {}, result)
    result = failures({"docs/guide(v2).md": "# Two\n",
                       "README.md": "# Fixture\n\n[a](docs/guide(v2).md \"Two\") "
                                    "[b](<docs/guide(v2).md>) ([c](docs/guide.md))\n"})
    check("links: parentheses in a destination, <...> destinations and a link in "
          "parentheses all resolve", result == {}, result)
    result = failures({"README.md": "# Fixture\n\n[a](docs/gone(v2).md)\n"})
    check("links: a missing file with parentheses is named whole",
          only(result, "links", "missing file: docs/gone(v2).md"), result)
    result = failures({"README.md": "# Fixture\n\n````markdown\n```python\n"
                                    "[example](missing.md) `server/gone.py`\n```\n````\n"
                                    "~~~\n[x](missing.md)\n~~~~\n"})
    check("fences: a ```` block holding a ``` block, and ~~~ closed by ~~~~, stay code",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n```\n``` not a close\n[x](missing.md)\n```\n"
                                    "[y](missing.md)\n"})
    check("fences: a marker with text after it does not close; prose after the close "
          "is checked", only(result, "links", "README.md:7:"), result)
    result = failures({"README.md": "# Fixture\n\nExample:\n\n    [example](missing.md)\n\n"
                                    "\tsee `server/gone.py`\n\nBack to prose.\n"})
    check("indented code: a 4-space or tab block after a blank line is code", result == {},
          result)
    result = failures({"README.md": "# Fixture\n\n> ```markdown\n> [example](missing.md)\n> ```\n\n"
                                    "- Item:\n\n    ```markdown\n    [example](gone.md)\n    ```\n\n"
                                    "- ```\n  [x](gone2.md)\n  ```\n\n[after](missing3.md)\n"})
    check("fences: a fence inside a blockquote or list item is code, and prose after it "
          "is checked", only(result, "links", "missing3.md") and len(result["links"]) == 1,
          result)
    result = failures({"README.md": "# Fixture\n\n- item\n\n    [nested](missing.md)\n\n"
                                    "Paragraph.\n\n    [code](gone.md)\n"})
    check("indented code: an indent inside a list is the list item and is checked",
          only(result, "links", "missing.md") and len(result["links"]) == 1, result)
    result = failures({"README.md": "# Fixture\n\n[a](docs/guide.md?plain=1#first-steps) "
                                    "[b](//example.com/docs) [c](?tab=readme)\n"})
    check("links: a query is not part of the path, and //host is another site",
          result == {}, result)
    result = failures({"README.md": "# Fixture\n\n[a](docs/guide.md?plain=1#later)\n"})
    check("links: the fragment after a query is still checked",
          only(result, "links", "#later"), result)


def test_paths():
    result = failures({"docs/guide.md": "# Guide\n\n## First steps\n\nRun `server/gone.py`.\n"})
    check("paths: a backticked repo path that does not exist fails",
          only(result, "paths", "server/gone.py"), result)
    result = failures({"docs/guide.md": "# Guide\n\n## First steps\n\n"
                                        "`server/config.py:_env` and `server/config.py#L3`\n"})
    check("paths: a path with a :symbol or #anchor suffix is checked by its path",
          result == {}, result)
    result = failures({"docs/guide.md": "# Guide\n\n## First steps\n\n`data/troubadour.db`\n"})
    check("paths: a path under a directory the repo does not track is not checked",
          result == {}, result)
    result = failures({"CHANGELOG.md": "# Changelog\n\n- `server/gone.py` removed\n"})
    check("paths: CHANGELOG.md may name files that are gone (it is history)",
          result == {}, result)
    result = failures({"docs/changelog/1.0.0.md": "# Release notes\n\n- Removed `server/gone.py`\n"})
    check("paths: versioned release notes may name files that are gone", result == {}, result)
    result = failures({"docs/changelog/guide.md": "# Guide\n\nUse `server/gone.py`.\n"})
    check("paths: non-release docs in the archive directory are still checked",
          "paths" in result, result)


def test_canonical():
    result = failures({"docs/guide.md": None})
    check("canonical: a CANONICAL_FILES entry that does not exist fails",
          "canonical" in result and any("docs/guide.md" in p for p in result["canonical"]),
          result)
    check("canonical: a docs module with no CANONICAL_FILES is an error, not a pass",
          raises(lambda: failures({"agentcore/builtin_docs.py": "OTHER = ()\n"})))


def raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def test_config():
    code = BASE["server/config.py"] + "NEW = _env(\"TROUBADOUR_NEW_KNOB\", \"3\")\n"
    result = failures({"server/config.py": code})
    check("config: a setting the runtime reads but .env.example omits fails",
          only(result, "config", "TROUBADOUR_NEW_KNOB is read by the runtime"), result)
    example = BASE[".env.example"] + "TROUBADOUR_GONE=1\n"
    result = failures({".env.example": example})
    check("config: a setting .env.example names but nothing reads fails",
          only(result, "config", "TROUBADOUR_GONE is documented but"), result)
    code = (BASE["server/config.py"] + "# Removed 'TROUBADOUR_OLD' setting.\n"
            "\"\"\"TROUBADOUR_DOC\"\"\"\nWARN = \"see 'TROUBADOUR_MSG'\"\nF = f\"TROUBADOUR_F\"\n")
    result = failures({"server/config.py": code})
    check("config: a name in a comment, docstring, message or f-string is not a read",
          result == {}, result)
    code = BASE["server/config.py"].replace(
        "URL = _env(\n    \"TROUBADOUR_SEARCH_URL\", \"\"\n)\n",
        "# URL = _env('TROUBADOUR_SEARCH_URL', '')\n")
    result = failures({"server/config.py": code})
    check("config: a read left only in a comment leaves the documented setting stale",
          only(result, "config", "TROUBADOUR_SEARCH_URL is documented but"), result)
    example = BASE[".env.example"].replace("TROUBADOUR_PORT=8123", "TROUBADOUR_PORT=80")
    result = failures({".env.example": example})
    check("config: a shown value that differs from the source default fails",
          only(result, "config", "TROUBADOUR_PORT=80 differs from its default '8123'"), result)
    code = (BASE["server/config.py"] + "# Previous value: _env(\"TROUBADOUR_PORT\", \"9000\")\n"
            "\"\"\"Was os.getenv('TROUBADOUR_PORT', '7000').\"\"\"\n")
    result = failures({"server/config.py": code, ".env.example": example})
    check("config: a default left in a comment or docstring does not hide a wrong value",
          only(result, "config", "TROUBADOUR_PORT=80 differs from its default '8123'"), result)
    example = BASE[".env.example"].replace("TROUBADOUR_PORT=8123", "# TROUBADOUR_PORT=80")
    result = failures({".env.example": example})
    check("config: a commented-out value is still held to a non-empty default",
          only(result, "config", "TROUBADOUR_PORT=80 differs"), result)
    example = BASE[".env.example"].replace("# TROUBADOUR_SEARCH_URL=", "TROUBADOUR_SEARCH_URL=")
    result = failures({".env.example": example})
    check("config: an example value for an empty default must be commented out",
          only(result, "config", "show an example commented out"), result)
    for shown in ("export TROUBADOUR_PORT=80", "TROUBADOUR_PORT = 80",
                  "export TROUBADOUR_PORT = '80'"):
        example = BASE[".env.example"].replace("TROUBADOUR_PORT=8123", shown)
        result = failures({".env.example": example})
        check(f"config: {shown!r} is read as the loader reads it and differs from the default",
              only(result, "config", "TROUBADOUR_PORT=80 differs"), result)
    for shown in ('TROUBADOUR_PORT="8123"', "export TROUBADOUR_PORT = '8123'"):
        example = BASE[".env.example"].replace("TROUBADOUR_PORT=8123", shown)
        result = failures({".env.example": example})
        check(f"config: {shown!r} is the default once quotes and export are read",
              result == {}, result)
    code = BASE["server/config.py"].replace(
        "MSG = f\"TROUBADOUR_PORT", "MSG = f\"TROUBADOUR_UNREAD")
    result = failures({"server/config.py": code})
    check("config: a name inside an f-string message is not a setting the runtime reads",
          result == {}, result)
    code = BASE["server/config.py"] + "OTHER = _env(\"TROUBADOUR_PORT\", \"9000\")\n"
    result = failures({"server/config.py": code})
    check("config: a setting given two different defaults is not value-checked",
          result == {}, result)


def test_limits():
    code = BASE["server/config.py"] + "NEW = _env(\"TROUBADOUR_NEW_MAX_ITEMS\", \"3\")\n"
    example = BASE[".env.example"] + "TROUBADOUR_NEW_MAX_ITEMS=3\n"
    result = failures({"server/config.py": code, ".env.example": example,
                       "docs/generation-caps.md": "# Caps\n"})
    check("limits: a limit-like setting with no ledger row fails",
          only(result, "limits", "TROUBADOUR_NEW_MAX_ITEMS reads as a limit"), result)
    ledger = "| `TROUBADOUR_NEW_MAX_ITEMS` | 3 | opt-in | the issue asks for it |\n"
    result = failures({"server/config.py": code, ".env.example": example,
                       "docs/generation-caps.md": ledger})
    check("limits: a ledger row clears it", result == {}, result)
    code = BASE["server/config.py"] + "NEW = _env(\"TROUBADOUR_GREETING\", \"hi\")\n"
    example = BASE[".env.example"] + "TROUBADOUR_GREETING=hi\n"
    result = failures({"server/config.py": code, ".env.example": example})
    check("limits: a setting that does not read as a limit needs no row",
          result == {}, result)


def test_journeys():
    def graph(mutate):
        data = json.loads(json.dumps(JOURNEY))
        mutate(data)
        return {"docs/journeys/J01-flow.json": json.dumps(data)}

    result = failures(graph(lambda d: d["edges"].append(dict(d["edges"][0]))))
    check("journeys: a duplicate edge id fails", only(result, "journeys", "duplicate edge J01-E01"),
          result)
    result = failures(graph(lambda d: d["edges"][1].update(to="V9")))
    check("journeys: an edge to an unknown vertex fails", only(result, "journeys", "'V9'"), result)
    result = failures(graph(lambda d: d["edges"][0].pop("oracle")))
    check("journeys: an edge with no oracle fails", only(result, "journeys", "no oracle"), result)
    result = failures(graph(lambda d: d["edges"][1].pop("id")))
    check("journeys: an edge with no id fails (the journey tooling indexes it)",
          only(result, "journeys", "edge #2 has no id"), result)
    result = failures(graph(lambda d: d["edges"].append("E9")))
    check("journeys: an edge that is not an object fails instead of crashing",
          only(result, "journeys", "edge #3 is not an object"), result)
    result = failures({"docs/journeys/J01-flow.json": "{not json"})
    check("journeys: a file that is not JSON fails instead of crashing",
          only(result, "journeys", "not a journey graph"), result)


def test_main_and_repo():
    root = fixture({"docs/guide.md": "# Guide\n"})
    out = io.StringIO()
    with redirect_stdout(out):
        code = check_docs.main([str(root)])
    shutil.rmtree(root, ignore_errors=True)
    check("main: exits 1 and prints a FAIL line naming the check",
          code == 1 and "FAIL docs/links" in out.getvalue(), out.getvalue()[-200:])
    out = io.StringIO()
    with redirect_stdout(out):
        code = check_docs.main([str(ROOT)])
    check("this repository passes its own documentation gate", code == 0,
          out.getvalue()[-400:])


if __name__ == "__main__":
    for fn in (test_clean_fixture, test_links, test_paths, test_canonical, test_config,
               test_limits, test_journeys, test_main_and_repo):
        fn()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    sys.exit(1 if failed else 0)
