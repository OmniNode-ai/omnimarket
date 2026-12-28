# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start the launcher's own state refused (STATUS exit=75, no CLAIM) is not a send the line spends."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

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
from tests.nodes.node_lab_fill_temporal_effect.failed_start_reading import (
    every_start_failed,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
QUEUE = "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nkind: analysis\tsonnet\n"
STATUS = "watcher-state-unavailable"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=2,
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


class _SpyQueue(HandlerFloorFillWorkQueue):
    """The work queue, recording the reason of every reopen: the write that puts a sent line back."""

    reasons: list[str]

    def dispose(self, item: str, send_no: int, **change: Any) -> bool:
        if change["state"] == "released":
            self.reasons.append(change["reason"])
        return super().dispose(item, send_no, **change)


class _Lab:
    def __init__(self) -> None:
        self.now = T0
        self.queue = _SpyQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.reasons = []
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))

    @property
    def reasons(self) -> list[str]:
        return self.queue.reasons

    def plan(
        self,
        run: str,
        room: int,
        host_state: Mapping[str, tuple[datetime, str]] | None = None,
        send_reader: lane_queue.SendReader | None = None,
    ) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            self.queue,
            send_reader=send_reader,
            placer=run,
            room=room,
            claimed=set(),
            now=self.now,
            bounds=BOUNDS,
            host_state=host_state,
            places=HandlerQueuePlaces(),
        )

    def send(self, plan: lane_queue.ModelLaneQueuePlan) -> None:
        lane_queue.launch_tick(
            plan,
            self.queue,
            lambda _line: (0, "PLACED"),
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
            # Not about the reading of the record: the last look finds what the plan found.
            last_look=lambda *_: True,
        )

    def row(self) -> dict[str, object]:
        return self.queue.row("q-a") or {}


def test_host_state_end_not_counted() -> None:
    lab = _Lab()
    lab.send(lab.plan("run-1", 1))
    lab.now = T0 + timedelta(seconds=901)
    second = lab.plan("run-2", 1, {"q-a": (T0 + timedelta(seconds=60), STATUS)})
    assert (second.never_started, second.take) == (("q-a",), ("q-a",))
    assert lab.reasons == [f"host-state: {STATUS}"]
    lab.send(second)
    lab.now = T0 + timedelta(seconds=1900)
    third = lab.plan("run-3", 1, {"q-a": (T0 + timedelta(seconds=960), STATUS)})
    assert third.gave_up == ()
    assert third.never_started == ("q-a",)
    assert int(str(lab.row().get("restarts", 0))) == 0


def test_a_host_refusal_is_reopened_on_the_next_pass_not_after_the_claim_grace() -> (
    None
):
    """2026-12-22T11:09Z: ten lines a host had refused waited out the 900 s a lane is given to write its CLAIM."""
    lab = _Lab()
    lab.send(lab.plan("run-1", 1))
    lab.now = T0 + timedelta(seconds=300)
    plan = lab.plan("run-2", 1, {"q-a": (T0 + timedelta(seconds=60), STATUS)})
    assert (plan.never_started, plan.take) == (("q-a",), ("q-a",))


def test_a_long_host_outage_never_uses_up_the_line() -> None:
    lab = _Lab()
    lab.send(lab.plan("run-0", 1))
    waited = []
    for end in range(1, 15):
        placed = lab.now
        lab.now = placed + timedelta(seconds=600)
        plan = lab.plan(
            f"run-{end}", 1, {"q-a": (placed + timedelta(seconds=10), STATUS)}
        )
        assert plan.gave_up == (), end
        assert lab.row()["state"] in ("leased", "released"), end
        assert int(str(lab.row().get("restarts", 0))) == 0
        if plan.take == ():
            waited.append(end)
            assert STATUS in str(lab.row()["reason"])
            lab.now += timedelta(seconds=1801)
            plan = lab.plan(f"run-{end}-late", 1)
        assert plan.take == ("q-a",), end
        lab.send(plan)
    assert waited == [
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
    ]  # from the sixth end in a row it is sent once a delay, not once a pass


def test_plain_never_started_unchanged__a_missing_claim_alone_sends_nothing() -> None:
    """The test below keeps its old meaning with a proven failed start; with no proof the line stays placed."""
    lab = _Lab()
    lab.send(lab.plan("run-1", 1))
    lab.now = T0 + timedelta(seconds=901)
    second = lab.plan("run-2", 1, {})
    assert (second.never_started, second.take, lab.reasons) == ((), (), [])
    assert lab.row()["state"] == "done"


def test_plain_never_started_unchanged() -> None:
    lab = _Lab()
    lab.send(lab.plan("run-1", 1))
    lab.now = T0 + timedelta(seconds=901)
    second = lab.plan("run-2", 1, {}, every_start_failed)
    assert second.never_started == ("q-a",)
    assert lab.reasons == ["never-started"]
    lab.send(second)
    lab.now = T0 + timedelta(seconds=1900)
    third = lab.plan("run-3", 0, {}, every_start_failed)
    assert (third.never_started, third.gave_up) == ((), ("q-a",))
    assert lab.row()["reason"] == "never-started after 2 sends"


def _status(at: datetime, cells: str) -> dict[str, str]:
    return {
        "row_type": "STATUS",
        "row_lane": "q-a",
        "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane=q-a | {cells}",
    }


def test_host_state_recorded_rows(tmp_path: Path) -> None:
    """The two exit 75 STATUS rows a lane wrote with no CLAIM (lane name scrubbed), read the way the plan reads them."""
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    until = T0 + timedelta(seconds=1900)
    rows = [
        _status(
            T0 + timedelta(seconds=60),
            f"status={STATUS} | exit=75 | host=h0 | PR watcher state older than its limit",
        ),
        _status(
            T0 + timedelta(seconds=960),
            f"status={STATUS} | exit=75 | host=h0 | PR watcher state older than its limit",
        ),
        # As the host runner wrote it on 2026-12-22T11:16:36Z for q-startproof202-1055c: no reason cell, and its line was lost after two sends.
        _status(
            T0 + timedelta(seconds=970),
            "status=no-host | host=none | exit=75 | the lane must be re-sent",
        ),
    ]
    reader = tmp_path / "reader.py"
    answer = {"status": "ok", "truncated": False, "rows": rows}
    reader.write_text(
        f"import json\nprint(json.dumps({json.loads(json.dumps(answer))!r}))\n"
    )
    environ = {cfg["command_env"]: f"{sys.executable} {reader}"}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=3), until, environ)
    assert lanes.host_state == {
        "q-a": (T0 + timedelta(seconds=970), "no-host"),
    }
    lab = _Lab()
    lab.send(lab.plan("run-1", 1))
    lab.now = T0 + timedelta(seconds=901)
    lab.send(lab.plan("run-2", 1, lanes.host_state))
    lab.now = until
    third = lab.plan("run-3", 1, lanes.host_state)
    assert third.gave_up == ()
    assert third.take == ("q-a",)
    assert lab.row()["state"] == "leased"
