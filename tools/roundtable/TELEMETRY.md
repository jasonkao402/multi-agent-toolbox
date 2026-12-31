# 任務遙測與代理評估

> 回到索引：[ai-roundtable README](README.md)

## 接續既有任務

**不需要搬檔或轉換資料。** 在原環境更新 CLI 後，先用下列唯讀指令盤點。所有指令都接受 `--repo PATH`，預設為目前目錄。

```sh
roundtable stats --json
roundtable report T001
```

| 目前狀態 | 下一步 |
|---|---|
| 只有 task.md | 以原 ID 執行 start，接續實作 |
| handoff 草稿尚未填妥 | 繼續填原交接，重跑 handoff |
| 已交接、審查未交件 | B 繼續填原 review-N.md，可用 start 記下當前 reviewer，於原 checkout 所在環境 seal |
| 已封存 | 保留原報告。依使用者決定，返工用 start，接受用 accept，放棄用 abandon |
| archive 或更早的 ai/tasks/*.md | 保持原狀，不列入統計，沒有自動轉換 |

不重新建卡、不重封、不把勾選、status、mtime、Git 合併或舊審查當作使用者接受。查詢直接讀主 checkout 的 ai/T*/task.md 與 state.json。舊卡首次記錄操作才會新增本機檔，既有輪次仍由 state 決定。早期沒有建立時間的卡會出現在無日期篩選的報表，指定日期時列入略過警告。不同 repo 即使同號也分開統計。

Windows Host 的交接保留 Windows 絕對路徑，Dev Container 保留容器路徑。可從 WSL 讀取報表，封存仍須能原樣存取交接的 checkout。在 B 已開始時不要刷新交接。若舊版繼續運作，未觀測事件維持未知。更新 CLI 不會替其他主機安裝新版或修改其 skill。

## 日常使用

角色是任務中的職責。agent 使用可區分不同執行者的穩定代號，統一採 `{agent}-{taskid}-{role}{round}`（`agent`：`codex`／`agy`／`claude`；`taskid`：小寫補零如 `t012`；`role`：`i` 實作／`r` 審查；`round`：兩碼補零，**固定為該代理首次加入該角色的輪次**；同一位 A 返工 R2 仍沿用 `agy-t012-i01`，換新代理接手 R2 才用 `agy-t012-i02`，避免誤記 `agent_takeover`）。模型、provider、環境分開記錄。`start` 與 `takeover` 必須提供 `--model`，寫入端會先嚴格比對允許的模型清單（fail-close，缺少、空白或不在清單內會非零結束且不寫入 `events.jsonl`），通過後正規化為全小寫底線形式（例如 `gpt_5.4`、`gemini_2.5_pro`、`gemini_2.5_pro_high`、`gemini_2.5_flash`、`gemini_2.5_flash_high`、`claude_sonnet_4`）。`--provider` 與 `--environment` 為選填；有提供時亦須符合允許清單，空白或不在清單內（如誤填工具名 `antigravity`、`codex`、`claude-code`）會拋出 `RoundtableError` 並印出允許清單：`provider` 接受大小寫變體並正規化為 `google`、`openai`、`anthropic`；`environment` 接受明確別名（如 `WSL2`／`WSL`→`wsl`、`Linux`→`linux`、`win`／`win32`→`windows`、`macOS`／`darwin`→`macos`、`Devcontainer`→`devcontainer`），正規化為 `wsl`、`linux`、`windows`、`macos`、`devcontainer`。其餘未知欄位可省略。

```sh
# A 在使用者確認任務卡後
roundtable start T001 --model gpt_5.4
roundtable handoff T001 --base master
# 填完 handoff.md
roundtable handoff T001

# 獨立的 B
roundtable start T001 --role reviewer --model gemini_2.5_pro
# 實際驗證並填表後
roundtable seal T001
```

只有 `start`、`takeover` 自動填入以下欄位。角色預設為實作者，審查者須加 `--role reviewer`。

- 省略 `--provider` 時，GPT 對應 `openai`，Gemini 對應 `google`，Claude 對應 `anthropic`。
- 省略 `--environment` 時依序偵測 devcontainer、macOS、Windows、WSL、Linux。容器優先於 WSL，未知平台省略欄位。
- 省略 `--agent` 時優先取與 `--session` 成對指定的 `--source`，否則由 `CODEX_THREAD_ID` 或 `ANTIGRAVITY_AGENT` 辨識工具。兩者皆有或皆無時須明確指定代理。Claude 使用者直接傳 `--agent claude-t001-i01`。空白 ID 會被拒絕。

同一位 A 返工或換模型時重新執行 `start`，沿用同角色原 ID。若偵測到不同工具，請確認身分後明確指定 ID 或用 `roundtable takeover T001 --model gemini_2.5_flash_high` 接手。接手按當輪編號，同角色撞號時指定未使用的 ID，例如 `--agent agy-t001-i01-2`。同一角色從已知代理換成另一位時也會記錄接手。多次接手在接手率分子只計一個任務。

