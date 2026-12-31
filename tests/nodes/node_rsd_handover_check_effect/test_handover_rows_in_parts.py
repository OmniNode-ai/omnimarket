# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job's rows read in parts when one answer cannot hold them (OMN-18925).

Every work record row below is invented. The stored rows are answered by the real query node, so
the size bound, its refusal and the paging are the ones the node applies.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import dispatch_budget
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)

from .test_handover_delivers_differs import (
    LANE,
    T_CLAIM,
    _approval,
    _claim,
    _contract,
    _ready,
    _run,
    _stops,
    _Stored,
    _unread,
)

pytestmark = pytest.mark.unit

_APPROVED = "delivers list taken from the parent lane's last approval"


def _messages(count: int, size: int, *, first: int = 0) -> list[str]:
    """Messages to the job, one second apart after its CLAIM, each padded to ``size``."""
    start = datetime.fromisoformat(T_CLAIM)
    return [
        f"{(start + timedelta(seconds=n + 1)).strftime('%Y-%m-%dT%H:%M:%SZ')} | MSG "
        f"| from=other-job | to={LANE} | ticket=OMN-1 | req=pad-{n} | {'x' * size}"
        for n in range(first, first + count)
    ]


class _Recorded(_Stored):
    """The stored rows, keeping what each read answered."""

    def __init__(self, rows: list[str], **kwargs: Any) -> None:
        super().__init__(rows, **kwargs)
        self.answers: list[ModelWorkLedgerQueryResult] = []

    def __call__(
        self, request: ModelWorkLedgerQueryRequest, **kwargs: Any
    ) -> tuple[ModelWorkLedgerQueryResult, str]:
        # A part asked again and again ends the test here instead of at a time limit.
        assert len(self.asked) < 40, "too many reads"
        result, login = super().__call__(request, **kwargs)
        self.answers.append(result)
        return result, login


def _refused(stored: _Recorded) -> list[bool]:
    return [answer.status == "refused" for answer in stored.answers]


def test_rows_in_parts_reads_a_list_that_one_answer_cannot_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Recorded([_claim("AC1,AC2", stored=True), *_messages(300, 3000)])
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")
    whole, *parts = stored.asked
    assert whole.page_size is None
    refusal = stored.answers[0].refusal
    assert refusal is not None
    assert refusal.code == "answer_too_large"
    assert parts[0].page_size == refusal.suggested_limit
    answered = [
        (part, answer)
        for part, answer in zip(parts, stored.answers[1:], strict=True)
        if answer.status == "ok"
    ]
    assert len(answered) > 1
    cursors = [part.cursor for part, _ in answered]
    assert cursors == [None, *(answer.next_cursor for _, answer in answered[:-1])]
    held = [row.raw_row for _, answer in answered for row in answer.rows]
    assert sorted(held) == sorted(stored.rows)
    assert len({p.correlation_id for p in [whole, *parts]}) == len(parts) + 1
    for part in parts:
        assert (part.ticket, part.kinds, part.term) == (
            whole.ticket,
            whole.kinds,
            whole.term,
        )


def test_rows_in_parts_keeps_an_approval_from_the_last_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Recorded(
        [
            _claim("AC1,AC2", stored=True),
            *_messages(300, 3000),
            _approval("AC1", stamp="2026-12-20T10:30:00Z"),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored, contract=_contract(delivers='["AC1"]'))

    _ready(result, _APPROVED)


def test_rows_in_parts_asks_a_smaller_part_when_one_part_is_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Recorded(
        [
            _claim("AC1,AC2", stored=True),
            *_messages(600, 200),
            *_messages(12, 90_000, first=600),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")
    assert True in _refused(stored)[1:]
    assert sum(len(a.rows) for a in stored.answers) == 613


def test_rows_in_parts_one_row_over_the_bound_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Recorded([_claim("AC1", stored=True), *_messages(1, 1_000_000)])
    result = _run(tmp_path, monkeypatch, stored)

    _unread(result, "approvals not read (answer_too_large)")
    assert stored.asked[-1].page_size == 1


class _SecondReadBroken(_Recorded):
    """The first part is answered; the read after it goes wrong."""

    def __init__(self, rows: list[str], how: str) -> None:
        super().__init__(rows)
        self.how = how

    def __call__(
        self, request: ModelWorkLedgerQueryRequest, **kwargs: Any
    ) -> tuple[ModelWorkLedgerQueryResult, str]:
        if request.cursor is None:
            result, login = super().__call__(request, **kwargs)
            if self.how == "same-part" and request.page_size is not None:
                result = result.model_copy(update={"next_cursor": "again"})
            return result, login
        self.asked.append(request)
        if len(self.asked) > 6:
            raise AssertionError("the same part was asked over and over")
        if self.how == "raises":
            raise TimeoutError("no answer")
        last = self.answers[-1]
        if self.how == "error":
            failed = {"error": "store down", "rows": (), "next_cursor": None}
            return last.model_copy(update=failed), ""
        return last.model_copy(update={"next_cursor": "again"}), ""


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("raises", "approvals not read (TimeoutError)"),
        ("error", "approvals not read (the answer was refused)"),
        ("same-part", "approvals not read (RuntimeError)"),
    ],
)
def test_rows_in_parts_a_part_not_read_is_cannot_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, why: str
) -> None:
    stored = _SecondReadBroken([_claim("AC1", stored=True), *_messages(300, 3000)], how)
    result = _run(tmp_path, monkeypatch, stored)

    _unread(result, why)


def test_rows_in_parts_is_not_used_when_one_answer_holds_the_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Recorded([_claim("AC1", stored=True), *_messages(3, 100)])
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result)
    [asked] = stored.asked
    assert asked.page_size is None


def test_rows_in_parts_every_read_stays_inside_the_time_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = _Stored([_claim("AC1", stored=True), *_messages(300, 3000)])
    waited: list[float] = []

    def read(
        request: ModelWorkLedgerQueryRequest, *, timeout_s: float, **_: Any
    ) -> tuple[ModelWorkLedgerQueryResult, str]:
        waited.append(timeout_s)
        return stored(request)

    monkeypatch.setattr(handler_module, "read_job_rows", read)
    query = ModelWorkLedgerQueryRequest(
        correlation_id=uuid4(),
        query=EnumWorkLedgerQueryKind.ROWS,
        ticket="OMN-1",
        term=LANE,
    )
    with dispatch_budget(60.0):
        handler_module._read_all_job_rows(query, bus_lane="dev", timeout_s=90.0)

    assert len(waited) > 2
    assert max(waited) <= 60.0
