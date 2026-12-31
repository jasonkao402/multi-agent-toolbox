"""Locating the checkout that holds the code, and the main checkout that holds the run folders."""
from __future__ import annotations

import subprocess
from pathlib import Path

from roundtable.config import RoundtableError


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", check=False)
    if result.returncode:
        msg = f"git 失敗：{result.stderr.strip() or ' '.join(args[:3])}"
        raise RoundtableError(msg)
    return result.stdout


def checkout_root(path: Path) -> Path:
    """The worktree `path` is in: its code is what gets reviewed."""
    return Path(git(path, "rev-parse", "--show-toplevel").rstrip("\n")).resolve()


def main_checkout(path: Path) -> Path:
    """Runs and the opt-in file live here, so they outlast a worktree that is removed after merging."""
    first = git(path, "worktree", "list", "--porcelain").splitlines()[0]
    return Path(first.removeprefix("worktree ")).resolve()
