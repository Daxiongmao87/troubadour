"""Deterministic documentation checks (CONTRIBUTING.md, "Documentation is part
of the definition of done").

    python3 scripts/check_docs.py [ROOT]

Prints one ``PASS``/``FAIL`` line per check, a line per problem under a FAIL,
and exits non-zero on any failure. Standard library only: CI runs it with no
``pip install``, and so can anyone with a checkout.

What it checks, because each is something a reviewer cannot be trusted to
notice by eye and a reader cannot recover from once it is wrong:

* **links**: every relative Markdown link in a tracked ``*.md`` names a file
  that exists, and a ``#fragment`` names a heading (or ``<a id>``) in it.
* **paths**: a repository path quoted in backticks in a doc (``server/x.py``)
  exists. ``CHANGELOG.md`` records history, so it may name files that are gone.
* **canonical**: every file the built-in ``troubadour-docs`` skill serves
  (``agentcore/builtin_docs.py: CANONICAL_FILES``) exists. The skill is the
  agent's own reference; a listed file that is missing is a hole it cannot see.
* **config**: ``.env.example`` is the configuration reference. Every
  ``TROUBADOUR_*`` setting the runtime reads (``server/``, ``agentcore/``,
  ``sandboxctl/``) appears in it; every setting it names is read by the
  runtime; and a value it shows for a setting whose source default in
  ``server/config.py`` is a non-empty literal is that default, so copying the
  file never changes behaviour behind the reader's back. A setting whose
  default is empty may show an example value, commented out.
* **journeys**: ``docs/journeys/J*.json`` are well-formed graphs: unique edge
  ids, edges between known vertices, and an expected result, an oracle and
  personas on every edge.
"""
from __future__ import annotations

import ast
import bisect
import html
import json
import re
import string
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import docs_limits

RUNTIME_DIRS = ("server", "agentcore", "sandboxctl")
CONFIG_MODULE = "server/config.py"
ENV_EXAMPLE = ".env.example"
DOCS_MODULE = "agentcore/builtin_docs.py"
HISTORY_DOCS = {"CHANGELOG.md"}
RELEASE_NOTE_PATH = re.compile(r"docs/changelog/\d+\.\d+\.\d+\.md")
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "data", "shots"}

# [label]( where the label may hold one level of brackets, as a badge's ![alt](img) does
LINK_START_RE = re.compile(
    r"!?\[(?P<label>(?:\\.|[^\[\]\\]|\[(?:\\.|[^\[\]\\])*\])*)\]\(\s*")
# after a destination: an optional "title", 'title' or (title), then the closing )
LINK_CLOSE_RE = re.compile(
    r"""\s*(?:(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))\s*)?\)""")
# an HTML character reference (&#46; &#x2e; &amp;), and a backslash before ASCII punctuation
CHAR_REF = r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});"
CHAR_REF_RE = re.compile(CHAR_REF)
ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])|" + CHAR_REF)
ASCII_PUNCTUATION = frozenset(string.punctuation)  # what a backslash can escape
# CommonMark HTML blocks: <pre>/<script>/<style>/<textarea> run to their closing tag;
# a block-level tag such as <div>, <details> or <table> runs to the next blank line.
# Markdown inside either is shown as written, so links there are not links.
HTML_RAW_START_RE = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:\s|>|$)", re.IGNORECASE)
HTML_RAW_END_RE = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE)
HTML_BLOCK_START_RE = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col"
    r"|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form"
    r"|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem"
    r"|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td"
    r"|tfoot|th|thead|title|tr|track|ul)(?:\s|/?>|$)", re.IGNORECASE)
LIST_ITEM_RE = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])(?:\s|$)")
QUOTE_PREFIX_RE = re.compile(r"^(?: {0,3}> ?)+")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
BACKTICK_RE = re.compile(r"`([^`\s]+)`")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
THEMATIC_BREAK_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
SETEXT_RE = re.compile(r"^ {0,3}(=+|-+)\s*$")
NOT_PARAGRAPH_RE = re.compile(r"^(?: {4}|\t| {0,3}(?:[-*+>|]|\d+[.)]))")
# [label]: dest, where <dest> may hold spaces and a bare dest may not
REF_DEF_RE = re.compile(
    r"^ {0,3}\[([^\]^][^\]]*)\]:\s*(?:<((?:\\.|[^<>\\\n])*)>|([^\s<]\S*))")
# [label]: with its destination on the next line
REF_LABEL_ONLY_RE = re.compile(r"^ {0,3}\[[^\]^][^\]]*\]:[ \t]*$")
HTML_A_TAG_RE = re.compile(r"<a\s[^>]*>", re.IGNORECASE)
# id= or name= anywhere in the tag, but not data-id= and the like
HTML_ANCHOR_ATTR_RE = re.compile(r"(?<![\w-])(?:id|name)\s*=\s*[\"']([^\"']+)[\"']",
                                 re.IGNORECASE)
