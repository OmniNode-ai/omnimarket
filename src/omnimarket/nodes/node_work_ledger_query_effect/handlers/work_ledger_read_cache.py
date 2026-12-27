# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The held whole-window read of node_work_ledger_query_effect (OMN-26152).

An unpaged read rebuilt and re-parsed every row of its window on each query, which held the
runtime's GIL. The parsed window is held while the store's watermark (newest row timestamp and
newest projection time, both read per query) is unchanged, so an appended row misses the hold and
the next query reads again. The hold serves any later window of the same request shape that starts
no earlier than the held one, cut to the asked bounds, so a bounded window sliding with the clock
still hits. Capacity and TTL are the held rows window's settings; none is in code.
"""

from __future__ import annotations

import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import overload

from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    HeldRowsBound,
    ModelRowsWindowCacheSettings,
)


def sort_key(record: ModelWorkLedgerRowRecord) -> tuple[datetime, datetime, str]:
    """The store's row order: row_ts, projected_at, row_id."""
    return (
        record.row_ts,
        record.projected_at or datetime.max.replace(tzinfo=record.row_ts.tzinfo),
        record.row_id,
    )


class RowsView(Sequence[replay.LedgerRow]):
    """A read-only slice of a held parsed window: no row is copied, only the bounds are held."""

    def __init__(self, rows: tuple[replay.LedgerRow, ...], lo: int, hi: int) -> None:
        self._rows = rows
        self._lo = lo
        self._hi = max(lo, hi)

    def __len__(self) -> int:
        return self._hi - self._lo

    def __iter__(self) -> Iterator[replay.LedgerRow]:
        for i in range(self._lo, self._hi):
            yield self._rows[i]

    @overload
    def __getitem__(self, index: int) -> replay.LedgerRow: ...
    @overload
    def __getitem__(self, index: slice) -> list[replay.LedgerRow]: ...
    def __getitem__(
        self, index: int | slice
    ) -> replay.LedgerRow | list[replay.LedgerRow]:
        if isinstance(index, slice):
            return list(self._rows[self._lo : self._hi][index])
        n = len(self)
        if not -n <= index < n:
            raise IndexError(index)
        return self._rows[self._lo + (index if index >= 0 else n + index)]


@dataclass(frozen=True)
class HeldRead:
    """One whole-window read: parsed rows, the row_ts of every record read, the watermark."""

    since: datetime | None
    until: datetime
    parsed: tuple[replay.LedgerRow, ...]
    parsed_ts: tuple[datetime, ...]
    record_ts: tuple[datetime, ...]
    newest_row_ts: datetime | None
    newest_projected_at: datetime | None
    record_ids: frozenset[str] = frozenset()
    tail_key: tuple[datetime, datetime, str] | None = None

    @classmethod
    def build(
        cls,
        *,
        since: datetime | None,
        until: datetime,
        parsed: list[replay.LedgerRow],
        record_ts: list[datetime],
        newest_row_ts: datetime | None,
        newest_projected_at: datetime | None,
        records: Sequence[ModelWorkLedgerRowRecord] = (),
    ) -> HeldRead | None:
        """The hold, or None when the rows are not in row_ts order (a cut by time needs it)."""
        parsed_ts = tuple(r.record.row_ts for r in parsed)
        if any(b < a for a, b in pairwise(record_ts)) or any(
            b < a for a, b in pairwise(parsed_ts)
        ):
            return None
        return cls(
            since,
            until,
            tuple(parsed),
            parsed_ts,
            tuple(record_ts),
            newest_row_ts,
            newest_projected_at,
            frozenset(r.row_id for r in records),
            sort_key(records[-1]) if records else None,
        )

    def extend(
        self,
        *,
        until: datetime,
        records: Sequence[ModelWorkLedgerRowRecord],
        parsed: list[replay.LedgerRow],
        newest_row_ts: datetime | None,
        newest_projected_at: datetime | None,
    ) -> HeldRead | None:
        """This hold with rows projected since appended, or None when a full read is needed.

        Rows already held are skipped by id. New rows that sort before the held tail are merged in
        store order, so the result equals a rebuild. None only when nothing is held to extend.
        """
        if self.tail_key is None:
            return None
        new = [r for r in records if r.row_id not in self.record_ids]
        keys = [sort_key(r) for r in new]
        order = sorted(range(len(new)), key=keys.__getitem__)
        new = [new[i] for i in order]
        keys = [keys[i] for i in order]
        added = sorted(parsed, key=lambda r: sort_key(r.record))
        if keys and keys[0] < self.tail_key:
            # a late row (another lane's row reaches the store after a newer row): merge it in
            # store order; the held parse is not read again
            merged = sorted(
                self.parsed + tuple(added), key=lambda r: sort_key(r.record)
            )
            record_ts = sorted(self.record_ts + tuple(r.row_ts for r in new))
        else:
            merged = list(self.parsed + tuple(added))
            record_ts = list(self.record_ts + tuple(r.row_ts for r in new))
        return HeldRead(
            self.since,
            until,
            tuple(merged),
            tuple(r.record.row_ts for r in merged),
            tuple(record_ts),
            newest_row_ts,
            newest_projected_at,
            self.record_ids | {r.row_id for r in new},
            max(self.tail_key, keys[-1]) if keys else self.tail_key,
        )

    @property
    def oldest_ts(self) -> datetime | None:
        return self.record_ts[0] if self.record_ts else None

    def covers(
        self,
        since: datetime | None,
        until: datetime,
        newest_row_ts: datetime | None,
        newest_projected_at: datetime | None,
    ) -> bool:
        """True when the held rows are exactly the rows a read from ``since`` would return.

        An ``until`` older than the held one is served by cutting to it, so the watermark passed
        in is the store's at the held ``until`` (the caller reads it there): unchanged means no
        row up to the held ``until`` was added, so the held rows cut to ``until`` are the rows a
        read WHERE row_ts <= until returns.
        """
        if (newest_row_ts, newest_projected_at) != (
            self.newest_row_ts,
            self.newest_projected_at,
        ):
            return False
        return self.since_covers(since)

    def since_covers(self, since: datetime | None) -> bool:
        """True when the held window starts no later than ``since``."""
        if self.since is None:
            return True
        return since is not None and since >= self.since

    def cut(
        self, since: datetime | None, until: datetime | None = None
    ) -> tuple[Sequence[replay.LedgerRow], int]:
        """The parsed rows and the record count from ``since`` to ``until``, both inclusive.

        The rows are a view of the held window, never a copy of it: a held read of 800,000 rows
        copied the whole list on every cut and held the event loop while it did.
        """
        p_lo = 0 if since is None else bisect_left(self.parsed_ts, since)
        r_lo = 0 if since is None else bisect_left(self.record_ts, since)
        if until is None or until >= self.until:
            return RowsView(self.parsed, p_lo, len(self.parsed)), len(
                self.record_ts
            ) - r_lo
        p_hi = bisect_right(self.parsed_ts, until)
        r_hi = bisect_right(self.record_ts, until)
        return RowsView(self.parsed, p_lo, p_hi), max(0, r_hi - r_lo)


