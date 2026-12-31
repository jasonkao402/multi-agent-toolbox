# Working in ai-dotfiles

- **Global rules composition**: Global agent instructions are assembled from `<tool>/PERSONA.md` + `shared/GLOBAL_RULES.md` via `link_wsl.sh` / `link_win.ps1`; re-run the link script after editing them.
- **Tests**: Run `uv run python -m unittest discover -s tests -t .` inside `tools/roundtable` when modifying roundtable.