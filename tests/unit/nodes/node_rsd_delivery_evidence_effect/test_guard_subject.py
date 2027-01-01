# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Each subject, check, job and proof guard refuses the one thing it names."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from pydantic import BaseModel

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelJobStep,
    ModelMergedPrResult,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.models.pr_state.model_pr_state_page_fetch import ModelPrStatePageResult
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_read_result import (
    ModelPrStateReadFresh,
    ModelPrStateReadResult,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_evidence_checks import RedCause
from omnimarket.models.scm import EnumScmLocalRead, ModelScmLocalReadResult
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_proof_read import (
    ProofRead,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_required_rollup import (
    HandlerRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ModelRedFacts,
    ModelRedHistory,
    ModelSourceReads,
    ModelTimedRead,
    ProjectionRead,
    _started,
    capture,
    capture_sources,
    checks,
    collect,
    consistent_rollup,
    exact_job,
    failure_source,
    identity,
    latest_check,
    proof_answer,
    read_red_facts,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
    RequiredListUnreadError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)

pytestmark = pytest.mark.unit
_AT = datetime(2026, 12, 30, tzinfo=UTC)
_REPO = "example/project"
_HEAD = "a" * 40
_GUARDS = ("Refuse a draft",)


def _row(**change: Any) -> ModelPrStateRow:
    return ModelPrStateRow(
        repo=_REPO,
        pr_number=17,
        state=EnumPrState.OPEN,
        head_sha=_HEAD,
        base="dev",
        head_ref="feature",
        title="OMN-123",
        draft=False,
        author="writer",
        author_is_bot=False,
        labels=(),
        armed=False,
        queued=False,
        watcher_class="observer",
        required_verdict="GREEN",
        red_contexts=(),
        pending_contexts=(),
        ci_read_at=_AT.isoformat(),
        merged_at="",
        observed_at=_AT,
    ).model_copy(update=change)


def _pr(**change: Any) -> ModelMergedPrResult:
    return ModelMergedPrResult(
        repo=_REPO,
        pr_number=17,
        state="OPEN",
        merged=False,
        head_sha=_HEAD,
        head_ref="feature",
        base_ref="dev",
    ).model_copy(update=change)


def _job(**change: Any) -> ModelRunJob:
    return ModelRunJob(
        id=41,
        name="CI",
        run_attempt=1,
        status="completed",
        conclusion="failure",
        steps=[
            ModelJobStep(
                number=3, name="tests", status="completed", conclusion="failure"
            )
        ],
    ).model_copy(update=change)


def _check(**change: Any) -> ModelCheckRun:
    return ModelCheckRun(
        id=41,
        name="CI",
        status="completed",
        conclusion="failure",
        started_at=_AT.isoformat(),
    ).model_copy(update=change)


def _checks_page(*runs: ModelCheckRun, **change: Any) -> ModelCommitCheckRunsResult:
    return ModelCommitCheckRunsResult(
        repo=_REPO, head_sha=_HEAD, truncated=False, check_runs=list(runs)
    ).model_copy(update=change)


def _run(**change: Any) -> ModelWorkflowRunSummary:
    return ModelWorkflowRunSummary(
        id=81,
        name="ci",
        workflow_id=90,
        head_sha=_HEAD,
        event="pull_request",
        run_number=1,
        run_attempt=1,
        created_at=_AT.isoformat(),
        updated_at=_AT.isoformat(),
        html_url="https://example.org",
    ).model_copy(update=change)


def _runs(*runs: ModelWorkflowRunSummary) -> ModelWorkflowRunsResult:
    return ModelWorkflowRunsResult(repo=_REPO, truncated=False, runs=list(runs))


def _jobs(*jobs: ModelRunJob, **change: Any) -> ModelRunJobsResult:
    return ModelRunJobsResult(
        repo=_REPO, run_id=81, jobs=list(jobs), truncated=False
    ).model_copy(update=change)


def _facts(*, record: dict[str, Any] | None = None, **change: Any) -> ModelRedFacts:
    subject = {"repo": _REPO, "pr_number": 17, "head_sha": _HEAD}
    entry = {
        **subject,
        "job_id": 41,
        "check": "CI",
        "digest_kind": "junit",
        "outcome": "failed_call",
        **(record or {}),
    }
    return ModelRedFacts.model_validate(
        {**subject, "status": "found", "records": [entry]}
    ).model_copy(update=change)


def test_a_matching_junit_record_proves_the_failure() -> None:
    assert _facts().proves_failure(_job(), "tests")


@pytest.mark.parametrize(
    "facts",
    [
        _facts(status="not_filled"),
        _facts(record={"repo": "example/other"}),
        _facts(record={"check": "lint"}),
    ],
)
def test_a_record_of_something_else_proves_nothing(facts: ModelRedFacts) -> None:
    assert not facts.proves_failure(_job(), "tests")


def _red_answer(result: dict[str, Any] | None = None, **change: Any) -> Mock:
    answer = {
        "answered": True,
        "read": EnumScmLocalRead.RED_FACTS,
        "repo": _REPO,
        "pr_number": 17,
        "result": {**_facts().model_dump(mode="json"), **(result or {})},
        **change,
    }
    return Mock(
        handle=Mock(return_value=ModelScmLocalReadResult.model_construct(**answer))
    )


def test_a_red_facts_answer_for_this_head_is_taken() -> None:
    assert read_red_facts(_red_answer(), _REPO, 17, _HEAD).status == "found"


@pytest.mark.parametrize(
    "change",
    [
        {"answered": False},
        {"read": "something_else"},
        {"repo": "example/other"},
        {"pr_number": 18},
    ],
)
def test_an_answer_to_another_question_is_unavailable(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"^red_facts_unavailable$"):
        read_red_facts(_red_answer(**change), _REPO, 17, _HEAD)


@pytest.mark.parametrize(
    "result", [{"repo": "example/other"}, {"pr_number": 18}, {"status": "other"}]
)
def test_facts_about_another_change_are_a_mismatch(result: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"^red_facts_mismatch$"):
        read_red_facts(_red_answer(result), _REPO, 17, _HEAD)


def _red_rollup(
    ci: dict[str, Any] | None = None, row: dict[str, Any] | None = None
) -> bool:
    observed = {
        "required_verdict": "RED",
        "red_contexts": ("test",),
        "pending_contexts": ("lint",),
        **(row or {}),
    }
    answer = ModelRequiredRollup(
        repo=_REPO,
        pr_number=17,
        overall="red",
        total=2,
        passed=0,
        failed=1,
        pending=1,
        failing_contexts=["test"],
        required_names=("test", "lint"),
        pending_names=("lint",),
    ).model_copy(update=ci or {})
    return consistent_rollup(answer, _row(**observed))


@pytest.mark.parametrize(
    ("ci", "row"),
    [
        ({"repo": "example/other"}, None),
        ({"overall": "pending"}, None),
        (None, {"required_verdict": "GREEN"}),
        (
            {"failed": 2, "total": 3, "failing_contexts": ["test", "test"]},
            {"red_contexts": ("test", "test")},
        ),
        ({"failing_contexts": ["other"]}, None),
        ({"failing_contexts": [" "]}, {"red_contexts": (" ",)}),
    ],
)
def test_two_sources_must_agree_on_the_rollup(
    ci: dict[str, Any] | None, row: dict[str, Any] | None
) -> None:
    assert _red_rollup()
    assert not _red_rollup(ci, row)


def test_a_check_without_a_start_is_not_a_date() -> None:
    with pytest.raises(ValueError, match="check_start_unread"):
        _started(_check(started_at=None))


@pytest.mark.parametrize(
    ("page", "code"),
    [
        (_checks_page(_check(), truncated=True), "incomplete_check_history"),
        (_checks_page(), "ambiguous_or_missing_check"),
        (
            _checks_page(_check(), _check(id=42, app_slug="other")),
            "ambiguous_or_missing_check",
        ),
        (_checks_page(_check(status="in_progress")), "no_finished_failure"),
    ],
)
def test_only_the_latest_finished_failure_counts(
    page: ModelCommitCheckRunsResult, code: str
) -> None:
    assert latest_check(_checks_page(_check()), _HEAD, "CI") == _check()
    with pytest.raises(ValueError, match=rf"^{code}$"):
        latest_check(page, _HEAD, "CI")


def test_a_job_is_tied_to_its_check_by_id_and_attempt() -> None:
    assert exact_job(_HEAD, _check(), _runs(_run()), [_jobs(_job())]) == (
        _run(),
        _job(),
    )


@pytest.mark.parametrize(
    ("runs", "pages", "code"),
    [
        (_runs(_run(), _run()), [_jobs(_job())], "incomplete_or_duplicate_runs"),
        (
            _runs(_run(), _run(id=82)),
            [_jobs(_job())],
            "incomplete_or_duplicate_runs",
        ),
        (
            _runs(_run()),
            [_jobs(_job(), repo="example/other")],
            "incomplete_or_unrelated_jobs",
        ),
        (
            _runs(_run(run_attempt=0)),
            [_jobs(_job(run_attempt=0))],
            "job_disagrees_with_check",
        ),
        (_runs(_run()), [_jobs(_job(name="lint"))], "job_disagrees_with_check"),
        (
            _runs(_run()),
            [_jobs(_job(status="in_progress"))],
            "job_disagrees_with_check",
        ),
        (
            _runs(_run()),
            [_jobs(_job(conclusion="success"))],
            "job_disagrees_with_check",
        ),
    ],
)
def test_a_job_that_cannot_be_tied_is_refused(
    runs: ModelWorkflowRunsResult, pages: list[ModelRunJobsResult], code: str
) -> None:
    with pytest.raises(ValueError, match=rf"^{code}$"):
        exact_job(_HEAD, _check(), runs, pages)


def _timed(value: Any, error: str | None = None) -> ModelTimedRead[Any]:
    return ModelTimedRead[Any](at=_AT, value=value, error=error)


def _history(**change: Any) -> ModelRedHistory:
    return ModelRedHistory(
        head=_HEAD,
        checks=_timed(_checks_page(_check())),
        runs=_timed(_runs(_run())),
        pages=(_timed(_jobs(_job())),),
    ).model_copy(update=change)


@pytest.mark.parametrize("missing", ["checks", "runs"])
def test_unread_history_locates_nothing(missing: str) -> None:
    assert _history().locate("CI") == (_run(), _job())
    with pytest.raises(ValueError, match=r"^history_unread$"):
        _history(**{missing: _timed(None, "TimeoutError")}).locate("CI")


@pytest.mark.parametrize(
    "job",
    [
        _job(status="in_progress"),
        _job(steps=[_job().steps[0].model_copy(update={"name": "  "})]),
        _job(steps=[_job().steps[0].model_copy(update={"status": "queued"})]),
        _job(
            steps=[
                _job().steps[0],
                _job().steps[0].model_copy(update={"conclusion": "success"}),
            ]
        ),
    ],
)
def test_an_unfinished_or_unclear_step_stays_unclassified(job: ModelRunJob) -> None:
    facts = _facts()
    assert failure_source(_job(), draft=False, guard_names=_GUARDS, facts=facts) == (
        "test_result",
        "tests",
    )
    assert failure_source(job, draft=False, guard_names=_GUARDS, facts=facts) == (
        "unclassified",
        None,
    )


def test_no_guard_names_means_no_test_verdict() -> None:
    assert failure_source(_job(), draft=False, guard_names=(), facts=_facts()) == (
        "unclassified",
        "tests",
    )


def _ci(**change: Any) -> ModelRequiredRollup:
    return ModelRequiredRollup(
        repo=_REPO,
        pr_number=17,
        overall="red",
        total=1,
        passed=0,
        failed=1,
        pending=0,
        failing_contexts=["CI"],
        required_names=("CI",),
        pending_names=(),
    ).model_copy(update=change)


def _reads(ports: Mock, **change: Any) -> ModelSourceReads:
    """A red open change whose every source agrees."""
    ports.project.side_effect = None
    ports.project.return_value = _row(required_verdict="RED", red_contexts=("CI",))
    calls = list(ports.gateway.read.side_effect)
    calls[-1] = calls[0]
    ports.gateway.read.side_effect = calls
    reads = collect(ports, _REPO, 17, UUID(int=31))
    base = {
        "checks": _timed(_ci()),
        "history": _history(),
        "red_facts": _timed(_facts()),
    }
    return reads.model_copy(update={**base, **change})


_POLICY = ModelPrStateReadPolicy(
    projection_topic="fixture",
    max_row_age_seconds=300,
    wait_poll_seconds=1,
    terminal_verdicts=("GREEN",),
    terminal_states=(),
)


def _record(reads: ModelSourceReads, **subject: Any) -> Any:
    found = identity(reads).model_copy(update=subject)
    return checks(reads, found, _GUARDS)


def test_a_test_failure_carries_its_job_and_digest(evidence_ports: Mock) -> None:
    result = _record(_reads(evidence_ports))
    failing = result.failing[0]
    assert result.read_whole
    assert (failing.run, failing.attempt, failing.cause) == (
        "81",
        1,
        RedCause("test_result"),
    )
    assert (failing.digest_kind, failing.red_outcome) == ("junit", "failed_call")


@pytest.mark.parametrize(
    "facts",
    [None, _timed(None, "TimeoutError"), _timed(_facts(record={"job_id": 99}))],
)
def test_a_failure_without_its_record_carries_no_digest(
    evidence_ports: Mock, facts: ModelTimedRead[ModelRedFacts] | None
) -> None:
    failing = _record(_reads(evidence_ports, red_facts=facts)).failing[0]
    assert failing.cause == RedCause.unclassified
    assert (failing.run, failing.digest_kind, failing.red_outcome) == ("81", None, None)


def test_a_guard_failure_carries_no_digest(evidence_ports: Mock) -> None:
    step = _job().steps[0].model_copy(update={"name": "Refuse a draft"})
    history = _history(pages=(_timed(_jobs(_job(steps=[step]))),))
    failing = _record(_reads(evidence_ports, history=history)).failing[0]
    assert failing.cause == RedCause("stale_draft_run")
    assert (failing.digest_kind, failing.red_outcome) == (None, None)


@pytest.mark.parametrize("history", [None, _history(head="b" * 40)])
def test_history_of_another_head_locates_no_job(
    evidence_ports: Mock, history: ModelRedHistory | None
) -> None:
    result = _record(_reads(evidence_ports, history=history))
    assert (result.failing[0].run, result.failing[0].attempt) == (None, None)
    assert not result.read_whole


def test_a_whole_history_of_another_head_locates_no_job(evidence_ports: Mock) -> None:
    other = "b" * 40
    history = _history(
        head=other,
        checks=_timed(_checks_page(_check(), head_sha=other)),
        runs=_timed(_runs(_run(head_sha=other))),
    )
    assert history.locate("CI") == (_run(head_sha=other), _job())
    result = _record(_reads(evidence_ports, history=history))
    assert (result.failing[0].run, result.failing[0].attempt) == (None, None)
    assert not result.read_whole


@pytest.mark.parametrize(
    "change",
    [
        {"checks": _timed(None, "TimeoutError")},
        {"checks": _timed(_ci(overall="unread"))},
    ],
)
def test_an_unread_rollup_forbids_checks(
    evidence_ports: Mock, change: dict[str, Any]
) -> None:
    reads = _reads(evidence_ports)
    subject = identity(reads)
    with pytest.raises(ValueError, match=r"^rollup_unread$"):
        checks(reads.model_copy(update=change), subject, _GUARDS)


def test_checks_need_a_row_and_a_head(evidence_ports: Mock) -> None:
    reads = _reads(evidence_ports)
    subject = identity(reads)
    unread = subject.head_source_two.model_copy(update={"value": None})
    for change, found in (
        ({"projection": _timed(None, "TimeoutError")}, subject),
        ({}, subject.model_copy(update={"head_source_two": unread})),
    ):
        with pytest.raises(ValueError, match=r"^rollup_unread$"):
            checks(reads.model_copy(update=change), found, _GUARDS)


def test_an_unread_rollup_is_a_named_refusal(evidence_ports: Mock) -> None:
    reads = _reads(evidence_ports, checks=_timed(None, "TimeoutError"))
    request = ModelRsdDeliveryEvidenceRequest(
        repo=_REPO, number=17, correlation_id=UUID(int=32)
    )
    build = Mock()
    assert capture(request, reads, build).refusal == "rollup_unread"
    build.assert_not_called()


class _Judge:
    def __init__(self, row: ModelPrStateRow, age: int) -> None:
        self.row = row
        self.age = age

    def handle(self, request: object) -> ModelPrStateReadResult:
        fresh = ModelPrStateReadFresh.model_construct(
            row=self.row, row_age_seconds=self.age
        )
        return ModelPrStateReadResult.model_construct(result=fresh)


def _project(
    *rows: ModelPrStateRow,
    answer: ModelPrStateRow | None = None,
    age: int = 0,
    now: datetime = _AT,
) -> ModelPrStateRow:
    page = ModelPrStateProjectionPage(
        topic="fixture", rows=rows, truncated=False, latest_event_at=_AT
    )
    source = Mock(
        handle=Mock(return_value=ModelPrStatePageResult(result=page)),
    )
    judge = _Judge(answer or rows[0], age)
    return ProjectionRead(source, judge, _POLICY, lambda: now, max_pages=1).read(
        _REPO, 17
    )


@pytest.mark.parametrize(
    ("rows", "extra"),
    [
        ((_row(repo="example/other"),), {}),
        ((_row(pr_number=18),), {}),
        ((_row(),), {"answer": _row(head_sha="b" * 40)}),
        ((_row(),), {"now": _AT - timedelta(seconds=1)}),
        ((_row(),), {"age": -1}),
    ],
)
def test_a_row_that_is_not_the_asked_one_is_a_mismatch(
    rows: tuple[ModelPrStateRow, ...], extra: dict[str, Any]
) -> None:
    assert _project(_row()) == _row()
    code = "projection_page_stale" if "now" in extra else "projection_row_mismatch"
    with pytest.raises(ValueError, match=rf"^{code}$"):
        _project(*rows, **extra)


@pytest.mark.parametrize(
    "other",
    [
        _row(repo="example/other", head_sha="b" * 40),
        _row(pr_number=18, head_sha="b" * 40),
        _row(head_sha="b" * 40, observed_at=_AT - timedelta(seconds=1)),
    ],
)
def test_another_change_or_an_older_row_is_not_ambiguity(
    other: ModelPrStateRow,
) -> None:
    assert _project(_row(), other) == _row()


def test_a_time_without_a_zone_never_reads_current() -> None:
    with pytest.raises(RequiredListUnreadError, match="check_time_unread"):
        HandlerRequiredRollup._read_time(_AT.replace(tzinfo=None).isoformat())


class _Request(BaseModel):
    repo: str
    number: int
    head: str
    base: str
    check_ledger: bool = False


@pytest.mark.parametrize("basis", [{"proof": "head"}, {"exempt": "docs"}])
def test_either_a_proof_or_an_exemption_carries_proven(basis: dict[str, str]) -> None:
    reply = {"answer": "PROVEN", "reasons": (), "ledger_checked": True}
    reply |= {"proof": "", "exempt": "", **basis}
    answer = ProofRead(_Request, lambda _: ModelProofObservation(**reply)).read(
        _REPO, 17, "dev", _HEAD
    )
    assert answer.answer == "PROVEN"


def test_a_blank_base_is_no_proof_subject() -> None:
    gate = Mock()
    with pytest.raises(ValueError, match=r"^incomplete_proof_subject$"):
        ProofRead(_Request, gate).read(_REPO, 17, "  ", _HEAD)
    gate.assert_not_called()


def test_a_proof_answer_without_a_head_passes_nothing(evidence_ports: Mock) -> None:
    reads = _reads(evidence_ports, before=_timed(None, "TimeoutError"))
    answer = proof_answer(reads)
    assert answer.passed is None
    assert answer.source.error == "proof_unreadable"


def _sources(reads: ModelSourceReads) -> dict[str, Any]:
    return {s.name: s.reading for s in capture_sources(reads)}


def test_sources_carry_the_values_they_read(evidence_ports: Mock) -> None:
    sources = _sources(_reads(evidence_ports, checks=_timed(_ci(overall="green"))))
    assert sources["merged_pr"].value == _HEAD
    assert sources["ci_checks"].value == "green"
    assert sources["ci_checks"].error is None
    assert sources["run_jobs.0"].value == "81"


def test_unread_sources_carry_no_value(evidence_ports: Mock) -> None:
    failed = _timed(None, "TimeoutError")
    reads = _reads(evidence_ports, before=failed, history=_history(pages=(failed,)))
    sources = _sources(reads)
    assert sources["merged_pr"].error == "TimeoutError"
    assert sources["run_jobs.0"].value is None
    assert "draft_from_pr_state" not in sources


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"base_ref": "  "}, "missing_head_or_base"),
        ({"head_sha": "abc"}, "missing_head_or_base"),
        (
            {"state": "CLOSED", "merged": True, "merge_commit_sha": "c" * 40},
            "invalid_merge",
        ),
    ],
)
def test_a_broken_subject_has_no_state(
    evidence_ports: Mock, change: dict[str, Any], code: str
) -> None:
    subject = _timed(_pr(**change))
    with pytest.raises(ValueError, match=rf"^{code}$"):
        identity(_reads(evidence_ports, before=subject, after=subject))


