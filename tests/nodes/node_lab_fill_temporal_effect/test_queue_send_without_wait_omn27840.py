# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass sends its lines without waiting for each host's report; a later pass reads the reports (OMN-27840).

The stand-in runner does what the real one does: told nothing, it waits for the lane's host to report before it answers;
told ``--no-placement-wait``, it answers once the lane is started. The reports are the ledger rows a later plan reads.
"""

from __future__ import annotations

import sys
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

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

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)
LANES = ("q-claimed", "q-nohost", "q-refused", "q-lost")
# The stand-in's wait for a host report, far past the placement's own limit here.
REPORT_WAIT_SECONDS = 30
PLACE_TIMEOUT_SECONDS = 5

RUNNER = f"""\
import sys, time
if "--start-arg=--no-placement-wait" not in sys.argv:
    time.sleep({REPORT_WAIT_SECONDS})
print("PLACED lane=" + sys.argv[sys.argv.index("--lane") + 1])
"""


class _Pass:
    """One queue, its clock, and the placing pass through the real ``runner_placer``."""

    def __init__(self, tmp_path: Path, place_flags: tuple[str, ...]) -> None:
        self.at = T0
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.at,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                "".join(
                    f"{lane}\tOMN-{n}\tomnimarket\tlab\t-\tfix {n}\\nROUTE: x\\nkind: analysis\tsonnet\n"
                    for n, lane in enumerate(LANES)
                )
            )
        )
        config = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})
        self.bounds = lane_queue.ModelLaneQueueBounds.model_validate(
            {**config["bounds"], "max_parallel": len(LANES)}
        )
        runner = tmp_path / "runner.py"
        runner.write_text(RUNNER, encoding="utf-8")
        here = {
            **config,
            "launch_prefix": [],
            "runner_python": sys.executable,
            "place_timeout_seconds": PLACE_TIMEOUT_SECONDS,
        }
        settings = lane_queue.ModelLaneQueueSettings(
            max_running_lanes=len(LANES),
            runner=str(runner),
            place_flags=place_flags,
            secret_folder="/folder",
            secret_names=(),
        )
        self.place = fill.runner_placer(here, settings, {})

    def plan(
        self,
        run: str,
        *,
        claimed: Collection[str] = (),
        host_state: dict[str, tuple[datetime, str]] | None = None,
        runner_refused: dict[str, tuple[datetime, int, str]] | None = None,
    ) -> lane_queue.ModelLaneQueuePlan:
        return lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=len(LANES),
            claimed=claimed,
            now=self.at,
            bounds=self.bounds,
            host_state=host_state,
            runner_refused=runner_refused,
            places=HandlerQueuePlaces(),
        )

    def send(self) -> lane_queue.ModelLaneQueueLaunch:
        return lane_queue.launch_tick(
            self.plan("run-1"),
            self.queue,
            self.place,
            self.bounds,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.at,
        )


@pytest.mark.parametrize(
    "place_flags",
    [("--parent", "p"), ("--parent", "p", "--start-arg=--placement-wait-s=120")],
    ids=["no-stored-wait", "stored-wait-of-120"],
)
def test_a_pass_sends_every_line_without_waiting_for_a_host_report(
    tmp_path: Path, place_flags: tuple[str, ...]
) -> None:
    launch = _Pass(tmp_path, place_flags).send()

    assert [(p.lane, p.outcome) for p in launch.placements] == [
        (lane, "placed") for lane in LANES
    ]


def test_the_next_passes_read_the_reports_and_see_the_line_that_was_never_reported(
    tmp_path: Path,
) -> None:
    run = _Pass(tmp_path, ("--parent", "p"))
    run.send()
    reported = T0 + timedelta(seconds=60)
    host_state = {"q-nohost": (reported, "no-host")}
    runner_refused = {
        "q-refused": (reported, 3, "REFUSED the line's own brief\nexit=3")
    }

    def next_pass(name: str) -> lane_queue.ModelLaneQueuePlan:
        return run.plan(
            name,
            claimed={"q-claimed"},
            host_state=host_state,
            runner_refused=runner_refused,
        )

    run.at = T0 + timedelta(seconds=600)
    second = next_pass("run-2")

    # A reported refusal is settled at once; a line with no report yet is still on its way.
    assert second.take == ("q-nohost",)
    assert second.gave_up == ("q-refused",)
    assert (run.queue.row("q-lost") or {}).get("state") == "done"

    run.at = T0 + timedelta(seconds=run.bounds.claim_grace_seconds + 1)
    third = next_pass("run-3")

    assert third.never_started == ("q-lost",)
    assert "q-lost" in third.take
    assert "q-claimed" not in third.take
