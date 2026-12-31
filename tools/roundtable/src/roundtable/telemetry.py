"""Local audit logs. Only state.json determines whether a review is sealed."""

import argparse
import json
import re
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import local
from uuid import uuid4

from roundtable import models, tasks
from roundtable.config import RoundtableError
from roundtable.models import canonicalize_environment, canonicalize_model, canonicalize_provider
from roundtable.repo import main_checkout

EVENTS = "events.jsonl"
USAGE = "usage.jsonl"
ROLES = ("implementer", "reviewer")
IDENTITY = ("agent", "model", "provider", "environment")


def require(condition, message):
    if not condition:
        raise RoundtableError(message)


def now():
    return datetime.now(UTC).isoformat()


def folders(repo):
    return sorted(
        p.parent for p in (main_checkout(repo) / tasks.HOME).glob("T*/task.md") if tasks.FOLDER.fullmatch(p.parent.name)
    )


def find(repo, name):
    task = tasks.Task.find(repo, name)
    require(task.path.parent == main_checkout(repo) / tasks.HOME, "任務必須屬於目前 repo")
    return task


_writer = local()


@contextmanager
def locked(home):
    lock = home / ".telemetry.lock"
    # CLI handoff/seal also record telemetry and may import usage on this thread.
    if getattr(_writer, "lock", None) == lock:
        yield
        return
    for _ in range(100):
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.02)
    else:
        raise RoundtableError(f"遙測寫入忙碌，請重試或確認無寫入者後檢查 {lock}")
    _writer.lock = lock
    try:
        yield
    finally:
        _writer.lock = None
        lock.rmdir()


def read_log(path):
    require(not path.is_symlink(), f"拒絕讀寫遙測連結：{path}")
    if not path.exists():
        return []
    rows = []
    seen = set()
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("version") != 1 or not all(row.get(k) for k in ("id", "task", "at")):
                raise ValueError("缺欄位或版本不支援")
            require(isinstance(row["id"], str) and row["id"] not in seen, "ID 無效或重複")
            seen.add(row["id"])
            if row["task"] != path.parent.name.split("_")[0]:
                raise ValueError("任務不符")
            if path.name == EVENTS:
                if row.get("event") == "user_accepted":
                    require(
                        type(row.get("round")) is int and row["round"] > 0 and row.get("decision") in ("user", "delegated"),
                        "接受輪次或決策來源無效",
                    )
                if row.get("event") == "usage_confirmed":
                    require(
                        isinstance(row.get("records"), list) and all(isinstance(v, str) for v in row["records"]), "缺少確認 ID"
                    )
                if row.get("role") is not None:
                    require(row["role"] in ROLES and type(row.get("round")) is int and row["round"] > 0, "事件輪次或角色無效")
                if not isinstance(row.get("event"), str) or not datetime.fromisoformat(row["at"]).tzinfo:
                    raise ValueError("事件或日期無效")
            else:
                from roundtable.usage import validate

                validate(row)
        except (ValueError, TypeError, RoundtableError) as exc:
            raise RoundtableError(f"{path}:{i} {exc}") from exc
        rows.append(row)
    return rows


def append(path, rows):
    if not rows:
        return
    data = "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in rows)
    with path.open("ab+") as stream:
        if stream.tell():
            stream.seek(-1, 2)
            if stream.read(1) != b"\n":
                data = "\n" + data
        stream.write(data.encode())


def outcome(r):
    if "review" not in r:
        return None
    rows = list(tasks.table_rows(r["review"]))
    expected = r.get("rows", {})
    if tasks.read_findings(r["review"]) or any(row.verdict == "沒做到" for row in rows):
        return "failed"
    if not expected or not tasks.matches_table(r["review"], expected):
        return "inconclusive"
    kinds = r.get("kinds") or []
    users = {f"A{i}" for i, kind in enumerate(kinds, 1) if kind == "user"} if classified(r) else set()
    verified = False
    for row in rows:
        if row.id in users and row.verdict == "無法確認":
            continue
        if row.verdict != "做到" and not (row.id.startswith("R") and row.verdict == tasks.WAIVED):
            return "inconclusive"
        verified = True
    return "passed" if verified else "inconclusive"


def classified(r):
    kinds = r.get("kinds")
    return (
        isinstance(kinds, list)
        and bool(kinds)
        and len(kinds) == len(r.get("conditions", []))
        and all(k in ("user", "agent", "unknown") for k in kinds)
        and all(r["rows"].get(f"A{i}") == c for i, c in enumerate(r["conditions"], 1))
    )


def current(task):
    return len(task.rounds) + int(not task.rounds or "review" in task.rounds[-1])


def closed(task, events):
    """A newer state.json round supersedes a decision even when older clients emitted no events."""
    for e in reversed(events):
        if e["event"] in ("user_accepted", "task_abandoned"):
            return e if e.get("round", 0) >= len(task.rounds) else None
        if e["event"] in ("handoff_ready", "review_sealed"):
            break
    return None


def identity(args):
    data = {}
    for field in IDENTITY:
        value = getattr(args, field, None)
        if value is not None:
            data[field] = value
    return data


