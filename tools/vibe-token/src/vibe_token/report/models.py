"""Report data structures and shared timestamp conventions."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any


@dataclass
class HealthStats:
    imported_sources: list[dict[str, str]] = field(default_factory=list)
    legacy_files: int = 0
    legacy_total_tokens: int = 0
    empty_sessions: int = 0
    duplicate_entries: int = 0
    collision_files: int = 0
    scanned_files: dict[str, int] = field(
        default_factory=lambda: {"claude": 0, "antigravity": 0, "codex": 0, "dsh": 0}
    )


@dataclass
class RateLimitSnapshot:
    observed_at: datetime
    limit_id: str
    plan_type: str
    windows: list[dict[str, Any]]


@dataclass
class ReportData:
    rows: list[dict[str, Any]]
    tz_label: str
    tz: tzinfo
    now: datetime
    health: HealthStats
    rate_limit: RateLimitSnapshot | None
    weekly_delta: dict[str, Any] | None


def parse_ts(ts_val: Any, tz: tzinfo) -> datetime | None:
    if not ts_val:
        return None
    if isinstance(ts_val, (int, float)):
        val = float(ts_val)
        if val > 1e12:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, tz=tz)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(ts_val, str):
        text = ts_val.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz)
    return None


def week_start(dt: datetime) -> str:
    d = dt.date()
    return (d - timedelta(days=d.weekday())).isoformat()
