# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation writer's runtime delivery commits without waiting on the aggregate views.

MEASURED CAUSE (dev lane, 2026-11-09, runtime container on the dev host)

The group ``projection_delegation`` on ``delegate-skill-completed`` showed lag
episodes of 6.0, 32.4, 33.0, 5.1, 10.3, 4.2 and 4.6 s over 240 s at 50 ms polls,
one message in flight each time, with the handler raising nothing. Each
delivery reaches the runner through ``project_runtime_event``. That path never
calls ``run()``, which is the only place the OMN-22874 coalescer was enabled, so
every delegation write re-read the four whole-table aggregate views inline,
before its offset commit. The lab alarm's rule (lag grew across two consecutive
samples) reads any such episode as growth.

These tests drive ``project_runtime_event`` the way the runtime delivery host
does, with the aggregate read made slow by an injected delay, and read how long
one delivery holds its commit.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
)
from omnimarket.projection.snapshot_publisher import SnapshotPayloadTooLargeError

pytestmark = pytest.mark.unit

TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
AGGREGATE_READ_S = 0.15
WINDOW_MS = 60


class _RuntimeHarness:
    """A runner fed through ``project_runtime_event``, its write instant and its view read slow."""

    runner_type: type[DelegationProjectionRunner] = DelegationProjectionRunner

    def __init__(self, *, window_ms: int | None = WINDOW_MS) -> None:
        runner: Any = self.runner_type(publish_fn=AsyncMock())
        if window_ms is not None:
            runner._coalescer.window_s = window_ms / 1000
        self.runner = runner
        runner._db = AsyncMock()
        runner._connect_standalone_databases = AsyncMock()
        runner._close_standalone_databases = AsyncMock()
        self.reads: list[float] = []
        self.published: list[str] = []
        self.fail_reads = 0
        self.t0 = time.monotonic()

        async def _execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            if "snapshot_grain" in sql:
                self.reads.append(time.monotonic() - self.t0)
                await asyncio.sleep(AGGREGATE_READ_S)
                if self.fail_reads:
                    self.fail_reads -= 1
                    raise ConnectionError("injected: aggregate read failed")
                return [{"snapshot_grain": "g", "tenant_id": args[1]}]
            return []

        async def _publish(exposure: Any, **kwargs: Any) -> bool:
            self.published.append(exposure.topic)
            return True

        async def _project_delegate_skill_terminal(
            data: dict[str, Any], meta: Any
        ) -> bool:
            runner._delegation_writes += 1
            runner._last_delegation_write_tenant = TENANT
            return True

        runner._db.execute = _execute
        runner.publish_snapshot_delta = _publish
        runner._project_delegate_skill_terminal = _project_delegate_skill_terminal
        # The base class's producer stop is what the delivery's `finally` ends in.
        runner._producer = object()

    async def deliver(self, offset: int) -> float:
        """One runtime delivery; return how long it held its offset commit."""
        meta = MessageMeta(
            topic=self.runner._topic_delegate_skill_completed,
            partition=0,
            offset=offset,
            fallback_id=str(uuid4()),
        )
        started = time.monotonic()
        ok = await self.runner.project_runtime_event(
            self.runner._topic_delegate_skill_completed,
            {"correlation_id": str(uuid4())},
            meta,
        )
        assert ok is True
        return time.monotonic() - started

    def views(self) -> int:
        return len(self.runner._aggregate_exposures)


class TestTheRuntimeDeliveryNoLongerWaitsForTheViews:
    @pytest.mark.asyncio
    async def test_a_delivery_returns_before_one_aggregate_read_completes(self) -> None:
        h = _RuntimeHarness()
        try:
            held = await h.deliver(0)
            assert held < AGGREGATE_READ_S, (
                f"the delivery held its commit {held:.2f}s; one aggregate read "
                f"costs {AGGREGATE_READ_S:.2f}s, so the commit path still waits on the views"
            )
            assert h.reads == [], "an aggregate view was read inside the delivery"
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_a_burst_republishes_each_view_once_after_the_window(self) -> None:
        h = _RuntimeHarness()
        try:
            for offset in range(3):
                await h.deliver(offset)
            deadline = time.monotonic() + 5
            while len(h.published) < h.views() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert len(h.published) == h.views()
            assert len(h.reads) == h.views(), (
                f"{len(h.reads)} view reads for a burst of 3 deliveries; "
                f"expected one per view ({h.views()})"
            )
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_closing_the_writer_publishes_what_the_window_still_holds(
        self,
    ) -> None:
        h = _RuntimeHarness(window_ms=5000)  # window far beyond the test
        await h.deliver(0)
        assert h.published == [], "nothing may publish inside the window"
        await h.runner.close_runtime_resources()
        assert len(h.published) == h.views(), "the close dropped the pending republish"

    @pytest.mark.asyncio
    async def test_the_producer_is_not_stopped_under_a_pending_republish(self) -> None:
        h = _RuntimeHarness(window_ms=5000)
        producer = h.runner._producer
        await h.deliver(0)
        assert h.runner._producer is producer, (
            "the delivery's own producer stop closed the producer the window's "
            "republish is about to use"
        )
        await h.runner.close_runtime_resources()


class TestTheErrorChain:
    @pytest.mark.asyncio
    async def test_a_failed_aggregate_read_never_holds_a_delivery_and_is_retried(
        self,
    ) -> None:
        h = _RuntimeHarness(window_ms=30)
        h.fail_reads = 1
        try:
            held = await h.deliver(0)
            assert held < AGGREGATE_READ_S, "a failing read held the delivery"
            deadline = time.monotonic() + 5
            while len(h.published) < h.views() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert len(h.published) == h.views()
            assert len(h.reads) > h.views(), "the failed read was not retried"
        finally:
            await h.runner.close_runtime_resources()