def normalize_write_identity(action, who):
    """Validate and normalize write-time telemetry identity fields."""
    data = dict(who or {})
    if action in ("start", "takeover") or "model" in data:
        data["model"] = canonicalize_model(data.get("model"))
    if "provider" in data:
        value = canonicalize_provider(data["provider"])
        if value is None:
            del data["provider"]
        else:
            data["provider"] = value
    if "environment" in data:
        value = canonicalize_environment(data["environment"])
        if value is None:
            del data["environment"]
        else:
            data["environment"] = value
    if action in ("start", "takeover"):
        if "provider" not in data:
            data["provider"] = models.derive_provider(data["model"])
        if "environment" not in data:
            environment = models.detect_environment()
            if environment is not None:
                data["environment"] = environment
    if data.get("agent") is not None:
        require(isinstance(data["agent"], str) and data["agent"].strip(), "--agent 不可空白")
    return data


def resolve_agent(action, prefix, task, role, n, previous, events):
    candidate = f"{prefix}-{task.id.lower()}-{'i' if role == 'implementer' else 'r'}{n:02d}"
    if action == "start" and previous:
        name = previous["agent"].lower()
        for other in models.KNOWN_AGENT_PREFIXES:
            if other != prefix and (name == other or name.startswith((other + "-", other + "_"))):
                raise RoundtableError("代理工具與前次不同，請用 takeover 或明確指定 --agent")
        return previous["agent"]
    if action == "takeover":
        used = any(e.get("role") == role and e.get("agent") == candidate for e in events)
        require(not used, f"代理識別碼已使用，請明確指定 --agent {candidate}-2")
    return candidate


def record(task, action, who=None, role="implementer", decision="user"):
    if action == "accept":
        from roundtable.decisions import accept

        return accept(task, decision)
    who = normalize_write_identity(action, who) if action in ("start", "takeover", "handoff", "seal") else dict(who or {})
    path = task.path / EVENTS
    with locked(task.path.parent):
        task = tasks.Task(task.path)
        events = read_log(path)
        n = current(task)
        batch = []

        def emit(kind, **fields):
            batch.append(dict(version=1, id=uuid4().hex, task=task.id, at=now(), event=kind, **fields))

        if action == "new":
            emit("task_created")
        elif action == "abandon":
            require(not closed(task, events), "任務已結案")
            emit("task_abandoned", round=len(task.rounds), decision=decision)
        else:
            if action in ("handoff", "seal"):
                n = len(task.rounds)
                role = "reviewer" if action == "seal" else "implementer"
            else:
                require(not closed(task, events), "任務已結案")
                if role == "reviewer":
                    require(n == len(task.rounds) and task.review_file(n).exists(), "尚未完成交接")
            previous = next((e for e in reversed(events) if e.get("role") == role and e.get("agent")), None)
            if action in ("start", "takeover") and who.get("agent") is None:
                prefix = who.get("source") or models.detect_agent_prefix()
                who["agent"] = resolve_agent(action, prefix, task, role, n, previous, events)
            if (
                action in ("handoff", "seal")
                and previous
                and previous.get("round") == n
                and who.get("agent", previous["agent"]) == previous["agent"]
            ):
                who = {**{k: previous[k] for k in IDENTITY if k in previous}, **who}
            info = dict(round=n, role=role, **who)
            changed = bool(previous and who.get("agent") and previous["agent"] != who["agent"])
            if action == "takeover":
                require(not previous or changed, "同一代理無須接手")
            if changed or action == "takeover":
                emit("agent_takeover", previous_agent=previous["agent"] if previous else None, **info)
            kind = {"handoff": "handoff_ready", "seal": "review_sealed"}.get(action)
            if not kind:
                kind = "review_started" if role == "reviewer" else ("rework_started" if n > 1 else "implementation_started")
            if not any(e["event"] == kind and e.get("round") == n for e in events):
                emit(kind, **info)
            elif (
                not changed and action == "start" and who and (not previous or any(previous.get(k) != v for k, v in who.items()))
            ):
                emit("assignment", **info)
            if action == "seal":
                emit("review_" + outcome(task.rounds[-1]), **info)
        append(path, batch)
        return batch


def observe(args, action, task=None):
    """A successful legacy command stays successful even when telemetry is unavailable."""
    try:
        task = task or find(args.repo, args.task)
        batch = record(task, action, identity(args))
        if action in ("handoff", "seal"):
            from roundtable import usage

            for event in batch:
                if event["event"] not in ("handoff_ready", "review_sealed") or not event.get("agent"):
                    continue
                bound = next(
                    (
                        r
                        for r in reversed(read_log(task.path / EVENTS))
                        if r.get("session") and all(r.get(k) == event[k] for k in ("round", "role", "agent"))
                    ),
                    None,
                )
                if bound:
                    fields = {k: bound[k] for k in (*IDENTITY, "source", "session", "role", "round") if k in bound}
                    options = argparse.Namespace(**fields, operation="import", file=None, root=None, first=1, last=None)
                    usage.ingest(args.repo, task, usage.prepare(options, task), False)
    except (OSError, ValueError, RoundtableError, KeyError, TypeError, AttributeError) as exc:
        print(f"⚠️ 遙測未完整記錄：{exc}", file=sys.stderr)


def category(task):
    match = re.search(r"^task_type:[ \t]*([^\s#]+)", task.card, re.M)
    return match[1] if match else None
