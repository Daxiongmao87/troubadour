"""Transient OpenUI framing. Offsets count Unicode code points in the text block."""
from copy import copy
import re

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_PAIRS = {"(": ")", "[": "]", "{": "}"}


class _Lex:
    def __init__(self):
        self.quote = ""
        self.escape = self.invalid = self.comment = False
        self.slash = False
        self.unicode = 0
        self.closers = []

    def line(self, text):
        for char in text:
            previous_slash, self.slash = self.slash, False
            if self.comment:
                if char == "\n":
                    self.comment = False
            elif self.quote:
                if self.unicode:
                    if char not in "0123456789abcdefABCDEF":
                        self.invalid = True
                    self.unicode -= 1
                elif self.escape:
                    self.escape = False
                    if char == "u" and self.quote == '"':
                        self.unicode = 4
                elif char == "\\":
                    self.escape = True
                elif char == self.quote:
                    self.quote = ""
            elif char == "#" or (previous_slash and char == "/"):
                self.comment = True
            elif char in ("'", '"'):
                self.quote = char
            elif char == "/":
                self.slash = True
            elif char in _PAIRS:
                self.closers.append(_PAIRS[char])
            elif char in ")]}" and (not self.closers or self.closers.pop() != char):
                self.invalid = True

    def suffix(self):
        if self.invalid or self.escape or self.unicode:
            return None
        return ("\n" if self.comment else self.quote) + "".join(reversed(self.closers))


class Projection:
    """Commit only complete lines. Revisit the provisional last line on each delta."""

    def __init__(self):
        self.partial = ""
        self.offset = 0
        self.mark = ""
        self.body = 0
        self.lex = None
        self.complete = []
        self.literal_line = False

    def _view(self, end, closed, final):
        suffix = self.lex.suffix()
        if self.lex.invalid or (closed and suffix != ""):
            state = "invalid"
        elif closed:
            state = "closed"
        else:
            state = "incomplete" if final else "preview"
        return {"start": self.body, "end": end, "state": state,
                "suffix": suffix if state == "preview" else None}

    def _line(self, text):
        match = _FENCE.fullmatch(text.removesuffix("\n").removesuffix("\r"))
        if self.mark:
            if (match and match[1].startswith(self.mark) and not match[2].strip()
                    and not (self.lex and self.lex.quote)):
                if self.lex:
                    self.complete.append(self._view(self.offset, True, False))
                self.mark, self.lex = "", None
            elif self.lex:
                self.lex.line(text)
        elif match and not (match[1][0] == "`" and "`" in match[2]):
            self.mark = match[1]
            if match[2].strip() == "openui":
                self.body = self.offset + len(text)
                self.lex = _Lex()
        self.offset += len(text)

    def _consume(self, fragment):
        # Only fence candidates need buffering. Ordinary long lines and
        # quoted strings can advance the lexer once, even across deltas.
        if not self.literal_line:
            candidate = self.partial + fragment
            if re.match(r"^ {0,3}(?:[`~]|$)", candidate) and not (self.lex and self.lex.quote):
                if candidate.endswith("\n"):
                    self.partial = ""
                    self._line(candidate)
                else:
                    self.partial = candidate
                return
            fragment, self.partial = candidate, ""
        if self.lex:
            self.lex.line(fragment)
        self.offset += len(fragment)
        self.literal_line = not fragment.endswith("\n")

    def update(self, delta, final=False):
        lines = delta.split("\n")
        for line in lines[:-1]:
            self._consume(line + "\n")
        if lines[-1]:
            self._consume(lines[-1])
        if final and self.partial:
            self._line(self.partial)
            self.partial = ""
        views = list(self.complete)
        if self.lex:
            if not self.partial:
                return views + [self._view(self.offset, False, final)]
            # A closing marker at the current boundary may turn into
            # literal text when the next fragment arrives.
            match = _FENCE.fullmatch(self.partial.removesuffix("\r"))
            if match and match[1].startswith(self.mark) and not match[2].strip():
                return views + [self._view(self.offset, True, False)]
            preview = copy(self)
            preview.lex = copy(self.lex)
            preview.lex.closers = self.lex.closers.copy()
            preview.lex.line(self.partial)
            views.append(preview._view(self.offset + len(self.partial), False, final))
        return views
