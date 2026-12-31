"""Unified CLI entrypoint for vibe-token."""

from __future__ import annotations

import argparse
import sys

from vibe_token import exporter, report, sync, transfer
from vibe_token.config import VibeTokenError, load_config


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="vibe-token",
        description="Sanitized AI agent usage sync, transfer, and terminal reporting CLI (Linux & WSL2).",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="One-way local sync from Docker, WSL/Linux $HOME, and optional win_home.")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview updates without writing files or source_map.json.")

    p_exp = sub.add_parser("export", help="Produce a sanitized PAX tar.gz bundle (schema_version = 2).")
    p_exp.add_argument("-o", "--out", help="Output .tar.gz path (default: agent-usage-<label>-<timestamp>.tar.gz).")
    p_exp.add_argument("--stdout", action="store_true", help="Write .tar.gz to stdout (logs go to stderr).")
    p_exp.add_argument("--label", help="Source machine label stored in manifest (default: hostname).")
    p_exp.add_argument("--home", default=None, help="Source home directory (default: current user's $HOME).")
    p_exp.add_argument("--dsh-home", default=None, help="Override DeepSeek Harness home directory (default: $DSH_HOME or <home>/.dsh).")
    p_exp.add_argument("--only", help="Comma-separated providers: claude,agy,codex,dsh")
    p_exp.add_argument("--since", help="Only include files modified on/after YYYY-MM-DD (UTC).")
    p_exp.add_argument("--include-docker", action="store_true", help="Also scan local Docker config volumes.")
    p_exp.add_argument("--dry-run", action="store_true", help="Count files/sizes without writing output.")

    p_imp = sub.add_parser("import", help="Merge a sanitized .tar.gz bundle into local destinations.")
    p_imp.add_argument("bundle", help="Path to the exported .tar.gz bundle.")
    p_imp.add_argument("--label", help="Override source label recorded in imported_sources.json.")
    p_imp.add_argument("--only", help="Comma-separated providers to import: claude,agy,codex,dsh")
    p_imp.add_argument("--force", action="store_true", help="Overwrite local files even if local is newer.")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview import without writing files.")

    p_pull = sub.add_parser("pull", help="Stream sanitized usage from a remote Linux host via SSH.")
    p_pull.add_argument("target", help="SSH target, e.g. user@hostname")
    p_pull.add_argument("--ssh-bin", default="ssh", help="SSH binary to invoke (e.g. ssh.exe on WSL).")
    p_pull.add_argument("--connect-timeout", type=int, default=10, help="SSH ConnectTimeout in seconds (default: 10).")
    p_pull.add_argument("--batch", action="store_true", help="Non-interactive mode (BatchMode=yes, stdin=DEVNULL).")
    p_pull.add_argument("-p", "--port", type=int, help="SSH port.")
    p_pull.add_argument("-i", "--identity", help="SSH private key path.")
    p_pull.add_argument("--label", help="Source machine label (default: remote hostname).")
    p_pull.add_argument("--remote-home", help="Remote home directory if different from remote $HOME.")
    p_pull.add_argument("--only", help="Comma-separated providers: claude,agy,codex,dsh")
    p_pull.add_argument("--since", help="Only include files modified on/after YYYY-MM-DD (UTC).")
    p_pull.add_argument("--include-docker", action="store_true", help="Also scan Docker config volumes on remote.")
    p_pull.add_argument("--force", action="store_true", help="Overwrite local files even if local is newer.")
    p_pull.add_argument("--dry-run", action="store_true", help="Preview import without writing files.")

    p_rep = sub.add_parser("report", help="Render offline usage trends, rate limits, and health summary.")
    p_rep.add_argument("--since", help="Only include usage on/after YYYY-MM-DD (in active timezone).")
    p_rep.add_argument("--days", type=int, help="Only include the most recent N calendar days.")
    p_rep.add_argument("--tz", help="Override timezone (IANA name or UTC offset like +08:00).")
    p_rep.add_argument("--csv", help="Write UTF-8 BOM CSV report to this path.")
    p_rep.add_argument("--no-color", action="store_true", help="Disable ANSI color codes.")

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config()
        if args.command == "sync":
            sync.run_sync(cfg, dry_run=args.dry_run)
        elif args.command == "export":
            from pathlib import Path

            src_home = args.home if args.home else str(Path.home())
            dsh_home = args.dsh_home if args.dsh_home is not None else (cfg.dsh_home if args.home is None else None)
            exporter.export_bundle(
                src_home=src_home,
                out_path=args.out,
                to_stdout=args.stdout,
                label=args.label,
                only=args.only,
                since=args.since,
                include_docker=args.include_docker,
                dry_run=args.dry_run,
                volumes=cfg.docker_volumes,
                dsh_home=dsh_home,
            )
        elif args.command == "import":
            transfer.import_bundle(
                args.bundle,
                cfg,
                label_override=args.label,
                only=args.only,
                force=args.force,
                dry_run=args.dry_run,
            )
        elif args.command == "pull":
            transfer.pull_from_ssh(
                args.target,
                cfg,
                ssh_bin=args.ssh_bin,
                connect_timeout=args.connect_timeout,
                batch=args.batch,
                port=args.port,
                identity=args.identity,
                label=args.label,
                remote_home=args.remote_home,
                only=args.only,
                since=args.since,
                include_docker=args.include_docker,
                force=args.force,
                dry_run=args.dry_run,
            )
        elif args.command == "report":
            report.run_report(
                cfg,
                since=args.since,
                days=args.days,
                tz_override=args.tz,
                csv_path=args.csv,
                no_color=args.no_color,
            )
    except (VibeTokenError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
