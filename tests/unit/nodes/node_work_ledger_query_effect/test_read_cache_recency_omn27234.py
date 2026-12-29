# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The held whole-window reads keep the shape that is asked most (OMN-27234).

The cache evicted the entry put longest ago. A shape that hits its hold is never put again, so the
most polled shape was the first one a new shape evicted, and its next read rebuilt the whole window
(59k to 141k rows on dev, 12 to 37 reads a minute). The entry used least recently must go instead.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_read_cache import (
    HeldRead,
    ReadCache,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    ModelRowsWindowCacheSettings,
)

pytestmark = pytest.mark.unit

UNTIL = datetime(2026, 11, 10, 3, 0, 0, tzinfo=UTC)


def _held() -> HeldRead:
    held = HeldRead.build(
        since=None,
        until=UNTIL,
        parsed=[],
        record_ts=[],
        newest_row_ts=None,
        newest_projected_at=None,
    )
    assert held is not None
    return held


def test_a_hot_shape_survives_a_new_shape() -> None:
    now = [0.0]
    cache = ReadCache(
        ModelRowsWindowCacheSettings(
            ttl_seconds=600, max_windows=2, max_read_windows=2
        ),
        clock=lambda: now[0],
    )
    cache.put(("hot",), _held(), "lane-a")
    now[0] = 1.0
    cache.put(("cold",), _held(), "lane-a")
    now[0] = 2.0
    assert cache.get(("hot",)) is not None  # a hit, never put again
    now[0] = 3.0
    cache.put(("new",), _held(), "lane-a")
    assert cache.get(("hot",)) is not None
    assert cache.get(("cold",)) is None
