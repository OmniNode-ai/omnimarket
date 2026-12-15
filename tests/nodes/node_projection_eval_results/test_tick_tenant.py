# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime tick carries no tenant stamp, and the writer then reads the house tenant as a uuid.

The tenant projection writer went live on the lab lane and every tick raised "badly formed
hexadecimal UUID": the house-tenant fallback for ``eval_item_scores`` was the slug, though the
table's ``tenant_id`` column is UUID, and ``_default_tenant`` parses it as one.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from omnimarket.nodes.node_projection_eval_results.models.model_eval_projection_io import (
    TOPIC_TICK,
)
from omnimarket.projection.handler_shim import INJECTED_ENVELOPE_TIMESTAMP_KEY
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.nodes.node_projection_eval_results.support import (
    MemoryStore,
    make_writer,
)

pytestmark = pytest.mark.unit

# The shape ModelRuntimeTick serializes to on onex.intent.platform.runtime-tick.v1: no tenant key.
RECORDED_TICK: dict[str, Any] = {
    "now": "2026-12-13T03:40:00+00:00",
    "tick_id": "6f1d0c52-0f0a-4d57-9a4e-2f4f5f0e7a11",
    "sequence_number": 4821,
    "scheduled_at": "2026-12-13T03:40:00+00:00",
    "correlation_id": "0b7f0a5e-6c1f-4c55-8d63-3a9f0a1f2b22",
    "scheduler_id": "runtime-scheduler",
    "tick_interval_ms": 1000,
}


class TenantRecordingStore(MemoryStore):
    tenants: list[str]

    async def snapshot_inputs(self, tenant_id: str) -> Any:
        self.__dict__.setdefault("tenants", []).append(tenant_id)
        return await super().snapshot_inputs(tenant_id)


async def test_a_recorded_tick_with_no_tenant_stamp_reads_the_house_tenant_as_a_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_TENANT_ID", "")
    store = TenantRecordingStore()
    writer, published = make_writer(store)
    payload = {**RECORDED_TICK, INJECTED_ENVELOPE_TIMESTAMP_KEY: RECORDED_TICK["now"]}
    outcome = await writer._project(
        TOPIC_TICK,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id="", topic=TOPIC_TICK),
    )
    assert outcome["snapshot"]["published"] is True
    assert len(published) == 1
    assert [UUID(t) for t in store.__dict__["tenants"]] == [HOUSE_TENANT_UUID]
