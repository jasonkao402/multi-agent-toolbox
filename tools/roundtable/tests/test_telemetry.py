"""Exercise public commands in disposable repositories. All identities and usage are synthetic."""

import contextlib
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from unittest import mock

from roundtable import cli, models, tasks, usage
from roundtable import telemetry as t
from tests import test_tasks as fixtures
from tests.test_roundtable import TempRepo


class TestTelemetry(TempRepo):
    edit = fixtures.TestTasks.edit
    fill_card = fixtures.TestTasks.fill_card
    fill_handoff = fixtures.TestTasks.fill_handoff
    fill_review = fixtures.TestTasks.fill_review

    def command(self, *argv, code=0):
        out = io.StringIO()
        with (
            mock.patch("sys.argv", ["roundtable", *argv, "--repo", str(self.repo)]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
            self.assertRaises(SystemExit) as stop,
        ):
            cli.main()
        self.assertEqual(stop.exception.code, code, out.getvalue())
        return out.getvalue()

    def data(self, *argv):
        return json.loads(self.command(*argv, "--json"))

    def setUp(self):
        super().setUp()
        self.git("commit", "-qm", "base")
        self.command("new", "test")
        self.folder = self.repo / "ai/T001_test"
        self.card = self.folder / "task.md"
        self.fill_card()
        self.write("src/core.py", "CORE=2\n")
        self.command("start", "T001", "--agent", "A", "--model", "gemini_2.5_flash_high", "--environment", "wsl")

    def handoff(self, n=1):
        self.command("handoff", "T001", "--base", "HEAD", code=2)
        self.fill_handoff("已修：測試")
        self.command("handoff", "T001")
        self.command("handoff", "T001")

    def review(self, n=1, agent="B", failed=False, verdict="做到"):
        self.handoff(n)
        self.command("start", "T001", "--role", "reviewer", "--agent", agent, "--model", "gemini_2.5_pro")
        if failed:
            self.fill_review(n, findings=fixtures.FINDING.format(n=n), A1="沒做到")
        else:
            self.fill_review(n, verdict=verdict)
        self.command("seal", "T001")

    def test_lifecycle_and_groups(self):
        self.command("accept", "T001", code=1)
        self.review()
        result = self.data("report", "T001")
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(
            [e["event"] for e in result["events"]],
            ["task_created", "implementation_started", "handoff_ready", "review_started", "review_sealed", "review_passed"],
        )
        self.assertIsNone(self.data("stats")["summary"]["completion_rate"]["value"])
        self.command("accept", "T001", "--decision", "delegated")
        self.command("abandon", "T001", code=1)
        self.assertEqual(self.data("stats")["summary"]["completion_rate"]["value"], 1)
        self.command("new", "discard")
        self.command("abandon", "T002")
        self.command("new", "ongoing")
        day = datetime.now(UTC).date().isoformat()
        stats = self.data("stats", "--group-by", "agent", "--from", day, "--to", day)
        self.assertEqual(stats["summary"]["completion_rate"]["value"], 0.5)
        self.assertEqual(stats["summary"]["elapsed_seconds"]["accepted"]["sample"], 1)
        self.assertEqual(stats["summary"]["first_pass_rate"]["value"], 1)
        self.assertEqual({g["key"]: g["tasks"] for g in stats["groups"]}, {None: 2, "A": 1, "B": 1})
        self.assertEqual(self.data("stats", "--to", "2000-01-01")["summary"]["tasks"], 0)
        self.assertIn("unavailable", self.command("stats", "--verbose"))

    def test_rework_role_swap(self):
        self.review(failed=True)
        self.command("takeover", "T001", "--agent", "B", "--model", "gpt_5.4")
        self.command("accept", "T001", code=1)
        self.write("src/core.py", "CORE=3")
        self.review(2, "C", True)
        self.command("start", "T001", "--agent", "B", "--model", "gpt_5.4")
        self.write("src/core.py", "CORE=4")
        self.review(3, "C")
        self.command("accept", "T001")
        summary = self.data("stats")["summary"]
        self.assertEqual(summary["first_pass_rate"]["value"], 0)
        self.assertEqual(summary["rework_per_task"]["value"], 2)
        self.assertEqual(summary["takeover_rate"]["value"], 1)
        result = self.data("report", "T001")
        self.assertTrue(all(r["independent"] for r in result["rounds"]))
        self.assertEqual(result["takeovers"], 2)
        changes = [(r["role"], r["previous_agent"], r["agent"]) for r in result["events"] if r["event"] == "agent_takeover"]
        self.assertEqual(changes, [("implementer", "A", "B"), ("reviewer", "B", "C")])

    def test_legacy_and_integrity(self):
        self.handoff()
        (self.folder / t.EVENTS).unlink()
        state = self.folder / "state.json"
        before = state.read_bytes()
        snapshot = tasks.snapshot(self.repo)
        self.assertIsNone(self.data("report", "T001")["created"])
        self.assertFalse((self.folder / t.EVENTS).exists())
        self.assertEqual(state.read_bytes(), before)
        self.fill_review(1, verdict="無法確認")
        self.command("seal", "T001", "--agent", "B")
        data = self.data("report", "T001")
        self.assertEqual(data["rounds"][0]["review"], "inconclusive")
        self.assertIsNone(data["rounds"][0]["independent"])
        self.assertIsNone(self.data("stats")["summary"]["first_pass_rate"]["value"])
        self.assertEqual(tasks.snapshot(self.repo), snapshot)
        self.command("start", "T001", "--agent", "C", "--model", "gpt_5.4")
        self.assertEqual(self.data("report", "T001")["rework_rounds"], 1)

    def test_invalid_log_does_not_block_handoff(self):
        (self.folder / t.EVENTS).write_text("{")
        self.command("handoff", "T001", "--base", "HEAD", code=2)
        self.fill_handoff()
        self.assertIn("遙測", self.command("handoff", "T001"))
        self.assertTrue(self.data("stats")["warnings"])
        self.command("report", "T001", code=1)

    def test_repeated_and_conflicting_imports(self):
        self.command("new", "other")
        self.command("start", "T002", "--agent", "A", "--model", "gpt_5.4")
        args = [
            "--round",
            "1",
            "--agent",
            "A",
            "--role",
            "implementer",
            "--source",
            "manual",
            "--record-id",
            "unique",
            "--input-tokens",
            "0",
        ]
        self.assertEqual(self.data("usage", "add", "T001", *args)["added"], 1)
        self.assertEqual(self.data("usage", "add", "T001", *args)["duplicates"], 1)
        self.command("usage", "add", "T002", *args, code=1)
        self.command("usage", "add", "T001", *args, "--cost", "-1", "--currency", "USD", code=1)
        row = self.data("report", "T001")["usage"][0]
        self.assertEqual(row["input_tokens"], 0)
        self.assertIsNone(row.get("output_tokens"))
        self.assertIsNone(usage.total(row))
        self.review()
        self.command("accept", "T001")
        self.assertIsNone(self.data("stats")["summary"]["tokens_per_accepted"]["value"])

    def test_portable_and_concurrent(self):
        row = dict(agent="A", role="implementer", round=1, source="other", record_id="1", total_tokens=100)
        task = t.find(self.repo, "T001")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: usage.ingest(self.repo, task, [dict(row, task="T001")], False), range(2)))
        self.assertEqual(sum(r["added"] for r in results), 1)
        path = self.write("records.jsonl", json.dumps(dict(row, record_id="2", task="T002")))
        self.command("usage", "import", "T001", str(path), code=1)
        path.write_text(json.dumps(row))
        self.assertEqual(self.data("usage", "import", "T001", str(path))["duplicates"], 1)

    def test_accounting_costs(self):
        self.review()
        self.command("accept", "T001")
        for role, agent, mode in [("implementer", "A", "exclusive"), ("reviewer", "B", "inclusive")]:
            self.command(
                "usage",
                "add",
                "T001",
                "--round",
                "1",
                "--role",
                role,
                "--agent",
                agent,
                "--record-id",
                agent,
                "--source",
                "manual",
                "--input-tokens",
                "10",
                "--cached-input-tokens",
                "6",
                "--output-tokens",
                "4",
                "--reasoning-tokens",
                "2",
                "--accounting",
                mode,
                "--cost",
                "0.10",
                "--currency",
                "USD",
                "--complete",
            )
        stats = self.data("stats", "--group-by", "role")
        self.assertEqual(stats["summary"]["tokens_per_accepted"]["value"], 34)
        self.assertEqual(stats["summary"]["cost_per_accepted"]["USD"]["value"], "0.20")
        self.assertEqual(sorted(g["tokens_per_accepted"]["value"] for g in stats["groups"]), [14, 20])
        self.command(
            "usage",
            "add",
            "T001",
            "--round",
            "1",
            "--role",
            "reviewer",
            "--agent",
            "B",
            "--record-id",
            "3",
            "--source",
            "manual",
            "--cost",
            "1",
            "--currency",
            "EUR",
            "--complete",
        )
        self.assertIn("unavailable", self.data("stats")["summary"]["cost_per_accepted"])

    def test_agy_auto_import(self):
        row = dict(
            type="PLANNER_RESPONSE",
            status="DONE",
            step_index=4,
            input_tokens=1,
            cache_read_tokens=20,
            output_tokens=3,
            model="any",
            secret="never copy",
        )
        path = self.write(
            ".local/share/agent-usage/brain/sid/.system_generated/logs/transcript.jsonl",
            json.dumps(row) + "\n" + json.dumps(dict(row, type="CHECKPOINT")),
        )
        self.command("start", "T001", "--agent", "A", "--model", "gemini_2.5_pro", "--source", "agy", "--session", "sid")
        with mock.patch("pathlib.Path.home", return_value=self.repo):
            self.handoff()
        rows = self.data("report", "T001")["usage"]
        self.assertEqual([usage.total(r) for r in rows], [24])
        self.assertNotIn("secret", rows[0])
        self.assertIn("never copy", path.read_text())

    def test_codex_child_and_range(self):
        def event(n):
            return dict(
                type="event_msg",
                payload=dict(
                    type="token_count",
                    info=dict(
                        total_token_usage=dict(total_tokens=n),
                        last_token_usage=dict(
                            input_tokens=7, cached_input_tokens=5, output_tokens=3, reasoning_output_tokens=2, total_tokens=10
                        ),
                        last_usage_includes_reasoning=True,
                    ),
                ),
            )

        lines = [
            dict(type="session_meta", payload=dict(id="child", session_id="parent")),
            dict(type="turn_context", payload=dict(model="m")),
            event(10),
            event(10),
            event(20),
        ]
        self.write("rollout-test.jsonl", "\n".join(map(json.dumps, lines)))
        args = ["--root", str(self.repo), "--source", "codex"]
        self.assertEqual(self.data("usage", "sessions", *args)[0]["session"], "child")
        cmd = ["usage", "import", "T001", *args, "--session", "child", "--agent", "A", "--role", "implementer", "--round", "1"]
        self.assertEqual(self.data(*cmd, "--dry-run")["added"], 2)
        self.assertFalse((self.folder / t.USAGE).exists())
        self.assertEqual(self.data(*cmd, "--first", "4", "--last", "5")["added"], 1)
        self.assertEqual(self.data(*cmd)["duplicates"], 1)
        self.assertEqual([usage.total(r) for r in self.data("report", "T001")["usage"]], [10, 10])

    def test_bound_partial_confirmation_and_identity(self):
        args = [
            "usage",
            "add",
            "T001",
            "--agent",
            "A",
            "--round",
            "1",
            "--role",
            "implementer",
            "--source",
            "tool",
            "--record-id",
            "req",
            "--total-tokens",
            "0",
        ]
        self.data(*args)
        self.assertEqual(self.data(*args, "--complete")["confirmed"], 1)
        self.assertEqual(self.data(*args, "--complete")["confirmed"], 0)
        self.assertEqual(self.data("report", "T001")["usage_breakdown"][0]["confirmed"], 1)
        self.review(agent="A")
        self.command("accept", "T001")
        self.assertFalse(self.data("report", "T001")["independent"])
        self.assertEqual(self.data("stats")["summary"]["independently_accepted"], 0)

    def test_partial_abandonment_and_changed_reports(self):
        self.command("takeover", "T001", "--agent", "other", "--model", "gpt_5.4")
        self.command("abandon", "T001")
        self.assertEqual(self.data("stats")["summary"]["takeover_rate"]["value"], 1)
        self.command("start", "T001", "--agent", "later", "--model", "gpt_5.4", code=1)

    def test_missing_source_does_not_break_seal(self):
        self.handoff()
        self.command(
            "start",
            "T001",
            "--role",
            "reviewer",
            "--agent",
            "B",
            "--model",
            "gpt_5.4",
            "--source",
            "codex",
            "--session",
            "missing",
        )
        self.fill_review(1)
        with mock.patch("pathlib.Path.home", return_value=self.repo):
            self.assertIn("遙測", self.command("seal", "T001"))
        self.assertEqual(self.data("report", "T001")["rounds"][0]["review"], "passed")

    def test_codex_ambiguous_counter_fails_closed(self):
        bad = {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"total_tokens": 100}, "last_token_usage": {"total_tokens": 10}},
            },
        }
        self.write("rollout-example.jsonl", json.dumps(dict(type="session_meta", payload=dict(id="s"))) + "\n" + json.dumps(bad))
        self.command(
            "usage",
            "import",
            "T001",
            "--source",
            "codex",
            "--root",
            str(self.repo),
            "--session",
            "s",
            "--agent",
            "A",
            "--role",
            "implementer",
            "--round",
            "1",
            code=1,
        )
        self.assertFalse((self.folder / t.USAGE).exists())

    def test_legacy_round_after_accept(self):
        self.review()
        self.command("accept", "T001")
        self.write("src/core.py", "CORE=3")
        tasks.hand_off(self.repo, "T001", None)
        self.fill_handoff()
        tasks.hand_off(self.repo, "T001", None)
        self.command("start", "T001", "--role", "reviewer", "--agent", "C", "--model", "gemini_2.5_pro")
        self.fill_review(2)
        tasks.seal(self.repo, "T001")
        self.assertEqual(self.data("report", "T001")["status"], "unresolved")
        self.command("accept", "T001")
        self.command("accept", "T001", code=1)
        self.write("src/core.py", "CORE=4")
        tasks.hand_off(self.repo, "T001", None)
        self.fill_handoff()
        tasks.hand_off(self.repo, "T001", None)
        self.command("abandon", "T001")
        self.assertEqual(self.data("report", "T001")["status"], "abandoned")

    def test_broken_codex_neighbor(self):
        self.write("rollout-broken.jsonl", "{")
        self.write("rollout-null.jsonl", json.dumps({"type": "session_meta", "payload": None}))
        meta = {"type": "session_meta", "payload": {"id": "ok"}}
        info = dict(total_token_usage=dict(total_tokens=3), last_token_usage=dict(total_tokens=3))
        event = {"type": "event_msg", "payload": dict(type="token_count", info=info)}
        path = self.write("rollout-ok.jsonl", json.dumps(meta) + "\n" + json.dumps(event))
        opts = ["--root", str(self.repo), "--source", "codex"]
        output = self.command("usage", "sessions", *opts, "--json")
        self.assertIn("rollout-broken.jsonl", output)
        self.assertIn("rollout-null.jsonl", output)
        self.assertIn('"session": "ok"', output)
        cmd = [
            "usage",
            "import",
            "T001",
            *opts,
            "--session",
            "ok",
            "--agent",
            "A",
            "--role",
            "implementer",
            "--round",
            "1",
            "--model",
            "fallback",
        ]
        with path.open("a") as f:
            f.write("\n{")
        self.command(*cmd, code=1)
        self.assertFalse((self.folder / t.USAGE).exists())
        path.write_text(json.dumps(meta) + "\n" + json.dumps(event))
        self.command(*cmd)
        self.assertEqual(self.data("report", "T001")["usage"][0]["model"], "fallback")

    def test_agy_model_fallback(self):
        rows = [
            dict(type="PLANNER_RESPONSE", status="DONE", step_index=i, model=m, input_tokens=0)
            for i, m in enumerate([None, "source"])
        ]
        self.write("sid/.system_generated/logs/transcript.jsonl", "\n".join(map(json.dumps, rows)))
        self.command(
            "usage",
            "import",
            "T001",
            "--source",
            "agy",
            "--root",
            str(self.repo),
            "--session",
            "sid",
            "--agent",
            "A",
            "--role",
            "implementer",
            "--round",
            "1",
            "--model",
            "fallback",
        )
        self.assertEqual([r["model"] for r in self.data("report", "T001")["usage"]], ["fallback", "source"])

    def test_cache_write_accounting(self):
        row = dict(accounting="exclusive", input_tokens=10, cached_input_tokens=5, cache_write_input_tokens=7, output_tokens=3)
        self.assertEqual(usage.total(row), 25)
        self.assertEqual(usage.total(dict(row, accounting="inclusive")), 13)
        self.assertEqual(usage.total(dict(row, total_tokens=31)), 31)
        self.assertEqual(usage.total(dict(row, cache_write_input_tokens=0)), 18)
        self.assertIsNone(usage.total(dict(row, cache_write_input_tokens=None)))

    def test_self_review_excluded_with_complete_cost_and_tokens(self):
        self.review(agent="A")
        self.command("accept", "T001")
        for role in t.ROLES:
            self.command(
                "usage",
                "add",
                "T001",
                "--agent",
                "A",
                "--role",
                role,
                "--round",
                "1",
                "--source",
                "meter",
                "--record-id",
                role,
                "--cost",
                "1.20",
                "--currency",
                "USD",
                "--total-tokens",
                "15",
                "--complete",
            )
        stats = self.data("stats", "--group-by", "agent")
        for summary in (stats["summary"], stats["groups"][0]):
            self.assertEqual(summary["accepted"], 1)
            self.assertIsNone(summary["tokens_per_accepted"]["value"])
            self.assertNotIn("USD", summary["cost_per_accepted"])
            self.assertIsNone(summary["cost_per_accepted"]["unavailable"]["value"])

    def test_report_short_events_preserve_json(self):
        timestamp = "2026-12-27T09:08:07.123456+08:00"
        with mock.patch.object(t, "now", return_value=timestamp):
            self.command("takeover", "T001", "--agent", "B", "--model", "gpt_5.4")
        before = self.command("report", "T001", "--json")
        event = json.loads(before)["events"][-1]
        self.assertEqual(event["at"], timestamp)
        self.assertEqual(len(event["id"]), 32)
        self.assertEqual((event["version"], event["task"]), (1, "T001"))
        text = self.command("report", "T001", "--events", "--usage")
        self.assertIn(f"{event['id'][:6]}  2026-12-27 09:08:07.123456+08:00  agent_takeover", text)
        self.assertIn("previous_agent=A", text)
        for noise in (event["id"], "version=", "task=T001"):
            self.assertNotIn(noise, text)
        self.assertIn("usage_breakdown  （無）", text)
        self.assertEqual(self.command("report", "T001", "--json"), before)

    def test_report_multiline_usage_preserves_precision_and_coverage(self):
        args = ["usage", "add", "T001", "--role", "implementer", "--agent", "A", "--round", "1", "--source", "meter"]
        self.command(
            *args,
            "--record-id",
            "a",
            "--total-tokens",
            "3292800",
            "--input-tokens",
            "0",
            "--currency",
            "USD",
            "--cost",
            "0.123456789",
        )
        self.command(*args, "--record-id", "b", "--currency", "USD")
        text = self.command("report", "T001", "--usage")
        self.assertIn("requests=2 筆 · total_tokens=3,292,800（已知 1/2 筆）", text)
        self.assertIn("\n    輸入 0（已知 1/2 筆） · 輸出 unavailable", text)
        self.assertIn("\n    費用 0.123456789 USD", text)
        self.assertNotIn("total_tokens_known=", text)
        report = self.data("report", "T001")
        group = report["usage_breakdown"][0]
        self.assertEqual((group["records"], group["total_tokens"], group["total_tokens_known"]), (2, 3292800, 1))
        self.assertEqual(group["cost"], "0.123456789")
        self.assertEqual(len(report["usage"]), 2)

    def test_stats_table_and_explicit_aliases(self):
        for i, name in enumerate(["gpt-5.4", "gpt_5.4", "Claude Sonnet 4", "中文模型", "other"], 2):
            key = f"T{i:03}"
            self.assertEqual(self.data("new", f"card{i}")["task"], key)
            folder = next((self.repo / "ai").glob(f"{key}_*"))
            t.append(
                folder / t.EVENTS,
                [
                    dict(
                        version=1,
                        id=f"hist-{i}-start",
                        task=key,
                        at=t.now(),
                        event="implementation_started",
                        round=1,
                        role="implementer",
                        agent="X",
                        model=name,
                    )
                ],
            )
        t.append(
            next((self.repo / "ai").glob("T002_*")) / t.EVENTS,
            [
                dict(
                    version=1,
                    id="hist-2-takeover",
                    task="T002",
                    at=t.now(),
                    event="agent_takeover",
                    previous_agent="X",
                    round=1,
                    role="implementer",
                    agent="Y",
                    model="gpt_5.4",
                )
            ],
        )
        t.append(
            next((self.repo / "ai").glob("T006_*")) / t.EVENTS,
            [
                dict(
                    version=1,
                    id="hist-6-takeover",
                    task="T006",
                    at=t.now(),
                    event="agent_takeover",
                    previous_agent="X",
                    round=1,
                    role="implementer",
                    agent="Y",
                    model="z",
                )
            ],
        )
        self.data("abandon", "T006")
        args = ["stats", "--group-by", "model"]
        text = self.command(*args)
        self.assertLessEqual(len(text.splitlines()), 16)
        self.assertIn("共 6 件", text)
        self.assertIn("其餘 3 組", text)
        self.assertIn("跨組重複計入", text)
        self.assertIn("gpt-5.4 ", text)
        self.assertIn("中文模型", self.command(*args, "--all"))
        original = self.data(*args)
        self.assertEqual(original, self.data(*args, "--raw-models"))
        self.assertNotIn("T006", original["unresolved_tasks"])
        groups = {g["key"]: g for g in self.data(*args, "--aliases")["groups"]}
        self.assertEqual(len(groups), 6)
        self.assertEqual(groups["gpt_5.4"]["originals"], ["gpt-5.4", "gpt_5.4"])
        self.assertEqual(groups["gpt_5.4"]["tasks"], 2)
        self.assertEqual(groups["claude_sonnet_4"]["originals"], ["Claude Sonnet 4"])
        self.assertEqual(original, self.data(*args))

        # Gemini display names and slug aliases merge into canonical names under --aliases.
        for i, name in enumerate(["gemini-2.5-pro", "Gemini 2.5 Pro", "gemini_2.5_pro"], 7):
            key = f"T{i:03}"
            self.assertEqual(self.data("new", f"gem{i}")["task"], key)
            folder = next((self.repo / "ai").glob(f"{key}_*"))
            t.append(
                folder / t.EVENTS,
                [
                    dict(
                        version=1,
                        id=f"hist-{i}-gem",
                        task=key,
                        at=t.now(),
                        event="implementation_started",
                        round=1,
                        role="implementer",
                        agent="G",
                        model=name,
                    )
                ],
            )
        gem_groups = {g["key"]: g for g in self.data(*args, "--aliases")["groups"]}
        self.assertEqual(
            gem_groups["gemini_2.5_pro"]["originals"],
            ["Gemini 2.5 Pro", "gemini-2.5-pro", "gemini_2.5_pro"],
        )
        self.assertEqual(gem_groups["gemini_2.5_pro"]["tasks"], 3)
        alias_text = self.command(*args, "--aliases", "--all")
        self.assertNotIn("（原名", alias_text)
        self.assertIn("原名註解：", alias_text)
        self.assertLess(alias_text.index("完整指標與樣本數"), alias_text.index("原名註解："))
        self.assertIn("  gpt_5.4 ← gpt-5.4、gpt_5.4", alias_text)
        self.assertIn("  gemini_2.5_pro ← Gemini 2.5 Pro、gemini-2.5-pro、gemini_2.5_pro", alias_text)

    def test_import_preview_actions(self):
        row = dict(
            agent="A",
            role="implementer",
            round=1,
            source="other",
            record_id="1",
            input_tokens=10,
            output_tokens=2,
            accounting="inclusive",
        )
        path = self.write(
            "batch.jsonl",
            "\n".join(json.dumps(r) for r in (row, dict(row, complete=True), row, dict(row, record_id="2", output_tokens=None))),
        )
        args = ["usage", "import", "T001", str(path), "--dry-run"]
        data = self.data(*args)
        self.assertEqual([r["action"] for r in data["details"]], ["新增", "補確認", "重複", "新增"])
        self.assertEqual((data["added"], data["duplicates"], data["confirmed"]), (2, 2, 1))
        text = self.command(*args, "--records")
        self.assertIn("record_id=2", text)
        self.assertIn("12（已知 1/2）", text)
        self.assertFalse((self.folder / t.USAGE).exists())
        self.assertEqual(len(self.data("report", "T001")["events"]), 2)

    def test_order_by_instant_and_model_warning(self):
        self.handoff()
        self.command("start", "T001", "--agent", "B", "--role", "reviewer", "--model", "Gemini 2.5 Flash (High)")
        self.fill_review(1)
        self.command("seal", "T001")
        t.append(
            self.folder / t.EVENTS,
            [
                dict(task="T001", version=1, id="later", at="2026-01-01T01:00:00Z", event="later"),
                dict(task="T001", version=1, id="first", at="2026-01-01T08:00:00+08:00", event="first"),
            ],
        )
        text = self.command("report", "T001", "--events")
        self.assertLess(text.index("first"), text.index("later"))
        self.assertIn("末輪不同代理", text)
        self.assertIn("使用同一模型", text)

    def test_model_allowlist_fail_close_and_normalization(self):
        from roundtable.models import CANONICAL_MODELS, LEGACY_MODEL_ALIASES, MODEL_ALIASES, WRITE_MODEL_ALIASES

        self.assertEqual(LEGACY_MODEL_ALIASES, {})
        self.assertIn("gemini_2.5_flash", CANONICAL_MODELS)
        self.assertEqual(MODEL_ALIASES["Gemini 2.5 Flash"], "gemini_2.5_flash")
        self.assertEqual(MODEL_ALIASES["gemini-2.5-flash"], "gemini_2.5_flash")

        self.command("new", "policy")
        folder = self.repo / "ai/T002_policy"
        events_path = folder / t.EVENTS
        before_bytes = events_path.read_bytes()

        for action in ("start", "takeover"):
            for bad_args in (
                [],
                ["--model", ""],
                ["--model", "   "],
                ["--model", "unknown-model"],
                ["--model", " gpt-5.4 "],
            ):
                out = self.command(action, "T002", "--agent", "dev-1", *bad_args, code=1)
                for canonical in CANONICAL_MODELS:
                    self.assertIn(canonical, out)
                self.assertIn("Choose one of the allowed canonical model names:", out)
                self.assertEqual(events_path.read_bytes(), before_bytes)

        for idx, (raw, canonical) in enumerate(WRITE_MODEL_ALIASES.items()):
            task_name = f"m{idx}"
            created = self.data("new", task_name)
            tid = created["task"]
            action = "start" if idx % 2 == 0 else "takeover"
            # Verify start and takeover both normalize raw allowed inputs and provider/environment aliases.
            if action == "takeover":
                self.command("start", tid, "--agent", "prev", "--model", "gpt_5.4")
            events = self.data(
                action,
                tid,
                "--agent",
                f"agent-{idx}",
                "--model",
                raw,
                "--provider",
                "Google",
                "--environment",
                "WSL2",
            )
            emitted = events[-1]
            self.assertEqual(emitted["model"], canonical)
            self.assertEqual(emitted["provider"], "google")
            self.assertEqual(emitted["environment"], "wsl")
            self.assertNotRegex(emitted["model"], r"[A-Z ()-]")

    def test_handoff_and_seal_inherit_legacy_or_canonical_identity(self):
        self.command("new", "legacy-inherit")
        folder = self.repo / "ai/T002_legacy-inherit"
        t.append(
            folder / t.EVENTS,
            [
                dict(
                    version=1,
                    id="legacy-impl",
                    task="T002",
                    at=t.now(),
                    event="implementation_started",
                    round=1,
                    role="implementer",
                    agent="legacy-dev",
                    model="Gemini 2.5 Pro",
                    provider="Google",
                    environment="WSL2",
                )
            ],
        )
        card = folder / "task.md"
        card.write_text((self.folder / "task.md").read_text(encoding="utf-8"), encoding="utf-8")
        self.write("src/other.py", "X=1\n")
        self.command("handoff", "T002", "--base", "HEAD", code=2)
        handoff_file = folder / "handoff.md"
        text = handoff_file.read_text(encoding="utf-8")
        for title in ("怎麼跑", "沒把握的地方"):
            text = text.replace(f"### {title}\n", f"### {title}\n無\n", 1)
        handoff_file.write_text(text, encoding="utf-8")
        self.command("handoff", "T002")
        events = self.data("report", "T002")["events"]
        self.assertEqual(events[-1]["event"], "handoff_ready")
        self.assertEqual(events[-1]["model"], "Gemini 2.5 Pro")
        self.assertEqual(events[-1]["provider"], "Google")

        self.command("start", "T002", "--role", "reviewer", "--agent", "rev-1", "--model", "Gemini 2.5 Pro (High)", "--provider", "Google")
        review_file = folder / "review-1.md"
        rev_text = review_file.read_text(encoding="utf-8")
        import re as _re

        rev_text = _re.sub(r"^\| (\S+) \| (.*?) \|  \|  \|$", r"| \1 | \2 | 做到 | ok |", rev_text, flags=_re.MULTILINE)
        for title in tasks.SECTIONS:
            rev_text = _re.sub(rf"(^## {title}\n<!--.*?-->\n)", r"\1無\n", rev_text, flags=_re.DOTALL | _re.MULTILINE)
        review_file.write_text(rev_text, encoding="utf-8")
        self.command("seal", "T002")
        events = self.data("report", "T002")["events"]
        sealed = [e for e in events if e["event"] == "review_sealed"][-1]
        self.assertEqual(sealed["model"], "gemini_2.5_pro_high")
        self.assertEqual(sealed["provider"], "google")

    def test_provider_and_environment_allowlists_and_normalization(self):
        from roundtable.config import RoundtableError
        from roundtable.models import (
            CANONICAL_ENVIRONMENTS,
            CANONICAL_PROVIDERS,
            LEGACY_ENVIRONMENT_ALIASES,
            WRITE_ENVIRONMENT_ALIASES,
            alias_environment,
            alias_provider,
            allowed_environments_hint,
            allowed_providers_hint,
            canonicalize_environment,
            canonicalize_provider,
        )

        self.assertEqual(CANONICAL_PROVIDERS, ("google", "openai", "anthropic"))
        self.assertEqual(CANONICAL_ENVIRONMENTS, ("wsl", "linux", "windows", "macos", "devcontainer"))
        self.assertEqual(LEGACY_ENVIRONMENT_ALIASES, {})

        # Optional None stays None; valid case/alias inputs canonicalize cleanly.
        self.assertIsNone(canonicalize_provider(None))
        self.assertIsNone(canonicalize_environment(None))
        for raw, expected in (
            ("google", "google"),
            ("Google", "google"),
            ("GOOGLE", "google"),
            ("openai", "openai"),
            ("OpenAI", "openai"),
            ("anthropic", "anthropic"),
            ("Anthropic", "anthropic"),
        ):
            self.assertEqual(canonicalize_provider(raw), expected)
            self.assertEqual(alias_provider(raw), expected)
        for unknown in ("antigravity", "codex", "claude-code", " google "):
            self.assertEqual(alias_provider(unknown), unknown)

        for raw, expected in WRITE_ENVIRONMENT_ALIASES.items():
            self.assertEqual(canonicalize_environment(raw), expected)
            self.assertEqual(alias_environment(raw), expected)
        for unknown in ("antigravity", "codex", " wsl "):
            self.assertEqual(alias_environment(unknown), unknown)

        # Invalid or blank values fail closed with allowed-list hints.
        for bad in ("", "   ", "antigravity", "codex", "claude-code", " google ", 123):
            with self.assertRaises(RoundtableError) as ctx:
                canonicalize_provider(bad)
            self.assertIn(allowed_providers_hint(), str(ctx.exception))
        for bad in ("", "   ", "antigravity", "codex", " wsl ", 123):
            with self.assertRaises(RoundtableError) as ctx:
                canonicalize_environment(bad)
            self.assertIn(allowed_environments_hint(), str(ctx.exception))

        # CLI rejects empty, whitespace-only, and tool-name values without mutating events.jsonl.
        self.command("new", "pe-policy")
        folder = self.repo / "ai/T002_pe-policy"
        events_path = folder / t.EVENTS
        before_bytes = events_path.read_bytes()
        for bad_args in (
            ["--provider", ""],
            ["--provider", "   "],
            ["--provider", "antigravity"],
            ["--provider", "codex"],
            ["--provider", "claude-code"],
            ["--environment", ""],
            ["--environment", "   "],
            ["--environment", "antigravity"],
            ["--environment", "codex"],
        ):
            out = self.command("start", "T002", "--agent", "dev-1", "--model", "gpt_5.4", *bad_args, code=1)
            expected_hint = allowed_providers_hint() if bad_args[0] == "--provider" else allowed_environments_hint()
            self.assertIn(expected_hint, out)
            self.assertEqual(events_path.read_bytes(), before_bytes)

        with mock.patch.object(models, "detect_environment", return_value="linux"):
            emitted = self.data("start", "T002", "--agent", "dev-1", "--model", "gpt_5.4")[-1]
        self.assertEqual(emitted["provider"], "openai")
        self.assertEqual(emitted["environment"], "linux")
        task_obj = t.find(self.repo, "T002")
        t.record(task_obj, "start", {"agent": "dev-1", "model": "gpt_5.4", "provider": None, "environment": None})
        # All write actions enforce allowlist checks in telemetry.record().
        for action in ("start", "takeover", "handoff", "seal"):
            with self.assertRaises(RoundtableError) as p_ctx:
                t.record(task_obj, action, {"agent": "x", "model": "gpt_5.4", "provider": "antigravity"})
            self.assertIn(allowed_providers_hint(), str(p_ctx.exception))
            with self.assertRaises(RoundtableError) as e_ctx:
                t.record(task_obj, action, {"agent": "x", "model": "gpt_5.4", "environment": "antigravity"})
            self.assertIn(allowed_environments_hint(), str(e_ctx.exception))

        # Valid write aliases normalize on start and takeover.
        started = self.data(
            "start",
            "T002",
            "--agent",
            "dev-2",
            "--model",
            "gpt_5.4",
            "--provider",
            "OpenAI",
            "--environment",
            "macOS",
        )[-1]
        self.assertEqual(started["provider"], "openai")
        self.assertEqual(started["environment"], "macos")
        taken = self.data(
            "takeover",
            "T002",
            "--agent",
            "dev-3",
            "--model",
            "gemini_2.5_pro",
            "--provider",
            "Anthropic",
            "--environment",
            "win32",
        )[-1]
        self.assertEqual(taken["provider"], "anthropic")
        self.assertEqual(taken["environment"], "windows")

    def test_stats_aliases_for_provider_and_environment(self):
        # Seed historical provider and environment values directly into events.jsonl.
        samples = [
            ("Google", "WSL2"),
            ("google", "WSL"),
            ("OpenAI", "Linux"),
            ("openai", "linux"),
            ("Anthropic", "macOS"),
            ("anthropic", "darwin"),
            ("antigravity", "antigravity"),
            ("codex", "codex"),
            ("openai", "win32"),
            ("google", "Devcontainer"),
        ]
        for idx, (provider, environment) in enumerate(samples, 2):
            key = f"T{idx:03}"
            self.assertEqual(self.data("new", f"pe{idx}")["task"], key)
            folder = next((self.repo / "ai").glob(f"{key}_*"))
            t.append(
                folder / t.EVENTS,
                [
                    dict(
                        version=1,
                        id=f"pe-{idx}",
                        task=key,
                        at=t.now(),
                        event="implementation_started",
                        round=1,
                        role="implementer",
                        agent="X",
                        model="gpt_5.4",
                        provider=provider,
                        environment=environment,
                    )
                ],
            )

        # Default (no --aliases) preserves raw values.
        raw_prov = {g["key"]: g for g in self.data("stats", "--group-by", "provider")["groups"]}
        self.assertIn("Google", raw_prov)
        self.assertIn("OpenAI", raw_prov)
        self.assertIn("Anthropic", raw_prov)
        self.assertNotIn("originals", raw_prov["Google"])

        # --aliases merges case variants for provider and keeps unknown tool names untouched.
        aliased_prov = {g["key"]: g for g in self.data("stats", "--group-by", "provider", "--aliases")["groups"]}
        self.assertNotIn("Google", aliased_prov)
        self.assertNotIn("OpenAI", aliased_prov)
        self.assertEqual(aliased_prov["google"]["originals"], ["Google", "google"])
        self.assertEqual(aliased_prov["google"]["tasks"], 4)
        self.assertEqual(aliased_prov["openai"]["originals"], ["OpenAI", "openai"])
        self.assertEqual(aliased_prov["openai"]["tasks"], 3)
        self.assertEqual(aliased_prov["anthropic"]["originals"], ["Anthropic", "anthropic"])
        self.assertEqual(aliased_prov["anthropic"]["tasks"], 2)
        self.assertEqual(aliased_prov["antigravity"]["originals"], ["antigravity"])
        self.assertEqual(aliased_prov["codex"]["originals"], ["codex"])
        prov_text = self.command("stats", "--group-by", "provider", "--aliases", "--all")
        self.assertIn("原名註解：", prov_text)
        self.assertIn("  google ← Google、google", prov_text)
        self.assertIn("  openai ← OpenAI、openai", prov_text)
        self.assertIn("  anthropic ← Anthropic、anthropic", prov_text)
        self.assertNotIn("antigravity ←", prov_text)

        # Default (no --aliases) preserves raw environment values.
        raw_env = {g["key"]: g for g in self.data("stats", "--group-by", "environment")["groups"]}
        self.assertIn("WSL2", raw_env)
        self.assertIn("Linux", raw_env)
        self.assertNotIn("originals", raw_env["WSL2"])

        # --aliases merges write aliases while leaving unknown tool names untouched.
        aliased_env = {g["key"]: g for g in self.data("stats", "--group-by", "environment", "--aliases")["groups"]}
        self.assertNotIn("WSL2", aliased_env)
        self.assertNotIn("Linux", aliased_env)
        self.assertEqual(aliased_env["wsl"]["originals"], ["WSL", "WSL2", "wsl"])
        self.assertEqual(aliased_env["wsl"]["tasks"], 3)
        self.assertEqual(aliased_env["linux"]["originals"], ["Linux", "linux"])
        self.assertEqual(aliased_env["linux"]["tasks"], 2)
        self.assertEqual(aliased_env["macos"]["originals"], ["darwin", "macOS"])
        self.assertEqual(aliased_env["windows"]["originals"], ["win32"])
        self.assertEqual(aliased_env["devcontainer"]["originals"], ["Devcontainer"])
        self.assertEqual(aliased_env["antigravity"]["originals"], ["antigravity"])
        self.assertEqual(aliased_env["codex"]["originals"], ["codex"])
        env_text = self.command("stats", "--group-by", "environment", "--aliases", "--all")
        self.assertIn("原名註解：", env_text)
        self.assertIn("  wsl ← WSL、WSL2、wsl", env_text)
        self.assertIn("  linux ← Linux、linux", env_text)
        self.assertIn("  macos ← darwin、macOS", env_text)
        self.assertNotIn("antigravity ←", env_text)
        self.assertNotIn("codex ←", env_text)

        # Unsupported groups and missing --group-by still fail with --aliases.
        for bad_group in ([], ["--group-by", "agent"], ["--group-by", "role"], ["--group-by", "category"]):
            out = self.command("stats", "--aliases", *bad_group, code=1)
            self.assertIn("--aliases 需要 --group-by model、provider 或 environment", out)

    def test_cli_help_and_review_template_hints(self):
        from pathlib import Path

        from roundtable.models import allowed_environments_hint, allowed_providers_hint

        start_help = " ".join(self.command("start", "--help").split())
        self.assertIn(allowed_providers_hint(), start_help)
        self.assertIn(allowed_environments_hint(), start_help)
        for action in ("start", "takeover"):
            help_text = self.command(action, "--help")
            self.assertIn("自動推導", help_text)
            self.assertIn("自動偵測", help_text)
            self.assertIn("[--agent AGENT]", help_text)
        for args in (("handoff",), ("seal",), ("usage", "add"), ("usage", "import")):
            help_text = self.command(*args, "--help")
            self.assertNotIn("自動", help_text)
        stats_help = " ".join(self.command("stats", "--help").split())
        self.assertIn("model / provider / environment", stats_help)

        template = Path(tasks.__file__).parent / "templates" / "review.md"
        line6 = template.read_text(encoding="utf-8").splitlines()[5]
        self.assertIn("--provider", line6)
        self.assertIn("--environment", line6)
        self.assertIn("白名單", line6)

    def test_auto_provider_and_platform_matrix(self):
        self.assertEqual(set(models.MODEL_PROVIDERS), set(models.CANONICAL_MODELS))
        for model, provider in models.MODEL_PROVIDERS.items():
            self.assertIn(provider, models.CANONICAL_PROVIDERS)
            expected_provider = "google" if model.startswith("gemini_") else ("anthropic" if model.startswith("claude_") else "openai")
            self.assertEqual(provider, expected_provider)

        docker = self.repo / "dockerenv"
        release = self.repo / "osrelease"

        def detect(platform="linux", **env):
            return models.detect_environment(env, platform, dockerenv=docker, osrelease=release)

        self.assertEqual(detect(), "linux")  # Missing osrelease raises OSError.
        self.assertIsNone(detect("freebsd"))
        self.assertEqual(detect("darwin"), "macos")
        for platform in ("win32", "win64", "cygwin", "msys"):
            self.assertEqual(detect(platform), "windows")
        release.write_text("generic")
        self.assertEqual(detect(DEVCONTAINER=""), "linux")
        self.assertEqual(detect(WSL_INTEROP="x"), "wsl")
        self.assertEqual(detect(WSL_DISTRO_NAME="x"), "wsl")
        for kernel in ("WSL2", "MicroSoft"):
            release.write_text(kernel)
            self.assertEqual(detect(), "wsl")
        for key in ("REMOTE_CONTAINERS", "DEVCONTAINER", "CODESPACES"):
            self.assertEqual(detect(**{key: "1"}), "devcontainer")
        docker.touch()
        self.assertEqual(detect(), "devcontainer")

    @mock.patch.dict(os.environ, CODEX_THREAD_ID="thread", ANTIGRAVITY_AGENT="")
    def test_auto_round_and_role(self):
        args = ("T001", "--model", "gemini_2.5_flash_high")
        self.assertEqual(self.data("takeover", *args)[0]["agent"], "codex-t001-i01")
        self.handoff()
        review = self.data("start", "T001", "--role", "reviewer", "--model", "gemini_2.5_pro_high")[-1]
        self.assertEqual((review["agent"], review["provider"]), ("codex-t001-r01", "google"))
        self.fill_review(1)
        self.command("seal", "T001")
        self.assertTrue(self.data("report", "T001")["independent"])
        rework = self.data("start", *args)
        self.assertEqual([(e["event"], e["agent"]) for e in rework], [("rework_started", "codex-t001-i01")])
        takeover = self.data("takeover", *args)[0]
        self.assertEqual((takeover["event"], takeover["agent"]), ("agent_takeover", "codex-t001-i02"))

    @mock.patch.dict(os.environ, CODEX_THREAD_ID="", ANTIGRAVITY_AGENT="1")
    def test_auto_defaults_and_overrides(self):
        self.command("new", "auto")
        task = t.find(self.repo, "T002")
        with mock.patch.object(models, "detect_environment", return_value=None):
            who = dict(model="gpt-5.4", agent=None, provider=None, environment=None)
            event = t.record(task, "start", who)[0]
        self.assertEqual((event["agent"], event["provider"]), ("agy-t002-i01", "openai"))
        self.assertNotIn("environment", event)
        os.environ["CODEX_THREAD_ID"] = "nested"
        args = ("T002", "--model", "gemini_2.5_pro_high")
        event = self.data("takeover", *args, "--source", "codex", "--session", "sid")[0]
        self.assertEqual((event["agent"], event["provider"]), ("codex-t002-i01", "google"))
        event = self.data("start", *args, "--agent", "custom", "--provider", "OpenAI", "--environment", "WSL2")[0]
        self.assertEqual((event["agent"], event["provider"], event["environment"]), ("custom", "openai", "wsl"))

    @mock.patch.dict(os.environ, CODEX_THREAD_ID="", ANTIGRAVITY_AGENT="")
    def test_auto_agent_errors_preserve_log(self):
        args = ("T001", "--model", "gpt_5.4")
        path = self.folder / t.EVENTS

        def reject(action, *extra, hint="--agent"):
            before = path.read_bytes()
            out = self.command(action, *args, *extra, code=1)
            self.assertEqual(before, path.read_bytes())
            self.assertIn(hint, out)

        for action in ("start", "takeover"):
            reject(action)
            reject(action, "--source", "agy", hint="--session")
            reject(action, "--session", "sid", hint="--source")
            with mock.patch.dict(os.environ, ANTIGRAVITY_AGENT="1", CODEX_THREAD_ID="nested"):
                reject(action)
            with mock.patch.dict(os.environ, ANTIGRAVITY_AGENT="1"):
                for blank in ("", "   "):
                    reject(action, "--agent", blank)
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.command("takeover", *args)
        reject("takeover", hint="--agent agy-t001-i01-2")
        for name in ("Codex", "CODEX-t001-i01", "codex_old", "claude"):
            self.command("start", *args, "--agent", name)
            reject("start", hint="takeover")
        reject("takeover", hint="--agent agy-t001-i01-2")

    @mock.patch.dict(os.environ, CODEX_THREAD_ID="thread", ANTIGRAVITY_AGENT="")
    def test_no_auto_identity_for_legacy_or_usage(self):
        # Simulate an old task with no start in this disposable repo.
        (self.folder / t.EVENTS).unlink()
        self.handoff()
        self.fill_review(1)
        self.command("seal", "T001")
        events = t.read_log(self.folder / t.EVENTS)
        self.assertEqual([e["event"] for e in events], ["handoff_ready", "review_sealed", "review_passed"])
        for event in events:
            self.assertTrue(set(t.IDENTITY).isdisjoint(event))

        args = ("usage", "add", "T001", "--role", "implementer", "--round", "1", "--source", "meter",
                "--record-id", "one", "--input-tokens", "10")
        self.assertIn("--agent", self.command(*args, code=2))
        self.command(*args, "--agent", "manual")
        row = dict(role="implementer", round=1, source="meter", record_id="two", input_tokens=20)
        path = self.write("manual.jsonl", json.dumps(row))
        self.command("usage", "import", "T001", str(path), code=1)
        self.command("usage", "import", "T001", str(path), "--agent", "imported")
        rows = t.read_log(self.folder / t.USAGE)
        self.assertEqual([r["agent"] for r in rows], ["manual", "imported"])
        for record in rows:
            self.assertNotIn("environment", record)
            self.assertNotIn("provider", record)

    def test_blank_agent_cannot_handoff_or_seal(self):
        from roundtable.config import RoundtableError

        self.command("handoff", "T001", "--base", "HEAD", code=2)
        self.fill_handoff()
        task = t.find(self.repo, "T001")

        def snapshot():
            return {p.name: p.read_bytes() for p in self.folder.iterdir() if p.is_file()}

        for action in ("handoff", "seal"):
            before = snapshot()
            for blank in ("", "   "):
                with self.subTest(action=action, blank=blank):
                    out = self.command(action, "T001", "--agent", blank, code=2)
                    self.assertIn("代理識別碼不可空白", out)
                    with self.assertRaisesRegex(RoundtableError, "--agent 不可空白"):
                        t.record(task, action, {"agent": blank})
                    self.assertEqual(snapshot(), before)

            previous = t.read_log(self.folder / t.EVENTS)[-1]
            self.command(action, "T001")
            event = t.read_log(self.folder / t.EVENTS)[-1]
            for key in t.IDENTITY:
                self.assertEqual(event[key], previous[key])
            if action == "handoff":
                self.command("start", "T001", "--role", "reviewer", "--agent", "B",
                             "--model", "gemini_2.5_pro_high", "--environment", "wsl")
                self.fill_review(1)

    def test_blank_platform_markers_fall_through(self):
        docker = self.repo / "dockerenv"
        release = self.write("osrelease", "generic")

        def detect(env):
            return models.detect_environment(env, "linux", dockerenv=docker, osrelease=release)

        keys = ("WSL_DISTRO_NAME", "WSL_INTEROP", "REMOTE_CONTAINERS", "DEVCONTAINER", "CODESPACES")
        for key in keys:
            for blank in ("", "   ", "\t"):
                with self.subTest(key=key, blank=blank):
                    self.assertEqual(detect({key: blank}), "linux")
        release.write_text("Microsoft-WSL2")
        self.assertEqual(detect(dict.fromkeys(keys, " ")), "wsl")
        docker.touch()
        self.assertEqual(detect(dict.fromkeys(keys, " ")), "devcontainer")
