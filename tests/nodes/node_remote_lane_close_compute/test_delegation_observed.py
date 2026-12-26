# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The close node marks a finishing lane partial when its engine output holds no delegate call (OMN-27914).

A lane whose brief carries a delegation step and which declared ``delegated=0`` with ``not-attempted:<status>`` closes ``partial`` when the engine's own tool calls hold no ``onex delegate`` run. Events are the recorded claude stream plus one authored delegate call.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.remote_lane_close import (
    ModelRemoteLaneResult,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent / "fixtures"
DELEGATE_FIXTURE = "claude_recorded_delegate_events.json"


def _load_events(filename: str) -> tuple[dict[str, Any], ...]:
    """The recorded claude events; the delegate fixture appends one authored delegate call to them."""
    recorded = json.loads((_FIXTURES / "claude_recorded_events.json").read_text())
    events: list[dict[str, Any]] = list(recorded["events"])
    if filename == DELEGATE_FIXTURE:
        events += json.loads((_FIXTURES / "delegate_call_events.json").read_text())[
            "events"
        ]
    return tuple(events)


def close(
    final_message: str,
    engine: str = "claude",
    brief: str = "",
    engine_output: tuple[dict[str, Any], ...] | None = None,
    wall_seconds: float | None = None,
) -> ModelRemoteLaneResult:
    return HandlerRemoteLaneResult().handle(
        ModelRemoteLaneResultRequest(
            engine_exit_code=0,
            final_message=final_message,
            engine=engine,
            brief=brief,
            engine_output=engine_output,
            wall_seconds=wall_seconds,
        )
    )


# ---------------------------------------------------------------------------
# 1. Brief declares a delegation step but no delegate call was made
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["done", "handed-off"])
def test_brief_declares_delegation_step_but_no_delegate_call(outcome: str) -> None:
    brief = "Some instructions.\nDelegation step: draft the tests through onex delegate\nMore info."
    final_message = f"LANE_RESULT outcome={outcome}\nDELEGATION delegated=0 reason=not-attempted:{outcome}"
    events = _load_events("claude_recorded_events.json")

    result = close(
        final_message=final_message,
        brief=brief,
        engine_output=events,
    )

    assert result.outcome == "partial"
    assert result.problem is not None
    assert "delegate" in result.problem.lower()


# ---------------------------------------------------------------------------
# 2. engine_output contains an assistant tool_use Bash event with "onex delegate"
# ---------------------------------------------------------------------------


def test_delegate_call_present_keeps_outcome_done() -> None:
    final_message = "LANE_RESULT outcome=done\nDELEGATION delegated=1 runs=8ee9b339-9e43-45ab-b174-8b08bd712e75"
    events = _load_events(DELEGATE_FIXTURE)

    result = close(
        final_message=final_message,
        engine_output=events,
    )

    assert result.outcome == "done"
    assert result.problem is None


# ---------------------------------------------------------------------------
# 3. Brief with no delegation step
# ---------------------------------------------------------------------------


def test_brief_without_delegation_step_keeps_outcome_done() -> None:
    brief = "Just do the usual work, no special steps."
    final_message = (
        "LANE_RESULT outcome=done\nDELEGATION delegated=0 reason=not-attempted:done"
    )
    events = _load_events("claude_recorded_events.json")

    result = close(
        final_message=final_message,
        brief=brief,
        engine_output=events,
    )

    assert result.outcome == "done"


# ---------------------------------------------------------------------------
# 4. engine_output is None
# ---------------------------------------------------------------------------


def test_engine_output_none_keeps_outcome_done() -> None:
    final_message = (
        "LANE_RESULT outcome=done\nDELEGATION delegated=0 reason=not-attempted:done"
    )

    result = close(
        final_message=final_message,
        engine_output=None,
    )

    assert result.outcome == "done"


# ---------------------------------------------------------------------------
# 5. Declared outcome partial or blocked stays as declared
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("declared_outcome", ["partial", "blocked"])
def test_declared_partial_or_blocked_stays_as_declared(declared_outcome: str) -> None:
    final_message = f"LANE_RESULT outcome={declared_outcome}\nDELEGATION delegated=0 reason=not-attempted:{declared_outcome}"
    events = _load_events("claude_recorded_events.json")

    result = close(
        final_message=final_message,
        engine_output=events,
    )

    assert result.outcome == declared_outcome


# ---------------------------------------------------------------------------
# 6. ledger_cells["delegate_calls"] reflects actual delegate invocations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fixture_file", "expected_count"),
    [
        ("claude_recorded_events.json", "0"),
        (DELEGATE_FIXTURE, "1"),
    ],
)
def test_ledger_delegate_calls_count(fixture_file: str, expected_count: str) -> None:
    final_message = (
        "LANE_RESULT outcome=done\nDELEGATION delegated=0 reason=not-attempted:done"
    )
    events = _load_events(fixture_file)

    result = close(
        final_message=final_message,
        engine_output=events,
    )

    assert result.ledger_cells["delegate_calls"] == expected_count


def test_ledger_delegate_calls_absent_when_engine_output_is_none() -> None:
    final_message = (
        "LANE_RESULT outcome=done\nDELEGATION delegated=0 reason=not-attempted:done"
    )

    result = close(
        final_message=final_message,
        engine_output=None,
    )

    assert "delegate_calls" not in result.ledger_cells
