"""Local file writes, archive path validation, collision handling and locking."""

import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from vibe_token.exporter import PROVIDERS


def validate_arcname(name):
    if not name or name.startswith("/") or "\\" in name:
        return None, None
    parts = Path(name).parts
    if any(p in ("", ".", "..") for p in parts):
        return None, None
    provider = parts[0]
    if provider not in PROVIDERS or len(parts) < 2:
        return None, None
    return provider, Path(*parts[1:])


def atomic_write_bytes(dst, data, mtime_ns=None):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=".{}.".format(dst.name), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mtime_ns is not None:
            os.utime(tmp_name, ns=(int(mtime_ns), int(mtime_ns)))
        os.replace(tmp_name, dst)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def session_fingerprint(provider, raw_bytes):
    """Return a lightweight session identity tuple to distinguish updates vs collisions."""
    for line in raw_bytes.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if provider == "codex":
            if row.get("type") == "session_meta" and isinstance(row.get("payload"), dict):
                pl = row["payload"]
                sid = pl.get("id") or pl.get("session_id") or pl.get("sessionId")
                if sid:
                    return ("codex", str(sid))
            ts = row.get("timestamp")
            if ts:
                return ("codex_ts", str(ts))
        elif provider == "agy":
            ts = row.get("created_at")
            if ts:
                return ("agy", str(ts))
        elif provider == "claude":
            ts = row.get("timestamp")
            if ts:
                return ("claude", str(ts))
        elif provider == "dsh":
            if row.get("type") == "session" and row.get("id"):
                return ("dsh", str(row["id"]))
            ts = row.get("createdAt") or row.get("time")
            if ts is not None:
                return ("dsh_ts", str(ts))
    return None


def collision_rel(provider, rel, source_label):
    """Namespace relative path compatibly with growthjack.claude-code-usage 2.6.3 scanners."""
    safe_label = "".join(c if (c.isalnum() or c in "-_") else "_" for c in source_label) or "alt"
    parts = rel.parts
    if provider == "claude":
        return Path("{}__{}".format(safe_label, parts[0]), *parts[1:])
    if provider == "agy":
        return Path("{}__{}".format(safe_label, parts[0]), *parts[1:])
    if provider == "codex":
        return Path(parts[0], safe_label, *parts[1:])
    if provider == "dsh":
        return Path("{}__{}".format(safe_label, parts[0]), *parts[1:])
    return rel


def resolve_target(provider, dst_root, rel, source_label, new_data):
    """Return (actual_rel, dst, collided), isolating only on different-session collision."""
    primary = dst_root / rel
    if not primary.exists():
        return rel, primary, False
    new_fp = session_fingerprint(provider, new_data)
    if new_fp is None:
        return rel, primary, False
    try:
        with open(primary, "rb") as f:
            old_head = f.read(65536)
    except OSError:
        return rel, primary, False
    old_fp = session_fingerprint(provider, old_head)
    if old_fp is None or old_fp == new_fp:
        return rel, primary, False
    alt_rel = collision_rel(provider, rel, source_label)
    return alt_rel, dst_root / alt_rel, True


@contextlib.contextmanager
def acquire_lock(lock_path, blocking=False, timeout=30.0):
    """Acquire exclusive advisory flock. Yields True if acquired, False if busy (non-blocking)."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_f:
        if not blocking:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True
            return

        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for lock: {}".format(lock_path))
                time.sleep(0.05)
        yield True
