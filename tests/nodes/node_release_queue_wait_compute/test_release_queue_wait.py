# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A release job queued past the declared bound is named and never reads WORKING (OMN-28147).

The first row is recorded from the ``run_jobs`` read of a release-set job (run 51237699542).
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.nodes.node_release_queue_wait_compute.handlers import (
    HandlerReleaseQueueWait,
)
from omnimarket.nodes.node_release_queue_wait_compute.models import (
    ModelRecordedJob,
    ModelReleaseQueueWaitRequest,
)

NAME = "node_release_queue_wait_compute"
LABEL = "onex-release-omninode-infra"
QUEUED = datetime(2026, 12, 23, 3, 27, 3, tzinfo=UTC)
STARTED = datetime(2026, 12, 23, 3, 27, 41, tzinfo=UTC)


def _contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )
    return loaded


BOUND = float(_contract()["release_queue_wait"]["wait_bound_seconds"])


def _job(**changes: Any) -> ModelRecordedJob:
    row: dict[str, Any] = {
        "repository": "example-org/example-repo",
        "job": "contract-validation",
        "labels": (LABEL,),
        "queued_at": QUEUED,
        "started_at": "",
    }
    row.update(changes)
    return ModelRecordedJob.model_validate(row)


def _read(*jobs: ModelRecordedJob, after: float, override: float | None = None) -> Any:
    return HandlerReleaseQueueWait().handle(
        ModelReleaseQueueWaitRequest(
            correlation_id=uuid4(),
            jobs=jobs,
            now=QUEUED + timedelta(seconds=after),
            wait_bound_override_seconds=override,
        )
    )


def test_job_queued_past_the_bound_is_named_and_not_working() -> None:
    result = _read(_job(), after=BOUND + 1)

    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert [(j.repository, j.job) for j in result.overdue] == [
        ("example-org/example-repo", "contract-validation")
    ]
    assert result.overdue[0].waited_seconds == BOUND + 1
    assert all(j.verdict is not EnumReadingVerdict.WORKING for j in result.overdue)


def test_recorded_job_that_started_within_the_bound_reads_working() -> None:
    result = _read(_job(started_at=STARTED), after=3600)

    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.overdue == ()
    assert result.jobs[0].waited_seconds == 38


def test_job_that_started_late_is_still_named() -> None:
    late = QUEUED + timedelta(seconds=BOUND + 5)

    result = _read(_job(started_at=late), after=3600)

    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.overdue[0].started is True


def test_queued_status_ignores_the_start_time_github_fills_in() -> None:
    result = _read(_job(status="queued", started_at=QUEUED), after=BOUND + 1)

    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.overdue[0].started is False


def test_every_overdue_job_of_the_set_is_named_and_other_jobs_are_not() -> None:
    result = _read(
        _job(job="a"),
        _job(job="b", labels=(), runner_group="release-omninode-infra"),
        _job(job="elsewhere", labels=("omnibase-ci",)),
        after=BOUND + 1,
    )

    assert [j.job for j in result.overdue] == ["a", "b"]
    assert [j.job for j in result.jobs] == ["a", "b"]


def test_waiting_inside_the_bound_reads_working() -> None:
    assert _read(_job(), after=BOUND).verdict is EnumReadingVerdict.WORKING


@pytest.mark.parametrize(
    ("override", "verdict", "source"),
    [
        (None, EnumReadingVerdict.WORKING, "contract"),
        (10.0, EnumReadingVerdict.NOT_WORKING, "override"),
    ],
)
def test_store_override_replaces_the_contract_bound(
    override: float | None, verdict: EnumReadingVerdict, source: str
) -> None:
    result = _read(_job(), after=30, override=override)

    assert result.verdict is verdict
    assert result.bound_source == source
    assert result.bound_seconds == (BOUND if override is None else override)


@pytest.mark.parametrize(
    "rows",
    [
        (),
        (_job(labels=("omnibase-ci",)),),
        (_job(queued_at=QUEUED + timedelta(hours=2)),),
        (_job(started_at=QUEUED - timedelta(seconds=1)),),
    ],
    ids=["no-rows", "no-release-job", "queued-after-now", "started-before-queued"],
)
def test_nothing_to_judge_or_impossible_times_read_unknown(
    rows: tuple[ModelRecordedJob, ...],
) -> None:
    assert _read(*rows, after=1).verdict is EnumReadingVerdict.UNKNOWN


def test_packaged_contract_routes_the_reading_to_the_handler() -> None:
    declared = _contract()["handler_routing"]["handlers"][0]["handler"]
    handler = getattr(importlib.import_module(declared["module"]), declared["name"])

    assert handler is HandlerReleaseQueueWait


def test_packaged_contract_publishes_the_reading_as_its_terminal_event() -> None:
    contract = _contract()

    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.release-queue-wait-computed.v1"
    ]
    assert contract["terminal_event"] == contract["event_bus"]["publish_topics"][0]
