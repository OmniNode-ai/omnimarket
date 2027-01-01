# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Each ledger, claim, ticket and reader guard refuses the one thing it names."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.models.model_github_gateway_io import ModelWorkflowRunsResult
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    HandlerRsdDeliveryEvidence,
    ModelSourceReads,
    ModelTimedRead,
    Rows,
    collect,
    confirm_lane,
    matching_claims,
    people,
    read_history,
    read_once,
    read_rows,
    read_ticket,
    readings,
)

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 31, tzinfo=UTC)
_SINCE = _NOW - timedelta(hours=1)
_ID = UUID(int=7)
_REPO = "example/project"
_HEAD = "a" * 40


def _record(row_id: str = "r1", **change: Any) -> ModelWorkLedgerRowRecord:
    return ModelWorkLedgerRowRecord(
        row_id=row_id,
        row_ts=_NOW,
        row_type="CLAIM",
        row_lane="first",
        text="claim",
        raw_row="claim",
        source="db",
    ).model_copy(update=change)


def _claim(lane: str = "first", **change: Any) -> ModelWorkLedgerOpenClaim:
    return ModelWorkLedgerOpenClaim(
        lane=lane,
        claim=_record(row_lane=lane),
        ticket="OMN-123",
        pr="project#17",
        newest_row_stamp=_NOW.isoformat(),
        newest_row_kind="CLAIM",
        rows=1,
        host="local",
        run="test",
        leases=(),
    ).model_copy(update=change)


def _page(
    request: ModelWorkLedgerQueryRequest, *rows: ModelWorkLedgerRowRecord, **change: Any
) -> ModelWorkLedgerQueryResult:
    return ModelWorkLedgerQueryResult(
        query=request.query,
        correlation_id=request.correlation_id,
        window_since=request.since,
        window_until=request.until or _NOW,
        matched=len(rows),
        rows=rows,
    ).model_copy(update=change)


def _rows_port(*changes: dict[str, Any]) -> Mock:
    """Answer each call with the next change applied to a one-row page."""
    queue = list(changes)

    def handle(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        change = dict(queue.pop(0))
        rows = change.pop("rows", (_record(),))
        return _page(request, *rows, **change)

    return Mock(handle=Mock(side_effect=handle))


def _read(port: Mock, **change: Any) -> tuple[ModelWorkLedgerRowRecord, ...]:
    args: dict[str, Any] = {
        "correlation_id": _ID,
        "since": _SINCE,
        "until": _NOW,
        "max_pages": 5,
        "pr": "project#17",
    }
    args.update(change)
    return read_rows(port, **args)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"lines": ("claim",)},
        {"completeness": SimpleNamespace(status="complete")},
    ],
)
def test_a_complete_page_is_accepted(change: dict[str, Any]) -> None:
    assert _read(_rows_port(change)) == (_record(),)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"query": EnumWorkLedgerQueryKind.OPEN_CLAIMS}, "ledger_page_mismatch"),
        ({"window_since": _NOW}, "ledger_page_mismatch"),
        ({"window_until": _SINCE}, "ledger_page_mismatch"),
        ({"status": "error"}, "ledger_read_incomplete"),
        ({"error": "boom"}, "ledger_read_incomplete"),
        ({"refusal": "bound"}, "ledger_read_incomplete"),
        ({"bounded": True}, "ledger_read_incomplete"),
        ({"lines": ("other",)}, "ledger_read_incomplete"),
        (
            {"completeness": SimpleNamespace(status="partial")},
            "ledger_read_incomplete",
        ),
        ({"rows": (), "matched": 1}, "ledger_page_missing"),
        ({"rows": (), "next_cursor": "more"}, "ledger_page_missing"),
        ({"rows": (_record(row_id=""),)}, "ledger_row_identity"),
        ({"rows": (_record(), _record())}, "ledger_row_identity"),
    ],
)
def test_a_faulty_page_is_refused(change: dict[str, Any], code: str) -> None:
    second = [{"rows": ()}] if change.get("next_cursor") else []
    with pytest.raises(ValueError, match=rf"^{code}:pr_page_[12]$"):
        _read(_rows_port(change, *second))


