# 匿名評審（選配）

> 回到索引：[ai-roundtable README](../README.md)

對一份文件、一段 `git diff`，或「任務卡＋它的 diff」做**一輪**紅隊評審：`agy` 在專案的拋棄式副本裡自己讀程式碼，每條意見都要附逐字引文，由工具確認引文存在。每次執行都寫進自己的資料夾，不保留其他狀態。匿名評審另外需要安裝並登入 `agy`（或於 `config.toml` 設定 OpenAI 相容 API）。

```mermaid
flowchart LR
    IN["--target 任務卡<br/>＋ --diff ref"] --> REV["review<br/>agy 讀專案副本，最多 8 條"]
    REV --> Q["比對引文<br/>原文不存在就是 NOISE"]
    Q --> R["review.md"]
    R --> H["主代理複查，使用者裁決"]
    Q -.->|選配| JDG["judge<br/>去作者、打散、計分<br/>report.md"]
```

## 匿名評審的設定

**`~/.config/roundtable/config.toml`**（Windows 是 `C:\Users\<你>\.config\roundtable\config.toml`；含金鑰，不要放進 repo；可用 `ROUNDTABLE_CONFIG` 換位置）：

```toml
[review]
reviewers = ["agy"]            # 預設值；也可以加下面 [api_token.<名稱>] 的名稱
model = "gemini-2.5-pro-high"   # agy 評審的模型，`agy models` 列出的名稱
agent_timeout_minutes = 20     # agy 評審的時限；很大的 diff 實測要 9 分鐘
timeout = 600                  # API 評審的時限（秒）
max_tokens = 16000             # 只用於 API 評審

[judge]                        # 選配
provider = "agy"               # 目前只有 agy
model = "gemini-2.5-pro-high"   # 和評審用同一個模型等於自己審自己，工具會提醒
timeout_minutes = 20

[api_token.provider_a]   # 選填：任何 OpenAI 相容 API
model = "..."
url = "https://.../v1"
keys = ["..."]           # 只用第一把
```

**每個 repo 主目錄的 `.roundtable.toml`**（可進 git）：

```toml
send_code = true             # 沒寫 true 就只能送 .md 本文，評審看不到程式碼，也不能用 --diff
max_context_chars = 120000   # 只限制 API 評審的提示長度；超過就拒絕執行
```

什麼會送出去：

- `agy` 看得到所有 git 追蹤的程式檔（一份副本）。`.env`、金鑰、資料庫就算有追蹤也不會放進去，代理規則檔（`AGENTS.md` 等）也不會。
- API 評審只看得到明確列出的檔案（`--context` 或基準清單的 `context_files`），以及追蹤的檔名清單。
- `--diff` 套用同樣的規則；被略過的檔案和還沒 `git add` 的新檔會列出來。
- `--target` 可以是 repo 裡的任何 `.md`，包括被 git 忽略的；其他檔案照程式檔的規則。
- 其他計畫、任務卡和過去的評審不會送出，以免影響評審的獨立性。

## 匿名評審的指令

```bash
roundtable review --target ai/T001_xxx/task.md --diff main
                                            # 照任務卡驗收從 main 分出來之後的所有改動（含未 commit）
roundtable review --target plan.md          # 動工前，評審文件本身
roundtable review --diff main               # 沒有任務卡時，只評審改動
roundtable review ... --dry-run             # 看會送出什麼，不呼叫模型
roundtable review --target ai/T001_範例/task.md --dry-run --files
                                            # 核對 API 評審會收到的附件
roundtable review --resume <run>            # 只重問失敗的評審
roundtable judge <run> [--model NAME]       # 選配：匿名裁判
```

任務卡和 diff 一起給時，任務卡是指派，`agy` 從它出發自己找相關檔案來讀；diff 只是「改了哪裡」的索引。這樣才抓得到漏做的部分。任務卡有「驗收條件」但沒填時會拒絕執行。

`review` 和 `judge` 分列 BLOCKER、FIX、NOISE 及無效引文。評審自評需再複查。部分評審失敗時，畫面會給出含 run ID 的 `roundtable review --resume` 指令，只補跑未完成者。補跑會使用評審額度。加上 `--json` 時，評審部分成功退出碼為 0，請檢查 `failures` 和 `resume`，全部失敗時退出碼為 1。

`judge` 適合有兩個以上評審，或想知道評審有沒有比自己多抓到問題的時候。要計分，就在 `review` 時用 `--baseline` 附上自己先找到的問題：

```json
{"findings": [{"problem": "單獨看得懂的一句話", "evidence": "src/a.py:10（選填）"}]}
```

## 匿名評審的輸出

寫在主目錄（不是 worktree）的 `.roundtable/runs/<時間>-<標的>/`。`.roundtable/` 會自己讓 git 忽略。

```text
target.md 或 target.diff   送審當下的內容
task.md                    任務卡（和 diff 一起送審時才有）
context.json               附上的程式檔與檔名清單
baseline.json              基準清單（有給才有）
review.<評審>.json          每個評審的意見與引文位置
review.md                  給人看的評審結果（評審自評的分級）
judge.json                 每條意見的作者、判定與證據
report.md                  給人看的裁判結果
meta.json                  分數、每次呼叫的 token 與費用
*.failed-N.txt             失敗的原始輸出
```

檔案寫入後不會再改，只有 `meta.json` 和 `--resume` 之後的 `review.md` 會更新。

## 怎麼擋掉亂抓的意見

- 評審每條意見都要附逐字引文。工具在標的或程式碼裡找不到，就直接算 `NOISE`。
- 裁判判 `BLOCKER` 或 `FIX` 也要附引文，由工具在程式碼或標的裡比對；全部找不到就降為 `NOISE`。行號由工具算，不採用模型寫的。
- `agy` 被要求先讀過呼叫端和測試，設法推翻自己的意見，推翻不了的才寫。
- 引文存在不代表意見正確：`review.md` 的每一條都要對照程式碼複查。
- 裁判的分數是「`BLOCKER` 或 `FIX`，而且基準清單沒有」的問題數，同一問題只算一次。
- 報告最後一張表列出每個評審的 `NOISE` 數。長期都是 `NOISE` 的評審，從 `reviewers` 拿掉。

## 換評審或裁判

在 `src/roundtable/providers.py` 寫一個有 `default_model` 和 `run()` 的類別，加進 `PROVIDERS`，名稱就能用在設定檔的 `reviewers` 或 `[judge] provider`。匿名、格式驗證、引文比對與計分都在介面外面，不用重做。
