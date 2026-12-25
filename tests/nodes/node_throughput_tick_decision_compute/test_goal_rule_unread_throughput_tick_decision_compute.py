# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26938 AC1: a landing tick whose goal rule read failed prints one MISSING line on the throughput tick.

On 2026-12-05 the landing controller logged GOAL-RULE-UNREAD every tick for two hours and held about 367 pull requests
unlisted; the throughput tick read the same tick receipts and printed nothing. The controller records the cause of a
failed rule read as ``goal_rule_unread`` on its tick receipt; the tick reads it and names it.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_throughput_tick_decision_compute.handlers.handler_throughput_tick_decision import (
    HandlerThroughputTickDecision,
)
from omnimarket.nodes.node_throughput_tick_decision_compute.models.model_throughput_tick_decision import (
    ModelThroughputTickRequest,
    ModelThroughputTickResult,
)

pytestmark = pytest.mark.unit

HANDLER = HandlerThroughputTickDecision()
NOW = "2026-10-09T06:00:00Z"
TICK = {"tick": 5, "ts": "2026-10-09T05:55:00Z", "mode": "act", "status": "OK"}
CAUSE = "OMNIBASE_PATH unset"
WATCHER = {
    "last_tick": "2026-10-09T05:58:00Z",
    "operator": "op",
    "prs": {
        **{
            f"m{i}": {
                "facts": {
                    "repo": "r/a",
                    "state": "MERGED",
                    "merged_at": f"2026-10-09T05:{10 + i}:00Z",
                }
            }
            for i in range(6)
        },
        "o1": {
            "cls": "ready",
            "facts": {"repo": "r/a", "state": "OPEN", "author": "op"},
        },
    },
}


def run(**tick_fields: Any) -> ModelThroughputTickResult:
    return HANDLER.handle(
        ModelThroughputTickRequest.model_validate(
            {
                "now": NOW,
                "launchctl": "loaded",
                "launchctl_stdout": '{ "PID" = 77; };',
                "pid_etime": "02:00",
                "ticks": [{**TICK, **tick_fields}],
                "heartbeat_text": "2026-10-09T05:55:00Z\n",
                "watcher_path": "/w.json",
                "watcher_state": WATCHER,
                "floors_per_repo": {"r/a": 1},
            }
        )
    )


def test_a_tick_whose_goal_rule_read_failed_prints_one_missing_line() -> None:
    result = run(goal_rule_unread=CAUSE)
    named = [line for line in result.lines if "goal-rule-unread" in line]
    assert result.missing == ["goal-rule-unread"]
    assert result.exit_code == 1
    assert len(named) == 1
    assert named[0].startswith("MISSING goal-rule-unread |")
    assert CAUSE in named[0]


@pytest.mark.parametrize("fields", [{}, {"goal_rule_unread": ""}])
def test_a_tick_whose_goal_rule_was_read_prints_no_goal_rule_line(
    fields: dict[str, Any],
) -> None:
    result = run(**fields)
    assert result.missing == []
    assert not [line for line in result.lines if "goal-rule-unread" in line]