LINE_FRAGMENT_RE = re.compile(r"^L\d+(?:-L?\d+)?$")
SETTING_RE = re.compile(r"TROUBADOUR_[A-Z0-9_]+")
SETTING_LITERAL_RE = re.compile(r"[\"'](TROUBADOUR_[A-Z0-9_]+)[\"']")
ENV_READERS = {"_env", "os.environ.get", "os.getenv"}


def tracked_files(root: Path) -> list[str]:
    """Repository files, relative and POSIX: git's list, else a filesystem walk.

    The walk is for a checkout without ``.git`` (an unpacked tarball, a test
    fixture); it skips the same untracked directories ``.gitignore`` does.
    """
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root,
                             capture_output=True, text=True, check=True).stdout.strip()
        if Path(top).resolve() == root.resolve():
            out = subprocess.run(["git", "ls-files", "-z"], cwd=root,
                                 capture_output=True, text=True, check=True).stdout
            return sorted(p for p in out.split("\0") if p and (root / p).is_file())
    except (OSError, subprocess.CalledProcessError):
        pass
    found = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_file() and not SKIP_DIRS.intersection(rel.parts):
            found.append(rel.as_posix())
    return sorted(found)


def _fence(line: str, nested: bool):
    """The fence marker on ``line`` and its info string, or None.

    Blockquote ``>`` prefixes and a list marker are container syntax, not
    content, so they are stripped first; inside a list (``nested``) a fence may
    sit at the item's indent, deeper than the usual three spaces.
    """
    content = QUOTE_PREFIX_RE.sub("", line)
    quoted = content != line
    item = LIST_ITEM_RE.match(content)
    if item:
        content = content[item.end():]
    if nested or quoted or item:
        content = content.lstrip()
    match = FENCE_RE.match(content)
    return (match.group(1), match.group(2)) if match else None


def code_spans(text: str, comments: bool = False) -> list[tuple[int, int]]:
    """(start, end) of each code span, found as CommonMark does.

    A backtick run opens a span unless it is escaped (``\\```), and only a run
    of the same length closes it, so ``a ` b`` is one span. Inside a span a
    backslash is literal. A run with no closing run is plain text.
    """
    spans, i, size = [], 0, len(text)
    while i < size:
        if comments and text.startswith("<!--", i):  # with comments: the leftmost wins
            close = text.find("-->", i + 4)
            i = size if close < 0 else close + 3
            continue
        if text[i] == "\\" and i + 1 < size and text[i + 1] in ASCII_PUNCTUATION:
            i += 2  # an escaped character, a backtick included
            continue
        if text[i] != "`":
            i += 1
            continue
        end = i
        while end < size and text[end] == "`":
            end += 1
        close, search = None, end
        while (start := text.find("`", search)) >= 0:
            stop = start
            while stop < size and text[stop] == "`":
                stop += 1
            if stop - start == end - i:
                close = stop
                break
            search = stop
        if close is None:
            i = end  # no closing run: the backticks are text
            continue
        spans.append((i, close))
        i = close
    return spans


def sub_code_spans(text: str, replace) -> str:
    """``text`` with each code span replaced by ``replace(span)``."""
    out, last = [], 0
    for start, end in code_spans(text):
        out += [text[last:start], replace(text[start:end])]
        last = end
    return "".join(out) + text[last:]


def _span_ranges(lines: list[str]) -> list[list[tuple[int, int]]]:
    """Per line, its code-span ranges, found across the paragraph (a span may wrap)."""
    ranges: list[list[tuple[int, int]]] = [[] for _ in lines]
    block: list[int] = []

    def flush():
        joined = "\n".join(lines[i] for i in block)
        offset, starts = 0, []
        for i in block:
            starts.append(offset)
            offset += len(lines[i]) + 1
        for start, end in code_spans(joined, comments=True):
            for i, line_start in zip(block, starts):
                line_end = line_start + len(lines[i])
                if start < line_end and end > line_start:
                    ranges[i].append((max(start, line_start) - line_start,
                                      min(end, line_end) - line_start))
        block.clear()

    for index, line in enumerate(lines):
        body = QUOTE_PREFIX_RE.sub("", line)
        content = _container_content(line)
        alone = FENCE_RE.match(content) or HEADING_RE.match(content)
        if (not body.strip() or alone or LIST_ITEM_RE.match(body)
                or HTML_RAW_START_RE.match(content) or HTML_BLOCK_START_RE.match(content)):
            flush()  # a paragraph ends, or a new block starts here
        if body.strip():
            block.append(index)
            if alone:
                flush()
    flush()
    return ranges


def _uncomment(line: str, in_comment: bool,
               spans: list[tuple[int, int]] | None = None) -> tuple[str, bool]:
    """``line`` without its HTML comment parts, and whether a comment is still open.

    A ``<!--`` or ``-->`` inside a code span is text, not a comment marker.
    ``spans`` are the line's code spans when they were found across lines.
    """
    if spans is None:
        masked = sub_code_spans(line, lambda span: " " * len(span))  # same offsets
    else:
        masked = line
        for start, end in spans:
            masked = masked[:start] + " " * (end - start) + masked[end:]
    kept, i = [], 0
    while True:
        if in_comment:
            end = masked.find("-->", i)
            if end < 0:
                return "".join(kept), True
            i, in_comment = end + 3, False
        else:
            start = masked.find("<!--", i)
            if start < 0:
                kept.append(line[i:])
                return "".join(kept), False
            kept.append(line[i:start])
            i, in_comment = start + 4, True


