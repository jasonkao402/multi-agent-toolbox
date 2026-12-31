"""CLI for explicit decisions, offline usage and read-only reports."""

import argparse
import json
from datetime import date, datetime
from pathlib import Path

from roundtable import decisions, display, reports, tasks, usage
from roundtable import telemetry as t
from roundtable.config import RoundtableError
from roundtable.display import highlight
from roundtable.models import allowed_environments_hint, allowed_providers_hint


def human(value, indent=""):
    if isinstance(value, dict):
        if "sample" in value:
            result = value["value"] if value["value"] is not None else "unavailable"
            print(f"{result} (合計 {value['numerator']}，樣本 {value['sample']}/{value['eligible']}，缺 {value['missing']})")
            return
        print()
        for k, v in value.items():
            print(indent + k + " = ", end="")
            human(v, indent + "  ")
    elif isinstance(value, list):
        print("" if value else "（無）")
        for row in value:
            if isinstance(row, dict) and not any(isinstance(v, (dict, list)) for v in row.values()):
                print(indent + " · ".join(f"{k}={v if v is not None else 'unavailable'}" for k, v in row.items()))
            else:
                print(indent + "- ", end="")
                human(row, indent + "  ")
    else:
        print(value if value is not None else "unavailable")


def event_line(event):
    at = event["at"].replace("T", " ")
    heading = [event["id"][:6], at, event["event"]]
    if "round" in event:
        heading.append(f"R{event['round']}")
    if event.get("role"):
        heading.append(event["role"])
    if event.get("agent"):
        heading.append(event["agent"])
    print("  " + "  ".join(heading))
    hidden = {"id", "at", "event", "round", "role", "agent", "task", "version", "session"}
    details = []
    for key, value in event.items():
        if key in hidden:
            continue
        if key == "records":
            value = len(value)
        details.append(f"{key}={value if value is not None else 'unavailable'}")
    if details:
        print("    " + " · ".join(details))
    if event.get("session"):
        print(f"    session={event['session']}")


def usage_group(group):
    count = group["records"]

    def amount(field):
        known = group[field + "_known"]
        if not known:
            return "unavailable"
        value = format(group[field], ",")
        if field == "cost":
            value += " " + group["currency"]
        if known < count:
            value += f"（已知 {known:,}/{count:,} 筆）"
        return value

    print(f"  R{group['round']} · {group['role']} · {group['agent']} · {group['model'] or 'unavailable'}")
    print(f"    requests={count:,} 筆 · total_tokens={amount('total_tokens')} · 已確認完整 {group['confirmed']:,}/{count:,} 筆")
    print(f"    輸入 {amount('input_tokens')} · 輸出 {amount('output_tokens')} · 推理 {amount('reasoning_tokens')}")
    print(f"    快取讀取 {amount('cached_input_tokens')} · 快取寫入 {amount('cache_write_input_tokens')}")
    print(f"    費用 {amount('cost')} · 計量 {group['accounting'] or 'unknown'}")
    print(f"    provider={group['provider'] or 'unavailable'} · environment={group['environment'] or 'unavailable'}")


def state(value):
    if value is None:
        return "unavailable"
    if value in ("accepted", "passed"):
        return highlight(value, "32")
    return highlight(value, "31" if value == "failed" else "33")


def human_sync(result, *, show_record=True):
    event, changes = result["accepted"], result["changes"]
    preview = result["dry_run"]
    label = highlight("預覽（未改檔）", "33") if preview else highlight("已同步" if changes else "無需同步", "32")
    print(f"{label}  {event['task']} · 第 {event['round']} 輪")
    decision = "使用者本人" if event["decision"] == "user" else "使用者委託代錄"
    source = "交接快照" if result["source"] == "snapshot" else "現有任務卡（舊輪無分類快照）"
    if show_record:
        at = datetime.fromisoformat(event["at"]).isoformat(sep=" ", timespec="seconds")
        print(f"原接受紀錄  {at} · {decision} · {source}")
    if not changes:
        print("無變動，沒有需要補勾的項目。")
    elif preview:
        print(f"將補勾 {len(changes)} 項使用者驗收")
        for key, text in changes.items():
            print(f"  {key}  {text}")
    else:
        print(f"已補勾 {len(changes)} 項（{'、'.join(changes)}），原接受紀錄不變。")


def warnings(items):
    for message in items:
        print(highlight("提醒", "33"), message)


def report_summary(result):
    print(highlight(f"{result['task']}  {result['title']}"), "· 任務狀態", state(result["status"]))
    for row in result["rounds"]:
        review = state(row["review"])
        independent = {True: "是", False: "否", None: "未知"}[row["independent"]]
        basis = "交接快照" if row["review_basis"] == "snapshot" else "舊輪無快照"
        print(f"  第 {row['round']} 輪 · {row['state']} · 審查 {review} · 獨立審查 {independent} · {basis}")


