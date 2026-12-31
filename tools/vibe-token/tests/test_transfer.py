"""Tests for bundle import, path traversal rejection, blocking flock, and SSH pull loader."""

from __future__ import annotations

import fcntl
import gzip
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path

from vibe_token import exporter, transfer
from vibe_token.config import Config, VibeTokenError
from tests.test_exporter import SECRETS, _write_jsonl, _zstd_compress_frames, populate_sensitive_home


def _make_cfg(root: Path) -> Config:
    data = root / "dst/data"
    return Config(
        data_dir=data,
        claude_dst=root / "dst/claude",
        agy_dst=data / "brain",
        codex_dst=data / "codex",
        dsh_dst=data / "dsh",
        lock_file=data / ".sync-agent-usage.lock",
        provenance_file=data / "imported_sources.json",
        source_map_file=data / "source_map.json",
        win_home=None,
        tz_spec="UTC",
        claude_volume="claude-code-config",
        agy_volume="antigravity-config",
        codex_volume="codex-config",
        dsh_volume="dsh-config",
    )


class TestTransfer(unittest.TestCase):
    def test_import_rejects_traversal_resanitizes_and_isolates_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(root)
            mtime_ns = 1_765_000_000_111_222_333

            # Seed local Claude & Codex files that will collide
            _write_jsonl(
                cfg.claude_dst / "proj-x/s1.jsonl",
                [{"type": "assistant", "timestamp": "2026-12-01T01:00:00Z", "message": {"usage": {"input_tokens": 1}}}],
                mtime_ns=mtime_ns,
            )
            _write_jsonl(
                cfg.codex_dst / "sessions/2026/12/01/r1.jsonl",
                [{"timestamp": "2026-12-01T01:00:00Z", "type": "session_meta", "payload": {"id": "local-id"}}],
                mtime_ns=mtime_ns,
            )
            _write_jsonl(
                cfg.resolved_dsh_dst / "--proj-z--/s1/session.v4.jsonl",
                [{"type": "session", "version": 4, "id": "local-dsh", "createdAt": 1, "isSeeded": False, "delegationDepth": 0}],
                mtime_ns=mtime_ns,
            )

            # Craft a malicious bundle containing traversal paths + secrets + collisions
            bundle = root / "evil.tar.gz"
            manifest = {
                "schema_version": 2,
                "label": "peer-a",
                "hostname": "peer-host",
                "files": [
                    {"arcname": "claude/proj-x/s1.jsonl", "mtime_ns": mtime_ns},
                    {"arcname": "codex/sessions/2026/12/01/r1.jsonl", "mtime_ns": mtime_ns},
                    {"arcname": "dsh/--proj-z--/s1/session.v4.jsonl.zstd", "mtime_ns": mtime_ns},
                ],
            }
            with gzip.open(bundle, "wb") as gz, tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                exporter.add_tar_bytes(tar, "manifest.json", json.dumps(manifest).encode("utf-8"), mtime_ns)
                exporter.add_tar_bytes(tar, "../escape.jsonl", b'{"bad":1}\n', mtime_ns)
                exporter.add_tar_bytes(tar, "/etc/passwd", b"root:x:0:0\n", mtime_ns)
                exporter.add_tar_bytes(tar, "claude/proj\\bad.jsonl", b'{"bad":1}\n', mtime_ns)
                exporter.add_tar_bytes(tar, "unknown/foo.jsonl", b'{"bad":1}\n', mtime_ns)
                exporter.add_tar_bytes(tar, "agy/c1/deep/.system_generated/logs/transcript.jsonl", b'{"bad":1}\n', mtime_ns)
                exporter.add_tar_bytes(tar, "codex/not_sessions/x.jsonl", b'{"bad":1}\n', mtime_ns)
                claude_raw = json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-01T02:00:00Z",
                        "message": {
                            "model": "claude-x",
                            "content": [{"type": "text", "text": SECRETS[1]}],
                            "usage": {"input_tokens": 50, "output_tokens": 10},
                        },
                    }
                ).encode("utf-8") + b"\n"
                exporter.add_tar_bytes(tar, "claude/proj-x/s1.jsonl", claude_raw, mtime_ns)
                codex_raw = json.dumps(
                    {
                        "timestamp": "2026-12-01T02:00:00Z",
                        "type": "session_meta",
                        "payload": {"id": "remote-id", "api_key": SECRETS[7]},
                    }
                ).encode("utf-8") + b"\n"
                exporter.add_tar_bytes(tar, "codex/sessions/2026/12/01/r1.jsonl", codex_raw, mtime_ns)
                dsh_raw = (
                    json.dumps(
                        {"type": "session", "version": 4, "id": "remote-dsh", "createdAt": 2, "isSeeded": False, "delegationDepth": 0}
                    )
                    + "\n"
                    + json.dumps(
                        {"type": "user/message", "seq": 0, "time": 3, "data": {"content": SECRETS[12]}}
                    )
                    + "\n"
                ).encode("utf-8")
                exporter.add_tar_bytes(
                    tar, "dsh/--proj-z--/s1/session.v4.jsonl.zstd", _zstd_compress_frames([dsh_raw]), mtime_ns
                )

            res = transfer.import_bundle(bundle, cfg)
            self.assertEqual(res["collisions"], 3)
            self.assertEqual(res["skipped_invalid"], 6)
            self.assertEqual(res["updated"]["claude"], 1)
            self.assertEqual(res["updated"]["codex"], 1)
            self.assertEqual(res["updated"]["dsh"], 1)

            iso_claude = cfg.claude_dst / "peer-a__proj-x/s1.jsonl"
            iso_codex = cfg.codex_dst / "sessions/peer-a/2026/12/01/r1.jsonl"
            iso_dsh = cfg.resolved_dsh_dst / "peer-a__--proj-z--/s1/session.v4.jsonl"
            self.assertTrue(iso_claude.is_file())
            self.assertTrue(iso_codex.is_file())
            self.assertTrue(iso_dsh.is_file())
            self.assertNotIn(SECRETS[1], iso_claude.read_text(encoding="utf-8"))
            self.assertNotIn(SECRETS[7], iso_codex.read_text(encoding="utf-8"))
            self.assertNotIn(SECRETS[12], iso_dsh.read_text(encoding="utf-8"))

            prov = json.loads(cfg.provenance_file.read_text(encoding="utf-8"))
            files_map = prov["sources"]["peer-a"]["files"]
            self.assertIn("claude/peer-a__proj-x/s1.jsonl", files_map)
            self.assertIn("codex/sessions/peer-a/2026/12/01/r1.jsonl", files_map)
            self.assertIn("dsh/peer-a__--proj-z--/s1/session.v4.jsonl", files_map)

            # Re-import is idempotent
            res2 = transfer.import_bundle(bundle, cfg)
            self.assertEqual(res2["updated"]["claude"], 0)
            self.assertEqual(res2["unchanged"]["claude"], 1)
            self.assertEqual(res2["updated"]["codex"], 0)
            self.assertEqual(res2["unchanged"]["codex"], 1)
            self.assertEqual(res2["updated"]["dsh"], 0)
            self.assertEqual(res2["unchanged"]["dsh"], 1)

    def test_import_blocking_flock_waits_for_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_home = root / "src"
            cfg = _make_cfg(root)
            populate_sensitive_home(src_home)
            bundle = root / "b.tar.gz"
            exporter.export_bundle(src_home=src_home, out_path=bundle, label="box-b")

            cfg.lock_file.parent.mkdir(parents=True, exist_ok=True)
            done = []
            with open(cfg.lock_file, "a+", encoding="utf-8") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

                def _worker() -> None:
                    res = transfer.import_bundle(bundle, cfg, lock_timeout=5.0)
                    done.append(res)

                t = threading.Thread(target=_worker)
                t.start()
                time.sleep(0.15)
                self.assertEqual(done, [], "import should block while lock is held")
                fcntl.flock(held.fileno(), fcntl.LOCK_UN)
                t.join(timeout=5.0)

            self.assertEqual(len(done), 1)
            self.assertEqual(done[0]["updated"]["claude"], 2)

    def test_pull_in_memory_loader_with_mock_ssh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote_home = root / "remote"
            cfg = _make_cfg(root)
            populate_sensitive_home(remote_home)

            args_log = root / "ssh_args.json"
            mock_ssh = root / "mock_ssh.py"
            mock_ssh.write_text(
                "\n".join(
                    [
                        f"#!{sys.executable}",
                        "import json, subprocess, sys",
                        f"with open({str(args_log)!r}, 'w', encoding='utf-8') as f:",
                        "    json.dump(sys.argv[1:], f)",
                        "remote_cmd = sys.argv[-1]",
                        "assert remote_cmd.startswith('python3 -c ')",
                        "rc = subprocess.call(['sh', '-c', remote_cmd])",
                        "raise SystemExit(rc)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            os.chmod(mock_ssh, os.stat(mock_ssh).st_mode | stat.S_IXUSR)

            res = transfer.pull_from_ssh(
                "user@mock-host",
                cfg,
                ssh_bin=str(mock_ssh),
                connect_timeout=7,
                batch=True,
                port=2222,
                identity=str(root / "id_test"),
                label="mock-remote",
                remote_home=str(remote_home),
                only="claude,agy,codex,dsh",
            )

            self.assertEqual(res["label"], "mock-remote")
            self.assertEqual(res["updated"]["claude"], 2)
            self.assertEqual(res["updated"]["agy"], 1)
            self.assertEqual(res["updated"]["codex"], 1)
            self.assertEqual(res["updated"]["dsh"], 1)

            recorded = json.loads(args_log.read_text(encoding="utf-8"))
            self.assertIn("-T", recorded)
            self.assertIn("ConnectTimeout=7", recorded)
            self.assertIn("BatchMode=yes", recorded)
            self.assertIn("-p", recorded)
            self.assertIn("2222", recorded)
            self.assertIn("-i", recorded)
            self.assertIn("user@mock-host", recorded)

            prov = json.loads(cfg.provenance_file.read_text(encoding="utf-8"))
            self.assertIn("mock-remote", prov["sources"])

    def test_pull_error_raises_vibe_token_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_cfg(root)
            fail_ssh = root / "fail_ssh.py"
            fail_ssh.write_text(f"#!{sys.executable}\nraise SystemExit(255)\n", encoding="utf-8")
            os.chmod(fail_ssh, os.stat(fail_ssh).st_mode | stat.S_IXUSR)
            with self.assertRaises(VibeTokenError):
                transfer.pull_from_ssh("user@bad-host", cfg, ssh_bin=str(fail_ssh))


if __name__ == "__main__":
    unittest.main()
