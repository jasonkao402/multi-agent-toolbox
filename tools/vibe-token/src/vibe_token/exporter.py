#!/usr/bin/env python3
"""Single-file, stdlib-only (Python 3.8+) usage sanitizer and PAX tar exporter.

Only allow-listed usage metadata and token metrics are kept; prompts, replies,
thinking text, tool arguments/outputs, titles, and auth/config files are
dropped. Safe to stream in-memory to remote hosts via zlib + base64 over SSH.
"""
import argparse
import gzip
import hashlib
import importlib
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 2
CLAUDE_VOLUME = "claude-code-config"
AGY_VOLUME = "antigravity-config"
CODEX_VOLUME = "codex-config"
DSH_VOLUME = "dsh-config"
AGY_APPS = ("antigravity", "antigravity-cli")
CODEX_SUBDIRS = ("sessions", "archived_sessions")
PROVIDERS = ("claude", "agy", "codex", "dsh")
DSH_FILE_RE = re.compile(r"^session(?:\.v([0-9]+))?\.jsonl(?:\.zstd)?$")
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_ZSTD_WARNED = False

# Allow-list keys (shared directly by sync, export, import, and pull).
USAGE_KEYS = (
    "timestamp", "version", "requestId", "costUSD", "isApiErrorMessage",
    "isSidechain", "effort", "perTurnEffort", "advisorModel",
    "thinkingDurationMs", "cwd", "gitBranch", "attributionSkill", "attributionPlugin",
)
TOKEN_KEYS = (
    "input_tokens", "output_tokens", "cache_creation_input_tokens",
    "cache_read_input_tokens", "cache_creation", "output_tokens_details",
    "speed", "inference_geo",
)
COST_KEYS = (
    "totalCostUSD", "totalAPIDuration", "totalAPIDurationWithoutRetries",
    "totalToolDuration", "totalLinesAdded", "totalLinesRemoved", "totalDuration",
)
COMPACT_KEYS = ("trigger", "preTokens", "postTokens", "cumulativeDroppedTokens", "durationMs")
AGY_KEYS = (
    "step_index", "source", "type", "status", "created_at", "model",
    "input_tokens", "cache_read_tokens", "output_tokens",
)
CODEX_META_KEYS = (
    "id", "session_id", "sessionId", "parent_thread_id", "forked_from_id",
    "cwd", "agent_nickname", "agent_role", "history_mode",
)
CODEX_TOKEN_INFO_KEYS = (
    "total_token_usage", "last_token_usage",
    "last_usage_includes_reasoning", "model_context_window", "rate_limits",
)
DSH_HEADER_KEYS = (
    "type", "version", "id", "createdAt", "isSeeded",
    "delegationDepth", "cwd", "parentSession", "origin", "agentPreset",
)
DSH_USAGE_KEYS = (
    "inputTokens", "outputTokens", "cacheReadTokens",
    "cacheWriteTokens", "reasoningTokens", "totalTokens",
)
SYNTHETIC = (
    "[request interrupted",
    "this session is being continued from a previous conversation",
)
SYNTHETIC_TAGS = (
    "<system-reminder", "<command-name>", "<command-message>",
    "<local-command-stdout>", "<local-command-caveat>",
)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def pick(row, keys):
    return {k: row[k] for k in keys if k in row}


