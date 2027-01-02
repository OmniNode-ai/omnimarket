# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The unowned reading (plan task 7.1, the G1 part): FINDING, UNREAD or OK, appended as a STATUS row (OMN-25981).

A dry read returns the same verdict and appends nothing (OMN-28598).

FINDING when an item that is not done has had no running lane for longer than the overlay's bound; UNREAD when the
rows or the plan owner check could not be read (an unread source never proves an item owned or unowned); OK
otherwise. The row is written by the node's own identity. Exit codes: 0 OK, 1 FINDING, 2 UNREAD.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.item_fold import (
    fold_items,
    moment,
    stamp_of,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.models import (
    EnumItemState,
    EnumReadingVerdict,
    ModelItemOwnerRequest,
    ModelItemRecord,
    ModelUnownedReading,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    ModelItemOwnerOverlay,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.protocols import (
    LedgerUnreadableError,
    PlanOwnerUnreadableError,
    ProtocolLedgerRows,
    ProtocolPlanOwnerMissing,
    ProtocolRowAppender,
    RowAppendFailedError,
)

EXIT_CODES = {
    EnumReadingVerdict.OK: 0,
    EnumReadingVerdict.FINDING: 1,
    EnumReadingVerdict.UNREAD: 2,
}


class HandlerUnownedReading:
    """``read() -> reading``: fold the items and report the ones unowned past the bound."""

    def __init__(
        self,
        *,
        overlay: ModelItemOwnerOverlay,
        rows: ProtocolLedgerRows,
        plan_owner: ProtocolPlanOwnerMissing,
        appender: ProtocolRowAppender | None,
        clock: Callable[[], datetime],
        live_rows: Callable[[tuple[str, ...], str], tuple[str, ...]],
        tracker_items: Callable[
            [tuple[str, ...], str, str], tuple[ModelItemRecord, ...]
        ]
        | None = None,
    ) -> None:
        self._tracker_items = tracker_items
        self._live_rows = live_rows
        self._overlay = overlay
        self._rows = rows
        self._plan_owner = plan_owner
        self._appender = appender
        self._clock = clock

    def handle(self, request: ModelItemOwnerRequest) -> ModelUnownedReading:
        return self.read(dry_run=request.dry_run, tracker_table=request.tracker_table)

    def read(
        self, *, dry_run: bool = False, tracker_table: str = ""
    ) -> ModelUnownedReading:
        """Judge the items; a dry read answers the same and appends no row."""
        policy = self._overlay.policy
        now = stamp_of(self._clock().astimezone(UTC))
        bound = timedelta(minutes=policy.owner_after_minutes)
        try:
            rows = self._live_rows(self._rows.read(), now)
            rules = self._plan_owner.read()
            items = fold_items(rows, rules, now, policy).items
            if tracker_table:
                if self._tracker_items is None:
                    raise LedgerUnreadableError("tracker reader is not configured")
                items += self._tracker_items(rows, tracker_table, now)
        except (LedgerUnreadableError, PlanOwnerUnreadableError) as exc:
            reading = ModelUnownedReading(
                verdict=EnumReadingVerdict.UNREAD,
                read_at=now,
                bound_minutes=policy.owner_after_minutes,
                items_read=0,
                detail=f"{type(exc).__name__}: {exc}",
            )
            return reading if dry_run else self._append(reading)
        at = moment(now)
        unowned = tuple(
            item.item_id
            for item in sorted(
                items, key=lambda item: (item.unowned_since, item.item_id)
            )
            if item.state is EnumItemState.OPEN
            and at - moment(item.unowned_since) > bound
        )
        reading = ModelUnownedReading(
            verdict=EnumReadingVerdict.FINDING if unowned else EnumReadingVerdict.OK,
            read_at=now,
            bound_minutes=policy.owner_after_minutes,
            items_read=len(items),
            unowned=unowned,
            detail=(
                f"{len(unowned)} of {len(items)} items have had no owner for more than "
                f"{policy.owner_after_minutes:g} minutes"
            ),
        )
        return reading if dry_run else self._append(reading)

    def _append(self, reading: ModelUnownedReading) -> ModelUnownedReading:
        policy = self._overlay.policy
        listed = ",".join(reading.unowned[: policy.reading_id_limit]) or "none"
        row = " | ".join(
            [
                reading.read_at,
                "STATUS",
                f"lane={policy.node_lane}",
                f"actor={policy.node_actor}",
                "model=none",
                f"ticket={self._overlay.dispatch.ticket}",
                "check=item-unowned",
                f"verdict={reading.verdict.value}",
                f"unowned={len(reading.unowned)}",
                f"items_read={reading.items_read}",
                f"bound_minutes={reading.bound_minutes:g}",
                f"items={listed}",
                " ".join(reading.detail.replace("|", " ").split())[:400] or "no detail",
            ]
        )
        if self._appender is None:
            return reading.model_copy(update={"status_row": row})
        try:
            self._appender.append(row)
        except RowAppendFailedError as exc:
            return reading.model_copy(
                update={
                    "status_row": "",
                    "detail": f"{reading.detail}; row not appended: {exc}",
                }
            )
        return reading.model_copy(update={"status_row": row})


__all__ = ["EXIT_CODES", "HandlerUnownedReading"]
