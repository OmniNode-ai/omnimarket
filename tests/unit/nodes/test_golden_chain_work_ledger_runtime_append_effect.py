# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime hosts the work-ledger append node: the store connection and the lock come in by injection (OMN-19609)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    NoLedgerFile,
    load_append_if_absent_policy,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    ProtocolBusAcceptedSink,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    InMemoryLedgerAppendLock,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.handlers.handler_work_ledger_runtime_append import (
    HandlerWorkLedgerRuntimeAppend,
    ModelWorkLedgerRuntimeAppendFailure,
    ModelWorkLedgerRuntimeAppendReceipt,
)

pytestmark = pytest.mark.unit


def _runtime_handler(
    *,
    store: InMemoryBusLedgerStore,
    lock: InMemoryLedgerAppendLock,
    judge: InMemoryBusLedgerJudge,
    writer_principal: str,
    host_name: str,
    accepted: ProtocolBusAcceptedSink | None = None,
) -> HandlerWorkLedgerRuntimeAppend:
    """What the runtime does: build the append handler on the store and the lock and hand it in."""
    append = HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        host_name,
        writer_principals=(writer_principal,),
        append_lock=lock,
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=store,
        bus_judge=judge,
        bus_accepted=accepted,
    )
    return HandlerWorkLedgerRuntimeAppend(
        append=append, writer_principal=writer_principal
    )


def _request() -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | req={request_id} | probe",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


def test_append_lands_in_the_injected_store() -> None:
    store = InMemoryBusLedgerStore()
    lock = InMemoryLedgerAppendLock()
    judge = InMemoryBusLedgerJudge()
    handler = _runtime_handler(
        store=store,
        lock=lock,
        judge=judge,
        writer_principal="developer",
        host_name="h1",
        accepted=None,
    )
    request = _request()
    receipt = handler.handle(request)

    assert receipt.status == "accepted"
    assert store.head == 1
    assert store.lookup(request.request_id) is not None


def test_same_request_twice_lands_once() -> None:
    store = InMemoryBusLedgerStore()
    lock = InMemoryLedgerAppendLock()
    judge = InMemoryBusLedgerJudge()
    handler = _runtime_handler(
        store=store,
        lock=lock,
        judge=judge,
        writer_principal="developer",
        host_name="h1",
        accepted=None,
    )
    request = _request()
    handler.handle(request)
    second_receipt = handler.handle(request)

    assert second_receipt.status == "duplicate"
    assert store.head == 1


def test_check_then_append_runs_under_the_injected_lock() -> None:
    events: list[str] = []

    class RecordingLock:
        @contextmanager
        def hold(self) -> Iterator[None]:
            events.append("enter")
            yield
            events.append("exit")

    store = InMemoryBusLedgerStore()
    judge = InMemoryBusLedgerJudge()
    handler = _runtime_handler(
        store=store,
        lock=RecordingLock(),
        judge=judge,
        writer_principal="developer",
        host_name="h1",
        accepted=None,
    )
    handler.handle(_request())

    assert events == ["enter", "exit"]


def test_contract_declares_the_runtime_event_bus() -> None:
    contract_text = (
        resources.files("omnimarket.nodes.node_work_ledger_runtime_append_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract = yaml.safe_load(contract_text)

    assert "event_bus" in contract
    event_bus = contract["event_bus"]
    assert len(event_bus["subscribe_topics"]) > 0
    assert len(event_bus["publish_topics"]) > 0
    assert event_bus["publish_topics"] == [
        "onex.evt.omnimarket.work-ledger-runtime-append-completed.v1",
        "onex.evt.omnimarket.work-ledger-runtime-append-failed.v1",
    ]
    assert "runtime_dispatch" not in contract


def test_two_replicas_on_one_store_and_lock_land_a_request_once() -> None:
    store = InMemoryBusLedgerStore()
    lock = InMemoryLedgerAppendLock()
    replicas = [
        _runtime_handler(
            store=store,
            lock=lock,
            judge=InMemoryBusLedgerJudge(),
            writer_principal="developer",
            host_name=name,
        )
        for name in ("replica-a", "replica-b")
    ]
    request = _request()
    statuses = sorted(replica.handle(request).status for replica in replicas)

    assert statuses == ["accepted", "duplicate"]
    assert store.head == 1


def test_runtime_builds_the_handler_before_anything_is_injected() -> None:
    """Auto-wiring constructs the handler with no arguments; an append before injection is refused, not lost."""
    handler = HandlerWorkLedgerRuntimeAppend()

    receipt = handler.handle(_request())

    assert receipt.status == EnumWorkLedgerAppendStatus.ERROR
    assert receipt.exit_code == 70
    assert "injected" in receipt.message
    assert receipt.ledger_lines == []


def test_the_returned_receipt_is_the_class_the_contract_routes_to_the_completed_topic() -> (
    None
):
    handler = _runtime_handler(
        store=InMemoryBusLedgerStore(),
        lock=InMemoryLedgerAppendLock(),
        judge=InMemoryBusLedgerJudge(),
        writer_principal="developer",
        host_name="h1",
    )

    receipt = handler.handle(_request())

    assert isinstance(receipt, ModelWorkLedgerRuntimeAppendReceipt)
    assert receipt.status == EnumWorkLedgerAppendStatus.ACCEPTED


def test_a_crash_in_the_append_is_returned_as_the_failure_the_contract_routes_to_the_failed_topic() -> (
    None
):
    class _BrokenStore(InMemoryBusLedgerStore):
        def __getattribute__(self, name: str) -> object:
            if name.startswith("_"):
                return super().__getattribute__(name)
            raise RuntimeError("store connection lost")

    handler = _runtime_handler(
        store=_BrokenStore(),
        lock=InMemoryLedgerAppendLock(),
        judge=InMemoryBusLedgerJudge(),
        writer_principal="developer",
        host_name="h1",
    )
    request = _request()

    failure = handler.handle(request)

    assert isinstance(failure, ModelWorkLedgerRuntimeAppendFailure)
    assert failure.request_id == str(request.request_id)
    assert failure.ledger_host == "h1"
    assert "store connection lost" in failure.error_message


def test_contract_profile_is_declared_in_the_descriptor() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_work_ledger_runtime_append_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )

    assert "runtime_profiles" not in contract
    assert contract["descriptor"]["runtime_profiles"] == ["effects"]
