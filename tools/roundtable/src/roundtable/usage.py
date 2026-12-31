"""Explicit, offline imports from selected sanitized sessions or portable records."""

import json
import sys
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from roundtable.config import RoundtableError
from roundtable.telemetry import EVENTS, IDENTITY, ROLES, USAGE, append, current, folders, locked, now, read_log, require

TOKENS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "cache_write_input_tokens")
SOURCES = ("codex", "agy")
FIELDS = (
    *IDENTITY,
    *TOKENS,
    "source",
    "record_id",
    "role",
    "round",
    "task",
    "cost",
    "currency",
    "accounting",
    "timestamp",
    "session",
    "complete",
)


def validate(row):
    for key in ("source", "record_id", "agent", "role"):
        require(isinstance(row.get(key), str) and row[key].strip(), f"缺少 {key}")
    for key in (*IDENTITY, "timestamp", "session", "currency", "accounting"):
        require(row.get(key) is None or isinstance(row[key], str), f"{key} 格式錯誤")
    require(row["role"] in ROLES and type(row.get("round")) is int and row["round"] > 0, "角色或輪次無效")
    require(type(row.get("complete", False)) is bool, "complete 必須是布林值")
    for k in TOKENS:
        x = row.get(k)
        require(x is None or (type(x) is int and x >= 0), f"{k} 必須為非負整數或 null")
    if row.get("last_usage_includes_reasoning") is not None:
        require(type(row["last_usage_includes_reasoning"]) is bool, "推理包含旗標必須是布林值")
    if row.get("cost") is not None:
        try:
            cost = Decimal(str(row["cost"]))
        except InvalidOperation as exc:
            raise RoundtableError("費用格式錯誤") from exc
        require(cost.is_finite() and cost >= 0 and (row.get("currency") or "").strip(), "費用需非負並提供幣別")
        row["cost"] = str(cost)
    require(row.get("accounting", "unknown") in ("unknown", "inclusive", "exclusive", "reported"), "accounting 無效")


def total(row):
    if row.get("total_tokens") is not None:
        return row["total_tokens"]
    mode = row.get("accounting")
    if mode not in ("inclusive", "exclusive"):
        return None
    keys = ["input_tokens", "output_tokens"]
    if mode == "exclusive":
        keys.append("cached_input_tokens")
        if "cache_write_input_tokens" in row:
            keys.append("cache_write_input_tokens")
    if all(row.get(k) is not None for k in keys):
        return sum(row[k] for k in keys)
    return None


def files(source, root):
    sub = "brain" if source == "agy" else "codex"
    base = root or Path.home() / ".local/share/agent-usage" / sub
    require(base.is_dir(), f"找不到 {base}")
    for path in sorted(base.rglob("transcript.jsonl" if source == "agy" else "rollout-*.jsonl")):
        if source == "agy":
            if path.parent.parts[-2:] != (".system_generated", "logs"):
                continue
            session = path.parents[2].name
        else:
            try:
                session = codex_thread(path)
            except (OSError, UnicodeError, RoundtableError) as exc:
                print(f"⚠️ 略過 {path.name}：{exc}", file=sys.stderr)
                continue
        if session:
            yield session, path


def codex_thread(path):
    for _, row in lines(path):
        if row.get("type") == "session_meta":
            payload = row.get("payload")
            require(isinstance(payload, dict), "session_meta 格式錯誤")
            thread = payload.get("id") or payload.get("session_id")
            require(isinstance(thread, str) and thread.strip(), "缺少執行緒 ID")
            return thread
    raise RoundtableError("找不到 session_meta")


def lines(path):
    with path.open(encoding="utf-8-sig") as f:
        for i, line in enumerate(f, 1):
            if line.strip():
                try:
                    row = json.loads(line, parse_float=str)
                    require(isinstance(row, dict), "需要 JSON object")
                    yield i, row
                except (ValueError, RoundtableError) as exc:
                    raise RoundtableError(f"{path.name} 第 {i} 行格式錯誤") from exc


