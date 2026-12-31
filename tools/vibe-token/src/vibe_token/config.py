"""Configuration loader (~/.config/vibe-token/config.toml + env var overrides)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from vibe_token import exporter

_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


class VibeTokenError(Exception):
    """Expected user-facing failure reported cleanly without a traceback."""


def config_path() -> Path:
    override = os.environ.get("VIBE_TOKEN_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "vibe-token" / "config.toml"


def parse_tz(spec: str | None) -> tzinfo:
    """Parse an offset ('+08:00', '-0500', 'UTC', 'Z') or IANA name; None -> system local tz."""
    if spec is None or not str(spec).strip():
        local = datetime.now().astimezone().tzinfo
        return local or timezone.utc
    text = str(spec).strip()
    if text.upper() in ("UTC", "Z"):
        return timezone.utc
    m = _OFFSET_RE.fullmatch(text)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours = int(m.group(2))
        minutes = int(m.group(3))
        if hours > 23 or minutes > 59:
            raise VibeTokenError(f"Invalid timezone offset: {text!r}")
        return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))
    try:
        return ZoneInfo(text)
    except ZoneInfoNotFoundError as exc:
        raise VibeTokenError(f"Unknown timezone: {text!r}") from exc


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise VibeTokenError(f"Cannot read config file {path}: {exc}") from exc
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise VibeTokenError(f"Invalid TOML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise VibeTokenError(f"Invalid config root in {path}: expected table")
    return data


def _opt_str(data: dict[str, Any], key: str, path: Path) -> str | None:
    if key not in data:
        return None
    val = data[key]
    if val is None or val == "":
        return None
    if not isinstance(val, str):
        raise VibeTokenError(f"Config key {key!r} in {path} must be a string")
    return val


@dataclass(frozen=True)
class Config:
    data_dir: Path
    claude_dst: Path
    agy_dst: Path
    codex_dst: Path
    lock_file: Path
    provenance_file: Path
    source_map_file: Path
    win_home: Path | None
    tz_spec: str | None
    claude_volume: str
    agy_volume: str
    codex_volume: str
    dsh_dst: Path | None = None
    dsh_home: Path | None = None
    dsh_volume: str = exporter.DSH_VOLUME

    def __post_init__(self) -> None:
        if self.dsh_dst is None:
            object.__setattr__(self, "dsh_dst", self.data_dir / "dsh")

    @property
    def resolved_dsh_dst(self) -> Path:
        return self.dsh_dst if self.dsh_dst is not None else self.data_dir / "dsh"

    @property
    def tz(self) -> tzinfo:
        return parse_tz(self.tz_spec)

    @property
    def docker_volumes(self) -> dict[str, str]:
        return {
            "claude": self.claude_volume,
            "agy": self.agy_volume,
            "codex": self.codex_volume,
            "dsh": self.dsh_volume,
        }


def load_config(path: Path | None = None) -> Config:
    """Load config from TOML file (if present) and apply environment variable overrides."""
    explicit_env = bool(os.environ.get("VIBE_TOKEN_CONFIG"))
    cfg_file = path.expanduser() if path is not None else config_path()
    explicit = path is not None or explicit_env

    raw: dict[str, Any] = {}
    if cfg_file.exists():
        raw = _load_toml(cfg_file)
    elif explicit:
        raise VibeTokenError(f"Config file not found: {cfg_file}")

    docker_raw = raw.get("docker")
    if docker_raw is None:
        docker_sec: dict[str, Any] = {}
    elif isinstance(docker_raw, dict):
        docker_sec = docker_raw
    else:
        raise VibeTokenError(f"Config section [docker] in {cfg_file} must be a table")

    home = Path.home()

    def _pick_str(env_keys: tuple[str, ...], toml_map: dict[str, Any], key: str, default: str | None = None) -> str | None:
        for ek in env_keys:
            if ek in os.environ:
                val = os.environ[ek].strip()
                return val or None
        tv = _opt_str(toml_map, key, cfg_file)
        if tv is not None:
            return tv
        return default

    data_dir_str = _pick_str(("VIBE_TOKEN_DATA_DIR",), raw, "data_dir", str(home / ".local/share/agent-usage"))
    data_dir = Path(data_dir_str).expanduser()

    claude_dst = Path(_pick_str(("CLAUDE_DST",), raw, "claude_dst", str(home / ".claude/projects"))).expanduser()
    agy_dst = Path(_pick_str(("AGY_DST",), raw, "agy_dst", str(data_dir / "brain"))).expanduser()
    codex_dst = Path(_pick_str(("CODEX_DST",), raw, "codex_dst", str(data_dir / "codex"))).expanduser()
    dsh_dst = Path(_pick_str(("DSH_DST",), raw, "dsh_dst", str(data_dir / "dsh"))).expanduser()
    lock_file = Path(_pick_str(("SYNC_LOCK_FILE",), raw, "lock_file", str(data_dir / ".sync-agent-usage.lock"))).expanduser()
    provenance_file = Path(
        _pick_str(("AGENT_USAGE_PROVENANCE",), raw, "provenance_file", str(data_dir / "imported_sources.json"))
    ).expanduser()
    source_map_file = Path(
        _pick_str(("VIBE_TOKEN_SOURCE_MAP",), raw, "source_map_file", str(data_dir / "source_map.json"))
    ).expanduser()

    win_home_str = _pick_str(("VIBE_TOKEN_WIN_HOME", "WIN_HOME"), raw, "win_home", None)
    win_home = Path(win_home_str).expanduser() if win_home_str else None
    dsh_home_str = _pick_str(("VIBE_TOKEN_DSH_HOME", "DSH_HOME"), raw, "dsh_home", None)
    dsh_home = Path(dsh_home_str).expanduser() if dsh_home_str else None

    tz_spec = _pick_str(("VIBE_TOKEN_TZ",), raw, "tz", None)
    if tz_spec is not None:
        parse_tz(tz_spec)  # validate eagerly

    claude_volume = _pick_str(("VIBE_TOKEN_CLAUDE_VOLUME",), docker_sec, "claude_volume", exporter.CLAUDE_VOLUME)
    agy_volume = _pick_str(("VIBE_TOKEN_AGY_VOLUME",), docker_sec, "agy_volume", exporter.AGY_VOLUME)
    codex_volume = _pick_str(("VIBE_TOKEN_CODEX_VOLUME",), docker_sec, "codex_volume", exporter.CODEX_VOLUME)
    dsh_volume = _pick_str(("VIBE_TOKEN_DSH_VOLUME",), docker_sec, "dsh_volume", exporter.DSH_VOLUME)

    return Config(
        data_dir=data_dir,
        claude_dst=claude_dst,
        agy_dst=agy_dst,
        codex_dst=codex_dst,
        dsh_dst=dsh_dst,
        dsh_home=dsh_home,
        lock_file=lock_file,
        provenance_file=provenance_file,
        source_map_file=source_map_file,
        win_home=win_home,
        tz_spec=tz_spec,
        claude_volume=claude_volume or exporter.CLAUDE_VOLUME,
        agy_volume=agy_volume or exporter.AGY_VOLUME,
        codex_volume=codex_volume or exporter.CODEX_VOLUME,
        dsh_volume=dsh_volume or exporter.DSH_VOLUME,
    )
