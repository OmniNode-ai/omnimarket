# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The held rows window of node_work_ledger_query_effect (OMN-24031).

A rows window read by the work ledger query node is held once so every later
page of the same window is cut from the held copy instead of re-reading the
store. The window's TTL and the number of held windows come from the node's
overlay fields ``rows_window_cache_ttl_seconds`` and
``rows_window_cache_max_windows``, falling back to the contract's
``work_ledger_query.rows_window_cache``. The numbers are never in code.

The rows held across these windows and the held whole-window reads are bounded
by ``max_held_rows`` (OMN-26609), one bound per process.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerParity,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_bound import (
    NODE_NAME,
    OVERLAY_FILE_ENV,
)

_LOG = logging.getLogger(__name__)


class ModelRowsWindowCacheSettings(BaseModel):
    """The held rows window's TTL and capacity; no key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ttl_seconds: int = Field(ge=1)
    max_windows: int = Field(ge=1)
    # Held whole-window reads, one per request shape (OMN-26152): more shapes poll than max_windows.
    max_read_windows: int = Field(ge=1)
    max_held_rows: int = Field(ge=1)


class ModelRowsWindowCacheOverlay(BaseModel):
    """The deployment fact of the held rows window; every key is optional."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    rows_window_cache_ttl_seconds: int | None = Field(default=None, ge=1)
    rows_window_cache_max_windows: int | None = Field(default=None, ge=1)
    rows_window_cache_max_read_windows: int | None = Field(default=None, ge=1)
    rows_window_cache_max_held_rows: int | None = Field(default=None, ge=1)


def _contract_rows_window_cache(contract_path: Path) -> ModelRowsWindowCacheSettings:
    """The contract's ``work_ledger_query.rows_window_cache`` (positive ints)."""
    contract = read_contract(contract_path)
    section = contract.get("work_ledger_query") or {}
    cache = section.get("rows_window_cache")
    if not isinstance(cache, dict):
        raise ValueError("work_ledger_query.rows_window_cache must be a mapping")
    values: dict[str, int] = {}
    for key in ("ttl_seconds", "max_windows", "max_read_windows", "max_held_rows"):
        value = cache.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(
                f"work_ledger_query.rows_window_cache.{key} must be a positive int"
            )
        values[key] = value
    return ModelRowsWindowCacheSettings(**values)


def load_rows_window_cache_settings(
    contract_path: Path, environ: Mapping[str, str] | None = None
) -> ModelRowsWindowCacheSettings:
    """The held rows window settings: the overlay's values, else the contract's.

    A missing overlay or a None field keeps the contract value; a present
    value replaces it. An invalid overlay raises; it never silently falls back.
    """
    settings = _contract_rows_window_cache(contract_path)
    try:
        overlay = load_structured_overlay(
            NODE_NAME, ModelRowsWindowCacheOverlay, environ, file_env=OVERLAY_FILE_ENV
        )
    except NodeOverlayNotFoundError:
        return settings
    ttl = overlay.rows_window_cache_ttl_seconds
    max_windows = overlay.rows_window_cache_max_windows
    max_read_windows = overlay.rows_window_cache_max_read_windows
    max_held_rows = overlay.rows_window_cache_max_held_rows
    return ModelRowsWindowCacheSettings(
        ttl_seconds=ttl if ttl is not None else settings.ttl_seconds,
        max_windows=max_windows if max_windows is not None else settings.max_windows,
        max_read_windows=(
            max_read_windows
            if max_read_windows is not None
            else settings.max_read_windows
        ),
        max_held_rows=(
            max_held_rows if max_held_rows is not None else settings.max_held_rows
        ),
    )


class HeldRowsHolder(Protocol):
    cache_name: str

    def rows_held(self) -> int: ...

    def oldest_stamp(self) -> float | None: ...

    def evict_oldest(self) -> int: ...


