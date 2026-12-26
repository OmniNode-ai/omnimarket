# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's one shared copy of each ticket it read, and its rate-limit block (OMN-27938).

In process and thread safe: the bus effect runs each request on a worker thread with a handler of
its own, so the copies, the reads in flight and the block live here rather than on a handler.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime

from omnimarket.models.model_ticket_snapshot import ModelTicketSnapshot


class TicketReadCopies:
    """Copies by ticket id, one flight per ticket, and the time Linear may be asked again."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._copies: dict[str, ModelTicketSnapshot] = {}
        self._flights: dict[str, Future[ModelTicketSnapshot]] = {}
        self._generation = 0
        self._dropped: dict[str, int] = {}
        self._dropped_all = 0
        self._retry_at: datetime | None = None

    def now(self) -> datetime:
        return self._clock()

    def get(
        self, ticket_id: str, max_age_s: float, *, full: bool
    ) -> tuple[ModelTicketSnapshot, float] | None:
        """``(copy, age in seconds)`` no older than ``max_age_s``; None when there is none."""
        if max_age_s <= 0:
            return None
        with self._lock:
            copy = self._copies.get(ticket_id.upper())
        if copy is None or (full and not copy.full):
            return None
        age_s = (self.now() - copy.read_at).total_seconds()
        return None if age_s > max_age_s else (copy, age_s)

    def begin(self, ticket_id: str) -> tuple[Future[ModelTicketSnapshot], bool]:
        """``(flight, True)`` for the caller that must read, ``(flight, False)`` to wait on it."""
        key = ticket_id.upper()
        with self._lock:
            running = self._flights.get(key)
            if running is not None:
                return running, False
            flight: Future[ModelTicketSnapshot] = Future()
            # A waiter that gives up must not cancel the read for the others.
            flight.set_running_or_notify_cancel()
            self._flights[key] = flight
            return flight, True

    def finish(
        self,
        ticket_id: str,
        flight: Future[ModelTicketSnapshot],
        snapshot: ModelTicketSnapshot | None = None,
        error: Exception | None = None,
    ) -> None:
        """Answer the waiters; keep the copy unless a write dropped this flight meanwhile."""
        key = ticket_id.upper()
        with self._lock:
            if self._flights.get(key) is flight:
                del self._flights[key]
                if snapshot is not None:
                    self._copies[key] = snapshot
        if snapshot is not None:
            flight.set_result(snapshot)
        else:
            flight.set_exception(error or TimeoutError())

    def generation(self) -> int:
        with self._lock:
            return self._generation

    def keep(
        self, ticket_id: str, snapshot: ModelTicketSnapshot, *, since: int
    ) -> None:
        """Keep a copy read outside a flight, unless it was dropped after ``since``."""
        key = ticket_id.upper()
        with self._lock:
            if max(self._dropped.get(key, 0), self._dropped_all) <= since:
                self._copies[key] = snapshot

    def drop(self, ticket_id: str) -> None:
        """Forget a written ticket, its parent and any ticket holding it as a child."""
        key = ticket_id.upper()
        with self._lock:
            self._generation += 1
            keys = {key}
            written = self._copies.get(key)
            if written is not None and written.parent_id:
                keys.add(written.parent_id.upper())
            keys.update(
                other
                for other, copy in self._copies.items()
                if any(c.ticket_id.upper() == key for c in copy.children or [])
            )
            for each in keys:
                self._copies.pop(each, None)
                self._flights.pop(each, None)
                self._dropped[each] = self._generation

    def drop_all(self) -> None:
        with self._lock:
            self._generation += 1
            self._dropped_all = self._generation
            self._copies.clear()
            self._flights.clear()

    def block_until(self, retry_at: datetime) -> None:
        with self._lock:
            if self._retry_at is None or retry_at > self._retry_at:
                self._retry_at = retry_at

    def blocked_until(self) -> datetime | None:
        """The time Linear may be asked again; None when it may be asked now."""
        now = self.now()
        with self._lock:
            return (
                self._retry_at
                if self._retry_at is not None and self._retry_at > now
                else None
            )


SHARED_TICKET_READ_COPIES = TicketReadCopies()

__all__ = ["SHARED_TICKET_READ_COPIES", "TicketReadCopies"]
