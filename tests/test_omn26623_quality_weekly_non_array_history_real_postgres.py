# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26623 on real Postgres: a row whose attempt_history is not an array
(an object, a string, a number, JSON null) must not stop the weekly
delegation-quality view from being read. WHICH DATABASE: the OMN-21970
module's postgres fixture.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from tests.test_omn21970_daily_and_cursor_real_postgres import (
    _Postgres,
    _provisioned,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres

pytestmark = pytest.mark.integration

_TENANT = UUID("0af28cd0-0654-42e0-a050-358ee8240940")
_AT = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
_ARRAY = '[{"model_id": "m", "attempt_kind": "first_try"}]'


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "history",
    ['{"model_id": "m"}', '"text"', "7", "null"],
    ids=["object", "string", "number", "json-null"],
)
async def test_a_non_array_attempt_history_is_left_out_of_the_weekly_view(
    postgres: _Postgres, history: str
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        for correlation_id, value in (("array-run", _ARRAY), ("other-run", history)):
            await admin.execute(
                "INSERT INTO delegation_events (correlation_id, tenant_id, "
                "task_type, delegated_to, model_name, attempt_history, "
                "created_at, written_at) "
                "VALUES ($1, $2, 'test', 'm', 'm', $3::jsonb, $4, $4)",
                correlation_id,
                _TENANT,
                value,
                _AT,
            )
        total = await admin.fetchval(
            f"SELECT total_runs FROM {schema}.projection_delegation_quality_weekly "
            "WHERE tenant_id = $1",
            _TENANT,
        )

    assert total == 1
