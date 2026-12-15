# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The user-runtime destination change carries no suppression comments (the file-shape ratchet refuses growth)."""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[3]
_FILES = (
    _ROOT
    / "src/omnimarket/nodes/node_delegation_orchestrator/dispatchers/dispatcher_routing_decision.py",
    _ROOT / "tests/unit/delegation/test_user_runtime_destination_omn27599.py",
)

# Built from parts so this file carries none of the markers it looks for.
_HASH = "#"
_MARKERS = (f"{_HASH} type: ignore", f"{_HASH} noqa", f"{_HASH} pragma")


@pytest.mark.unit
@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.name)
def test_file_carries_no_suppression_comments(path: Path) -> None:
    offenders = [
        f"line {n}: {line.strip()}"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if any(m in line for m in _MARKERS)
    ]
    assert not offenders, offenders
