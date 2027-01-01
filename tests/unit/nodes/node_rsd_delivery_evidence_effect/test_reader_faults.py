# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Faults an independent reader planted that no earlier test turned red."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.models.model_ticket_io import EnumTicketOperation
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ModelTimedRead,
    collect,
    consistent_rollup,
    exact_job,
    identity,
    latest_check,
    people,
    proof_answer,
    read_rows,
    read_ticket,
    reading,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)

pytestmark = pytest.mark.unit


def _check(**overrides: object) -> ModelCheckRun:
    values: dict[str, object] = {
        "id": 1,
        "name": "unit",
        "status": "completed",
        "conclusion": "failure",
        "started_at": "2026-12-30T10:00:00Z",
    }
    values.update(overrides)
    return ModelCheckRun.model_validate(values)


def _page(**overrides: object) -> ModelCommitCheckRunsResult:
    values: dict[str, object] = {
        "repo": "org/project",
        "head_sha": "a" * 40,
        "truncated": False,
        "check_runs": [_check()],
    }
    values.update(overrides)
    return ModelCommitCheckRunsResult.model_validate(values)


def test_latest_check_rejects_a_page_for_a_different_head() -> None:
    page = _page(head_sha="b" * 40)
    with pytest.raises(ValueError, match="incomplete_check_history"):
        latest_check(page, "a" * 40, "unit")


def test_latest_check_rejects_a_naive_start_time() -> None:
    older = _check(id=1, started_at="2026-12-30T09:00:00Z")
    naive = _check(id=2, started_at="2026-12-30T10:00:00")
    page = _page(check_runs=[older, naive])
    with pytest.raises(ValueError, match="check_start_has_no_zone"):
        latest_check(page, page.head_sha, "unit")


def _run(**overrides: object) -> ModelWorkflowRunSummary:
    values: dict[str, object] = {
        "id": 121,
        "name": "CI",
        "workflow_id": 94,
        "head_sha": "a" * 40,
        "event": "pull_request",
        "run_number": 1,
        "run_attempt": 2,
        "created_at": "2026-12-30T10:00:00Z",
        "updated_at": "2026-12-30T10:05:00Z",
        "html_url": "https://example.org/run",
    }
    values.update(overrides)
    return ModelWorkflowRunSummary.model_validate(values)


def _job(**overrides: object) -> ModelRunJob:
    values: dict[str, object] = {
        "id": 11,
        "name": "unit",
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 2,
    }
    values.update(overrides)
    return ModelRunJob.model_validate(values)


def _workflows(**overrides: object) -> ModelWorkflowRunsResult:
    values: dict[str, object] = {
        "repo": "org/project",
        "truncated": False,
        "runs": [_run()],
    }
    values.update(overrides)
    return ModelWorkflowRunsResult.model_validate(values)


def _jobs_page(**overrides: object) -> ModelRunJobsResult:
    values: dict[str, object] = {
        "repo": "org/project",
        "run_id": 121,
        "truncated": False,
        "jobs": [_job()],
    }
    values.update(overrides)
    return ModelRunJobsResult.model_validate(values)


def test_exact_job_rejects_truncated_workflows() -> None:
    check = _check(id=11, name="unit")
    with pytest.raises(ValueError, match="incomplete_workflows"):
        exact_job("a" * 40, check, _workflows(truncated=True), [_jobs_page()])


def test_exact_job_rejects_a_truncated_jobs_page() -> None:
    check = _check(id=11, name="unit")
    with pytest.raises(ValueError, match="incomplete_or_unrelated_jobs"):
        exact_job("a" * 40, check, _workflows(), [_jobs_page(truncated=True)])


def _ci(**overrides: object) -> ModelRequiredRollup:
    values: dict[str, object] = {
        "repo": "org/project",
        "pr_number": 7,
        "total": 3,
        "passed": 1,
        "failed": 1,
        "pending": 1,
        "overall": "red",
        "failing_contexts": ["unit"],
        "required_names": ("unit", "lint", "green"),
        "pending_names": ("lint",),
    }
    values.update(overrides)
    return ModelRequiredRollup.model_validate(values)


