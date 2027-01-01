# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: the ledger database joins the size reading, judged by a settings record."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.declared_table_sizes import read_declared_table_sizes
from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    judge_declared_database_sizes,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_database_sweep/contract.yaml"
)
_ENV = {
    "OMNIDASH_ANALYTICS_DB_URL": "postgresql://r@db.invalid/a",
    "OMNINODE_INTERNAL_DB_URL": "postgresql://r@db.invalid/i",
    "OMNIBASE_INFRA_DB_URL": "postgresql://r@db.invalid/l",
}
# Small stand-in numbers: the test proves the record decides, not any one figure.
_RECORD = {"limit_bytes": 120, "alert_bytes": 100, "keep_days": 14}


class _Cursor:
    def __init__(self, size: int) -> None:
        self.size = size

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: str, params: object = None) -> None:
        return None

    def fetchall(self) -> list[tuple[str, str, int, int, int]]:
        # Table, index and overflow bytes of one table, adding up to the size.
        return [("public", "event_ledger", self.size - 2, 1, 1)]


class _Connection:
    def __init__(self, size: int) -> None:
        self.size = size

    def set_session(self, *, readonly: bool) -> None:
        assert readonly

    def cursor(self) -> _Cursor:
        return _Cursor(self.size)

    def close(self) -> None:
        return None


def _ledger(size: int, record: object) -> Any:
    asked: list[str] = []

    def reader(overlay_id: str) -> object:
        asked.append(overlay_id)
        if isinstance(record, Exception):
            raise record
        return record

    sizes = read_declared_table_sizes(
        environ=_ENV, connect=lambda _dsn: _Connection(size)
    )
    (ledger,) = judge_declared_database_sizes(sizes, reader)
    assert ledger.database == "ledger"
    assert asked == ["ledger_database_size"]
    return ledger


def test_contract_declares_the_ledger_database_and_no_number() -> None:
    block = yaml.safe_load(_CONTRACT.read_text())["table_size_read"]
    (ledger,) = [d for d in block["databases"] if d["name"] == "ledger"]
    assert ledger == {
        "name": "ledger",
        "database_url_secret_ref": "env:OMNIBASE_INFRA_DB_URL",
        "size_limit_overlay_id": "ledger_database_size",
    }


@pytest.mark.parametrize(
    ("size", "alarm"),
    [
        (99, ""),
        (100, "database-size-over-alert"),
        (119, "database-size-over-alert"),
        (120, "database-size-over-limit"),
    ],
)
def test_the_record_decides_the_alarm(size: int, alarm: str) -> None:
    ledger = _ledger(size, _RECORD)
    assert ledger.size_alarm == alarm
    assert ledger.database_bytes == size
    assert ledger.size_limit.keep_days == 14


@pytest.mark.parametrize(
    "record",
    [
        None,
        {"limit_bytes": 120},
        {"limit_bytes": 100, "alert_bytes": 120, "keep_days": 14},
        {"limit_bytes": 120, "alert_bytes": 100, "keep_days": 0},
        RuntimeError("store down"),
    ],
)
def test_a_missing_or_bad_record_is_an_alarm_never_a_default(record: object) -> None:
    ledger = _ledger(5, record)
    assert ledger.size_alarm == "database-size-limit-unread"
    assert ledger.size_limit is None
    assert ledger.database_bytes == 5
