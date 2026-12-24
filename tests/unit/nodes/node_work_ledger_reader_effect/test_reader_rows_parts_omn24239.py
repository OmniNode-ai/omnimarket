# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rows window longer than one part is read as consecutive parts (OMN-24239).

One read of a week of rows ended in the route's timeout when the query service was busy, and the
tools that asked for it then read a ledger file that had stopped. Each part has its own bound and
is asked once more; a part that is not read makes the whole window unreadable, never shorter.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    WATERMARK,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    EXAMPLE,
    overlay,
    reader,
    rows_request,
)

pytestmark = pytest.mark.unit


def _row(age_hours: int) -> tuple[datetime, str]:
    at = NOW - timedelta(hours=age_hours)
    return at, f"{at:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane=lane-{age_hours}h"


# one row on each day of a week, and one exactly on the edge between two parts
ROWS = [_row(hours) for hours in (167, 145, 121, 97, 73, 72, 49, 25, 1)]


class WindowedStore:
    """Answers each read from ROWS by its since/until, both ends inclusive."""

    def __init__(self, fail: tuple[int, ...] = ()) -> None:
        self.requests: list[ModelPointQuery] = []
        self._fail = fail

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        if len(self.requests) in self._fail:
            return ModelPointAnswer(error="TimeoutError: the node did not answer")
        assert query.since is not None
        lines = tuple(
            line
            for at, line in ROWS
            if query.since <= at and (query.until is None or at <= query.until)
        )
        return ModelPointAnswer(lines=lines, matched=len(lines), watermark=WATERMARK)


def _moved_overlay(tmp_path: Path) -> Path:
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document["moved_readers"] = ["rows"]
    path = tmp_path / "reader-overlay.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_the_overlay_declares_the_part_and_its_attempts() -> None:
    declared = overlay()
    assert (declared.rows_part_hours, declared.rows_part_attempts) == (24, 2)


def test_a_week_is_read_a_day_at_a_time_with_every_row_once() -> None:
    store = WindowedStore()
    result = reader(store).handle(rows_request(window_hours=168, in_parts=True))

    assert result.status is EnumReaderStatus.OK
    assert list(result.lines) == [line for _, line in ROWS]
    assert [q.since for q in store.requests] == [
        NOW - timedelta(hours=168 - 24 * i) for i in range(7)
    ]
    assert [q.until for q in store.requests] == [
        *[NOW - timedelta(hours=144 - 24 * i) for i in range(6)],
        None,
    ]


def test_a_window_of_one_part_is_one_read_with_no_end() -> None:
    store = WindowedStore()
    reader(store).handle(rows_request(window_hours=24, in_parts=True))

    assert [(q.since, q.until) for q in store.requests] == [
        (NOW - timedelta(hours=24), None)
    ]


def test_a_part_that_fails_once_is_asked_again() -> None:
    store = WindowedStore(fail=(3,))
    result = reader(store).handle(rows_request(window_hours=168, in_parts=True))

    assert result.status is EnumReaderStatus.OK
    assert len(result.lines) == len(ROWS)
    assert len(store.requests) == 8
    assert store.requests[2].since == store.requests[3].since


def test_a_part_that_fails_twice_makes_the_window_unreadable() -> None:
    store = WindowedStore(fail=(3, 4))
    result = reader(store).handle(rows_request(window_hours=168, in_parts=True))

    assert result.status is EnumReaderStatus.UNREADABLE
    assert result.lines == ()
    assert result.reason.startswith("node-read-failed-timeout")
    assert len(store.requests) == 4


def test_a_read_not_asked_in_parts_is_one_read() -> None:
    store = WindowedStore()
    reader(store).handle(rows_request(window_hours=168))

    assert len(store.requests) == 1


@pytest.mark.parametrize("fail", [(), (2, 3)])
def test_a_rows_read_to_a_file_is_taken_in_parts_or_not_at_all(
    fail: tuple[int, ...], tmp_path: Path
) -> None:
    store = WindowedStore(fail=fail)
    out = tmp_path / "rows"
    env = {"ONEX_LEDGER_READER_OVERLAY": str(_moved_overlay(tmp_path))}
    argv = ["--reader", "rows", "--query", "rows", "--window-hours", "72", "--out"]
    code = main([*argv, str(out)], environ=env, point_read=store)

    if fail:
        assert code == 69
        assert not out.exists()
    else:
        assert code in (0, 1)  # the store's watermark is old against the real clock
        assert len(store.requests) == 3