class _Store:
    """The settings store, holding one record of the republish interval or none."""

    def __init__(
        self, interval_s: float | None = None, *, answers: bool = True
    ) -> None:
        self.interval_s = interval_s
        self.answers = answers
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if not self.answers:
            raise ConnectionError("injected: the settings store is down")
        if self.interval_s is None:
            return None
        return {"document": {"interval_seconds": self.interval_s}}


def _declare(monkeypatch: pytest.MonkeyPatch, store: _Store) -> _Store:
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_: store,
    )
    return store


async def _published_within(h: _RuntimeHarness, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while len(h.published) < h.views() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    return len(h.published) >= h.views()


class TestTheIntervalComesFromTheSettingsStore:
    @pytest.mark.asyncio
    async def test_rows_inside_one_stored_interval_read_each_view_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _declare(monkeypatch, _Store(0.4))
        h = _RuntimeHarness(window_ms=None)
        try:
            for offset in range(5):
                await h.deliver(offset)
            await asyncio.sleep(0.1)
            assert h.reads == [], "a view was read before the stored interval ended"
            assert await _published_within(h, 2.0), (
                "the tenant's rows were not published by the end of the stored interval"
            )
            assert len(h.reads) == h.views()
            assert store.asked == ["delegation_aggregate_republish"]
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_with_no_record_a_delivery_still_does_not_wait_and_publishes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _declare(monkeypatch, _Store(None))
        h = _RuntimeHarness(window_ms=None)
        try:
            assert await h.deliver(0) < AGGREGATE_READ_S
            assert await _published_within(h, 1.5)
            assert h.runner._coalescer.window_s is None, "a missing record was kept"
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_a_store_that_does_not_answer_never_fails_a_delivery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _declare(monkeypatch, _Store(answers=False))
        h = _RuntimeHarness(window_ms=None)
        try:
            assert await h.deliver(0) < AGGREGATE_READ_S
            assert await _published_within(h, 1.5)
            # A failed read is not kept: the next interval asks again.
            store.answers, store.interval_s = True, 0.05
            h.published.clear()
            await h.deliver(1)
            assert await _published_within(h, 1.5)
            assert len(store.asked) == 2
        finally:
            await h.runner.close_runtime_resources()

    def test_the_contract_holds_no_interval(self) -> None:
        runner: Any = DelegationProjectionRunner(publish_fn=AsyncMock())
        assert "aggregate_republish" not in runner._contract
        assert runner._coalescer.window_s is None


class _Producer:
    """The runner's Kafka producer: records the topics it sends, fails on request."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fail_sends = 0

    async def send_and_wait(self, topic: str, **kwargs: Any) -> None:
        if self.fail_sends:
            self.fail_sends -= 1
            raise ConnectionError("injected: the broker did not answer")
        self.sent.append(topic)


class _PublishingHarness(_RuntimeHarness):
    """The deployed writer's runner with its own publish, so the record bound applies."""

    runner_type = DelegationProjectionWriter.runner_type

    def __init__(self, *, oversize_index: int | None = None) -> None:
        super().__init__(window_ms=30)
        del self.runner.publish_snapshot_delta
        self.producer = _Producer()
        self.runner._producer = self.producer
        exposures = self.runner._aggregate_exposures
        self.oversize = (
            None if oversize_index is None else exposures[oversize_index].topic
        )
        read = self.runner._db.execute

        async def _execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            rows = await read(sql, *args, **kwargs)
            if not rows:
                return rows
            cells = "x" * 20_000 if args[0] == self.oversize else ""
            return [{**rows[0], "snapshot_grain": args[0], "cells": cells}]

        self.runner._db.execute = _execute


class TestAViewTooBigToPublishIsNotReadAgainAndAgain:
    @pytest.fixture(autouse=True)
    def _small_record_bound(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "10000")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("oversize_index", [0, -1])
    async def test_each_view_is_read_once_per_write_and_the_others_publish(
        self, oversize_index: int, caplog: pytest.LogCaptureFixture
    ) -> None:
        h = _PublishingHarness(oversize_index=oversize_index)
        try:
            await h.deliver(0)
            # Room for several retries of the pass, were the tenant kept dirty.
            await asyncio.sleep(2 * h.views() * AGGREGATE_READ_S)
            assert len(h.reads) == h.views(), "the views were read again with no write"
            assert len(h.producer.sent) == h.views() - 1
            assert not any(h.oversize in topic for topic in h.producer.sent)
            assert h.oversize in caplog.text, "the view left out was not named"

            # The view is not written off: the next write reads it again.
            await h.deliver(1)
            await asyncio.sleep(2 * h.views() * AGGREGATE_READ_S)
            assert len(h.reads) == 2 * h.views()
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_a_publish_that_fails_for_now_is_still_retried(self) -> None:
        h = _PublishingHarness()
        h.producer.fail_sends = 1
        try:
            await h.deliver(0)
            deadline = time.monotonic() + 5
            while len(h.producer.sent) < h.views() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert len(h.producer.sent) == h.views()
        finally:
            await h.runner.close_runtime_resources()

    @pytest.mark.asyncio
    async def test_a_row_too_big_to_publish_still_raises(self) -> None:
        h = _PublishingHarness()
        exposure = h.runner._row_exposures[0]
        row = dict.fromkeys(exposure.key_columns, "k") | {"prompt_text": "x" * 20_000}
        try:
            with pytest.raises(SnapshotPayloadTooLargeError):
                await h.runner.publish_snapshot_delta(
                    exposure,
                    op="upsert",
                    row=row,
                    source_event_id="e",
                    source_topic="t",
                    source_partition=0,
                    source_offset=0,
                    tenant_id=TENANT,
                )
        finally:
            await h.runner.close_runtime_resources()
