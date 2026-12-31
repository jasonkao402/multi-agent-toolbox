"""Tests for standalone stdlib-only Python 3.8+ exporter.py."""

from __future__ import annotations

import ast
import base64
import gzip
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from vibe_token import exporter, storage

SECRETS = (
    "SECRET_PROMPT_ALPHA_01",
    "SECRET_REPLY_BETA_02",
    "SECRET_THINKING_GAMMA_03",
    "SECRET_TOOL_ARG_DELTA_04",
    "SECRET_TOOL_OUT_EPSILON_05",
    "SECRET_TITLE_ZETA_06",
    "SECRET_AUTH_TOKEN_ETA_07",
    "SECRET_API_KEY_THETA_08",
    "SECRET_AGY_CONTENT_IOTA_09",
    "SECRET_CODEX_MSG_KAPPA_10",
    "SECRET_SYSTEM_REMINDER_LAMBDA_11",
    "SECRET_META_PROMPT_MU_12",
    "SECRET_DSH_PROMPT_NU_13",
    "SECRET_DSH_REPLY_XI_14",
)


def _zstd_compress_frames(chunks: list[bytes]) -> bytes:
    """Compress each chunk into an independent Zstandard frame."""
    try:
        from compression import zstd as py_zstd

        return b"".join(py_zstd.compress(c) for c in chunks)
    except ImportError:
        import struct

        framed = bytearray()
        for c in chunks:
            framed.extend(struct.pack("<I", len(c)))
            framed.extend(c)
        script = (
            "const fs=require('node:fs'),z=require('node:zlib');"
            "const b=fs.readFileSync(0);let o=0;"
            "while(o+4<=b.length){const n=b.readUInt32LE(o);o+=4;"
            "process.stdout.write(z.zstdCompressSync(b.subarray(o,o+n)));o+=n;}"
        )
        proc = subprocess.run(["node", "-e", script], input=bytes(framed), capture_output=True, check=True)
        return proc.stdout


def _write_jsonl(path: Path, rows: list[dict], mtime_ns: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")
    path.write_bytes(data)
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))


