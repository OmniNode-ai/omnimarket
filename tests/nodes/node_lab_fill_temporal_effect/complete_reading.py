# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan step for tests that are not about the reading of the record (OMN-28592).

The plan step takes no pass without a reader, so this one hands it a complete reading made of the claims and crashes
the test already names.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    read_sends,
    stored_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelSendReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)
from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue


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


def full_reader(
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    now: Callable[[], datetime] | None = None,
) -> lane_queue.SendReader:
    """The reading step over a queue that holds nothing yet, then what the plan step reads of it."""

    def read(sent: Mapping[str, datetime]) -> dict[str, ModelSendReading]:
        queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: datetime.now(UTC),
            lease_ttl_seconds=600,
        )
        read_sends(queue, sent, {"seal_seconds": 900, **config}, environ, now)
        # Read from the send up to now for this answer: every row was read after any proof in it.
        return {
            lane: each.model_copy(update={"upto": None})
            for lane, each in stored_reader(queue)(sent).items()
        }

    return read


def plan_tick(
    queue: HandlerFloorFillWorkQueue, **more: Any
) -> lane_queue.ModelLaneQueuePlan:
    if more.get("send_reader") is None:
        more["send_reader"] = reading_of(more.get("claimed", ()), more.get("crashed"))
    return lane_queue.plan_tick(queue, **more)
