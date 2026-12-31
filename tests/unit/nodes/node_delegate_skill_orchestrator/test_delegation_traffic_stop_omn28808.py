# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A traffic stop holds delegation at the door until its end time (OMN-28808)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.handlers import handler_work_ledger_query

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
)
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    ModelWorkLedgerHoldInForce,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container import (
    container_traffic_stop,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_traffic_stop as module,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_traffic_stop import (
    HandlerTrafficStop,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_traffic_stop import (
    ModelTrafficStopConfig,
    ModelTrafficStopHold,
    ModelTrafficStopRequest,
)

pytestmark = pytest.mark.unit

_SURFACE = "stop-surface"
_END = datetime(2026, 1, 31, 12, 0, 0, tzinfo=UTC)
_UNTIL = "2026-01-31T12:00:00Z"


def _hold(
    until: str | None = _UNTIL, surface: str | None = _SURFACE, by: str = "holder"
) -> dict[str, object]:
    """One hold in the shape the ledger's query node puts on the wire."""
    row = ModelWorkLedgerRowRecord(
        row_id="r1",
        row_ts=_END - timedelta(hours=1),
        row_type="HOLD",
        text="HOLD",
        raw_row="HOLD",
        source="bus",
    )
    return ModelWorkLedgerHoldInForce(
        hold_id="h-1", by=by, surface=surface, until=until, row=row
    ).model_dump(mode="json")


class _Reading:
    def __init__(self, *answers: object) -> None:
        self._answers: tuple[object, ...] = answers
        self.calls: list[tuple[dict[str, object], float]] = []

    async def __aenter__(self) -> _Reading:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    async def query(
        self, request: dict[str, object], *, timeout_s: float
    ) -> dict[str, object]:
        self.calls.append((request, timeout_s))
        answer = self._answers[min(len(self.calls), len(self._answers)) - 1]
        if isinstance(answer, BaseException):
            raise answer
        assert isinstance(answer, dict)
        return answer


class _Clock:
    def __init__(self, now: datetime = _END - timedelta(minutes=10)) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _declared() -> dict[str, object]:
    declared = load_packaged_contract_section(
        "node_delegate_skill_orchestrator", "delegation_traffic_stop"
    )
    assert isinstance(declared, dict)
    return dict(declared)


class _Stop(HandlerTrafficStop):
    async def refusal(self, lane: str | None) -> str | None:
        return (await self.handle(ModelTrafficStopRequest(caller_lane=lane))).refusal


@pytest.fixture
def stop_of(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Stop]:
    def _build(
        reading: _Reading, clock: _Clock | None = None, surface: str = _SURFACE
    ) -> _Stop:
        return _Stop(
            container_traffic_stop.ContainerTrafficStop(
                declared=ModelTrafficStopConfig.model_validate(
                    {**_declared(), "surface": surface}
                ),
                clock=clock or _Clock(),
                client_factory=lambda: reading,
            )
        )

    monkeypatch.setattr(
        module,
        "load_store_setting",
        lambda *_, default, **__: default,
    )
    return _build


def _request(lane: str | None = "worker-1") -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="Summarize the router",
        task_type="summarization",
        source="claude-code",
        metadata={} if lane is None else {"caller_lane": lane},
    )


def _door(stop: HandlerTrafficStop) -> tuple[HandlerDelegateSkill, AsyncMock]:
    port = AsyncMock()
    port.dispatch.return_value = {
        "status": "completed",
        "content": "ok",
        "quality_gate_passed": True,
    }
    return HandlerDelegateSkill(dispatch_port=port, traffic_stop=stop), port


async def test_delegation_traffic_stop_refuses_then_serves_after_its_end(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock()
    handler, port = _door(stop_of(_Reading({"holds": [_hold()]}), clock))

    refused = await handler.handle(_request())
    assert isinstance(refused, ModelDelegateSkillFailed)
    assert refused.error_message.startswith("delegation_traffic_stop: hold_id=h-1")
    assert f"until={_UNTIL}" in refused.error_message
    assert "by=holder" in refused.error_message
    assert f"surface={_SURFACE}" in refused.error_message
    assert refused.terminal_failure_cause == "refused_before_dispatch"
    assert refused.attempts_count == 0
    assert refused.caller_lane == "worker-1"
    port.dispatch.assert_not_called()

    clock.now = _END
    served = await handler.handle(_request())
    assert isinstance(served, ModelDelegateSkillCompleted)
    port.dispatch.assert_awaited_once()


async def test_delegation_traffic_stop_holds_to_the_last_instant(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock(_END - timedelta(seconds=1))
    stop = stop_of(_Reading({"holds": [_hold()]}), clock)
    assert await stop.refusal("worker-1") is not None


@pytest.mark.parametrize(
    "lane",
    [None, "holder", "session:abc", "unattributed:x", "principal:p1"],
)
async def test_delegation_traffic_stop_lets_these_callers_go_on(
    lane: str | None, stop_of: Callable[..., _Stop]
) -> None:
    handler, port = _door(stop_of(_Reading({"holds": [_hold()]})))
    assert isinstance(await handler.handle(_request(lane)), ModelDelegateSkillCompleted)
    port.dispatch.assert_awaited_once()


@pytest.mark.parametrize("lane", ["worker-1", "launchd:tick", "gha:run", "holder-2"])
async def test_delegation_traffic_stop_holds_these_callers(
    lane: str, stop_of: Callable[..., _Stop]
) -> None:
    assert await stop_of(_Reading({"holds": [_hold()]})).refusal(lane) is not None


async def test_delegation_traffic_stop_holds_a_probe(
    stop_of: Callable[..., _Stop],
) -> None:
    handler, port = _door(stop_of(_Reading({"holds": [_hold()]})))
    request = _request().model_copy(
        update={
            "prompt": "Reply with exactly the word: alive. Automated x1 delegation check."
        }
    )
    terminal = await handler.handle(request)
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert "delegation_traffic_stop" in terminal.error_message
    port.dispatch.assert_not_called()


@pytest.mark.parametrize("until", [None, "not-a-time"])
async def test_delegation_traffic_stop_without_a_readable_end_stands(
    until: str | None, stop_of: Callable[..., _Stop]
) -> None:
    assert await stop_of(_Reading({"holds": [_hold(until)]})).refusal("w") is not None


async def test_delegation_traffic_stop_reads_an_end_without_a_zone_as_utc(
    stop_of: Callable[..., _Stop],
) -> None:
    reading = _Reading({"holds": [_hold("2026-01-31T12:00:00")]})
    assert await stop_of(reading).refusal("w") is not None


@pytest.mark.parametrize("surface", ["other", None])
async def test_delegation_traffic_stop_ignores_another_surface(
    surface: str | None, stop_of: Callable[..., _Stop]
) -> None:
    reading = _Reading({"holds": [_hold(surface=surface)]})
    assert await stop_of(reading).refusal("w") is None


async def test_delegation_traffic_stop_without_a_hold_serves(
    stop_of: Callable[..., _Stop],
) -> None:
    assert await stop_of(_Reading({"holds": []})).refusal("w") is None


async def test_delegation_traffic_stop_unset_surface_reads_nothing(
    stop_of: Callable[..., _Stop],
) -> None:
    reading = _Reading({"holds": [_hold()]})
    handler, _ = _door(stop_of(reading, surface=""))
    assert isinstance(await handler.handle(_request()), ModelDelegateSkillCompleted)
    assert reading.calls == []


async def test_delegation_traffic_stop_asks_for_its_surface_within_its_timeout(
    stop_of: Callable[..., _Stop],
) -> None:
    reading = _Reading({"holds": []})
    await stop_of(reading).refusal("w")
    assert reading.calls == [({"query": "holds", "surface": _SURFACE}, 5)]


async def test_delegation_traffic_stop_reuses_a_reading_until_it_is_old(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock()
    reading = _Reading({"holds": []}, {"holds": [_hold()]})
    stop = stop_of(reading, clock)
    assert await stop.refusal("w") is None
    clock.now += timedelta(seconds=14)
    assert await stop.refusal("w") is None
    assert len(reading.calls) == 1
    clock.now += timedelta(seconds=1)
    assert await stop.refusal("w") is not None
    assert len(reading.calls) == 2


async def test_delegation_traffic_stop_release_lets_calls_run_again(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock()
    stop = stop_of(_Reading({"holds": [_hold()]}, {"holds": []}), clock)
    assert await stop.refusal("w") is not None
    clock.now += timedelta(seconds=15)
    assert await stop.refusal("w") is None


@pytest.mark.parametrize(
    "failure",
    [TimeoutError(), RuntimeError("broker"), {}, {"holds": "x"}, {"holds": [{}]}],
)
async def test_delegation_traffic_stop_failed_reading_keeps_the_last(
    failure: object, stop_of: Callable[..., _Stop]
) -> None:
    clock = _Clock()
    reading = _Reading({"holds": [_hold()]}, failure)
    stop = stop_of(reading, clock)
    assert await stop.refusal("w") is not None
    clock.now += timedelta(seconds=15)
    assert await stop.refusal("w") is not None
    # The failed attempt is not repeated before the reading is old again.
    assert await stop.refusal("w") is not None
    assert len(reading.calls) == 2


async def test_delegation_traffic_stop_failed_first_reading_serves_and_logs(
    caplog: pytest.LogCaptureFixture, stop_of: Callable[..., _Stop]
) -> None:
    assert await stop_of(_Reading(TimeoutError())).refusal("w") is None
    assert "traffic stop reading failed (TimeoutError)" in caplog.text


def test_delegation_traffic_stop_contract_ships_unset() -> None:
    config = ModelTrafficStopConfig.model_validate(_declared())
    assert config.surface == ""
    assert config.passed_lane_prefixes == ("session:", "unattributed:", "principal:")
    assert (config.read_timeout_seconds, config.reading_max_age_seconds) == (5, 15)


async def test_delegation_traffic_stop_setting_record_replaces_the_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = ModelTrafficStopConfig.model_validate(
        {**_declared(), "surface": "from-the-store"}
    )
    seen: list[str] = []

    def _load(overlay_id: str, *_: object, **__: object) -> ModelTrafficStopConfig:
        seen.append(overlay_id)
        return record

    monkeypatch.setattr(module, "load_store_setting", _load)
    reading = _Reading({"holds": [_hold("2999-01-01T00:00:00Z", "from-the-store")]})
    stop = _Stop(
        container_traffic_stop.ContainerTrafficStop(
            declared=ModelTrafficStopConfig.model_validate(_declared()),
            client_factory=lambda: reading,
        )
    )
    assert await stop.refusal("w") is not None
    assert await stop.refusal("w") is not None
    assert seen == ["delegation_traffic_stop"]


async def test_delegation_traffic_stop_door_asks_the_declared_handler_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading = _Reading({"holds": [_hold("2999-01-01T00:00:00Z")]})

    monkeypatch.setattr(
        module,
        "load_store_setting",
        lambda *_, **__: ModelTrafficStopConfig.model_validate(
            {**_declared(), "surface": _SURFACE}
        ),
    )
    monkeypatch.setattr(container_traffic_stop.TRAFFIC_STOP, "_config", None)
    monkeypatch.setattr(container_traffic_stop.TRAFFIC_STOP, "_holds", ())
    monkeypatch.setattr(container_traffic_stop.TRAFFIC_STOP, "_attempted_at", None)
    monkeypatch.setattr(
        handler_work_ledger_query,
        "HandlerWorkLedgerQuery",
        lambda _transport: reading,
    )
    monkeypatch.setattr(ModelKafkaEventBusConfig, "default", lambda: object())

    port = AsyncMock()
    port.dispatch.return_value = {
        "status": "completed",
        "content": "ok",
        "quality_gate_passed": True,
    }
    handler = HandlerDelegateSkill(dispatch_port=port)

    terminal = await handler.handle(_request())
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert "delegation_traffic_stop" in terminal.error_message
    assert len(reading.calls) == 1
    port.dispatch.assert_not_called()


def test_delegation_traffic_stop_hold_ignores_the_row_it_came_with() -> None:
    assert ModelTrafficStopHold.model_validate(_hold()).hold_id == "h-1"


async def test_delegation_traffic_stop_concurrent_callers_wait_for_first_read(
    stop_of: Callable[..., _Stop],
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausingReading(_Reading):
        async def query(
            self, request: dict[str, object], *, timeout_s: float
        ) -> dict[str, object]:
            entered.set()
            await release.wait()
            return await super().query(request, timeout_s=timeout_s)

    clock = _Clock(_END - timedelta(seconds=1))
    reading = PausingReading({"holds": [_hold()]})
    stop = stop_of(reading, clock)
    handler, port = _door(stop)

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        first = group.create_task(handler.handle(_request()))
        await entered.wait()
        second = group.create_task(handler.handle(_request()))
        await asyncio.sleep(0)
        release.set()

    first_terminal, second_terminal = first.result(), second.result()

    assert isinstance(first_terminal, ModelDelegateSkillFailed)
    assert isinstance(second_terminal, ModelDelegateSkillFailed)
    assert "hold_id=h-1" in (first_terminal.error_message or "")
    assert "hold_id=h-1" in (second_terminal.error_message or "")
    assert len(reading.calls) == 1
    port.dispatch.assert_not_called()


async def test_delegation_traffic_stop_cached_hold_expires_without_new_read(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock(_END - timedelta(seconds=1))
    reading = _Reading({"holds": [_hold()]})
    stop = stop_of(reading, clock)
    handler, port = _door(stop)

    first_terminal = await handler.handle(_request())

    assert isinstance(first_terminal, ModelDelegateSkillFailed)
    assert "hold_id=h-1" in (first_terminal.error_message or "")
    assert len(reading.calls) == 1
    port.dispatch.assert_not_called()

    clock.now = _END + timedelta(seconds=1)

    second_terminal = await handler.handle(_request())

    assert isinstance(second_terminal, ModelDelegateSkillCompleted)
    assert len(reading.calls) == 1
    port.dispatch.assert_awaited_once()


async def test_delegation_traffic_stop_later_page_blocks(
    stop_of: Callable[..., _Stop],
) -> None:
    reading = _Reading({"holds": [], "next_cursor": "p2"}, {"holds": [_hold()]})
    stop = stop_of(reading)
    assert await stop.refusal("worker-1") is not None
    assert reading.calls == [
        ({"query": "holds", "surface": _SURFACE}, 5),
        ({"query": "holds", "surface": _SURFACE, "cursor": "p2"}, 5),
    ]


async def test_delegation_traffic_stop_incomplete_refresh_keeps_prior_reading(
    stop_of: Callable[..., _Stop],
) -> None:
    clock = _Clock()
    reading = _Reading(
        {"holds": [_hold()]},
        {"holds": [], "next_cursor": "p2"},
        {"holds": [], "next_cursor": "p2"},
    )
    stop = stop_of(reading, clock)
    assert await stop.refusal("worker-1") is not None
    clock.now += timedelta(seconds=15)
    assert await stop.refusal("worker-1") is not None
    assert len(reading.calls) == 3
