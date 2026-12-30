# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One no-host or host-fault answer does not stop a launch run; only the contract's count of them in a row does (OMN-28116)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 23, 7, 20, tzinfo=UTC)

PLACED = (0, "PLACED")
NO_HOST = (75, "PLACEMENT status=no-host host=none")
HOST_FAULT = (
    2,
    "PLACEMENT status=prerequisite-unavailable host=none reason=REMOTE-LANE-PREREQUISITE-REFUSED uv",
)
LINE_REFUSED = (3, "REFUSED the line's own brief")


def _bounds() -> lane_queue.ModelLaneQueueBounds:
    """The queue contract's own bounds, one worker so the answers arrive in queue order."""
    contract = yaml.safe_load(
        (Path(fill.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    )

    def found(node: Any) -> dict[str, Any] | None:
        if not isinstance(node, dict):
            return None
        if "max_attempts" in node.get("bounds", {}):
            return dict(node["bounds"])
        return next((hit for child in node.values() if (hit := found(child))), None)

    bounds = found(contract)
    assert bounds is not None
    return lane_queue.ModelLaneQueueBounds.model_validate({**bounds, "max_parallel": 1})


def _run(
    answers: list[tuple[int, str]],
    hosts: list[str] | None = None,
) -> tuple[lane_queue.ModelLaneQueueLaunch, HandlerFloorFillWorkQueue, list[str]]:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    queue.enqueue_documents(
        lane_queue.read_lines(
            "".join(
                f"q-{n}\tOMN-{n}\tomnimarket\t{hosts[n] if hosts else 'lab'}\t-\tfix {n}\\nROUTE: x\\nkind: analysis\tsonnet\n"
                for n in range(len(answers))
            )
        )
    )
    bounds = _bounds()
    plan = plan_tick(
        queue,
        placer="run-1",
        room=len(answers),
        claimed=set(),
        now=T0,
        bounds=bounds,
        places=HandlerQueuePlaces(),
    )
    assert plan.take == tuple(f"q-{n}" for n in range(len(answers)))
    sent: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        sent.append(line.lane)
        return answers[int(line.lane.removeprefix("q-"))]

    launch = lane_queue.launch_tick(
        plan,
        queue,
        place,
        bounds,
        start_by=T0 + timedelta(days=1),
        now=lambda: T0,
    )
    return launch, queue, sent


@pytest.mark.parametrize("answer", [NO_HOST, HOST_FAULT], ids=["no-host", "host-fault"])
def test_one_stop_answer_does_not_stop_the_pass(answer: tuple[int, str]) -> None:
    launch, queue, sent = _run([answer, PLACED, PLACED, PLACED, PLACED, PLACED])
    assert sent == ["q-0", "q-1", "q-2", "q-3", "q-4", "q-5"]
    assert launch.placed == 5
    assert launch.stopped_by == lane_queue.STOPPED_BY_DONE
    refused = queue.row("q-0") or {}
    assert (refused.get("state"), int(str(refused.get("attempts", 0)))) == (
        "released",
        0,
    )


def test_three_stop_answers_in_a_row_stop_the_pass() -> None:
    launch, queue, sent = _run([NO_HOST, HOST_FAULT, NO_HOST, PLACED, PLACED])
    assert sent == ["q-0", "q-1", "q-2"]
    assert launch.stopped_by == lane_queue.STOPPED_BY_HOST
    assert [p.reason for p in launch.placements[3:]] == [lane_queue.RUN_STOPPED] * 2
    for lane in ("q-3", "q-4"):
        row = queue.row(lane) or {}
        assert (row.get("state"), int(str(row.get("attempts", 0)))) == ("released", 0)


def test_a_placed_line_resets_the_count() -> None:
    answers = [NO_HOST, NO_HOST, PLACED, NO_HOST, NO_HOST, PLACED]
    launch, _queue, sent = _run(answers)
    assert len(sent) == len(answers)
    assert launch.placed == 2
    assert launch.stopped_by == lane_queue.STOPPED_BY_DONE


def test_a_refusal_of_a_line_s_own_brief_does_not_reset_the_count() -> None:
    launch, _queue, sent = _run([NO_HOST, NO_HOST, LINE_REFUSED, NO_HOST, PLACED])
    assert sent == ["q-0", "q-1", "q-2", "q-3"]
    assert launch.stopped_by == lane_queue.STOPPED_BY_HOST


def test_no_host_answers_of_host_pinned_lines_do_not_stop_the_pass() -> None:
    """A pinned line asks one host, so its no-host answer says nothing about the hosts the next line may use."""
    launch, queue, sent = _run(
        [NO_HOST, NO_HOST, NO_HOST, PLACED],
        hosts=["pinned-host", "pinned-host", "pinned-host", "lab"],
    )
    assert sent == ["q-0", "q-1", "q-2", "q-3"]
    assert launch.placed == 1
    assert launch.stopped_by == lane_queue.STOPPED_BY_DONE
    row = queue.row("q-0") or {}
    assert (row.get("state"), int(str(row.get("attempts", 0)))) == ("released", 0)


def test_host_faults_of_pinned_lines_still_stop_the_pass() -> None:
    """A host fault is the runner host's, whatever host the line asks for."""
    launch, _queue, sent = _run(
        [HOST_FAULT, HOST_FAULT, HOST_FAULT, PLACED],
        hosts=["pinned-host", "pinned-host", "pinned-host", "lab"],
    )
    assert sent == ["q-0", "q-1", "q-2"]
    assert launch.stopped_by == lane_queue.STOPPED_BY_HOST
