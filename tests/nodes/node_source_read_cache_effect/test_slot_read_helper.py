# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""While a slot's run is unfinished a step serves the newest held read, marked pending, and re-checks the source once per interval (OMN-26241).

Golden: two cycles inside the contract's interval with an unfinished run count one source read, and the second answer is the first read
marked pending with its own read time. Past the interval the source is read once more; once the run has finished the held read is a plain
hit. The interval is the contract's ``pending_recheck_seconds``, never a number in the helper.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader import (
    CachedSourceReader,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.slot_read import (
    SlotReadShape,
    declared_runtime_int,
    read_through_slot,
)
from tests.nodes.node_source_read_cache_effect.support import memory_reader

pytestmark = pytest.mark.unit

SLOT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
T0 = SLOT + timedelta(minutes=2)


class Held(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_done: bool
    read_at: datetime
    pending: bool = False


SHAPE: SlotReadShape[Held] = SlotReadShape(
    is_current=lambda value, _slot: value.run_done,
    is_storable=lambda _value: True,
    read_time=lambda value: value.read_at,
    mark_pending=lambda value: value.model_copy(update={"pending": True}),
    stamp=lambda value, at: value.model_copy(update={"read_at": at}),
)


class Source:
    def __init__(self, run_done: bool) -> None:
        self.run_done = run_done
        self.at = T0
        self.reads = 0

    def fetch(self) -> Held:
        self.reads += 1
        return Held(run_done=self.run_done, read_at=self.at)


def _read(cache: CachedSourceReader, source: Source, at: datetime) -> Held:
    source.at = at
    return read_through_slot(
        cache,
        source_id="probe",
        params={"limit": 5},
        slot=SLOT,
        fetch=source.fetch,
        encode=lambda value: value.model_dump_json(),
        decode=Held.model_validate_json,
        shape=SHAPE,
        now=lambda: at,
        recheck_seconds=declared_runtime_int("pending_recheck_seconds"),
    )


def test_the_interval_is_declared_in_the_contract_at_fifteen_minutes() -> None:
    assert declared_runtime_int("pending_recheck_seconds") == 900


def test_pending_two_cycles_inside_the_interval_count_one_source_read() -> None:
    cache, _ = memory_reader()
    source = Source(run_done=False)
    first = _read(cache, source, T0)
    second = _read(cache, source, T0 + timedelta(minutes=5))
    assert source.reads == 1, "the source was read again inside the interval"
    assert first.pending is False
    assert second.pending is True
    assert second.read_at == T0, "the pending read keeps its own read time"
    assert cache.tally.source_reads == 1
    assert cache.tally.stores == 1
    assert cache.tally.hits == 1


def test_pending_after_the_interval_reads_the_source_once_more() -> None:
    cache, _ = memory_reader()
    source = Source(run_done=False)
    _read(cache, source, T0)
    third_at = T0 + timedelta(seconds=declared_runtime_int("pending_recheck_seconds"))
    again = _read(cache, source, third_at)
    assert source.reads == 2
    assert again.pending is False
    assert again.read_at == third_at


def test_pending_ends_when_the_slots_run_has_finished() -> None:
    cache, _ = memory_reader()
    source = Source(run_done=True)
    _read(cache, source, T0)
    later = T0 + timedelta(minutes=5)
    held = _read(cache, source, later)
    assert source.reads == 1
    assert held.pending is False
    assert held.read_at == later, "a current hit carries this cycle's read time"


def test_pending_a_read_that_failed_is_never_held() -> None:
    cache, backend = memory_reader()
    source = Source(run_done=False)
    unreadable: SlotReadShape[Held] = SHAPE.__class__(
        is_current=SHAPE.is_current,
        is_storable=lambda _value: False,
        read_time=SHAPE.read_time,
        mark_pending=SHAPE.mark_pending,
        stamp=SHAPE.stamp,
    )
    for at in (T0, T0 + timedelta(minutes=1)):
        source.at = at
        read_through_slot(
            cache,
            source_id="probe",
            params={},
            slot=SLOT,
            fetch=source.fetch,
            encode=lambda value: value.model_dump_json(),
            decode=Held.model_validate_json,
            shape=unreadable,
            now=lambda at=at: at,
            recheck_seconds=900,
        )
    assert source.reads == 2
    assert backend.keys == []
