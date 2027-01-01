# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelCommitStatusesResult,
)
from omnimarket.nodes.node_required_contexts_read_compute.models import (
    ModelRequiredContextsAnswer,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_red_timing import (
    HandlerRedTiming,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_required_rollup import (
    HandlerRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
    RequiredListUnreadError,
)

red_timing = HandlerRedTiming.red_timing
required_rollup = HandlerRequiredRollup.required_rollup

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 30, 11, tzinfo=UTC)
_REPO = "org/repo"
_HEAD = "a" * 40
_FIRST = "2026-12-30T10:00:00Z"
_EARLY = "2026-12-30T10:01:00Z"
_END = "2026-12-30T10:02:00Z"
_LATE = "2026-12-30T10:03:00Z"
_RED = ModelCheckRun(
    id=13,
    name="unit",
    status="completed",
    conclusion="failure",
    started_at=_EARLY,
    completed_at=_END,
)
_JOBS = ModelCommitCheckRunsResult(
    repo=_REPO, head_sha=_HEAD, truncated=False, check_runs=[_RED]
)


def _rollup(jobs: ModelCommitCheckRunsResult, *names: str) -> ModelRequiredRollup:
    return required_rollup(
        repo=_REPO,
        number=5,
        base="dev",
        head=_HEAD,
        required=ModelRequiredContextsAnswer(
            repo=_REPO, branch="dev", contexts=names, audited_at=_NOW
        ),
        checks=jobs,
        statuses=ModelCommitStatusesResult(repo=_REPO, head_sha=_HEAD, truncated=False),
        now=_NOW,
        ci_read_at=_NOW.isoformat(),
        required_names_max_age=timedelta(hours=2),
    )


def test_forward_each_red_end_and_latest_pending_starts_in_required_order() -> None:
    runs = [
        ModelCheckRun(id=2, name="lint", status="in_progress", started_at=_EARLY),
        _RED,
        ModelCheckRun(id=17, name="types", status="in_progress", started_at=_END),
        ModelCheckRun(id=8, name="smoke", status="in_progress", started_at=_LATE),
        ModelCheckRun(id=92, name="smoke", status="in_progress", started_at=_FIRST),
        _RED.model_copy(
            update={"id": 88, "started_at": _FIRST, "completed_at": _EARLY}
        ),
        _RED.model_copy(update={"id": 16, "name": "build", "completed_at": _LATE}),
        _RED.model_copy(update={"id": 5, "name": "optional"}),
        ModelCheckRun(id=7, name="extra", status="in_progress", started_at=_FIRST),
    ]
    jobs = _JOBS.model_copy(update={"check_runs": runs})
    rollup = _rollup(jobs, "unit", "smoke", "build", "lint", "types")
    assert red_timing(rollup, jobs, _HEAD) == {
        "unit": (_END, (_LATE, _EARLY, _END)),
        "build": (_LATE, (_LATE, _EARLY, _END)),
    }


def test_missing_times_keep_their_slots() -> None:
    runs = [
        _RED.model_copy(update={"completed_at": None}),
        ModelCheckRun(id=3, name="lint", status="in_progress", started_at=_EARLY),
    ]
    jobs = _JOBS.model_copy(update={"check_runs": runs})
    rollup = _rollup(jobs, "unit", "missing", "lint")
    assert red_timing(rollup, jobs, _HEAD) == {"unit": ("", ("", _EARLY))}


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "other/repo"},
        {"head_sha": "b" * 40},
        {"truncated": True},
        {"check_name": "unit"},
    ],
)
def test_reject_unrelated_or_partial_jobs(change: dict[str, object]) -> None:
    rollup = _rollup(_JOBS, "unit")
    with pytest.raises(RequiredListUnreadError, match="red_subject_unread"):
        red_timing(rollup, _JOBS.model_copy(update=change), _HEAD)
