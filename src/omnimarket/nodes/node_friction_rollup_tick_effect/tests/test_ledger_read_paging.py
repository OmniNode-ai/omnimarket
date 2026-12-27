# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick reads its whole window inside its time budget: no page count ends a read, the spent budget still refuses it."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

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
    HandlerFrictionRollupTick,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.models.model_friction_rollup_tick import (
    ModelFrictionRollupTickRequest,
    ModelFrictionRollupTickSettings,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.protocols.protocol_bus_ledger_appender import (
    InMemoryBusLedgerAppender,
)

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_paged_rows.json"
NOW = datetime(2026, 12, 26, 22, tzinfo=UTC)
# The one shape a scrubbed recording holds: a row's stamp and type survive, its number names everything else.
SCRUBBED_ROW = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| (?:CORRECTION|TERMINAL)"
    r" \| lane=recorded-(\d{2}) \| scrubbed row \1"
)
SCRUBBED_CURSOR = re.compile(r"recorded-cursor-\d{2}")


class RecordedRead:
    """Replays the recorded pages: the request's cursor selects the page, as the read node's cursor did."""

    def __init__(self) -> None:
        self.pages = json.loads(FIXTURE.read_text(encoding="utf-8"))["pages"]
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        number = int(query.cursor.rsplit("-", 1)[1]) if query.cursor else 0
        page = self.pages[number]
        return ModelPointAnswer(
            lines=tuple(page["lines"]),
            matched=page["matched"],
            next_cursor=page["next_cursor"],
        )


class OpenCursorRead:
    """A cursor that is open after every page, or closes after ``pages``; ``seconds`` is what one page costs."""

    def __init__(self, *, pages: int | None = None, seconds: float = 0.0) -> None:
        self.pages = pages
        self.seconds = seconds
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        time.sleep(self.seconds)
        number = len(self.requests)
        return ModelPointAnswer(
            lines=(f"2026-12-26T21:00:00Z | TERMINAL | lane=l{number} | row",),
            next_cursor=None if number == self.pages else str(number),
        )


def _one_read_settings(**changes: object) -> ModelFrictionRollupTickSettings:
    """The shipped overlay with one of its reads, so a row count is one read's row count."""
    shipped = load_settings(DEFAULT_OVERLAY)
    return shipped.model_copy(
        update={"ledger_reads": shipped.ledger_reads[-1:], **changes}
    )


def _request(tmp_path: Path) -> ModelFrictionRollupTickRequest:
    return ModelFrictionRollupTickRequest(
        registry_root=str(tmp_path),
        now=NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        dry_run=True,
        state_dir=str(tmp_path / "state"),
    )


def test_cursor_past_twelve_pages_returns_every_row_of_all_20_pages() -> None:
    port = RecordedRead()
    recorded = [line for page in port.pages for line in page["lines"]]
    assert len(port.pages) == 20
    assert all(page["next_cursor"] for page in port.pages[:19])
    assert port.pages[19]["next_cursor"] is None

    sources = read_window_sources(_one_read_settings(), now=NOW, argv=[], source=port)

    assert (sources[0].text or "").splitlines() == sorted(recorded)
    assert len(port.requests) == 20


def test_cursor_past_twelve_pages_reaches_the_tick_report(tmp_path: Path) -> None:
    port = RecordedRead()
    handler = HandlerFrictionRollupTick(
        appender=InMemoryBusLedgerAppender(),
        settings=_one_read_settings(),
        source=port,
    )
    result = handler.handle(_request(tmp_path))
    assert result.state != "REFUSED", result.error_message
    assert len(port.requests) == 20
    recorded = [line for page in port.pages for line in page["lines"]]
    assert len(set(recorded)) == 60
    windows = json.loads(result.report_json_text)["windows"]
    assert set(windows) == {"24h", "2h"}
    for report in windows.values():
        assert [source["rows_in_window"] for source in report["sources"]] == [60]
        assert report["duplicates_dropped"] == 0


def test_cursor_past_twelve_pages_fixture_holds_only_scrubbed_rows_and_cursors() -> (
    None
):
    pages = RecordedRead().pages
    unscrubbed_rows = [
        (number, index)
        for number, page in enumerate(pages, start=1)
        for index, line in enumerate(page["lines"], start=1)
        if not SCRUBBED_ROW.fullmatch(line)
    ]
    # Page and row numbers only: a failure never prints the row it refuses.
    assert unscrubbed_rows == []
    unscrubbed_cursors = [
        number
        for number, page in enumerate(pages, start=1)
        if page["next_cursor"] is not None
        and not SCRUBBED_CURSOR.fullmatch(page["next_cursor"])
    ]
    assert unscrubbed_cursors == []


def test_time_budget_still_refuses_a_cursor_open_when_it_ends() -> None:
    ticks = iter(float(second) for second in range(0, 1000))
    port = OpenCursorRead()
    with pytest.raises(LedgerUnreadError, match="time budget ended before page 30"):
        read_window_sources(
            _one_read_settings(ledger_time_budget_seconds=30),
            now=NOW,
            argv=[],
            source=port,
            monotonic=lambda: next(ticks),
        )
    assert len(port.requests) == 29


def test_time_budget_still_refuses_the_tick_with_exit_2(tmp_path: Path) -> None:
    appender = InMemoryBusLedgerAppender()
    handler = HandlerFrictionRollupTick(
        appender=appender,
        settings=_one_read_settings(ledger_time_budget_seconds=1),
        source=OpenCursorRead(seconds=0.05),
    )
    result = handler.handle(_request(tmp_path))
    assert (result.exit_code, result.state) == (2, "REFUSED")
    assert "time budget ended before page" in result.error_message
    assert appender.rows == []


def test_page_cap_not_a_stop_inside_the_time_budget() -> None:
    assert "ledger_max_pages" not in ModelFrictionRollupTickSettings.model_fields
    port = OpenCursorRead(pages=1000)
    sources = read_window_sources(
        _one_read_settings(), now=NOW, argv=[], source=port, monotonic=lambda: 0.0
    )
    assert len((sources[0].text or "").splitlines()) == 1000


class RefusedThenDeadRead:
    """Refuses the first ask for its answer bound, then does not answer the smaller ask."""

    def __init__(self) -> None:
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        if len(self.requests) == 1:
            return ModelPointAnswer(
                error="answer would be 200 bytes against the bound of 100 bytes"
            )
        return ModelPointAnswer(error="no answer")


def test_a_page_refused_for_the_answer_bound_keeps_its_page_number() -> None:
    port = RefusedThenDeadRead()
    with pytest.raises(LedgerUnreadError, match="page 1 did not answer"):
        read_window_sources(_one_read_settings(), now=NOW, argv=[], source=port)
    first, second = (request.page_size for request in port.requests)
    assert first is not None
    assert second is not None
    assert second < first
