# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24874: the upsert itself keeps a stored experiment label, so two racing terminals cannot rewrite it.

R8 alternates between pass and fail on the dev runtime (failed 2026-12-11T10:42:10Z and 11:55:09Z with the
synthetic row read as organic, runs up by 2 and tokens up by 1053 against the organic run's 644; passed at
08:12, 08:23 and 08:55 in between). A read-then-write keep step misses a terminal handled while the other is
between its read and its write, so the guard must be part of the ``ON CONFLICT DO UPDATE`` statement.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)


async def _upsert_sql(table_is_delegation: bool) -> str:
    runner = DelegationProjectionRunner()
    db = MagicMock(spec=AsyncpgAdapter)
    db.execute = AsyncMock(return_value=[])
    runner.db_for = MagicMock(return_value=db)  # type: ignore[method-assign]
    table = runner._table_delegation if table_is_delegation else "other_table"
    row: dict[str, Any] = {"correlation_id": "c1", "data_source": "real"}
    await runner._dynamic_upsert(
        table=table, conflict_key="correlation_id", row=row, tenant="t"
    )
    return str(db.execute.await_args.args[0])


@pytest.mark.unit
async def test_delegation_upsert_keeps_a_stored_experiment_against_real() -> None:
    sql = await _upsert_sql(True)
    update_arm = sql.split("DO UPDATE SET", 1)[1]
    assert "data_source = CASE" in update_arm
    assert "'experiment'" in update_arm
    assert "data_source = EXCLUDED.data_source" not in update_arm


@pytest.mark.unit
async def test_other_tables_keep_the_plain_overwrite() -> None:
    sql = await _upsert_sql(False)
    assert "data_source = EXCLUDED.data_source" in sql
