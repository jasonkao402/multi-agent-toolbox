"""Terminal views. Keep measurement and persistence outside the renderers."""

import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from unicodedata import combining, east_asian_width

from roundtable import reports, usage
from roundtable.config import BASELINE

ROLES = {"implementer": "實作", "reviewer": "審查"}
MARKS = {"沒做到": ("✗", "未過", "31"), "無法確認": ("?", "待確認", "33"), "做到": ("✓", "通過", "32")}


def highlight(text, color="1;36"):
    if "NO_COLOR" in os.environ or not sys.stdout.isatty() or os.environ.get("TERM") == "dumb":
        return text
    return f"\033[{color}m{text}\033[0m"


def width(text):
    return sum(2 if east_asian_width(c) in "WF" else 1 for c in text if not combining(c))


def table(rows):
    sizes = [max(width(cell) for cell in column) for column in zip(*rows, strict=True)]
    for row in rows:
        cells = []
        for i, cell in enumerate(row):
            pad = " " * (sizes[i] - width(cell))
            cells.append(pad + cell if i else cell + pad)
        print("  ".join(cells))


def matrix(rounds):
    """Each round maps acceptance IDs to verdicts. Missing checks have no verdict."""
    counts = Counter(v for group in rounds.values() for v in group.values())
    n = counts.total()
    if not n:
        return
    if n <= 4:
        print(
            "   ".join(
                f"R{r} " + "  ".join(highlight(f"{MARKS[v][0]} {key} {MARKS[v][1]}", MARKS[v][2]) for key, v in group.items())
                for r, group in rounds.items()
            )
        )
        return
    print(
        f"{n} 項  "
        + "   ".join(highlight(f"{mark} {label} {counts[v]}", color) for v, (mark, label, color) in MARKS.items() if counts[v])
    )
    keys = sorted({k for group in rounds.values() for k in group}, key=lambda k: int(k[1:]))
    for i in range(0, len(keys), 6):
        columns = keys[i : i + 6]
        size = max(map(len, columns))

        def line(label, cells):
            print(label + " " * (6 - width(label)) + "  ".join(("   " if j == 3 else "") + c for j, c in enumerate(cells)))

        line("輪次", [k.ljust(size) for k in columns])
        for r, group in rounds.items():
            cells = []
            for k in columns:
                mark, _, color = MARKS.get(group.get(k), ("·", "", "2"))
                cells.append(highlight(mark.ljust(size), color))
            line(f"R{r}", cells)


def amounts(rows):
    known = [n for row in rows if (n := usage.total(row)) is not None]
    if not known:
        return "未知"
    suffix = f"（已知 {len(known)}/{len(rows)}）" if len(known) < len(rows) else ""
    return f"{sum(known):,}{suffix}"


