# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only file tools offered to a delegated model (OMN-19998).

Two tools, ``list_dir`` and ``read_file``, rooted at one folder (the folder the
caller runs from). A path that resolves outside the root (absolute, ``..`` or a
symlink out) is refused, as are secret files and folders (OMN-28180: the lists in
this node's contract), binary files, files over the size limit and any call past
the call limit. Nothing is written and nothing is run. Every call and
its outcome is returned as a plain dict so the caller can record it.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable
from fnmatch import fnmatchcase
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

_NODE = "omnimarket.nodes.node_llm_delegation_call_effect"

DEFAULT_MAX_FILE_BYTES = 256 * 1024
DEFAULT_MAX_ENTRIES = 200
DEFAULT_MAX_CALLS = 8
_BINARY_SNIFF_BYTES = 8192
_RESULT_CAP_CHARS = 200_000


@cache
def _secret_rules() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The contract's secret names, readable names and secret folders."""
    contract = resources.files(_NODE).joinpath("contract.yaml")
    rules = yaml.safe_load(contract.read_text(encoding="utf-8"))["file_tools"]
    return (
        tuple(rules["secret_names"]),
        tuple(rules["readable_names"]),
        tuple(rules["secret_folders"]),
    )


def _is_secret(path: Path) -> bool:
    """True when ``path``'s name, or a folder it is or is in, is a secret one."""
    names, readable, folders = _secret_rules()
    # casefold, not lower: macOS opens id_rsa for a name spelled with a long s.
    whole = f"/{path.as_posix().strip('/').casefold()}/"
    if any(f"/{folder}/" in whole for folder in folders):
        return True
    name = path.name.casefold()
    # A folder may carry such a name (src/credentials/): only a file is a secret by name.
    if name in readable or path.is_dir():
        return False
    return any(fnmatchcase(name, glob) for glob in names)


def _path_on_disk(folder: Path) -> Path | None:
    """``folder`` by its path on the disk itself, or None when it cannot be told.

    macOS shows the home folders at two paths, and only the system knows the
    longer one, which goes through the volume that holds them.
    """
    if sys.platform != "darwin":
        return folder
    import fcntl  # Windows has none

    with contextlib.suppress(OSError):
        opened = os.open(folder, os.O_RDONLY)
        try:
            # F_GETPATH_NOFIRMLINK in macOS's fcntl.h; Python does not name it.
            said = fcntl.fcntl(opened, 102, bytes(1024))
        finally:
            os.close(opened)
        return Path(os.fsdecode(said.rstrip(b"\0")))
    return None


def _holds(folder: Path, home: Path) -> bool:
    """Whether ``home`` is ``folder``, or is reached from it by its own last names.

    Comparing parents misses the macOS data volume, which holds the home folders but
    is not one of their parents (OMN-28180)."""
    names = home.parts[1:]
    for start in range(len(names) + 1):
        with contextlib.suppress(OSError):
            if folder.joinpath(*names[start:]).samefile(home):
                return True
    return False


def file_tools_root() -> Path | None:
    """The folder the model may read, or None in the home folder or one above it.

    A terminal opens in the home folder, and a model must not be offered all of it
    (OMN-28180). Both ``~`` and the account's own home count, for ``HOME``
    can name another folder. ``samefile`` sees through links and letter case. With no
    home that can be opened, nothing is offered; an empty ``HOME`` reads as ``/``.
    """
    here = Path.cwd()
    named: list[Path] = []
    with contextlib.suppress(RuntimeError):
        named.append(Path("~").expanduser())
    # Windows has no pwd module, and a container user may have no account entry.
    with contextlib.suppress(ImportError, KeyError):
        import pwd

        named.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    # os.path.isdir, for Path.is_dir raises on a folder this user may not open.
    homes = [home.resolve() for home in named if os.path.isdir(home)]
    homes = [home for home in homes if home != Path("/")]
    again = [path for home in homes if (path := _path_on_disk(home))]
    # With a home whose other path is not known, any folder may be above it.
    if not homes or len(again) < len(homes):
        return None
    return None if any(_holds(here, home) for home in homes + again) else here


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
    is asked once more with no tools. A reply in which the server reports an error
    is the final one. Returns the final response and every call.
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
