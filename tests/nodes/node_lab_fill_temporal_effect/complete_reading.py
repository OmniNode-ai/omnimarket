# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan step for tests that are not about the reading of the record (OMN-28592).

The plan step takes no pass without a reader, so this one hands it a complete reading made of the claims and crashes
the test already names.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import Any

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelSendReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)


def reading_of(
    claimed: Collection[str], crashed: Mapping[str, datetime] | None
) -> lane_queue.SendReader:
    """A claim of each claimed lane just after its send, and an end at each crash."""

    def read(sent: Mapping[str, datetime]) -> dict[str, ModelSendReading]:
        return {
            lane: ModelSendReading(
                evidence=ModelStartEvidence(
                    claim_at=at + timedelta(seconds=1) if lane in claimed else None,
                    end_at=(crashed or {}).get(lane),
                    failed_at=None,
                )
            )
            for lane, at in sent.items()
        }

    return read


def plan_tick(
    queue: HandlerFloorFillWorkQueue, **more: Any
) -> lane_queue.ModelLaneQueuePlan:
    if more.get("send_reader") is None:
        more["send_reader"] = reading_of(more.get("claimed", ()), more.get("crashed"))
    return lane_queue.plan_tick(queue, **more)