@pytest.mark.parametrize(
    "change",
    [
        {"ticket": "OMN-123"},
        {"pr": None},
        {"since": _SINCE.replace(tzinfo=None)},
        {"until": _NOW.replace(tzinfo=None)},
        {"since": _NOW},
    ],
)
def test_one_selector_and_an_ordered_zoned_window(change: dict[str, Any]) -> None:
    port = _rows_port({})
    with pytest.raises(ValueError, match=r"^invalid_ledger_window_or_selector$"):
        _read(port, **change)
    port.handle.assert_not_called()


@pytest.mark.parametrize("cursors", [("",), ("x", "x")])
def test_an_empty_or_repeated_cursor_is_a_cycle(cursors: tuple[str, ...]) -> None:
    pages = [
        {"rows": (_record(str(i)),), "matched": len(cursors) + 1, "next_cursor": c}
        for i, c in enumerate(cursors)
    ]
    last = {"rows": (_record("last"),), "matched": len(cursors) + 1}
    with pytest.raises(ValueError, match=r"^ledger_cursor_cycle:pr_page_[12]$"):
        _read(_rows_port(*pages, last))


def _claim_port(claims: tuple[ModelWorkLedgerOpenClaim, ...], **change: Any) -> Mock:
    def handle(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        return _page(request, open_claims=claims, matched=len(claims)).model_copy(
            update=change
        )

    return Mock(handle=Mock(side_effect=handle))


def test_a_whole_claim_answer_is_confirmed() -> None:
    port = _claim_port((_claim(),))
    assert confirm_lane(port, correlation_id=_ID, lane="first") == (_claim(),)


@pytest.mark.parametrize(
    "change",
    [
        {"query": EnumWorkLedgerQueryKind.ROWS},
        {"correlation_id": UUID(int=8)},
        {"status": "error"},
        {"error": "boom"},
        {"refusal": "bound"},
        {"truncated": True},
        {"matched": 2},
    ],
)
def test_a_partial_claim_answer_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"^claim_read_incomplete$"):
        confirm_lane(
            _claim_port((_claim(),), **change), correlation_id=_ID, lane="first"
        )


@pytest.mark.parametrize(
    "claim",
    [
        _claim(lane="other", claim=_record()),
        _claim(claim=_record(row_type="STATUS")),
        _claim(claim=_record(row_lane="other")),
        _claim(claim=_record(row_id="")),
    ],
)
def test_a_claim_of_another_identity_is_refused(
    claim: ModelWorkLedgerOpenClaim,
) -> None:
    with pytest.raises(ValueError, match=r"^claim_identity_mismatch$"):
        confirm_lane(_claim_port((claim,)), correlation_id=_ID, lane="first")


def test_a_claim_naming_no_pr_still_owns_its_ticket() -> None:
    claim = _claim(pr="none")
    assert matching_claims([claim], repo=_REPO, number=17, ticket="OMN-123") == (claim,)


def _reads(ports: Mock, **change: Any) -> ModelSourceReads:
    return collect(ports, _REPO, 17, _ID).model_copy(update=change)


def _timed(value: Any, error: str | None = None) -> ModelTimedRead[Any]:
    return ModelTimedRead[Any](at=_NOW, value=value, error=error)


@pytest.mark.parametrize("missing", ["before", "ticket_id"])
def test_claims_without_a_subject_name_no_owner(
    evidence_ports: Mock, missing: str
) -> None:
    change = {"claims": _timed((_claim(),)), missing: _timed(None, "TimeoutError")}
    answer = people(_reads(evidence_ports, **change))
    assert answer.source.error == "claim_subject_unread"
    assert answer.owner_candidates == ()


@pytest.mark.parametrize("lane", ["", " first "])
def test_a_blank_or_padded_lane_is_not_an_owner(
    evidence_ports: Mock, lane: str
) -> None:
    claim = _claim(ticket="OMN-123", lane=lane)
    answer = people(_reads(evidence_ports, claims=_timed((claim,))))
    assert answer.source.error == "invalid_claim_lane"
    assert answer.owner_candidates == ()


