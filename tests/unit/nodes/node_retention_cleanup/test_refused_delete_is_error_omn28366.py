# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28366: a keep rule the database refuses is an error, not a clean run.

The recorded failure: a declared 7 day rule stood on a table that kept 96.8
million rows. A refused DELETE was written into the table's own result and the
run still answered ``ok``, so nothing raised an alarm.
"""

from __future__ import annotations

import importlib
import logging
from types import TracebackType
from typing import Any

import pytest

from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_retention_cleanup as mod,
)

psycopg2 = importlib.import_module("psycopg2")

pytestmark = pytest.mark.unit

_TABLE = "omninode_internal.consumer_flow_windows"
_REFUSAL = "permission denied for table consumer_flow_windows"


class _Cursor:
    rowcount = 0

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        if "DELETE" in str(query):
            raise RuntimeError(_REFUSAL)


class _Connection:
    autocommit = True

    def cursor(self) -> _Cursor:
        return _Cursor()

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.mark.parametrize("batch_size", [0, 100])
def test_a_refused_delete_is_an_error_that_names_the_table(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    batch_size: int,
) -> None:
    target = mod.RetentionTarget(
        schema_name="omninode_internal",
        table="consumer_flow_windows",
        column="window_start",
        retention_days=7,
        batch_size=batch_size,
        batch_order_column="projection_cursor" if batch_size else "",
    )
    monkeypatch.setattr(psycopg2, "connect", lambda *_a, **_k: _Connection())
    monkeypatch.setattr(mod, "_RETENTION_TARGETS", [target])

    with caplog.at_level(logging.WARNING):
        result = mod.NodeRetentionCleanup().handle(
            mod.RetentionCleanupRequest(db_url="postgresql://unused/db")
        )

    assert result.status == mod.EnumCleanupStatus.ERROR
    assert _TABLE in result.message
    assert mod.failed_entries(result) == [{"name": _TABLE, "status": "error"}]
    assert _TABLE in caplog.text
    assert _REFUSAL in caplog.text
