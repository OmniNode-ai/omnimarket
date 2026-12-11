# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27370: a refused_before_dispatch terminal is stored once by the real SQL write path.

Same throwaway schema and skip rule as the OMN-21326 real-Postgres proof
(it needs INTEGRATION_POSTGRES_PASSWORD and a reachable database).
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_projection_delegation_budget_readings.handlers.handler_delegation_budget_readings_writer import (
    _UPSERT,
    _bind,
    event_from_delivery,
)
from omnimarket.nodes.node_projection_delegation_budget_readings.handlers.handler_projection_delegation_budget_readings import (
    HandlerProjectionDelegationBudgetReadings,
)
from omnimarket.nodes.node_projection_delegation_budget_readings.models import (
    ModelDelegationBudgetReadingProjectionRequest,
)
from tests.test_omn21326_delegation_budget_readings_real_postgres import (
    _SCHEMA,
    _connect_or_skip,
    _scoped,
    _setup,
)
from tests.test_omn27370_budget_readings_failed_terminals import (
    REFUSED_ID,
    _refused_before_dispatch,
)


@pytest.mark.integration
async def test_real_postgres_stores_a_refused_before_dispatch_terminal_once() -> None:
    conn, _ = await _connect_or_skip()
    try:
        await _setup(conn)
        row = (
            HandlerProjectionDelegationBudgetReadings()
            .handle(
                ModelDelegationBudgetReadingProjectionRequest(
                    event=event_from_delivery(_refused_before_dispatch())
                )
            )
            .row
        )
        assert await conn.fetch(_scoped(_UPSERT), *_bind(row))
        count = f"SELECT count(*) FROM {_SCHEMA}.delegation_budget_readings"
        assert await conn.fetchval(count) == 1
        status = (
            f"SELECT status FROM {_SCHEMA}.delegation_budget_readings "
            "WHERE correlation_id = $1"
        )
        assert await conn.fetchval(status, REFUSED_ID) == "failed"
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()
