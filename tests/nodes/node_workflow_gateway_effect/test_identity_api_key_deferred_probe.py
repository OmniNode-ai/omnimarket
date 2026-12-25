# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26475: the key-table probe runs on the first API-key request, never at gateway build.

A gateway whose key store is unreachable still builds, so a request with no API key reaches authentication and is
refused there (401) instead of answering 503 for every caller. A probe failure is not cached: the next keyed request
probes again.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from omnimarket.nodes.node_workflow_gateway_effect.handlers.identity_api_key_postgres import (
    DeferredApiKeyTenantIdentity,
    PostgresApiKeyTenantIdentity,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_store import (
    WorkflowStoreUnavailableError,
)

pytestmark = pytest.mark.unit

HEADER = "x-api-key"
PREFIX = "onxk_"


class _Pool:
    def __init__(self, *, down: bool) -> None:
        self.down = down
        self.probes = 0

    async def fetch(self, sql: str, *args: object) -> list[object]:
        self.probes += 1
        if self.down:
            raise WorkflowStoreUnavailableError("ConnectionRefusedError")
        return []

    async def fetchrow(self, sql: str, *args: object) -> None:
        return None


def _deferred(pool: _Pool) -> DeferredApiKeyTenantIdentity:
    return DeferredApiKeyTenantIdentity(
        pool=cast(Any, pool), header=HEADER, prefix=PREFIX
    )


async def test_a_request_without_a_key_never_probes_the_store() -> None:
    pool = _Pool(down=True)
    identity = _deferred(pool)
    assert await identity.resolve({}) is None
    assert await identity.resolve({HEADER: ""}) is None
    assert pool.probes == 0


async def test_a_probe_failure_is_raised_and_not_cached() -> None:
    pool = _Pool(down=True)
    identity = _deferred(pool)
    with pytest.raises(WorkflowStoreUnavailableError):
        await identity.resolve({HEADER: "onxk_a"})
    pool.down = False
    assert await identity.resolve({HEADER: "onxk_a"}) is None
    assert pool.probes == 2


async def test_a_successful_probe_binds_the_real_resolver_once() -> None:
    pool = _Pool(down=False)
    identity = _deferred(pool)
    await identity.resolve({HEADER: "onxk_a"})
    await identity.resolve({HEADER: "onxk_b"})
    assert pool.probes == 1
    assert isinstance(identity.bound, PostgresApiKeyTenantIdentity)
