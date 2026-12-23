# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closed days of a ``--ledger-since`` read, kept on the host so the next read asks the store only for the days after them (OMN-28005).

The daily report reads every ledger row from the start of its history: 923,464 rows on 2026-12-23, six to ten minutes over the bus
against the unit's 600 s, and two runs of that day ended on it. A day is closed once it ended ``settle_days`` before the read, and a
closed day is kept only when the read that covered it held at least the report's floor of rows (the first, partial day of the range
is kept whatever it holds). The kept rows are the store's rows as the loader printed them, one gzip file per UTC day, in a directory
named for the range's start, so a read from another start never mixes them. A read uses the kept days from the range's start up to
the first day not kept, and asks the store from there, a few days at a time up to the open days, keeping each closed day
as soon as its part is read, so a read that ends on a part keeps what it read and the next one goes on from it.
A kept day is not asked for again, so a row of it that reaches the store later is not in a report over the kept days: each day
file carries the instant of the run that kept it as its modification time, and the report names the oldest as not covered.
"""

from __future__ import annotations

import gzip
import os
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

#: The stamp that starts every ledger row line, ``YYYY-MM-DDTHH:MM:SSZ``; its first ten characters are the UTC day.
_DAY_CHARS = 10


def history_dir(root: Path, since: datetime) -> Path:
    """The directory of the kept days of a read from ``since``."""
    return root / f"since-{since.astimezone(UTC):%Y%m%dT%H%M%SZ}"


def _day_file(directory: Path, day: date) -> Path:
    return directory / f"{day.isoformat()}.rows.gz"


def _last_closed(now: datetime, settle_days: int) -> date:
    """The newest UTC day that ended at least ``settle_days`` before ``now``."""
    return (now.astimezone(UTC) - timedelta(days=settle_days)).date() - timedelta(
        days=1
    )


def open_from(now: datetime, settle_days: int) -> datetime:
    """The start of the oldest UTC day that is not yet closed: the store is read from here on every run."""
    return datetime.combine(
        _last_closed(now, settle_days) + timedelta(days=1), time(), tzinfo=UTC
    )


def kept_rows(
    root: Path,
    since: datetime,
    now: datetime,
    settle_days: int,
    load: Callable[[Path], bytes] = Path.read_bytes,
) -> tuple[list[str], datetime, int]:
    """The kept rows from ``since``'s day up to the first closed day not kept, the instant the store read starts, and how many days were kept."""
    directory = history_dir(root, since)
    day = since.astimezone(UTC).date()
    last = _last_closed(now, settle_days)
    lines: list[str] = []
    kept = 0
    while day <= last:
        path = _day_file(directory, day)
        if not path.is_file():
            break
        lines += gzip.decompress(load(path)).decode("utf-8").splitlines()
        kept += 1
        day += timedelta(days=1)
    start = since if kept == 0 else datetime.combine(day, time(), tzinfo=UTC)
    return lines, start, kept


def oldest_kept_at(root: Path, since: datetime, kept: int) -> datetime:
    """The instant of the oldest run that kept one of the first ``kept`` (at least one) days of a read from ``since``."""
    directory = history_dir(root, since)
    first = since.astimezone(UTC).date()
    stamps = (
        _day_file(directory, first + timedelta(days=offset)).stat().st_mtime
        for offset in range(kept)
    )
    return datetime.fromtimestamp(min(stamps), tz=UTC)


def keep_closed_days(
    root: Path,
    since: datetime,
    read_from: datetime,
    lines: Sequence[str],
    now: datetime,
    settle_days: int,
    floor: int,
    store: Callable[[Path, bytes], object] = Path.write_bytes,
) -> list[date]:
    """Keep each closed day the read from ``read_from`` covered whole, when it holds at least ``floor`` rows; the days written."""
    directory = history_dir(root, since)
    first = read_from.astimezone(UTC).date()
    whole_from = (
        first
        if read_from == datetime.combine(first, time(), tzinfo=UTC)
        else first + timedelta(days=1)
    )
    # The range's first day, when the range starts inside it and this read began there: held whole by no read, judged by no floor.
    partial = first if read_from == since and whole_from != first else None
    last = _last_closed(now, settle_days)
    days: dict[date, list[str]] = {}
    for line in lines:
        try:
            day = date.fromisoformat(line[:_DAY_CHARS])
        except ValueError:
            continue
        if (whole_from <= day or day == partial) and day <= last:
            days.setdefault(day, []).append(line)
    written: list[date] = []
    for day, rows in sorted(days.items()):
        path = _day_file(directory, day)
        if path.is_file() or (day != partial and len(rows) < floor):
            continue
        _write(path, rows, store)
        # the run's own start, before every store read of it: a row that reached the store after this may be missing
        os.utime(path, (now.timestamp(), now.timestamp()))
        written.append(day)
    return written


def _write(
    path: Path, rows: Iterable[str], store: Callable[[Path, bytes], object]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_name(path.name + ".tmp")
    store(held, gzip.compress(("\n".join(rows) + "\n").encode("utf-8")))
    held.replace(path)
