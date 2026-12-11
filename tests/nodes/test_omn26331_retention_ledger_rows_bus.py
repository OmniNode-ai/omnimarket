# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26331: ledger-detail retention reads the rows that cite a detail from the bus, never a file.

The contract's ``ledger-detail`` entry names a rows reader; the handler asks the rows loader for
the window the units span and keeps every unit a row cites. An unanswered read removes nothing.
"""

from __future__ import annotations

import datetime as dt
import os
from datetime import datetime
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_file_retention as mod,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    FileRetentionRequest,
    NodeFileRetention,
    load_file_policy,
)

_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_retention_cleanup/contract.yaml"
NOW = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.UTC)


def _old(path: Path, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("detail output\n", encoding="utf-8")
    stamp = (NOW - dt.timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def _entry() -> mod.FileRetentionEntry:
    return next(
        e for e in load_file_policy(_CONTRACT).entries if e.name == "ledger-detail"
    )


def _request(archive: Path) -> FileRetentionRequest:
    return FileRetentionRequest(
        entries=[_entry()],
        now=NOW,
        dry_run=False,
        host="h-test",
        archive_root=str(archive),
        synced_marker="test.synced",
    )


def test_ledger_detail_entry_names_a_rows_reader_and_no_ledger_file() -> None:
    entry = _entry()
    assert entry.ledger_rows_reader
    assert not any("docs/tracking" in p for p in entry.reference_paths)


def test_a_detail_cited_by_a_bus_row_stays_and_an_uncited_one_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "omni"))
    detail = tmp_path / "omni/.claude_scratch/ledger-detail"
    uncited = _old(detail / "query.AAAAAA", days=9)
    cited = _old(detail / "query.BBBBBB", days=9)
    asked: list[tuple[str, datetime]] = []

    def rows(reader: str, since: datetime, until: datetime | None = None, **_: object):
        asked.append((reader, since))
        return (f"2026-11-19T00:00:00Z | STATUS | detail={cited}",)

    archive = tmp_path / "archive-root"
    archive.mkdir()
    monkeypatch.setattr(mod, "_has_marker", lambda *_: True)
    result = NodeFileRetention(rows_reader=rows).handle(_request(archive))
    assert [i.status for i in result.items] == ["ok"], result
    assert not uncited.exists()
    assert cited.exists()
    assert asked
    assert asked[0][0] == _entry().ledger_rows_reader
    assert asked[0][1] <= NOW - dt.timedelta(days=9)


def test_an_unanswered_rows_read_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "omni"))
    detail = tmp_path / "omni/.claude_scratch/ledger-detail"
    unit = _old(detail / "query.AAAAAA", days=9)

    def rows(*_a: object, **_k: object):
        raise LedgerRowsUnreadableError("the rows loader did not answer")

    archive = tmp_path / "archive-root"
    archive.mkdir()
    monkeypatch.setattr(mod, "_has_marker", lambda *_: True)
    result = NodeFileRetention(rows_reader=rows).handle(_request(archive))
    assert [i.status for i in result.items] == ["error"], result
    assert "rows" in result.items[0].error
    assert unit.exists()


def _rows_citing_detail(
    reader: str, since: dt.datetime, until: dt.datetime | None = None
) -> tuple[str, ...]:
    return (f"{reader} row cites detail-abc.txt",)


def test_rows_handler_is_bound_by_the_node_contract_and_answers_from_rows(
    tmp_path: Path,
) -> None:
    import yaml

    from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_ledger_rows import (
        HandlerRetentionLedgerRows,
    )
    from omnimarket.nodes.node_retention_cleanup.models.model_retention_ledger_rows import (
        ModelRetentionLedgerRowsRequest,
    )

    routed = {
        h["handler"]["name"]
        for h in yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))[
            "handler_routing"
        ]["handlers"]
    }
    assert "HandlerRetentionLedgerRows" in routed

    unit = _old(tmp_path / "detail-abc.txt", 10)
    result = HandlerRetentionLedgerRows(_rows_citing_detail).handle(
        ModelRetentionLedgerRowsRequest(
            reader="retention-cleanup", files=(str(unit),), now=NOW
        )
    )
    assert result.cited_names == frozenset({"detail-abc.txt"})
    assert result.error == ""