def _prose_lines(text: str, keep_html: bool = False):
    """(line number, line) outside fenced and indented code blocks and HTML comments.

    Lines of an HTML block are left out too, unless keep_html is set (an
    ``<a id>`` anchor lives in such a block).

    A fence opens with three or more backticks or tildes and closes only with
    the same character, at least as many of it, and nothing after but spaces,
    so a ```` block can show a ``` block inside it. Fences count inside
    blockquotes and list items too. A line indented four spaces (or a tab)
    after a blank line is an indented code block; in a list item it must be
    four spaces past the item's content, since less continues the item.
    Inside a blockquote, indentation counts from after its ``>`` markers.
    """
    fence = html_end = None
    list_indent = 0  # where the latest list item's content starts
    fence_quoted, fence_indent = False, 0  # the container a fence opened in
    quote_list_indent = None  # the same, for a list item inside a blockquote
    html_indent = 0  # the content indent of the list item an HTML block sits in
    nested_fence = indented = in_list = in_comment = html_comment = html_quoted = False
    blank_before = True
    paragraph_open = False  # indented code cannot interrupt a paragraph, but follows any other block
    raw_lines = text.splitlines()
    spans = _span_ranges(raw_lines)
    for number, line in enumerate(raw_lines, 1):
        if fence is not None:
            # a fence with no closing line ends with its blockquote or list item;
            # a line past that container is read anew, even if it is a fence
            if fence_quoted:
                ended = not QUOTE_PREFIX_RE.match(line)
            else:
                ended = bool(line.strip()) and len(line) - len(line.lstrip(" ")) < fence_indent
            if not ended:
                close = _fence(line, nested_fence)
                if (close and close[0][0] == fence[0] and len(close[0]) >= len(fence)
                        and not close[1].strip()):
                    paragraph_open = False
                    fence = None
                continue
            fence = None
        body = QUOTE_PREFIX_RE.sub("", line)  # indentation counts inside a blockquote
        quoted = body != line
        if not quoted:
            quote_list_indent = None
        if not in_comment:  # indented code is code, even if it shows a <!--
            lead = len(body.expandtabs(4)) - len(body.expandtabs(4).lstrip())
            if quoted:
                base = quote_list_indent or 0
            else:
                base = list_indent if in_list else 0
            code = bool(body.strip()) and lead >= base + 4
            if indented and (code or not body.strip()):
                continue
            indented = False
            if code and not paragraph_open:
                indented = True
                continue
        # an HTML block is read inside its blockquote or list item, and ends with it
        target, item_indent = body, 0
        spaces = len(body) - len(body.lstrip(" "))
        html_item = LIST_ITEM_RE.match(body)
        if html_item:
            rest = body[html_item.end():]
            target = rest
            item_indent = len(body) - len(rest.lstrip()) if rest.strip() else html_item.end()
        elif in_list and not quoted and spaces >= list_indent:
            target, item_indent = body[list_indent:], list_indent
        if html_end is not None and (
                (html_quoted and not quoted)
                or (html_indent and body.strip() and spaces < html_indent)):
            html_end, html_comment = None, False
        blank = not body.strip()
        deep = target.startswith(("    ", "\t"))
        if html_end is None and not in_comment and not deep:
            if HTML_RAW_START_RE.match(target):
                html_end = HTML_RAW_END_RE
            elif HTML_BLOCK_START_RE.match(target):
                html_end = "blank"
            elif HTML_TAG_LINE_RE.match(target) and (html_item or not paragraph_open):
                html_end = "blank"  # a lone tag on its line, but not inside a paragraph
            if html_end is not None:
                html_quoted, html_indent = quoted, item_indent
                if html_item:
                    in_list, list_indent = True, item_indent
        if html_end is not None:
            # An HTML block is read before comment markers: a <!-- in it stays
            # in the block and cannot hide what follows the block.
            if html_end == "blank" and blank:
                html_end = None  # the blank line that ends the block is just a blank line
                html_comment = False
            else:
                if html_end != "blank" and html_end.search(line):
                    html_end = None
                kept, html_comment = _uncomment(line, html_comment)
                if html_end is None:
                    html_comment = False
                blank_before = paragraph_open = False
                if keep_html:
                    yield number, kept
                continue
        was_comment = in_comment
        line, in_comment = _uncomment(line, in_comment, spans[number - 1])
        if was_comment and in_comment:
            continue  # the whole line is inside a comment
        blank = not line.strip()
        deep = line.startswith(("    ", "\t"))
        opened = _fence(line, in_list)
        if opened and not (opened[0][0] == "`" and "`" in opened[1]):
            fence = opened[0]
            nested_fence = bool(in_list or QUOTE_PREFIX_RE.match(line) or LIST_ITEM_RE.match(line))
            fence_quoted = bool(QUOTE_PREFIX_RE.match(line))
            item = LIST_ITEM_RE.match(line)
            if item:  # the item's content starts where its fence does
                fence_indent = len(line) - len(line[item.end():].lstrip())
            elif in_list:
                fence_indent = len(line) - len(line.lstrip(" "))
            else:
                fence_indent = 0
            if item:
                in_list, list_indent = True, fence_indent
            blank_before = paragraph_open = False
            continue
        item = LIST_ITEM_RE.match(line)
        if item:
            in_list = True
            rest = line[item.end():]
            list_indent = len(line) - len(rest.lstrip()) if rest.strip() else item.end()
        elif not blank and not deep and (blank_before or HEADING_RE.match(line)):
            in_list = False  # a paragraph or heading after a blank line ends the list
        body = QUOTE_PREFIX_RE.sub("", line)  # comments removed
        if quoted:
            quoted_item = LIST_ITEM_RE.match(body)
            if quoted_item:
                rest = body[quoted_item.end():]
                quote_list_indent = (len(body) - len(rest.lstrip()) if rest.strip()
                                     else quoted_item.end())
            elif body.strip() and not body.startswith(("    ", "\t")) and blank_before:
                quote_list_indent = None
        content = _container_content(line)
        paragraph_open = bool(body.strip()) and not (
            HEADING_RE.match(content) or THEMATIC_BREAK_RE.match(content)
            or (paragraph_open and SETEXT_RE.match(body)))
        blank_before = not body.strip()  # a bare ">" is a blank line in its quote
        yield number, line


