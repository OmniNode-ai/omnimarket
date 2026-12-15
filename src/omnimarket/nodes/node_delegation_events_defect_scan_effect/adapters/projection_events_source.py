# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows of delegation_events for the defect scan, read through the projection reader (no ssh, no host key).

The reader is the tenant-bound read-only projection adapter (``ProtocolTenantRowQuery``) over the read DSN the
``delegation_eval_sources`` overlay names. Its filters are equality only, so the read takes the newest ``row_limit`` rows and
keeps those inside the window; when the limit is reached before the window's start the read is truncated and says so as a typed
reason rather than scanning a partial day. Every failure is a typed ``rows-read-projection-*`` reason, never a raised error.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError

from omnimarket.models.model_delegation_events_defect_scan import ModelDefectScanFact
from omnimarket.nodes.node_delegation_events_defect_scan_effect.protocols import (
    ModelDefectEventsRead,
)
from omnimarket.protocols.protocol_tenant_row_query import ProtocolTenantRowQuery

TABLE = "delegation_events"
ORDER_COLUMN = "timestamp"


class ProjectionReaderUnconfiguredError(Exception):
    """The projection reader's read DSN is not configured; the factory raises it, the read types it."""


def _fact(row: dict[str, object]) -> ModelDefectScanFact:
    stamp = row[ORDER_COLUMN]
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("timestamp is not a zoned datetime")
    cost = row["cost_usd"]
    try:
        cost_usd = None if cost is None else Decimal(str(cost))
    except InvalidOperation as exc:
        raise ValueError("cost is not a number") from exc
    tokens = 0
    for column in ("tokens_input", "tokens_output"):
        value = row.get(column)
        tokens += int(value) if isinstance(value, int | Decimal) else 0
    return ModelDefectScanFact(
        event_time=stamp.astimezone(UTC),
        data_source=str(row["data_source"]),
        is_shadow=bool(row["is_shadow"]),
        terminal_ok=None if row["terminal_ok"] is None else bool(row["terminal_ok"]),
        cost_usd=cost_usd,
        cost_measurement_source=(
            None
            if row["cost_measurement_source"] is None
            else str(row["cost_measurement_source"])
        ),
        tokens_total=tokens,
        caller_lane=None if row["caller_lane"] is None else str(row["caller_lane"]),
    )


class ProjectionDefectEventSource:
    """Reads the day's rows through the projection reader a factory builds."""

    def __init__(
        self,
        open_reader: Callable[[], ProtocolTenantRowQuery],
        row_limit: int,
        clock: Callable[[], datetime],
    ) -> None:
        self._open_reader = open_reader
        self._row_limit = row_limit
        self._clock = clock

    def read(self, window_seconds: int) -> ModelDefectEventsRead:
        now = self._clock()
        if now.utcoffset() is None:
            return ModelDefectEventsRead(error="rows-clock-without-zone")
        try:
            reader = self._open_reader()
        except ProjectionReaderUnconfiguredError as exc:
            detail = str(
                exc
            ).strip()  # a bare key names the missing setting; prose does not
            return ModelDefectEventsRead(
                error=f"rows-read-projection-unconfigured:{detail}"
                if detail and " " not in detail
                else "rows-read-projection-unconfigured"
            )
        except Exception as exc:
            return ModelDefectEventsRead(
                error=f"rows-read-projection-unopenable-{type(exc).__name__}"
            )
        try:
            rows = reader.query(
                TABLE, order_by=ORDER_COLUMN, descending=True, limit=self._row_limit
            )
        except Exception as exc:
            return ModelDefectEventsRead(
                error=f"rows-read-projection-failed-{type(exc).__name__}"
            )
        finally:
            with contextlib.suppress(Exception):
                reader.close()
        start = now - timedelta(seconds=window_seconds)
        try:
            facts = [_fact(row) for row in rows]
        except (KeyError, TypeError, ValueError, ValidationError):
            return ModelDefectEventsRead(error="rows-answer-malformed")
        if (
            len(rows) >= self._row_limit
            and facts
            and min(f.event_time for f in facts) > start
        ):
            return ModelDefectEventsRead(error="rows-read-projection-truncated")
        return ModelDefectEventsRead(
            now=now, events=tuple(f for f in facts if f.event_time > start)
        )


__all__ = ["ProjectionDefectEventSource", "ProjectionReaderUnconfiguredError"]
