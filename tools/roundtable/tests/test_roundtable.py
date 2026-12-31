"""Offline tests: fake model clients, a fake judge and throwaway git repos."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest import mock

from roundtable import cli, judge, providers, reviewers
from roundtable.config import RepoConfig, RoundtableError, load_repo_config, reviewer_names
from roundtable.context import Context, build_context, sendable
from roundtable.evidence import diff_sources, locate, text_source
from roundtable.judge import Item
from roundtable.providers import Agy, Reply
from roundtable.repo import checkout_root, main_checkout
from roundtable.reviewers import parse_findings, review_all
from roundtable.target import Target, load_diff, load_document
from roundtable.workspace import find_quote


def can_symlink() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            (Path(tmp) / "link").symlink_to(Path(tmp) / "target")
        except OSError:
            return False
        return True


# Windows lets only an administrator, or anyone with Developer Mode on, make a symbolic link
needs_symlinks = unittest.skipUnless(can_symlink(), "cannot make symbolic links (Windows: Developer Mode or administrator)")

OPTED_IN = RepoConfig(send_code=True)
PLAN = "# 計畫\n修改other.py。\n第三步沒有定義失敗時的順序\n"


def answer(*findings: tuple[str, str, str]) -> str:
    return json.dumps({"findings": [{"level": level, "quote": quote, "problem": problem, "suggestion": "fix"}
                                    for level, quote, problem in findings]}, ensure_ascii=False)


GOOD = answer(("FIX", "第三步沒有定義失敗時的順序", "順序不明"))


class FakeClient:
    def __init__(self, answer, finish_reason="stop", delay=0.0):
        self.answer, self.finish_reason, self.delay = answer, finish_reason, delay
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        await asyncio.sleep(self.delay)
        if isinstance(self.answer, Exception):
            raise self.answer
        message = SimpleNamespace(content=self.answer)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=self.finish_reason)],
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, cost=0.5))


def user_config(**review) -> dict:
    token = {"url": "http://127.0.0.1:9", "keys": ["sk-secret"]}
    return {"review": {"reviewers": ["a", "b"], **review},
            "api_token": {"a": {**token, "model": "model-a"}, "b": {**token, "model": "model-b"}}}


class TempRepo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "proj"
        self.repo.mkdir()
        self.git("init", "-q")
        self.write("src/core.py", "CORE = 1\n")
        self.write("src/other.py", "OTHER = 1\n")
        self.write(".gitignore", "secret.toml\ntasks/\n")
        self.git("add", ".")
        self.write("secret.toml", "key = 'sk-leak'\n")
        self.write("tasks/T001.md", PLAN)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    def write(self, name: str, text: str) -> Path:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def context(self, plan: str = "", *selected: str, **config):
        return build_context(self.repo, RepoConfig(**{"send_code": True, **config}), plan, list(selected))


class TestContext(TempRepo):
    def assert_refused(self, *selected: str, **config):
        for name in selected:
            with self.assertRaises(RoundtableError, msg=name):
                self.context("", name, **config)

    def test_only_selected_files_go_out(self):
        context = self.context("請改other.py。", "./src/core.py", "src/core.py")
        self.assertEqual([n for n, _ in context.files], ["src/core.py"])
        self.assertEqual(context.mentioned, ["src/other.py"])  # a hint only

    def test_untracked_and_outside_files_are_refused(self):
        (self.tmp / "outside.py").write_text("OUT")
        self.assert_refused("secret.toml", "../outside.py", str(self.repo / "src/core.py"), "src/../secret.toml", "nope.py")
        self.assertNotIn("secret.toml", self.context().listing)

    def test_tracked_secrets_are_refused(self):
        self.write(".env", "TOKEN=1")
        self.write("certs/a.pem", "PEM")
        self.git("add", "-f", ".env", "certs/a.pem")
        self.assert_refused(".env", "certs/a.pem")

    @needs_symlinks
    def test_tracked_symlinks_are_refused(self):
        (self.repo / "link.py").symlink_to(self.repo / "secret.toml")
        (self.repo / "linked").symlink_to(self.tmp)
        self.git("add", "-f", "link.py", "linked")
        self.assert_refused("link.py", "linked")

    @needs_symlinks
    def test_directory_replaced_by_symlink_after_add(self):
        (self.tmp / "evil").mkdir()
        (self.tmp / "evil/core.py").write_text("EVIL")
        (self.repo / "src/core.py").unlink()
        (self.repo / "src/other.py").unlink()
        (self.repo / "src").rmdir()
        (self.repo / "src").symlink_to(self.tmp / "evil")
        self.assert_refused("src/core.py")

    def test_process_files_stay_hidden_even_if_tracked(self):
        names = ("ai/plans/plan-v2.md", "ai/reviews/plan-v1.opus.md", "ai/tasks/T001.md", "ai/HANDOFF.md",
                 "tasks/T002.md", ".roundtable/runs/x/report.md")
        for name in names:
            self.write(name, "the answers")
        self.git("add", "-f", *names)
        self.assert_refused(*names)
        context = self.context("plan-v2.md T001.md")
        self.assertEqual(context.listing, ".gitignore\nsrc/core.py\nsrc/other.py")
        self.assertEqual(context.mentioned, [])

    def test_code_is_opt_in(self):
        for text in (None, "send_code = false", 'send_code = "true"', "send_code = 1"):
            if text:
                self.write(".roundtable.toml", text)
            config = load_repo_config(self.repo)
            context = build_context(self.repo, config, "other.py", [])
            self.assertEqual((context.files, context.listing), ([], ""), text)
            with self.assertRaises(RoundtableError):
                build_context(self.repo, config, "", ["src/core.py"])

    def test_over_budget_is_refused_not_trimmed(self):
        self.write("src/core.py", "x" * 300)
        self.assert_refused("src/core.py", max_context_chars=200)
        with self.assertRaises(RoundtableError):
            self.context("x" * 300, max_context_chars=200)  # a huge diff counts too

    def test_old_config_location_is_reported(self):
        self.write("ai/roundtable.toml", "send_code = true")
        with self.assertRaises(RoundtableError):
            load_repo_config(self.repo)


class TestSendable(unittest.TestCase):
    def test_case_matters_on_every_system(self):
        with mock.patch("os.path.normcase", str.lower):  # what fnmatch does on Windows
            self.assertTrue(sendable("tasks/todo.md"))
            self.assertFalse(sendable("tasks/T001.md"))
            self.assertFalse(sendable("sub/ID_RSA.pub"))


class TestTarget(TempRepo):
    def setUp(self):
        super().setUp()
        self.git("commit", "-qm", "x")
        self.git("branch", "base")

    def document(self, name: str, config: RepoConfig = OPTED_IN, checkout: Path | None = None) -> Target:
        return load_document(name, checkout or self.repo, self.repo, config)

    def test_markdown_may_be_ignored_but_other_files_follow_the_code_rules(self):
        self.assertEqual(self.document("tasks/T001.md", RepoConfig()).text, PLAN)
        self.assertEqual(self.document("src/core.py").label, "src/core.py")
        with self.assertRaises(RoundtableError):
            self.document("src/core.py", RepoConfig())

    def test_a_file_with_the_same_name_in_another_repo_is_not_used(self):
        other = self.tmp / "other"
        (other / "tasks").mkdir(parents=True)
        (other / "tasks/T001.md").write_text("another repo")
        with contextlib.chdir(other):
            self.assertEqual(self.document("tasks/T001.md").text, PLAN)
        with contextlib.chdir(self.repo / "tasks"):
            self.assertEqual(self.document("T001.md").text, PLAN)

    def test_secrets_and_outside_files_are_refused(self):
        (self.tmp / "outside.md").write_text("OUT")
        self.write(".env.md", "TOKEN=1")
        self.write("empty.md", " \n")
        for name in ("secret.toml", "tasks/../secret.toml", str(self.tmp / "outside.md"), ".env.md", "empty.md", "nope.md"):
            with self.assertRaises(RoundtableError, msg=name):
                self.document(name)

    @needs_symlinks
    def test_links_to_secrets_or_outside_files_are_refused(self):
        (self.tmp / "outside.md").write_text("OUT")
        (self.repo / "link.md").symlink_to(self.repo / "secret.toml")
        (self.repo / "out.md").symlink_to(self.tmp / "outside.md")
        for name in ("link.md", "out.md"):
            with self.assertRaises(RoundtableError, msg=name):
                self.document(name)

    def test_worktree_code_with_a_task_card_from_the_main_checkout(self):
        self.git("worktree", "add", "-q", ".worktrees/T001")
        tree = self.repo / ".worktrees/T001"
        self.assertEqual((checkout_root(tree / "src"), main_checkout(tree / "src")), (tree, self.repo))
        self.assertEqual(self.document("tasks/T001.md", checkout=tree).label, "tasks/T001.md")
        (tree / "src/core.py").write_text("CORE = 2\n")
        self.assertIn("+CORE = 2", load_diff("base", tree, OPTED_IN).text)
        with self.assertRaises(RoundtableError):  # the main checkout itself has no changes
            load_diff("base", self.repo, OPTED_IN)

    def test_diff_covers_commits_and_uncommitted_changes_since_the_fork(self):
        self.write("src/core.py", "CORE = 2\n")
        self.git("commit", "-qam", "y")
        self.write("src/other.py", "OTHER = 2\n")
        self.write("new.py", "NEW = 1\n")
        self.git("checkout", "-q", "--detach")
        target = load_diff("base", self.repo, OPTED_IN)
        self.assertIn("+CORE = 2", target.text)
        self.assertIn("+OTHER = 2", target.text)
        self.assertEqual(target.skipped, ["new.py（還沒 git add）"])
        self.assertEqual(target.slug, "diff-base")

    def test_diff_never_contains_secrets_or_process_files(self):
        self.write(".env", "TOKEN=old-secret\n")
        self.write("ai/plans/plan-v2.md", "the answers\n")
        self.git("add", "-f", ".env", "ai/plans/plan-v2.md")
        self.git("commit", "-qm", "oops")
        self.git("branch", "-f", "base")
        self.write("src/core.py", "CORE = 2\n")
        self.write("ai/plans/plan-v2.md", "more answers\n")
        (self.repo / ".env").unlink()  # a deletion shows the old content
        target = load_diff("base", self.repo, OPTED_IN)
        self.assertNotIn("old-secret", target.text)
        self.assertNotIn("answers", target.text)
        self.assertEqual(sorted(target.skipped), [".env", "ai/plans/plan-v2.md"])

    def test_diff_needs_opt_in_a_real_ref_and_changes(self):
        self.write("src/core.py", "CORE = 2\n")
        for ref, config in (("base", RepoConfig()), ("nope", OPTED_IN), ("--output=x", OPTED_IN)):
            with self.assertRaises(RoundtableError, msg=ref):
                load_diff(ref, self.repo, config)
        self.git("checkout", "-q", "src/core.py")
        with self.assertRaises(RoundtableError):
            load_diff("base", self.repo, OPTED_IN)

    def test_diff_ignores_user_diff_settings(self):
        self.write("src/core.py", "CORE = 2\n")
        for key, value in (("diff.noprefix", "true"), ("color.ui", "always"), ("diff.external", "false")):
            self.git("config", key, value)
        target = load_diff("base", self.repo, OPTED_IN)
        self.assertEqual(locate("CORE = 2", diff_sources(target.text)), "src/core.py:1")
        self.assertEqual(locate("CORE = 1", diff_sources(target.text)), "src/core.py:1（改動前）")

    def test_work_that_landed_on_the_base_later_is_not_part_of_the_diff(self):
        self.write("src/core.py", "CORE = 2\n")
        self.git("commit", "-qam", "mine")
        self.git("checkout", "-qb", "mine")
        self.git("checkout", "-q", "base")
        self.write("src/other.py", "OTHER = 9\n")
        self.git("commit", "-qam", "theirs")
        self.git("checkout", "-q", "mine")
        text = load_diff("base", self.repo, OPTED_IN).text
        self.assertIn("+CORE = 2", text)
        self.assertNotIn("OTHER", text)


class TestEvidence(unittest.TestCase):
    DIFF = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -10,3 +10,3 @@ def f():\n keep_this\n--- old_comment\n"
            "+new_comment\n last_line\ndiff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n first_b\n"
            "+second_b\n\\ No newline at end of file\n")

    def test_quotes_are_found_despite_wrapping_and_decoration(self):
        sources = [text_source("p.md", "one\n  return foo(a,\n      b)\nthe end of it\n")]
        for quote in ("return foo(a, b)", "`return foo(a,\n b)`", "return foo(a … the end of it"):
            self.assertEqual(locate(quote, sources), "p.md:2", quote)

    def test_quotes_copied_with_diff_markers(self):
        sources = diff_sources(self.DIFF)
        for quote, place in (("+new_comment", "a.py:11"), (" first_b\n+second_b", "b.py:1"),
                             ("--- old_comment", "a.py:11（改動前）"),
                             (" keep_this\n--- old_comment\n+new_comment", "a.py:10（改動前）")):
            self.assertEqual(locate(quote, sources), place, quote)
        self.assertIsNone(locate("+invented_line\n+second_b", sources))

    def test_a_short_chinese_quote_is_enough(self):
        sources = [text_source("p.md", "這個 run 已經裁判過了\n")]
        self.assertEqual(locate("已經裁判過", sources), "p.md:1")
        self.assertIsNone(locate("已經", sources))

    def test_invented_or_tiny_quotes_are_not(self):
        sources = [text_source("p.md", "return foo(a, b)\n")]
        for quote in ("return bar(a, b)", "foo", "", "...", "return foo … return bar", "retur…foo(a,b)"):
            self.assertIsNone(locate(quote, sources), quote)

    def test_diff_lines_get_real_numbers_on_both_sides(self):
        sources = diff_sources(self.DIFF)
        for quote, place in (("new_comment", "a.py:11"), ("-- old_comment", "a.py:11（改動前）"), ("last_line", "a.py:12"),
                             ("keep_this new_comment", "a.py:10"), ("second_b", "b.py:2")):
            self.assertEqual(locate(quote, sources), place, quote)


class TestReviewers(unittest.TestCase):
    TARGET = Target("doc", "tasks/T001.md", PLAN)

    def run_all(self, config=None, target=TARGET, **clients):
        return asyncio.run(review_all(config or user_config(), ["a", "b"], target, Context(), Path(), with_code=False,
                                      client_factory=lambda r, _timeout: clients[r.name]))

    def test_one_failure_leaves_the_other_alone_and_hides_the_key(self):
        a, b = self.run_all(a=FakeClient(RuntimeError("bad key sk-secret")), b=FakeClient(GOOD))
        self.assertIn("***", a.error)
        self.assertNotIn("sk-secret", a.error)
        self.assertEqual((b.error, len(b.findings)), ("", 1))
        self.assertEqual(b.usage["prompt_tokens"], 100)

    def test_missing_section_is_not_a_request(self):
        config = user_config()
        del config["api_token"]["a"]
        a, b = self.run_all(config, b=FakeClient(GOOD))
        self.assertIn("api_token.a", a.error)
        self.assertFalse(a.requested)
        self.assertEqual(b.error, "")

    def test_timeout_truncation_empty_and_broken_json_are_failures(self):
        a, b = self.run_all(user_config(timeout=0.05), a=FakeClient(GOOD, delay=5), b=FakeClient(GOOD, "length"))
        self.assertIn("0.05 秒", a.error)
        self.assertIn("截斷", b.error)
        self.assertEqual(b.raw, GOOD)
        a, b = self.run_all(a=FakeClient(None), b=FakeClient("| 高 | 表格 |"))
        self.assertIn("空內容", a.error)
        self.assertIn("格式錯誤", b.error)
        self.assertEqual(b.raw, "| 高 | 表格 |")

    def test_requests_run_in_parallel(self):
        begin = perf_counter()
        self.run_all(a=FakeClient(GOOD, delay=0.2), b=FakeClient(GOOD, delay=0.2))
        self.assertLess(perf_counter() - begin, 0.35)

    def test_quotes_are_checked_against_what_was_sent(self):
        mixed = answer(("FIX", "第三步沒有定義失敗時的順序", "p"), ("BLOCKER", "第四步會刪除資料庫", "p"))
        a, _ = self.run_all(a=FakeClient(mixed), b=FakeClient(GOOD))
        self.assertEqual([f.where for f in a.findings], ["tasks/T001.md:3", None])

    def test_the_prompt_fits_the_kind_of_target(self):
        client = FakeClient(answer())
        self.run_all(a=client, b=client)
        self.run_all(target=Target("diff", "diff main", TestEvidence.DIFF), a=client, b=client)
        self.assertNotIn("git diff", client.requests[0]["messages"][0]["content"])
        self.assertIn("git diff", client.requests[2]["messages"][0]["content"])

    def test_parse(self):
        self.assertEqual(len(parse_findings(f"<think>{{x}}</think>\n```json\n{GOOD}\n```")[0]), 1)
        self.assertEqual(parse_findings('{"findings": []}'), ([], 0))
        many = json.loads(GOOD)["findings"] * 12
        self.assertEqual(len(parse_findings(json.dumps({"findings": many}))[0]), reviewers.MAX_FINDINGS)
        findings, malformed = parse_findings(json.dumps({"findings": [many[0], {"level": "高", "problem": "p"}, 1]}))
        self.assertEqual((len(findings), malformed), (1, 2))
        for bad in ("", "{}", '{"findings": [1]}', '{"findings": [{"level": "NOISE", "quote": "q", "problem": "p"}]}', "{oops}"):
            with self.assertRaises(ValueError):
                parse_findings(bad)

    def test_the_baseline_name_is_reserved(self):
        with self.assertRaises(RoundtableError):
            reviewer_names({"review": {"reviewers": ["opus"]}})


class FakeJudge:
    """Rules by problem text: {problem: (verdict, [(path, quote)], [problems that are the same])}."""

    default_model = "fake"

    def __init__(self, rulings, **changes):
        self.rulings, self.changes = rulings, changes

    def run(self, workspace, prompt, schema, model, timeout_minutes):
        self.seen = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file())
        self.findings = json.loads((workspace / "_roundtable/findings.json").read_text(encoding="utf-8"))
        self.prompt = prompt
        ids = {f["problem"]: f["id"] for f in self.findings}
        verdicts = [{"id": ids[p], "verdict": v, "evidence": [{"path": path, "quote": q} for path, q in e], "reason": "r",
                     "same_as": [ids[s] for s in same]} for p, (v, e, same) in self.rulings.items()]
        return Reply(**{"output": {"verdicts": verdicts}, "raw": "RAW", "usage": {"prompt_tokens": 10},
                             **self.changes})


class TestJudge(TempRepo):
    TARGET = Target("doc", "tasks/T001.md", PLAN)
    CODE = [("src/core.py", "CORE = 1")]
    STEP = [("_roundtable/target.md", "第三步沒有定義失敗時的順序")]
    RULINGS = {"base": ("BLOCKER", CODE, []), "same": ("BLOCKER", CODE, ["base"]), "new": ("FIX", STEP, []),
               "invented": ("BLOCKER", [("src/core.py", "CORE = 99")], []), "bare": ("FIX", [], []),
               "style": ("NOISE", [], [])}

    def setUp(self):
        super().setUp()
        self.write("AGENTS.md", "rules")
        self.git("add", "AGENTS.md")
        self.items, self.dropped = judge.collect(
            {"findings": [{"problem": "base"}]},
            {"red": {"findings": [{"problem": p, "level": "FIX", "suggestion": "s", "where": w} for p, w in (
                ("same", "x:1"), ("new", "x:1"), ("invented", "x:1"), ("bare", "x:1"), ("style", "x:1"), ("lost", None))]},
             "blue": {"findings": []}})

    def judge(self, provider, target=TARGET, *, with_code=True):
        return judge.judge(self.repo, target, judge.anonymize(self.items), provider, "m", 1, with_code=with_code)

    def test_the_judge_sees_code_but_no_authors_reviews_rules_or_secrets(self):
        fake = FakeJudge(self.RULINGS)
        self.judge(fake)
        self.assertEqual(fake.seen, [".gitignore", "_roundtable/findings.json", "_roundtable/target.md", "src/core.py",
                                     "src/other.py"])
        self.assertTrue(all(set(f) == {"id", "problem"} for f in fake.findings))
        self.assertNotIn("lost", {f["problem"] for f in fake.findings})
        self.judge(fake, with_code=False)
        self.assertEqual(fake.seen, ["_roundtable/findings.json", "_roundtable/target.md"])
        self.assertIn("沒有附上程式碼", fake.prompt)

    def test_score_counts_only_new_real_problems_with_a_real_quote(self):
        self.assertEqual(self.judge(FakeJudge(self.RULINGS)).error, "")
        self.assertEqual({i.problem: i.verdict for i in self.items},
                         {"base": "BLOCKER", "same": "BLOCKER", "new": "FIX", "invented": "NOISE", "bare": "NOISE",
                          "style": "NOISE"})
        by_problem = {i.problem: i for i in self.items}
        self.assertEqual((by_problem["base"].evidence, by_problem["new"].evidence), (["src/core.py:1"], ["tasks/T001.md:3"]))
        self.assertIn("原判 BLOCKER", by_problem["invented"].reason)
        score = judge.score(self.items, self.dropped, ["red", "blue"], has_baseline=True)
        self.assertEqual({k: score[k] for k in ("new", "BLOCKER", "FIX", "NOISE", "bad_quotes")},
                         {"new": 1, "BLOCKER": 1, "FIX": 1, "NOISE": 3, "bad_quotes": 1})
        self.assertEqual(score["by_author"]["red"], {"findings": 6, "BLOCKER": 1, "FIX": 1, "NOISE": 4, "new": 1})
        self.assertIsNone(judge.score(self.items, [], ["red"], has_baseline=False)["new"])

    def test_noise_linked_to_a_real_problem_is_not_a_find(self):
        items = [Item("red", "red-1", "p", id="F1", verdict="FIX"),
                 Item("blue", "blue-1", "q", id="F2", verdict="NOISE", same_as=["F1"])]
        score = judge.score(items, [], ["red", "blue"], has_baseline=True)
        self.assertEqual([score["by_author"][n]["new"] for n in ("red", "blue")], [1, 0])

    def test_evidence_paths(self):
        (self.tmp / "ws/_roundtable").mkdir(parents=True)
        (self.tmp / "ws/src").mkdir()
        (self.tmp / "ws/src/a.py").write_text("x\nneedle_here\n")
        (self.tmp / "ws/_roundtable/findings.json").write_text("an opinion is not evidence")
        (self.tmp / "secret.txt").write_text("outside_text")
        for path, quote, places in ((r"src\a.py", "needle_here", "src/a.py:2"), ("./src/a.py:7", "needle_here", "src/a.py:2"),
                                    (f"{self.tmp}/ws/src/a.py", "needle_here", "src/a.py:2"), ("src/b.py", "needle_here", None),
                                    ("../secret.txt", "outside_text", None), ("src", "needle_here", None),
                                    ("_roundtable/findings.json", "an opinion is not evidence", None)):
            self.assertEqual(find_quote(path, quote, self.tmp / "ws", []), places, path)

    def test_a_deleted_line_is_evidence_in_a_diff(self):
        self.items = [Item("red", "red-1", "gone", where="x:1")]
        self.judge(FakeJudge({"gone": ("FIX", [("a.py", "-- old_comment")], [])}), Target("diff", "diff main", TestEvidence.DIFF))
        self.assertEqual(self.items[0].evidence, ["a.py:11（改動前）"])

    def test_unusable_answers_are_errors(self):
        partial = {k: v for k, v in self.RULINGS.items() if k != "new"}
        wrong = {**self.RULINGS, "new": ("屬實", self.STEP, [])}
        for fake in (FakeJudge(partial), FakeJudge(wrong), FakeJudge(self.RULINGS, output=None),
                     FakeJudge(self.RULINGS, output={"verdicts": [{"id": "F01"}]}), FakeJudge(self.RULINGS, error="quota")):
            self.assertTrue(self.judge(fake).error)

    def test_order_is_shuffled_and_names_in_the_text_are_reported(self):
        orders = {tuple(i.label for i in judge.anonymize(self.items)) for _ in range(30)}
        self.assertGreater(len(orders), 1)
        self.items[0].problem = "Opus 說的"
        self.assertEqual(judge.named_authors(self.items, "plan"), ["opus-1"])
        self.assertEqual(judge.named_authors(self.items, "由 Opus 收束"), [])

    def test_baseline_format(self):
        good = self.write("b.json", '\ufeff{"context_files": ["a.py"], "findings": [{"problem": "p", "evidence": "a.py:1"}]}')
        self.assertEqual(judge.load_baseline(good)["context_files"], ["a.py"])
        for text in ("{", "[]", "{}", '{"findings": [{}]}', '{"findings": [{"problem": " "}]}',
                     '{"findings": [], "context": []}'):
            with self.assertRaises(RoundtableError, msg=text):
                judge.load_baseline(self.write("b.json", text))

    def test_agy_envelope(self):
        reply = Agy.parse({"status": "SUCCESS", "structured_output": {"verdicts": []}, "denied_actions": ["Bash"],
                           "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 2}}, "{}")
        self.assertEqual((reply.error, reply.output, len(reply.notes)), ("", {"verdicts": []}, 1))
        self.assertEqual(reply.usage, {"prompt_tokens": 10, "completion_tokens": 5, "cached_tokens": 2, "cost": 0.0})
        self.assertIn("quota", Agy.parse({"status": "ERROR", "error": "quota"}, "{}").error)

    def test_unknown_provider(self):
        with self.assertRaises(RoundtableError):
            providers.load_provider("gpt")


class TestCli(TempRepo):
    def setUp(self):
        super().setUp()
        config = self.tmp / "conf/config.toml"
        config.parent.mkdir()
        section = 'url = "http://127.0.0.1:9"\nkeys = ["sk-secret"]\n'
        config.write_text('[review]\nreviewers = ["a", "b"]\n[judge]\nprovider = "fake"\n'
                          f'[api_token.a]\nmodel = "ma"\n{section}[api_token.b]\nmodel = "mb"\n{section}')
        self.config = config
        self.clients = {"a": FakeClient(GOOD), "b": FakeClient(RuntimeError("down"))}
        self.fake = FakeJudge({"順序不明": ("FIX", TestJudge.STEP, []), "自己找到的": ("NOISE", [], [])})
        self.baseline = self.tmp / "baseline.json"
        self.baseline.write_text(json.dumps({"findings": [{"problem": "自己找到的"}]}))
        for patch in (mock.patch.dict(os.environ, {"ROUNDTABLE_CONFIG": str(config)}),
                      mock.patch.dict(providers.PROVIDERS, {"fake": lambda: self.fake}),
                      mock.patch.object(reviewers.review_one, "__kwdefaults__",
                                        {"client_factory": lambda r, _t: self.clients[r.name]})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with (mock.patch("sys.argv", ["roundtable", *argv, "--repo", str(self.repo)]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out),
              self.assertRaises(SystemExit) as stop):
            cli.main()
        return stop.exception.code, out.getvalue()

    def review(self, *argv) -> tuple[int, str]:
        return self.run_cli("review", "--target", "tasks/T001.md", *argv)

    def test_missing_task_before_first_new(self):
        for args in (("handoff", "T001", "--base", "main"), ("seal", "T001")):
            with self.subTest(command=args[0]):
                code, output = self.run_cli(*args)
                self.assertEqual(code, 1)
                self.assertIn("找不到任務 T001", output)
                self.assertNotIn(".telemetry.lock", output)
                self.assertFalse((self.repo / "ai").exists())

    def runs(self) -> list[Path]:
        return sorted((self.repo / ".roundtable/runs").glob("*"))

    def calls(self) -> list[int]:
        return [len(c.requests) for c in self.clients.values()]

    def meta(self) -> dict:
        return json.loads((self.runs()[0] / "meta.json").read_text(encoding="utf-8"))

    def test_review_files_and_json(self):
        self.write(".roundtable.toml", "send_code = true")
        args = ["--context", "src/core.py", "--dry-run"]
        code, text = self.review(*args)
        self.assertEqual(code, 0)
        self.assertIn("--files", text)
        self.assertNotIn("src/core.py", text)
        self.assertIn("沒有附上全文：src/other.py", text)
        self.assertIn("src/core.py", self.review(*args, "--files")[1])
        plan = json.loads(self.review(*args, "--json")[1])
        self.assertEqual(plan["files"][0]["path"], "src/core.py")
        self.assertEqual(self.calls(), [0, 0])
        code, text = self.review("--json", "--baseline", str(self.baseline))
        self.assertEqual(code, 0, text)
        result = json.loads(text)
        run = self.runs()[0].name
        self.assertEqual(result["resume"], f"roundtable review --resume {run}")
        self.assertIn("b", result["failures"])
        self.assertIn("a", result["reviews"])
        self.clients["b"] = FakeClient(answer())
        resumed = json.loads(self.run_cli("review", "--resume", run, "--json")[1])
        self.assertIsNone(resumed["resume"])
        self.assertEqual(self.calls(), [1, 1])
        code, text = self.run_cli("judge", run, "--json")
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(text)["score"], self.meta()["score"])

    def test_nothing_is_sent_in_a_dry_run(self):
        code, out = self.review("--dry-run")
        self.assertEqual((code, self.calls(), self.runs()), (0, [0, 0], []))
        self.assertNotIn("sk-secret", out)

    def test_config_with_a_bom(self):
        self.config.write_bytes(b"\xef\xbb\xbf" + self.config.read_bytes())
        self.assertEqual(self.review("--dry-run")[0], 0)

    def use_agent(self, *findings, **changes) -> SimpleNamespace:
        """Makes an agent the only reviewer. Each finding is (level, path, quote, problem)."""
        self.config.write_text('[review]\nreviewers = ["agent"]\nmodel = "demo-model"\n[judge]\nprovider = "fake"\n')
        seen = SimpleNamespace(files=[], prompt="", model="")

        def run(workspace, prompt, _schema, model, _timeout):
            seen.files = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file())
            seen.prompt, seen.model = prompt, model
            keys = ("level", "path", "quote", "problem")
            output = {"findings": [{**dict(zip(keys, f, strict=True)), "suggestion": "fix"} for f in findings]}
            return Reply(**{"output": output, "raw": "RAW", "usage": {"prompt_tokens": 7}, **changes})

        providers.PROVIDERS["agent"] = lambda: SimpleNamespace(run=run, default_model="d")  # undone with the patch
        return seen

    def test_an_agent_reviews_a_diff_and_the_report_needs_no_judge(self):
        self.write(".roundtable.toml", "send_code = true\nmax_context_chars = 10")  # the limit is for API prompts
        self.write("AGENTS.md", "rules")
        self.git("add", "AGENTS.md")
        self.git("commit", "-qm", "x")
        self.write("src/core.py", "CORE = 2\n")
        seen = self.use_agent(("BLOCKER", "src/other.py", "OTHER = 1", "other 沒有跟著改"),
                              ("FIX", "_roundtable/target.diff", "CORE = 1", "舊值被刪掉"),
                              ("BLOCKER", "src/other.py", "OTHER = 99", "編造的"))
        code, out = self.run_cli("review", "--diff", "HEAD")
        self.assertEqual(code, 0, out)
        self.assertEqual(seen.files, [".gitignore", "_roundtable/target.diff", "src/core.py", "src/other.py"])
        self.assertIn("改動之後的樣子", seen.prompt)
        self.assertEqual((seen.model, self.calls()), ("demo-model", [0, 0]))
        run, = self.runs()
        report = (run / "review.md").read_text(encoding="utf-8")
        self.assertIn("BLOCKER 1、FIX 1、NOISE 1（評審自評", report)
        self.assertIn("### other 沒有跟著改\n- 出處：agent-1\n- 證據：src/other.py:1\n- 建議：fix", report)
        self.assertIn("src/core.py:1（改動前）", report)
        self.assertIn("- agent-3：編造的 → 引用的原文不存在", report)
        self.assertEqual(self.meta()["requests"][0]["prompt_tokens"], 7)

        self.fake.rulings = {"other 沒有跟著改": ("NOISE", [], []), "舊值被刪掉": ("NOISE", [], [])}
        code, out = self.run_cli("judge", run.name, "--model", "demo-model")
        self.assertEqual(code, 0, out)
        self.assertIn("自己審自己", out)
        self.assertIn("BLOCKER 0", out)

    def test_an_agent_checks_a_diff_against_its_task_card(self):
        self.write(".roundtable.toml", "send_code = true")
        self.git("commit", "-qm", "x")
        self.write("src/core.py", "CORE = 2\n")
        seen = self.use_agent(("BLOCKER", "_roundtable/task.md", "修改other.py", "任務要求改 other.py，但沒有改"),
                              ("FIX", "src/core.py", "CORE = 2", "超出範圍"))
        code, out = self.review("--diff", "HEAD")
        self.assertEqual(code, 0, out)
        self.assertEqual(seen.files, [".gitignore", "_roundtable/target.diff", "_roundtable/task.md", "src/core.py",
                                      "src/other.py"])
        self.assertIn("任務卡", seen.prompt)
        self.assertIn("索引", seen.prompt)
        run, = self.runs()
        self.assertTrue(run.name.endswith("-T001"))
        report = (run / "review.md").read_text(encoding="utf-8")
        self.assertIn("# tasks/T001.md（diff HEAD）", report)
        self.assertIn("證據：tasks/T001.md:2", report)
        self.assertIn("證據：src/core.py:1", report)

        self.fake.rulings = {"任務要求改 other.py，但沒有改": ("BLOCKER", [("_roundtable/task.md", "修改other.py")], []),
                             "超出範圍": ("NOISE", [], [])}
        code, out = self.run_cli("judge", run.name)
        self.assertEqual(code, 0, out)
        self.assertIn("_roundtable/task.md", self.fake.seen)
        self.assertIn("task.md` 是它要完成的任務卡", self.fake.prompt)
        self.assertIn("BLOCKER 1", out)

    def test_an_api_reviewer_gets_the_task_card_too(self):
        self.write(".roundtable.toml", "send_code = true")
        self.git("commit", "-qm", "x")
        self.write("src/core.py", "CORE = 2\n")
        self.assertEqual(self.review("--diff", "HEAD")[0], 0)
        system, user = (m["content"] for m in self.clients["a"].requests[0]["messages"])
        self.assertIn("<task> 是指派給實作者的任務卡", system)
        self.assertIn(f'<task name="tasks/T001.md">\n{PLAN}', user)
        self.assertIn("+CORE = 2", user)

    def test_what_to_review_must_be_clear(self):
        for argv in ((), ("--resume", "x", "--target", "tasks/T001.md"), ("--resume", "x", "--diff", "HEAD")):
            self.assertEqual(self.run_cli("review", *argv)[0], 1, argv)

    def test_an_agent_without_opt_in_sees_only_the_document(self):
        seen = self.use_agent()
        self.assertEqual(self.review("--model", "other")[0], 0)
        self.assertEqual((seen.files, seen.model), (["_roundtable/target.md"], "other"))
        self.assertIn("沒有附上程式碼", seen.prompt)

    def test_a_failed_agent_can_be_asked_again(self):
        for changes in ({"error": "quota"}, {"output": None}, {"output": {"findings": [{}]}}):
            self.use_agent(**changes)
            self.assertEqual(self.review()[0], 1)
        run = self.runs()[-1]
        self.assertFalse((run / "review.md").exists())
        self.use_agent(("FIX", "", "第三步沒有定義失敗時的順序", "順序不明"))
        self.assertEqual(self.run_cli("review", "--resume", run.name)[0], 0)
        self.assertIn("順序不明", (run / "review.md").read_text(encoding="utf-8"))

    def test_defaults_without_a_config_file(self):
        with mock.patch.dict(os.environ), mock.patch.object(Path, "home", lambda: self.tmp / "nobody"):
            del os.environ["ROUNDTABLE_CONFIG"]
            code, out = self.review("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("沒有呼叫 agy", out)

    def test_the_whole_flow_with_a_retry(self):
        code, out = self.review("--baseline", str(self.baseline))
        self.assertEqual((code, self.calls()), (0, [1, 1]))
        self.assertIn("--resume", out)
        run, = self.runs()
        self.assertNotIn("自己找到的", str(self.clients["a"].requests[0]))
        self.assertNotIn("CORE", str(self.clients["a"].requests[0]))  # no .roundtable.toml: the document only
        self.assertEqual(self.git_status(), "")  # the run folder hides itself

        self.write("tasks/T001.md", "changed after the run started")
        self.clients["b"] = FakeClient(answer())
        self.assertEqual(self.run_cli("review", "--resume", run.name)[0], 0)
        self.assertEqual((self.calls(), len(self.runs())), ([1, 1], 1))
        self.assertEqual(self.clients["b"].requests[0]["messages"], self.clients["a"].requests[0]["messages"])
        self.assertEqual([(r["name"], bool(r["error"])) for r in self.meta()["requests"]],
                         [("a", False), ("b", True), ("b", False)])

        code, out = self.run_cli("judge", run.name)
        self.assertEqual(code, 0, out)
        self.assertIn("opus 沒抓到的真問題 1", out)
        meta = self.meta()
        self.assertEqual((meta["score"]["new"], meta["judge"]["model"], meta["requests"][-1]["kind"]), (1, "fake", "judge"))
        report = (run / "report.md").read_text(encoding="utf-8")
        self.assertIn("### 順序不明\n- 出處：a-1（新）\n- 證據：tasks/T001.md:3", report)
        self.assertEqual(self.run_cli("judge", run.name)[0], 1)  # judged once
        self.assertEqual(self.run_cli("review", "--resume", run.name)[0], 1)

    def git_status(self) -> str:
        return subprocess.check_output(["git", "-C", str(self.repo), "status", "--porcelain", "--", ".roundtable"], text=True)

    def test_a_failed_judge_can_run_again(self):
        self.review("--baseline", str(self.baseline))
        run, = self.runs()
        self.fake.changes = {"error": "quota"}
        self.assertEqual(self.run_cli("judge", run.name)[0], 1)
        self.assertEqual(self.run_cli("judge", run.name)[0], 1)
        self.assertEqual(len(list(run.glob("judge.failed-*.txt"))), 2)
        self.fake.changes = {}
        self.assertEqual(self.run_cli("judge", str(run))[0], 0)

    def test_context_comes_from_the_baseline_and_the_command_line(self):
        self.write(".roundtable.toml", "send_code = true")
        self.assertEqual(self.review("--context", "secret.toml")[0], 1)
        self.baseline.write_text(json.dumps({"findings": [], "context_files": ["secret.toml"]}))
        self.assertEqual(self.review("--baseline", str(self.baseline))[0], 1)
        self.assertEqual(self.calls(), [0, 0])
        self.baseline.write_text(json.dumps({"findings": [], "context_files": ["src/core.py"]}))
        code, out = self.review("--baseline", str(self.baseline))
        self.assertEqual(code, 0)
        self.assertIn("沒有附上全文：src/other.py", out)
        sent = self.clients["a"].requests[0]["messages"][1]["content"]
        self.assertIn("CORE = 1", sent)
        self.assertNotIn("OTHER = 1", sent)
        self.assertEqual(self.meta()["context_files"], ["src/core.py"])

    def test_a_diff_from_review_to_report(self):
        self.write(".roundtable.toml", "send_code = true")
        self.git("commit", "-qm", "x")
        self.write("src/core.py", "CORE = 2\n")
        self.clients["a"] = FakeClient(answer(("BLOCKER", "CORE = 2", "壞了")))
        self.fake.rulings = {"壞了": ("BLOCKER", [("src/core.py", "CORE = 2")], [])}
        self.assertEqual(self.run_cli("review", "--diff", "HEAD")[0], 0)
        run, = self.runs()
        self.write("src/other.py", "OTHER = 3\n")
        code, out = self.run_cli("judge", run.name)
        self.assertEqual(code, 0, out)
        self.assertIn("改過", out)  # the code is not what the reviewers saw
        self.assertIn("BLOCKER 1", out)
        self.assertNotIn("沒抓到", out)  # unscored
        self.assertIn("src/core.py:1", (run / "report.md").read_text(encoding="utf-8"))

    def test_a_judge_is_not_asked_when_every_quote_is_invented(self):
        self.clients["a"] = FakeClient(answer(("BLOCKER", "這段原文根本不存在", "亂抓")))
        self.review()
        self.fake.run = None
        code, out = self.run_cli("judge", self.runs()[0].name)
        self.assertEqual(code, 0, out)
        self.assertIn("無效引文 1", out)

    def test_all_failed_is_an_error(self):
        self.clients["a"] = FakeClient(RuntimeError("down"))
        self.assertEqual(self.review()[0], 1)
        self.assertEqual(self.run_cli("judge", self.runs()[0].name)[0], 1)

    def test_a_cp950_console_still_gets_utf8(self):
        env = {**os.environ, "PYTHONIOENCODING": "cp950", "PYTHONPATH": str(Path(cli.__file__).parents[1])}
        result = subprocess.run([sys.executable, "-m", "roundtable.cli", "review", "--target", "tasks/T001.md", "--dry-run",
                                 "--repo", str(self.repo)], env=env, capture_output=True, check=True)
        self.assertIn("標的：tasks/T001.md", result.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
