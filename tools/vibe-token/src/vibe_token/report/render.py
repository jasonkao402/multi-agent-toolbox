"""Render usage summaries and health statistics with Rich."""

from __future__ import annotations

import sys
from collections import defaultdict
from datetime import datetime
from typing import Any, TextIO

from rich import box
from rich.console import Console
from rich.markup import escape as markup_escape
from rich.panel import Panel
from rich.table import Table

from .models import ReportData


def _format_tokens(val: int) -> str:
    if abs(val) >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if abs(val) >= 1_000:
        return f"{val / 1_000:.1f}K"
    return str(val)


def _format_countdown(resets_at: datetime | None, now: datetime) -> str:
    if resets_at is None:
        return "-"
    secs = int((resets_at - now).total_seconds())
    if secs <= 0:
        return "resetting"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _group_stats(rows: list[dict[str, Any]], key_fn) -> list[tuple[str, dict[str, int]]]:
    groups: dict[str, dict[str, int]] = defaultdict(
        lambda: {"turns": 0, "inp": 0, "cc": 0, "cr": 0, "out": 0, "reas": 0, "total": 0}
    )
    for r in rows:
        b = groups[key_fn(r)]
        b["turns"] += r["turns_or_steps"]
        b["inp"] += r["uncached_input_tokens"]
        b["cc"] += r["cache_write_tokens"]
        b["cr"] += r["cache_read_tokens"]
        b["out"] += r["output_tokens"]
        b["reas"] += r["reasoning_output_tokens"]
        b["total"] += r["total_tokens"]
    return sorted(groups.items(), key=lambda x: -x[1]["total"])


def _cache_pct(stats: dict[str, int]) -> float:
    inp_all = stats["inp"] + stats["cc"] + stats["cr"]
    return (stats["cr"] / inp_all * 100.0) if inp_all > 0 else 0.0


