"""Collect Antigravity usage from local records."""

from __future__ import annotations

import json
from datetime import tzinfo
from pathlib import Path

from vibe_token import exporter

from .environment import _heuristic_agy_env, _is_collision_claude_or_agy, _resolve_env
from .models import HealthStats, parse_ts, week_start


def _collect_agy(
    agy_dst: Path,
    agg: dict[tuple[str, ...], dict[str, int]],
    tz: tzinfo,
    remote_map: dict[str, str],
    source_map: dict[str, str],
    health: HealthStats,
) -> None:
    files = (
        [p for p in sorted(agy_dst.rglob("transcript.jsonl")) if exporter.is_agy_transcript_rel(p.relative_to(agy_dst))]
        if agy_dst.is_dir()
        else []
    )
    health.scanned_files["antigravity"] = len(files)

    for p in files:
        rel = p.relative_to(agy_dst)
        conv_id = rel.parts[0]
        rel_key = f"agy/{rel.as_posix()}"
        if _is_collision_claude_or_agy(rel):
            health.collision_files += 1
        env = _resolve_env(rel_key, remote_map, source_map, _heuristic_agy_env(conv_id))
        file_rows = 0

        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                inp = int(row.get("input_tokens") or 0)
                out = int(row.get("output_tokens") or 0)
                cr = int(row.get("cache_read_tokens") or 0)
                if inp == 0 and out == 0 and cr == 0:
                    continue
                dt = parse_ts(row.get("created_at"), tz)
                if dt is None:
                    continue
                file_rows += 1
                model = str(row.get("model") or "unknown")
                k = (dt.date().isoformat(), week_start(dt), "antigravity", env, "antigravity-brain", model, "")
                b = agg[k]
                b["turns"] += 1
                b["inp"] += inp
                b["cr"] += cr
                b["out"] += out

        if file_rows == 0:
            health.empty_sessions += 1
