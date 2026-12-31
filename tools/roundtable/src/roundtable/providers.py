"""Agents that can review or judge. A provider gets a prepared folder and a prompt, and returns an answer that fits the schema.

To add one: write a class with the two members of Provider and list it in PROVIDERS."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from roundtable.config import RoundtableError

DATA = "_roundtable"  # the folder in the workspace that holds the target, the schema and, for a judge, the findings


DEFAULT_TIMEOUT_MINUTES = 20


@dataclass
class Reply:
    output: Any = None  # not validated yet
    raw: str = ""  # kept when the answer is unusable
    error: str = ""
    usage: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


class Provider(Protocol):
    default_model: str

    def run(self, workspace: Path, prompt: str, schema: dict[str, Any], model: str, timeout_minutes: float) -> Reply:
        """One run that may read every file in `workspace`. Raises RoundtableError when there is no answer at all."""
        ...


class Agy:
    """The official Antigravity CLI, headless. It uses the subscription quota, so the cost is 0."""

    default_model = "gemini-2.5-pro-high"

    def run(self, workspace: Path, prompt: str, schema: dict[str, Any], model: str, timeout_minutes: float) -> Reply:
        agy = shutil.which("agy")  # also finds agy.cmd, which a bare name would not on Windows
        if not agy:
            msg = "找不到 agy 指令"
            raise RoundtableError(msg)
        # the schema goes in a file: shells and .cmd shims on Windows drop the quotes of inline JSON
        schema_file = workspace / DATA / "schema.json"
        schema_file.write_text(json.dumps(schema), encoding="utf-8")
        # accept-edits, not the headless default `auto`: that one also lets the agent read files outside the workspace
        command = [agy, "-p", prompt, "--model", model, "--mode", "accept-edits", "--output-format", "json",
                   "--json-schema", str(schema_file), "--print-timeout", f"{timeout_minutes:g}m"]
        try:
            result = subprocess.run(command, cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    encoding="utf-8", check=False, timeout=timeout_minutes * 60 + 60)
        except subprocess.TimeoutExpired:
            msg = f"agy 超過 {timeout_minutes:g} 分鐘沒有結束"
            raise RoundtableError(msg) from None
        try:
            return self.parse(json.loads(result.stdout), result.stdout)
        except json.JSONDecodeError:
            msg = f"agy 沒有輸出 JSON（exit {result.returncode}）：{(result.stderr or result.stdout).strip()[:300]}"
            raise RoundtableError(msg) from None

    @staticmethod
    def parse(envelope: dict[str, Any], raw: str) -> Reply:
        u = envelope.get("usage") or {}  # output_tokens already includes thinking
        reply = Reply(envelope.get("structured_output"), raw, usage={
            "prompt_tokens": u.get("input_tokens", 0), "completion_tokens": u.get("output_tokens", 0),
            "cached_tokens": u.get("cache_read_tokens", 0), "cost": 0.0})
        if envelope.get("status") != "SUCCESS":
            reply.error = f"agy 回報 {envelope.get('status')}：{str(envelope.get('error', ''))[:300]}"
        if denied := envelope.get("denied_actions"):
            reply.notes.append(f"agy 有動作被拒絕：{json.dumps(denied, ensure_ascii=False)[:300]}")
        return reply


PROVIDERS: dict[str, type[Provider]] = {"agy": Agy}


def load_provider(name: str) -> Provider:
    if name not in PROVIDERS:
        msg = f"provider 只能是 {' / '.join(PROVIDERS)}：{name!r}"
        raise RoundtableError(msg)
    return PROVIDERS[name]()
