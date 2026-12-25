# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pytest plugin read-first loads into each falsifier's own process (OMN-28221).

A passing test that put its own handler in place of the real one proves nothing about the real one. This plugin
records that from what ran, not from the test's words: a method ``handle(self, request)`` defined in a test file
under the worktree and called by code outside the tests. It runs in the target repository's environment, so it
imports the standard library only and omnimarket imports nothing from it.

Read-first names the worktree and the output file as two pytest options. The file receives the line ``armed`` once
the watch is on, then one line per stand-in. A process where the watch cannot start writes nothing, and read-first
reads that as PROCEED.

Not seen: a stand-in that is a mock object or a lambda, one that replaces a method not named ``handle``, and one
that runs in a process the test starts.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path
from types import CodeType

import pytest

_TOOL_IDS = (3, 4, 2)


class _Watch:
    def __init__(self, root: Path, out: Path) -> None:
        self._root = root.resolve()
        self._out = out
        self._seen: set[CodeType] = set()

    def test_path(self, filename: str) -> str | None:
        """The worktree-relative path when ``filename`` is a test file of the worktree."""
        try:
            parts = Path(filename).resolve().relative_to(self._root).parts
        except (OSError, ValueError):
            return None
        if not parts or ".venv" in parts or "site-packages" in parts:
            return None
        name = parts[-1]
        if name.startswith("test_") or name == "conftest.py" or "tests" in parts[:-1]:
            return "/".join(parts)
        return None

    def write(self, line: str) -> None:
        with self._out.open("a", encoding="utf-8") as out:
            out.write(line + "\n")

    def started(self, code: CodeType, offset: int) -> object:
        disable = sys.monitoring.DISABLE
        if (
            code.co_name != "handle"
            or code.co_argcount != 2
            or code.co_varnames[0] != "self"
        ):
            return disable
        path = self.test_path(code.co_filename)
        if path is None or code in self._seen:
            return disable
        # This frame, then the handle that is starting, then its caller: was product code wired to it?
        here = inspect.currentframe()
        handle = here.f_back if here is not None else None
        caller = handle.f_back if handle is not None else None
        if caller is None or self.test_path(caller.f_code.co_filename) is not None:
            return None
        self._seen.add(code)
        self.write(f"{path}:{code.co_qualname}")
        return disable


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--rsd-stand-in-root", default="")
    parser.addoption("--rsd-stand-in-file", default="")


def pytest_configure(config: pytest.Config) -> None:
    monitoring = getattr(sys, "monitoring", None)
    root = config.getoption("--rsd-stand-in-root")
    out = config.getoption("--rsd-stand-in-file")
    if monitoring is None or not root or not out:
        return
    watch = _Watch(Path(root), Path(out))
    for tool_id in _TOOL_IDS:
        if monitoring.get_tool(tool_id) is None:
            monitoring.use_tool_id(tool_id, "rsd-stand-in-watch")
            monitoring.register_callback(
                tool_id, monitoring.events.PY_START, watch.started
            )
            monitoring.set_events(tool_id, monitoring.events.PY_START)
            watch.write("armed")
            return
