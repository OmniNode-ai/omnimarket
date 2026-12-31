# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279: three ended code jobs through one writer against a throwaway broker.

Runs only when ``ONEX_TEST_THROWAWAY_KAFKA_BROKER`` names a broker made for the
run; never point it at a shared one. The store is the same double as in the
unit cases: what is measured here is the real producer across event loops.
"""

from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    HandlerDelegationCapabilityMapWriter,
)
from omnimarket.topic_namespace import apply_topic_namespace
from tests.nodes.node_projection_delegation_capability_map.test_code_job_producer_release import (
    _RETURNS_WITHIN_S,
    _within_bound,
    _writer,
)
from tests.nodes.node_projection_delegation_capability_map.test_code_job_size_band import (
    _Store,
)

_THROWAWAY_BROKER_ENV = "ONEX_TEST_THROWAWAY_KAFKA_BROKER"


@pytest.mark.kafka
@pytest.mark.integration
def test_code_job_three_deliveries_against_a_throwaway_broker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = os.environ.get(_THROWAWAY_BROKER_ENV, "").strip()
    if not broker:
        pytest.skip(f"{_THROWAWAY_BROKER_ENV} names no throwaway broker")
    monkeypatch.setattr(
        HandlerDelegationCapabilityMapWriter,
        "kafka_bootstrap_servers",
        property(lambda _: broker),
    )
    writer = _writer(_Store())
    run = uuid4().hex
    ids = [f"{run}-{n}" for n in range(3)]
    results = [_within_bound(writer, cid) for cid in ids]
    assert [r["rows_upserted"] for r in results] == [1, 1, 1]

    exposure = writer._code_jobs_exposure
    assert exposure is not None

    async def read_back() -> set[str]:
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            apply_topic_namespace(exposure.topic),
            bootstrap_servers=broker,
            auto_offset_reset="earliest",
        )
        await consumer.start()
        seen: set[str] = set()
        try:
            async with asyncio.timeout(_RETURNS_WITHIN_S):
                async for message in consumer:
                    seen |= {cid for cid in ids if cid.encode() in message.value}
                    if len(seen) == len(ids):
                        break
        finally:
            await consumer.stop()
        return seen

    assert asyncio.run(read_back()) == set(ids)
