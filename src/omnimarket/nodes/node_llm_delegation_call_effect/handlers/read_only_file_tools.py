# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only file tools offered to a delegated model (OMN-19998).

Two tools, ``list_dir`` and ``read_file``, rooted at one folder (the folder the
caller runs from). A path that resolves outside the root (absolute, ``..`` or a
symlink out) is refused, as are binary files, files over the size limit and any
call past the call limit. Nothing is written and nothing is run. Every call and
its outcome is returned as a plain dict so the caller can record it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_MAX_FILE_BYTES = 256 * 1024
DEFAULT_MAX_ENTRIES = 200
DEFAULT_MAX_CALLS = 8
_BINARY_SNIFF_BYTES = 8192
_RESULT_CAP_CHARS = 200_000


class ReadOnlyFileTools:
    """The tool schemas and the refusing executor for one root folder."""

    def __init__(
        self,
        root: Path,
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_calls: int = DEFAULT_MAX_CALLS,
    ) -> None:
        self._root = root.resolve()
        self.max_file_bytes = max_file_bytes
        self.max_entries = max_entries
        self.max_calls = max_calls

    def schemas(self) -> list[dict[str, Any]]:
        """OpenAI-compatible tool declarations."""
        path_param = {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path relative to the working folder.",
                }
            },
            "required": ["path"],
        }
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_dir",
                    "description": "List the entries of a folder inside the working folder (read-only).",
                    "parameters": path_param,
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read one UTF-8 text file inside the working folder (read-only).",
                    "parameters": path_param,
                },
            },
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run one tool call; a refusal is data (``ok`` false), never a raise."""
        record: dict[str, Any] = {"name": name, "arguments": arguments}
        try:
            if name not in ("list_dir", "read_file"):
                raise ValueError(f"unknown tool {name!r}")
            raw = arguments.get("path")
            if not isinstance(raw, str) or not raw:
                raise ValueError("path must be a non-empty string")
            target = self._inside(raw)
            result = self._list(target) if name == "list_dir" else self._read(target)
            record.update(ok=True, result=result)
        except (ValueError, OSError) as exc:
            record.update(ok=False, error=str(exc))
        return record

    def call_json(self, name: str, raw_arguments: str) -> dict[str, Any]:
        """As ``call`` for the JSON-string arguments a model sends."""
        try:
            parsed = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            return {
                "name": name,
                "arguments": {},
                "ok": False,
                "error": "arguments are not valid JSON",
            }
        if not isinstance(parsed, dict):
            return {
                "name": name,
                "arguments": {},
                "ok": False,
                "error": "arguments must be an object",
            }
        return self.call(name, parsed)

    def _inside(self, raw: str) -> Path:
        resolved = (self._root / raw).resolve()
        if not resolved.is_relative_to(self._root):
            raise ValueError("path is outside the working folder")
        return resolved

    def _list(self, target: Path) -> str:
        if not target.is_dir():
            raise ValueError("not a folder")
        names = sorted(
            entry.name + ("/" if entry.is_dir() else "") for entry in target.iterdir()
        )
        lines = names[: self.max_entries]
        if len(names) > self.max_entries:
            lines.append(f"... {len(names) - self.max_entries} more entries not shown")
        return "\n".join(lines)

    def _read(self, target: Path) -> str:
        if not target.is_file():
            raise ValueError("not a file")
        size = target.stat().st_size
        if size > self.max_file_bytes:
            raise ValueError(
                f"file is {size} bytes, over the {self.max_file_bytes} limit"
            )
        data = target.read_bytes()
        if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
            raise ValueError("binary file refused")
        try:
            return data.decode("utf-8")[:_RESULT_CAP_CHARS]
        except UnicodeDecodeError as exc:
            raise ValueError("binary file refused (not UTF-8)") from exc


def run_tool_loop(
    post: Callable[[dict[str, Any]], Any],
    payload: dict[str, Any],
    tools: ReadOnlyFileTools,
) -> tuple[Any, tuple[dict[str, Any], ...]]:
    """Offer ``tools`` and answer the model's tool calls until it answers in text.

    ``post`` sends one chat-completion payload and returns the transport
    response. A model or endpoint that refuses the ``tools`` field is asked
    again without it, so it still answers in text. At the call limit the model
    is asked once more with no tools. Returns the final response and every call.
    """
    messages: list[dict[str, Any]] = list(payload["messages"])
    sent = {**payload, "messages": messages, "tools": tools.schemas()}
    recorded: list[dict[str, Any]] = []
    try:
        response = post(sent)
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status not in (400, 404, 422):
            raise
        return post(payload), ()
    while True:
        choices = response.json_body.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        calls = message.get("tool_calls") or []
        if not calls:
            return response, tuple(recorded)
        if len(recorded) + len(calls) > tools.max_calls:
            sent.pop("tools")
            messages.append({"role": "user", "content": _LIMIT_NOTICE})
            return post(sent), tuple(recorded)
        messages.append(message)
        for call in calls:
            function = call.get("function", {})
            done = tools.call_json(
                str(function.get("name", "")), str(function.get("arguments", ""))
            )
            recorded.append(done)
            content = done["result"] if done["ok"] else f"error: {done['error']}"
            messages.append(
                {"role": "tool", "tool_call_id": call.get("id", ""), "content": content}
            )
        response = post(sent)


_LIMIT_NOTICE = (
    "The file tool call limit is reached. Answer now from what you have read."
)
