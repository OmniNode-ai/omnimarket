# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lane queue plan asks about its places, and of the queue rows that answer writes to."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any, Protocol

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueueBook,
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)


class ProtocolQueueRows(Protocol):
    def row(self, item: str) -> dict[str, Any] | None: ...

    def document(self, item: str) -> str | None: ...

    def lease(self, item: str, placer: str) -> bool: ...

    def release(
        self,
        item: str,
        placer: str,
        reason: str,
        *,
        counted: bool = True,
        unstarted_only: bool = False,
    ) -> bool: ...


class ProtocolPendingRows(Protocol):
    def pending(self) -> Collection[str]: ...

    def is_p0(self, item: str) -> bool: ...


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
    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces: ...

    def book(
        self,
        holding: Iterable[ProtocolQueueLine],
        holders: Mapping[str, ModelPrHolder],
        busy_tickets: Collection[str],
    ) -> ModelQueueBook: ...

    def held(
        self, book: ModelQueueBook, line: ProtocolQueueLine
    ) -> tuple[bool, bool, str]: ...

    def took(self, book: ModelQueueBook, line: ProtocolQueueLine) -> None: ...

    def admit(
        self,
        queue: ProtocolQueueRows,
        placer: str,
        lane: str,
        row: Mapping[str, Any],
        *,
        resumed: bool,
        busy: bool,
        by_pr: bool,
        full_reason: str,
        holder: str = "",
    ) -> bool: ...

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
