# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lane queue plan asks about its places, and of the queue rows that answer writes to."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
        ModelLaneQueueLine,
    )

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlaces,
    ModelQueuePlacesRequest,
)


class ProtocolHoldingLine(Protocol):
    """The part of a line in flight that says what it holds."""

    @property
    def lane(self) -> str: ...

    @property
    def ticket(self) -> str: ...

    @property
    def pr(self) -> str: ...

    @property
    def brief(self) -> str: ...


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


class ProtocolQueuePlaces(Protocol):
    def handle(self, request: ModelQueuePlacesRequest) -> ModelQueuePlaces: ...

    def finished_reading_reason(
        self, document: str, finished: Collection[tuple[str, str]], end_mark: str
    ) -> str | None: ...

    def is_reading_line(self, document: str, end_mark: str) -> bool: ...

    def lines_in_flight(
        self,
        read_line: Callable[[str], ModelLaneQueueLine],
        rows: Mapping[str, Mapping[str, Any]],
        placer: str,
        claimed: Collection[str],
        now: datetime,
        *,
        settle: timedelta,
        grace: timedelta,
        done: str,
        leased: str,
        refused: str,
    ) -> list[ModelLaneQueueLine]: ...

    def owners(
        self,
        busy: Iterable[str],
        holders: Mapping[str, str] | None,
        holding: Iterable[ProtocolHoldingLine],
    ) -> dict[str, list[str]]: ...

    def take(
        self, owners: dict[str, list[str]], lane: str, keys: Iterable[str]
    ) -> None: ...

    def holder(
        self, owners: Mapping[str, list[str]], lane: str, keys: Iterable[str]
    ) -> str: ...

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
        owners: Mapping[str, list[str]] | None = None,
    ) -> str: ...
