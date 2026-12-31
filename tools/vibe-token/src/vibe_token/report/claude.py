"""Collect Claude Code usage from local records."""

from __future__ import annotations

import json
from datetime import tzinfo
from pathlib import Path
from typing import Any

from .environment import _heuristic_claude_env, _is_collision_claude_or_agy, _resolve_env
from .models import HealthStats, parse_ts, week_start


def _collect_claude(
    claude_dst: Path,
    agg: dict[tuple[str, ...], dict[str, int]],
    tz: tzinfo,
    remote_map: dict[str, str],
    source_map: dict[str, str],
    health: HealthStats,
) -> None:
    records: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    anon = 0
    files = sorted(claude_dst.rglob("*.jsonl")) if claude_dst.is_dir() else []
    health.scanned_files["claude"] = len(files)

    for p in files:
        rel = p.relative_to(claude_dst)
        proj = rel.parts[0]
        rel_key = f"claude/{rel.as_posix()}"
        if _is_collision_claude_or_agy(rel):
            health.collision_files += 1
        env = _resolve_env(rel_key, remote_map, source_map, _heuristic_claude_env(proj))
        file_usage_rows = 0

        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                msg = row.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                    continue
                dt = parse_ts(row.get("timestamp"), tz)
                if dt is None:
                    continue
                file_usage_rows += 1
                u = msg["usage"]
                req_id = row.get("requestId")
                msg_id = msg.get("id")
                if req_id and msg_id:
                    key: tuple[Any, ...] = (proj, req_id, msg_id)
                elif msg_id:
                    key = (proj, msg_id)
                else:
                    anon += 1
                    key = ("anon", anon)
                inp = int(u.get("input_tokens") or 0)
                out = int(u.get("output_tokens") or 0)
                cc = int(u.get("cache_creation_input_tokens") or 0)
                cr = int(u.get("cache_read_input_tokens") or 0)
                effort = str(row.get("perTurnEffort") or row.get("effort") or "")
                model = str(msg.get("model") or "unknown")
                prev = records.get(key)
                if prev is not None:
                    health.duplicate_entries += 1
                    if (inp + out + cc + cr) < (prev[4] + prev[5] + prev[6] + prev[7]):
                        continue
                records[key] = (dt, env, proj, model, inp, out, cc, cr, effort)

        if file_usage_rows == 0:
            health.empty_sessions += 1

    for dt, env, proj, model, inp, out, cc, cr, effort in records.values():
        k = (dt.date().isoformat(), week_start(dt), "claude", env, proj, model, effort)
        b = agg[k]
        b["turns"] += 1
        b["inp"] += inp
        b["cc"] += cc
        b["cr"] += cr
        b["out"] += out
