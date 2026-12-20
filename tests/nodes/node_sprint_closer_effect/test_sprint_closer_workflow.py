# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer workflow on Temporal's time-skipping test server, with the production sources over fakes of
Linear and dod_verify: one activity per ticket, a failed ticket retried and resumed without re-running finished
tickets and a collaborator's ticket commented with its state left."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearIssue,
    LinearTicketNode,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SEEN_RUNNING_SIGNAL,
    TICKET_ACTIVITY,
    WORKFLOW_NAME,
    SprintCloserActivities,
    SprintCloserWorkflow,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    EnumCloserAction,
    ModelCheckResult,
    ModelSprintCloserPlan,
    ModelSprintCloserRunResult,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_done_readback import TicketCall
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_gateway_open_prs as gateway,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_done_readback import TICKET

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-test"
DESC = "## Acceptance criteria\n\n- [ ] AC1: one\n"
PASS = (
    ModelCheckResult(evidence_id="c1", status=EnumCheckStatus.PASS, binds=("AC1",)),
)
FAIL = (
    ModelCheckResult(
        evidence_id="c1", status=EnumCheckStatus.FAIL, binds=("AC1",), detail="exit 1"
    ),
)


class FakeLinear:
    """The closer's Linear client over a fake: what the write node would answer, and what was written."""

    def __init__(self, tickets: dict[str, str]) -> None:
        self.tickets = tickets  # id -> assignee
        self.comments: list[tuple[str, str]] = []
        self.states: list[str] = []

    def open_issue_ids(self, project_id: str) -> list[str]:
        return sorted(self.tickets)

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description=DESC,
            state="In Review",
            assignee=self.tickets[ticket_id],
        )

    def comment(self, ticket_id: str, body: str) -> None:
        self.comments.append((ticket_id, body))

    def set_done(self, ticket_id: str) -> None:
        self.states.append(ticket_id)


class FakeDod:
    """Counts runs per ticket; ``fail_until`` makes a ticket's run raise until the gate is opened."""

    def __init__(
        self,
        results: dict[str, tuple[ModelCheckResult, ...]],
        fail_first: set[str] | None = None,
    ) -> None:
        self.results = results
        self.fail_first = fail_first or set()
        self.calls: Counter[str] = Counter()
        self.gate = threading.Event()
        self.gated: set[str] = set()

    def run(
        self, ticket_id: str, *, description: str
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        self.calls[ticket_id] += 1
        if ticket_id in self.fail_first and self.calls[ticket_id] == 1:
            raise RuntimeError(f"transient failure on {ticket_id}")
        if ticket_id in self.gated and not self.gate.is_set():
            raise RuntimeError(f"{ticket_id} waits for the gate")
        return (
            "OmniNode-ai/omnimarket@abc:contracts/x.yaml",
            None,
            self.results[ticket_id],
        )


def _plan(**kw: object) -> str:
    base: dict[str, object] = {
        "project_id": "p",
        "owner_assignees": ("Owner",),
        "actor": "test (none)",
        "dry_run": False,
        "trigger": "test",
        "retry_initial_seconds": 1,
        "activity_max_attempts": 5,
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


def _worker(
    client: Client, sources: LiveSprintCloserSources, pool: ThreadPoolExecutor
) -> Worker:
    acts = SprintCloserActivities(sources)
    return Worker(
        client,
        task_queue=QUEUE,
        workflows=[SprintCloserWorkflow],
        activities=[acts.list_tickets, acts.run_ticket],
        activity_executor=pool,
    )


async def _ticket_activity_count(client: Client, wf_id: str) -> int:
    n = 0
    async for event in client.get_workflow_handle(wf_id).fetch_history_events():
        if (
            event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
            and event.activity_task_scheduled_event_attributes.activity_type.name
            == TICKET_ACTIVITY
        ):
            n += 1
    return n


async def test_one_activity_per_ticket_retry_and_collaborator(
    env: WorkflowEnvironment,
) -> None:
    linear = FakeLinear(
        {"OMN-1": "Owner", "OMN-2": "Owner", "OMN-3": "Collaborator", "OMN-4": "Owner"}
    )
    dod = FakeDod(
        {"OMN-1": PASS, "OMN-2": PASS, "OMN-3": PASS, "OMN-4": FAIL},
        fail_first={"OMN-2"},
    )
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, dod),
        open_prs=gateway.source(gateway.FakeGateway()),
    )
    wf_id = f"closer-{uuid.uuid4()}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        async with _worker(env.client, sources, pool):
            raw = await env.client.execute_workflow(
                WORKFLOW_NAME, _plan(), id=wf_id, task_queue=QUEUE
            )
    result = ModelSprintCloserRunResult.model_validate_json(raw)
    actions = {o.ticket_id: o.action for o in result.outcomes}
    assert actions == {
        "OMN-1": EnumCloserAction.SET_DONE,
        "OMN-2": EnumCloserAction.SET_DONE,
        "OMN-3": EnumCloserAction.COMMENT_EVIDENCE,
        "OMN-4": EnumCloserAction.COMMENT_MISSING,
    }
    # one scheduled activity per ticket; the failed attempt on OMN-2 was a retry of the same activity
    assert await _ticket_activity_count(env.client, wf_id) == 4
    assert dod.calls == Counter({"OMN-1": 1, "OMN-2": 2, "OMN-3": 1, "OMN-4": 1})
    # the collaborator's ticket is commented and keeps its state; owners' passing tickets are set Done
    assert sorted(linear.states) == ["OMN-1", "OMN-2"]
    assert [c[0] for c in linear.comments].count("OMN-3") == 1
    assert all(body.startswith("actor: test (none)\n") for _, body in linear.comments)


