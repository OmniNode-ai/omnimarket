# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repeated gap becomes one queue line and leaves the next reading batch (OMN-22478)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.integration_reading import (
    ModelIntegrationReading,
    ModelTriggerNeededRequest,
)
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_trigger_needed import (
    HandlerTriggerNeeded,
)

pytestmark = pytest.mark.unit

GAP = "the change is event-driven with no schedule; nothing has sent it a request"
STEP = "send one smoke request to the command topic"


def reading(number: int, **fields: Any) -> ModelIntegrationReading:
    base: dict[str, Any] = {
        "repository": "omnimarket",
        "number": number,
        "title": "a change",
        "merged_at": "2026-12-13T01:00:00Z",
        "target": "the dev runtime",
        "state": "not_running",
        "gap_class": "needs_unit",
        "gap": GAP,
        "step": STEP,
        "read_at": "2026-12-13T02:00:00Z",
        "origin": "integration-pass:test",
    }
    return ModelIntegrationReading.model_validate({**base, **fields})


def run(
    previous: list[ModelIntegrationReading],
    current: list[ModelIntegrationReading],
    queued: tuple[str, ...] = (),
) -> Any:
    return HandlerTriggerNeeded().handle(
        ModelTriggerNeededRequest(
            previous=tuple(previous), current=tuple(current), already_queued=queued
        )
    )


def test_same_gap_in_two_passes_is_one_line_and_absent_from_next_batch() -> None:
    result = run([reading(1), reading(2)], [reading(1), reading(2, gap="new gap")])
    assert [(t.key, t.line) for t in result.trigger_lines] == [
        ("omnimarket#1", f"trigger needed: {STEP}")
    ]
    assert result.excluded == ("omnimarket#1",)
    assert result.next_batch == ("omnimarket#2",)


def test_changed_gap_stays_in_the_batch() -> None:
    result = run([reading(1)], [reading(1, gap="a different gap")])
    assert result.trigger_lines == ()
    assert result.next_batch == ("omnimarket#1",)


def test_already_queued_is_not_queued_twice_but_stays_excluded() -> None:
    result = run([reading(1)], [reading(1)], queued=("omnimarket#1",))
    assert result.trigger_lines == ()
    assert result.excluded == ("omnimarket#1",)
    assert result.next_batch == ()


def test_running_reading_is_untouched() -> None:
    running = {
        "state": "running",
        "gap_class": "none",
        "gap": "",
        "step": "",
        "running_path": "node_x_effect",
        "running_line": "2026-12-13T02:00Z node_x_effect tick refused 3 rows",
    }
    result = run([reading(1, **running)], [reading(1, **running)])
    assert result.trigger_lines == ()
    assert result.next_batch == ("omnimarket#1",)


def test_whitespace_only_difference_is_the_same_gap() -> None:
    result = run([reading(1)], [reading(1, gap=f"  {GAP.replace(' ', '  ')} ")])
    assert len(result.trigger_lines) == 1
