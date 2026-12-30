# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19609: the append host waits out a retry receipt only inside its bound."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.append_host_support import (
    error_receipt,
    handle_waiting_out_retry,
)


def _request() -> ModelWorkLedgerAppendRequest:
    return ModelWorkLedgerAppendRequest(
        request_id=uuid4(),
        rows="2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | probe",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


def _receipt(
    request: ModelWorkLedgerAppendRequest, status: EnumWorkLedgerAppendStatus
) -> ModelWorkLedgerAppendReceipt:
    return error_receipt(request, "x", "h").model_copy(update={"status": status})


class _Handle:
    def __init__(self, statuses: list[EnumWorkLedgerAppendStatus]) -> None:
        self.statuses = statuses
        self.calls = 0

    def __call__(
        self, request: ModelWorkLedgerAppendRequest, *, writer_principal: str | None
    ) -> ModelWorkLedgerAppendReceipt:
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        return _receipt(request, status)


def test_a_retry_is_asked_again_until_it_is_accepted() -> None:
    handle = _Handle(
        [
            EnumWorkLedgerAppendStatus.RETRY,
            EnumWorkLedgerAppendStatus.RETRY,
            EnumWorkLedgerAppendStatus.ACCEPTED,
        ]
    )
    receipt = handle_waiting_out_retry(handle, _request(), "operator", 5.0, 0.001)
    assert receipt.status == EnumWorkLedgerAppendStatus.ACCEPTED
    assert handle.calls == 3


def test_a_retry_with_no_wait_is_returned_after_one_call() -> None:
    handle = _Handle([EnumWorkLedgerAppendStatus.RETRY])
    receipt = handle_waiting_out_retry(handle, _request(), None, 0.0, 0.001)
    assert receipt.status == EnumWorkLedgerAppendStatus.RETRY
    assert handle.calls == 1
