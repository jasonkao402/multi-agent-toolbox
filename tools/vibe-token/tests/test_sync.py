"""Tests for local sync hardening, collision isolation, locking, and source_map.json."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibe_token import sync
from vibe_token.config import Config
from tests.test_exporter import SECRETS, _write_jsonl, populate_sensitive_home


def _make_cfg(root: Path, win_home: Path | None = None) -> Config:
    data = root / "data"
    return Config(
        data_dir=data,
        claude_dst=root / "dst/claude",
        agy_dst=data / "brain",
        codex_dst=data / "codex",
        dsh_dst=data / "dsh",
        lock_file=data / ".sync-agent-usage.lock",
        provenance_file=data / "imported_sources.json",
        source_map_file=data / "source_map.json",
        win_home=win_home,
        tz_spec="UTC",
        claude_volume="claude-code-config",
        agy_volume="antigravity-config",
        codex_volume="codex-config",
        dsh_volume="dsh-config",
    )


class TestSync(unittest.TestCase):
    def test_no_docker_and_unset_win_home_skips_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wsl = root / "wsl"
            populate_sensitive_home(wsl)
            cfg = _make_cfg(root, win_home=None)

            real_which = sync.exporter.shutil.which

            def _no_docker(cmd: str) -> str | None:
                return None if cmd == "docker" else real_which(cmd)

            with mock.patch("vibe_token.exporter.shutil.which", side_effect=_no_docker):
                res = sync.run_sync(cfg, wsl_home=wsl)

            self.assertFalse(res["skipped_locked"])
            self.assertEqual(res["claude"], 0)  # claude scans docker + win_home only
            self.assertEqual(res["agy"], 1)
            self.assertEqual(res["codex"], 1)
            self.assertEqual(res["dsh"], 1)

            # Privacy audit on synced files
            synced = (
                list(cfg.agy_dst.rglob("*.jsonl"))
                + list(cfg.codex_dst.rglob("*.jsonl"))
                + list(cfg.resolved_dsh_dst.rglob("*.jsonl"))
            )
            for p in synced:
                text = p.read_text(encoding="utf-8")
                for secret in SECRETS:
                    self.assertNotIn(secret, text)

            # source_map.json written with zero .tmp leftovers
            self.assertEqual(list(cfg.data_dir.rglob("*.tmp")), [])
            smap = json.loads(cfg.source_map_file.read_text(encoding="utf-8"))
            self.assertEqual(smap["agy/conv-1/.system_generated/logs/transcript.jsonl"], "WSL")
            self.assertEqual(smap["codex/sessions/2026/12/29/rollout-1.jsonl"], "WSL")
            self.assertEqual(smap["dsh/--work-gamma--/session-dsh-1/session.v4.jsonl"], "WSL")

    def test_same_second_mtime_ns_and_sha256_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wsl = root / "wsl"
            cfg = _make_cfg(root)
            agy_src = wsl / ".gemini/antigravity/brain/c1/.system_generated/logs/transcript.jsonl"
            t1 = 1_760_000_000_100_000_000
            t2 = 1_760_000_000_200_000_000  # same second, different ns
            t3 = 1_760_000_001_000_000_000  # newer mtime, identical content

            _write_jsonl(
                agy_src,
                [{"created_at": "2026-10-10T00:00:00Z", "model": "m1", "input_tokens": 10, "output_tokens": 5}],
                mtime_ns=t1,
            )
            with mock.patch("vibe_token.exporter.shutil.which", return_value=None):
                self.assertEqual(sync.run_sync(cfg, wsl_home=wsl)["agy"], 1)
                # Same-second mtime_ns mutation must update
                _write_jsonl(
                    agy_src,
                    [{"created_at": "2026-10-10T00:00:00Z", "model": "m1", "input_tokens": 10, "output_tokens": 5},
                     {"created_at": "2026-10-10T00:01:00Z", "model": "m1", "input_tokens": 20, "output_tokens": 9}],
                    mtime_ns=t2,
                )
                self.assertEqual(sync.run_sync(cfg, wsl_home=wsl)["agy"], 1)
                dst = cfg.agy_dst / "c1/.system_generated/logs/transcript.jsonl"
                inode_before = dst.stat().st_ino
                mtime_before = dst.stat().st_mtime_ns

                # Newer mtime_ns with identical content must NOT rewrite
                os.utime(agy_src, ns=(t3, t3))
                self.assertEqual(sync.run_sync(cfg, wsl_home=wsl)["agy"], 0)
                self.assertEqual(dst.stat().st_ino, inode_before)
                self.assertEqual(dst.stat().st_mtime_ns, mtime_before)

    def test_identical_mtime_ns_collision_isolation_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wsl = root / "wsl"
            win = root / "win"
            cfg = _make_cfg(root, win_home=win)
            same_mtime = 1_760_000_000_555_666_777

            # Agy collision with identical mtime_ns
            _write_jsonl(
                wsl / ".gemini/antigravity/brain/dup-conv/.system_generated/logs/transcript.jsonl",
                [{"created_at": "2026-12-01T01:00:00Z", "model": "m-wsl", "input_tokens": 11, "output_tokens": 1}],
                mtime_ns=same_mtime,
            )
            _write_jsonl(
                win / ".gemini/antigravity/brain/dup-conv/.system_generated/logs/transcript.jsonl",
                [{"created_at": "2026-12-01T02:00:00Z", "model": "m-win", "input_tokens": 22, "output_tokens": 2}],
                mtime_ns=same_mtime,
            )
            # Codex collision with identical mtime_ns
            _write_jsonl(
                wsl / ".codex/sessions/2026/12/01/rollout-dup.jsonl",
                [{"timestamp": "2026-12-01T01:00:00Z", "type": "session_meta", "payload": {"id": "sess-wsl"}}],
                mtime_ns=same_mtime,
            )
            _write_jsonl(
                win / ".codex/sessions/2026/12/01/rollout-dup.jsonl",
                [{"timestamp": "2026-12-01T02:00:00Z", "type": "session_meta", "payload": {"id": "sess-win"}}],
                mtime_ns=same_mtime,
            )
            # Dsh collision with identical mtime_ns
            _write_jsonl(
                wsl / ".dsh/sessions/--dup-proj--/sess-dup/session.v4.jsonl",
                [{"type": "session", "version": 4, "id": "dsh-wsl", "createdAt": 1, "isSeeded": False, "delegationDepth": 0}],
                mtime_ns=same_mtime,
            )
            _write_jsonl(
                win / ".dsh/sessions/--dup-proj--/sess-dup/session.v4.jsonl",
                [{"type": "session", "version": 4, "id": "dsh-win", "createdAt": 2, "isSeeded": False, "delegationDepth": 0}],
                mtime_ns=same_mtime,
            )

            with mock.patch("vibe_token.exporter.shutil.which", return_value=None):
                res1 = sync.run_sync(cfg, wsl_home=wsl)
                self.assertEqual(res1["agy"], 2)
                self.assertEqual(res1["codex"], 2)
                self.assertEqual(res1["dsh"], 2)
                self.assertEqual(res1["collisions"], 3)

                # Verify isolated paths match plugin layout
                self.assertTrue((cfg.agy_dst / "dup-conv/.system_generated/logs/transcript.jsonl").is_file())
                self.assertTrue((cfg.agy_dst / "win__dup-conv/.system_generated/logs/transcript.jsonl").is_file())
                self.assertTrue((cfg.codex_dst / "sessions/2026/12/01/rollout-dup.jsonl").is_file())
                self.assertTrue((cfg.codex_dst / "sessions/win/2026/12/01/rollout-dup.jsonl").is_file())
                self.assertTrue((cfg.resolved_dsh_dst / "--dup-proj--/sess-dup/session.v4.jsonl").is_file())
                self.assertTrue((cfg.resolved_dsh_dst / "win__--dup-proj--/sess-dup/session.v4.jsonl").is_file())

                # Verify source_map.json recorded isolated destination keys accurately
                smap = json.loads(cfg.source_map_file.read_text(encoding="utf-8"))
                self.assertEqual(smap["agy/dup-conv/.system_generated/logs/transcript.jsonl"], "WSL")
                self.assertEqual(smap["agy/win__dup-conv/.system_generated/logs/transcript.jsonl"], "Win Host")
                self.assertEqual(smap["codex/sessions/2026/12/01/rollout-dup.jsonl"], "WSL")
                self.assertEqual(smap["codex/sessions/win/2026/12/01/rollout-dup.jsonl"], "Win Host")
                self.assertEqual(smap["dsh/--dup-proj--/sess-dup/session.v4.jsonl"], "WSL")
                self.assertEqual(smap["dsh/win__--dup-proj--/sess-dup/session.v4.jsonl"], "Win Host")

                # Second run must be completely idempotent
                res2 = sync.run_sync(cfg, wsl_home=wsl)
                self.assertEqual(res2["agy"], 0)
                self.assertEqual(res2["codex"], 0)
                self.assertEqual(res2["dsh"], 0)
                self.assertEqual(res2["collisions"], 0)

    def test_nonblocking_flock_skips_when_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wsl = root / "wsl"
            cfg = _make_cfg(root)
            cfg.lock_file.parent.mkdir(parents=True, exist_ok=True)
            with open(cfg.lock_file, "a+", encoding="utf-8") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                res = sync.run_sync(cfg, wsl_home=wsl)
            self.assertTrue(res["skipped_locked"])


if __name__ == "__main__":
    unittest.main()
