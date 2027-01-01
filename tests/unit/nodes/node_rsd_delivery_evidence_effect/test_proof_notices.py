# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The landing gate needs even releases that do not mention a PR."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from omnimarket.models.work_ledger_query import (
    DEFAULT_POINT_PAGE_SIZE,
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_proof_notice_rows import (
    HandlerProofNoticeRows,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    EvidenceUnavailableError,
)

notice_rows = HandlerProofNoticeRows.notice_rows

pytestmark = pytest.mark.unit
_START = datetime(2026, 12, 1, tzinfo=UTC)
_END = _START + timedelta(hours=1)
_ID = UUID(int=1)
_KINDS = ("HOLD", "MSG", "RULING", "OPERATOR-CONSENT", "RELEASE")


def _row(kind: str) -> ModelWorkLedgerRowRecord:
    release = kind == "RELEASE"
    at = _END if release else _START
    body = "re=h1" if release else "id=h1 | pr=project#17"
    text = f"{at:%Y-%m-%dT%H:%M:%SZ} | {kind} | {body}"
    return ModelWorkLedgerRowRecord(
        row_id=kind, row_ts=at, row_type=kind, text=text, raw_row=text, source="db"
    )


class _Ledger:
    def __init__(self, fault: str) -> None:
        self.fault = fault

    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        assert request.query is EnumWorkLedgerQueryKind.ROWS
        assert set(request.kinds) == set(_KINDS)
        assert request.pr is request.ticket is request.lane is None
        assert request.page_size == DEFAULT_POINT_PAGE_SIZE
        assert not request.lines_only
        assert (request.since, request.until, request.correlation_id) == (
            _START,
            _END,
            _ID,
        )
        rows = tuple(_row(kind) for kind in _KINDS[:-1])
        cursor: str | None = "more"
        if self.fault == "empty":
            rows, cursor = (), None
        elif request.cursor is not None:
            assert request.cursor == "more"
            if self.fault == "timeout":
                raise TimeoutError
            cursor = None
            release = _row("RELEASE")
            if self.fault == "outside":
                release = release.model_copy(
                    update={"row_ts": _END + timedelta(seconds=1)}
                )
            if self.fault == "malformed":
                release = release.model_copy(update={"raw_row": ""})
            rows = () if self.fault == "missing" else (release,)
        return ModelWorkLedgerQueryResult(
            query=request.query,
            correlation_id=_ID,
            window_since=_START,
            window_until=_END,
            rows=rows,
            matched=0 if self.fault == "empty" else len(_KINDS),
            next_cursor=cursor,
            truncated=self.fault == "truncated",
            bounded=self.fault == "bounded",
        )


def _read(fault: str = "", pages: int = 2) -> tuple[ModelWorkLedgerRowRecord, ...]:
    return notice_rows(
        _Ledger(fault), since=_START, until=_END, correlation_id=_ID, max_pages=pages
    )


def test_complete_window_includes_unscoped_release_on_last_page() -> None:
    assert _read() == tuple(_row(kind) for kind in _KINDS)
    assert _read("empty") == ()


@pytest.mark.parametrize(
    "fault", ["missing", "bounded", "truncated", "timeout", "outside", "malformed"]
)
def test_never_return_partial_or_inconsistent_window(fault: str) -> None:
    with pytest.raises(EvidenceUnavailableError):
        _read(fault)


def test_page_limit_cannot_hide_release() -> None:
    with pytest.raises(EvidenceUnavailableError, match="ledger_page_limit"):
        _read(pages=1)
