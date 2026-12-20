# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick's ledger read over the bus: the window's rows, page by page, through the work ledger reader node.

The read node refuses an answer over its byte bound, so the tick pages with the node's own ``page_size`` and ``next_cursor``
and reads only the row kinds the overlay's ``ledger_reads`` names. A read that does not reach its last page (a page that did
not answer, a cursor still open after ``ledger_max_pages``, a spent time budget) is unread and refuses the tick: a rollup is
never drawn from a short read.
"""

from __future__ import annotations

import math
import re
import shlex
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from omnimarket.models.friction_rollup import ModelFrictionRollupSource
from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.nodes.node_friction_rollup_tick_effect.models.model_friction_rollup_tick import (
    ModelFrictionRollupTickSettings,
    ModelTickLedgerRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)

SOURCE_DISPLAY = "ledger-bus-read"


_READ_COMMAND_EXIT = re.compile(r"^read-command-exit-(\d+)(?::|$)")
_OVER_BOUND = re.compile(r"against the bound of|over[ -]the[ -]bound", re.I)
_WOULD_BE = re.compile(r"answer would be (\d+) bytes against the bound of (\d+) bytes")
_SUGGESTED_LIMIT = re.compile(r"\blimit=(\d+)")


class LedgerUnreadError(RuntimeError):
    """The window could not be read to its last page; the message names what is missing.

    ``read_command_exit`` is the exit code of a read command that died (``read-command-exit-<n>``), so a caller can tell that
    typed failure from a refusal; the tick reports it once and does not ask again.
    """

    def __init__(self, message: str, *, read_command_exit: int | None = None) -> None:
        super().__init__(message)
        self.read_command_exit = read_command_exit


def _is_over_bound(error: str) -> bool:
    return _OVER_BOUND.search(error) is not None


def smaller_page_size(error: str, current: int) -> int | None:
    """The page size to ask again after the read node refused a page for its answer bound.

    The bound is the node's own, read from its refusal: the size it suggests (``limit=<n>``) or the share of the page that fits
    (bound over the answer's bytes, with a tenth to spare). Whatever it says, the next page is smaller than the refused one, and
    ``None`` means one row is already over the bound.
    """
    if current <= 1:
        return None
    candidates = [current // 2]
    would = _WOULD_BE.search(error)
    if would is not None and int(would.group(1)) > 0:
        candidates.append(
            int(current * int(would.group(2)) / int(would.group(1)) * 0.9)
        )
    suggested = _SUGGESTED_LIMIT.search(error)
    if suggested is not None:
        candidates.append(int(suggested.group(1)))
    # Prefer the node's own figures; the halving only stands when it names none.
    figures = candidates[1:]
    chosen = min(figures) if figures else candidates[0]
    return max(1, min(chosen, current - 1))


def read_command(
    settings: ModelFrictionRollupTickSettings, environ: Mapping[str, str]
) -> list[str]:
    return shlex.split(environ.get(settings.ledger_read_command_env, ""))


def read_window_sources(
    settings: ModelFrictionRollupTickSettings,
    *,
    now: datetime,
    argv: list[str],
    source: ProtocolLedgerPointRead | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[ModelFrictionRollupSource]:
    """One markdown source holding every first line the overlay's reads returned for the longest window."""
    if source is None and not argv:
        raise LedgerUnreadError(
            f"{settings.ledger_read_command_env} is not set (fail fast, no default): export the bus read command"
        )
    started = monotonic()
    since = now - timedelta(hours=settings.window_hours)
    # The window is half-open; one second more keeps a row stamped exactly at ``now``.
    until = now + timedelta(seconds=1)
    lines: list[str] = []
    for number, read in enumerate(settings.ledger_reads, start=1):
        # Each read walks the window in bucket-sized slices: no slice nears the page cap, and a slow page costs one slice.
        for slice_since, slice_until in window_slices(
            since.astimezone(UTC),
            until.astimezone(UTC),
            timedelta(hours=settings.bucket_hours),
        ):
            lines.extend(
                _read_pages(
                    read,
                    number,
                    settings,
                    since=slice_since,
                    until=slice_until,
                    argv=argv,
                    source=source,
                    started=started,
                    monotonic=monotonic,
                )
            )
    return [
        ModelFrictionRollupSource(
            display=SOURCE_DISPLAY,
            kind="markdown",
            text="\n".join(sorted(lines)) + "\n",
        )
    ]


def window_slices(
    since: datetime, until: datetime, width: timedelta
) -> list[tuple[datetime, datetime]]:
    """The half-open window cut into consecutive slices of ``width``, oldest first; the last slice ends at ``until``."""
    slices: list[tuple[datetime, datetime]] = []
    start = since
    while start < until:
        end = min(start + width, until)
        slices.append((start, end))
        start = end
    return slices


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_pages(
    read: ModelTickLedgerRead,
    number: int,
    settings: ModelFrictionRollupTickSettings,
    *,
    since: datetime,
    until: datetime,
    argv: list[str],
    source: ProtocolLedgerPointRead | None,
    started: float,
    monotonic: Callable[[], float],
) -> list[str]:
    label = (
        f"read {number} ({','.join(read.kinds)}{' ' + read.term if read.term else ''})"
    )
    where = f"slice {_stamp(since)}..{_stamp(until)}"
    collected: list[str] = []
    cursor: str | None = None
    page_size = settings.ledger_page_size
    page = 0
    while page < settings.ledger_max_pages:
        page += 1
        left = settings.ledger_time_budget_seconds - (monotonic() - started)
        if left <= 0:
            raise LedgerUnreadError(
                f"the ledger {label} is unread: the {settings.ledger_time_budget_seconds} s time budget ended before page {page} in {where} ({len(collected)} rows read)"
            )
        port = source or CommandPointRead(
            argv, max(1, min(settings.ledger_page_timeout_seconds, math.ceil(left)))
        )
        answer = port.read(
            ModelPointQuery(
                query="rows",
                since=since,
                until=until,
                kinds=read.kinds,
                term=read.term,
                page_size=page_size,
                cursor=cursor,
            )
        )
        if answer.error and _is_over_bound(answer.error):
            # The node refused this page for its answer bound: ask the same cursor again, smaller. A refused page is not
            # an answer, so it does not count against ledger_max_pages.
            smaller = smaller_page_size(answer.error, page_size)
            if smaller is None:
                raise LedgerUnreadError(
                    f"the ledger {label} is unread: page {page} is over the answer bound at page size 1 in {where} ({answer.error}; {len(collected)} rows read)"
                )
            page_size = smaller
            page -= 1
            continue
        if answer.error:
            exited = _READ_COMMAND_EXIT.match(answer.error)
            raise LedgerUnreadError(
                f"the ledger {label} is unread: page {page} did not answer ({answer.error}) in {where}, {len(collected)} rows read",
                read_command_exit=int(exited.group(1)) if exited else None,
            )
        collected.extend(answer.lines)
        cursor = answer.next_cursor
        if not cursor:
            return collected
    raise LedgerUnreadError(
        f"the ledger {label} is unread: {where} has {settings.ledger_max_pages} pages and the cursor is still open ({len(collected)} rows read)"
    )