def overview(data):
    status, color = {"accepted": ("✓ 已接受", "32"), "unresolved": ("○ 未結案", "33"), "abandoned": ("已放棄", "33")}[
        data["status"]
    ]
    title = data["title"]
    if title.startswith("_"):
        print(data["task"] + title, highlight(status, color))
    else:
        print(data["task"], highlight(status, color), "·", title)
    legacy = 0
    for message in sorted(data["warnings"], key=lambda w: not w.startswith("已接受")):
        if message.endswith("輪缺分類快照，沿用保守判定"):
            legacy += 1
        elif not message.startswith("部分用量尚未確認"):
            print(highlight("! " + message, "33"))
    verdicts = {"passed": MARKS["做到"], "failed": MARKS["沒做到"], "inconclusive": MARKS["無法確認"], None: ("○", "待審", "33")}
    rounds = data["rounds"]
    if not rounds:
        print("○ 尚無交接輪次")
    common = defaultdict(list)
    labels = []
    models = defaultdict(set)
    for e in data["events"] + data["usage"]:
        if e.get("model") and e.get("role"):
            models[e["round"], e["role"]].add(reports.model_name(e["model"]))
    for row in rounds:
        n = row["round"]
        mark, label, color = verdicts[row["review"]]
        labels.append(highlight(f"R{n} {mark} {label}", color))
        for model in sorted(models[n, "implementer"] & models[n, "reviewer"]):
            common[model].append(f"R{n}")
    if len(labels) > 8:
        print(f"共 {len(labels)} 輪，收合前 {len(labels) - 4} 輪 → --verbose")
        labels = labels[-4:]
    for i in range(0, len(labels), 4):
        print("審查  " + " → ".join(labels[i : i + 4]))
    if rounds:
        independent = {True: "不同代理", False: "代理重疊", None: "代理未知"}[data["independent"]]
        print(f"末輪{independent}  ·  返工 {data['rework_rounds']} 輪  ·  接手 {data['takeovers']} 次")
    for model, ids in common.items():
        print(highlight(f"! {'、'.join(ids)} 實作與審查使用同一模型  {model}", "33"))
    elapsed = data["elapsed_seconds"]
    print("耗時", f"{elapsed:,.1f} 秒" if elapsed is not None else "未知")
    rows = data["usage"]
    if rows:
        confirmed = sum(bool(r.get("complete")) for r in rows)
        print(f"觀測用量  {amounts(rows)} tokens  ·  已確認完整 {confirmed}/{len(rows)} 筆")
        for role, label in ROLES.items():
            subset = [r for r in rows if r["role"] == role]
            if subset:
                print(f"  {label}  {len(subset):>3} 筆  {amounts(subset)} tokens")
    if legacy:
        print(f"i {legacy} 輪缺分類快照，沿用保守判定")
    print(f"明細  {len(data['events'])} 個事件  → --events / --usage / --verbose / --json")


def fraction(metric):
    return f"{metric['numerator']}/{metric['sample']}" if metric["sample"] else "未知"


def stats(data, expand):
    s = data["summary"]
    print(highlight(f"共 {s['tasks']} 件"), f" ·  已接受 {s['accepted']}  ·  放棄 {s['abandoned']}  ·  未結案 {s['unresolved']}")
    pending = data["unresolved_tasks"]
    if pending:
        shown = pending if expand else pending[:4]
        rest = f"（另 {len(pending) - 4} 件，--all 展開）" if len(shown) < len(pending) else ""
        print(highlight(f"○ {'、'.join(shown)}{rest}  → roundtable report {pending[0]}", "33"))
    independent = f"{s['independently_accepted']}/{s['accepted']} 件" if s["accepted"] else "無樣本"
    print(
        f"完成率 {fraction(s['completion_rate'])}  ·  首審通過 {fraction(s['first_pass_rate'])}  ·  獨立審查後接受 {independent}"
    )
    groups = sorted(data["groups"], key=lambda g: -g["tasks"])
    notes = []
    if groups:
        print(f"{data['group_by']} 共 {len(groups)} 組，任務可能跨組重複計入")
        rows = [["分組", "件數", "已接受", "未結案", "首審通過"]]
        shown_groups = groups if expand else groups[:4]
        for g in shown_groups:
            name = g["key"] or "未知"
            if g.get("originals") and g["originals"] != [name]:
                notes.append(f"  {name} ← {'、'.join(g['originals'])}")
            rows.append([name, str(g["tasks"]), str(g["accepted"]), str(g["unresolved"]), fraction(g["first_pass_rate"])])
        table(rows)
        if len(groups) > 4 and not expand:
            print(f"+ 其餘 {len(groups) - 4} 組  → --all")
        if data["group_by"] == "model":
            print("模型別名  → --aliases 合併，--raw-models 查原名")
    messages = sorted(data["warnings"], key=lambda w: "略過" not in w)
    for w in messages if expand else messages[:2]:
        print(highlight("! " + w, "33"))
    if not expand and len(messages) > 2:
        print(f"共 {len(messages)} 則提醒，另 {len(messages) - 2} 則 → --all")
    print("完整指標與樣本數  → --verbose / --json")
    if notes:
        print("原名註解：")
        for line in notes:
            print(line)