def _row(**overrides: object) -> ModelPrStateRow:
    values: dict[str, object] = {
        "repo": "org/project",
        "pr_number": 7,
        "state": "open",
        "head_sha": "a" * 40,
        "base": "main",
        "head_ref": "feature",
        "title": "Example",
        "draft": False,
        "author": "octocat",
        "author_is_bot": False,
        "labels": [],
        "armed": False,
        "queued": False,
        "watcher_class": "standard",
        "required_verdict": "RED",
        "red_contexts": ["unit"],
        "pending_contexts": ["lint"],
        "ci_read_at": "2026-12-30T10:05:00Z",
        "merged_at": "",
        "observed_at": "2026-12-30T10:05:00Z",
    }
    values.update(overrides)
    return ModelPrStateRow.model_validate(values)


def test_consistent_rollup_rejects_a_total_that_does_not_add_up() -> None:
    assert consistent_rollup(_ci(), _row()) is True
    assert consistent_rollup(_ci(total=4), _row()) is False


# The cases below were written by hand: each covers one planted fault that stayed green.
_NOW = datetime(2026, 12, 30, tzinfo=UTC)
_REQ = ModelRsdDeliveryEvidenceRequest(
    repo="example/project", number=17, correlation_id=UUID(int=151)
)


def _project(ports: Mock) -> None:
    ports.project.side_effect = None
    ports.project.return_value = _row(
        repo=_REQ.repo,
        pr_number=17,
        base="dev",
        title="OMN-123",
        required_verdict="GREEN",
        red_contexts=[],
        pending_contexts=[],
        ci_read_at=_NOW.isoformat(),
        observed_at=_NOW,
    )


def test_a_closed_claim_is_not_counted_as_an_owner(evidence_ports: Mock) -> None:
    answer = evidence_ports.ledger.handle.side_effect
    claim = ModelWorkLedgerRowRecord(
        row_id="closed",
        row_ts=_NOW,
        row_type="CLAIM",
        row_lane="first",
        text="claim",
        raw_row="claim",
        source="db",
    )
    seen: list[str] = []

    def ledger(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        seen.append(request.query.value)
        if request.query == EnumWorkLedgerQueryKind.OPEN_CLAIMS:
            return ModelWorkLedgerQueryResult(
                correlation_id=request.correlation_id,
                query=request.query,
                window_since=None,
                window_until=_NOW,
            )
        page: ModelWorkLedgerQueryResult = answer(request)
        return page.model_copy(
            update={"rows": (claim,), "lines": (claim.text,), "matched": 1}
        )

    evidence_ports.ledger.handle.side_effect = ledger
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    assert EnumWorkLedgerQueryKind.OPEN_CLAIMS.value in seen
    assert reads.claims.value == ()
    assert people(reads).owner_candidates == ()


@pytest.mark.parametrize("revision", [None, "", "abc123"])
def test_a_merge_without_its_revision_is_refused(
    evidence_ports: Mock, revision: str | None
) -> None:
    _project(evidence_ports)
    calls = list(evidence_ports.gateway.read.side_effect)
    merged = calls[0].model_copy(
        update={"state": "MERGED", "merged": True, "merge_commit_sha": revision}
    )
    calls[0] = calls[-1] = merged
    evidence_ports.gateway.read.side_effect = calls
    evidence_ports.project.return_value = (
        evidence_ports.project.return_value.model_copy(
            update={"state": EnumPrState.MERGED}
        )
    )
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    with pytest.raises(ValueError, match="invalid_merge"):
        identity(reads)


def test_a_reading_with_neither_value_nor_error_is_named() -> None:
    empty: ModelTimedRead[str] = ModelTimedRead(at=_NOW, value=None, error=None)
    answer = reading(empty, "x")
    assert answer.state == ReadingState.not_read
    assert answer.error == "missing_result"
    assert answer.value is None


def test_a_proof_that_did_not_check_the_ledger_has_no_answer(
    evidence_ports: Mock,
) -> None:
    evidence_ports.proof.read.return_value = ModelProofObservation(
        answer="PROVEN", reasons=(), proof="head", exempt="", ledger_checked=False
    )
    answer = proof_answer(collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id))
    assert answer.passed is None
    assert answer.source.error == "proof_unreadable"


