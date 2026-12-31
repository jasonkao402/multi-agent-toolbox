"""Read-only projections of sealed facts and optional telemetry."""

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from roundtable import checks, tasks
from roundtable import telemetry as t
from roundtable.config import RoundtableError
from roundtable.models import alias_environment, alias_model, alias_provider
from roundtable.usage import TOKENS, total

GROUPS = (*t.IDENTITY, "role", "category")
ALIAS_FIELDS = {
    "model": alias_model,
    "provider": alias_provider,
    "environment": alias_environment,
}


def people(rows, n, role):
    return {e["agent"] for e in rows if e.get("agent") and e.get("round") == n and e.get("role") == role}


def breakdown(rows):
    groups = defaultdict(list)
    dimensions = ("round", "role", "agent", "model", "provider", "environment", "accounting", "currency")
    for row in rows:
        groups[tuple(row.get(k) for k in dimensions)].append(row)
    result = []
    for key, records in groups.items():
        data = dict(zip(dimensions, key, strict=True))
        data.update(records=len(records), confirmed=sum(bool(r.get("complete")) for r in records))
        for field in (*TOKENS, "cost"):
            amounts = [total(r) if field == "total_tokens" else r.get(field) for r in records]
            known = [Decimal(a) if field == "cost" else a for a in amounts if a is not None]
            data[field] = sum(known) if known else None
            data[field + "_known"] = len(known)
        result.append(data)
    return result


def report(task):
    events = t.read_log(task.path / t.EVENTS)
    usage = t.read_log(task.path / t.USAGE)
    confirmed = {uid for e in events if e["event"] == "usage_confirmed" for uid in e["records"]}
    for row in usage:
        if row["id"] in confirmed:
            row["complete"] = True
    end = t.closed(task, events)
    created = next((e["at"] for e in events if e["event"] == "task_created"), None)
    status = {"user_accepted": "accepted", "task_abandoned": "abandoned"}[end["event"]] if end else "unresolved"
    elapsed = None
    if created and end:
        seconds = (datetime.fromisoformat(end["at"]) - datetime.fromisoformat(created)).total_seconds()
        if seconds >= 0:
            elapsed = seconds
    rounds = []
    warnings = []
    for n, r in enumerate(task.rounds, 1):
        result = t.outcome(r)
        basis = "snapshot" if t.classified(r) else "legacy"
        if result and basis == "legacy":
            warnings.append(f"第 {n} 輪缺分類快照，沿用保守判定")
        impl = people(events, n, "implementer")
        reviewers = people(events, n, "reviewer")
        independent = not bool(impl & reviewers) if impl and reviewers and result else None
        if result and not any(e["event"] == "review_sealed" and e.get("round") == n for e in events):
            warnings.append(f"第 {n} 輪封存時間未知")
        rounds.append(
            dict(
                round=n,
                review=result,
                review_basis=basis,
                independent=independent,
                state="sealed" if result else ("ready" if task.review_file(n).exists() else "draft"),
            )
        )
    if status == "accepted":
        try:
            _, _, plan = checks.plan(task)
            if plan["source"] == "unknown":
                warnings.append("已接受，分類不明，請人工核對勾選")
            elif plan["changes"]:
                warnings.append(f"已接受，尚有未勾項目，請預覽 roundtable accept {task.id} --sync-checks --dry-run")
        except (OSError, ValueError, RoundtableError, IndexError):
            warnings.append("已接受，無法核對任務卡，請檢查交接條件")
    if not created:
        warnings.append("無建立事件，歷史資料不完整")
    if not usage:
        warnings.append("無用量資料")
    reworks = {e["round"] for e in events if e["event"] == "rework_started"}
    reworks.update(r["round"] for r in rounds[1:] if r["state"] != "draft")
    takeover = sum(e["event"] == "agent_takeover" for e in events)
    tracked = bool(created and any(e.get("agent") for e in events) and all(r["independent"] is not None for r in rounds))
    independent = rounds[-1]["independent"] if rounds else None
    if status == "accepted" and not independent:
        warnings.append("最新審查無法確認獨立，排除於獨立驗收用量統計")
    if usage and not all(r.get("complete") for r in usage):
        warnings.append("部分用量尚未確認完整，僅顯示觀測值")
    return dict(
        task=task.id,
        title=task.title,
        category=t.category(task),
        created=created,
        status=status,
        elapsed_seconds=elapsed,
        events=events,
        rounds=rounds,
        usage=usage,
        usage_breakdown=breakdown(usage),
        independent=independent,
        warnings=warnings,
        rework_rounds=len(reworks),
        takeovers=takeover,
        tracked=tracked,
    )


