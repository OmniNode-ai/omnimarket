# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A machine with no lane identity is one typed failing health item, not an exception row per call (OMN-27122).

Every row of the recorded class names 'holds no identity for it'. The binding reports that once per machine as
a health item naming the machine and the provisioning command, writes no exception-queue row, and replays the
local outbox on the first successful durable read.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.bus_binding import outbox, recovery, select
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from tests.unit.bus_binding.test_bus_binding_fallback import (
    LANE,
    _request,
    _Switch,
)
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 12, 13, 0, tzinfo=UTC)
MACHINE = "machine-under-test"


class _NoIdentity(_Switch):
    @contextlib.asynccontextmanager
    async def _open(self, bus: str) -> AsyncIterator[EventBusInmemory]:
        if bus == "kafka" and not self.up:
            raise LabRunBusError(
                "lane dev declares SASL_PLAINTEXT ... and this machine holds no identity for it"
            )
        async with super()._open(bus) as opened:
            yield opened


def _open(
    switch: _Switch, workspace: Path, state: Path, at: datetime
) -> AbstractAsyncContextManager[select.BoundBus]:
    return select.open_bound_bus(
        bus="kafka",
        lane=LANE,
        kafka_bootstrap=None,
        workspace_root=workspace,
        state_dir=state,
        open_bus=switch,
        now=lambda: at,
        announce=lambda _: None,
        pending_outbox=lambda: outbox.pending_count(state),
        machine=lambda: MACHINE,
    )


def _health_items(state: Path) -> list[dict[str, str]]:
    return [
        json.loads(p.read_text())
        for p in sorted((state / "bus-binding").glob("health-*.json"))
    ]


def _queue_rows(state: Path) -> list[str]:
    path = state / "exception-queue" / "exception-queue.jsonl"
    return path.read_text().splitlines() if path.exists() else []


async def test_bus_binding_degraded_mechanized_missing_identity_is_one_failing_health_item_per_machine(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    switch = _NoIdentity()
    for tick in range(4):
        async with _open(switch, workspace, state, START + timedelta(minutes=tick)):
            pass
    items = _health_items(state)
    assert len(items) == 1
    assert items[0]["status"] == "failing"
    assert items[0]["machine"] == MACHINE
    assert items[0]["provisioning_command"] == (
        recovery.settlement_policy().provisioning_command
    )
    assert items[0]["provisioning_command"].startswith("onex-host-install-units")
    assert _queue_rows(state) == []


async def test_bus_binding_degraded_mechanized_a_healthy_read_clears_the_item_and_a_new_loss_reports_again(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    switch = _NoIdentity()
    async with _open(switch, workspace, state, START):
        pass
    switch.up = True
    async with _open(switch, workspace, state, START + timedelta(minutes=1)):
        pass
    assert _health_items(state) == []
    switch.up = False
    async with _open(switch, workspace, state, START + timedelta(minutes=2)):
        pass
    assert len(_health_items(state)) == 1


async def test_bus_binding_degraded_mechanized_other_degradation_still_raises_its_exception_row(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    async with _open(_Switch(), workspace, state, START):
        pass
    assert _health_items(state) == []
    assert len(_queue_rows(state)) == 1


async def test_bus_binding_degraded_mechanized_the_outbox_replays_on_the_first_successful_durable_read(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    switch = _NoIdentity()
    async with _open(switch, workspace, state, START):
        outbox.queue_request(state, _request("queued while degraded"))
    assert outbox.pending_count(state) == 1
    switch.up = True
    sent: list[ModelWorkLedgerAppendRequest] = []

    async def send(
        queued: ModelWorkLedgerAppendRequest,
    ) -> ModelWorkLedgerAppendReceipt:
        sent.append(queued)
        return ModelWorkLedgerAppendReceipt(
            request_id=queued.request_id,
            status=EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="",
            ledger_lines=[1],
            ledger_host="h",
            duration_ms=1,
        )

    async with select.open_bound_bus(
        bus="kafka",
        lane=LANE,
        kafka_bootstrap=None,
        workspace_root=workspace,
        state_dir=state,
        open_bus=switch,
        now=lambda: START + timedelta(minutes=1),
        announce=lambda _: None,
        pending_outbox=lambda: outbox.pending_count(state),
        machine=lambda: MACHINE,
        replay_send=send,
    ):
        pass
    assert len(sent) == 1
    assert outbox.pending_count(state) == 0
