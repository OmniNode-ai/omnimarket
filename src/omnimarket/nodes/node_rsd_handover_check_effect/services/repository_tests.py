# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which of a repository's tests run before the hand-over (OMN-28204).

The CI selection of one change is up to 20 shards, which one job cannot run. The part chosen here
is always inside that selection: the tests the selector's own map runs for every change or for the
changed path, the changed test files, the tests that name a changed file, and the declared ones.
CI runs the rest.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import yaml

from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
)

ADJACENCY = Path("scripts/ci/test_selection_adjacency.yaml")
DURATIONS = Path("config/test_file_durations.json")
# The cost of a test file with no record, as in the selector's policy (untimed_file_seconds).
_UNTIMED_S = 4.22
# What importing one more test file costs beside its recorded seconds, which hold only its tests.
_IMPORT_S = 3.0
# Files a test may name without testing them: tests themselves, contracts and time records.
_NOT_NAMED = ("tests/", "contracts/", "config/test_file_durations")


class ChosenTests(NamedTuple):
    """``every`` runs for every change, ``changed`` and ``direct`` for this one; ``left`` is left to CI."""

    every: tuple[str, ...]
    changed: tuple[str, ...]
    direct: tuple[str, ...]
    left: tuple[str, ...]


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


def recorded_seconds(root: Path) -> dict[str, float]:
    """The repository's recorded seconds per test file; empty when it keeps none."""
    seconds: dict[str, float] = {}
    for path in (
        root / DURATIONS,
        *sorted((root / DURATIONS.with_suffix(".d")).glob("*.json")),
    ):
        if path.is_file():
            document = json.loads(path.read_text(encoding="utf-8"))
            seconds.update(
                {k: float(v) for k, v in document.items() if isinstance(v, int | float)}
            )
    return seconds


def always_run(root: Path, changed: Sequence[str]) -> set[str]:
    """The paths the selector's map runs for every change, and those a changed path triggers."""
    if not (root / ADJACENCY).is_file():
        return set()
    document = yaml.safe_load((root / ADJACENCY).read_text(encoding="utf-8")) or {}
    paths = set(document.get("always_selected_paths") or ())
    for trigger in document.get("path_triggered_selected_paths") or ():
        if any(
            fnmatchcase(path, pattern)
            for path in changed
            for pattern in trigger["changed_globs"]
        ):
            paths |= set(trigger["selected_paths"])
    return paths


def _files(root: Path, paths: set[str]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        target = root / path
        if target.is_dir():
            found |= {str(p.relative_to(root)) for p in target.rglob("*.py")}
        elif target.is_file():
            found.add(path)
    return {path for path in found if is_test_file(path)}


def _names_of(changed: Sequence[str]) -> list[str]:
    names: list[str] = []
    for path in changed:
        if path.startswith(_NOT_NAMED):
            continue
        names.append(path)
        if path.startswith("src/") and path.endswith(".py"):
            names.append(
                path[4:-3].replace("/", ".").removesuffix(".__init__"),
            )
    return names


def tests_naming(runner: BoundedCommands, changed: Sequence[str]) -> set[str]:
    """The test files that name a changed file by its path or its module, read with ``git grep``."""
    names = _names_of(changed)
    if not names:
        return set()
    patterns = [arg for name in names for arg in ("-e", name)]
    code, output = runner.run(
        [
            "git",
            "-C",
            str(runner.root),
            "grep",
            "-lwF",
            *patterns,
            "--",
            "tests/",
            "src/",
        ],
        "git grep",
    )
    if code not in (0, 1):
        return set()
    return {path for path in output.splitlines() if is_test_file(path)}


def plan_tests(
    runner: BoundedCommands,
    changed: Sequence[str],
    declared: Sequence[str],
    *,
    direct_seconds: float,
    heavy_seconds: float,
) -> ChosenTests:
    """The tests of one change, without a file over ``heavy_seconds`` and within ``direct_seconds``."""
    root = runner.root
    seconds = recorded_seconds(root)
    every = _files(root, always_run(root, changed))
    # A declared test may be one test of a file, so that a slow file costs only that test.
    every |= {test for test in declared if (root / test.split("::")[0]).is_file()}
    edited = _files(root, set(changed)) - every
    named = {
        path
        for path in tests_naming(runner, changed) - every - edited
        if not path.startswith("tests/integration/")
    }
    left = {
        path
        for path in every | edited | named
        if (seconds.get(path, _UNTIMED_S) > heavy_seconds and path not in declared)
        or path.startswith("tests/integration/")
    }
    direct: list[str] = []
    spent = 0.0
    for path in sorted(named - left, key=lambda p: (seconds.get(p, _UNTIMED_S), p)):
        spent += seconds.get(path, _UNTIMED_S) + _IMPORT_S
        if spent > direct_seconds:
            left.add(path)
        else:
            direct.append(path)
    return ChosenTests(
        every=tuple(sorted(every - left)),
        changed=tuple(sorted(edited - left)),
        direct=tuple(sorted(direct)),
        left=tuple(sorted(left)),
    )
