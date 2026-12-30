# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lane queue plan asks about its places, and of the queue rows that answer writes to."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)


class ProtocolQueueRows(Protocol):
    def row(self, item: str) -> dict[str, Any] | None: ...

    def document(self, item: str) -> str | None: ...

    def lease(self, item: str, placer: str) -> bool: ...

    def release(
        self, item: str, placer: str, reason: str, *, counted: bool = True
    ) -> bool: ...


class ProtocolQueueLine(Protocol):
    @property
    def lane(self) -> str: ...

    @property
    def ticket(self) -> str: ...

    @property
    def pr(self) -> str: ...

    @property
    def brief(self) -> str: ...


class ProtocolQueuePlaces(Protocol):
    holds: tuple[str, ...]

    def held(
        self,
        queue: ProtocolQueueRows,
        rows: Collection[str],
        line: ProtocolQueueLine,
        holding: Sequence[ProtocolQueueLine],
        busy_tickets: Collection[str],
        busy_prs: Collection[str],
        claimed: Collection[str],
    ) -> str: ...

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
