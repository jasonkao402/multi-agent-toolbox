"""Combine provider totals, compute weekly changes and export UTF-8 BOM CSV."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from vibe_token import storage
from vibe_token.config import Config, VibeTokenError, parse_tz
from vibe_token.sync import load_source_map
from vibe_token.transfer import load_provenance

from .agy import _collect_agy
from .claude import _collect_claude
from .codex import _collect_codex
from .dsh import _collect_dsh
from .environment import _build_remote_map
from .models import HealthStats, ReportData, week_start


CSV_FIELDS = (
    "date",
    "week",
    "provider",
    "environment",
    "project",
    "model",
    "effort",
    "turns_or_steps",
    "uncached_input_tokens",
    "cache_write_tokens",
    "cache_read_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
    "cache_hit_pct",
)


def _parse_since_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise VibeTokenError(f"Invalid --since date {value!r}; expected YYYY-MM-DD") from exc


def _compute_weekly_delta(rows: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    if not rows:
        return None
    by_week: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "out": 0, "turns": 0})
    for r in rows:
        b = by_week[r["week"]]
        b["total"] += r["total_tokens"]
        b["out"] += r["output_tokens"]
        b["turns"] += r["turns_or_steps"]
    this_week = week_start(now)
    cur_week = this_week if this_week in by_week else max(by_week)
    prev_week = (date.fromisoformat(cur_week) - timedelta(days=7)).isoformat()
    cur = by_week[cur_week]
    prev = by_week.get(prev_week, {"total": 0, "out": 0, "turns": 0})
    diff_total = cur["total"] - prev["total"]
    diff_pct = (diff_total / prev["total"] * 100.0) if prev["total"] > 0 else None
    return {
        "cur_week": cur_week,
        "prev_week": prev_week,
        "cur": dict(cur),
        "prev": dict(prev),
        "diff_total": diff_total,
        "diff_out": cur["out"] - prev["out"],
        "diff_turns": cur["turns"] - prev["turns"],
        "diff_pct": diff_pct,
    }


def collect_report_data(
    cfg: Config,
    since: str | None = None,
    days: int | None = None,
    tz_override: str | None = None,
    now: datetime | None = None,
) -> ReportData:
    if days is not None and days < 1:
        raise VibeTokenError("--days must be >= 1")
    tz = parse_tz(tz_override) if tz_override else cfg.tz
    ref_now = datetime.now(timezone.utc).astimezone(tz) if now is None else now.astimezone(tz)
    tz_label = tz_override or cfg.tz_spec or ref_now.tzname() or str(tz)

    since_d = _parse_since_date(since)
    if days is not None:
        days_start = ref_now.date() - timedelta(days=days - 1)
        since_d = max(since_d, days_start) if since_d is not None else days_start

    prov_data = load_provenance(cfg.provenance_file)
    remote_map, sources_info = _build_remote_map(prov_data)
    source_map = load_source_map(cfg.source_map_file)

    health = HealthStats(imported_sources=sources_info)
    agg: dict[tuple[str, ...], dict[str, int]] = defaultdict(
        lambda: {"turns": 0, "inp": 0, "cc": 0, "cr": 0, "out": 0, "reas": 0}
    )

    _collect_claude(cfg.claude_dst, agg, tz, remote_map, source_map, health)
    _collect_agy(cfg.agy_dst, agg, tz, remote_map, source_map, health)
    latest_rl = _collect_codex(cfg.codex_dst, agg, tz, remote_map, source_map, health)
    _collect_dsh(cfg.resolved_dsh_dst, agg, tz, remote_map, source_map, health)

    rows: list[dict[str, Any]] = []
    for k in sorted(agg):
        row_date, wk, provider, env, proj, model, effort = k
        if since_d is not None and date.fromisoformat(row_date) < since_d:
            continue
        b = agg[k]
        inp_all = b["inp"] + b["cc"] + b["cr"]
        tot = inp_all + b["out"]
        hit = (b["cr"] / inp_all * 100.0) if inp_all > 0 else 0.0
        rows.append(
            {
                "date": row_date,
                "week": wk,
                "provider": provider,
                "environment": env,
                "project": proj,
                "model": model,
                "effort": effort,
                "turns_or_steps": b["turns"],
                "uncached_input_tokens": b["inp"],
                "cache_write_tokens": b["cc"],
                "cache_read_tokens": b["cr"],
                "output_tokens": b["out"],
                "reasoning_output_tokens": b["reas"],
                "total_tokens": tot,
                "cache_hit_pct": f"{hit:.2f}",
            }
        )

    return ReportData(
        rows=rows,
        tz_label=tz_label,
        tz=tz,
        now=ref_now,
        health=health,
        rate_limit=latest_rl,
        weekly_delta=_compute_weekly_delta(rows, ref_now),
    )


def write_csv(rows: list[dict[str, Any]], csv_path: str | Path) -> Path:
    out_path = Path(csv_path).expanduser()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(CSV_FIELDS), lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: r[k] for k in CSV_FIELDS})
    storage.atomic_write_bytes(out_path, buf.getvalue().encode("utf-8-sig"))
    return out_path
