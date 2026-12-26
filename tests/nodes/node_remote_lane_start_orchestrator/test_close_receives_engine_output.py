# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start orchestrator sends the engine events and the wall seconds to the close node (OMN-27914).

The close node can only see whether a delegate call happened when it is handed the engine's own events. End to end: the
recorded claude stream a lane produced, its final message, and the TERMINAL row the orchestrator writes, judged by the
ledger's own row grammar.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.models.remote_lane_close import (
    ModelRemoteLaneResult,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
    ModelScriptedTransportScript,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    Rig,
    cells,
    request,
    stream_result,
)

pytestmark = [pytest.mark.unit]

FIXTURES = Path(__file__).parents[1] / "node_remote_lane_close_compute" / "fixtures"
DELEGATE_FIXTURE = "claude_recorded_delegate_events.json"
DELEGATION = "DELEGATION delegated=0 reason=not-attempted:done"
BRIEF = "## 2. Task\n\nDelegation step: draft the tests through onex delegate.\n"


class SpyClose(HandlerRemoteLaneResult):
    """The real close decision, keeping the request it was handed."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ModelRemoteLaneResultRequest] = []

    def handle(self, request: ModelRemoteLaneResultRequest) -> ModelRemoteLaneResult:
        self.requests.append(request)
        return super().handle(request)


def _lines(fixture: str) -> tuple[str, ...]:
    events = json.loads((FIXTURES / "claude_recorded_events.json").read_text())[
        "events"
    ]
    if fixture == DELEGATE_FIXTURE:
        events += json.loads((FIXTURES / "delegate_call_events.json").read_text())[
            "events"
        ]
    return tuple(json.dumps(event) for event in events)


def _terminal(tmp_path: Path, fixture: str, brief: str = BRIEF) -> tuple[SpyClose, str]:
    rig = Rig(
        tmp_path,
        ModelScriptedTransportScript(
            exit_polls=1,
            log_lines=(
                *_lines(fixture),
                stream_result(f"LANE_RESULT outcome=done\n{DELEGATION}"),
            ),
        ),
    )
    spy = SpyClose()
    rig.orchestrator._close = spy
    rig.orchestrator.run(request(brief=brief, engine="claude"))
    [terminal] = rig.ledger_rows("TERMINAL")
    assert all(not grammar.row_refusals(row) for row in rig.executor.attempts)
    return spy, terminal


def test_close_receives_engine_output_the_events_and_wall_seconds_reach_the_close_node(
    tmp_path: Path,
) -> None:
    spy, _ = _terminal(tmp_path, "claude_recorded_events.json")
    [seen] = spy.requests
    assert seen.engine_output is not None
    assert len(seen.engine_output) == 321  # 320 recorded events plus the result event
    assert seen.engine_output[0]["type"] == "assistant"
    assert seen.wall_seconds is not None


def test_close_receives_engine_output_a_lane_that_never_delegated_closes_partial(
    tmp_path: Path,
) -> None:
    _, terminal = _terminal(tmp_path, "claude_recorded_events.json")
    assert cells(terminal)["outcome"] == "partial"
    assert "delegate" in terminal


def test_close_receives_engine_output_a_lane_that_delegated_keeps_its_outcome(
    tmp_path: Path,
) -> None:
    _, terminal = _terminal(tmp_path, DELEGATE_FIXTURE)
    assert cells(terminal)["outcome"] == "done"


def test_close_receives_engine_output_a_brief_without_a_delegation_step_keeps_its_outcome(
    tmp_path: Path,
) -> None:
    _, terminal = _terminal(
        tmp_path, "claude_recorded_events.json", brief="print the host name and stop"
    )
    assert cells(terminal)["outcome"] == "done"


@pytest.mark.parametrize(
    ("fixture", "count"),
    [
        ("claude_recorded_events.json", "0"),
        (DELEGATE_FIXTURE, "1"),
    ],
)
def test_close_receives_engine_output_delegate_calls_cell(
    tmp_path: Path, fixture: str, count: str
) -> None:
    _, terminal = _terminal(tmp_path, fixture)
    assert cells(terminal)["delegate_calls"] == count
