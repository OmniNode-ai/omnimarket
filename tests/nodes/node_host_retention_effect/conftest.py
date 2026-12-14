"""Fixtures shared by the host retention tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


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
