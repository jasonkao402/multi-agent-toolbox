"""Collect Codex usage from local records."""

from __future__ import annotations

import json
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from vibe_token import exporter

from .environment import _heuristic_codex_env, _is_collision_codex, _resolve_env
from .models import HealthStats, RateLimitSnapshot, parse_ts, week_start


def _window_label(slot: str, window_data: dict[str, Any]) -> str:
    wm = window_data.get("window_minutes")
    if wm == 300:
        return "5h"
    if wm == 10080:
        return "7d"
    if isinstance(wm, int) and wm > 0:
        if wm % 1440 == 0:
            return f"{wm // 1440}d"
        if wm % 60 == 0:
            return f"{wm // 60}h"
        return f"{wm}m"
    return "5h" if slot == "primary" else ("7d" if slot == "secondary" else slot)


def _extract_codex_effort(payload: dict[str, Any]) -> str | None:
    eff = payload.get("effort")
    if isinstance(eff, str) and eff:
        return eff
    cm = payload.get("collaboration_mode")
    if isinstance(cm, dict) and isinstance(cm.get("settings"), dict):
        val = cm["settings"].get("reasoning_effort")
        if isinstance(val, str) and val:
            return val
    ts = payload.get("thread_settings")
    if isinstance(ts, dict):
        val = ts.get("reasoning_effort")
        if isinstance(val, str) and val:
            return val
        tcm = ts.get("collaboration_mode")
        if isinstance(tcm, dict) and isinstance(tcm.get("settings"), dict):
            val = tcm["settings"].get("reasoning_effort")
            if isinstance(val, str) and val:
                return val
    return None


def _parse_rate_limit(rl: dict[str, Any], dt: datetime, tz: tzinfo) -> RateLimitSnapshot | None:
    windows: list[dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        win = rl.get(slot)
        if not isinstance(win, dict):
            continue
        used_raw = win.get("used_percent")
        used = float(used_raw) if isinstance(used_raw, (int, float)) else None
        resets_dt = parse_ts(win.get("resets_at"), tz)
        if used is None and resets_dt is None:
            continue
        windows.append(
            {
                "slot": slot,
                "label": _window_label(slot, win),
                "used_percent": used,
                "resets_at": resets_dt,
            }
        )
    if not windows:
        return None
    return RateLimitSnapshot(
        observed_at=dt,
        limit_id=str(rl.get("limit_id") or "codex"),
        plan_type=str(rl.get("plan_type") or ""),
        windows=windows,
    )


def _collect_codex(
    codex_dst: Path,
    agg: dict[tuple[str, ...], dict[str, int]],
    tz: tzinfo,
    remote_map: dict[str, str],
    source_map: dict[str, str],
    health: HealthStats,
) -> RateLimitSnapshot | None:
    files: list[Path] = []
    if codex_dst.is_dir():
        for sub in exporter.CODEX_SUBDIRS:
            sub_dir = codex_dst / sub
            if sub_dir.is_dir():
                files.extend(sorted(sub_dir.rglob("*.jsonl")))
    health.scanned_files["codex"] = len(files)

    latest_rl: RateLimitSnapshot | None = None

    for p in files:
        rel = p.relative_to(codex_dst)
        rel_key = f"codex/{rel.as_posix()}"
        if _is_collision_codex(rel):
            health.collision_files += 1

        cwd = ""
        model = "unknown"
        effort = ""
        prev_sig: str | None = None
        prev_hw = {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": 0,
        }
        buffered: list[tuple[tuple[str, ...], int, int, int, int, int]] = []
        reported_total_max = 0
        file_dups = 0

        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                t = row.get("type")
                pl = row.get("payload")
                if not isinstance(pl, dict):
                    continue
                if t == "session_meta":
                    if pl.get("cwd"):
                        cwd = str(pl["cwd"])
                elif t == "turn_context":
                    if pl.get("model"):
                        model = str(pl["model"])
                    eff = _extract_codex_effort(pl)
                    if eff:
                        effort = eff
                elif t == "event_msg" and pl.get("type") == "token_count":
                    dt = parse_ts(row.get("timestamp"), tz)
                    rl = pl.get("rate_limits")
                    if isinstance(rl, dict) and dt is not None:
                        snap = _parse_rate_limit(rl, dt, tz)
                        if snap is not None and (latest_rl is None or snap.observed_at >= latest_rl.observed_at):
                            latest_rl = snap

                    info = pl.get("info")
                    if not isinstance(info, dict):
                        continue
                    tot_u = info.get("total_token_usage")
                    last_u = info.get("last_token_usage")
                    if not isinstance(tot_u, dict) and not isinstance(last_u, dict):
                        continue
                    sig = json.dumps([tot_u, last_u], sort_keys=True)
                    if sig == prev_sig:
                        file_dups += 1
                        continue
                    prev_sig = sig

                    if isinstance(tot_u, dict) and isinstance(tot_u.get("total_tokens"), (int, float)):
                        reported_total_max = max(reported_total_max, int(tot_u["total_tokens"]))

                    if isinstance(last_u, dict):
                        d_inp = int(last_u.get("input_tokens") or 0)
                        d_cr = int(last_u.get("cached_input_tokens") or 0)
                        d_cc = int(last_u.get("cache_write_input_tokens") or 0)
                        d_out = int(last_u.get("output_tokens") or 0)
                        d_reas = int(last_u.get("reasoning_output_tokens") or 0)
                        if isinstance(tot_u, dict):
                            for key in prev_hw:
                                prev_hw[key] = max(prev_hw[key], int(tot_u.get(key) or 0))
                    else:
                        assert isinstance(tot_u, dict)
                        cur = {key: int(tot_u.get(key) or 0) for key in prev_hw}
                        d_inp = max(0, cur["input_tokens"] - prev_hw["input_tokens"])
                        d_cr = max(0, cur["cached_input_tokens"] - prev_hw["cached_input_tokens"])
                        d_cc = max(0, cur["cache_write_input_tokens"] - prev_hw["cache_write_input_tokens"])
                        d_out = max(0, cur["output_tokens"] - prev_hw["output_tokens"])
                        d_reas = max(0, cur["reasoning_output_tokens"] - prev_hw["reasoning_output_tokens"])
                        for key in prev_hw:
                            prev_hw[key] = max(prev_hw[key], cur[key])

                    uncached_inp = max(0, d_inp - d_cr - d_cc)
                    if uncached_inp == 0 and d_cr == 0 and d_cc == 0 and d_out == 0:
                        continue
                    if dt is None:
                        continue
                    proj = cwd if cwd else "unknown"
                    buffered.append(
                        (
                            (dt.date().isoformat(), week_start(dt), "codex", "", proj, model, effort),
                            uncached_inp,
                            d_cc,
                            d_cr,
                            d_out,
                            d_reas,
                        )
                    )

        health.duplicate_entries += file_dups
        if not buffered:
            if reported_total_max > 0:
                health.legacy_files += 1
                health.legacy_total_tokens += reported_total_max
            else:
                health.empty_sessions += 1
            continue

        env = _resolve_env(rel_key, remote_map, source_map, _heuristic_codex_env(cwd, rel))
        for raw_k, uncached_inp, d_cc, d_cr, d_out, d_reas in buffered:
            k = (raw_k[0], raw_k[1], raw_k[2], env, raw_k[4], raw_k[5], raw_k[6])
            b = agg[k]
            b["turns"] += 1
            b["inp"] += uncached_inp
            b["cc"] += d_cc
            b["cr"] += d_cr
            b["out"] += d_out
            b["reas"] += d_reas

    return latest_rl