`handoff`、`seal` 省略身分時沿用同輪同角色的紀錄，無紀錄時不補造身分。`usage add` 與 `usage import` 不偵測本機環境或代理，`usage add` 必須提供 `--agent`。

使用者接受最新一輪已封存成果時執行 `roundtable accept T001`，放棄則執行 `roundtable abandon T001`。兩者互斥。明確委託代辦才加 `--decision delegated`。accept 不驗證授權，也不合併程式碼。若舊流程又成功交接新輪，先前的結案事件仍留在歷史，新輪需重新決定。

## 接受與補勾

- 使用者執行 `roundtable accept T001` 即表示接受，不再詢問。CLI 核對最新封存文字、表格、當輪條件與是否已返工，再記錄一次 user_accepted，僅將使用者區未勾選的有效項目改成 `[x]`。既有勾選、代理欄、其他文字及換行保持原樣。空使用者區不必勾選。成功時 JSON 仍回傳事件陣列。
- 交接時依任務卡順序把 A 列分類存入每輪 state.json 的 kinds，與 conditions 一一對應。K 和 R 仍按既有編號產生。勾選與排版不參與條件比較。更改條件、順序、分類或既有行為會阻止不一致的接受。請核對原交接，若確須變更條件，先與使用者確認再交接新輪。
- 支援 UTF-8（含 BOM）、LF、CRLF，ATX 標題、單行清單項目（行首最多三個空格）、HTML 註解和反引號或波浪號圍欄。使用「驗收條件」及其下一層的「使用者驗收」「代理驗證」標題。外層可有括號附註。相似名稱、錯層或無分類的項目保守視為未知。這是任務模板的子集，請勿用表格、引用或多行清單表示條件。
- 舊輪沒有 kinds 時，只有現卡分區清楚且每條內容與順序、K 列及封存表均可核對才補勾。來源 current_card 表示無法證明舊交接時的分區，請特別核對預覽。舊輪跨區出現相同條件時無法消歧，拒絕操作。遇到未分類條件仍可明確記錄接受，會提示未補勾，拒絕自動修復。不需原程式碼 checkout。查詢、安裝與升級都不主動改卡。

### 已接受任務或中斷恢復

以下以 T001 代表要處理的任務。先查狀態，僅在已接受且確定要補勾時執行最後一行。

```sh
roundtable report T001
roundtable accept T001 --sync-checks --dry-run
roundtable accept T001 --sync-checks
```

預覽會列出要補勾的條件全文，正式同步只列實際補勾的編號與數量。再次執行時會顯示「無變動」。加上 `--json` 可取得原決策 accepted、分類來源 source 與本次變動 changes，沒有變動時 changes 為空。同步限當輪有效接受且未返工，沒有新事件，原時間、決策來源、耗時及封存紀錄不變。放棄、未封存、新輪或封存不符均不能借用舊決策。

寫入時在同一把鎖內先發布接受事件，再發布勾選結果。兩檔各用同目錄暫存檔寫入、flush、fsync 及替換。若中途停止，先查 report。已接受就核對後補勾，未記錄才重試原 accept。日誌損壞先從可信備份復原。命令異常結束可能留下空鎖目錄，處理方式見下方。舊 CLI 和外部編輯器未必遵守同一把鎖，操作期間請勿同時手動改檔。替換前會再比對內容，無法保證抵抗最後瞬間的外部改寫、突然斷電或保留特殊 ACL。

## 用量來源

本工具不啟動同步器、不連網、不呼叫模型。外部同步器可將已過濾的檔案放入 `~/.local/share/agent-usage/brain` 和 `~/.local/share/agent-usage/codex`，也可用 `--root DIR` 指定單一來源根目錄。請勿將原始對話交給通用匯入器。

```sh
roundtable usage sessions --source codex --json
roundtable usage sessions --source agy
roundtable usage import T001 --source codex --session THREAD_ID --round 1 --role implementer --agent dev-01 --first 1 --last 12 --dry-run
roundtable usage import T001 --source agy --session SESSION_ID --round 1 --role reviewer --agent review-02 --dry-run
```

掃描 Codex 時遇到無法辨識的檔案會在 stderr 警告並略過。選定檔案的用量解析失敗會拒絕整批。來源未提供模型時，可用 --model 補充，已有模型仍以來源為準。

核對預覽後移除 `--dry-run`。first、last 是精簡 JSONL 的實體行號，從 1 開始，含首尾。未指定時選整份。共享 session 僅選能核對的範圍，不能拆分的一筆不要按比例分攤。來源 ID 維持不變，禁止把相同用量再以不同來源名稱匯入。

