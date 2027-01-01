# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCiChecksResult,
    ModelCommitCheckRunsResult,
    ModelCommitStatus,
    ModelCommitStatusesResult,
)
from omnimarket.nodes.node_required_contexts_read_compute.models import (
    ModelRequiredContextsAnswer,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_required_rollup import (
    HandlerRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    RequiredListUnreadError,
)

required_rollup = HandlerRequiredRollup.required_rollup

pytestmark = pytest.mark.unit
_AT = datetime(2026, 12, 30, tzinfo=UTC)
_REPO = "org/repo"
_HEAD = "c" * 40
_REQUIRED = ModelRequiredContextsAnswer(
    repo=_REPO, branch="dev", contexts=("unit", "owner"), audited_at=_AT
)
_JOB = ModelCheckRun(
    name="unit",
    id=42,
    status="completed",
    conclusion="success",
    started_at=_AT.isoformat(),
)
_RUNS = ModelCommitCheckRunsResult(
    repo=_REPO,
    head_sha=_HEAD,
    truncated=False,
    check_runs=[
        _JOB,
        _JOB.model_copy(update={"name": "optional", "id": 3, "conclusion": "failure"}),
    ],
)
_STATUS = ModelCommitStatus(
    id=12, context="owner", state="success", created_at=_AT.isoformat()
)
_STATUSES = ModelCommitStatusesResult(
    repo=_REPO, head_sha=_HEAD, truncated=False, statuses=[_STATUS]
)


def _answer(
    required: ModelRequiredContextsAnswer = _REQUIRED,
    checks: ModelCommitCheckRunsResult = _RUNS,
    statuses: ModelCommitStatusesResult = _STATUSES,
    ci_read_at: str = _JOB.started_at or "",
) -> ModelCiChecksResult:
    return required_rollup(
        repo=_REPO,
        number=5,
        base="dev",
        head=_HEAD,
        required=required,
        checks=checks,
        statuses=statuses,
        now=_AT,
        ci_read_at=ci_read_at,
        required_names_max_age=timedelta(hours=2),
    )


def test_only_required_names_vote() -> None:
    answer = _answer()
    assert (answer.overall, answer.total, answer.passed, answer.failing_contexts) == (
        "green",
        2,
        2,
        [],
    )
    answer = _answer(statuses=_STATUSES.model_copy(update={"statuses": []}))
    assert (answer.overall, answer.total, answer.passed, answer.pending) == (
        "pending",
        2,
        1,
        1,
    )
    answer = _answer(
        checks=_RUNS.model_copy(
            update={"check_runs": [_JOB.model_copy(update={"conclusion": "failure"})]}
        )
    )
    assert (
        answer.overall,
        answer.total,
        answer.passed,
        answer.failed,
        answer.failing_contexts,
    ) == ("red", 2, 1, 1, ["unit"])


@pytest.mark.parametrize(
    "bad",
    [
        {"branch": "main"},
        {"repo": "other/repo"},
        {"contexts": ()},
        {"contexts": ("unit", "unit")},
        {"audited_at": _AT - timedelta(days=1)},
        {"audited_at": _AT + timedelta(seconds=1)},
    ],
)
def test_required_list_is_bound_and_current(bad: dict[str, object]) -> None:
    with pytest.raises(RequiredListUnreadError):
        _answer(_REQUIRED.model_copy(update=bad))


@pytest.mark.parametrize(
    "bad", [{"truncated": True}, {"repo": "org/wrong"}, {"head_sha": "d" * 40}]
)
def test_both_sources_match_the_scoped_head(bad: dict[str, object]) -> None:
    with pytest.raises(RequiredListUnreadError):
        _answer(checks=_RUNS.model_copy(update=bad))
    with pytest.raises(RequiredListUnreadError):
        _answer(statuses=_STATUSES.model_copy(update=bad))


def test_collision_never_credits_one_of_two_results() -> None:
    with pytest.raises(RequiredListUnreadError, match="ambiguous_check_source"):
        _answer(
            statuses=_STATUSES.model_copy(
                update={"statuses": [_STATUS.model_copy(update={"context": "unit"})]}
            )
        )
    with pytest.raises(RequiredListUnreadError, match="check_order_ambiguous"):
        _answer(
            checks=_RUNS.model_copy(
                update={
                    "check_runs": [
                        _JOB,
                        _JOB.model_copy(update={"id": 66, "conclusion": "failure"}),
                    ]
                }
            )
        )


@pytest.mark.parametrize("name", ["", " ", "\t"])
def test_required_context_must_have_a_name(name: str) -> None:
    with pytest.raises(RequiredListUnreadError, match="required_list_unread"):
        _answer(_REQUIRED.model_copy(update={"contexts": ("unit", name)}))


@pytest.mark.parametrize("field", ["started_at", "completed_at"])
def test_required_check_newer_than_reading_is_incomplete(field: str) -> None:
    newer = (_AT + timedelta(seconds=1)).isoformat()
    run = _JOB.model_copy(update={field: newer})
    with pytest.raises(RequiredListUnreadError, match="check_read_precedes_run"):
        _answer(checks=_RUNS.model_copy(update={"check_runs": [run]}))
    optional = run.model_copy(update={"name": "optional"})
    assert (
        _answer(
            checks=_RUNS.model_copy(update={"check_runs": [_JOB, optional]})
        ).overall
        == "green"
    )


def test_newer_commit_status_also_invalidates_older_reading() -> None:
    state = _STATUS.model_copy(
        update={"created_at": (_AT + timedelta(seconds=1)).isoformat()}
    )
    with pytest.raises(RequiredListUnreadError, match="check_read_precedes_status"):
        _answer(statuses=_STATUSES.model_copy(update={"statuses": [state]}))


def test_old_observation_may_still_cover_every_check() -> None:
    old = (_AT - timedelta(days=2)).isoformat()
    job = _JOB.model_copy(update={"started_at": old})
    state = _STATUS.model_copy(update={"created_at": old})
    answer = _answer(
        checks=_RUNS.model_copy(update={"check_runs": [job]}),
        statuses=_STATUSES.model_copy(update={"statuses": [state]}),
        ci_read_at=old,
    )
    assert answer.overall == "green"


@pytest.mark.parametrize("raw", ["", "2026-12-30T00:00:00", "2026-12-31T00:00:00Z"])
def test_reading_must_be_dated_and_not_in_future(raw: str) -> None:
    with pytest.raises(RequiredListUnreadError, match="check_time"):
        _answer(ci_read_at=raw)
