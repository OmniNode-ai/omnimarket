# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve host writes the planned and the traced row of one code job once (OMN-28875)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolBusMessage
from tests.unit.nodes.node_work_ledger_bus_mirror.test_code_job_planned_row import (
    _payload as _planned,
)
from tests.unit.nodes.node_work_ledger_bus_mirror.test_code_job_trace_row import _traced
from tests.unit.work_ledger_bus.test_delegation_terminal import _host, _Runner

pytestmark = pytest.mark.unit


def test_each_step_row_of_a_code_job_stands_once_after_a_second_delivery(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[list[str], list[bytes]]:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="code-job-rows")
        await bus.start()
        host = _host(bus, runner, path)
        failures: list[bytes] = []

        async def record(message: ProtocolBusMessage) -> None:
            failures.append(message.value)

        await bus.subscribe(host.topics.failure, on_message=record, group_id="probe")
        await host.start()
        try:
            sent: list[tuple[str, Any]] = [
                ("planned", json.dumps(_planned()).encode()),
                ("traced", _traced().model_dump_json().encode()),
            ]
            for _ in range(2):
                for step, value in sent:
                    topic = f"onex.evt.omnimarket.code-job-{step}.v1"
                    await bus.publish(topic, b"job-1", value)
                    await host.drain()
        finally:
            await host.stop()
            await bus.close()
        return runner.calls, failures

    calls, failures = asyncio.run(scenario())
    assert failures == []
    assert ["RSD step planned" in row for row in calls] == [True, False]
    assert all("run=job-1" in row for row in calls)
