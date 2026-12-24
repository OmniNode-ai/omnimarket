# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files that together are the onex TUI, for the tests (OMN-26620 AC203).

``cli_tui`` was one file, and each part of it still looks up what a test replaces, such as
the stored sign-in: a part left out would read this machine's own.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui

__all__ = ["FILES", "in_every_part", "modules", "monkeypatch", "source"]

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
