# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Freshness of a closed-range or row-at ledger read, judged by one probe of the live tail (OMN-23280).

With an ``until`` the query node's watermark is the newest projected row stamped at or before
``until``, not the live edge, so a read of an old instant is old by construction. The helpers here
decide whether a read is closed in that sense and, if so, judge it by one ``limit=1`` read of the
live tail: fresh is ``ok``, stale is ``stale``, and a probe that cannot be read is ``unreadable``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointQuery,
    ModelReaderRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)


def is_closed_read(request: ModelReaderRequest, now: datetime, bound: int) -> bool:
    """A row-at read, or a rows read whose until is older than the bound."""
    if request.query is EnumReaderQuery.ROW_AT:
        return True
    return (
        request.query is EnumReaderQuery.ROWS
        and request.until is not None
        and (now - request.until).total_seconds() > bound
    )


def judge_closed_read(
    read: ProtocolLedgerPointRead, window_hours: int, now: datetime, bound: int
) -> tuple[EnumReaderStatus, str, int | None]:
    """The status, reason and live-tail age of a closed read, from one limit=1 read of the tail."""
    probe = read.read(
        ModelPointQuery(
            query="rows", since=now - timedelta(hours=window_hours), limit=1
        )
    )
    if probe.error is not None or probe.watermark is None:
        return EnumReaderStatus.UNREADABLE, "live-tail-probe-unreadable", None
    age = max(0, round((now - probe.watermark).total_seconds()))
    if age <= bound:
        return EnumReaderStatus.OK, "node-answered-fresh", age
    return EnumReaderStatus.STALE, "watermark-older-than-bound", age
