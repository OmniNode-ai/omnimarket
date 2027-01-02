# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28703, two connected computers of one account: which one the cloud's own choice gives a task.

Real here: the choice of the cloud, its directory of computers and the record reader of the runtime. The bus is
the runtime's in-memory one, and the session events are written as the gateway writes them.

Known limit, accepted for now: one computer gets every task of the account, the others get none.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.handlers.tenant_runtime_models import TenantRuntimeModels
from omnimarket.handlers.tenant_runtime_sessions import SessionRuntimeDirectory
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1
from tests.nodes.node_gateway_batch_pull_effect.fakes import SETTINGS, Bus

_ONE, _OTHER = "onex-1111111111111111", "onex-2222222222222222"


async def _chosen(bus: Bus) -> str | None:
    """The computer the next task of the account goes to."""
    directory = SessionRuntimeDirectory(
        bind_bus_record_reader(bus.event_bus),
        topic=SETTINGS.session_topic,
        window_s=SETTINGS.attached_window_s,
    )
    machine = await TenantRuntimeModels(directory).machine_model(T1)
    return None if machine is None else machine.runtime_id


async def test_onex_connect_away_says_so_one_of_two_computers_gets_every_task() -> None:
    """Whichever connected last, so the time of the connection says nothing."""
    for first, second in ((_ONE, _OTHER), (_OTHER, _ONE)):
        bus = await Bus().start()
        await bus.session(T1, first, served_models=("m",))
        await bus.session(T1, second, served_models=("m",))
        assert {await _chosen(bus) for _ in range(3)} == {_ONE}


async def test_onex_connect_away_says_so_the_other_computer_takes_over_at_once() -> (
    None
):
    """After a disconnect the very next task goes to the computer that is left."""
    bus = await Bus().start()
    await bus.session(T1, _ONE, served_models=("m",))
    await bus.session(T1, _OTHER, served_models=("n",))
    assert await _chosen(bus) == _ONE
    await bus.session(T1, _ONE, "DETACHED")
    assert await _chosen(bus) == _OTHER


async def test_onex_connect_away_says_so_the_other_computer_takes_over_after_900_seconds() -> (
    None
):
    """A computer that is gone without a disconnect keeps the tasks for that long."""
    assert SETTINGS.attached_window_s == 900
    for seconds, chosen in ((890, _ONE), (910, _OTHER)):
        bus = await Bus().start()
        gone = datetime.now(UTC) - timedelta(seconds=seconds)
        await bus.session(T1, _ONE, served_models=("m",), at=gone)
        await bus.session(T1, _OTHER, served_models=("m",))
        assert await _chosen(bus) == chosen, seconds
