# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two window reads answered as point queries (OMN-27896).

catchup.sh asked the query node for every row of its window and folded them in awk; pause_check.sh asked for the
window's HOLD and RELEASE rows and for every row naming the repository. Both were window reads, so each waited
8 to 20 s in the window lane behind paged reads of up to a week (measured on the dev bus on 2026-12-19: 1,989
window requests in 30 minutes), while the same rows read straight from the store took about 1.3 s. The query
node now answers both from the store on the point lane:

* ``window-digest`` answers catchup's digest lines (open claims, holds in force, rulings, unanswered messages,
  corrections, friction) from the store's non-STATUS rows of the window, and counts the STATUS rows;
* ``repo-rows`` answers the window's HOLD, REVIEW_HOLD and RELEASE rows and the rows naming the repository,
  oldest first, each once.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_lanes import (
    command_topic_for_request,
    load_query_lanes,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
SINCE = NOW - timedelta(hours=12)
CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)


def _row(minutes: int, kind: str, cells: str) -> ModelWorkLedgerRowRecord:
    stamp = (SINCE + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = f"{stamp} | {kind} | {cells}"
    return ModelWorkLedgerRowRecord(
        row_id=f"r{minutes:05d}",
        row_ts=SINCE + timedelta(minutes=minutes),
        row_type=kind,
        text=text,
        raw_row=text,
        source="onex-ledger",
        projected_at=NOW,
    )


ROWS = (
    _row(-30, "CLAIM", "lane=before-window | ticket=OMN-1"),
    _row(1, "CLAIM", "lane=lane-a | ticket=OMN-2"),
    _row(2, "CLAIM", "lane=lane-b | ticket=OMN-3"),
    _row(3, "STATUS", "lane=lane-a | repo=omnimarket | progress"),
    _row(4, "TERMINAL", "lane=lane-b | outcome=done"),
    _row(5, "HOLD", "id=h1 | repo=omnimarket | hold the repo"),
    _row(6, "HOLD", "id=h2 | pr=omnimarket#7 | hold one pr"),
    _row(7, "RELEASE", "re=h2 | released"),
    _row(8, "HOLD", "no id here"),
    _row(9, "RULING", "ticket=OMN-9 | a ruling"),
    _row(10, "MSG", "id=m1 | from=lane-a | to=lane-b | asked"),
    _row(11, "MSG", "id=m2 | from=lane-b | to=lane-a | answered"),
    _row(12, "ACK", "re=m2 | from=lane-a"),
    _row(13, "CORRECTION", "lane=lane-a | fixed"),
    _row(14, "FRICTION", "lane=lane-a | cost=~5 lane-minutes"),
    _row(15, "STATUS", "lane=lane-c | names OmniMarket in mixed case"),
    _row(16, "STATUS", "lane=lane-c | repo=omnibase_core | another repo"),
    _row(17, "REVIEW_HOLD", "id=rh1 | pr=omnibase_core#3"),
)


class StoreReader:
    """The store's narrowed reads, as the SQL statements keep rows, recording what was asked."""

    def __init__(self, records: tuple[ModelWorkLedgerRowRecord, ...]) -> None:
        self.records = records
        self.calls: list[tuple[str, tuple[str, ...], str | None]] = []

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.calls.append(("rows", (), None))
        return tuple(
            r
            for r in self.records
            if (since is None or r.row_ts >= since) and r.row_ts <= until
        )

    def read_rows_matching(
        self,
        *,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: str | None,
        term: str | None = None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        self.calls.append(("rows-matching", kinds, term))
        return tuple(
            r
            for r in self.records
            if (since is None or r.row_ts >= since)
            and r.row_ts <= until
            and (not kinds or r.row_type in kinds)
            and (not contains or contains in r.raw_row)
            and (not term or term.casefold() in r.raw_row.casefold())
        )

    def count_rows_up_to(
        self,
        *,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None,
        stop: int,
    ) -> int:
        self.calls.append(("count", kinds, term))
        found = self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=None, term=term
        )
        return min(stop, len(found))

    def read_newest_rows_matching(
        self,
        *,
        since: datetime | None,
        until: datetime,
        limit: int,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None = None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        found = self.read_rows_matching(
            since=since, until=until, kinds=kinds, contains=None, term=term
        )
        return found[-limit:]

    def read_parity_receipts(
        self, *, since: datetime, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()

    def freshness(self, *, until: datetime) -> tuple[datetime | None, datetime | None]:
        return max(r.row_ts for r in self.records), NOW


def _ask(reader: StoreReader, **fields: object) -> list[str]:
    request = ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": uuid4(), "now": NOW, "since": SINCE, **fields}
    )
    result = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW).handle(request)
    assert result.error is None, result.error
    assert result.next_cursor is None
    assert result.freshness is not None
    # the point lane's facts, which the dev-lane client requires of a point answer
    assert result.watermark == NOW
    assert result.page_size == fields.get("page_size", 500)
    return list(result.lines)


def test_both_kinds_go_to_the_point_lane() -> None:
    lanes = load_query_lanes(CONTRACT)
    for kind, extra in (
        (EnumWorkLedgerQueryKind.WINDOW_DIGEST, {}),
        (EnumWorkLedgerQueryKind.REPO_ROWS, {"repo": "omnimarket"}),
    ):
        request = ModelWorkLedgerQueryRequest.model_validate(
            {"correlation_id": uuid4(), "query": kind, "since": SINCE, **extra}
        )
        assert command_topic_for_request(request, lanes) == lanes.point_topic


def test_repo_rows_are_the_pause_rows_and_the_rows_naming_the_repo_once_each() -> None:
    reader = StoreReader(ROWS)
    lines = _ask(
        reader,
        query=EnumWorkLedgerQueryKind.REPO_ROWS,
        repo="omnimarket",
        page_size=1000,
        lines_only=True,
    )
    assert lines == [
        ROWS[3].text,
        ROWS[5].text,
        ROWS[6].text,
        ROWS[7].text,
        ROWS[8].text,
        ROWS[15].text,
        ROWS[17].text,
    ]
    # two narrowed store reads, never the whole window
    assert ("rows", (), None) not in reader.calls
    assert ("rows-matching", ("HOLD", "REVIEW_HOLD", "RELEASE"), None) in reader.calls
    assert ("rows-matching", (), "omnimarket") in reader.calls


def test_repo_rows_needs_a_repo() -> None:
    with pytest.raises(ValueError, match="a repo-rows read names its repo"):
        ModelWorkLedgerQueryRequest.model_validate(
            {
                "correlation_id": uuid4(),
                "query": EnumWorkLedgerQueryKind.REPO_ROWS,
                "since": SINCE,
            }
        )


def test_both_kinds_need_a_start() -> None:
    for kind in (
        EnumWorkLedgerQueryKind.WINDOW_DIGEST,
        EnumWorkLedgerQueryKind.REPO_ROWS,
    ):
        with pytest.raises(ValueError, match="names its since"):
            ModelWorkLedgerQueryRequest.model_validate(
                {"correlation_id": uuid4(), "query": kind, "repo": "omnimarket"}
            )


def test_window_digest_answers_catchups_sections_from_the_non_status_rows() -> None:
    reader = StoreReader(ROWS)
    lines = _ask(reader, query=EnumWorkLedgerQueryKind.WINDOW_DIGEST, limit=6)
    assert ("rows", (), None) not in reader.calls
    assert lines[0].startswith("Window: 2026-12-18T14:00:00Z -> 2026-12-19T02:00:00Z")
    assert lines[1] == "  " + ROWS[1].text
    text = "\n".join(lines)
    # lane-b's CLAIM is closed by its TERMINAL; lane-a's is open; the row before the window is not read
    assert (
        "1. Open CLAIMs in the window (no later TERMINAL or CLOSEOUT for the lane): 1"
        in text
    )
    assert f"  {ROWS[1].text[:20]}: lane-a" in text
    assert "before-window" not in text
    # h1 is in force; h2 is released; the HOLD with no id is legacy
    assert "2. HOLD rows in force (no RELEASE re=<id>): 1" in text
    assert "id=h1" in text
    assert "id=h2" not in text
    assert (
        "   Legacy HOLD/HELD rows with no id= (PR verdicts, awareness only): 1" in text
    )
    assert "3. RULING and OPERATOR-CONSENT rows: 1" in text
    # m2 has its ACK, m1 does not
    assert "4. Unanswered MSG rows (no ACK re=<id>): 1" in text
    assert "id=m1" in text
    assert "id=m2" not in text
    assert "5. CORRECTION rows: 1   (STATUS rows in the window: 3, not listed)" in text
    assert "6. FRICTION rows: 1" in text


def test_window_digest_caps_each_section_and_counts_the_rest() -> None:
    many = tuple(
        _row(20 + i, "FRICTION", f"lane=lane-{i} | cost=~1 lane-minutes")
        for i in range(9)
    )
    lines = _ask(
        StoreReader(ROWS + many), query=EnumWorkLedgerQueryKind.WINDOW_DIGEST, limit=3
    )
    at = lines.index("6. FRICTION rows: 10")
    assert lines[at + 1] == (
        "  ... 7 older rows in this section not shown (narrow the window, or read them)"
    )
    assert lines[at + 2 :] == ["  " + r.text for r in many[-3:]]


def test_window_digest_of_an_empty_window_says_so() -> None:
    lines = _ask(StoreReader(ROWS[:1]), query=EnumWorkLedgerQueryKind.WINDOW_DIGEST)
    assert lines == [
        "Window: 2026-12-18T14:00:00Z -> 2026-12-19T02:00:00Z: no ledger row is stamped "
        "at or after T0. Widen the window, or say so and stop."
    ]


def test_a_window_over_the_point_bound_is_refused_not_read() -> None:
    reader = StoreReader(ROWS)
    request = ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "now": NOW,
            "since": NOW - timedelta(hours=73),
            "query": EnumWorkLedgerQueryKind.WINDOW_DIGEST,
        }
    )
    result = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW).handle(request)
    assert result.error is not None
    assert "72 hours" in result.error
    assert reader.calls == []


