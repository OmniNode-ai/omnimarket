# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lane queue plan asks about its places, and of the queue rows that answer writes to."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any, Protocol

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)


class ProtocolQueueRows(Protocol):
    def row(self, item: str) -> dict[str, Any] | None: ...

    def document(self, item: str) -> str | None: ...

    def put_document(self, item: str, text: str) -> None: ...

    def lease(self, item: str, placer: str) -> bool: ...

    def release(
        self, item: str, placer: str, reason: str, *, counted: bool = True
    ) -> bool: ...


class ProtocolQueuePlaces(Protocol):
    held_ticket: str
    held_pr: str

    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces: ...

    def say(
        self,
        queue: ProtocolQueueRows,
        placer: str,
        lane: str,
        row: Mapping[str, Any],
        reason: str,
    ) -> None: ...

    def not_taken(
        self,
        queue: ProtocolQueueRows,
        lane: str,
        *,
        refused: str,
        unsettled: Collection[str],
        held_draft: Collection[str],
        full: bool,
        room: int,
        now: datetime,
    ) -> str: ...
