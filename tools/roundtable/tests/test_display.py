import io
import os
import re
from contextlib import redirect_stdout
from unittest import TestCase, mock

from roundtable import display
from tests import cli_demo


class TestDisplay(TestCase):
    def replay(self, tty, **env):
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(out, "isatty", return_value=tty),
            redirect_stdout(out),
        ):
            cli_demo.main()
        return out.getvalue()

    def test_layout(self):
        plain = self.replay(False)
        color = self.replay(True, TERM="xterm")
        self.assertIn("\x1b[", color)
        self.assertNotIn("\x1b[", plain)
        self.assertEqual(plain, re.sub(r"\x1b\[[0-9;]+m", "", color))
        self.assertEqual(plain, self.replay(True, NO_COLOR=""))
        self.assertEqual(plain, self.replay(True, TERM="dumb"))
        header, first, _, last = plain.split("18 項")[1].splitlines()[1:5]
        for line, mark, key in [(first, "✗", "A5"), (last, "?", "A4")]:
            self.assertEqual(display.width(header[: header.index(key)]), line.index(mark))
        self.assertIn("評審 B 執行失敗（逾時）", plain)
        self.assertIn("roundtable review --resume demo", plain)
        self.assertRegex(plain, r"R3\s+18\s+11\s+29")

    def test_session_folders_and_hidden_count(self):
        rows = [dict(session=f"id-{i}", file=f"/tmp/{i // 3}/test.jsonl") for i in range(6)]
        for expand in (True, False):
            with redirect_stdout(io.StringIO()) as out:
                display.sessions(rows, expand)
            text = out.getvalue()
            self.assertIn("6 個 session，2 個資料夾", text)
            self.assertEqual("id-5" in text, expand)
            self.assertEqual("其餘 2 個 → --all" in text, not expand)

    def test_numeric_columns(self):
        with redirect_stdout(io.StringIO()) as out:
            display.table([["模型", "件數"], ["中文", "100"], ["GPT-5", "0"]])
        self.assertEqual(len({display.width(line) for line in out.getvalue().splitlines()}), 1)