def imports(task, data):
    rows = data["records"]
    label = highlight("○ 預覽（未寫入）", "33") if data["dry_run"] else highlight("✓ 已處理", "32")
    print(f"{label} {task}  新增 {data['added']} 筆  ·  重複 {data['duplicates']} 筆（其中補確認 {data['confirmed']} 筆）")
    if rows:
        confirmed = sum(bool(r.get("complete")) for r in rows)
        print(f"新增觀測值 {amounts(rows)} tokens  ·  已確認完整 {confirmed}/{len(rows)} 筆")
        groups = defaultdict(list)
        for row in rows:
            groups[row["round"]].append(row)
        lines = [["輪次", "實作筆數", "審查筆數", "合計筆數", "合計 tokens"]]
        for n, batch in sorted(groups.items()):
            counts = Counter(row["role"] for row in batch)
            lines.append([f"R{n}", *(str(counts[k]) for k in ROLES), str(len(batch)), amounts(batch)])
        table(lines)


def sessions(rows, expand):
    groups = defaultdict(list)
    for row in rows:
        groups[str(Path(row["file"]).parent)].append(row)
    print(f"共 {len(rows)} 個 session，{len(groups)} 個資料夾")
    shown = 0
    for folder, group in groups.items():
        if not expand and shown >= 4:
            break
        print(folder)
        for row in group if expand else group[: 4 - shown]:
            print(f"  {row['session']}  ·  {Path(row['file']).name}")
            shown += 1
    if shown < len(rows):
        print(f"+ 其餘 {len(rows) - shown} 個 → --all")


def sealed(result):
    problem = result["findings"] or result["failed"]
    label = highlight("! 已封存，需返工", "31") if problem else highlight("✓ 已封存", "32")
    print(label, result["task"], f"R{result['round']}", result["summary"])
    for key, level, title, _ in sorted(result["findings"], key=lambda finding: finding[1]):
        print(highlight(f"! {level} {key}  {title}", "31" if level == "BLOCKER" else "33"))
    if result["failed"]:
        print(highlight("✗ 未過 " + "、".join(result["failed"]), "31"))
    if result["pending"]:
        label = "待人驗" if result["user_only"] else "待確認"
        print(highlight(f"? {label} " + "、".join(result["pending"]), "33"))
    if problem:
        print("→ 請實作者逐條回覆，修正後重新交接")
    elif result["pending"]:
        print("→ 請使用者親自驗收" if result["user_only"] else "→ 請核對封存報告與證據")
    if result["snapshot"]["touched"]:
        print("! 審查期間有檔案變動，請核對交接差異")


def review_result(data):
    for name, error in data["failures"].items():
        print(highlight(f"✗ {name} 執行失敗（{error}）", "31"))
    if data["resume"]:
        print("只補失敗的 →", data["resume"])
    score = data["score"]
    if score is None:
        print("沒有完成的評審 →", data["run"])
        return
    label = "裁判" if data.get("judged") else "評審自評，待複查"
    issues = f"實質問題  BLOCKER {score['BLOCKER']}、FIX {score['FIX']}"
    print(
        label,
        highlight(issues, "31" if score["BLOCKER"] else "33" if score["FIX"] else "32"),
        f"  ·  雜訊 NOISE {score['NOISE']}  ·  無效引文 {score['bad_quotes']}",
    )
    if score["new"] is not None:
        print(f"{BASELINE} 沒抓到的真問題 {score['new']}")
    print("→", data["report"])


def review_plan(plan, expand):
    print(f"標的：{plan['title']}（{plan['chars']} 字元）")
    if plan["agents"]:
        access = f"可以讀專案副本裡的 {plan['tracked']} 個追蹤檔" if plan["send_code"] else "只看得到標的（send_code 不是 true）"
        print("、".join(plan["agents"]) + "：" + access)
    if plan["prompt_chars"] is not None:
        files = plan["files"]
        suffix = f"（收合 {len(files)} 個，--files 展開）" if files and not expand else ""
        print(f"API 評審：附上 {len(files)} 個檔案，提示共 {plan['prompt_chars']} 字元{suffix}")
        if expand:
            for file in files:
                print(f"  {file['chars']:>7}  {file['path']}")
