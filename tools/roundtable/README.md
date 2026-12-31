# ai-roundtable

A 代理實作與技術交接，B 代理獨立審查、封存報告並用白話懶人包帶使用者驗收，使用者做最終決定。

- **交接審查**（主要流程）：使用者自己開 B，任意 coding agent 都可當 A 或 B，工具只負責表單與把關，不呼叫模型。
- **匿名評審**（選配）：一個指令送給 `agy` 或 API 模型做一輪紅隊評審，產出經引文驗證的問題清單。

## 文件索引

| 任務或問題 | 先讀哪裡 |
|---|---|
| 交接審查流程、任務卡模板、角色分工與把關 | [docs/handoff-review.md](docs/handoff-review.md) |
| 終端輸出、離線重播、常用查詢指令與 `--json` | [docs/handoff-review.md#終端輸出與離線重播](docs/handoff-review.md#終端輸出與離線重播) |
| 任務遙測、模型／環境白名單、接續舊任務與補勾 | [TELEMETRY.md](TELEMETRY.md) |
| 匿名評審（選配）：設定、`review`/`judge`、輸出與換 provider | [docs/anonymous-review.md](docs/anonymous-review.md) |
| 完整安裝、Dev Container 掛載與舊版升級 | [docs/setup.md](docs/setup.md) |

## 快速安裝與測試

```bash
./link_wsl.sh                          # Windows：.\link_win.ps1
uv tool install -e ./tools/roundtable  # Windows：.\tools\roundtable
uv tool update-shell                   # 第一次安裝後重開終端機
(cd tools/roundtable && uv run python -m unittest discover -s tests -t .)
```

> 專案根目錄規則見 [AGENTS.md](../../AGENTS.md)。拆分前完整單頁參考：`git show b48942b:tools/roundtable/README.md`。