_CELLS = {
    "lane": "review",
    "principal": "worker",
    "via": "bus",
    "pr": "project#17",
    "ticket": "OMN-123",
    "head": _HEAD,
    "verdict": "accepted",
}


def _reader_row(
    cells: dict[str, str | None] | None = None, extra: str = "", **change: Any
) -> ModelWorkLedgerRowRecord:
    merged = {**_CELLS, **(cells or {})}
    body = " | ".join(f"{k}={v}" for k, v in merged.items() if v is not None)
    text = f"2026-12-30T00:00:00Z | STATUS | {body}{extra}"
    return _record(
        "v1", row_type="STATUS", row_lane="review", text=text, raw_row=text
    ).model_copy(update=change)


def _verdict_reads(ports: Mock, *rows: ModelWorkLedgerRowRecord) -> ModelSourceReads:
    return _reads(ports, by_pr=_timed(rows), by_ticket=_timed(()))


@pytest.mark.parametrize(
    ("row", "code"),
    [
        (_reader_row({"lane": None}, row_lane=None), "reader_identity_unread"),
        (_reader_row(row_lane="other"), "reader_identity_unread"),
        (_reader_row(row_type="TERMINAL"), "reader_identity_unread"),
        (_reader_row(raw_row="another row"), "reader_identity_unread"),
        (_reader_row({"via": None}), "reader_identity_unread"),
        (_reader_row({"principal": None}), "reader_identity_unread"),
        (_reader_row({"head": None}), "reader_verdict_unread"),
        (_reader_row({"head": "abc"}), "reader_verdict_unread"),
        (
            _reader_row({"verdict": "refused"}, " | binding=AC1"),
            "criterion_verdict_unresolved",
        ),
        (
            _reader_row(extra=" | verdict=refused | binding=AC1"),
            "criterion_verdict_unresolved",
        ),
    ],
)
def test_each_reader_row_fault_is_named(
    evidence_ports: Mock, row: ModelWorkLedgerRowRecord, code: str
) -> None:
    answer = readings(_verdict_reads(evidence_ports, row))
    assert answer.source.error == code
    assert answer.rows == ()


def test_an_accepted_criterion_row_is_no_head_verdict(evidence_ports: Mock) -> None:
    row = _reader_row(extra=" | binding=AC1")
    answer = readings(_verdict_reads(evidence_ports, row))
    assert answer.source.error is None
    assert answer.rows == ()


@pytest.mark.parametrize("missing", ["before", "ticket_id"])
def test_reader_rows_without_a_subject_are_unread(
    evidence_ports: Mock, missing: str
) -> None:
    reads = _verdict_reads(evidence_ports, _reader_row()).model_copy(
        update={missing: _timed(None, "TimeoutError")}
    )
    assert readings(reads).source.error == "reader_subject_unread"


@pytest.mark.parametrize(
    ("by_pr", "by_ticket", "code"),
    [
        (_timed(None, "left_error"), _timed(()), "left_error"),
        (_timed(()), _timed(None, "right_error"), "right_error"),
        (_timed(None, ""), _timed(()), "ledger_not_read"),
    ],
)
def test_an_unread_selector_keeps_its_own_error(
    evidence_ports: Mock,
    by_pr: ModelTimedRead[Rows],
    by_ticket: ModelTimedRead[Rows],
    code: str,
) -> None:
    reads = _reads(evidence_ports, by_pr=by_pr, by_ticket=by_ticket)
    assert readings(reads).source.error == code


@pytest.mark.parametrize(
    ("pages", "code"),
    [
        (True, "invalid_ledger_page_limit"),
        (0, "invalid_ledger_page_limit"),
    ],
)
def test_the_page_limit_is_a_positive_whole_number(
    evidence_ports: Mock, pages: int, code: str
) -> None:
    evidence_ports.max_pages = pages
    assert collect(evidence_ports, _REPO, 17, _ID).by_pr.error == code


class _Silent:
    @property
    def max_pages(self) -> int:
        raise TimeoutError


