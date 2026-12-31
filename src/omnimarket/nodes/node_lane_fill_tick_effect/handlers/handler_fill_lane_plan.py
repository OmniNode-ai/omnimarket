# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill tick's plan step: a line declaring a test run waits for a test place, then the queue plans (OMN-28167).

A queue line declares that its task is a test run with the brief line ``lab-task: test-run``. While no pool host admits
a test unit for its repository, the line stays stored under a reason that starts ``HELD_TEST_PLACE``. Whether a host
admits one is the pool placement's own judgement (``HandlerLabPoolPlace``) over the capacity advertisements on the bus
lane the lab host table names; this handler judges no host itself. A reading that fails admits no host and is named.

The hold is a release delayed to the end of the pass, so the plan step cannot lease the line and reports its reason, and
the next pass judges it again. Lines are held before the plan, so a held line keeps no ticket or pull request from
another line.
"""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from omnimarket.handlers.overlay_store.bus_opener import (
    open_lane_bus,
    workspace_root,
)
from omnimarket.lab_work.bus import LabWorkCaller
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_lab_pool_place import ModelLabPoolPlaceRequest
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    drafts_from_config,
    reader_from_config,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    REASON_CHARS,
    ModelLaneQueueBounds,
    ModelLaneQueuePlan,
    ModelLaneQueueUnplaced,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    LedgerRowBatch,
    ModelLaneRows,
    finished_reading_reason,
    running_holders,
    running_prs,
    running_tickets,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_plan import (
    ModelLaneFillPlanRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolBusLaneTable,
    ProtocolHeldLineQueue,
    ProtocolPoolPlaceJudge,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_waiting_report import (
    WaitingReport,
)

HELD_TEST_PLACE = "not taken: no pool host admits a test unit"
_TEST_RUN = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)*lab-task:[ \t]+test-run(?![\w-])",
    re.MULTILINE | re.IGNORECASE,
)


def declares_test_run(document: str, end_mark: str) -> bool:
    """Whether a stored queue line declares that its task is a test run.

    The paragraph the queue appends from ``end_mark`` quotes an ended lane's own words, so it declares nothing.
    """
    text = document.replace("\\n", "\n").replace("\t", "\n")
    return _TEST_RUN.search(text.partition("\n\n" + end_mark)[0]) is not None


class HandlerFillLanePlan:
    """EFFECT handler: hold the test runs no host can take, then lease the pass's lines."""

    def __init__(
        self,
        *,
        config: Mapping[str, Any],
        queue: ProtocolHeldLineQueue,
        plan_lines: Callable[..., ModelLaneQueuePlan],
        judge: ProtocolPoolPlaceJudge,
        table_source: Callable[[], ProtocolBusLaneTable],
        end_mark: str,
        environ: Mapping[str, str],
        now: Callable[[], datetime],
        placer_id: str,
        report: WaitingReport,
        batch: LedgerRowBatch,
        hold_until: datetime,
        read_advertisements: Callable[[], Sequence[ModelHostCapacityAdvertisement]]
        | None = None,
    ) -> None:
        self._config = config
        self._queue = queue
        self._plan_lines = plan_lines
        self._judge = judge
        self._table = table_source
        self._end_mark = end_mark
        self._environ = environ
        self._now = now
        self._placer_id = placer_id
        self._report = report
        self._batch = batch
        self._hold_until = hold_until
        self._read = read_advertisements or self._listen
        #: The advertisements and when they were heard, or why they were not; empty until a line asks.
        self._heard: list[
            tuple[tuple[ModelHostCapacityAdvertisement, ...], datetime] | str
        ] = []
        self._said: dict[str, str] = {}

    def __call__(self, room: int, lanes: ModelLaneRows, /) -> ModelLaneQueuePlan:
        return self.handle(ModelLaneFillPlanRequest(room=room, lanes=lanes))

    def handle(self, request: ModelLaneFillPlanRequest) -> ModelLaneQueuePlan:
        if request.room:
            self._hold_waiting(request.lanes)
        return self._without_unplaceable(self._plan(request.room, request.lanes))

    def _plan(self, room: int, lanes: ModelLaneRows) -> ModelLaneQueuePlan:
        bounds = ModelLaneQueueBounds.model_validate(self._config["bounds"])
        return self._plan_lines(
            placer=self._placer_id,
            room=room,
            claimed=lanes.claimed,
            finished_readings=lanes.finished_readings,
            crashed=lanes.crashed_after_claim(
                self._now(), bounds.claim_lookback_seconds
            ),
            why=lanes.why,
            notes=lanes.notes,
            on_queue_ended=self._report.closing(self._batch.ended(), "queue-ended: "),
            now=self._now(),
            bounds=bounds,
            gone_pr=reader_from_config(self._config["pr_state"]),
            draft_pr=drafts_from_config(self._config["pr_state"]),
            on_refused=self._report.closing(self._batch.refused()),
            busy_tickets=running_tickets(lanes),
            busy_prs=running_prs(lanes),
            holders=running_holders(lanes),
            no_host=lanes.no_host,
            host_state=lanes.host_state,
            runner_refused=lanes.runner_refused,
        )

    def _hold_waiting(self, lanes: ModelLaneRows) -> None:
        rows = self._queue.rows()
        for lane in self._queue.pending(rows):
            document = self._queue.document(lane) or ""
            if (
                lane in lanes.claimed
                or not declares_test_run(document, self._end_mark)
                or finished_reading_reason(
                    document, lanes.finished_readings, self._end_mark
                )
            ):
                continue
            reason = self._held_reason(document)
            stale = str((rows.get(lane) or {}).get("reason", "")).startswith(
                HELD_TEST_PLACE
            )
            if (reason or stale) and self._queue.lease(lane, self._placer_id):
                self._release(lane, reason)

    def _without_unplaceable(self, plan: ModelLaneQueuePlan) -> ModelLaneQueuePlan:
        """A line the plan step itself put back on the queue (a lane that never started) is judged here."""
        held: dict[str, str] = {}
        for lane in plan.take:
            document = self._queue.document(lane) or ""
            if declares_test_run(document, self._end_mark) and (
                reason := self._held_reason(document)
            ):
                self._release(lane, reason)
                held[lane] = reason
        if not held:
            return plan
        take = tuple(lane for lane in plan.take if lane not in held)
        return plan.model_copy(
            update={
                "take": take,
                "leased": len(take),
                "p0_taken": tuple(lane for lane in plan.p0_taken if lane not in held),
                "p0_unplaced": plan.p0_unplaced
                + tuple(
                    ModelLaneQueueUnplaced(lane=lane, reason=held[lane])
                    for lane in plan.p0_taken
                    if lane in held
                ),
            }
        )

    def _release(self, lane: str, reason: str) -> None:
        """Put a leased line back; a held one is not leased again before the pass ends."""
        delay = (self._hold_until - self._now()).total_seconds() if reason else 0
        self._queue.release(
            lane,
            self._placer_id,
            reason,
            delay_seconds=max(0, int(delay)),
            counted=False,
        )

    def _held_reason(self, document: str) -> str:
        """Why no pool host admits this line's test unit, or "" when one does."""
        if not self._heard:
            try:
                self._heard.append((tuple(self._read()), self._now()))
            except Exception as exc:  # the bus client raises its own types; the line stays stored under the words
                self._heard.append(
                    f"the capacity advertisements were not read ({type(exc).__name__}: {exc})"
                )
                sys.stderr.write(f"fill-tick TEST-PLACE-UNREAD {self._heard[0]}\n")
        cells = document.split("\t")
        repo = cells[2] if len(cells) > 2 else ""
        if repo not in self._said:
            self._said[repo] = self._judged(repo)
        said = self._said[repo]
        return f"{HELD_TEST_PLACE}: {said}"[:REASON_CHARS] if said else ""

    def _judged(self, repo: str) -> str:
        reading = self._heard[0]
        if isinstance(reading, str):
            return reading
        # Judged as of the moment they were heard, so a slow pass does not turn them stale.
        advertisements, at = reading
        placement = self._judge.handle(
            ModelLabPoolPlaceRequest(
                advertisements=advertisements,
                evaluated_at=at,
                repo=repo,
                kind="test",
            )
        )
        if placement.placed:
            return ""
        return (
            "; ".join(f"{v.host_name}: {v.reason}" for v in placement.verdicts)
            or placement.detail
            or "no capacity advertisement was heard"
        )

    def _listen(self) -> Sequence[ModelHostCapacityAdvertisement]:
        """The advertisements on the bus lane the lab host table names, listened to as ``lab-work run`` does."""
        lane = self._table().bus_lane
        if not lane:
            raise LaneQueueInputError("the lab host table names no bus_lane")

        async def listen() -> list[ModelHostCapacityAdvertisement]:
            async with open_lane_bus(
                bus="kafka",
                lane=lane,
                kafka_bootstrap=None,
                root=workspace_root(self._environ),
            ) as bus:
                caller = LabWorkCaller(bus)
                await caller.start()
                try:
                    return await caller.collect(2 * caller.topics.cadence_seconds + 2)
                finally:
                    await caller.stop()

        return asyncio.run(listen())


__all__ = ["HELD_TEST_PLACE", "HandlerFillLanePlan", "declares_test_run"]