def populate_sensitive_home(home: Path, mtime_ns: int = 1_767_000_000_123_456_789) -> None:
    # Claude main session + subagent + meta
    _write_jsonl(
        home / ".claude/projects/proj-alpha/sess-1.jsonl",
        [
            {"type": "user", "timestamp": "2026-12-29T01:00:00Z", "cwd": "/work/alpha", "gitBranch": "main",
             "message": {"role": "user", "content": SECRETS[0]}},
            {"type": "user", "timestamp": "2026-12-29T01:00:01Z", "isMeta": True,
             "message": {"role": "user", "content": SECRETS[11]}},
            {"type": "user", "timestamp": "2026-12-29T01:00:02Z",
             "message": {"role": "user", "content": f"<system-reminder>{SECRETS[10]}</system-reminder>"}},
            {"type": "assistant", "timestamp": "2026-12-29T01:00:05Z", "requestId": "req-1", "effort": "high",
             "message": {
                 "id": "msg-1", "role": "assistant", "model": "claude-sonnet-4",
                 "content": [
                     {"type": "thinking", "thinking": SECRETS[2]},
                     {"type": "text", "text": SECRETS[1]},
                     {"type": "tool_use", "name": "bash", "input": {"cmd": SECRETS[3]}},
                 ],
                 "usage": {
                     "input_tokens": 100, "output_tokens": 40,
                     "cache_creation_input_tokens": 20, "cache_read_input_tokens": 300,
                 },
             }},
            {"type": "tool_result", "content": SECRETS[4], "title": SECRETS[5]},
        ],
        mtime_ns=mtime_ns,
    )
    (home / ".claude/projects/proj-alpha/sess-1.meta.json").write_text(
        json.dumps({"agentType": "coder", "title": SECRETS[5], "token": SECRETS[6]}), encoding="utf-8"
    )
    os.utime(home / ".claude/projects/proj-alpha/sess-1.meta.json", ns=(mtime_ns, mtime_ns))

    # Ignored auth/config files
    auth = home / ".codex/auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    auth.write_text(json.dumps({"token": SECRETS[6], "api_key": SECRETS[7]}), encoding="utf-8")
    (home / ".codex/config.toml").write_text(f'api_key = "{SECRETS[7]}"\n', encoding="utf-8")
    (home / ".codex/history.jsonl").write_text(json.dumps({"text": SECRETS[9]}) + "\n", encoding="utf-8")

    # Agy valid depth-1 + invalid depth-2 (must be skipped)
    _write_jsonl(
        home / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript.jsonl",
        [
            {"step_index": 1, "source": "model", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": "2026-12-29T02:00:00Z", "model": "gemini-test",
             "input_tokens": 200, "cache_read_tokens": 500, "output_tokens": 80,
             "content": SECRETS[8], "thinking": SECRETS[2],
             "tool_calls": [{"name": "invoke_subagent", "args": SECRETS[3]}, {"name": "bash", "args": SECRETS[4]}]},
        ],
        mtime_ns=mtime_ns,
    )
    _write_jsonl(
        home / ".gemini/antigravity/brain/conv-1/nested/.system_generated/logs/transcript.jsonl",
        [{"created_at": "2026-12-29T02:00:00Z", "model": "should-ignore", "input_tokens": 999}],
        mtime_ns=mtime_ns,
    )

    # Codex valid sessions/ + ignored outside dir
    _write_jsonl(
        home / ".codex/sessions/2026/12/29/rollout-1.jsonl",
        [
            {"timestamp": "2026-12-29T03:00:00Z", "type": "session_meta",
             "payload": {"id": "codex-s1", "cwd": "/work/beta", "title": SECRETS[5], "api_key": SECRETS[7]}},
            {"timestamp": "2026-12-29T03:00:01Z", "type": "turn_context",
             "payload": {"model": "gpt-test", "effort": "medium", "instructions": SECRETS[9]}},
            {"timestamp": "2026-12-29T03:00:02Z", "type": "event_msg",
             "payload": {
                 "type": "token_count", "message": SECRETS[9],
                 "info": {
                     "total_token_usage": {
                         "input_tokens": 1000, "cached_input_tokens": 600,
                         "output_tokens": 120, "reasoning_output_tokens": 20, "total_tokens": 1120,
                     },
                     "last_token_usage": {
                         "input_tokens": 1000, "cached_input_tokens": 600,
                         "output_tokens": 120, "reasoning_output_tokens": 20,
                     },
                 },
                 "rate_limits": {
                     "limit_id": "codex",
                     "plan_type": "plus",
                     "primary": {"used_percent": 32.5, "window_minutes": 300, "resets_at": 1767010000},
                     "secondary": {"used_percent": 18.0, "window_minutes": 10080, "resets_at": 1767500000},
                 },
             }},
            {"timestamp": "2026-12-29T03:00:03Z", "type": "response_item",
             "payload": {"type": "function_call", "name": "shell", "arguments": SECRETS[3]}},
            {"timestamp": "2026-12-29T03:00:04Z", "type": "response_item",
             "payload": {"type": "message", "content": SECRETS[9]}},
        ],
        mtime_ns=mtime_ns,
    )
    _write_jsonl(
        home / ".codex/other_dir/ignored.jsonl",
        [{"timestamp": "2026-12-29T03:00:00Z", "type": "session_meta", "payload": {"id": "ignored"}}],
        mtime_ns=mtime_ns,
    )

    # DeepSeek Harness (dsh): older v3 + newer v4 .zstd (multi-frame + torn tail) + ignored .env
    dsh_env = home / ".dsh/.env"
    dsh_env.parent.mkdir(parents=True, exist_ok=True)
    dsh_env.write_text(f"OPENROUTER_API_KEY={SECRETS[7]}\n", encoding="utf-8")
    dsh_dir = home / ".dsh/sessions/--work-gamma--/session-dsh-1"
    _write_jsonl(
        dsh_dir / "session.v3.jsonl",
        [
            {"type": "session", "version": 3, "id": "session-dsh-1", "createdAt": 1766977200000,
             "isSeeded": False, "delegationDepth": 0, "cwd": "/work/gamma"},
        ],
        mtime_ns=mtime_ns,
    )
    dsh_frame_1 = (
        json.dumps(
            {
                "type": "session", "version": 4, "id": "session-dsh-1", "createdAt": 1766977200000,
                "isSeeded": False, "delegationDepth": 0, "cwd": "/work/gamma",
            }
        )
        + "\n"
    ).encode("utf-8")
    dsh_events = [
        {
            "type": "request/header", "seq": 0, "time": 1766977201000,
            "data": {
                "header": {
                    "config": {"provider": "openrouter", "model": "deepseek/deepseek-reasoner", "reasoningEffort": "high"},
                    "tools": [{"name": "bash", "description": SECRETS[3]}],
                },
                "reason": "initial",
            },
        },
        {
            "type": "user/message", "seq": 1, "time": 1766977202000,
            "data": {"id": "u1", "role": "user", "content": [{"type": "text", "text": SECRETS[12]}]},
        },
        {
            "type": "assistant/attempt", "seq": 2, "time": 1766977203000,
            "data": {
                "turn": 0, "step": 0,
                "stream": [
                    {"type": "chunk", "chunk": {"type": "reasoning", "text": SECRETS[2]}},
                    {"type": "chunk", "chunk": {"type": "usage", "usage": {
                        "inputTokens": 50, "outputTokens": 10, "cacheReadTokens": 0, "reasoningTokens": 5, "totalTokens": 60,
                    }}},
                ],
            },
        },
        {
            "type": "assistant/message", "seq": 3, "time": 1766977204000,
            "data": {
                "turn": 0, "step": 1,
                "message": {
                    "id": "a1", "role": "assistant",
                    "source": {"kind": "model", "provider": "openrouter", "model": "deepseek/deepseek-reasoner"},
                    "content": [{"type": "text", "text": SECRETS[13]}],
                },
                "stream": [
                    {"type": "chunk", "chunk": {"type": "text", "text": SECRETS[13]}},
                ],
                "usage": {
                    "inputTokens": 120, "outputTokens": 80, "cacheReadTokens": 480,
                    "cacheWriteTokens": 0, "reasoningTokens": 30, "totalTokens": 680,
                },
            },
        },
        {
            "type": "tool/call", "seq": 4, "time": 1766977205000,
            "data": {"turn": 0, "step": 1, "callId": "c1", "name": "bash", "arguments": SECRETS[3]},
        },
        {
            "type": "tool/result", "seq": 5, "time": 1766977206000,
            "data": {"turn": 0, "step": 1, "message": {"role": "tool", "content": SECRETS[4]}},
        },
    ]
    dsh_frame_2 = "".join(json.dumps(r) + "\n" for r in dsh_events).encode("utf-8")
    # Append a torn trailing frame (valid magic + truncated header) to verify crash-tail recovery
    dsh_zstd_bytes = _zstd_compress_frames([dsh_frame_1, dsh_frame_2]) + exporter.ZSTD_MAGIC + b"\x00"
    dsh_v4 = dsh_dir / "session.v4.jsonl.zstd"
    dsh_v4.write_bytes(dsh_zstd_bytes)
    os.utime(dsh_v4, ns=(mtime_ns, mtime_ns))


