"""omnimarket's uv.lock resolves boto3 and cryptography at or above its declared floors.

The host reconcile builds the dispatch venv from omnibase_infra's lock and
refuses it when a package resolves below a floor omnimarket declares. The
floors are spelled here and checked against this repository's pyproject, so a
floor that moves is caught by the same test that the sibling lock test mirrors.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FLOORS: dict[str, str] = {"boto3": "1.43.0", "cryptography": "50.0.1"}
_FLOOR = re.compile(r"^([A-Za-z0-9_.-]+)\s*(?:\[[^\]]*\])?\s*>=\s*([0-9][0-9.]*)")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def declared_floors(pyproject: dict[str, object], names: set[str]) -> dict[str, str]:
    project = pyproject["project"]
    assert isinstance(project, dict)
    requirements: list[str] = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        requirements.extend(extra)
    found: dict[str, str] = {}
    for requirement in requirements:
        match = _FLOOR.match(requirement.strip())
        if match and match.group(1).lower() in names:
            found[match.group(1).lower()] = match.group(2)
    return found


def lock_violations(lock: dict[str, object], floors: dict[str, str]) -> list[str]:
    packages = lock["package"]
    assert isinstance(packages, list)
    problems: list[str] = []
    for name, floor in floors.items():
        versions = [p["version"] for p in packages if p["name"] == name]
        if not versions:
            problems.append(f"{name}: no entry in the lock")
        problems.extend(
            f"{name} {v} is below the floor {floor}"
            for v in versions
            if _version(v) < _version(floor)
        )
    return problems


def test_declared_floors_are_the_ones_the_lock_test_spells() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert declared_floors(pyproject, set(FLOORS)) == FLOORS


def test_uv_lock_meets_declared_floors() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert lock_violations(lock, FLOORS) == []


def test_lock_below_floor_is_refused_positive_control() -> None:
    stale = {
        "package": [
            {"name": "boto3", "version": "1.42.50"},
            {"name": "cryptography", "version": "50.0.0"},
        ]
    }
    assert lock_violations(stale, FLOORS) == [
        "boto3 1.42.50 is below the floor 1.43.0",
        "cryptography 50.0.0 is below the floor 50.0.1",
    ]
    assert lock_violations({"package": []}, FLOORS) == [
        "boto3: no entry in the lock",
        "cryptography: no entry in the lock",
    ]
