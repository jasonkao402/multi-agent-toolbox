"""Import sanitized PAX tar bundles and pull directly over SSH via in-memory exporter.py."""

from __future__ import annotations

import base64
import hashlib
import json
import shlex
import subprocess
import tarfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from vibe_token import exporter, storage
from vibe_token.config import Config, VibeTokenError


def dst_for(cfg: Config, provider: str, rel: Path) -> Path | None:
    if provider == "claude":
        return cfg.claude_dst / rel
    if provider == "agy":
        return cfg.agy_dst / rel
    if provider == "codex":
        return cfg.codex_dst / rel
    if provider == "dsh":
        return cfg.resolved_dsh_dst / exporter.dsh_canonical_rel(rel)
    return None


def _dst_root(cfg: Config, provider: str) -> Path | None:
    if provider == "claude":
        return cfg.claude_dst
    if provider == "agy":
        return cfg.agy_dst
    if provider == "codex":
        return cfg.codex_dst
    if provider == "dsh":
        return cfg.resolved_dsh_dst
    return None


def load_provenance(path: Path) -> dict[str, Any]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {"sources": {}}


def save_provenance(path: Path, data: dict[str, Any]) -> None:
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    storage.atomic_write_bytes(path, payload)


def import_from_stream(
    fileobj: IO[bytes],
    cfg: Config,
    label_override: str | None = None,
    only: str | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        selected = exporter.parse_only(only)
    except ValueError as exc:
        raise VibeTokenError(str(exc)) from exc

    updated = {p: 0 for p in exporter.PROVIDERS}
    skipped_same = {p: 0 for p in exporter.PROVIDERS}
    skipped_older = {p: 0 for p in exporter.PROVIDERS}
    collisions = 0
    skipped_invalid = 0
    manifest: dict[str, Any] | None = None
    manifest_files: dict[str, dict[str, Any]] = {}
    imported_records: list[tuple[str, str, int]] = []

    with tarfile.open(fileobj=fileobj, mode="r|*") as tar:
        for m in tar:
            if not m.isfile():
                continue
            if m.name == "manifest.json":
                extracted = tar.extractfile(m)
                if extracted is None:
                    continue
                raw = extracted.read()
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict):
                        manifest = parsed
                        for fi in parsed.get("files") or []:
                            if isinstance(fi, dict) and fi.get("arcname"):
                                manifest_files[str(fi["arcname"])] = fi
                except (ValueError, UnicodeDecodeError):
                    manifest = None
                continue

            provider, rel = storage.validate_arcname(m.name)
            if provider is None or rel is None:
                skipped_invalid += 1
                continue
            if provider not in selected:
                continue
            dst_root = _dst_root(cfg, provider)
            if dst_root is None:
                skipped_invalid += 1
                continue
            raw_f = tar.extractfile(m)
            if raw_f is None:
                continue

            # Defense-in-depth: re-sanitize on import using shared exporter logic.
            data = exporter.slim_bytes(provider, rel, raw_f)
            if data is None:
                skipped_invalid += 1
                continue
            target_rel = exporter.dsh_canonical_rel(rel) if provider == "dsh" else rel

            cur_label = (
                label_override
                or (manifest.get("label") if isinstance(manifest, dict) else None)
                or "remote"
            )
            actual_rel, dst, collided = storage.resolve_target(provider, dst_root, target_rel, cur_label, data)
            if collided:
                collisions += 1
                exporter.log(
                    f"  collision: {provider}/{target_rel.as_posix()} -> isolated as {provider}/{actual_rel.as_posix()}"
                )

            fi = manifest_files.get(m.name)
            src_mtime_ns = (
                int(fi["mtime_ns"]) if isinstance(fi, dict) and "mtime_ns" in fi else exporter.tar_mtime_ns(m)
            )
            data_sha = hashlib.sha256(data).hexdigest()

            if dst.exists() and not force:
                dst_stat = dst.stat()
                if dst_stat.st_size == len(data) and storage.file_sha256(dst) == data_sha:
                    skipped_same[provider] += 1
                    continue
                if dst_stat.st_mtime_ns > src_mtime_ns:
                    skipped_older[provider] += 1
                    continue

            if not dry_run:
                storage.atomic_write_bytes(dst, data, src_mtime_ns)
            updated[provider] += 1
            imported_records.append((provider, actual_rel.as_posix(), src_mtime_ns))

    src_label = (
        label_override
        or (manifest.get("label") if isinstance(manifest, dict) else None)
        or "remote"
    )
    if imported_records and not dry_run:
        prov = load_provenance(cfg.provenance_file)
        sources = prov.setdefault("sources", {})
        rec = sources.setdefault(src_label, {"files": {}})
        rec["last_import_at"] = datetime.now(timezone.utc).isoformat()
        if isinstance(manifest, dict) and manifest.get("hostname"):
            rec["hostname"] = manifest["hostname"]
        files_map = rec.setdefault("files", {})
        for provider, rel_str, mtime_ns in imported_records:
            files_map[f"{provider}/{rel_str}"] = int(mtime_ns // 1_000_000_000)
        save_provenance(cfg.provenance_file, prov)

    prefix = "[dry-run] " if dry_run else ""
    exporter.log(f"{prefix}Imported from label={src_label}:")
    for p in exporter.PROVIDERS:
        if p in selected:
            exporter.log(
                f"  {p:6s}: updated={updated[p]}, unchanged={skipped_same[p]}, kept_newer_local={skipped_older[p]}"
            )
    if collisions:
        exporter.log(f"  collisions isolated with label prefix: {collisions}")
    if skipped_invalid:
        exporter.log(f"  skipped invalid/unsupported entries: {skipped_invalid}")

    return {
        "label": src_label,
        "updated": updated,
        "unchanged": skipped_same,
        "kept_newer_local": skipped_older,
        "collisions": collisions,
        "skipped_invalid": skipped_invalid,
        "manifest": manifest,
    }


def _run_with_lock(cfg: Config, dry_run: bool, lock_timeout: float, fn):
    if dry_run:
        return fn()
    try:
        with storage.acquire_lock(cfg.lock_file, blocking=True, timeout=lock_timeout):
            return fn()
    except TimeoutError as exc:
        raise VibeTokenError(str(exc)) from exc


def import_bundle(
    bundle_path: str | Path,
    cfg: Config,
    label_override: str | None = None,
    only: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    lock_timeout: float = 30.0,
) -> dict[str, Any]:
    bundle = Path(bundle_path).expanduser()
    if not bundle.is_file():
        raise VibeTokenError(f"Bundle not found: {bundle}")

    def _run():
        with open(bundle, "rb") as f:
            return import_from_stream(
                f, cfg, label_override=label_override, only=only, force=force, dry_run=dry_run
            )

    return _run_with_lock(cfg, dry_run, lock_timeout, _run)


def build_remote_command(remote_args: list[str], exporter_path: Path | None = None) -> str:
    """Build a shell-agnostic python3 -c command running exporter.py in memory."""
    src_path = Path(exporter.__file__) if exporter_path is None else Path(exporter_path)
    script_bytes = src_path.read_bytes()
    payload = base64.b64encode(zlib.compress(script_bytes, level=9)).decode("ascii")
    loader = (
        "import base64,sys,zlib;"
        f"sys.argv={repr(['exporter.py', *remote_args])};"
        f"src=zlib.decompress(base64.b64decode({repr(payload)}));"
        "ns={'__name__':'__main__','__file__':'exporter.py'};"
        "exec(compile(src,'exporter.py','exec'),ns)"
    )
    return "python3 -c " + shlex.quote(loader)


def pull_from_ssh(
    target: str,
    cfg: Config,
    ssh_bin: str = "ssh",
    connect_timeout: int = 10,
    batch: bool = False,
    port: int | None = None,
    identity: str | None = None,
    label: str | None = None,
    remote_home: str | None = None,
    only: str | None = None,
    since: str | None = None,
    include_docker: bool = False,
    force: bool = False,
    dry_run: bool = False,
    lock_timeout: float = 30.0,
) -> dict[str, Any]:
    remote_args = ["export", "--stdout"]
    if label:
        remote_args += ["--label", label]
    if only:
        remote_args += ["--only", only]
    if since:
        remote_args += ["--since", since]
    if include_docker:
        remote_args += ["--include-docker"]
    if remote_home:
        remote_args += ["--home", remote_home]

    remote_cmd = build_remote_command(remote_args)

    ssh_cmd = [ssh_bin, "-T", "-o", f"ConnectTimeout={connect_timeout}"]
    if batch:
        ssh_cmd += ["-o", "BatchMode=yes"]
    if port:
        ssh_cmd += ["-p", str(port)]
    if identity:
        ssh_cmd += ["-i", str(Path(identity).expanduser())]
    ssh_cmd += [target, remote_cmd]

    exporter.log(f"Pulling sanitized usage from {target} ...")
    stdin_mode = subprocess.DEVNULL if batch else None
    proc = subprocess.Popen(ssh_cmd, stdin=stdin_mode, stdout=subprocess.PIPE)
    tar_err: Exception | None = None
    result: dict[str, Any] = {}
    try:
        assert proc.stdout is not None
        result = _run_with_lock(
            cfg,
            dry_run,
            lock_timeout,
            lambda: import_from_stream(
                proc.stdout, cfg, label_override=label, only=only, force=force, dry_run=dry_run
            ),
        )
    except tarfile.TarError as exc:
        tar_err = exc
    finally:
        if proc.stdout is not None:
            proc.stdout.read()
            proc.stdout.close()
        rc = proc.wait()

    if rc != 0:
        raise VibeTokenError(f"SSH pull failed with exit code {rc}")
    if tar_err is not None:
        raise VibeTokenError(f"Failed to read stream from {target}: {tar_err}")
    return result
