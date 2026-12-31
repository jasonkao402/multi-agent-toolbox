"""Handing work from the agent that wrote it to another one that reviews it, with the user in between.

One folder per task in the main checkout: ai/T001_name/ holds task.md, handoff.md and one review-N.md per round. The
forms carry the instructions, so any agent that can read files can take either side. The tool checks what an agent must
not be trusted with: that nothing is left blank, and who changed what (state.json)."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from roundtable import checks
from roundtable.config import RoundtableError
from roundtable.context import is_process_file
from roundtable.repo import checkout_root, git, main_checkout

HOME = "ai"
NAME_LENGTH = 20
FOLDER = re.compile(r"T(\d+)(?:_.*)?")
VERDICTS = ("做到", "沒做到", "無法確認")
WAIVED = "不用修"  # only for a problem of an earlier round
REPLIES = ("已修", "不同意", "使用者決定不修")
SECTIONS = ("結論", "請使用者決定", "請使用者親自看", "測試可信嗎", "試過的弄壞方式", "問題清單", "沒查到的地方")
FIELDS = ("會發生什麼", "預期與依據", "重現", "位置")

TEMPLATES = Path(__file__).parent / "templates"

COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*")
FENCE = re.compile(r"\s*(`{3,}|~{3,})")
ROW = re.compile(r"\s*\|\s*([AKR][\d-]+)\s*\|(.*)\|\s*")
FINDING = re.compile(r"(R\d+-\d+)\s*\[(BLOCKER|FIX)\]\s*(\S.*)")

# Only in later rounds, so not part of the templates
REPLY_HEAD = """
### 逐條回覆
<!-- A 填：每條以「已修」「不同意」或「使用者決定不修」開頭，再寫改了哪裡，或附上證據。
要修的是程式碼，不是報告：上一輪的 review 檔已經封存，不要改它。 -->
"""

AGAIN = """
R 開頭的是上一輪的問題，「做到」表示已經修好，要重新跑一次重現步驟，不要只看實作者的回覆。
其他條件只要這輪的改動沒有碰到，證據可以寫「沿用第 {last} 輪」。"""


def fill(template: str, **values: object) -> str:
    """A form from templates/. Only the fields named here are replaced: any other braces in a template are plain text."""
    text = (TEMPLATES / template).read_text(encoding="utf-8")
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), text)


def section(text: str, title: str) -> str | None:
    """The body under the first heading that starts with `title`, up to the next heading of the same or a higher level."""
    level, fence, body = 0, "", []
    for line in COMMENT.sub("", text).splitlines():
        if mark := FENCE.match(line):
            fence = "" if fence and mark[1].startswith(fence) else fence or mark[1]
        elif not fence and (heading := HEADING.fullmatch(line)):
            if level and len(heading[1]) <= level:
                break
            if not level and heading[2].startswith(title):
                level = len(heading[1])
                continue
        if level:
            body.append(line)
    return "\n".join(body).strip() if level else None


def acceptance(card: str) -> list[tuple[bool, str]] | None:
    """(ticked, condition) of every condition that is filled in; None when the card has no such section."""
    parsed = checks.parse(card)
    return [(c.checked, c.text) for c in parsed.checks] if parsed.present else None


def kept_behaviour(card: str) -> list[str]:
    return checks.parse(card).kept


def snapshot(checkout: Path) -> dict[str, str]:
    """Hash of every project file, also the new ones that are not in git yet. Ignored and process files do not count."""
    result = {}
    for name in git(checkout, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0"):
        path = checkout / name
        if not name or is_process_file(name):
            continue
        if path.is_symlink():
            result[name] = "link:" + path.readlink().as_posix()
        elif path.is_file():
            result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def differences(old: dict[str, str], new: dict[str, str]) -> list[str]:
    return sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        msg = f"找不到 {path}"
        raise RoundtableError(msg) from None


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def fail(intro: str, problems: Iterable[str]) -> None:
    if lines := [f"  - {p}" for p in problems]:
        raise RoundtableError("\n".join([intro, *lines]))


@dataclass
class Row:
    id: str
    condition: str
    verdict: str = ""
    evidence: str = ""

    def __str__(self) -> str:
        condition = self.condition.replace("|", "｜")  # a pipe would start another column
        return f"| {self.id} | {condition} | {self.verdict} | {self.evidence} |"


def table_rows(review: str) -> Iterable[Row]:
    for line in (section(review, "驗收表") or "").splitlines():
        if m := ROW.fullmatch(line):
            condition, verdict, evidence = [*(cell.strip() for cell in m[2].split("|", 2)), "", ""][:3]
            yield Row(m[1], condition, verdict, evidence)


def read_rows(review: str) -> dict[str, Row]:
    return {row.id: row for row in table_rows(review)}


def matches_table(review: str, expected: dict[str, str]) -> bool:
    rows = list(table_rows(review))
    return (len(rows) == len(expected) and {row.id for row in rows} == expected.keys()
            and all(row.condition == expected[row.id].replace("|", "｜") for row in rows))


def read_findings(review: str) -> list[tuple[str, str, str, str]]:
    """(id, level, title, body) of every problem in the list."""
    body = section(review, "問題清單") or ""
    titles = [m[2] for line in body.splitlines() if (m := HEADING.fullmatch(line)) and FINDING.fullmatch(m[2])]
    return [(*FINDING.fullmatch(title).groups(), section(body, title) or "") for title in titles]


class Task:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.id = path.name.split("_", 1)[0]
        state = path / "state.json"
        self.rounds: list[dict[str, Any]] = json.loads(read(state))["rounds"] if state.exists() else []

    @classmethod
    def find(cls, repo: Path, name: str) -> Task:
        """`name` is an id such as T001, a folder name, or the path of a task folder."""
        given = Path(name)
        if (given / "task.md").is_file():
            return cls(given.resolve())
        home = main_checkout(repo) / HOME
        folders = [p for p in home.glob("T*") if p.is_dir() and name in (p.name, p.name.split("_", 1)[0])]
        if len(folders) != 1:
            msg = f"{home} 裡有 {len(folders)} 個任務符合 {name}" if folders else f"{home} 裡找不到任務 {name}"
            raise RoundtableError(msg)
        return cls(folders[0])

    @property
    def card(self) -> str:
        return read(self.path / "task.md")

    @property
    def title(self) -> str:
        first = next((m[2] for line in self.card.splitlines() if (m := HEADING.fullmatch(line))), "")
        return first.removeprefix(self.id).strip() or self.path.name

    def review_file(self, n: int) -> Path:
        return self.path / f"review-{n}.md"

    def save(self) -> None:
        write(self.path / "state.json", json.dumps({"rounds": self.rounds}, ensure_ascii=False, indent=1) + "\n")


def create(repo: Path, title: str) -> Path:
    """A new task folder with an empty card. Nothing that exists is touched."""
    title = " ".join(title.split())
    slug = re.sub(r"[^\w-]+", "_", title)[:NAME_LENGTH].strip("_-")
    if not slug:
        msg = "任務名稱至少要有一個文字或數字"
        raise RoundtableError(msg)
    home = main_checkout(repo) / HOME
    used = [int(m[1]) for p in (*home.glob("T*"), *home.glob("tasks/T*")) if (m := FOLDER.fullmatch(p.stem))]
    number = f"T{max(used, default=0) + 1:03d}"
    folder = home / f"{number}_{slug}"
    folder.mkdir(parents=True)
    write(folder / ".gitignore", "*\n")  # the folder hides itself, so the repo's own .gitignore stays untouched
    write(folder / "task.md", fill("task.md", id=number, title=title))
    return folder / "task.md"


def check_sealed(task: Task, n: int) -> None:
    """The report of round `n` must be the one the reviewer handed in. A changed one is put back."""
    sealed, path = task.rounds[n - 1].get("review"), task.review_file(n)
    if sealed is None:
        msg = f"第 {n} 輪審查還沒交件：請 B 填完 {path}，再執行 roundtable seal {task.id}"
        raise RoundtableError(msg)
    current = path.read_text(encoding="utf-8", errors="replace") if path.exists() else None
    if current == sealed:
        return
    kept = ""
    if current is not None:
        altered = path.with_suffix(".altered.md")
        write(altered, current)
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        kept = f"，改過的版本留在 {altered.name}"
    write(path, sealed)
    path.chmod(stat.S_IRUSR)
    msg = f"{path.name} 在交件之後被改過，已還原{kept}。要改的是程式碼，不是報告；處理完再執行一次"
    raise RoundtableError(msg)


def open_problems(task: Task, n: int) -> list[tuple[str, str]]:
    """(id, what it says) of everything round `n` left open."""
    review = task.rounds[n - 1]["review"]
    old = [(row.id, row.condition.removeprefix("修好：")) for row in read_rows(review).values()
           if row.id.startswith("R") and row.verdict not in ("做到", WAIVED)]
    return old + [(number, f"[{level}] {title}") for number, level, title, _ in read_findings(review)]


def read_replies(body: str) -> dict[str, str]:
    """What the author answered to each problem."""
    replies: dict[str, str] = {}
    current = ""
    for line in body.splitlines():
        if m := re.match(r"- (R\d+-\d+)\b", line):
            current = m[1]
            replies[current] = ""
        elif current:
            replies[current] += line.strip().removeprefix("- ").removeprefix("回覆：").strip() + "\n"
    return {number: text.strip() for number, text in replies.items()}


@dataclass
class Handoff:
    task: Task
    n: int
    missing: list[str]  # what the author still has to fill in; empty: ready for the reviewer
    warnings: list[str]

    @property
    def prompt(self) -> str:
        return (f"你是審查者 B，負責審查另一個代理的實作。請打開 {self.task.review_file(self.n)}，照開頭的說明審查並填完它。"
                f"任務卡和交接在同一個資料夾：task.md、handoff.md（看第 {self.n} 輪）。不要修改專案的程式碼。")


def hand_off(repo: Path, name: str, base: str | None) -> Handoff:
    """Start a round, or bring the current one up to date as long as the reviewer has not started."""
    task = Task.find(repo, name)
    checkout = checkout_root(repo)
    if checkout_root(task.path) != main_checkout(repo):
        msg = f"{task.path} 不屬於目前的 repo，請在放程式碼的資料夾裡執行"
        raise RoundtableError(msg)
    parsed = checks.parse(task.card)
    conditions = [(c.checked, c.text) for c in parsed.checks]
    if not conditions:
        msg = f"{task.path / 'task.md'} 的「驗收條件」是空的：先寫好並給使用者確認，才能交接"
        raise RoundtableError(msg)

    if task.rounds and "review" not in task.rounds[-1]:
        n = len(task.rounds)
        form = task.review_file(n)
        if form.exists() and digest(read(form)) != task.rounds[-1]["form"]:
            msg = f"B 已經開始填 {form}，不能再改交接內容。等 B 交件（roundtable seal {task.id}）之後再開下一輪"
            raise RoundtableError(msg)
    else:
        n = len(task.rounds) + 1
    if n > 1:
        check_sealed(task, n - 1)
    last = task.rounds[n - 2] if n > 1 else None
    if last is None and any(ticked for ticked, _ in conditions):
        msg = "還沒有審查過，驗收條件不能先打勾：請等使用者看完報告再執行 accept"
        raise RoundtableError(msg)

    if base:
        commit = git(checkout, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
        start = git(checkout, "merge-base", commit, "HEAD").strip()
    elif task.rounds:
        start = task.rounds[-1]["base"]
    else:
        msg = "第一次交接要用 --base 指定從哪裡分出來，例如 --base main"
        raise RoundtableError(msg)

    files = snapshot(checkout)
    untracked = [f for f in git(checkout, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if f in files]
    changed = [f for f in git(checkout, "diff", "--name-only", "--no-renames", "-z", start).split("\0")
               if f and not is_process_file(f)]
    if not changed and not untracked:
        msg = f"從 {start[:12]} 到現在沒有任何改動，沒有東西可以審"
        raise RoundtableError(msg)

    problems = open_problems(task, n - 1) if last else []
    since = differences(last["files"], files) if last else []
    warnings = []
    if last and not since:
        warnings.append(f"第 {n - 1} 輪之後，專案檔案完全沒有改動")
    if last and [c for _, c in conditions] != last["conditions"]:
        warnings.append(f"驗收條件在第 {n - 1} 輪之後改過，請使用者確認是不是自己要改的。原本是：{'；'.join(last['conditions'])}")
    if last and last.get("kinds", parsed.kinds) != parsed.kinds:
        warnings.append(f"第 {n - 1} 輪之後驗收分類改過，請確認原分類：{last['kinds']}")
    if last and parsed.kept != last["kept"]:
        warnings.append(f"「不能壞的既有行為」在第 {n - 1} 輪之後改過。原本是：{'；'.join(last['kept']) or '（空的）'}")
    if last and last.get("touched"):
        warnings.append(f"第 {n - 1} 輪交件時，這些檔案和交接時不同：{'、'.join(last['touched'])}")

    where = shlex.quote(str(checkout))
    branch = git(checkout, "branch", "--show-current").strip() or "（沒有分支）"
    facts = [f"- 程式碼：{checkout}，分支 {branch}",
             f"- 看全部改動：`git -C {where} diff {start[:12]}`",
             f"- 改到的檔案：{'、'.join(changed) or '無'}"]
    if untracked:
        facts.append(f"- 還沒 git add 的新檔（不在 diff 裡，要另外看）：{'、'.join(untracked)}")
    if since:
        facts.append(f"- 第 {n - 1} 輪之後改了：{'、'.join(since)}")
    facts += [f"- ⚠️ {warning}" for warning in warnings]
    begin, end = f"<!-- 以下由工具產生：{n} -->", f"<!-- 以上由工具產生：{n} -->"
    block = "\n".join([begin, *facts, end])

    path = task.path / "handoff.md"
    text = read(path) if path.exists() else f"# {task.id} {task.title}：交接\n"
    if begin in text and end in text:
        text = text[:text.index(begin)] + block + text[text.index(end) + len(end):]
    else:
        text = text.rstrip("\n") + "\n\n" + fill("handoff.md", n=n, now=f"{datetime.now():%Y-%m-%d %H:%M}", facts=block)
        if problems:
            text += REPLY_HEAD + "".join(f"- {number} {what}\n  - 回覆：\n" for number, what in problems)
    write(path, text)

    mine = section(text, f"第 {n} 輪") or ""
    missing = [f"「{title}」還沒填" for title in ("怎麼跑", "沒把握的地方") if not section(mine, title)]
    replies = read_replies(section(mine, "逐條回覆") or "")
    for number, _ in problems:
        reply = replies.get(number, "")
        if not reply.startswith(REPLIES):
            missing.append(f"{number} 的回覆要以「{'」「'.join(REPLIES)}」開頭")
        elif reply.startswith("已修") and not since:
            missing.append(f"{number} 寫了「已修」，但專案檔案從上一輪到現在完全沒有改動")

    rows = [Row(number, f"修好：{what}") for number, what in problems]
    rows += [Row(f"A{i}", condition) for i, (_, condition) in enumerate(conditions, start=1)]
    rows += [Row(f"K{i}", f"沒有弄壞：{what}") for i, what in enumerate(parsed.kept, start=1)]
    form = fill("review.md", id=task.id, title=task.title, n=n, folder=task.path, verdicts="、".join(VERDICTS),
                         waived=f"；使用者決定不修的填「{WAIVED}」" if problems else "",
                         again=AGAIN.format(last=n - 1) if last else "", rows="\n".join(map(str, rows)),
                         seal=f"roundtable seal {shlex.quote(str(task.path))}")
    if missing:
        task.review_file(n).unlink(missing_ok=True)  # an earlier form would invite a review of an unfinished handoff
    else:
        write(task.review_file(n), form)
    task.rounds[n - 1:] = [{"base": start, "checkout": str(checkout), "files": files, "form": digest(form),
                            "conditions": parsed.conditions, "kinds": parsed.kinds, "kept": parsed.kept,
                            "rows": {row.id: row.condition for row in rows}}]
    task.save()
    return Handoff(task, n, missing, warnings)


def review_problems(review: str, n: int, expected: dict[str, str]) -> Iterable[str]:
    """What is wrong with a report as a form. Whether it is right is for the user to judge."""
    for title in SECTIONS:
        if not section(review, title):
            yield f"「{title}」是空的，沒有就寫「無」"
    rows, findings = read_rows(review), read_findings(review)
    for number in expected:
        allowed = (*VERDICTS, WAIVED) if number.startswith("R") else VERDICTS
        row = rows.get(number)
        if row is None:
            yield f"驗收表少了 {number}"
        elif row.verdict not in allowed:
            yield f"{number} 的判定只能是 {'、'.join(allowed)}，現在是「{row.verdict}」"
        elif not row.evidence:
            yield f"{number} 沒有寫證據"
    numbers = [number for number, *_ in findings]
    for number, _, _, body in findings:
        if not number.startswith(f"R{n}-") or numbers.count(number) > 1:
            yield f"問題編號 {number} 要是 R{n}-1、R{n}-2……，而且不能重複"
        for name in FIELDS:
            if not re.search(rf"^\s*[-*]\s*{name}[：:][ \t]*(\S|\n\s*\S)", body, re.MULTILINE):
                yield f"{number} 沒有寫「{name}」"
    listed = section(review, "問題清單") or ""
    headings = [m[2] for line in listed.splitlines() if (m := HEADING.fullmatch(line))]
    for heading in headings:
        if re.match(r"\[?R\d", heading) and not FINDING.fullmatch(heading):
            yield f"問題標題的格式不對：{heading}（要像 R{n}-1 [BLOCKER] 說明）"
    failed = [r.id for r in rows.values() if r.id in expected and r.id[0] != "R" and r.verdict == "沒做到"]
    if failed and not findings:
        yield f"{'、'.join(failed)} 判定「沒做到」，但問題清單裡沒有對應的問題"


def seal(repo: Path, name: str, *, allow_changes: bool = False) -> str:
    return seal_result(repo, name, allow_changes=allow_changes)["summary"]


def seal_result(repo: Path, name: str, *, allow_changes: bool = False) -> dict[str, Any]:
    """Seal once and return the same snapshot for both output modes."""
    task = Task.find(repo, name)
    if not task.rounds:
        msg = f"{task.id} 還沒有交接過"
        raise RoundtableError(msg)
    n, current = len(task.rounds), task.rounds[-1]
    path = task.review_file(n)
    if "review" in current:
        check_sealed(task, n)
        msg = f"第 {n} 輪已經交件過了：{path}"
        raise RoundtableError(msg)
    review = read(path)
    fail(f"{path.name} 還不能交件：", review_problems(review, n, current["rows"]))
    if "kinds" in current and not matches_table(review, current["rows"]):
        raise RoundtableError("驗收表編號重複或條件與交接不符，請還原編號與條件")
    checkout = Path(current["checkout"])
    if not checkout.is_dir():
        msg = f"交接時的程式碼資料夾已經不在：{checkout}"
        raise RoundtableError(msg)
    touched = differences(current["files"], snapshot(checkout))
    if touched and not allow_changes:
        fail("專案檔案和交接時不同。審查者不該改程式碼，也不要留下測試產生的檔案；先告訴使用者，不要自己還原別人的改動。"
             "使用者同意照樣交件時，加上 --allow-changes：", touched)
    write(path, review)  # normalised, so that it reads back as exactly what is stored
    current["review"], current["touched"] = path.read_text(encoding="utf-8"), touched
    path.chmod(stat.S_IRUSR)
    task.save()
    verdicts = [row.verdict for number, row in read_rows(review).items() if number in current["rows"]]
    levels = [level for _, level, _, _ in read_findings(review)]
    counts = [f"{v} {verdicts.count(v)}" for v in (*VERDICTS, WAIVED) if v in verdicts or v in VERDICTS]
    summary = f"{'、'.join(counts)}；BLOCKER {levels.count('BLOCKER')}、FIX {levels.count('FIX')} → {path}"
    return dict(task=task.id, round=n, path=str(path), summary=summary, snapshot=current)
