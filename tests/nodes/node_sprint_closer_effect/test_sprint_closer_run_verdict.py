# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer run says at its end whether it is completed, degraded or failed, and a run that checked nothing ends
as failed in the workflow server, after every ticket's outcome is in the run's history (OMN-28381).

Every run goes through ``run_worker``, the production wiring, on the test workflow server. Only Linear, dod_verify's
run and the server connection are faked.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    TicketReadOrder,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    LIST_ACTIVITY,
    TICKET_ACTIVITY,
    WORKFLOW_NAME,
    SprintCloserWorkflow,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelTicketListRead,
)
from tests.helpers.operating_limits import limits
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits
from tests.nodes.node_sprint_closer_effect.listed_seam import ListedRead, listed
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_batches import (
    IDS,
    FakeDod,
    FakeLinear,
    _plan,
)

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-run-verdict-test"
HISTORY_BEFORE = (
    Path(__file__).parents[2]
    / "fixtures"
    / "sprint_closer"
    / "history_before_run_verdict.json"
)


class Listing(FakeLinear):
    """``FakeLinear`` over the ids of one case; a read of an id in ``unanswered`` gets no answer."""

    def __init__(self, ids: list[str], unanswered: set[str] | None = None) -> None:
        self.ids = ids
        self.unanswered = unanswered or set()

    def read_issue(self, ticket_id: str) -> Any:
        if ticket_id in self.unanswered:
            raise RuntimeError(f"ticket read of {ticket_id} got no answer")
        return super().read_issue(ticket_id)


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


@contextlib.asynccontextmanager
async def closer_worker(
    env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    dod: FakeDod,
    linear: Listing,
    budget: int = 600,
) -> AsyncIterator[None]:
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, dod),
        **listed(linear.ids),
        read_order=TicketReadOrder(tmp_path),
        limits_reader=lambda _own: limits(batch_width=2, run_budget_s=budget),
        ticket_read_limits=stored_limits(),
    )

    async def client(target: str, namespace: str) -> object:
        return env.client

    monkeypatch.setattr(runtime_sprint_closer, "_client", client)
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _root: sources)
    worker = asyncio.create_task(
        runtime_sprint_closer.run_worker("t", "n", QUEUE, tmp_path)
    )
    try:
        yield
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker


async def _start(env: WorkflowEnvironment) -> Any:
    return await env.client.start_workflow(
        WORKFLOW_NAME, _plan(), id=f"verdict-{uuid.uuid4()}", task_queue=QUEUE
    )


async def _failed(handle: Any) -> tuple[str, dict[str, Any]]:
    """The failure's message and the run result it carries."""
    with pytest.raises(WorkflowFailureError) as caught:
        await handle.result()
    cause = caught.value.cause
    assert isinstance(cause, ApplicationError)
    assert cause.non_retryable
    return cause.message, json.loads(cause.details[0])


async def _event_names(handle: Any) -> list[str]:
    names: list[str] = []
    async for event in handle.fetch_history_events():
        kind = EventType.Name(event.event_type).removeprefix("EVENT_TYPE_")
        if kind == "ACTIVITY_TASK_SCHEDULED":
            kind += ":" + (
                event.activity_task_scheduled_event_attributes.activity_type.name
            )
        names.append(kind)
    return names


def _verdict(result: dict[str, Any]) -> tuple[str, str, int, int, int]:
    answer = result["run_verdict"]
    return (
        answer["verdict"],
        answer["reason"],
        answer["checked"],
        answer["errored"],
        answer["unreached"],
    )


