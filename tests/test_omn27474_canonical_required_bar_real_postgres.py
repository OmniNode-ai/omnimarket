# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 r6 AC27 (G3): a canonical terminal's required_quality_bar lands in delegation_events.required_bar.

Real-Postgres twin of tests/unit/delegation/test_canonical_required_bar_omn27474.py, through the live migration set
and DelegationProjectionRunner.project_event(), so the NUMERIC(5, 3) column's type is enforced. The database is the
INTEGRATION_POSTGRES_* one CI configures; the module skips without a configured, reachable server.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
)
from tests.test_omn18928_terminal_outcome_projection_real_postgres import (
    _quota_terminal,
    _wire,
)

_SELECT = "SELECT required_bar FROM delegation_events WHERE correlation_id = $1"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extra", "stored"),
    [
        ({"required_quality_bar": 0.7}, Decimal("0.700")),
        ({"required_bar": 0.6, "required_quality_bar": 0.7}, Decimal("0.600")),
        ({}, None),
    ],
)
async def test_canonical_terminal_stores_its_required_bar(
    extra: dict[str, float], stored: Decimal | None
) -> None:
    payload = dict(_wire(_quota_terminal()))
    payload.pop("required_bar", None)
    payload.pop("required_quality_bar", None)
    payload.update(extra)
    cid = str(payload["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegation_failed,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["required_bar"] == stored