def human_report(result, task, args):
    if args.verbose:
        verbose_report(result)
        rounds = {}
        for n, r in enumerate(task.rounds, 1):
            if "review" in r:
                rows = {
                    row.id: row.verdict
                    for row in tasks.table_rows(r["review"])
                    if row.id.startswith("A") and row.id[1:].isdigit() and row.verdict in display.MARKS
                }
                if rows:
                    rounds[n] = rows
        display.matrix(rounds)
    else:
        display.overview(result)
    if args.events or args.verbose:
        print(highlight("events") + ("" if result["events"] else "  （無）"))
        for event in sorted(result["events"], key=lambda e: datetime.fromisoformat(e["at"])):
            event_line(event)
    if args.usage or args.verbose:
        print(highlight("usage_breakdown") + ("" if result["usage_breakdown"] else "  （無）"))
        for group in result["usage_breakdown"]:
            usage_group(group)
        print(f"usage_records = {len(result['usage']):,} 筆")


def verbose_report(result):
    report_summary(result)
    created = result["created"]
    if created:
        created = created.replace("T", " ")
    print(f"建立 {created or 'unavailable'} · 類別 {result['category'] or 'unavailable'}")
    elapsed = result["elapsed_seconds"]
    print(
        f"返工 {result['rework_rounds']} 輪 · 接手 {result['takeovers']} 次 · tracked={result['tracked']}"
        f" · 耗時 {str(elapsed) + ' 秒' if elapsed is not None else 'unavailable'}"
    )
    warnings(result["warnings"])


def rates(summary):
    for key, label in (("completion_rate", "完成率"), ("first_pass_rate", "首審通過率")):
        rate = summary[key]
        percent = f"{rate['value']:.1%}" if rate["value"] is not None else "unavailable"
        print(
            f"  {label} {highlight(percent)}  （合計 {rate['numerator']}，"
            f"樣本 {rate['sample']}/{rate['eligible']}，缺 {rate['missing']}）"
        )


def human_stats(result):
    def summary(item, title):
        print(
            highlight(title),
            f"共 {item['tasks']} 件 · 已接受 {item['accepted']}（獨立審查 {item['independently_accepted']}）"
            f" · 放棄 {item['abandoned']} · 未結案 {item['unresolved']}",
        )
        rates(item)
        for key in ("rework_per_task", "takeover_rate", "tokens_per_accepted", "cost_per_accepted", "elapsed_seconds"):
            print(f"  {key} = ", end="")
            human(item[key], "    ")

    summary(result["summary"], "全部任務")
    warnings(result["warnings"])
    for group in result["groups"]:
        print()
        name = group["key"] if group["key"] is not None else "未知"
        summary(group, f"{result['group_by']} · {name}")


def run(args):
    try:
        if args.action == "stats":
            result = reports.stats(args)
        elif args.action == "usage" and args.operation == "sessions":
            result = [dict(session=s, source=args.source, file=str(p)) for s, p in usage.files(args.source, args.root)]
        else:
            task = t.find(args.repo, args.task)
            if args.action == "usage":
                rows = usage.prepare(args, task)
                result = usage.ingest(
                    args.repo, task, rows, args.dry_run, details=args.operation == "import" and (args.json or args.records)
                )
            elif args.action == "accept":
                result = decisions.accept(task, args.decision, args.sync_checks, args.dry_run, quiet=args.json)
            elif args.action == "report":
                result = reports.report(task)
            else:
                who = t.identity(args)
                if getattr(args, "session", None) is not None or getattr(args, "source", None) is not None:
                    t.require(args.source and args.session and args.session.strip(), "--source 與 --session 必須一起指定")
                    who.update(source=args.source, session=args.session)
                result = t.record(task, args.action, who, getattr(args, "role", "implementer"), getattr(args, "decision", "user"))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise RoundtableError(f"資料格式錯誤：{exc}") from exc
    if args.json:
        print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
    elif args.action == "report":
        human_report(result, task, args)
    elif args.action == "stats":
        if args.verbose:
            human_stats(result)
        else:
            display.stats(result, args.all)
    elif args.action == "usage":
        if args.operation == "sessions":
            display.sessions(result, args.all)
        else:
            display.imports(task.id, result)
            if args.operation == "import":
                if args.records:
                    human(result["details"])
                elif args.dry_run:
                    print("逐筆核對 → --records")
    elif args.action == "accept" and args.sync_checks:
        human_sync(result)
    else:
        labels = {"start": "已開始", "takeover": "已接手", "abandon": "已放棄", "accept": "已接受"}
        if result:
            event = result[-1]
            role = display.ROLES.get(event.get("role"), "")
            round_label = f" R{event['round']}" if event["round"] else ""
            message = f"✓ {task.id}{round_label} {labels[args.action]}{role} {event.get('agent', '')}"
            print(highlight(message.rstrip(), "32"))
        else:
            print(f"{task.id} 無變動")
    return 0