def unescape(text: str) -> str:
    """A destination as rendered: backslash escapes and character references decoded."""
    return ESCAPE_RE.sub(lambda m: m.group(1) or html.unescape(m.group()), text)


def inline_targets(line: str) -> list[str]:
    """Destinations of ``[text](dest)`` links: ``<...>`` or balanced parentheses."""
    return [target for _, target in inline_links(line)]


def inline_links(text: str) -> list[tuple[int, str]]:
    """(offset, destination) for each inline link; text may span a paragraph's lines."""
    return [(start, dest) for start, _, _, dest in _links(text)]


def link_text(text: str) -> str:
    """``text`` with each inline link replaced by its label, as it renders."""
    out, last = [], 0
    for start, end, label, _ in _links(text, nested=False):
        bracket = start + (text[start] == "!")
        out += [text[last:bracket], link_text(label)]
        last = end
    return "".join(out) + text[last:]


def _links(text: str, nested: bool = True) -> list[tuple[int, int, str, str]]:
    """(start, end, label, destination) per inline link; nested adds links in labels."""
    targets = []
    position = 0
    while match := LINK_START_RE.search(text, position):
        position = match.start() + 1
        bracket = match.start() + (text[match.start()] == "!")
        backslashes = len(text[:bracket]) - len(text[:bracket].rstrip("\\"))
        if backslashes % 2:
            continue  # \[text](dest) is literal text, not a link
        rest = text[match.end():]
        if rest.startswith("<"):
            end = re.search(r"(?<!\\)(?:\\\\)*>", rest)
            if not end:
                continue
            dest, after = rest[1:end.end() - 1], end.end()
        else:
            depth, chars, escaped = 0, [], False
            for char in rest:
                if not escaped and (char.isspace() or (char == ")" and depth == 0)):
                    break
                if not escaped:
                    depth += {"(": 1, ")": -1}.get(char, 0)
                escaped = char == "\\" and not escaped
                chars.append(char)
            if depth:
                continue
            dest, after = "".join(chars), len(chars)
        close = LINK_CLOSE_RE.match(rest, after)
        if not close:
            continue  # no closing ) after an optional title: not a link
        position = match.end() + close.end()  # a title's text is not searched for links
        label = match.group("label")
        if dest or not nested:
            targets.append((match.start(), position, label, unescape(dest)))
        if nested:  # a badge's image inside the label is a link too
            label_start = match.start("label")
            targets += [(label_start + start, label_start + end, inner, target)
                        for start, end, inner, target in _links(label)]
    return targets


# _text_ or __text__: underscores that open and close emphasis, not ones inside a
# word (snake_case) or escaped (\_)
UNDERSCORE_EMPHASIS_RE = re.compile(
    r"(?<![A-Za-z0-9\\_])(_+)(?=[^\s_])(.+?)(?<![\s\\_])\1(?![A-Za-z0-9_])")


def _strip_underscore_emphasis(text: str) -> str:
    """``text`` without underscore emphasis delimiters."""
    while (stripped := UNDERSCORE_EMPHASIS_RE.sub(r"\2", text)) != text:
        text = stripped  # nested emphasis: __a _b_ c__
    return text


# <scheme:...> or <user@host>: an autolink, shown as its text, not an HTML tag
AUTOLINK_RE = re.compile(
    r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*|[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?)*)>")
