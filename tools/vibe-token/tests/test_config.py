"""Tests for TOML configuration and environment variable overrides."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from vibe_token.config import VibeTokenError, load_config, parse_tz


class TestConfig(unittest.TestCase):
    def _clean_env(self) -> dict[str, str]:
        keep = {"PATH", "HOME", "TMPDIR"}
        return {k: v for k, v in os.environ.items() if k in keep}

    def test_missing_default_config_uses_neutral_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._clean_env()
            env["HOME"] = tmp
            with mock.patch.dict(os.environ, env, clear=True):
                cfg = load_config()
            self.assertIsNone(cfg.win_home)
            self.assertIsNone(cfg.tz_spec)
            self.assertIsNotNone(cfg.tz)
            self.assertEqual(cfg.data_dir, Path(tmp) / ".local/share/agent-usage")
            self.assertEqual(cfg.claude_dst, Path(tmp) / ".claude/projects")
            self.assertEqual(cfg.resolved_dsh_dst, Path(tmp) / ".local/share/agent-usage/dsh")
            self.assertIsNone(cfg.dsh_home)
            self.assertEqual(cfg.claude_volume, "claude-code-config")
            self.assertEqual(cfg.dsh_volume, "dsh-config")

    def test_missing_explicit_config_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._clean_env()
            env["VIBE_TOKEN_CONFIG"] = str(Path(tmp) / "does-not-exist.toml")
            with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(VibeTokenError):
                load_config()

    def test_toml_parsing_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text(
                "\n".join(
                    [
                        'tz = "+08:00"',
                        f'win_home = "{root / "win-toml"}"',
                        f'data_dir = "{root / "data-toml"}"',
                        f'claude_dst = "{root / "claude-toml"}"',
                        f'dsh_dst = "{root / "dsh-toml"}"',
                        f'dsh_home = "{root / "dsh-home-toml"}"',
                        "[docker]",
                        'claude_volume = "custom-claude"',
                        'agy_volume = "custom-agy"',
                        'codex_volume = "custom-codex"',
                        'dsh_volume = "custom-dsh"',
                    ]
                ),
                encoding="utf-8",
            )
            env = self._clean_env()
            env["HOME"] = tmp
            env["VIBE_TOKEN_CONFIG"] = str(cfg_file)
            with mock.patch.dict(os.environ, env, clear=True):
                cfg = load_config()
            self.assertEqual(cfg.tz_spec, "+08:00")
            self.assertEqual(cfg.win_home, root / "win-toml")
            self.assertEqual(cfg.data_dir, root / "data-toml")
            self.assertEqual(cfg.claude_dst, root / "claude-toml")
            self.assertEqual(cfg.agy_dst, root / "data-toml/brain")
            self.assertEqual(cfg.codex_dst, root / "data-toml/codex")
            self.assertEqual(cfg.resolved_dsh_dst, root / "dsh-toml")
            self.assertEqual(cfg.dsh_home, root / "dsh-home-toml")
            self.assertEqual(cfg.source_map_file, root / "data-toml/source_map.json")
            self.assertEqual(cfg.docker_volumes["claude"], "custom-claude")
            self.assertEqual(cfg.docker_volumes["dsh"], "custom-dsh")

            # Env overrides beat TOML
            env.update(
                {
                    "VIBE_TOKEN_TZ": "UTC",
                    "VIBE_TOKEN_WIN_HOME": "",
                    "VIBE_TOKEN_DATA_DIR": str(root / "data-env"),
                    "CLAUDE_DST": str(root / "claude-env"),
                    "DSH_DST": str(root / "dsh-env"),
                    "DSH_HOME": str(root / "dsh-home-env"),
                    "VIBE_TOKEN_CODEX_VOLUME": "env-codex",
                    "VIBE_TOKEN_DSH_VOLUME": "env-dsh",
                }
            )
            with mock.patch.dict(os.environ, env, clear=True):
                cfg2 = load_config()
            self.assertEqual(cfg2.tz_spec, "UTC")
            self.assertEqual(cfg2.tz, timezone.utc)
            self.assertIsNone(cfg2.win_home)
            self.assertEqual(cfg2.data_dir, root / "data-env")
            self.assertEqual(cfg2.claude_dst, root / "claude-env")
            self.assertEqual(cfg2.resolved_dsh_dst, root / "dsh-env")
            self.assertEqual(cfg2.dsh_home, root / "dsh-home-env")
            self.assertEqual(cfg2.docker_volumes["codex"], "env-codex")
            self.assertEqual(cfg2.docker_volumes["dsh"], "env-dsh")

    def test_invalid_toml_raises_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "bad.toml"
            cfg_file.write_text('tz = "UTC"\n[broken\n', encoding="utf-8")
            with self.assertRaises(VibeTokenError) as ctx:
                load_config(cfg_file)
            self.assertIn("Invalid TOML", str(ctx.exception))

    def test_invalid_tz_and_parse_tz(self) -> None:
        self.assertEqual(parse_tz("+05:30"), timezone(timedelta(hours=5, minutes=30)))
        self.assertEqual(parse_tz("UTC"), timezone.utc)
        with self.assertRaises(VibeTokenError):
            parse_tz("Not/A_Real_Zone")
        with self.assertRaises(VibeTokenError):
            parse_tz("+25:00")


if __name__ == "__main__":
    unittest.main()
