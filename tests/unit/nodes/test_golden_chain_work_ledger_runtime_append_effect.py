# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime hosts the work-ledger append node: the store connection and the lock come in by injection (OMN-19609)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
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
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    InMemoryLedgerAppendLock,
    ProtocolLedgerAppendLock,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.handlers.handler_work_ledger_runtime_append import (
    HandlerWorkLedgerRuntimeAppend,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.protocols.protocol_runtime_ledger_appender import (
    ProtocolRuntimeLedgerAppender,
    ProtocolRuntimeWriterPrincipal,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

pytestmark = pytest.mark.unit


class _Container:
    """The two services the runtime registers: the appender and the broker principal."""

    def __init__(self, appender: object, principal: str = "developer") -> None:
        self._services: dict[type, object] = {
            ProtocolRuntimeLedgerAppender: appender,
            ProtocolRuntimeWriterPrincipal: SimpleNamespace(principal=principal),
        }

    def get_service(self, key: type) -> object:
        return self._services[key]


def _handler(
    store: InMemoryBusLedgerStore,
    lock: ProtocolLedgerAppendLock,
    host_name: str = "h1",
) -> HandlerWorkLedgerRuntimeAppend:
    appender = HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        host_name,
        writer_principals=("developer",),
        append_lock=lock,
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=store,
        bus_judge=InMemoryBusLedgerJudge(),
        bus_accepted=None,
    )
    return HandlerWorkLedgerRuntimeAppend(
        cast("ModelONEXContainer", _Container(appender))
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
    handler = _handler(store, lock)
    request = _request()
    receipt = handler.handle(request)

    assert receipt.status == "accepted"
    assert store.head == 1
    assert store.lookup(request.request_id) is not None


def test_same_request_twice_lands_once() -> None:
    store = InMemoryBusLedgerStore()
    lock = InMemoryLedgerAppendLock()
    handler = _handler(store, lock)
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
    handler = _handler(store, RecordingLock())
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
    replicas = [_handler(store, lock, name) for name in ("replica-a", "replica-b")]
    request = _request()
    statuses = sorted(replica.handle(request).status for replica in replicas)

    assert statuses == ["accepted", "duplicate"]
    assert store.head == 1
