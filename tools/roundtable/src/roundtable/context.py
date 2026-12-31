"""The code that goes out with a target: exactly the files the caller names, and only git-tracked regular files, so
ignored secrets cannot leak."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase  # fnmatch ignores case on Windows
from pathlib import Path, PurePosixPath

from roundtable.config import REPO_CONFIG, RepoConfig, RoundtableError
from roundtable.repo import git

# a tracked file can still be a mistake
DENIED = (".env", ".env.*", "*.pem", "*.key", "*.p12", "id_rsa*", "id_ed25519*", "*.db", "*.sqlite*")
PATH_TOKEN = re.compile(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+")
# The process files: a reviewer that sees a later plan, a verdict or another review is no longer independent.
PROCESS_FILES = ("ai/T[0-9]*/*", "ai/plans/*", "ai/reviews/*", "ai/tasks/*", "ai/HANDOFF.md", "tasks/T*.md", ".roundtable/*")
REGULAR_MODES = ("100644", "100755")


@dataclass
class Context:
    listing: str = ""
    files: list[tuple[str, str]] = field(default_factory=list)
    mentioned: list[str] = field(default_factory=list)  # named by the target but not attached: a hint, never sent

    @property
    def chars(self) -> int:
        return len(self.listing) + sum(len(text) for _, text in self.files)


def denied(name: str) -> bool:
    return any(fnmatchcase(PurePosixPath(name).name.lower(), pattern) for pattern in DENIED)


def is_process_file(name: str) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in PROCESS_FILES)


def sendable(name: str) -> bool:
    return not denied(name) and not is_process_file(name)


def tracked_files(repo: Path) -> list[str]:
    """Regular files in the index: no symlinks, no submodules, nothing that resolves outside the repo."""
    result = []
    for entry in git(repo, "ls-files", "-z", "--stage").split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        path = repo / name
        if (meta.split()[0] in REGULAR_MODES and path.is_file() and path.resolve() == repo / name
                and sendable(name)):
            result.append(name)
    return result


def mentioned_files(text: str, tracked: list[str]) -> list[str]:
    """Tracked files the target names, by full path or by a file name that only one tracked file has.
    Naming a file is not the same as needing it, so this is only used to remind the caller."""
    by_name: dict[str, list[str]] = {}
    for name in tracked:
        by_name.setdefault(PurePosixPath(name).name, []).append(name)
    found: dict[str, None] = {}
    for token in PATH_TOKEN.findall(text):
        path = token.removeprefix("./")
        if path in tracked:
            found[path] = None
        elif "/" not in path and len(by_name.get(path, [])) == 1:
            found[by_name[path][0]] = None
    return list(found)


def build_context(repo: Path, config: RepoConfig, target: str, selected: list[str]) -> Context:
    """Raises when a selected file cannot go out: a review without it would cost a request and miss the point."""
    if not config.send_code:
        if selected:
            msg = f"附上程式檔需要主目錄 {REPO_CONFIG} 裡的 send_code = true"
            raise RoundtableError(msg)
        return Context()
    repo = repo.resolve()
    tracked = tracked_files(repo)
    selected = list(dict.fromkeys(name.removeprefix("./") for name in selected))
    refused = [name for name in selected if name not in tracked]
    if refused:
        msg = f"不能送出 {', '.join(refused)}：只能用相對於 repo 根目錄的路徑，指定 git 有追蹤的一般檔案"
        raise RoundtableError(msg)

    context = Context("\n".join(tracked), mentioned=[n for n in mentioned_files(target, tracked) if n not in selected])
    for name in selected:
        try:
            context.files.append((name, (repo / name).read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            msg = f"{name} 不是 UTF-8 文字檔"
            raise RoundtableError(msg) from None
    if (total := len(target) + context.chars) > config.max_context_chars:
        msg = f"標的、程式碼加檔案清單共 {total} 字元，超過 max_context_chars（{config.max_context_chars}）"
        raise RoundtableError(msg)
    return context
