# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474: a cost finer than six decimals is stored, not refused.

``savings_estimates`` holds its money in ``NUMERIC(18, 6)`` under
``CHECK (savings_usd = cloud_cost_usd - local_cost_usd)``. A delegation whose
measured cost ended in a five at the seventh decimal broke that check, and the
writer retried the same event until its process exited.

The unit case drives the two amounts through the rounding Postgres applies. The
integration case drives the same terminal through the real
``SavingsProjectionRunner`` write against a migrated Postgres: the owned
cluster whose address the fixture publishes as ``INTEGRATION_POSTGRES_DSN``.
"""

from __future__ import annotations

import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from omnimarket.nodes.node_projection_savings.handlers.handler_savings import (
    SavingsProjectionRunner,
)
from omnimarket.nodes.node_projection_savings.savings_amounts import (
    stored_savings_amounts,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.test_omn18147_delegation_completed_using_rls import (
    local_postgres as local_postgres,
)
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    CANONICAL_TOPIC,
    FIRST,
    RUN,
    _canonical_payload,
    _provisioned_runner,
)
from tests.test_omn21015_run_savings_real_postgres import (
    integration_postgres_dsn as integration_postgres_dsn,
)
from tests.test_omn21015_run_savings_real_postgres import postgres as postgres

# Seven decimals ending in five: the column rounds this cost up, and rounds the
# saving taken from it up too.
_TIE_COST = 0.0000125


def _as_stored(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("local", "cloud"),
    [
        ("0.0000125", "0.000100"),
        ("0.0000679", "0.0052418"),
        ("0.00000045", "0.00000095"),
        ("0", "0.003398"),
    ],
)
def test_stored_amounts_keep_the_table_rule(local: str, cloud: str) -> None:
    stored_local, stored_cloud, savings = stored_savings_amounts(
        Decimal(local), Decimal(cloud)
    )

    assert _as_stored(savings) == _as_stored(stored_cloud) - _as_stored(stored_local)
    assert stored_local == _as_stored(Decimal(local))
    assert stored_cloud == _as_stored(Decimal(cloud))


class _RecordingAdapter:
    """Holds the parameters of the writer's INSERT; no stored run exists yet."""

    def __init__(self) -> None:
        self.inserted: tuple[object, ...] = ()

    async def execute(self, sql: str, *params: object, **_kwargs: object) -> list[Any]:
        if "INSERT INTO savings_estimates" in sql:
            self.inserted = params
        return []


@pytest.mark.unit
async def test_writer_binds_amounts_the_table_accepts() -> None:
    payload = _canonical_payload(FIRST) | {
        "cumulative_attempt_cost": _TIE_COST,
        "final_attempt_cost": _TIE_COST,
    }
    runner = SavingsProjectionRunner()
    adapter = _RecordingAdapter()
    runner._db = adapter  # type: ignore[assignment]

    async def _house_tenant(_data: dict[str, object]) -> str:
        return str(HOUSE_TENANT_UUID)

    runner._resolve_row_tenant = _house_tenant  # type: ignore[assignment]

    assert await runner.project_event(
        CANONICAL_TOPIC,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id=RUN, topic=CANONICAL_TOPIC),
    )

    local, cloud, savings = (
        _as_stored(Decimal(str(value))) for value in adapter.inserted[4:7]
    )
    assert savings == cloud - local


@pytest.mark.integration
async def test_tie_cost_terminal_is_written(integration_postgres_dsn: str) -> None:
    payload = _canonical_payload(FIRST) | {
        "cumulative_attempt_cost": _TIE_COST,
        "final_attempt_cost": _TIE_COST,
    }

    assert os.environ["INTEGRATION_POSTGRES_DSN"] == integration_postgres_dsn

    async with _provisioned_runner(integration_postgres_dsn) as (runner, conn):
        assert await runner.project_event(
            CANONICAL_TOPIC,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=RUN, topic=CANONICAL_TOPIC),
        )
        row = await conn.fetchrow(
            "SELECT local_cost_usd, cloud_cost_usd, savings_usd "
            "FROM savings_estimates WHERE session_id = $1",
            RUN,
        )

    assert row is not None
    assert row["local_cost_usd"] == Decimal("0.000013")
    assert row["savings_usd"] == row["cloud_cost_usd"] - row["local_cost_usd"]
