# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24650 - the handler exercise graph test keeps its own time limit."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_GRAPH_TEST = Path(__file__).with_name(
    "test_handler_exercise_generated_event_per_handler.py"
)


def test_graph_test_carries_its_own_time_limit() -> None:
    assert (
        "pytestmark = [pytest.mark.unit, pytest.mark.timeout(900)]\n"
        in _GRAPH_TEST.read_text(encoding="utf-8")
    )
