# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28330 AC1: a finished closer run puts its list of missing lab readings on the bus once, with the run's time; a
run whose list could not be published says so in its result and ends normally."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, cast

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.models.readings_owed import ModelReadingsOwedList
from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    readings_owed_publication,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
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
)
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-owed-list-test"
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

    def list_ticket_ids(self, plan: ModelSprintCloserPlan) -> list[str]:
        return ["OMN-1"]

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
    env: WorkflowEnvironment, sources: LiveSprintCloserSources
) -> ModelSprintCloserRunResult:
    plan = ModelSprintCloserPlan(
        project_id="p", owner_assignees=(), actor="test (none)", trigger="test"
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

    result = await _run(env, sources)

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

    result = await _run(env, sources)

    assert len(attempts) == 1
    assert result.readings_owed_publish_error == "OSError: no broker"
    assert result.readings_owed == (OWED,)


def test_owed_list_published_topic_is_declared_by_the_node() -> None:
    topic, timeout_s = readings_owed_publication()

    assert topic == "onex.evt.omnimarket.sprint-closer-readings-owed.v1"
    assert timeout_s > 0
