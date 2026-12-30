# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The user-runtime destination change carries no marker comments."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[3]
_FILES = (
    _ROOT
    / "src/omnimarket/nodes/node_delegation_orchestrator/dispatchers/dispatcher_routing_decision.py",
    _ROOT / "tests/unit/delegation/test_user_runtime_destination_omn27599.py",
)

_MARKER = re.compile(
    "#\\s*(" + "|".join(["type:\\s*ign" + "ore", "no" + "qa", "prag" + "ma"]) + ")"
)


@pytest.mark.unit
@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.name)
def test_file_carries_no_marker_comments(path: Path) -> None:
    offenders = [
        f"line {n}: {line.strip()}"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _MARKER.search(line)
    ]
    assert not offenders, offenders
