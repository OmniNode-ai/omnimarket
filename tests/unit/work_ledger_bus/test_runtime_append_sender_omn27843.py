# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane ledger CLI sends to the runtime-hosted append node (OMN-27843).

``onex work-ledger append --runtime`` publishes the append request on the command topic that
node_work_ledger_runtime_append_effect subscribes to and reads the receipt from the two topics that node publishes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.lab_work.bus import _bytes
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.work_ledger_bus import cli
from omnimarket.work_ledger_bus.bus import (
    WorkLedgerAppendCaller,
    load_work_ledger_runtime_append_topics,
    node_contract,
)
from tests.unit.work_ledger_bus.test_work_ledger_append_bus import (
    _Bus,
    _receipt,
    _request,
)

pytestmark = pytest.mark.unit

RUNTIME_NODE = "node_work_ledger_runtime_append_effect"


def test_the_runtime_topics_are_the_runtime_nodes_own_contract_topics() -> None:
    contract = node_contract(RUNTIME_NODE)
    topics = load_work_ledger_runtime_append_topics()
    assert [topics.command] == contract["event_bus"]["subscribe_topics"]
    assert [topics.success, topics.failure] == contract["event_bus"]["publish_topics"]


async def _answer_as_the_runtime(
    bus: EventBusInmemory, seen: list[ModelWorkLedgerAppendRequest]
) -> None:
    topics = load_work_ledger_runtime_append_topics()

    async def on_command(message: ProtocolBusMessage) -> None:
        raw = json.loads(message.value)
        request = ModelWorkLedgerAppendRequest.model_validate(raw["payload"])
        seen.append(request)
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=_receipt(request).model_dump(mode="json"),
            correlation_id=request.request_id,
            parent_envelope_id=raw["envelope_id"],
            event_type=event_type_for(topics.success),
        )
        await bus.publish(
            topics.success, str(request.request_id).encode(), _bytes(envelope)
        )

    await bus.subscribe(topics.command, on_command, "runtime-test")


def test_the_runtime_caller_publishes_the_command_and_reads_the_receipt() -> None:
    async def scenario() -> tuple[ModelWorkLedgerAppendReceipt, list[Any]]:
        bus = _Bus()
        await bus.start()
        seen: list[ModelWorkLedgerAppendRequest] = []
        await _answer_as_the_runtime(bus, seen)
        caller = WorkLedgerAppendCaller(bus, runtime=True)
        try:
            request = _request()
            receipt = await caller.append(request, timeout_s=2)
        finally:
            await caller.stop()
            await bus.close()
        assert [item.request_id for item in seen] == [request.request_id]
        return receipt, seen

    receipt, _ = asyncio.run(scenario())
    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED


def test_the_writer_caller_still_needs_a_principal() -> None:
    with pytest.raises(ValueError, match="writer principal"):
        WorkLedgerAppendCaller(EventBusInmemory(environment="local", group="x"))


def _invoke(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]
) -> tuple[Any, list[bool]]:
    built: list[bool] = []

    @contextlib.asynccontextmanager
    async def open_bus(**_opened: object) -> AsyncIterator[ProtocolLabRunBus]:
        yield EventBusInmemory(environment="local", group="cli-test")

    class Caller:
        def __init__(
            self,
            bus: ProtocolLabRunBus,
            *,
            principal: str | None = None,
            runtime: bool = False,
        ) -> None:
            built.append(runtime)

        async def append(
            self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
        ) -> ModelWorkLedgerAppendReceipt:
            return _receipt(request)

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(cli, "open_lab_run_bus", open_bus)
    monkeypatch.setattr(cli, "WorkLedgerAppendCaller", Caller)
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    request_id = uuid4()
    result = CliRunner().invoke(
        cli.work_ledger_group,
        [
            "append",
            "--bus",
            "inmemory",
            "--lane",
            "lane",
            "--host",
            "host",
            "--request-id",
            str(request_id),
            "--omnibase-path",
            str(tmp_path),
            *extra,
        ],
        input=f"2026-12-18T06:00:00Z | STATUS | req={request_id}\n",
    )
    return result, built


def test_the_cli_runtime_flag_builds_the_runtime_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, built = _invoke(monkeypatch, tmp_path, ["--runtime"])
    assert result.exit_code == 0, result.output
    assert built == [True]
    assert json.loads(result.stdout.splitlines()[-1])["status"] == "accepted"


def test_the_cli_refuses_a_principal_with_the_runtime_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, built = _invoke(
        monkeypatch, tmp_path, ["--runtime", "--principal", "developer"]
    )
    assert result.exit_code == 2
    assert "--principal is not accepted" in result.output
    assert built == []
