# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer run reads at most the contract's width of tickets at once, starts none after the contract's run budget,
names the tickets it did not reach and reads them first in the next run, and records a failed ticket while the
others are still read."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LinearTicketNode,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    WORKFLOW_NAME,
    SprintCloserActivities,
    SprintCloserWorkflow,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    ModelCheckResult,
    ModelSprintCloserPlan,
    ModelSprintCloserRunResult,
)
from tests.helpers.operating_limits import LimitsStore, limits
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-batch-test"
PASS = (
    ModelCheckResult(evidence_id="c1", status=EnumCheckStatus.PASS, binds=("AC1",)),
)
IDS = [f"OMN-{n}" for n in range(1, 7)]


class FakeLinear:
    def open_issue_ids(self, project_id: str) -> list[str]:
        return list(IDS)

    def comment(self, ticket_id: str, body: str) -> None:
        """A live run comments on a ticket with a missing answer."""

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description="## Acceptance criteria\n\n- [ ] AC1: one\n",
            state="In Review",
            assignee="Owner",
        )


class FakeDod:
    """Records the order of reads and the most that ran at once; each read takes ``seconds``."""

    def __init__(
        self,
        seconds: float = 0.3,
        fail: set[str] | None = None,
        on_read: Callable[[], None] | None = None,
    ) -> None:
        self.seconds = seconds
        self.on_read = on_read
        self.fail = fail or set()
        self.order: list[str] = []
        self.calls: Counter[str] = Counter()
        self.running = 0
        self.peak = 0
        self.lock = threading.Lock()

    def run(
        self, ticket_id: str
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        with self.lock:
            self.order.append(ticket_id)
            self.calls[ticket_id] += 1
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.seconds)
            if self.on_read:
                self.on_read()
            if ticket_id in self.fail:
                raise RuntimeError(f"{ticket_id} unreadable")
            return "r@abc:contracts/x.yaml", None, PASS
        finally:
            with self.lock:
                self.running -= 1


def _sources(
    dod: FakeDod, state_dir: Path, width: int, budget: int = 600
) -> LiveSprintCloserSources:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
        TicketReadOrder,
    )

    sources = LiveSprintCloserSources(
        linear=cast(Any, FakeLinear()),
        dod=cast(Any, dod),
        read_order=TicketReadOrder(state_dir),
        limits_reader=lambda _own: limits(batch_width=width, run_budget_s=budget),
        ticket_read_limits=stored_limits(),
    )
    return sources


def _plan(**kw: object) -> str:
    base: dict[str, object] = {
        "project_id": "p",
        "owner_assignees": ("Owner",),
        "actor": "test (none)",
        "retry_initial_seconds": 1,
        "activity_max_attempts": 2,
    }
    base.update(kw)
    return ModelSprintCloserPlan.model_validate(base).model_dump_json()


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


async def _run(
    env: WorkflowEnvironment, sources: LiveSprintCloserSources, plan: str
) -> ModelSprintCloserRunResult:
    acts = SprintCloserActivities(sources, CloserRunVerdict())
    with ThreadPoolExecutor(max_workers=8) as pool:
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[SprintCloserWorkflow],
            activities=[acts.list_tickets, acts.run_ticket, acts.run_verdict],
            activity_executor=pool,
        ):
            raw = await env.client.execute_workflow(
                WORKFLOW_NAME, plan, id=f"batch-{uuid.uuid4()}", task_queue=QUEUE
            )
    return ModelSprintCloserRunResult.model_validate_json(raw)


