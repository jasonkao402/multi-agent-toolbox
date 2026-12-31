#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GENERATED_DIR="$REPO_DIR/.generated"
SHARED_RULES="$REPO_DIR/shared/GLOBAL_RULES.md"

trim_trailing_blank_lines() {
  sed -e 's/\r$//' "$1" | awk '
    { buf = buf $0 "\n" }
    /[^[:space:]]/ { out = out buf; buf = "" }
    END { printf "%s", out }
  '
}

compose_rules() {
  local persona="$1"
  local shared="$2"
  local out="$3"
  if [ ! -f "$persona" ]; then
    echo "ERROR: missing persona file: $persona" >&2
    return 1
  fi
  if [ ! -f "$shared" ]; then
    echo "ERROR: missing shared rules file: $shared" >&2
    return 1
  fi
  mkdir -p "$(dirname "$out")"
  local tmp="${out}.tmp.$$"
  if {
    trim_trailing_blank_lines "$persona"
    printf '\n'
    trim_trailing_blank_lines "$shared"
  } > "$tmp"; then
    mv -f "$tmp" "$out"
    echo "Composed $out"
  else
    rm -f "$tmp"
    return 1
  fi
}

link_item() {
  local src="$1"
  local dst="$2"
  mkdir -p "$(dirname "$dst")"
  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    mv "$dst" "${dst}.bak"
  fi
  ln -sfn "$src" "$dst"
  echo "Linked $dst -> $src"
}

link_skills() {
  local src_dir="$1"
  local dst_dir="$2"
  # Replace legacy whole-directory symlink so per-skill links don't land inside the repo.
  if [ -L "$dst_dir" ]; then
    rm "$dst_dir"
  fi
  mkdir -p "$dst_dir"
  for skill in "$src_dir"/*; do
    [ -d "$skill" ] || continue
    link_item "$skill" "$dst_dir/$(basename "$skill")"
  done
}

# Claude Code
compose_rules "$REPO_DIR/claude/PERSONA.md" "$SHARED_RULES" "$GENERATED_DIR/CLAUDE.md"
link_item "$GENERATED_DIR/CLAUDE.md" "$HOME/.claude/CLAUDE.md"
link_item "$REPO_DIR/claude/commands" "$HOME/.claude/commands"
link_item "$REPO_DIR/claude/agents"   "$HOME/.claude/agents"

# Antigravity
compose_rules "$REPO_DIR/gemini/PERSONA.md" "$SHARED_RULES" "$GENERATED_DIR/GEMINI.md"
link_item "$GENERATED_DIR/GEMINI.md" "$HOME/.gemini/GEMINI.md"

# Codex CLI
compose_rules "$REPO_DIR/codex/PERSONA.md" "$SHARED_RULES" "$GENERATED_DIR/AGENTS.md"
link_item "$GENERATED_DIR/AGENTS.md" "$HOME/.codex/AGENTS.md"

# Shared skills (per-skill symlinks avoid pulling tool-managed files across tools)
link_skills "$REPO_DIR/skills" "$HOME/.claude/skills"
link_skills "$REPO_DIR/skills" "$HOME/.gemini/config/skills"
link_skills "$REPO_DIR/skills" "$HOME/.codex/skills"

# Tool-specific skills
link_skills "$REPO_DIR/gemini/skills" "$HOME/.gemini/config/skills"