def _named(count: int, width: int = 0) -> tuple[ModelWorkLedgerRowRecord, ...]:
    """``count`` STATUS rows naming omnimarket, one a minute from the window start, ``width`` bytes wide."""
    pad = "x" * width
    return tuple(
        _row(30 + i, "STATUS", f"lane=lane-{i} | repo=omnimarket | {pad}")
        for i in range(count)
    )


def _page(
    reader: StoreReader,
    *,
    page_size: int,
    cursor: str | None = None,
    now: datetime = NOW,
) -> ModelWorkLedgerQueryResult:
    request = ModelWorkLedgerQueryRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "now": now,
            "since": SINCE,
            "query": EnumWorkLedgerQueryKind.REPO_ROWS,
            "repo": "omnimarket",
            "page_size": page_size,
            "lines_only": True,
            **({"cursor": cursor} if cursor else {}),
        }
    )
    return HandlerWorkLedgerQuery(reader=reader, now=lambda: now).handle(request)


def test_repo_rows_pages_by_the_rows_keyset_and_every_row_is_answered_once() -> None:
    extra = _named(25)
    reader = StoreReader(ROWS + extra)
    expected = [
        r.text
        for r in sorted(
            {
                r.row_id: r
                for r in ROWS + extra
                if r.row_type in ("HOLD", "REVIEW_HOLD", "RELEASE")
                or "omnimarket" in r.text.casefold()
            }.values(),
            key=lambda r: (r.row_ts, r.row_id),
        )
    ]
    lines: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        result = _page(reader, page_size=10, cursor=cursor)
        assert result.error is None, result.error
        assert result.status == "ok"
        assert result.page_size == 10
        assert len(result.lines) <= 10
        assert result.matched == len(result.lines)
        lines.extend(result.lines)
        pages += 1
        cursor = result.next_cursor
        if cursor is None:
            break
    assert lines == expected
    assert pages == -(-len(expected) // 10)


def test_repo_rows_pages_read_to_the_window_end_the_first_page_named() -> None:
    reader = StoreReader(ROWS + _named(25))
    first = _page(reader, page_size=10)
    assert first.next_cursor is not None
    late = _row(600, "HOLD", "id=late | repo=omnimarket | placed after the first page")
    later = NOW + timedelta(minutes=30)
    second = _page(
        StoreReader(ROWS + _named(25) + (late,)),
        page_size=10,
        cursor=first.next_cursor,
        now=later,
    )
    assert second.window_until == NOW
    assert all("id=late" not in line for line in second.lines)


def test_a_repo_rows_window_over_the_answer_bound_is_answered_in_pages_under_it() -> (
    None
):
    reader = StoreReader(ROWS + _named(600, width=2000))
    whole = _page(reader, page_size=1000)
    # the unpaged shape: the answer passes the contract's bound, so the node refuses it
    assert whole.status == "refused"
    cursor: str | None = None
    answered = 0
    while True:
        page = _page(reader, page_size=100, cursor=cursor)
        assert page.status == "ok", page.error
        answered += len(page.lines)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert answered > 600


def test_repo_rows_refuses_a_cursor_of_another_query() -> None:
    reader = StoreReader(ROWS)
    result = _page(reader, page_size=10, cursor="not-a-cursor")
    assert result.status == "error"
    assert result.error is not None
    assert "cursor" in result.error


def test_window_digest_is_still_one_answer_without_a_cursor() -> None:
    with pytest.raises(ValueError, match="window-digest read is one answer"):
        ModelWorkLedgerQueryRequest.model_validate(
            {
                "correlation_id": uuid4(),
                "query": EnumWorkLedgerQueryKind.WINDOW_DIGEST,
                "since": SINCE,
                "cursor": "abc",
            }
        )


DAY = 24 * 60


def _held(days: int, kind: str, cells: str) -> ModelWorkLedgerRowRecord:
    """A row stamped ``days`` days before the window starts."""
    return _row(-days * DAY, kind, cells)


def _repo_lines(records: tuple[ModelWorkLedgerRowRecord, ...]) -> list[str]:
    return _ask(
        StoreReader(ROWS + records),
        query=EnumWorkLedgerQueryKind.REPO_ROWS,
        repo="omnimarket",
    )


def test_repo_rows_hold_older_than_the_window_with_no_release_is_returned() -> None:
    hold = _held(3, "HOLD", "id=2026-12-15T14:00:00Z-a | pr=other#1 | until=open")
    review = _held(
        4, "REVIEW_HOLD", "id=2026-12-14T14:00:00Z-b | pr=omnimarket#9 | wait"
    )
    timed = _held(
        5,
        "HOLD",
        "id=2026-12-13T14:00:00Z-c | repo=other | until=2026-12-21T00:00:00Z",
    )
    lines = _repo_lines((hold, review, timed))
    assert lines[:3] == [timed.text, review.text, hold.text]
    # the window's own rows are answered as before
    assert lines[3:] == _repo_lines(())


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(
            (
                _held(3, "HOLD", "id=2026-12-15T14:00:00Z-r | repo=omnimarket"),
                _held(2, "RELEASE", "re=2026-12-15T14:00:00Z-r | done"),
            ),
            id="released",
        ),
        pytest.param(
            (
                _held(
                    3,
                    "HOLD",
                    "id=2026-12-15T14:00:00Z-e | repo=omnimarket | "
                    "until=2026-12-18T00:00:00Z",
                ),
            ),
            id="expired",
        ),
        pytest.param(
            (
                _held(
                    3,
                    "HOLD",
                    "id=2026-12-15T14:00:00Z-s | surface=slot | "
                    "until=2026-12-18T00:00:00Z",
                ),
            ),
            id="expired-surface-lease",
        ),
        pytest.param(
            (_held(20, "HOLD", "id=2026-11-28T14:00:00Z-o | repo=omnimarket"),),
            id="stale-open-ended",
        ),
        pytest.param(
            (_held(3, "HOLD", "no id on this old hold"),),
            id="legacy-without-id",
        ),
    ],
)
def test_repo_rows_hold_older_than_the_window_and_not_in_force_stays_out(
    rows: tuple[ModelWorkLedgerRowRecord, ...],
) -> None:
    assert _repo_lines(rows) == _repo_lines(())


def test_repo_rows_partly_released_hold_older_than_the_window_keeps_its_release() -> (
    None
):
    hold = _held(3, "HOLD", "id=2026-12-15T14:00:00Z-p | pr=omnimarket#1,omnimarket#2")
    release = _held(
        2, "RELEASE", "re=2026-12-15T14:00:00Z-p | pr=omnimarket#1 | freed one"
    )
    lines = _repo_lines((hold, release))
    assert lines[:2] == [hold.text, release.text]


def test_repo_rows_hold_older_than_the_window_is_paged_once_under_the_cursor() -> None:
    hold = _held(3, "HOLD", "id=2026-12-15T14:00:00Z-a | repo=omnimarket")
    reader = StoreReader((*ROWS, hold))
    first = _page(reader, page_size=3)
    assert first.status == "ok", first.error
    assert first.lines[0] == hold.text
    seen = list(first.lines)
    cursor = first.next_cursor
    while cursor is not None:
        page = _page(reader, page_size=3, cursor=cursor, now=NOW + timedelta(days=30))
        assert page.status == "ok", page.error
        seen.extend(page.lines)
        cursor = page.next_cursor
    assert seen == _repo_lines((hold,))