async def test_repeatedly_failing_ticket_resumes_without_rerunning_finished(
    env: WorkflowEnvironment,
) -> None:
    linear = FakeLinear({"OMN-1": "Owner", "OMN-2": "Owner", "OMN-3": "Owner"})
    dod = FakeDod({"OMN-1": PASS, "OMN-2": PASS, "OMN-3": PASS})
    dod.gated = {"OMN-2"}
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, dod),
        open_prs=gateway.source(gateway.FakeGateway()),
    )
    wf_id = f"closer-{uuid.uuid4()}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        async with _worker(env.client, sources, pool):
            handle = await env.client.start_workflow(
                WORKFLOW_NAME, _plan(), id=wf_id, task_queue=QUEUE
            )
            for _ in range(400):
                if dod.calls["OMN-2"] >= 2:
                    break
                await asyncio.sleep(0.05)
            assert dod.calls["OMN-2"] >= 2
            assert dod.calls["OMN-1"] == 1
            assert dod.calls["OMN-3"] == 0
            dod.gate.set()
            raw = await handle.result()
    result = ModelSprintCloserRunResult.model_validate_json(raw)
    assert [o.ticket_id for o in result.outcomes] == ["OMN-1", "OMN-2", "OMN-3"]
    assert dod.calls["OMN-1"] == 1
    assert dod.calls["OMN-3"] == 1
    assert await _ticket_activity_count(env.client, wf_id) == 3