def test_a_refusal_without_a_code_names_the_ledger_policy(
    evidence_ports: Mock,
) -> None:
    from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
        EvidenceUnavailableError,
    )

    def refuse(_: object) -> int:
        raise EvidenceUnavailableError("")

    type(evidence_ports).max_pages = property(refuse)
    reads = collect(evidence_ports, _REPO, 17, _ID)
    assert reads.by_pr.error == "ledger_policy_unread"


def test_an_unread_head_asks_no_job_history(evidence_ports: Mock) -> None:
    calls = list(evidence_ports.gateway.read.side_effect)
    calls[0] = TimeoutError("unavailable")
    calls[2] = calls[2].model_copy(
        update={"overall": "red", "passed": 0, "failed": 1, "failing_contexts": ["t"]}
    )
    evidence_ports.gateway.read.side_effect = calls
    reads = collect(evidence_ports, _REPO, 17, _ID)
    assert reads.history is None
    assert reads.red_facts is None


@pytest.mark.parametrize(
    "runs",
    [
        TimeoutError("unavailable"),
        ModelWorkflowRunsResult(repo=_REPO, truncated=True, runs=[]).model_copy(
            update={"runs": [SimpleNamespace(id=81, head_sha=_HEAD)]}
        ),
    ],
)
def test_no_job_page_is_asked_of_unread_or_cut_runs(runs: object) -> None:
    gateway = Mock()
    gateway.checks.side_effect = TimeoutError("unavailable")
    if isinstance(runs, Exception):
        gateway.runs.side_effect = runs
    else:
        gateway.runs.return_value = runs
    page = read_once(lambda: _NOW, lambda: gateway.checks(_HEAD))
    history = read_history(gateway, _HEAD, lambda: _NOW, page)
    assert history.pages == ()
    gateway.jobs.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [{"operation": EnumTicketOperation.CREATE}, {"ticket_status": "  "}],
)
def test_a_ticket_answer_is_a_read_with_a_status(change: dict[str, Any]) -> None:
    good = ModelCreateTicketResult(
        status="read",
        operation=EnumTicketOperation.READ,
        ticket_id="OMN-123",
        ticket_status="Started",
    )
    port = Mock(handle=Mock(return_value=good))
    assert read_ticket(port, "OMN-123") == good
    port.handle.return_value = good.model_copy(update=change)
    with pytest.raises(ValueError, match=r"^ticket_read_mismatch$"):
        read_ticket(port, "OMN-123")


_POLICY = ModelPrStateReadPolicy(
    projection_topic="fixture",
    max_row_age_seconds=300,
    wait_poll_seconds=1,
    terminal_verdicts=("GREEN",),
    terminal_states=(),
)


def _policy_of(policy: object, guards: object) -> object:
    ports = SimpleNamespace(pr_state_policy=policy, draft_guard_steps=guards)
    container = Mock(get_service=Mock(return_value=ports))
    return HandlerRsdDeliveryEvidence(container)._policy()


@pytest.mark.parametrize(
    ("policy", "guards"),
    [
        (object(), ("Refuse a draft",)),
        (_POLICY, (5,)),
        (_POLICY, ("",)),
        (_POLICY, (" Refuse a draft ",)),
    ],
)
def test_an_unusable_policy_is_refused(policy: object, guards: object) -> None:
    assert _policy_of(_POLICY, ("Refuse a draft",)) == (_POLICY, ("Refuse a draft",))
    with pytest.raises(ValueError, match=r"^policy_unread$"):
        _policy_of(policy, guards)


def test_an_empty_later_page_that_still_reports_matches_is_refused() -> None:
    port = _rows_port(
        {"matched": 1, "next_cursor": "x"},
        {"matched": 1, "rows": ()},
    )
    with pytest.raises(ValueError, match=r"^ledger_page_missing:pr_page_2$"):
        _read(port)


def test_the_earlier_selector_error_survives_a_later_read(
    evidence_ports: Mock,
) -> None:
    later = ModelTimedRead[Rows](at=_NOW + timedelta(seconds=1), value=(), error=None)
    reads = _reads(evidence_ports, by_pr=_timed(None, "left_error"), by_ticket=later)
    assert readings(reads).source.error == "left_error"
