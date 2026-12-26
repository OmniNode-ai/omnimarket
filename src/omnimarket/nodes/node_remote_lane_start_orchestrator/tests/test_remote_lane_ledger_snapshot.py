# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger snapshot a lane start stages on its host: work-ledger reader rows, as a read-only tar.

The one member is named as the ledger, holds the reader's rows in time order with no row twice, is 0o444 with
the mtime of the injected clock, and no ledger file is opened.
"""

from __future__ import annotations

import base64
import io
import tarfile
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.handlers.ledger_rows_unreadable_error import (
    LedgerRowsUnreadableError,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.ledger_snapshot import (
    LedgerSnapshotError,
    ModelLedgerSnapshot,
    build_ledger_snapshot,
)

pytestmark = [pytest.mark.unit]

NOW = 1_700_000_000.0


def _members(b64: str) -> dict[str, bytes]:
    raw = base64.b64decode(b64, validate=True)
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for member in tar.getmembers():
            handle = tar.extractfile(member) if member.isfile() else None
            out[member.name] = handle.read() if handle is not None else b""
    return out


def _meta(b64: str) -> list[tuple[str, int, int]]:
    """(name, mode, mtime) of every member, in the order the tar holds them."""
    raw = base64.b64decode(b64, validate=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        return [(m.name, m.mode, int(m.mtime)) for m in tar.getmembers()]


CLAIM = "2023-11-14T00:00:00Z | CLAIM | lane=floor | run=alpha"
STATUS = "2023-11-14T00:05:00Z | STATUS | lane=floor | run=alpha"


class Rows:
    """The reader: durable rows for the call that names kinds, every row for the other."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self, reader: str, since: datetime, *, kinds: tuple[str, ...] = ()
    ) -> tuple[str, ...]:
        self.calls.append(kinds)
        return (CLAIM,) if kinds else (STATUS, CLAIM)


def test_rows_ship_once_in_time_order_and_no_file_is_opened(tmp_path: Path) -> None:
    rows = Rows()
    snap = build_ledger_snapshot(
        tmp_path / "floor.md", now=lambda: NOW, rows_reader=rows
    )

    assert isinstance(snap, ModelLedgerSnapshot)
    assert not (tmp_path / "floor.md").exists()
    assert snap.ledger == "floor.md"
    assert snap.archive_files == 0
    assert snap.tar_bytes == len(base64.b64decode(snap.content, validate=True))
    assert _meta(snap.content) == [("floor.md", 0o444, int(NOW))]
    assert _members(snap.content)["floor.md"] == f"{CLAIM}\n{STATUS}\n".encode()
    assert len(rows.calls) == 2
    assert "RULING" in rows.calls[0]
    with pytest.raises(ValidationError):
        snap.ledger = "other.md"


def test_a_reader_that_does_not_answer_is_a_snapshot_error(tmp_path: Path) -> None:
    def refuse(*_: object, **__: object) -> tuple[str, ...]:
        raise LedgerRowsUnreadableError("the rows loader exited 69")

    with pytest.raises(LedgerSnapshotError, match="exited 69"):
        build_ledger_snapshot(tmp_path / "floor.md", rows_reader=refuse)


@pytest.mark.parametrize(
    "name",
    [
        "sub/floor.md",  # a path separator
        "floor",  # without .md
        "floor.txt",
        ".md",
        " floor.md",
        "floor.md.bak",
    ],
)
def test_ledger_name_must_be_plain(tmp_path: Path, name: str) -> None:
    with pytest.raises(LedgerSnapshotError):
        build_ledger_snapshot(tmp_path / name, now=lambda: NOW)
