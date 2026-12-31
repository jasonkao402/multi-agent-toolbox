"""One-way local sync from Docker volumes, WSL/Linux $HOME, and optional Windows host."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import time
from pathlib import Path

from vibe_token import exporter, storage
from vibe_token.config import Config


def _dst_for(cfg: Config, provider: str) -> Path:
    if provider == "claude":
        return cfg.claude_dst
    if provider == "agy":
        return cfg.agy_dst
    if provider == "codex":
        return cfg.codex_dst
    if provider == "dsh":
        return cfg.resolved_dsh_dst
    raise ValueError(f"Unknown provider: {provider}")


def load_source_map(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError):
        pass
    return {}


def save_source_map(path: Path, mapping: dict[str, str]) -> None:
    payload = (json.dumps(dict(sorted(mapping.items())), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    storage.atomic_write_bytes(path, payload)


def _save_one(
    cfg: Config,
    provider: str,
    rel: Path,
    mtime_ns: int,
    src_obj: Path | io.IOBase,
    source_label: str,
    env_label: str,
    seen_primary: dict[tuple[str, str], str],
    source_map: dict[str, str],
    dry_run: bool,
) -> tuple[int, bool, bool]:
    """Return (updated, collided, map_changed)."""
    if ".." in rel.parts or not rel.parts or rel.is_absolute():
        return 0, False, False
    if provider == "claude":
        if not (rel.suffix == ".jsonl" or rel.name.endswith(".meta.json")):
            return 0, False, False
    elif provider == "agy":
        if not exporter.is_agy_transcript_rel(rel):
            return 0, False, False
    elif provider == "codex":
        if rel.suffix != ".jsonl" or rel.parts[0] not in exporter.CODEX_SUBDIRS:
            return 0, False, False
    elif provider == "dsh":
        if not exporter.is_dsh_session_rel(rel):
            return 0, False, False
        rel = exporter.dsh_canonical_rel(rel)
    else:
        return 0, False, False

    mtime_ns = int(mtime_ns)
    dst_root = _dst_for(cfg, provider)
    primary = dst_root / rel
    alt = dst_root / storage.collision_rel(provider, rel, source_label)
    pkey = (provider, rel.as_posix())
    prev_src = seen_primary.get(pkey)
    same_src_this_run = prev_src is None or prev_src == source_label

    # Fast path: unchanged mtime_ns on primary for the same source when no isolated sibling exists.
    if same_src_this_run and primary.exists() and not alt.exists() and primary.stat().st_mtime_ns == mtime_ns:
        seen_primary.setdefault(pkey, source_label)
        map_key = f"{provider}/{rel.as_posix()}"
        map_changed = source_map.get(map_key) != env_label
        source_map[map_key] = env_label
        return 0, False, map_changed

    if isinstance(src_obj, Path):
        with open(src_obj, "rb") as f:
            new_data = exporter.slim_bytes(provider, rel, f)
    else:
        new_data = exporter.slim_bytes(provider, rel, src_obj)
    if new_data is None:
        return 0, False, False

    actual_rel, dst, collided = storage.resolve_target(provider, dst_root, rel, source_label, new_data)
    seen_primary.setdefault(pkey, source_label)
    map_key = f"{provider}/{actual_rel.as_posix()}"
    map_changed = source_map.get(map_key) != env_label
    source_map[map_key] = env_label

    new_sha = hashlib.sha256(new_data).hexdigest()
    if dst.exists():
        dst_stat = dst.stat()
        if dst_stat.st_size == len(new_data) and storage.file_sha256(dst) == new_sha:
            return 0, collided, map_changed

    if collided:
        print(
            f"collision detected for {provider}/{rel.as_posix()} ({source_label}); "
            f"isolating to {actual_rel.as_posix()}",
            file=sys.stderr,
        )

    if not dry_run:
        write_mtime_ns = mtime_ns
        if time.time_ns() - write_mtime_ns < 5_000_000_000:
            write_mtime_ns -= 1_000_000_000
        storage.atomic_write_bytes(dst, new_data, write_mtime_ns)
    return 1, collided, map_changed


def run_sync(
    cfg: Config,
    wsl_home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, int | bool]:
    """Run one-way local sync into cfg destinations and update source_map.json."""
    home = Path.home() if wsl_home is None else Path(wsl_home).expanduser()

    def _do_sync() -> dict[str, int | bool]:
        seen_primary: dict[tuple[str, str], str] = {}
        source_map = load_source_map(cfg.source_map_file)
        map_dirty = False
        counts = {"claude": 0, "agy": 0, "codex": 0, "dsh": 0}
        collisions = 0

        def _record(provider: str, rel: Path, mtime_ns: int, src_obj: Path | io.IOBase, src_label: str, env_label: str) -> None:
            nonlocal collisions, map_dirty
            upd, col, changed = _save_one(
                cfg, provider, rel, mtime_ns, src_obj, src_label, env_label, seen_primary, source_map, dry_run
            )
            counts[provider] += upd
            if col and upd:
                collisions += 1
            if changed:
                map_dirty = True

        # 1) Docker volumes (Devcontainer)
        dev_labels = {"claude": "dev_claude", "agy": "dev_agy", "codex": "dev_codex", "dsh": "dev_dsh"}
        for provider, rel, mtime_ns, fobj in exporter.iter_docker_sources(
            set(exporter.PROVIDERS), volumes=cfg.docker_volumes
        ):
            _record(provider, rel, mtime_ns, fobj, dev_labels[provider], "Devcontainer")

        # 2) WSL / Linux home (agy, codex & dsh; claude_dst is already ~/.claude/projects by default)
        local_dsh_home = cfg.dsh_home if wsl_home is None else None
        for provider, rel, mtime_ns, path in exporter.iter_folder_sources(
            home, {"agy", "codex", "dsh"}, dsh_home=local_dsh_home
        ):
            _record(provider, rel, mtime_ns, path, "wsl", "WSL")

        # 3) Optional Windows host home (skipped cleanly when unset or missing)
        if cfg.win_home is not None and cfg.win_home.is_dir():
            for provider, rel, mtime_ns, path in exporter.iter_folder_sources(cfg.win_home, set(exporter.PROVIDERS)):
                _record(provider, rel, mtime_ns, path, "win", "Win Host")

        if not dry_run and (map_dirty or (source_map and not cfg.source_map_file.exists())):
            save_source_map(cfg.source_map_file, source_map)

        prefix = "[dry-run] " if dry_run else ""
        print(
            f"{prefix}updated files: claude {counts['claude']}, "
            f"antigravity {counts['agy']}, codex {counts['codex']}, dsh {counts['dsh']}"
        )
        return {
            "skipped_locked": False,
            "claude": counts["claude"],
            "agy": counts["agy"],
            "codex": counts["codex"],
            "dsh": counts["dsh"],
            "collisions": collisions,
        }

    if dry_run:
        return _do_sync()

    with storage.acquire_lock(cfg.lock_file, blocking=False) as acquired:
        if not acquired:
            print("skipped: another sync/import holds the usage lock")
            return {"skipped_locked": True, "claude": 0, "agy": 0, "codex": 0, "dsh": 0, "collisions": 0}
        return _do_sync()