def _breakdown_table(title: str, key_label: str, items: list[tuple[str, dict[str, int]]], grand_total: int) -> Table:
    table = Table(title=title, box=box.SIMPLE_HEAVY, show_edge=False)
    table.add_column(key_label, style="cyan", overflow="fold")
    table.add_column("Total", justify="right", style="bold")
    table.add_column("Share", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Turns", justify="right")
    table.add_column("Cache Hit", justify="right", style="green")
    for label, s in items:
        share = (s["total"] / grand_total * 100.0) if grand_total > 0 else 0.0
        table.add_row(
            markup_escape(label),
            _format_tokens(s["total"]),
            f"{share:5.1f}%",
            _format_tokens(s["out"]),
            str(s["turns"]),
            f"{_cache_pct(s):5.1f}%",
        )
    return table


def render_report(data: ReportData, stream: TextIO | None = None, no_color: bool = False) -> None:
    out = sys.stdout if stream is None else stream
    disable_color = no_color or not out.isatty()
    console = (
        Console(file=out, no_color=True, color_system=None, force_terminal=False, width=120)
        if disable_color
        else Console(file=out)
    )

    rows = data.rows
    tot_inp = sum(r["uncached_input_tokens"] for r in rows)
    tot_cc = sum(r["cache_write_tokens"] for r in rows)
    tot_cr = sum(r["cache_read_tokens"] for r in rows)
    tot_out = sum(r["output_tokens"] for r in rows)
    tot_reas = sum(r["reasoning_output_tokens"] for r in rows)
    tot_turns = sum(r["turns_or_steps"] for r in rows)
    inp_all = tot_inp + tot_cc + tot_cr
    grand = inp_all + tot_out
    hit_pct = (tot_cr / inp_all * 100.0) if inp_all > 0 else 0.0

    if rows:
        date_span = f"{rows[0]['date']} .. {rows[-1]['date']}"
    else:
        date_span = "no matching records"

    summary_lines = [
        f"Range: [bold]{markup_escape(date_span)}[/bold] (tz: {markup_escape(data.tz_label)})",
        f"Total: [bold]{_format_tokens(grand)}[/bold] ({grand:,}) | Turns/Steps: [bold]{tot_turns:,}[/bold] | Cache Hit: [bold green]{hit_pct:.2f}%[/bold green]",
        (
            f"Tokens: uncached={_format_tokens(tot_inp)}  "
            f"cache_write={_format_tokens(tot_cc)}  "
            f"cache_read={_format_tokens(tot_cr)}  "
            f"output={_format_tokens(tot_out)}  "
            f"reasoning={_format_tokens(tot_reas)}"
        ),
    ]
    console.print(Panel("\n".join(summary_lines), title="vibe-token Usage Overview", border_style="blue"))

    if not rows:
        console.print("No usage records found for the selected filter.")
    else:
        # Weekly breakdown (Mon-Sun) + current vs previous week delta
        by_week: dict[str, dict[str, int]] = defaultdict(
            lambda: {"turns": 0, "inp": 0, "cc": 0, "cr": 0, "out": 0, "reas": 0, "total": 0, "days": 0}
        )
        week_days: dict[str, set[str]] = defaultdict(set)
        for r in rows:
            b = by_week[r["week"]]
            b["turns"] += r["turns_or_steps"]
            b["inp"] += r["uncached_input_tokens"]
            b["cc"] += r["cache_write_tokens"]
            b["cr"] += r["cache_read_tokens"]
            b["out"] += r["output_tokens"]
            b["reas"] += r["reasoning_output_tokens"]
            b["total"] += r["total_tokens"]
            week_days[r["week"]].add(r["date"])

        w_table = Table(title="Weekly Usage (Mon-Sun)", box=box.SIMPLE_HEAVY, show_edge=False)
        w_table.add_column("Week", style="cyan")
        w_table.add_column("Days", justify="right")
        w_table.add_column("Total", justify="right", style="bold")
        w_table.add_column("Output", justify="right")
        w_table.add_column("Turns", justify="right")
        w_table.add_column("Cache Hit", justify="right", style="green")
        for wk in sorted(by_week):
            s = by_week[wk]
            w_table.add_row(
                wk,
                str(len(week_days[wk])),
                _format_tokens(s["total"]),
                _format_tokens(s["out"]),
                str(s["turns"]),
                f"{_cache_pct(s):5.1f}%",
            )
        console.print(w_table)

        if data.weekly_delta is not None:
            wd = data.weekly_delta
            sign = "+" if wd["diff_total"] >= 0 else ""
            pct_str = f"{sign}{wd['diff_pct']:.1f}%" if wd["diff_pct"] is not None else "N/A"
            out_sign = "+" if wd["diff_out"] >= 0 else ""
            turns_sign = "+" if wd["diff_turns"] >= 0 else ""
            console.print(
                f"Week Delta ({wd['cur_week']} vs {wd['prev_week']}): "
                f"total {_format_tokens(wd['prev']['total'])} -> {_format_tokens(wd['cur']['total'])} "
                f"({sign}{_format_tokens(wd['diff_total'])}, {pct_str}) | "
                f"output {out_sign}{_format_tokens(wd['diff_out'])} | "
                f"turns {turns_sign}{wd['diff_turns']}"
            )

        # Daily breakdown (latest 14 days present)
        by_day = sorted(_group_stats(rows, lambda r: r["date"]), key=lambda x: x[0])[-14:]
        d_table = Table(title="Daily Usage (Recent Days)", box=box.SIMPLE_HEAVY, show_edge=False)
        d_table.add_column("Date", style="cyan")
        d_table.add_column("Total", justify="right", style="bold")
        d_table.add_column("Output", justify="right")
        d_table.add_column("Turns", justify="right")
        d_table.add_column("Cache Hit", justify="right", style="green")
        for day, s in by_day:
            d_table.add_row(
                day,
                _format_tokens(s["total"]),
                _format_tokens(s["out"]),
                str(s["turns"]),
                f"{_cache_pct(s):5.1f}%",
            )
        console.print(d_table)

        console.print(_breakdown_table("By Provider", "Provider", _group_stats(rows, lambda r: r["provider"]), grand))
        console.print(_breakdown_table("By Environment", "Environment", _group_stats(rows, lambda r: r["environment"]), grand))
        console.print(_breakdown_table("By Model", "Model", _group_stats(rows, lambda r: r["model"]), grand))

        effort_items = _group_stats(rows, lambda r: r["effort"] or "(none)")
        console.print(_breakdown_table("By Effort", "Effort", effort_items, grand))

        top_projects = _group_stats(rows, lambda r: r["project"])[:10]
        console.print(_breakdown_table("Top Projects", "Project", top_projects, grand))

    # Codex rate limits
    if data.rate_limit is not None:
        rl = data.rate_limit
        plan_note = f" (plan: {markup_escape(rl.plan_type)})" if rl.plan_type else ""
        rl_table = Table(
            title=(
                f"Codex Rate Limits ({markup_escape(rl.limit_id)}{plan_note}, "
                f"at {rl.observed_at.isoformat(timespec='seconds')})"
            ),
            box=box.SIMPLE_HEAVY,
            show_edge=False,
        )
        rl_table.add_column("Window", style="cyan")
        rl_table.add_column("Used", justify="right", style="bold")
        rl_table.add_column("Reset In", justify="right")
        rl_table.add_column("Resets At", justify="right")
        for win in rl.windows:
            used_str = f"{win['used_percent']:.1f}%" if win["used_percent"] is not None else "-"
            resets_at = win["resets_at"]
            rl_table.add_row(
                markup_escape(str(win["label"])),
                used_str,
                _format_countdown(resets_at, data.now),
                resets_at.isoformat(timespec="minutes") if resets_at is not None else "-",
            )
        console.print(rl_table)

    # Health summary
    h = data.health
    health_lines = [
        (
            f"Scanned files: claude={h.scanned_files['claude']}, "
            f"antigravity={h.scanned_files['antigravity']}, codex={h.scanned_files['codex']}, "
            f"dsh={h.scanned_files['dsh']}"
        ),
        (
            f"Excluded Codex aggregate-only legacy (no breakdown): "
            f"{h.legacy_files} files ({_format_tokens(h.legacy_total_tokens)} tokens)"
        ),
        (
            f"Empty sessions: {h.empty_sessions} | "
            f"Duplicate entries skipped: {h.duplicate_entries} | "
            f"Collision-renamed files: {h.collision_files}"
        ),
    ]
    if h.imported_sources:
        for src in h.imported_sources:
            health_lines.append(
                f"Imported source {markup_escape('[' + src['label'] + ']')}: "
                f"last_import_at={markup_escape(src['last_import_at'])} ({markup_escape(src['files'])} files)"
            )
    else:
        health_lines.append("Imported sources: none recorded in imported_sources.json")
    console.print(Panel("\n".join(health_lines), title="Health", border_style="yellow"))