@pytest.mark.parametrize("status", ["refused", "failed", "error"])
def test_a_ticket_reply_that_was_not_read_is_refused(status: str) -> None:
    tracker = Mock()
    tracker.handle.return_value = SimpleNamespace(
        status=status,
        operation=EnumTicketOperation.READ,
        ticket_id="OMN-123",
        ticket_status="Done",
    )
    with pytest.raises(ValueError, match="ticket_read_mismatch"):
        read_ticket(tracker, "OMN-123")


@pytest.mark.parametrize(
    ("fault", "limit", "code"),
    [
        ("changed", 3, "ledger_window_changed"),
        ("missing", 3, "ledger_page_missing"),
        ("failed", 3, "ledger_read_failed"),
        ("cap", 1, "ledger_page_limit"),
    ],
)
def test_ticket_read_names_the_unavailable_page(
    fault: str, limit: int, code: str
) -> None:
    calls: list[str | None] = []

    def handle(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        calls.append(request.cursor)
        if request.cursor and fault == "failed":
            raise RuntimeError("sensitive cursor")
        key = str(len(calls))
        row = ModelWorkLedgerRowRecord(
            row_id=key,
            row_ts=_NOW,
            row_type="STATUS",
            row_lane="reader",
            text=key,
            raw_row=key,
            source="db",
        )
        return ModelWorkLedgerQueryResult(
            correlation_id=request.correlation_id,
            query=request.query,
            window_since=request.since,
            window_until=request.until,
            matched=3 if request.cursor and fault == "changed" else 2,
            rows=() if request.cursor and fault == "missing" else (row,),
            lines=() if request.cursor and fault == "missing" else (key,),
            next_cursor=None if request.cursor else "next",
        )

    port = Mock()
    port.handle.side_effect = handle
    with pytest.raises(ValueError, match=rf"^{code}:ticket_page_2$"):
        read_rows(
            port,
            correlation_id=UUID(int=2),
            since=_NOW - timedelta(hours=1),
            until=_NOW,
            ticket="OMN-123",
            max_pages=limit,
        )


def test_open_facts_of_another_head_are_refused(evidence_ports: Mock) -> None:
    _project(evidence_ports)
    calls = list(evidence_ports.gateway.read.side_effect)
    stale = calls[1].prs[0].model_copy(update={"head_sha": "c" * 40})
    calls[1] = calls[1].model_copy(update={"prs": [stale]})
    calls[-1] = calls[0]
    evidence_ports.gateway.read.side_effect = calls
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    with pytest.raises(ValueError, match="open_pr_facts_disagree"):
        identity(reads)


def test_the_entry_point_payload_of_parsed_json_is_accepted() -> None:
    # `onex node --input` hands the model the parsed JSON, so the id is a string.
    payload = {
        "repo": "org/project",
        "number": 7,
        "correlation_id": "00000000-0000-0000-0000-000000000151",
    }
    request = ModelRsdDeliveryEvidenceRequest.model_validate(payload)
    assert request.correlation_id == UUID(int=0x151)
    with pytest.raises(ValueError, match="number"):
        ModelRsdDeliveryEvidenceRequest.model_validate({**payload, "number": "7"})


def test_ticket_rejects_an_untyped_answer_before_reading_fields() -> None:
    tracker = Mock()
    tracker.handle.return_value = object()
    with pytest.raises(ValueError, match="ticket_read_mismatch"):
        read_ticket(tracker, "OMN-123")


def test_collect_names_invalid_port_answers(evidence_ports: Mock) -> None:
    evidence_ports.project.side_effect = None
    evidence_ports.project.return_value = object()
    evidence_ports.proof.read.return_value = object()
    evidence_ports.ledger.handle.side_effect = None
    evidence_ports.ledger.handle.return_value = object()
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    assert reads.projection.error == "unexpected_port_reply"
    assert reads.proof.error == "unexpected_port_reply"
    assert reads.by_pr.error == "ledger_page_mismatch:pr_page_1"


@pytest.mark.parametrize("timestamp", [None, "", "invalid"])
def test_missing_time_cannot_supersede_a_failure(timestamp: str | None) -> None:
    red = _check()
    green = red.model_copy(
        update={"id": 2, "started_at": timestamp, "conclusion": "success"}
    )
    for order in ([red, green], [green, red]):
        with pytest.raises(ValueError, match="check_start_unread"):
            latest_check(_page(check_runs=order), "a" * 40, red.name)
