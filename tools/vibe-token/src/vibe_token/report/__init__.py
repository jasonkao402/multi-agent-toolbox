"""Offline usage reporting and CSV export."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import TextIO

from vibe_token.config import Config

from .aggregate import CSV_FIELDS, collect_report_data, write_csv
from .models import HealthStats, RateLimitSnapshot, ReportData, parse_ts, week_start
from .render import render_report

__all__ = [
    "CSV_FIELDS",
    "HealthStats",
    "RateLimitSnapshot",
    "ReportData",
    "collect_report_data",
    "parse_ts",
    "render_report",
    "run_report",
    "week_start",
    "write_csv",
]


def run_report(
    cfg: Config,
    since: str | None = None,
    days: int | None = None,
    tz_override: str | None = None,
    csv_path: str | Path | None = None,
    no_color: bool = False,
    stream: TextIO | None = None,
    now: datetime | None = None,
) -> ReportData:
    data = collect_report_data(cfg, since=since, days=days, tz_override=tz_override, now=now)
    if csv_path:
        out = write_csv(data.rows, csv_path)
        print(f"Wrote {len(data.rows)} rows to {out}", file=sys.stderr)
    render_report(data, stream=stream, no_color=no_color)
    return data
