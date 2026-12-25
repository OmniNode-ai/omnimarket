"""Fixtures shared by the host retention tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention,
)


@pytest.fixture(autouse=True)
def gap_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The wait for a busy runner's job to end runs on a clock that moves only when the pass sleeps."""
    now = [0.0]
    monkeypatch.setattr(handler_host_retention, "_monotonic", lambda: now[0])
    monkeypatch.setattr(
        handler_host_retention, "_sleep", lambda s: now.__setitem__(0, now[0] + s)
    )
    return now


@pytest.fixture
def declared_paths_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read each declared path as the row spells it, not as this host's disk resolves it.

    The handler refuses a root that is a symlink or sits under one, reading the real disk. A test that
    checks an example overlay's declarations against the contract bounds asks about the overlay, not
    about the machine it runs on: a runner whose scratch root is a symlink refused the overlay's runner
    roots on a clean tree. The symlink refusal keeps its own tests, which do not use this fixture.
    """
    monkeypatch.setattr(os.path, "realpath", lambda path, **_: os.path.normpath(path))
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