_MERGED = {"state": "MERGED", "merged": True, "merge_commit_sha": "c" * 40}


@pytest.mark.parametrize(
    "after",
    [_pr(state="CLOSED"), _pr(base_ref="main"), _pr(merge_commit_sha="d" * 40)],
)
def test_a_subject_that_changed_is_refused(
    evidence_ports: Mock, after: ModelMergedPrResult
) -> None:
    with pytest.raises(ValueError, match=r"^subject_changed$"):
        identity(_reads(evidence_ports, after=_timed(after)))


@pytest.mark.parametrize("change", [{"base": "main"}, {"state": EnumPrState.CLOSED}])
def test_a_projection_that_disagrees_is_refused(
    evidence_ports: Mock, change: dict[str, Any]
) -> None:
    row = _timed(_row(**change))
    with pytest.raises(ValueError, match=r"^projection_disagrees$"):
        identity(_reads(evidence_ports, projection=row))


@pytest.mark.parametrize("change", [{"base_ref": "main"}, {"draft": True}])
def test_open_facts_that_disagree_are_refused(
    evidence_ports: Mock, change: dict[str, Any]
) -> None:
    reads = _reads(evidence_ports)
    fact = reads.facts.value
    assert fact is not None
    changed = reads.model_copy(update={"facts": _timed(fact.model_copy(update=change))})
    with pytest.raises(ValueError, match=r"^open_pr_facts_disagree$"):
        identity(changed)


@pytest.mark.parametrize(
    ("missing", "code"),
    [
        ("before", "identity_unread"),
        ("ticket_id", "ticket_unread"),
        ("ticket", "ticket_unread"),
    ],
)
def test_an_unread_part_of_identity_is_named(
    evidence_ports: Mock, missing: str, code: str
) -> None:
    reads = _reads(evidence_ports, **{missing: _timed(None, "TimeoutError")})
    with pytest.raises(ValueError, match=rf"^{code}$"):
        identity(reads)


def test_only_a_merged_change_names_its_merge(evidence_ports: Mock) -> None:
    merged = _timed(_pr(**_MERGED))
    row = _timed(_row(state=EnumPrState.MERGED))
    reads = _reads(evidence_ports, before=merged, after=merged, projection=row)
    assert identity(reads).merge_revision == "c" * 40
