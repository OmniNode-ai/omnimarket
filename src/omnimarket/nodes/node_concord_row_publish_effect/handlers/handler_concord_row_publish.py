# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass: publish each row of the store that was not published before, then record it.

A row is recorded only after the bus took it, so a failed publication is read again. A crash between the two
publishes the row a second time under the same event id, which a consumer drops.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from omnibase_infra.errors import EventPayloadTooLargeError

from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_concord_store import (
    ConcordStoreReader,
)
from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_read_position import (
    ReadPositionStore,
)
from omnimarket.nodes.node_concord_row_publish_effect.models.model_concord_row_publish import (
    ModelConcordRowEvent,
    ModelConcordRowPublishRequest,
    ModelConcordRowPublishResult,
)


class ProtocolRowPublisher(Protocol):
    async def publish(self, event: ModelConcordRowEvent) -> None: ...


class InMemoryRowPublisher:
    """The default: keeps what it was given."""

    def __init__(self) -> None:
        self.published: list[ModelConcordRowEvent] = []

    async def publish(self, event: ModelConcordRowEvent) -> None:
        self.published.append(event)


class HandlerConcordRowPublish:
    """Publish the store's unseen rows through the injected publisher and keep the read position."""

    def __init__(
        self,
        *,
        reader: ConcordStoreReader,
        position: ReadPositionStore,
        publisher: ProtocolRowPublisher,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._reader = reader
        self._position = position
        self._publisher = publisher
        self._clock = clock or (lambda: datetime.now(UTC))

    async def handle(
        self, request: ModelConcordRowPublishRequest
    ) -> ModelConcordRowPublishResult:
        store_id = request.store_id
        published = 0
        refused: list[str] = []
        for row in self._reader.new_rows(self._position.seen(store_id)):
            event = ModelConcordRowEvent(
                event_id=uuid5(NAMESPACE_URL, f"{store_id}/{row.table}/{row.row_key}"),
                store_id=store_id,
                row_kind=row.row_kind,
                table=row.table,
                row_key=row.row_key,
                row=row.row,
                observed_at=self._clock(),
            )
            try:
                await self._publisher.publish(event)
            except EventPayloadTooLargeError:
                # One row the bus will never take must not hold back the rows after it.
                refused.append(f"{row.table}:{row.row_key}")
                continue
            self._position.mark(store_id, row.table, row.row_key)
            published += 1
        return ModelConcordRowPublishResult(
            store_id=store_id,
            published=published,
            refused=len(refused),
            refused_rows=tuple(refused),
        )


__all__ = ["HandlerConcordRowPublish", "InMemoryRowPublisher", "ProtocolRowPublisher"]
