"""The hand-off between two agents: blank forms, reports changed after the fact, and rework that changed no code."""
from __future__ import annotations

import contextlib
import io
import re
import stat
from pathlib import Path
from unittest import mock

from roundtable import cli, tasks
from roundtable.config import RoundtableError
from tests.test_roundtable import TempRepo

FINDING = """### R{n}-1 [BLOCKER] 空清單會當掉
- 會發生什麼：清單是空的時候程式直接結束
- 預期與依據：A1 說要顯示「沒有資料」
- 重現：
```
# 註解不是標題
python -c "import src.core"
```
- 位置：src/core.py:1
"""


class TestTasks(TempRepo):
    def setUp(self):
        super().setUp()
        self.git("commit", "-qm", "x")
        self.card = tasks.create(self.repo, "匯出 CSV / 保留中文檔名")
        self.folder = self.card.parent

    def edit(self, name: str, *pairs: tuple[str, str]) -> None:
        path = self.folder / name
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        path.write_text(text, encoding="utf-8")

    def fill_card(self):
        self.edit("task.md", ("- [ ]\n", "- [ ] 空清單 → 顯示「沒有資料」\n- [ ] a|b → 原樣輸出\n"),
                  ("留空。 -->\n-", "留空。 -->\n- 舊的匯出格式"))

    def fill_handoff(self, reply: str = ""):
        path = self.folder / "handoff.md"
        text = path.read_text(encoding="utf-8")
        for title in ("怎麼跑", "沒把握的地方"):
            text = re.sub(rf"(### {title}\n<!--.*?-->\n)(?=\n|$)", r"\1無\n", text, flags=re.DOTALL)
        path.write_text(text.replace("  - 回覆：\n", f"  - 回覆：{reply}\n"), encoding="utf-8")

    def fill_review(self, n: int, verdict: str = "做到", findings: str = "無", **verdicts: str):
        path = self.folder / f"review-{n}.md"
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"^\| (\S+) \| (.*?) \|  \|  \|$",
                      lambda m: f"| {m[1]} | {m[2]} | {verdicts.get(m[1].replace('-', '_'), verdict)} | 跑了 a | b |", text,
                      flags=re.MULTILINE)
        for title in tasks.SECTIONS:
            body = findings if title == "問題清單" else "無"
            text = re.sub(rf"(^## {title}\n<!--.*?-->\n)", lambda m, body=body: m[1] + body + "\n", text,
                          flags=re.DOTALL | re.MULTILINE)
        path.write_text(text, encoding="utf-8")

    def hand_off(self, base: str | None = None):
        return tasks.hand_off(self.repo, "T001", base)

    def refused(self, pattern: str, call, *args, **kwargs):
        with self.assertRaisesRegex(RoundtableError, pattern):
            call(*args, **kwargs)

    def first_round(self):
        """Up to a sealed report with one BLOCKER."""
        self.fill_card()
        self.write("src/core.py", "CORE = 2\n")
        self.hand_off("HEAD")
        self.fill_handoff()
        self.assertEqual(self.hand_off().missing, [])
        self.fill_review(1, findings=FINDING.format(n=1), A1="沒做到")
        return tasks.seal(self.repo, "T001")

    def test_new_cards_are_numbered_hidden_and_short(self):
        self.assertEqual(self.folder.name, "T001_匯出_CSV_保留中文檔名")
        second = tasks.create(self.repo, "x" * 50).parent
        self.assertEqual(second.name, "T002_" + "x" * tasks.NAME_LENGTH)
        self.write("ai/tasks/T007.md", "old layout")
        self.assertTrue(tasks.create(self.repo, "y").parent.name.startswith("T008_"))
        self.assertNotIn("ai/T001", tasks.git(self.repo, "status", "--porcelain", "-uall"))
        self.refused("至少", tasks.create, self.repo, " /../ ")

    def test_the_templates_have_what_the_tool_looks_for(self):
        titles = {"task.md": ("驗收條件", "不能壞的既有行為"), "handoff.md": ("怎麼跑", "沒把握的地方"),
                  "review.md": ("驗收表", *tasks.SECTIONS)}
        fields = {"task.md": ("id", "title"), "handoff.md": ("n", "now", "facts"),
                  "review.md": ("id", "title", "n", "folder", "seal", "verdicts", "waived", "again", "rows")}
        self.assertEqual({p.name for p in tasks.TEMPLATES.iterdir()}, titles.keys())
        for name, wanted in titles.items():
            text = (tasks.TEMPLATES / name).read_text(encoding="utf-8")
            for title in wanted:
                self.assertIsNotNone(tasks.section(text, title), f"{name}: {title}")
            for field in fields[name]:
                self.assertIn(f"{{{field}}}", text, name)

    def test_generated_forms_assign_user_guidance_to_reviewer(self):
        self.fill_card()
        self.write("src/core.py", "CORE = 2\n")
        self.hand_off("HEAD")
        handoff = (self.folder / "handoff.md").read_text(encoding="utf-8")
        self.fill_handoff()
        self.assertEqual(self.hand_off().missing, [])
        review = (self.folder / "review-1.md").read_text(encoding="utf-8")

        # Inspect the instructions in comments before the form parser strips them.
        steps = handoff.split("### 怎麼跑\n", 1)[1].split("### 沒把握的地方", 1)[0]
        unsure = handoff.split("### 沒把握的地方\n", 1)[1]
        intro = review.split("## 結論\n", 1)[0]
        manual = review.split("## 請使用者親自看\n", 1)[1].split("## 測試可信嗎", 1)[0]

        for term in ("技術交接", "起始目錄", "測試", "重現", "狀態", "由 B 在審查報告負責"):
            self.assertIn(term, steps)
        for removed in ("逐項寫編號", "交接回覆", "目的（這項在驗什麼）", "合格標準（具體要看到什麼）",
                        "安全替代做法", "實作期間", "正式交接期間", "工作模式"):
            self.assertNotIn(removed, steps)
            self.assertNotIn(removed, unsure)
        for term in ("沒測", "未確認事項", "風險", "限制"):
            self.assertIn(term, unsure)

        for location, body in (("審查開頭", intro), ("請使用者親自看", manual)):
            with self.subTest(location=location):
                for term in ("逐項", "目的", "操作", "觀察位置", "合格標準", "風險", "限制",
                             "安全替代做法", "實跑", "實際看到", "未實測", "不要只貼指令或照抄",
                             "罕見或易混淆", "領域縮寫", "日常英文", "常見 CS 縮寫",
                             "封存後", "聊天回覆", "懶人包"):
                    self.assertIn(term, body)
                self.assertNotIn("英文欄位", body)
        for term in ("人類不會逐行看程式碼。", "B 的職責", "完整後，才執行", "roundtable seal"):
            self.assertIn(term, intro)
        for term in ("由 B 負責", "共用指令", "全稱", "領域語意", "MAP Smoother", "mAP", "真實資料", "完整", "封存"):
            self.assertIn(term, manual)

    def test_other_braces_in_a_template_or_a_title_are_plain_text(self):
        (self.tmp / "task.md").write_text('# {id} {title}\n{"a": {}} {unknown}\n', encoding="utf-8")
        with mock.patch.object(tasks, "TEMPLATES", self.tmp):
            self.assertEqual(tasks.fill("task.md", id="T1", title="{id}"), '# T1 {id}\n{"a": {}} {unknown}\n')

    def test_an_empty_card_cannot_be_handed_over_or_reviewed(self):
        self.write("src/core.py", "CORE = 2\n")
        self.refused("驗收條件", self.hand_off, "HEAD")
        self.write(".roundtable.toml", "send_code = true")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            args = cli.build_parser().parse_args(["review", "--repo", str(self.repo), "--target", str(self.card),
                                                  "--diff", "HEAD", "--dry-run"])
            self.refused("驗收條件", args.handler, args)
            self.fill_card()
            self.assertEqual(args.handler(args), 0)

    def test_the_first_round_needs_a_base_changes_and_open_boxes(self):
        self.fill_card()
        self.refused("沒有任何改動", self.hand_off, "HEAD")
        self.write("src/new.py", "NEW = 1\n")
        self.refused("--base", self.hand_off)
        self.edit("task.md", ("- [ ] 空", "- [x] 空"))
        self.refused("不能先打勾", self.hand_off, "HEAD")
        self.edit("task.md", ("- [x] 空", "- [ ] 空"))
        result = self.hand_off("HEAD")
        self.assertEqual(len(result.missing), 2)
        self.assertFalse((self.folder / "review-1.md").exists())
        self.assertIn("src/new.py", (self.folder / "handoff.md").read_text(encoding="utf-8"))

    def test_a_handoff_can_be_refreshed_until_the_reviewer_starts(self):
        self.fill_card()
        self.write("src/core.py", "CORE = 2\n")
        self.hand_off("HEAD")
        self.fill_handoff()
        self.hand_off()
        self.write("src/other.py", "OTHER = 2\n")
        self.assertEqual(self.hand_off().missing, [])
        text = (self.folder / "handoff.md").read_text(encoding="utf-8")
        self.assertEqual((text.count("## 第 1 輪"), text.count("src/other.py")), (1, 1))
        self.edit("review-1.md", ("能不能合併，最大的問題是什麼。 -->", "-->\n可以"))
        self.refused("已經開始填", self.hand_off)

    def test_the_form_lists_every_condition_and_blanks_are_refused(self):
        self.fill_card()
        self.write("src/core.py", "CORE = 2\n")
        self.hand_off("HEAD")
        self.fill_handoff()
        self.hand_off()
        rows = tasks.read_rows((self.folder / "review-1.md").read_text(encoding="utf-8"))
        self.assertEqual(list(rows), ["A1", "A2", "K1"])
        self.assertEqual(rows["A2"].condition, "a｜b → 原樣輸出")
        self.refused("「結論」是空的(.|\n)*A1 的判定", tasks.seal, self.repo, "T001")
        self.fill_review(1, A1="沒做到")
        self.refused("沒有對應的問題", tasks.seal, self.repo, "T001")
        self.edit("review-1.md", ("| 沒做到 |", "| 不用修 |"))
        self.refused("判定只能是", tasks.seal, self.repo, "T001")

    def test_incomplete_or_misnumbered_problems_are_refused(self):
        form = {}
        for text, problem in ((FINDING.format(n=2), "編號"), (FINDING.format(n=1) * 2, "不能重複"),
                              (FINDING.format(n=1).replace("位置：src/core.py:1", "位置："), "位置"),
                              (FINDING.format(n=1).replace("[BLOCKER]", "[HIGH]"), "格式不對")):
            review = f"## 問題清單\n{text}"
            self.assertTrue(any(problem in p for p in tasks.review_problems(review, 1, form)), problem)
        good = list(tasks.review_problems(f"## 問題清單\n{FINDING.format(n=1)}", 1, form))
        self.assertFalse([p for p in good if "R1" in p or "問題清單" in p])

    def test_a_reviewer_that_changes_code_is_noticed(self):
        self.fill_card()
        self.write("src/core.py", "CORE = 2\n")
        self.hand_off("HEAD")
        self.fill_handoff()
        self.hand_off()
        self.fill_review(1)
        self.write("src/leftover.txt", "x")
        self.write("ai/T001_匯出_CSV_保留中文檔名/repro.py", "x")  # this is where such files belong
        self.refused("- src/leftover.txt$", tasks.seal, self.repo, "T001")
        tasks.seal(self.repo, "T001", allow_changes=True)
        self.assertIn("src/leftover.txt", self.hand_off().warnings[-1])

    def test_a_report_edited_after_the_fact_is_put_back(self):
        self.assertIn("沒做到 1", self.first_round())
        report = self.folder / "review-1.md"
        original = report.read_text(encoding="utf-8")
        self.assertFalse(report.stat().st_mode & stat.S_IWUSR)
        for attempt in range(2):  # also between the two runs of one hand-off
            report.chmod(stat.S_IRUSR | stat.S_IWUSR)  # Windows refuses to delete a read-only file
            report.unlink()  # what an atomic write does, whatever the permissions say
            report.write_text(original.replace("沒做到", "做到"), encoding="utf-8")
            self.refused("已還原", self.hand_off)
            self.assertEqual(report.read_text(encoding="utf-8"), original)
            self.assertTrue((self.folder / "review-1.altered.md").exists())
            if not attempt:
                self.hand_off()

    def test_fixed_without_any_change_is_refused(self):
        self.first_round()
        self.assertEqual(len(self.hand_off().missing), 3)
        self.fill_handoff("已修，加了檢查")
        result = self.hand_off()
        self.assertIn("完全沒有改動", result.missing[0])
        self.assertIn("完全沒有改動", result.warnings[0])
        self.assertFalse((self.folder / "review-2.md").exists())
        self.write("src/core.py", "CORE = 3\n")
        self.assertEqual(self.hand_off().missing, [])
        self.assertIn("第 1 輪之後改了：src/core.py", (self.folder / "handoff.md").read_text(encoding="utf-8"))

    def test_disagreeing_needs_no_change_but_it_shows(self):
        self.first_round()
        self.hand_off()
        self.fill_handoff("不同意：任務卡沒有這樣要求")
        result = self.hand_off()
        self.assertEqual((result.missing, len(result.warnings)), ([], 1))

    def test_a_lowered_bar_is_reported(self):
        self.first_round()
        self.write("src/core.py", "CORE = 3\n")
        self.edit("task.md", ("- [ ] 空清單 → 顯示「沒有資料」", "- [x] 空清單 → 不處理"), ("- 舊的匯出格式", "-"))
        warnings = self.hand_off().warnings
        self.assertIn("顯示「沒有資料」", warnings[0])
        self.assertIn("舊的匯出格式", warnings[1])

    def test_ticking_a_box_is_not_a_change_of_the_card(self):
        self.first_round()
        self.write("src/core.py", "CORE = 3\n")
        self.edit("task.md", ("- [ ] 空清單", "- [x] 空清單"))
        self.assertEqual(self.hand_off().warnings, [])

    def test_open_problems_are_carried_until_they_are_done(self):
        self.first_round()
        for n, verdict in ((2, "沒做到"), (3, "不用修")):
            self.write("src/core.py", f"CORE = {n + 1}\n")
            self.hand_off()
            self.fill_handoff("已修")
            self.assertEqual(self.hand_off().missing, [])
            rows = tasks.read_rows((self.folder / f"review-{n}.md").read_text(encoding="utf-8"))
            self.assertEqual(rows["R1-1"].condition, "修好：[BLOCKER] 空清單會當掉")
            self.fill_review(n, R1_1=verdict)
            tasks.seal(self.repo, "T001")
        self.write("src/core.py", "CORE = 9\n")
        self.hand_off()
        self.assertEqual(tasks.open_problems(tasks.Task.find(self.repo, "T001"), 3), [])

    def test_a_worktree_hands_over_its_own_code(self):
        self.fill_card()
        tree = self.tmp / "tree"
        self.git("worktree", "add", "-q", "-b", "w", str(tree))
        (tree / "src/core.py").write_text("CORE = 5\n", encoding="utf-8")
        tasks.hand_off(tree, "T001", "HEAD")
        self.fill_handoff()
        self.assertIn(str(self.folder), tasks.hand_off(tree, "T001", None).prompt)
        self.fill_review(1)
        self.assertIn("做到 3", tasks.seal(Path(self.folder), str(self.folder)))
