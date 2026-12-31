"""Evidence is a verbatim quote. The tool, not a model, checks that it exists and works out where."""
from __future__ import annotations

import re
from collections.abc import Iterable

MIN_QUOTE = 6  # width without whitespace; anything shorter matches by accident
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _too_short(squashed: str) -> bool:
    """A CJK character says about as much as two Latin ones."""
    return sum(2 if ord(c) > 0x2E7F else 1 for c in squashed) < MIN_QUOTE


class Source:
    """A text that is searched with all whitespace ignored: models re-wrap and re-indent what they quote."""

    def __init__(self, name: str, numbered: Iterable[tuple[int, str]], note: str = "") -> None:
        self.name, self.note = name, note
        chars: list[str] = []
        self.lines: list[int] = []
        for number, line in numbered:
            kept = "".join(line.split())
            chars.append(kept)
            self.lines += [number] * len(kept)
        self.text = "".join(chars)

    def find(self, squashed: str) -> str | None:
        at = self.text.find(squashed)
        return None if at < 0 else f"{self.name}:{self.lines[at]}{self.note}"


def text_source(name: str, text: str) -> Source:
    return Source(name, enumerate(text.split("\n"), start=1))


def diff_sources(diff: str) -> list[Source]:
    """Both sides of every file in a diff, with the real line numbers. The new side of all files comes first."""
    new: dict[str, list[tuple[int, str]]] = {}
    old: dict[str, list[tuple[int, str]]] = {}
    old_name = new_name = ""
    old_line = new_line = old_left = new_left = 0
    for line in diff.split("\n"):
        if old_left > 0 or new_left > 0:  # inside a hunk "--- x" is a deleted line, not a header
            mark, body = line[:1], line[1:]
            if mark == "\\":  # "\ No newline at end of file"
                continue
            if mark != "+":
                old.setdefault(old_name, []).append((old_line, body))
                old_line, old_left = old_line + 1, old_left - 1
            if mark != "-":
                new.setdefault(new_name, []).append((new_line, body))
                new_line, new_left = new_line + 1, new_left - 1
        elif line.startswith("--- "):
            old_name = line[4:].rstrip("\t").removeprefix("a/")
        elif line.startswith("+++ "):
            new_name = line[4:].rstrip("\t").removeprefix("b/")
        elif match := HUNK.match(line):
            old_line, new_line = int(match[1]), int(match[3])
            old_left, new_left = int(match[2] or 1), int(match[4] or 1)
    return [Source(name, lines) for name, lines in new.items()] + \
           [Source(name, lines, "（改動前）") for name, lines in old.items()]


def locate(quote: str, sources: list[Source]) -> str | None:
    """`file:line` of a quote, or None. A quote may have been copied from a diff with the +/- in front of its lines."""
    if found := _locate(quote, sources):
        return found
    lines = quote.strip("\n").split("\n")
    if not any(line[:1] in ("+", "-") for line in lines):
        return None
    # each side on its own: a quote that spans a change exists on neither side as a whole
    sides = [[line[1:] if line[:1] in (mark, " ") else line for line in lines if line[:1] != other]
             for mark, other in (("-", "+"), ("+", "-"))]
    changed = [side for side, mark in zip(sides, "-+", strict=True) if any(line[:1] == mark for line in lines)]
    places = [_locate("\n".join(side), sources) for side in changed]
    return places[0] if all(places) else None


def _locate(quote: str, sources: list[Source]) -> str | None:
    """A quote shortened with an ellipsis counts when every part is in one source."""
    squashed = "".join(quote.split()).strip("`「」“”\"'")
    if _too_short(squashed):
        return None
    for source in sources:
        if found := source.find(squashed):
            return found
    parts = [p for p in re.split(r"…+|\.{3,}", squashed) if p]
    if len(parts) < 2 or any(map(_too_short, parts)):
        return None
    for source in sources:
        places = [source.find(p) for p in parts]
        if all(places):
            return places[0]
    return None
