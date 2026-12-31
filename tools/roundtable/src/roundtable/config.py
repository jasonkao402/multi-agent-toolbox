"""User config (keys: never in a repo) and per-repo config (.roundtable.toml: what may be sent)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONTEXT_CHARS = 120_000
REPO_CONFIG = ".roundtable.toml"
OLD_REPO_CONFIG = "ai/roundtable.toml"
REVIEWER_NAME = re.compile(r"[A-Za-z0-9_-]+")
DEFAULT_REVIEWER = "agy"
BASELINE = "opus"  # the author name of the baseline list


class RoundtableError(Exception):
    """Expected failure: shown to the user without a traceback."""


def user_config_path() -> Path:
    return Path(os.environ.get("ROUNDTABLE_CONFIG") or Path.home() / ".config/roundtable/config.toml")


def _load(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))  # Windows editors may add a BOM
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        msg = f"{path} 不是合法的 TOML：{e}"
        raise RoundtableError(msg) from None


def load_user_config() -> dict[str, Any]:
    path = user_config_path()
    if not path.exists() and not os.environ.get("ROUNDTABLE_CONFIG"):
        return {}  # the defaults need no keys
    if not path.exists():
        msg = f"找不到設定檔 {path}"
        raise RoundtableError(msg)
    return _load(path)


@dataclass(frozen=True)
class Reviewer:
    name: str
    url: str
    model: str
    key: str = field(repr=False)
    extra_body: dict[str, Any] = field(default_factory=dict)


def load_reviewer(config: dict[str, Any], name: str) -> Reviewer:
    """One [api_token.<name>] section, same fields as PyDiscordBot's config.toml."""
    section = config.get("api_token", {}).get(name)
    if not isinstance(section, dict):
        msg = f"缺少 [api_token.{name}]"
        raise RoundtableError(msg)
    keys = [k for k in section.get("keys", []) if k]
    # an empty url would make the OpenAI SDK send this key to api.openai.com
    missing = [label for label, value in (("url", section.get("url")), ("model", section.get("model")),
                                          ("keys", keys)) if not value]
    if missing:
        msg = f"[api_token.{name}] 缺少 {', '.join(missing)}"
        raise RoundtableError(msg)
    return Reviewer(name, section["url"], section["model"], keys[0], dict(section.get("extra_body") or {}))


def reviewer_names(config: dict[str, Any]) -> list[str]:
    names = list(dict.fromkeys(config.get("review", {}).get("reviewers", []))) or [DEFAULT_REVIEWER]
    for name in names:
        if not REVIEWER_NAME.fullmatch(name):  # becomes part of a file name
            msg = f"reviewer 名稱只能用英數、- 和 _：{name!r}"
            raise RoundtableError(msg)
        if name == BASELINE:
            msg = f"reviewer 不能叫 {BASELINE}，這個名稱保留給基準清單"
            raise RoundtableError(msg)
    return names


@dataclass(frozen=True)
class RepoConfig:
    send_code: bool = False
    max_context_chars: int = DEFAULT_CONTEXT_CHARS


def load_repo_config(repo: Path) -> RepoConfig:
    path = repo / REPO_CONFIG
    if not path.exists():
        if (repo / OLD_REPO_CONFIG).exists():
            msg = f"設定檔換位置了：請把 {OLD_REPO_CONFIG} 移到 {REPO_CONFIG}（內容不用改）"
            raise RoundtableError(msg)
        return RepoConfig()
    data = _load(path)
    return RepoConfig(
        send_code=data.get("send_code") is True,  # opt-in: anything but a literal true sends no code
        max_context_chars=int(data.get("max_context_chars", DEFAULT_CONTEXT_CHARS)),
    )