class TestExporter(unittest.TestCase):
    def test_local_helpers_only_in_storage(self) -> None:
        for name in (
            "validate_arcname", "atomic_write_bytes", "file_sha256", "session_fingerprint",
            "collision_rel", "resolve_target", "acquire_lock",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(exporter, name))
                self.assertEqual(getattr(storage, name).__module__, storage.__name__)

    def test_single_file_stdlib_only_and_py38_syntax(self) -> None:
        exporter_path = Path(exporter.__file__)
        src = exporter_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(exporter_path))

        forbidden = {"tomllib", "rich", "zoneinfo", "vibe_token"}
        py38_stdlib = sys.stdlib_module_names - {"tomllib", "zoneinfo", "graphlib"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertNotIn(top, forbidden)
                    self.assertIn(top, py38_stdlib, f"Non-stdlib or >3.8 import: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Relative import forbidden in exporter.py")
                top = (node.module or "").split(".")[0]
                self.assertNotIn(top, forbidden)
                self.assertIn(top, py38_stdlib, f"Non-stdlib or >3.8 import: {node.module}")
            # Reject 3.8+ incompatible syntax features
            self.assertNotIsInstance(node, ast.NamedExpr, "Avoid walrus operator for clean 3.8 compat")
            if hasattr(ast, "Match"):
                self.assertNotIsInstance(node, ast.Match, "match/case requires Python 3.10+")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.assertIsNone(node.returns, "Keep exporter.py free of type annotations for 3.8+ compat")
            if isinstance(node, ast.arg):
                self.assertIsNone(node.annotation, "Keep exporter.py free of arg annotations for 3.8+ compat")
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, ("removeprefix", "removesuffix"), "Python 3.9+ str method used")

    def test_stream_exec_isolated_python_and_privacy_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            mtime_ns = 1_767_000_000_654_321_987
            populate_sensitive_home(home, mtime_ns=mtime_ns)

            script_bytes = Path(exporter.__file__).read_bytes()
            payload = base64.b64encode(zlib.compress(script_bytes, level=9)).decode("ascii")
            remote_args = ["export", "--stdout", "--label", "remote-box", "--home", str(home)]
            loader = (
                "import base64,sys,zlib;"
                f"sys.argv={repr(['exporter.py', *remote_args])};"
                f"src=zlib.decompress(base64.b64decode({repr(payload)}));"
                "ns={'__name__':'__main__','__file__':'exporter.py'};"
                "exec(compile(src,'exporter.py','exec'),ns)"
            )
            proc = subprocess.run(
                [sys.executable, "-I", "-c", loader],
                capture_output=True,
                check=True,
            )

            raw_tar = gzip.decompress(proc.stdout)
            with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as tar:
                members = tar.getmembers()
                self.assertGreater(len(members), 0)
                self.assertEqual(members[0].name, "manifest.json", "manifest.json must be first entry")
                manifest = json.loads(tar.extractfile(members[0]).read().decode("utf-8"))
                self.assertEqual(manifest["schema_version"], 2)
                self.assertEqual(manifest["label"], "remote-box")

                names = [m.name for m in members[1:]]
                self.assertIn("claude/proj-alpha/sess-1.jsonl", names)
                self.assertIn("claude/proj-alpha/sess-1.meta.json", names)
                self.assertIn("agy/conv-1/.system_generated/logs/transcript.jsonl", names)
                self.assertIn("codex/sessions/2026/12/29/rollout-1.jsonl", names)
                self.assertIn("dsh/--work-gamma--/session-dsh-1/session.v4.jsonl", names)
                # Older generation and ignored files must not appear
                self.assertFalse(any("session.v3" in n for n in names))
                self.assertFalse(any(n.endswith(".zstd") for n in names))
                self.assertFalse(any(".env" in n for n in names))
                self.assertFalse(any("nested" in n for n in names))
                self.assertFalse(any("auth.json" in n or "config.toml" in n or "history.jsonl" in n for n in names))
                self.assertFalse(any("other_dir" in n for n in names))

                manifest_by_name = {f["arcname"]: f for f in manifest["files"]}
                for m in members[1:]:
                    data = tar.extractfile(m).read()
                    text = data.decode("utf-8")
                    for secret in SECRETS:
                        self.assertNotIn(secret, text, f"Secret leaked in {m.name}: {secret}")
                    info = manifest_by_name[m.name]
                    self.assertEqual(info["sha256"], hashlib.sha256(data).hexdigest())
                    self.assertEqual(info["size"], len(data))
                    self.assertIn("mtime", m.pax_headers)
                    self.assertEqual(info["mtime_ns"], mtime_ns)
                    self.assertAlmostEqual(float(m.pax_headers["mtime"]), mtime_ns / 1e9, places=6)

                # Verify non-sensitive useful fields survived
                codex_data = tar.extractfile("codex/sessions/2026/12/29/rollout-1.jsonl").read().decode("utf-8")
                self.assertIn('"rate_limits"', codex_data)
                self.assertIn('"function_call"', codex_data)
                agy_data = tar.extractfile("agy/conv-1/.system_generated/logs/transcript.jsonl").read().decode("utf-8")
                self.assertIn('"invoke_subagent"', agy_data)
                self.assertNotIn('"bash"', agy_data)
                dsh_data = tar.extractfile("dsh/--work-gamma--/session-dsh-1/session.v4.jsonl").read().decode("utf-8")
                self.assertIn('"deepseek/deepseek-reasoner"', dsh_data)
                self.assertIn('"cacheReadTokens":480', dsh_data)
                self.assertIn('"assistant/attempt"', dsh_data)
                # Re-sanitizing the sanitized dsh bytes must be idempotent
                reslim = exporter.slim_bytes(
                    "dsh", Path("--work-gamma--/session-dsh-1/session.v4.jsonl"), io.BytesIO(dsh_data.encode("utf-8"))
                )
                self.assertEqual(reslim.decode("utf-8"), dsh_data)

    def test_dsh_zstd_node_fallback_and_parse_only_aliases(self) -> None:
        self.assertEqual(exporter.parse_only("deepseek,deepseek-harness,dsh"), {"dsh"})
        p1 = b'{"type":"session","version":4,"id":"s1","createdAt":1,"isSeeded":false,"delegationDepth":0}\n'
        p2 = b'{"type":"request/context","seq":0,"time":2,"data":{"provider":"openrouter","model":"deepseek/deepseek-chat"}}\n'
        blob = _zstd_compress_frames([p1, p2]) + exporter.ZSTD_MAGIC + b"\x00"

        real_import = exporter.importlib.import_module
        real_which = exporter.shutil.which

        def _no_py_zstd(name: str):
            if name in ("compression.zstd", "zstandard"):
                raise ImportError(name)
            return real_import(name)

        def _only_node(cmd: str):
            if cmd == "zstd":
                return None
            return real_which(cmd)

        with (
            mock.patch.object(exporter.importlib, "import_module", side_effect=_no_py_zstd),
            mock.patch.object(exporter.shutil, "which", side_effect=_only_node),
        ):
            out = exporter._decompress_zstd(blob)
        self.assertEqual(out, p1 + p2)

    def test_export_writes_atomic_file_and_no_tmp_leftover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            out = root / "out" / "bundle.tar.gz"
            populate_sensitive_home(home)
            exporter.export_bundle(src_home=home, out_path=out, label="test-src")
            self.assertTrue(out.is_file())
            self.assertEqual(list(out.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