# [text][label] and [text][]: a reference link, when its label is defined
REF_LINK_RE = re.compile(r"(?<!\\)\[((?:\\.|[^\[\]\\])*)\]\[((?:\\.|[^\[\]\\])*)\]")


# an inline HTML open or closing tag (CommonMark "raw HTML"); its attributes are not prose
INLINE_TAG_RE = re.compile(
    r"<[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*/?>"
    r"|</[A-Za-z][A-Za-z0-9-]*\s*>")

# a line that is only one complete open or closing tag starts an HTML block too
HTML_TAG_LINE_RE = re.compile(r"^ {0,3}(?:" + INLINE_TAG_RE.pattern + r")[ \t]*$")


def _mask_inline_tags(text: str) -> str:
    """``text`` with inline HTML tags blanked, newlines kept, so offsets still match.

    A tag escaped with a backslash is text, and ``<...>`` right after ``](`` is a
    link's destination, not a tag.
    """
    def blank(match):
        before = text[:match.start()]
        if (len(before) - len(before.rstrip("\\"))) % 2 or re.search(r"\]\(\s*$", before):
            return match.group()
        return "".join("\n" if c == "\n" else " " for c in match.group())
    return INLINE_TAG_RE.sub(blank, text)


def _escaped(text: str, index: int) -> bool:
    """Whether the character at ``index`` follows an odd run of backslashes."""
    before = text[:index]
    return (len(before) - len(before.rstrip("\\"))) % 2 == 1


def _ref_label(label: str) -> str:
    """A reference label as matched: case and runs of whitespace do not count."""
    return " ".join(label.split()).casefold()


def _definitions(block: list[tuple[int, str]]) -> list[tuple[list[int], int, re.Match]]:
    """Reference definitions in a paragraph: (indexes of their lines, line number, match).

    A definition may sit in a blockquote or list item, put its destination on
    the next line, and put its title on the line after that.

    A definition cannot interrupt a paragraph: once prose has started, a line
    that looks like one is text, until a bare ``>`` or a deeper blockquote
    starts a new paragraph.
    """
    found = []
    content = [_container_content(line) for _, line in block]
    depth = [QUOTE_PREFIX_RE.match(line).group().count(">") if QUOTE_PREFIX_RE.match(line)
             else 0 for _, line in block]
    index, prose = 0, False
    while index < len(block):
        number, line, lines = block[index][0], content[index], [index]
        if not line.strip() or (index and depth[index] > depth[index - 1]):
            prose = False  # a new paragraph starts here
        if not line.strip():
            index += 1
            continue
        if (HEADING_RE.match(line) or THEMATIC_BREAK_RE.match(line)
                or (prose and SETEXT_RE.match(line))):
            prose, index = False, index + 1  # a heading or break ends the paragraph
            continue
        if REF_LABEL_ONLY_RE.match(line) and index + 1 < len(block):
            line += " " + content[index + 1].lstrip()  # destination wrapped
            lines.append(index + 1)
        definition = None if prose else REF_DEF_RE.match(line)
        if not definition:
            prose, index = True, index + 1
            continue
        after = lines[-1] + 1
        if (not line[definition.end():].strip() and after < len(block)
                and content[after].lstrip()[:1] in ("\"", "'", "(")):
            lines.append(after)  # its title, on the next line
        found.append((lines, number, definition))
        index = lines[-1] + 1
    return found


def _ref_labels(text: str) -> set[str]:
    """The reference labels a Markdown file defines (``[label]: dest``)."""
    return {_ref_label(definition.group(1))
            for block in _paragraphs(text) for _, _, definition in _definitions(block)}


