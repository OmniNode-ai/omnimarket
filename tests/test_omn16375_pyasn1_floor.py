"""OMN-16375: the pyasn1 floor the Dependency Security Scan refuses below.

Each test is the falsifier of one acceptance criterion and fails with the
floor reverted: the lock and the declared specifier are read from the tree, never from the installed
interpreter, so a reverted lock reddens them where a stale venv would not.
"""

from __future__ import annotations

import pathlib
import re
import tomllib
from typing import Final

FLOOR: Final[tuple[int, ...]] = (0, 6, 5)
ROOT: Final[pathlib.Path] = pathlib.Path(__file__).resolve().parents[1]


def _version(raw: str) -> tuple[int, ...]:
    return tuple(int(part) for part in raw.split("."))


def _locked_pyasn1() -> str:
    text = (ROOT / "uv.lock").read_text(encoding="utf-8")
    match = re.search(r'name = "pyasn1"\nversion = "([^"]+)"', text)
    assert match is not None, "uv.lock declares no pyasn1 package"
    return match.group(1)


def test_the_lock_carries_the_pyasn1_floor() -> None:
    """AC1: the resolved pyasn1 is at or above the floor the scanner demands."""
    locked = _locked_pyasn1()
    assert _version(locked) >= FLOOR, f"uv.lock pins pyasn1 {locked}, below {FLOOR}"


def test_pyproject_declares_the_floor() -> None:
    """AC2: the floor is declared, so a relock cannot resolve back below it."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = [
        spec
        for spec in data["project"]["dependencies"]
        if spec.replace("_", "-").startswith("pyasn1")
    ]
    assert declared, "pyproject.toml declares no pyasn1 dependency"
    for spec in declared:
        match = re.search(r">=\s*([0-9][0-9.]*)", spec)
        assert match is not None, f"pyasn1 is declared without a floor: {spec}"
        assert _version(match.group(1)) >= FLOOR, (
            f"declared floor is below {FLOOR}: {spec}"
        )
