"""Replay synthetic scenarios through the actual terminal renderers, without I/O beyond stdout."""

from roundtable import display


def main():
    print("模擬驗收")
    for count in (1, 4, 5, 6, 18):
        rounds = {}
        for i in range(count):
            group = rounds.setdefault(i // 6 + 1, {})
            group[f"A{i % 6 + 1}"] = {4: "沒做到", 15: "無法確認"}.get(i, "做到")
        display.matrix(rounds)
        print()

    rows = [
        dict(round=n, role=role, total_tokens=1000 if i else None)
        for n, sizes in enumerate([(45, 12), (44, 12), (18, 11)], 1)
        for role, count in zip(display.ROLES, sizes, strict=True)
        for i in range(count)
    ]
    display.imports("模擬任務", dict(dry_run=True, records=rows, added=len(rows), duplicates=3, confirmed=1))
    print()
    display.review_result(
        dict(
            failures={"評審 B": "逾時"},
            resume="roundtable review --resume demo",
            score=dict(BLOCKER=0, FIX=1, NOISE=2, bad_quotes=1, new=None),
            report="demo/review.md",
        )
    )


if __name__ == "__main__":
    main()
