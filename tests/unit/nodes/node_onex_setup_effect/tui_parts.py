# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files that together are the onex TUI, for the tests (OMN-26620 AC203).

``cli_tui`` was one file, and each part of it still looks up what a test replaces, such as
the stored sign-in: a part left out would read this machine's own.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from textual.app import App

from omnimarket.nodes.node_onex_setup_effect import cli_tui

__all__ = [
    "FILES",
    "in_every_part",
    "modules",
    "monkeypatch",
    "source",
    "tasks_begin_at_once",
]

_NODE = Path(cli_tui.__file__).parent
#: ``cli_tui.py`` and what it was divided into.
FILES: tuple[Path, ...] = (
    _NODE / "cli_tui.py",
    *(path for path in sorted(_NODE.glob("tui_*.py")) if path.stem != "tui_terminal"),
)


def source() -> str:
    """The text of all of them, one after another."""
    return "\n".join(path.read_text(encoding="utf-8") for path in FILES)


def modules() -> Iterator[ModuleType]:
    """Each of them, as it is in use."""
    package = cli_tui.__name__.rpartition(".")[0]
    for path in FILES:
        yield importlib.import_module(f"{package}.{path.stem}")


def in_every_part(replace: Callable[..., None]) -> Callable[..., None]:
    """``replace`` a name of ``cli_tui`` in each part that has it, and anything else as before."""

    def everywhere(target: Any, name: Any, *value: Any, **how: Any) -> None:
        if isinstance(target, str) and target.rpartition(".")[0] == cli_tui.__name__:
            target, name, value = cli_tui, target.rpartition(".")[2], (name, *value)
        found = [part for part in modules() if target is cli_tui and name in vars(part)]
        for one in found or [target]:
            replace(one, name, *value, **how)

    return everywhere


@pytest.fixture
def monkeypatch(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """pytest's own, but a name replaced in ``cli_tui`` is replaced in every part of the TUI."""
    monkeypatch.setattr(monkeypatch, "setattr", in_every_part(monkeypatch.setattr))
    return monkeypatch


@pytest.fixture(autouse=True)
def tasks_begin_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test starts tasks as the real onex TUI does. Textual's ``App.run`` has every new
    task do its first step at once, and ``App.run_test`` leaves that out: what ends within
    that step, such as a refused task, was then only seen by someone who used onex."""
    run_test = App.run_test

    @contextlib.asynccontextmanager
    async def as_in_a_terminal(
        self: App[Any], *args: Any, **how: Any
    ) -> AsyncIterator[Any]:
        loop = asyncio.get_running_loop()
        before = loop.get_task_factory()
        loop.set_task_factory(asyncio.eager_task_factory)
        try:
            async with run_test(self, *args, **how) as pilot:
                yield pilot
        finally:
            loop.set_task_factory(before)

    monkeypatch.setattr(App, "run_test", as_in_a_terminal)
