# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused start (no host, or a host's lane cap) waits in the stored queue with no host pin."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
PINNED = "q-a\tOMN-1\tomnimarket\tbox-a\t-\tfix a\\nROUTE: x\\nkind: analysis\tsonnet\n"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    host_state_delay_seconds=1800,
)


class _Lab:
    def __init__(self) -> None:
        self.now = T0
        self.sent_to: list[str] = []
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(PINNED))

    def pass_(
        self,
        run: str,
        answer: tuple[int, str],
        *,
        host_state: Mapping[str, tuple[datetime, str]] | None = None,
        runner_refused: Mapping[str, tuple[datetime, int, str]] | None = None,
    ) -> lane_queue.ModelLaneQueuePlan:
        planned = lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=1,
            claimed=set(),
            now=self.now,
            bounds=BOUNDS,
            host_state=host_state,
            runner_refused=runner_refused,
            places=HandlerQueuePlaces(),
        )

        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.sent_to.append(line.host)
            return answer

        lane_queue.launch_tick(
            planned,
            self.queue,
            place,
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
        )
        return planned

    def stored_host(self) -> str:
        return (self.queue.document("q-a") or "").split("\t")[3]


def test_a_start_refused_with_no_host_is_stored_with_no_pin() -> None:
    lab = _Lab()
    lab.pass_("run-1", (75, "NOT-PLACED lane=q-a exit=75"))
    lab.now = T0 + timedelta(seconds=600)
    lab.pass_("run-2", (0, "PLACED"))
    assert lab.stored_host() == "lab"
    assert lab.sent_to == ["box-a", "lab"]


def test_a_start_the_host_refused_after_the_send_is_stored_with_no_pin() -> None:
    """The lane was answered placed, and the host's cap or start check then refused it (no CLAIM)."""
    lab = _Lab()
    lab.pass_("run-1", (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=300)
    lab.pass_(
        "run-2",
        (0, "PLACED"),
        host_state={"q-a": (T0 + timedelta(seconds=60), "lane-cap-refused")},
    )
    assert lab.stored_host() == "lab"
    assert lab.sent_to == ["box-a", "lab"]


def test_a_runner_refusal_with_no_host_is_stored_with_no_pin() -> None:
    lab = _Lab()
    lab.pass_("run-1", (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=300)
    lab.pass_(
        "run-2",
        (0, "PLACED"),
        runner_refused={"q-a": (T0 + timedelta(seconds=60), 75, "exit=75")},
    )
    assert lab.stored_host() == "lab"


def test_a_refusal_of_the_line_s_own_brief_keeps_its_pin() -> None:
    lab = _Lab()
    lab.pass_("run-1", (3, "REFUSED SITE-UNDECLARED the line"))
    assert lab.stored_host() == "box-a"
    lab.now = T0 + timedelta(seconds=600)
    lab.pass_("run-2", (0, "PLACED"))
    assert lab.stored_host() == "box-a"