async def test_no_more_than_the_width_is_read_at_once(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    dod = FakeDod()
    result = await _run(env, _sources(dod, tmp_path, 2), _plan())
    assert dod.peak == 2
    assert sorted(dod.order) == IDS
    assert [o.ticket_id for o in result.outcomes] == IDS
    assert result.not_reached == ()


async def test_no_ticket_starts_after_the_budget_and_the_rest_are_read_first_next_run(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    # The budget is spent on the test server's clock, which each read moves past it,
    # so a slow runner cannot use it up before the first batch starts.
    loop = asyncio.get_running_loop()

    def outlast_budget() -> None:
        asyncio.run_coroutine_threadsafe(
            env.sleep(timedelta(seconds=601)), loop
        ).result(timeout=30)

    dod = FakeDod(on_read=outlast_budget)
    # A live run: only a live run moves the reading order for the next one.
    plan = _plan(dry_run=False)
    first = await _run(env, _sources(dod, tmp_path, 2, budget=600), plan)
    assert [o.ticket_id for o in first.outcomes] == IDS[0:2]
    assert first.not_reached == tuple(IDS[2:])
    assert sorted(dod.order) == IDS[0:2]

    dod.order.clear()
    second = await _run(env, _sources(dod, tmp_path, 2, budget=600), plan)
    assert [o.ticket_id for o in second.outcomes] == IDS[2:4]
    assert second.not_reached[:2] == tuple(IDS[4:])
    # One batch read these two at once, so either may have been marked first.
    assert sorted(second.not_reached[2:]) == IDS[0:2]

    dod.order.clear()
    third = await _run(env, _sources(dod, tmp_path, 2, budget=600), plan)
    assert [o.ticket_id for o in third.outcomes] == IDS[4:]


async def test_a_failed_ticket_is_recorded_while_the_others_are_read(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    dod = FakeDod(seconds=0.1, fail={"OMN-2"})
    result = await _run(env, _sources(dod, tmp_path, 3), _plan())
    by_id = {o.ticket_id: o for o in result.outcomes}
    assert list(by_id) == IDS
    assert "OMN-2 unreadable" in (by_id["OMN-2"].error or "")
    assert [i for i, o in by_id.items() if o.error is None] == [
        i for i in IDS if i != "OMN-2"
    ]
    assert dod.calls["OMN-2"] == 2
    assert all(dod.calls[i] == 1 for i in IDS if i != "OMN-2")


def test_the_worker_slots_follow_the_stored_width(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    operating_limits_store: LimitsStore,
) -> None:
    seen: dict[str, Any] = {}

    class FakeWorker:
        def __init__(self, client: object, **kw: Any) -> None:
            seen["threads"] = kw["activity_executor"]._max_workers
            seen["activities"] = kw["activities"]
            seen["fixed"] = kw.get("max_concurrent_activities")

        async def run(self) -> None:
            return None

    class FakeSlots:
        def __init__(self, width: Any, *, recheck_s: float) -> None:
            seen["width"] = width

    async def client(target: str, namespace: str) -> object:
        return object()

    stored = cast(
        "dict[str, object]", operating_limits_store.records["sprint_closer_limits"]
    )
    stored["batch_width"] = 5
    monkeypatch.setattr("temporalio.worker.Worker", FakeWorker)
    monkeypatch.setattr(
        "temporalio.worker.WorkerTuner.create_composite", lambda **_kw: None
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_slots.BatchWidthSlots",
        FakeSlots,
    )
    monkeypatch.setattr(runtime_sprint_closer, "_client", client)
    asyncio.run(runtime_sprint_closer.run_worker("t", "n", "q", tmp_path))
    assert seen["threads"] == sys.maxsize
    assert seen["fixed"] is None
    assert seen["width"]() == 5
    # A value changed in the record is the one the next run uses.
    stored["batch_width"] = 2
    seen["activities"][0].__self__._sources.start_run(own_reader=True)
    assert seen["width"]() == 2


def test_concurrent_comments_all_keep_their_last_body(tmp_path: Path) -> None:
    node = LinearTicketNode(run=lambda _payload: {}, state_dir=tmp_path)
    ids = [f"OMN-{n}" for n in range(40)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: node.comment(i, f"body {i}"), ids))
    assert node._comments() == {i: f"body {i}" for i in ids}
