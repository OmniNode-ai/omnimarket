# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger file becomes a read-only export of the database (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: the file is generated from the database so old readers keep working; it is
read-only and has one writer, the exporter. The exporter appends the rows above its watermark in sequence
order, replaces the file (the symlink's target, never the link) with mode 0400 under the file judge's own
lock, and never exports a row twice.
"""

from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    ExportWatermarkMissingError,
    LedgerExporter,
    ledger_lock_path,
)

pytestmark = pytest.mark.unit

HEADER = (
    "# ledger\n\n2026-12-05T10:00:00Z | STATUS | lane=old | ticket=OMN-1 | earlier\n"
)


class _Rows:
    def __init__(self, rows: list[tuple[int, str]]) -> None:
        self.rows = rows
        self.asked: list[int] = []

    def rows_after(self, seq: int, limit: int) -> list[tuple[int, str]]:
        self.asked.append(seq)
        return [row for row in self.rows if row[0] > seq][:limit]

    def head(self) -> int:
        return max((seq for seq, _ in self.rows), default=0)


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    state = tmp_path / "state"
    state.mkdir()
    target = state / "ledger.md"
    target.write_text(HEADER, encoding="utf-8")
    link = tmp_path / "docs-ledger.md"
    link.symlink_to(target)
    return link, target


def test_the_export_appends_rows_above_the_watermark_read_only(tmp_path: Path) -> None:
    link, target = _setup(tmp_path)
    rows = _Rows(
        [
            (10, "2026-12-05T22:00:00Z | STATUS | lane=a | ticket=OMN-2 | one"),
            (11, "2026-12-05T22:00:01Z | STATUS | lane=b | ticket=OMN-3 | two\n  more"),
        ]
    )
    exporter = LedgerExporter(rows, link)
    exporter.init_watermark(9)

    assert exporter.export_once() == 2

    assert link.is_symlink()
    text = target.read_text(encoding="utf-8")
    assert text == HEADER + rows.rows[0][1] + "\n" + rows.rows[1][1] + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o400
    assert exporter.watermark() == 11
    assert exporter.export_once() == 0
    assert target.read_text(encoding="utf-8") == text


def test_the_watermark_file_is_owner_only(tmp_path: Path) -> None:
    link, _ = _setup(tmp_path)
    exporter = LedgerExporter(_Rows([]), link)
    exporter.init_watermark(9)

    assert stat.S_IMODE(exporter.watermark_path.stat().st_mode) == 0o600


def test_an_export_with_no_watermark_refuses_rather_than_guess(tmp_path: Path) -> None:
    link, _ = _setup(tmp_path)
    with pytest.raises(ExportWatermarkMissingError):
        LedgerExporter(_Rows([]), link).export_once()


def test_the_export_waits_for_the_file_judges_lock(tmp_path: Path) -> None:
    link, target = _setup(tmp_path)
    lock = ledger_lock_path(link)
    assert lock.parent == target.parent / ".ledger_locks"
    lock.parent.mkdir(exist_ok=True)
    exporter = LedgerExporter(
        _Rows([(5, "2026-12-05T22:00:00Z | STATUS | lane=a | ticket=OMN-2 | one")]),
        link,
        lock_wait_s=0.2,
    )
    exporter.init_watermark(4)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert exporter.export_once() == 0
        assert target.read_text(encoding="utf-8") == HEADER
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert exporter.export_once() == 1
