# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The constants and path readings of the hand-over check's test selection (OMN-28204)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

ADJACENCY = Path("scripts/ci/test_selection_adjacency.yaml")
DURATIONS = Path("config/test_file_durations.json")
# The cost of a test file with no record, as in the selector's policy (untimed_file_seconds).
_UNTIMED_S = 4.22
# What importing one more test file costs beside its recorded seconds, which hold only its tests.
_IMPORT_S = 3.0
# Files a test may name without testing them: tests themselves, contracts and time records.
_NOT_NAMED = ("tests/", "contracts/", "config/test_file_durations")


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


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