def slug(heading: str, refs: frozenset[str] | set[str] = frozenset()) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to -.

    ``refs`` are the file's reference labels: ``[text][label]`` renders as text
    only when its label is defined.
    """
    spans: list[str] = []  # code spans are literal: no links, tags or emphasis in them

    def hide(span: str) -> str:
        # a span shows its content: line endings become spaces, and one space is
        # stripped from each end when both ends have one (unless all spaces)
        ticks = len(span) - len(span.lstrip("`"))
        content = span[ticks:-ticks].replace("\n", " ")
        if content.startswith(" ") and content.endswith(" ") and content.strip(" "):
            content = content[1:-1]
        spans.append(content)
        return f"\x00{len(spans) - 1}\x00"

    text = sub_code_spans(heading, hide)
    text = link_text(text)  # [text](url) -> text
    text = REF_LINK_RE.sub(
        lambda m: m.group(1) if _ref_label(m.group(2) or m.group(1)) in refs else m.group(),
        text)
    text = AUTOLINK_RE.sub(r"\1", text)  # <https://x.org> shows its URL
    # a tag shows nothing, but an escaped "\<" is a literal bracket
    text = re.sub(r"<[^>]+>", lambda m: m.group() if _escaped(text, m.start()) else "", text)
    text = _strip_underscore_emphasis(text)
    text = CHAR_REF_RE.sub(lambda m: html.unescape(m.group()), text)  # not inside code
    text = re.sub("\x00(\\d+)\x00", lambda m: spans[int(m.group(1))], text)
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    """Every fragment a Markdown file answers to, duplicates numbered as GitHub does.

    Headings are ATX (``## Title``) or Setext (a paragraph underlined with
    ``===`` or ``---``); a Setext heading's text is the whole paragraph above.
    """
    found: set[str] = set()
    seen: dict[str, int] = {}
    paragraph: list[str] = []
    last = depth = para_indent = item_indent = 0
    blank_before = True
    refs = _ref_labels(text)

    def add(heading: str) -> None:
        # github-slugger: bump the base's counter until the anchor is unused, so
        # "Setup", "Setup", "Setup-1" give setup, setup-1 and setup-1-1
        base = anchor = slug(heading, refs)
        while anchor in seen:
            seen[base] += 1
            anchor = f"{base}-{seen[base]}"
        seen[anchor] = 0
        found.add(anchor)

    # <a id> anchors: in prose with code spans blanked (a tag shown as code is
    # not one), and in HTML blocks as written (a backtick there is just text)
    prose = {number for number, _ in _prose_lines(text)}
    tagged = [line for block in _paragraphs(text) for _, line in block]
    tagged += [line for number, line in _prose_lines(text, keep_html=True)
               if number not in prose]
    for line in tagged:
        for tag in HTML_A_TAG_RE.findall(line):
            found.update(HTML_ANCHOR_ATTR_RE.findall(tag))
    for number, line in _prose_lines(text):
        if number != last + 1:
            paragraph = []  # a fence sat between: no paragraph carries over
        last = number
        match = HEADING_RE.match(_container_content(line))
        # a Setext heading is read inside its blockquote or list item: its
        # underline must sit at the paragraph's quote depth and item indent
        prefix = QUOTE_PREFIX_RE.match(line)
        line_depth = prefix.group().count(">") if prefix else 0
        body = line[prefix.end():] if prefix else line
        spaces = len(body) - len(body.lstrip(" "))
        item = LIST_ITEM_RE.match(body)
        if item:
            rest = body[item.end():]
            item_indent = len(body) - len(rest.lstrip()) if rest.strip() else item.end()
            content, indent = rest.lstrip(), item_indent
            paragraph = []  # a list item starts a new block
        elif item_indent and spaces >= item_indent:
            content, indent = body[item_indent:], item_indent
        else:
            if body.strip() and blank_before:
                item_indent = 0  # a paragraph after a blank line, outside the item
            content, indent = body, 0
        underline = SETEXT_RE.match(content)
        if paragraph and ((line_depth != depth and (line_depth or underline))
                          or (indent != para_indent and underline)):
            paragraph = []  # another container: a new paragraph, not an underline
        blank_before = not body.strip()
        if match:
            add(match.group(2))
            paragraph = []
        elif paragraph and underline:
            # reference definitions that open the paragraph are not heading text
            defined = {index for lines, _, _ in _definitions(list(enumerate(paragraph)))
                       for index in lines}
            text = [part.strip() for index, part in enumerate(paragraph)
                    if index not in defined]
            if text:
                add(" ".join(text))
            paragraph = []
        elif not content.strip() or (not paragraph and NOT_PARAGRAPH_RE.match(content)):
            paragraph = []  # a blank line, or a list, table or code block
        else:
            if not paragraph:
                depth, para_indent = line_depth, indent
            paragraph.append(content)
    return found


def _container_content(line: str) -> str:
    """``line`` without blockquote ``>`` prefixes and a list marker: ``> ## A`` -> ``## A``."""
    content = QUOTE_PREFIX_RE.sub("", line)
    item = LIST_ITEM_RE.match(content)
    return content[item.end():].lstrip() if item else content


def _paragraphs(text: str):
    """Paragraphs of prose as [(line number, line)], code spans blanked.

    Consecutive non-blank lines form a paragraph (a list item or heading starts
    a new one); spans are matched across the whole paragraph, so a span that
    wraps onto the next line is still code.
    """
    def flush(block):
        if not block:
            return
        joined = sub_code_spans(
            "\n".join(line for _, line in block),
            lambda span: "".join("\n" if c == "\n" else " " for c in span))
        yield list(zip((n for n, _ in block), joined.split("\n")))

    block: list[tuple[int, str]] = []
    for number, line in _prose_lines(text):
        starts_block = LIST_ITEM_RE.match(line) or HEADING_RE.match(line)
        if not line.strip() or starts_block or (block and number != block[-1][0] + 1):
            yield from flush(block)
            block = []
            if not line.strip():
                continue
        block.append((number, line))
    yield from flush(block)


