# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick reads its 24 h window in bucket-sized slices, so no slice nears the page cap and one slow page costs one slice."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.model_work_ledger_reader import ModelPointAnswer
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_bus import (
    LedgerUnreadError,
    read_window_sources,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_io import (
    load_settings,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.handler_friction_rollup_tick import (
    DEFAULT_OVERLAY,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.models.model_friction_rollup_tick import (
    ModelFrictionRollupTickSettings,
)

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)
TOTAL = 2700


class WindowReader:
    """A point reader over TOTAL rows spread evenly across the 24 h before NOW; honours since, until, cursor and page size."""

    def __init__(self, *, fail_slice_start: datetime | None = None) -> None:
        step = timedelta(hours=24) / TOTAL
        self.rows = [(NOW - timedelta(hours=24) + step * i, i) for i in range(TOTAL)]
        self.fail_slice_start = fail_slice_start
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        assert query.since is not None
        assert query.until is not None
        if query.since == self.fail_slice_start and query.cursor is not None:
            return ModelPointAnswer(error="read-command-failed:TimeoutExpired")
        inside = [(t, i) for t, i in self.rows if query.since <= t < query.until]
        start = int(query.cursor or 0)
        assert query.page_size is not None
        chunk = inside[start : start + query.page_size]
        end = start + len(chunk)
        return ModelPointAnswer(
            lines=tuple(
                f"{t:%Y-%m-%dT%H:%M:%SZ} | TERMINAL | lane=l{i} | row {i}"
                for t, i in chunk
            ),
            next_cursor=str(end) if end < len(inside) else None,
        )


def _settings(**changes: object) -> ModelFrictionRollupTickSettings:
    base = load_settings(DEFAULT_OVERLAY)
    return base.model_copy(
        update={
            "ledger_reads": base.ledger_reads[:1],
            "ledger_page_size": 200,
            "ledger_max_pages": 12,
            "window_hours": 24,
            "bucket_hours": 2,
            **changes,
        }
    )


def test_a_24h_window_of_2700_rows_finishes_where_one_read_hit_the_page_cap() -> None:
    port = WindowReader()
    sources = read_window_sources(_settings(), now=NOW, argv=[], source=port)
    assert len(sources[0].text.splitlines()) == TOTAL
    assert all(
        q.until - q.since <= timedelta(hours=2, seconds=1)
        for q in port.requests
        if q.since and q.until
    )


def test_a_slice_whose_page_times_out_refuses_naming_kind_slice_page_and_rows() -> None:
    fail_start = NOW - timedelta(hours=24) + timedelta(hours=4)
    port = WindowReader(fail_slice_start=fail_start)
    with pytest.raises(LedgerUnreadError) as caught:
        read_window_sources(
            _settings(ledger_page_size=50), now=NOW, argv=[], source=port
        )
    text = str(caught.value)
    assert "FRICTION" in text
    assert fail_start.strftime("%Y-%m-%dT%H:%M:%SZ") in text
    assert "page 2 did not answer" in text
    assert "50 rows read" in text
    assert "TimeoutExpired" in text
