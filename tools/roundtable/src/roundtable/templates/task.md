---
id: {id}
title: {title}
task_type: feature          # feature / bugfix / refactor / chore
status: todo                # todo / doing / blocked / review / done
assignee:                   # codex / claude-code / antigravity
worktree: .worktrees/{id}
branch: task/{id}
---

# {id} {title}

## 目標
<!-- 一兩句話：做完之後，使用者會看到什麼不同。 -->

## 範圍
<!--
實作者：開始前請讀取 task-handoff skill。
既有任務卡直接接續，不要重新 new。
開工執行 roundtable start。
實作完成後 commit、handoff，提供給 B 的提示詞。
-->
- 可以改：
- 不要碰：

## 驗收條件
<!-- 一條一個行為，寫成「輸入或操作 → 預期結果」，不讀程式碼也能判斷對錯。 -->

### 使用者驗收
<!-- 最多 5 條，只放使用者才能判斷的：UI/UX 手感，以及猜錯代價大的行為（權限、刪除資料、對外傳送、花錢）。
開工前確認條件。封存後由使用者執行 roundtable accept {id}，工具只補勾這一節，代理不要手動勾選。
要特定狀態才能測的（功能關閉、空資料、大量資料、出錯），A 要做一鍵或一行指令的切換，只放在測試環境。 -->
- [ ]

### 代理驗證
<!-- 對錯明確、能用測試或腳本驗的：不合格輸入、空資料、上限、順序、同時執行、版面寬度。不用打勾。 -->
- [ ]

## 不能壞的既有行為
<!-- 沒有就留空。 -->
- 

# 卡關 / 問題
（assignee在這裡記錄，尚存問題就把 status 改成 blocked）
1. 