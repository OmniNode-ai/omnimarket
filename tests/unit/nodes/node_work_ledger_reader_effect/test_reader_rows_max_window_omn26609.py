# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rows read longer than the query node's declared maximum window is read in parts (OMN-26609).

Each read goes through the reader's real command adapter to the real query handler over an
in-memory ledger, so a part over the maximum gets the node's own typed refusal.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_max_window
from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryRequest
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import CommandPointRead
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelReaderRequest,
    ModelReaderResult,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    reader,
)

pytestmark = pytest.mark.unit

MOST = work_ledger_query_max_window()


class _ReadCommand:
    """The read command, answered by the real query handler over an in-memory ledger."""

    def __init__(self, ages: tuple[timedelta, ...], fail: tuple[int, ...] = ()) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)
        ledger = InMemoryWorkLedgerQueryReader()
        self.lines = [
            f"{self.now - age:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane=lane-{index}"
            for index, age in enumerate(ages)
        ]
        for index, line in enumerate(self.lines):
            ledger.ingest({"row_id": str(index), "raw_row": line})
        self.handler = HandlerWorkLedgerQuery(reader=ledger)
        self.fail = fail
        self.sent: list[dict[str, Any]] = []
        self.windows: list[timedelta] = []
        self.refused = 0

    def __call__(
        self, args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        sent = json.loads(kwargs["input"])
        self.sent.append(sent)
        if len(self.sent) in self.fail:
            return subprocess.CompletedProcess(args, 1, "", "Error: bus timed out")
        request = ModelWorkLedgerQueryRequest.model_validate(sent)
        result = self.handler.handle(request)
        if result.refusal is not None:
            self.refused += 1
        else:
            assert result.window_since is not None
            assert result.window_until is not None
            self.windows.append(result.window_until - result.window_since)
        return subprocess.CompletedProcess(args, 0, result.model_dump_json(), "")


def _read(
    command: _ReadCommand, monkeypatch: pytest.MonkeyPatch, **fields: object
) -> ModelReaderResult:
    monkeypatch.setattr(subprocess, "run", command)
    request = ModelReaderRequest.model_validate(
        {"reader": "rows", "query": EnumReaderQuery.ROWS, **fields}
    )
    return reader(
        CommandPointRead(["read"], 30, new_id=lambda: str(uuid4())),
        clock=datetime.now(UTC),
    ).handle(request)


def _days(*days: int) -> tuple[timedelta, ...]:
    return tuple(timedelta(days=day) for day in days)


def test_a_since_read_over_the_maximum_returns_every_row_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _ReadCommand(_days(89, 75, 40, 5))

    result = _read(command, monkeypatch, since=command.now - timedelta(days=90))

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == command.lines
    assert command.refused == 0
    assert len(command.windows) == 3
    assert max(command.windows) <= MOST


def test_a_closed_range_over_the_maximum_keeps_both_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _ReadCommand(_days(95, 80, 45, 30, 2))

    result = _read(
        command,
        monkeypatch,
        since=command.now - timedelta(days=90),
        until=command.now - timedelta(days=20),
    )

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == command.lines[1:4]
    assert command.refused == 0


def test_a_row_on_the_cut_between_two_parts_is_returned_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    since_age = MOST * 2
    command = _ReadCommand((since_age - MOST, timedelta(days=1)))

    result = _read(command, monkeypatch, since=command.now - since_age)

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == command.lines


def test_parts_older_than_the_whole_record_do_not_make_the_read_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _ReadCommand(_days(3))

    result = _read(command, monkeypatch, since=command.now - timedelta(days=200))

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == command.lines


def test_a_since_read_of_exactly_the_maximum_is_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The node's clock is later than the reader's, so an open end must leave room for it."""
    command = _ReadCommand(_days(3))

    result = _read(command, monkeypatch, since=command.now - MOST)

    assert result.status is EnumReaderStatus.OK, result.reason
    assert command.refused == 0


def test_a_part_that_is_not_read_makes_the_whole_read_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _ReadCommand(_days(75, 40, 5), fail=(2, 3))

    result = _read(command, monkeypatch, since=command.now - timedelta(days=90))

    assert result.status is EnumReaderStatus.UNREADABLE
    assert result.lines == ()
    assert len(command.sent) == 3


def test_a_shorter_stored_maximum_named_by_the_node_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(overlay))
    command = _ReadCommand(_days(11, 7, 1))

    result = _read(command, monkeypatch, since=command.now - timedelta(days=12))

    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == command.lines
    assert command.refused == 1
    assert max(command.windows) <= timedelta(days=5)


def test_a_window_within_the_maximum_stays_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _ReadCommand(_days(3))

    result = _read(command, monkeypatch, window_hours=720)

    assert result.status is EnumReaderStatus.OK, result.reason
    assert len(command.sent) == 1