def session_rows(source, session, path, limit=None):
    model = None
    prev = {}
    for i, r in lines(path):
        if limit and i > limit:
            break
        if source == "agy":
            if r.get("type") != "PLANNER_RESPONSE" or r.get("status") != "DONE":
                continue
            step = r.get("step_index")
            require(type(step) is int, f"第 {i} 行缺少 step_index")
            yield (
                i,
                dict(
                    record_id=f"{session}:{step}",
                    timestamp=r.get("created_at"),
                    model=r.get("model"),
                    input_tokens=r.get("input_tokens"),
                    cached_input_tokens=r.get("cache_read_tokens"),
                    output_tokens=r.get("output_tokens"),
                    accounting="exclusive",
                ),
            )
            continue
        p = r.get("payload", {})
        if r.get("type") == "turn_context":
            model = p.get("model")
        if r.get("type") != "event_msg" or p.get("type") != "token_count":
            continue
        info = p.get("info") or {}
        cumulative = info.get("total_token_usage")
        last = info.get("last_token_usage")
        require(
            isinstance(cumulative, dict) and isinstance(last, dict) and type(cumulative.get("total_tokens")) is int,
            f"第 {i} 行無法確認 Codex 累計值，請檢查來源",
        )
        if cumulative == prev:
            continue
        count = cumulative["total_tokens"]
        require(
            count >= prev.get("total_tokens", 0) and (not prev or count > prev["total_tokens"] or count == 0),
            f"第 {i} 行累計不連續",
        )
        require(
            all(last.get(k) == v - prev.get(k, 0) for k, v in cumulative.items() if k in TOKENS and k in last)
            and last.get("total_tokens") == count - prev.get("total_tokens", 0),
            f"第 {i} 行用量差額不符，請改用可核對的手動紀錄",
        )
        prev = cumulative
        yield (
            i,
            dict(
                record_id=f"{session}:{count}",
                timestamp=r.get("timestamp"),
                model=model,
                **{k: last.get(k) for k in TOKENS if k != "reasoning_tokens"},
                reasoning_tokens=last.get("reasoning_output_tokens"),
                accounting="reported",
                last_usage_includes_reasoning=info.get("last_usage_includes_reasoning"),
            ),
        )


def selected(args):
    matches = [p for sid, p in files(args.source, args.root) if sid == args.session]
    require(len(matches) == 1, "session 不存在或有多份副本，請用 --root 指定唯一來源")
    require(args.first >= 1 and (args.last is None or args.last >= args.first), "行號範圍錯誤")
    for i, row in session_rows(args.source, args.session, matches[0], args.last):
        if i >= args.first:
            yield dict(source=args.source, session=args.session, **row)


def prepare(args, task):
    defaults = {k: getattr(args, k) for k in FIELDS if k != "task" and getattr(args, k, None) is not None}
    defaults["task"] = task.id
    if args.operation == "add":
        require(args.source not in SOURCES, "手動紀錄請使用獨立來源名稱")
        rows = [{}]
    elif args.file:
        require(not args.session and args.first == 1 and args.last is None, "通用檔案不接受 session 或行號")
        rows = [r for _, r in lines(args.file)]
        require(all(set(r) <= set(FIELDS) for r in rows), "通用匯入有未知欄位")
    else:
        require(args.source in SOURCES and args.session, "需要 JSONL 或 --source codex/agy --session ID")
        rows = list(selected(args))
    require(rows, "沒有可匯入的資料")
    result = []
    for data in rows:
        for k in ("task", "round", "role", "agent", "source"):
            require(k not in defaults or k not in data or data[k] == defaults[k], f"{k} 與指令不符")
        row = {**defaults, **data, "task": task.id}
        for field in IDENTITY:
            if row.get(field) is None and field in defaults:
                row[field] = defaults[field]
        validate(row)
        n = row["round"]
        if n > len(task.rounds):
            require(
                n == current(task)
                and row["role"] == "implementer"
                and any(e.get("round") == n and e.get("role") == "implementer" for e in read_log(task.path / EVENTS)),
                "輪次尚未開始",
            )
        result.append(row)
    return result


def comparable(row):
    # Under exclusive accounting an explicit unknown write count differs from no separate write item.
    return {k: v for k, v in row.items() if k != "complete" and (v is not None or k == "cache_write_input_tokens")}


def ingest(repo, task, rows, dry, *, details=False):
    with nullcontext() if dry else locked(task.path.parent):
        seen = {}
        for folder in folders(repo):
            for r in read_log(folder / USAGE):
                key = r["source"], r["record_id"]
                require(key not in seen, "已有重複來源，請檢查 usage.jsonl")
                seen[key] = r
        batch = []
        actions = []
        confirmation = []
        confirmed = {
            uid for event in read_log(task.path / EVENTS) if event["event"] == "usage_confirmed" for uid in event["records"]
        }
        for row in rows:
            key = row["source"], row["record_id"]
            if key in seen:
                old = {k: v for k, v in seen[key].items() if k not in ("at", "id", "version")}
                old_complete = old.pop("complete", False)
                require(
                    comparable(old) == comparable(row),
                    f"來源已分配至 {old['task']} 或內容衝突：{key}",
                )
                uid = json.dumps(key)
                actions.append("重複")
                if row.get("complete") and not old_complete and uid not in confirmed:
                    actions[-1] = "補確認"
                    confirmation.append(uid)
                    confirmed.add(uid)
                continue
            actions.append("新增")
            seen[key] = row
            batch.append(dict(row, version=1, id=json.dumps(key), at=now()))
        if not dry:
            append(task.path / USAGE, batch)
            if confirmation:
                append(
                    task.path / EVENTS,
                    [dict(version=1, id=uuid4().hex, task=task.id, at=now(), event="usage_confirmed", records=confirmation)],
                )
        result = dict(
            dry_run=dry,
            confirmed=len(confirmation),
            added=len(batch),
            duplicates=len(rows) - len(batch),
            records=batch if dry else [],
        )
        if details:
            result["details"] = [dict(action=a, **r) for a, r in zip(actions, rows, strict=True)]
        return result
