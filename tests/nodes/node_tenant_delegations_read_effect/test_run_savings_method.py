# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The served run row names how its savings figure was derived (OMN-17680).

The dashboard walkthrough asks the customer to confirm that the ``savings_method``
shown is honest: ``measured`` only for a measured run, ``estimated`` for an
estimate, and no label at all when the projection holds no savings row for the run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from omnimarket.handlers.tenant_projection_read.projection_reader import (
    RECENT_DELEGATIONS_FALLBACK_SQL,
    RECENT_DELEGATIONS_SQL,
)
from omnimarket.models.model_tenant_delegation_projection import (
    ModelDelegationRunRow,
)
from omnimarket.models.model_tenant_read_bus import (
    EnumTenantReadKind,
    ModelTenantReadCommand,
    ModelTenantReadCompleted,
)
from omnimarket.nodes.node_tenant_delegations_read_effect.handlers.handler_tenant_delegations_read_bus import (
    HandlerTenantDelegationsReadBus,
)
from tests.nodes.node_tenant_delegations_read_effect.test_bus_read import (
    InMemoryTenantProjectionReader,
)

pytestmark = pytest.mark.unit

TENANT = UUID("11111111-1111-1111-1111-111111111111")
CORRELATION = UUID("22222222-2222-2222-2222-222222222222")


def _row(run_id: str, method: str | None) -> ModelDelegationRunRow:
    return ModelDelegationRunRow(
        run_id=run_id,
        task_type="code_generation",
        model="m",
        quality_gate_passed=True,
        cost_usd=1.0,
        saved_usd=2.0,
        tokens=640,
        data_source="real",
        savings_method=method,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


async def test_served_run_carries_its_savings_method_and_never_invents_one() -> None:
    rows = (_row("a", "measured"), _row("b", "estimated"), _row("c", "unrecorded"))
    handler = HandlerTenantDelegationsReadBus(
        reader=InMemoryTenantProjectionReader(runs={TENANT: rows})
    )
    command = ModelTenantReadCommand(
        correlation_id=CORRELATION,
        tenant_id=TENANT,
        kind=EnumTenantReadKind.DELEGATIONS,
        limit=5,
    )
    result = await handler.handle(command)
    assert isinstance(result, ModelTenantReadCompleted)
    served = {r["run_id"]: r for r in result.body["runs"]}
    assert served["a"]["savings_method"] == "measured"
    assert served["b"]["savings_method"] == "estimated"
    assert served["c"]["savings_method"] == "unrecorded"
    assert served["a"]["task_type"] == "code_generation"
    assert served["a"]["total_tokens"] == 640


def test_recent_runs_sql_selects_savings_method() -> None:
    # The fallback has no savings projection to read; the reader labels its rows
    # "unrecorded" rather than the query inventing a column.
    assert "AS savings_method" in RECENT_DELEGATIONS_SQL
    assert "savings_method" not in RECENT_DELEGATIONS_FALLBACK_SQL
