# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue's names and the plan step's names in one place, for the tests that read both (OMN-28592)."""

from __future__ import annotations

import inspect
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_sent_lines import (
    CONFLICT_REASON,
    HELD_REASON,
    judge_sent_line,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueBounds,
    ModelLaneQueueLine,
    ModelLaneQueuePlan,
    ModelLaneQueueSettings,
    SendReader,
    read_lines,
    retire_line,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    launch_tick as _launch_tick,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    plan_lines as plan_tick,
)


def launch_tick(*args: Any, **more: Any) -> Any:
    """The launch step for tests that are not about the reading of the record: the last look before a second start
    finds what the plan found."""
    if "last_look" in inspect.signature(_launch_tick).parameters:
        more.setdefault("last_look", lambda *_: True)
    return _launch_tick(*args, **more)


__all__ = [
    "CONFLICT_REASON",
    "HELD_REASON",
    "ModelLaneQueueBounds",
    "ModelLaneQueueLine",
    "ModelLaneQueuePlan",
    "ModelLaneQueueSettings",
    "SendReader",
    "judge_sent_line",
    "launch_tick",
    "plan_tick",
    "read_lines",
    "retire_line",
]