async def test_every_ticket_errored_ends_failed_with_every_outcome_stored(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dod = FakeDod(seconds=0.05, fail=set(IDS))
    async with closer_worker(env, monkeypatch, tmp_path, dod, Listing(IDS)):
        handle = await _start(env)
        message, result = await _failed(handle)
        names = await _event_names(handle)
        read_back = await runtime_sprint_closer.read_run("t", "n", handle.id)

    for part in ("none_checked", "checked=0", "errored=6", "not_reached=0"):
        assert part in message
    assert _verdict(result) == ("failed", "none_checked", 0, 6, 0)
    assert [o["ticket_id"] for o in result["outcomes"]] == IDS
    assert all(o["error"] for o in result["outcomes"])
    assert json.loads(read_back) == result
    # Every ticket activity ended before the answer was asked, and the failure is the last event.
    asked = names.index("ACTIVITY_TASK_SCHEDULED:sprint_closer_run_verdict")
    tickets = [
        i
        for i, name in enumerate(names)
        if name == f"ACTIVITY_TASK_SCHEDULED:{TICKET_ACTIVITY}"
    ]
    assert len(tickets) == len(IDS)
    assert names[:asked].count("ACTIVITY_TASK_FAILED") == len(IDS)
    assert names[-1] == "WORKFLOW_EXECUTION_FAILED"


async def test_every_ticket_errored_by_an_unanswered_ticket_read_ends_failed(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A ticket read with no answer ends the activity normally, as an outcome that was not read.
    linear = Listing(IDS, unanswered=set(IDS))
    async with closer_worker(env, monkeypatch, tmp_path, FakeDod(0.05), linear):
        message, result = await _failed(await _start(env))

    assert "errored=6" in message
    assert _verdict(result) == ("failed", "none_checked", 0, 6, 0)
    assert all(o["unread_reason"] and not o["error"] for o in result["outcomes"])


async def test_one_errored_ticket_of_three_completes_as_degraded(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids = IDS[:3]
    dod = FakeDod(seconds=0.05, fail={"OMN-2"})
    async with closer_worker(env, monkeypatch, tmp_path, dod, Listing(ids)):
        result = json.loads(await (await _start(env)).result())

    assert _verdict(result) == ("degraded", "some_errored", 2, 1, 0)
    assert [o["ticket_id"] for o in result["outcomes"]] == ids


async def test_no_errored_ticket_is_completed(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with closer_worker(env, monkeypatch, tmp_path, FakeDod(0.05), Listing(IDS)):
        result = json.loads(await (await _start(env)).result())

    assert _verdict(result) == ("completed", "all_checked", 6, 0, 0)


async def test_budget_over_before_the_last_batches_is_degraded(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    loop = asyncio.get_running_loop()

    def outlast_budget() -> None:
        asyncio.run_coroutine_threadsafe(
            env.sleep(timedelta(seconds=601)), loop
        ).result(timeout=30)

    dod = FakeDod(seconds=0.05, on_read=outlast_budget)
    async with closer_worker(env, monkeypatch, tmp_path, dod, Listing(IDS)):
        result = json.loads(await (await _start(env)).result())

    assert _verdict(result) == ("degraded", "not_all_reached", 2, 0, 4)
    assert result["not_reached"] == IDS[2:]


async def test_nothing_listed_is_completed(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with closer_worker(env, monkeypatch, tmp_path, FakeDod(), Listing([])):
        result = json.loads(await (await _start(env)).result())

    assert _verdict(result) == ("completed", "nothing_listed", 0, 0, 0)


async def test_history_recorded_before_the_run_verdict_replays() -> None:
    """A run of the code before this change, every ticket errored, replays without the new activity."""
    history = WorkflowHistory.from_json(
        "sprint-closer-before-run-verdict", HISTORY_BEFORE.read_text(encoding="utf-8")
    )
    await Replayer(workflows=[SprintCloserWorkflow]).replay_workflow(history)


async def test_ticket_list_unread_ends_the_scheduled_run_as_failed(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reason = "no linear-<date>.json in the snapshot directory"
    monkeypatch.setattr(
        ListedRead,
        "handle",
        lambda _self, _request: ModelTicketListRead(unread=reason),
    )
    dod = FakeDod()
    async with closer_worker(env, monkeypatch, tmp_path, dod, Listing(["OMN-1"])):
        handle = await _start(env)
        message, result = await _failed(handle)
        scheduled = await _event_names(handle)

    assert reason in message
    assert result["list_unread"] == reason
    assert result["outcomes"] == []
    assert [n for n in scheduled if n.startswith("ACTIVITY_TASK_SCHEDULED")] == [
        f"ACTIVITY_TASK_SCHEDULED:{LIST_ACTIVITY}"
    ]
    assert not dod.calls
