# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The defect scan reads delegation_events through the projection reader: no ssh, and a typed reason when the read fails (OMN-23331)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from omnimarket.nodes.node_delegation_events_defect_scan_effect.adapters.projection_events_source import (
    ProjectionDefectEventSource,
    ProjectionReaderUnconfiguredError,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 9, 6, 15, tzinfo=UTC)
WINDOW = 86400


def _row(age_seconds: int = 3600, **over: object) -> dict[str, object]:
    row: dict[str, object] = {
        "timestamp": NOW - timedelta(seconds=age_seconds),
        "data_source": "real",
        "is_shadow": False,
        "terminal_ok": True,
        "cost_usd": Decimal("0.0042"),
        "cost_measurement_source": "usage-read",
        "tokens_input": 400,
        "tokens_output": 500,
        "caller_lane": "lane-a",
    }
    row.update(over)
    return row


class _Reader:
    def __init__(
        self, rows: list[dict[str, object]], raises: Exception | None = None
    ) -> None:
        self.rows = rows
        self.raises = raises
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.closed = False

    def query(self, table: str, filters: dict[str, object] | None = None, **kw: object):
        self.calls.append((table, kw))
        if self.raises is not None:
            raise self.raises
        return self.rows

    def close(self) -> None:
        self.closed = True


def _source(reader: _Reader, limit: int = 100) -> ProjectionDefectEventSource:
    return ProjectionDefectEventSource(lambda: reader, limit, lambda: NOW)


def test_delegation_events_defect_scan_projection_read_keeps_the_days_rows() -> None:
    reader = _Reader([_row(), _row(caller_lane=None), _row(age_seconds=WINDOW + 60)])
    read = _source(reader).read(WINDOW)
    assert read.error is None
    assert read.now == NOW
    assert len(read.events) == 2
    assert read.events[0].tokens_total == 900
    assert read.events[0].cost_usd == Decimal("0.0042")
    assert read.events[1].caller_lane is None
    assert reader.calls == [
        (
            "delegation_events",
            {"order_by": "timestamp", "descending": True, "limit": 100},
        )
    ]
    assert reader.closed


@pytest.mark.parametrize(
    ("reader", "error"),
    [
        (
            _Reader([], raises=RuntimeError("connection refused")),
            "rows-read-projection-failed-RuntimeError",
        ),
        ([], "rows-read-projection-unconfigured"),
        (_Reader([{"timestamp": NOW}]), "rows-answer-malformed"),
        (
            _Reader([_row(age_seconds=60), _row(age_seconds=120)]),
            "rows-read-projection-truncated",
        ),
    ],
)
def test_failing_control_unreadable_projection_keeps_a_typed_reason(
    reader: object, error: str
) -> None:
    def open_reader() -> _Reader:
        if isinstance(reader, _Reader):
            return reader
        raise ProjectionReaderUnconfiguredError("read_dsn_env is not set")

    read = ProjectionDefectEventSource(open_reader, 2, lambda: NOW).read(WINDOW)
    assert read.error == error
    assert read.events == ()
    if isinstance(reader, _Reader):
        assert reader.closed


def test_delegation_events_defect_scan_overlay_row_limit_picks_the_projection_reader() -> (
    None
):
    from omnimarket.nodes.node_delegation_events_defect_scan_effect.adapters.events_source import (
        SshPostgresDefectEventSource,
    )
    from omnimarket.nodes.node_delegation_events_defect_scan_effect.runtime_delegation_events_defect_scan import (
        build_source,
    )
    from tests.nodes.node_delegation_events_defect_scan_effect.defect_scan_run_support import (
        effect_overlay,
    )

    base = effect_overlay()
    assert isinstance(build_source(base, {}), SshPostgresDefectEventSource)
    projected = base.model_copy(
        update={
            "events_source": base.events_source.model_copy(
                update={"projection_row_limit": 500}
            )
        }
    )
    assert isinstance(build_source(projected, {}), ProjectionDefectEventSource)
    # the unset read DSN reads as a typed reason, not a raise
    assert build_source(projected, {}).read(WINDOW).error is not None