class ReadCache:
    """A bounded, thread-safe, TTL-bound cache of held whole-window reads."""

    cache_name = "read_cache"

    def __init__(
        self,
        settings: ModelRowsWindowCacheSettings,
        clock: Callable[[], float] = time.monotonic,
        held_rows: HeldRowsBound | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._held_rows = held_rows or HeldRowsBound(settings.max_held_rows)
        self._lock = self._held_rows.lock
        self._entries: dict[tuple[object, ...], tuple[HeldRead, float]] = {}
        # when each entry was last asked or put: the entry used least recently is evicted (OMN-27234)
        self._used: dict[tuple[object, ...], float] = {}
        self._held_rows.register(self)

    @property
    def held_rows(self) -> HeldRowsBound:
        return self._held_rows

    @staticmethod
    def _rows_of(held: HeldRead) -> int:
        return max(len(held.record_ts), len(held.parsed))

    def rows_held(self) -> int:
        return sum(self._rows_of(held) for held, _ in self._entries.values())

    def oldest_stamp(self) -> float | None:
        return min((self._used[k] for k in self._entries), default=None)

    def evict_oldest(self) -> int:
        """Drop the entry used least recently (OMN-27234); its row count."""
        if not self._entries:
            return 0
        oldest = min(self._entries, key=lambda k: self._used[k])
        held, _ = self._entries.pop(oldest)
        del self._used[oldest]
        return self._rows_of(held)

    def get(self, key: tuple[object, ...]) -> HeldRead | None:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if now - entry[1] > self._settings.ttl_seconds:
                del self._entries[key]
                self._used.pop(key, None)
                return None
            self._used[key] = now
            return entry[0]

    def put(self, key: tuple[object, ...], held: HeldRead) -> None:
        """Hold ``held``, unless the hold already there is newer: an older read never replaces it."""
        now = self._clock()
        with self._lock:
            current = self._entries.get(key)
            if (
                current is not None
                and held.until < current[0].until
                and current[0].since_covers(held.since)
            ):
                return
            rows = self._rows_of(held)
            if not self._held_rows.admits(self.cache_name, rows):
                return
            self._entries.pop(key, None)
            self._used.pop(key, None)
            self._held_rows.make_room(rows)
            self._entries[key] = (held, now)
            self._used[key] = now
            while len(self._entries) > self._settings.max_read_windows:
                self._held_rows.log_eviction(self.cache_name, self.evict_oldest())


__all__ = ["HeldRead", "ReadCache", "RowsView", "sort_key"]