def metric(values, eligible):
    count = len(values)
    numerator = sum(values)
    return dict(
        value=numerator / count if count else None, numerator=numerator, sample=count, eligible=eligible, missing=eligible - count
    )


def units(rows):
    return {(r["round"], r["role"], r["agent"]) for r in rows if r.get("agent")}


def summarize(items, group=None, key=None):
    def matches(r):
        return group in (None, "category") or r.get(group) == key

    closed = [r for r in items if r["status"] != "unresolved"]
    accepted = [r for r in closed if r["status"] == "accepted"]
    first = [r["rounds"][0]["review"] for r in items if r["rounds"] and r["rounds"][0]["review"]]
    costs = defaultdict(list)
    tokens = []
    for item in accepted:
        rows = [r for r in item["usage"] if matches(r)]
        needed = units(e for e in item["events"] if matches(e))
        if group in ("model", "environment", "provider"):
            needed.update(units(rows))
        if (
            not item["independent"]
            or not item["tracked"]
            or not rows
            or not needed
            or units(rows) != needed
            or not all(r.get("complete") for r in rows)
        ):
            continue
        amounts = [total(r) for r in rows]
        if None not in amounts:
            tokens.append(sum(amounts))
        currencies = {r.get("currency") for r in rows}
        if len(currencies) == 1 and all(r.get("cost") is not None for r in rows):
            costs[currencies.pop()].append(sum(Decimal(r["cost"]) for r in rows))
    return dict(
        tasks=len(items),
        independently_accepted=sum(r["independent"] is True for r in accepted),
        accepted=len(accepted),
        abandoned=len(closed) - len(accepted),
        unresolved=len(items) - len(closed),
        completion_rate=metric([int(r["status"] == "accepted") for r in closed], len(items)),
        first_pass_rate=metric([int(v == "passed") for v in first if v != "inconclusive"], len(first)),
        rework_per_task=metric([r["rework_rounds"] for r in closed if r["created"]], len(closed)),
        takeover_rate=metric([int(bool(r["takeovers"])) for r in closed if r["tracked"]], len(closed)),
        tokens_per_accepted=metric(tokens, len(accepted)),
        cost_per_accepted={k: metric(v, len(accepted)) for k, v in costs.items()} or {"unavailable": metric([], len(accepted))},
        elapsed_seconds={
            status: metric(
                [r["elapsed_seconds"] for r in closed if r["status"] == status and r["elapsed_seconds"] is not None],
                sum(r["status"] == status for r in closed),
            )
            for status in ("accepted", "abandoned")
        },
    )


def model_name(name):
    return alias_model(name)


def stats(args):
    aliases = getattr(args, "aliases", False)
    alias_fn = ALIAS_FIELDS.get(args.group_by)
    t.require(not aliases or alias_fn is not None, "--aliases 需要 --group-by model、provider 或 environment")
    originals = defaultdict(set)
    groups = defaultdict(list)
    warnings = []
    items = []
    t.require(not args.since or not args.until or args.since <= args.until, "日期範圍錯誤")
    for folder in t.folders(args.repo):
        try:
            item = report(tasks.Task(folder))
        except (OSError, ValueError, RoundtableError, KeyError, TypeError) as exc:
            warnings.append(f"{folder.name} 略過：{exc}")
            continue
        if args.since or args.until:
            if not item["created"]:
                warnings.append(f"{item['task']} 建立日期未知，略過")
                continue
            day = datetime.fromisoformat(item["created"]).astimezone(UTC).date()
            if (args.since and day < args.since) or (args.until and day > args.until):
                continue
        if any(r["review_basis"] == "legacy" and r["review"] for r in item["rounds"]):
            warnings.append(f"{item['task']} 有歷史輪次缺分類快照，沿用保守判定")
        if aliases:
            field = args.group_by
            for row in item["events"] + item["usage"]:
                if row.get("role") and row.get(field):
                    raw = row[field]
                    name = alias_fn(raw)
                    originals[name].add(raw)
                    row[field] = name
        items.append(item)
        if args.group_by:
            keys = (
                {item["category"]}
                if args.group_by == "category"
                else {r.get(args.group_by) for r in item["events"] + item["usage"] if r.get("role")}
            )
            for key in keys or {None}:
                groups[key].append(item)
    return dict(
        summary=summarize(items),
        unresolved_tasks=[r["task"] for r in items if r["status"] == "unresolved"],
        group_by=args.group_by,
        groups=[
            dict(key=k, **summarize(v, args.group_by, k), **({"originals": sorted(originals[k])} if aliases else {}))
            for k, v in sorted(groups.items(), key=lambda p: str(p[0]))
        ],
        warnings=warnings,
    )
