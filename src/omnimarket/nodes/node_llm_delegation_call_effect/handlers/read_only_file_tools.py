# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only file tools offered to a delegated model (OMN-19998).

Two tools, ``list_dir`` and ``read_file``, rooted at one folder (the open
project, see ``file_tools_root``). A path that resolves outside the root (absolute, ``..`` or a
symlink out) is refused, as are secret files and folders (OMN-28180: the lists in
this node's contract), binary files, files over the size limit and any call past
the call limit. Inside an ordinary file the lines with a key or a password
that onex recognises are hidden (OMN-28191). The names in a folder are checked the same way.
Nothing is written and nothing is run. Every call
and its outcome is returned as a plain dict so the caller can record it.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from collections.abc import Callable
from fnmatch import fnmatchcase
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.prompt_rules import RULES, RULES_WITH_FILES

_NODE = "omnimarket.nodes.node_llm_delegation_call_effect"

DEFAULT_MAX_FILE_BYTES = 256 * 1024
DEFAULT_MAX_ENTRIES = 200
DEFAULT_MAX_CALLS = 8
_RESULT_CAP_CHARS = 200_000


@cache
def _rules() -> dict[str, Any]:
    """The contract's secret names, readable names and secret folders, and the time limit."""
    contract = resources.files(_NODE).joinpath("contract.yaml")
    return dict(yaml.safe_load(contract.read_text(encoding="utf-8"))["file_tools"])


def _is_secret(path: Path) -> bool:
    """True when ``path``'s name, or a folder it is or is in, is a secret one."""
    rules = _rules()
    # casefold, not lower: macOS opens id_rsa for a name spelled with a long s.
    whole = f"/{path.as_posix().strip('/').casefold()}/"
    if any(f"/{folder}/" in whole for folder in rules["secret_folders"]):
        return True
    name = path.name.casefold()
    # A folder may carry such a name (src/credentials/): only a file is a secret by name.
    if name in rules["readable_names"] or path.is_dir():
        return False
    return any(fnmatchcase(name, glob) for glob in rules["secret_names"])


def file_tools_root() -> Path | None:
    """The folder the model may read: ``node_open_project_effect`` answers it."""
    from omnimarket.models.open_project import ModelOpenProjectRequest
    from omnimarket.nodes.node_open_project_effect.container.container_open_project import (
        OPEN_PROJECT,
    )

    return OPEN_PROJECT.handle(ModelOpenProjectRequest()).root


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

    def may_read(self, raw: str) -> bool:
        """Whether this is a file here that is no secret; its size and kind are not asked."""
        with contextlib.suppress(ValueError, OSError):
            return self._inside(raw).is_file()
        return False

    def _inside(self, raw: str) -> Path:
        try:
            resolved = (self._root / raw).resolve()
        except RuntimeError as exc:  # links in a circle, before Python 3.13
            raise ValueError("a link that leads nowhere") from exc
        if not resolved.is_relative_to(self._root):
            raise ValueError("path is outside the working folder")
        # Both the path asked for and what it resolves to: a link hides either one.
        asked = Path(os.path.normpath(self._root / raw))
        if _is_secret(asked) or _is_secret(resolved):
            raise ValueError("secret file or folder refused")
        return resolved

    def _open(self, target: Path) -> int:
        """``target`` opened from the root on, one folder after the other.

        ``_inside`` resolved it, so a link on the way came after that check: refused.
        """
        opened = os.open(self._root, os.O_RDONLY)
        for part in target.relative_to(self._root).parts:
            folder = opened
            try:
                # O_NONBLOCK: a pipe in place of the file must not hold the answer.
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                opened = os.open(part, flags, dir_fd=folder)
            finally:
                os.close(folder)
        return opened

    def _list(self, target: Path) -> str:
        if not target.is_dir():
            raise ValueError("not a folder")
        folder = self._open(target)
        try:
            with os.scandir(folder) as entries:
                names = sorted((one.name, _is_folder(one)) for one in entries)
        finally:
            os.close(folder)
        lines = [
            _name_without_secrets(name) + ("/" if is_folder else "")
            for name, is_folder in names[: self.max_entries]
        ]
        if len(names) > self.max_entries:
            lines.append(f"... {len(names) - self.max_entries} more entries not shown")
        return "\n".join(lines)

    def _read(self, target: Path) -> str:
        opened = self._open(target)
        try:
            about = os.fstat(opened)
            if not stat.S_ISREG(about.st_mode):
                raise ValueError("not a file")
            with open(opened, "rb", closefd=False) as file:
                data = file.read(self.max_file_bytes + 1)
        finally:
            os.close(opened)
        if len(data) > self.max_file_bytes:
            raise ValueError(
                f"file is {about.st_size} bytes, over the {self.max_file_bytes} limit"
            )
        # Anywhere: text in two bytes a character can stand behind plain text.
        if b"\x00" in data:
            raise ValueError("binary file refused")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("binary file refused (not UTF-8)") from exc
        # Before the cut: half of a key is not known for one.
        return _without_secrets(text)[:_RESULT_CAP_CHARS]


def _without_secrets(text: str) -> str:
    """``text`` with secrets hidden; refused when that cannot be done."""
    from omnimarket.models.file_secret_hide import (
        ModelFileSecretHideRequest,
    )
    from omnimarket.nodes.node_file_secret_hide_compute.container.container_file_secret_hide import (
        FILE_SECRET_HIDE,
    )

    result = FILE_SECRET_HIDE.handle(
        ModelFileSecretHideRequest(text=text, time_limit=_rules()["check_time_limit"])
    )
    if result.refused:
        raise ValueError(result.refused)
    return result.text


def _is_folder(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError:  # a link in a circle, or into a folder that is closed
        return False


def _name_without_secrets(name: str) -> str:
    try:
        return _without_secrets(name)
    except ValueError:
        return "[onex hid this name]"


def run_tool_loop(
    post: Callable[[dict[str, Any]], Any],
    payload: dict[str, Any],
    tools: ReadOnlyFileTools,
) -> tuple[Any, tuple[dict[str, Any], ...]]:
    """Offer ``tools`` and answer the model's tool calls until it answers in text.

    ``post`` sends one chat-completion payload and returns the transport
    response. Only a request with the tools says that there are any: a model or endpoint
    that refuses the ``tools`` field is asked again with ``payload`` as it came, so it
    still answers in text. One that refuses the key, the model or the balance is not.
    At the call limit the model is asked once more with no tools. A reply in which the
    server reports an error is the final one. Returns the final response and every call.
    """
    messages = [
        {**one, "content": one["content"].replace(RULES, RULES_WITH_FILES)}
        if one.get("role") == "system" and isinstance(one.get("content"), str)
        else one
        for one in payload["messages"]
    ]
    sent = {**payload, "messages": messages, "tools": tools.schemas()}
    recorded: list[dict[str, Any]] = []
    try:
        response = post(sent)
    except Exception as exc:
        # Imported here for the reason that the comment below gives.
        from omnimarket.nodes.node_llm_delegation_call_effect.container.container_ask_again_without import (
            ASK_AGAIN_WITHOUT,
        )

        if not ASK_AGAIN_WITHOUT.handle(exc, payload, "tools"):
            raise
        return post(payload), ()
    # Not at the top: the onex TUI lists a project's files with this module, and starts
    # faster without the inference part.
    from omnimarket.inference.provider_response_error import provider_error_from_body

    while True:
        # An error that comes half way can cut off what the model asks for.
        if provider_error_from_body(response.json_body) is not None:
            return response, tuple(recorded)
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
