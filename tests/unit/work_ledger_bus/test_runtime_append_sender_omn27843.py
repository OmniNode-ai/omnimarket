# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane ledger CLI sends to the runtime-hosted append node (OMN-27843).

``onex work-ledger-runtime append`` publishes the append request on the command topic that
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
from omnimarket.handlers.work_ledger_runtime import work_ledger_runtime_cli as cli
from omnimarket.lab_work.bus import _bytes
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.work_ledger_bus.bus import node_contract
from tests.unit.work_ledger_bus.test_work_ledger_append_bus import (
    _Bus,
    _receipt,
    _request,
)

pytestmark = pytest.mark.unit

RUNTIME_NODE = "node_work_ledger_runtime_append_effect"


def test_the_runtime_topics_are_the_runtime_nodes_own_contract_topics() -> None:
    contract = node_contract(RUNTIME_NODE)
    topics = cli.load_runtime_topics()
    assert [topics.command] == contract["event_bus"]["subscribe_topics"]
    assert [topics.success, topics.failure] == contract["event_bus"]["publish_topics"]


async def _answer_as_the_runtime(
    bus: EventBusInmemory, seen: list[ModelWorkLedgerAppendRequest]
) -> None:
    topics = cli.load_runtime_topics()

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

    await bus.subscribe(topics.command, on_message=on_command, group_id="runtime-test")


def test_the_runtime_caller_publishes_the_command_and_reads_the_receipt() -> None:
    async def scenario() -> tuple[ModelWorkLedgerAppendReceipt, list[Any]]:
        bus = _Bus()
        await bus.start()
        seen: list[ModelWorkLedgerAppendRequest] = []
        await _answer_as_the_runtime(bus, seen)
        caller = cli.WorkLedgerRuntimeAppendCaller(bus)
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


def _invoke(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, answer: bool, extra: list[str]
) -> Any:
    seen: list[ModelWorkLedgerAppendRequest] = []

    @contextlib.asynccontextmanager
    async def open_bus(_opts: dict[str, object]) -> AsyncIterator[ProtocolLabRunBus]:
        bus = EventBusInmemory(environment="local", group="cli-test")
        await bus.start()
        if answer:
            await _answer_as_the_runtime(bus, seen)
        try:
            yield bus
        finally:
            await bus.close()

    monkeypatch.setattr(cli, "_open_bus", open_bus)
    request_id = uuid4()
    result = CliRunner().invoke(
        cli.work_ledger_runtime_group,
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
            *extra,
        ],
        input=f"2026-12-18T06:00:00Z | STATUS | req={request_id}\n",
    )
    assert [item.request_id for item in seen] == ([request_id] if answer else [])
    return result


def test_the_cli_sends_the_rows_and_prints_the_runtimes_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, answer=True, extra=[])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.splitlines()[-1])["status"] == "accepted"


def test_a_runtime_that_never_answers_reads_as_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, answer=False, extra=["--timeout-s", "0.2"])
    assert result.exit_code == cli.EXIT_NO_ANSWER
    assert json.loads(result.stdout.splitlines()[-1])["status"] == "pending"


def test_the_group_is_registered_as_an_onex_command() -> None:
    from importlib.metadata import entry_points

    registered = {
        entry.name: entry.load for entry in entry_points(group="onex.cli")
    }.get("work-ledger-runtime")
    assert registered is not None
    assert registered() is cli.work_ledger_runtime_group
