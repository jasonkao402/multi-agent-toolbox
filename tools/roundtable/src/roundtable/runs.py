"""One folder per run under .roundtable/runs/. Files are written once; only meta.json is updated."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from roundtable.config import RoundtableError
from roundtable.context import Context, tracked_files
from roundtable.target import Target

HOME = ".roundtable"
SCHEMA = "roundtable.run.v2"


def dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def code_fingerprint(checkout: Path) -> str:
    """Tells at judging time whether the code is still what the reviewers saw."""
    digest = hashlib.sha256()
    for name in tracked_files(checkout):
        digest.update(f"{name}\0".encode())
        digest.update(hashlib.sha256((checkout / name).read_bytes()).digest())
    return digest.hexdigest()


class Run:
    def __init__(self, path: Path, meta: dict[str, Any]) -> None:
        self.path, self.meta = path, meta

    @classmethod
    def create(cls, main: Path, target: Target, context: Context, baseline: dict[str, Any] | None,
               meta: dict[str, Any]) -> Run:
        home = main / HOME
        home.mkdir(exist_ok=True)
        ignore = home / ".gitignore"
        if not ignore.exists():  # the folder hides itself, so the repo's own .gitignore stays untouched
            ignore.write_text("*\n", encoding="utf-8")
        now = datetime.now().astimezone()
        base = f"{now:%Y%m%d-%H%M%S}-{target.slug}"
        path, n = home / "runs" / base, 1
        while path.exists():
            n += 1
            path = home / "runs" / f"{base}-{n}"
        path.mkdir(parents=True)
        run = cls(path, {"schema": SCHEMA, "id": path.name, "created": now.isoformat(timespec="seconds"), "repo": main.name,
                         "target": {"kind": target.kind, "label": target.label, "task": target.task_label,
                                    "title": target.title},
                         "context_files": [name for name, _ in context.files], **meta, "requests": []})
        run.write(target.filename, target.text)
        if target.task:
            run.write("task.md", target.task)
        run.write("context.json", dump({"listing": context.listing, "files": context.files}))
        if baseline is not None:
            run.write("baseline.json", dump(baseline))
        run.save_meta()
        return run

    @classmethod
    def load(cls, main: Path, name: str) -> Run:
        """`name` is a run id, or the path of a run folder."""
        path = main / HOME / "runs" / Path(name).name
        try:
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            msg = f"找不到 run：{path}"
            raise RoundtableError(msg) from None
        return cls(path, meta)

    def write(self, name: str, text: str) -> Path:
        path = self.path / name
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path

    def write_failure(self, stem: str, text: str) -> Path:
        """A failure may happen again on a retry, so each one gets its own number."""
        n = len(list(self.path.glob(f"{stem}.failed-*.txt"))) + 1
        return self.write(f"{stem}.failed-{n}.txt", text)

    def save_meta(self) -> None:
        temporary = self.path / "meta.json.tmp"
        temporary.write_text(dump(self.meta), encoding="utf-8")
        temporary.replace(self.path / "meta.json")

    def read_json(self, name: str) -> Any:
        return json.loads((self.path / name).read_text(encoding="utf-8"))

    def target(self) -> Target:
        info = self.meta["target"]
        target = Target(info["kind"], info["label"], "")
        # newline="": a \r inside the reviewed text must not become a line break
        with (self.path / target.filename).open(encoding="utf-8", newline="") as f:
            text = f.read()
        task = (self.path / "task.md").read_text(encoding="utf-8") if info["task"] else ""
        return Target(info["kind"], info["label"], text, task=task, task_label=info["task"])

    def context(self) -> Context:
        data = self.read_json("context.json")
        return Context(data["listing"], [(name, text) for name, text in data["files"]])

    def baseline(self) -> dict[str, Any] | None:
        return self.read_json("baseline.json") if (self.path / "baseline.json").exists() else None

    def reviews(self) -> dict[str, dict[str, Any]]:
        """The answers so far, by reviewer."""
        names = [name for name in self.meta["reviewers"] if (self.path / f"review.{name}.json").exists()]
        return {name: self.read_json(f"review.{name}.json") for name in names}
