"""The task-card subset of Markdown. Offsets refer to the unnormalised input."""

import re
from dataclasses import dataclass

from roundtable.config import RoundtableError

HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.+?)\s*")
BOX = re.compile(r" {0,3}[-*+]\s+\[([ xX])\]\s*(.*)")
ITEM = re.compile(r" {0,3}[-*+]\s+(.*)")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
KINDS = {"使用者驗收": "user", "代理驗證": "agent"}


@dataclass(frozen=True)
class Check:
    text: str
    kind: str
    offset: int
    checked: bool


@dataclass
class Card:
    checks: list[Check]
    kept: list[str]
    present: bool

    @property
    def kinds(self):
        return [c.kind for c in self.checks]

    @property
    def conditions(self):
        return [c.text for c in self.checks]


def visible(text):
    offset = 0
    fence = ""
    comment = False
    for raw in text.splitlines(keepends=True):
        start = offset
        offset += len(raw)
        line = raw.rstrip("\r\n")
        if start == 0 and line.startswith("\ufeff"):
            start += 1
            line = line[1:]
        if fence:
            if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*\s*", line):
                fence = ""
            continue
        if not comment and (mark := FENCE.match(line)):
            fence = mark[1]
            continue
        # Keep a source map so even inline comments cannot shift a write.
        pos = 0
        indices = []
        while pos < len(line):
            if comment:
                end = line.find("-->", pos)
                if end < 0:
                    break
                comment = False
                pos = end + 3
            else:
                end = line.find("<!--", pos)
                indices.extend(range(pos, len(line) if end < 0 else end))
                if end < 0:
                    break
                comment = True
                pos = end + 4
        clean = "".join(line[i] for i in indices)
        if mark := FENCE.match(clean):
            fence = mark[1]
        else:
            yield clean, start, indices


def parse(text):
    card = Card([], [], False)
    section = None
    level = 0
    kind = "unknown"
    seen = set()
    for line, start, indices in visible(text):
        if heading := HEADING.fullmatch(line):
            depth = len(heading[1])
            name = re.sub(r"\s+#+$", "", heading[2]).strip()
            if re.fullmatch(r"驗收條件\s*(?:（.*）|\(.*\))", name):
                name = "驗收條件"
            if depth <= level:
                section = None
            if name in ("驗收條件", "不能壞的既有行為"):
                if name in seen or section:
                    raise RoundtableError(f"任務卡標題重複或巢狀：{name}，請核對交接")
                seen.add(name)
                section, level, kind = name, depth, "unknown"
                card.present |= name == "驗收條件"
            elif section:
                kind = KINDS.get(name, "unknown") if depth == level + 1 else "unknown"
            continue
        if section == "驗收條件" and (box := BOX.fullmatch(line)) and box[2].strip():
            card.checks.append(Check(box[2].strip(), kind, start + indices[box.start(1)], box[1] != " "))
        elif section == "不能壞的既有行為" and (item := ITEM.fullmatch(line)) and item[1].strip():
            card.kept.append(item[1].strip())
    return card


def plan(task):
    """Validate the projection before recording a decision or repairing it."""
    path = task.path / "task.md"
    if path.is_symlink():
        raise RoundtableError("拒絕改寫任務卡連結")
    before = path.read_bytes()
    text = before.decode("utf-8")
    card = parse(text)
    r = task.rounds[-1]
    expected = {f"A{i}": c for i, c in enumerate(card.conditions, 1)}
    expected.update({f"K{i}": "沒有弄壞：" + c for i, c in enumerate(card.kept, 1)})
    rows = {k: v for k, v in r.get("rows", {}).items() if not k.startswith("R")}
    if (
        not card.checks
        or card.conditions != r.get("conditions")
        or card.kept != r.get("kept")
        or card.kinds != r.get("kinds", card.kinds)
        or rows != expected
    ):
        raise RoundtableError("任務卡條件或分類與交接不符，請核對並還原當輪條件後重試")
    source = "snapshot" if "kinds" in r else "current_card"
    if source == "current_card":
        users = {c.text for c in card.checks if c.kind == "user"}
        if any(c.kind == "agent" and c.text in users for c in card.checks):
            raise RoundtableError("舊交接缺少分類快照且跨區條件重複，請人工核對")
    if "unknown" in card.kinds:
        source = "unknown"
    changes = {}
    chars = list(text)
    for i, c in enumerate(card.checks, 1):
        if c.kind == "user" and not c.checked and source != "unknown":
            changes[f"A{i}"] = c.text
            chars[c.offset] = "x"
    return before, "".join(chars).encode(), dict(source=source, changes=changes)
