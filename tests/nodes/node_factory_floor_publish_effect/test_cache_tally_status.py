# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publish status carries each step's cache tally, and a red row when a step stores nothing and reads its source 3 cycles in a row (OMN-26241).

Golden (``cache_tally``): three cycles whose step read its source and stored nothing leave a red row at the third and not before; a cycle
that stores resets the count; a step that read nothing (all hits) is not empty. The status the handler serves carries the block.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.cache_tally_status import (
    cache_tally_status,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader import (
    CachedSourceReader,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader_factory import (
    write_tally_receipt,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    PLUGIN,
    Scripted,
    _refresh_request,
)

pytestmark = pytest.mark.unit

STEP = "beta_board"
CYCLE = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _receipt(home: Path, at: datetime, *, stores: int, source_reads: int) -> None:
    reader = CachedSourceReader(None, backend_name="valkey")
    reader.tally.stores = stores
    reader.tally.source_reads = source_reads
    reader.tally.source_seconds = 25.0 * source_reads
    reader.tally.misses = source_reads
    write_tally_receipt(reader, home, STEP, now=at)


def _cycle(home: Path, n: int, *, stores: int, source_reads: int) -> dict[str, object]:
    at = CYCLE + timedelta(minutes=5 * n)
    _receipt(home, at, stores=stores, source_reads=source_reads)
    return cache_tally_status(home, at)


def test_cache_tally_three_cycles_that_store_nothing_and_read_the_source_show_a_red_row(
    tmp_path: Path,
) -> None:
    first = _cycle(tmp_path, 0, stores=0, source_reads=2)
    second = _cycle(tmp_path, 1, stores=0, source_reads=2)
    assert first["red"] == []
    assert second["red"] == []
    third = _cycle(tmp_path, 2, stores=0, source_reads=2)
    red = cast("list[dict[str, Any]]", third["red"])
    assert [row["step"] for row in red] == [STEP]
    block = cast("dict[str, Any]", third["steps"])[STEP]
    assert block == {
        "hits": 0,
        "misses": 2,
        "stores": 0,
        "source_reads": 2,
        "source_seconds": 50.0,
        "empty_cycles": 3,
    }


def test_cache_tally_a_cycle_that_stores_resets_the_count(tmp_path: Path) -> None:
    _cycle(tmp_path, 0, stores=0, source_reads=2)
    _cycle(tmp_path, 1, stores=0, source_reads=2)
    stored = _cycle(tmp_path, 2, stores=2, source_reads=2)
    assert stored["red"] == []
    again = _cycle(tmp_path, 3, stores=0, source_reads=2)
    assert again["red"] == []


def test_cache_tally_a_step_that_read_nothing_is_not_empty(tmp_path: Path) -> None:
    for n in range(4):
        status = _cycle(tmp_path, n, stores=0, source_reads=0)
    assert status["red"] == []


def test_cache_tally_the_served_status_carries_the_block(tmp_path: Path) -> None:
    request = _refresh_request(tmp_path)
    home = Path(request.home or "")
    future = datetime.now(UTC) + timedelta(hours=1)
    _receipt(home, future, stores=0, source_reads=2)
    HandlerFactoryFloorPublish(Scripted({"--json": (0, b"[]", b"")})).handle(
        request, environ=PLUGIN
    )
    served = json.loads(
        (tmp_path / "site" / "publish-status.json").read_text(encoding="utf-8")
    )
    assert served["cache_tally"]["steps"][STEP]["empty_cycles"] == 1
    assert served["cache_tally"]["red"] == []
