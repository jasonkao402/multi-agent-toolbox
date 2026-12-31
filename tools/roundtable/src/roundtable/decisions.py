"""Publish the decision first. An interrupted checkbox projection is replayable."""

import json
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

from roundtable import checks, tasks
from roundtable import telemetry as t
from roundtable.config import RoundtableError


def replace(path, before, after):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if before is not None:
                tmp.chmod(path.stat().st_mode)
            if path.is_symlink() or (path.read_bytes() if path.exists() else None) != before:
                raise RoundtableError(f"{path.name} 已變動，請核對")
            tmp.replace(path)
        finally:
            stream.close()
            tmp.unlink(missing_ok=True)


def accept(task, decision="user", sync=False, dry=False, *, quiet=False):
    t.require(sync or not dry, "--dry-run 必須搭配 --sync-checks")
    with nullcontext() if dry else t.locked(task.path.parent):
        task = tasks.Task(task.path)
        path = task.path / t.EVENTS
        events = t.read_log(path)
        n = len(task.rounds)
        end = t.closed(task, events)
        if sync:
            t.require(
                end
                and end["event"] == "user_accepted"
                and end.get("round") == n
                and end.get("decision") in ("user", "delegated"),
                "需要當輪有效的接受紀錄",
            )
        else:
            t.require(not end, "任務已結案，已接受者請用 --sync-checks 核對補勾")
        t.require(
            n and "review" in task.rounds[-1] and not any(e.get("round", 0) > n for e in events), "需要最新一輪已封存且未開始返工"
        )
        t.require(task.review_file(n).read_text(encoding="utf-8") == task.rounds[-1]["review"], "封存報告不符")
        t.require(tasks.matches_table(task.rounds[-1]["review"], task.rounds[-1]["rows"]), "封存驗收表與交接不符")
        try:
            before, after, info = checks.plan(task)
        except (OSError, ValueError, RoundtableError) as exc:
            status = "已接受" if sync else "未記錄接受"
            raise RoundtableError(f"{status}：{exc}") from exc
        if sync:
            t.require(info["source"] != "unknown", "已接受，分類不明，無法安全補勾，請人工核對")
            if dry:
                return dict(dry_run=True, accepted=end, **info)
        else:
            end = dict(version=1, id=uuid4().hex, task=task.id, at=t.now(), event="user_accepted", round=n, decision=decision)
            prior = path.read_bytes() if path.exists() else None
            data = prior or b""
            if data and not data.endswith(b"\n"):
                data += b"\n"
            try:
                replace(path, prior, data + json.dumps(end).encode() + b"\n")
            except (OSError, RoundtableError) as exc:
                raise RoundtableError(f"接受寫入失敗，請用 report 核對，未記錄再重試：{exc}") from exc
        if before != after:
            try:
                replace(task.path / "task.md", before, after)
            except (OSError, RoundtableError) as exc:
                retry = f"roundtable accept {task.id} --sync-checks"
                raise RoundtableError(f"已接受，補勾未完成，請核對後執行 {retry}：{exc}") from exc
        if info["source"] == "unknown":
            print("已接受，分類不明，未補勾，請人工核對", file=sys.stderr)
        elif not sync and not quiet:
            print(f"已接受，補勾使用者驗收 {len(info['changes'])} 項（{info['source']}）", file=sys.stderr)
        return dict(dry_run=False, accepted=end, **info) if sync else [end]
