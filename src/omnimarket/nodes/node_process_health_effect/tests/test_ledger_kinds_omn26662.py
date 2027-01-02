# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The series read asks only for the kinds it counts, and a refused read leaves the source unread."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_process_health_effect.handlers.handler_process_health_run import (
    load_runtime_io,
)
from omnimarket.nodes.node_process_health_effect.handlers.source_readers import (
    Sources,
    read_ledger,
)

pytestmark = pytest.mark.unit

START = datetime(2026, 10, 1, tzinfo=UTC)
END = datetime(2026, 11, 30, tzinfo=UTC)


class RecordingReader:
    def __init__(self, fail_kind: str | None = None) -> None:
        self.calls: list[tuple[datetime, datetime | None, tuple[str, ...]]] = []
        self.fail_kind = fail_kind

    def __call__(
        self,
        reader: str,
        since: datetime,
        until: datetime | None = None,
        *,
        kinds: tuple[str, ...] = (),
        timeout_s: float | None = None,
    ) -> tuple[str, ...]:
        self.calls.append((since, until, kinds))
        if self.fail_kind and self.fail_kind in kinds:
            raise LedgerRowsUnreadableError(f"boom {self.fail_kind}")
        if "FRICTION" in kinds:
            return (
                "2026-10-02T10:00:00Z | FRICTION | lane=a | actor=x | class=c | cost=~5 lane-minutes | one",
                "2026-10-02T10:00:00Z | FRICTION | lane=a | actor=x | class=c | cost=~5 lane-minutes | one",
            )
        return ()


def _run(reader: RecordingReader, out: Sources) -> None:
    read_ledger(
        load_runtime_io()["ledger"],
        START,
        END,
        out,
        reader,
        clock=lambda: END,
    )


def test_the_series_read_asks_only_for_the_kinds_it_counts() -> None:
    reader = RecordingReader()
    out = Sources()
    _run(reader, out)
    assert out.reads[-1].status.value == "read", out.reads[-1].reason
    assert [call[2] for call in reader.calls] == [
        ("FRICTION", "TERMINAL"),
        ("HOLD", "RELEASE"),
    ]
    assert reader.calls[0][0] == START


def test_a_refused_series_read_leaves_the_source_unread_with_the_reason() -> None:
    out = Sources()
    _run(RecordingReader(fail_kind="TERMINAL"), out)
    assert out.reads[-1].status.value == "unread"
    assert "boom TERMINAL" in out.reads[-1].reason
