# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled work-state projection publishes the work_state floor projection from the runtime (OMN-25054).

The publish used to run only from the node's own CLI, so the runtime's scheduled tick wrote the file and the event but
never the bus projection the floor reads. The tick now publishes after its run; a bus that refuses leaves the run and its
event intact.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope
from omnimarket.models.work_state_projection import ModelWorkStateResult
from omnimarket.nodes.node_work_state_projection_scheduled_effect.handlers.handler_work_state_projection_scheduled import (
    HandlerWorkStateProjectionScheduled,
)
from tests.nodes.node_work_state_projection_scheduled_effect.support import (
    RULES_EXAMPLE,
    T0,
    schedule,
    tick,
)
from tests.nodes.node_work_state_projection_scheduled_effect.test_state_home import (
    EFFECT,
    _contract,
    _seed_watcher,
)
from tests.unit.nodes.node_overlay_store.support import FakeBus

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-work-state.v1"


def _env(tmp_path: Path, publish: bool) -> dict[str, str]:
    home = tmp_path / "home"
    env = {"OMNI_HOME": str(home), "ONEX_WORK_STATE_OVERLAY": str(RULES_EXAMPLE)}
    _seed_watcher(home)
    if publish:
        overlay = tmp_path / "publish.yaml"
        overlay.write_text(
            yaml.safe_dump(
                {"bus": "kafka", "bus_lane": "test-bus", "projection_id": "work_state"}
            ),
            encoding="utf-8",
        )
        env["ONEX_FLOOR_WORK_STATE_OVERLAY"] = str(overlay)
    return env


def _use(monkeypatch: pytest.MonkeyPatch, bus: Any) -> None:
    from omnimarket.handlers.floor_projection import envelope_publisher

    @contextlib.asynccontextmanager
    async def opened(**_: Any) -> AsyncIterator[Any]:
        yield bus

    monkeypatch.setattr(envelope_publisher, "open_lane_bus", opened)


@pytest.mark.asyncio
async def test_golden_the_scheduled_tick_publishes_the_projection_it_just_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = FakeBus()
    _use(monkeypatch, bus)
    env = _env(tmp_path, True)
    handler = HandlerWorkStateProjectionScheduled(
        schedule=schedule(projector="file_sources"), environ=env
    )
    event = await handler.handle_async(tick(T0))
    assert event is not None
    assert len(bus.published) == 1
    ((topic, key, value),) = bus.published
    assert topic == TOPIC
    assert key == b"work_state"
    envelope = ModelFloorProjectionEnvelope.model_validate_json(value)
    assert envelope.producer == "node_work_state_projection_effect"
    projection = (
        Path(env["OMNI_HOME"]) / _contract(EFFECT)["runtime"]["output"]["relpath"]
    )
    written = ModelWorkStateResult.model_validate_json(projection.read_bytes())
    assert written.as_of == T0
    assert ModelWorkStateResult.model_validate(envelope.payload) == written


@pytest.mark.asyncio
async def test_error_chain_a_bus_that_refuses_leaves_the_run_and_its_event_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class RefusingBus:
        async def publish(self, *_: Any) -> None:
            raise ConnectionError("broker refused the login")

    _use(monkeypatch, RefusingBus())
    handler = HandlerWorkStateProjectionScheduled(
        schedule=schedule(projector="file_sources"), environ=_env(tmp_path, True)
    )
    request = tick(T0)
    with caplog.at_level(logging.WARNING):
        event = await handler.handle_async(request)
    assert event is not None
    assert event.tick_id == str(request.tick_id)
    assert event.as_of == T0
    assert "not published (ConnectionError: broker refused the login)" in caplog.text


@pytest.mark.asyncio
async def test_runtime_overlays_route_the_scheduled_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.floor_projection import envelope_publisher

    env = _env(tmp_path, True)
    state_home = tmp_path / "state"
    _seed_watcher(state_home)
    schedule_overlay = tmp_path / "schedule.yaml"
    schedule_overlay.write_text(
        yaml.safe_dump(
            schedule(projector="file_sources", state_home=str(state_home)).model_dump(
                mode="json"
            )
        ),
        encoding="utf-8",
    )
    workspace = tmp_path / "workspace"
    env["ONEX_WORK_STATE_SCHEDULE_OVERLAY"] = str(schedule_overlay)
    env["OMNIBASE_PATH"] = str(workspace)
    bus = FakeBus()
    routes: list[tuple[str | None, Path | None]] = []

    @contextlib.asynccontextmanager
    async def opened(
        *, lane: str | None, root: Path | None, **_: Any
    ) -> AsyncIterator[FakeBus]:
        routes.append((lane, root))
        yield bus

    monkeypatch.setattr(envelope_publisher, "open_lane_bus", opened)
    event = await HandlerWorkStateProjectionScheduled(environ=env).handle_async(
        tick(T0)
    )
    assert event is not None
    projection = _contract(EFFECT)["runtime"]["output"]["relpath"]
    assert (state_home / projection).is_file()
    assert not (Path(env["OMNI_HOME"]) / projection).exists()
    assert routes == [("test-bus", workspace)]
    assert len(bus.published) == 1


def test_no_publish_overlay_publishes_nothing_and_the_run_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = FakeBus()
    _use(monkeypatch, bus)
    handler = HandlerWorkStateProjectionScheduled(
        schedule=schedule(projector="file_sources"), environ=_env(tmp_path, False)
    )
    assert handler.handle(tick(T0)) is not None
    assert bus.published == []
