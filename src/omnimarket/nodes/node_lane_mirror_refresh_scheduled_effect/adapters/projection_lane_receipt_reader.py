# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane's refresh receipts, read through the tenant-bound projection reader (OMN-17541).

An empty answer means "no receipt today" and fires a refresh, so a failed open, a failed query or a row that does not
map is raised as a typed ``lane-receipts-read-*`` error and never returned as an empty tuple.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from pydantic import ValidationError

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    ModelLaneReceipt,
)
from omnimarket.protocols.protocol_tenant_row_query import ProtocolTenantRowQuery

ORDER_COLUMN = "ended_at"


class LaneReceiptReadError(Exception):
    """The receipts could not be read; the message starts ``lane-receipts-read-``."""


class ProjectionLaneReceiptReader:
    def __init__(
        self,
        open_reader: Callable[[], ProtocolTenantRowQuery],
        table: str,
        row_limit: int = 200,
    ) -> None:
        self._open_reader = open_reader
        self._table = table
        self._row_limit = row_limit

    def __call__(self, lane_id: str) -> tuple[ModelLaneReceipt, ...]:
        try:
            reader = self._open_reader()
        except Exception as exc:
            raise LaneReceiptReadError(
                f"lane-receipts-read-unopenable-{type(exc).__name__}"
            ) from exc
        try:
            rows = reader.query(
                self._table,
                {"lane_id": lane_id},
                order_by=ORDER_COLUMN,
                descending=True,
                limit=self._row_limit,
            )
        except Exception as exc:
            raise LaneReceiptReadError(
                f"lane-receipts-read-failed-{type(exc).__name__}"
            ) from exc
        finally:
            with contextlib.suppress(Exception):
                reader.close()
        try:
            return tuple(
                ModelLaneReceipt(
                    lane_id=str(r["lane_id"]),
                    identity_hash=str(r["identity_hash"]),
                    attempt=r["attempt"],
                    state=r["state"],
                    reason=str(r.get("reason") or ""),
                    ended_at=r.get("ended_at"),
                )
                for r in rows
            )
        except (KeyError, ValidationError) as exc:
            raise LaneReceiptReadError(
                f"lane-receipts-read-malformed-{type(exc).__name__}"
            ) from exc


__all__ = ["LaneReceiptReadError", "ProjectionLaneReceiptReader"]