專屬本輪單一角色、單一執行者的 session 可於 start 或 takeover 加上 `--source codex --session THREAD_ID` 或 `--source agy --session SESSION_ID`。該執行者首次完成交接或封存時，會嘗試匯入當時預設目錄中整份精簡檔的用量。自動匯入僅算觀測值。若同步延遲、代理中途被換掉、或檔案只在另一台機器可見，請在能同時看到任務與來源的環境明確匯入。對照來源確認完整後以相同歸屬與 metadata 加 `--complete` 重匯，補登確認，不會重算用量。完整性由操作者聲明。

- **Codex** 讀取 rollout-*.jsonl。取 session_meta.id 區分父子執行緒，缺少時才用 session_id。沿用最近 turn_context 模型。以執行緒與累計 total_tokens 識別事件，重複快照略過。只計 last_token_usage，交叉檢查與累計差額，缺計數器、重置或有斷層時拒絕該次匯入。保留 reasoning 欄位與包含旗標，採來源 total，不再加上快取或推理。子執行緒須分開選取。
- **agy** 讀取 SESSION/.system_generated/logs/transcript.jsonl 中 DONE 的 PLANNER_RESPONSE，以 session 與 step_index 識別。沿用本機 agy_show_cache 的口徑，input 為未快取輸入，另加 cache_read_tokens 及 output。CHECKPOINT 不另計。不同格式或版本請改用通用紀錄。

### 手動與外部工具

```sh
roundtable usage add T001 --source meter --record-id request123 --round 1 --agent dev-01 --role implementer --input-tokens 100 --cached-input-tokens 30 --output-tokens 15 --accounting inclusive --cost 0.01 --currency USD
roundtable usage import T001 records.jsonl --dry-run --json
```

通用檔每行一筆 UTF-8 JSON，必要欄位可由 CLI 補充。例為另一筆請求。

```json
{"task":"T001","round":1,"role":"implementer","agent":"dev-01","provider":"example","model":"model-x","environment":"WSL2","source":"meter","record_id":"request124","input_tokens":0,"cached_input_tokens":null,"output_tokens":12,"reasoning_tokens":null,"accounting":"unknown","cost":null}
```

必要欄位為 source、record_id、agent、round、role。若提供 task 須符合目標。可加 session、timestamp、cache_write_input_tokens、total_tokens、currency、complete。計數為非負整數。未提供或 null 表示未知，0 表示已量到零。費用需原始來源提供金額及幣別，以 Decimal 計算，JSON 金額用字串。沒有估價或換匯。

總量優先採可核對的 total_tokens。無總量時，inclusive 表示 input 已含快取讀寫，exclusive 表示 input 不含快取，須另加 cached_input_tokens 與獨立列出的 cache_write_input_tokens。exclusive 未列寫入欄代表此口徑沒有獨立寫入項，寫入量未知須明列 null，此時總量未知。兩者均要求 output 已含推理且沒有其他應加項。unknown 與 reported 缺總量時維持未知。不同 tokenizer 的 token 數只代表來源計量，不代表等量工作。

## 報表與統計定義

```sh
roundtable report T001 --json
roundtable stats --from 2026-01-01 --to 2026-12-31 --group-by model
roundtable stats --group-by environment --json
```

終端報表先列任務狀態與各輪審查結果，統計先列完成率與首審通過率。互動式終端會用顏色標示重點，設定 `NO_COLOR`、輸出到管線或檔案、使用 `TERM=dumb` 或加上 `--json` 都不加色碼。自動化請用 `--json` 保留欄位名稱、原始數值與完整時間。

依 UTC 建立日期篩選，含首尾。可按 agent、model、role、environment、provider、category 分組。category 取 task_type。每個參與群組內每個任務只計一次，群組不可相加。結果是參與任務的表現，不能據此認定責任歸屬。用量按記錄所屬群組拆分。缺身分保留未知組。

`report` 預設顯示任務總覽。觀測用量按角色合計，另列確認完整的筆數。不同代理可能使用同一模型，畫面會另外提醒，代理獨立性仍按代理身分判定。`--events` 依事件時間排序，`--usage` 展開用量分組，`--verbose` 同時列出驗收矩陣、事件、用量和原始警告。`report --json` 列出事件、既有輪次、原始用量和 usage_breakdown。各欄的 _known 是有數字的紀錄數，部分和不等於完整總量。stats 每個指標包含 numerator、sample（分母）、eligible（候選）、missing、value。無分母時用 unavailable 或 JSON null。

