# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ring host writes a passing receipt only after a placement probe and a lab-run pass on the new digest (OMN-27316 AC3).

The refusal cases use the table the store carried from 2026-12-11T00:52Z: two retired hosts cut to a name and cap 0, with
no target. That table must never produce a passing receipt.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.ring_receipts_bus import BusRingReceipts
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import (
    ModelOverlayRingProbeRequest,
    ModelOverlayRingReceipt,
    document_digest,
)
from omnimarket.nodes.node_overlay_ring_receipt_effect.handlers import (
    HandlerOverlayRingReceiptWrite,
    LabHostTablePlacementProbe,
    RingProbeError,
    ring_receipt_topic,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    _contract as read_contract,
)
from tests.unit.nodes.node_overlay_store.support import TABLE, record

pytestmark = pytest.mark.unit

RING = "ring-host"
NOW = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)


def _stub_table() -> dict[str, Any]:
    table = copy.deepcopy(TABLE)
    table["hosts"] = [
        *table["hosts"],
        {"name": "retired-1", "cap": 0},
        {"name": "retired-2", "cap": 0},
    ]
    return table


STUB = _stub_table()


class Publisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, ModelOverlayRingReceipt]] = []

    async def publish(self, topic: str, receipt: ModelOverlayRingReceipt) -> None:
        self.sent.append((topic, receipt))


class Probe:
    def __init__(self, error: str | None = None) -> None:
        self.error, self.calls = error, 0

    async def probe(self, document: Mapping[str, Any]) -> None:
        self.calls += 1
        if self.error:
            raise RingProbeError(self.error)


class LabRun:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.digests: list[str] = []

    async def run(
        self, overlay_id: str, digest: str, document: Mapping[str, Any]
    ) -> None:
        self.digests.append(digest)
        if self.error:
            raise RingProbeError(self.error)


class Log:
    def __init__(self, recorded: set[str] | None = None) -> None:
        self._recorded = recorded or set()

    async def recorded(self, overlay_id: str, digest: str) -> bool:
        return digest in self._recorded


def _writer(
    tmp_path: Path,
    table: Mapping[str, Any],
    *,
    host: str = RING,
    probe: Any = None,
    lab_run: Any = None,
    log: Any = None,
    publisher: Publisher | None = None,
) -> tuple[HandlerOverlayRingReceiptWrite, Publisher]:
    snapshot = FileOverlaySnapshot(tmp_path / "snap")
    snapshot.write(record(table), written_at=NOW)
    out = publisher or Publisher()
    return (
        HandlerOverlayRingReceiptWrite(
            host=host,
            snapshot=snapshot,
            ring_hosts={"lab_hosts": RING},
            placement_probe=probe or LabHostTablePlacementProbe(),
            lab_run=lab_run or LabRun(),
            receipt_log=log or Log(),
            publisher=out,
            clock=lambda: NOW,
        ),
        out,
    )


REQ = ModelOverlayRingProbeRequest(overlay_id="lab_hosts")


@pytest.mark.asyncio
async def test_ring_stub_rows_without_target_yield_a_refusal_never_a_pass(
    tmp_path: Path,
) -> None:
    lab_run = LabRun()
    writer, out = _writer(tmp_path, STUB, lab_run=lab_run)
    result = await writer.handle(REQ)
    assert result.receipt is not None
    assert result.receipt.passed is False
    assert result.receipt.digest == document_digest(dict(STUB))
    assert result.receipt.error is not None
    assert "target" in result.receipt.error
    assert lab_run.digests == [], (
        "no lab-run against a table the placement probe refused"
    )
    assert [(t, r.passed) for t, r in out.sent] == [(ring_receipt_topic(), False)]


@pytest.mark.asyncio
async def test_ring_good_table_passes_after_probe_then_lab_run(tmp_path: Path) -> None:
    lab_run = LabRun()
    writer, out = _writer(tmp_path, TABLE, lab_run=lab_run)
    result = await writer.handle(REQ)
    assert result.receipt is not None
    assert result.receipt.passed is True
    assert result.receipt.error is None
    assert lab_run.digests == [document_digest(dict(TABLE))]
    assert [r.passed for _, r in out.sent] == [True]


