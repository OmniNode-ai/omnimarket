# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28330 AC1: a finished closer run puts its list of missing lab readings on the bus once, with the run's time; a
run whose list could not be published says so in its result and ends normally.

AC5: a dry run is not such a run. By hand and on the schedule it sends nothing and opens no bus, keeps the whole list
in its result and names why the list was not sent; a run recorded before that still replays."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from omnimarket.models.readings_owed import ModelReadingsOwedList
from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearTicketNode,
    LiveSprintCloserSources,
    readings_owed_publication,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    PUBLISH_OWED_ACTIVITY,
    WORKFLOW_NAME,
    SprintCloserActivities,
    SprintCloserWorkflow,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelReadingOwed,
    ModelSprintCloserRunResult,
    ModelTicketOutcome,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCloserAction,
    EnumCloserVerdict,
    ModelSprintCloserPlan,
    ModelTicketSelection,
)
from tests.nodes.node_sprint_closer_effect import closer_seam
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-owed-list-test"
NOT_SENT = "a dry run sends no list of owed readings"
# Recorded from a dry run of the code that still published it: the publication activity is in the history.
DRY_PUBLISH_HISTORY = (
    Path(__file__).parent / "fixtures" / "sprint_closer_history_dry_publish.json"
)
OWED = ModelReadingOwed(
    ticket_id="OMN-1",
    label="AC1",
    criterion_hash="a" * 64,
    repositories=("omnimarket",),
    criterion_text="AC1: integrated: it runs",
    merged_changes=("omnimarket@0123456789ab",),
)


class _Sources(LiveSprintCloserSources):
    """The production sources' publication over a ticket read that is a fixed answer."""

    def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection:
        return ModelTicketSelection(ticket_ids=("OMN-1",))

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome:
        return ModelTicketOutcome(
            ticket_id=ticket_id,
            verdict=EnumCloserVerdict.LEAVE,
            action=EnumCloserAction.NO_CHANGE,
            readings_owed=(OWED,),
        )


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


async def _run(
    env: WorkflowEnvironment,
    sources: LiveSprintCloserSources,
    *,
    dry_run: bool,
    trigger: str = "test",
) -> ModelSprintCloserRunResult:
    plan = ModelSprintCloserPlan(
        owner_assignees=(closer_seam.UNASSIGNED_OWNER,),
        actor="test (none)",
        trigger=trigger,
        dry_run=dry_run,
    )
    acts = SprintCloserActivities(sources, CloserRunVerdict())
    with ThreadPoolExecutor(max_workers=2) as pool:
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[SprintCloserWorkflow],
            activities=[
                acts.list_tickets,
                acts.run_ticket,
                acts.run_verdict,
                acts.publish_readings_owed,
            ],
            activity_executor=pool,
        ):
            raw = await env.client.execute_workflow(
                WORKFLOW_NAME,
                plan.model_dump_json(),
                id=f"closer-{uuid.uuid4()}",
                task_queue=QUEUE,
            )
    return ModelSprintCloserRunResult.model_validate_json(raw)


async def test_owed_list_published_once_with_the_time_of_the_run(
    env: WorkflowEnvironment,
) -> None:
    published: list[ModelReadingsOwedList] = []
    sources = _Sources(
        linear=cast(Any, None),
        dod=cast(Any, None),
        readings_owed_publisher=published.append,
        ticket_read_limits=stored_limits(),
    )

    result = await _run(env, sources, dry_run=False)

    assert [each.readings_owed for each in published] == [(OWED,)]
    assert published[0].run_id == result.workflow_id
    assert isinstance(published[0].finished_at, datetime)
    assert result.readings_owed_publish_error is None


async def test_owed_list_published_failure_is_named_and_the_run_ends_normally(
    env: WorkflowEnvironment,
) -> None:
    attempts: list[ModelReadingsOwedList] = []

    def refuse(owed: ModelReadingsOwedList) -> None:
        attempts.append(owed)
        raise OSError("no broker")

    sources = _Sources(
        linear=cast(Any, None),
        dod=cast(Any, None),
        readings_owed_publisher=refuse,
        ticket_read_limits=stored_limits(),
    )

    result = await _run(env, sources, dry_run=False)

    assert len(attempts) == 1
    assert result.readings_owed_publish_error == "OSError: no broker"
    assert result.readings_owed == (OWED,)


def test_owed_list_published_topic_is_declared_by_the_node() -> None:
    topic, timeout_s = readings_owed_publication()

    assert topic == "onex.evt.omnimarket.sprint-closer-readings-owed.v1"
    assert timeout_s > 0


class _Bus:
    """Stands where the lane's bus is opened: what was opened and what was sent."""

    def __init__(self) -> None:
        self.opened = 0
        self.sent: list[ModelReadingsOwedList] = []

    @contextlib.asynccontextmanager
    async def open(self, **_: object) -> AsyncIterator[_Bus]:
        self.opened += 1
        yield self

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.sent.append(ModelReadingsOwedList.model_validate_json(value))


def _sources_over_the_real_publisher(
    bus: _Bus, home_root: Path, monkeypatch: pytest.MonkeyPatch
) -> _Sources:
    """The publisher the worker and the run by hand are given, over a bus that records."""
    monkeypatch.setattr(sprint_closer_sources, "open_lane_bus", bus.open)
    monkeypatch.setattr(sprint_closer_sources, "workspace_root", lambda _: home_root)
    publisher = sprint_closer_sources.live_sources_from_env(
        home_root
    ).readings_owed_publisher
    assert publisher is not None
    return _Sources(
        linear=cast(Any, None),
        dod=cast(Any, None),
        readings_owed_publisher=publisher,
        ticket_read_limits=stored_limits(),
    )