| 指標 | 分子 / 分母 |
|---|---|
| completion_rate | 明確接受數 / 接受與放棄數，未結案另列 unresolved |
| first_pass_rate | 首輪通過數 / 首輪封存且可判定通過或失敗數 |
| rework_per_task | 觀測到的返工輪數總和 / 有建立紀錄的結案任務數。第二輪起按返工開始或完成交接的輪號去重 |
| takeover_rate | 曾接手的任務數 / 有建立事件、代理資料且各交接輪角色可確認的結案任務數 |
| tokens_per_accepted | 完整可計量 token 總和 / 符合用量條件的接受任務數 |
| cost_per_accepted | 每幣別完整費用總和 / 該幣別可計量的接受任務數。單一任務混幣別時不納入均值 |
| elapsed_seconds | 從建立至結案的秒數總和 / 有合法時間的結案數，接受與放棄分開，含等待時間 |

封存只表示交件。report 的 events 保留當時觀測，rounds.review 與 stats 從當輪封存表格及快照衍生，不從後來的卡片或接受事件改判。

- FIX、BLOCKER 或任一「沒做到」優先判 failed，包含使用者列。
- review_basis 為 snapshot 時，只有明確屬於使用者的「無法確認」可留待人驗。其餘列須全部「做到」或前輪 R 列合法「不用修」，且至少一列有明確結果才算 passed。缺列、錯配或必要項無法確認則為 inconclusive。
- review_basis 為 legacy 時沒有可靠分類快照，任何「無法確認」仍保守計為不確定。報表標示限制，不回寫過去事件。補勾不會把舊輪升級成新版快照。首審只計第一輪，可判定的首輪才進入分母。
- 使用者接受是另一事件，失敗後接受仍按接受計入完成率。最新一輪實作與審查的已登記代理集合互斥，才計入 independently_accepted。這是自報身分，無法驗證真實獨立性。用量均值另要求有建立事件、各輪角色可識別、所選群組的輪次與代理角色有對應用量、全部聲明完整且該指標數值齊全。

## 儲存與故障

主 checkout 的任務資料夾以 events.jsonl、usage.jsonl 追加版本 1 紀錄，含 task、id、at（UTC）。新版交接只增加可選分類欄位，指紋規則不變。透過 ai/.telemetry.lock 目錄序列化同一 repo 的寫入。若異常退出留下鎖，先確認無其他寫入程序再移除空鎖目錄。相同 source + record_id 在同 repo 現行任務中只可歸屬一次，內容矛盾拒絕整批。跨 repo 或另取 ID 無法去重。

遙測與交接非同一交易。既有命令成功後若寫入失敗會警告，依 state 仍可看到輪次與封存。損壞的日誌會報錯，跨任務查詢警告並略過該卡。檔案留在本機，請自行保護及備份，無防惡意竄改保證。

在 tools/roundtable 執行 `uv run python -m unittest tests.test_telemetry` 可在暫存 Git repo 重現各情境。完整回歸見 README。沒有常駐服務、MCP、hook 或 Claude 專用匯入器。

### 模型別名與匯入核對

`stats --group-by model` 預設依原名分組，等同 `--raw-models`。`--aliases` 現支援 `--group-by model`、`provider` 與 `environment`（其他分組或未指定 `--group-by` 會報錯）：
- `model`：共用單一模型對照表，將顯示名稱與別名（如 `gpt-5.4` → `gpt_5.4`、`Gemini 2.5 Pro`／`gemini-2.5-pro` → `gemini_2.5_pro`、`Gemini 2.5 Pro (High)`／`gemini-2.5-pro-high` → `gemini_2.5_pro_high`、`Gemini 2.5 Flash`／`gemini-2.5-flash` → `gemini_2.5_flash`、`Gemini 2.5 Flash (High)`／`gemini-2.5-flash-high` → `gemini_2.5_flash_high`、`Claude Sonnet 4`／`claude-sonnet-4` → `claude_sonnet_4`）歸入各自 canonical 名稱。
- `provider`：折疊 canonical provider 大小寫變體（如 `Google`→`google`、`OpenAI`→`openai`、`Anthropic`→`anthropic`），無法判定的工具名稱（如 `antigravity`）維持原樣。
- `environment`：合併寫入別名（如 `WSL`／`WSL2`→`wsl`、`Linux`→`linux`），無法判定 OS 的工具名稱（如 `antigravity`、`codex`）維持原樣。

JSON 的 `originals` 保留各組原名。合併只在查詢期間生效，同組的同一任務只計一次，跨組可重複計入；歷史 `events.jsonl` 不會改寫。`unresolved_tasks` 只列出符合日期篩選且成功讀取的未結案任務。

`usage import --dry-run` 表格只合計新增紀錄。補確認是重複中的一部分，不會重算用量。已知筆數少於總筆數時，畫面標示部分合計。全部缺值時顯示未知，已知為零時顯示 0。加 `--records` 可逐筆核對。JSON 的 `details` 依輸入順序列出各筆和動作，`records` 維持預覽時只含新增紀錄、寫入後為空陣列的行為。