def nonblank_agent(value):
    # Handoff and seal change task state before best-effort telemetry runs.
    if not value.strip():
        raise argparse.ArgumentTypeError("代理識別碼不可空白")
    return value


def identity(parser, *, auto_defaults=False, usage_operation=None):
    helps = {
        "provider": f"供應商（選填；接受大小寫變體）。{allowed_providers_hint()}",
        "environment": f"執行環境（選填；接受別名如 WSL2/win32/macOS/darwin）。{allowed_environments_hint()}",
    }
    if auto_defaults:
        helps["agent"] = "省略時依 --source 或工具環境自動推導，返工沿用原 ID。無法辨識、衝突或撞號時請指定 --agent"
        helps["model"] = "必填，請指定白名單中的模型"
        helps["provider"] = "預設由模型自動推導，可指定覆蓋。" + helps["provider"]
        helps["environment"] = "預設自動偵測，可指定覆蓋。" + helps["environment"]
    for field in t.IDENTITY:
        inherited_agent = field == "agent" and not auto_defaults and usage_operation is None
        parser.add_argument(
            "--" + field,
            required=usage_operation == "add" and field == "agent",
            type=nonblank_agent if inherited_agent else None,
            help=helps.get(field),
        )


def register(command):
    def create(name, text):
        p = command(name, run, text)
        p.set_defaults(action=name)
        if name not in ("usage", "stats"):
            p.add_argument("task")
        return p

    for name, text in [("start", "開始實作、返工或審查"), ("takeover", "接手指定角色")]:
        p = create(name, text)
        identity(p, auto_defaults=True)
        p.add_argument("--role", choices=t.ROLES, default="implementer")
        p.add_argument("--source", choices=usage.SOURCES)
        p.add_argument("--session", help="綁定此輪專用 session，交接或封存時匯入")
    for name, text in [("accept", "記錄使用者接受最新封存版本"), ("abandon", "記錄使用者放棄任務")]:
        p = create(name, text)
        if name == "accept":
            p.add_argument("--sync-checks", action="store_true", help="只補勾當輪已接受任務，不新增事件")
            p.add_argument("--dry-run", action="store_true", help="預覽 --sync-checks 的變更")
        p.add_argument("--decision", choices=("user", "delegated"), default="user")
    p = create("report", "查看任務歷程與用量")
    p.add_argument("--events", action="store_true", help="依時間列出事件")
    p.add_argument("--usage", action="store_true", help="展開用量明細與缺值")
    p.add_argument("--verbose", action="store_true", help="列出每輪驗收、所有警告、事件與用量")
    p = create("stats", "依建立日查詢任務統計（UTC，含首尾）")
    p.add_argument("--all", action="store_true", help="展開所有分組、未結案任務和提醒")
    p.add_argument("--verbose", action="store_true", help="列出各組完整指標與樣本數")
    models = p.add_mutually_exclusive_group()
    models.add_argument("--aliases", action="store_true", help="依明確對照表合併 model / provider / environment 名稱")
    models.add_argument("--raw-models", action="store_false", dest="aliases", help="依原始模型名稱統計（預設）")
    p.add_argument("--from", dest="since", type=date.fromisoformat)
    p.add_argument("--to", dest="until", type=date.fromisoformat)
    p.add_argument("--group-by", choices=reports.GROUPS)
    sub = create("usage", "本機用量匯入及預覽").add_subparsers(dest="operation", required=True)
    for name in ("sessions", "add", "import"):
        p = sub.add_parser(name)
        p.add_argument("--repo", type=Path, default=argparse.SUPPRESS)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        p.add_argument("--source", choices=usage.SOURCES if name == "sessions" else None, required=name != "import")
        if name != "add":
            p.add_argument("--root", type=Path)
        if name == "sessions":
            p.add_argument("--all", action="store_true", help="列出所有 session")
            continue
        p.add_argument("task")
        identity(p, usage_operation=name)
        p.add_argument("--role", choices=t.ROLES, required=name == "add")
        p.add_argument("--round", type=int, required=name == "add")
        p.add_argument("--complete", action="store_true", default=None, help="聲明該輪角色代理的用量完整")
        p.add_argument("--dry-run", action="store_true")
        if name == "import":
            p.add_argument("--records", action="store_true", help="逐筆核對新增、重複與補確認")
            p.add_argument("file", nargs="?", type=Path)
            p.add_argument("--session")
            p.add_argument("--first", type=int, default=1)
            p.add_argument("--last", type=int)
        else:
            p.add_argument("--record-id", required=True)
            for field in usage.TOKENS:
                p.add_argument("--" + field.replace("_", "-"), type=int)
            p.add_argument("--accounting", choices=("unknown", "exclusive", "inclusive", "reported"))
            p.add_argument("--cost")
            p.add_argument("--currency")
