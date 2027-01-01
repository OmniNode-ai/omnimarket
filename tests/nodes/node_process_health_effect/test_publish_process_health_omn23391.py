# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process-health series as the ``process_health`` floor projection (OMN-23391): golden chain and error chains."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.floor_projection import fold_publications
from omnimarket.nodes.node_process_health_effect.handlers import (
    handler_process_health_run,
)
from omnimarket.nodes.node_process_health_effect.handlers.handler_process_health_run import (
    HandlerProcessHealthRun,
    load_runtime_io,
)
from omnimarket.nodes.node_process_health_effect.models.model_process_health_run import (
    ModelProcessHealthRunRequest,
    ModelProcessHealthRunResult,
)
from tests.unit.nodes.node_overlay_store.support import FakeBus

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
TOPIC = "onex.snapshot.projection.process-health.v1"


def _run(tmp_path: Path, **overlay: Any) -> ModelProcessHealthRunResult:
    env = {
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "OMNI_HOME": str(tmp_path),
        "HOME": str(tmp_path),
    }
    if overlay:
        path = tmp_path / "publish.yaml"
        path.write_text(yaml.safe_dump(overlay), encoding="utf-8")
        env["ONEX_FLOOR_PROCESS_HEALTH_OVERLAY"] = str(path)
    return HandlerProcessHealthRun(lambda *_, **__: ()).handle(
        ModelProcessHealthRunRequest(environ=env, generated_at=NOW)
    )


KAFKA = {"bus": "kafka", "bus_lane": "test-bus", "projection_id": "process_health"}


def _use(monkeypatch: pytest.MonkeyPatch, bus: Any) -> None:
    @contextlib.asynccontextmanager
    async def opened(**_: Any) -> AsyncIterator[Any]:
        yield bus

    monkeypatch.setattr(handler_process_health_run, "open_lane_bus", opened)


def test_the_series_is_published_with_its_own_time_and_without_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = FakeBus()
    _use(monkeypatch, bus)

    result = _run(tmp_path, **KAFKA)

    assert result.projection == "published"
    assert {topic for topic, _, _ in bus.published} == {TOPIC}
    envelope = fold_publications(
        [value for _, _, value in bus.published], "process_health"
    ).envelope
    assert envelope is not None
    assert envelope.as_of == NOW
    written = json.loads(Path(result.output_path).read_text(encoding="utf-8"))
    assert "range_overlay" in written
    written.pop("range_overlay")
    assert envelope.payload == written


def test_no_publish_overlay_publishes_nothing_and_still_writes(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.projection == "not configured"
    assert Path(result.output_path).is_file()


def test_a_refusing_bus_is_named_and_the_series_is_still_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Down(FakeBus):
        async def publish(self, *_: Any, **__: Any) -> None:
            raise ConnectionError("broker down")

    _use(monkeypatch, Down())

    result = _run(tmp_path, **KAFKA)

    assert result.projection.startswith("not published (ConnectionError")
    assert Path(result.output_path).is_file()


def test_the_topic_is_declared_by_the_producer_and_the_reader_contract() -> None:
    nodes = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
    producer = yaml.safe_load(
        (nodes / "node_process_health_effect/contract.yaml").read_text()
    )
    reader = yaml.safe_load(
        (nodes / "node_floor_projection_read_effect/contract.yaml").read_text()
    )

    assert load_runtime_io()["publish"]["topic"] == TOPIC
    assert TOPIC in [event["topic"] for event in producer["published_events"]]
    assert TOPIC in reader["snapshot_reads"]
