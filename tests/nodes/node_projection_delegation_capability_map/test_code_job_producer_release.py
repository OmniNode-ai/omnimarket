# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279 AC3: every delivery through one writer returns and releases its producer.

Each in-process delivery runs on an event loop of its own, and a Kafka producer
belongs to the loop that started it. A producer kept for the next delivery never
completes a send there, so only the first ended code job would be published and
every later message of the writer would wait behind it.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, ClassVar

import pytest

from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    HandlerDelegationCapabilityMapWriter,
)
from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    handler_delegation_capability_map_writer as writer_module,
)
from omnimarket.projection import runner as runner_module
from tests.nodes.node_projection_delegation_capability_map.test_code_job_size_band import (
    EnumCodeJobEnd,
    _delivery,
    _Store,
)

#: How long one delivery may take before the test calls it hung.
_RETURNS_WITHIN_S = 20.0


class _LoopBoundProducer:
    """A producer that, like the real one, only completes a send on its own loop."""

    built: ClassVar[list[_LoopBoundProducer]] = []
    send_error: ClassVar[Exception | None] = None
    stop_error: ClassVar[Exception | None] = None
    stop_hangs: ClassVar[bool] = False

    def __init__(self, **_: Any) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sent = 0
        self.stops = 0
        self.values: list[bytes] = []
        type(self).built.append(self)

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()

    async def send_and_wait(self, topic: str, value: bytes, **_: Any) -> None:
        if asyncio.get_running_loop() is not self.loop:
            await asyncio.Event().wait()
        if self.send_error is not None:
            raise self.send_error
        self.sent += 1
        self.values.append(value)

    async def stop(self) -> None:
        self.stops += 1
        if self.stop_hangs:
            await asyncio.Event().wait()
        if self.stop_error is not None:
            raise self.stop_error


@pytest.fixture
def producers(monkeypatch: pytest.MonkeyPatch) -> type[_LoopBoundProducer]:
    monkeypatch.setattr(_LoopBoundProducer, "built", [])
    monkeypatch.setattr(runner_module, "AIOKafkaProducer", _LoopBoundProducer)
    monkeypatch.setattr(
        HandlerDelegationCapabilityMapWriter,
        "kafka_bootstrap_servers",
        property(lambda _: "producer-double:9092"),
    )
    return _LoopBoundProducer


def _writer(store: _Store) -> HandlerDelegationCapabilityMapWriter:
    writer = HandlerDelegationCapabilityMapWriter()
    writer.__dict__["_db"] = store
    return writer


def _within_bound(
    writer: HandlerDelegationCapabilityMapWriter, correlation_id: str
) -> dict[str, Any]:
    """One delivery, failed here when it does not return."""
    outcome: list[dict[str, Any] | BaseException] = []

    def deliver() -> None:
        try:
            outcome.append(
                writer.handle(_delivery(correlation_id, EnumCodeJobEnd.PASSED))
            )
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=deliver, daemon=True)
    thread.start()
    thread.join(_RETURNS_WITHIN_S)
    assert not thread.is_alive(), f"delivery {correlation_id} did not return"
    (result,) = outcome
    if isinstance(result, BaseException):
        raise result
    return result


class _CountFails(_Store):
    """The database step after the publish raises."""

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        if "count(*)" in query:
            raise LookupError("count failed")
        return await super().execute(query, *params, tenant=tenant)


class _CloseFails(_Store):
    async def close(self) -> None:
        raise OSError("close failed")


@pytest.mark.unit
@pytest.mark.parametrize("deliveries", [2, 3])
def test_code_job_size_band_every_delivery_through_one_writer_returns(
    producers: type[_LoopBoundProducer], deliveries: int
) -> None:
    writer = _writer(_Store())
    results = [_within_bound(writer, f"job-{n}") for n in range(deliveries)]
    assert [r["rows_upserted"] for r in results] == [1] * deliveries
    assert results[-1]["counts"]["passed"] == deliveries
    assert [(p.sent, p.stops) for p in producers.built] == [(1, 1)] * deliveries
    assert writer._producer is None
    # The published row carries the backend that served the job.
    assert all(b"backend-a" in p.values[0] for p in producers.built)


@pytest.mark.unit
def test_code_job_size_band_a_failed_publish_releases_and_is_told(
    producers: type[_LoopBoundProducer], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(producers, "send_error", ValueError("publish failed"))
    writer = _writer(_Store())
    with pytest.raises(ValueError, match="publish failed"):
        _within_bound(writer, "job-0")
    assert [p.stops for p in producers.built] == [1]
    assert writer._producer is None


@pytest.mark.unit
def test_code_job_size_band_a_failed_database_step_releases_and_is_told(
    producers: type[_LoopBoundProducer],
) -> None:
    writer = _writer(_CountFails())
    for correlation_id in ("job-0", "job-1"):
        with pytest.raises(LookupError, match="count failed"):
            _within_bound(writer, correlation_id)
    assert [p.stops for p in producers.built] == [1, 1]
    assert writer._producer is None


@pytest.mark.unit
def test_code_job_size_band_a_failed_release_never_hides_the_first_error(
    producers: type[_LoopBoundProducer], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(producers, "send_error", ValueError("publish failed"))
    monkeypatch.setattr(producers, "stop_error", RuntimeError("stop failed"))
    with pytest.raises(ValueError, match="publish failed"):
        _within_bound(_writer(_CloseFails()), "job-0")


@pytest.mark.unit
def test_code_job_size_band_a_failed_release_keeps_the_row_result(
    producers: type[_LoopBoundProducer],
) -> None:
    writer = _writer(_CloseFails())
    for correlation_id in ("job-0", "job-1"):
        assert _within_bound(writer, correlation_id)["rows_upserted"] == 1
    # A close that fails does not keep the producer from being released.
    assert [p.stops for p in producers.built] == [1, 1]


@pytest.mark.unit
def test_code_job_size_band_a_release_that_hangs_is_dropped(
    producers: type[_LoopBoundProducer], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(producers, "stop_hangs", True)
    monkeypatch.setattr(writer_module, "SHUTDOWN_TIMEOUT_S", 0.2)
    writer = _writer(_Store())
    for correlation_id in ("job-0", "job-1"):
        assert _within_bound(writer, correlation_id)["rows_upserted"] == 1
    assert [p.sent for p in producers.built] == [1, 1]
    assert writer._producer is None