def check_links(root: Path, files: list[str]) -> list[str]:
    """Inline links and reference definitions (``[ref]: path#frag``) must resolve."""
    problems = []
    cache: dict[Path, set[str]] = {}
    for rel in files:
        if not rel.endswith(".md"):
            continue
        doc = root / rel
        for block in _paragraphs(doc.read_text(encoding="utf-8", errors="replace")):
            found, definition_lines = [], set()
            for lines, number, definition in _definitions(block):
                definition_lines.update(lines)
                dest = definition.group(2) or definition.group(3)
                if dest:
                    found.append((number, unescape(dest)))
            # a definition's title is text, not links: blank it before scanning
            texts = [" " * len(line) if index in definition_lines else line
                     for index, (_, line) in enumerate(block)]
            joined = _mask_inline_tags("\n".join(texts))
            starts = [0]
            for line in texts[:-1]:
                starts.append(starts[-1] + len(line) + 1)
            # a link's destination may sit on a later line than its text
            found += [(block[bisect.bisect_right(starts, offset) - 1][0], target)
                      for offset, target in inline_links(joined)]
            for number, target in sorted(found, key=lambda item: item[0]):
                problem = _link_problem(root, doc, target, cache)
                if problem:
                    problems.append(f"{rel}:{number}: {problem}")
    return problems


def _link_problem(root: Path, doc: Path, target: str,
                  cache: dict[Path, set[str]]) -> str | None:
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
        return None  # https:, mailto: and the like are not ours to check
    parts = urlsplit(target)
    if parts.netloc:
        return None  # //host/path is another site
    path, fragment = unquote(parts.path), unquote(parts.fragment)  # %20 is a space
    base = root if path.startswith("/") else doc.parent  # /docs/x.md is from the repo root
    dest = (base / path.lstrip("/")).resolve() if path else doc.resolve()
    if path and not dest.exists():
        return f"link to a missing file: {target}"
    if not fragment or dest.suffix != ".md" or LINE_FRAGMENT_RE.match(fragment):
        return None
    if dest not in cache:
        cache[dest] = anchors(dest.read_text(encoding="utf-8", errors="replace"))
    if fragment not in cache[dest] and fragment.lower() not in cache[dest]:
        return f"no heading for #{fragment} in {target}"
    return None


def check_paths(root: Path, files: list[str]) -> list[str]:
    tracked = set(files)
    directories = {p.rsplit("/", 1)[0] for p in files if "/" in p}
    for d in list(directories):
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            directories.add(d)
    tops = {p.split("/", 1)[0] for p in files if "/" in p}
    problems = []
    for rel in files:
        if not rel.endswith(".md") or rel in HISTORY_DOCS or RELEASE_NOTE_PATH.fullmatch(rel):
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        for number, line in _prose_lines(text):
            for token in BACKTICK_RE.findall(line):
                if "://" in token or any(c in token for c in "*?{}<>$|") or "..." in token:
                    continue
                path = re.split(r"[#:]", token, maxsplit=1)[0].rstrip("/.,;)")
                if "/" not in path or path.split("/", 1)[0] not in tops:
                    continue
                if path not in tracked and path not in directories:
                    problems.append(f"{rel}:{number}: names a path that does not exist: {token}")
    return problems


def canonical_files(root: Path) -> list[str]:
    """CANONICAL_FILES read from the source, not imported: the gate needs no deps."""
    tree = ast.parse((root / DOCS_MODULE).read_text(encoding="utf-8"))
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        if "CANONICAL_FILES" in targets and node.value is not None:
            return list(ast.literal_eval(node.value))
    raise ValueError(f"{DOCS_MODULE} defines no CANONICAL_FILES")


def check_canonical(root: Path, files: list[str]) -> list[str]:
    if not (root / DOCS_MODULE).is_file():
        return [f"{DOCS_MODULE} is missing"]
    return [f"{DOCS_MODULE}: CANONICAL_FILES lists {rel}, which does not exist"
            for rel in canonical_files(root) if not (root / rel).is_file()]


def runtime_settings(root: Path, files: list[str]) -> set[str]:
    """Settings named by a string literal that is exactly the name.

    Read from the syntax tree, so a comment, a docstring, an f-string or a
    longer message that mentions a name is not a read; ``_env("TROUBADOUR_X")``,
    ``os.environ.get(...)`` and a name kept in a constant or a tuple are.
    """
    names: set[str] = set()
    for rel in files:
        if not (rel.endswith(".py") and rel.split("/", 1)[0] in RUNTIME_DIRS):
            continue
        source = (root / rel).read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            names.update(SETTING_LITERAL_RE.findall(source))
            continue
        prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        prose |= {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)
                  for part in node.values}
        names.update(node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and id(node) not in prose and SETTING_RE.fullmatch(node.value))
    return names


def source_defaults(root: Path) -> dict[str, str]:
    """Literal defaults in server/config.py; a name given two defaults is left out.

    Only executable calls count (``_env("NAME", "default")`` and the
    ``os.environ.get`` / ``os.getenv`` forms), read from the syntax tree, so a
    call left in a comment or a docstring cannot change the expected default.
    """
    found: dict[str, set[str]] = {}
    tree = ast.parse((root / CONFIG_MODULE).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and ast.unparse(node.func) in ENV_READERS
                and len(node.args) == 2 and not node.keywords):
            continue
        name, default = node.args
        if (isinstance(name, ast.Constant) and isinstance(name.value, str)
                and SETTING_RE.fullmatch(name.value)
                and isinstance(default, ast.Constant) and isinstance(default.value, str)):
            found.setdefault(name.value, set()).add(default.value)
    return {name: values.pop() for name, values in found.items() if len(values) == 1}


