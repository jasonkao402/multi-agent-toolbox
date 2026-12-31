"""Run from tools/roundtable with python -m tests.acceptance_demo [path/to/T001_folder]."""

import shutil
import sys
from pathlib import Path
from unittest import mock

from roundtable import telemetry_cli as ui
from tests import test_acceptance as scenarios
from tests import test_tasks


def demo(case, source=None):
    test = scenarios.TestAcceptance()
    try:
        test.setUp()
        cmd = test.command
        print(ui.highlight(f"\n=== {case} ==="))
        if case == "歷史同步":
            if source:
                for name in ("task.md", "events.jsonl", "state.json", "review-1.md", "review-2.md", "review-3.md", "usage.jsonl"):
                    shutil.copyfile(source / name, test.folder / name)
            else:
                test.legacy_fixture()
            before = test.report()
            files = {p: p.read_bytes() for p in test.folder.iterdir()}
            print("① 先看要補勾哪些項目")
            ui.human_sync(test.data(*scenarios.SYNC, "--dry-run"))
            test.assertEqual(files, {p: p.read_bytes() for p in test.folder.iterdir()})
            print("\n② 在暫存副本補勾")
            ui.human_sync(test.data(*scenarios.SYNC), show_record=False)
            print("\n③ 再跑一次，確認不會重複記錄")
            repeat = test.data(*scenarios.SYNC)
            test.assertEqual(repeat["changes"], {})
            files[test.card] = files[test.card].replace(b"[ ]", b"[x]", 5)
            test.assertEqual(files, {p: p.read_bytes() for p in test.folder.iterdir()})
            after = test.report()
            for field in ("events", "rounds", "elapsed_seconds", "status"):
                test.assertEqual(before[field], after[field])
            print("無變動。接受時間、來源和三輪審查紀錄均保留。")
            print("歷次審查", " → ".join(ui.state(r["review"]) for r in after["rounds"]))
            return
        if case == "已接受但首審失敗":
            test.seal_fixture(test_tasks.FINDING.format(n=1), A1="沒做到")
            test.data("accept", "T001")
            ui.report_summary(test.report())
            ui.rates(test.data("stats")["summary"])
            print("這一件最後被接受，但第一次審查沒通過。")
        else:
            test.seal_fixture(A1="無法確認", A2="無法確認")
            if case == "待人驗與接受":
                print("接受前 · 審查已交件，仍等你決定")
                ui.report_summary(test.report())
                test.data("accept", "T001")
                print(ui.highlight("\n已接受 · 只補勾使用者區，對照下方兩個「重複」", "32"))
            else:
                print(ui.highlight("以下是刻意製造的兩種錯誤，不必執行畫面中的指令。", "33"))
                print("① 條件不符，先核對任務卡")
                test.edit("task.md", ("畫面", "改動"))
                print(cmd("accept", "T001", code=1))
                test.card.write_bytes(scenarios.CARD.encode())
                print("② 接受已記錄，只需補勾")
                with mock.patch.object(scenarios.decisions, "replace", side_effect=fault):
                    print(cmd("accept", "T001", code=1))
                ui.human_sync(test.data(*scenarios.SYNC))
            print(test.card.read_text(encoding="utf-8"))
    finally:
        test.doCleanups()


publish = scenarios.decisions.replace


def fault(path, old, new):
    if path.name == "task.md":
        raise PermissionError("locked")
    publish(path, old, new)


if __name__ == "__main__":
    for name in ("待人驗與接受", "已接受但首審失敗", "歷史同步", "條件變動和中斷恢復"):
        demo(name, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
