"""The throwaway folder an agent works in, and the check that what it quotes is really there."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path, PurePosixPath

from roundtable.context import tracked_files
from roundtable.evidence import Source, locate, text_source
from roundtable.providers import DATA
from roundtable.target import Target

# An agent must not pick up this repo's agent instructions: they describe the review process and who takes part.
AGENT_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md")
AGENT_DIRS = (".agents", ".agent", ".claude", ".gemini")


def export_workspace(checkout: Path, workspace: Path, target: Target, findings: list[dict[str, str]] | None = None, *,
                     with_code: bool) -> None:
    """A copy of the tracked files: no git data, ignored secrets, reviews, other plans or agent rules."""
    for name in tracked_files(checkout) if with_code else []:
        path = PurePosixPath(name)
        if path.name in AGENT_FILES or any(part in AGENT_DIRS for part in path.parts):
            continue
        (workspace / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout / name, workspace / name)
    data = workspace / DATA
    data.mkdir()
    (data / target.filename).write_text(target.text, encoding="utf-8")
    if target.task:
        (data / "task.md").write_text(target.task, encoding="utf-8")
    if findings is not None:
        (data / "findings.json").write_text(json.dumps(findings, ensure_ascii=False, indent=1), encoding="utf-8")


def find_quote(name: str, quote: str, workspace: Path, target: list[Source]) -> str | None:
    """Where a quote really is: in the file the agent named, or in the target."""
    name = name.replace("\\", "/")  # an agent on Windows cites src\\a.py
    for root in {workspace.as_posix(), workspace.resolve().as_posix()}:
        name = name.removeprefix(f"{root}/")
    name = re.sub(r":\d+(-\d+)?$", "", name).removeprefix("./")
    path = (workspace / name).resolve()
    sources = []
    # DATA also holds the findings under judgement, and an opinion is not evidence for itself
    if path.is_relative_to(workspace.resolve()) and not path.is_relative_to(workspace.resolve() / DATA):
        try:
            sources = [text_source(name, path.read_text(encoding="utf-8"))]
        except (OSError, UnicodeDecodeError):
            sources = []
    return locate(quote, sources + target)