class HeldRowsBound:
    """One bound on the rows held across every holder of the process (OMN-26609)."""

    def __init__(self, max_rows: int) -> None:
        self.max_rows = max_rows
        self.lock = threading.RLock()
        self._holders: weakref.WeakSet[HeldRowsHolder] = weakref.WeakSet()

    def register(self, holder: HeldRowsHolder) -> None:
        with self.lock:
            self._holders.add(holder)

    def rows_held(self) -> int:
        """The rows held now, across every registered cache."""
        with self.lock:
            return sum(h.rows_held() for h in self._holders)

    def make_room(self, rows: int) -> None:
        """Evict the oldest held window of any cache until ``rows`` more fit."""
        with self.lock:
            while self.rows_held() + rows > self.max_rows:
                candidates = [
                    (stamp, holder)
                    for holder in self._holders
                    if (stamp := holder.oldest_stamp()) is not None
                ]
                if not candidates:
                    return
                holder = min(candidates, key=lambda item: item[0])[1]
                self.log_eviction(holder.cache_name, holder.evict_oldest())

    def log_eviction(self, cache_name: str, rows: int) -> None:
        _LOG.info(
            "work ledger held rows evicted cache=%s rows=%d rows_held=%d bound=%d",
            cache_name,
            rows,
            self.rows_held(),
            self.max_rows,
        )

    def admits(self, cache_name: str, rows: int) -> bool:
        """False, and logged, for a window larger than the whole bound: it is never held."""
        if rows <= self.max_rows:
            return True
        _LOG.info(
            "work ledger held rows not held cache=%s rows=%d rows_held=%d bound=%d",
            cache_name,
            rows,
            self.rows_held(),
            self.max_rows,
        )
        return False


@functools.cache
def member_held_rows_bound(contract_path: Path, max_rows: int) -> HeldRowsBound:
    """The one held-rows bound of the process."""
    return HeldRowsBound(max_rows)


@dataclass(frozen=True)
class WindowSnapshot:
    """One held rows window: the ordered rows and their newest timestamps."""

    ordered: tuple[ModelWorkLedgerRowRecord, ...]
    rows_read: int
    newest_row_ts: datetime | None
    newest_projected_at: datetime | None
    parity: ModelWorkLedgerParity


class RowsWindowCache:
    """A bounded, thread-safe cache of held rows windows."""

    cache_name = "rows_window_cache"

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
        self._entries: dict[tuple[object, ...], tuple[WindowSnapshot, float]] = {}
        self.hits = 0
        self.misses = 0
        self._held_rows.register(self)

    @property
    def settings(self) -> ModelRowsWindowCacheSettings:
        return self._settings

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def held_rows(self) -> HeldRowsBound:
        return self._held_rows

    def rows_held(self) -> int:
        return sum(len(snapshot.ordered) for snapshot, _ in self._entries.values())

    def oldest_stamp(self) -> float | None:
        return min((stamp for _, stamp in self._entries.values()), default=None)

    def evict_oldest(self) -> int:
        if not self._entries:
            return 0
        oldest = min(self._entries, key=lambda k: self._entries[k][1])
        snapshot, _ = self._entries.pop(oldest)
        return len(snapshot.ordered)

    def get(self, key: tuple[object, ...]) -> WindowSnapshot | None:
        """The held snapshot for ``key``, or None when absent or expired."""
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.misses += 1
                return None
            snapshot, stamp = entry
            if now - stamp > self._settings.ttl_seconds:
                del self._entries[key]
                self.misses += 1
                return None
            self.hits += 1
            return snapshot

    def put(self, key: tuple[object, ...], snapshot: WindowSnapshot) -> None:
        """Hold ``snapshot`` for ``key``, dropping the oldest entry when full."""
        now = self._clock()
        rows = len(snapshot.ordered)
        with self._lock:
            if not self._held_rows.admits(self.cache_name, rows):
                return
            self._entries.pop(key, None)
            self._held_rows.make_room(rows)
            self._entries[key] = (snapshot, now)
            while len(self._entries) > self._settings.max_windows:
                self._held_rows.log_eviction(self.cache_name, self.evict_oldest())
