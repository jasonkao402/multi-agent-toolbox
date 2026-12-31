"""Resolve imported provenance, local source labels and path heuristics in priority order."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vibe_token import exporter


_COLLISION_ENV_PREFIX = {
    "win": "Win Host",
    "wsl": "WSL",
    "dev_claude": "Devcontainer",
    "dev_agy": "Devcontainer",
    "dev_codex": "Devcontainer",
    "dev_dsh": "Devcontainer",
}


def _build_remote_map(prov_data: dict[str, Any]) -> tuple[dict[str, str], list[dict[str, str]]]:
    remote_map: dict[str, str] = {}
    sources_info: list[dict[str, str]] = []
    sources = prov_data.get("sources")
    if not isinstance(sources, dict):
        return remote_map, sources_info
    for label, rec in sorted(sources.items()):
        if not isinstance(rec, dict):
            continue
        files_map = rec.get("files") or {}
        if isinstance(files_map, dict):
            for key in files_map:
                remote_map[str(key)] = f"Remote:{label}"
        sources_info.append(
            {
                "label": str(label),
                "last_import_at": str(rec.get("last_import_at") or "unknown"),
                "files": str(len(files_map)) if isinstance(files_map, dict) else "0",
            }
        )
    return remote_map, sources_info


def _is_collision_claude_or_agy(rel: Path) -> bool:
    return bool(rel.parts) and "__" in rel.parts[0]


def _is_collision_codex(rel: Path) -> bool:
    if len(rel.parts) < 3 or rel.parts[0] not in exporter.CODEX_SUBDIRS:
        return False
    if rel.parts[0] == "sessions" and rel.parts[1].isdigit() and len(rel.parts[1]) == 4:
        return False
    return True


def _heuristic_claude_env(proj: str) -> str:
    if "__" in proj:
        prefix, rest = proj.split("__", 1)
        if prefix in _COLLISION_ENV_PREFIX:
            return _COLLISION_ENV_PREFIX[prefix]
        proj = rest
    if proj.lower().startswith("c--"):
        return "Win Host"
    if proj.startswith("-workspaces-"):
        return "Devcontainer"
    return "WSL"


def _heuristic_agy_env(conv_id: str) -> str:
    if "__" in conv_id:
        prefix = conv_id.split("__", 1)[0]
        if prefix in _COLLISION_ENV_PREFIX:
            return _COLLISION_ENV_PREFIX[prefix]
    return "Unknown/Archived"


def _heuristic_codex_env(cwd: str, rel: Path) -> str:
    if _is_collision_codex(rel):
        prefix = rel.parts[1]
        if prefix in _COLLISION_ENV_PREFIX:
            return _COLLISION_ENV_PREFIX[prefix]
    if not cwd:
        return "Unknown"
    if cwd.startswith("/workspaces/"):
        return "Devcontainer"
    if (len(cwd) >= 2 and cwd[1] == ":") or cwd.lower().startswith("c:\\"):
        return "Win Host"
    return "WSL"


def _heuristic_dsh_env(cwd: str, rel: Path) -> str:
    if rel.parts and "__" in rel.parts[0]:
        prefix = rel.parts[0].split("__", 1)[0]
        if prefix in _COLLISION_ENV_PREFIX:
            return _COLLISION_ENV_PREFIX[prefix]
    if not cwd:
        return "Unknown"
    if cwd.startswith("/workspaces/"):
        return "Devcontainer"
    if (len(cwd) >= 2 and cwd[1] == ":") or cwd.lower().startswith("c:\\"):
        return "Win Host"
    return "WSL"


def _resolve_env(rel_key: str, remote_map: dict[str, str], source_map: dict[str, str], fallback: str) -> str:
    if rel_key in remote_map:
        return remote_map[rel_key]
    if rel_key in source_map:
        return source_map[rel_key]
    return fallback
