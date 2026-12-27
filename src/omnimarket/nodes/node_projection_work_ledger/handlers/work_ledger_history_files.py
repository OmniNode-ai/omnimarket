# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The markdown ledger's files in file order: archive splits by date, then the live file (OMN-21947).

Reads text only. A row is what ``split_ledger_rows`` calls a row, so the row identity is the
one the parity check and the projection already share. Line numbers are ``str.splitlines()``
numbers, the numbers a ``<ledger>:<line>`` citation uses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from omnimarket.handlers.work_ledger_text import (
    roll_headers,
    split_ledger_rows_with_lines,
)

LIVE_KEY = "live"
SPLIT_GLOB = "ROLLING_WORK_LEDGER_*-split.md"
# A row written before the ``<stamp> | TYPE`` grammar: a bullet or a bare date line.
_HEAD_ROW_START = re.compile(r"^(?:- )?\d{4}-\d{2}-\d{2}T")
# Such a row's stamp as it was typed: ``x`` or ``?`` for an unknown digit, a leading ``~``,
# no seconds, a numeric offset, or no time at all.
_HEAD_STAMP = re.compile(
    r"^(?:- )?(?P<day>\d{4}-\d{2}-\d{2})T~?"
    r"(?:(?P<hour>[0-9x?]{2}):?(?P<minute>[0-9x?]{2})(?::(?P<second>[0-9x?]{2}))?"
    r"(?P<zone>Z|[+-]\d{2}:?\d{2})?)?"
)


def head_row_stamp(raw_row: str) -> datetime:
    """The UTC instant of a pre-grammar row; an unknown digit reads 0, no time reads midnight."""
    found = _HEAD_STAMP.match(raw_row)
    if found is None:
        raise ValueError(f"not a dated row: {raw_row[:40]!r}")
    day = datetime.strptime(found["day"], "%Y-%m-%d").replace(tzinfo=UTC)
    hour, minute, second = (
        int((found[part] or "00").replace("x", "0").replace("?", "0"))
        for part in ("hour", "minute", "second")
    )
    if hour > 23 or minute > 59 or second > 59:
        return day
    zone = found["zone"]
    offset = UTC
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        delta = timedelta(hours=int(zone[1:3]), minutes=int(zone[-2:]))
        offset = timezone(sign * delta)
    return day.replace(
        hour=hour, minute=minute, second=second, tzinfo=offset
    ).astimezone(UTC)


def _head_rows(text: str, end: int) -> list[tuple[int, int, str]]:
    """``(first_line, last_line, raw_row)`` of the dated rows in the first ``end`` lines.

    Lines before the first dated one are the split's own header. A heading, a roll
    comment or a rule closes the row before it and belongs to none.
    """
    spans: list[list[int]] = []
    rows: list[list[str]] = []
    open_row = False
    for index, line in enumerate(text.splitlines()[:end]):
        if _HEAD_ROW_START.match(line):
            rows.append([line])
            spans.append([index + 1, index + 1])
            open_row = True
        elif line.startswith(("## ", "<!--")) or line.strip() == "---":
            open_row = False
        elif open_row and line.strip():
            rows[-1].append(line)
            spans[-1][1] = index + 1
    return [
        (span[0], span[1], "\n".join(row).strip())
        for span, row in zip(spans, rows, strict=True)
    ]


@dataclass(frozen=True)
class LedgerFileRow:
    file_key: str
    first_line: int
    last_line: int
    raw_row: str

    @property
    def stamp(self) -> datetime:
        return datetime.strptime(self.raw_row[:20], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )


@dataclass(frozen=True)
class LedgerRollBlock:
    """One roll: ``entries`` rows moved from the head of the live file into a split."""

    file_key: str
    first_row_line: int
    rolled_at: datetime
    entries: int


@dataclass(frozen=True)
class LedgerHistory:
    """Every row in file order, the roll blocks in order, and the live file's own header."""

    live_name: str
    rows: tuple[LedgerFileRow, ...]
    blocks: tuple[LedgerRollBlock, ...]
    live_preamble_lines: int
    head_rows: tuple[LedgerFileRow, ...] = ()
    """The pre-grammar rows at the head of each split, in file order; no citation reads them."""


def read_ledger_history(ledger: Path, archive_dir: Path | None) -> LedgerHistory:
    """Archive splits sorted by name (the roll date), then the live file."""
    paths: list[tuple[str, Path]] = []
    if archive_dir is not None:
        paths.extend((p.name, p) for p in sorted(archive_dir.glob(SPLIT_GLOB)))
    paths.append((LIVE_KEY, ledger))
    rows: list[LedgerFileRow] = []
    blocks: list[LedgerRollBlock] = []
    preamble = 0
    head: list[LedgerFileRow] = []
    for key, path in paths:
        text = path.read_text(encoding="utf-8")
        found = split_ledger_rows_with_lines(text)
        rows.extend(LedgerFileRow(key, first, last, raw) for first, last, raw in found)
        if key == LIVE_KEY:
            preamble = (found[0][0] - 1) if found else len(text.splitlines())
            continue
        end = found[0][0] - 1 if found else len(text.splitlines())
        head.extend(
            LedgerFileRow(key, first, last, raw)
            for first, last, raw in _head_rows(text, end)
        )
        blocks.extend(
            LedgerRollBlock(key, line, at, count)
            for line, at, count in roll_headers(text)
        )
    return LedgerHistory(
        live_name=ledger.name,
        rows=tuple(rows),
        blocks=tuple(blocks),
        live_preamble_lines=preamble,
        head_rows=tuple(head),
    )


__all__ = [
    "LIVE_KEY",
    "LedgerFileRow",
    "LedgerHistory",
    "LedgerRollBlock",
    "head_row_stamp",
    "read_ledger_history",
]
