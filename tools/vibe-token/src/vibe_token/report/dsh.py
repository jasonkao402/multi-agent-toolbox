"""Collect DeepSeek Harness usage from local records."""

from __future__ import annotations

import json
from datetime import tzinfo
from pathlib import Path
from typing import Any

from vibe_token import exporter

from .environment import _heuristic_dsh_env, _is_collision_claude_or_agy, _resolve_env
from .models import HealthStats, parse_ts, week_start


def _collect_dsh(
    dsh_dst: Path,
    agg: dict[tuple[str, ...], dict[str, int]],
    tz: tzinfo,
    remote_map: dict[str, str],
    source_map: dict[str, str],
    health: HealthStats,
) -> None:
    best: dict[tuple[str, str], tuple[int, int, Path, Path]] = {}
    if dsh_dst.is_dir():
        for p in sorted(dsh_dst.rglob("session*.jsonl")):
            if not p.is_file():
                continue
            rel = p.relative_to(dsh_dst)
            if not exporter.is_dsh_session_rel(rel):
                continue
            ver = exporter.dsh_generation_version(rel.name)
            if ver is None:
                continue
            mtime_ns = p.stat().st_mtime_ns
            key = (rel.parts[0], rel.parts[1])
            prev = best.get(key)
            if prev is None or (ver, mtime_ns) > (prev[0], prev[1]):
                best[key] = (ver, mtime_ns, rel, p)

    selected = [best[k] for k in sorted(best)]
    health.scanned_files["dsh"] = len(selected)

    for _, _, rel, p in selected:
        rel_key = f"dsh/{rel.as_posix()}"
        if _is_collision_claude_or_agy(rel):
            health.collision_files += 1

        parsed_rows: list[dict[str, Any]] = []
        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    parsed_rows.append(row)

        is_seeded = False
        cwd = ""
        last_inherited_cut = -1
        for idx, row in enumerate(parsed_rows):
            t = row.get("type")
            if t == "session":
                is_seeded = bool(row.get("isSeeded"))
                if isinstance(row.get("cwd"), str) and row["cwd"]:
                    cwd = row["cwd"]
            elif t == "session/end-seed":
                d = row.get("data")
                if isinstance(d, dict) and d.get("inherited") is True:
                    last_inherited_cut = idx

        model = "unknown"
        effort = ""
        seen_seq: set[int] = set()
        buffered: list[tuple[tuple[str, ...], int, int, int, int, int]] = []
        file_dups = 0

        for idx, row in enumerate(parsed_rows):
            t = row.get("type")
            d = row.get("data")
            if not isinstance(d, dict):
                continue
            if t == "working-directory/change":
                new_cwd = d.get("cwd")
                if isinstance(new_cwd, str) and new_cwd:
                    cwd = new_cwd
                continue
            if t == "request/header":
                hdr = d.get("header")
                cfg_obj = hdr.get("config") if isinstance(hdr, dict) else None
                if isinstance(cfg_obj, dict):
                    if isinstance(cfg_obj.get("model"), str) and cfg_obj["model"]:
                        model = cfg_obj["model"]
                    eff = cfg_obj.get("reasoningEffort")
                    if isinstance(eff, str):
                        effort = eff
                continue
            if t == "request/context":
                if isinstance(d.get("model"), str) and d["model"]:
                    model = d["model"]
                continue

            if t not in ("assistant/message", "assistant/attempt"):
                continue

            # Update tracked model even during seed prefix, but never double-count inherited usage.
            row_model = model
            if t == "assistant/message":
                msg = d.get("message")
                src = msg.get("source") if isinstance(msg, dict) else None
                if isinstance(src, dict) and isinstance(src.get("model"), str) and src["model"]:
                    row_model = src["model"]
                    model = row_model

            if is_seeded and idx <= last_inherited_cut:
                continue

            seq = row.get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool):
                if seq in seen_seq:
                    file_dups += 1
                    continue
                seen_seq.add(seq)

            u = d.get("usage")
            if not isinstance(u, dict):
                continue
            inp = int(u.get("inputTokens") or 0)
            cc = int(u.get("cacheWriteTokens") or 0)
            cr = int(u.get("cacheReadTokens") or 0)
            out = int(u.get("outputTokens") or 0)
            reas = int(u.get("reasoningTokens") or 0)
            if inp == 0 and cc == 0 and cr == 0 and out == 0:
                continue
            dt = parse_ts(row.get("time"), tz)
            if dt is None:
                continue
            proj = cwd if cwd else rel.parts[0]
            buffered.append(
                (
                    (dt.date().isoformat(), week_start(dt), "dsh", "", proj, row_model, effort),
                    inp,
                    cc,
                    cr,
                    out,
                    reas,
                )
            )

        health.duplicate_entries += file_dups
        if not buffered:
            health.empty_sessions += 1
            continue

        env = _resolve_env(rel_key, remote_map, source_map, _heuristic_dsh_env(cwd, rel))
        for raw_k, inp, cc, cr, out, reas in buffered:
            k = (raw_k[0], raw_k[1], raw_k[2], env, raw_k[4], raw_k[5], raw_k[6])
            b = agg[k]
            b["turns"] += 1
            b["inp"] += inp
            b["cc"] += cc
            b["cr"] += cr
            b["out"] += out
            b["reas"] += reas
