"""Single source of truth for allowed telemetry models, providers, environments, and canonical names."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from roundtable.config import RoundtableError

CANONICAL_MODELS: tuple[str, ...] = (
    "gpt_5.4",
    "gemini_2.5_pro",
    "gemini_2.5_pro_high",
    "gemini_2.5_flash",
    "gemini_2.5_flash_high",
    "claude_sonnet_4",
)

WRITE_MODEL_ALIASES: dict[str, str] = {
    "gpt-5.4": "gpt_5.4",
    "gpt_5.4": "gpt_5.4",
    "gemini-2.5-pro": "gemini_2.5_pro",
    "Gemini 2.5 Pro": "gemini_2.5_pro",
    "gemini_2.5_pro": "gemini_2.5_pro",
    "gemini-2.5-pro-high": "gemini_2.5_pro_high",
    "Gemini 2.5 Pro (High)": "gemini_2.5_pro_high",
    "gemini_2.5_pro_high": "gemini_2.5_pro_high",
    "gemini-2.5-flash": "gemini_2.5_flash",
    "Gemini 2.5 Flash": "gemini_2.5_flash",
    "gemini_2.5_flash": "gemini_2.5_flash",
    "gemini-2.5-flash-high": "gemini_2.5_flash_high",
    "Gemini 2.5 Flash (High)": "gemini_2.5_flash_high",
    "gemini_2.5_flash_high": "gemini_2.5_flash_high",
    "claude-sonnet-4": "claude_sonnet_4",
    "Claude Sonnet 4": "claude_sonnet_4",
    "claude_sonnet_4": "claude_sonnet_4",
}

LEGACY_MODEL_ALIASES: dict[str, str] = {}

MODEL_ALIASES: dict[str, str] = {**WRITE_MODEL_ALIASES, **LEGACY_MODEL_ALIASES}


def allowed_models_hint() -> str:
    return "Choose one of the allowed canonical model names: " + ", ".join(CANONICAL_MODELS)


def normalize_model_text(name: str) -> str:
    return name.lower().replace(" ", "_").replace("-", "_")


def canonicalize_model(raw: str | None) -> str:
    """Strictly validate a write-time model input against WRITE_MODEL_ALIASES and normalize it."""
    if not isinstance(raw, str) or not raw.strip():
        raise RoundtableError(f"Missing or empty --model. {allowed_models_hint()}")
    if raw not in WRITE_MODEL_ALIASES:
        raise RoundtableError(f"Invalid --model {raw!r}. {allowed_models_hint()}")
    return normalize_model_text(WRITE_MODEL_ALIASES[raw])


def alias_model(name: str) -> str:
    """Map legacy or canonical model names to canonical names at query time."""
    return MODEL_ALIASES.get(name, name)


CANONICAL_PROVIDERS: tuple[str, ...] = ("google", "openai", "anthropic")

CANONICAL_ENVIRONMENTS: tuple[str, ...] = (
    "wsl",
    "linux",
    "windows",
    "macos",
    "devcontainer",
)

WRITE_ENVIRONMENT_ALIASES: dict[str, str] = {
    "wsl": "wsl",
    "WSL": "wsl",
    "wsl2": "wsl",
    "WSL2": "wsl",
    "linux": "linux",
    "Linux": "linux",
    "windows": "windows",
    "Windows": "windows",
    "win": "windows",
    "win32": "windows",
    "macos": "macos",
    "macOS": "macos",
    "darwin": "macos",
    "devcontainer": "devcontainer",
    "Devcontainer": "devcontainer",
}

LEGACY_ENVIRONMENT_ALIASES: dict[str, str] = {}

ENVIRONMENT_ALIASES: dict[str, str] = {**WRITE_ENVIRONMENT_ALIASES, **LEGACY_ENVIRONMENT_ALIASES}


def allowed_providers_hint() -> str:
    return "Choose one of the allowed canonical provider names: " + ", ".join(CANONICAL_PROVIDERS)


def canonicalize_provider(raw: str | None) -> str | None:
    """Validate an optional write-time provider input and normalize case variants to canonical form."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise RoundtableError(f"Invalid --provider {raw!r}. {allowed_providers_hint()}")
    if not raw.strip():
        raise RoundtableError(f"Empty --provider. {allowed_providers_hint()}")
    lowered = raw.lower()
    if lowered not in CANONICAL_PROVIDERS:
        raise RoundtableError(f"Invalid --provider {raw!r}. {allowed_providers_hint()}")
    return lowered


def alias_provider(name: str) -> str:
    """Fold case variants of canonical provider names at query time; leave unknown values untouched."""
    lowered = name.lower()
    return lowered if lowered in CANONICAL_PROVIDERS else name


def allowed_environments_hint() -> str:
    return "Choose one of the allowed canonical environment names: " + ", ".join(CANONICAL_ENVIRONMENTS)


def canonicalize_environment(raw: str | None) -> str | None:
    """Validate an optional write-time environment input against WRITE_ENVIRONMENT_ALIASES and normalize it."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise RoundtableError(f"Invalid --environment {raw!r}. {allowed_environments_hint()}")
    if not raw.strip():
        raise RoundtableError(f"Empty --environment. {allowed_environments_hint()}")
    if raw not in WRITE_ENVIRONMENT_ALIASES:
        raise RoundtableError(f"Invalid --environment {raw!r}. {allowed_environments_hint()}")
    return WRITE_ENVIRONMENT_ALIASES[raw]


def alias_environment(name: str) -> str:
    """Map legacy or canonical environment aliases to canonical names at query time; leave unknown values untouched."""
    return ENVIRONMENT_ALIASES.get(name, name)


MODEL_PROVIDERS: dict[str, str] = {
    "gpt_5.4": "openai",
    "gemini_2.5_pro": "google",
    "gemini_2.5_pro_high": "google",
    "gemini_2.5_flash": "google",
    "gemini_2.5_flash_high": "google",
    "claude_sonnet_4": "anthropic",
}

KNOWN_AGENT_PREFIXES = ("agy", "codex", "claude")


def derive_provider(model: str) -> str:
    """Look up an already canonicalized model."""
    return MODEL_PROVIDERS[model]


def detect_environment(
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    *,
    dockerenv: Path = Path("/.dockerenv"),
    osrelease: Path = Path("/proc/sys/kernel/osrelease"),
) -> str | None:
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if dockerenv.exists() or any(env.get(k, "").strip() for k in ("REMOTE_CONTAINERS", "DEVCONTAINER", "CODESPACES")):
        return "devcontainer"
    if platform == "darwin":
        return "macos"
    if platform in ("cygwin", "msys") or platform.startswith("win"):
        return "windows"
    if platform.startswith("linux"):
        if any(env.get(k, "").strip() for k in ("WSL_DISTRO_NAME", "WSL_INTEROP")):
            return "wsl"
        try:
            release = osrelease.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            return "linux"
        return "wsl" if "microsoft" in release or "wsl" in release else "linux"
    return None


def detect_agent_prefix(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    markers = {"agy": "ANTIGRAVITY_AGENT", "codex": "CODEX_THREAD_ID"}
    matches = [tool for tool, key in markers.items() if env.get(key, "").strip()]
    if len(matches) != 1:
        reason = "偵測到多種代理工具" if matches else "無法辨識代理工具"
        raise RoundtableError(f"{reason}，請明確指定 --agent")
    return matches[0]
