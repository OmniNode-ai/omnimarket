# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26619 AC7: a scan tick with no ledger route is not an empty completed scan.

It returns every watched check as unread with the missing setting named, and raises one alarm that says the delegation
check scan cannot run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType

import pytest
from pydantic import BaseModel

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    InMemorySeenStore,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ports import (
    RegressionPorts,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
    ModelRegressionSettings,
)
from tests.unit.regression_support import TOPICS, runs, settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 1, 0, tzinfo=UTC)
ROUTE_ENV = "EXAMPLE_LEDGER_READ_COMMAND"
CONDITION = "delegation_check_scan_refused"
ALARM_TOPIC = TOPICS["alarm_delivery_requested"]


class _Clock:
    """The handler's process clock, moved to each tick's time: the ticks here are minutes apart in real time too."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds


CLOCK = _Clock()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    CLOCK.seconds = 0.0
    monkeypatch.setattr(module, "time", CLOCK)


class _Bus(RecordingPublisher):
    """The bus the handler opens for itself on a refused tick; ``broken`` refuses every publish."""

    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    def publish(self, topic: str, key: str, payload: BaseModel) -> None:
        if self.broken:
            raise OSError("publish refused")
        super().publish(topic, key, payload)

    def __call__(self, *_: object) -> _Bus:
        return self

    def __enter__(self) -> _Bus:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelRegressionSettings:
    monkeypatch.delenv(ROUTE_ENV, raising=False)
    value = settings(
        registry_root=tmp_path,
        ledger_read={
            "route": "command",
            "command_env": ROUTE_ENV,
            "timeout_seconds": 60,
            "row_limit": 100,
        },
    )
    monkeypatch.setattr(module, "load_settings", lambda: value)
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    getattr(module, "REFUSED_AT", {}).clear()
    getattr(module, "ALARMED_REFUSALS", set()).clear()
    return value


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> _Bus:
    fake = _Bus()
    monkeypatch.setattr(module, "BusRegressionPublisher", fake, raising=False)
    return fake


def _tick(minute: int = 0, **over: object) -> ModelRegressionScanRequest:
    CLOCK.seconds = minute * 60.0
    return ModelRegressionScanRequest.model_validate(
        {"now": NOW + timedelta(minutes=minute), **over}
    )


def _alarms(publisher: RecordingPublisher) -> list[ModelLabAlarmDeliveryRequest]:
    return [
        p
        for p in publisher.on(ALARM_TOPIC)
        if isinstance(p, ModelLabAlarmDeliveryRequest) and p.condition == CONDITION
    ]


def test_every_watched_check_is_unread_with_the_missing_setting_named(
    cfg: ModelRegressionSettings, bus: _Bus
) -> None:
    handler = module.HandlerDelegationCheckRegression()
    for minute in (0, 5, 90):
        result = handler.handle(_tick(minute))
        assert [u.check_id for u in result.unread] == ["C14", "C13"]
        assert all(ROUTE_ENV in u.reason for u in result.unread)
        assert result.events == ()


def test_the_check_filter_of_the_request_bounds_what_is_unread(
    cfg: ModelRegressionSettings, bus: _Bus
) -> None:
    result = module.HandlerDelegationCheckRegression().handle(_tick(check_ids=("C13",)))
    assert [u.check_id for u in result.unread] == ["C13"]


def test_one_alarm_says_the_scan_cannot_run_however_many_ticks_are_refused(
    cfg: ModelRegressionSettings, bus: _Bus
) -> None:
    handler = module.HandlerDelegationCheckRegression()
    results = [handler.handle(_tick(minute)) for minute in range(0, 180, 5)]

    [request] = _alarms(bus)
    assert request.outcome is EnumDeliveryCondition.ALARM
    [alarm] = request.alarms
    assert "delegation check scan cannot run" in alarm.detail
    assert ROUTE_ENV in alarm.detail
    assert "owner example-owner" in alarm.detail
    assert results[0].alarms == (request,)
    assert all(r.alarms == () for r in results[1:])


def test_a_probe_tick_raises_no_alarm(cfg: ModelRegressionSettings, bus: _Bus) -> None:
    result = module.HandlerDelegationCheckRegression().handle(_tick(write=False))
    assert [u.check_id for u in result.unread] == ["C14", "C13"]
    assert bus.published == []


def test_an_alarm_that_could_not_be_published_is_named_and_tried_again(
    cfg: ModelRegressionSettings, bus: _Bus
) -> None:
    handler = module.HandlerDelegationCheckRegression()
    bus.broken = True
    first = handler.handle(_tick(0))
    assert len(first.publish_failures) == 1
    assert first.alarms[0].condition == CONDITION

    bus.broken = False
    second = handler.handle(_tick(5))
    assert second.publish_failures == ()
    assert len(_alarms(bus)) == 1


def test_a_tick_with_a_route_ends_the_episode_so_the_next_refusal_alarms(
    cfg: ModelRegressionSettings, bus: _Bus, monkeypatch: pytest.MonkeyPatch
) -> None:
    routed = RecordingPublisher()

    @contextmanager
    def ports_with_a_route(
        s: ModelRegressionSettings, **_: object
    ) -> Iterator[RegressionPorts]:
        yield RegressionPorts(
            runs=InMemoryRunSource({"C14": runs("gggg"), "C13": runs("gggg")}),
            changes=InMemoryChangeSource(()),
            claims=InMemoryClaims(None),
            seen=InMemorySeenStore(),
            publisher=routed,
        )

    handler = module.HandlerDelegationCheckRegression()
    handler.handle(_tick(0))
    with monkeypatch.context() as patch:
        patch.setattr(module, "open_ports", ports_with_a_route)
        handler.handle(_tick(5))
    handler.handle(_tick(10))

    [clear] = _alarms(routed)
    assert clear.outcome is EnumDeliveryCondition.OK
    assert [a.outcome for a in _alarms(bus)] == [EnumDeliveryCondition.ALARM] * 2