def _run_by_hand(
    home_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *flags: str,
) -> tuple[_Bus, ModelSprintCloserRunResult]:
    bus = _Bus()
    sources = _sources_over_the_real_publisher(bus, home_root, monkeypatch)
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _: sources)
    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", closer_seam.UNASSIGNED_OWNER)
    code = runtime_sprint_closer.main(
        ["run-once", "--omni-home", str(home_root), *flags]
    )
    assert code == 0
    last = capsys.readouterr().err.strip().splitlines()[-1]
    return bus, ModelSprintCloserRunResult.model_validate_json(last)


def test_dry_run_sends_nothing_by_hand(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, result = _run_by_hand(tmp_path, monkeypatch, capsys)

    assert (bus.opened, bus.sent) == (0, [])
    assert result.readings_owed == (OWED,)
    assert result.readings_owed_not_sent_reason == NOT_SENT
    assert result.readings_owed_publish_error is None


def test_dry_run_sends_nothing_control_a_live_run_by_hand_sends_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, result = _run_by_hand(tmp_path, monkeypatch, capsys, "--live")

    assert bus.opened == 1
    assert [each.readings_owed for each in bus.sent] == [(OWED,)]
    assert result.model_dump().get("readings_owed_not_sent_reason") is None
    assert result.readings_owed_publish_error is None


async def test_dry_run_sends_nothing_on_the_schedule(
    env: WorkflowEnvironment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = _Bus()
    sources = _sources_over_the_real_publisher(bus, tmp_path, monkeypatch)

    result = await _run(env, sources, dry_run=True)

    assert (bus.opened, bus.sent) == (0, [])
    assert result.readings_owed == (OWED,)
    assert result.readings_owed_not_sent_reason == NOT_SENT
    assert result.readings_owed_publish_error is None
    assert result.run_verdict is not None
    assert result.run_verdict.verdict == "completed"


async def test_dry_run_sends_nothing_control_a_live_scheduled_run_sends_once(
    env: WorkflowEnvironment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = _Bus()
    sources = _sources_over_the_real_publisher(bus, tmp_path, monkeypatch)

    result = await _run(env, sources, dry_run=False)

    assert bus.opened == 1
    assert [each.readings_owed for each in bus.sent] == [(OWED,)]
    assert result.model_dump().get("readings_owed_not_sent_reason") is None


async def test_dry_run_sends_nothing_and_a_run_recorded_before_this_replays() -> None:
    history = WorkflowHistory.from_json(
        "closer-recorded-dry-publish", DRY_PUBLISH_HISTORY.read_text(encoding="utf-8")
    )
    assert any(
        event.activity_task_scheduled_event_attributes.activity_type.name
        == PUBLISH_OWED_ACTIVITY
        for event in history.events
    )

    await Replayer(workflows=[SprintCloserWorkflow]).replay_workflow(history)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("by_hand", [False, True], ids=["schedule", "by_hand"])
async def test_dry_run_sends_nothing_about_the_tickets_either(
    env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    by_hand: bool,
    dry_run: bool,
) -> None:
    """The real ticket run, two tickets owing a reading and a third whose read breaks."""

    class _ThreeTickets(LiveSprintCloserSources):
        def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection:
            return ModelTicketSelection(ticket_ids=("OMN-1", "OMN-2", "OMN-3"))

        def run_ticket(
            self, plan: ModelSprintCloserPlan, ticket_id: str
        ) -> ModelTicketOutcome:
            if ticket_id == "OMN-3":
                raise RuntimeError("this ticket's read breaks")
            return super().run_ticket(plan, ticket_id)

    monkeypatch.setattr(
        sprint_closer_sources,
        "readings_owed",
        lambda ev, _: (OWED.model_copy(update={"ticket_id": ev.ticket_id}),),
    )
    writes: list[object] = []

    def ticket_node(payload: dict[str, object]) -> dict[str, object]:
        if payload["operation"] != "read":
            writes.append(payload["operation"])
            return {}
        return {
            "ticket_id": payload["ticket_id"],
            "description_body": closer_seam.one_criterion(),
            "ticket_status": "In Review",
            "judged": closer_seam.JUDGED,
        }

    bus = _Bus()
    published = _sources_over_the_real_publisher(bus, tmp_path, monkeypatch)
    sources = _ThreeTickets(
        linear=LinearTicketNode(ticket_node, tmp_path),
        dod=cast(Any, closer_seam.Dod(closer_seam.passing())),
        readings_owed_publisher=published.readings_owed_publisher,
        ticket_read_limits=stored_limits(),
    )

    if by_hand:
        monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _: sources)
        flags = [] if dry_run else ["--live"]
        monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", closer_seam.UNASSIGNED_OWNER)
        # The run by hand calls asyncio itself, so it runs on a thread of its own.
        await asyncio.to_thread(
            runtime_sprint_closer.main,
            ["run-once", "--omni-home", str(tmp_path), *flags],
        )
        raw = capsys.readouterr().err.strip().splitlines()[-1]
        result = ModelSprintCloserRunResult.model_validate_json(raw)
    else:
        result = await _run(env, sources, dry_run=dry_run, trigger="schedule")

    owing = ["OMN-1", "OMN-2"]
    assert [each.ticket_id for each in result.readings_owed] == owing
    if dry_run:
        assert writes == []
        assert bus.sent == []
    else:
        assert writes != []
        assert [[r.ticket_id for r in sent.readings_owed] for sent in bus.sent] == [
            owing
        ]
