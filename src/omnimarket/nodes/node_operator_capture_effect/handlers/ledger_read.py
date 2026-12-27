# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the ledger rows the operator capture needs: rulings, captures and closures.

Only rows that can matter are kept: RULING rows, ``operator-capture`` rows and rows citing
``closes-ask=``. The one-shot commands read the ledger reader node's 720 h window
(:func:`bus_relevant_rows`); an unread window raises ``LedgerReadError``, never an empty answer. The
ledger host's own serve process names its ledger file and reads that file and its roll archives
(``archive/*.md`` beside it) instead (:func:`relevant_rows`); a missing archive directory is not an
error there, a missing ledger is.

The drift check runs while a prompt waits, so its read (:func:`prior_rows`) asks only for the rows it
compares and gives up after :data:`DRIFT_READ_LIMIT_S` in all (OMN-27481).
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
    read_time_limit,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

NEEDLES = ("| RULING |", "lane=operator-capture", "closes-ask=")
#: The overlay's moved reader that answers the capture's window, and the reader node's 30 day bound.
READER = "operator-capture"
WINDOW_HOURS = 720
#: The longest a captured prompt waits for the drift check's read, both narrow reads together.
DRIFT_READ_LIMIT_S = 10.0
#: What the drift check compares with: every RULING row, and the captured decisions' STATUS rows.
_DRIFT_READS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("RULING",), ()),
    (("STATUS",), ("operator-capture",)),
)
Reader = ProtocolLedgerRowsReader | None


def bus_relevant_rows(
    reader: ProtocolLedgerRowsReader | None = None,
    *,
    kinds: tuple[str, ...] = (),
    lanes: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The reader node's window, narrowed to the rows the capture reads; no reader: the subprocess reader."""
    lines = (reader or SubprocessLedgerRowsReader(os.environ)).rows(
        reader=READER, window_hours=WINDOW_HOURS, kinds=kinds, lanes=lanes
    )
    return tuple(line for line in lines if any(n in line for n in NEEDLES))


def relevant_rows(ledger_path: Path, *, archives: bool = True) -> tuple[str, ...]:
    paths: list[Path] = []
    if archives:
        archive_dir = ledger_path.parent / "archive"
        if archive_dir.is_dir():
            paths.extend(sorted(archive_dir.glob("*.md")))
    paths.append(ledger_path)
    rows: list[str] = []
    for path in paths:
        with path.open(encoding="utf-8", errors="replace") as handle:
            rows.extend(
                line.rstrip("\n") for line in handle if any(n in line for n in NEEDLES)
            )
    return tuple(rows)


def rows_for(ledger_path: Path | None, reader: Reader = None) -> tuple[str, ...]:
    """The serve process's own ledger file when it names one, else the reader node's window.

    An unread window raises ``OSError``, as an unreadable file does, so a caller answers unknown, never none.
    """
    try:
        if ledger_path is not None:
            return relevant_rows(ledger_path)
        return bus_relevant_rows(reader)
    except LedgerReadError as exc:
        raise OSError(str(exc)) from exc


def prior_rows(
    ledger_path: Path | None, reader: Reader = None
) -> tuple[str, ...] | None:
    """The rows a drift check compares against; ``None`` when they were not read, which is not "none"."""
    if ledger_path is not None:
        try:
            return relevant_rows(ledger_path)
        except OSError:
            return None
    deadline = time.monotonic() + DRIFT_READ_LIMIT_S
    rows: list[str] = []
    for kinds, lanes in _DRIFT_READS:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            with read_time_limit(remaining):
                rows.extend(bus_relevant_rows(reader, kinds=kinds, lanes=lanes))
        except LedgerReadError:
            return None
    return tuple(rows)


__all__ = [
    "DRIFT_READ_LIMIT_S",
    "NEEDLES",
    "READER",
    "WINDOW_HOURS",
    "Reader",
    "bus_relevant_rows",
    "prior_rows",
    "relevant_rows",
    "rows_for",
]
