# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A health read that times out is retried with backoff before the binding falls back (OMN-27122).

Two episodes (2026-12-13T04:01:23Z and 06:02:45Z) failed the durable health read with a TimeoutError, fell back
to the in-memory bus and healed about 23 seconds later with nothing to replay, yet each wrote an exception row.
The read is retried inside the contract's bound; an episode that heals inside it writes no row and records one
typed recovery event; a bus that stays down past it writes exactly one row.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.bus_binding import outbox, recovery, select
from omnimarket.models.bus_binding import EnumBusBinding
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from tests.unit.bus_binding.test_bus_binding_fallback import LANE, _request
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).parent / "fixtures" / "bus_binding_degraded_episodes_2026_12_13.json"
)
EPISODES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))[
    "episodes"
]
TIMEOUT_S = 8.0


class _Clock:
    """A fake clock: a failed durable read costs its timeout, a backoff costs its sleep."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class _TimesOutThenAnswers:
    """A durable bus whose health read times out until ``heal_at`` seconds on the fake clock."""

    def __init__(self, clock: _Clock, heal_at: float) -> None:
        self.clock = clock
        self.heal_at = heal_at
        self.kafka_opens = 0

    def __call__(
        self, bus: str, lane: str | None, bootstrap: str | None, root: Path | None
    ) -> contextlib.AbstractAsyncContextManager[EventBusInmemory]:
        del lane, bootstrap, root
        return self._open(bus)

    @contextlib.asynccontextmanager
    async def _open(self, bus: str) -> AsyncIterator[EventBusInmemory]:
        if bus == "kafka":
            self.kafka_opens += 1
            if self.clock.t < self.heal_at:
                self.clock.t += TIMEOUT_S
                raise TimeoutError("durable health read timed out")
        memory = EventBusInmemory(environment="local", group="bus-binding-retry-test")
        await memory.start()
        try:
            yield memory
        finally:
            await memory.close()


def _open(
    bus: _TimesOutThenAnswers,
    workspace: Path,
    state: Path,
    at: datetime,
    *,
    replay_send: outbox.Sender | None = None,
) -> contextlib.AbstractAsyncContextManager[select.BoundBus]:
    return select.open_bound_bus(
        bus="kafka",
        lane=LANE,
        kafka_bootstrap=None,
        workspace_root=workspace,
        state_dir=state,
        timeout_s=TIMEOUT_S,
        open_bus=bus,
        now=lambda: at,
        announce=lambda _: None,
        pending_outbox=lambda: outbox.pending_count(state),
        sleep=bus.clock.sleep,
        replay_send=replay_send,
    )


def _queue_rows(state: Path) -> list[str]:
    path = state / "exception-queue" / "exception-queue.jsonl"
    return path.read_text().splitlines() if path.exists() else []


def _events(state: Path) -> list[dict[str, Any]]:
    path = state / "bus-binding" / "recovery-events.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


async def test_bus_binding_degraded_mechanized_a_timeout_once_then_answer_is_retried_and_writes_no_row(
    workspace: Path, tmp_path: Path
) -> None:
    clock = _Clock()
    bus = _TimesOutThenAnswers(clock, heal_at=1.0)
    at = datetime(2026, 12, 13, 4, 1, 23, tzinfo=UTC)
    async with _open(bus, workspace, tmp_path, at) as bound:
        assert bound.decision.binding is EnumBusBinding.DURABLE
        assert bound.decision.degraded is False
    assert bus.kafka_opens == 2
    assert len(clock.sleeps) == 1
    assert _queue_rows(tmp_path) == []
    (event,) = _events(tmp_path)
    assert event["lane"] == LANE
    assert event["attempts"] == 2
    assert event["remaining"] == 0


async def test_bus_binding_degraded_mechanized_a_bus_down_past_the_bound_writes_exactly_one_row(
    workspace: Path, tmp_path: Path
) -> None:
    clock = _Clock()
    bus = _TimesOutThenAnswers(clock, heal_at=1e9)
    at = datetime(2026, 12, 13, 4, 1, 23, tzinfo=UTC)
    async with _open(bus, workspace, tmp_path, at) as bound:
        assert bound.decision.degraded is True
        assert bound.decision.binding is EnumBusBinding.INMEMORY
    attempts = recovery.health_read_policy().attempts
    assert bus.kafka_opens == attempts
    assert len(clock.sleeps) == attempts - 1
    assert clock.sleeps == sorted(clock.sleeps)
    assert len(_queue_rows(tmp_path)) == 1
    assert _events(tmp_path) == []


async def test_bus_binding_degraded_mechanized_no_identity_is_not_retried(
    workspace: Path, tmp_path: Path
) -> None:
    clock = _Clock()

    class _NoIdentity(_TimesOutThenAnswers):
        @contextlib.asynccontextmanager
        async def _open(self, bus: str) -> AsyncIterator[EventBusInmemory]:
            if bus == "kafka":
                self.kafka_opens += 1
                from omnimarket.delegated_test_loop.lane_bus import LabRunBusError

                raise LabRunBusError("this machine holds no identity for it")
            async with super()._open(bus) as memory:
                yield memory

    bus = _NoIdentity(clock, heal_at=1e9)
    async with _open(bus, workspace, tmp_path, datetime(2026, 12, 13, tzinfo=UTC)):
        pass
    assert bus.kafka_opens == 1
    assert clock.sleeps == []


@pytest.mark.parametrize("episode", EPISODES, ids=[e["name"] for e in EPISODES])
async def test_bus_binding_degraded_mechanized_replays_the_recorded_episode_with_no_decision_row(
    workspace: Path, tmp_path: Path, episode: dict[str, Any]
) -> None:
    clock = _Clock()
    bus = _TimesOutThenAnswers(clock, heal_at=float(episode["heal_after_seconds"]))
    at = datetime.fromisoformat(episode["observed_at"])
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

    async with _open(bus, workspace, tmp_path, at, replay_send=send) as bound:
        assert bound.decision.binding is EnumBusBinding.DURABLE
    assert _queue_rows(tmp_path) == []
    (event,) = _events(tmp_path)
    assert (
        event["replayed"],
        event["duplicates"],
        event["refused"],
        event["remaining"],
    ) == (
        episode["replayed"],
        episode["duplicates"],
        episode["refused"],
        episode["remaining"],
    )


async def test_bus_binding_degraded_mechanized_a_queued_request_replays_on_the_healed_read(
    workspace: Path, tmp_path: Path
) -> None:
    outbox.queue_request(tmp_path, _request("queued while the read timed out"))
    clock = _Clock()
    bus = _TimesOutThenAnswers(clock, heal_at=1.0)
    sent: list[str] = []

    async def send(
        queued: ModelWorkLedgerAppendRequest,
    ) -> ModelWorkLedgerAppendReceipt:
        sent.append(queued.request_id)
        return ModelWorkLedgerAppendReceipt(
            request_id=queued.request_id,
            status=EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="",
            ledger_lines=[1],
            ledger_host="h",
            duration_ms=1,
        )

    async with _open(
        bus, workspace, tmp_path, datetime(2026, 12, 13, tzinfo=UTC), replay_send=send
    ):
        pass
    assert len(sent) == 1
    assert outbox.pending_count(tmp_path) == 0
    (event,) = _events(tmp_path)
    assert event["replayed"] == 1
    assert event["remaining"] == 0
    assert _queue_rows(tmp_path) == []
