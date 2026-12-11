# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27443: the publisher-malformed command terminal leaves no row in the real budget readings table.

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
from omnimarket.projection.envelope import is_command_refusal_terminal
from tests.test_omn21326_delegation_budget_readings_real_postgres import (
    _SCHEMA,
    _connect_or_skip,
    _scoped,
    _setup,
)
from tests.test_omn27370_budget_readings_failed_terminals import (
    _refused_before_dispatch,
)
from tests.test_omn27443_delegate_skill_failed_consumers import (
    RECORDED_PAYLOAD,
    _kernel_seam_delivery,
)


@pytest.mark.integration
async def test_real_postgres_holds_the_delegation_row_and_none_for_the_refusal() -> (
    None
):
    conn, _ = await _connect_or_skip()
    try:
        await _setup(conn)
        # The recorded refusal is skipped by name before any write is bound.
        assert is_command_refusal_terminal(_kernel_seam_delivery(RECORDED_PAYLOAD))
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
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()
