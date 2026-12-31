# 安裝、Dev Container 與舊版升級

> 回到索引：[ai-roundtable README](../README.md)

## 安裝

工具和 skill 都在 `ai-dotfiles`：程式在 `tools/roundtable/`；skill 有兩個，`task-handoff` 是交接審查，`roundtable` 是匿名評審。在 dotfiles 資料夾執行：

```bash
./link_wsl.sh                          # Windows：.\link_win.ps1
uv tool install -e ./tools/roundtable  # Windows：.\tools\roundtable
uv tool update-shell                   # 第一次安裝後，重開終端機
```

之後 `git pull` 就會同時更新程式和 skill；相依套件有變動時才需要重跑安裝指令。匿名評審另外需要安裝並登入 `agy`。

## Dev Container 掛載

在 dev container 裡使用時，`devcontainer.json` 要掛載 dotfiles 和設定檔，並安裝工具、連結 skill：

```jsonc
"mounts": [
  "source=${localEnv:HOME}/ai-dotfiles,target=/workspaces/ai-dotfiles,type=bind",
  "source=${localEnv:HOME}/.config/roundtable,target=/home/vscode/.config/roundtable,type=bind"
],
"postCreateCommand": "uv tool install -e /workspaces/ai-dotfiles/tools/roundtable && mkdir -p ~/.claude/skills ~/.gemini/config/skills ~/.codex/skills && ln -sfn /workspaces/ai-dotfiles/skills/roundtable /workspaces/ai-dotfiles/skills/task-handoff ~/.claude/skills/ && ln -sfn /workspaces/ai-dotfiles/skills/roundtable /workspaces/ai-dotfiles/skills/task-handoff ~/.gemini/config/skills/ && ln -sfn /workspaces/ai-dotfiles/skills/roundtable /workspaces/ai-dotfiles/skills/task-handoff ~/.codex/skills/"
```

## 測試

```bash
uv run python -m unittest discover -s tests -t .
```

## 從舊版升級

- 每個 repo 的 `ai/roundtable.toml` 移到 `.roundtable.toml`，內容不變。
- `init`、`import`、`progress`、舊版 `usage` 指令和發到 Discord 的功能已移除。`init` 不需要替代品，任務卡改用 `roundtable new` 開。
- 設定檔的 `[discord]` 可以刪掉。舊的 `ai/reviews/` 和 `~/.config/roundtable/usage.db` 不會再用到，也不會被刪除。
