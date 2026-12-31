"""The result as a Markdown report: review.md, or report.md once it is judged."""
from __future__ import annotations

from typing import Any

from roundtable.config import BASELINE
from roundtable.judge import REAL, VERDICTS, Group, Item, groups


def _line(text: str) -> str:
    return " ".join(text.split())


def _authors(group: Group) -> str:
    return "、".join(item.label for item in group.items)


def headline(score: dict[str, Any], *, judged: bool = True) -> str:
    noise = score["NOISE"] + score["bad_quotes"]
    text = f"BLOCKER {score['BLOCKER']}、FIX {score['FIX']}、NOISE {noise}"
    if not judged:
        return f"{text}（評審自評，還沒有人複查）"
    return text if score["new"] is None else f"{text}；{BASELINE} 沒抓到的真問題 {score['new']}"


def _block(group: Group, *, scored: bool) -> list[str]:
    lead = group.lead
    lines = [f"出處：{_authors(group)}{'（新）' if scored and group.new else ''}", f"證據：{'、'.join(lead.evidence)}"]
    lines += [f"裁判：{_line(lead.reason)}"] if lead.reason else []
    return lines + ([f"建議：{_line(lead.suggestion)}"] if lead.suggestion else [])


def to_markdown(meta: dict[str, Any], score: dict[str, Any], items: list[Item], dropped: list[Item]) -> str:
    """meta["judge"] is missing for a run that has only been reviewed: the levels are the reviewers' own."""
    judge = meta.get("judge")
    found = groups(items)
    scored = score["new"] is not None
    lines = [f"# {meta['target']['title']} 評審結果", "", f"**{headline(score, judged=bool(judge))}**", ""]
    if judge:
        lines.append(f"裁判 `{judge['model']}`（{judge['provider']}）看到的是匿名、打散順序的清單；作者與計分由工具還原。")
        lines += ["", *(f"- ⚠️ {note}" for note in judge["notes"])] if judge["notes"] else []
    else:
        lines.append("引文都由工具確認存在，但推論可能是錯的：每一條都要對照程式碼再決定。")
    for verdict in REAL:
        chosen = [g for g in found if g.verdict == verdict]
        lines += ["", f"## {verdict}（{len(chosen)}）"]
        for group in chosen:
            lines += ["", f"### {_line(group.lead.problem)}", *(f"- {line}" for line in _block(group, scored=scored))]
    noise = [item for g in found if g.verdict == "NOISE" for item in g.items] + dropped
    lines += ["", f"## NOISE（{len(noise)}）", "", *(f"- {i.label}：{_line(i.problem)} → {_line(i.reason)}" for i in noise)]
    lines += ["", "## 各評審", "", f"| 評審 | 提出 | {' | '.join(VERDICTS)} | 新 |", "|---|---|---|---|---|---|"]
    for name, n in score["by_author"].items():
        lines.append(f"| {name} | {n['findings']} | {' | '.join(str(n[v]) for v in VERDICTS)} | {n.get('new', '—')} |")
    return "\n".join(lines).rstrip() + "\n"
