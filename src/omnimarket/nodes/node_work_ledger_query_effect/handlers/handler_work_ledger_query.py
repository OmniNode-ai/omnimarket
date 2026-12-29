# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed def-B handler: read the window from the lab database, replay it with
the markdown ledger's read rules, return the typed answer.

A database error is returned as ``error`` with every answer section empty and
no freshness, so a caller can never read a failed read as "no rows".
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, cast

from omnimarket.models.work_ledger_query import (
    DEFAULT_POINT_PAGE_SIZE,
    POINT_QUERY_KINDS,
    WINDOW_POINT_KINDS,
    WINDOW_POINT_MAX_HOURS,
    EnumWorkLedgerParityStatus,
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerFreshness,
    ModelWorkLedgerFullReadRefusal,
    ModelWorkLedgerParity,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowBoundRefusal,
    ModelWorkLedgerRowRecord,
    ModelWorkLedgerStateQuery,
    ModelWorkLedgerStateRefusal,
    ModelWorkLedgerWindowBoundRefusal,
)
from omnimarket.nodes.contract_topics import contract_publish_topics
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_answer_bound import (
    bound_answer,
    load_work_ledger_answer_bound,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_caller_share import (
    caller_of,
    member_caller_share,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_history import (
    history_answer,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_latest_answer import (
    encode_latest_cursor,
    latest_query_for,
    load_latest_default_page_size,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    PostgresWorkLedgerQueryReader,
    ProtocolWorkLedgerAppendedRowReader,
    ProtocolWorkLedgerFilteredRowReader,
    ProtocolWorkLedgerLateRowReader,
    ProtocolWorkLedgerLatestReader,
    ProtocolWorkLedgerNarrowedNewestRowReader,
    ProtocolWorkLedgerNewestRowReader,
    ProtocolWorkLedgerOldestRowReader,
    ProtocolWorkLedgerQueryReader,
    ProtocolWorkLedgerStateReader,
    WorkLedgerReadError,
    WorkLedgerRowBoundError,
    load_reader_concurrency,
    load_work_ledger_query_source,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_read_cache import (
    HeldRead,
    ReadCache,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_bound import (
    bounded_since,
    count_bounded,
    full_read_of_table,
    load_full_read_allowed,
    load_rows_limit,
    load_rows_read_bound,
    load_rows_windows,
    load_shape_log_over_rows,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_page import (
    RowsCursor,
    decode_rows_cursor,
    encode_rows_cursor,
    page_of,
    select_ordered,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_rows_window_cache import (
    RowsWindowCache,
    WindowSnapshot,
    load_rows_window_cache_settings,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_ruling_lookup import (
    ProtocolWorkLedgerRulingReader,
    WorkLedgerMissingStateError,
    is_ruling_lookup,
    lookup_answer,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_ruling_lookup import (
    lookup as ruling_lookup,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_state_answer import (
    decode_cursor,
    encode_cursor,
    hold_lines,
    inbox_answer,
    load_hold_stale_after,
    parse_claims_since,
    partition_stale_holds,
    state_answer,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_window_point import (
    DEFAULT_DIGEST_CAP,
    DIGEST_KINDS,
    PAUSE_KINDS,
    digest_lines,
    pause_rows,
    repo_rows,
)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"


class _WindowRead(NamedTuple):
    """One read of a window from the store, before any page is cut from it."""

    parsed: Sequence[replay.LedgerRow]
    rows_read: int
    newest_row_ts: datetime | None
    newest_projected_at: datetime | None
    parity: ModelWorkLedgerParity
    # The row count the store was asked for when the newest rows answered the read (OMN-27462), else None.
    newest_cut: int | None = None
    # True when the store held no more rows for the narrowing than it returned.
    exhausted: bool = False


_LOG = logging.getLogger(__name__)

# A daily receipt for day D is appended after D ends, so its rows are read
# past the window's end by this much.
_RECEIPT_LAG = timedelta(days=2)
# An unbounded window reports parity for its last days only, and never as exact.
_PARITY_DAYS_CAP = 31


class HandlerWorkLedgerQuery:
    def __init__(
        self,
        *,
        contract_path: Path | None = None,
        now: Callable[[], datetime] | None = None,
        reader: ProtocolWorkLedgerQueryReader | None = None,
        rows_window_cache: RowsWindowCache | None = None,
    ) -> None:
        self._contract_path = contract_path or _CONTRACT_PATH
        self.terminal_event = contract_publish_topics(self._contract_path)[0]
        self._answer_bound = load_work_ledger_answer_bound(self._contract_path)
        self._hold_stale_after = load_hold_stale_after(self._contract_path)
        self._rows_window, self._max_window = load_rows_windows(self._contract_path)
        self._rows_limit = load_rows_limit(self._contract_path)
        self._full_read_allowed = load_full_read_allowed(self._contract_path)
        self._shape_log_over_rows = load_shape_log_over_rows(self._contract_path)
        self._rows_read_bound = load_rows_read_bound(self._contract_path)
        self._latest_page_size = load_latest_default_page_size(self._contract_path)
        cache_settings = load_rows_window_cache_settings(self._contract_path)
        self._held_windows = (
            rows_window_cache
            if rows_window_cache is not None
            else RowsWindowCache(cache_settings)
        )
        self._held_reads = (
            ReadCache(rows_window_cache.settings, rows_window_cache.clock)
            if rows_window_cache is not None
            else ReadCache(cache_settings)
        )
        self._now = now if now is not None else lambda: datetime.now(UTC)
        self._reader = reader if reader is not None else self._postgres_reader()

    def _postgres_reader(self) -> PostgresWorkLedgerQueryReader:
        """The store reader, holding one connection per request the contract lets run at once."""
        declared = load_reader_concurrency(self._contract_path)
        return PostgresWorkLedgerQueryReader(
            load_work_ledger_query_source(self._contract_path),
            max_connections=declared.max_in_flight_records,
            acquire_timeout_s=declared.acquire_timeout_seconds,
        )

    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        """Answer the request, or refuse it when its answer would not fit the bound."""
        if not isinstance(request, ModelWorkLedgerQueryRequest):
            raise TypeError("work ledger query handler requires its contract payload")
        if request.deadline is not None and self._now() >= request.deadline:
            return self._count(request, self._expired(request))
        if request.query in POINT_QUERY_KINDS:
            answer = self._answer_request(request)
        else:
            caller = caller_of(request.sender)
            share = member_caller_share(self._contract_path)
            with share.lease(caller) as granted:
                answer = (
                    self._answer_request(request)
                    if granted
                    else self._over_share(request, caller, share.max_reads_in_flight)
                )
        return self._count(request, bound_answer(request, answer, self._answer_bound))

    def _over_share(
        self, request: ModelWorkLedgerQueryRequest, caller: str, share: int
    ) -> ModelWorkLedgerQueryResult:
        """A typed error, never an empty answer: the caller already holds its share (OMN-24239)."""
        return ModelWorkLedgerQueryResult(
            correlation_id=request.correlation_id,
            query=request.query,
            window_since=request.since,
            window_until=request.until or self._now(),
            status="error",
            error=(
                f"caller_share_exceeded: caller {caller} already has "
                f"{share} reads in flight, its share; "
                "ask again when one has answered"
            ),
        )

    @staticmethod
    def _count(
        request: ModelWorkLedgerQueryRequest, result: ModelWorkLedgerQueryResult
    ) -> ModelWorkLedgerQueryResult:
        """One log line per request, so requests per interval by kind and sender are countable from the
        member's own log (OMN-27896, OMN-27953). It names the kind, the status, who asked (the sender
        the shared client stamps, a bounded token), the request's scope and which other filters it
        carries, never a filter's value, so senders that ask for different shapes are told apart."""
        scope = (
            "lane"
            if request.lane is not None
            else "lanes"
            if request.lanes
            else "ticket"
            if request.ticket is not None
            else "pr"
            if request.pr is not None
            else "none"
        )
        filters = ",".join(
            name
            for name, carried in (
                ("kinds", bool(request.kinds)),
                ("term", request.term is not None),
                ("repo", request.repo is not None),
                ("since", request.since is not None),
                ("until", request.until is not None),
            )
            if carried
        )
        # The asked window's length, never its stamps: the replay gate rebuilds a read of the same
        # length against a proposed runtime (OMN-28116). With no zone on either end there is no length to print.
        window = (
            "none"
            if request.since is None
            or request.since.tzinfo is None
            or result.window_until.tzinfo is None
            else str(max(0, int((result.window_until - request.since).total_seconds())))
        )
        _LOG.info(
            "ledger-query request kind=%s status=%s sender=%s scope=%s filters=%s full=%s paged=%s window_s=%s",
            request.query.value,
            result.status,
            request.sender or "none",
            scope,
            filters or "none",
            request.full,
            request.page_size is not None or request.cursor is not None,
            window,
        )
        return result

    def _expired(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        """The caller's deadline passed before the request was read: no store is touched (OMN-26609).

        A typed error answer, never an empty one, so a late reader that still holds the correlation
        id cannot mistake it for "no rows". It is cheap: the work a stale request costs is the
        answer's publish only.
        """
        now = self._now()
        assert request.deadline is not None
        late = int((now - request.deadline).total_seconds())
        return ModelWorkLedgerQueryResult(
            correlation_id=request.correlation_id,
            query=request.query,
            window_since=request.since,
            window_until=now,
            status="error",
            error=(
                f"deadline_expired: the caller's deadline {request.deadline.isoformat()} "
                f"passed {late}s before the request was read; it was not worked"
            ),
        )

    def _answer_request(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        now = request.now or self._now()
        page_request = (
            request.query is EnumWorkLedgerQueryKind.ROWS
            and request.page_size is not None
        )
        after: RowsCursor | None = None
        cursor_error: WorkLedgerReadError | None = None
        if (
            page_request or request.query is EnumWorkLedgerQueryKind.REPO_ROWS
        ) and request.cursor:
            try:
                after = decode_rows_cursor(request.cursor)
            except WorkLedgerReadError as exc:
                cursor_error = exc
        # A later page reads to the window end its cursor names, so the window does not move with
        # the clock between pages and the held copy of it can be found (OMN-24031).
        until = request.until or (after.until if after else None) or now
        bounded_start = bounded_since(request, until, self._rows_window)
        effective_since = bounded_start if bounded_start is not None else request.since
        base = ModelWorkLedgerQueryResult(
            correlation_id=request.correlation_id,
            query=request.query,
            window_since=effective_since,
            window_until=until,
            bounded=bounded_start is not None,
            bounded_window_days=(
                self._rows_window.days if bounded_start is not None else None
            ),
        )
        if full_read_of_table(request) and not self._full_read_allowed:
            return self._refuse_full_read(base)
        if request.history is not None:
            try:
                assert request.history is not None
                records = self._reader.read_history(
                    ledger_id=request.history.ledger_id,
                    first_seq=request.history.first_seq,
                    last_seq=request.history.last_seq,
                    until=until,
                )
                return base.model_copy(update=history_answer(request, records))
            except WorkLedgerReadError as exc:
                return self._fail(base, str(exc))
            except Exception as exc:
                return self._fail(
                    base, f"{type(exc).__name__}: history acquisition failed"
                )
        if request.query is EnumWorkLedgerQueryKind.LATEST_STATE:
            return self._latest_query(request, base)
        if request.query is EnumWorkLedgerQueryKind.LATE_ROWS:
            return self._late_rows(request, base, until)
        if request.query in WINDOW_POINT_KINDS:
            if cursor_error is not None:
                return self._fail(base, str(cursor_error), page_size=request.page_size)
            return self._window_point(request, base, until, effective_since, after)
        if request.query is EnumWorkLedgerQueryKind.OPEN_RULINGS and is_ruling_lookup(
            request
        ):
            return self._ruling_lookup(request, base)
        if request.query in POINT_QUERY_KINDS:
            if isinstance(self._reader, ProtocolWorkLedgerStateReader):
                return self._point_query(request, base, now)
            if request.query is EnumWorkLedgerQueryKind.OPEN_RULINGS:
                return self._fail(
                    base, "open-rulings needs a reader backed by work_ledger_state"
                )
        if cursor_error is not None:
            return self._fail(base, str(cursor_error), page_size=request.page_size)
        if request.query not in POINT_QUERY_KINDS and (
            effective_since is None or until - effective_since > self._max_window
        ):
            return self._refuse_over_window(base, until, effective_since)
        key = self._held_key(request, until, effective_since) if page_request else None
        held = (
            self._held_windows.get(key)
            if key is not None and after is not None
            else None
        )
        try:
            read = (
                None
                if held is not None
                else self._read_window(request, until, effective_since)
            )
        except WorkLedgerRowBoundError as exc:
            return self._refuse_over_bound(base, exc)
        except Exception as exc:  # the reader already redacts connection details
            with contextlib.suppress(Exception):
                close = getattr(self._reader, "close", None)
                if close is not None:
                    close()
            return self._fail(base, self._message(exc))
        freshness: _WindowRead | WindowSnapshot
        if page_request:
            assert request.page_size is not None
            window = held
            if window is None:
                assert read is not None
                try:
                    window = WindowSnapshot(
                        ordered=select_ordered(
                            read.parsed,
                            lanes=request.lanes
                            or ((request.lane,) if request.lane else ()),
                            kinds=request.kinds,
                            since=effective_since,
                            ticket=request.ticket,
                            pr=request.pr,
                            row_ref=request.row_ref,
                            term=request.term,
                        ),
                        rows_read=read.rows_read,
                        newest_row_ts=read.newest_row_ts,
                        newest_projected_at=read.newest_projected_at,
                        parity=read.parity,
                    )
                except WorkLedgerReadError as exc:
                    return self._fail(base, str(exc), page_size=request.page_size)
            total, page, more = page_of(
                window.ordered, page_size=request.page_size, after=after
            )
            if held is None and key is not None and more:
                self._held_windows.put(key, window, caller_of(request.sender))
            answer = {
                "matched": total,
                "rows": () if request.lines_only else tuple(page),
                "lines": tuple(r.text for r in page),
                "page_size": request.page_size,
                "next_cursor": encode_rows_cursor(page[-1], until)
                if more and page
                else None,
            }
            freshness = window
        else:
            assert read is not None
            capped = count_bounded(request)
            asked = (
                request.model_copy(update={"limit": self._rows_limit})
                if capped
                else request
            )
            answer = self._answer(asked, read.parsed, now, self._hold_stale_after)
            if capped:
                answer["bounded_rows_limit"] = self._rows_limit
                answer["truncated"] = int(str(answer["matched"])) > self._rows_limit
            freshness = read
            if read.newest_cut is not None:
                # matched counts the newest rows read, not the window: say so (OMN-27234)
                answer["bounded_rows_limit"] = read.newest_cut
                answer["truncated"] = (
                    int(str(answer["matched"])) >= read.newest_cut or not read.exhausted
                )
        return base.model_copy(
            update={
                **answer,
                "freshness": ModelWorkLedgerFreshness(
                    newest_row_ts=freshness.newest_row_ts,
                    newest_projected_at=freshness.newest_projected_at,
                    rows_read=freshness.rows_read,
                ),
                "parity": freshness.parity,
            }
        )

    def _refuse_full_read(
        self, base: ModelWorkLedgerQueryResult
    ) -> ModelWorkLedgerQueryResult:
        """The typed refusal of a whole-table ``full`` read, naming the bound a bounded read takes."""
        days = self._rows_window.days
        return base.model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerFullReadRefusal(
                    window_days=days,
                    rows_limit=self._rows_limit,
                    suggestion=(
                        "a full rows read of the whole table is not allowed by the node's contract "
                        f"(work_ledger_query.rows_full_read_allowed); ask without full to read the last "
                        f"{days} days capped to the newest {self._rows_limit} rows, or name since and "
                        "page_size to read a range a page at a time"
                    ),
                ),
            }
        )

    def _refuse_over_window(
        self,
        base: ModelWorkLedgerQueryResult,
        until: datetime,
        since: datetime | None,
    ) -> ModelWorkLedgerQueryResult:
        """The typed refusal of a window over the declared maximum: no row is read, none is cut (OMN-26609)."""
        most = self._max_window.days
        asked = None if since is None else -((since - until) // timedelta(days=1))
        named = (
            "a read with no since is a read of the whole record"
            if asked is None
            else f"the window asked is {asked} days"
        )
        return base.model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerWindowBoundRefusal(
                    max_window_days=most,
                    asked_window_days=asked,
                    suggestion=(
                        f"{named}; one read covers at most {most} days, so it was not read; "
                        "name a since and an until no further apart than that. "
                        "Repeating this request refuses again."
                    ),
                ),
            }
        )

    def _held_key(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        since: datetime | None,
    ) -> tuple[object, ...]:
        """What makes two page requests one window: everything that decides the rows read and the
        selection cut from them, and nothing that decides the page (cursor, page_size, lines_only)."""
        return (
            since,
            until,
            request.lane,
            tuple(request.lanes),
            tuple(request.kinds),
            request.ticket,
            request.pr,
            request.row_ref,
            request.term,
            request.principal,
        )

    def _read_window(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        effective_since: datetime | None,
    ) -> _WindowRead:
        """One read of the window: rows, freshness and the window's parity.

        The store's watermark is read first, every query. While it is unchanged, the parsed window
        is the one held from an earlier read, cut to the asked bounds (OMN-26152); a changed
        watermark reads and parses again. The parity receipts are read every time.
        """
        newest_limit = self._newest_limit(request, effective_since)
        if newest_limit is not None:
            return self._read_newest(request, until, effective_since, newest_limit)
        newest_ts, newest_projected = self._reader.freshness(until=until)
        key = self._read_key(request)
        held = self._held_reads.get(key)
        records: tuple[ModelWorkLedgerRowRecord, ...] | None = None
        mark_ts, mark_projected = newest_ts, newest_projected
        if held is not None and until < held.until:
            # an older until is cut from the hold: the watermark is read where the hold ends
            mark_ts, mark_projected = self._reader.freshness(until=held.until)
        if held is not None and held.covers(
            effective_since, until, mark_ts, mark_projected
        ):
            parsed, rows_read = held.cut(effective_since, until)
            oldest_held = held.oldest_ts
            if oldest_held is not None and oldest_held > until:
                oldest_held = until
            path = "held"
        else:
            extended = (
                self._extend_held(request, held, until, newest_ts, newest_projected)
                if held is not None
                and until >= held.until
                and held.since_covers(effective_since)
                # a window that starts at or past the hold's end shares nothing with it: rebuild
                and (effective_since is None or effective_since < held.until)
                else None
            )
            if extended is not None:
                self._held_reads.put(key, extended, caller_of(request.sender))
                parsed, rows_read = extended.cut(effective_since)
                oldest_held = extended.oldest_ts
                path = "extended"
            else:
                path = "rebuilt"
                self._check_row_bound(request, until, effective_since)
                records = self._read_rows(request, until, effective_since)
                parsed = replay.parse_rows(records)
                if request.principal is not None:
                    parsed = [
                        r for r in parsed if r.token("principal") == request.principal
                    ]
                rows_read = len(records)
                oldest_held = min((r.row_ts for r in records), default=None)
                fresh = HeldRead.build(
                    since=effective_since,
                    until=until,
                    parsed=parsed,
                    record_ts=[r.row_ts for r in records],
                    newest_row_ts=newest_ts,
                    newest_projected_at=newest_projected,
                    records=records,
                )
                if fresh is not None and records:
                    self._held_reads.put(key, fresh, caller_of(request.sender))
        _LOG.info(
            "work ledger window read path=%s rows=%d query=%s",
            path,
            rows_read,
            request.query.value,
        )
        if rows_read > self._shape_log_over_rows:
            _LOG.warning(
                "work ledger window read request shape rows=%d query=%s since=%s full=%s limit=%s "
                "lane=%s lanes=%s page_size=%s",
                rows_read,
                request.query.value,
                request.since,
                request.full,
                request.limit,
                request.lane,
                request.lanes,
                request.page_size,
            )
        return self._with_parity(
            request,
            until,
            effective_since,
            oldest_held,
            parsed,
            rows_read,
            newest_ts,
            newest_projected,
        )

    def _newest_limit(
        self, request: ModelWorkLedgerQueryRequest, effective_since: datetime | None
    ) -> int | None:
        """The row count a rows read is answered from the store's newest rows with, else None (OMN-27234, OMN-27462).

        A rows read that is cut to a limit (named, or the default count cap) reads only that many of
        the newest rows. A read narrowed by lane, kinds, ticket, pr, ASCII term or principal asks the
        store for the newest rows that match, so the window is never parsed whole. A page, history,
        row_ref or full read, and a read the store cannot narrow, take the whole-window path.
        """
        if (
            request.query is not EnumWorkLedgerQueryKind.ROWS
            or request.page_size is not None
            or request.history is not None
            or request.row_ref is not None
            or request.lanes
            or (request.term is not None and not request.term.isascii())
        ):
            return None
        if request.limit is not None:
            cut = request.limit
        elif count_bounded(request):
            cut = self._rows_limit
        else:
            return None
        if self._narrowed(request):
            if effective_since is not None and isinstance(
                self._reader, ProtocolWorkLedgerNarrowedNewestRowReader
            ):
                return cut
            return None
        if isinstance(self._reader, ProtocolWorkLedgerNewestRowReader):
            return cut
        return None

    @staticmethod
    def _narrowed(request: ModelWorkLedgerQueryRequest) -> bool:
        return bool(
            request.kinds
            or request.lane
            or request.ticket is not None
            or request.pr is not None
            or request.term is not None
            or request.principal is not None
        )

    @staticmethod
    def _store_contains(request: ModelWorkLedgerQueryRequest) -> tuple[str, ...]:
        """Strings every kept row's text holds: a superset test the store runs, the handler keeps the exact one."""
        return tuple(
            text
            for text in (
                request.lane,
                request.ticket,
                request.pr,
                f"principal={request.principal}" if request.principal else None,
            )
            if text
        )

    def _exact(
        self,
        request: ModelWorkLedgerQueryRequest,
        records: tuple[ModelWorkLedgerRowRecord, ...],
    ) -> list[replay.LedgerRow]:
        """The rows of a newest read the request keeps, as the answer keeps them."""
        parsed = replay.parse_rows(records)
        if request.principal is not None:
            parsed = [r for r in parsed if r.token("principal") == request.principal]
        return replay.select_rows(
            parsed,
            lane=request.lane,
            pr=request.pr,
            ticket=request.ticket,
            kinds=request.kinds,
            term=request.term,
        )

    def _read_newest(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        effective_since: datetime | None,
        limit: int,
    ) -> _WindowRead:
        """The newest ``limit`` rows the request keeps: the store narrows and cuts them, nothing else is read.

        The store narrowing is a superset of the exact filters, so a narrowed read that keeps fewer
        than ``limit`` of the rows it got asks again for four times as many, never past the row bound.
        """
        newest_ts, newest_projected = self._reader.freshness(until=until)
        reader = self._reader
        fetch = limit
        if self._narrowed(request):
            assert isinstance(reader, ProtocolWorkLedgerNarrowedNewestRowReader)
            kinds = tuple(k.upper() for k in request.kinds)
            contains = self._store_contains(request)
            term = request.term if request.term else None
            while True:
                records = reader.read_newest_rows_matching(
                    since=effective_since,
                    until=until,
                    limit=fetch,
                    kinds=kinds,
                    contains=contains,
                    term=term,
                )
                if (
                    len(records) < fetch
                    or fetch >= self._rows_read_bound
                    or len(self._exact(request, records)) >= limit
                ):
                    break
                fetch = min(fetch * 4, self._rows_read_bound)
            path = "newest-narrowed"
        else:
            assert isinstance(reader, ProtocolWorkLedgerNewestRowReader)
            records = reader.read_newest_rows(
                since=effective_since, until=until, limit=limit
            )
            path = "newest"
        _LOG.info(
            "work ledger window read path=%s rows=%d query=%s",
            path,
            len(records),
            request.query.value,
        )
        parsed = replay.parse_rows(records)
        if request.principal is not None:
            parsed = [r for r in parsed if r.token("principal") == request.principal]
        read = self._with_parity(
            request,
            until,
            effective_since,
            min((r.row_ts for r in records), default=None),
            parsed,
            len(records),
            newest_ts,
            newest_projected,
        )
        return read._replace(newest_cut=limit, exhausted=len(records) < fetch)

    def _check_row_bound(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        since: datetime | None,
    ) -> None:
        """Refuse a whole-window rows read whose store count is over the row bound (OMN-27462).

        The store counts at most one row past the bound, so the check itself is bounded. A reader that
        cannot count is not checked, and every other query kind reads its window as before.
        """
        reader = self._reader
        if request.query is not EnumWorkLedgerQueryKind.ROWS or not isinstance(
            reader, ProtocolWorkLedgerNarrowedNewestRowReader
        ):
            return
        kinds, contains, term = self._narrowing(request, since)
        count = reader.count_rows_up_to(
            since=since,
            until=until,
            kinds=kinds,
            contains=contains,
            term=term,
            stop=self._rows_read_bound + 1,
        )
        if count > self._rows_read_bound:
            raise WorkLedgerRowBoundError(bound=self._rows_read_bound, store_rows=count)

    @staticmethod
    def _refuse_over_bound(
        base: ModelWorkLedgerQueryResult, exc: WorkLedgerRowBoundError
    ) -> ModelWorkLedgerQueryResult:
        """The typed refusal of a rows read the store holds more than the row bound of."""
        return base.model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerRowBoundRefusal(
                    bound_rows=exc.bound,
                    store_rows=exc.store_rows,
                    suggestion=(
                        f"the read would take over {exc.bound} rows from the store, so it was not read; "
                        "ask with a limit (the newest rows are answered), or narrow with lane, kinds, "
                        "ticket, pr, since or until. Repeating this request refuses again."
                    ),
                ),
            }
        )

    def _with_parity(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        effective_since: datetime | None,
        oldest_held: datetime | None,
        parsed: Sequence[replay.LedgerRow],
        rows_read: int,
        newest_ts: datetime | None,
        newest_projected: datetime | None,
    ) -> _WindowRead:
        first = effective_since
        if first is None:
            oldest = self._reader
            first = (
                oldest.oldest_row_ts(until=until)
                if isinstance(oldest, ProtocolWorkLedgerOldestRowReader)
                and self._narrowed_without_start(request)
                else (oldest_held if oldest_held is not None else until)
            )
        first = first or until
        days = replay.utc_days(first, until)
        capped = len(days) > _PARITY_DAYS_CAP
        days = days[-_PARITY_DAYS_CAP:]
        receipts = self._reader.read_parity_receipts(
            since=datetime.fromisoformat(days[0]).replace(tzinfo=UTC),
            until=until + _RECEIPT_LAG,
        )
        parity = replay.window_parity(days, replay.parse_rows(receipts))
        if capped and parity.status is EnumWorkLedgerParityStatus.EXACT:
            parity = ModelWorkLedgerParity(
                status=EnumWorkLedgerParityStatus.UNMEASURED, days=parity.days
            )
        return _WindowRead(parsed, rows_read, newest_ts, newest_projected, parity)

    def _extend_held(
        self,
        request: ModelWorkLedgerQueryRequest,
        held: HeldRead,
        until: datetime,
        newest_ts: datetime | None,
        newest_projected: datetime | None,
    ) -> HeldRead | None:
        """The held read plus the rows it lacks up to ``until``, or None for a full read.

        About 30 lanes append continuously, so the watermark moves between nearly every two
        queries; reading and parsing the whole window each time held the runtime's GIL (OMN-26152).

        A hold lacks two sets of rows: those projected since it was built, and, for a later
        ``until``, every row stamped after its end, however early the store projected it
        (OMN-28005: a backfill projects old rows after newer ones).
        """
        reader = self._reader
        if held.newest_projected_at is None or not isinstance(
            reader, ProtocolWorkLedgerAppendedRowReader
        ):
            return None
        kinds, contains, term = self._narrowing(request, held.since)
        records = reader.read_rows_projected_since(
            after=held.newest_projected_at,
            since=held.since,
            until=until,
            kinds=kinds,
            contains=contains,
            term=term,
        )
        if until > held.until:
            self._check_row_bound(request, until, held.until)
            past_end = self._read_rows(request, until, held.until)
            records = tuple({r.row_id: r for r in (*records, *past_end)}.values())
        parsed = replay.parse_rows(
            r for r in records if r.row_id not in held.record_ids
        )
        if request.principal is not None:
            parsed = [r for r in parsed if r.token("principal") == request.principal]
        return held.extend(
            until=until,
            records=records,
            parsed=parsed,
            newest_row_ts=newest_ts,
            newest_projected_at=newest_projected,
        )

    def _read_key(self, request: ModelWorkLedgerQueryRequest) -> tuple[object, ...]:
        """What makes two whole-window reads one held read: everything that decides which rows the
        store returns or which of them are kept, and not the window's bounds, which a hold is cut to.
        Whether a start was asked is part of the key (a start changes what the store narrows), but
        its value is not: a poller whose since moves with the clock must still find its hold.
        A ticket or pull request is part of the key when the store narrows by it, which is a read
        with a start, so two names never share a hold and neither evicts the unfiltered one.
        The term is part of the key only when the store narrows by it, which is a read with no start
        at all (``_narrowing``): a caller that sends a new term on every call, with a start, reads
        the same rows each time and must find its hold (OMN-26152)."""
        narrowed = request.query in {
            EnumWorkLedgerQueryKind.ROWS,
            EnumWorkLedgerQueryKind.RULINGS,
        }
        bounded = bounded_since(request, datetime.min, timedelta(0)) is not None
        started = request.since is not None or bounded
        return (
            request.query if narrowed else None,
            request.since is not None,
            bounded,
            request.lane if narrowed else None,
            tuple(request.kinds) if narrowed else (),
            request.ticket if narrowed and started else None,
            request.pr if narrowed and started else None,
            request.term if narrowed and not started else None,
            request.principal,
        )

    def _read_rows(
        self,
        request: ModelWorkLedgerQueryRequest,
        until: datetime,
        since: datetime | None,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        """The window's rows, narrowed in the store when the read can be (OMN-19609, OMN-23615).

        ``since`` is the effective start: the request's ``since`` or the bounded window's start
        (OMN-23541), so a bounded rows read narrows in the store too. Only the rows and rulings
        answers are narrowed. With a start the store keeps the asked row types, lane, ticket and pull
        request. With no start it keeps row types, lane and term, and the parity window is then
        taken from the ledger's oldest row (``oldest_row_ts``) so it does not depend on the rows read. Every other answer
        reads the window whole. The narrowing is a superset of what select_rows keeps, so the
        answer is the same.
        """
        reader = self._reader
        kinds, contains, term = self._narrowing(request, since)
        if (kinds or contains or term) and isinstance(
            reader, ProtocolWorkLedgerFilteredRowReader
        ):
            return reader.read_rows_matching(
                since=since,
                until=until,
                kinds=kinds,
                contains=contains,
                **({"term": term} if term else {}),
            )
        return reader.read_rows(since=since, until=until)

    def _narrowing(
        self, request: ModelWorkLedgerQueryRequest, since: datetime | None
    ) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
        """What the store narrows a window read by: row types, texts every kept row holds, and term.

        The texts are the lane and, for a read with a start, the ticket and pull request
        (OMN-24239): each is a piece of every row ``select_rows`` keeps, so the store drops only
        rows the handler would drop.
        """
        no_start = self._narrowed_without_start(request)
        if (since is not None or no_start) and request.query in {
            EnumWorkLedgerQueryKind.ROWS,
            EnumWorkLedgerQueryKind.RULINGS,
        }:
            kinds = self._narrow_kinds(request)
            term = request.term if no_start and request.term else None
            named = () if since is None else (request.ticket, request.pr)
            contains = tuple(text for text in (request.lane, *named) if text)
            if kinds or contains or term:
                return tuple(k.upper() for k in kinds), contains, term
        return (), (), None

    @staticmethod
    def _narrow_kinds(request: ModelWorkLedgerQueryRequest) -> tuple[str, ...]:
        return tuple(request.kinds) or (
            tuple(replay.RULING_TYPES)
            if request.query is EnumWorkLedgerQueryKind.RULINGS
            else ()
        )

    def _narrowed_without_start(self, request: ModelWorkLedgerQueryRequest) -> bool:
        """A rows read with no start that names a kind, a lane or an ASCII term is narrowed in the store (OMN-23615).

        The parity window of such a read starts at the ledger's oldest row, which the store names itself
        (``oldest_row_ts``), so the narrowed rows cannot move it; a store that cannot is read whole.
        """
        return (
            request.since is None
            and request.query
            in {EnumWorkLedgerQueryKind.ROWS, EnumWorkLedgerQueryKind.RULINGS}
            and isinstance(self._reader, ProtocolWorkLedgerFilteredRowReader)
            and isinstance(self._reader, ProtocolWorkLedgerOldestRowReader)
            and bool(
                self._narrow_kinds(request)
                or request.lane
                or (request.term and request.term.isascii())
            )
        )

    @staticmethod
    def _message(exc: Exception) -> str:
        if isinstance(exc, WorkLedgerReadError):
            return str(exc)
        return f"{type(exc).__name__}: {exc}"

    @staticmethod
    def _fail(
        base: ModelWorkLedgerQueryResult,
        message: str,
        *,
        page_size: int | None = None,
    ) -> ModelWorkLedgerQueryResult:
        """An error answer: no section is an answer, so none is filled."""
        return base.model_copy(
            update={"error": message, "status": "error", "page_size": page_size}
        )

    def _latest_query(
        self,
        request: ModelWorkLedgerQueryRequest,
        base: ModelWorkLedgerQueryResult,
    ) -> ModelWorkLedgerQueryResult:
        """latest-state (OMN-23606): one keyset page of the newest row per lane or ticket and row type,
        with its size and the table's watermark. A reader with no latest table answers an error, never an empty page."""
        page_size = request.page_size or self._latest_page_size
        reader = self._reader
        if not isinstance(reader, ProtocolWorkLedgerLatestReader):
            return self._fail(
                base,
                "latest-state needs a reader backed by work_ledger_latest",
                page_size=page_size,
            )
        try:
            page = reader.read_latest_page(
                query=latest_query_for(request, limit=page_size)
            )
        except Exception as exc:  # the reader already redacts connection details
            with contextlib.suppress(Exception):
                close = getattr(reader, "close", None)
                if close is not None:
                    close()
            return self._fail(base, self._message(exc), page_size=page_size)
        return base.model_copy(
            update={
                "latest": page.entries,
                "matched": len(page.entries),
                "page_size": page_size,
                "watermark": page.watermark,
                "next_cursor": encode_latest_cursor(page.entries[-1])
                if page.has_more and page.entries
                else None,
            }
        )

    def _late_rows(
        self,
        request: ModelWorkLedgerQueryRequest,
        base: ModelWorkLedgerQueryResult,
        until: datetime,
    ) -> ModelWorkLedgerQueryResult:
        """late-rows (OMN-24400): the store counts per writer the rows stored since ``since`` whose stored
        time is over the named delay past their own stamp. A reader that cannot answers an error, never none."""
        reader = self._reader
        if not isinstance(reader, ProtocolWorkLedgerLateRowReader):
            return self._fail(
                base, "late-rows needs a reader that holds database ingest time"
            )
        assert request.since is not None
        assert request.stored_delay_over_seconds is not None
        try:
            writers = reader.read_late_writers(
                since=request.since,
                until=until,
                over_seconds=request.stored_delay_over_seconds,
            )
        except Exception as exc:  # the reader already redacts connection details
            return self._fail(base, self._message(exc))
        return base.model_copy(
            update={"late_writers": writers, "matched": sum(w.rows for w in writers)}
        )

    def _ruling_lookup(
        self,
        request: ModelWorkLedgerQueryRequest,
        base: ModelWorkLedgerQueryResult,
    ) -> ModelWorkLedgerQueryResult:
        """open-rulings by lane or by key (OMN-18645): a direct lookup, never a window read.

        A missing table or index is a typed ``missing_state`` refusal and a database fault an error
        answer; neither is an empty page."""
        reader = self._reader
        if not isinstance(reader, ProtocolWorkLedgerRulingReader):
            return self._refuse_missing(
                base, ("a reader backed by work_ledger_latest and work_ledger_rows",)
            )
        try:
            found = ruling_lookup(reader, request)
        except WorkLedgerMissingStateError as exc:
            return self._refuse_missing(base, exc.missing)
        except Exception as exc:  # the reader already redacts connection details
            with contextlib.suppress(Exception):
                close = getattr(reader, "close", None)
                if close is not None:
                    close()
            return self._fail(base, self._message(exc), page_size=0)
        return base.model_copy(
            update={**lookup_answer(request, found), "watermark": found.watermark}
        )

    @staticmethod
    def _refuse_missing(
        base: ModelWorkLedgerQueryResult, missing: tuple[str, ...]
    ) -> ModelWorkLedgerQueryResult:
        """The typed refusal of a lookup whose table or index is not there."""
        return base.model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerStateRefusal(
                    missing=missing,
                    suggestion="missing_state: "
                    + ", ".join(missing)
                    + " not found; the direct ruling lookup answers nothing until it exists",
                ),
            }
        )

    def _window_point(
        self,
        request: ModelWorkLedgerQueryRequest,
        base: ModelWorkLedgerQueryResult,
        until: datetime,
        since: datetime | None,
        after: RowsCursor | None,
    ) -> ModelWorkLedgerQueryResult:
        """window-digest and repo-rows (OMN-27896): the store's narrowed rows of a window of at most
        WINDOW_POINT_MAX_HOURS, never the whole window loaded and paged. A window-digest is one answer;
        repo-rows is one keyset page of (row_ts, row_id), whose cursor pins the window's end, so a window
        too large for one answer is read in pages that each pass the answer bound."""
        reader = self._reader
        if not isinstance(reader, ProtocolWorkLedgerFilteredRowReader):
            return self._fail(
                base, f"{request.query.value} needs a reader that narrows in the store"
            )
        assert since is not None  # the request model requires since for both kinds
        if until - since > timedelta(hours=WINDOW_POINT_MAX_HOURS):
            return self._fail(
                base,
                f"a {request.query.value} window is at most {WINDOW_POINT_MAX_HOURS} hours; "
                "read a longer window as paged rows",
            )
        page_size = request.page_size or DEFAULT_POINT_PAGE_SIZE
        next_cursor: str | None = None
        try:
            newest_ts, newest_projected = self._reader.freshness(until=until)
            if request.query is EnumWorkLedgerQueryKind.REPO_ROWS:
                assert request.repo is not None
                held = pause_rows(
                    reader.read_rows_matching(
                        since=None, until=until, kinds=PAUSE_KINDS, contains=()
                    ),
                    since=since,
                    now=until,
                    stale_after=self._hold_stale_after,
                )
                named = reader.read_rows_matching(
                    since=since, until=until, kinds=(), contains=(), term=request.repo
                )
                read = len(held) + len(named)
                ordered = repo_rows(held, named, request.repo)
                _, page, more = page_of(ordered, page_size=page_size, after=after)
                lines = tuple(r.text for r in page)
                if more and page:
                    next_cursor = encode_rows_cursor(page[-1], until)
            else:
                rows = reader.read_rows_matching(
                    since=since, until=until, kinds=DIGEST_KINDS, contains=()
                )
                status = (
                    reader.count_rows_up_to(
                        since=since,
                        until=until,
                        kinds=("STATUS",),
                        contains=(),
                        term=None,
                        stop=10**9,
                    )
                    if isinstance(reader, ProtocolWorkLedgerNarrowedNewestRowReader)
                    else None
                )
                read = len(rows)
                lines = digest_lines(
                    rows,
                    since=since,
                    until=until,
                    status_rows=status,
                    cap=request.limit or DEFAULT_DIGEST_CAP,
                )
        except Exception as exc:  # the reader already redacts connection details
            with contextlib.suppress(Exception):
                close = getattr(reader, "close", None)
                if close is not None:
                    close()
            return self._fail(base, self._message(exc))
        return base.model_copy(
            update={
                "matched": len(lines),
                "lines": lines,
                "next_cursor": next_cursor,
                # The point lane's own facts (the dev-lane client checks them on a point answer): the store's
                # watermark and the page size, with the window's freshness as for a rows read.
                "watermark": newest_projected or newest_ts,
                "page_size": page_size,
                "freshness": ModelWorkLedgerFreshness(
                    newest_row_ts=newest_ts,
                    newest_projected_at=newest_projected,
                    rows_read=read,
                ),
            }
        )

    def _point_query(
        self,
        request: ModelWorkLedgerQueryRequest,
        base: ModelWorkLedgerQueryResult,
        now: datetime,
    ) -> ModelWorkLedgerQueryResult:
        """holds, inbox, open-claims and open-rulings from ``work_ledger_state``:
        one keyset page of the open set, with its size and the table's watermark."""
        page_size = request.page_size or DEFAULT_POINT_PAGE_SIZE
        if request.limit is not None:
            # A limit is the most entities the answer lists, and the answer ends there: one page of that size,
            # no cursor (OMN-17427). A page that was cut says so in a last line, never silently.
            page_size = min(page_size, request.limit)
        reader = self._reader
        assert isinstance(reader, ProtocolWorkLedgerStateReader)
        try:
            query = ModelWorkLedgerStateQuery(
                point=request.query,
                now=now,
                limit=page_size,
                after=decode_cursor(request.cursor, request.query)
                if request.cursor
                else None,
                lane=request.lane,
                lanes=request.lanes or ((request.lane,) if request.lane else ()),
                ticket=request.ticket,
                repo=request.repo,
                pr=request.pr,
                surface=request.surface,
                to=request.to,
                claims_since=parse_claims_since(request.claims_since)
                if request.claims_since
                else None,
                since=request.since
                if request.query is EnumWorkLedgerQueryKind.INBOX
                else None,
            )
            page = reader.read_state_page(query=query)
            answer = state_answer(request, page, now, self._hold_stale_after)
            if request.limit is not None and page.has_more:
                answer = {
                    **answer,
                    "lines": (
                        *cast("tuple[str, ...]", answer["lines"]),
                        f"  limit {request.limit} reached: later open entries are not listed",
                    ),
                }
        except Exception as exc:  # the reader already redacts connection details
            with contextlib.suppress(Exception):
                close = getattr(reader, "close", None)
                if close is not None:
                    close()
            return self._fail(base, self._message(exc), page_size=page_size)
        return base.model_copy(
            update={
                **answer,
                "page_size": page_size,
                "watermark": page.watermark,
                "next_cursor": encode_cursor(request.query, page.entities[-1])
                if page.has_more and page.entities and request.limit is None
                else None,
            }
        )

    @staticmethod
    def _answer(
        request: ModelWorkLedgerQueryRequest,
        rows: Sequence[replay.LedgerRow],
        now: datetime,
        stale_after: timedelta,
    ) -> dict[str, object]:
        kind = request.query
        if kind in {EnumWorkLedgerQueryKind.ROWS, EnumWorkLedgerQueryKind.RULINGS}:
            kinds = request.kinds or (
                replay.RULING_TYPES if kind is EnumWorkLedgerQueryKind.RULINGS else ()
            )
            matched = replay.select_rows(
                rows,
                lane=request.lane,
                pr=request.pr,
                ticket=request.ticket,
                kinds=kinds,
                row_ref=request.row_ref,
                term=request.term,
            )
            shown = matched[-request.limit :] if request.limit else matched
            return {"matched": len(matched), "rows": tuple(r.record for r in shown)}
        if kind is EnumWorkLedgerQueryKind.HOLDS:
            holds, counts = replay.holds_in_force(
                rows,
                now=now,
                pr=request.pr,
                repo=request.repo,
                surface=request.surface,
                to=request.to,
            )
            live, stale = partition_stale_holds(holds, now, stale_after)
            return {
                "matched": len(live),
                "holds": tuple(live),
                "hold_counts": counts,
                "lines": hold_lines(live, stale, counts, now, stale_after),
            }
        if kind is EnumWorkLedgerQueryKind.INBOX:
            lanes = request.lanes or ((request.lane,) if request.lane else ())
            return inbox_answer(rows, lanes, now, stale_after)
        if kind is EnumWorkLedgerQueryKind.OPEN_CLAIMS:
            claims = replay.open_claims(
                rows, lane=request.lane, claims_since=request.claims_since
            )
            return {"matched": len(claims), "open_claims": tuple(claims)}
        newest = replay.newest_per_lane(rows, kinds=request.kinds)
        shown = newest[-request.limit :] if request.limit else newest
        return {"matched": len(newest), "rows": tuple(r.record for r in shown)}


__all__ = ["HandlerWorkLedgerQuery"]
