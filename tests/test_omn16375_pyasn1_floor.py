"""OMN-16375: the pyasn1 floor the Dependency Security Scan refuses below.

Each test is the falsifier of one acceptance criterion and fails with the
floor reverted: the lock, the declared specifier and the work-contract
environment pins are read from the tree, never from the installed
interpreter, so a reverted lock reddens them where a stale venv would not.
"""

from __future__ import annotations

import pathlib
import re
import tomllib
from typing import Final

import pytest
import yaml

from omnimarket.handlers.work_contracts.loader import pin_digest

FLOOR: Final[tuple[int, ...]] = (0, 6, 5)
ROOT: Final[pathlib.Path] = pathlib.Path(__file__).resolve().parents[1]
CONTRACTS: Final[pathlib.Path] = (
    ROOT / "src/omnimarket/configs/work_contracts/contracts"
)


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


def test_every_contract_pin_equals_the_lock_that_carries_the_floor() -> None:
    """AC3: the work-contract environment pins follow this lock, floor included."""
    digest = pin_digest(ROOT / "uv.lock")
    assert _version(_locked_pyasn1()) >= FLOOR, (
        "the pinned lock does not carry the floor"
    )
    pinned = 0
    for path in sorted(CONTRACTS.glob("*.yaml")):
        acceptance = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(
            "acceptance"
        ) or {}
        environment = (acceptance.get("spec") or {}).get("environment")
        pins = (
            [environment] if isinstance(environment, dict) else list(environment or [])
        )
        for pin in pins:
            if pin.get("path") != "uv.lock":
                continue
            assert pin.get("sha256") == digest, (
                f"{path.name} pins a stale uv.lock digest"
            )
            pinned += 1
    if pinned < 70:
        pytest.fail(f"only {pinned} contracts pin uv.lock; expected at least 70")
