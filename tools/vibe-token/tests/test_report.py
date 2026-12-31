"""Tests for offline report generation, env precedence, rate_limits, legacy stats, and CSV output."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from vibe_token import report
from vibe_token.config import Config
from tests.test_exporter import _write_jsonl


def _make_cfg(root: Path) -> Config:
    data = root / "data"
    return Config(
        data_dir=data,
        claude_dst=root / "claude",
        agy_dst=data / "brain",
        codex_dst=data / "codex",
        dsh_dst=data / "dsh",
        lock_file=data / ".sync-agent-usage.lock",
        provenance_file=data / "imported_sources.json",
        source_map_file=data / "source_map.json",
        win_home=None,
        tz_spec="UTC",
        claude_volume="claude-code-config",
        agy_volume="antigravity-config",
        codex_volume="codex-config",
        dsh_volume="dsh-config",
    )


class TestReport(unittest.TestCase):
    def test_report_facade(self) -> None:
        from vibe_token.report import aggregate, models, render

        self.assertIs(report.collect_report_data, aggregate.collect_report_data)
        self.assertIs(report.write_csv, aggregate.write_csv)
        self.assertIs(report.CSV_FIELDS, aggregate.CSV_FIELDS)
        self.assertIs(report.render_report, render.render_report)
        self.assertIs(report.HealthStats, models.HealthStats)
        self.assertIs(report.RateLimitSnapshot, models.RateLimitSnapshot)
        self.assertIs(report.ReportData, models.ReportData)
        self.assertTrue(callable(report.run_report))
        dt = report.parse_ts("2026-12-27T23:59:59Z", timezone.utc)
        self.assertEqual(dt, datetime(2026, 12, 27, 23, 59, 59, tzinfo=timezone.utc))
        self.assertEqual(report.week_start(dt), "2026-12-21")

    def test_empty_data_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(root)
            buf = io.StringIO()
            csv_out = root / "empty.csv"
            data = report.run_report(cfg, csv_path=csv_out, stream=buf)
            self.assertEqual(data.rows, [])
            self.assertIn("No usage records found", buf.getvalue())
            self.assertNotIn("\x1b[", buf.getvalue())
            raw = csv_out.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            header = raw.decode("utf-8-sig").strip().split(",")
            self.assertEqual(tuple(header), report.CSV_FIELDS)

    def test_report_dedup_env_priority_zero_docker_rate_limits_legacy_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(root)
            cfg.data_dir.mkdir(parents=True, exist_ok=True)

            # Claude: duplicate (proj, reqId, msgId) -> keep larger total
            _write_jsonl(
                cfg.claude_dst / "-workspaces-demo/s1.jsonl",
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-29T01:00:00Z",
                        "requestId": "req-1",
                        "effort": "high",
                        "message": {
                            "id": "msg-1", "model": "claude-sonnet",
                            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0},
                        },
                    },
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-29T01:00:01Z",
                        "requestId": "req-1",
                        "effort": "high",
                        "message": {
                            "id": "msg-1", "model": "claude-sonnet",
                            "usage": {
                                "input_tokens": 100, "output_tokens": 50,
                                "cache_creation_input_tokens": 25, "cache_read_input_tokens": 375,
                            },
                        },
                    },
                ],
            )
            # Empty Claude session
            _write_jsonl(cfg.claude_dst / "c--Users-demo/empty.jsonl", [{"type": "user", "message": {"content": "[prompt 1]"}}])
            # Remote Claude session (collision-renamed)
            _write_jsonl(
                cfg.claude_dst / "peer-x__proj/r1.jsonl",
                [
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-22T23:30:00Z",  # previous week in UTC; next day in +08:00
                        "requestId": "req-r",
                        "message": {
                            "id": "msg-r", "model": "claude-opus",
                            "usage": {"input_tokens": 200, "output_tokens": 100, "cache_read_input_tokens": 200},
                        },
                    }
                ],
            )

            # Agy valid depth-1 (mapped via source_map.json) + nested depth-2 (ignored)
            _write_jsonl(
                cfg.agy_dst / "conv-1/.system_generated/logs/transcript.jsonl",
                [
                    {
                        "created_at": "2026-12-29T02:00:00Z", "model": "gemini-a",
                        "input_tokens": 100, "cache_read_tokens": 300, "output_tokens": 50,
                    }
                ],
            )
            _write_jsonl(
                cfg.agy_dst / "conv-1/deep/.system_generated/logs/transcript.jsonl",
                [{"created_at": "2026-12-29T02:00:00Z", "model": "ignored", "input_tokens": 9999}],
            )

            # Codex normal session with consecutive duplicate token_count + rate_limits
            tok_info = {
                "total_token_usage": {
                    "input_tokens": 500, "cached_input_tokens": 400,
                    "output_tokens": 100, "reasoning_output_tokens": 30, "total_tokens": 600,
                },
                "last_token_usage": {
                    "input_tokens": 500, "cached_input_tokens": 400,
                    "output_tokens": 100, "reasoning_output_tokens": 30,
                },
            }
            _write_jsonl(
                cfg.codex_dst / "sessions/2026/12/29/rollout-1.jsonl",
                [
                    {"timestamp": "2026-12-29T03:00:00Z", "type": "session_meta", "payload": {"id": "cx-1", "cwd": "/home/u/app"}},
                    {"timestamp": "2026-12-29T03:00:01Z", "type": "turn_context", "payload": {"model": "gpt-a", "effort": "medium"}},
                    {"timestamp": "2026-12-29T03:00:02Z", "type": "event_msg", "payload": {"type": "token_count", "info": tok_info}},
                    {"timestamp": "2026-12-29T03:00:03Z", "type": "event_msg", "payload": {
                        "type": "token_count", "info": tok_info,  # duplicate signature
                        "rate_limits": {
                            "limit_id": "codex[main]",
                            "plan_type": "pro",
                            "primary": {"used_percent": 42.0, "window_minutes": 300, "resets_at": "2026-12-29T06:00:00Z"},
                            "secondary": {"used_percent": 15.5, "window_minutes": 10080, "resets_at": "2027-01-02T03:00:00Z"},
                        },
                    }},
                ],
            )
            # Valid Codex session marked history_mode="legacy" WITH full breakdown tokens -> MUST be counted
            _write_jsonl(
                cfg.codex_dst / "sessions/2026/12/28/rollout-legacy-valid.jsonl",
                [
                    {
                        "timestamp": "2026-12-28T05:00:00Z", "type": "session_meta",
                        "payload": {"id": "cx-leg-valid", "cwd": "/home/u/legacy-valid", "history_mode": "legacy"},
                    },
                    {
                        "timestamp": "2026-12-28T05:00:01Z", "type": "turn_context",
                        "payload": {"model": "gpt-leg-valid", "effort": "high"},
                    },
                    {
                        "timestamp": "2026-12-28T05:00:02Z", "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 200, "cached_input_tokens": 100,
                                    "output_tokens": 40, "reasoning_output_tokens": 10, "total_tokens": 240,
                                },
                                "last_token_usage": {
                                    "input_tokens": 200, "cached_input_tokens": 100,
                                    "output_tokens": 40, "reasoning_output_tokens": 10,
                                },
                            },
                        },
                    },
                ],
            )
            # Aggregate-only Codex legacy file (history_mode="paginated", zero breakdown, total_tokens>0) -> excluded into Health
            _write_jsonl(
                cfg.codex_dst / "archived_sessions/rollout-aggregate-only.jsonl",
                [
                    {
                        "timestamp": "2026-12-20T01:00:00Z", "type": "session_meta",
                        "payload": {"id": "cx-agg-only", "history_mode": "paginated"},
                    },
                    {
                        "timestamp": "2026-12-20T01:00:01Z", "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 0, "cached_input_tokens": 0,
                                    "output_tokens": 0, "total_tokens": 1500,
                                },
                                "last_token_usage": {
                                    "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
                                },
                            },
                        },
                    },
                ],
            )

            # Dsh: older v3 (ignored) + newer v4 with isSeeded fork prefix (must not double-count),
            # live assistant/attempt + assistant/message + duplicate seq
            ts_ms = int(datetime(2026, 12, 29, 3, 30, 0, tzinfo=timezone.utc).timestamp() * 1000)
            _write_jsonl(
                cfg.resolved_dsh_dst / "--home-u-dsh--/s-dsh/session.v3.jsonl",
                [
                    {"type": "session", "version": 3, "id": "s-dsh", "createdAt": ts_ms,
                     "isSeeded": False, "delegationDepth": 0, "cwd": "/home/u/dsh"},
                    {"type": "assistant/message", "seq": 0, "time": ts_ms,
                     "data": {"turn": 0, "step": 0, "usage": {"inputTokens": 99999, "outputTokens": 1}}},
                ],
            )
            _write_jsonl(
                cfg.resolved_dsh_dst / "--home-u-dsh--/s-dsh/session.v4.jsonl",
                [
                    {"type": "session", "version": 4, "id": "s-dsh", "createdAt": ts_ms,
                     "isSeeded": True, "delegationDepth": 0, "cwd": "/home/u/dsh"},
                    {"type": "request/header", "seq": 0, "time": ts_ms,
                     "data": {"header": {"config": {"provider": "openrouter", "model": "deepseek/deepseek-reasoner", "reasoningEffort": "high"}}}},
                    # Inherited prefix usage: must be skipped
                    {"type": "assistant/message", "seq": 1, "time": ts_ms + 1000,
                     "data": {"turn": 0, "step": 0, "usage": {"inputTokens": 8888, "outputTokens": 777}}},
                    {"type": "session/end-seed", "seq": 2, "time": ts_ms + 2000, "data": {"inherited": True}},
                    # Live attempt + live message + duplicate seq
                    {"type": "assistant/attempt", "seq": 3, "time": ts_ms + 3000,
                     "data": {"turn": 1, "step": 0, "usage": {"inputTokens": 50, "cacheReadTokens": 150, "outputTokens": 20, "reasoningTokens": 10}}},
                    {"type": "assistant/message", "seq": 4, "time": ts_ms + 4000,
                     "data": {
                         "turn": 1, "step": 1,
                         "message": {"id": "m1", "source": {"provider": "openrouter", "model": "deepseek/deepseek-reasoner"}},
                         "usage": {"inputTokens": 150, "cacheWriteTokens": 50, "cacheReadTokens": 450, "outputTokens": 80, "reasoningTokens": 30},
                     }},
                    {"type": "assistant/message", "seq": 4, "time": ts_ms + 4000,
                     "data": {"turn": 1, "step": 1, "usage": {"inputTokens": 150, "outputTokens": 80}}},
                ],
            )

            # Provenance overrides source_map overrides heuristic
            cfg.provenance_file.write_text(
                json.dumps(
                    {
                        "sources": {
                            "peer-x": {
                                "last_import_at": "2026-12-29T04:00:00+00:00",
                                "files": {"claude/peer-x__proj/r1.jsonl": 1766446200},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            cfg.source_map_file.write_text(
                json.dumps(
                    {
                        "claude/peer-x__proj/r1.jsonl": "WSL",  # must be overridden by imported_sources.json
                        "agy/conv-1/.system_generated/logs/transcript.jsonl": "Win Host",
                    }
                ),
                encoding="utf-8",
            )

            buf = io.StringIO()
            csv_out = root / "out.csv"
            ref_now = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
            with (
                mock.patch("subprocess.run", side_effect=AssertionError("docker/subprocess must never be called")),
                mock.patch("subprocess.Popen", side_effect=AssertionError("docker/subprocess must never be called")),
                mock.patch("shutil.which", side_effect=AssertionError("shutil.which must never be called")),
            ):
                data = report.run_report(cfg, csv_path=csv_out, no_color=True, stream=buf, now=ref_now)

            out_text = buf.getvalue()
            self.assertNotIn("\x1b[", out_text)
            self.assertIn("codex[main]", out_text)
            self.assertIn("[peer-x]", out_text)
            self.assertIn("42.0%", out_text)
            self.assertIn("15.5%", out_text)
            self.assertIn("2h 0m", out_text)
            self.assertIn("2026-12-29T04:00:00+00:00", out_text)
            self.assertIn("Excluded Codex aggregate-only legacy (no breakdown): 1 files (1.5K tokens)", out_text)

            # Check health stats
            self.assertEqual(data.health.legacy_files, 1)
            self.assertEqual(data.health.legacy_total_tokens, 1500)
            self.assertEqual(data.health.empty_sessions, 1)  # only the Claude empty session, NOT aggregate-only Codex
            self.assertEqual(data.health.duplicate_entries, 3)  # 1 claude + 1 codex + 1 dsh
            self.assertEqual(data.health.collision_files, 1)  # peer-x__proj
            self.assertEqual(data.health.scanned_files["dsh"], 1)  # only v4, v3 skipped

            # Valid history_mode="legacy" Codex session with breakdown tokens MUST be included
            leg_valid = [r for r in data.rows if r["project"] == "/home/u/legacy-valid"]
            self.assertEqual(len(leg_valid), 1)
            self.assertEqual(leg_valid[0]["model"], "gpt-leg-valid")
            self.assertEqual(leg_valid[0]["effort"], "high")
            self.assertEqual(leg_valid[0]["total_tokens"], 240)
            self.assertEqual(leg_valid[0]["cache_hit_pct"], "50.00")

            # Check CSV BOM + exact 15 columns + numeric values
            raw_csv = csv_out.read_bytes()
            self.assertTrue(raw_csv.startswith(b"\xef\xbb\xbf"))
            csv_rows = list(csv.DictReader(io.StringIO(raw_csv.decode("utf-8-sig"))))
            self.assertEqual(tuple(csv_rows[0].keys()), report.CSV_FIELDS)
            by_prov = {r["provider"]: r for r in csv_rows if r["date"] == "2026-12-29"}

            # Claude: uncached=100, cc=25, cr=375, out=50 -> total=550, hit=375/500=75.00%
            self.assertEqual(by_prov["claude"]["environment"], "Devcontainer")  # heuristic
            self.assertEqual(by_prov["claude"]["total_tokens"], "550")
            self.assertEqual(by_prov["claude"]["cache_hit_pct"], "75.00")

            # Agy: uncached=100, cr=300, out=50 -> total=450, hit=75.00%
            self.assertEqual(by_prov["antigravity"]["environment"], "Win Host")  # source_map
            self.assertEqual(by_prov["antigravity"]["total_tokens"], "450")
            self.assertEqual(by_prov["antigravity"]["cache_hit_pct"], "75.00")

            # Codex: uncached=100 (500-400), cr=400, out=100, reas=30 -> total=600, hit=80.00%
            self.assertEqual(by_prov["codex"]["environment"], "WSL")  # heuristic
            self.assertEqual(by_prov["codex"]["effort"], "medium")
            self.assertEqual(by_prov["codex"]["reasoning_output_tokens"], "30")
            self.assertEqual(by_prov["codex"]["total_tokens"], "600")
            self.assertEqual(by_prov["codex"]["cache_hit_pct"], "80.00")

            # Dsh: attempt(50,0,150,20,10) + msg(150,50,450,80,30) -> inp=200, cc=50, cr=600, out=100, reas=40, tot=950, hit=600/850=70.59%
            self.assertEqual(by_prov["dsh"]["environment"], "WSL")
            self.assertEqual(by_prov["dsh"]["model"], "deepseek/deepseek-reasoner")
            self.assertEqual(by_prov["dsh"]["effort"], "high")
            self.assertEqual(by_prov["dsh"]["turns_or_steps"], "2")
            self.assertEqual(by_prov["dsh"]["uncached_input_tokens"], "200")
            self.assertEqual(by_prov["dsh"]["cache_write_tokens"], "50")
            self.assertEqual(by_prov["dsh"]["cache_read_tokens"], "600")
            self.assertEqual(by_prov["dsh"]["output_tokens"], "100")
            self.assertEqual(by_prov["dsh"]["reasoning_output_tokens"], "40")
            self.assertEqual(by_prov["dsh"]["total_tokens"], "950")
            self.assertEqual(by_prov["dsh"]["cache_hit_pct"], "70.59")

            # Remote override check
            rem = [r for r in csv_rows if r["project"] == "peer-x__proj"][0]
            self.assertEqual(rem["environment"], "Remote:peer-x")
            self.assertEqual(rem["date"], "2026-12-22")

            # Timezone shift + --since + --days filtering
            data_tpe = report.collect_report_data(cfg, tz_override="+08:00", since="2026-12-23", now=ref_now)
            rem_tpe = [r for r in data_tpe.rows if r["project"] == "peer-x__proj"][0]
            self.assertEqual(rem_tpe["date"], "2026-12-23")

            data_1d = report.collect_report_data(cfg, days=1, now=ref_now)
            self.assertEqual({r["date"] for r in data_1d.rows}, {"2026-12-29"})


if __name__ == "__main__":
    unittest.main()
