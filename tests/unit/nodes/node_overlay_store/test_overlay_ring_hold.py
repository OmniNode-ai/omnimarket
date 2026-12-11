# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab-wide overlay reaches the ring host first and every other host only on a passing ring receipt (OMN-27316).

The new table in these cases has the shape the store carried from 2026-12-11T00:52Z: two retired hosts cut to stubs
with a name and cap 0 and no target, which every host took within five minutes and which crashed the lab runner's host
loader with KeyError 'target' on every host. With a ring host named, only that host takes it; the others keep the last
table.
"""

from __future__ import annotations

import copy
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayReadPolicy, document_digest
from omnimarket.nodes.node_overlay_store_read_effect.handlers import (
    HandlerOverlayStoreRead,
)
from tests.unit.nodes.node_overlay_store.support import (
    BOUND,
    NOW,
    TABLE,
    Reporter,
    Store,
    record,
)

pytestmark = pytest.mark.unit

RING_HOST = "ring-host"
OTHER_HOST = "other-host"
LATER = NOW + timedelta(minutes=5)


def _stub_table() -> dict[str, Any]:
    """The 00:52Z shape: two retired hosts reduced to a name and cap 0, no target."""
    table = copy.deepcopy(TABLE)
    table["hosts"] = [
        *table["hosts"],
        {"name": "retired-1", "cap": 0},
        {"name": "retired-2", "cap": 0},
    ]
    return table


STUB = _stub_table()
STUB_DIGEST = document_digest(dict(STUB))
GOOD_DIGEST = document_digest(dict(TABLE))


class Receipts:
    """Which digests passed on the ring host; raises when the case says the source is down."""

    def __init__(self, passed: set[str] | None = None, *, down: bool = False) -> None:
        self._passed = passed or set()
        self._down = down
        self.asked: list[tuple[str, str]] = []

    async def passed(self, overlay_id: str, digest: str) -> bool:
        self.asked.append((overlay_id, digest))
        if self._down:
            raise ConnectionError("ring receipt topic unreadable")
        return digest in self._passed


def _reader(
    tmp_path: Path,
    store: Any,
    *,
    host: str,
    receipts: Receipts | None,
    ring_host: str | None = RING_HOST,
) -> HandlerOverlayStoreRead:
    return HandlerOverlayStoreRead(
        store=store,
        snapshot=FileOverlaySnapshot(tmp_path / "snapshot"),
        reporter=Reporter(),
        host=host,
        policies={
            "lab_hosts": ModelOverlayReadPolicy(
                stale_after_s=BOUND, on_stale="read", ring_host=ring_host
            )
        },
        clock=lambda: LATER,
        ring_receipts=receipts,
    )


async def _held_good_table(
    tmp_path: Path, host: str, receipts: Receipts | None
) -> None:
    """The host's snapshot holds the good table before the stub table reaches the store."""
    reader = _reader(
        tmp_path, Store(record().model_dump()), host=host, receipts=receipts
    )
    first = await reader.handle("lab_hosts")
    assert first.digest == GOOD_DIGEST


def _stub_store() -> Store:
    return Store(record(STUB, loaded_at=LATER).model_dump())


@pytest.mark.asyncio
async def test_a_host_off_the_ring_keeps_its_table_until_the_ring_host_passed_the_new_one(
    tmp_path: Path,
) -> None:
    receipts = Receipts()
    await _held_good_table(tmp_path, OTHER_HOST, receipts)

    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=receipts
    ).handle("lab_hosts")

    assert reading.digest == GOOD_DIGEST
    assert GOOD_DIGEST[:12] in reading.detail
    assert STUB_DIGEST[:12] in reading.detail
    assert RING_HOST in reading.detail
    assert receipts.asked == [("lab_hosts", STUB_DIGEST)]


@pytest.mark.asyncio
async def test_a_host_off_the_ring_takes_the_new_table_once_the_ring_host_passed_it(
    tmp_path: Path,
) -> None:
    receipts = Receipts({STUB_DIGEST})
    await _held_good_table(tmp_path, OTHER_HOST, receipts)

    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=receipts
    ).handle("lab_hosts")

    assert reading.digest == STUB_DIGEST


@pytest.mark.asyncio
async def test_the_ring_host_takes_the_new_table_at_once_without_a_receipt(
    tmp_path: Path,
) -> None:
    receipts = Receipts()
    await _held_good_table(tmp_path, RING_HOST, receipts)

    reading = await _reader(
        tmp_path, _stub_store(), host=RING_HOST, receipts=receipts
    ).handle("lab_hosts")

    assert reading.digest == STUB_DIGEST
    assert receipts.asked == []


@pytest.mark.asyncio
async def test_a_host_with_no_snapshot_takes_the_table_it_finds(tmp_path: Path) -> None:
    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=Receipts()
    ).handle("lab_hosts")

    assert reading.digest == STUB_DIGEST


@pytest.mark.asyncio
async def test_a_ring_receipt_source_that_cannot_be_read_holds_the_table(
    tmp_path: Path,
) -> None:
    await _held_good_table(tmp_path, OTHER_HOST, Receipts())

    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=Receipts(down=True)
    ).handle("lab_hosts")

    assert reading.digest == GOOD_DIGEST
    assert "ConnectionError" in reading.detail


@pytest.mark.asyncio
async def test_a_ring_host_with_no_receipt_source_wired_holds_the_table_and_says_so(
    tmp_path: Path,
) -> None:
    await _held_good_table(tmp_path, OTHER_HOST, None)

    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=None
    ).handle("lab_hosts")

    assert reading.digest == GOOD_DIGEST
    assert "no ring receipt source" in reading.detail


@pytest.mark.asyncio
async def test_an_overlay_with_no_ring_host_reads_as_it_did(tmp_path: Path) -> None:
    receipts = Receipts()
    await _held_good_table(tmp_path, OTHER_HOST, receipts)

    reading = await _reader(
        tmp_path, _stub_store(), host=OTHER_HOST, receipts=receipts, ring_host=None
    ).handle("lab_hosts")

    assert reading.digest == STUB_DIGEST
    assert receipts.asked == []


def test_a_ring_host_name_is_never_blank() -> None:
    with pytest.raises(ValidationError, match="ring_host"):
        ModelOverlayReadPolicy(stale_after_s=BOUND, on_stale="read", ring_host="")
