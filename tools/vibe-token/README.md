# vibe-token

Sanitized multi-machine AI agent usage sync, transfer, and reporting CLI for Linux and WSL2.
Supports **Claude Code**, **Antigravity (IDE/CLI)**, **OpenAI Codex**, and **DeepSeek Harness (`dsh`)**.

Only allow-listed usage metadata and token metrics are retained; prompts, replies, thinking text, tool arguments/outputs, titles, and auth/config files are dropped before writing or leaving the source machine.

## Installation

```bash
uv tool install ./tools/vibe-token
```

For local development:

```bash
cd tools/vibe-token
uv run python -m unittest discover -s tests -t .
```

## Configuration

`vibe-token` works with zero config using system local timezone and default XDG-style paths.
To customize paths, timezone, Windows host scanning (WSL2), or Docker volume names:

```bash
mkdir -p ~/.config/vibe-token
cp tools/vibe-token/config.example.toml ~/.config/vibe-token/config.toml
```

Override config location with `VIBE_TOKEN_CONFIG`. Individual values can also be overridden with environment variables:

- `VIBE_TOKEN_TZ` (e.g. `UTC`, `Asia/Taipei`, `+08:00`)
- `VIBE_TOKEN_WIN_HOME` (or `WIN_HOME`; skipped cleanly if unset or missing)
- `VIBE_TOKEN_DSH_HOME` (or `DSH_HOME`; defaults to `~/.dsh`)
- `VIBE_TOKEN_DATA_DIR`
- `CLAUDE_DST`, `AGY_DST`, `CODEX_DST`, `DSH_DST`
- `SYNC_LOCK_FILE`, `AGENT_USAGE_PROVENANCE`, `VIBE_TOKEN_SOURCE_MAP`
- `VIBE_TOKEN_CLAUDE_VOLUME`, `VIBE_TOKEN_AGY_VOLUME`, `VIBE_TOKEN_CODEX_VOLUME`, `VIBE_TOKEN_DSH_VOLUME`

## Subcommands

### `vibe-token sync`

One-way local sync from optional Docker volumes, WSL/Linux `$HOME`, and optional `win_home` into destination directories (compatible with `growthjack.claude-code-usage-2.6.3`). Records `<provider>/<rel>` environment labels in `<data_dir>/source_map.json`.

```bash
vibe-token sync
vibe-token sync --dry-run
```

### `vibe-token export`

Produces a sanitized PAX tar.gz bundle (`schema_version = 2`, `manifest.json` first).
`src/vibe_token/exporter.py` is intentionally single-file, stdlib-only, and Python 3.8+ compatible so it can also run standalone on remote hosts.

```bash
vibe-token export --label work-linux -o usage-work-linux.tar.gz
vibe-token export --since 2026-12-01 --only claude,codex,dsh --include-docker
```

For DeepSeek Harness (`dsh`), `vibe-token` scans `<dsh_home>/sessions/<project>/<session>/session[.vN].jsonl[.zstd]`, automatically selects the highest format generation per session, decompresses concatenated Zstandard frames (via Python 3.14+ `compression.zstd`, `zstandard`, `zstd`, or Node 24+ `node:zlib`, with torn-tail tolerance), strips all conversation/tool payloads, and writes plain sanitized `.jsonl`. Forked (`isSeeded`) sessions skip inherited prefix usage before `session/end-seed` to avoid double-counting.

### `vibe-token import`

Merges a bundle into local destinations with re-sanitization, nanosecond mtime + SHA-256 deduplication, collision isolation (`<label>__` / `<subdir>/<label>/`), atomic writes, and shared `flock`.

```bash
vibe-token import usage-work-linux.tar.gz
vibe-token import usage-work-linux.tar.gz --dry-run
```

### `vibe-token pull`

Streams `exporter.py` over SSH via `zlib` + `base64` directly into remote `python3` memory (zero remote install, zero remote temp files, compatible with `sh`/`bash`/`zsh`/`fish`) and imports the stream locally.

```bash
vibe-token pull user@remote-host --label remote-pc
vibe-token pull user@remote-host --batch --connect-timeout 10 --ssh-bin ssh.exe
```

### `vibe-token report`

Offline terminal report (`stdlib + rich`) with zero LLM API calls and zero `docker` invocations.
Environment labels resolve in order: `imported_sources.json` -> `source_map.json` -> path heuristic.

```bash
vibe-token report
vibe-token report --days 14 --tz Asia/Taipei
vibe-token report --since 2026-12-01 --csv usage.csv --no-color
```

Includes:
- Total usage overview and token breakdown (`uncached_input`, `cache_write`, `cache_read`, `output`, `reasoning_output`, `cache_hit_pct`)
- Weekly (Mon–Sun) breakdown and current-week vs previous-week delta
- Daily, Provider, Environment, Model, Effort, and Top Projects tables
- Latest Codex `rate_limits` (5h / 7d used % and reset countdown)
- Health summary (provenance `last_import_at`, excluded Codex aggregate-only legacy files with zero breakdown and aggregate `total_tokens`, empty sessions, duplicate entries, collision-renamed files)
- Optional UTF-8 BOM CSV export with 15 columns:
  `date,week,provider,environment,project,model,effort,turns_or_steps,uncached_input_tokens,cache_write_tokens,cache_read_tokens,output_tokens,reasoning_output_tokens,total_tokens,cache_hit_pct`

## Systemd User Timer Templates

Example unit files are provided in `systemd/`:

```bash
mkdir -p ~/.config/systemd/user
cp tools/vibe-token/systemd/sync-agent-usage.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now sync-agent-usage.timer
```
