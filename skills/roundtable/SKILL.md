---
name: roundtable
description: 用 roundtable CLI 讓 agy 紅隊評審計畫、任務卡或實作的 git diff，再由你對照程式碼複查。會花 Antigravity 額度，只在使用者明確點名「roundtable」「紅隊」或「送審」時使用；一般的審查、檢查或 code review 不要用。
---

1. **選標的**：
   - 實作完、合併前：`--target <任務卡> --diff <主分支>`，讓 agy 照任務卡驗收。新檔要先 `git add`。沒有任務卡時只用 `--diff`。
   - 動工前審計畫或任務卡本身：只用 `--target <檔案>`。
2. **核對再送**：先跑 `roundtable review … --dry-run`，確認標的和略過的檔案都對，再拿掉 `--dry-run` 於背景執行，約需幾分鐘。失敗時用它印出的 `--resume` 指令重試。
3. **逐條複查 `review.md`**：引文已由工具確認存在，但推論可能是錯的。讀相關程式碼，能重現就重現，把每條判成「屬實」「不屬實」或「無法確定」。分級也由你重新評估，不要照抄。
4. **回報**：屬實的排前面，附 `檔案:行號`、影響和建議修法；不屬實的一行帶過理由。使用者決定採用哪些之前，不要動手修改。

`judge` 是選配，只有使用者要求裁判或計分時才跑，做法與 `.roundtable.toml` 看 ai-dotfiles 的 `tools/roundtable/docs/anonymous-review.md`；安裝看 `tools/roundtable/docs/setup.md`。