def assignment(line: str):
    """(commented, name, value) for a setting line, parsed as the loader does.

    ``server/config.py: _load_env_file`` accepts an ``export`` prefix, spaces
    around ``=`` and one layer of quotes, so the gate reads a value the same
    way: ``TROUBADOUR_PORT="8123"`` is the default and ``export
    TROUBADOUR_PORT = 80`` is not. A commented line is an example only when its
    value is one token; ``# TROUBADOUR_X=/path names a file`` is prose.
    """
    text = line.strip()
    commented = text.startswith("#")
    if commented:
        text = text.lstrip("#").strip()
    if text.startswith("export "):
        text = text[len("export "):].lstrip()
    key, sep, value = text.partition("=")
    key, value = key.strip(), value.strip()
    if not sep or not re.fullmatch(r"TROUBADOUR_[A-Z0-9_]+", key):
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    elif commented and re.search(r"\s", value):
        return None
    return commented, key, value


def check_config(root: Path, files: list[str]) -> list[str]:
    for required in (ENV_EXAMPLE, CONFIG_MODULE):
        if not (root / required).is_file():
            return [f"{required} is missing"]
    example = (root / ENV_EXAMPLE).read_text(encoding="utf-8")
    documented = set(SETTING_RE.findall(example))
    read = runtime_settings(root, files)
    problems = [f"{ENV_EXAMPLE}: {name} is read by the runtime but not documented"
                for name in sorted(read - documented)]
    problems += [f"{ENV_EXAMPLE}: {name} is documented but nothing in "
                 f"{', '.join(RUNTIME_DIRS)} reads it"
                 for name in sorted(documented - read)]
    defaults = source_defaults(root)
    for number, line in enumerate(example.splitlines(), 1):
        parsed = assignment(line)
        if not parsed or parsed[1] not in defaults:
            continue
        commented, name, value = parsed
        default = defaults[name]
        if value == default or (commented and default == ""):
            continue
        if default == "":
            problems.append(f"{ENV_EXAMPLE}:{number}: {name}={value} is set, but its "
                            f"default is empty; show an example commented out")
        else:
            problems.append(f"{ENV_EXAMPLE}:{number}: {name}={value} differs from its "
                            f"default {default!r} in {CONFIG_MODULE}")
    return problems


def check_limits(root: Path, files: list[str]) -> list[str]:
    return docs_limits.check(root, runtime_settings(root, files))


def check_journeys(root: Path, files: list[str]) -> list[str]:
    problems = []
    for rel in files:
        if not re.fullmatch(r"docs/journeys/J[^/]*\.json", rel):
            continue
        try:
            graph = json.loads((root / rel).read_text(encoding="utf-8"))
            vertices = {v["id"] for v in graph["vertices"]} | {"START"}
            edges = graph["edges"]
        except (ValueError, KeyError, TypeError) as exc:
            problems.append(f"{rel}: not a journey graph ({exc.__class__.__name__}: {exc})")
            continue
        seen: set[str] = set()
        for number, edge in enumerate(edges, 1):
            if not isinstance(edge, dict):
                problems.append(f"{rel}: edge #{number} is not an object")
                continue
            eid = edge.get("id")
            if not isinstance(eid, str) or not eid:
                # The journey tooling indexes edge["id"]; a placeholder would
                # pass here and crash tests/journey_report.py later.
                problems.append(f"{rel}: edge #{number} has no id")
                eid = f"edge #{number}"
            elif eid in seen:
                problems.append(f"{rel}: duplicate edge {eid}")
            seen.add(eid)
            for end in ("from", "to"):
                if edge.get(end) not in vertices:
                    problems.append(f"{rel}: {eid} {end} unknown vertex {edge.get(end)!r}")
            for key in ("expected_before_capture", "oracle", "personas"):
                if not edge.get(key):
                    problems.append(f"{rel}: {eid} has no {key}")
    return problems


CHECKS = (
    ("links", "relative links and #anchors in docs resolve", check_links),
    ("paths", "repository paths named in docs exist", check_paths),
    ("canonical", "every file the built-in docs skill serves exists", check_canonical),
    ("config", ".env.example matches the settings the runtime reads", check_config),
    ("limits", "every limit-like setting has a ledger row with its evidence", check_limits),
    ("journeys", "journey maps are well-formed graphs", check_journeys),
)


def run(root: Path) -> dict[str, list[str]]:
    files = tracked_files(root)
    return {name: fn(root, files) for name, _, fn in CHECKS}


def main(argv: list[str]) -> int:
    root = Path(argv[0] if argv else Path(__file__).resolve().parent.parent)
    results = run(root)
    failed = 0
    for name, description, _ in CHECKS:
        problems = results[name]
        print(f"{'FAIL' if problems else 'PASS'} docs/{name}: {description}")
        for problem in problems:
            print(f"  {problem}")
        failed += bool(problems)
    print(f"TOTAL {len(CHECKS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
