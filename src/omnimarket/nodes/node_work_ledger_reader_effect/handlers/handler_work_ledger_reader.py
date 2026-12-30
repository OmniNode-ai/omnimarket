# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger reader moved off the file answers from the bus-fed query node, or not at all.

Operator ruling 2026-11-05 (the ledger on the event bus, no file ledger ever again) and the
orchestrator's piece 6 deliverable of 2026-11-06T13:53:20Z: every reader answers from the
bus-fed query node with its parity and freshness read, and a file read is refused once a
reader has moved. The overlay's ``moved_readers`` is the move: a reader named there is
answered from ``node_work_ledger_query_effect`` through the injected read port and never from
the file. A failed read is ``unreadable``, never an empty answer and never a file fallback; an
answer whose watermark is older than ``max_watermark_age_seconds`` is ``stale``. A reader
not named there gets ``not-moved`` and keeps its own read, which is the per-reader rollback
of the cutover plan (section 8, L5 to L8).

Every read emits one event: ``answered`` (the golden event) when the node answered within the
bound, ``refused`` (the error event) otherwise. Named break: a read route that answers with an
old watermark (the projection stopped while the node still answers) reads ``stale``.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_max_window
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.closed_read_probe import (
    is_closed_read,
    judge_closed_read,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.detail_capture_bound import (
    load_contract_section,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.page_merge import (
    merge_pages,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    WINDOW_POINT_READS,
    EnumReaderEventKind,
    EnumReaderParity,
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderEvent,
    ModelReaderOverlay,
    ModelReaderRequest,
    ModelReaderResult,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_caller_watch import (
    ModelCallerWatchSettings,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolClosable,
    ProtocolLedgerPointRead,
    ProtocolReaderEventSink,
)

_PARITY = {p.value: p for p in EnumReaderParity}
CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"


def load_topics(path: Path = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _join_slices(slices: list[ModelPointAnswer]) -> ModelPointAnswer:
    """Slices of one window, oldest first, as one answer: a row on a shared edge is kept once; the
    first slice that was not read is the answer."""
    for part in slices:
        if part.error is not None:
            return part
    seen: set[str] = set()
    lines: list[str] = []
    for part in slices:
        lines.extend(line for line in part.lines if line not in seen)
        seen.update(part.lines)
    marks = [part.watermark for part in slices if part.watermark is not None]
    # A slice of the years before the ledger's first row holds no row and no projection, and it was still read
    # (OMN-26609). A slice with rows and no watermark leaves the whole window without one.
    unmarked = any(part.lines and part.watermark is None for part in slices)
    return ModelPointAnswer(
        lines=tuple(lines),
        matched=len(lines),
        # Each slice reports the newest projection inside it, so the newest of them is the window's: the older
        # part of a long range carries projections of weeks ago and read as a stale store (OMN-28005).
        watermark=max(marks) if marks and not unmarked else None,
    )


# The query node's answer-bound refusal ("... against the bound of N bytes") and the bus session's
# own words for it ("answer over the bound").
_OVER_BOUND = re.compile(r"against the bound of|over[ -]the[ -]bound", re.I)


def _is_over_bound(error: str) -> bool:
    return _OVER_BOUND.search(error) is not None


def _token(text: str) -> str:
    """A reason cell: lower-case words joined by hyphens, bounded."""
    out = "".join(c if c.isalnum() else "-" for c in text.lower())
    return "-".join(part for part in out.split("-") if part)[:80] or "unknown"


# The query node's row-bound refusal ("the read would take over N rows from the store"): the window holds more rows than
# one read may take, so the window is read as two halves (OMN-27273).
_OVER_ROWS = re.compile(r"the read would take over \d+ rows")
MIN_SLICE = timedelta(hours=1)
MAX_SLICE_READS = 64
# The query node's window refusal (OMN-26609): it names the longest window one read may cover (max_window_days).
_OVER_WINDOW = re.compile(r"one read covers at most ([1-9]\d*) days")


def _stamp(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_RULING_LOOKUPS = frozenset({EnumReaderQuery.RULING_SINCE, EnumReaderQuery.RULING_ON})
# A refusal the node names, carried through the bus client's message (OMN-18645).
_REFUSED = re.compile(r"refused the request: (?P<why>.+)$", re.S)


def failure_reason(error: str) -> str:
    """The reason cell of a failed read; a timeout and a node refusal keep their cause in the cell.

    ``node-read-failed-timeout-...`` when the node did not answer within the route's bound,
    ``node-read-failed-refused-<the node's reason>`` when it refused (for example a missing table or
    index), and ``node-read-failed-<error>`` otherwise; the cause stays inside the bounded cell.
    """
    refused = _REFUSED.search(error)
    if refused:
        return f"node-read-failed-refused-{_token(refused['why'])}"
    if "TimeoutError" in error or "timed out" in error.lower():
        return f"node-read-failed-timeout-{_token(error)}"
    return f"node-read-failed-{_token(error)}"


EXIT = {
    EnumReaderStatus.OK: 0,
    EnumReaderStatus.STALE: 1,
    EnumReaderStatus.NOT_MOVED: 3,
    EnumReaderStatus.UNREADABLE: 69,
}


def _caller_watch_settings() -> ModelCallerWatchSettings:
    return ModelCallerWatchSettings.model_validate(
        load_contract_section("caller_watch")
    )


def watch_caller(caller_pid: int) -> None:
    """End this process with exit 69 once ``caller_pid`` is no longer its parent.

    For the process entry only: it exits the whole interpreter, from a daemon thread, while the
    main thread is still blocked in a read.
    """
    poll_seconds = _caller_watch_settings().poll_seconds

    def watch() -> None:
        while os.getppid() == caller_pid:
            time.sleep(poll_seconds)
        with contextlib.suppress(OSError):  # the caller's end of stderr may be closed
            os.write(2, b"READER status=unreadable reason=caller-gone\n")
        os._exit(EXIT[EnumReaderStatus.UNREADABLE])

    threading.Thread(target=watch, name="caller-watch", daemon=True).start()


class CallerBound:
    """The stages of one read, and the end of the process just before the caller's bound.

    ``started`` is the monotonic instant of the process entry. Without it (a run inside another
    process) stages are recorded and nothing is ever ended. The bound is ``--caller-bound-seconds``
    or the environment variable the contract's ``caller_watch`` names.
    """

    def __init__(self, started: float | None = None) -> None:
        self._process = started is not None
        self._stages = [("start", time.monotonic() if started is None else started)]
        self._answer = threading.Lock()
        self._armed = False
        self.handler: HandlerWorkLedgerReader | None = None
        self.request: ModelReaderRequest | None = None

    def enter(self, stage: str) -> None:
        self._stages.append((stage, time.monotonic()))

    def times(self) -> str:
        """Seconds spent in each stage so far, summed by stage name."""
        seen = list(self._stages)
        ends = [at for _, at in seen[1:]] + [time.monotonic()]
        totals: dict[str, float] = {}
        for (name, at), end in zip(seen, ends, strict=True):
            totals[name] = totals.get(name, 0.0) + end - at
        return ",".join(f"{name}:{spent:.3f}" for name, spent in totals.items())

    def arm(
        self,
        seconds: float | None,
        environ: Mapping[str, str],
        reader: str,
        query: str,
    ) -> None:
        """Start the deadline when this is the process entry and the caller named a bound."""
        if not self._process:
            return
        settings = _caller_watch_settings()
        try:
            bound = float(seconds or environ.get(settings.bound_env) or 0)
        except ValueError:  # not a number: the caller named no bound
            return
        if not bound > 0:
            return
        margin = min(
            settings.bound_margin_seconds, bound * settings.bound_margin_max_fraction
        )
        left = self._stages[0][1] + bound - margin - time.monotonic()
        self._armed = True
        deadline = threading.Timer(max(0.0, left), self._expire, (reader, query))
        deadline.daemon = True
        deadline.start()

    def _expire(self, reader: str, query: str) -> None:
        if not self._answer.acquire(blocking=False):
            return  # the answer is being printed
        stage = self._stages[-1][0]
        line = (
            f"READER reader={reader} query={query} status=unreadable source=none "
            f"reason=caller-bound stage={stage} file_read=no stages={self.times()}\n"
        )
        try:
            with contextlib.suppress(OSError):  # the caller's end may be closed
                os.write(2, line.encode())
            if self.handler is not None and self.request is not None:
                self.handler.refuse(self.request, f"caller-bound-at-{stage}")
        finally:
            os._exit(EXIT[EnumReaderStatus.UNREADABLE])

    def claim_answer(self) -> str:
        """Hold the deadline off while the answer is printed; the summary line's stage cells."""
        self._answer.acquire()
        self.enter("write")
        return f" stages={self.times()}" if self._armed else ""


def _process_age() -> float:
    """Seconds since this process started, so the caller's wait for the interpreter counts."""
    try:
        stat = Path("/proc/self/stat").read_text(encoding="utf-8")
        ticks = int(stat.rsplit(")", 1)[1].split()[19])
        uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        return uptime - ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):  # no /proc: the imports' CPU time
        return time.process_time()


def run_process(caller_pid: int, main: Callable[..., int]) -> int:
    """The process entry: watch the caller, then run ``main`` with a bound that can end it."""
    watch_caller(caller_pid)
    return main(bound=CallerBound(time.monotonic() - _process_age()))


class HandlerWorkLedgerReader:
    """``handle(ModelReaderRequest) -> ModelReaderResult``."""

    def __init__(
        self,
        overlay: ModelReaderOverlay,
        point_read: ProtocolLedgerPointRead,
        events: ProtocolReaderEventSink,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        topics: Mapping[str, str] | None = None,
        bound: CallerBound | None = None,
    ) -> None:
        self._bound = bound or CallerBound()
        self._bound.handler = self
        self._topics = dict(load_topics() if topics is None else topics)
        self._overlay = overlay
        self._read = point_read
        self._events = events
        self._clock = clock

    def handle(self, request: ModelReaderRequest) -> ModelReaderResult:
        started = self._clock().astimezone(UTC)
        self._bound.request = request
        try:
            result = self._handle(request)
            if result.status is EnumReaderStatus.NOT_MOVED:
                return result
            elapsed = (self._clock().astimezone(UTC) - started).total_seconds()
            return result.model_copy(update={"elapsed_s": max(0.0, elapsed)})
        finally:
            self._bound.enter("close")
            if isinstance(self._read, ProtocolClosable):
                self._read.close()

    def _handle(self, request: ModelReaderRequest) -> ModelReaderResult:
        bound = self._overlay.max_watermark_age_seconds
        if request.reader not in self._overlay.moved_readers:
            # Not moved: the caller keeps its own read. No event: nothing was read here.
            return ModelReaderResult(
                reader=request.reader,
                query=request.query,
                status=EnumReaderStatus.NOT_MOVED,
                reason="reader-not-in-moved-readers",
                source="none",
                max_watermark_age_s=bound,
            )
        if request.query is EnumReaderQuery.INBOX and not request.lane:
            raise ValueError("an inbox read names its lane")
        if request.query is EnumReaderQuery.OPEN_RULINGS and not request.ticket:
            raise ValueError("an open-rulings read names its ticket")
        now = self._clock().astimezone(UTC)
        answer = (
            self._read_ruling_lookup(request)
            if request.query in _RULING_LOOKUPS
            else self._read_open_set(request, now)
        )
        if answer.error is not None:
            return self._finish(
                request,
                EnumReaderStatus.UNREADABLE,
                failure_reason(answer.error),
                answer=None,
                age=None,
                parity=EnumReaderParity.UNREAD,
            )
        if answer.watermark is None:
            return self._finish(
                request,
                EnumReaderStatus.UNREADABLE,
                "node-answer-without-watermark",
                answer=None,
                age=None,
                parity=EnumReaderParity.UNREAD,
            )
        age = max(0, round((now - answer.watermark).total_seconds()))
        parity = self._parity(now) if request.read_parity else EnumReaderParity.UNREAD
        if is_closed_read(request, now, bound):
            self._bound.enter("probe")
            status, reason, probe_age = judge_closed_read(
                self._read, self._overlay.parity.window_hours, now, bound
            )
            unreadable = status is EnumReaderStatus.UNREADABLE
            return self._finish(
                request,
                status,
                reason,
                answer=None if unreadable else answer,
                age=probe_age,
                parity=parity,
            )
        if age > bound:
            return self._finish(
                request,
                EnumReaderStatus.STALE,
                "watermark-older-than-bound",
                answer=answer,
                age=age,
                parity=parity,
            )
        return self._finish(
            request,
            EnumReaderStatus.OK,
            "node-answered-fresh",
            answer=answer,
            age=age,
            parity=parity,
        )

    def _read_open_set(
        self, request: ModelReaderRequest, now: datetime
    ) -> ModelPointAnswer:
        """Every page of the open set, following next_cursor up to max_pages; a set that does
        not end within max_pages is an error, never a cut-short answer. A rows read names its
        window: since is the injected clock's now minus window_hours, read once at the start
        of handle and used for every page. An open-claims read names its window the same way:
        claims_since is now minus window_hours, so only claims opened inside it are sent.

        A rows window the query node refuses for its row bound is cut in half by [since, until], each half
        read the same way and the halves merged in time order without a repeat (OMN-27273). A slice under
        MIN_SLICE, or the MAX_SLICE_READS-th read, ends as a typed refusal naming the window.
        """
        since, until = self._range(request, now)
        if request.query is not EnumReaderQuery.ROWS or since is None:
            return self._read_slice(request, now, since, until, [0])
        longest = work_ledger_query_max_window()
        while True:
            answer = self._read_window(request, now, since, until, longest)
            named = _OVER_WINDOW.search(answer.error or "")
            # The node's settings may declare a shorter maximum than its contract: read again at the one it names.
            if named is None or timedelta(days=int(named[1])) >= longest:
                return answer
            longest = timedelta(days=int(named[1]))

    def _read_window(
        self,
        request: ModelReaderRequest,
        now: datetime,
        since: datetime,
        until: datetime | None,
        longest: timedelta,
    ) -> ModelPointAnswer:
        """A rows window as one read, or in parts when it is over ``longest`` or is to be taken in parts."""
        end = until or now
        part = timedelta(hours=self._overlay.rows_part_hours)
        in_parts = request.in_parts and now - since > part
        # The node answers a read with no end up to its own, later, now: one within MIN_SLICE of the maximum
        # names its end too, or the node would find it over.
        over = end - since > (longest if until is not None else longest - MIN_SLICE)
        if not over and not in_parts:
            return self._read_slice(request, now, since, until, [0])
        if over:
            part = min(part, longest) if in_parts else longest
        count = -((since - end) // part)
        edges = [since + part * i for i in range(count)]
        last = until
        if until is None and now - edges[-1] > longest - MIN_SLICE:
            last = now
        return self._read_parts(
            request, now, list(zip(edges, [*edges[1:], last], strict=True))
        )

    def _read_parts(
        self,
        request: ModelReaderRequest,
        now: datetime,
        bounds: list[tuple[datetime, datetime | None]],
    ) -> ModelPointAnswer:
        """A rows window as consecutive parts, so no one read is longer than the node's maximum window
        (OMN-26609) or carries a long window against the route's bound (OMN-24239). A part not read is asked
        again; one still not read is the answer, so a window is never answered short."""
        attempts = self._overlay.rows_part_attempts
        answers: list[ModelPointAnswer] = []
        for lower, upper in bounds:
            answer = self._read_slice(request, now, lower, upper, [0])
            for _ in range(attempts - 1):
                # A window refusal is the same on every attempt; the caller cuts the parts again.
                if answer.error is None or _OVER_WINDOW.search(answer.error):
                    break
                answer = self._read_slice(request, now, lower, upper, [0])
            if answer.error is not None:
                return answer
            answers.append(answer)
        return _join_slices(answers)

    def _read_slice(
        self,
        request: ModelReaderRequest,
        now: datetime,
        since: datetime | None,
        until: datetime | None,
        reads: list[int],
    ) -> ModelPointAnswer:
        reads[0] += 1
        answer = self._read_pages(request, now, since, until)
        if (
            answer.error is None
            or request.query is not EnumReaderQuery.ROWS
            or since is None
            or _OVER_ROWS.search(answer.error) is None
        ):
            return answer
        end = (until or now).astimezone(UTC)
        start = since.astimezone(UTC)
        window = f"{_stamp(start)}/{_stamp(end)}"
        if end - start < 2 * MIN_SLICE or reads[0] >= MAX_SLICE_READS:
            return ModelPointAnswer(error=f"read-window-over-row-bound:{window}")
        mid = (start + (end - start) / 2).replace(microsecond=0)
        return _join_slices(
            [
                self._read_slice(request, now, start, mid, reads),
                self._read_slice(request, now, mid, until, reads),
            ]
        )

    def _read_pages(
        self,
        request: ModelReaderRequest,
        now: datetime,
        since: datetime | None,
        until: datetime | None,
    ) -> ModelPointAnswer:
        pages: list[ModelPointAnswer] = []
        cursor: str | None = None
        is_rows = request.query in (EnumReaderQuery.ROWS, EnumReaderQuery.ROW_AT)
        max_pages = self._overlay.max_pages
        if (
            request.query is EnumReaderQuery.ROWS
            and request.since is not None
            and self._overlay.range_max_pages is not None
        ):
            max_pages = self._overlay.range_max_pages
        page_size = self._overlay.page_size_by_query.get(
            request.query, self._overlay.page_size
        )
        if request.limit is not None:
            page_size = min(page_size, request.limit)
        # One named lane is also sent as ``lane``: the query node narrows its store read by that field only, so a
        # lane's week is read, not counted against the node's row bound with every other lane's (OMN-21959).
        one_lane = (
            request.lanes[0]
            if request.query is EnumReaderQuery.ROWS and len(request.lanes) == 1
            else None
        )
        # A refused page is read again smaller and does not count against max_pages: the page budget counts answers.
        while len(pages) < max_pages:
            self._bound.enter("read")
            page = self._read.read(
                ModelPointQuery(
                    query="rows" if is_rows else request.query.value,
                    lane=request.lane
                    if request.query is EnumReaderQuery.OPEN_CLAIMS
                    else one_lane,
                    lanes=(request.lane,)
                    if request.query is EnumReaderQuery.INBOX and request.lane
                    else request.lanes,
                    limit=request.limit,
                    ticket=request.ticket
                    if request.query
                    in (EnumReaderQuery.OPEN_RULINGS, EnumReaderQuery.ROWS)
                    else None,
                    since=since,
                    until=until,
                    repo=request.repo,
                    claims_since=(
                        now - timedelta(hours=request.window_hours)
                        if request.query is EnumReaderQuery.OPEN_CLAIMS
                        and request.window_hours is not None
                        else None
                    ),
                    kinds=request.kinds,
                    term=request.term,
                    page_size=page_size,
                    cursor=cursor,
                    lines_only=self._overlay.rows_lines_only and is_rows,
                )
            )
            if page.error is not None:
                if not _is_over_bound(page.error):
                    return page
                # The node refused this page for its answer bound (OMN-27273): read the same cursor again at half
                # the page size, and keep the smaller size for the pages after it, so no answer passes the bound.
                if page_size <= 1:
                    return ModelPointAnswer(
                        error="page-over-answer-bound-at-page-size-1"
                    )
                page_size //= 2
                continue
            pages.append(page)
            cursor = page.next_cursor
            # A limited read is one page (OMN-17427), even from a node that predates the limit and answers a cursor.
            if cursor is None or request.limit is not None:
                return merge_pages(request.query, pages)
        return ModelPointAnswer(error=f"open-set-longer-than-{max_pages}-pages")

    def _read_ruling_lookup(self, request: ModelReaderRequest) -> ModelPointAnswer:
        """A direct ruling lookup (OMN-18645): one open-rulings request by lane or by key, one page."""
        row_ref = None
        if request.query is EnumReaderQuery.RULING_ON:
            assert request.at is not None
            row_ref = request.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") + (
                f":{request.lane}" if request.lane else ""
            )
        self._bound.enter("read")
        page = self._read.read(
            ModelPointQuery(
                query="open-rulings",
                lane=request.lane if row_ref is None else None,
                row_ref=row_ref,
                since=request.since,
            )
        )
        if page.error is None and page.next_cursor is not None:
            return ModelPointAnswer(error="ruling-lookup-answered-more-than-one-page")
        return page

    @staticmethod
    def _range(
        request: ModelReaderRequest, now: datetime
    ) -> tuple[datetime | None, datetime | None]:
        """The rows window: the last window_hours from now, a history range, or one instant
        (a row-at read: the query node's window is inclusive at both ends)."""
        if request.query is EnumReaderQuery.ROW_AT:
            return request.at, request.at
        if request.query is EnumReaderQuery.INBOX and request.window_hours is not None:
            return now - timedelta(hours=request.window_hours), None
        if request.query in WINDOW_POINT_READS:
            if request.since is not None:
                return request.since, None
            assert request.window_hours is not None
            return now - timedelta(hours=request.window_hours), None
        if request.query is not EnumReaderQuery.ROWS:
            return None, None
        if request.since is not None:
            return request.since, request.until
        if request.window_hours is None:
            return None, None
        return now - timedelta(hours=request.window_hours), None

    def _parity(self, now: datetime) -> EnumReaderParity:
        """The window parity the query node computes from the daily parity receipts.

        A closed UTC day with no receipt row reads not-exact (OMN-22728). Today has no
        receipt yet, because a receipt is written for the previous day, so it does not."""
        settings = self._overlay.parity
        self._bound.enter("parity")
        answer = self._read.read(
            ModelPointQuery(
                query="rows",
                lane=settings.receipt_lane,
                since=now - timedelta(hours=settings.window_hours),
                limit=1,
            )
        )
        if answer.error is not None or answer.parity is None:
            return EnumReaderParity.UNREAD
        today = now.date().isoformat()
        if any(day < today for day in answer.unreceipted_days):
            return EnumReaderParity.NOT_EXACT
        return _PARITY.get(answer.parity, EnumReaderParity.UNREAD)

    def refuse(self, request: ModelReaderRequest, reason: str) -> None:
        """The refused event of a read this process gives up on."""
        self._finish(
            request,
            EnumReaderStatus.UNREADABLE,
            reason,
            answer=None,
            age=None,
            parity=EnumReaderParity.UNREAD,
        )

    def _finish(
        self,
        request: ModelReaderRequest,
        status: EnumReaderStatus,
        reason: str,
        *,
        answer: ModelPointAnswer | None,
        age: int | None,
        parity: EnumReaderParity,
    ) -> ModelReaderResult:
        golden = status is EnumReaderStatus.OK
        event = ModelReaderEvent(
            kind=EnumReaderEventKind.ANSWERED
            if golden
            else EnumReaderEventKind.REFUSED,
            topic=self._topics["reader_answered" if golden else "reader_refused"],
            reader=request.reader,
            query=request.query,
            status=status,
            reason=reason,
            at=self._clock().astimezone(UTC),
            watermark_age_s=age,
            parity=parity,
            matched=answer.matched if answer else 0,
        )
        self._events.emit(event)
        return ModelReaderResult(
            reader=request.reader,
            query=request.query,
            status=status,
            reason=reason,
            source="node" if answer is not None else "none",
            lines=answer.lines if answer else (),
            matched=answer.matched if answer else 0,
            watermark=answer.watermark if answer else None,
            watermark_age_s=age,
            max_watermark_age_s=self._overlay.max_watermark_age_seconds,
            parity=parity,
            event=event,
        )


__all__ = ["EXIT", "CallerBound", "HandlerWorkLedgerReader", "run_process"]
