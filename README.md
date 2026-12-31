# multi-agent-toolbox

Cross-tool AI coding agent rules, reusable skills, and local workflow CLIs for **Claude Code**, **OpenAI Codex CLI**, and **Antigravity (Gemini)**.

## Repository Layout

| Path | Description |
| --- | --- |
| `shared/GLOBAL_RULES.md` | Shared global working rules composed into every agent's instruction file. |
| `claude/`, `codex/`, `gemini/` | Per-tool `PERSONA.md` templates and tool-specific skills/folders. |
| `skills/` | Cross-tool agent skills (`task-handoff`, `roundtable`, `docs-index`, etc.). |
| `tools/roundtable/` | Human-in-the-loop multi-agent handoff, independent review, sealing, acceptance, and optional red-team review CLI (`roundtable`). |
| `tools/vibe-token/` | Sanitized multi-machine AI agent usage sync, SSH transfer, and offline terminal reporting CLI (`vibe-token`). |
| `link_wsl.sh`, `link_win.ps1` | Compose `<tool>/PERSONA.md` + `shared/GLOBAL_RULES.md` into `.generated/` and symlink instructions and skills into local tool directories. |

## Quick Start

1. **Link rules and skills**
   - Linux / WSL2:
     ```bash
     ./link_wsl.sh
     ```
   - Windows (PowerShell, Developer Mode or Administrator):
     ```powershell
     .\link_win.ps1
     ```
2. **Install optional CLI tools**
   ```bash
   uv tool install -e ./tools/roundtable
   uv tool install -e ./tools/vibe-token
   ```
   See each tool's README for full usage and configuration:
   - [tools/roundtable/README.md](tools/roundtable/README.md)
   - [tools/vibe-token/README.md](tools/vibe-token/README.md)

## Running Tests

```bash
(cd tools/roundtable && uv run python -m unittest discover -s tests -t .)
(cd tools/vibe-token && uv run python -m unittest discover -s tests -t .)
```

## License

[MIT](LICENSE)