async def test_ticket_that_exhausts_its_retries_is_recorded_and_the_run_completes(
    env: WorkflowEnvironment,
) -> None:
    """Recorded failure: scheduled runs ended FAILED because one ticket's activity exhausted its attempts, so the
    tickets after it were never read and no per-ticket decision list existed."""
    linear = FakeLinear({"OMN-1": "Owner", "OMN-2": "Owner", "OMN-3": "Owner"})
    dod = FakeDod({"OMN-1": PASS, "OMN-2": PASS, "OMN-3": PASS})
    dod.gated = {"OMN-2"}  # the gate is never opened: OMN-2 fails on every attempt
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, dod),
        open_prs=gateway.source(gateway.FakeGateway()),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        async with _worker(env.client, sources, pool):
            raw = await env.client.execute_workflow(
                WORKFLOW_NAME,
                _plan(activity_max_attempts=2),
                id=f"closer-{uuid.uuid4()}",
                task_queue=QUEUE,
            )
    result = ModelSprintCloserRunResult.model_validate_json(raw)
    assert [o.ticket_id for o in result.outcomes] == ["OMN-1", "OMN-2", "OMN-3"]
    by_id = {o.ticket_id: o for o in result.outcomes}
    assert by_id["OMN-2"].error is not None
    assert by_id["OMN-2"].error is not None
    assert "waits for the gate" in by_id["OMN-2"].error
    assert by_id["OMN-2"].action is EnumCloserAction.NO_CHANGE
    assert by_id["OMN-1"].error is None
    assert by_id["OMN-3"].error is None
    assert by_id["OMN-3"].action is EnumCloserAction.SET_DONE
    assert dod.calls["OMN-2"] == 2  # retried up to the plan's attempts, then recorded
    assert sorted(linear.states) == ["OMN-1", "OMN-3"]


async def test_reopened_ticket_is_not_closed_by_a_cached_transition(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    call = TicketCall()
    call.tracker.description = DESC
    dod = FakeDod({TICKET: PASS})
    sources = LiveSprintCloserSources(
        open_prs=gateway.source(gateway.FakeGateway()),
        linear=LinearTicketNode(BusTicketCall(call=call), tmp_path),
        dod=cast(Any, dod),
    )

    async def run() -> ModelSprintCloserRunResult:
        raw = await env.client.execute_workflow(
            WORKFLOW_NAME,
            _plan(project_id="sprint", activity_max_attempts=2),
            id=f"closer-{uuid.uuid4()}",
            task_queue=QUEUE,
        )
        return ModelSprintCloserRunResult.model_validate_json(raw)

    with ThreadPoolExecutor(max_workers=1) as pool:
        async with _worker(env.client, sources, pool):
            (first,) = (await run()).outcomes
            assert first.action is EnumCloserAction.SET_DONE
            assert call.tracker.state == "Done"

            # The new evidence changes the comment key but preserves the transition key.
            call.tracker.state = "Open"
            dod.results[TICKET] = (PASS[0].model_copy(update={"evidence_id": "c2"}),)
            (second,) = (await run()).outcomes

    assert second.action is EnumCloserAction.NO_CHANGE
    assert second.state_set is None
    assert second.error is not None
    assert "fresh read" in second.error
    assert dod.calls[TICKET] == 3
    assert call.tracker.state == "Open"
    assert call.tracker.transitions == 1
    assert len(call.tracker.comments) == 2
    transitions = [r for r in call.replies if r.operation.value == "transition"]
    assert [r.replayed for r in transitions] == [False, True, True]


async def test_seen_running_signal_start_records_the_mark(
    env: WorkflowEnvironment,
) -> None:
    linear = FakeLinear({"OMN-1": "Owner"})
    sources = LiveSprintCloserSources(
        open_prs=gateway.source(gateway.FakeGateway()),
        linear=cast(Any, linear),
        dod=cast(Any, FakeDod({"OMN-1": FAIL})),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        async with _worker(env.client, sources, pool):
            handle = await env.client.start_workflow(
                WORKFLOW_NAME,
                _plan(dry_run=True, trigger="seen_running:omnimarket#1"),
                id=f"seen-{uuid.uuid4()}",
                task_queue=QUEUE,
                start_signal=SEEN_RUNNING_SIGNAL,
                start_signal_args=["omnimarket#1"],
            )
            result = ModelSprintCloserRunResult.model_validate_json(
                await handle.result()
            )
    assert result.seen_running_marks == ("omnimarket#1",)
    assert linear.comments == []  # dry run writes nothing
    assert linear.states == []


def test_tests_dir_is_a_package() -> None:
    assert Path(__file__).with_name("__init__.py").is_file()
