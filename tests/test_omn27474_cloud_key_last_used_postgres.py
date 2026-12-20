# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 r6 G7 on real Postgres: a cloud run's terminal moves its key.

The terminal is the canonical delegation terminal as a cloud run on dev
publishes it (2026-12-19): the key named only on ``escalation_history``.
Runs only against the governed database named by INTEGRATION_POSTGRES_*
(see tests/test_omn16316_real_postgres_tenant_credentials_write_path.py);
a skip is not proof.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from omnimarket.events.topics import (
    DELEGATION_COMPLETED_TOPIC_V1,
    DELEGATION_FAILED_TOPIC_V1,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn16316_real_postgres_tenant_credentials_write_path import (
    BYOK_TENANT,
    TOPIC_REGISTERED,
    _provisioned_runner,
)

T1 = "2026-12-19T01:34:50.624085+00:00"
T0 = "2026-12-18T01:34:50+00:00"


def _meta(topic: str, offset: int) -> MessageMeta:
    return MessageMeta(
        partition=0, offset=offset, fallback_id=f"omn27474-{offset}", topic=topic
    )


async def _register(runner: Any, ref: str) -> None:
    assert await runner.project_event(
        TOPIC_REGISTERED,
        {
            "tenant_id": BYOK_TENANT,
            "provider": "openrouter",
            "name": ref,
            "api_key_ref": ref,
        },
        _meta(TOPIC_REGISTERED, 1),
    )


async def _last_used(conn: Any, ref: str) -> datetime | None:
    return await conn.fetchval(
        "SELECT last_used_at FROM tenant_inference_credentials WHERE api_key_ref = $1",
        ref,
    )


def _canonical(cid: str, at: str, *refs: str) -> dict[str, Any]:
    return {
        "correlation_id": cid,
        "credential_source": "customer_key",
        "cost_tier_name": "tenant_overlay",
        "tenant_id": BYOK_TENANT,
        "escalation_history": [
            {"model_used": "vendor/model-c", "secret_ref": ref} for ref in refs
        ],
        "_envelope_timestamp": at,
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_postgres_cloud_terminal_moves_its_key_forward_only() -> None:
    async with _provisioned_runner() as (runner, conn, _schema):
        used = f"cred_{BYOK_TENANT}_openrouter_{'f' * 32}"
        idle = f"cred_{BYOK_TENANT}_openrouter_{'9' * 32}"
        for ref in (used, idle):
            await _register(runner, ref)
        assert await _last_used(conn, used) is None

        await runner.project_event(
            DELEGATION_COMPLETED_TOPIC_V1,
            _canonical("c0ffee00-0000-4000-8000-000000000011", T1, used),
            _meta(DELEGATION_COMPLETED_TOPIC_V1, 2),
        )
        assert await _last_used(conn, used) == datetime.fromisoformat(T1)
        assert await _last_used(conn, idle) is None

        # an older failed terminal of the same key never lowers the time
        await runner.project_event(
            DELEGATION_FAILED_TOPIC_V1,
            _canonical("c0ffee00-0000-4000-8000-000000000012", T0, used),
            _meta(DELEGATION_FAILED_TOPIC_V1, 3),
        )
        assert await _last_used(conn, used) == datetime.fromisoformat(T1)