def prompt_text(content):
    if isinstance(content, list):
        content = "".join(
            b["text"] for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
    text = content.strip() if isinstance(content, str) else ""
    low = text.lower()
    return "" if low.startswith(SYNTHETIC) or any(t in low for t in SYNTHETIC_TAGS) else text


def slim_claude(rows, is_subagent):
    seen = {}
    for r in rows:
        kind, msg = r.get("type"), r.get("message")
        if kind == "cost-state":
            yield {"type": kind, **pick(r, COST_KEYS)}
        elif kind == "system" and r.get("subtype") == "compact_boundary":
            yield {
                "type": kind,
                "subtype": r["subtype"],
                **pick(r, ("timestamp",)),
                "compactMetadata": pick(r.get("compactMetadata") or {}, COMPACT_KEYS),
            }
        elif not isinstance(msg, dict):
            continue
        elif isinstance(msg.get("usage"), dict):
            yield {
                "type": kind,
                **pick(r, USAGE_KEYS),
                "message": {
                    **pick(msg, ("id", "role", "model")),
                    "usage": pick(msg["usage"], TOKEN_KEYS),
                },
            }
        elif kind == "user" and not (is_subagent or r.get("isMeta") or r.get("isSidechain")):
            text = prompt_text(msg.get("content"))
            if text:
                n = seen.setdefault(text, len(seen) + 1)
                yield {
                    "type": kind,
                    **pick(r, ("timestamp", "cwd", "gitBranch")),
                    "message": {"role": "user", "content": "[prompt {}]".format(n)},
                }


def slim_agy(rows):
    for r in rows:
        out = pick(r, AGY_KEYS)
        calls = r.get("tool_calls")
        if isinstance(calls, list):
            out["tool_calls"] = [
                {"name": c["name"]} for c in calls
                if isinstance(c, dict) and c.get("name") == "invoke_subagent"
            ]
        yield out


def _codex_effort_fields(payload):
    out = {}
    if "effort" in payload:
        out["effort"] = payload["effort"]
    cm = payload.get("collaboration_mode")
    if isinstance(cm, dict) and isinstance(cm.get("settings"), dict) and "reasoning_effort" in cm["settings"]:
        out["collaboration_mode"] = {"settings": {"reasoning_effort": cm["settings"]["reasoning_effort"]}}
    ts = payload.get("thread_settings")
    if isinstance(ts, dict):
        t_out = {}
        if "reasoning_effort" in ts:
            t_out["reasoning_effort"] = ts["reasoning_effort"]
        tcm = ts.get("collaboration_mode")
        if isinstance(tcm, dict) and isinstance(tcm.get("settings"), dict) and "reasoning_effort" in tcm["settings"]:
            t_out["collaboration_mode"] = {"settings": {"reasoning_effort": tcm["settings"]["reasoning_effort"]}}
        if t_out:
            out["thread_settings"] = t_out
    item = payload.get("item")
    if isinstance(item, dict) and "reasoning_effort" in item:
        out["item"] = {"reasoning_effort": item["reasoning_effort"]}
    return out


def slim_codex(rows):
    for r in rows:
        kind, payload = r.get("type"), r.get("payload")
        if not isinstance(payload, dict):
            continue
        base = pick(r, ("timestamp", "type"))
        if kind == "session_meta":
            p = pick(payload, CODEX_META_KEYS)
            if isinstance(payload.get("git"), dict):
                g = pick(payload["git"], ("repository_url", "branch"))
                if g:
                    p["git"] = g
            if isinstance(payload.get("history_base"), dict):
                hb = pick(payload["history_base"], ("thread_id", "end_ordinal_exclusive", "end_byte_offset"))
                if hb:
                    p["history_base"] = hb
            src = payload.get("source")
            if isinstance(src, dict) and isinstance(src.get("subagent"), dict):
                sub = pick(src["subagent"], ("other",))
                spawn = src["subagent"].get("thread_spawn")
                if isinstance(spawn, dict):
                    sp = pick(spawn, ("parent_thread_id", "agent_nickname", "agent_role"))
                    if sp:
                        sub["thread_spawn"] = sp
                if sub:
                    p["source"] = {"subagent": sub}
            yield {**base, "payload": p}
        elif kind == "turn_context":
            p = {**pick(payload, ("model",)), **_codex_effort_fields(payload)}
            if p:
                yield {**base, "payload": p}
        elif kind == "event_msg":
            pt = payload.get("type")
            eff = _codex_effort_fields(payload)
            if pt == "token_count":
                p = {"type": pt, **eff}
                if isinstance(payload.get("info"), dict):
                    p["info"] = pick(payload["info"], CODEX_TOKEN_INFO_KEYS)
                if isinstance(payload.get("rate_limits"), dict):
                    p["rate_limits"] = payload["rate_limits"]
                yield {**base, "payload": p}
            elif pt in ("task_started", "task_complete", "context_compacted", "compaction"):
                yield {**base, "payload": {"type": pt, **eff}}
            elif eff:
                yield {**base, "payload": {**pick(payload, ("type",)), **eff}}
        elif kind == "response_item":
            if payload.get("type") == "function_call" and isinstance(payload.get("name"), str):
                yield {**base, "payload": {"type": "function_call", "name": payload["name"]}}


def _dsh_pick_usage(usage):
    if not isinstance(usage, dict):
        return None
    out = {}
    for k in DSH_USAGE_KEYS:
        v = usage.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
    return out or None


def _dsh_stream_usage(stream):
    if not isinstance(stream, list):
        return None
    for idx in range(len(stream) - 1, -1, -1):
        rec = stream[idx]
        if not isinstance(rec, dict) or rec.get("type") != "chunk":
            continue
        chunk = rec.get("chunk")
        if isinstance(chunk, dict) and chunk.get("type") == "usage":
            u = _dsh_pick_usage(chunk.get("usage"))
            if u is not None:
                return u
    return None


def slim_dsh(rows):
    for r in rows:
        kind = r.get("type")
        if kind == "session":
            out = pick(r, DSH_HEADER_KEYS)
            if out:
                yield out
            continue
        data = r.get("data")
        if not isinstance(data, dict):
            continue
        base = pick(r, ("type", "seq", "time"))
        if kind == "working-directory/change":
            cwd = data.get("cwd")
            if isinstance(cwd, str) and cwd:
                yield {**base, "data": {"cwd": cwd}}
        elif kind == "session/end-seed":
            d = {"inherited": True} if data.get("inherited") is True else {}
            yield {**base, "data": d}
        elif kind == "request/header":
            hdr = data.get("header")
            cfg = hdr.get("config") if isinstance(hdr, dict) else None
            if isinstance(cfg, dict):
                c = pick(cfg, ("provider", "model", "reasoningEffort"))
                if c:
                    yield {**base, "data": {"header": {"config": c}}}
        elif kind == "request/context":
            c = pick(data, ("provider", "model"))
            if c:
                yield {**base, "data": c}
        elif kind == "assistant/message":
            usage = _dsh_pick_usage(data.get("usage"))
            if usage is None:
                usage = _dsh_stream_usage(data.get("stream"))
            if usage is None:
                continue
            d = {**pick(data, ("turn", "step")), "usage": usage}
            if data.get("interrupted") is True:
                d["interrupted"] = True
            msg = data.get("message")
            if isinstance(msg, dict):
                m_out = pick(msg, ("id",))
                src = msg.get("source")
                if isinstance(src, dict):
                    s_out = pick(src, ("provider", "model"))
                    if s_out:
                        m_out["source"] = s_out
                if m_out:
                    d["message"] = m_out
            yield {**base, "data": d}
        elif kind == "assistant/attempt":
            usage = _dsh_pick_usage(data.get("usage"))
            if usage is None:
                usage = _dsh_stream_usage(data.get("stream"))
            if usage is None:
                continue
            yield {**base, "data": {**pick(data, ("turn", "step")), "usage": usage}}


def _scan_zstd_frames(buf):
    """Locate complete RFC 8878 Zstandard frames; stop cleanly before a torn tail."""
    frames = []
    offset = 0
    length = len(buf)
    while offset < length:
        start = offset
        if length - offset < 4:
            break
        if buf[offset:offset + 4] != ZSTD_MAGIC:
            return None
        offset += 4
        if offset >= length:
            break
        descriptor = buf[offset]
        offset += 1
        if (descriptor & 24) != 0:
            return None
        content_size_flag = descriptor >> 6
        single_segment = (descriptor & 32) != 0
        checksum = (descriptor & 4) != 0
        dict_flag = descriptor & 3
        dict_bytes = 4 if dict_flag == 3 else dict_flag
        if content_size_flag == 0:
            content_size_bytes = 1 if single_segment else 0
        else:
            content_size_bytes = 1 << content_size_flag
        rem_hdr = (0 if single_segment else 1) + dict_bytes + content_size_bytes
        if length - offset < rem_hdr:
            break
        offset += rem_hdr
        complete = False
        while True:
            if length - offset < 3:
                break
            bh = buf[offset] | (buf[offset + 1] << 8) | (buf[offset + 2] << 16)
            offset += 3
            last_block = (bh & 1) != 0
            block_type = (bh >> 1) & 3
            block_size = bh >> 3
            if block_type == 3:
                return None
            payload_bytes = 1 if block_type == 1 else block_size
            if length - offset < payload_bytes:
                break
            offset += payload_bytes
            if last_block:
                complete = True
                break
        if not complete:
            break
        if checksum:
            if length - offset < 4:
                break
            offset += 4
        frames.append(buf[start:offset])
    return frames


def _decompress_zstd(raw_bytes):
    """Decompress concatenated Zstandard frames using stdlib (Py3.14+), zstandard, zstd CLI, or Node 24+."""
    global _ZSTD_WARNED
    frames = _scan_zstd_frames(raw_bytes)
    if frames is None:
        return None
    if not frames:
        return b""

    # 1) Python 3.14+ stdlib compression.zstd
    try:
        py_zstd = importlib.import_module("compression.zstd")
    except ImportError:
        py_zstd = None
    if py_zstd is not None:
        parts = []
        for frame in frames:
            try:
                parts.append(py_zstd.decompress(frame))
            except Exception:
                return None
        return b"".join(parts)

    # 2) Optional third-party zstandard package
    try:
        ext_zstd = importlib.import_module("zstandard")
    except ImportError:
        ext_zstd = None
    if ext_zstd is not None:
        dctx = ext_zstd.ZstdDecompressor()
        parts = []
        for frame in frames:
            try:
                with dctx.stream_reader(io.BytesIO(frame)) as reader:
                    parts.append(reader.read())
            except Exception:
                return None
        return b"".join(parts)

    # 3) System zstd CLI
    zstd_bin = shutil.which("zstd")
    if zstd_bin:
        proc = subprocess.run(
            [zstd_bin, "-dc"],
            input=b"".join(frames),
            capture_output=True,
        )
        if proc.returncode == 0:
            return proc.stdout

    # 4) Node 24+ built-in node:zlib (available wherever @deepseek-ai/dsh is installed)
    node_bin = shutil.which("node")
    if node_bin:
        framed = bytearray()
        for frame in frames:
            framed.extend(struct.pack("<I", len(frame)))
            framed.extend(frame)
        script = (
            "const fs=require('node:fs'),z=require('node:zlib');"
            "if(typeof z.zstdDecompressSync!=='function')process.exit(2);"
            "const b=fs.readFileSync(0);let o=0;"
            "while(o+4<=b.length){const n=b.readUInt32LE(o);o+=4;"
            "process.stdout.write(z.zstdDecompressSync(b.subarray(o,o+n)));o+=n;}"
        )
        proc = subprocess.run(
            [node_bin, "-e", script],
            input=bytes(framed),
            capture_output=True,
        )
        if proc.returncode == 0:
            return proc.stdout

    if not _ZSTD_WARNED:
        _ZSTD_WARNED = True
        log("warning: cannot decompress dsh .zstd session logs (need Python 3.14+, zstandard, zstd, or Node 24+)")
    return None


def dsh_generation_version(filename):
    """Return non-negative generation integer for a canonical dsh session filename, or None."""
    m = DSH_FILE_RE.match(filename)
    if not m:
        return None
    return int(m.group(1)) if m.group(1) is not None else 0


def is_dsh_session_rel(rel):
    """Enforce dsh session layout: <project-dir>/<session-dir>/session[.vN].jsonl[.zstd]."""
    parts = rel.parts
    return len(parts) == 3 and dsh_generation_version(parts[2]) is not None


def dsh_canonical_rel(rel):
    """Normalize sanitized output path by stripping trailing .zstd suffix."""
    name = rel.name
    if name.endswith(".zstd"):
        return rel.parent / name[:-5]
    return rel


def parse_jsonl(stream):
    for line in stream:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def is_agy_transcript_rel(rel):
    """Enforce growthjack.claude-code-usage 2.6.3 depth-1 layout: <conv>/.system_generated/logs/transcript.jsonl."""
    parts = rel.parts
    return (
        len(parts) == 4
        and parts[1] == ".system_generated"
        and parts[2] == "logs"
        and parts[3] == "transcript.jsonl"
    )


def slim_bytes(provider, rel, stream):
    """Return sanitized UTF-8 JSONL bytes or None if path is not allowed."""
    if not rel.parts or ".." in rel.parts or rel.is_absolute():
        return None
    if provider == "claude":
        if rel.name.endswith(".meta.json"):
            gen = (pick(r, ("agentType",)) for r in parse_jsonl(stream))
        elif rel.suffix == ".jsonl":
            sub = "subagents" in rel.parts
            gen = slim_claude(parse_jsonl(stream), sub)
        else:
            return None
    elif provider == "agy":
        if not is_agy_transcript_rel(rel):
            return None
        gen = slim_agy(parse_jsonl(stream))
    elif provider == "codex":
        if rel.suffix != ".jsonl" or rel.parts[0] not in CODEX_SUBDIRS:
            return None
        gen = slim_codex(parse_jsonl(stream))
    elif provider == "dsh":
        if not is_dsh_session_rel(rel):
            return None
        raw = stream.read()
        if isinstance(raw, str):
            raw_bytes = raw.encode("utf-8")
        else:
            raw_bytes = raw
        if raw_bytes.startswith(ZSTD_MAGIC):
            decoded = _decompress_zstd(raw_bytes)
            if decoded is None:
                return None
            raw_bytes = decoded
        elif rel.name.endswith(".zstd") and raw_bytes:
            return None
        gen = slim_dsh(parse_jsonl(io.BytesIO(raw_bytes)))
    else:
        return None

    buf = io.StringIO()
    for row in gen:
        buf.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return buf.getvalue().encode("utf-8")


def parse_since(value):
    if not value:
        return None
    dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_only(value):
    if not value:
        return set(PROVIDERS)
    items = {x.strip().lower() for x in value.split(",") if x.strip()}
    aliases = {
        "antigravity": "agy",
        "claude-code": "claude",
        "openai": "codex",
        "deepseek": "dsh",
        "deepseek-harness": "dsh",
    }
    normalized = {aliases.get(x, x) for x in items}
    bad = normalized - set(PROVIDERS)
    if bad:
        raise ValueError(
            "Unknown provider(s): {}. Choose from: claude, agy, codex, dsh".format(", ".join(sorted(bad)))
        )
    return normalized


def tar_mtime_ns(member):
    pax_mtime = member.pax_headers.get("mtime") if getattr(member, "pax_headers", None) else None
    if pax_mtime:
        try:
            return int(round(float(pax_mtime) * 1_000_000_000))
        except ValueError:
            pass
    return int(member.mtime) * 1_000_000_000


def add_tar_bytes(tar, arcname, data, mtime_ns):
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mtime = int(mtime_ns // 1_000_000_000)
    info.pax_headers = {"mtime": "{:.9f}".format(mtime_ns / 1_000_000_000)}
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def iter_folder_sources(src_home, selected, dsh_home=None):
    src_home = Path(src_home)
    if "claude" in selected:
        root = src_home / ".claude" / "projects"
        if root.is_dir():
            for p in sorted(root.rglob("*.json*")):
                if p.is_file():
                    rel = p.relative_to(root)
                    if rel.suffix == ".jsonl" or rel.name.endswith(".meta.json"):
                        yield "claude", rel, p.stat().st_mtime_ns, p
    if "agy" in selected:
        for app in AGY_APPS:
            root = src_home / ".gemini" / app / "brain"
            if root.is_dir():
                for p in sorted(root.rglob("transcript.jsonl")):
                    if p.is_file():
                        rel = p.relative_to(root)
                        if is_agy_transcript_rel(rel):
                            yield "agy", rel, p.stat().st_mtime_ns, p
    if "codex" in selected:
        for sub in CODEX_SUBDIRS:
            root = src_home / ".codex" / sub
            if root.is_dir():
                for p in sorted(root.rglob("*.jsonl")):
                    if p.is_file():
                        yield "codex", Path(sub) / p.relative_to(root), p.stat().st_mtime_ns, p
    if "dsh" in selected:
        dsh_root = (Path(dsh_home).expanduser() if dsh_home else (src_home / ".dsh")) / "sessions"
        if dsh_root.is_dir():
            best = {}  # (proj, sess) -> (ver, mtime_ns, rel, path)
            for p in sorted(dsh_root.rglob("session*.jsonl*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(dsh_root)
                if not is_dsh_session_rel(rel):
                    continue
                ver = dsh_generation_version(rel.name)
                mtime_ns = p.stat().st_mtime_ns
                key = (rel.parts[0], rel.parts[1])
                prev = best.get(key)
                if prev is None or (ver, mtime_ns) > (prev[0], prev[1]):
                    best[key] = (ver, mtime_ns, dsh_canonical_rel(rel), p)
            for key in sorted(best):
                _, mtime_ns, canon_rel, p = best[key]
                yield "dsh", canon_rel, mtime_ns, p


def iter_docker_sources(selected, volumes=None):
    if shutil.which("docker") is None:
        log("skipped docker volumes: docker command not found")
        return

    vol_map = {
        "claude": CLAUDE_VOLUME,
        "agy": AGY_VOLUME,
        "codex": CODEX_VOLUME,
        "dsh": DSH_VOLUME,
    }
    if volumes:
        vol_map.update(volumes)

    specs = []
    if "claude" in selected:
        specs.append(("claude", vol_map["claude"], ["projects"], False))
    if "agy" in selected:
        specs.append(("agy", vol_map["agy"], ["{}/brain".format(a) for a in AGY_APPS], False))
    if "codex" in selected:
        specs.append(("codex", vol_map["codex"], list(CODEX_SUBDIRS), True))
    if "dsh" in selected:
        specs.append(("dsh", vol_map["dsh"], ["sessions"], False))

    for provider, volume, roots, keep_root in specs:
        if subprocess.run(["docker", "volume", "inspect", volume], capture_output=True).returncode != 0:
            log("skipped docker volume {}: not found or Docker unavailable".format(volume))
            continue
        script = 'cd /src && for d in "$@"; do [ -d "$d" ] && echo "$d"; done | tar -cf - -T -'
        proc = subprocess.Popen(
            [
                "docker", "run", "--rm", "--network", "none", "--user", "1000:1000",
                "-v", "{}:/src:ro".format(volume), "busybox", "sh", "-c", script, "_", *roots,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        dsh_best = {}  # (proj, sess) -> (ver, mtime_ns, canon_rel, raw_bytes)
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                for m in tar:
                    root = next((r for r in roots if m.name.startswith(r + "/")), None)
                    if not (m.isfile() and root):
                        continue
                    rel = Path(m.name) if keep_root else Path(m.name).relative_to(root)
                    if provider == "agy" and not is_agy_transcript_rel(rel):
                        continue
                    if provider == "dsh":
                        if not is_dsh_session_rel(rel):
                            continue
                        fobj = tar.extractfile(m)
                        if fobj is None:
                            continue
                        ver = dsh_generation_version(rel.name)
                        mtime_ns = tar_mtime_ns(m)
                        key = (rel.parts[0], rel.parts[1])
                        prev = dsh_best.get(key)
                        if prev is None or (ver, mtime_ns) > (prev[0], prev[1]):
                            dsh_best[key] = (ver, mtime_ns, dsh_canonical_rel(rel), fobj.read())
                        continue
                    fobj = tar.extractfile(m)
                    if fobj is None:
                        continue
                    yield provider, rel, tar_mtime_ns(m), fobj
        finally:
            if proc.stdout is not None:
                proc.stdout.read()
                proc.stdout.close()
            rc = proc.wait()
            err = ""
            if proc.stderr is not None:
                err = proc.stderr.read().decode("utf-8", errors="replace").strip()
                proc.stderr.close()
            if rc != 0:
                log("warning: reading docker volume {} failed: {}".format(volume, err))
        for key in sorted(dsh_best):
            _, mtime_ns, canon_rel, raw_bytes = dsh_best[key]
            yield "dsh", canon_rel, mtime_ns, io.BytesIO(raw_bytes)


def _write_gzip_atomic(out_path, tmp_tar):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), prefix=".{}.".format(out_path.name), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as raw_out:
            with gzip.GzipFile(fileobj=raw_out, mode="wb") as gz:
                while True:
                    chunk = tmp_tar.read(65536)
                    if not chunk:
                        break
                    gz.write(chunk)
        os.replace(tmp_name, out_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def export_bundle(
    src_home,
    out_path=None,
    to_stdout=False,
    label=None,
    only=None,
    since=None,
    include_docker=False,
    dry_run=False,
    volumes=None,
    dsh_home=None,
):
    if to_stdout and out_path:
        raise ValueError("Use either --stdout or --out, not both.")
    src_home = Path(src_home).expanduser()
    selected = parse_only(only)
    since_ts = parse_since(since)
    label = label or socket.gethostname()
    now_iso = datetime.now(timezone.utc).isoformat()

    resolved_out = None
    if not to_stdout and not dry_run:
        if out_path:
            resolved_out = Path(out_path).expanduser()
        else:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            resolved_out = Path("agent-usage-{}-{}.tar.gz".format(label, stamp))

    winners = {}  # arcname -> (mtime_ns, digest, raw_size, data, provider, rel_str)

    def handle_one(provider, rel, mtime_ns, src_obj):
        mtime_ns = int(mtime_ns)
        if since_ts is not None and (mtime_ns / 1_000_000_000) < since_ts:
            return
        arcname = "{}/{}".format(provider, rel.as_posix())
        prev = winners.get(arcname)
        if prev is not None and mtime_ns <= prev[0]:
            return
        if isinstance(src_obj, Path):
            raw_size = src_obj.stat().st_size
            with open(src_obj, "rb") as f:
                data = slim_bytes(provider, rel, f)
        else:
            raw_buf = src_obj.read()
            raw_size = len(raw_buf)
            data = slim_bytes(provider, rel, io.BytesIO(raw_buf))
        if data is None:
            return
        digest = hashlib.sha256(data).hexdigest()
        winners[arcname] = (mtime_ns, digest, raw_size, data, provider, rel.as_posix())

    for provider, rel, mtime_ns, path in iter_folder_sources(src_home, selected, dsh_home=dsh_home):
        handle_one(provider, rel, mtime_ns, path)
    if include_docker:
        for provider, rel, mtime_ns, fobj in iter_docker_sources(selected, volumes=volumes):
            handle_one(provider, rel, mtime_ns, fobj)

    counts = {p: 0 for p in PROVIDERS}
    raw_bytes = 0
    slim_total = 0
    for _, (_, _, rsize, data, provider, _) in winners.items():
        counts[provider] += 1
        raw_bytes += rsize
        slim_total += len(data)

    if dry_run:
        log("[dry-run] label={} source={}".format(label, src_home))
        log(
            "  would export: claude={}, agy={}, codex={}, dsh={}".format(
                counts["claude"], counts["agy"], counts["codex"], counts["dsh"]
            )
        )
        log("  raw={:.1f} KiB -> sanitized={:.1f} KiB".format(raw_bytes / 1024.0, slim_total / 1024.0))
        return {"counts": counts, "raw_bytes": raw_bytes, "slim_bytes": slim_total, "out_path": None}

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "hostname": socket.gethostname(),
        "created_at": now_iso,
        "providers": sorted(selected),
        "files": [
            {
                "arcname": arcname,
                "provider": prov,
                "relpath": rel_str,
                "mtime": int(mtime_ns // 1_000_000_000),
                "mtime_ns": mtime_ns,
                "size": len(data),
                "sha256": digest,
            }
            for arcname, (mtime_ns, digest, _, data, prov, rel_str) in sorted(winners.items())
        ],
    }

    with tempfile.TemporaryFile() as tmp_tar:
        with tarfile.open(fileobj=tmp_tar, mode="w", format=tarfile.PAX_FORMAT) as tar:
            add_tar_bytes(
                tar,
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                time.time_ns(),
            )
            for arcname in sorted(winners):
                mtime_ns, _, _, data, _, _ = winners[arcname]
                add_tar_bytes(tar, arcname, data, mtime_ns)

        tmp_tar.seek(0)
        if to_stdout:
            with gzip.GzipFile(fileobj=sys.stdout.buffer, mode="wb") as gz:
                while True:
                    chunk = tmp_tar.read(65536)
                    if not chunk:
                        break
                    gz.write(chunk)
            sys.stdout.buffer.flush()
        else:
            _write_gzip_atomic(resolved_out, tmp_tar)
            log("Exported bundle: {}".format(resolved_out))

    ratio = (1.0 - slim_total / raw_bytes) * 100.0 if raw_bytes > 0 else 0.0
    log(
        "Summary (label={}): claude={}, agy={}, codex={}, dsh={} | raw={:.1f} KiB -> sanitized={:.1f} KiB ({:.1f}% smaller)".format(
            label, counts["claude"], counts["agy"], counts["codex"], counts["dsh"],
            raw_bytes / 1024.0, slim_total / 1024.0, ratio,
        )
    )
    return {"counts": counts, "raw_bytes": raw_bytes, "slim_bytes": slim_total, "out_path": resolved_out}


def build_parser():
    ap = argparse.ArgumentParser(
        description="Export sanitized Claude Code / Antigravity / Codex / DeepSeek Harness (dsh) usage data as a PAX tar.gz bundle."
    )
    sub = ap.add_subparsers(dest="command", required=True)
    p_exp = sub.add_parser("export", help="Produce a sanitized .tar.gz bundle.")
    p_exp.add_argument("-o", "--out", help="Output .tar.gz path (default: agent-usage-<label>-<timestamp>.tar.gz).")
    p_exp.add_argument("--stdout", action="store_true", help="Write .tar.gz to stdout (logs go to stderr).")
    p_exp.add_argument("--label", help="Source machine label stored in manifest (default: hostname).")
    p_exp.add_argument("--home", default=str(Path.home()), help="Source home directory (default: $HOME).")
    p_exp.add_argument("--dsh-home", help="Override DeepSeek Harness home directory (default: <home>/.dsh).")
    p_exp.add_argument("--only", help="Comma-separated providers: claude,agy,codex,dsh")
    p_exp.add_argument("--since", help="Only include files modified on/after YYYY-MM-DD (UTC).")
    p_exp.add_argument("--include-docker", action="store_true", help="Also scan local Docker config volumes.")
    p_exp.add_argument("--claude-volume", help="Override Claude Docker volume name.")
    p_exp.add_argument("--agy-volume", help="Override Antigravity Docker volume name.")
    p_exp.add_argument("--codex-volume", help="Override Codex Docker volume name.")
    p_exp.add_argument("--dsh-volume", help="Override DeepSeek Harness Docker volume name.")
    p_exp.add_argument("--dry-run", action="store_true", help="Count files/sizes without writing output.")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "export":
        volumes = {}
        if args.claude_volume:
            volumes["claude"] = args.claude_volume
        if args.agy_volume:
            volumes["agy"] = args.agy_volume
        if args.codex_volume:
            volumes["codex"] = args.codex_volume
        if args.dsh_volume:
            volumes["dsh"] = args.dsh_volume
        try:
            export_bundle(
                src_home=args.home,
                out_path=args.out,
                to_stdout=args.stdout,
                label=args.label,
                only=args.only,
                since=args.since,
                include_docker=args.include_docker,
                dry_run=args.dry_run,
                volumes=volumes or None,
                dsh_home=args.dsh_home,
            )
        except ValueError as exc:
            raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
