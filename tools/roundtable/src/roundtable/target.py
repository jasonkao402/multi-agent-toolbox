"""What gets reviewed: one document or file, the changes since a git ref, or those changes against their task card."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from roundtable.config import REPO_CONFIG, RepoConfig, RoundtableError
from roundtable.context import denied, sendable, tracked_files
from roundtable.repo import git


@dataclass(frozen=True)
class Target:
    kind: str  # "doc" or "diff"
    label: str  # a repo path, or "diff <ref>"
    text: str
    skipped: list[str] = field(default_factory=list)  # changed or new files that are not part of the diff
    task: str = ""  # the task card a diff is checked against
    task_label: str = ""

    @property
    def scope(self) -> str:
        return "task" if self.task else self.kind

    @property
    def title(self) -> str:
        return f"{self.task_label}（{self.label}）" if self.task else self.label

    @property
    def all_text(self) -> str:
        return f"{self.task}\n{self.text}" if self.task else self.text

    @property
    def filename(self) -> str:
        return "target.diff" if self.kind == "diff" else "target.md"

    @property
    def slug(self) -> str:
        document = Path(self.task_label or self.label)
        stem = document.parent.name if document.name == "task.md" else document.stem  # ai/T001_name/task.md
        name = self.label.replace(" ", "-") if self.scope == "diff" else stem
        return re.sub(r"[^\w-]+", "-", name).strip("-")[:40] or "target"


def load_document(name: str, checkout: Path, main: Path, config: RepoConfig) -> Target:
    """Any .md inside the repo (a task card is often ignored by git). Other files are code: tracked and opted in."""
    given = Path(name)
    # task cards usually exist only in the main checkout, also when the work happens in a worktree
    here = [Path.cwd()] if Path.cwd().resolve().is_relative_to(checkout) else []  # not with --repo <another repo>
    candidates = [given] if given.is_absolute() else [root / given for root in (*here, checkout, main)]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        msg = f"找不到標的 {name}"
        raise RoundtableError(msg)
    path = path.resolve()  # the rules below apply to what a symlink points to
    root = next((r for r in (checkout, main) if path.is_relative_to(r)), None)
    if root is None:
        msg = f"標的必須在 repo 裡面：{path}"
        raise RoundtableError(msg)
    relative = path.relative_to(root).as_posix()
    if denied(relative):
        msg = f"不能送出 {relative}：這類檔案可能含有秘鑰"
        raise RoundtableError(msg)
    if path.suffix.lower() != ".md" and not (config.send_code and relative in tracked_files(root)):
        msg = f"不能送出 {relative}：.md 以外的標的必須由 git 追蹤，而且主目錄的 {REPO_CONFIG} 要有 send_code = true"
        raise RoundtableError(msg)
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        msg = f"{relative} 是空的"
        raise RoundtableError(msg)
    return Target("doc", relative, text)


def load_diff(ref: str, checkout: Path, config: RepoConfig) -> Target:
    """Everything since the branch left `ref`, uncommitted changes included. A diff is code: same rules as code."""
    if not config.send_code:
        msg = f"--diff 會送出程式碼，需要主目錄 {REPO_CONFIG} 裡的 send_code = true"
        raise RoundtableError(msg)
    commit = git(checkout, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    base = git(checkout, "merge-base", commit, "HEAD").strip()
    changed = [n for n in git(checkout, "diff", "--name-only", "--no-renames", "-z", base).split("\0") if n]
    tracked = set(tracked_files(checkout))

    def allowed(name: str) -> bool:
        path = checkout / name
        deleted = not path.exists() and not path.is_symlink()
        return name in tracked or (deleted and sendable(name))

    names = [n for n in changed if allowed(n)]
    untracked = [n for n in git(checkout, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
                 if n and sendable(n)]
    skipped = [n for n in changed if n not in names] + [f"{n}（還沒 git add）" for n in untracked]
    if not names:
        msg = f"和 {ref} 相比沒有可以送審的改動" + (f"；略過：{'、'.join(skipped)}" if skipped else "")
        raise RoundtableError(msg)
    # user settings (external diff tools, colours, prefixes) must not change what the parser and reviewers get;
    # whole functions as context, so a reviewer does not have to guess what surrounds a change
    text = git(checkout, "--literal-pathspecs", "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv",
               "--no-color", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "--function-context", base, "--", *names)
    return Target("diff", f"diff {ref}", text, skipped)
