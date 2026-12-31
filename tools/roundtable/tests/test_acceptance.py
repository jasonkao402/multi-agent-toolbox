"""Acceptance scenarios run only in throwaway repositories."""

import io
import os
import re
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from roundtable import checks, decisions, tasks
from roundtable import telemetry as t
from roundtable.config import RoundtableError
from tests import test_tasks, test_telemetry
from tests.test_roundtable import TempRepo

CARD = """# T001 範例
## 驗收條件
### 使用者驗收
- [ ] 畫面 | 中文🙂
- [ ] 重複
### 代理驗證
- [ ] 重複
## 不能壞的既有行為
- 既有
"""
SYNC = ("accept", "T001", "--sync-checks")


class TestAcceptance(TempRepo):
    fixture = test_telemetry.TestTelemetry
    command = fixture.command
    data = fixture.data
    edit = fixture.edit
    fill_card = fixture.fill_card
    fill_handoff = fixture.fill_handoff
    fill_review = fixture.fill_review
    handoff = fixture.handoff

    def setUp(self):
        # TestTelemetry.setUp uses super() in its own class.
        super().setUp()
        self.git("commit", "-qm", "base")
        self.command("new", "test")
        self.folder = self.repo / "ai/T001_test"
        self.card = self.folder / "task.md"
        self.log = self.folder / t.EVENTS
        self.card.write_bytes(CARD.encode())
        self.write("src/core.py", "CORE=2")
        self.command("start", "T001", "--agent", "dev", "--model", "gpt_5.4")

    def seal_fixture(self, findings="無", **verdicts):
        self.handoff()
        self.command("start", "T001", "--role", "reviewer", "--agent", "other", "--model", "gemini_2.5_pro")
        self.fill_review(1, findings=findings, **verdicts)
        self.command("seal", "T001")

    def report(self):
        return self.data("report", "T001")

    def test_markup(self):
        text = """## 驗收條件範例
- [ ] 假
## 驗收條件（舊卡）
### 使用者驗收補充
- [ ] 未知
### 使用者驗收 ##
<!--
### 代理驗證
- [ ] 假
-->
~~~example
<!--
- [ ] 假
~~~
````
```
- [ ] 假
````
    - [ ] 縮排程式
<!--注-->  * [ ] 重複 <!--備註-->
#### 代理驗證
+ [X] 深層
###   代理驗證
+ [x] 重複
## 其他
- [ ] 假"""
        card = checks.parse(text)
        self.assertEqual(card.conditions, ["未知", "重複", "深層", "重複"])
        self.assertEqual(card.kinds, ["unknown", "user", "unknown", "agent"])
        self.assertEqual("".join(text[c.offset] for c in card.checks), "  Xx")
        with self.assertRaises(RoundtableError):
            checks.parse(text + "\n## 驗收條件")

    def test_preserve_bytes(self):
        text = "\ufeff" + CARD.replace("畫面", "畫面<!--註-->").replace(
            "### 代理", "<!-- - [ ] -->\n~~~\n- [ ] 假\n~~~\n### 代理"
        )
        self.card.write_bytes(text.replace("\n", "\r\n").encode())
        self.seal_fixture()
        before = self.card.read_bytes().replace(b"[ ]", b"[X]", 1)
        self.card.write_bytes(before)
        sealed = (self.folder / "review-1.md").read_bytes()
        (event,) = self.data("accept", "T001", "--decision", "delegated")
        self.assertEqual(event["decision"], "delegated")
        self.assertEqual(self.card.read_bytes(), before.replace(b"[ ]", b"[x]", 1))
        self.assertEqual((self.folder / "review-1.md").read_bytes(), sealed)
        self.command("accept", "T001", code=1)
        self.command("abandon", "T001", code=1)

    def test_empty_user(self):
        self.card.write_bytes(CARD.replace("### 使用者驗收", "### 使用者驗收\n- [ ]\n### 代理驗證").encode())
        self.seal_fixture()
        before = self.card.read_bytes()
        self.command("accept", "T001")
        self.assertEqual(before, self.card.read_bytes())

    def test_unknown(self):
        before = CARD.replace("### 使用者驗收", "").replace("### 代理驗證", "").encode()
        self.card.write_bytes(before)
        self.seal_fixture(A1="無法確認")
        self.assertIn("分類不明", self.command("accept", "T001"))
        self.command(*SYNC, code=1)
        self.assertEqual(self.report()["rounds"][0]["review"], "inconclusive")
        self.assertEqual(before, self.card.read_bytes())

    def test_changes_and_refresh(self):
        self.handoff()
        self.edit("task.md", ("使用者驗收", "代理驗證"))
        self.command("handoff", "T001")
        self.assertEqual(tasks.Task(self.folder).rounds[0]["kinds"], ["agent"] * 3)
        self.card.write_bytes(CARD.encode())
        self.fill_review(1, A1="無法確認")
        self.command("seal", "T001")
        self.assertEqual(self.report()["rounds"][0]["review"], "inconclusive")
        for text in (CARD, CARD.replace("重複", "改名"), CARD.replace("既有\n", "新\n")):
            self.card.write_bytes(text.encode())
            self.assertIn("未記錄", self.command("accept", "T001", code=1))
        self.assertIn("驗收分類", self.command("handoff", "T001", code=2))

    def test_abandoned(self):
        self.command("accept", "T001", code=1)
        self.command("abandon", "T001")
        self.command(*SYNC, code=1)
        self.command("accept", "T001", code=1)

    def test_new_round(self):
        self.seal_fixture()
        self.command(*SYNC, code=1)
        self.command("accept", "T001")
        tasks.hand_off(self.repo, "T001", None)
        self.command(*SYNC, code=1)
        self.command("accept", "T001", code=1)

    def test_rework(self):
        self.seal_fixture()
        self.command("start", "T001", "--agent", "dev", "--model", "gpt_5.4")
        self.command("accept", "T001", code=1)
        self.command(*SYNC, code=1)

    def test_faults(self):
        self.seal_fixture()
        prior = self.log.read_bytes()
        with mock.patch("pathlib.Path.replace", side_effect=OSError("disk")):
            self.assertIn("report", self.command("accept", "T001", code=1))
        self.assertEqual(self.log.read_bytes(), prior)
        real = decisions.replace

        def fault(path, old, new):
            if path == self.card:
                raise PermissionError("locked")
            real(path, old, new)

        with mock.patch.object(decisions, "replace", fault):
            self.assertIn("--sync-checks", self.command("accept", "T001", code=1))
        self.assertEqual(self.card.read_bytes(), CARD.encode())
        self.assertIn("--sync-checks", str(self.report()["warnings"]))
        events = self.log.read_bytes()
        self.command(*SYNC)
        self.assertEqual(self.card.read_bytes(), CARD.replace("[ ]", "[x]", 2).encode())
        self.assertEqual(self.log.read_bytes(), events)

    def test_racing_accepts(self):
        self.seal_fixture()
        task = tasks.Task(self.folder)

        def attempt(_):
            try:
                decisions.accept(task, quiet=True)
                return True
            except RoundtableError:
                return False

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)
        self.assertEqual(sum(e["event"] == "user_accepted" for e in t.read_log(self.log)), 1)
        self.assertEqual(self.card.read_bytes().count(b"[x]"), 2)

    def test_human_pending(self):
        self.seal_fixture(A1="無法確認", A2="無法確認")
        report = self.report()
        self.assertEqual(report["status"], "unresolved")
        self.assertTrue(report["independent"])
        self.assertEqual(report["rounds"][0]["review"], "passed")
        self.assertEqual(report["events"][-1]["event"], "review_passed")
        self.assertEqual(self.data("stats")["summary"]["first_pass_rate"]["value"], 1)
        self.command("accept", "T001")
        summary = self.data("stats")["summary"]
        self.assertEqual(summary["independently_accepted"], 1)
        self.assertEqual(summary["tokens_per_accepted"]["missing"], 1)

    def test_failed_even_after_accept(self):
        self.seal_fixture(test_tasks.FINDING.format(n=1), A1="沒做到")
        self.command("accept", "T001")
        self.assertEqual(self.report()["rounds"][0]["review"], "failed")
        summary = self.data("stats")["summary"]
        self.assertEqual(summary["completion_rate"]["value"], 1)
        self.assertEqual(summary["first_pass_rate"]["value"], 0)

    def test_required_rows(self):
        self.seal_fixture(A3="無法確認")
        metric = self.data("stats")["summary"]["first_pass_rate"]
        self.assertEqual([metric[k] for k in ("numerator", "sample", "eligible", "missing")], [0, 0, 1, 1])
        r = tasks.Task(self.folder).rounds[0]
        review = r["review"].replace("無法確認", "做到")
        for k in ("A1", "A3", "K1", "R1-1"):
            row = tasks.Row(k, "條件", "沒做到", "證據")
            case = dict(rows={k: "條件"}, review="## 驗收表\n" + str(row))
            self.assertEqual(t.outcome(case), "failed")
            case["review"] = case["review"].replace("沒做到", "無法確認")
            self.assertEqual(t.outcome(case), "inconclusive")
            case["review"] = case["review"].replace("無法確認", "不用修")
            self.assertEqual(t.outcome(case), "passed" if k.startswith("R") else "inconclusive")
        for level in ("BLOCKER", "FIX"):
            finding = test_tasks.FINDING.format(n=1).replace("BLOCKER", level)
            self.assertEqual(t.outcome(dict(r, review=review.replace("## 問題清單", "## 問題清單\n" + finding))), "failed")

    def legacy_fixture(self):
        humans = "".join(f"- [ ] 人工 {i}\n" for i in range(5))
        agents = "".join(f"- [ ] 自動 {i}\n" for i in range(11))
        self.card.write_bytes(
            f"## 驗收條件\n### 使用者驗收\n{humans}### 代理驗證\n{agents}## 不能壞的既有行為\n- 原行為\n".encode()
        )
        parsed = checks.parse(self.card.read_text(encoding="utf-8"))
        rows = {f"A{i}": c for i, c in enumerate(parsed.conditions, 1)}
        rows["K1"] = "沒有弄壞：原行為"
        task = tasks.Task(self.folder)
        events = []
        for n in range(1, 4):
            table = []
            for i, (key, condition) in enumerate(rows.items()):
                verdict = "無法確認" if i < 5 else "做到"
                if n == 1 and i == 6:
                    verdict = "沒做到"
                table.append(str(tasks.Row(key, condition, verdict, "證據")))
            review = "## 驗收表\n" + "\n".join(table)
            task.review_file(n).write_bytes(review.encode())
            task.rounds.append(dict(conditions=parsed.conditions, kept=parsed.kept, rows=rows, review=review, checkout="Z:/gone"))
            for kind in ("review_sealed", "review_failed" if n == 1 else "review_inconclusive"):
                events.append(dict(event=kind, round=n))
        events.append(dict(event="user_accepted", decision="delegated", round=3))
        task.save()
        t.append(self.log, [dict(e, version=1, task="T001", at=t.now(), id=str(i)) for i, e in enumerate(events)])

    def test_t001_legacy_repair(self):
        self.legacy_fixture()
        before = self.report()
        self.assertEqual(before["rounds"][-1]["review"], "inconclusive")
        self.assertEqual(before["rounds"][-1]["review_basis"], "legacy")
        original = {p: p.read_bytes() for p in self.folder.iterdir()}
        plan = self.data(*SYNC, "--dry-run")
        self.assertEqual(plan["source"], "current_card")
        self.assertEqual(list(plan["changes"]), ["A1", "A2", "A3", "A4", "A5"])
        self.assertEqual(original, {p: p.read_bytes() for p in self.folder.iterdir()})
        self.command(*SYNC)
        self.assertEqual(self.data(*SYNC)["changes"], {})
        original[self.card] = original[self.card].replace(b"[ ]", b"[x]", 5)
        self.assertEqual(original, {p: p.read_bytes() for p in self.folder.iterdir()})
        after = self.report()
        for field in ("events", "rounds", "elapsed_seconds", "status"):
            self.assertEqual(before[field], after[field])
        self.edit("task.md", ("人工 0", "變動"))
        self.command(*SYNC, code=1)
        self.assertEqual(self.report()["rounds"], before["rounds"])

    def test_wrong_decision(self):
        self.legacy_fixture()
        for field in ("round", "decision"):
            rows = t.read_log(self.log)
            original = self.log.read_bytes()
            rows[-1][field] = 2 if field == "round" else "invalid"
            self.log.write_bytes(b"")
            t.append(self.log, rows)
            self.command(*SYNC, code=1)
            self.log.write_bytes(original)

    def test_seal_mismatch(self):
        self.legacy_fixture()
        path = self.folder / "review-3.md"
        path.write_bytes(b"changed")
        self.command(*SYNC, code=1)
        self.assertEqual(path.read_bytes(), b"changed")

    def test_review_table_integrity(self):
        self.handoff()
        self.fill_review(1)
        form = self.folder / "review-1.md"
        text = form.read_text(encoding="utf-8")
        for changed in (text.replace("畫面", "替換"), text.replace("| A2 |", "| A1 | 額外 | 做到 | 有 |\n| A2 |")):
            form.write_bytes(changed.encode())
            self.assertIn("驗收表", self.command("seal", "T001", code=1))

    def test_manual_only_pending(self):
        self.card.write_bytes("## 驗收條件\n### 使用者驗收\n- [ ] 外觀".encode())
        self.seal_fixture(A1="無法確認")
        self.assertEqual(self.report()["rounds"][0]["review"], "inconclusive")

    def test_mixed_coverage(self):
        self.seal_fixture(A1="無法確認")
        self.command("accept", "T001")
        first = tasks.Task(self.folder).rounds[0]
        for index, verdict in ((2, "沒做到"), (3, "無法確認")):
            name = f"T{index:03}"
            self.command("new", "sample")
            task = tasks.Task(self.repo / f"ai/{name}_sample")
            review = first["review"].replace("| A3 | 重複 | 做到", f"| A3 | 重複 | {verdict}")
            task.rounds.append(dict(first, review=review))
            task.save()
        self.command("abandon", "T002")
        summary = self.data("stats")["summary"]
        for key in ("first_pass_rate", "completion_rate"):
            self.assertEqual(summary[key], dict(value=0.5, numerator=1, sample=2, eligible=3, missing=1))
        self.assertIn("樣本 2/3，缺 1", self.command("stats", "--verbose"))

    def test_concurrent_card_edit(self):
        self.seal_fixture()
        real = decisions.replace

        def edit(path, old, new):
            if path == self.card:
                path.write_bytes(old + b"\n# edited\n")
            real(path, old, new)

        with mock.patch.object(decisions, "replace", edit):
            self.assertIn("已變動", self.command("accept", "T001", code=1))
        self.assertTrue(self.card.read_bytes().endswith(b"# edited\n"))
        self.command(*SYNC)
        self.assertTrue(self.card.read_bytes().endswith(b"# edited\n"))

    def test_agent_before_user(self):
        self.card.write_bytes("## 驗收條件\n### 代理驗證\n- [ ] 相同\n### 使用者驗收\n- [ ] 相同\n".encode())
        self.seal_fixture(A2="無法確認")
        self.assertEqual(self.report()["rounds"][0]["review"], "passed")
        self.command("accept", "T001")
        self.assertTrue(self.card.read_bytes().endswith("- [ ] 相同\n### 使用者驗收\n- [x] 相同\n".encode()))

    def test_legacy_duplicate_ambiguous(self):
        self.seal_fixture()
        self.command("accept", "T001")
        task = tasks.Task(self.folder)
        del task.rounds[-1]["kinds"]
        task.save()
        self.card.write_bytes(CARD.encode())
        self.assertIn("跨區", self.command(*SYNC, code=1))
        self.assertEqual(self.card.read_bytes(), CARD.encode())

    def test_sync_summary_and_json(self):
        self.legacy_fixture()
        preview = self.command(*SYNC, "--dry-run")
        self.assertIn("預覽（未改檔）", preview)
        self.assertIn("使用者委託代錄", preview)
        self.assertIn("第 3 輪", preview)
        self.assertIn("舊輪無分類快照", preview)
        for i in range(5):
            self.assertIn(f"人工 {i}", preview)
        full = self.data(*SYNC, "--dry-run")
        self.assertEqual(set(full), {"accepted", "dry_run", "source", "changes"})
        self.assertEqual(full["accepted"], t.read_log(self.log)[-1])
        written = self.command(*SYNC)
        self.assertIn("已同步", written)
        self.assertIn("已補勾 5 項（A1、A2、A3、A4、A5）", written)
        self.assertNotIn("人工 0", written)
        self.assertIn("無變動", self.command(*SYNC))
        for text in (preview, written):
            self.assertNotIn("version =", text)
            self.assertNotIn("dry_run =", text)
            self.assertNotIn("\x1b", text)

    def test_legacy_overview(self):
        self.legacy_fixture()
        t.append(
            self.folder / t.USAGE,
            [
                dict(
                    task="T001",
                    version=1,
                    id=str(i),
                    at=t.now(),
                    agent="dev",
                    role="implementer",
                    round=i % 3 + 1,
                    source="test",
                    record_id=str(i),
                    total_tokens=1,
                )
                for i in range(142)
            ],
        )
        text = self.command("report", "T001")
        self.assertLessEqual(len(text.splitlines()), 15)
        self.assertIn("已接受", text)
        self.assertIn("roundtable accept T001 --sync-checks --dry-run", text)
        self.assertIn("3 輪缺分類快照", text)
        self.assertIn("已確認完整 0/142 筆", text)
        self.assertEqual(self.command("report", "T001", "--verbose").count("輪缺分類快照"), 3)

    def test_handoff_and_seal_json(self):
        self.command("handoff", "T001", "--base", "HEAD", "--json", code=2)
        self.fill_handoff("已修：測試")
        result = self.data("handoff", "T001")
        self.assertIn("review-1.md", result["prompt"])
        self.fill_review(1, A1="無法確認")
        sealed = self.data("seal", "T001")
        self.assertEqual(sealed["pending"], ["A1"])
        self.assertTrue(sealed["user_only"])
        self.assertEqual(sealed["snapshot"], tasks.Task(self.folder).rounds[-1])

    def test_pending_agent(self):
        self.handoff()
        self.fill_review(1, A3="無法確認")
        self.assertNotIn("待人驗", self.command("seal", "T001"))

    def test_pending_legacy(self):
        self.handoff()
        task = tasks.Task(self.folder)
        del task.rounds[-1]["kinds"]
        task.save()
        self.fill_review(1, A1="無法確認")
        self.assertNotIn("待人驗", self.command("seal", "T001"))

    def test_pending_user(self):
        self.handoff()
        self.fill_review(1, A1="無法確認")
        self.assertIn("待人驗 A1", self.command("seal", "T001"))

    def test_pending_with_blocker(self):
        self.handoff()
        self.fill_review(1, findings=test_tasks.FINDING.format(n=1), A1="無法確認")
        text = self.command("seal", "T001")
        self.assertNotIn("待人驗", text)
        self.assertIn("重新交接", text)

    def test_color_only_on_interactive_text(self):
        self.legacy_fixture()
        for args in (("report", "T001"), ("stats",), (*SYNC, "--dry-run")):
            with self.subTest(args=args), mock.patch.dict(os.environ, {"TERM": "xterm"}):
                os.environ.pop("NO_COLOR", None)
                plain = self.command(*args)
                original = self.command(*args, "--json")
                self.assertNotIn("\x1b", plain)
                with mock.patch("io.StringIO", Terminal):
                    color = self.command(*args)
                    self.assertIn("\x1b[", color)
                    self.assertEqual(re.sub(r"\x1b\[[0-9;]+m", "", color), plain)
                    self.assertEqual(self.command(*args, "--json"), original)
                    os.environ["NO_COLOR"] = ""
                    self.assertEqual(self.command(*args), plain)


class Terminal(io.StringIO):
    def isatty(self):
        return True