@pytest.mark.asyncio
async def test_ring_lab_run_failure_is_a_refusal_naming_the_error(
    tmp_path: Path,
) -> None:
    writer, out = _writer(
        tmp_path, TABLE, lab_run=LabRun("lab-run exit 3: KeyError 'target'")
    )
    result = await writer.handle(REQ)
    assert result.receipt is not None
    assert result.receipt.passed is False
    assert "lab-run exit 3" in (result.receipt.error or "")
    assert [r.passed for _, r in out.sent] == [False]


@pytest.mark.asyncio
async def test_ring_a_host_that_is_not_the_ring_host_writes_nothing(
    tmp_path: Path,
) -> None:
    probe = Probe()
    writer, out = _writer(tmp_path, TABLE, host="other-host", probe=probe)
    result = await writer.handle(REQ)
    assert result.receipt is None
    assert result.skipped
    assert probe.calls == 0
    assert out.sent == []


@pytest.mark.asyncio
async def test_ring_a_digest_with_a_receipt_is_not_probed_again(tmp_path: Path) -> None:
    probe = Probe()
    writer, out = _writer(
        tmp_path, TABLE, probe=probe, log=Log({document_digest(dict(TABLE))})
    )
    result = await writer.handle(REQ)
    assert result.receipt is None
    assert result.skipped
    assert probe.calls == 0
    assert out.sent == []


@pytest.mark.asyncio
async def test_ring_a_receipt_that_cannot_be_published_is_not_swallowed(
    tmp_path: Path,
) -> None:
    class Broken(Publisher):
        async def publish(self, topic: str, receipt: ModelOverlayRingReceipt) -> None:
            raise ConnectionError("broker down")

    writer, _ = _writer(tmp_path, TABLE, publisher=Broken())
    with pytest.raises(ConnectionError):
        await writer.handle(REQ)


def test_ring_receipt_topic_is_the_one_the_reader_contract_declares() -> None:
    assert ring_receipt_topic() == read_contract()["ring_receipts"]["topic"]
    assert ring_receipt_topic() == "onex.evt.omnimarket.overlay-ring-receipt.v1"


class _Bus:
    def __init__(
        self, receipts: list[ModelOverlayRingReceipt], *, down: bool = False
    ) -> None:
        self._receipts, self._down = receipts, down

    @contextlib.asynccontextmanager
    async def __call__(self) -> Any:
        if self._down:
            raise ConnectionError("no broker")
        yield self

    async def subscribe(self, topic: str, *, on_message: Any, group_id: str) -> Any:
        class _Msg:
            def __init__(self, value: bytes) -> None:
                self.value = value

        for r in self._receipts:
            await on_message(_Msg(r.model_dump_json().encode()))

        async def stop() -> None:
            return None

        return stop


def _receipt(digest: str, *, passed: bool, host: str = RING) -> ModelOverlayRingReceipt:
    return ModelOverlayRingReceipt(
        overlay_id="lab_hosts",
        digest=digest,
        ring_host=host,
        passed=passed,
        error=None if passed else "refused",
        probed_at=NOW,
    )


def _source(bus: _Bus) -> BusRingReceipts:
    return BusRingReceipts(
        open_bus=bus,
        topic=ring_receipt_topic(),
        group_prefix="t",
        window_s=0.0,
        ring_hosts={"lab_hosts": RING},
    )


def test_ring_bus_source_passes_only_a_passing_receipt_of_the_ring_host() -> None:
    source = _source(
        _Bus(
            [
                _receipt("a", passed=True),
                _receipt("b", passed=False),
                _receipt("c", passed=True, host="impostor"),
            ]
        )
    )

    async def go() -> list[bool]:
        return [await source.passed("lab_hosts", d) for d in ("a", "b", "c", "d")]

    assert asyncio.run(go()) == [True, False, False, False]


def test_ring_bus_source_raises_when_the_broker_is_down() -> None:
    source = _source(_Bus([], down=True))
    with pytest.raises(ConnectionError):
        asyncio.run(source.passed("lab_hosts", "a"))
