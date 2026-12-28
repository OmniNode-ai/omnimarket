# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The savings writer reads its aggregate views once per batch, not once per event (OMN-27064).

``SavingsProjectionRunner`` re-read both singleton aggregate views inside every
applied event, before the offset commit. Each read computes the views again, so
the database paid for them once per event however closely the events arrived.

These tests count the view reads for a batch of applied events delivered the way
the runtime delivery host delivers them, through ``project_runtime_event`` on the
runner the deployed writer wraps. The write and the tenant resolution are
stubbed; the republish path is the runner's own, and the interval comes from a
settings store the test declares.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_savings.handlers.handler_runtime_writer import (
    SavingsProjectionWriter,
)

pytestmark = pytest.mark.unit

TENANT_A = "820272f9-4aaf-5add-a2df-0af942852ab2"
TENANT_B = "1c0a7f6e-9d0b-5b43-8f5a-3e7b2a4c9d11"
BATCH = 5
#: Long enough that a whole batch lands inside one window.
STORED_INTERVAL_S = 0.5


class _Store:
    """A settings store holding one record of the republish interval."""

    async def read_current(self, overlay_id: str) -> dict[str, Any]:
        return {"document": {"interval_seconds": STORED_INTERVAL_S}}


class _Harness:
    """A savings runner whose applies are instant and whose view reads are counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            customer_path_settings, "declared_store_from_inputs", lambda *_: _Store()
        )
        #: The class the deployed writer wraps.
        runner: Any = SavingsProjectionWriter.runner_type(publish_fn=AsyncMock())
        self.runner = runner
        runner._db = AsyncMock()
        runner._connect_standalone_databases = AsyncMock()
        runner._close_standalone_databases = AsyncMock()
        self.reads: list[tuple[str, str]] = []
        self.published: list[tuple[str, str]] = []
        self.tenant = TENANT_A

        async def _execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            if "snapshot_grain" not in sql:
                return []
            self.reads.append((args[0], args[1]))
            return [{"snapshot_grain": args[0], "tenant_id": args[1]}]

        async def _publish(exposure: Any, **kwargs: Any) -> bool:
            self.published.append((exposure.topic, kwargs["tenant_id"]))
            return True

        async def _resolve(data: dict[str, Any]) -> str:
            return self.tenant

        async def _apply(*args: Any, **kwargs: Any) -> bool:
            return True

        runner._db.execute = _execute
        runner.publish_snapshot_delta = _publish
        runner._resolve_row_tenant = _resolve
        runner._apply_event = _apply

    @property
    def topic(self) -> str:
        return str(self.runner._topic_delegate_skill_completed)

    def views(self) -> int:
        return len(self.runner._aggregate_exposures)

    async def deliver(self, offset: int) -> None:
        meta = MessageMeta(
            topic=self.topic, partition=0, offset=offset, fallback_id=str(uuid4())
        )
        assert await self.runner.project_runtime_event(
            self.topic, {"correlation_id": str(uuid4())}, meta
        )


@pytest.mark.asyncio
async def test_a_batch_of_runtime_deliveries_reads_each_view_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = _Harness(monkeypatch)
    assert h.views() == 2
    for offset in range(BATCH):
        await h.deliver(offset)
    assert h.reads == [], "a view was read on the commit path"
    await h.runner.close_runtime_resources()

    assert len(h.reads) == h.views(), (
        f"{len(h.reads)} view reads for a batch of {BATCH} events; "
        f"expected one per view ({h.views()})"
    )
    assert len(h.published) == h.views()


@pytest.mark.asyncio
async def test_the_stored_interval_publishes_the_batch_without_a_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = _Harness(monkeypatch)
    try:
        for offset in range(BATCH):
            await h.deliver(offset)
        async with asyncio.timeout(5):
            while len(h.published) < h.views():
                await asyncio.sleep(0.02)
        assert len(h.reads) == h.views()
    finally:
        await h.runner.close_runtime_resources()


@pytest.mark.asyncio
async def test_each_tenant_of_a_batch_is_read_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = _Harness(monkeypatch)
    for offset in range(BATCH):
        h.tenant = TENANT_A if offset % 2 else TENANT_B
        await h.deliver(offset)
    await h.runner.close_runtime_resources()

    assert sorted({tenant for _, tenant in h.reads}) == sorted([TENANT_A, TENANT_B])
    assert len(h.reads) == 2 * h.views()
    assert sorted(h.published) == sorted(h.reads)


@pytest.mark.asyncio
async def test_compaction_savings_join_the_same_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = _Harness(monkeypatch)
    runner = h.runner
    runner._upsert_savings_estimate = AsyncMock()
    monkeypatch.setattr(
        "omnimarket.nodes.node_projection_savings.handlers.handler_savings."
        "compaction_source_from_post_compact",
        lambda _data: object(),
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_projection_savings.handlers.handler_savings."
        "HandlerCompactionSavings",
        lambda: SimpleNamespace(
            handle=lambda _source: SimpleNamespace(
                row={"savings_usd": 1},
                compaction_id=str(uuid4()),
                outcome="answered",
                tokens_saved=1,
            )
        ),
    )
    topic = str(runner._topic_hook_event)
    for offset in range(BATCH):
        meta = MessageMeta(
            topic=topic, partition=0, offset=offset, fallback_id=str(uuid4())
        )
        assert await runner.project_runtime_event(topic, {}, meta)
    assert h.reads == [], "a view was read on the commit path"
    await runner.close_runtime_resources()

    assert len(h.reads) == h.views()
